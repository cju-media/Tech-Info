"""Publish the sermons that never got a video: make them all, then upload three a week.

sermon_backlog.json lists them in order: {key (cju-media/OW's), title, stream}.
sermon_backlog.yml runs this in one of two modes:

MODE=make makes one video the way migrate_videos.py makes a Sunday's (the sermon cut from
the livestream's audio over the podcast image) and keeps it in VIDEOS_DIR on Studio Mini.
The workflow then starts itself again until all are made. It is one at a time, with a
pause between, so Studio Mini's other jobs get their turn and YouTube isn't asked for many
downloads at once: it then refuses them, for days, and the Monday sermon upload with them.
For the same reason nothing is made around the Sunday service or that upload (QUIET).

MODE=upload uploads what is due, each Friday: the usual title and description and that
week's artwork, private with a time to go public (the next Tuesday, Thursday and Saturday
at 10am Pacific), so there are days to check them
first, and placed in the playlist by
service date. Once public, backfill_choir_links.yml puts each on its service's page of the
website (Watch Sermon, and the archive); a private one is left out until then.

The text sent after each upload says which were found by listening to the stream, because
it had no chapters. To hold one back, clear its schedule in YouTube Studio. To leave a
sermon out altogether, set its "status" to "skip" in sermon_backlog.json. To have one made
again before it is uploaded, delete its file from VIDEOS_DIR.

"remake_of" names a wrong copy already on YouTube. The remake comes before the others. It is
uploaded private, with no day, and gets the status "waiting". Once someone has checked it and
set "approved" to true, the next upload gives it the next free day.
"replaces" names a flawed video that is public. The new one is uploaded private, with no day,
and gets the status "waiting". Once someone has checked it and set "approved" to true, the
next upload makes it public, gives it the old one's place and makes the old one private.
"timings" are the right times, used instead of the livestream's own chapters.

YouTube at times refuses the downloads. A service saved by hand from YouTube Studio in
SERVICES_DIR, named "<stream id>.mp4", is used instead, and those sermons are made first.

The thumbnail is that week's sermon title graphic, from the "Worship and Sermon Series"
folder in Studio Mini's iCloud; then the sermon's Drive folder; then the livestream's.

DRY_RUN=1 only prints when each sermon left would go public, and which graphic it would
get; nothing is downloaded or uploaded.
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
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytz
import requests

import migrate_videos
import sermon_audio
import sermon_playlist
import sermon_recording
from sermon_playlist import service_day

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
LIST_PATH = os.path.join(HERE, 'sermon_backlog.json')
TEMPLATE_PATH = os.path.join(REPO, 'Worship Scripts', 'Sermon-Series', 'Sermon-Series-Description.txt')
TZ = pytz.timezone('America/Los_Angeles')
VIDEOS_DIR = os.path.expanduser('~/Movies/Sermon Backlog')
SERVICES_DIR = os.path.expanduser('~/Movies/Service Videos')
MIN_FREE_BYTES = 10 * 1024 ** 3
PER_RUN = PER_WEEK = 3
UPLOAD_AHEAD = timedelta(days=8)  # so a second run in the same week uploads nothing more
PAUSE_MINUTES = 30           # between two sermons
REFUSED_PAUSE_MINUTES = 180  # after YouTube refuses a download
TEXT_AFTER_REFUSALS = 3
STOP_AFTER_REFUSALS = 24     # three days of them; the next Friday run starts again
QUIET = {6: (5, 13), 0: (5, 11)}  # weekday: hours. Sunday's service, Monday's sermon upload
RELEASE_DAYS = (1, 3, 5)  # Tuesday, Thursday, Saturday
RELEASE_HOUR = 10
CHECKING_TIME = timedelta(hours=24)  # the least time between an upload and its release
GRAPHICS_ROOT = '~/Library/Mobile Documents/com~apple~CloudDocs/FCCLA/Worship and Sermon Series'
GIVE_UP_AFTER = 3  # failed tries


def save(entries):
    with open(LIST_PATH, 'w', encoding='utf-8') as f:
        json.dump(entries, f, indent=1, ensure_ascii=False)
        f.write('\n')


def release_times(entries, now, count):
    """The next free release days, no more than PER_WEEK in a week (Monday to Sunday)."""
    taken = [datetime.fromisoformat(e['release']).astimezone(TZ) for e in entries if e.get('release')]
    weeks = Counter(t.isocalendar()[:2] for t in taken)
    slots, day = [], now.astimezone(TZ).date()
    while len(slots) < count:
        slot = TZ.localize(datetime(day.year, day.month, day.day, RELEASE_HOUR))
        week = day.isocalendar()[:2]
        if (day.weekday() in RELEASE_DAYS and slot > now + CHECKING_TIME and weeks[week] < PER_WEEK
                and day not in [t.date() for t in taken]):
            slots.append(slot)
            weeks[week] += 1
        day += timedelta(days=1)
    return slots


def build_description(entry):
    with open(TEMPLATE_PATH, encoding='utf-8') as f:
        text = f.read().strip()
    if service_day(entry['key']).year < 2025:  # the website's programs start in 2025
        text = '\n'.join(line for line in text.split('\n') if 'OW LINK' not in line)
    return (text.replace('YOUTUBE SERVICE LINK', f"https://www.youtube.com/watch?v={entry['stream']}")
            .replace('OW LINK', f"https://www.fccla.org/ows/{entry['key']}"))


def as_sermon(text):
    """The chapters, with a homily or a reflection named as the sermon when there is none."""
    if re.search(r'^\s*[\d:]+\s+Sermon\b', text or '', re.I | re.M):
        return text
    return re.sub(r'^(\s*[\d:]+\s+)(?=(?:Homily|Christmas Reflection)\b)', r'\1Sermon - ', text or '', count=1, flags=re.I | re.M)


def video_path(entry):
    return os.path.join(VIDEOS_DIR, entry['key'] + '.mp4')


def saved_service(entry):
    """The service saved from YouTube Studio, or None."""
    path = os.path.join(SERVICES_DIR, entry['stream'] + '.mp4')
    return path if os.path.exists(path) else None


def service_audio(entry, work_dir):
    """The sound of the service: from the saved one, else downloaded."""
    if saved_service(entry):
        audio = os.path.join(work_dir, 'service-audio.m4a')
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', saved_service(entry), '-map', '0:a:0', '-c', 'copy', audio], check=True)
        return audio
    cookies_path = None
    if os.environ.get('YOUTUBE_COOKIES_TXT'):
        cookies_path = os.path.join(work_dir, 'cookies.txt')
        with open(cookies_path, 'w') as f:
            f.write(os.environ['YOUTUBE_COOKIES_TXT'])
    return sermon_audio.download_stream_audio(f"https://www.youtube.com/watch?v={entry['stream']}", work_dir, cookies_path)


def get_stream(youtube, entry):
    items = youtube.videos().list(part='snippet,contentDetails', id=entry['stream']).execute().get('items', [])
    if not items:
        raise ValueError('its livestream is gone from YouTube')
    return items[0]


def make(youtube, entry, work_dir):
    """Cut and render. Returns the path."""
    stream = get_stream(youtube, entry)
    audio = service_audio(entry, work_dir)
    length = sermon_recording.parse_iso_duration(stream['contentDetails'].get('duration'))
    if abs(sermon_audio.probe_duration(audio) - length) > sermon_recording.LENGTH_TOLERANCE_SECONDS:
        raise ValueError('the audio is not as long as the livestream')
    out = os.path.join(work_dir, 'sermon.mp4')
    sermon_audio.cut_sermon('', audio, migrate_videos.PODCAST_IMAGE, out,
                            description=entry.get('timings') or as_sermon(stream['snippet'].get('description', '')),
                            sermon_title=entry['title'].split('||')[0].strip())
    os.remove(audio)
    return out


def upload(youtube, entry, path, release):
    """release is None for a video that waits to be approved."""
    status = {'privacyStatus': 'private', 'selfDeclaredMadeForKids': False}
    if release:
        status['publishAt'] = release.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    media = migrate_videos.MediaFileUpload(path, chunksize=-1, resumable=True, mimetype='video/mp4')
    request = youtube.videos().insert(part='snippet,status,recordingDetails', media_body=media, body={
        'snippet': {'title': entry['title'], 'description': build_description(entry), 'categoryId': '29'},
        'status': status,
        'recordingDetails': {'recordingDate': f"{service_day(entry['key'])}T18:30:00Z"}})
    response = None
    while response is None:
        _, response = request.next_chunk()
    return response['id']


def add_to_playlist(youtube, entry, video_id):
    if sermon_playlist.place(youtube, video_id, service_day(entry['key'])):
        return []
    return ['the playlist sorts itself, so it could not be put in its place (set it to Manual in YouTube Studio, then run Tidy Sermon Playlist)']


def playlist(youtube):
    return [(video_id, title) for video_id, title, _ in sermon_playlist.items(youtube)]


def on_youtube(youtube, entries):
    """{title: video id} of the playlist, without the copies being made again."""
    wrong = {e.get(k) for e in entries for k in ('remake_of', 'replaces')}
    return {title: v for v, title in playlist(youtube) if v not in wrong}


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


def make_and_keep(youtube, entry):
    """Make one video and keep it in VIDEOS_DIR for its week."""
    os.makedirs(VIDEOS_DIR, exist_ok=True)
    if shutil.disk_usage(VIDEOS_DIR).free < MIN_FREE_BYTES:
        raise ValueError('Studio Mini is nearly out of disk space')
    work_dir = tempfile.mkdtemp()
    try:
        path = make(youtube, entry, work_dir)
        by_ear, doubtful = sermon_audio.RESULT['source'] == 'audio', sermon_audio.RESULT['private']
        # cut_sermon's own note about listening asks for something else.
        notes = [n for n in sermon_audio.NOTES if 'PRIVATE' not in n]
        if by_ear:
            notes.append('found by listening, so check where it starts and ends')
        elif doubtful:
            notes.append('the timestamps look wrong, so check it or clear its schedule in YouTube Studio')
        # Moved under another name first, so a half-copied file is never taken for a video.
        shutil.move(path, video_path(entry) + '.part')
        os.replace(video_path(entry) + '.part', video_path(entry))
        entry.pop('refused', None)
        entry.update(status='made', notes=notes)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def publish(drive, youtube, entries, entry, release):
    """Upload one made video. Returns the notes for the text; raises if there is no video."""
    stream = get_stream(youtube, entry)
    # From here on a failure could leave a copy on YouTube, so it is never tried again by itself.
    entry['status'] = 'check'
    save(entries)
    video_id = upload(youtube, entry, video_path(entry), release)
    notes = entry.pop('notes', [])
    entry.update(status='done' if release else 'waiting', video_id=video_id)
    if release:
        entry['release'] = release.isoformat()
    save(entries)
    os.remove(video_path(entry))
    work_dir = tempfile.mkdtemp()
    try:
        for step in (lambda: add_to_playlist(youtube, entry, video_id) if release else [],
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


def set_privacy(youtube, video_id, privacy):
    found = youtube.videos().list(part='status', id=video_id).execute()['items'][0]['status']
    # An update clears whatever it leaves out.
    status = {k: found[k] for k in ('embeddable', 'license', 'publicStatsViewable', 'selfDeclaredMadeForKids') if k in found}
    youtube.videos().update(part='status', body={'id': video_id, 'status': {**status, 'privacyStatus': privacy}}).execute()


def swap(youtube, entries, entry):
    """Put an approved video in the place of the one it replaces. Safe to run again part way."""
    set_privacy(youtube, entry['video_id'], 'public')
    add_to_playlist(youtube, entry, entry['video_id'])
    for video_id, _, item in sermon_playlist.items(youtube):
        if video_id == entry['replaces']:
            youtube.playlistItems().delete(id=item).execute()
    set_privacy(youtube, entry['replaces'], 'private')
    entry['status'] = 'done'
    save(entries)


def schedule_existing(youtube, entries, entry, video_id, now):
    """A sermon that is on YouTube already, but not public, gets the day set as its
    "release" in sermon_backlog.json, else the next free one. Returns a line for the text, or None if it was public."""
    found = youtube.videos().list(part='status', id=video_id).execute()['items'][0]['status']
    if found['privacyStatus'] == 'public':
        entry.update(status='done', video_id=video_id)
        return None
    if found.get('publishAt'):
        release = datetime.fromisoformat(found['publishAt'].replace('Z', '+00:00')).astimezone(TZ)
    else:
        chosen = entry.get('release') and datetime.fromisoformat(entry['release'])
        release = chosen if chosen and chosen > now else release_times(entries, now, 1)[0]
        # An update clears whatever it leaves out.
        status = {k: found[k] for k in ('embeddable', 'license', 'publicStatsViewable', 'selfDeclaredMadeForKids') if k in found}
        status.update(privacyStatus='private', publishAt=release.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
        youtube.videos().update(part='status', body={'id': video_id, 'status': status}).execute()
    entry.pop('notes', None)
    entry.update(status='done', video_id=video_id, release=release.isoformat())
    return f"{release:%a %b %-d}: {entry['title'].split(' || ')[0]}, https://youtu.be/{video_id} (it was on YouTube already)"


def to_make(entries):
    """What still needs a video. First come those whose service is saved (YouTube may refuse the
    rest for days). Within each kind the remakes come first and those that failed before last."""
    todo = [e for e in entries if e.get('status') in (None, 'failed') and e.get('tries', 0) < GIVE_UP_AFTER]
    return sorted(todo, key=lambda e: (not saved_service(e), e.get('tries', 0), not e.get('remake_of'), not e.get('replaces')))


def quiet_minutes(now):
    """Minutes until QUIET is over, or 0 outside it."""
    local = now.astimezone(TZ)
    first, last = QUIET.get(local.weekday(), (0, 0))
    return (last - local.hour) * 60 - local.minute if first <= local.hour < last else 0


def out_of_quota(error):
    """Whether the day's YouTube API allowance is used up. It starts again at midnight Pacific."""
    return 'quota' in str(error).lower() and 'HttpError' in type(error).__name__


