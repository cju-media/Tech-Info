"""Check a newly uploaded Order of Worship for spelling mistakes, and correct them in the PDF.

The upload dashboard sends ow_proofread; ow_spelling.yml runs this and then sends ow_uploaded, so
service titles and title graphics are made from the corrected OW. Gemini reads the text once.

Corrected in the PDF: clear misspellings and typing mistakes (a doubled or missing word or letter,
"every" for "ever"). Only sent as a text, for a person to decide: names, other languages, wording,
and anything Gemini isn't sure of or the PDF can't take (see ow_pdf_text.py). Words kept on
purpose and mistakes that keep coming back are in ow_spelling.json.

If anything fails the OW stays exactly as it was uploaded. The upload itself is in cju-media/OW's
history either way.

  OW_FILENAME   name in cju-media/OW/OWs        GEMINI_API_KEY, PAT
  DRY_RUN=1     only print what it would do; with a path as argument, check that file instead
"""
import base64
import difflib
import json
import os
import re
import sys
import tempfile
import time
import urllib.parse

import pikepdf
import requests

import ow_pdf_text

HERE = os.path.dirname(os.path.abspath(__file__))
API = 'https://api.github.com/repos/cju-media/'
MODEL = 'gemini-3.5-flash'  # same model as update_service_titles.py
CLEAR = ('spelling', 'typo')
MOST = 40  # more "mistakes" than any OW has had: something is wrong with the reading

PROMPT = """You are proofreading a church's printed Order of Worship. The text below was taken from the PDF, one
block per page. List only real mistakes: misspelled words, doubled or missing words or letters, the wrong
word ("manager" for "manger", "it's" for "its"), and grammar slips that are plainly accidental.

Rules:
- "wrong" is copied exactly from the text, with enough words around the mistake (3 to 8) to be found once.
- "right" is the same words with only the mistake corrected. Never rephrase, and keep every other character.
- kind: "spelling" or "typo" for a clear mistake in an ordinary English word; "name" for a person, place, hymn
  tune or title; "foreign" for another language; "wording" for grammar or anything that could be deliberate.
- sure: true only if every careful reader would agree. Poetry, hymns and prayers bend grammar on purpose, and
  old spellings are intended.
- Leave alone: capitals, punctuation style, spacing, line breaks, layout, inclusive changes to hymns, and
  these deliberate words: %s.
- Text may be out of order or cut where columns meet; a word missing there is not a mistake.
- An empty list is a good answer.

%s"""

SCHEMA = {'type': 'ARRAY', 'items': {'type': 'OBJECT', 'required': ['wrong', 'right', 'kind', 'sure'], 'properties': {
    'wrong': {'type': 'STRING'}, 'right': {'type': 'STRING'}, 'sure': {'type': 'BOOLEAN'},
    'kind': {'type': 'STRING', 'enum': ['spelling', 'typo', 'name', 'foreign', 'wording']}}}}


def plain(text):
    return re.sub(r'\s+', ' ', ''.join(ow_pdf_text.SAME.get(c, c) for c in text)).strip()


def read(path):
    with pikepdf.open(path) as pdf:
        return [ow_pdf_text.Page(pdf, page).text()[0] for page in pdf.pages]


def ask_gemini(pages, keep):
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=os.environ['GEMINI_API_KEY'], http_options=types.HttpOptions(timeout=180000))
    text = '\n\n'.join(f'[page {n}]\n{t}' for n, t in enumerate(pages, 1))
    reply = client.models.generate_content(
        model=MODEL, contents=PROMPT % (', '.join(keep), text),
        config=types.GenerateContentConfig(response_mime_type='application/json', response_schema=SCHEMA, temperature=0))
    return json.loads(reply.text)


def changed_words(wrong, right):
    """[(words out, words in)] of a correction."""
    a, b = wrong.split(), right.split()
    return [(a[i:j], b[k:l]) for tag, i, j, k, l in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
            if tag != 'equal']


def sort_out(found, pages, keep):
    """(to correct, to ask about) from Gemini's list. Gemini's word is not enough: a correction must
    be in the text, be small, and leave names and kept words alone."""
    text = ' '.join(pages)
    fix, ask = [], []
    for item in found:
        wrong, right = plain(item.get('wrong', '')), plain(item.get('right', ''))
        if not wrong or wrong == right or wrong not in text or (wrong, right) in fix + ask:
            continue
        changes = changed_words(wrong, right)
        touched = ' '.join(' '.join(out + new) for out, new in changes)
        if any(k.lower() in touched.lower() for k in keep) or not changes:
            continue
        small = len(changes) <= 2 and all(len(out) <= 2 and len(new) <= 2 for out, new in changes) and (
            sum(1 for op in difflib.SequenceMatcher(None, wrong, right, autojunk=False).get_opcodes() if op[0] != 'equal') <= 4)
        capital = any(w[:1].isupper() for out, _ in changes for w in out)
        clear = item.get('sure') and item.get('kind') in CLEAR and small and not capital and text.count(wrong) == 1
        (fix if clear else ask).append((wrong, right))
    return fix, ask


