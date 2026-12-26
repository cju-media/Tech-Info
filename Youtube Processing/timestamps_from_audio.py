"""Work out a service's chapter times from the recording alone, when nobody pressed them.

The timestamps are normally pressed in the booth (osc_server.js) and corrected afterwards
by check_timestamps.py. This is the backup for a service where they weren't:

1. Gemini listens to the whole recording through its YouTube link, CHUNK_SECONDS at a time
   (nothing is downloaded, so YouTube can't refuse it), and logs what it hears, and when.
2. One text request matches the planned items (the service's chapters.txt) to that log.
3. Each item is listened for again, on its own, in a short clip that says nothing about the
   first answer. Only a time both listens agree on counts as found. The rest are marked
   for a person to check.

If the sound is missing or silent there is nothing to match: it says so and stops.

    timestamps_from_audio.py --service 2026-12-27             print the times, change nothing
    timestamps_from_audio.py --service 2026-12-27 --publish   also put them on YouTube, if the
                                                              description has no times yet
"""
import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_timestamps as ct  # noqa: E402
from check_timestamps import service_keys  # noqa: E402

CHUNK_SECONDS = 10 * 60  # asked about a whole service at once, Gemini puts times minutes off
OVERLAP_SECONDS = 30
WORKERS = 8
# The second listen: this much before the first answer (varied, so that the answer isn't
# always at the same place in the clip) and after it.
BEFORE_SECONDS = (40, 55, 70)
AFTER_SECONDS = 50
AGREE_SECONDS = 6
# More of the service without sound than this, and the audio has failed.
SILENT_SHARE = 0.25
# A silence at least this long is worth a look even when the rest is fine.
LONG_SILENCE_SECONDS = 120
# YouTube ignores all the chapters if two are closer than this.
MIN_CHAPTER_SECONDS = 10

LISTEN_PROMPT = """This is a part of a recorded church service. Listen to all of it and log what you \
HEAR, in order, from the first second to the last, with no gaps. Ignore the picture.

Start a new entry whenever something new starts: another person speaks, a prayer or reading or \
announcement begins, a piece of music starts, one piece ends and the next begins (even on the same \
instrument with only a short pause), singing joins, applause, silence.

For each entry give:
- "start": when it begins, measured from the beginning of this clip, as "MM:SS"
- "kind": "speech", "singing", "instrumental", "applause", or "silence" (no sound, or nothing you can make out)
- "what": in at most 15 words, what it is. For music name the instrument, and the piece if you recognise \
it. For speech what it is for (welcome, prayer, scripture, sermon, announcements...).
- "words": the first 6 to 10 words spoken or sung, exactly; "" if there are none

Report only what you really hear. If there is no sound, say "silence"; never fill in what a service usually has.
Respond with ONLY compact JSON: {"entries": [{"start": "00:00", "kind": "instrumental", "what": "...", "words": ""}]}"""

MATCH_PROMPT = """You are given, for a recorded church service: the list of planned items in order, the \
printed program, and a timed log of what is heard in the recording. For each item find the log entry \
where it begins.

- Speech (welcome, prayers, sermon): its first words. "Prayers, Readings, Meditations" begins at the first \
prayer or reading after the item before it. A sermon begins with the preacher's first words.
- Music: when its introduction starts to play, not when the singing starts. Announcing a hymn is not the hymn.
- A run of prelude pieces: use the names in the log, what you know of each piece's character and usual \
length, and the pauses between pieces. All of them are normally played, in order, before the welcome.
- "Announcements" is whatever the recording opens with: 0:00:00.
- "Postroll Chat": when the postlude has ended and the applause or talk begins.
- Two neighbours can swap, and an item can be left out on the day.
- Never guess. An item you can't place gets start null.

Give for each item "n", "start" (copied from the log) and "sure" (true or false).
Respond with ONLY compact JSON: {"items": [{"n": 1, "start": "0:00:00", "sure": true}]}

ITEMS
%s

PROGRAM
%s

LOG
%s
"""

AGAIN_PROMPT = """This is a short clip from a recorded church service. Somewhere in it, this may begin: %s
%s
Give the time it begins, measured from the beginning of this clip, as "MM:SS". %s If it doesn't begin in \
this clip, or you hear no sound, use null.
Respond with ONLY compact JSON: {"time": "00:42", "heard": "what you hear just before and just after that, in at most 20 words"}"""


class Tokens:
    used = {'in': 0, 'out': 0}

    @classmethod
    def add(cls, usage):
        cls.used['in'] += usage.get('promptTokenCount', 0)
        cls.used['out'] += usage.get('candidatesTokenCount', 0) + usage.get('thoughtsTokenCount', 0)


class AudioProblem(Exception):
    """The recording can't be listened to, or there is no sound on it."""


