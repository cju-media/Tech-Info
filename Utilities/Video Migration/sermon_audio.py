"""Cut the sermon out of the livestream's audio and render it over a still image.

The Sunday livestream is downloaded audio-only, the sermon span is read from
the service's archived timings.txt (written by Youtube Processing/osc_server.js,
whose timing offset already lines the elapsed times up with the broadcast), and
ffmpeg turns that span plus the thumbnail into an mp4 for migrate_videos.py to
upload.
"""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

import requests

# Seconds trimmed off / added to the span read from timings.txt. The timings
# are placed by hand as each section starts, so they sit a beat late; widen
# these if a sermon is clipped, tighten them if the neighbours leak in.
START_PAD_SECONDS = 0
END_PAD_SECONDS = 0

# Degraded-but-published conditions from the latest cut_sermon call, worded to
# follow "the video uploaded, but ..." in the text migrate_videos.py sends.
NOTES = []

# Where the latest cut_sermon call got its times: 'description', 'timings' or
# 'audio'. 'private' is True when a person must check the cut before the public sees
# it: it was found by listening, or listening disagreed with the timestamps.
RESULT = {'source': None, 'private': False}

FADE_IN_SECONDS = 1
FADE_OUT_SECONDS = 2

# The next timing lands a little after the sermon actually ends, leaving dead
# air at the tail. Silence of at least SILENCE_MIN_SECONDS that runs to the end
# of the span is cut, keeping SILENCE_TAIL_PAD_SECONDS of it so the last word
# can ring out. SILENCE_NOISE_DB is the level counted as silent: raise it
# (e.g. -35) if room noise keeps the tail from being detected, lower it if
# quiet speech gets clipped.
SILENCE_NOISE_DB = -40
SILENCE_MIN_SECONDS = 10
SILENCE_TAIL_PAD_SECONDS = 1.5

# The next timing is placed when the next item starts, after a transition, so
# the span ends in a minute or so of organ music. Gemini lists where human
# speech occurs in the last SPEECH_WINDOW_SECONDS of the span; if the final
# NO_SPEECH_SECONDS hold none, the sermon is cut SPEECH_TAIL_PAD_SECONDS after
# the last word. Speech after that gap (up to MAX_SPEECH_AFTER_GAP_SECONDS in all)
# is the next item starting right at the timing, e.g. the prayer leader's first
# words, not more sermon. Without GEMINI_API_KEY (or if the call fails) the span is left
# as the timings give it.
GEMINI_MODEL = 'gemini-3.5-flash'
SPEECH_WINDOW_SECONDS = 5 * 60
NO_SPEECH_SECONDS = 10
SPEECH_TAIL_PAD_SECONDS = 2
MAX_SPEECH_AFTER_GAP_SECONDS = 30

# A span outside this range means the timings or the offset are off, and
# publishing the cut would put a wrong video on a public channel.
MIN_SERMON_SECONDS = 3 * 60
MAX_SERMON_SECONDS = 75 * 60

# Finding the sermon by ear, when neither the description nor timings.txt has a
# usable Sermon line. Gemini labels the service in pieces of CHUNK_SECONDS (asked
# about two hours at once, it puts times many minutes off), and sermon stretches
# less than SERMON_GAP_SECONDS apart are joined. Then a clip of
# BOUNDARY_WINDOW_SECONDS either side of each end places it exactly.
CHUNK_SECONDS = 10 * 60
CHUNK_WORKERS = 4
SERMON_GAP_SECONDS = 90
BOUNDARY_WINDOW_SECONDS = 3 * 60
CLIP_EDGE_SECONDS = 2

# Checking a cut made from the timestamps (see cut_problem). It may start up to
# START_EARLY_SECONDS before the preacher's first words and run on up to
# END_LATE_SECONDS after the last ones, but may lose no more than CLIPPED_SECONDS at
# either end (Gemini's times are a few seconds off), and at least SERMON_SHARE of it
# must be preaching.
START_EARLY_SECONDS = 30
END_LATE_SECONDS = 30
CLIPPED_SECONDS = 8
SERMON_SHARE = 0.6

# For a recording whose timestamps are only near the mark (see settle_edges): room left
# around the words Gemini hears, and how early or late an edge may be before it is moved in.
EDGE_PAD_SECONDS = 2
EDGE_LOOSE_SECONDS = 15
# An edge moved by more than this is mentioned in the text.
MENTION_MOVE_SECONDS = 20
GEMINI_BASE = 'https://generativelanguage.googleapis.com'

_TIMING_LINE = re.compile(r'^\s*((?:\d+:)?\d{1,2}:\d{2})\s+(.*\S)\s*$')
_SERMON_ITEM = re.compile(r'^Sermon\b', re.IGNORECASE)


