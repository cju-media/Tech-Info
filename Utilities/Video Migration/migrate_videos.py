import os
import json
import requests
import time
from datetime import datetime, timedelta
import pytz
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaFileUpload
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
import io
import shutil
import subprocess
import sys
import tempfile

import nas_recording
import sermon_audio
import sermon_playlist
import sermon_recording

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..",
                                "Worship Scripts", "worship workflows"))
import service_keys  # noqa: E402

# The still shown over the sermon audio; the per-week Drive image is only the
# YouTube thumbnail.
PODCAST_IMAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'podcast-background.png')
# SERMON_TEST_RUN=1 (the workflow's test_run input): upload a private "[TEST]" copy
# even if the sermon is already on YouTube, and leave the playlist and the
# last_upload.json breadcrumb alone.
TEST_RUN = os.environ.get('SERMON_TEST_RUN') == '1'
# Set when this run was started by a recording from the upload dashboard, so
# someone is waiting to hear what became of it.
RECORDING_UPLOADED = os.environ.get('SERMON_RECORDING_UPLOADED') == '1'
DEST_FOLDER_ID = '1Ji2Bbe7vWTcaRCpdQOjzwQgxsIoOWdy4'
YOUTUBE_PLAYLIST_ID = 'PLGtiSp5WvUc9v95hvMCERRUvWBXJJsGrP'
# Where the Sunday livestream itself lives (create_youtube_stream.py's
# PLAYLIST_ID), as opposed to YOUTUBE_PLAYLIST_ID above, which is the
# sermon-series playlist this script uploads into.
WORSHIP_STREAM_PLAYLIST_ID = 'PLGtiSp5WvUc_I0M_vvfSdGY9dJ43ZofXs'
STREAM_LINK_PLACEHOLDER = 'YOUTUBE SERVICE LINK'
# Services downloaded from YouTube Studio on the Mac this runs on, named "<stream id>.mp4"
# (sermon_backlog.py uses the same folder).
SAVED_SERVICES_DIR = os.path.expanduser('~/Movies/Service Videos')


def dispatch_event(event_type, client_payload, max_retries=4, backoff_seconds=3):
    """Fire a repository_dispatch event so imessage_notifications.yml (or
    anything else) can react. Mirrors Youtube Processing/create_youtube_stream.py.

    Retries with exponential backoff on transient failures (network errors,
    429 rate limiting, and 5xx GitHub API outages) so a momentary blip in
    GitHub's API doesn't silently swallow the notification."""
    pat = os.environ.get('PAT')
    if not pat:
        print("Warning: PAT environment variable not set, cannot dispatch GitHub event.")
        return

    repo = "cju-media/tech-info"
    url = f"https://api.github.com/repos/{repo}/dispatches"
    headers = {
        "Accept": "application/vnd.github.v3+json",
        "Authorization": f"token {pat}"
    }
    payload = {"event_type": event_type, "client_payload": client_payload}

    for attempt in range(1, max_retries + 1):
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=15)
        except requests.exceptions.RequestException as e:
            if attempt < max_retries:
                wait = backoff_seconds * (2 ** (attempt - 1))
                print(f"Error dispatching '{event_type}' github event (attempt {attempt}/{max_retries}): {e}. Retrying in {wait}s...")
                time.sleep(wait)
                continue
            print(f"Error dispatching '{event_type}' github event after {max_retries} attempts: {e}")
            return

        if response.status_code == 204:
            print(f"Successfully dispatched '{event_type}' github event.")
            return

        retryable = response.status_code == 429 or response.status_code >= 500
        if retryable and attempt < max_retries:
            wait = backoff_seconds * (2 ** (attempt - 1))
            print(f"Failed to dispatch '{event_type}' github event (attempt {attempt}/{max_retries}): "
                  f"{response.status_code} {response.text}. Retrying in {wait}s...")
            time.sleep(wait)
            continue

        print(f"Failed to dispatch '{event_type}' github event: {response.status_code} {response.text}")
        return

