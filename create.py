import json, os, time
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
yt=build("youtube","v3",credentials=Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_CREDENTIALS_JSON"])))
m=[b["id"] for b in yt.liveBroadcasts().list(part="id,snippet",broadcastStatus="upcoming",maxResults=50).execute()["items"] if b["snippet"].get("scheduledStartTime")=="2026-12-25T01:00:00Z" and b["snippet"]["title"]=="A Children’s Christmas Eve"]
assert len(m)==1,m
for n in range(4):
    try: r=yt.thumbnails().set(videoId=m[0],media_body=MediaFileUpload("thumb.jpg",mimetype="image/jpeg")).execute(); break
    except Exception as e:
        print("try",n+1,e)
        if n==3: raise
        time.sleep(5*2**n)
print("SET",m[0],json.dumps(r)[:400])
v=yt.videos().list(part="snippet,status",id=m[0]).execute()["items"][0]
print(v["status"]["privacyStatus"],v["snippet"]["title"])