def parse_timestamp(text):
    """'56:01' or '1:09:25' as seconds."""
    seconds = 0
    for part in text.split(':'):
        seconds = seconds * 60 + int(part)
    return seconds


def find_sermon_span(timings_text):
    """(start, end, item) in seconds for the Sermon line of a timings.txt.

    end is the next timing's start, or None when the sermon is the last line
    (the caller then runs to the end of the audio). Returns None if there is
    no Sermon line.
    """
    entries = []
    for line in timings_text.splitlines():
        match = _TIMING_LINE.match(line)
        if match:
            entries.append((parse_timestamp(match.group(1)), match.group(2)))

    for index, (start, item) in enumerate(entries):
        if _SERMON_ITEM.match(item):
            end = entries[index + 1][0] if index + 1 < len(entries) else None
            return start, end, item
    return None


def as_sermon(text, starts_at):
    """The chapters, with the first one that begins with starts_at named as the sermon."""
    return re.sub(rf'^(\s*[\d:]+\s+)(?={re.escape(starts_at)}\b)', r'\1Sermon - ',
                  text or '', count=1, flags=re.I | re.M)


def apply_pads(start, end):
    start = start + START_PAD_SECONDS
    return start, (end + END_PAD_SECONDS if end is not None else None)


def check_span(start, end):
    """Raise ValueError unless the span looks like a sermon."""
    if end is None:
        raise ValueError("Sermon span has no end")
    length = end - start
    if not (MIN_SERMON_SECONDS <= length <= MAX_SERMON_SECONDS):
        raise ValueError(
            f"Sermon span {start}s-{end}s is {length / 60:.1f} minutes, outside the "
            f"expected {MIN_SERMON_SECONDS // 60}-{MAX_SERMON_SECONDS // 60} minute range"
        )


DOWNLOAD_TIMEOUT_SECONDS = 30 * 60


def download_stream_audio(url, out_dir, cookies_path=None):
    """Download only the audio of a YouTube video. Returns the file path.

    YT_DLP names the yt-dlp executable (the workflow's standalone build); without
    it, yt-dlp runs as a module of the current interpreter. YouTube often
    bot-checks datacenter IPs such as GitHub's hosted runners; a cookies.txt
    export (cookies_path) gets past that. Progress goes straight to the log
    (stderr is captured so a failure can be reported), and the download is
    abandoned after DOWNLOAD_TIMEOUT_SECONDS rather than hanging the job.
    """
    template = os.path.join(out_dir, 'stream-audio.%(ext)s')
    ytdlp = [os.environ['YT_DLP']] if os.environ.get('YT_DLP') else [sys.executable, '-m', 'yt_dlp']
    cmd = ytdlp + ['-f', 'bestaudio', '--no-playlist', '--newline',
                   '--concurrent-fragments', '8', '--socket-timeout', '30', '--retries', '10',
                   '-o', template]
    if cookies_path:
        cmd += ['--cookies', cookies_path]
    cmd.append(url)
    try:
        subprocess.run(cmd, check=True, stderr=subprocess.PIPE, text=True,
                       timeout=DOWNLOAD_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as e:
        tail = (e.stderr or '').strip().splitlines()[-1:] if isinstance(e.stderr, str) else []
        raise RuntimeError(f"yt-dlp took over {DOWNLOAD_TIMEOUT_SECONDS // 60} minutes"
                           + (f" ({tail[0]})" if tail else "")) from e

    downloaded = sorted(f for f in os.listdir(out_dir) if f.startswith('stream-audio.'))
    if not downloaded:
        raise RuntimeError("yt-dlp finished but wrote no audio file")
    return os.path.join(out_dir, downloaded[0])


def probe_duration(path):
    result = subprocess.run(
        ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
         '-of', 'default=nokey=1:noprint_wrappers=1', path],
        check=True, capture_output=True, text=True)
    return float(result.stdout.strip())


def find_trailing_silence(audio_path, start, end):
    """Seconds into audio_path[start:end] where a silence that runs to the end begins.

    None if the span doesn't end in at least SILENCE_MIN_SECONDS of silence.
    """
    length = end - start
    result = subprocess.run(
        ['ffmpeg', '-hide_banner', '-nostats', '-ss', str(start), '-t', str(length),
         '-i', audio_path,
         '-af', f'silencedetect=noise={SILENCE_NOISE_DB}dB:d={SILENCE_MIN_SECONDS}',
         '-f', 'null', '-'],
        check=True, capture_output=True, text=True)

    last_start = last_end = None
    for line in result.stderr.splitlines():
        found = re.search(r'silence_start: (-?[\d.]+)', line)
        if found:
            last_start, last_end = max(float(found.group(1)), 0.0), None
            continue
        found = re.search(r'silence_end: ([\d.]+)', line)
        if found:
            last_end = float(found.group(1))

    if last_start is None:
        return None
    # Older ffmpegs print no silence_end for a silence still going at EOF.
    if last_end is not None and last_end < length - 0.5:
        return None
    return last_start


