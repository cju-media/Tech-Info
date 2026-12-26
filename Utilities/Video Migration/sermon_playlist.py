"""The sermon playlist on YouTube, kept in order of service date.

The playlist must be set to Manual sorting in YouTube Studio: one that sorts itself takes
no positions, and one set to Manual puts a video added without a position at the end.
"""
import json
import os
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
SERMON_LIST_PATH = os.path.join(os.path.dirname(os.path.dirname(HERE)), 'Youtube Processing', 'sermon_videos.json')
BACKLOG_PATH = os.path.join(HERE, 'sermon_backlog.json')  # until it is done and deleted
PLAYLIST_ID = 'PLGtiSp5WvUc9v95hvMCERRUvWBXJJsGrP'


def service_day(key):
    """"12-24-25-8pm" -> date(2025, 12, 24)"""
    month, day, year = key.split('-')[:3]
    return date(2000 + int(year), int(month), int(day))


def items(youtube):
    """[(video id, title, playlist item id)], in order."""
    out, token = [], None
    while True:
        page = youtube.playlistItems().list(part='snippet', playlistId=PLAYLIST_ID, maxResults=50, pageToken=token).execute()
        out += [(i['snippet']['resourceId']['videoId'], i['snippet']['title'], i.get('id')) for i in page.get('items', [])]
        token = page.get('nextPageToken')
        if not token:
            return out


def position_for(day, dates):
    """Where a sermon of `day` goes in a playlist whose items have these service dates
    (None = unknown). The playlist's own direction is followed, whichever it is."""
    known = [(i, d) for i, d in enumerate(dates) if d]
    pairs = list(zip(known, known[1:]))
    newest_first = sum(a[1] > b[1] for a, b in pairs) >= sum(a[1] < b[1] for a, b in pairs)
    for i, d in known:
        if d < day if newest_first else d > day:
            return i
    return known[-1][0] + 1 if known else len(dates)


def known_days():
    """{video id: service date} of the sermons on the website, and the backlog's not yet public."""
    with open(SERMON_LIST_PATH, encoding='utf-8') as f:
        days = {v['id']: service_day(key) for key, videos in json.load(f).items() for v in videos}
    if os.path.exists(BACKLOG_PATH):
        with open(BACKLOG_PATH, encoding='utf-8') as f:
            days.update({e['video_id']: service_day(e['key']) for e in json.load(f) if e.get('video_id')})
    return days


def place(youtube, video_id, day):
    """Put a video in its place by service date, adding it if it isn't in the playlist.
    Returns whether it is in its place: False if the playlist sorts itself, and then it is
    only added."""
    days, there = known_days(), items(youtube)
    now_at = next((i for i, item in enumerate(there) if item[0] == video_id), None)
    others = [item for item in there if item[0] != video_id]
    where = position_for(day, [days.get(item[0]) for item in others])
    if now_at == where:
        return True
    snippet = {'playlistId': PLAYLIST_ID, 'position': where, 'resourceId': {'kind': 'youtube#video', 'videoId': video_id}}
    try:
        if now_at is None:
            youtube.playlistItems().insert(part='snippet', body={'snippet': snippet}).execute()
        else:
            youtube.playlistItems().update(part='snippet', body={'id': there[now_at][2], 'snippet': snippet}).execute()
        print(f'Placed {video_id} at {where + 1} of {len(others) + 1} in the sermon playlist.')
        return True
    except Exception as e:
        if 'manualSortRequired' not in str(e):
            raise
    if now_at is None:
        del snippet['position']
        youtube.playlistItems().insert(part='snippet', body={'snippet': snippet}).execute()
    return False
