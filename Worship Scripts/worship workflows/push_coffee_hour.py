#!/usr/bin/env python3
"""
Push the upcoming Coffee Hour room to the Content-Display remote control
server, so the on-screen announcement matches where Coffee Hour really is.

Runs on the self-hosted Studio-Mini runner (the same machine the Content
Display server runs on) via .github/workflows/push_coffee_hour.yml, after
every worship-script check, on Fridays, and on Sunday mornings as a backstop.

Where the room comes from, for the soonest worship script dated today or
later:
  1. The church calendar (published Outlook ICS feed): that Sunday's
     "M/D Facilities Set Up" event. Facilities name the room in the Sunday
     Memo ("Coffee Hour (Mayflower, Barnum if raining)") and/or in a room
     heading ("Mayflower | Morning Drinks (9:00am) and Coffee Hour (12:00pm)").
     These entries are only posted some weeks.
  2. The worship script's coffeeHourRoom (parsed by update_worship_scripts.py).
  3. DEFAULT_ROOM.

When both the calendar and the script name a room and they disagree, the
calendar's room is shown and Cameron gets one iMessage about it (from
Friday through Sunday, once per Sunday and pair of rooms) to decide. If he
changes the text in the control app, that choice stands: the forced Sunday
backstop doesn't override it in a week with a disagreement.

A normal run only pushes when the text differs from the last one it pushed,
so a manual edit made in the control app during the week isn't clobbered
every hour. --force (the Sunday backstop) always pushes, except as above.

Env:
  CONTENT_DISPLAY_URL        base URL of the server (default http://localhost:1031)
  COFFEE_HOUR_STATE          file recording the last pushed text
                             (default ~/.cache/content-display-coffee-hour.txt)
  COFFEE_HOUR_NOTIFY_STATE   file recording the disagreements already texted
                             (default ~/.cache/content-display-coffee-hour-notified.json)
  COFFEE_HOUR_DRY_RUN=1      print what would be pushed/texted; send nothing
"""

import json
import os
import re
import sys
import urllib.request
from datetime import date, datetime

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, os.pardir, os.pardir))
EVENT_DATA_DIR = os.path.join(REPO_ROOT, 'Utilities', 'Scheduling', 'Event Data')
WORSHIP_SCRIPTS_FILE = os.path.join(SCRIPT_DIR, os.pardir, 'worship_scripts.json')
DEFAULT_ROOM = 'Mayflower Courtyard'
SERVER_URL = os.environ.get('CONTENT_DISPLAY_URL', 'http://localhost:1031')
STATE_FILE = os.environ.get(
    'COFFEE_HOUR_STATE',
    os.path.expanduser('~/.cache/content-display-coffee-hour.txt'),
)
NOTIFY_STATE_FILE = os.environ.get(
    'COFFEE_HOUR_NOTIFY_STATE',
    os.path.expanduser('~/.cache/content-display-coffee-hour-notified.json'),
)
DRY_RUN = os.environ.get('COFFEE_HOUR_DRY_RUN') == '1'

# Disagreements are texted from Friday (weekday 4) on, for a service at most
# this many days away.
NOTIFY_FROM_WEEKDAY = 4
NOTIFY_WITHIN_DAYS = 3

# The calendar and the scripts use short or long names for the same rooms;
# these map (by first word) to the text the display shows.
ROOM_NAMES = {
    'mayflower': 'Mayflower Courtyard',
    'barnum': 'Barnum',
}


def canonical_room(room):
    """'Mayflower' / 'mayflower courtyard' -> 'Mayflower Courtyard',
    'Barnum Room' -> 'Barnum'; anything else is returned tidied."""
    if not room:
        return None
    room = re.sub(r'\s+', ' ', room).strip(' .:;-')
    if not room:
        return None
    first = room.split(' ')[0].lower()
    return ROOM_NAMES.get(first, room)


def upcoming_script(worship_scripts, today):
    """Returns (date_key, script_room) for the soonest script on/after
    today; script_room is None when it doesn't mention Coffee Hour.
    Returns (None, None) when there is no upcoming script."""
    for key in sorted(worship_scripts):
        if key < today:
            continue
        room = (worship_scripts[key] or {}).get('coffeeHourRoom')
        return key, canonical_room(room)
    return None, None


# --------------------------------------------------------------------------
# Calendar
# --------------------------------------------------------------------------

_MEMO_RE = re.compile(r'Coffee Hour\s*\(([^)\n]*)\)', re.I)
_HEADING_RE = re.compile(r'^[ \t]*([^|\n*]+?)[ \t]*\|[^\n]*\bCoffee Hour\b', re.I | re.M)


def room_from_notes(notes):
    """Pulls the Coffee Hour room out of a facilities set-up note.
    Returns (room, alternate) - alternate is e.g. 'Barnum if raining' - or
    (None, None) when the note doesn't place Coffee Hour anywhere."""
    for m in _MEMO_RE.finditer(notes or ''):
        inside = m.group(1).strip()
        if not inside or re.match(r'\d', inside):  # "(12:00pm)" is a time
            continue
        parts = [p.strip() for p in re.split(r'[,;]', inside) if p.strip()]
        room = canonical_room(parts[0])
        if room and not re.search(r'\bset-?up\b', parts[0], re.I):
            return room, (', '.join(parts[1:]) or None)
    m = _HEADING_RE.search(notes or '')
    if m:
        return canonical_room(m.group(1)), None
    return None, None


def calendar_room(events, service_date):
    """(room, alternate) from the calendar events on service_date
    ('YYYY-MM-DD'), preferring the facilities set-up entry."""
    same_day = [e for e in events if e['date'] == service_date]
    same_day.sort(key=lambda e: 'facilit' not in e['summary'].lower())
    for event in same_day:
        room, alternate = room_from_notes(event['description'])
        if room:
            return room, alternate
    return None, None