SPEECH_PROMPT = """This audio is the final minutes of a church sermon. The speaker talks, \
then there is a transition and organ or choir music.

List every stretch of human speech (a person talking, including "Amen" or a closing \
prayer) with start and end times measured from the beginning of this clip, written as \
"MM:SS" strings (for example "04:10" is four minutes ten seconds in). Singing, \
humming, choir and instruments are NOT speech. Merge pauses between sentences shorter \
than 3 seconds into one stretch. If there is no speech at all, return an empty list.

Respond with ONLY compact JSON, no markdown fences:
{"speech": [{"start": "00:00", "end": "02:03"}]}"""


def _seconds(value):
    """Gemini's 12.5, "12.5" or "1:02.5" as seconds."""
    if isinstance(value, (int, float)):
        return float(value)
    seconds = 0.0
    for part in str(value).strip().split(':'):
        seconds = seconds * 60 + float(part)
    return seconds


def parse_speech_segments(text):
    """[(start, end), ...] from Gemini's reply; raises ValueError if unusable."""
    cleaned = re.sub(r'^```(?:json)?|```$', '', text.strip(), flags=re.M).strip()
    try:
        rows = json.loads(cleaned)['speech']
        segments = [(_seconds(row['start']), _seconds(row['end'])) for row in rows]
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError(f"Could not read speech segments from {text[:200]!r}") from e
    return sorted(seg for seg in segments if seg[1] > seg[0])


def _ask_gemini(prompt, audio_part, api_key, retries=3):
    """Gemini's text reply to a prompt about one piece of audio."""
    body = {
        'contents': [{'parts': [{'text': prompt}, audio_part]}],
        'generationConfig': {'temperature': 0, 'responseMimeType': 'application/json'},
    }
    url = f'{GEMINI_BASE}/v1beta/models/{GEMINI_MODEL}:generateContent'
    for attempt in range(1, retries + 1):
        response = requests.post(url, headers={'x-goog-api-key': api_key}, json=body, timeout=300)
        if response.status_code == 429 or response.status_code >= 500:
            if attempt < retries:
                time.sleep(5 * attempt)
                continue
        response.raise_for_status()
        break
    parts = response.json()['candidates'][0]['content']['parts']
    return ''.join(part.get('text', '') for part in parts if not part.get('thought'))


def _inline_audio(clip_path):
    with open(clip_path, 'rb') as f:
        audio = base64.b64encode(f.read()).decode()
    return {'inline_data': {'mime_type': 'audio/mp3', 'data': audio}}


def ask_gemini_for_speech(clip_path, api_key, retries=3):
    """Speech segments (seconds into the clip) as Gemini hears them."""
    return parse_speech_segments(
        _ask_gemini(SPEECH_PROMPT, _inline_audio(clip_path), api_key, retries))


def speech_end_before_music(segments, clip_length):
    """When the sermon's speech ends: the start of the last gap of at least
    NO_SPEECH_SECONDS with no speech, provided no more than
    MAX_SPEECH_AFTER_GAP_SECONDS of speech follows it. None if there is no such gap."""
    segments = [(a, min(b, clip_length)) for a, b in segments if a < clip_length]
    found = None
    for i, (_, end) in enumerate(segments):
        next_start = segments[i + 1][0] if i + 1 < len(segments) else clip_length
        speech_after = sum(b - a for a, b in segments[i + 1:])
        if next_start - end >= NO_SPEECH_SECONDS and speech_after <= MAX_SPEECH_AFTER_GAP_SECONDS:
            found = end
    return found


