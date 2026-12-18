import json, os
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
yt=build("youtube","v3",credentials=Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_CREDENTIALS_JSON"])))
VID="HUKKir8EBRM"
b=yt.liveBroadcasts().list(part="id,snippet",id=VID).execute()["items"][0]
sn=b["snippet"]
print("before:",sn["scheduledStartTime"])
yt.liveBroadcasts().update(part="snippet",body={"id":VID,"snippet":{"title":sn["title"],"description":sn.get("description",""),
    "scheduledStartTime":"2026-12-24T22:30:00-08:00"}}).execute()
b=yt.liveBroadcasts().list(part="snippet,status,contentDetails",id=VID).execute()["items"][0]
v=yt.videos().list(part="snippet,status",id=VID).execute()["items"][0]
print(json.dumps({"start":b["snippet"]["scheduledStartTime"],"title":v["snippet"]["title"],"privacy":v["status"]["privacyStatus"],
  "category":v["snippet"]["categoryId"],"latency":b["contentDetails"].get("latencyPreference"),"dvr":b["contentDetails"].get("enableDvr"),
  "boundStream":bool(b["contentDetails"].get("boundStreamId")),"descHasLink":"12-24-26-11pm" in v["snippet"]["description"]}))
