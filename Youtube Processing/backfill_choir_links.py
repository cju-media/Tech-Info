"""
Link standalone music videos (choir pieces cut from a service) back to the
service they came from and to that service's Order of Worship (OW).

Appends to the description, leaving the existing text alone:

    Watch the full service: https://www.youtube.com/watch?v=...
    Download this service's program: https://www.fccla.org/ows/10-11-26

How the service is found:
  1. a service date written in the title or description, or
  2. the piece's title in the OW PDF or service description of exactly one
     service in the weeks before the upload.
Anything less certain is listed as REVIEW and never written. Settle those in
choir_link_overrides.json: {"<video id>": "2026-11-01"} or "skip", or the
OW's own key ("12-24-26-8pm") on a day with several services. The sermons
from before 8-2-26, whose descriptions don't link their OW, are listed there too.

Env:
  YOUTUBE_CREDENTIALS_JSON  OAuth user credentials
  START_DATE / END_DATE     upload dates, YYYY-MM-DD (default the oldest OW, today)
  APPLY                     "true" to write changes; anything else = dry run
  REPORT_PATH               JSON report holding the original descriptions
  SONG_LIST_PATH            song_videos.json. When set, it is rebuilt from the
                            links in the descriptions; cju-media/OW copies it
                            for the "Music from the Service" button.
  SERMON_LIST_PATH          sermon_videos.json, the same for the "Watch Sermon"
                            button. Sermon descriptions are read, never edited.
  SERVICE_LIST_PATH         service_streams.json: each OW's livestream and its
                            chapter timestamps, for cju-media/OW's archive page.
"""

import io
import json
import os
import re
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import dateutil.parser

import backfill_ow_links as owl

HERE = os.path.dirname(os.path.abspath(__file__))
OVERRIDES_PATH = os.path.join(HERE, "choir_link_overrides.json")

SEARCH_DAYS = 150     # how far back a title is looked for
CONFIDENT_DAYS = 21   # a title-only match older than this needs a person
MAX_DESCRIPTION_BYTES = 5000
SERMON_PLAYLIST_ID = "PLGtiSp5WvUc9v95hvMCERRUvWBXJJsGrP"  # migrate_videos.py uploads into it
UPLOADS_PASSES = 3
MIN_SERVICE_MINUTES = 35  # a shorter "livestream" is a Premiere of a cut piece

NOT_MUSIC = re.compile(r"\bsermon\b|\bpodcast\b|\bRev\.", re.I)
SERMON_TITLE = re.compile(r"\|\s*FCCLA\b.*\bSermon", re.I)  # for one left out of the playlist
# A promo names the choir and the pieces too, but it invites people to something.
PROMO = re.compile(r"\bjoin (?:us|@)|\blet us know\b|\bthis (?:coming )?sunday\b"
                   r"|\btickets?\b|\btrailer\b|\brehearsal\b", re.I)
MAX_LIST_REMOVALS = 3  # more than this in one run looks like a fault, not edits
SERVICE_LABEL = "Watch the full service:"
PROGRAM_LABEL = "Download this service's program:"
MONTHS = ("January February March April May June July August September "
          "October November December").split()


def norm(text):
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def piece_title(title):
    """The searchable piece name: "O Nata Lux by Morten Lauridsen" -> "o nata lux"."""
    title = re.sub(r"\b\d{1,2}[ ./-]\d{1,2}[ ./-]\d{2,4}\b", "", title or "")
    return norm(re.split(r"\s+(?:by|from|arr\.?)\s|,\s|\s[-–|]|\s?\(", title)[0])


def contains(text, phrase):
    return f" {phrase} " in f" {text} "