def trim_after_speech(audio_path, start, end):
    """end moved back to just after the last spoken word, if music runs on after it."""
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        print("GEMINI_API_KEY not set; not looking for where the speech ends.")
        NOTES.append("GEMINI_API_KEY is not set, so the music after the sermon was not trimmed "
                     "and the cut was not checked by listening.")
        return end

    window_start = max(start, end - SPEECH_WINDOW_SECONDS)
    clip_length = end - window_start
    with tempfile.TemporaryDirectory() as work_dir:
        clip_path = os.path.join(work_dir, 'tail.mp3')
        try:
            subprocess.run(
                ['ffmpeg', '-y', '-loglevel', 'error', '-ss', str(window_start), '-t', str(clip_length),
                 '-i', audio_path, '-ac', '1', '-ar', '16000', '-c:a', 'libmp3lame', '-b:a', '48k', clip_path],
                check=True)
            segments = ask_gemini_for_speech(clip_path, api_key)
        except (subprocess.CalledProcessError, requests.RequestException, ValueError, KeyError, IndexError) as e:
            print(f"Could not find where the speech ends ({e}); keeping the timed end.")
            NOTES.append("the speech-end check failed, so it may end with about a minute of organ music.")
            return end

    print("Speech in the last {:.0f}s of the span (seconds into that window): {}".format(
        clip_length, ", ".join(f"{a:.0f}-{b:.0f}" for a, b in segments) or "none"))
    # Times past the end of the clip mean the model misread the timeline (it once
    # wrote 4:10 as 410); don't guess at them.
    if any(end > clip_length + 5 for _, end in segments):
        print("Speech times run past the end of the clip; keeping the timed end.")
        NOTES.append("the speech-end check gave unusable times, so it may end with about a minute of organ music.")
        return end
    speech_end = speech_end_before_music(segments, clip_length)
    if speech_end is None:
        print("No 10s+ gap in the speech near the end of the span; keeping the timed end.")
        return end

    new_end = min(window_start + speech_end + SPEECH_TAIL_PAD_SECONDS, end)
    if new_end - start < MIN_SERMON_SECONDS:
        print(f"Ignoring speech end at {speech_end:.0f}s: trimming would leave "
              f"under {MIN_SERMON_SECONDS // 60} minutes.")
        return end
    print(f"Trimmed {end - new_end:.1f}s of music after the last spoken word.")
    return new_end


def trim_trailing_silence(audio_path, start, end):
    """end moved back to just after the last speech, if the span ends in dead air."""
    silence_start = find_trailing_silence(audio_path, start, end)
    if silence_start is None:
        return end
    new_end = min(start + silence_start + SILENCE_TAIL_PAD_SECONDS, end)
    if new_end - start < MIN_SERMON_SECONDS:
        print(f"Ignoring trailing silence at {silence_start:.0f}s: trimming would leave "
              f"under {MIN_SERMON_SECONDS // 60} minutes.")
        return end
    print(f"Trimmed {end - new_end:.1f}s of trailing silence from the sermon.")
    return new_end


CHUNK_PROMPT = """This is one piece of a recording of a church service. The service has \
organ music, hymns, choir anthems, prayers, scripture readings, announcements and one sermon \
(one preacher talking at length, usually 10 to 30 minutes). {hint}This piece may hold all, \
part or none of the sermon, and it may begin or end in the middle of it.

List everything in this piece in order, as stretches with start and end times measured from \
the beginning of this piece and written as "MM:SS". Give each stretch one kind:
- "sermon": the preacher preaching (reflecting, teaching, telling stories), including a \
scripture or poem quoted partway through and a closing "Amen"
- "reading": a scripture or other text read aloud before the sermon
- "prayer": prayers, including the prayers of the people and the offering prayer
- "talk": welcomes, announcements, introductions and conversation
- "music": singing, choir, organ or other instruments
- "silence"

Respond with ONLY compact JSON, no markdown fences:
{{"stretches": [{{"start": "00:00", "end": "03:10", "kind": "music"}}]}}"""

START_PROMPT = """This is a short clip from a church service. Somewhere in it a preacher \
begins the sermon. {hint}Before that there may be a scripture reading, a prayer or music, \
which are NOT the sermon.

Give the time of the preacher's first words of the sermon, measured from the beginning of \
this clip and written as "MM:SS". If the sermon does not begin in this clip, use null.

Respond with ONLY compact JSON, no markdown fences:
{{"time": "02:15"}}"""

END_PROMPT = """This is a short clip from a church service. Somewhere in it a preacher \
finishes the sermon. {hint}After that there may be music, a prayer or another speaker, \
which are NOT the sermon. A closing "Amen" by the preacher is part of the sermon. Sermons \
here usually, but not always, end with words like "and let it be so, amen".

Give the time of the preacher's last words of the sermon, measured from the beginning of \
this clip and written as "MM:SS". If the sermon does not end in this clip, use null.

Respond with ONLY compact JSON, no markdown fences:
{{"time": "02:15"}}"""


