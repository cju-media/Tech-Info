"""Move a recording from the upload dashboard's sermon-upload/* branch to Drive.

Same hand-off as Display Videos (see Utilities/Display Videos/upload_display_videos.py):
10 MB parts plus a manifest on a short-lived branch, checked against the
dashboard's hash, and the branch deleted once the file is in Drive.
video_migration.yml runs this first on a push to such a branch, then the migration.

Env: BRANCH, GITHUB_TOKEN, GITHUB_REPOSITORY, GDRIVE_OAUTH_JSON. Writes
service_date and test_run to GITHUB_OUTPUT.
"""
import json
import os
import re
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, os.pardir, 'Display Videos'))

from upload_display_videos import GitHub, assemble  # noqa: E402

import sermon_recording  # noqa: E402

BRANCH_PREFIX = 'sermon-upload/'
QUEUE_PATH = 'Utilities/sermon_recording_queue'


def read_recording(gh, branch):
    """(manifest, bytes) of the recording on the branch, checked for completeness."""
    files = {f['name']: f['sha'] for f in gh.listing(QUEUE_PATH, branch)}
    manifest = json.loads(gh.blob(files['manifest.json']))
    # Used as a folder name and a workflow output, so accept nothing but a date.
    if not re.fullmatch(r'\d{2}-\d{2}-\d{4}', str(manifest.get('service_date'))):
        raise ValueError(f"bad service date {manifest.get('service_date')!r}")
    datetime.strptime(manifest['service_date'], '%m-%d-%Y')
    return manifest, assemble(manifest, files, gh.blob)


def file_extension(name):
    extension = os.path.splitext(name)[1].lower()
    return extension if re.fullmatch(r'\.[a-z0-9]{2,4}', extension) else '.m4a'


def main():
    branch = os.environ['BRANCH']
    if not branch.startswith(BRANCH_PREFIX):
        sys.exit(f'{branch} is not a {BRANCH_PREFIX}* branch.')
    gh = GitHub(os.environ['GITHUB_TOKEN'], os.environ['GITHUB_REPOSITORY'])
    manifest, data = read_recording(gh, branch)
    service_date = manifest['service_date']
    print(f"{manifest['name']}: {len(data) / 1048576:.1f} MB for {service_date}, all parts match.")

    from migrate_videos import DEST_FOLDER_ID, get_drive_service, get_or_create_folder
    drive = get_drive_service()
    if not drive:
        sys.exit('No Drive credentials.')
    folder_id = get_or_create_folder(drive, DEST_FOLDER_ID, service_date)
    saved = sermon_recording.save_recording(
        drive, folder_id, service_date, file_extension(manifest['name']), data)
    print(f"Saved to Drive as {saved['name']!r}.")

    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as f:
        f.write(f"service_date={service_date}\n")
        f.write(f"test_run={'true' if manifest.get('test_run') is True else 'false'}\n")
    gh.delete_branch(branch)
    print(f'Deleted {branch}.')


if __name__ == '__main__':
    main()