def written_dates(text):
    found = []
    for m, d, y in re.findall(r"(?<!\d)(\d{1,2})[ ./-](\d{1,2})[ ./-](\d{4}|\d{2})(?!\d)", text):
        try:
            found.append(date(int(y) + (2000 if len(y) == 2 else 0), int(m), int(d)))
        except ValueError:
            pass
    for m, d, y in re.findall(rf"({'|'.join(MONTHS)}) (\d{{1,2}}),? (\d{{4}})", text):
        try:
            found.append(date(int(y), MONTHS.index(m) + 1, int(d)))
        except ValueError:
            pass
    return found


def find_service_date(title, description, published, services, texts, override=None):
    """(service date or None, reason, candidate dates).

    services: the dates that have a stream; texts: {date: searchable text}."""
    if override:
        d = date.fromisoformat(override)
        return (d, "override", [d]) if d in services else (None, "override has no stream", [d])

    written = sorted({d for d in written_dates(f"{title}\n{description}") if d <= published})
    on_service = [d for d in written if d in services]
    if len(on_service) == 1:
        return on_service[0], "date in description", on_service
    if len(on_service) > 1:
        return None, "several dates in description", on_service
    if written:
        return None, "written date has no stream", written

    piece = piece_title(title)
    if len(piece) < 5:
        return None, "title too short to search", []
    first = published - timedelta(days=SEARCH_DAYS)
    hits = sorted(d for d, text in texts.items()
                  if first <= d <= published and contains(text, piece))
    if not hits:
        return None, "no match", []
    if len(hits) > 1:
        return None, "title in several services", hits
    if hits[0] not in services:
        return None, "matched service has no stream", hits
    if (published - hits[0]).days > CONFIDENT_DAYS:
        return None, "only match is long before the upload", hits
    return hits[0], "title in one service", hits


def add_links(description, stream_id, program_url):
    """Append the two links. Returns None if either line is already there."""
    if SERVICE_LABEL in description or PROGRAM_LABEL in description:
        return None
    links = (f"{SERVICE_LABEL} https://www.youtube.com/watch?v={stream_id}\n"
             f"{PROGRAM_LABEL} {program_url}")
    return f"{description.rstrip()}\n\n{links}" if description.strip() else links


def program_url(stream, d, ow_index):
    """The OW for this stream: its own program link if that names an OW from
    the same day (Christmas Eve has one per service), else the plain date."""
    m = owl.PROGRAM_LINE.search(stream["snippet"]["description"])
    slug = m.group(2).rstrip("/").rsplit("/", 1)[-1] if m and "/ows/" in m.group(2) else ""
    if slug in ow_index and slug_date(slug) == d:
        return f"https://www.fccla.org/ows/{slug}"
    return owl.ow_url(d) if owl.ow_slug(d) in ow_index else None


def pick_streams(streams, d, ow_index, title, slug=None):
    """Narrow a day's streams to one service: the one whose OW is `slug`, or
    else the only one whose description (with its chapters) names the piece."""
    if len(streams) < 2:
        return streams
    if slug:
        found = [s for s in streams
                 if (program_url(s, d, ow_index) or "").endswith("/" + slug)]
    else:
        piece = piece_title(title)
        found = [s for s in streams if len(piece) >= 5 and contains(
            norm(s["snippet"]["title"] + "\n" + s["snippet"]["description"]), piece)]
    return found if len(found) == 1 else streams


def slug_date(slug):
    m = re.match(r"(\d{1,2})-(\d{1,2})-(\d{2})(?:-|$)", slug)
    return date(2000 + int(m[3]), int(m[1]), int(m[2])) if m else None


def load_ow_texts(ow_index, first, last):
    import pypdf

    def read(item):
        slug, entry = item
        url = urllib.parse.quote(entry["url"], safe=":/%")
        with urllib.request.urlopen(url, timeout=30) as resp:
            pages = pypdf.PdfReader(io.BytesIO(resp.read())).pages
            return slug, norm("\n".join(p.extract_text() or "" for p in pages))

    wanted = [(s, e) for s, e in ow_index.items()
              if slug_date(s) and first <= slug_date(s) <= last]
    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(read, wanted))