def parse_times(text, *keys):
    """The named times in Gemini's JSON reply, in seconds; ValueError if any is missing."""
    cleaned = re.sub(r'^```(?:json)?|```$', '', text.strip(), flags=re.M).strip()
    try:
        reply = json.loads(cleaned)
        values = [reply[key] for key in keys]
        if any(value is None for value in values):
            raise ValueError("Gemini did not hear it")
        return [_seconds(value) for value in values]
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError(f"no usable time in Gemini's reply {text[:200]!r}") from e


def _extract_mp3(audio_path, out_path, bitrate, start, length):
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-ss', str(start), '-t', str(length), '-i', audio_path,
                    '-vn', '-ac', '1', '-ar', '16000', '-c:a', 'libmp3lame', '-b:a', bitrate, out_path],
                   check=True)


def parse_sermon_stretches(text, length):
    """[(start, end), ...] of the "sermon" stretches in one piece; ValueError if unusable."""
    cleaned = re.sub(r'^```(?:json)?|```$', '', text.strip(), flags=re.M).strip()
    try:
        rows = json.loads(cleaned)
        rows = rows if isinstance(rows, list) else rows['stretches']  # it sometimes leaves off the outer object
        stretches = [(_seconds(row['start']), _seconds(row['end'])) for row in rows if row['kind'] == 'sermon']
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError(f"could not read Gemini's labels {text[:200]!r}") from e
    return [(a, min(b, length)) for a, b in stretches if a < min(b, length)]


def longest_sermon(stretches):
    """The longest run of sermon stretches, joining gaps under SERMON_GAP_SECONDS."""
    runs = []
    for start, end in sorted(stretches):
        if runs and start - runs[-1][1] <= SERMON_GAP_SECONDS:
            runs[-1][1] = max(runs[-1][1], end)
        else:
            runs.append([start, end])
    if not runs:
        raise ValueError("Gemini heard no sermon")
    start, end = max(runs, key=lambda run: run[1] - run[0])
    return start, end


def label_sermon(audio_path, hint, first, last, api_key):
    """[(start, end), ...]: the stretches Gemini calls sermon between two times."""
    def label(offset):
        length = min(CHUNK_SECONDS, last - offset)
        with tempfile.TemporaryDirectory() as work_dir:
            path = os.path.join(work_dir, 'piece.mp3')
            _extract_mp3(audio_path, path, '48k', offset, length)
            found = parse_sermon_stretches(
                _ask_gemini(CHUNK_PROMPT.format(hint=hint), _inline_audio(path), api_key), length)
        return [(offset + a, offset + b) for a, b in found]

    offsets = range(int(first), int(last), CHUNK_SECONDS)
    with ThreadPoolExecutor(max_workers=CHUNK_WORKERS) as pool:
        return [stretch for found in pool.map(label, offsets) for stretch in found]


def ask_gemini_for_sermon(audio_path, hint, duration, api_key):
    """Rough (start, end) of the sermon in the whole service, in seconds."""
    stretches = label_sermon(audio_path, hint, 0, duration, api_key)
    print("Gemini labelled as sermon: {}".format(
        ", ".join(f"{a:.0f}-{b:.0f}" for a, b in stretches) or "nothing"))
    return longest_sermon(stretches)


def ask_gemini_for_boundary(audio_path, around, duration, prompt, api_key, moves=3):
    """The exact start or end of the sermon, near `around` seconds. An answer at the very edge
    of the clip means the sermon goes on past it, so then the next clip is centred there."""
    window_start = max(around - BOUNDARY_WINDOW_SECONDS, 0)
    length = min(around + BOUNDARY_WINDOW_SECONDS, duration) - window_start
    with tempfile.TemporaryDirectory() as work_dir:
        path = os.path.join(work_dir, 'clip.mp3')
        _extract_mp3(audio_path, path, '48k', window_start, length)
        offset, = parse_times(_ask_gemini(prompt, _inline_audio(path), api_key), 'time')
    if offset > length:
        raise ValueError(f"Gemini gave {offset:.0f}s in a {length:.0f}s clip")
    found = window_start + offset
    if moves and (offset <= CLIP_EDGE_SECONDS and window_start > 0
                  or offset >= length - CLIP_EDGE_SECONDS and window_start + length < duration):
        print(f"{found:.0f}s is the edge of the clip; listening further on.")
        try:
            return ask_gemini_for_boundary(audio_path, found, duration, prompt, api_key, moves - 1)
        except ValueError:
            return found
    return found


def _hint(sermon_title):
    return f'Its title and preacher are: {sermon_title}. ' if sermon_title else ''


