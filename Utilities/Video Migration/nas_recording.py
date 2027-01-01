"""Sunday's ATEM recording, as the first choice for the sermon video's sound.

fetch_nas_service.py leaves its sound on this Mac. The service's timestamps count from the
start of the YouTube stream, and the recording starts at another moment each week, so here
they are moved onto the recording's own clock. That lands within seconds, not exactly:
sermon_audio.find_cut then listens for where the preacher starts and stops (its `slack`).
"""
import json
import os
import re
import subprocess
from datetime import datetime

import sermon_audio

SOUND_DIR = os.path.expanduser('~/Movies/Sunday Service Sound')

# A moment shows up in the YouTube video this long after the clock says it should; the
# timestamp server adds the same 7 seconds (timingOffsetSeconds in osc_server.js).
STREAM_LAG_SECONDS = 7
# How far off the moved timestamps may be before the result counts as doubtful.
SLACK_SECONDS = 60
# The ATEM's own clock is only believed if it puts the two starts this close together.
MAX_START_DIFFERENCE_SECONDS = 45 * 60
# Parts of one recording follow each other; more than this between them means it was stopped.
MAX_PART_GAP_SECONDS = 5
SILENT_DB = -50


class Unusable(Exception):
    """Why the recording can't be used; worded to follow "the NAS recording wasn't used: "."""


def _when(text):
    return datetime.fromisoformat(text.replace('Z', '+00:00'))


def find(service_date, sound_dir=SOUND_DIR):
    """The service.json of a service, with its folder. Raises Unusable."""
    folder = os.path.join(sound_dir, service_date.isoformat())
    try:
        with open(os.path.join(folder, 'service.json'), encoding='utf-8') as f:
            return {**json.load(f), 'folder': folder}
    except (OSError, ValueError):
        raise Unusable('no recording of it was copied from the NAS') from None


def check_unbroken(service):
    if len(service['started']) > 1:
        raise Unusable('the recording was stopped and started again')
    for before, after in zip(service['parts'], service['parts'][1:]):
        if before['created'] and after['created']:
            gap = (_when(after['created']) - _when(before['created'])).total_seconds() - before['duration']
            if gap > MAX_PART_GAP_SECONDS:
                raise Unusable(f'the recording has a gap of {gap:.0f} seconds')


def join(service, out_dir):
    """One sound file of all the parts."""
    path = os.path.join(out_dir, 'nas-recording.m4a')
    listing = os.path.join(out_dir, 'parts.txt')
    with open(listing, 'w', encoding='utf-8') as f:
        for part in service['parts']:
            f.write("file '{}'\n".format(os.path.join(service['folder'], part['file']).replace("'", "'\\''")))
    subprocess.run(['ffmpeg', '-nostdin', '-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', listing,
                    '-c', 'copy', path], check=True, stderr=subprocess.PIPE, text=True)
    return path


def check_sound(path):
    result = subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-nostats', '-i', path, '-af', 'volumedetect',
                             '-f', 'null', '-'], check=True, capture_output=True, text=True)
    loudest = re.search(r'max_volume: (-?[\d.]+|-inf) dB', result.stderr)
    if not loudest or float(loudest.group(1)) < SILENT_DB:
        raise Unusable('the recording has no sound')


def stream_started(youtube_service, stream_url):
    """When the stream went live, or None."""
    try:
        items = youtube_service.videos().list(
            part='liveStreamingDetails', id=stream_url.split('v=')[-1]).execute().get('items', [])
        return _when(items[0]['liveStreamingDetails']['actualStartTime'])
    except Exception as e:
        print(f"Could not read when the livestream started: {e}")
        return None


def offset_seconds(service, stream_start):
    """What to add to a YouTube timestamp to get the same moment in the recording.
    Raises Unusable if neither clock says."""
    if stream_start is None:
        raise Unusable("YouTube didn't say when the stream started")
    if service['started']:
        started, clock = _when(service['started'][0]), 'the recorder'
    elif service['parts'][0]['created']:
        started, clock = _when(service['parts'][0]['created']), 'the ATEM'
    else:
        raise Unusable('nothing says when the recording started')
    offset = (stream_start - started).total_seconds() - STREAM_LAG_SECONDS
    if abs(offset) > MAX_START_DIFFERENCE_SECONDS:
        raise Unusable(f'by the clock of {clock} it started {abs(offset) / 60:.0f} minutes from the stream')
    print(f"The recording started {abs(offset):.0f}s {'before' if offset >= 0 else 'after'} the YouTube video, "
          f"by the clock of {clock}.")
    return offset


def shift(text, offset):
    """The chapters with every time moved by offset; ones before the recording are left out."""
    lines = []
    for line in (text or '').splitlines():
        match = sermon_audio._TIMING_LINE.match(line)
        if match:
            seconds = round(sermon_audio.parse_timestamp(match.group(1)) + offset)
            if seconds < 0:
                continue
            line = f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d} {match.group(2)}"
        lines.append(line)
    return '\n'.join(lines)


def check_covers(texts, offset, duration, within=None):
    """Raise Unusable if the recording lacks part of the sermon, by the unmoved timestamps."""
    for text in texts:
        if within:
            text = sermon_audio.as_sermon(text, within['starts_at'])
        span = sermon_audio.find_sermon_span(text or '')
        if span:
            start, end, _ = span
            if start + offset < 0:
                raise Unusable('it started after the sermon did')
            if (end if end is not None else start + sermon_audio.MIN_SERMON_SECONDS) + offset > duration:
                raise Unusable('it stopped before the sermon was over')
            return


def prepare(service_date, youtube_service, stream_url, texts, work_dir, within=None):
    """(sound file, [each text with its times moved onto the recording]). Raises Unusable."""
    service = find(service_date)
    check_unbroken(service)
    offset = offset_seconds(service, stream_started(youtube_service, stream_url))
    try:
        path = join(service, work_dir)
        duration = sermon_audio.probe_duration(path)
        check_covers(texts, offset, duration, within)
        check_sound(path)
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        raise Unusable(f'its sound could not be read ({type(e).__name__})') from e
    return path, [shift(text, offset) for text in texts]
