"""Work out a service's chapter times from the recording alone, when nobody pressed them.

The timestamps are normally pressed in the booth (osc_server.js) and corrected afterwards
by check_timestamps.py. This is the backup for a service where they weren't. It tries, in
this order:

1. YouTube's captions and the recording's volume (free), matched to the planned items (the
   service's chapters.txt) by one text-only Gemini request. Each time has to be backed up
   by the captions' words at that moment, or by a quiet gap that ends there.
   If YouTube refuses the captions, they come through its API instead.
2. With --listen, if YouTube refuses the captions or the audio: Gemini listens to the recording through its YouTube link,
   CHUNK_SECONDS at a time, then listens for each item again in a short clip that says
   nothing about the first answer. Only a time both listens agree on counts as found.
   This costs several times more.
3. If Gemini refuses (its monthly spending cap, say): the timed words and quiet gaps are
   printed, so that a person can match them.

Items without that backing are marked CHECK. If the sound is missing or silent there is
nothing to match: it says so and stops.

    timestamps_from_audio.py --service 2026-12-27             print the times, change nothing
    timestamps_from_audio.py --service 2026-12-27 --publish   also put them on YouTube, if the
                                                              description has no times yet
"""
import argparse
import json
import os
import re
import sys
import tempfile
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
# Quieter than this (dB) is no sound at all: a room, even an empty one, is louder.
DEAD_DB = -65
# Matching music (see backed_times): gaps this close together are one pause; how much longer
# the pauses between pieces must be than those inside them; how far back to look for the
# talk before a piece; and how soon after it the hush before the music begins.
SAME_PAUSE_SECONDS = 9
CLEAR_SECONDS = 5
LOOK_BACK_SECONDS = 90
HUSH_SECONDS = 5
_MUSIC = re.compile(r'Hymn|Carol|Musical|Anthem|Introit|Offertory|Choral|Prelude|Postlude|Postroll', re.I)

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


class GeminiRefused(Exception):
    """Gemini won't answer, and trying again won't help."""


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
            if response.status_code == 402 or 'spending cap' in response.text:
                raise GeminiRefused('Gemini has reached its monthly spending cap, or needs a payment')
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


def rows_of(reply, key):
    """The list under key. Gemini sometimes sends the list alone."""
    rows = reply if isinstance(reply, list) else reply[key]
    return [row for row in rows if isinstance(row, dict)]


def recording_time(at, start, end):
    """A time Gemini gave for a clip, in the recording's own time. It is asked to count from
    the start of the clip, but sometimes counts from the start of the recording."""
    return at if start and start - 5 <= at and at > end - start else start + at


def read_entries(reply, start, end):
    """[(seconds, kind, what, words)] of one piece, in the recording's own time."""
    entries = []
    rows = rows_of(reply, 'entries')
    times = [ct.seconds(row['start']) for row in rows]
    # The first entry is at 0:00 unless it counts from the start of the recording.
    whole = bool(start and times and min(times) >= start - 5)
    for given, row in zip(times, rows):
        at = given if whole else start + given
        if at < end:
            entries.append((at, row.get('kind') or '', row.get('what') or '', row.get('words') or ''))
    if not entries:
        raise ValueError(f'an empty log for {ct.stamp(start)}-{ct.stamp(end)}: {str(reply)[:200]}')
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


def dead_stretches(levels, step=ct.LEVEL_STEP_SECONDS):
    """[(start, end)] of the stretches with no sound at all, from the measured volume."""
    found, start = [], None
    for i, level in enumerate(levels + [0]):
        if level < DEAD_DB and i < len(levels):
            start = i if start is None else start
        elif start is not None:
            if (i - start) * step >= MIN_CHAPTER_SECONDS:
                found.append((start * step, i * step))
            start = None
    return found


def check_sound(quiet, duration):
    """Notes about long silences. AudioProblem if too much of it is silent."""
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
            for row in rows_of(reply, 'items') if row.get('start') is not None}


def listen_again(video_id, name, around, n, duration, asker=ask):
    """When the item begins, heard in a short clip around the first answer, or None."""
    start = int(max(around - BEFORE_SECONDS[n % len(BEFORE_SECONDS)], 0))
    end = min(around + AFTER_SECONDS, duration)
    if ct.is_spoken(name):
        hint, rule = 'It is spoken.', 'That is the first word of it.'
    elif name.startswith('Postroll'):
        hint, rule = 'It is the applause or talk after the closing music ends.', 'That is when the music has ended.'
    else:
        hint = 'It is music. Another piece of music, or someone speaking, may come before it.'
        rule = 'That is the first note of its introduction, not when singing starts.'
    reply = asker([clip(video_id, start, end),
                   {'text': AGAIN_PROMPT % (name, hint, rule)}])
    if isinstance(reply, list):
        reply = reply[0] if reply else {}
    try:
        return recording_time(ct.seconds(reply['time']), start, end) if reply.get('time') else None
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
    return in_order(out)