def edge_problem(start, end, first_words, last_words):
    """What is wrong with a cut, given when the preacher starts and stops; None if nothing."""
    if start - first_words > CLIPPED_SECONDS:
        return f"it starts {start - first_words:.0f}s after the sermon does"
    if first_words - start > START_EARLY_SECONDS:
        return f"it starts {first_words - start:.0f}s before the sermon does"
    if last_words - end > CLIPPED_SECONDS:
        return f"it stops {last_words - end:.0f}s before the sermon does"
    if end - last_words > END_LATE_SECONDS:
        return f"it runs on {end - last_words:.0f}s after the sermon"
    return None


def cut_problem(audio_path, start, end, sermon_title, api_key):
    """Listen to a cut made from the timestamps: what is wrong with it, or None if it is
    the sermon. Raises requests.RequestException and the like if Gemini can't be asked."""
    hint, duration = _hint(sermon_title), probe_duration(audio_path)
    try:
        preaching = sum(b - a for a, b in label_sermon(audio_path, hint, start, end, api_key))
    except ValueError as e:
        return f"Gemini could not tell what it is ({e})"
    print(f"{preaching / (end - start):.0%} of the timestamped cut sounds like the sermon.")
    if preaching < SERMON_SHARE * (end - start):
        return f"only {preaching / (end - start):.0%} of it is the sermon"
    heard = []
    for name, around, prompt in (('start', start, START_PROMPT), ('end', end, END_PROMPT)):
        try:
            heard.append(ask_gemini_for_boundary(audio_path, around, duration, prompt.format(hint=hint), api_key))
        except ValueError:
            return f"the sermon does not {name} near where it does"
    print(f"The preacher is heard from {heard[0]:.0f}s to {heard[1]:.0f}s.")
    return edge_problem(start, end, *heard)


def settle_start(audio_path, start, sermon_title, slack):
    """start, moved to the preacher's first words if they are heard within slack of it."""
    api_key = os.environ.get('GEMINI_API_KEY')
    try:
        first = ask_gemini_for_boundary(audio_path, start, probe_duration(audio_path),
                                        START_PROMPT.format(hint=_hint(sermon_title)), api_key)
    except (requests.RequestException, subprocess.CalledProcessError, ValueError, KeyError, IndexError) as e:
        print(f"Could not settle the start by listening ({type(e).__name__}: {e}).")
        return start
    return max(first - EDGE_PAD_SECONDS, 0) if abs(first - start) <= slack else start


def settle_edges(audio_path, start, end, sermon_title, slack):
    """(start, end) moved to where the preacher is heard to start and stop, if both are within
    slack of the timestamps. Otherwise unchanged, and confirm_cut decides what to do."""
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        return start, end
    hint, duration = _hint(sermon_title), probe_duration(audio_path)
    try:
        first = ask_gemini_for_boundary(audio_path, start, duration, START_PROMPT.format(hint=hint), api_key)
        last = ask_gemini_for_boundary(audio_path, end, duration, END_PROMPT.format(hint=hint), api_key)
    except (requests.RequestException, subprocess.CalledProcessError, ValueError, KeyError, IndexError) as e:
        print(f"Could not settle the edges by listening ({type(e).__name__}: {e}).")
        return start, end
    print(f"Timestamps: {start:.0f}s-{end:.0f}s. The preacher is heard from {first:.0f}s to {last:.0f}s.")
    if abs(first - start) > slack or abs(last - end) > slack:
        return start, end
    new_start, new_end = start, end
    # Clipping a word is worse than a moment of quiet, so an edge that is only a little wide stays.
    if first - EDGE_PAD_SECONDS < start or first - start > EDGE_LOOSE_SECONDS:
        new_start = max(first - EDGE_PAD_SECONDS, 0)
    if last + EDGE_PAD_SECONDS > end or end - last > EDGE_LOOSE_SECONDS:
        new_end = min(last + EDGE_PAD_SECONDS, duration)
    if (new_start, new_end) != (start, end):
        print(f"Moved the cut to {new_start:.0f}s-{new_end:.0f}s.")
    if abs(new_start - start) > MENTION_MOVE_SECONDS:
        NOTES.append(f"its start was moved {abs(new_start - start):.0f}s "
                     f"{'later' if new_start > start else 'earlier'} than the timestamps, to where the preacher begins.")
    return new_start, new_end