def is_service_stream(video):
    """Premieres carry liveStreamingDetails too, so go by length as well."""
    if not video.get("liveStreamingDetails"):
        return False
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:\d+S)?",
                     video["contentDetails"].get("duration", ""))
    days, hours, minutes = (int(x or 0) for x in m.groups()) if m else (0, 0, 0)
    return days * 1440 + hours * 60 + minutes >= MIN_SERVICE_MINUTES


def list_videos(yt, known=()):
    """Every upload, newest first. YouTube's paging skips a few videos and repeats others,
    different ones each time, so the uploads are read more than once, and the videos in
    `known` (those on the lists already) are looked up too."""
    playlist = yt.channels().list(part="contentDetails", mine=True).execute()[
        "items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    ids = set(known)
    for _ in range(UPLOADS_PASSES):
        ids |= playlist_video_ids(yt, playlist)
    ids, videos = sorted(ids), []
    for i in range(0, len(ids), 50):
        videos += yt.videos().list(
            part="snippet,liveStreamingDetails,status,contentDetails", id=",".join(ids[i:i + 50])
        ).execute().get("items", [])
    return sorted(videos, key=lambda v: v["snippet"]["publishedAt"], reverse=True)


def listed_ids():
    """The videos on the lists as they are now."""
    ids = set()
    for name in ("SONG_LIST_PATH", "SERMON_LIST_PATH", "SERVICE_LIST_PATH"):
        path = os.environ.get(name)
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                ids.update(v["id"] for videos in json.load(f).values() for v in videos)
    return ids


def playlist_video_ids(yt, playlist):
    ids, token = set(), None
    while True:
        page = yt.playlistItems().list(part="contentDetails", playlistId=playlist,
                                       maxResults=50, pageToken=token).execute()
        ids.update(i["contentDetails"]["videoId"] for i in page.get("items", []))
        token = page.get("nextPageToken")
        if not token:
            return ids


def main():
    today = datetime.now(owl.LA).date()
    end = date.fromisoformat(os.environ.get("END_DATE") or today.isoformat())
    apply = os.environ.get("APPLY", "").lower() == "true"
    overrides = {}
    if os.path.exists(OVERRIDES_PATH):
        with open(OVERRIDES_PATH) as f:
            overrides = json.load(f)
    with urllib.request.urlopen(owl.OW_INDEX_URL, timeout=30) as resp:
        ow_index = json.load(resp)
    # From the oldest OW on, so older ones added to cju-media/OW get their videos too.
    start = date.fromisoformat(os.environ.get("START_DATE") or first_ow(ow_index).isoformat())
    print(f"{'APPLY' if apply else 'DRY RUN'}: uploads {start} .. {end}\n")

    yt = owl.get_youtube()

    sermon_ids = playlist_video_ids(yt, SERMON_PLAYLIST_ID)
    services, uploads, sermons = defaultdict(list), [], []
    for v in list_videos(yt, sermon_ids | listed_ids()):
        is_sermon = v["id"] in sermon_ids or SERMON_TITLE.search(v["snippet"]["title"])
        if v["status"]["privacyStatus"] != "public":
            if is_sermon:
                print(f"Sermon not public, left out: {v['id']}  {v['snippet']['title']}")
            continue  # never edit, or link to, something the public can't see
        if v["snippet"].get("liveBroadcastContent") != "none":
            continue  # upcoming or live now
        if is_service_stream(v):
            d = owl.service_date(v)
            if d and d <= today:
                services[d].append(v)
            continue
        if is_sermon:
            sermons.append(v)
            continue
        published = dateutil.parser.isoparse(v["snippet"]["publishedAt"]).astimezone(owl.LA).date()
        if start <= published <= end and not NOT_MUSIC.search(v["snippet"]["title"]):
            uploads.append((published, v))
    uploads.sort(key=lambda u: u[0], reverse=True)

    texts = defaultdict(str)
    ow_texts = dict(load_ow_texts(ow_index, start - timedelta(days=SEARCH_DAYS), end))
    for slug, text in ow_texts.items():
        texts[slug_date(slug)] += " " + text
    for d, streams in services.items():
        for s in streams:
            texts[d] += " " + norm(s["snippet"]["title"] + "\n" + s["snippet"]["description"])

    report = []
    for published, v in uploads:
        snip = v["snippet"]
        row = {"id": v["id"], "title": snip["title"], "published": str(published),
               "original_description": snip["description"]}
        report.append(row)
        override = overrides.get(v["id"])
        if override == "skip":
            row.update(status="skipped", reason="override", candidates=[])
            continue
        slug = override if override and slug_date(override) else None
        if slug:
            override = str(slug_date(slug))
        d, reason, candidates = find_service_date(
            snip["title"], snip["description"], published, services, texts, override)
        row.update(reason=reason, candidates=[str(c) for c in candidates])
        if d is None:
            row["status"] = "REVIEW" if candidates else "no match"
            continue
        streams = pick_streams(services[d], d, ow_index, snip["title"], slug)
        if len(streams) > 1:
            row.update(status="REVIEW", reason="several streams that day")
            continue
        stream = streams[0]
        url = program_url(stream, d, ow_index)
        row.update(service=stream["id"], service_title=stream["snippet"]["title"], program=url)
        if not url:
            row.update(status="REVIEW", reason="no OW for that day")
            continue
        new = add_links(snip["description"], stream["id"], url)
        if new is None:
            row["status"] = "already linked"
        elif len(new.encode()) > MAX_DESCRIPTION_BYTES:
            row.update(status="REVIEW", reason="description would be too long")
        elif not override and PROMO.search(f"{snip['title']}\n{snip['description']}"):
            row.update(status="REVIEW", reason="reads like a promo, not a performance")
        else:
            row.update(status="would update", new_description=new)

    path = os.environ.get("REPORT_PATH") or "choir_links_report.json"

    def save():
        with open(path, "w") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)

    save()  # the originals are on disk before anything is written
    if apply:
        snippets = {v["id"]: v["snippet"] for _, v in uploads}
        try:
            for row in report:
                if row["status"] != "would update":
                    continue
                snip = snippets[row["id"]]
                body = {k: snip[k] for k in owl.WRITABLE_SNIPPET_FIELDS if k in snip}
                body["description"] = row["new_description"]
                yt.videos().update(part="snippet",
                                   body={"id": row["id"], "snippet": body}).execute()
                row["status"] = "UPDATED"
        finally:
            save()

    print_report(report, apply, start, end)

    if os.environ.get("SONG_LIST_PATH"):
        save_list(os.environ["SONG_LIST_PATH"], build_song_list(report, ow_texts), "Song")
    if os.environ.get("SERMON_LIST_PATH"):
        save_list(os.environ["SERMON_LIST_PATH"],
                  build_sermon_list(sermons, services, ow_index, overrides), "Sermon")
    if os.environ.get("SERVICE_LIST_PATH"):
        save_list(os.environ["SERVICE_LIST_PATH"], build_service_list(services, ow_index), "Service")


