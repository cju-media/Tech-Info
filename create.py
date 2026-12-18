import datetime, os
os.environ.setdefault("RELEASE_STREAMS", "Candlelight Christmas Eve @ 2026-12-24T20:00\nChristmas Eve Candlelight & Communion @ 2026-12-24T23:00")
import rel
yt=rel.youtube()
for title,start in rel.streams_to_release():
    print(title, "->", rel.find_broadcast(yt,title,start.astimezone(datetime.timezone.utc),datetime.timedelta(minutes=60)))
