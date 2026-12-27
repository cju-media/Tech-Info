import os
import json
import io
import re
import time
import datetime
import zoneinfo

import service_keys

# The third-party stack is only needed for the Drive/YouTube API calls. Guard
# the imports so the pure date/skip helpers (get_acceptable_service_sundays,
# resolve_service_sunday) stay importable for unit tests without the full
# Google client libraries installed. main() genuinely needs them and will
# fail loudly at call time if they're missing.
try:
    import requests
    from googleapiclient.discovery import build
    from google.oauth2 import service_account
    from google.oauth2.credentials import Credentials
    from googleapiclient.http import MediaIoBaseUpload
    import dateutil.parser
except ImportError:
    pass

PARENT_FOLDER_ID = '1Ji2Bbe7vWTcaRCpdQOjzwQgxsIoOWdy4'
YOUTUBE_PLAYLIST_ID = 'PLGtiSp5WvUc_I0M_vvfSdGY9dJ43ZofXs'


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

def get_youtube_service():
    creds_json = os.environ.get('YOUTUBE_CREDENTIALS_JSON')
    if not creds_json:
        print("Warning: YOUTUBE_CREDENTIALS_JSON environment variable not found.")
        return None

    try:
        creds_info = json.loads(creds_json)
        creds = Credentials.from_authorized_user_info(creds_info)
        service = build('youtube', 'v3', credentials=creds)
        print("Using YOUTUBE_CREDENTIALS_JSON for YouTube authentication.")
        return service
    except Exception as e:
        print(f"Error authenticating with YouTube: {e}")
        return None

def get_upcoming_stream_url(service, target_date):
    if not service:
        return None

    try:
        playlist_response = service.playlistItems().list(
            part='snippet',
            playlistId=YOUTUBE_PLAYLIST_ID,
            maxResults=50
        ).execute()

        video_ids = [item['snippet']['resourceId']['videoId'] for item in playlist_response.get('items', [])]
        if not video_ids:
            return None

        video_response = service.videos().list(
            part='snippet,liveStreamingDetails',
            id=','.join(video_ids)
        ).execute()

        la_tz = zoneinfo.ZoneInfo('America/Los_Angeles')

        for video in video_response.get('items', []):
            if 'liveStreamingDetails' in video:
                scheduled_start_time = video['liveStreamingDetails'].get('scheduledStartTime')
                if scheduled_start_time:
                    start_time_utc = dateutil.parser.parse(scheduled_start_time)
                    start_time_la = start_time_utc.astimezone(la_tz)
                    if start_time_la.date() == target_date:
                        return f"https://youtube.com/watch?v={video['id']}"

    except Exception as e:
        print(f"Error fetching upcoming streams from YouTube: {e}")

    return None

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

def get_acceptable_service_sundays(now=None):
    """The Sunday(s) a run right now could legitimately be generating output for.

    Monday-Saturday that's the coming Sunday. On Sunday it's *today* - the
    service is happening now, not next week (the old ``6 - weekday()`` math
    rolled forward a full week here, which made the freshness check below
    reject content that had just been generated for today's service). A
    Monday/Tuesday catch-up run (e.g. the Monday video migration needing the
    title/description files) may also still be about the Sunday that just
    passed, so include that too.

    ``now`` (a date or datetime, America/Los_Angeles) defaults to the current
    time; it exists so tests can pin the day of week.
    """
    if now is None:
        now = datetime.datetime.now(zoneinfo.ZoneInfo("America/Los_Angeles"))
    today = now.date() if isinstance(now, datetime.datetime) else now
    upcoming_sunday = today + datetime.timedelta(days=(6 - today.weekday()) % 7)
    acceptable = {upcoming_sunday}
    if today.weekday() in (0, 1):  # Mon/Tue
        acceptable.add(upcoming_sunday - datetime.timedelta(days=7))
    return acceptable

def resolve_service_sunday(target_date, now=None):
    """Decide which Sunday this run should label its output for.

    ``target_date`` is the Sunday stamped in service_titles_state.json for the
    current sermon-title.txt content (see get_sermon_title_target_date; may be
    None). Returns ``(sunday_date, None)`` when output should be generated for
    that Sunday, or ``(None, reason)`` when the run should skip - either
    because the stamp is missing or because it points at a week that isn't a
    current service Sunday (stale content left over because no fresh Order of
    Worship was processed)."""
    acceptable = get_acceptable_service_sundays(now)
    if target_date is None:
        return None, (
            "service_titles_state.json has no recorded target_date for the "
            "current sermon-title.txt content, so it can't be confirmed as "
            "fresh. Skipping rather than risk mislabeling stale content - "
            "re-run once update_service_titles.py has processed a new OW PDF."
        )
    if target_date not in acceptable:
        wanted = ", ".join(str(d) for d in sorted(acceptable))
        return None, (
            f"sermon-title.txt was generated for {target_date}, which isn't a "
            f"current service Sunday ({wanted}) - no fresh Order of Worship "
            "has been processed. Skipping instead of re-publishing stale content."
        )
    return target_date, None