def fetch_calendar_events():
    """All calendar events, or None when the feed can't be read."""
    sys.path.insert(0, EVENT_DATA_DIR)
    try:
        import sync_calendar_notes
        return list(sync_calendar_notes.fetch_events().values())
    except Exception as e:
        print(f"WARNING: could not read the church calendar ({e}); using the worship script.")
        return None


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

def read_last_pushed():
    try:
        with open(STATE_FILE, 'r') as f:
            return f.read()
    except OSError:
        return None


def write_last_pushed(text):
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, 'w') as f:
            f.write(text)
    except OSError as e:
        print(f"WARNING: could not record last pushed text in {STATE_FILE}: {e}")


def load_notified():
    try:
        with open(NOTIFY_STATE_FILE, 'r') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_notified(notified):
    try:
        os.makedirs(os.path.dirname(NOTIFY_STATE_FILE), exist_ok=True)
        with open(NOTIFY_STATE_FILE, 'w') as f:
            json.dump(notified, f, indent=2)
    except OSError as e:
        print(f"WARNING: could not record the notice in {NOTIFY_STATE_FILE}: {e}")


# --------------------------------------------------------------------------
# Disagreement notice
# --------------------------------------------------------------------------

def should_notify(today, service_date):
    """True Friday through Sunday for a Sunday service; for a service on
    another day (Christmas Eve), from two days before it."""
    t = date.fromisoformat(today)
    s = date.fromisoformat(service_date)
    days_out = (s - t).days
    if s.weekday() != 6:
        return 0 <= days_out <= 2
    return 0 <= days_out <= NOTIFY_WITHIN_DAYS and t.weekday() >= NOTIFY_FROM_WEEKDAY


def disagreement_message(service_date, cal_room, alternate, script_room):
    d = date.fromisoformat(service_date)
    when = f"{d.strftime('%a')} {d.month}/{d.day}"
    cal = cal_room + (f" ({alternate})" if alternate else '')
    return (
        f"☕ Coffee Hour for {when}: the church calendar says {cal}, but the "
        f"worship script says {script_room}. The screens are showing "
        f"\"{cal_room}\" (from the calendar). To use {script_room} instead, "
        f"change it in the Content Display control app; the Sunday-morning "
        f"push won't overwrite it this week."
    )


def notify_disagreement(service_date, cal_room, alternate, script_room):
    """Texts Cameron once per Sunday and pair of rooms."""
    key = f"{service_date}|{cal_room}|{script_room}"
    notified = load_notified()
    if key in notified:
        print(f"Already texted about this disagreement on {notified[key]}.")
        return
    message = disagreement_message(service_date, cal_room, alternate, script_room)
    if DRY_RUN:
        print(f"[dry run] would text: {message}")
        return
    sys.path.insert(0, EVENT_DATA_DIR)
    cwd = os.getcwd()
    try:
        from send_imessage import send_imessage
        os.chdir(REPO_ROOT)  # send_imessage reads team_phones.json relative to the repo root
        send_imessage(message)
    except Exception as e:
        print(f"ERROR: could not text the disagreement: {e}")
        return
    finally:
        os.chdir(cwd)
    notified = {k: v for k, v in notified.items() if k[:10] >= service_date[:10]}
    notified[key] = datetime.now().isoformat(timespec='minutes')
    save_notified(notified)


# --------------------------------------------------------------------------

def main():
    force = '--force' in sys.argv[1:]
    today = datetime.now().strftime('%Y-%m-%d')

    try:
        with open(WORSHIP_SCRIPTS_FILE, 'r') as f:
            worship_scripts = json.load(f)
    except Exception as e:
        print(f"ERROR: could not read {WORSHIP_SCRIPTS_FILE}: {e}")
        sys.exit(1)

    date_key, script_room = upcoming_script(worship_scripts, today)
    if not date_key:
        print(f"No worship script on/after {today}; leaving display as-is.")
        return
    service_date = date_key[:10]  # "2026-12-24 8pm" -> "2026-12-24"

    events = fetch_calendar_events()
    cal_room, alternate = calendar_room(events, service_date) if events else (None, None)
    print(f"Coffee Hour for {date_key}: calendar={cal_room!r}"
          f"{f' ({alternate})' if alternate else ''}, script={script_room!r}")

    disagree = bool(cal_room and script_room and cal_room != script_room)
    if disagree:
        if should_notify(today, service_date):
            notify_disagreement(service_date, cal_room, alternate, script_room)
        else:
            print("Calendar and script disagree; the notice goes out from Friday.")
        if force:
            print("Not forcing the push this week, so a choice made in the control app stands.")
            force = False

    room = cal_room or script_room or DEFAULT_ROOM
    text = f"Join us for Coffee Hour in {room}!"
    if not force and read_last_pushed() == text:
        print(f"Coffee Hour text for {date_key} unchanged since last push ({text!r}); skipping.")
        return

    print(f"Pushing Coffee Hour text for {date_key}: {text!r}")
    if DRY_RUN:
        print("[dry run] not pushing.")
        return

    body = json.dumps({'text': text}).encode('utf-8')
    req = urllib.request.Request(
        f"{SERVER_URL}/api/coffee-hour",
        data=body,
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            print(f"Content-Display server responded HTTP {resp.getcode()}")
    except Exception as e:
        print(f"ERROR: failed to push to Content-Display server: {e}")
        sys.exit(1)

    write_last_pushed(text)


if __name__ == '__main__':
    main()
