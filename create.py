import json, os, datetime, time
from zoneinfo import ZoneInfo
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
TITLE="Candlelight Christmas Eve"; KEYNAME="service stream key"
DESC="""Download this service's program: https://www.fccla.org/ows/12-24-26-8pm
Make a donation: https://www.fccla.org/give
Sign Up for our e-newsletter: https://www.fccla.org/email

Follow us on Instagram: https://www.instagram.com/1stChurchLA/
Follow us on Facebook: https://www.facebook.com/1stChurchLA/"""
start=datetime.datetime(2026,12,24,20,0,tzinfo=ZoneInfo("America/Los_Angeles"))
yt=build("youtube","v3",credentials=Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_CREDENTIALS_JSON"])))
ups=yt.liveBroadcasts().list(part="id,snippet,status",broadcastStatus="upcoming",maxResults=50).execute()["items"]
for b in ups: print("upcoming:",b["snippet"]["title"],b["snippet"].get("scheduledStartTime"),b["status"]["privacyStatus"])
at=lambda b: datetime.datetime.fromisoformat(b["snippet"]["scheduledStartTime"].replace("Z","+00:00")) if b["snippet"].get("scheduledStartTime") else None
near=[b for b in ups if at(b) and abs((at(b)-start).total_seconds())<=3600]
if near:
    print("A broadcast already exists within an hour of 8pm; nothing created:",[(b["snippet"]["title"],b["status"]["privacyStatus"]) for b in near]); bid=near[0]["id"]
else:
    bid=yt.liveBroadcasts().insert(part="snippet,status,contentDetails",body={
        "snippet":{"title":TITLE,"description":DESC,"scheduledStartTime":start.isoformat()},
        "status":{"privacyStatus":"unlisted","selfDeclaredMadeForKids":False},
        "contentDetails":{"monitorStream":{"enableMonitorStream":True},"enableAutoStart":False,"enableAutoStop":False,"latencyPreference":"low","enableDvr":True}}).execute()["id"]
    print("CREATED",bid)
    keys=yt.liveStreams().list(part="snippet",mine=True,maxResults=50).execute()["items"]
    k=next(s for s in keys if s["snippet"]["title"].strip().lower()==KEYNAME)
    yt.liveBroadcasts().bind(id=bid,part="id,contentDetails",streamId=k["id"]).execute()
    yt.videos().update(part="snippet",body={"id":bid,"snippet":{"title":TITLE,"description":DESC,"categoryId":"29"}}).execute()
    for n in range(4):
        try: yt.thumbnails().set(videoId=bid,media_body=MediaFileUpload("thumb.jpg",mimetype="image/jpeg")).execute(); print("thumbnail set"); break
        except Exception as e:
            print("thumb try",n+1,e); time.sleep(5*2**n)
time.sleep(10)
b=yt.liveBroadcasts().list(part="snippet,status,contentDetails",id=bid).execute()["items"][0]
v=yt.videos().list(part="snippet,status",id=bid).execute()["items"][0]
k=yt.liveStreams().list(part="snippet",id=b["contentDetails"]["boundStreamId"]).execute()["items"][0]
p=yt.playlistItems().list(part="id",playlistId="PLGtiSp5WvUc_I0M_vvfSdGY9dJ43ZofXs",videoId=bid).execute().get("items",[])
cd=b["contentDetails"]
print(json.dumps({"id":bid,"title":v["snippet"]["title"],"start":b["snippet"]["scheduledStartTime"],"privacy":v["status"]["privacyStatus"],"category":v["snippet"]["categoryId"],"latency":cd.get("latencyPreference"),"dvr":cd.get("enableDvr"),"key":k["snippet"]["title"],"inPlaylist":bool(p),"descOK":v["snippet"]["description"]==DESC},indent=1))