def in_order(rows):
    """rows, with any two that are out of order or on top of one another marked: one is wrong."""
    out = list(rows)
    placed = [i for i, row in enumerate(out) if row[0] is not None]
    for i, j in zip(placed, placed[1:]):
        if out[j][0] - out[i][0] < MIN_CHAPTER_SECONDS:
            for k in (i, j):
                if not (out[k][2] or out[k][1].startswith('Announcements')):
                    out[k] = (out[k][0], out[k][1], 'out of order or too close to its neighbour')
    return out


def find_times(video_id, names, duration, program, asker=ask):
    """(rows as settle() gives them, notes, log). AudioProblem if there is no usable sound."""
    log = listen(video_id, duration, asker)
    notes = check_sound(silences(log, duration), duration)
    first = match(names, log, program, asker)
    todo = [n for n in first if n != 1 and n <= len(names)]
    with ThreadPoolExecutor(WORKERS) as pool:
        again = pool.map(lambda n: listen_again(video_id, names[n - 1], first[n][0], n, duration, asker), todo)
        second = dict(zip(todo, again))
    # Gemini makes up words for a silent recording, but not the same ones twice.
    agree = [n for n in todo if second[n] is not None and abs(second[n] - first[n][0]) <= AGREE_SECONDS]
    if len(agree) < len(todo) / 2:
        raise AudioProblem(f'listening twice agreed on only {len(agree)} of {len(todo)} items, '
                           'so the sound may be missing or very poor')
    return settle(names, first, second), notes, log


# ---------------------------------------------------------------- captions and volume

def is_music(name, basis):
    """A quiet gap only shows that something starts there, not which piece it is, so music
    needs more proof than speech. An item that isn't named as either goes by its answer."""
    return not ct.is_spoken(name) and (basis != 'words' or bool(_MUSIC.search(name)))


def breaks(quiet, start, end):
    """[(total quiet, when the sound returns)] of the pauses between two times. Two gaps with a
    cough or a creak between them are one pause (more are a very soft piece); the music
    starts after its longer part."""
    groups = []
    for a, b in quiet:
        if start <= a and b < end - ct.BEFORE_SPEECH_SECONDS:
            if groups and len(groups[-1]) == 1 and a - groups[-1][-1][1] <= SAME_PAUSE_SECONDS:
                groups[-1].append((a, b))
            else:
                groups.append([(a, b)])
    return [(sum(b - a for a, b in g), max(g, key=lambda gap: (round((gap[1] - gap[0]) / 2), gap[1]))[1])
            for g in groups]


def prelude_starts(count, end, quiet):
    """(starts, whether they are certain) of the pieces played before the welcome: after the
    count longest pauses. Certain only if those are all long, and clearly longer than all the
    others: one pause too few or too many moves every piece after it."""
    ranked = sorted(breaks(quiet, MIN_CHAPTER_SECONDS, end), reverse=True)
    if len(ranked) < count:
        return [], False
    shortest, longest_left = ranked[count - 1][0], ranked[count][0] if len(ranked) > count else 0
    clear = shortest >= ct.LONG_QUIET_SECONDS and shortest - longest_left >= CLEAR_SECONDS
    return sorted(at for _, at in ranked[:count]), clear


def after_the_talk(at, words, quiet):
    """When music heard at a time really began: once the talking before it stopped, or once
    the hush right after that ended. Its soft start is easily missed. None if there was no
    talking shortly before."""
    talk = [t for t, w in words if not ct.is_sound(w) and at - LOOK_BACK_SECONDS <= t < at]
    # A stray word is a caption of the singing, not talk.
    talk = [t for t in talk if sum(t - 10 <= u <= t for u in talk) >= 3]
    if not talk:
        return None
    stop = max(talk)
    hush = [b for a, b in quiet if stop - 3 <= a <= stop + HUSH_SECONDS and b <= at + 1]
    return hush[0] if hush else stop + 1


def backed_times(names, answers, words, quiet):
    """Rows like settle()'s from the answers to check_timestamps.PROMPT. A spoken item counts
    if its words are in the captions at that time. Music counts only if a second way of
    finding it, without Gemini, comes to the same time."""
    rows = []
    for n, name in enumerate(names, 1):
        answer = answers.get(n)
        at = ct.back_up(answer, words, quiet) if answer else None
        if n == 1 and name.startswith('Announcements'):
            rows.append((0, name, None))
        elif not answer:
            rows.append((None, name, 'not heard'))
        elif at is None:
            rows.append((answer[0], name, 'no words or quiet gap at that time'))
        elif not is_music(name, answer[1]):
            rows.append((at, name, None))
        else:
            began = after_the_talk(at, words, quiet)
            if began is None:
                rows.append((at, name, 'music with no talk before it'))
            else:
                rows.append((began, name, None if abs(began - at) <= AGREE_SECONDS else
                             f'it could also be {ct.stamp(at)}'))
    welcome = next((i for i, (at, name, _) in enumerate(rows) if i and at and not is_music(
        name, answers.get(i + 1, (0, '', ''))[1])), None)
    if welcome and welcome > 1:
        starts, clear = prelude_starts(welcome - 1, rows[welcome][0], quiet)
        for i in range(1, welcome):
            why = None if clear else 'the pauses do not show which piece is which'
            rows[i] = (starts[i - 1] if starts else rows[i][0], names[i], why)
    return in_order(rows)


