"""Copies the sound of Sunday's ATEM recording from the NAS to this Mac (Studio Mini),
where the Monday sermon video (migrate_videos.py) picks it up.

It runs from its own timer (org.fccla.nas-service-sound, Mondays 7:30 AM), not inside the
GitHub job: macOS asks once per program before it may read a network volume, and the GitHub
runner is a new program after each of its updates, so its jobs could hang on that question.
For the same reason ffmpeg, whose path changes with its version, never touches the NAS here:
each part is first copied to this Mac with /bin/cp, and that copy is deleted again.
If this finds nothing, the sermon video uses YouTube as before.

It writes, per service, the sound of each part and a service.json (see describe) to
~/Movies/Sunday Service Sound/<date>/. The NAS is only read. Needs nothing but Python 3.9
and ffmpeg.

    python3 fetch_nas_service.py               the last Sunday (today, if it is Sunday)
    python3 fetch_nas_service.py 2027-01-03    that service

NAS_SERVICE_FOLDER and NAS_RECORDING_NAME in the environment try it on another recording.
"""
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time

NAS_MOUNTS = ('/Volumes/Public', '/Volumes/Public-1')  # macOS can add -1 after a dropout
NAS_FOLDER = os.environ.get('NAS_SERVICE_FOLDER', 'NAS Nightly Upload/Sunday Service Archive')
OUT_DIR = os.path.expanduser('~/Movies/Sunday Service Sound')
# Written by the recorder on this Mac: the recordings' names, and when each one started.
RECORDER_STATE = os.path.expanduser('~/sunday-recorder/state.json')
RECORDER_LOG = os.path.expanduser('~/Library/Logs/fccla-sunday-recorder.log')
RECORDING_NAME = os.environ.get('NAS_RECORDING_NAME', 'SUNDAY SERVICE - {date}')

KEEP_SERVICES = 4
KEEP_FREE_BYTES = 20 * 10**9  # left free on this Mac while a part is copied
LIST_TIMEOUT_SECONDS = 120
COPY_TIMEOUT_SECONDS = 40 * 60
FFMPEG_DIRS = '/usr/local/bin:/opt/homebrew/bin'  # launchd's PATH has neither


def log(message):
    print(time.strftime('%Y-%m-%d %H:%M:%S'), message, flush=True)


def run(cmd, timeout):
    """A command's output. Never waits on one that can't be stopped, as subprocess.run
    does: a read of a network volume can hang."""
    env = dict(os.environ, PATH=os.environ.get('PATH', '') + ':' + FFMPEG_DIRS)
    process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               stdin=subprocess.DEVNULL, env=env)
    try:
        out, err = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        raise RuntimeError(f'{os.path.basename(cmd[0])} took over {timeout} seconds; is macOS asking '
                           'on the screen for permission to read the NAS?')
    if process.returncode:
        raise RuntimeError(f"{os.path.basename(cmd[0])} failed: {(err.strip().splitlines() or ['?'])[-1]}")
    return out


def archive_folder():
    for mount in NAS_MOUNTS:
        if os.path.ismount(mount):
            folder = os.path.join(mount, NAS_FOLDER)
            return folder, run(['/bin/ls', folder], LIST_TIMEOUT_SECONDS).splitlines()
    raise RuntimeError('the NAS is not connected on this Mac')


def recording_names(date, state_path):
    """What the recordings of a service are called, also ones started by hand."""
    names = [RECORDING_NAME.format(date=date)]
    try:
        with open(state_path, encoding='utf-8') as f:
            names += json.load(f).get('services', {}).get(date, [])
    except (OSError, ValueError, AttributeError):
        pass
    return list(dict.fromkeys(names))


def parts_of(name, files):
    """['<name> 01.mp4', '<name> 02.mp4', ...]: the ATEM splits long recordings."""
    numbered = {}
    for file in files:
        match = re.fullmatch(re.escape(name) + r'(?: (\d+))?\.(?:mp4|mov)', file, re.I)
        if match:
            numbered[int(match.group(1) or 1)] = file
    if numbered and sorted(numbered) != list(range(1, len(numbered) + 1)):
        raise RuntimeError(f'a part of "{name}" is missing on the NAS (found {sorted(numbered)})')
    return [numbered[n] for n in sorted(numbered)]


def started_times(name, date, log_path):
    """When the recorder on this Mac started this recording that day, as UTC times."""
    found = []
    try:
        with open(log_path, encoding='utf-8', errors='replace') as f:
            for line in f:
                match = re.match(r'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) recording "(.*)", ISO ', line)
                if match and match.group(1).startswith(date) and match.group(2) == name:
                    local = datetime.datetime.strptime(match.group(1), '%Y-%m-%d %H:%M:%S')
                    found.append(local.astimezone(datetime.timezone.utc).isoformat())
    except OSError:
        pass
    return found


