"""Check each new service's chapter timestamps on YouTube and correct the wrong ones.

The timestamps are pressed by hand in the booth while the service runs, so some land
late, and a missed press can push a whole run of them minutes off (Advent 1 2026 had
the sermon 25 minutes early). Once a service has ended and YouTube has captioned it,
this works out where every item really starts:

1. YouTube's own captions say what was spoken, and when.
2. The recording's volume says where the quiet gaps between pieces are.
3. One text-only Gemini request (no audio: that costs far more) matches the list of
   items, with the program's text, to the two above.
4. Every answer has to be backed up here: its quoted words must be in the captions at
   that time, or a quiet gap must end there. Anything else is left as it was.

Spoken items (welcome, prayers, sermon...) that are MIN_CHANGE_SECONDS or more off, and
music whose time is provably out of place, are corrected in the live description
(only the times; every other character stays) and in the service's saved timings.txt.
Each video is checked once, so a later fix by hand on YouTube is never undone.

    check_timestamps.py             services from the last few days not checked yet
    check_timestamps.py --dry-run   print the corrections, change nothing
    VIDEO_ID=... (with either)      that one video, even if it is old or checked already
"""
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, 'Worship Scripts', 'worship workflows'))
sys.path.insert(0, os.path.join(REPO, 'Utilities', 'Alerts'))
import service_keys  # noqa: E402
import tech_alert  # noqa: E402

STATE_FILE = os.path.join(HERE, 'timestamp_check_state.json')
ARCHIVES = os.path.join(REPO, 'Utilities', 'Archives')
PROGRAMS_URLS = ('https://raw.githubusercontent.com/cju-media/OW/main/archive/text.json',
                 'https://cju-media.github.io/OW/archive/text.json')
GEMINI_MODEL = 'gemini-3.5-flash'
GEMINI_URL = f'https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent'

# Services before this date were settled by hand and are not touched.
FIRST_DATE = datetime.date(2026, 12, 26)
LOOK_BACK = datetime.timedelta(days=4)
# YouTube takes from two to fourteen hours to caption a stream. After this long, text.
GIVE_UP = datetime.timedelta(hours=40)

# A press this close is fine as it is.
MIN_CHANGE_SECONDS = 5
# Two items pressed closer together than this can't both be right.
TOGETHER_SECONDS = 10
# The organist's pause between two prelude pieces, against the shorter ones inside a piece.
LONG_QUIET_SECONDS = 8
# A stretch without words at least this long is music, not a pause in someone's talking.
WORDLESS_SECONDS = 40
# A gap ending this close to a spoken item is the hush before it, not before music.
BEFORE_SPEECH_SECONDS = 15
# How far an answer may sit from the caption or quiet gap that backs it up.
EVIDENCE_SECONDS = 6
QUIET_MIN_SECONDS = 2
LEVEL_STEP_SECONDS = 0.5
QUIET_ABOVE_FLOOR_DB = 3

# Items that begin with someone speaking, so the captions can place them. Everything else
# is treated as music (a chanted proclamation too: its captions come late).
_SPOKEN = re.compile(r'(Welcome|Prayers?|Offering Prayers?|Sermon|(A )?Reading|Life of|Communion|'
                     r'Invitation|Scripture|Words of|Blessing|Benediction)\b', re.I)
_LINE = re.compile(r'^(\s*)((?:\d+:)?\d{1,2}:\d{2})(\s+)(.*\S)\s*$')


# ---------------------------------------------------------------- times and chapters

def seconds(text):
    total = 0
    for part in str(text).strip().split(':'):
        total = total * 60 + float(part)
    return total


def stamp(value):
    value = int(value)
    h, m, s = value // 3600, value % 3600 // 60, value % 60
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m}:{s:02d}'


def chapters(description):
    """[(seconds, name)] for the timestamp lines of a description, in order."""
    found = (_LINE.match(line) for line in description.split('\n'))
    return [(int(seconds(m.group(2))), m.group(4)) for m in found if m]


def with_chapters(description, new):
    """description with its timestamp lines replaced, in order, by new; all else as is.
    A line whose time didn't change keeps its exact text."""
    lines = description.split('\n')
    at = [i for i, line in enumerate(lines) if _LINE.match(line)]
    if len(at) != len(new):
        raise ValueError('the number of timestamp lines changed')
    same = {(int(seconds(m.group(2))), m.group(4)): lines[i]
            for i in at for m in [_LINE.match(lines[i])]}
    for i, (time, name) in zip(at, new):
        lines[i] = same.get((time, name), f'{stamp(time)} {name}')
    return '\n'.join(lines)


