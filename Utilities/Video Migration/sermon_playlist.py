"""The sermon playlist on YouTube, kept in order of service date. It holds the livestreams
too, each below its sermon.

The playlist must be set to Manual sorting in YouTube Studio: one that sorts itself takes
no positions, and one set to Manual puts a video added without a position at the end.
"""
import json
import os
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
LISTS = os.path.join(os.path.dirname(os.path.dirname(HERE)), 'Youtube Processing')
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


def position_for(rank, ranks):
    """Where an item of `rank` goes among items of these ranks (None = unknown): the place
    that leaves the fewest of them on the wrong side, as some may be out of order. The
    playlist's own direction is followed, whichever it is."""
    known = [r for r in ranks if r]
    newest_first = sum(a > b for a, b in zip(known, known[1:])) >= sum(a < b for a, b in zip(known, known[1:]))
    first = (lambda r: r > rank) if newest_first else (lambda r: r < rank)
    last = (lambda r: r < rank) if newest_first else (lambda r: r > rank)
    wrong = best = sum(first(r) for r in known)  # at the very top
    where = 0
    for i, r in enumerate(ranks):
        if r:
            wrong += last(r) - first(r)
        if wrong < best:
            best, where = wrong, i + 1
    return where


def known_ranks():
    """{video id: (service date, 1 for a sermon or 0 for a livestream)}, so that a sermon
    comes above its own service. The backlog's sermons aren't on the website's list yet."""
    ranks = {}
    for name, kind in (('service_streams.json', 0), ('sermon_videos.json', 1)):
        with open(os.path.join(LISTS, name), encoding='utf-8') as f:
            ranks.update({v['id']: (service_day(key), kind) for key, videos in json.load(f).items() for v in videos})
    if os.path.exists(BACKLOG_PATH):
        with open(BACKLOG_PATH, encoding='utf-8') as f:
            ranks.update({e['video_id']: (service_day(e['key']), 1) for e in json.load(f) if e.get('video_id')})
    return ranks


def place(youtube, video_id, day):
    """Put a video in its place by service date, adding it if it isn't in the playlist.
    Returns whether it is in its place: False if the playlist sorts itself, and then it is
    only added."""
    ranks, there = known_ranks(), items(youtube)
    now_at = next((i for i, item in enumerate(there) if item[0] == video_id), None)
    others = [item for item in there if item[0] != video_id]
    where = position_for((day, 1), [ranks.get(item[0]) for item in others])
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
