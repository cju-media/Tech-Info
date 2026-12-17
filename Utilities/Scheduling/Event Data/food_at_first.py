"""
Works out, for a date, whether there is a Food@First (F@F), whether it needs
TVs, and where it is, from the church's published Outlook calendar.

F@F has no calendar event of its own. It appears inside that Sunday's
all-day "M/D Facilities Set Up" event, which is only posted some weeks:

    Stuart Hall | Food@First (11:30am-1:30pm):      <- room heading
      *   (160) chairs in rows ...
      *   TV set up opposite end from stage         <- TVs, when needed
    Sunday Memo | June 7, 2026
    Happening today:
      *   Food@First (Stuart Hall)                  <- memo line

Rules:
  F@F  yes      a room heading or a "Happening today" line names it (or a
                calendar event is titled Food@First).
       no       the set-up entry is complete (room headings and a "Happening
                today" list) and doesn't have it, or it says it's cancelled.
       likely / no set-up entry: a guess from the usual 1st and 3rd Sundays
       unlikely (stated in the 2026-12-06 worship script), labelled as one.
       unknown  anything else: partial entry, "moved", contradictory, wrong
                date in the title.
  TVs  yes/no   from a TV line inside the F@F section only; other rooms' TVs
                and passing mentions ("F@F closet") don't count. Unknown when
                that section has no TV line.

Run as a script, writes food_at_first.json for index.html, which can't read
the calendar itself (no CORS). If the calendar can't be read it exits 1 and
leaves the last good file in place. send_weekly_schedule.py calls
status_line(), which reads the calendar live and falls back to that file.

Env:
    DRY_RUN   "1" (default) = print only. "0" = write food_at_first.json.
"""

import datetime
import json
import os
import re
import sys

OUTPUT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           'food_at_first.json')
PAST_DAYS = 60
FUTURE_DAYS = 365

_NAME = r'(?:food\s*(?:@|at)\s*first|f\s*@\s*f)\b'
# The name as an item of its own: "Food@First (11:30am)", not "F@F closet".
_ITEM = _NAME + r'(?=\s*(?:$|[(,:;.+&/|–-]|and\b))'
_ANY_RE = re.compile(r'(?<!\w)' + _NAME, re.I)
_ITEM_RE = re.compile(r'(?<!\w)' + _ITEM, re.I)
_STORAGE_RE = re.compile(r'(?<!\w)' + _NAME + r'\s+(?:closet|storage)\b', re.I)
_OFF_RE = re.compile(r'\bno\s+' + _NAME + r'|' + _NAME + r'.*\bcancell?ed\b|\bcancell?ed\b.*' + _NAME, re.I)
_MOVED_RE = re.compile(r'\b(?:moved|postponed|rescheduled)\b', re.I)
_SETUP_RE = re.compile(r'\bfacilit\w+\s+set[\s-]?up\b', re.I)
_CANCELLED_TITLE_RE = re.compile(r'^\s*cancell?ed\b', re.I)
_HEADING_RE = re.compile(r'^\s*([^|*•·]+?)\s*\|\s*(.+)$')
_TIME_RE = re.compile(r'\d{1,2}(?::\d{2})?\s*(?:am|pm)?\s*[-–]\s*\d{1,2}(?::\d{2})?\s*(?:am|pm)', re.I)
_TV_RE = re.compile(r'\b(?:TVs?|televisions?)\b', re.I)
_NO_TV_RE = re.compile(
    r'\b(?:no|without)\s+(?:\w+\s+)?(?:TVs?|televisions?)\b|'
    r'\b(?:TVs?|televisions?)\b.*\b(?:not\s+(?:needed|required|necessary)|n/a|none)\b|'
    r"\b(?:do\s+not|don['’]t)\s+need\b.*\b(?:TVs?|televisions?)\b", re.I)


def _lines(notes):
    """Note lines as (is_bullet, text). Outlook often puts a bullet's text on
    the line after its '*', so those are joined first."""
    notes = re.sub(r'^([ \t]*[*•·])[ \t]*\n+[ \t]*(?=\S)', r'\1 ', notes or '', flags=re.M)
    out = []
    for line in notes.split('\n'):
        text = re.sub(r'^[\s*•·]+', '', line).strip()
        if text:
            out.append((bool(re.match(r'\s*[*•·]', line)), text))
    return out


def _places(text):
    """Places in a memo line's brackets: 'Food@First (Stuart Hall, Barnum if
    raining)' -> ['Stuart Hall', 'Barnum if raining']; times are skipped."""
    m = re.search(r'\(([^)]*)\)', text)
    parts = [p.strip() for p in re.split(r'[,;]', m.group(1))] if m else []
    return [p for p in parts if p and not re.match(r'\d|set[\s-]?up\b', p, re.I)]


