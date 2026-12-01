"""
Backfill the Order of Worship (OW) link into past Sunday service livestream
descriptions.

Older descriptions (starting 8-31-25) point the program line at the generic
live page:

    Download this service's program: https://www.fccla.org/live

This rewrites that line to the service's own OW page, e.g.

    Download this service's program: https://www.fccla.org/ows/8-31-25

It only touches the "Download this service's program:" line, only for
livestreams that started on a Sunday (America/Los_Angeles) inside the date
range, and only when cju-media/OW has an OW for that date (so a missing
OW never gets linked).

Env:
  YOUTUBE_CREDENTIALS_JSON  OAuth user credentials (same secret the other
                            YouTube scripts use)
  START_DATE                YYYY-MM-DD, default 2025-08-31
  END_DATE                  YYYY-MM-DD, default today
  APPLY                     "true" to write changes; anything else = dry run
"""

import os
import re
import sys
import json
import urllib.request
from datetime import date, datetime

import pytz
import dateutil.parser
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

LA = pytz.timezone("America/Los_Angeles")
PROGRAM_LINE = re.compile(
    r"^(Download this service'?s program:\s*)(\S+)[ \t]*$", re.MULTILINE
)
# Snippet fields videos.update accepts back; everything else is read-only.
WRITABLE_SNIPPET_FIELDS = (
    "title", "description", "categoryId", "tags",
    "defaultLanguage", "defaultAudioLanguage",
)


def ow_slug(d):
    """The cju-media/OW index key, which fccla.org/ows/<slug> resolves:
    "8-31-25", "9-7-25" (see service_keys.ow_index_key)."""
    return f"{d.month}-{d.day}-{d.year % 100:02d}"


def ow_url(d):
    return f"https://www.fccla.org/ows/{ow_slug(d)}"


def rewrite_description(description, url):
    """Point the program line at url. Returns (new_description, old_link)
    where old_link is None if the description has no program line."""
    m = PROGRAM_LINE.search(description)
    if not m:
        return description, None
    new = description[:m.start(2)] + url + description[m.end(2):]
    return new, m.group(2)


OW_INDEX_URL = "https://cju-media.github.io/OW/OWs/index.json"
_ow_index = None


def ow_exists(d):
    """True if cju-media/OW has an OW for this Sunday. fccla.org/ows/<slug>
    answers 404 to every request (a header script then hands the slug to
    the viewer), so the OW repo's index is the only reliable check."""
    global _ow_index
    if _ow_index is None:
        with urllib.request.urlopen(OW_INDEX_URL, timeout=30) as resp:
            _ow_index = json.load(resp)
    return ow_slug(d) in _ow_index


def get_youtube():
    creds_json = os.environ.get("YOUTUBE_CREDENTIALS_JSON")
    if not creds_json:
        sys.exit("YOUTUBE_CREDENTIALS_JSON is not set.")
    creds = Credentials.from_authorized_user_info(json.loads(creds_json))
    return build("youtube", "v3", credentials=creds)


def iter_channel_videos(yt):
    uploads = yt.channels().list(part="contentDetails", mine=True).execute()
    playlist_id = uploads["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    token = None
    while True:
        page = yt.playlistItems().list(
            part="contentDetails", playlistId=playlist_id,
            maxResults=50, pageToken=token,
        ).execute()
        ids = [i["contentDetails"]["videoId"] for i in page.get("items", [])]
        if ids:
            videos = yt.videos().list(
                part="snippet,liveStreamingDetails", id=",".join(ids)
            ).execute()
            yield from videos.get("items", [])
        token = page.get("nextPageToken")
        if not token:
            return


def service_date(video):
    live = video.get("liveStreamingDetails") or {}
    ts = live.get("actualStartTime") or live.get("scheduledStartTime")
    if not ts:
        return None
    return dateutil.parser.isoparse(ts).astimezone(LA).date()


def main():
    start = date.fromisoformat(os.environ.get("START_DATE") or "2025-08-31")
    end_env = os.environ.get("END_DATE")
    end = date.fromisoformat(end_env) if end_env else datetime.now(LA).date()
    apply = os.environ.get("APPLY", "").lower() == "true"

    print(f"{'APPLY' if apply else 'DRY RUN'}: Sunday livestreams {start} .. {end}\n")
    yt = get_youtube()

    rows = []  # (date, status, title, video_id, detail)
    for v in iter_channel_videos(yt):
        d = service_date(v)
        if d is None or not (start <= d <= end) or d.weekday() != 6:
            continue
        if v["snippet"].get("liveBroadcastContent") != "none":
            continue  # upcoming/live: the normal pipeline owns these
        snip = v["snippet"]
        url = ow_url(d)
        new_desc, old = rewrite_description(snip["description"], url)
        if old is None:
            rows.append((d, "NO PROGRAM LINE", snip["title"], v["id"], ""))
            continue
        if old == url:
            rows.append((d, "already correct", snip["title"], v["id"], url))
            continue
        if not ow_exists(d):
            rows.append((d, "OW MISSING", snip["title"], v["id"], f"no OW {ow_slug(d)} in cju-media/OW; left {old}"))
            continue
        if apply:
            body = {k: snip[k] for k in WRITABLE_SNIPPET_FIELDS if k in snip}
            body["description"] = new_desc
            yt.videos().update(part="snippet", body={"id": v["id"], "snippet": body}).execute()
            rows.append((d, "UPDATED", snip["title"], v["id"], f"{old} -> {url}"))
        else:
            rows.append((d, "would update", snip["title"], v["id"], f"{old} -> {url}"))

    rows.sort()
    lines = ["| Date | Status | Video | Change |", "|---|---|---|---|"]
    for d, status, title, vid, detail in rows:
        print(f"{d}  {status:16} {vid}  {title}  {detail}")
        lines.append(f"| {d} | {status} | [{title}](https://youtu.be/{vid}) | {detail} |")

    counts = {}
    for r in rows:
        counts[r[1]] = counts.get(r[1], 0) + 1
    print("\nSummary:", ", ".join(f"{k}: {n}" for k, n in sorted(counts.items())) or "nothing found")

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a") as f:
            f.write(f"## OW link backfill ({'apply' if apply else 'dry run'}) {start} .. {end}\n\n")
            f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
