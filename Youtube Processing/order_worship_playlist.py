"""Keep the service that's on now, or the next one, at the top of the worship playlist.

fccla.org/live embeds the worship playlist (embed/videoseries), which plays the
playlist's top video, and a video added to the playlist goes on top. That's
right on an ordinary week. Christmas Eve 2026 isn't: the 8pm and 11pm streams
are added together on the Sunday before (release_unlisted_stream.py), so the
11pm would sit on top through the 8pm service, and the 12/27 stream goes on top
as soon as it's created. This moves the right one up: the stream that's live,
else the upcoming one that starts soonest. Nothing is changed when it's already
on top or nothing is live or upcoming.

Run by order_worship_playlist.yml, dispatched at set times by launchd on
Studio Mini (Utilities/Scheduling/launchd/org.fccla.live-order.plist). After
ORDER_NOT_AFTER (a Pacific date) it does nothing, so the yearly launchd dates
are harmless.
"""
import datetime
import os
import sys
from zoneinfo import ZoneInfo

PLAYLIST_ID = "PLGtiSp5WvUc_I0M_vvfSdGY9dJ43ZofXs"
TZ = ZoneInfo("America/Los_Angeles")
LOOK_AT = 15             # the newest items; a live or upcoming service is always among them


def youtube():
    import json
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    creds = Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_CREDENTIALS_JSON"]))
    return build("youtube", "v3", credentials=creds)


def when(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def pick(items, videos):
    """The playlist item that belongs on top: live (the latest to start), else the soonest upcoming."""
    live, upcoming = [], []
    for it in items:
        v = videos.get(it["contentDetails"]["videoId"])
        if not v:
            continue
        state = v["snippet"].get("liveBroadcastContent")
        d = v.get("liveStreamingDetails") or {}
        if state == "live":
            live.append((when(d.get("actualStartTime")) or when(d.get("scheduledStartTime")), it))
        elif state == "upcoming" and d.get("scheduledStartTime"):
            upcoming.append((when(d["scheduledStartTime"]), it))
    if live:
        return max(live, key=lambda x: x[0] or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc))[1]
    if upcoming:
        return min(upcoming, key=lambda x: x[0])[1]
    return None


def main(now=None, yt=None):
    not_after = datetime.date.fromisoformat(os.environ["ORDER_NOT_AFTER"])
    now = now or datetime.datetime.now(TZ)
    if now.date() > not_after:
        print(f"It's past {not_after}; nothing to do.")
        return 0
    yt = yt or youtube()
    items = yt.playlistItems().list(part="id,snippet,contentDetails", playlistId=PLAYLIST_ID,
                                    maxResults=LOOK_AT).execute().get("items", [])
    ids = [it["contentDetails"]["videoId"] for it in items]
    videos = {v["id"]: v for v in yt.videos().list(part="snippet,liveStreamingDetails",
                                                   id=",".join(ids)).execute().get("items", [])} if ids else {}
    top = pick(items, videos)
    if not top:
        print("Nothing in the playlist is live or upcoming; order left as it is.")
        return 0
    title = top["snippet"]["title"]
    if top["snippet"]["position"] == 0:
        print(f"Already on top: {title}")
        return 0
    yt.playlistItems().update(part="snippet", body={"id": top["id"], "snippet": {
        "playlistId": PLAYLIST_ID, "resourceId": top["snippet"]["resourceId"], "position": 0}}).execute()
    print(f"Moved to the top (was position {top['snippet']['position']}): {title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