def _blank(happening, reason):
    return {'happening': happening, 'tvs': 'unknown', 'location': None,
            'time': None, 'tv_note': None, 'reason': reason}


def parse_setup_notes(notes):
    """F@F status from one Facilities Set Up description."""
    lines = _lines(notes)
    rooms, memo_places, tv_lines = [], [], []
    named = off = moved = False
    headings = memo_items = 0
    stray = time = None
    section = None            # 'faf', 'memo' or None
    after_memo_mention = False

    for bullet, text in lines:
        heading = None if bullet else _HEADING_RE.match(text)
        follows_mention, after_memo_mention = after_memo_mention, False
        if heading:
            section = None
            if not re.match(r'sunday memo\b', heading.group(1), re.I):
                headings += 1
        elif re.match(r'happening today\b', text, re.I):
            section = 'memo'
            continue
        elif section == 'memo' and not bullet:
            section = None    # "Sanctuary Count:", "Staff Notes:"
        if section == 'memo':
            memo_items += 1

        if _ANY_RE.search(text):
            if _OFF_RE.search(text):
                off = True
                stray = text
                if heading:
                    section = 'off'
                continue
            in_heading = heading and _ITEM_RE.search(heading.group(2))
            in_memo = section == 'memo' and _ITEM_RE.match(text)
            if in_heading or in_memo:
                named = True
                if _MOVED_RE.search(text):
                    moved = True
                    stray = text
                t = _TIME_RE.search(text[_ITEM_RE.search(text).end():])
                time = time or (t.group(0) if t else None)
                if in_heading:
                    section = 'faf'
                    rooms.append(heading.group(1).strip())
                else:
                    memo_places.append(_places(text))
                    after_memo_mention = True
            elif not _STORAGE_RE.search(text):
                stray = stray or text
        elif section == 'faf' and _TV_RE.search(text):
            tv_lines.append(text)
        elif follows_mention and re.match(r'rain\b', text, re.I):
            memo_places[-1].append(text)

    if moved or (named and off):
        return _blank('unknown', f'the set-up entry says "{stray}"')
    if off:
        return _blank('no', f'the set-up entry says "{stray}"')
    if not named:
        if stray:
            return _blank('unknown', f'the set-up entry mentions "{stray}"')
        if headings and memo_items:
            return _blank('no', "not in that Sunday's set-up entry")
        return _blank('unknown', 'the set-up entry looks incomplete')

    status = _blank('yes', 'in the set-up entry')
    status['time'] = time
    where = list(dict.fromkeys(rooms))
    extras = []
    for places in memo_places:
        extras += places[1:]
        if places and not any(_same_room(places[0], r) for r in where):
            where.append(places[0])
    if where:
        status['location'] = ' or '.join(where)
        if len(where) > 1:
            status['location'] += ' (the set-up entry lists both)'
        elif extras:
            status['location'] += f" ({'; '.join(dict.fromkeys(extras))})"
    return _add_tvs(status, tv_lines)


def _add_tvs(status, tv_lines):
    if tv_lines:
        says_no = {bool(_NO_TV_RE.search(t)) for t in tv_lines}
        status['tvs'] = 'unknown' if len(says_no) > 1 else ('no' if says_no == {True} else 'yes')
        status['tv_note'] = '; '.join(tv_lines)
    return status


def _same_room(a, b):
    a, b = a.lower(), b.lower()
    return a.startswith(b) or b.startswith(a)


def _title_date_wrong(summary, iso):
    m = re.match(r'\s*(\d{1,2})/(\d{1,2})\b', summary)
    return bool(m) and (int(m.group(1)), int(m.group(2))) != (int(iso[5:7]), int(iso[8:10]))


def usual_pattern(iso):
    """Guess for a date with no set-up entry: 1st and 3rd Sundays."""
    d = datetime.date.fromisoformat(iso)
    if d.weekday() != 6:
        return _blank('unknown', 'not on the church calendar')
    usual = (d.day - 1) // 7 in (0, 2)
    status = _blank('likely' if usual else 'unlikely',
                    'not on the church calendar; usually 1st and 3rd Sundays')
    status['tvs'] = 'likely' if usual else 'unlikely'
    return status


