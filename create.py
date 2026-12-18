import json, os
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
yt=build("youtube","v3",credentials=Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_CREDENTIALS_JSON"])))
PL="PLGtiSp5WvUc_I0M_vvfSdGY9dJ43ZofXs"
ks={}
page=None
while True:
    r=yt.liveStreams().list(part="id,snippet,cdn,status",mine=True,maxResults=50,pageToken=page).execute()
    for s in r["items"]: ks[s["id"]]=s
    page=r.get("nextPageToken")
    if not page: break
for vid in ("dIRzmu8dR8M","ykDHiyGqRv0","HUKKir8EBRM"):
    b=yt.liveBroadcasts().list(part="id,snippet,status,contentDetails",id=vid).execute()["items"]
    if not b: print(vid,"NOT FOUND"); continue
    b=b[0]; v=yt.videos().list(part="snippet,status",id=vid).execute()["items"][0]
    k=ks.get(b["contentDetails"].get("boundStreamId"),{})
    inpl=bool(yt.playlistItems().list(part="id",playlistId=PL,videoId=vid).execute().get("items"))
    print(json.dumps({"id":vid,"title":v["snippet"]["title"],"start":b["snippet"].get("scheduledStartTime"),"lifeCycle":b["status"].get("lifeCycleStatus"),
      "privacy":v["status"]["privacyStatus"],"inPlaylist":inpl,"keyName":k.get("snippet",{}).get("title"),
      "key":k.get("cdn",{}).get("ingestionInfo",{}).get("streamName")}))
for s in ks.values():
    if s["snippet"]["title"].strip().lower() in ("service stream key","5pm christmas eve","8pm service","11pm service"):
        print(json.dumps({"keyName":s["snippet"]["title"],"key":s["cdn"]["ingestionInfo"]["streamName"],"server":s["cdn"]["ingestionInfo"]["ingestionAddress"]}))
