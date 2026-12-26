"""Sunday 8 AM: is the main ATEM set to the stream key today's service needs? Texts if not.

The right key is the one YouTube has bound to today's service stream. The ATEM's is read
over the network (read_atem_key.js) and never changed. Keys are never printed or texted:
they are named by their titles in YouTube Studio.

SERVICE_DATE=YYYY-MM-DD checks another day; --dry-run prints instead of texting.
"""
import datetime
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [HERE, os.path.join(REPO, 'Worship Scripts', 'worship workflows')]
import service_keys  # noqa: E402
import tech_alert  # noqa: E402

ATEM_IP = os.environ.get('ATEM_IP', '192.168.112.23')
ATEM_LIB = os.environ.get('ATEM_LIB') or (
    '/Users/soundteam/Documents/FCCLA-Shorts-Stream/atem-status-server/node_modules/atem-connection')
NODE = os.environ.get('NODE', '/usr/local/bin/node')
SERVICE_KEY_TITLE = 'Service Stream Key'


def read_atem_key():
    """The key in the ATEM ('' if blank), or None if it does not answer."""
    try:
        out = subprocess.run([NODE, os.path.join(HERE, 'read_atem_key.js')], capture_output=True, text=True,
                             timeout=90, env=dict(os.environ, ATEM_IP=ATEM_IP, ATEM_LIB=ATEM_LIB)).stdout
        return json.loads(out.strip().splitlines()[-1])['key']
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError, KeyError) as e:
        print(f'Reading the ATEM failed: {type(e).__name__}')
        return None


def youtube_keys(youtube):
    """{stream id: (title, key)} of every stream key on the channel."""
    keys, page = {}, None
    while True:
        reply = youtube.liveStreams().list(part='snippet,cdn', mine=True, maxResults=50, pageToken=page).execute()
        for item in reply.get('items', []):
            keys[item['id']] = (item['snippet']['title'], item['cdn']['ingestionInfo']['streamName'])
        page = reply.get('nextPageToken')
        if not page:
            return keys


def bound_key_id(youtube, video_id):
    """The stream key YouTube has tied to a broadcast, or None."""
    if not video_id:
        return None
    items = youtube.liveBroadcasts().list(part='contentDetails', id=video_id).execute().get('items', [])
    return items[0]['contentDetails'].get('boundStreamId') if items else None


def verdict(atem_key, needed, keys):
    """What to text, or None if the ATEM has the right key. needed is a stream id."""
    title, key = keys[needed]
    if atem_key is None:
        return (f'⚠️ Could not read the stream key from the ATEM. Please check that it is on and set to '
                f'"{title}" before the service.')
    if atem_key.strip() == key:
        return None
    has = next((t for t, k in keys.values() if k == atem_key.strip()), None)
    now = f'It is set to "{has}"' if has else ('It has no key' if not atem_key.strip() else
                                               'It has a key that is not on our YouTube channel')
    return f'⚠️ The ATEM has the wrong stream key for today\'s service. {now}, but it needs "{title}".'


def first_service(date):
    services = service_keys.services_on(date)
    return services[0][0] if services else None


def main():
    sys.path.insert(0, os.path.join(REPO, 'Youtube Processing'))
    from update_youtube_stream import get_youtube_service
    send = print if '--dry-run' in sys.argv else tech_alert.send
    date = service_keys.parse_date(os.environ.get('SERVICE_DATE')) or datetime.datetime.now(service_keys.TZ).date()
    service = first_service(date)
    try:
        youtube = get_youtube_service()
        keys = youtube_keys(youtube)
        needed = bound_key_id(youtube, (service_keys.read_stream(service) or {}).get('video_id')) if service else None
        source = f"the {service} stream's own key"
        if needed not in keys:
            source = 'the usual service key (no stream recorded for that day)'
            needed = next((i for i, (t, _) in keys.items() if t.strip().lower() == SERVICE_KEY_TITLE.lower()), None)
        if needed is None:
            raise LookupError(f'no key titled {SERVICE_KEY_TITLE}')
    except Exception as e:  # the check has to say something rather than fail quietly
        print(f'{type(e).__name__}')
        send('⚠️ Could not look up which stream key today\'s service needs, so the ATEM\'s key was not checked. '
             'Please check it before the service.')
        sys.exit(1)
    print(f'Comparing the ATEM with {source}.')
    problem = verdict(read_atem_key(), needed, keys)
    if problem:
        send(problem)
    else:
        print('The ATEM has the right stream key.')


if __name__ == '__main__':
    main()
