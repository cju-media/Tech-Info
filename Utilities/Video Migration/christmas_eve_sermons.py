"""One-off: the Christmas Eve 2026 sermon videos (8pm and 11pm), early Christmas morning.

migrate_videos.py handles one sermon per date, on Sundays, and finds the stream by
date alone. Christmas Eve has three streams, so this picks its two by video ID and
reuses the rest: the audio download, the cut, the render and the texts. The 5pm
children's service gets no video, on purpose: it is simply not in SERVICES.

    8pm    Christmas Reflection, Rev. Laura Vail Fregin (the "Sermon" chapter, minus
           the invitation to the offering that follows it)
    11pm   Rev. Michael Lehman's reflection before communion (the "Communion" chapter;
           that service has no sermon)

christmas_eve_sermons.yml calls this every ten minutes or so from 3am on 12/25 until
noon. Each video is made once. One that can't be made yet (YouTube still processing
the stream, or refusing the download) is tried again every RETRY_MINUTES, and each
different problem is texted once. State is in christmas_eve_sermons.json.

DRY_RUN=1 reports what it finds and uploads, texts and records nothing.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

import migrate_videos
import sermon_audio
import sermon_recording

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
STATE_PATH = os.path.join(HERE, 'christmas_eve_sermons.json')
TEMPLATE_PATH = os.path.join(REPO, 'Worship Scripts', 'Sermon-Series', 'Sermon-Series-Description.txt')
TIMINGS_PATH = 'Youtube Processing/timings.txt'
# Drive folder of the worship service thumbnails, one dated folder per service.
SERVICE_THUMBNAILS_FOLDER_ID = '1KI_KifGRzRnafb5Z0IuXmdrgIEyB5_3f'

# 3am Pacific on Christmas Day until the end of the 26th. Outside it only a dry run works.
NOT_BEFORE = datetime(2026, 12, 25, 11, 0, tzinfo=timezone.utc)
NOT_AFTER = datetime(2026, 12, 27, 8, 0, tzinfo=timezone.utc)
RETRY_MINUTES = 25
# A cut shorter than this is uploaded privately: a chapter may have been tapped late.
SHORT_SECONDS = 3 * 60
SHORTEST_SECONDS = 60

OFFERING_PROMPT = """This is a short clip from a Christmas Eve church service. A preacher, \
Rev. Laura Vail Fregin, finishes a reflection. After it there may be an organ interlude, and \
then a different speaker invites the offering. The interlude and the invitation are NOT part \
of the reflection. A closing "Amen" by the preacher is.

Give the time of the preacher's last words of the reflection, measured from the beginning \
of this clip and written as "MM:SS". If the reflection does not end in this clip, use null.

Respond with ONLY compact JSON, no markdown fences:
{"time": "02:15"}"""

SERVICES = [
    {
        'key': '8pm',
        'video_id': 'dIRzmu8dR8M',
        'stream_title': 'Candlelight Christmas Eve',
        'title': 'Christmas Reflection - Rev. Laura Vail Fregin || FCCLA Sermon',
        # Not just "Sermon": if the booth still had the 5pm's chapter list, its
        # Sermon line is the children's conversation.
        'chapter': re.compile(r'^Sermon\b.*Reflection', re.I),
        'end_prompt': OFFERING_PROMPT,
    },
    {
        'key': '11pm',
        'video_id': 'HUKKir8EBRM',
        'stream_title': 'Christmas Eve Candlelight & Communion',
        'title': 'Christmas Eve Communion Reflection - Rev. Michael Lehman || FCCLA Sermon',
        'chapter': re.compile(r'^Communion\b', re.I),
        'end_prompt': None,
    },
]


class NotReady(Exception):
    """Nothing is wrong yet; try again later."""


class Problem(Exception):
    """Something a person should hear about. Tried again later all the same."""


def load_state():
    try:
        with open(STATE_PATH, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save_state(state):
    with open(STATE_PATH, 'w', encoding='utf-8') as f:
        json.dump(state, f, indent=2)
        f.write('\n')


def parse_when(text):
    return datetime.fromisoformat(text.replace('Z', '+00:00'))


def is_due(entry, now):
    if entry.get('status') in ('done', 'check'):
        return False
    last = entry.get('last_attempt')
    return not last or now - parse_when(last) >= timedelta(minutes=RETRY_MINUTES)


def find_stream(youtube, service):
    """The service's finished stream (a videos().list item). By ID; if that one never
    ran, a stream with the same title that started that night (one made again by hand)."""
    ids = [service['video_id']]
    items = youtube.playlistItems().list(
        part='snippet', playlistId=migrate_videos.WORSHIP_STREAM_PLAYLIST_ID, maxResults=50).execute()
    ids += [i['snippet']['resourceId']['videoId'] for i in items.get('items', [])]
    ids = list(dict.fromkeys(ids))[:50]
    videos = youtube.videos().list(
        part='snippet,contentDetails,liveStreamingDetails', id=','.join(ids)).execute().get('items', [])

    def that_night(video):
        started = (video.get('liveStreamingDetails') or {}).get('actualStartTime')
        # 6pm Pacific on the 24th to 3am on the 25th.
        return started and (datetime(2026, 12, 25, 2, tzinfo=timezone.utc) <= parse_when(started)
                            <= datetime(2026, 12, 25, 11, tzinfo=timezone.utc))

    mine = [v for v in videos if v['id'] == service['video_id'] and that_night(v)]
    mine += [v for v in videos if v['id'] != service['video_id'] and that_night(v)
             and v['snippet']['title'].strip().casefold() == service['stream_title'].casefold()]
    if not mine:
        raise Problem(f"the {service['key']} livestream wasn't found (looked for "
                      f"youtube.com/watch?v={service['video_id']} and the title '{service['stream_title']}')")
    stream = mine[0]
    if not stream['liveStreamingDetails'].get('actualEndTime'):
        raise NotReady('the stream has not ended')
    if not sermon_recording.parse_iso_duration(stream['contentDetails'].get('duration')):
        raise NotReady('YouTube is still processing the stream')
    return stream


def as_sermon(text, chapter):
    """text with the wanted chapter's line named "Sermon" and any other Sermon line
    renamed, so sermon_audio finds this chapter. '' if the chapter isn't there."""
    found, out = False, []
    for line in (text or '').splitlines():
        match = sermon_audio._TIMING_LINE.match(line)
        if match:
            when, item = match.groups()
            if chapter.match(item) and not found:
                found, line = True, f'{when} Sermon - {item}'
            elif re.match(r'Sermon\b', item, re.I):
                line = f'{when} Other - {item}'
        out.append(line)
    return '\n'.join(out) if found else ''


