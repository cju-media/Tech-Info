"""Text the tech team: fires the repository_dispatch that imessage_notifications.yml sends on.

The message shows in this public repo's workflow logs, so never put a key in it."""
import json
import os
import time
import urllib.error
import urllib.request

URL = 'https://api.github.com/repos/cju-media/Tech-Info/dispatches'


def send(message, attempts=4, wait=3):
    """True if GitHub accepted it. Always printed."""
    print(message)
    token = os.environ.get('PAT')
    if not token:
        print('PAT is not set, so no text was sent.')
        return False
    request = urllib.request.Request(
        URL, data=json.dumps({'event_type': 'tech_alert', 'client_payload': {'message': message}}).encode(),
        method='POST', headers={'Authorization': f'token {token}', 'Accept': 'application/vnd.github.v3+json'})
    for attempt in range(attempts):
        try:
            urllib.request.urlopen(request, timeout=30)
            return True
        except urllib.error.HTTPError as e:
            print(f'GitHub refused the text: {e.code}')
            if e.code != 429 and e.code < 500:
                return False
        except OSError as e:
            print(f'Could not reach GitHub: {e}')
        if attempt + 1 < attempts:
            time.sleep(wait * 2 ** attempt)
    return False