def ask(parts, tries=4):
    """Gemini's JSON reply."""
    body = {'contents': [{'parts': parts}],
            'generationConfig': {'temperature': 0, 'responseMimeType': 'application/json',
                                 'mediaResolution': 'MEDIA_RESOLUTION_LOW'}}
    for attempt in range(1, tries + 1):
        try:
            response = requests.post(ct.GEMINI_URL, headers={'x-goog-api-key': os.environ['GEMINI_API_KEY']},
                                     json=body, timeout=400)
            if response.status_code in (400, 403, 404):
                raise AudioProblem(f'Gemini could not open it ({response.status_code}: {response.text[:200]})')
            response.raise_for_status()
            reply = response.json()
            Tokens.add(reply.get('usageMetadata', {}))
            text = ''.join(p.get('text', '') for p in reply['candidates'][0]['content']['parts']
                           if not p.get('thought'))
            return json.loads(re.sub(r'^```(?:json)?|```$', '', text.strip(), flags=re.M))
        except (requests.RequestException, ValueError, KeyError, IndexError) as e:
            if attempt == tries:
                raise ValueError(f'Gemini gave no usable answer: {type(e).__name__}: {str(e)[:200]}') from e
            time.sleep(15 * attempt)


def clip(video_id, start, end):
    """A stretch of the recording. One picture every 20 seconds: only the sound matters."""
    return {'file_data': {'file_uri': f'https://www.youtube.com/watch?v={video_id}'},
            'video_metadata': {'fps': 0.05, 'start_offset': f'{int(start)}s', 'end_offset': f'{int(end)}s'}}


# ---------------------------------------------------------------- the first listen

def windows(duration):
    return [(a, min(a + CHUNK_SECONDS + OVERLAP_SECONDS, duration)) for a in range(0, int(duration), CHUNK_SECONDS)
            if duration - a > OVERLAP_SECONDS or a == 0]


def read_entries(reply, start, end):
    """[(seconds, kind, what, words)] of one piece, in the recording's own time."""
    entries = []
    for row in reply['entries']:
        at = start + ct.seconds(row['start'])
        if at < end:
            entries.append((at, row.get('kind') or '', row.get('what') or '', row.get('words') or ''))
    if not entries:
        raise ValueError('an empty log')
    return sorted(entries)


def join(pieces):
    """One log from the overlapping pieces: each piece speaks for its own CHUNK_SECONDS.
    Its first entry is only the middle of something the one before already has, unless the
    kind of sound is different."""
    log = []
    for (start, _), entries in pieces:
        for i, entry in enumerate(e for e in entries if e[0] < start + CHUNK_SECONDS):
            if i == 0 and log and entry[0] - start < 3 and entry[1] == log[-1][1]:
                continue
            log.append(entry)
    return log


def listen(video_id, duration, asker=ask):
    def one(window):
        for attempt in (1, 2):
            try:
                return window, read_entries(asker([clip(video_id, *window), {'text': LISTEN_PROMPT}]), *window)
            except (KeyError, TypeError, ValueError):
                if attempt == 2:
                    raise
    with ThreadPoolExecutor(WORKERS) as pool:
        return join(list(pool.map(one, windows(duration))))


def silences(log, duration):
    """[(start, end)] of the stretches logged as silence."""
    ends = [entry[0] for entry in log[1:]] + [duration]
    return [(entry[0], end) for entry, end in zip(log, ends) if entry[1] == 'silence' and end > entry[0]]


def check_sound(log, duration):
    """Notes about long silences. AudioProblem if too much of it is silent."""
    quiet = silences(log, duration)
    share = sum(b - a for a, b in quiet) / duration
    if share > SILENT_SHARE:
        raise AudioProblem(f'{share:.0%} of the recording has no sound')
    return [f'no sound from {ct.stamp(a)} to {ct.stamp(b)}' for a, b in quiet if b - a >= LONG_SILENCE_SECONDS]


# ---------------------------------------------------------------- matching

def match(names, log, program, asker=ask):
    """{item number: (seconds, sure)}"""
    items = '\n'.join(f'{n}. {name}' for n, name in enumerate(names, 1))
    lines = '\n'.join(f'{ct.stamp(at)} [{kind}] {what}' + (f' "{words}"' if words else '')
                      for at, kind, what, words in log)
    reply = asker([{'text': MATCH_PROMPT % (items, program or '(not available)', lines)}])
    return {int(row['n']): (ct.seconds(row['start']), bool(row.get('sure')))
            for row in reply['items'] if row.get('start') is not None}


def listen_again(video_id, name, around, n, duration, asker=ask):
    """When the item begins, heard in a short clip around the first answer, or None."""
    start = max(around - BEFORE_SECONDS[n % len(BEFORE_SECONDS)], 0)
    if ct.is_spoken(name):
        hint, rule = 'It is spoken.', 'That is the first word of it.'
    elif name.startswith('Postroll'):
        hint, rule = 'It is the applause or talk after the closing music ends.', 'That is when the music has ended.'
    else:
        hint = 'It is music. Another piece of music, or someone speaking, may come before it.'
        rule = 'That is the first note of its introduction, not when singing starts.'
    reply = asker([clip(video_id, start, min(around + AFTER_SECONDS, duration)),
                   {'text': AGAIN_PROMPT % (name, hint, rule)}])
    try:
        return start + ct.seconds(reply['time']) if reply.get('time') else None
    except (AttributeError, ValueError):
        return None