def notify_problem(date_str, message):
    """Text a problem (the notifier prefixes a warning sign). Always printed too."""
    print(message)
    dispatch_event('video_migration_upload_skipped', {'date': date_str, 'message': message})


def find_worship_stream_url(youtube_service, service_date):
    """The public URL of the worship livestream scheduled for service_date, or None."""
    try:
        playlist_response = youtube_service.playlistItems().list(
            part='snippet',
            playlistId=WORSHIP_STREAM_PLAYLIST_ID,
            maxResults=50
        ).execute()
        video_ids = [item['snippet']['resourceId']['videoId']
                     for item in playlist_response.get('items', [])]

        for start in range(0, len(video_ids), 50):
            video_response = youtube_service.videos().list(
                part='liveStreamingDetails',
                id=','.join(video_ids[start:start + 50])
            ).execute()
            for video in video_response.get('items', []):
                scheduled = (video.get('liveStreamingDetails') or {}).get('scheduledStartTime')
                if not scheduled:
                    continue
                # RFC 3339 with a trailing Z, which fromisoformat only
                # accepts from 3.11 on; this workflow runs 3.10.
                started = datetime.fromisoformat(scheduled.replace('Z', '+00:00'))
                if started.astimezone(pytz.timezone('America/Los_Angeles')).date() == service_date:
                    return f"https://www.youtube.com/watch?v={video['id']}"
    except Exception as e:
        print(f"Could not look up the worship stream for {service_date}: {e}")
    return None


def fetch_stream_description(youtube_service, stream_url):
    """The livestream's current YouTube description (its chapters may have been
    corrected by hand), or '' if it can't be read."""
    try:
        items = youtube_service.videos().list(
            part='snippet', id=stream_url.split('v=')[-1]).execute().get('items', [])
        return items[0]['snippet'].get('description', '') if items else ''
    except Exception as e:
        print(f"Could not read the livestream's description: {e}")
        return ''


def resolve_stream_link(description, youtube_service, service_date, service_date_str):
    """Swap the "Watch the Service:" placeholder for the real stream URL.

    create_sermon_series.py writes the placeholder whenever it runs before
    the livestream exists, and backfill_sermon_series_link.py normally
    patches it once the stream is created. That backfill only runs off a
    repository_dispatch, though, so anything that stops the dispatch leaves
    the placeholder in the description file -- and this script would upload
    it verbatim onto a public video. By the time we migrate, the stream has
    already happened, so we can look the link up ourselves. Failing that,
    drop the line rather than publish the placeholder.
    """
    if STREAM_LINK_PLACEHOLDER not in description:
        return description

    stream_url = find_worship_stream_url(youtube_service, service_date)
    if stream_url:
        print(f"Description still had the {STREAM_LINK_PLACEHOLDER} placeholder; "
              f"filling in {stream_url}.")
        return description.replace(STREAM_LINK_PLACEHOLDER, stream_url)

    msg = (
        f"Video migration: the {service_date_str} sermon description still had the "
        f"'{STREAM_LINK_PLACEHOLDER}' placeholder and no livestream for that date could "
        "be found in the worship playlist. The line was dropped from the uploaded "
        "description rather than published as-is - add the link by hand if the stream exists."
    )
    print(msg)
    dispatch_event('video_migration_placeholder_link', {
        'date': service_date_str,
        'message': msg,
    })
    kept = [line for line in description.splitlines()
            if STREAM_LINK_PLACEHOLDER not in line]
    return "\n".join(kept).strip()


def record_last_upload(video_id, title, service_date_str):
    """Write a breadcrumb the tech-info dashboard reads to show when the most
    recent sermon recording was migrated to YouTube. Committed by
    video_migration.yml."""
    path = os.path.join("Utilities", "Video Migration", "last_upload.json")
    try:
        with open(path, "w") as f:
            json.dump({
                "uploaded_at": datetime.now(pytz.utc).isoformat(),
                "service_date": service_date_str,
                "video_title": title,
                "video_url": f"https://www.youtube.com/watch?v={video_id}",
            }, f, indent=2)
        print(f"Recorded last-upload breadcrumb to {path}")
    except Exception as e:
        print(f"Warning: could not write {path}: {e}")

