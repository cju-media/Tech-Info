import json, os, datetime
from zoneinfo import ZoneInfo
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
KEY="5pm Christmas Eve"; TITLE="A Children’s Christmas Eve"
DESC="""Download this service's program: https://www.fccla.org/ows/12-24-26-5pm
Make a donation: https://www.fccla.org/give
Sign Up for our e-newsletter: https://www.fccla.org/email

Follow us on Instagram: https://www.instagram.com/1stChurchLA/
Follow us on Facebook: https://www.facebook.com/1stChurchLA/"""
start=datetime.datetime(2026,12,24,17,0,tzinfo=ZoneInfo("America/Los_Angeles"))
yt=build("youtube","v3",credentials=Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_CREDENTIALS_JSON"])))
def every(res,**kw):
    out=[];tok=None
    while True:
        r=res.list(pageToken=tok,maxResults=50,**kw).execute(); out+=r.get("items",[]); tok=r.get("nextPageToken")
        if not tok: return out
# stream key: reuse if a previous run made it, else copy the usual key's ingest settings
streams=every(yt.liveStreams(),part="snippet,cdn,contentDetails",mine=True)
key=next((s for s in streams if s["snippet"]["title"]==KEY),None)
print("key existed:",bool(key))
if not key:
    usual=next((s for s in streams if s["snippet"]["title"].strip().lower()=="service stream key"),None)
    c=(usual or {}).get("cdn",{})
    cdn={k:c.get(k,d) for k,d in (("ingestionType","rtmp"),("resolution","variable"),("frameRate","variable"))}
    print("usual key found:",bool(usual),cdn)
    key=yt.liveStreams().insert(part="snippet,cdn,contentDetails",body={"snippet":{"title":KEY},"cdn":cdn,"contentDetails":{"isReusable":True}}).execute()
# broadcast: never a second one at this time
ups=every(yt.liveBroadcasts(),part="id,snippet,status,contentDetails",broadcastStatus="upcoming",broadcastType="all")
def at(b):
    t=b["snippet"].get("scheduledStartTime"); return t and datetime.datetime.fromisoformat(t.replace("Z","+00:00"))
for b in ups: print("upcoming:",b["snippet"]["title"],b["snippet"].get("scheduledStartTime"),b["status"]["privacyStatus"])
same=[b for b in ups if at(b)==start]
if same:
    print("A broadcast already exists at this time; nothing created:",[b["id"] for b in same]); bid=same[0]["id"]
else:
    bid=yt.liveBroadcasts().insert(part="snippet,status,contentDetails",body={
        "snippet":{"title":TITLE,"description":DESC,"scheduledStartTime":start.isoformat()},
        "status":{"privacyStatus":"unlisted","selfDeclaredMadeForKids":False},
        "contentDetails":{"monitorStream":{"enableMonitorStream":True},"enableAutoStart":False,"enableAutoStop":False,"latencyPreference":"low","enableDvr":True}}).execute()["id"]
    print("CREATED",bid)
    yt.liveBroadcasts().bind(id=bid,part="id,contentDetails",streamId=key["id"]).execute()
    yt.videos().update(part="snippet",body={"id":bid,"snippet":{"title":TITLE,"description":DESC,"categoryId":"29"}}).execute()
# read back
b=yt.liveBroadcasts().list(part="snippet,status,contentDetails",id=bid).execute()["items"][0]
v=yt.videos().list(part="snippet,status",id=bid).execute()["items"][0]
k=yt.liveStreams().list(part="snippet,cdn,contentDetails",id=b["contentDetails"]["boundStreamId"]).execute()["items"][0]
pl="PLGtiSp5WvUc_I0M_vvfSdGY9dJ43ZofXs"
inpl=yt.playlistItems().list(part="id",playlistId=pl,videoId=bid).execute().get("items",[])
cd=b["contentDetails"]
print(json.dumps({"id":bid,"title":v["snippet"]["title"],"start":b["snippet"]["scheduledStartTime"],"privacy":v["status"]["privacyStatus"],"lifecycle":b["status"]["lifeCycleStatus"],"category":v["snippet"]["categoryId"],"latency":cd.get("latencyPreference"),"dvr":cd.get("enableDvr"),"boundKey":k["snippet"]["title"],"keyFormat":[k["cdn"].get(x) for x in("ingestionType","resolution","frameRate")],"reusable":k["contentDetails"].get("isReusable"),"inWorshipPlaylist":bool(inpl),"description":v["snippet"]["description"]},indent=1))