def check(path, target, gemini=ask_gemini):
    """Correct the OW at `path` into `target`. Returns (made, to ask about) as [(wrong, right)]."""
    with open(os.path.join(HERE, 'ow_spelling.json'), encoding='utf-8') as f:
        known = json.load(f)
    pages = read(path)
    before = ' '.join(pages)
    fix = [(w, r) for w, r in known['always_fix'].items() if w in before]
    found, ask = gemini(pages, known['keep']), []
    if len(found) > MOST:
        raise ValueError(f'Gemini listed {len(found)} mistakes, so none were trusted')
    already = [w for w, _ in fix]
    more, ask = sort_out([f for f in found if not any(w.strip() in plain(f.get('wrong', '')) for w in already)],
                         pages, known['keep'])
    made, missed = ow_pdf_text.fix(path, target, fix + more)
    if made:
        # The page must now say exactly what it said, with only these corrections.
        squeeze = lambda s: re.sub(r'\s', '', s)
        expected = squeeze(before)
        failed = {w for w, _, _ in missed}
        for wrong, right, _ in made:
            if wrong not in failed:
                expected = expected.replace(squeeze(plain(wrong)), squeeze(plain(right)))
        if not failed & {w for w, _, _ in made} and squeeze(' '.join(read(target))) != expected:
            raise ValueError('the corrected PDF does not read as expected, so it was not used')
    return [(w, r) for w, r, _ in made], ask + [(w, r) for w, r, _ in missed if w not in [m[0] for m in made]]


def show(pair):
    return f'“{pair[0].strip()}” → “{pair[1].strip()}”'


def message(name, made, ask):
    lines = []
    if made:
        lines.append(f'Spelling corrected in {name}:')
        lines += [show(p) for p in made]
    if ask:
        lines.append(('Not changed; your call:' if made else f'Possible mistakes in {name}, not changed:'))
        lines += [show(p) for p in ask[:12]] + ([f'and {len(ask) - 12} more in the run’s summary'] if len(ask) > 12 else [])
    return '\n'.join(lines)


def github(method, url, **kwargs):
    reply = requests.request(method, API + url, timeout=60, **kwargs, headers={
        'Authorization': f"token {os.environ['PAT']}", 'Accept': 'application/vnd.github.v3+json'})
    reply.raise_for_status()
    return reply.json() if reply.content else None


def main():
    dry_run = os.environ.get('DRY_RUN') == '1'
    with tempfile.TemporaryDirectory() as folder:
        target = os.path.join(folder, 'fixed.pdf')
        if len(sys.argv) > 1:
            made, ask = check(sys.argv[1], target)
            print(message(os.path.basename(sys.argv[1]), made, ask) or 'No mistakes found.')
            return 0
        name = os.environ['OW_FILENAME']
        path = 'OW/contents/OWs/' + urllib.parse.quote(name)
        there = github('GET', path)
        source = os.path.join(folder, 'ow.pdf')
        with open(source, 'wb') as f:  # the listing leaves out the content of a file over 1 MB
            f.write(base64.b64decode(github('GET', f"OW/git/blobs/{there['sha']}")['content']))
        made, ask = check(source, target)
        text = message(name, made, ask)
        print(text or 'No mistakes found.')
        if os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
                f.write('\n'.join('- ' + show(p) + ('' if p in made else ' (not changed)') for p in made + ask) or 'No mistakes found.')
        if dry_run:
            return 0
        if made:
            with open(target, 'rb') as f:
                # The sha makes GitHub refuse this if a newer upload has replaced the file.
                new = {'message': f'Correct {len(made)} misspelling(s) in {name}', 'sha': there['sha'],
                       'content': base64.b64encode(f.read()).decode()}
            for wait in (5, 15, 30, None):  # 409: something else was being committed, such as the OW index
                try:
                    github('PUT', path, json=new)
                    break
                except requests.HTTPError as e:
                    if e.response.status_code != 409 or wait is None or github('GET', path)['sha'] != there['sha']:
                        raise
                    time.sleep(wait)
        if text:
            github('POST', 'tech-info/dispatches', json={'event_type': 'ow_spelling_checked', 'client_payload': {'message': text}})
    return 0


if __name__ == '__main__':
    sys.exit(main())
