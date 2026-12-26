#!/usr/bin/python3
"""Christmas Eve, run from one file: plan.json. See README.md.

    xmas.py check       what would happen and when, and anything still missing
    xmas.py install     on Studio Mini: copies this folder to ~/Library/Scripts/ChristmasEve
                        and sets the timers. Refuses while check finds a problem.
    xmas.py uninstall   removes the timers, that copy and the stream keys

Used by the timers and workflows, not by hand:
    xmas.py run tower|atem|timestamps|github      does what is due now
    xmas.py env                                   the plan as settings for a GitHub workflow

Every time is Pacific and has a year, so a timer that fires in another year does nothing.
"""
import datetime
import json
import os
import plistlib
import shutil
import socket
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser('~')
INSTALLED = os.path.join(HOME, 'Library/Scripts/ChristmasEve')
AGENTS = os.path.join(HOME, 'Library/LaunchAgents')
KEYS = os.environ.get('XMAS_KEYS') or os.path.join(HOME, '.config/fccla/christmas-eve-keys.json')
CLONE = os.path.join(HOME, 'Documents/Tech-Info')
DISPATCH = os.path.join(CLONE, 'Utilities/Scheduling/launchd/dispatch_workflow.py')
NODE = os.environ.get('NODE', '/usr/local/bin/node')
JOBS = ('tower', 'atem', 'timestamps', 'github')
FILES = ('plan.json', 'xmas.py', 'atem.js', 'timestamps.js', 'copy_to_nas.py')
LATE = datetime.timedelta(minutes=10)     # a timer that fires later than this is not acted on (GitHub jobs)
WATCH = datetime.timedelta(minutes=75)    # how long after a service's start the chapter list is looked after
minutes = lambda n: datetime.timedelta(minutes=n)


def load(path=None):
    with open(path or os.environ.get('XMAS_PLAN') or os.path.join(HERE, 'plan.json'), encoding='utf-8') as f:
        return json.load(f)