# ---------------------------------------------------------------- what was heard

def caption_words(data):
    """[(seconds, text)] from YouTube's json3 captions."""
    words = []
    for event in data.get('events', []):
        for seg in event.get('segs', []):
            text = seg.get('utf8', '').strip()
            if text:
                words.append(((event['tStartMs'] + seg.get('tOffsetMs', 0)) / 1000, text))
    return words


def is_sound(word):
    return word.startswith('[') or word == '>>' or not plain(word)


def plain(text):
    return re.sub(r'[^a-z0-9]', '', text.lower())


def transcript(words, quiet):
    """The service as short timed lines of speech, with music and quiet gaps marked."""
    rows, line, start, last = [], [], None, None
    for time, word in words:
        if line and (time - last > 4 or len(line) >= 14 or word == '>>'):
            rows.append((start, ' '.join(line)))
            line = []
        if word == '>>':
            last = time
            continue
        if not line:
            start = time
        line.append(word)
        last = time
    if line:
        rows.append((start, ' '.join(line)))
    merged = []
    for time, text in rows:
        if not re.sub(r'\[[^\]]*\]', '', text).strip():
            if merged and merged[-1][1] == '(music or other sound)':
                continue
            text = '(music or other sound)'
        merged.append((time, text))
    merged += [(a, f'(quiet until {stamp(b)})') for a, b in quiet]
    return '\n'.join(f'{stamp(t)} {text}' for t, text in sorted(merged))


def quiet_gaps(levels, step=LEVEL_STEP_SECONDS):
    """[(start, end)] of the stretches near the room's own noise level."""
    if not levels:
        return []
    ranked = sorted(levels)
    limit = min(ranked[int(len(levels) * .12)] + QUIET_ABOVE_FLOOR_DB, ranked[len(levels) // 2] - 10)
    gaps, start = [], None
    for i, level in enumerate(levels + [0]):
        if level < limit and i < len(levels):
            start = i if start is None else start
        elif start is not None:
            if (i - start) * step >= QUIET_MIN_SECONDS:
                gaps.append((start * step, i * step))
            start = None
    return gaps


def audio_levels(path):
    """The volume (dB) of each LEVEL_STEP_SECONDS of a recording."""
    out = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', path, '-af',
         f'aresample=8000,aformat=channel_layouts=mono,asetnsamples={int(8000 * LEVEL_STEP_SECONDS)},astats=metadata=1:reset=1,'
         'ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-', '-f', 'null', '-'],
        check=True, capture_output=True, text=True).stdout
    return [max(float(v), -100.0) if v not in ('-inf', 'nan') else -100.0
            for v in re.findall(r'RMS_level=(\S+)', out)]


def _yt_dlp(*args):
    tool = [os.environ['YT_DLP']] if os.environ.get('YT_DLP') else [sys.executable, '-m', 'yt_dlp']
    return subprocess.run(tool + ['-q', '--no-warnings', '--no-playlist', *args], capture_output=True, text=True)


def fetch_captions(video_id, folder):
    """The words of YouTube's captions, or None while it has not made them."""
    for lang in ('en-orig', 'en'):
        result = _yt_dlp('--skip-download', '--write-auto-subs', '--sub-langs', lang, '--sub-format', 'json3',
                         '-o', os.path.join(folder, '%(id)s'), f'https://www.youtube.com/watch?v={video_id}')
        path = os.path.join(folder, f'{video_id}.{lang}.json3')
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                return caption_words(json.load(f)) or None
        if result.returncode:
            print(f'  yt-dlp: {result.stderr.strip()[-300:]}')
    return None


def fetch_levels(video_id, folder):
    """The recording's volume, or [] (then only spoken items can be checked)."""
    for form in ('worstaudio', 'bestaudio', '140', 'bestaudio'):  # YouTube refuses some, some of the time
        result = _yt_dlp('-f', form, '-o', os.path.join(folder, 'audio.%(ext)s'),
                         f'https://www.youtube.com/watch?v={video_id}')
        files = [f for f in os.listdir(folder) if f.startswith('audio.') and not f.endswith('.part')]
        if result.returncode == 0 and files:
            try:
                return audio_levels(os.path.join(folder, files[0]))
            except subprocess.CalledProcessError as e:
                print(f'  ffmpeg: {e.stderr[-300:]}')
                return []
    print(f'  Could not download the audio: {result.stderr.strip()[-300:]}')
    return []


