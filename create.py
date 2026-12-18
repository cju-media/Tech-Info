import datetime, json
from zoneinfo import ZoneInfo
import rel
yt=rel.youtube()
start=datetime.datetime(2026,12,24,20,0,tzinfo=ZoneInfo("America/Los_Angeles")).astimezone(datetime.timezone.utc)
vid=rel.find_broadcast(yt,"Candlelight Christmas Eve",start)
print("found:",vid)
if vid:
    v=yt.videos().list(part="status,snippet",id=vid).execute()["items"][0]
    p=yt.playlistItems().list(part="id",playlistId=rel.PLAYLIST_ID,videoId=vid).execute().get("items",[])
    print("privacy now:",v["status"]["privacyStatus"],"| in playlist:",bool(p),"| status keys:",sorted(v["status"]),"| thumbnail:",v["snippet"]["thumbnails"].get("maxres",{}).get("url","none")[-20:])
print("5pm untouched check:",rel.find_broadcast(yt,"A Children\u2019s Christmas Eve",datetime.datetime(2026,12,24,16,45,tzinfo=ZoneInfo("America/Los_Angeles")).astimezone(datetime.timezone.utc)))