def get_sermon_title_target_date():
    """The Sunday update_service_titles.py actually generated the current
    sermon-title.txt/sermon-minister.txt content for, per the stamp it
    writes to service_titles_state.json. Returns None if missing/unreadable
    (e.g. an older state file from before this stamp existed) - callers
    should treat that as "unknown, don't guess"."""
    state_file = "service_titles_state.json"
    if not os.path.exists(state_file):
        return None
    try:
        with open(state_file, "r") as f:
            state_data = json.load(f)
        target_date_str = state_data.get("target_date")
        if not target_date_str:
            return None
        return datetime.date.fromisoformat(target_date_str)
    except Exception as e:
        print(f"Warning: could not read target_date from {state_file}: {e}")
        return None

def get_or_create_folder(service, folder_name, parent_id):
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
        print(f"Creating folder '{folder_name}'...")
        file_metadata = {
            'name': folder_name,
            'mimeType': 'application/vnd.google-apps.folder',
            'parents': [parent_id]
        }
        folder = service.files().create(
            body=file_metadata,
            supportsAllDrives=True,
            fields='id'
        ).execute()
        print(f"Created folder '{folder_name}' with ID: {folder.get('id')}")
        return folder.get('id')

def upload_to_drive(service, file_path, filename, parent_folder_id):
    print(f"Uploading {filename} to Google Drive...")
    query = f"'{parent_folder_id}' in parents and name = '{filename}' and trashed = false"

    results = service.files().list(
        q=query,
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
        fields="files(id, name)"
    ).execute()
    files = results.get('files', [])

    media = MediaIoBaseUpload(io.BytesIO(open(file_path, "rb").read()), mimetype='text/plain', resumable=True)

    if files:
        file_id = files[0]['id']
        service.files().update(
            fileId=file_id,
            media_body=media,
            supportsAllDrives=True
        ).execute()
        print(f"Updated existing file {filename} in Drive.")
    else:
        file_metadata = {
            'name': filename,
            'parents': [parent_folder_id]
        }
        service.files().create(
            body=file_metadata,
            media_body=media,
            supportsAllDrives=True
        ).execute()
        print(f"Created new file {filename} in Drive.")

def sunday_titles_source(now=None):
    """(service-titles folder, Sunday it's for) to build the sermon series from.

    Each OW now has its own generated folder (Worship Scripts/services/<key>/,
    see service_keys.py), so read the Sunday's own: during Christmas week the
    live service-titles/ holds Christmas Eve's services until the last one has
    aired, and the 12/27 entry shouldn't wait for that. Falls back to the live
    folder and its stamped target_date when the Sunday has no folder."""
    for sunday in sorted(get_acceptable_service_sundays(now), reverse=True):
        key = service_keys.resolve_key(sunday, None)
        if key and os.path.exists(os.path.join(service_keys.titles_dir(key), "sermon-title.txt")):
            return service_keys.titles_dir(key), sunday
    return "service-titles", get_sermon_title_target_date()

def series_title(title, minister):
    """The Sermon Series video title, or None when the service has no sermon (a
    blank sermon-title.txt, e.g. the Sunday after Christmas)."""
    title = re.sub(r"^sermon\s*-\s*", "", title.strip(), flags=re.IGNORECASE).strip()
    if not title:
        return None
    return f"{title} - {minister} || FCCLA Sermon"

