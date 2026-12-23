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
choir_link_overrides.json: {"<video id>": "2026-11-01"} or "skip".

Env:
  YOUTUBE_CREDENTIALS_JSON  OAuth user credentials
  START_DATE / END_DATE     upload dates, YYYY-MM-DD (default 2025-01-01, today)
  APPLY                     "true" to write changes; anything else = dry run
  REPORT_PATH               JSON report holding the original descriptions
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
MIN_SERVICE_MINUTES = 35  # a shorter "livestream" is a Premiere of a cut piece

NOT_MUSIC = re.compile(r"\bsermon\b|\bpodcast\b|\bRev\.", re.I)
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
            return slug_date(slug), norm("\n".join(p.extract_text() or "" for p in pages))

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


def list_videos(yt):
    playlist = yt.channels().list(part="contentDetails", mine=True).execute()[
        "items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    token = None
    while True:
        page = yt.playlistItems().list(part="contentDetails", playlistId=playlist,
                                       maxResults=50, pageToken=token).execute()
        ids = [i["contentDetails"]["videoId"] for i in page.get("items", [])]
        if ids:
            yield from yt.videos().list(
                part="snippet,liveStreamingDetails,status,contentDetails", id=",".join(ids)
            ).execute().get("items", [])
        token = page.get("nextPageToken")
        if not token:
            return


def main():
    today = datetime.now(owl.LA).date()
    start = date.fromisoformat(os.environ.get("START_DATE") or "2025-01-01")
    end = date.fromisoformat(os.environ.get("END_DATE") or today.isoformat())
    apply = os.environ.get("APPLY", "").lower() == "true"
    overrides = {}
    if os.path.exists(OVERRIDES_PATH):
        with open(OVERRIDES_PATH) as f:
            overrides = json.load(f)
    print(f"{'APPLY' if apply else 'DRY RUN'}: uploads {start} .. {end}\n")

    yt = owl.get_youtube()
    with urllib.request.urlopen(owl.OW_INDEX_URL, timeout=30) as resp:
        ow_index = json.load(resp)

    services, uploads = defaultdict(list), []
    for v in list_videos(yt):
        if v["status"]["privacyStatus"] != "public":
            continue  # never edit, or link to, something the public can't see
        if v["snippet"].get("liveBroadcastContent") != "none":
            continue  # upcoming or live now
        if is_service_stream(v):
            d = owl.service_date(v)
            if d and d <= today:
                services[d].append(v)
            continue
        published = dateutil.parser.isoparse(v["snippet"]["publishedAt"]).astimezone(owl.LA).date()
        if start <= published <= end and not NOT_MUSIC.search(v["snippet"]["title"]):
            uploads.append((published, v))
    uploads.sort(key=lambda u: u[0], reverse=True)

    texts = defaultdict(str)
    for d, text in load_ow_texts(ow_index, start - timedelta(days=SEARCH_DAYS), end):
        texts[d] += " " + text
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
        d, reason, candidates = find_service_date(
            snip["title"], snip["description"], published, services, texts, override)
        row.update(reason=reason, candidates=[str(c) for c in candidates])
        if d is None:
            row["status"] = "REVIEW" if candidates else "no match"
            continue
        if len(services[d]) > 1:
            row.update(status="REVIEW", reason="several streams that day")
            continue
        stream = services[d][0]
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


def print_report(report, apply, start, end):
    lines = [f"## Choir video links ({'apply' if apply else 'dry run'}) {start} .. {end}", "",
             "| Uploaded | Status | Video | Service | OW | Why |", "|---|---|---|---|---|---|"]
    cell = lambda s: str(s).replace("|", "\\|").replace("\n", " ")
    for r in sorted(report, key=lambda r: r["status"] == "no match"):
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