def get_drive_service():
    oauth_json = os.environ.get('GDRIVE_OAUTH_JSON')
    if oauth_json:
        try:
            creds_dict = json.loads(oauth_json)
            creds = Credentials.from_authorized_user_info(creds_dict, scopes=['https://www.googleapis.com/auth/drive'])
            print("Using GDRIVE_OAUTH_JSON for authentication.")
            return build('drive', 'v3', credentials=creds)
        except Exception as e:
            print(f"Error parsing GDRIVE_OAUTH_JSON: {e}")

    service_account_json = os.environ.get('GDRIVE_SERVICE_ACCOUNT_JSON')
    if service_account_json:
        try:
            creds_dict = json.loads(service_account_json)
            creds = service_account.Credentials.from_service_account_info(
                creds_dict, scopes=['https://www.googleapis.com/auth/drive']
            )
            print("Using GDRIVE_SERVICE_ACCOUNT_JSON for authentication.")
            return build('drive', 'v3', credentials=creds)
        except Exception as e:
            print(f"Error parsing GDRIVE_SERVICE_ACCOUNT_JSON: {e}")
            return None

    print("Warning: Neither GDRIVE_OAUTH_JSON nor GDRIVE_SERVICE_ACCOUNT_JSON is set.")
    return None


def get_youtube_service():
    creds_json = os.environ.get('YOUTUBE_CREDENTIALS_JSON')
    if not creds_json:
        print("Error: YOUTUBE_CREDENTIALS_JSON environment variable not found.")
        return None

    try:
        creds_info = json.loads(creds_json)
        creds = Credentials.from_authorized_user_info(creds_info)
        service = build('youtube', 'v3', credentials=creds)
        return service
    except Exception as e:
        print(f"Error authenticating with YouTube: {e}")
        return None

def get_or_create_folder(service, parent_id, folder_name):
    query = f"'{parent_id}' in parents and name = '{folder_name}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    results = service.files().list(
        q=query,
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
        fields="files(id, name)"
    ).execute()
    files = results.get('files', [])
    if files:
        print(f"Found existing folder '{folder_name}' with ID: {files[0]['id']}")
        return files[0]['id']
    else:
        file_metadata = {
            'name': folder_name,
            'parents': [parent_id],
            'mimeType': 'application/vnd.google-apps.folder'
        }
        folder = service.files().create(
            body=file_metadata,
            supportsAllDrives=True,
            fields='id'
        ).execute()
        print(f"Created new folder '{folder_name}' with ID: {folder.get('id')}")
        return folder.get('id')

def fetch_thumbnail(service, folder_id):
    """Download the first image in a Drive folder to /tmp. Returns its path, or None."""
    print("Searching for thumbnail image...")
    query = f"'{folder_id}' in parents and (mimeType = 'image/jpeg' or mimeType = 'image/png' or mimeType = 'image/jpg' or mimeType = 'image/webp') and trashed = false"
    images = service.files().list(
        q=query,
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
        fields="files(id, name)"
    ).execute().get('files', [])
    if not images:
        print("No image file found in the destination folder to use as a thumbnail.")
        return None

    thumb_file = images[0]
    print(f"Found thumbnail image: {thumb_file['name']}")
    local_path = f"/tmp/{thumb_file['name']}"
    request = service.files().get_media(fileId=thumb_file['id'])
    with io.FileIO(local_path, 'wb') as fh:
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while done is False:
            status, done = downloader.next_chunk()
    return local_path


