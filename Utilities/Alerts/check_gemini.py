"""Text when Gemini stops answering because of the spending cap, and when it is back.

Fifteen or so workflows share GEMINI_API_KEY and most of them carry on quietly without it,
so a reached cap shows up only as things not happening. This sends one of the smallest
requests there is (a few tokens) and looks at the answer. State is kept in
gemini_state.json so each change is texted once.
"""
import json
import os
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tech_alert  # noqa: E402

STATE_FILE = os.path.join(HERE, 'gemini_state.json')
URL = 'https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash:generateContent'
BODY = {'contents': [{'parts': [{'text': 'Say OK'}]}],
        'generationConfig': {'maxOutputTokens': 5, 'temperature': 0}}
SPEND_PAGE = 'https://aistudio.google.com/spend'


def ask():
    """(HTTP status, reply text). Status 0 if Google could not be reached."""
    request = urllib.request.Request(URL, data=json.dumps(BODY).encode(), headers={
        'x-goog-api-key': os.environ['GEMINI_API_KEY'], 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=60) as reply:
            return reply.status, reply.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors='replace')
    except OSError as e:
        return 0, str(e)


def judge(status, text):
    """'ok', 'capped', 'refused' (a bad or disabled key), or None when it says nothing
    lasting: a busy minute, an outage."""
    if status == 200:
        return 'ok'
    low = text.lower()
    if status == 429 and ('spending cap' in low or 'spend cap' in low):
        return 'capped'
    if status in (401, 403) or (status == 400 and 'api key' in low):
        return 'refused'
    return None


def message(old, new):
    """What to text about a change, or None."""
    if new == 'capped':
        return ('⚠️ Gemini has reached its monthly spending cap, so everything that uses it has stopped: '
                'OW titles and spelling, event drafts and ads, calendar notes, sermon videos and more. '
                f'Raise the cap at {SPEND_PAGE}')
    if new == 'refused':
        return '⚠️ Google is refusing the Gemini API key, so everything that uses Gemini has stopped.'
    if new == 'ok' and old in ('capped', 'refused'):
        return '✅ Gemini is working again.'
    return None


def main():
    try:
        with open(STATE_FILE) as f:
            old = json.load(f)['state']
    except (OSError, ValueError, KeyError):
        old = 'ok'
    status, text = ask()
    new = judge(status, text)
    print(f'Gemini answered {status}: {new or "nothing lasting"} (was {old}).')
    if new is None or new == old:
        return
    words = message(old, new)
    if words and not tech_alert.send(words):
        sys.exit(1)  # state not saved, so the next run tries again
    with open(STATE_FILE, 'w') as f:
        json.dump({'state': new}, f)
        f.write('\n')


if __name__ == '__main__':
    main()
