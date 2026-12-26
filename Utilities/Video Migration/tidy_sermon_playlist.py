"""List the sermon playlist, or tidy it: full streams out, sermons newest first by service date.

APPLY unset: only reports, and writes REPORT_PATH: every item in its present order with
what is known about it, which is also the copy to put it back from.
APPLY=true: removes the full streams from the playlist (the videos stay on YouTube), then
moves the fewest items that puts the rest in order. Safe to run again if it stops part way.

A sermon's date is, in this order: DATES_PATH's; the website's lists; the livestream its
description links; a date written in its title or description; the Sunday on or before its upload.
"""
import json
import os
import re
import sys
import time
from bisect import bisect_left
from datetime import date, datetime, timedelta

import pytz

import sermon_playlist

HERE = os.path.dirname(os.path.abspath(__file__))
# {video id: "YYYY-MM-DD", or with "T20:00" for one of several that day}: sermons uploaded long
# after they were preached, read off the livestreams' chapters; or "remove".
DATES_PATH = os.path.join(HERE, 'sermon_dates.json')
TZ = pytz.timezone('America/Los_Angeles')
STREAM_MINUTES = 45
MOST_AT_ONCE = 10  # on the daily run; more changes than this looks like a fault
MONTHS = 'January February March April May June July August September October November December'.split()


def minutes(duration):
    h, m, s = (int(x or 0) for x in re.fullmatch(r'P(?:0D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?', duration or 'P').groups())
    return h * 60 + m + s / 60


def written_dates(text):
    found = [(int(y) % 100, int(m), int(d)) for m, d, y in
             re.findall(r'(?<![\d/.-])(\d{1,2})[/.-](\d{1,2})[/.-](20\d\d|\d\d)(?!\d)', text)]
    found += [(int(y) % 100, MONTHS.index(m) + 1, int(d)) for m, d, y in
              re.findall(rf"({'|'.join(MONTHS)})\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d\d)", text)]
    days = set()
    for y, m, d in found:
        try:
            days.add(date(2000 + y, m, d))
        except ValueError:
            pass
    return sorted(days)


def is_stream(video):
    """Long and streamed live. Anything else is left in the playlist."""
    return 'liveStreamingDetails' in video and minutes(video['contentDetails'].get('duration')) >= STREAM_MINUTES


def sermon_date(video, ranks, streams, overrides):
    """(date, how it was found)"""
    if video['id'] in overrides:
        return overrides[video['id']], 'by hand'
    if video['id'] in ranks:
        return ranks[video['id']][0], 'website'
    text = video['snippet']['title'] + '\n' + video['snippet'].get('description', '')
    linked = {streams[i] for i in re.findall(r'(?:v=|youtu\.be/|/live/)([\w-]{11})', text) if i in streams}
    if len(linked) == 1:
        return linked.pop(), 'linked stream'
    uploaded = datetime.fromisoformat(video['snippet']['publishedAt'].replace('Z', '+00:00')).astimezone(TZ).date()
    written = [d for d in written_dates(text) if d <= uploaded]
    if len(written) == 1:
        return written[0], 'written date'
    return uploaded - timedelta(days=(uploaded.weekday() + 1) % 7), 'Sunday before the upload'


def moves(ranks):
    """Indexes to leave alone: the longest run already newest first. The others are moved."""
    tails, at, before = [], [], [None] * len(ranks)
    keys = [-r for r in ranks]  # equal ones may stay as they are
    for i, k in enumerate(keys):
        j = bisect_left(tails, k + 1)
        if j == len(tails):
            tails.append(k)
            at.append(i)
        else:
            tails[j], at[j] = k, i
        before[i] = at[j - 1] if j else None
    keep, i = set(), at[-1] if at else None
    while i is not None:
        keep.add(i)
        i = before[i]
    return keep


def plan(rows):
    """[(item, new index)] to do one after another, each index as it is at that moment.
    rows: {'id', 'date'} in the present order."""
    order = sorted({r['date'] for r in rows})
    keep = moves([order.index(r['date']) for r in rows])
    now, todo = list(rows), []
    settled = {rows[i]['id'] for i in keep}
    for row in [r for i, r in enumerate(rows) if i not in keep]:
        rest = [r for r in now if r is not row]
        fixed = [i for i, r in enumerate(rest) if r['id'] in settled and r['date'] < row['date']]
        above = [i for i, r in enumerate(rest) if r['id'] in settled and r['date'] >= row['date']]
        to = fixed[0] if fixed else (above[-1] + 1 if above else 0)
        now = rest[:to] + [row] + rest[to:]
        settled.add(row['id'])
        todo.append((row, to))
    return todo, now