def pushed_timings(service, stream):
    """The timings.txt the booth pushed when this stream ended, from git history. There is
    one timings.txt for all three streams, so the 11pm push overwrites the 8pm one."""
    ended = parse_when(stream['liveStreamingDetails']['actualEndTime'])
    log = subprocess.run(['git', 'log', '--format=%H %cI', '-20', '--', TIMINGS_PATH],
                         cwd=REPO, check=True, capture_output=True, text=True).stdout
    commits = [line.split() for line in log.splitlines()]
    for sha, when in reversed(commits):  # oldest first
        if not timedelta(minutes=-5) <= parse_when(when) - ended <= timedelta(minutes=90):
            continue
        text = subprocess.run(['git', 'show', f'{sha}:{TIMINGS_PATH}'],
                              cwd=REPO, check=True, capture_output=True, text=True).stdout
        if as_sermon(text, service['chapter']):
            print(f'Using the timings pushed at {when}.')
            return text
    print('No pushed timings match this stream.')
    return ''


def get_audio(drive, service, stream, work_dir):
    """The whole stream's audio: a recording left in the service's Drive folder, else YouTube's."""
    url = f"https://www.youtube.com/watch?v={stream['id']}"
    length = sermon_recording.parse_iso_duration(stream['contentDetails']['duration'])
    folder_name = f"12-24-2026 {service['key']}"
    folder = find_folder(drive, migrate_videos.DEST_FOLDER_ID, folder_name)
    recording = sermon_recording.find_recording(drive, folder) if folder else None
    if recording:
        print(f"Using {recording['name']!r} from Drive.")
        path = sermon_recording.download_recording(drive, recording, work_dir)
    else:
        cookies_path = None
        if os.environ.get('YOUTUBE_COOKIES_TXT'):
            cookies_path = os.path.join(work_dir, 'cookies.txt')
            with open(cookies_path, 'w') as f:
                f.write(os.environ['YOUTUBE_COOKIES_TXT'])
        try:
            path = sermon_audio.download_stream_audio(url, work_dir, cookies_path)
        except (RuntimeError, subprocess.CalledProcessError) as e:
            print(f"Download failed: {e}\n{getattr(e, 'stderr', '') or ''}")
            migrate_videos.get_or_create_folder(drive, migrate_videos.DEST_FOLDER_ID, folder_name)
            raise Problem(
                f"YouTube refused the download ({sermon_recording.short_reason(e)}). It is tried again "
                f"every half hour until noon. To do it by hand: download the stream at "
                f"{sermon_recording.studio_url(url)}, name the file 'Sermon Recording' and put it in the "
                f"'{folder_name}' folder in Drive (https://drive.google.com/drive/folders/"
                f"{migrate_videos.DEST_FOLDER_ID})")
    got = sermon_audio.probe_duration(path)
    # Just after a stream ends YouTube can serve only part of it, and every
    # timestamp would then land in the wrong place.
    if abs(got - length) > sermon_recording.LENGTH_TOLERANCE_SECONDS:
        message = (f"the audio is {sermon_recording.clock(got)} long but the stream is "
                   f"{sermon_recording.clock(length)}")
        raise Problem(message) if recording else NotReady(message)
    return path