def gemini_answers():
    """Whether Gemini can listen. It turns everything away near its monthly spending cap."""
    key = os.environ.get('GEMINI_API_KEY')
    if not key:
        return True
    url = f'{sermon_audio.GEMINI_BASE}/v1beta/models/{sermon_audio.GEMINI_MODEL}:generateContent'
    body = {'contents': [{'parts': [{'text': 'Say OK'}]}], 'generationConfig': {'maxOutputTokens': 5}}
    try:
        return requests.post(url, headers={'x-goog-api-key': key}, json=body, timeout=60).status_code not in (402, 429)
    except requests.RequestException:
        return True


def refused(error):
    """Whether YouTube turned the download away, which is no fault of the sermon's."""
    stderr = getattr(error, 'stderr', '') or ''
    return 'not a bot' in stderr or 'HTTP Error 403' in stderr or 'HTTP Error 429' in stderr


def run_make(entries, youtube, now):
    """Make the next video. Returns the minutes to wait before another run, or None to stop."""
    todo = to_make(entries)
    if not todo:
        return None
    if quiet_minutes(now):
        print('Not during the Sunday service or before the Monday upload.')
        return quiet_minutes(now)
    entry, wait = todo[0], PAUSE_MINUTES
    if not entry.get('timings') and not gemini_answers():
        print('Gemini is near its spending cap, so the cut could not be checked by listening. Waiting.')
        return REFUSED_PAUSE_MINUTES
    if entry['title'] in on_youtube(youtube, entries):
        entry.update(status='made', notes=[])  # the next upload gives it a day
        wait = 1
    else:
        print(f"Making {entry['key']}: {entry['title']}")
        try:
            make_and_keep(youtube, entry)
        except Exception as e:  # one sermon's trouble must not stop the others
            if out_of_quota(e):
                raise
            print(f"{type(e).__name__}: {e} {(getattr(e, 'stderr', '') or '').strip().splitlines()[-1:]}")
            reason = sermon_recording.short_reason(e)
            if refused(e):
                entry['refused'] = entry.get('refused', 0) + 1
                stop = entry['refused'] % STOP_AFTER_REFUSALS == 0
                wait = None if stop else REFUSED_PAUSE_MINUTES
                if entry['refused'] == TEXT_AFTER_REFUSALS or stop:
                    migrate_videos.notify_problem('the sermon backlog', (
                        f'YouTube keeps refusing the downloads for the sermon backlog ({reason}). {len(todo)} are still to be made. '
                        + ('It tries again on Friday.' if stop else 'It tries again every three hours.')))
            else:
                entry.update(status='failed', tries=entry.get('tries', 0) + 1)
                if entry['tries'] >= GIVE_UP_AFTER:
                    migrate_videos.notify_problem('the sermon backlog', f"{entry['title']}: could not be made ({reason}); giving up on it.")
    save(entries)
    left = to_make(entries)
    if left:
        return 1 if wait and saved_service(left[0]) else wait  # nothing to download, so no need to pace it
    made = [e for e in entries if e.get('status') == 'made']
    if made:
        migrate_videos.notify_problem('the sermon backlog', f'All the older sermons that could be made are made: {len(made)} are waiting. '
                                      'Three are uploaded each Friday, with a text to check them.')
    return None


