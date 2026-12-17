import json, os
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
yt=build("youtube","v3",credentials=Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_CREDENTIALS_JSON"])))
for s in yt.liveStreams().list(part="snippet,cdn",mine=True,maxResults=50).execute()["items"]:
    if s["snippet"]["title"]=="5pm Christmas Eve":
        i=s["cdn"]["ingestionInfo"]; print("KEY",i["streamName"]); print("URL",i["ingestionAddress"]); print("RTMPS",i.get("rtmpsIngestionAddress"))