def first_ow(ow_index):
    """The oldest OW's date."""
    return min(slug_date(key) for key in ow_index)


def linked_ow(description):
    """The OW key in a description that has both links, else None."""
    m = owl.PROGRAM_LINE.search(description)
    if SERVICE_LABEL not in description or not m or "/ows/" not in m.group(2):
        return None
    return m.group(2).rstrip("/").rsplit("/", 1)[-1]


def build_song_list(report, ow_texts):
    """{OW key: [{"id", "title"}]}, each service's pieces in program order."""
    songs = defaultdict(list)
    for r in report:
        # What a dry run would add counts too, so its list is the real preview.
        text = (r["new_description"] if r["status"] in ("would update", "UPDATED")
                else r["original_description"])
        key = linked_ow(text)
        if key and r["status"] != "skipped":
            songs[key].append({"id": r["id"], "title": " ".join(r["title"].split())})
    for key, videos in songs.items():
        program = ow_texts.get(key, "")

        def place(video):
            at = program.find(piece_title(video["title"]))
            return at if at >= 0 else len(program)
        videos.sort(key=place)
    return sort_by_service(songs)


def sermon_ow(video, services, ow_index, override=None):
    """(OW key or None, reason) for a sermon video. Its description links the OW
    and the stream; older ones may have only the stream, or only a date."""
    if override:
        key = owl.ow_slug(date.fromisoformat(override))
        return (key, "override") if key in ow_index else (None, "override has no OW")

    text = video["snippet"]["title"] + "\n" + video["snippet"]["description"]
    m = owl.PROGRAM_LINE.search(text)
    key = m.group(2).rstrip("/").rsplit("/", 1)[-1] if m and "/ows/" in m.group(2) else None
    linked = set(re.findall(r"(?:v=|youtu\.be/|/live/)([\w-]{11})", text))
    streams = [(d, s) for d, found in services.items() for s in found if s["id"] in linked]
    if key in ow_index:
        if streams and slug_date(key) not in [d for d, _ in streams]:
            return None, f"links the {key} OW but another day's stream"
        return key, "OW link"
    if len(streams) == 1:
        d, stream = streams[0]
        url = program_url(stream, d, ow_index)
        return (url.rsplit("/", 1)[-1], "stream link") if url else (None, "no OW for that day")
    keys = {owl.ow_slug(d) for d in written_dates(text)} & set(ow_index)
    if len(keys) == 1:
        return keys.pop(), "written date"
    return None, "several dates" if keys else "no OW, stream or date to go by"


