"""Copies the Christmas Eve recordings from the ATEM drive to the NAS, a folder per service.

Start it by hand in Terminal and leave the window open: python3 copy_to_nas.py --wait
(macOS does not let the timers write to the NAS.) It holds until 2 AM on the 25th.
Only reads from the ATEM: nothing there is ever deleted or changed.
Each file is written as <name>.partial and renamed once its size matches.
Files already on the NAS are never overwritten. Safe to run again.
  --wait   hold until 2 AM, then run
  --now    skip the date check
  --probe  only test reading the ATEM and writing to the NAS
"""
import datetime
import ftplib
import os
import subprocess
import sys
import time

import xmas

HOST = os.environ.get('ATEM_HOST', '192.168.112.23')
PORT = int(os.environ.get('ATEM_PORT', '21'))
DRIVE = '/FCCLA ATEM'
MOUNT = os.environ.get('NAS_MOUNT', '/Volumes/Public')
PLAN = xmas.load()
DEST = os.path.join(MOUNT, 'NAS Nightly Upload', PLAN['nas_folder'])
SERVICES = {s['recording']: s['nas_folder'] for s in PLAN['services']}
START, END = xmas.at(PLAN, '02:00') + datetime.timedelta(days=1), xmas.noon_after(PLAN)


def log(m):
    print(datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), m, flush=True)


def connect():
    f = ftplib.FTP()
    f.connect(HOST, PORT, timeout=60)
    f.login()
    f.voidcmd('TYPE I')
    return f


def listing(f, path):
    lines = []
    f.cwd(path)
    f.retrlines('LIST', lines.append)
    for l in lines:
        p = l.split(None, 8)
        if len(p) == 9 and not p[8].startswith('.'):
            yield p[8], l[0] == 'd', int(p[4])


def walk(f, path, rel=''):
    for name, is_dir, size in list(listing(f, path)):
        r = os.path.join(rel, name)
        if is_dir:
            yield from walk(f, path + '/' + name, r)
        else:
            yield r, size


def folder_for(rel):
    top = rel.split('/')[0]
    for prefix, folder in SERVICES.items():
        if top.startswith(prefix):
            return folder
    return None


def nas_ready():
    if not os.path.ismount(MOUNT) or not os.path.isdir(os.path.dirname(DEST)):
        return False
    os.makedirs(DEST, exist_ok=True)
    return True


def recording_now():
    """Why the ATEM can't be read from yet, or None."""
    if 'ATEM_HOST' in os.environ:      # a test server
        return None
    out = subprocess.run([xmas.NODE, os.path.join(xmas.HERE, 'atem.js'), 'status'],
                         capture_output=True, text=True).stdout
    if 'STATUS idle' in out:
        return None
    return 'waiting: the ATEM is ' + ('still recording' if 'STATUS recording' in out else 'not answering')


def files_on_atem():
    f = connect()
    try:
        return sorted(walk(f, DRIVE))
    finally:
        f.close()


def wait_until_ready():
    said = None
    while True:
        why = None if nas_ready() else 'waiting: the NAS is not connected on this Mac'
        why = why or recording_now()
        if not why:
            return True
        if why != said:
            log(why)
            said = why
        if '--now' not in sys.argv and datetime.datetime.now() >= END:
            return False
        time.sleep(30)


def copy(rel, size, dest):
    """Copy one file, resuming a partial one. Returns when the size matches."""
    part = dest + '.partial'
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if have > size:
        have = 0
    if have < size or size == 0:
        f = connect()
        try:
            with open(part, 'r+b' if have else 'wb') as o:
                o.seek(have)
                f.retrbinary('RETR ' + DRIVE + '/' + rel, o.write, 4 << 20, rest=have or None)
        finally:
            f.close()
    got = os.path.getsize(part)
    if got != size:
        raise IOError(f'size is {got}, expected {size}')
    if os.path.exists(dest):
        raise IOError('a file with this name appeared on the NAS')
    os.rename(part, dest)


def probe():
    f = connect()
    names = [n for n, _, _ in listing(f, DRIVE)]
    f.close()
    t = os.path.join(DEST, '.copy-test')
    with open(t, 'wb') as o:
        o.write(b'x' * 1024)
    ok = os.path.getsize(t) == 1024
    os.remove(t)
    log(f'probe: ATEM drive readable ({len(names)} items), NAS writable: {ok}')


def main():
    if '--probe' in sys.argv:
        return probe()
    if '--wait' in sys.argv:
        log(f'holding until {START}')
        while datetime.datetime.now() < START:
            time.sleep(20)
    if '--now' not in sys.argv and not START <= datetime.datetime.now() < END:
        return log('outside the schedule, nothing copied')
    log('starting')
    if not wait_until_ready():
        return log('FAILED: gave up at noon, nothing more copied')
    files = files_on_atem()
    for top in sorted({r.split('/')[0] for r, _ in files if not folder_for(r)}):
        log(f'NOT COPIED, name matches no service: {top}')
    todo = [(r, s, folder_for(r)) for r, s in files if folder_for(r)]
    log(f'{len(todo)} files, {sum(s for _, s, _ in todo) / 1e9:.1f} GB to check')
    good, bad = {}, []
    for rel, size, folder in todo:
        dest = os.path.join(DEST, folder, rel)
        for attempt in range(1, 6):
            try:
                if os.path.exists(dest):
                    if os.path.getsize(dest) != size:
                        bad.append(rel)
                        log(f'NOT COPIED, a different file is already there: {folder}/{rel}')
                        break
                else:
                    t = time.time()
                    copy(rel, size, dest)
                    log(f'copied {folder}/{rel} ({size / 1e9:.2f} GB, {time.time() - t:.0f} s)')
                good[folder] = good.get(folder, 0) + 1
                break
            except (OSError, EOFError, ftplib.Error) as e:
                log(f'attempt {attempt} failed for {rel}: {e}')
                if attempt == 5:
                    bad.append(rel)
                else:
                    time.sleep(60)
                    wait_until_ready()
    for folder in SERVICES.values():
        log(f'{folder}: {good.get(folder, 0)} files on the NAS with matching sizes')
        if not good.get(folder):
            log(f'WARNING: nothing found on the ATEM for {folder}')
    log(f'FINISHED WITH {len(bad)} PROBLEMS' if bad else 'FINISHED, all sizes match')


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        log(f'FAILED: {type(e).__name__}: {e}')
        sys.exit(1)