# ---------------------------------------------------------------- matching

PROMPT = """You are given, for a recorded church service: the printed program, a timed transcript of \
the recording (automatic captions, so words are often misheard, sung words especially), and a numbered \
list of items in the order they were planned.

For each item find the moment in the recording when it begins.
- Speech ("Welcome", "Sermon", prayers): the first word of that part. "Prayers, Readings, Meditations" \
begins at the first of its prayers or readings after the item before it. A sermon begins with the \
preacher's first words, even if they are a thank-you or a remark before the subject.
- Music (organ, choir, hymns): when its introduction starts to play, not when singing starts. That is \
usually where a quiet gap ends after the piece or the words before it. Announcing a hymn is not the hymn.
- "Postroll Chat": when the postlude has ended and the applause or talk begins.
- Items normally happen in the listed order but two neighbours can swap.
- Never guess. An item you cannot place from the evidence gets basis "none".

For each item give:
- "n": its number
- "start": the time, written as in the transcript
- "basis": "words" if the item begins with words in the transcript; "quiet" if it begins where a \
"(quiet until T)" gap ends, with start = T; "none" if you cannot tell
- "quote": for "words" only, the first 4 to 8 words of the item exactly as the transcript has them

Respond with ONLY compact JSON: {"items": [{"n": 1, "start": "1:07:54", "basis": "words", "quote": "..."}]}

ITEMS
%s

PROGRAM
%s

TRANSCRIPT
%s
"""


def ask_gemini(prompt):
    body = {'contents': [{'parts': [{'text': prompt}]}],
            'generationConfig': {'temperature': 0, 'responseMimeType': 'application/json'}}
    response = requests.post(GEMINI_URL, headers={'x-goog-api-key': os.environ['GEMINI_API_KEY']},
                             json=body, timeout=600)
    response.raise_for_status()
    reply = response.json()
    print(f"  Gemini tokens: {reply.get('usageMetadata', {}).get('totalTokenCount')}")
    parts = reply['candidates'][0]['content']['parts']
    return ''.join(p.get('text', '') for p in parts if not p.get('thought'))


def parse_answers(text):
    """{item number: (seconds, basis, quote)}; ValueError if the reply is unusable."""
    cleaned = re.sub(r'^```(?:json)?|```$', '', text.strip(), flags=re.M).strip()
    try:
        answers = {}
        for row in json.loads(cleaned)['items']:
            if row.get('basis') in ('words', 'quiet') and row.get('start'):
                answers[int(row['n'])] = (seconds(row['start']), row['basis'], row.get('quote') or '')
        return answers
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError(f'could not read the reply {text[:200]!r}') from e


def back_up(answer, words, quiet):
    """The exact time the evidence gives for one answer, or None if nothing supports it."""
    time, basis, quote = answer
    if basis == 'quiet':
        ends = [b for _, b in quiet if abs(b - time) <= EVIDENCE_SECONDS]
        return min(ends, key=lambda b: abs(b - time)) if ends else None
    want = [plain(w) for w in quote.split() if plain(w)][:4]
    spoken = [(t, plain(part)) for t, w in words if not is_sound(w) for part in w.split() if plain(part)]
    if len(want) < 2:
        return None
    starts = [t for i, (t, _) in enumerate(spoken)
              if abs(t - time) <= EVIDENCE_SECONDS and [w for _, w in spoken[i:i + len(want)]] == want]
    return min(starts, key=lambda t: abs(t - time)) if starts else None


def is_spoken(name):
    return bool(_SPOKEN.match(name))


def misplaced(old, true_times):
    """The music items whose old time can't be right, given where the spoken ones really
    are: not between the same two spoken items as when they were pressed, or pressed at
    the same moment as another item."""
    order = sorted(old, key=lambda name: old[name])
    wrong = set()
    for i, name in enumerate(order):
        if name in true_times or is_spoken(name) or old[name] == 0:
            continue
        before = [true_times[n] for n in order[:i] if n in true_times]
        after = [true_times[n] for n in order[i + 1:] if n in true_times]
        together = any(abs(old[name] - old[n]) < TOGETHER_SECONDS for n in order if n != name)
        if together or (before and old[name] < max(before)) or (after and old[name] > min(after)):
            wrong.add(name)
    return wrong