def cut(service, timings, description, audio_path, out_path):
    """Render the video. Returns (notes for the text, whether a person must check it first)."""
    notes, private = [], False
    sermon_audio.NOTES.clear()
    start, end, source = sermon_audio.choose_sermon_span(
        as_sermon(timings, service['chapter']), audio_path,
        as_sermon(description, service['chapter']), service['title'].split('||')[0].strip())
    if source == 'audio':
        private = True
        notes.append('the timestamps were unusable, so it was found by listening to the stream')
    elif service['end_prompt']:
        end, note = end_before_offering(service, audio_path, start, end)
        if note:
            notes.append(note)
    end = sermon_audio.trim_after_speech(audio_path, start, end)
    end = sermon_audio.trim_trailing_silence(audio_path, start, end)
    if end - start < SHORT_SECONDS:
        private = True
        notes.append(f'it is only {sermon_recording.clock(end - start)} long')
    print(f'Cut: {start:.0f}s-{end:.0f}s, from the {source}.')
    sermon_audio.render_sermon_video(audio_path, migrate_videos.PODCAST_IMAGE, start, end, out_path)
    return notes + list(sermon_audio.NOTES), private


def end_before_offering(service, audio_path, start, end):
    """(end, note): the end moved back to the preacher's last words."""
    window = sermon_audio.BOUNDARY_WINDOW_SECONDS
    try:
        api_key = os.environ.get('GEMINI_API_KEY')
        if not api_key:
            raise ValueError('GEMINI_API_KEY is not set')
        spoken = sermon_audio.ask_gemini_for_boundary(
            audio_path, max(end - window, start + window), end, service['end_prompt'], api_key)
        if spoken - start < SHORT_SECONDS:
            raise ValueError(f'it put the end {spoken - start:.0f}s in')
    except Exception as e:
        print(f'Could not find where the reflection ends ({e}); keeping the chapter end.')
        return end, 'it may include the invitation to the offering at the end'
    return min(spoken + sermon_audio.SPEECH_TAIL_PAD_SECONDS, end), None


def find_folder(drive, parent_id, name):
    files = drive.files().list(
        q=f"'{parent_id}' in parents and name = '{name}' and "
          "mimeType = 'application/vnd.google-apps.folder' and trashed = false",
        supportsAllDrives=True, includeItemsFromAllDrives=True, fields='files(id, name)',
    ).execute().get('files', [])
    return files[0]['id'] if files else None


def build_description(service, stream_url):
    with open(TEMPLATE_PATH, encoding='utf-8') as f:
        text = f.read()
    return (text.replace('YOUTUBE SERVICE LINK', stream_url)
            .replace('OW LINK', f"https://www.fccla.org/ows/12-24-26-{service['key']}"))


def already_on_youtube(youtube, title):
    token = None
    while True:
        page = youtube.playlistItems().list(part='snippet', playlistId=migrate_videos.YOUTUBE_PLAYLIST_ID,
                                            maxResults=50, pageToken=token).execute()
        for item in page.get('items', []):
            if item['snippet']['title'] == title:
                return item['snippet']['resourceId']['videoId']
        token = page.get('nextPageToken')
        if not token:
            return None


def upload(youtube, service, path, stream_url, privacy):
    media = migrate_videos.MediaFileUpload(path, chunksize=-1, resumable=True, mimetype='video/mp4')
    request = youtube.videos().insert(part='snippet,status', media_body=media, body={
        'snippet': {'title': service['title'], 'description': build_description(service, stream_url),
                    'categoryId': '29'},
        'status': {'privacyStatus': privacy, 'selfDeclaredMadeForKids': False}})
    response = None
    while response is None:
        _, response = request.next_chunk()
    return response['id']


def finish(drive, youtube, service, video_id):
    """Playlist and thumbnail. Returns what didn't work; the video is up either way."""
    notes = []
    try:
        youtube.playlistItems().insert(part='snippet', body={'snippet': {
            'playlistId': migrate_videos.YOUTUBE_PLAYLIST_ID,
            'resourceId': {'kind': 'youtube#video', 'videoId': video_id}}}).execute()
    except Exception as e:
        print(f'Playlist: {e}')
        notes.append('it could not be added to the sermon playlist')
    try:
        name, thumb = f"12-24-2026 {service['key']}", None
        for parent in (migrate_videos.DEST_FOLDER_ID, SERVICE_THUMBNAILS_FOLDER_ID):
            folder = find_folder(drive, parent, name)
            thumb = migrate_videos.fetch_thumbnail(drive, folder) if folder else None
            if thumb:
                break
        if not thumb:
            raise ValueError(f'no image in a {name!r} folder')
        youtube.thumbnails().set(videoId=video_id,
                                 media_body=migrate_videos.MediaFileUpload(thumb)).execute()
        os.remove(thumb)
    except Exception as e:
        print(f'Thumbnail: {e}')
        notes.append('its thumbnail could not be set')
    return notes


