import json, os
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
yt=build("youtube","v3",credentials=Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_CREDENTIALS_JSON"])))
V=next(b["id"] for b in yt.liveBroadcasts().list(part="id,snippet",broadcastStatus="upcoming",maxResults=50).execute()["items"] if b["snippet"].get("scheduledStartTime")=="2026-12-25T01:00:00Z" and b["snippet"]["title"]=="A Children\u2019s Christmas Eve")
get=lambda: yt.videos().list(part="snippet,status,liveStreamingDetails",id=V).execute()["items"][0]
v=get(); s=v["snippet"]; print("category before:",s["categoryId"])
if s["categoryId"]!="29":
    s["categoryId"]="29"; r=yt.videos().update(part="snippet",body={"id":V,"snippet":s}).execute(); print("update returned:",r["snippet"]["categoryId"])
    import time; time.sleep(15); v=get()
print("now:",v["snippet"]["categoryId"],v["status"]["privacyStatus"],v["snippet"]["title"],v["liveStreamingDetails"].get("scheduledStartTime"),len(v["snippet"]["description"]))