def build_sermon_list(sermons, services, ow_index, overrides):
    """{OW key: [{"id", "title"}]}, newest service first."""
    found = defaultdict(list)
    for v in sorted(sermons, key=lambda v: v["snippet"]["publishedAt"], reverse=True):
        override = overrides.get(v["id"])
        if override == "skip":
            continue
        title = " ".join(v["snippet"]["title"].split())
        key, reason = sermon_ow(v, services, ow_index, override)
        if not key and v["snippet"]["publishedAt"] < first_ow(ow_index).isoformat():
            continue  # from before the first OW
        if not key and os.environ.get("GITHUB_ACTIONS"):
            print(f"::warning title=Sermon needs a service date::{title} https://youtu.be/{v['id']} ({reason})")
        print(f"Sermon {v['snippet']['publishedAt'][:10]}  {v['id']}  {title}  -> {key or '-'}  ({reason})")
        if key:
            found[key].append({"id": v["id"], "title": title})
    return sort_by_service(found)


CHAPTER = re.compile(r"^\W*((?:\d{1,2}:)?\d{1,2}:\d{2})\W*\s+(\S.*?)\s*$", re.M)


def chapters(description):
    """[[seconds, label], ...] from the timestamp lines of a description."""
    found = []
    for stamp, label in CHAPTER.findall(description):
        seconds = 0
        for part in stamp.split(":"):
            seconds = seconds * 60 + int(part)
        if not found or seconds >= found[-1][0]:
            found.append([seconds, label])
    return found if len(found) > 1 else []


def stream_ow(stream, d, ow_index):
    """The OW key for a livestream: program_url's, else the OW of that day whose
    time (Christmas Eve's 8pm) is within 90 minutes of when it went live."""
    url = program_url(stream, d, ow_index)
    if url:
        return url.rsplit("/", 1)[-1]
    live = stream["liveStreamingDetails"]
    start = dateutil.parser.isoparse(
        live.get("actualStartTime") or live["scheduledStartTime"]).astimezone(owl.LA)
    best = None
    for key in ow_index:
        m = re.search(r"-(\d{1,2}?)(\d{2})?(am|pm)$", key)
        if not m or slug_date(key) != d:
            continue
        at = (int(m[1]) % 12 + (12 if m[3] == "pm" else 0)) * 60 + int(m[2] or 0)
        off = abs(start.hour * 60 + start.minute - at)
        if off <= 90 and (best is None or off < best[0]):
            best = (off, key)
    return best and best[1]


