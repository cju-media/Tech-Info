"""Make a stream that was kept unlisted public and add it to the worship playlist.

Some services' streams are made by hand, unlisted and off the worship playlist
(create_youtube_stream.py only makes public, playlisted ones). This releases
one or more at a set time: .github/workflows/release_unlisted_stream.yml runs
it with each stream's title and start time, from Utilities/Christmas Eve/plan.json.

Each stream is found by its exact title and a start within RELEASE_WINDOW
minutes (default 60) of the given time, so no unlisted link has to be written
into this public repo, and a start moved by hand (the 8pm to 7:30) is still
found. Nothing is printed that identifies a stream until it's public. Safe to
run again: a stream that's already public and in the playlist is left as it is.

    RELEASE_STREAMS="Candlelight Christmas Eve @ 2026-12-24T20:00
    Christmas Eve Candlelight & Communion @ 2026-12-24T23:00" \\
    RELEASE_NOT_AFTER=2026-12-31 python "Youtube Processing/release_unlisted_stream.py"

Times are Pacific. After RELEASE_NOT_AFTER (a Pacific date) it does nothing, so
a yearly cron can't act on next year's streams by accident. (RELEASE_TITLE and
RELEASE_START, for one stream, still work.)
"""
import datetime
import json
import os
import sys
from zoneinfo import ZoneInfo

PLAYLIST_ID = "PLGtiSp5WvUc_I0M_vvfSdGY9dJ43ZofXs"
TZ = ZoneInfo("America/Los_Angeles")


def youtube():
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    creds = Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_CREDENTIALS_JSON"]))
    return build("youtube", "v3", credentials=creds)


def scheduled_utc(broadcast):
    t = (broadcast.get("snippet") or {}).get("scheduledStartTime")
    return datetime.datetime.fromisoformat(t.replace("Z", "+00:00")) if t else None


def find_broadcast(yt, title, start, window=datetime.timedelta(minutes=60)):
    """The upcoming (or live) broadcast with exactly this title, starting within
    window of start, or None."""
    found = []
    for status in ("upcoming", "active"):
        page = None
        while True:
            resp = yt.liveBroadcasts().list(part="id,snippet", broadcastStatus=status,
                                            maxResults=50, pageToken=page).execute()
            found += [b for b in resp.get("items", [])
                      if b["snippet"].get("title", "").strip() == title and scheduled_utc(b)
                      and abs(scheduled_utc(b) - start) <= window]
            page = resp.get("nextPageToken")
            if not page:
                break
    if len(found) > 1:
        sys.exit(f"{len(found)} broadcasts are titled {title!r} at that time; not guessing which to release.")
    return found[0]["id"] if found else None


def release(yt, video_id):
    """Make video_id public and put it in the playlist. Returns what changed."""
    changed = []
    video = yt.videos().list(part="status", id=video_id).execute()["items"][0]
    status = video["status"]
    if status.get("privacyStatus") != "public":
        # videos.update replaces the whole status part, so send back what's there.
        keep = {k: status[k] for k in ("embeddable", "license", "publicStatsViewable",
                                       "selfDeclaredMadeForKids") if k in status}
        yt.videos().update(part="status", body={"id": video_id,
                                                "status": {**keep, "privacyStatus": "public"}}).execute()
        changed.append(f"privacy {status.get('privacyStatus')} -> public")
    in_playlist = yt.playlistItems().list(part="id", playlistId=PLAYLIST_ID,
                                          videoId=video_id).execute().get("items")
    if not in_playlist:
        yt.playlistItems().insert(part="snippet", body={"snippet": {
            "playlistId": PLAYLIST_ID,
            "resourceId": {"kind": "youtube#video", "videoId": video_id}}}).execute()
        changed.append("added to the worship playlist")
    return changed


def streams_to_release():
    """[(title, start)] from RELEASE_STREAMS ("Title @ 2026-12-24T20:00" per line), else
    RELEASE_TITLE / RELEASE_START."""
    lines = [l.strip() for l in os.environ.get("RELEASE_STREAMS", "").splitlines() if l.strip()]
    if not lines:
        lines = ["%s @ %s" % (os.environ["RELEASE_TITLE"], os.environ["RELEASE_START"])]
    out = []
    for line in lines:
        title, _, when = line.rpartition("@")
        out.append((title.strip(), datetime.datetime.fromisoformat(when.strip()).replace(tzinfo=TZ)))
    return out


def main(now=None, yt=None):
    streams = streams_to_release()
    window = datetime.timedelta(minutes=int(os.environ.get("RELEASE_WINDOW", "60")))
    not_after = datetime.date.fromisoformat(os.environ["RELEASE_NOT_AFTER"])
    now = now or datetime.datetime.now(TZ)
    if now.date() > not_after:
        print(f"It's past {not_after}; nothing to do.")
        return 0
    yt = yt or youtube()
    missing = 0
    for title, start in streams:
        video_id = find_broadcast(yt, title, start.astimezone(datetime.timezone.utc), window)
        if not video_id:
            # Already public and finished, or renamed/rescheduled by hand: either way
            # a person needs to look, so the run fails (GitHub emails a failed run),
            # after releasing the others.
            print(f"No upcoming broadcast titled {title!r} starting near {start.isoformat()}.")
            missing += 1
            continue
        changed = release(yt, video_id)
        print(f"{title} ({start:%b %-d %-I:%M %p}): https://www.youtube.com/watch?v={video_id}")
        print("  " + ("; ".join(changed) if changed else "Already public and in the playlist; nothing changed."))
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