def confirm_cut(audio_path, start, end, sermon_title='', must_check=False):
    """(start, end, replaced): the timestamped cut if it is the sermon, otherwise the one
    found by listening to the whole service. Sets RESULT['private'] and adds to NOTES when
    a person has to look at it. must_check makes it private if listening isn't possible."""
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:  # trim_after_speech has already said so in NOTES
        print("GEMINI_API_KEY not set; not checking the cut by listening.")
        RESULT['private'] = RESULT['private'] or must_check
        if must_check:
            NOTES.append("it is PRIVATE: check where it starts and ends, then make it public in YouTube Studio.")
        return start, end, False
    try:
        problem = cut_problem(audio_path, start, end, sermon_title, api_key)
    except (requests.RequestException, subprocess.CalledProcessError, ValueError, KeyError, IndexError) as e:
        print(f"Could not check the cut by listening ({type(e).__name__}: {e}); keeping the timestamps.")
        RESULT['private'] = RESULT['private'] or must_check
        NOTES.append("it could not be checked by listening, so check that it is the sermon."
                     + (" It is PRIVATE until you make it public in YouTube Studio." if must_check else ""))
        return start, end, False
    if not problem:
        print("Listening agrees that the timestamped cut is the sermon.")
        return start, end, False

    print(f"The timestamped cut {start:.0f}s-{end:.0f}s is wrong: {problem}. Listening to the whole service.")
    try:
        heard_start, heard_end = find_sermon_by_ear(audio_path, sermon_title)
    except ValueError as e:
        print(f"Listening did not find the sermon either: {e}")
        RESULT['private'] = True
        NOTES.append(f"the timestamps look wrong ({problem}) and listening did not find the sermon either. "
                     "It is PRIVATE: check it, then make it public in YouTube Studio or fix the timestamps.")
        return start, end, False
    if not edge_problem(start, end, heard_start, heard_end):
        print("The whole service puts the sermon where the timestamps do after all; keeping them.")
        return start, end, False
    print(f"Using {heard_start:.0f}s-{heard_end:.0f}s, found by listening.")
    RESULT['private'] = True
    NOTES.append(f"the timestamps were wrong ({problem}), so the sermon was found by listening to the "
                 "stream. It is PRIVATE: check that it starts and ends in the right place, "
                 "then make it public in YouTube Studio.")
    return heard_start, heard_end, True


def find_sermon_by_ear(audio_path, sermon_title=''):
    """(start, end) of the sermon from the audio alone. Raises ValueError if Gemini
    can't find it or its rough and exact answers don't agree."""
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not set")
    hint = _hint(sermon_title)
    duration = probe_duration(audio_path)
    try:
        rough_start, rough_end = ask_gemini_for_sermon(audio_path, hint, duration, api_key)
        print(f"Gemini hears the sermon at about {rough_start:.0f}s-{rough_end:.0f}s.")
        check_span(rough_start, rough_end)
        start = ask_gemini_for_boundary(
            audio_path, rough_start, duration, START_PROMPT.format(hint=hint), api_key)
        end = ask_gemini_for_boundary(
            audio_path, rough_end, duration, END_PROMPT.format(hint=hint), api_key)
    except (requests.RequestException, subprocess.CalledProcessError, KeyError, IndexError) as e:
        raise ValueError(f"asking Gemini failed ({e})") from e
    start, end = max(start - 1, 0), min(end + SPEECH_TAIL_PAD_SECONDS, duration)
    check_span(start, end)
    return start, end


def choose_sermon_span(timings_text, audio_path, description='', sermon_title=''):
    """(start, end, source) from the first place that has a plausible sermon.

    The livestream's YouTube description comes first: its chapters start as a copy
    of timings.txt, and mistakes tend to get corrected there and not in timings.txt.
    Then timings.txt itself, then the audio. Raises ValueError naming every reason.
    """
    problems = []
    for source, label, text in (('description', 'YouTube description', description),
                                ('timings', 'timings.txt', timings_text)):
        span = find_sermon_span(text or '')
        if span is None:
            problems.append(f"{label}: no Sermon line")
        else:
            start, end, _item = span
            if end is None:
                end = int(probe_duration(audio_path))
            start, end = apply_pads(start, end)
            try:
                check_span(start, end)
                print(f"Sermon times from the {label}: {start}s-{end}s.")
                return start, end, source
            except ValueError as e:
                problems.append(f"{label}: {e}")
        print(f"Can't use the {problems[-1]}")

    try:
        start, end = find_sermon_by_ear(audio_path, sermon_title)
    except ValueError as e:
        problems.append(f"listening to the audio: {e}")
        raise ValueError("; ".join(problems)) from e
    print(f"Sermon times from listening to the audio: {start:.0f}s-{end:.0f}s.")
    return start, end, 'audio'


