"""Read something from the web, trying again when the trouble is likely to pass."""
import http.client
import random
import time
import urllib.error
import urllib.request

PASSING = (408, 425, 429, 500, 502, 503, 504)


def fetch(request, timeout=60, tries=4, wait=5, sleep=time.sleep):
    """(body as bytes, headers) of a URL or urllib Request. Only for reading: it may ask
    more than once. A real refusal (404, 403...) is raised at once, anything else after
    the last try."""
    for attempt in range(1, tries + 1):
        pause = wait * 2 ** (attempt - 1) + random.random()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as reply:
                return reply.read(), reply.headers
        except urllib.error.HTTPError as e:
            if e.code not in PASSING or attempt == tries:
                raise
            asked = e.headers.get('Retry-After', '') if e.headers else ''
            if asked.isdigit():
                pause = min(max(pause, int(asked)), 90)
            why = f'HTTP {e.code}'
        except (OSError, http.client.HTTPException) as e:   # URLError and timeouts are OSErrors
            if attempt == tries:
                raise
            why = type(e).__name__
        print(f'  Not reachable just now ({why}); trying again in {pause:.0f}s.')
        sleep(pause)