def find_timings_path(service_date, service_date_str):
    """The service's timings.txt: the Monday archive, or, until that has run, the
    live file the OSC server pushed when the stream ended (only if it is this
    service's)."""
    archived = os.path.join('Utilities', 'Archives', service_date.isoformat(), 'timings.txt')
    if os.path.exists(archived):
        return archived

    # update_youtube_stream.py files each pushed timings.txt under the service
    # whose stream ended (Worship Scripts/services/<date>/ for a Sunday). Since
    # streams are now created weeks ahead, last_stream.json below usually
    # names a later service, so this is the reliable place before the archive.
    filed = os.path.join('Worship Scripts', 'services', service_date.isoformat(), 'timings.txt')
    if os.path.exists(filed):
        return filed

    # A service with its own folder would have had its times filed there, so the live
    # file is still an earlier service's (Christmas Eve's, on 2026-12-27).
    if service_keys.services_on(service_date):
        return None

    live =os.path.join('Youtube Processing', 'timings.txt')
    try:
        with open(os.path.join('Youtube Processing', 'last_stream.json')) as f:
            live_date = json.load(f).get('service_date')
    except (OSError, ValueError):
        return None
    if live_date == service_date_str and os.path.exists(live):
        print(f"No archive for {service_date_str} yet; using the live {live}.")
        return live
    return None


def build_sermon_video(service, folder_id, youtube_service, service_date, service_date_str, sermon_title=''):
    """Render the sermon mp4 (the podcast image over the sermon's slice of the
    livestream audio). Returns its path, or None after telling the iMessage notifier why
    there is nothing to upload.

    The audio is the recording uploaded to the Sunday's Drive folder if there is
    one, then the ATEM's recording from the NAS (nas_recording), then the service saved
    from YouTube Studio on this Mac, otherwise downloaded from YouTube. If YouTube
    refuses, the text asks for that upload."""
    def skip(missing, detail):
        msg = (f"Video migration: the {service_date_str} sermon upload was skipped - "
               f"{detail}. Fix that and re-run 'Video Migration'.")
        print(msg)
        dispatch_event('video_migration_upload_skipped', {
            'date': service_date_str,
            'missing': missing,
            'message': msg,
        })

    timings_path = find_timings_path(service_date, service_date_str)
    timings_text = ''
    if timings_path:
        with open(timings_path, encoding='utf-8') as f:
            timings_text = f.read()
    else:
        print(f"No timings.txt for {service_date_str}; relying on the YouTube description or the audio.")

    stream_url = find_worship_stream_url(youtube_service, service_date)
    if not stream_url:
        skip('stream', "no livestream for that date in the worship playlist")
        return None

    work_dir = tempfile.mkdtemp()
    cookies_path = None
    nas_problem = None
    description = fetch_stream_description(youtube_service, stream_url)
    within = sermon_in_another_item(service_date)
    out_path = os.path.join('/tmp', f"sermon-{service_date_str}.mp4")
    try:
        recording = sermon_recording.find_recording(service, folder_id)
        if not recording:
            try:
                audio_path, (nas_timings, nas_description) = nas_recording.prepare(
                    service_date, youtube_service, stream_url, (timings_text, description), work_dir, within)
                print("Using the ATEM's recording from the NAS. Cutting the sermon and rendering the video...")
                sermon_audio.cut_sermon(nas_timings, audio_path, PODCAST_IMAGE, out_path,
                                        description=nas_description, sermon_title=sermon_title,
                                        within=within, slack=nas_recording.SLACK_SECONDS)
                return out_path
            except nas_recording.Unusable as e:
                nas_problem = str(e)
            except (ValueError, RuntimeError, subprocess.CalledProcessError) as e:
                nas_problem = f"the sermon could not be cut from it ({e})"
            print(f"The NAS recording wasn't used: {nas_problem}. Using YouTube's instead.")
        saved = os.path.join(SAVED_SERVICES_DIR, sermon_recording.video_id_of(stream_url) + '.mp4')
        if recording or os.path.exists(saved):
            if recording:
                print(f"Using {recording['name']!r} from Drive instead of downloading from YouTube.")
                audio_path = sermon_recording.download_recording(service, recording, work_dir)
            else:
                print(f"Using {saved} instead of downloading from YouTube.")
                # Sound only, or the service's own picture could end up in the sermon video.
                audio_path = os.path.join(work_dir, 'service-audio.m4a')
                subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', saved, '-map', '0:a:0',
                                '-c', 'copy', audio_path], check=True, stderr=subprocess.PIPE, text=True)
            problem = sermon_recording.length_problem(
                sermon_audio.probe_duration(audio_path),
                sermon_recording.stream_length(youtube_service, stream_url), service_date_str)
            if problem:
                notify_problem(service_date_str, problem)
                return None
        else:
            cookies = os.environ.get('YOUTUBE_COOKIES_TXT')
            if cookies:
                cookies_path = os.path.join(work_dir, 'cookies.txt')
                with open(cookies_path, 'w') as f:
                    f.write(cookies)

            print(f"Downloading livestream audio from {stream_url}...")
            try:
                audio_path = sermon_audio.download_stream_audio(stream_url, work_dir, cookies_path)
            except (RuntimeError, subprocess.CalledProcessError) as e:
                print(f"Download failed: {e}\n{getattr(e, 'stderr', '') or ''}")
                notify_problem(service_date_str, sermon_recording.upload_needed_message(
                    service_date_str, stream_url, sermon_recording.short_reason(e))
                    + f"\n\n(The NAS recording wasn't used: {nas_problem}.)")
                return None
        print("Cutting the sermon and rendering the video...")
        sermon_audio.cut_sermon(timings_text, audio_path, PODCAST_IMAGE, out_path,
                                description=description,
                                sermon_title=sermon_title,
                                within=within)
        if nas_problem:  # cut_sermon starts NOTES afresh
            sermon_audio.NOTES.append(f"its sound came from YouTube, because the NAS recording wasn't used: {nas_problem}.")
        return out_path
    except (ValueError, RuntimeError, subprocess.CalledProcessError) as e:
        stderr = (getattr(e, 'stderr', '') or '').strip().splitlines()
        detail = f"{e}" + (f" ({stderr[-1]})" if stderr else "")
        skip('audio-cut', f"could not build the video: {detail}")
        return None
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def sermon_in_another_item(service_date):
    """The service's sermon.json (see service_keys.read_sermon), or None."""
    for key, _, _ in service_keys.services_on(service_date):
        sermon = service_keys.read_sermon(key)
        if sermon:
            return sermon
    return None


