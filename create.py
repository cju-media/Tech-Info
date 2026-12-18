import json, os
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
yt=build("youtube","v3",credentials=Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_CREDENTIALS_JSON"])))
PL="PLGtiSp5WvUc_I0M_vvfSdGY9dJ43ZofXs"
items,page=[],None
while True:
    r=yt.playlistItems().list(part="snippet,status,contentDetails",playlistId=PL,maxResults=50,pageToken=page).execute()
    items+=r["items"]; page=r.get("nextPageToken")
    if not page or len(items)>=150: break
print("total listed:",len(items), "of", r["pageInfo"]["totalResults"])
ids=[i["contentDetails"]["videoId"] for i in items[:12]]
vs={v["id"]:v for v in yt.videos().list(part="snippet,status,liveStreamingDetails",id=",".join(ids)).execute()["items"]}
for i in items[:12]:
    v=vs.get(i["contentDetails"]["videoId"],{})
    print(i["snippet"]["position"], i["snippet"]["title"][:60], "| added", i["snippet"]["publishedAt"][:16], "| sched", (v.get("liveStreamingDetails") or {}).get("scheduledStartTime"), "| actual", (v.get("liveStreamingDetails") or {}).get("actualStartTime"), "|", v.get("snippet",{}).get("liveBroadcastContent"))
print("--- last 3")
for i in items[-3:]: print(i["snippet"]["position"], i["snippet"]["title"][:60], "| added", i["snippet"]["publishedAt"][:16])