def pieces_by_gaps(names, start, end, quiet):
    """{name: start} for a run of music between two spoken items, when the long quiet gaps
    there are exactly as many as the pieces: each piece starts as one ends."""
    ends = [b for a, b in quiet
            if b - a >= LONG_QUIET_SECONDS and start < b < end - BEFORE_SPEECH_SECONDS]
    return dict(zip(names, ends)) if len(ends) == len(names) else {}


def where_talk_stops(count, start, end, words):
    """Where the count longest stretches without words between two times begin, in order:
    a hymn or the postlude begins as its announcement ends. [] if there are too few."""
    times = [t for t, w in words if start <= t < end and not is_sound(w)] + [end]
    stretches = sorted(((b - a, a) for a, b in zip(times, times[1:]) if b - a >= WORDLESS_SECONDS),
                       reverse=True)[:count]
    return sorted(a + 1 for _, a in stretches) if len(stretches) == count else []


def correct(current, answers, words, quiet, trusted=None):
    """(new chapters, [(old, new, name)] corrected, [(old, name)] that need a person).

    Spoken items follow the captions. Music has no words to go by and its soft starts and
    inner pauses mislead, so a piece is moved only when its time is provably wrong.
    The item whose name begins with trusted keeps its time."""
    old = {name: time for time, name in current}
    if len(old) != len(current):
        raise ValueError('two items have the same name')
    backed = {name: back_up(answers[n], words, quiet)
              for n, (_, name) in enumerate(current, 1) if n in answers}
    spoken = {name: backed[name] for name in old
              if is_spoken(name) and old[name] and backed.get(name) is not None
              and answers[[n for _, n in current].index(name) + 1][1] == 'words'}
    if trusted:
        spoken.update({name: old[name] for name in old
                       if old[name] and name.lower().startswith(trusted.lower())})
    found = {name: t for name, t in spoken.items() if abs(t - old[name]) >= MIN_CHANGE_SECONDS}
    unsure = {name for name in old if is_spoken(name) and old[name] and name not in spoken}

    wrong = misplaced(old, spoken)
    names = [name for _, name in current if old[name]]
    i = 0
    while i < len(names):
        run = []
        while i + len(run) < len(names) and not is_spoken(names[i + len(run)]):
            run.append(names[i + len(run)])
        if wrong & set(run):
            start = spoken.get(names[i - 1]) if i else 0
            following = names[i + len(run)] if i + len(run) < len(names) else None
            end = spoken.get(following)
            placed = pieces_by_gaps(run, start, end, quiet) if None not in (start, end) else {}
            for name in run:
                if name in placed:
                    if abs(placed[name] - old[name]) >= MIN_CHANGE_SECONDS:
                        found[name] = placed[name]
                elif name in wrong:
                    if backed.get(name) is None:
                        unsure.add(name)
                    elif abs(backed[name] - old[name]) >= MIN_CHANGE_SECONDS:
                        found[name] = backed[name]
        i += len(run) + 1

    # Music left behind by an item that has moved past it is wrong as well.
    # So is everything that closes the service after a wrong item: nothing spoken follows
    # to show where the wrong presses stopped.
    last_spoken = max((i for i, n in enumerate(names) if is_spoken(n)), default=-1)
    latest, closing_wrong = 0, False
    for i, name in enumerate(names):
        time = found.get(name, old[name])
        if closing_wrong and name not in found and name not in unsure:
            time = latest  # forces the test below
        closing_wrong = closing_wrong or (i > last_spoken and name in wrong)
        if name in unsure:
            continue
        if not is_spoken(name) and name not in found and time < latest + TOGETHER_SECONDS \
                and any(n in found for n in names[:i]):
            if backed.get(name) is not None and backed[name] > latest + TOGETHER_SECONDS:
                time = found[name] = backed[name]
            else:
                unsure.add(name)
                wrong.add(name)
                continue
        latest = max(latest, time) if not is_spoken(name) else time

    # What is still wrong: use where the talking stops, between the items around it.
    known = {n: found.get(n, old[n]) for n in names if n not in unsure}
    i = 0
    while i < len(names):
        group = []
        while i + len(group) < len(names) and names[i + len(group)] in unsure and names[i + len(group)] in wrong:
            group.append(names[i + len(group)])
        if group and i and i + len(group) < len(names):
            start, end = known.get(names[i - 1]), known.get(names[i + len(group)])
            if start is not None and end is not None:
                for name, time in zip(group, where_talk_stops(len(group), start, end, words)):
                    unsure.discard(name)
                    if abs(time - old[name]) >= MIN_CHANGE_SECONDS:
                        found[name] = time
        i += len(group) + 1

    new = sorted(((int(found.get(name, time)), name) for time, name in current), key=lambda c: c[0])
    changed = [(time, int(found[name]), name) for time, name in current if name in found]
    return new, changed, [(time, name) for time, name in current if name in unsure]