def run_upload(entries, drive, youtube, now):
    """Upload the made videos that are due. The caller saves."""
    there, lines = on_youtube(youtube, entries), []
    for entry in entries:
        if entry['title'] in there and entry.get('status') in (None, 'failed', 'made'):
            try:
                line = schedule_existing(youtube, entries, entry, there[entry['title']], now)
                lines += [line] if line else []
            except Exception as e:
                if out_of_quota(e):
                    raise
                print(f'{type(e).__name__}: {e}')
                entry['status'] = 'check'
                lines.append(f"{entry['title']}: it is on YouTube already but could not be scheduled ({str(e)[:120]}). Set it in YouTube Studio")
            save(entries)
    for entry in entries:
        if entry['title'] in there:
            continue
        if entry.get('status') == 'made' and not os.path.exists(video_path(entry)):
            print(f"{entry['key']} is not in {VIDEOS_DIR}; it will be made again.")
            entry.pop('notes', None)
            del entry['status']
    for entry in [e for e in entries if e.get('replaces') or e.get('remake_of')]:
        name = entry['title'].split(' || ')[0]
        try:
            if entry.get('status') == 'waiting' and entry.get('remake_of'):
                if entry.get('approved'):
                    add_to_playlist(youtube, entry, entry['video_id'])
                    line = schedule_existing(youtube, entries, entry, entry['video_id'], now)
                    lines += [line] if line else []
                elif entry.get('release'):  # it had a day already: YouTube must not publish it unchecked
                    set_privacy(youtube, entry['video_id'], 'private')
                    del entry['release']
                    lines.append(f"{name}, https://youtu.be/{entry['video_id']}: its day is taken off until you approve it")
            elif entry.get('status') == 'waiting' and entry.get('approved'):
                swap(youtube, entries, entry)
                lines.append(f"{name}: the new one is public, https://youtu.be/{entry['video_id']}, and the old one private")
            elif entry.get('status') == 'made':
                notes = publish(drive, youtube, entries, entry, None)
                lines.append(f"{name}, https://youtu.be/{entry['video_id']}: stays private until you approve it ({'; '.join(notes) or 'a new cut'})")
        except Exception as e:  # one sermon's trouble must not stop the others
            print(f'{type(e).__name__}: {e}')
            if out_of_quota(e) and entry.get('status') == 'check':
                entry['status'] = 'made'  # nothing was uploaded
            lines.append(f"{name}: not finished ({str(e)[:120]})")
        save(entries)
    slots = [s for s in release_times(entries, now, PER_RUN) if s <= now + UPLOAD_AHEAD]
    made = [e for e in entries if e.get('status') == 'made' and not e.get('replaces') and not e.get('remake_of')]
    for entry in made:
        if not slots:
            break
        try:
            notes = publish(drive, youtube, entries, entry, slots[0])
            lines.append(f"{slots.pop(0):%a %b %-d}: {entry['title'].split(' || ')[0]}, https://youtu.be/{entry['video_id']}"
                         + (f" ({'; '.join(notes)})" if notes else ''))
        except Exception as e:  # one sermon's trouble must not stop the others
            print(f'{type(e).__name__}: {e}')
            if out_of_quota(e):
                entry['status'] = 'made'  # nothing was uploaded
                lines.append('YouTube takes no more uploads today; the rest are tried again next time')
                break
            if entry['status'] == 'check':
                lines.append(f"{entry['title']}: the upload failed part way. Look for it in YouTube Studio; it is not tried again")
            else:
                lines.append(f"{entry['title']}: not uploaded ({sermon_recording.short_reason(e)}); tried again next time")
        save(entries)
    if lines:
        left = sum(e.get('status') in (None, 'failed', 'made') for e in entries)
        migrate_videos.notify_problem('the sermon backlog', 'Older sermons ready to check. Each goes public by itself on its day:\n'
                                      + '\n'.join(lines) + f'\n{left} left after these.')


