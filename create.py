import json, os, datetime, time
from zoneinfo import ZoneInfo
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
LA=ZoneInfo("America/Los_Angeles")
yt=build("youtube","v3",credentials=Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_CREDENTIALS_JSON"])))
TITLE11="Christmas Eve Candlelight & Communion"
DESC11="""Download this service's program: https://www.fccla.org/ows/12-24-26-11pm
Make a donation: https://www.fccla.org/give
Sign Up for our e-newsletter: https://www.fccla.org/email

Follow us on Instagram: https://www.instagram.com/1stChurchLA/
Follow us on Facebook: https://www.facebook.com/1stChurchLA/"""
def keys():
    out,page=[],None
    while True:
        r=yt.liveStreams().list(part="id,snippet,cdn,contentDetails",mine=True,maxResults=50,pageToken=page).execute()
        out+=r["items"]; page=r.get("nextPageToken")
        if not page: return out
def key(name):
    hit=[s for s in keys() if s["snippet"]["title"].strip()==name]
    if hit: print("key exists:",name); return hit[0]
    s=yt.liveStreams().insert(part="snippet,cdn,contentDetails",body={"snippet":{"title":name},
        "cdn":{"frameRate":"variable","ingestionType":"rtmp","resolution":"variable"},
        "contentDetails":{"isReusable":True}}).execute()
    print("key created:",name); return s
k8,k11=key("8pm Service"),key("11pm Service")
ups=[]
for st in ("upcoming",):
    ups+=yt.liveBroadcasts().list(part="id,snippet,status,contentDetails",broadcastStatus=st,maxResults=50).execute()["items"]
at=lambda b: datetime.datetime.fromisoformat(b["snippet"]["scheduledStartTime"].replace("Z","+00:00")) if b["snippet"].get("scheduledStartTime") else None
def near(h,m):
    t=datetime.datetime(2026,12,24,h,m,tzinfo=LA)
    return [b for b in ups if at(b) and abs((at(b)-t).total_seconds())<=3600]
b8=[b for b in near(20,0) if b["snippet"]["title"]=="Candlelight Christmas Eve"]
assert len(b8)==1,("8pm",len(b8))
yt.liveBroadcasts().bind(id=b8[0]["id"],part="id,contentDetails",streamId=k8["id"]).execute(); print("8pm bound to 8pm Service")
n11=near(23,0)
if n11:
    print("existing broadcast near 11pm:",[(b["snippet"]["title"],b["status"]["privacyStatus"]) for b in n11]); bid=n11[0]["id"]
else:
    bid=yt.liveBroadcasts().insert(part="snippet,status,contentDetails",body={
        "snippet":{"title":TITLE11,"description":DESC11,"scheduledStartTime":datetime.datetime(2026,12,24,23,0,tzinfo=LA).isoformat()},
        "status":{"privacyStatus":"unlisted","selfDeclaredMadeForKids":False},
        "contentDetails":{"monitorStream":{"enableMonitorStream":True},"enableAutoStart":False,"enableAutoStop":False,"latencyPreference":"low","enableDvr":True}}).execute()["id"]
    print("11pm created")
    yt.videos().update(part="snippet",body={"id":bid,"snippet":{"title":TITLE11,"description":DESC11,"categoryId":"29"}}).execute()
yt.liveBroadcasts().bind(id=bid,part="id,contentDetails",streamId=k11["id"]).execute(); print("11pm bound to 11pm Service")
time.sleep(8)
PL="PLGtiSp5WvUc_I0M_vvfSdGY9dJ43ZofXs"
allkeys={s["id"]:s for s in keys()}
for label,h,m in (("5pm",16,45),("8pm",20,0),("11pm",23,0)):
    t=datetime.datetime(2026,12,24,h,m,tzinfo=LA)
    bs=[b for b in yt.liveBroadcasts().list(part="id,snippet,status,contentDetails",broadcastStatus="upcoming",maxResults=50).execute()["items"] if at(b)==t]
    for b in bs:
        v=yt.videos().list(part="snippet,status",id=b["id"]).execute()["items"][0]
        k=allkeys.get(b["contentDetails"].get("boundStreamId"),{})
        inpl=bool(yt.playlistItems().list(part="id",playlistId=PL,videoId=b["id"]).execute().get("items"))
        cd=b["contentDetails"]
        print(json.dumps({"svc":label,"id":b["id"],"title":v["snippet"]["title"],"start":b["snippet"]["scheduledStartTime"],"privacy":v["status"]["privacyStatus"],
          "category":v["snippet"]["categoryId"],"latency":cd.get("latencyPreference"),"dvr":cd.get("enableDvr"),"inPlaylist":inpl,
          "keyName":k.get("snippet",{}).get("title"),"key":k.get("cdn",{}).get("ingestionInfo",{}).get("streamName"),
          "server":k.get("cdn",{}).get("ingestionInfo",{}).get("ingestionAddress")}))
std=[s for s in allkeys.values() if s["snippet"]["title"].strip().lower()=="service stream key"]
print("standard key name present:",bool(std))
print("distinct keys:",len({allkeys[i]["cdn"]["ingestionInfo"]["streamName"] for i in allkeys}))