def problem_with(current, new, changed, unsure):
    """Why the result should not be published, or None."""
    if sorted(n for _, n in current) != sorted(n for _, n in new):
        return 'the list of items changed'
    if len(unsure) >= len(current) / 3:
        return 'too many of the items could not be matched to the recording'
    moved = {name for _, _, name in changed}
    for (a, first), (b, second) in zip(new, new[1:]):
        if b - a < 10 and (first in moved or second in moved):
            return f'"{first}" and "{second}" would start at almost the same time'
    order = [name for _, name in current]
    ranks = [order.index(name) for _, name in new]
    if changed and any(abs(rank - i) > 2 for i, rank in enumerate(ranks)):
        return 'the items would end up in a very different order'
    return None


def check(description, words, quiet, program, ask=ask_gemini, trusted=None):
    """(new description, changed, unsure, problem). The description is the same one if
    nothing needs changing or there is a problem."""
    current = chapters(description)
    items = '\n'.join(f'{n}. {name}' for n, (_, name) in enumerate(current, 1))
    answers = parse_answers(ask(PROMPT % (items, program or '(not available)', transcript(words, quiet))))
    new, changed, unsure = correct(current, answers, words, quiet, trusted)
    problem = problem_with(current, new, changed, unsure)
    if problem or not changed:
        return description, changed, unsure, problem
    return with_chapters(description, new), changed, unsure, None


# ---------------------------------------------------------------- services

def fetch_program(key):
    date, time = service_keys.parse_service_key(key)
    for url in PROGRAMS_URLS:  # the first answers 503 now and then
        try:
            reply = requests.get(url, timeout=60)
            reply.raise_for_status()
            return reply.json().get(service_keys.ow_index_key(date, time), '')
        except (requests.RequestException, ValueError) as e:
            print(f'  No program text from {url}: {e}')
    return ''