def make_video(drive, youtube, service, entry, state, dry_run):
    existing = already_on_youtube(youtube, service['title'])
    if existing:
        print(f'Already on YouTube: {existing}')
        entry.update(status='done', video_id=existing)
        return
    stream = find_stream(youtube, service)
    stream_url = f"https://www.youtube.com/watch?v={stream['id']}"
    timings = pushed_timings(service, stream)
    work_dir = tempfile.mkdtemp()
    try:
        audio_path = get_audio(drive, service, stream, work_dir)
        out_path = os.path.join(work_dir, 'sermon.mp4')
        try:
            notes, private = cut(service, timings, stream['snippet'].get('description', ''),
                                 audio_path, out_path)
        except (ValueError, RuntimeError, subprocess.CalledProcessError) as e:
            raise Problem(f'the reflection could not be cut out ({e})')
        privacy = 'private' if private else 'public'
        if dry_run:
            print(f"Dry run: would upload {service['title']!r} as {privacy}. Notes: {notes}")
            return
        # From here a failure must not lead to a second copy, so it isn't retried.
        entry['status'] = 'check'
        save_state(state)
        try:
            video_id = upload(youtube, service, out_path, stream_url, privacy)
        except Exception as e:
            raise Problem(f'the upload to YouTube failed ({e}). It is not tried again, in case part of it '
                          'went through: check YouTube Studio')
        entry.update(status='done', video_id=video_id, privacy=privacy,
                     uploaded_at=datetime.now(timezone.utc).isoformat())
        save_state(state)
        print(f'Uploaded {video_id} ({privacy}).')
        notes += finish(drive, youtube, service, video_id)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    migrate_videos.dispatch_event('sermon_series_video_uploaded', {
        'video_title': service['title'], 'video_url': f'https://youtube.com/watch?v={video_id}',
        'privacy_status': privacy})
    if notes:
        check = ('. It is PRIVATE: check it, then make it public in YouTube Studio' if private else '')
        migrate_videos.notify_problem(
            '12-24-2026', f"The Christmas Eve {service['key']} sermon video uploaded, but "
                          f"{'; '.join(notes)}{check}.")


def text_once(entry, service, message):
    print(message)
    # Numbers vary between tries (lengths, timestamps); the same problem is texted once.
    kind = re.sub(r'\d+', '#', message)[:120]
    if kind in entry.setdefault('texted', []):
        return
    entry['texted'].append(kind)
    migrate_videos.notify_problem('12-24-2026', f"Christmas Eve {service['key']} sermon video: {message}.")


def main(now=None):
    now = now or datetime.now(timezone.utc)
    dry_run = os.environ.get('DRY_RUN') == '1'
    if not dry_run and not NOT_BEFORE <= now < NOT_AFTER:
        print('Only runs from 3am on 12/25/2026 through 12/26.')
        return 0
    # The 11pm reflection may be under the Sunday minimum of 3 minutes.
    sermon_audio.MIN_SERMON_SECONDS = SHORTEST_SECONDS

    state = load_state()
    due = [s for s in SERVICES if dry_run or is_due(state.get(s['key'], {}), now)]
    if not due:
        print('Nothing due.')
        return 0
    drive = migrate_videos.get_drive_service()
    youtube = migrate_videos.get_youtube_service()
    failed = 0
    for service in due:
        print(f"--- {service['key']}: {service['title']}")
        entry = state.setdefault(service['key'], {})
        entry['last_attempt'] = now.isoformat()
        try:
            if not drive or not youtube:
                raise Problem('could not sign in to Google Drive or YouTube')
            make_video(drive, youtube, service, entry, state, dry_run)
        except NotReady as e:
            print(f'Not ready: {e}')
            # By 6am it should have been.
            if not dry_run and now >= NOT_BEFORE + timedelta(hours=3):
                text_once(entry, service, f'still waiting on YouTube ({e}). It is tried again every half '
                                          'hour until noon')
        except Exception as e:  # one service's trouble must not stop the other
            failed += 1
            message = str(e) if isinstance(e, Problem) else f'{type(e).__name__}: {e}'
            if dry_run:
                print(f'Problem: {message}')
            else:
                text_once(entry, service, message)
        if not dry_run:
            save_state(state)
    return 1 if failed and dry_run else 0


if __name__ == '__main__':
    sys.exit(main())