def keys():
    try:
        with open(KEYS, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def at(plan, clock):
    """'19:00' on the plan's date."""
    return datetime.datetime.fromisoformat(f"{plan['date']}T{clock}")


def noon_after(plan):
    return at(plan, '12:00') + datetime.timedelta(days=1)


# --- the timeline -------------------------------------------------------------

def tower(plan):
    return [(datetime.datetime.fromisoformat(t), cue) for t, cue in plan['tower']]


def booth(plan):
    """(from when, recording name, name of the stream key). Noon on the 25th goes back to the usual key."""
    rows = [(at(plan, s['set_booth_at']), s['recording'], s['key']) for s in plan['services']]
    return rows + [(noon_after(plan), None, 'usual')]


def chapter_lists(plan):
    """(from, until, service) for each service after the first, whose list has to replace another's."""
    return [(at(plan, s['set_booth_at']), at(plan, s['start']) + WATCH, s) for s in plan['services'][1:]]


def github(plan):
    release = datetime.datetime.fromisoformat(plan['release'])
    out = [(release + minutes(m), 'release_unlisted_stream.yml') for m in (0, 20)]
    order = {release + minutes(10), release + minutes(40)}
    order |= {at(plan, '12:00') + minutes(30 * n) for n in range(29)}                 # noon to 2 AM
    order |= {at(plan, s[k]) + minutes(3) for s in plan['services'] for k in ('show_from', 'show_until') if s.get(k)}
    out += [(t, 'order_worship_playlist.yml') for t in order]
    if any(s.get('sermon') for s in plan['services']):
        out += [(at(plan, '03:05') + datetime.timedelta(days=1) + minutes(30 * n), 'christmas_eve_sermons.yml')
                for n in range(18)]                                                   # 3:05 to 11:35 AM
    return sorted(out)


def times(plan, job):
    rows = {'tower': tower, 'atem': booth, 'timestamps': chapter_lists, 'github': github}[job](plan)
    return sorted({r[0] for r in rows})


def current(rows, now, until):
    """The last row whose time has come, or None before the first or after the end."""
    past = [r for r in rows if r[0] <= now]
    return past[-1] if past and now < until else None


# --- what is still missing ----------------------------------------------------

def problems(plan, have_keys=None):
    out = []
    day = datetime.date.fromisoformat(plan['date'])
    year = str(day.year)
    if (day.month, day.day) != (12, 24):
        out.append(f"date is {day}, not December 24")
    if not plan.get('ready'):
        out.append('"ready" is still false: set it to true once everything in plan.json is confirmed')
    if datetime.datetime.fromisoformat(plan['release']).date() >= day:
        out.append('the streams would be released on or after the day itself')
    for t, _ in plan['tower']:
        if not day <= datetime.date.fromisoformat(t[:10]) <= day + datetime.timedelta(days=1):
            out.append(f'tower time {t} is not on December 24 or 25 of {year}')
    for _, cue in plan['tower']:
        if cue not in plan['tower_buttons']:
            out.append(f'tower button "{cue}" is not in tower_buttons')
    if plan['tower'] != sorted(plan['tower']):
        out.append('the tower times are not in order')
    if year not in plan['nas_folder']:
        out.append(f"nas_folder does not say {year}")
    last = None
    for s in plan['services']:
        if year not in s['recording']:
            out.append(f"{s['key']}: the recording name does not say {year}")
        if at(plan, s['set_booth_at']) >= at(plan, s['start']):
            out.append(f"{s['key']}: set_booth_at is not before the service starts")
        if last and at(plan, s['set_booth_at']) <= at(plan, last['start']):
            out.append(f"{s['key']}: set_booth_at is before the {last['key']} starts")
        if s.get('show_from') and not s.get('video_id'):
            out.append(f"{s['key']}: video_id is blank, so it can't be put on fccla.org/live")
        if 'sermon' in s and not s['sermon'].get('title'):
            out.append(f"{s['key']}: the sermon video has no title (remove \"sermon\" if it gets none)")
        if have_keys is not None and not have_keys.get(s['key']):
            out.append(f"{s['key']}: no stream key in {KEYS}")
        last = s
    if have_keys is not None:
        if not have_keys.get('usual'):
            out.append(f'no "usual" stream key in {KEYS}, to go back to on December 25')
        used = [k for k in have_keys.values() if k]
        if len(set(used)) != len(used):
            out.append('two services have the same stream key')
    return out


def timeline(plan):
    rows = [(t, 'Tower lights', cue) for t, cue in tower(plan)]
    rows += [(t, 'ATEM', (f'recording name "{name}", ' if name else '') + f'{key} stream key')
             for t, name, key in booth(plan)]
    rows += [(a, 'Timestamp server', f"{s['key']} chapter list") for a, _, s in chapter_lists(plan)]
    rows += [(t, 'YouTube', 'release the streams' if 'release' in w else 'make the sermon videos')
             for t, w in github(plan) if 'order' not in w and (t.minute, t.hour) in ((0, 17), (5, 3))]
    for s in plan['services']:
        if s.get('show_from'):
            rows.append((at(plan, s['show_from']), 'fccla.org/live', f"shows the {s['key']} until {s['show_until']}"))
    return sorted(rows)


# --- doing it -----------------------------------------------------------------

def log(text):
    print(datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), text, flush=True)


def osc(path, value):
    pad = lambda b: b + b'\0' * (4 - len(b) % 4)
    return pad(path.encode()) + pad(b',i') + struct.pack('>i', value)


def run_tower(plan, now, port=21600):
    row = current(tower(plan), now, noon_after(plan) + datetime.timedelta(hours=12))
    # Between 1 AM and the first change on the 25th the lights belong to Companion again.
    if not row or now - row[0] > LATE:
        return log('no change is due, nothing sent')
    cue, base = row[1], '/live/Control_Panel/cue/'
    messages = [osc('/output/master', 1), osc(f'{base}{cue}/activate', 1)]
    messages += [osc(f'{base}{b}/deactivate', 1) for b in plan['tower_buttons'] if b != cue]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for m in messages:
            sock.sendto(m, ('127.0.0.1', port))
    log(f'sent {cue}')


def run_atem(plan, now):
    end = noon_after(plan) + datetime.timedelta(hours=12)
    if not current(booth(plan), now, end):
        return log('outside the plan, nothing changed')
    have = keys()
    rows = [{'from': t.isoformat(), 'recording': name, 'keyName': k, 'key': have.get(k)} for t, name, k in booth(plan)]
    return node('atem.js', {'rows': rows, 'until': end.isoformat()})