def run_again_in(minutes):
    """Tell the workflow to make another after a pause."""
    print(f'Next one in {minutes} minutes.')
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as f:
            f.write(f'wait={min(minutes, 300)}\n')  # a job may last six hours


def main(now=None):
    now = now or datetime.now(timezone.utc)
    with open(LIST_PATH, encoding='utf-8') as f:
        entries = json.load(f)
    if os.environ.get('DRY_RUN') == '1':
        left = [e for e in entries if e.get('status') in (None, 'failed', 'made') and not e.get('replaces')]
        for entry, slot in zip(left, release_times(entries, now, len(left))):
            print(f"{slot:%a %b %-d, %Y %-I%p}  {entry['key']} ({entry.get('status') or 'to make'})  {entry['title']}\n"
                  f"    {title_graphic(entry['key']) or 'no title graphic in iCloud, so Drive or the livestream'}")
        return 0
    if not any(e.get('status') in (None, 'failed', 'made') or e.get('status') == 'waiting' and e.get('approved') for e in entries):
        print('The backlog is finished.')
        return 0
    local = now.astimezone(TZ)
    if os.environ.get('MODE') == 'upload' and local.weekday() == 6 and local.hour < 13:
        print("Not before Sunday 1 PM: the timestamp server needs the day's YouTube allowance for the service.")
        return 0
    youtube = migrate_videos.get_youtube_service()
    if not youtube:
        migrate_videos.notify_problem('the sermon backlog', 'The sermon backlog could not sign in to YouTube.')
        return 1
    try:
        if os.environ.get('MODE') == 'upload':
            run_upload(entries, migrate_videos.get_drive_service(), youtube, now)
            save(entries)
            wait = 1 if to_make(entries) else None  # in case the making had stopped
        else:
            wait = run_make(entries, youtube, now)
    except Exception as e:
        if not out_of_quota(e):
            raise
        save(entries)
        local = now.astimezone(TZ)
        wait = 24 * 60 + 10 - local.hour * 60 - local.minute
        print("The day's YouTube allowance is used up until midnight.")
    if wait:
        run_again_in(wait)
    return 0


if __name__ == '__main__':
    sys.exit(main())