def timecode_time(date, timecode, rate):
    """A recording's first timecode (the local time of day, hours:minutes:seconds:frames) as
    a UTC time on that date, or None."""
    match = re.fullmatch(r'(\d\d):(\d\d):(\d\d)[:;.](\d\d+)', timecode or '')
    if not match:
        return None
    hours, minutes, seconds, frames = map(int, match.groups())
    top, _, bottom = (rate or '').partition('/')
    fps = float(top or 0) / float(bottom or 1) if float(bottom or 1) else 0
    try:
        local = datetime.datetime.fromisoformat(date).replace(hour=hours, minute=minutes, second=seconds)
    except ValueError:
        return None
    local += datetime.timedelta(seconds=min(frames / fps, 1) if fps else 0)
    return local.astimezone(datetime.timezone.utc).isoformat()


def describe(path, date=None):
    """{'duration', 'created', 'timecode'} of one part. Both times are the ATEM's own clock, or
    None; the timecode is the exact one."""
    facts = json.loads(run(['ffprobe', '-v', 'error', '-show_entries',
                            'format=duration:format_tags=creation_time:stream=codec_type,r_frame_rate:stream_tags=timecode',
                            '-of', 'json', path], LIST_TIMEOUT_SECONDS))
    streams = facts.get('streams', [])
    timecode = next((s['tags']['timecode'] for s in streams if 'timecode' in (s.get('tags') or {})), None)
    rate = next((s.get('r_frame_rate') for s in streams if s.get('codec_type') == 'video'), None)
    return {'duration': float(facts['format']['duration']),
            'created': (facts['format'].get('tags') or {}).get('creation_time'),
            'timecode': timecode_time(date, timecode, rate) if date else None}


def fetch(date, out_dir=OUT_DIR, state_path=RECORDER_STATE, log_path=RECORDER_LOG):
    folder, files = archive_folder()
    found = {name: parts_of(name, files) for name in recording_names(date, state_path)}
    found = {name: parts for name, parts in found.items() if parts}
    if not found:
        raise RuntimeError(f'the NAS has no recording of the {date} service')

    def size(name):
        return sum(os.path.getsize(os.path.join(folder, part)) for part in found[name])
    name = max(found, key=size)

    target, work = os.path.join(out_dir, date), os.path.join(out_dir, date + '.partial')
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    room, needed = shutil.disk_usage(work).free, max(
        os.path.getsize(os.path.join(folder, part)) for part in found[name])
    if room < needed + KEEP_FREE_BYTES:
        raise RuntimeError(f'this Mac has only {room / 1e9:.0f} GB free, and a part is {needed / 1e9:.0f} GB')
    parts = []
    for number, part in enumerate(found[name], 1):
        source, sound = os.path.join(folder, part), f'part-{number:02d}.m4a'
        began = time.time()
        local = os.path.join(work, 'recording.mp4')
        run(['/bin/cp', source, local], COPY_TIMEOUT_SECONDS)
        if os.path.getsize(local) != os.path.getsize(source):
            raise RuntimeError(f'the copy of {part} is not complete')
        facts = describe(local, date)
        run(['ffmpeg', '-nostdin', '-y', '-loglevel', 'error', '-i', local, '-map', '0:a:0', '-c', 'copy',
             os.path.join(work, sound)], COPY_TIMEOUT_SECONDS)
        os.remove(local)
        copied = describe(os.path.join(work, sound))['duration']
        if abs(copied - facts['duration']) > 2:
            raise RuntimeError(f"the sound of {part} is {copied:.0f}s long, not {facts['duration']:.0f}s")
        parts.append({'file': sound, 'source': part, **facts})
        log(f"{part}: {facts['duration'] / 60:.1f} minutes, sound copied in {time.time() - began:.0f}s")
    with open(os.path.join(work, 'service.json'), 'w', encoding='utf-8') as f:
        json.dump({'date': date, 'name': name, 'parts': parts,
                   'started': started_times(name, date, log_path)}, f, indent=1)
    shutil.rmtree(target, ignore_errors=True)
    os.rename(work, target)
    return target


def tidy(out_dir=OUT_DIR, keep=KEEP_SERVICES):
    """Only the newest services' sound stays here; the recordings are on the NAS."""
    dated = sorted(d for d in os.listdir(out_dir) if re.fullmatch(r'\d{4}-\d\d-\d\d', d))
    for old in dated[:-keep]:
        shutil.rmtree(os.path.join(out_dir, old))
        log(f'removed the sound of {old} from this Mac')


def last_sunday(today):
    return (today - datetime.timedelta(days=(today.weekday() + 1) % 7)).isoformat()


def main(args):
    date = args[0] if args else last_sunday(datetime.date.today())
    datetime.date.fromisoformat(date)
    partial = os.path.join(OUT_DIR, date + '.partial')
    try:
        log(f'ready: {fetch(date)}')
        tidy()
    except (RuntimeError, OSError, ValueError, KeyError) as e:
        log(f'FAILED for {date}: {e}. The sermon video will use YouTube.')
        shutil.rmtree(partial, ignore_errors=True)  # may hold many gigabytes
        return 1
    return 0


if __name__ == '__main__':
    code = main(sys.argv[1:])
    sys.stdout.flush()
    os._exit(code)  # not held up by a read of the NAS that can't be stopped
