"""Publish the sermons that never got a video, three a week.

sermon_backlog.json lists them in order: {key (cju-media/OW's), title, stream}. Each
Friday sermon_backlog.yml makes the next three the way migrate_videos.py makes a
Sunday's: the sermon cut from the livestream's audio over the podcast image, the usual
title and description, that week's artwork. They are uploaded privately with a time to go
public (the next Tuesday, Thursday and Saturday at 10am Pacific), so there are days to
check them first, and placed among the other sermons by service date.

The text sent after each run says which were found by listening to the stream, because it
had no chapters. To hold one back, clear its schedule in YouTube Studio. To leave a
sermon out altogether, set its "status" to "skip" in sermon_backlog.json.

The thumbnail is that week's sermon title graphic, from the "Worship and Sermon Series"
folder in Studio Mini's iCloud; then the sermon's Drive folder; then the livestream's.

DRY_RUN=1 only prints what the next run would make, and which graphic each sermon left
would get; nothing is downloaded or uploaded.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone

import pytz

import migrate_videos
import sermon_audio
import sermon_recording

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
LIST_PATH = os.path.join(HERE, 'sermon_backlog.json')
TEMPLATE_PATH = os.path.join(REPO, 'Worship Scripts', 'Sermon-Series', 'Sermon-Series-Description.txt')
SERMON_LIST_PATH = os.path.join(REPO, 'Youtube Processing', 'sermon_videos.json')
TZ = pytz.timezone('America/Los_Angeles')
NOT_BEFORE = date(2026, 12, 26)  # the Mac and the YouTube quota are Christmas Eve's until then
PER_RUN = 3
RELEASE_DAYS = (1, 3, 5)  # Tuesday, Thursday, Saturday
RELEASE_HOUR = 10
CHECKING_TIME = timedelta(hours=24)  # the least time between an upload and its release
GRAPHICS_ROOT = '~/Library/Mobile Documents/com~apple~CloudDocs/FCCLA/Worship and Sermon Series'
GIVE_UP_AFTER = 3  # failed tries


def service_day(key):
    """"12-24-25-8pm" -> date(2025, 12, 24)"""
    month, day, year = key.split('-')[:3]
    return date(2000 + int(year), int(month), int(day))


def save(entries):
    with open(LIST_PATH, 'w', encoding='utf-8') as f:
        json.dump(entries, f, indent=1, ensure_ascii=False)
        f.write('\n')


def release_times(entries, now, count):
    """The next free release slots, after everything already scheduled."""
    taken = [datetime.fromisoformat(e['release']) for e in entries if e.get('release')]
    after = max([now + CHECKING_TIME] + taken)
    slots, day = [], after.astimezone(TZ).date()
    while len(slots) < count:
        slot = TZ.localize(datetime(day.year, day.month, day.day, RELEASE_HOUR))
        if day.weekday() in RELEASE_DAYS and slot > after:
            slots.append(slot)
        day += timedelta(days=1)
    return slots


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


def build_description(entry):
    with open(TEMPLATE_PATH, encoding='utf-8') as f:
        text = f.read().strip()
    return (text.replace('YOUTUBE SERVICE LINK', f"https://www.youtube.com/watch?v={entry['stream']}")
            .replace('OW LINK', f"https://www.fccla.org/ows/{entry['key']}"))


def playlist(youtube):
    """[(video id, title)] of the sermon playlist, in order."""
    out, token = [], None
    while True:
        page = youtube.playlistItems().list(part='snippet', playlistId=migrate_videos.YOUTUBE_PLAYLIST_ID,
                                            maxResults=50, pageToken=token).execute()
        out += [(i['snippet']['resourceId']['videoId'], i['snippet']['title']) for i in page.get('items', [])]
        token = page.get('nextPageToken')
        if not token:
            return out


def as_sermon(text):
    """The chapters, with a homily or a reflection named as the sermon when there is none."""
    if re.search(r'^\s*[\d:]+\s+Sermon\b', text or '', re.I | re.M):
        return text
    return re.sub(r'^(\s*[\d:]+\s+)(?=(?:Homily|Christmas Reflection)\b)', r'\1Sermon - ', text or '', count=1, flags=re.I | re.M)


def make(youtube, entry, work_dir):
    """Cut and render. Returns (path, the stream's video item)."""
    items = youtube.videos().list(part='snippet,contentDetails', id=entry['stream']).execute().get('items', [])
    if not items:
        raise ValueError('its livestream is gone from YouTube')
    stream, cookies_path = items[0], None
    if os.environ.get('YOUTUBE_COOKIES_TXT'):
        cookies_path = os.path.join(work_dir, 'cookies.txt')
        with open(cookies_path, 'w') as f:
            f.write(os.environ['YOUTUBE_COOKIES_TXT'])
    audio = sermon_audio.download_stream_audio(f"https://www.youtube.com/watch?v={entry['stream']}", work_dir, cookies_path)
    length = sermon_recording.parse_iso_duration(stream['contentDetails'].get('duration'))
    if abs(sermon_audio.probe_duration(audio) - length) > sermon_recording.LENGTH_TOLERANCE_SECONDS:
        raise ValueError('the downloaded audio is not as long as the livestream')
    out = os.path.join(work_dir, 'sermon.mp4')
    sermon_audio.cut_sermon('', audio, migrate_videos.PODCAST_IMAGE, out,
                            description=as_sermon(stream['snippet'].get('description', '')),
                            sermon_title=entry['title'].split('||')[0].strip())
    os.remove(audio)
    return out, stream


def upload(youtube, entry, path, release):
    media = migrate_videos.MediaFileUpload(path, chunksize=-1, resumable=True, mimetype='video/mp4')
    request = youtube.videos().insert(part='snippet,status,recordingDetails', media_body=media, body={
        'snippet': {'title': entry['title'], 'description': build_description(entry), 'categoryId': '29'},
        'status': {'privacyStatus': 'private', 'selfDeclaredMadeForKids': False,
                   'publishAt': release.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')},
        'recordingDetails': {'recordingDate': f"{service_day(entry['key'])}T18:30:00Z"}})
    response = None
    while response is None:
        _, response = request.next_chunk()
    return response['id']


def add_to_playlist(youtube, entry, video_id):
    with open(SERMON_LIST_PATH, encoding='utf-8') as f:
        days = {v['id']: service_day(key) for key, videos in json.load(f).items() for v in videos}
    with open(LIST_PATH, encoding='utf-8') as f:
        days.update({e['video_id']: service_day(e['key']) for e in json.load(f) if e.get('video_id')})
    where = position_for(service_day(entry['key']), [days.get(v) for v, _ in playlist(youtube)])
    snippet = {'playlistId': migrate_videos.YOUTUBE_PLAYLIST_ID, 'position': where,
               'resourceId': {'kind': 'youtube#video', 'videoId': video_id}}
    try:
        youtube.playlistItems().insert(part='snippet', body={'snippet': snippet}).execute()
    except Exception as e:
        if 'manualSortRequired' not in str(e):
            raise
        # A playlist that sorts itself takes no positions.
        del snippet['position']
        youtube.playlistItems().insert(part='snippet', body={'snippet': snippet}).execute()
        return ['the playlist sorts itself, so it could not be put in its place (set it to Manual in YouTube Studio)']
    return []


def title_graphic(key):
    """The JPG in that week's Sermon Series (else Worship Service) folder in iCloud, or None."""
    root = os.path.expanduser(os.environ.get('TITLE_GRAPHICS_ROOT') or GRAPHICS_ROOT)
    day, _, time_of_day = re.fullmatch(r'(\d+-\d+-\d+)(-(\w+))?', key).groups()
    weeks = []
    for base in (root, os.path.join(root, 'Past Weeks')):
        for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
            # Older folders aren't named consistently: "9-7-25 ", "09-07-25", "12-24-25 8pm".
            found = re.match(r'0?(\d+)-0?(\d+)-(?:20)?(\d\d)(?!\d)\s*(.*)', name)
            if found and '-'.join(found.groups()[:3]) == day and os.path.isdir(os.path.join(base, name)):
                rest = re.sub(r'\W', '', found[4]).lower()
                if not rest or rest == time_of_day:
                    weeks.append((rest != (time_of_day or ''), os.path.join(base, name)))
    for _, week in sorted(weeks):
        for kind in ('sermon', 'service'):
            for folder in sorted(os.listdir(week)):
                path = os.path.join(week, folder)
                if kind not in folder.lower() or not os.path.isdir(path):
                    continue
                images = [f for f in os.listdir(path) if f.lower().endswith(('.jpg', '.jpeg', '.png')) and f[0] != '.']
                if images:  # the newest, should there be a revised one
                    return os.path.join(path, max(images, key=lambda f: os.path.getmtime(os.path.join(path, f))))
    return None


def ready_to_upload(path, work_dir):
    """A copy of an iCloud graphic, downloaded if it is only in the cloud, under YouTube's 2 MB."""
    if getattr(os.stat(path), 'st_flags', 0) & 0x40000000:  # SF_DATALESS
        subprocess.run(['brctl', 'download', path], capture_output=True)
        end = time.time() + 180
        while os.stat(path).st_flags & 0x40000000:
            if time.time() > end:
                raise ValueError('iCloud did not download the title graphic')
            time.sleep(2)
    copy = os.path.join(work_dir, 'thumbnail' + os.path.splitext(path)[1].lower())
    shutil.copyfile(path, copy)
    if os.path.getsize(copy) > 2_000_000:
        small = os.path.join(work_dir, 'thumbnail-small.jpg')
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', copy, '-vf', 'scale=1280:-2', '-q:v', '3', small], check=True)
        copy = small
    return copy


def artwork(drive, entry, stream, work_dir):
    """That week's artwork: its title graphic, else the Drive folder's, else the livestream's."""
    try:
        path = title_graphic(entry['key'])
        if path:
            print(f'Thumbnail: {path}')
            return ready_to_upload(path, work_dir)
    except Exception as e:  # the others are still good
        print(f'iCloud graphic not used: {type(e).__name__}: {e}')
    if drive:
        name = service_day(entry['key']).strftime('%m-%d-%Y')
        folders = drive.files().list(
            q=f"'{migrate_videos.DEST_FOLDER_ID}' in parents and name = '{name}' and "
              "mimeType = 'application/vnd.google-apps.folder' and trashed = false",
            supportsAllDrives=True, includeItemsFromAllDrives=True, fields='files(id)').execute().get('files', [])
        path = migrate_videos.fetch_thumbnail(drive, folders[0]['id']) if folders else None
        if path:
            return path
    # Only "maxres" is sure to be 16:9 with no black bars.
    best = stream['snippet'].get('thumbnails', {}).get('maxres')
    if not best:
        raise ValueError('neither Drive nor the livestream has artwork')
    path = os.path.join(work_dir, 'artwork.jpg')
    with urllib.request.urlopen(best['url'], timeout=30) as response, open(path, 'wb') as f:
        shutil.copyfileobj(response, f)
    return path


def publish(drive, youtube, entries, entry, release):
    """Make one video. Returns the notes for the text; raises if there is no video."""
    work_dir = tempfile.mkdtemp()
    try:
        path, stream = make(youtube, entry, work_dir)
        by_ear, doubtful = sermon_audio.RESULT['source'] == 'audio', sermon_audio.RESULT['private']
        # cut_sermon's own note about listening asks for something else.
        notes = [n for n in sermon_audio.NOTES if 'PRIVATE' not in n]
        # From here on a failure could leave a copy on YouTube, so it is never tried again by itself.
        entry['status'] = 'check'
        save(entries)
        video_id = upload(youtube, entry, path, release)
        entry.update(status='done', video_id=video_id, release=release.isoformat())
        save(entries)
        if by_ear:
            notes.append('found by listening, so check where it starts and ends')
        elif doubtful:
            notes.append('the timestamps look wrong, so check it or clear its schedule in YouTube Studio')
        for step in (lambda: add_to_playlist(youtube, entry, video_id),
                     lambda: youtube.thumbnails().set(videoId=video_id, media_body=migrate_videos.MediaFileUpload(
                         artwork(drive, entry, stream, work_dir))).execute() and []):
            try:
                notes += step() or []
            except Exception as e:
                print(f'{type(e).__name__}: {e}')
                notes.append(f'something is left to do by hand ({str(e)[:120]})')
        return notes
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def main(now=None):
    now = now or datetime.now(timezone.utc)
    dry_run = os.environ.get('DRY_RUN') == '1'
    if not dry_run and now.astimezone(TZ).date() < NOT_BEFORE:
        print(f'Not before {NOT_BEFORE}.')
        return 0
    with open(LIST_PATH, encoding='utf-8') as f:
        entries = json.load(f)
    todo = [e for e in entries if e.get('status') in (None, 'failed') and e.get('tries', 0) < GIVE_UP_AFTER][:PER_RUN]
    slots = release_times(entries, now, PER_RUN)
    if dry_run:
        for entry, slot in zip(todo, slots):
            print(f"{slot:%a %b %-d, %Y %-I%p}  {entry['title']}\n{build_description(entry)}\n")
        for entry in entries:
            if entry.get('status') in (None, 'failed'):
                path = title_graphic(entry['key'])
                print(f"{entry['key']}: {path or 'no title graphic in iCloud, so Drive or the livestream'}")
        return 0
    if not todo:
        print('The backlog is finished.')
        return 0
    drive, youtube = migrate_videos.get_drive_service(), migrate_videos.get_youtube_service()
    if not youtube:
        migrate_videos.notify_problem('the sermon backlog', 'The sermon backlog could not sign in to YouTube.')
        return 1
    there, lines, made = {title: v for v, title in playlist(youtube)}, [], 0
    for entry in todo:
        if entry['title'] in there:
            entry.update(status='done', video_id=there[entry['title']])
        else:
            try:
                notes = publish(drive, youtube, entries, entry, slots[made])
                lines.append(f"{slots[made]:%a %b %-d}: {entry['title'].split(' || ')[0]}, https://youtu.be/{entry['video_id']}"
                             + (f" ({'; '.join(notes)})" if notes else ''))
                made += 1
            except Exception as e:  # one sermon's trouble must not stop the others
                detail = (getattr(e, 'stderr', '') or '').strip().splitlines()[-1:]
                print(f'{type(e).__name__}: {e} {detail}')
                if entry.get('status') == 'check':
                    lines.append(f"{entry['title']}: the upload failed part way. Look for it in YouTube Studio; it is not tried again")
                else:
                    entry.update(status='failed', tries=entry.get('tries', 0) + 1)
                    lines.append(f"{entry['title']}: not made ({sermon_recording.short_reason(e)})"
                                 + ('; giving up on it' if entry['tries'] >= GIVE_UP_AFTER else '; tried again next week'))
        save(entries)
    left = sum(e.get('status') in (None, 'failed') for e in entries)
    if lines:
        migrate_videos.notify_problem('the sermon backlog', f'Older sermons ready to check. Each goes public by itself on its day:\n'
                                      + '\n'.join(lines) + f'\n{left} left after these.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