def main():
    # 1. Read input files
    titles_dir, target_date = sunday_titles_source()
    title_path = os.path.join(titles_dir, "sermon-title.txt")
    minister_path = os.path.join(titles_dir, "sermon-minister.txt")

    try:
        with open(title_path, "r") as f:
            title = f.read().strip()
    except FileNotFoundError:
        print(f"Could not find {title_path}")
        return

    try:
        with open(minister_path, "r") as f:
            minister = f.read().strip()
    except FileNotFoundError:
        print(f"Could not find {minister_path}")
        return

    # A sermon inside another item isn't in the OW's titles; it is described by hand.
    key = service_keys.resolve_key(target_date, None) if target_date else None
    sermon = service_keys.read_sermon(key) if key else None
    if sermon:
        title, minister = sermon["title"], sermon["minister"]

    # 2. Process title
    formatted_text = series_title(title, minister)
    if not formatted_text:
        print(f"{title_path} is blank: no sermon in this service. Not making Sermon Series files.")
        return

    # 3. Calculate date and output filename
    #
    # service_titles_state.json's target_date is the authoritative "which
    # Sunday is the current sermon-title.txt content for" - it's stamped by
    # update_service_titles.py when it processes an Order of Worship PDF. Use
    # it as the label date, and guard only against it being genuinely stale
    # (content left over from a week or more ago because no new OW was
    # processed), so we never re-publish old content as a different week's.
    sunday, skip_reason = resolve_service_sunday(target_date)
    if skip_reason:
        print(skip_reason)
        return

    date_str = sunday.strftime("%m-%d-%Y")

    output_dir = "Sermon-Series"
    if not os.path.exists(output_dir):
        os.makedirs(output_dir)

    output_filename = f"Sermon Series Title {date_str}.txt"
    output_path = os.path.join(output_dir, output_filename)

    # 4. Process description
    desc_template_path = os.path.join("Sermon-Series", "Sermon-Series-Description.txt")
    desc_output_filename = f"SS Description-{date_str}.txt"
    desc_output_path = os.path.join(output_dir, desc_output_filename)

    desc_text = None
    try:
        with open(desc_template_path, "r") as f:
            desc_template = f.read()

        yt_service = get_youtube_service()
        youtube_link = get_upcoming_stream_url(yt_service, sunday)
        if not youtube_link:
            # This script can regenerate the same week's description more than
            # once (e.g. a later sermon-title correction re-triggers it)
            # before create_youtube_stream.py has scheduled the livestream
            # yet. Don't stomp an already-correct link from a prior run with
            # the placeholder just because the stream isn't found *this* time
            # - backfill_sermon_series_link.py is what actually fills this in
            # once the stream exists if we don't find it here.
            existing_link = None
            if os.path.exists(desc_output_path):
                try:
                    with open(desc_output_path, "r") as f:
                        existing_desc = f.read()
                    link_match = re.search(r"^Watch the Service: (.+)$", existing_desc, re.MULTILINE)
                    if link_match and link_match.group(1).strip() != "YOUTUBE SERVICE LINK":
                        existing_link = link_match.group(1).strip()
                except Exception as e:
                    print(f"Warning: could not check existing description for a link: {e}")

            if existing_link:
                youtube_link = existing_link
                print(f"Reusing previously-found stream link from existing description: {youtube_link}")
            else:
                youtube_link = "YOUTUBE SERVICE LINK"  # Fallback if not found
                print(f"Warning: Could not find upcoming stream for {date_str} in playlist.")

        # Calculate OW Link
        # e.g. 8-2-26 -> month-day-year (no leading zeros, 2 digit year)
        m = sunday.month
        d = sunday.day
        y = sunday.strftime("%y")
        ow_link = f"https://www.fccla.org/ows/{m}-{d}-{y}"

        desc_text = desc_template.replace("YOUTUBE SERVICE LINK", youtube_link).replace("OW LINK", ow_link)

    except FileNotFoundError:
        print(f"Warning: Could not find description template at {desc_template_path}")

    # 5. Write to local files
    with open(output_path, "w") as f:
        f.write(formatted_text)
    print(f"Successfully wrote local file: {output_path}")

    if desc_text is not None:
        with open(desc_output_path, "w") as f:
            f.write(desc_text)
        print(f"Successfully wrote local description file: {desc_output_path}")

    # 6. Upload to Drive
    drive_service = get_drive_service()
    if not drive_service:
        print("Skipping Google Drive upload due to missing credentials.")
        return

    target_folder_id = get_or_create_folder(drive_service, date_str, PARENT_FOLDER_ID)
    upload_to_drive(drive_service, output_path, output_filename, target_folder_id)

    if desc_text is not None:
         upload_to_drive(drive_service, desc_output_path, desc_output_filename, target_folder_id)

    dispatch_event('sermon_series_title_description_uploaded', {
        'date': date_str,
        'title': formatted_text,
        'has_description': desc_text is not None
    })

if __name__ == "__main__":
    main()
