import json, os
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
yt=build("youtube","v3",credentials=Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_CREDENTIALS_JSON"])))
T="A Children’s Christmas Eve"
m=[b for b in yt.liveBroadcasts().list(part="id,snippet",broadcastStatus="upcoming",maxResults=50).execute()["items"] if b["snippet"]["title"]==T and b["snippet"].get("scheduledStartTime")=="2026-12-25T01:00:00Z"]
assert len(m)==1,[b["id"] for b in m]
i=m[0]["id"]; s=m[0]["snippet"]
yt.liveBroadcasts().update(part="snippet",body={"id":i,"snippet":{"title":s["title"],"description":s["description"],"scheduledStartTime":"2026-12-24T16:45:00-08:00"}}).execute()
b=yt.liveBroadcasts().list(part="snippet,status,contentDetails",id=i).execute()["items"][0]
v=yt.videos().list(part="snippet,status",id=i).execute()["items"][0]
k=yt.liveStreams().list(part="snippet",id=b["contentDetails"]["boundStreamId"]).execute()["items"][0]
p=yt.playlistItems().list(part="id",playlistId="PLGtiSp5WvUc_I0M_vvfSdGY9dJ43ZofXs",videoId=i).execute().get("items",[])
print(i,b["snippet"]["scheduledStartTime"],v["status"]["privacyStatus"],"cat",v["snippet"]["categoryId"],"key:",k["snippet"]["title"],b["contentDetails"].get("latencyPreference"),"dvr",b["contentDetails"].get("enableDvr"),"playlist",bool(p),"desc same",v["snippet"]["description"]==s["description"],v["snippet"]["title"])