def has_no_sermon(service_date):
    """True when this Sunday's OW was read and has no sermon or reflection: both its
    sermon-title.txt and sermon-minister.txt are blank, and no sermon.json names one. A Sunday whose OW was never
    processed, or that has only one of the two, is not "no sermon": something is
    missing, and the checks below say so."""
    services = service_keys.services_on(service_date)
    if not services or sermon_in_another_item(service_date):
        return False
    for key, _, _ in services:
        for name in ("sermon-title.txt", "sermon-minister.txt"):
            path = os.path.join(service_keys.titles_dir(key), name)
            if not os.path.exists(path) or service_keys.read_text(path):
                return False
    return True


def main():
    service = get_drive_service()
    if not service:
        notify_problem('the latest service',
                       "Video migration could not sign in to Google Drive (check GDRIVE_OAUTH_JSON). "
                       "No sermon video was uploaded - fix it and re-run 'Video Migration'.")
        return

    # Calculate yesterday (Sunday)
    tz = pytz.timezone('America/Los_Angeles')
    now = datetime.now(tz)

    # Check if today is Monday
    # if now.weekday() != 0:
    #    print("Today is not Monday. The script should only run on Mondays.")
    #    # We allow it to run anyway in case of manual execution

    yesterday = now - timedelta(days=1)
    # Ensure yesterday is Sunday? In standard logic, if we run on Monday, yesterday is Sunday.
    # What if it's run manually on Tuesday? Let's just find the most recent Sunday.
    days_since_sunday = (now.weekday() + 1) % 7
    if days_since_sunday == 0:
        days_since_sunday = 7 # if today is Sunday, look for last Sunday? No, if today is Sunday, Sunday is today (0). But script says "yesterday".
        # We will strictly use yesterday for this script if it runs on Mondays.

    # Just explicitly go back to the most recent Sunday
    sunday_date = now - timedelta(days=now.weekday() + 1)
    # On a Sunday this picks the previous one; SERVICE_DATE (MM-DD-YYYY) names the
    # service explicitly, e.g. to test with the stream that just finished.
    service_date_override = os.environ.get('SERVICE_DATE', '').strip()
    if service_date_override:
        sunday_date = tz.localize(datetime.strptime(service_date_override, '%m-%d-%Y'))

    sunday_str_formatted = sunday_date.strftime('%m-%d-%Y')
    print(f"Target Sunday date: {sunday_str_formatted}")

    if has_no_sermon(sunday_date.date()):
        msg = f"The {sunday_str_formatted} OW has no sermon or reflection, so there's no sermon video to make."
        print(msg)
        if RECORDING_UPLOADED:             # someone sent a recording and is waiting to hear
            notify_problem(sunday_str_formatted, msg)
        return

    # The video is rendered from the livestream's audio, so the Sunday's Drive
    # folder only needs to hold the title, description and thumbnail.
    dest_subfolder_id = get_or_create_folder(service, DEST_FOLDER_ID, sunday_str_formatted)

    # Search for Title and Description in the destination subfolder for YouTube upload
    youtube_service = get_youtube_service()
    if youtube_service:
        # We need to find the title and description files in the same dest_subfolder_id
        # Usually they are generated by create_sermon_series.py and uploaded here
        query_text_files = f"'{dest_subfolder_id}' in parents and mimeType = 'text/plain' and trashed = false"
        text_results = service.files().list(
            q=query_text_files,
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
            fields="files(id, name)"
        ).execute()

        video_title = None
        video_description = None

        for t_file in text_results.get('files', []):
            name_lower = t_file['name'].lower()
            if 'title' in name_lower:
                request = service.files().get_media(fileId=t_file['id'])
                fh = io.BytesIO()
                downloader = MediaIoBaseDownload(fh, request)
                done = False
                while done is False:
                    status, done = downloader.next_chunk()
                video_title = fh.getvalue().decode('utf-8').strip()
            elif 'description' in name_lower and 'sermon-series-description' not in name_lower: # prefer specific desc file if there are multiple? Actually, sermon series script outputs "SS Description-..."
                request = service.files().get_media(fileId=t_file['id'])
                fh = io.BytesIO()
                downloader = MediaIoBaseDownload(fh, request)
                done = False
                while done is False:
                    status, done = downloader.next_chunk()
                video_description = fh.getvalue().decode('utf-8').strip()

        if video_title and video_description:
            print(f"Found YouTube Title: {video_title}")

            # Check if video already exists in playlist (with pagination)
            already_uploaded = False
            next_page_token = None

            while not TEST_RUN:
                playlist_response = youtube_service.playlistItems().list(
                    part='snippet',
                    playlistId=YOUTUBE_PLAYLIST_ID,
                    maxResults=50,
                    pageToken=next_page_token
                ).execute()

                for item in playlist_response.get('items', []):
                    if item['snippet']['title'] == video_title:
                        print(f"Video with title '{video_title}' already exists in playlist. Skipping upload.")
                        already_uploaded = True
                        break

                if already_uploaded:
                    break

                next_page_token = playlist_response.get('nextPageToken')
                if not next_page_token:
                    break

            if already_uploaded and RECORDING_UPLOADED:
                notify_problem(sunday_str_formatted,
                               f"The {sunday_str_formatted} sermon recording arrived, but '{video_title}' is "
                               "already on YouTube, so nothing new was published.")
            if not already_uploaded:
                local_video_path = build_sermon_video(
                    service, dest_subfolder_id, youtube_service, sunday_date.date(), sunday_str_formatted,
                    sermon_title=video_title.split('||')[0].strip()
                )
                if not local_video_path:
                    return

                print("Sermon video rendered. Starting YouTube upload...")
                privacy_status = 'private' if TEST_RUN else os.environ.get('YOUTUBE_PRIVACY_STATUS', 'public')
                if sermon_audio.RESULT['private']:
                    # Found by ear, or in doubt: a person checks it before the public sees it.
                    privacy_status = 'private'
                upload_title = f"[TEST] {video_title}" if TEST_RUN else video_title

                try:
                    video_description = resolve_stream_link(
                        video_description, youtube_service,
                        sunday_date.date(), sunday_str_formatted
                    )
                    body = {
                        'snippet': {
                            'title': upload_title,
                            'description': video_description,
                            'categoryId': '29'  # Nonprofits & Activism
                        },
                        'status': {
                            'privacyStatus': privacy_status,
                            'selfDeclaredMadeForKids': False
                        }
                    }

                    media = MediaFileUpload(local_video_path, chunksize=-1, resumable=True, mimetype='video/mp4')
                    insert_request = youtube_service.videos().insert(
                        part=','.join(body.keys()),
                        body=body,
                        media_body=media
                    )

                    response = None
                    while response is None:
                        status, response = insert_request.next_chunk()
                        if status:
                            print(f"Upload {int(status.progress() * 100)}%.")

                    uploaded_video_id = response.get('id')
                    print(f"Video uploaded successfully! Video ID: {uploaded_video_id}")

                    if not TEST_RUN:
                        print(f"Adding video {uploaded_video_id} to playlist {YOUTUBE_PLAYLIST_ID}...")
                        sermon_playlist.place(youtube_service, uploaded_video_id, sunday_date.date())
                        print("Video added to playlist successfully.")

                    dispatch_event('sermon_series_video_uploaded', {
                        'video_title': upload_title,
                        'video_url': f"https://youtube.com/watch?v={uploaded_video_id}",
                        'privacy_status': privacy_status
                    })
                    if not TEST_RUN:
                        record_last_upload(uploaded_video_id, video_title, sunday_str_formatted)
                    for note in sermon_audio.NOTES:
                        notify_problem(sunday_str_formatted, f"The {sunday_str_formatted} sermon video uploaded, but {note}")

                    local_thumb_path = fetch_thumbnail(service, dest_subfolder_id)
                    if local_thumb_path:
                        print("Uploading custom thumbnail to YouTube...")
                        media_thumb = MediaFileUpload(local_thumb_path)
                        youtube_service.thumbnails().set(
                            videoId=uploaded_video_id,
                            media_body=media_thumb
                        ).execute()
                        print("Thumbnail uploaded successfully!")
                        os.remove(local_thumb_path)

                except Exception as e:
                    notify_problem(sunday_str_formatted,
                                   f"Video migration failed while uploading the {sunday_str_formatted} sermon to "
                                   f"YouTube: {e}. Check YouTube Studio for a partial upload before re-running "
                                   "'Video Migration', or it may upload a second copy.")

                # Cleanup local video file
                if os.path.exists(local_video_path):
                    os.remove(local_video_path)
                    print(f"Deleted local file {local_video_path}.")
        else:
            missing = []
            if not video_title:
                missing.append("title")
            if not video_description:
                missing.append("description")
            msg = (
                f"Video migration: the {sunday_str_formatted} sermon upload was skipped - "
                f"no {' or '.join(missing)} text file in the "
                f"'{sunday_str_formatted}' folder yet. Re-run 'Video Migration' once "
                "create_sermon_series.py has uploaded it."
            )
            print(msg)
            dispatch_event('video_migration_upload_skipped', {
                'date': sunday_str_formatted,
                'missing': ", ".join(missing),
                'message': msg,
            })
    else:
        msg = (
            f"Video migration: the {sunday_str_formatted} sermon upload was skipped - "
            "could not authenticate with YouTube "
            "(check YOUTUBE_CREDENTIALS_JSON)."
        )
        print(msg)
        dispatch_event('video_migration_upload_skipped', {
            'date': sunday_str_formatted,
            'missing': 'youtube-auth',
            'message': msg,
        })

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        # Anything uncaught: say so by text, then still fail the job.
        notify_problem('the latest service',
                       f"Video migration crashed: {type(e).__name__}: {e}. No sermon video was "
                       "uploaded - check the Video Migration run in GitHub Actions, then re-run it.")
        raise