def fill_in(rows, words):
    """Items still without a time get the start of the longest stretch without talking
    between the items around them (a hymn begins as its announcement ends): an estimate."""
    out, i = list(rows), 0
    while i < len(out):
        group = []
        while i + len(group) < len(out) and out[i + len(group)][0] is None:
            group.append(i + len(group))
        after = i + len(group)
        if group and i and after < len(out):
            starts = ct.where_talk_stops(len(group), out[i - 1][0] + MIN_CHAPTER_SECONDS, out[after][0], words)
            for k, at in zip(group, starts):
                out[k] = (at, out[k][1], 'an estimate, from where the talking stops')
        i = after + 1
    return out


def srt_words(text):
    """[(seconds, word)] from SRT captions, each line's words spread up to the next line."""
    lines = []
    for block in re.split(r'\n\s*\n', text.replace('\r', '')):
        m = re.search(r'(\d+):(\d+):(\d+)[,.](\d+) --> (\d+):(\d+):(\d+)[,.](\d+)\s*\n(.*)', block, re.S)
        if m:
            t = [int(g) for g in m.groups()[:8]]
            lines.append((t[0] * 3600 + t[1] * 60 + t[2] + t[3] / 1000,
                          t[4] * 3600 + t[5] * 60 + t[6] + t[7] / 1000, m.group(9).split()))
    words = []
    for i, (start, end, said) in enumerate(lines):
        if i + 1 < len(lines):
            end = min(end, lines[i + 1][0])
        words += [(start + max(end - start, 0) * k / len(said), w) for k, w in enumerate(said)]
    return words


def captions_from_api(youtube, video_id):
    """The channel's own captions through the YouTube API, for when YouTube refuses the
    download (it asks Studio Mini to sign in now and then). Uses 250 of the day's 10,000
    units, so never during a service. [] if there are none."""
    try:
        tracks = youtube.captions().list(part='snippet', videoId=video_id).execute().get('items', [])
        tracks = [t for t in tracks if t['snippet'].get('language', '').startswith('en')]
        if not tracks:
            return []
        track = min(tracks, key=lambda t: t['snippet'].get('trackKind', '').lower() != 'asr')
        text = youtube.captions().download(id=track['id'], tfmt='srt').execute()
        return srt_words(text.decode('utf-8') if isinstance(text, bytes) else text)
    except Exception as e:  # the API client raises many kinds
        print(f'  Captions from the API: {type(e).__name__}: {str(e)[:200]}')
        return []


def times_from_captions(names, words, quiet, program, asker=ask):
    items = '\n'.join(f'{n}. {name}' for n, name in enumerate(names, 1))
    reply = asker([{'text': ct.PROMPT % (items, program or '(not available)', ct.transcript(words, quiet))}])
    # "Heat." is what YouTube's captions make of music without words.
    talk = [(t, w) for t, w in words if ct.plain(w) != 'heat']
    return fill_in(backed_times(names, ct.parse_answers(json.dumps({'items': rows_of(reply, 'items')})), talk, quiet), talk)


def work_out(video_id, names, duration, program, may_listen=False, youtube=None):
    """(rows, notes). Raises AudioProblem, GeminiRefused or ValueError if it can't."""
    with tempfile.TemporaryDirectory() as folder:
        words = ct.fetch_captions(video_id, folder) or []
        levels = ct.fetch_levels(video_id, folder)
    notes = check_sound(dead_stretches(levels), len(levels) * ct.LEVEL_STEP_SECONDS) if levels else []
    if not levels:
        notes.append('YouTube refused the audio download, so the volume was not measured')
    if may_listen and not (words and levels):
        rows, more, _ = find_times(video_id, names, duration, program)
        return rows, notes + more
    if not words and youtube:
        words = captions_from_api(youtube, video_id)
    if not words:
        raise AudioProblem('YouTube has no captions for it yet (they take 2 to 14 hours, and some '
                           'recordings never get any)')
    quiet = ct.quiet_gaps(levels)
    try:
        return times_from_captions(names, words, quiet, program), notes
    except (GeminiRefused, ValueError):
        print('What was heard, to match by hand:\n' + ct.transcript(words, quiet))
        raise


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
    parser.add_argument('--listen', action='store_true',
                        help='if YouTube refuses the captions or the audio, let Gemini listen to it')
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
        rows, notes = work_out(video_id, names, duration, ct.fetch_program(key), args.listen, youtube)
    except (AudioProblem, GeminiRefused, ValueError) as e:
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