def status_for(events, iso):
    """F@F status for 'YYYY-MM-DD' from fetch_events() values."""
    found = []
    for e in events:
        if e['date'] != iso:
            continue
        title = re.sub(r'^\s*cancell?ed(?: event)?:?\s*', '', e['summary'], flags=re.I)
        cancelled = bool(_CANCELLED_TITLE_RE.match(e['summary']))
        if _ITEM_RE.match(title):
            if cancelled:
                found.append(_blank('no', 'its calendar event is cancelled'))
                continue
            status = _blank('yes', 'has its own calendar event')
            status['location'] = e['location'] or None
            found.append(_add_tvs(status, [t for _b, t in _lines(e['description'])
                                           if _TV_RE.search(t)]))
        elif _SETUP_RE.search(title) and not cancelled:
            # A dated "M/D Facilities Set Up" is the Sunday one; undated
            # set-up blocks belong to other events.
            if not re.match(r'\s*\d{1,2}/\d{1,2}\b', title):
                continue
            if _title_date_wrong(title, iso):
                found.append(_blank('unknown', f'the set-up entry is titled "{title.strip()}"'))
            else:
                found.append(parse_setup_notes(e['description']))
    if not found:
        return usual_pattern(iso)
    answers = {s['happening'] for s in found}
    if {'yes', 'no'} <= answers:
        return _blank('unknown', 'calendar entries for this date disagree')
    for answer in ('yes', 'unknown', 'no'):
        for s in found:
            if s['happening'] == answer:
                return s


def describe(status):
    """The wording used on the schedule page and in the iMessage digest."""
    h, reason = status['happening'], status['reason']
    if h == 'no':
        return f'Food at First: no ({reason})'
    if h == 'unlikely':
        return f'Food at First: unlikely (a guess: {reason})'
    if h == 'likely':
        return (f'Food at First: likely (a guess: {reason})\n'
                'TVs: assume needed until the calendar says\n'
                'Location: not listed yet')
    if h == 'unknown':
        return f'Food at First: unknown ({reason})\nTVs: unknown, please check'
    tvs = {'yes': 'needed', 'no': 'not needed'}.get(
        status['tvs'], 'not clear on the calendar, please check' if status['tv_note']
        else 'not mentioned on the calendar, please check')
    if status['tv_note']:
        tvs += f" (\"{status['tv_note']}\")"
    return '\n'.join([
        'Food at First: yes' + (f", {status['time']}" if status['time'] else ''),
        f"Location: {status['location'] or 'not listed on the calendar, please check'}",
        f'TVs: {tvs}'])


def read_calendar():
    """All calendar events; raises when the feed is unreachable or empty."""
    from sync_calendar_notes import fetch_events
    events = list(fetch_events().values())
    if not events:
        raise ValueError('the calendar feed had no events in it')
    return events


def status_line(target_date):
    """describe() for a date: live calendar, else the last published
    food_at_first.json, else a labelled guess."""
    iso = target_date.strftime('%Y-%m-%d')
    try:
        return describe(status_for(read_calendar(), iso))
    except Exception as e:
        print(f"WARNING: could not read the church calendar ({e}).")
    try:
        with open(OUTPUT_FILE, encoding='utf-8') as f:
            return json.load(f)[iso]['text'] + "\n(Couldn't reach the church calendar; this is the last saved copy.)"
    except (OSError, ValueError, KeyError):
        status = usual_pattern(iso)
        status['reason'] = "couldn't reach the church calendar; usually 1st and 3rd Sundays"
        return describe(status)


def build(events, today):
    """{date: status + text} for every Sunday in the window, plus any other
    date the calendar has a F@F answer for."""
    start = today - datetime.timedelta(days=PAST_DAYS)
    out = {}
    for n in range(PAST_DAYS + FUTURE_DAYS + 1):
        d = start + datetime.timedelta(days=n)
        status = status_for(events, d.isoformat())
        if d.weekday() == 6 or status['reason'] != 'not on the church calendar':
            out[d.isoformat()] = dict(status, text=describe(status))
    return out


def main():
    dry_run = os.environ.get('DRY_RUN', '1') != '0'
    try:
        events = read_calendar()
    except Exception as e:
        print(f"ERROR: could not read the church calendar ({e}); keeping the last {os.path.basename(OUTPUT_FILE)}.")
        sys.exit(1)
    data = build(events, datetime.date.today())
    for iso, status in data.items():
        if status['happening'] not in ('likely', 'unlikely'):
            print(iso, status['text'].replace('\n', ' | '))
    if dry_run:
        print(f"[dry run] {len(data)} dates; not writing {OUTPUT_FILE}")
        return
    with open(OUTPUT_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write('\n')
    print(f"Wrote {len(data)} dates to {OUTPUT_FILE}")


if __name__ == '__main__':
    main()