def settle(names, first, second):
    """[(seconds or None, name, why it needs a person or None)], in the planned order."""
    out = []
    for n, name in enumerate(names, 1):
        if n == 1 and name.startswith('Announcements'):
            out.append((0, name, None))
        elif n not in first:
            out.append((None, name, 'not heard'))
        else:
            at, sure = first[n]
            again = second.get(n)
            if again is None:
                out.append((at, name, 'not heard the second time'))
            elif abs(again - at) > AGREE_SECONDS:
                out.append((at, name, f'the second listen says {ct.stamp(again)}'))
            else:
                out.append((again, name, None if sure else 'may be a different piece'))
    # Out of order, or on top of one another: one of the two is wrong.
    placed = [i for i, row in enumerate(out) if row[0] is not None]
    for i, j in zip(placed, placed[1:]):
        if out[j][0] - out[i][0] < MIN_CHAPTER_SECONDS:
            for k in (i, j):
                if k and not out[k][2]:
                    out[k] = (out[k][0], out[k][1], 'out of order or too close to its neighbour')
    return out


def find_times(video_id, names, duration, program, asker=ask):
    """(rows as settle() gives them, notes, log). AudioProblem if there is no usable sound."""
    log = listen(video_id, duration, asker)
    notes = check_sound(log, duration)
    first = match(names, log, program, asker)
    todo = [n for n in first if n != 1 and n <= len(names)]
    with ThreadPoolExecutor(WORKERS) as pool:
        again = pool.map(lambda n: listen_again(video_id, names[n - 1], first[n][0], n, duration, asker), todo)
        second = dict(zip(todo, again))
    return settle(names, first, second), notes, log


# ---------------------------------------------------------------- one service

def chapter_text(rows):
    """The lines for the description: every item with a time, in time order."""
    timed = sorted(((at, name) for at, name, _ in rows if at is not None), key=lambda c: c[0])
    kept = []
    for at, name in timed:
        if not kept or at - kept[-1][0] >= MIN_CHAPTER_SECONDS:
            kept.append((int(at), name))
    return kept


def why_not_publish(rows, description):
    if len(ct.chapters(description)) >= 3:
        return 'the description already has times'
    doubtful = [name for _, name, why in rows if why]
    if len(doubtful) > len(rows) / 3:
        return f'{len(doubtful)} of {len(rows)} items need checking'
    return None


def iso_seconds(text):
    m = re.fullmatch(r'P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?', text or '')
    d, h, mi, s = (int(g or 0) for g in m.groups()) if m else (0, 0, 0, 0)
    return d * 86400 + h * 3600 + mi * 60 + s


def show(rows):
    for at, name, why in rows:
        print(f"  {ct.stamp(at) if at is not None else '  ?  '}  {name}" + (f'   <- CHECK: {why}' if why else ''))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--service', required=True)
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    key = args.service
    video_id = (service_keys.read_stream(key) or {}).get('video_id')
    names = [n.strip() for n in service_keys.read_text(
        os.path.join(service_keys.service_dir(key), 'chapters.txt')).split('\n') if n.strip()]
    if not video_id or not names:
        sys.exit(f'{key} has no recorded stream or no chapters.txt.')

    import update_youtube_stream as updater
    youtube = updater.get_youtube_service()
    if not youtube:
        sys.exit(1)
    items = youtube.videos().list(part='snippet,contentDetails', id=video_id).execute().get('items', [])
    duration = iso_seconds(items[0]['contentDetails'].get('duration')) if items else 0
    if duration < 600 or items[0]['snippet'].get('liveBroadcastContent') != 'none':
        sys.exit('The recording is not ready: the stream has not ended, or YouTube is still processing it.')
    snippet = items[0]['snippet']

    try:
        rows, notes, _ = find_times(video_id, names, duration, ct.fetch_program(key))
    except (AudioProblem, ValueError) as e:
        ct.text_problem(f'Could not work out the {key} timestamps from the audio: {e}. Nothing was changed.')
        sys.exit(1)
    print(f'{key} ({video_id}), {ct.stamp(duration)} long:')
    show(rows)
    for note in notes:
        print(f'  NOTE: {note}')
    print(f"  Gemini tokens: {Tokens.used['in']} in, {Tokens.used['out']} out")
    if not args.publish:
        return
    problem = why_not_publish(rows, snippet['description'])
    if problem:
        ct.text_problem(f'The {key} timestamps from the audio were NOT put on YouTube: {problem}.')
        sys.exit(1)
    new = chapter_text(rows)
    lines = '\n'.join(f'{ct.stamp(t) if t else "00:00"} {name}' for t, name in new)
    ct.publish(youtube, video_id, snippet, snippet['description'].rstrip() + '\n\n' + lines)
    with open(os.path.join(service_keys.service_dir(key), 'timings.txt'), 'w', encoding='utf-8') as f:
        f.write(lines + '\n')
    check = [name for _, name, why in rows if why]
    print(f'  Published {len(new)} times.')
    if check or notes:
        ct.text_problem(f'The {key} timestamps on YouTube came from the audio. Please check: '
                        + '; '.join(check[:8] + notes) + '.')


if __name__ == '__main__':
    main()