def load_state():
    try:
        with open(STATE_FILE, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save_state(state):
    with open(STATE_FILE, 'w', encoding='utf-8') as f:
        json.dump(state, f, indent=1, ensure_ascii=False)
        f.write('\n')


def save_timings(key, new):
    """Put the corrected times in the service's saved copies (the sermon cut and the
    archive read them). True if the service's own copy was written."""
    text = '\n'.join(f'{stamp(t) if t else "00:00"} {name}' for t, name in new) + '\n'
    written = False
    for folder in (service_keys.service_dir(key), os.path.join(ARCHIVES, key)):
        if os.path.exists(os.path.join(folder, 'timings.txt')):
            with open(os.path.join(folder, 'timings.txt'), 'w', encoding='utf-8') as f:
                f.write(text)
            written = True
    return written


def text_problem(message):
    tech_alert.send('⚠️ ' + message)


def due(streams, state, now, updater):
    """[(stream, key, end)] of the services that have ended and still need the check."""
    found = []
    for stream in streams:
        key, date, _, _ = updater.stream_service(stream)
        if not (stream.get('actualEndTime') and key and date >= FIRST_DATE and stream['id'] not in state):
            continue
        end = updater.dateutil.parser.parse(stream['actualEndTime'])
        if now - end <= LOOK_BACK and service_keys.stream_belongs(key, stream['id'], stream['title']):
            found.append((stream, key, end))
    return found


def fetch_video(youtube, video_id):
    items = youtube.videos().list(part='snippet', id=video_id).execute().get('items', [])
    return items[0]['snippet'] if items else None


def publish(youtube, video_id, snippet, description):
    keep = {k: snippet[k] for k in ('title', 'categoryId', 'tags', 'defaultLanguage', 'defaultAudioLanguage')
            if k in snippet}
    youtube.videos().update(part='snippet', body={
        'id': video_id, 'snippet': dict(keep, description=description)}).execute()


def check_video(youtube, video_id, key, overdue, dry_run, updater):
    """Check one service. Returns its state entry, or None to try again next run."""
    label = key
    snippet = fetch_video(youtube, video_id)
    if not snippet:
        return {'service': key, 'result': 'the video is gone'}
    description = snippet['description']
    if len(chapters(description)) < 3:
        print('  The description has no timestamps yet.')
        if not overdue:
            return None
        text_problem(f'The {label} service video has no timestamps, so there was nothing to check.')
        return {'service': key, 'result': 'no timestamps'}

    with tempfile.TemporaryDirectory() as folder:
        words = fetch_captions(video_id, folder)
        if not words:
            print('  YouTube has not captioned it yet.')
            if not overdue:
                return None
            text_problem(f'The {label} service video has no YouTube captions, so its timestamps '
                                'were not checked.')
            return {'service': key, 'result': 'no captions'}
        quiet = quiet_gaps(fetch_levels(video_id, folder))

    # A sermon that opens another item (sermon.json) starts at that item's time, and the
    # program's words for the item (the Communion liturgy) come only after it.
    trusted = (service_keys.read_sermon(key) or {}).get('starts_at')
    try:
        new, changed, unsure, problem = check(description, words, quiet, fetch_program(key), trusted=trusted)
    except (requests.RequestException, ValueError, KeyError, IndexError) as e:
        print(f'  The check failed: {type(e).__name__}: {str(e)[:300]}')
        if not overdue:
            return None
        text_problem(f'The timestamps on the {label} service video could not be checked.')
        return {'service': key, 'result': 'failed'}

    for old, time, name in changed:
        print(f'  {stamp(old)} -> {stamp(time)}  {name}')
    for old, name in unsure:
        print(f'  {stamp(old)} left, could not be checked:  {name}')
    if dry_run:
        print(f'  Dry run: {len(changed)} would change' + (f', but {problem}' if problem else '') + '.')
        return None
    if problem:
        text_problem(f'The timestamps on the {label} service video look wrong but were NOT changed: '
                            f'{problem}. Please check them on YouTube.')
        return {'service': key, 'result': f'left alone: {problem}'}

    entry = {'service': key, 'result': 'corrected' if changed else 'fine',
             'changed': [[stamp(a), stamp(b), name] for a, b, name in changed],
             'unsure': [[stamp(a), name] for a, name in unsure]}
    if changed:
        if fetch_video(youtube, video_id)['description'] != description:
            print('  The description was edited while this ran; trying again next time.')
            return None
        publish(youtube, video_id, snippet, new)
        save_timings(key, chapters(new))
        print('  Updated the YouTube description.')
        # The updater would otherwise see new timings and send the generated text again.
        entry['description_hash'] = updater.content_hash(service_keys.description_for(key))
        if unsure:
            text_problem(f'Corrected {len(changed)} timestamps on the {label} service video. Could not '
                                'check: ' + '; '.join(f'{stamp(t)} {name}' for t, name in unsure[:6]) + '.')
    return entry


def main():
    dry_run = '--dry-run' in sys.argv
    import update_youtube_stream as updater
    youtube = updater.get_youtube_service()
    if not youtube:
        sys.exit(1)
    state, now = load_state(), datetime.datetime.now(datetime.timezone.utc)
    streams = updater.get_upcoming_streams(youtube)
    only = os.environ.get('VIDEO_ID', '').strip()
    if only:
        todo = [(s, updater.stream_service(s)[0], None) for s in streams if s['id'] == only]
        if not todo or not todo[0][1]:
            sys.exit(f'{only} is not a service stream in the worship playlist.')
    else:
        todo = due(streams, state, now, updater)
    print(f'{len(todo)} service(s) to check.')
    for stream, key, end in todo:
        print(f"{key}: {stream['title']} ({stream['id']})")
        entry = check_video(youtube, stream['id'], key, end is not None and now - end > GIVE_UP, dry_run, updater)
        if entry and not dry_run:
            state[stream['id']] = dict(entry, checked=now.date().isoformat())
            save_state(state)


if __name__ == '__main__':
    main()