def build_service_list(services, ow_index):
    """{OW key: [{"id", "title", "chapters"}]}, the best stream of each first."""
    found = defaultdict(list)
    for d, streams in services.items():
        for s in streams:
            key = stream_ow(s, d, ow_index)
            if key:
                found[key].append({"id": s["id"], "title": " ".join(s["snippet"]["title"].split()),
                                   "chapters": chapters(s["snippet"]["description"])})
    for videos in found.values():
        videos.sort(key=lambda v: -len(v["chapters"]))
    return sort_by_service(found)


def sort_by_service(videos):
    return dict(sorted(videos.items(), key=lambda kv: (slug_date(kv[0]) or date.min, kv[0]),
                       reverse=True))


def check_song_list(old, new):
    """Refuse a list that looks like a bad read. Returns (added, removed) ids."""
    ids = lambda songs: {v["id"] for videos in songs.values() for v in videos}
    added, removed = ids(new) - ids(old), ids(old) - ids(new)
    if not new:
        raise RuntimeError("video list came out empty; leaving the live one alone")
    if len(removed) > MAX_LIST_REMOVALS:
        raise RuntimeError(f"{len(removed)} videos would leave the list; "
                           f"leaving the live one alone: {sorted(removed)}")
    return added, removed


def save_list(path, new, name):
    with open(path) as f:
        old = json.load(f)
    added, removed = check_song_list(old, new)
    print(f"{name} list: {sum(map(len, new.values()))} videos on {len(new)} OWs; "
          f"added {sorted(added) or 'none'}, removed {sorted(removed) or 'none'}")
    if new != old:
        with open(path, "w") as f:
            json.dump(new, f, indent=2, ensure_ascii=False)
            f.write("\n")


def print_report(report, apply, start, end):
    lines = [f"## Choir video links ({'apply' if apply else 'dry run'}) {start} .. {end}", "",
             "| Uploaded | Status | Video | Service | OW | Why |", "|---|---|---|---|---|---|"]
    cell = lambda s: str(s).replace("|", "\\|").replace("\n", " ")
    order = ["REVIEW", "UPDATED", "would update", "already linked"]
    rank = {s: i for i, s in enumerate(order)}
    for r in sorted(report, key=lambda r: rank.get(r["status"], len(order))):
        if r["status"] == "REVIEW" and os.environ.get("GITHUB_ACTIONS"):
            print(f"::warning title=Needs a service date::{r['title']} "
                  f"https://youtu.be/{r['id']} ({r['reason']}: {', '.join(r['candidates'])})")
        dates = ", ".join(r["candidates"])
        print(f"{r['published']}  {r['status']:14} {r['id']}  {r['title']}  <- {dates or '-'}"
              f"  {r.get('service', '')}  {r.get('program') or ''}  ({r['reason']})")
        service = (f"[{cell(r['service_title'])}](https://youtu.be/{r['service']}) {dates}"
                   if r.get("service") else dates)
        lines.append(f"| {r['published']} | {r['status']} | [{cell(r['title'])}]"
                     f"(https://youtu.be/{r['id']}) | {service} | {r.get('program') or ''} | {r['reason']} |")
    counts = Counter(r["status"] for r in report)
    summary = ", ".join(f"{k}: {n}" for k, n in sorted(counts.items())) or "nothing found"
    print("\nSummary:", summary)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write("\n".join(lines) + f"\n\n{summary}\n")


if __name__ == "__main__":
    main()
