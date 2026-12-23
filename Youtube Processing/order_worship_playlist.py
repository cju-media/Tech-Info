"""Keep the service that's on now, or the next one, at the top of the worship playlist.

fccla.org/live embeds the worship playlist (embed/videoseries), which plays the
playlist's top video, and a video added to the playlist goes on top. That's
right on an ordinary week. Christmas Eve 2026 isn't: the 8pm and 11pm streams
are added together on the Sunday before (release_unlisted_stream.py), so the
11pm would sit on top through the 8pm service, and the 12/27 stream goes on top
as soon as it's created. This moves the right one up: the stream that's live,
else the upcoming one that starts soonest. Nothing is changed when it's already
on top or nothing is live or upcoming.

SHOW_BETWEEN pins a stream to the top for a window and keeps it out of the
playlist outside it, one per line: "VIDEO_ID 2026-12-24T15:00 2026-12-24T19:00"
(Pacific). Christmas Eve 2026: the unlisted 5pm children's service (its link
is already public on the OW page) shows 3pm-7pm. It stays unlisted.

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


def windows():
    out = []
    for line in os.environ.get("SHOW_BETWEEN", "").splitlines():
        if line.strip():
            vid, a, b = line.split()
            out.append((vid, datetime.datetime.fromisoformat(a).replace(tzinfo=TZ),
                        datetime.datetime.fromisoformat(b).replace(tzinfo=TZ)))
    return out


def list_items(yt):
    return yt.playlistItems().list(part="id,snippet,contentDetails", playlistId=PLAYLIST_ID,
                                   maxResults=LOOK_AT).execute().get("items", [])


def apply_windows(yt, now, items):
    """Add a windowed stream on top inside its window; take it out outside. True if changed."""
    changed = False
    for n, (vid, start, end) in enumerate(windows(), 1):
        mine = [it for it in items if it["contentDetails"]["videoId"] == vid]
        if start <= now < end:
            if not mine:
                yt.playlistItems().insert(part="snippet", body={"snippet": {
                    "playlistId": PLAYLIST_ID, "position": 0,
                    "resourceId": {"kind": "youtube#video", "videoId": vid}}}).execute()
                print(f"Window {n} ({start:%-I:%M %p}-{end:%-I:%M %p}): added on top.")
                changed = True
            elif mine[0]["snippet"]["position"] != 0:
                yt.playlistItems().update(part="snippet", body={"id": mine[0]["id"], "snippet": {
                    "playlistId": PLAYLIST_ID, "resourceId": mine[0]["snippet"]["resourceId"],
                    "position": 0}}).execute()
                print(f"Window {n}: moved back on top.")
                changed = True
            else:
                print(f"Window {n}: on top.")
        else:
            for it in mine:
                yt.playlistItems().delete(id=it["id"]).execute()
                print(f"Window {n} ({start:%-I:%M %p}-{end:%-I:%M %p}): outside it, taken out of the playlist.")
                changed = True
    return changed


def main(now=None, yt=None):
    not_after = datetime.date.fromisoformat(os.environ["ORDER_NOT_AFTER"])
    now = now or datetime.datetime.now(TZ)
    if now.date() > not_after:
        print(f"It's past {not_after}; nothing to do.")
        return 0
    yt = yt or youtube()
    items = list_items(yt)
    if apply_windows(yt, now, items):
        items = list_items(yt)
    pinned = {vid for vid, a, b in windows() if a <= now < b}
    if any(it["contentDetails"]["videoId"] in pinned and it["snippet"]["position"] == 0 for it in items):
        return 0
    items = [it for it in items if it["contentDetails"]["videoId"] not in {v for v, a, b in windows()}]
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