def main():
    import migrate_videos
    youtube = migrate_videos.get_youtube_service()
    overrides = {}
    if os.path.exists(DATES_PATH):
        with open(DATES_PATH, encoding='utf-8') as f:
            overrides = json.load(f)
    out = {v for v, d in overrides.items() if d == 'remove'}
    overrides = {v: d for v, d in overrides.items() if d != 'remove'}

    items, token = [], None
    while True:
        page = youtube.playlistItems().list(part='snippet,status', playlistId=sermon_playlist.PLAYLIST_ID,
                                            maxResults=50, pageToken=token).execute()
        items += page.get('items', [])
        token = page.get('nextPageToken')
        if not token:
            break
    ids = [i['snippet']['resourceId']['videoId'] for i in items]
    videos = {}
    for n in range(0, len(ids), 50):
        for v in youtube.videos().list(part='snippet,contentDetails,status,liveStreamingDetails',
                                       id=','.join(ids[n:n + 50])).execute().get('items', []):
            videos[v['id']] = v

    ranks = sermon_playlist.known_ranks()
    streams = {v: r[0] for v, r in ranks.items() if r[1] == 0}
    for v in videos.values():  # older streams, which the website's list doesn't have
        live = v.get('liveStreamingDetails', {})
        began = live.get('actualStartTime') or live.get('scheduledStartTime')
        if is_stream(v) and v['id'] not in streams and began:
            streams[v['id']] = datetime.fromisoformat(began.replace('Z', '+00:00')).astimezone(TZ).date()
    rows = []
    for item, video_id in zip(items, ids):
        v = videos.get(video_id)
        row = {'item': item['id'], 'id': video_id, 'title': item['snippet']['title'],
               'added': item['snippet']['publishedAt'][:10], 'stream': False, 'date': None, 'how': 'not available'}
        if v:
            row.update(minutes=round(minutes(v['contentDetails'].get('duration'))), published=v['snippet']['publishedAt'][:10],
                       live='liveStreamingDetails' in v, privacy=v['status']['privacyStatus'],
                       stream=is_stream(v) or video_id in out, date=streams.get(video_id), how='stream')
            if not row['stream']:
                when, row['how'] = sermon_date(v, ranks, streams, overrides)
                row['date'] = str(when)  # as text, a time of day sorts after the day alone
        rows.append(row)

    if os.environ.get('REPORT_PATH'):
        with open(os.environ['REPORT_PATH'], 'w', encoding='utf-8') as f:
            json.dump(rows, f, indent=1, ensure_ascii=False, default=str)
    for n, r in enumerate(rows, 1):
        print(f"{n}\t{'STREAM' if r['stream'] else 'sermon'}\t{r['date']}\t{r['how']}\t{r.get('minutes')}m\tpub {r.get('published')}"
              f"\tadded {r['added']}\t{r.get('privacy')}\t{r['id']}\t{r['title']}")
    remove, stay = [r for r in rows if r['stream']], [r for r in rows if not r['stream']]
    unknown = [r for r in stay if not r['date']]
    if unknown:
        print(f'No date for {len(unknown)}: set them in sermon_dates.json.')
        return 1 if os.environ.get('APPLY') == 'true' else 0
    todo, after = plan(stay)
    assert [r['date'] for r in after] == sorted((r['date'] for r in after), reverse=True)
    print(f'{len(remove)} streams to remove, {len(todo)} of {len(stay)} sermons to move:')
    for row, to in todo:
        print(f"  {row['date']}  {row['title']}  -> {to + 1}")
    if os.environ.get('APPLY') != 'true':
        return 0
    if os.environ.get('DAILY') == 'true' and len(remove) + len(todo) > MOST_AT_ONCE:
        print('Too many changes for a daily run. Check them, then run it by hand with "apply".')
        return 1
    for row in remove:
        youtube.playlistItems().delete(id=row['item']).execute()
        print(f"Removed {row['id']}  {row['title']}")
    for row, to in todo:
        youtube.playlistItems().update(part='snippet', body={'id': row['item'], 'snippet': {
            'playlistId': sermon_playlist.PLAYLIST_ID, 'position': to,
            'resourceId': {'kind': 'youtube#video', 'videoId': row['id']}}}).execute()
        print(f"Moved {row['id']} to {to + 1}")
    for _ in range(6):  # YouTube takes a moment to show the changes
        right = [v for v, _, _ in sermon_playlist.items(youtube)] == [r['id'] for r in after]
        if right:
            break
        time.sleep(20)
    print('The playlist is as planned.' if right else 'The playlist is NOT as planned.')
    return 0 if right else 1


if __name__ == '__main__':
    sys.exit(main())