def run_timestamps(plan, now):
    for start, end, s in chapter_lists(plan):
        if start <= now < end:
            key = f"{plan['date']}_{s['start'].replace(':', '')}"
            return node('timestamps.js', {'service': s['key'], 'title': s['stream_title'], 'folder': key,
                                          'until': end.isoformat()})
    log('outside the plan, nothing changed')


def run_github(plan, now):
    due = {w for t, w in github(plan) if t <= now < t + LATE}
    if not due:
        return log('nothing is due')
    return max(subprocess.run(['/usr/bin/python3', DISPATCH, w]).returncode for w in sorted(due))


def node(script, data):
    """Data goes in by stdin: a stream key on the command line would show in the process list."""
    return subprocess.run([NODE, os.path.join(HERE, script)], input=json.dumps(data), text=True).returncode


def agent(plan, job):
    out = os.path.join(HOME, f'Library/Logs/fccla-christmas-eve-{job}.log')
    return {'Label': f'org.fccla.christmas-eve.{job}',
            'ProgramArguments': ['/usr/bin/python3', os.path.join(INSTALLED, 'xmas.py'), 'run', job],
            'StartCalendarInterval': [{'Month': t.month, 'Day': t.day, 'Hour': t.hour, 'Minute': t.minute}
                                      for t in times(plan, job)],
            'RunAtLoad': False, 'StandardOutPath': out, 'StandardErrorPath': out}


def install(plan):
    found = problems(plan, keys())
    if found:
        sys.exit('Not installed. Still to do:\n  - ' + '\n  - '.join(found))
    os.makedirs(INSTALLED, exist_ok=True)
    if os.path.realpath(HERE) != os.path.realpath(INSTALLED):
        for name in FILES:
            shutil.copy2(os.path.join(HERE, name), INSTALLED)
    os.chmod(KEYS, 0o600)
    for job in JOBS:
        path = os.path.join(AGENTS, f'org.fccla.christmas-eve.{job}.plist')
        subprocess.run(['launchctl', 'unload', path], capture_output=True)
        with open(path, 'wb') as f:
            plistlib.dump(agent(plan, job), f)
        subprocess.run(['launchctl', 'load', path], check=True)
        print('timer set:', job)


def uninstall():
    for job in JOBS:
        path = os.path.join(AGENTS, f'org.fccla.christmas-eve.{job}.plist')
        if os.path.exists(path):
            subprocess.run(['launchctl', 'unload', path], capture_output=True)
            os.remove(path)
            print('timer removed:', job)
    for path in (INSTALLED, KEYS):
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.exists(path):
            os.remove(path)


def env(plan):
    """For $GITHUB_ENV. While the plan isn't ready the dates are long past, so the scripts do nothing."""
    until = noon_after(plan).date() + datetime.timedelta(days=1) if plan.get('ready') else datetime.date(2000, 1, 1)
    streams = [f"{s['stream_title']} @ {plan['date']}T{s['start']}" for s in plan['services'] if not s.get('unlisted')]
    shows = [f"{s['video_id']} {plan['date']}T{s['show_from']} {plan['date']}T{s['show_until']}"
             for s in plan['services'] if s.get('show_from') and s.get('video_id')]
    out = [f'RELEASE_NOT_AFTER={until}', f'ORDER_NOT_AFTER={until}']
    for name, lines in (('RELEASE_STREAMS', streams), ('SHOW_BETWEEN', shows)):
        out += [f'{name}<<END_OF_LIST', *lines, 'END_OF_LIST']
    return '\n'.join(out)


def main(argv):
    command = argv[0] if argv else 'check'
    if command == 'uninstall':
        return uninstall()
    plan = load()
    if command == 'env':
        print(env(plan))
    elif command == 'install':
        install(plan)
    elif command == 'run':
        now = datetime.datetime.now()
        return {'tower': run_tower, 'atem': run_atem, 'timestamps': run_timestamps,
                'github': run_github}[argv[1]](plan, now)
    elif command == 'check':
        for t, what, detail in timeline(plan):
            print(f"{t:%a %b %-d  %-I:%M %p}  {what:17} {detail}")
        found = problems(plan, keys())
        print('\nStill to do:\n  - ' + '\n  - '.join(found) if found else '\nEverything is filled in.')
        return 1 if found else 0
    else:
        print(__doc__)
        return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]) or 0)