def render_sermon_video(audio_path, image_path, start, end, out_path):
    """Write an mp4 of audio_path[start:end] over image_path."""
    duration = end - start
    fade_out_start = max(duration - FADE_OUT_SECONDS, 0)
    audio_filter = (f"afade=t=in:d={FADE_IN_SECONDS},"
                    f"afade=t=out:st={fade_out_start}:d={FADE_OUT_SECONDS},"
                    "loudnorm=I=-16:TP=-1.5:LRA=11")
    # Fill the frame and crop the overflow (the podcast graphic is 1920x1082,
    # so padding would leave black slivers at the sides).
    video_filter = ("scale=1920:1080:force_original_aspect_ratio=increase,"
                    "crop=1920:1080,format=yuv420p")
    subprocess.run([
        'ffmpeg', '-y', '-loglevel', 'error',
        '-loop', '1', '-framerate', '5', '-i', image_path,
        '-ss', str(start), '-t', str(duration), '-i', audio_path,
        '-vf', video_filter, '-af', audio_filter,
        '-c:v', 'libx264', '-tune', 'stillimage',
        '-c:a', 'aac', '-b:a', '192k',
        # An explicit output -t, not -shortest: with a looped still, -shortest
        # lets the video run ~12s past the audio.
        '-t', str(duration), '-movflags', '+faststart', out_path,
    ], check=True)
    return out_path


def find_end_within(audio_path, start, item_end, sermon_title):
    """The end of a sermon that opens a longer item (start to item_end), by listening.
    Raises ValueError if it can't be found: the item's own end would be far too late."""
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not set, so the sermon's end can't be found")
    hint = _hint(sermon_title)
    try:
        # From the start, not the longest run: the liturgy may be taken for preaching too.
        rough_end = start
        for a, b in sorted(label_sermon(audio_path, hint, start, item_end, api_key)):
            if a - rough_end > SERMON_GAP_SECONDS:
                break
            rough_end = max(rough_end, b)
        if rough_end == start:
            raise ValueError("Gemini heard no sermon where it should start")
        end = ask_gemini_for_boundary(audio_path, rough_end, item_end, END_PROMPT.format(hint=hint), api_key)
    except (requests.RequestException, subprocess.CalledProcessError, KeyError, IndexError) as e:
        raise ValueError(f"asking Gemini failed ({e})") from e
    end = min(end + SPEECH_TAIL_PAD_SECONDS, item_end)
    check_span(start, end)
    return end


def find_cut(timings_text, audio_path, description='', sermon_title='', within=None, slack=0):
    """(start, end) of the sermon: from the timestamps if listening agrees with them,
    otherwise found by listening. Sets RESULT and NOTES. Raises ValueError if no source
    gives a plausible sermon.

    within (service_keys.read_sermon) says the sermon opens another item: it starts at
    that item's timestamp, and its end is found by listening.

    slack: the timestamps may be this many seconds off, because the audio isn't the stream
    they were made for (nas_recording). Both edges are then settled by listening."""
    NOTES.clear()
    RESULT.update(source=None, private=False)
    if within:
        timings_text = as_sermon(timings_text, within['starts_at'])
        description = as_sermon(description, within['starts_at'])
        sermon_title = f"{sermon_title}. {within.get('hint', '')}".rstrip('. ')
    start, end, RESULT['source'] = choose_sermon_span(
        timings_text, audio_path, description, sermon_title)
    if RESULT['source'] == 'audio':
        RESULT['private'] = True
        NOTES.append("the timestamps were unusable, so the sermon was found by listening to the "
                     "stream. It is PRIVATE: check that it starts and ends in the right place, "
                     "then make it public in YouTube Studio.")
    elif within:
        RESULT['private'] = True
        if slack:
            start = settle_start(audio_path, start, sermon_title, slack)
        end = find_end_within(audio_path, start, end, sermon_title)
        NOTES.append(f"it is the first part of {within['starts_at']}, and its end was found by listening. "
                     "It is PRIVATE: check that it ends in the right place, "
                     "then make it public in YouTube Studio.")
        return start, trim_trailing_silence(audio_path, start, end)
    end = trim_after_speech(audio_path, start, end)
    end = trim_trailing_silence(audio_path, start, end)
    if RESULT['source'] != 'audio':
        if slack:
            start, end = settle_edges(audio_path, start, end, sermon_title, slack)
        start, end, replaced = confirm_cut(audio_path, start, end, sermon_title, must_check=bool(slack))
        if replaced:
            RESULT['source'] = 'audio'
            end = trim_trailing_silence(audio_path, start, end)
    return start, end


def cut_sermon(timings_text, audio_path, image_path, out_path, description='', sermon_title='', within=None,
               slack=0):
    """Find the sermon (see find_cut), cut it from audio_path, render to out_path.

    Raises ValueError if no source gives a plausible sermon.
    """
    start, end = find_cut(timings_text, audio_path, description, sermon_title, within, slack)
    return render_sermon_video(audio_path, image_path, start, end, out_path)
