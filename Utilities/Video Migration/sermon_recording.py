"""A Sunday's stream recording, uploaded by hand when YouTube refuses the download.

The upload dashboard's Sermon Recording zone sends the stream's audio through a
sermon-upload/* branch; receive_sermon_recording.py saves it in that Sunday's
Drive folder, and migrate_videos.py uses it instead of downloading from YouTube.
"""
import io
import os
import re

RECORDING_PREFIX = 'Sermon Recording'
DASHBOARD_URL = 'https://cju-media.github.io/Tech-Info/Utilities/uploads/'

# The sermon timestamps count from the start of the stream, so a recording that
# isn't the whole stream would be cut in the wrong place. Studio's download can
# differ from the listed length by a moment.
LENGTH_TOLERANCE_SECONDS = 10


def video_id_of(stream_url):
    return stream_url.split('v=')[-1]


def studio_url(stream_url):
    """The stream's page in YouTube Studio, where its Download option is."""
    return f"https://studio.youtube.com/video/{video_id_of(stream_url)}/edit"


def dashboard_url(service_date_str):
    """The upload dashboard with the Sermon Recording zone set to this service."""
    return f"{DASHBOARD_URL}?sermon={service_date_str}"


def upload_needed_message(service_date_str, stream_url, reason):
    return (f"You need to upload the {service_date_str} stream: YouTube refused the sermon "
            f"download ({reason}).\n\n"
            f"1. Download the stream (menu > Download): {studio_url(stream_url)}\n\n"
            f"2. Drop the full, untrimmed video in Sermon Recording: {dashboard_url(service_date_str)}\n\n"
            "The sermon will then be cut and published automatically.")


def short_reason(error):
    """The useful part of a yt-dlp failure, short enough for a text."""
    stderr = (getattr(error, 'stderr', '') or '').strip().splitlines()
    text = stderr[-1] if stderr else str(error)
    if 'not a bot' in text:
        return 'it asked for a sign-in'
    text = re.sub(r'^ERROR:\s*(\[[^\]]*\]\s*\S+:\s*)?', '', text)
    return text if len(text) <= 120 else text[:117] + '...'


def parse_iso_duration(text):
    """Seconds in an ISO 8601 duration ('PT1H32M10S'), or None if absent or zero."""
    match = re.fullmatch(r'P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?', text or '')
    if not match:
        return None
    days, hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return (days * 86400 + hours * 3600 + minutes * 60 + seconds) or None


def stream_length(youtube_service, stream_url):
    """The stream's length in seconds according to YouTube, or None if unknown."""
    try:
        items = youtube_service.videos().list(
            part='contentDetails', id=video_id_of(stream_url)).execute().get('items', [])
        return parse_iso_duration(items[0]['contentDetails'].get('duration')) if items else None
    except Exception as e:
        print(f"Could not read the livestream's length: {e}")
        return None


def clock(seconds):
    minutes, secs = divmod(int(round(seconds)), 60)
    return f"{minutes // 60}:{minutes % 60:02d}:{secs:02d}"


def length_problem(recording_seconds, stream_seconds, service_date_str):
    """What to text if the recording isn't the whole stream, else None."""
    if stream_seconds is None:
        print("YouTube gave no length for the stream; using the recording without comparing them.")
        return None
    if abs(recording_seconds - stream_seconds) <= LENGTH_TOLERANCE_SECONDS:
        return None
    return (f"The {service_date_str} sermon recording is {clock(recording_seconds)} long but the stream is "
            f"{clock(stream_seconds)}, so nothing was published. Check that it's the right stream and "
            f"wasn't trimmed, then upload it again: {dashboard_url(service_date_str)}")


def find_recording(drive, folder_id):
    """The newest uploaded recording in a Sunday's Drive folder, or None."""
    files = drive.files().list(
        q=f"'{folder_id}' in parents and name contains '{RECORDING_PREFIX}' and trashed = false",
        orderBy='modifiedTime desc', supportsAllDrives=True, includeItemsFromAllDrives=True,
        fields='files(id, name)').execute().get('files', [])
    return next((f for f in files if f['name'].startswith(RECORDING_PREFIX)), None)


def download_recording(drive, recording, out_dir):
    from googleapiclient.http import MediaIoBaseDownload
    path = os.path.join(out_dir, 'recording' + os.path.splitext(recording['name'])[1].lower())
    with io.FileIO(path, 'wb') as fh:
        downloader = MediaIoBaseDownload(fh, drive.files().get_media(fileId=recording['id']))
        done = False
        while not done:
            _, done = downloader.next_chunk()
    return path


def save_recording(drive, folder_id, service_date_str, extension, data):
    """Put the recording in the Sunday's folder, over an earlier one if there is one."""
    from googleapiclient.http import MediaIoBaseUpload
    media = MediaIoBaseUpload(io.BytesIO(data), mimetype='application/octet-stream',
                              resumable=True, chunksize=8 * 1024 * 1024)
    name = f'{RECORDING_PREFIX} {service_date_str}{extension}'
    existing = find_recording(drive, folder_id)
    if existing:
        return drive.files().update(fileId=existing['id'], body={'name': name}, media_body=media,
                                    fields='id, name', supportsAllDrives=True).execute()
    return drive.files().create(body={'name': name, 'parents': [folder_id]}, media_body=media,
                                fields='id, name', supportsAllDrives=True).execute()
