"""
Add the music and sermon to livestream descriptions that don't list them.

Since 7-26-26 the booth's timestamps name every piece. Older streams have a few
chapters or none. This appends a plain list, taken from cju-media/OW's
archive/data.json (built from each Order of Worship), to those descriptions:

    Music and sermon in this service
    Organ Prelude: Prière - César Franck
    Hymn: Come, See the Fullness (BUNESSAN)

It carries no times: the archive's times for these services are estimates, and a
time in a description becomes a YouTube chapter. Everything already in the
description stays as it is. Running again only rewrites a list that changed.

Env:
  YOUTUBE_CREDENTIALS_JSON  same secret the other YouTube scripts use
  START_DATE, END_DATE      YYYY-MM-DD, default every service in the archive
  APPLY                     "true" to write; anything else = dry run
  ARCHIVE_REF               cju-media/OW branch to read, default main
  REPORT_PATH               where to keep the original and new descriptions
"""

import json
import os
import re
import sys
import urllib.request
from datetime import date, datetime

from backfill_ow_links import LA, WRITABLE_SNIPPET_FIELDS, get_youtube

HEADING = "Music and sermon in this service"
SECTION = re.compile(rf"\n*^{HEADING}$(?:\n.+)*", re.MULTILINE)
KIND = {"prelude": "Organ Prelude", "hymn": "Hymn", "introit": "Introit", "anthem": "Anthem",
        "offertory": "Offertory", "response": "Choral Response", "gift": "Musical Gift",
        "postlude": "Postlude"}
MAX_LENGTH = 5000  # YouTube's limit, in characters
# Each write costs 50 of the day's 10,000 quota units, which the Christmas Eve
# streams share.
NO_WRITES_BEFORE = date(2026, 12, 26)


def plain(text):
    return re.sub(r"[^a-z0-9]+", " ", text.lower().replace("’", "").replace("'", "")).strip()


def section(service):
    """The list for one archive service, in the order of the service."""
    lines = []
    for it in service["m"]:
        line = f"{KIND[it['k']]}: {it['t']}"
        if it.get("by"):
            line += f" - {it['by']}"
        elif it.get("tune"):
            line += f" ({it['tune']})"
        lines.append(line)
    sermon = service.get("sermon")
    if sermon and sermon.get("t"):
        line = " - ".join(filter(None, [f"Sermon: {sermon['t']}", sermon.get("by")]))
        at = next((i for i, it in enumerate(service["m"]) if it["k"] == "offertory"), len(lines))
        lines.insert(at, line)
    # YouTube refuses angle brackets.
    return re.sub(r"[<>]", "", "\n".join([HEADING, *lines]))


def with_details(description, service):
    """(new description, status). The description comes back unchanged unless
    the status is "update"."""
    if service["lvl"] == "full":
        return description, "has timestamps for every piece"
    if len(service["m"]) < 4:
        return description, "TOO FEW PIECES FOUND"
    rest = SECTION.sub("", description).rstrip()
    said = plain(rest)
    listed = sum(len(plain(it["t"])) > 6 and plain(it["t"]) in said for it in service["m"])
    if listed >= 3:
        return description, "already lists its music"
    new = f"{rest}\n\n{section(service)}"
    if len(new) > MAX_LENGTH:
        return description, "TOO LONG"
    return (description, "already correct") if new == description else (new, "update")


def main():
    start = date.fromisoformat(os.environ.get("START_DATE") or "2020-01-01")
    today = datetime.now(LA).date()
    end = date.fromisoformat(os.environ.get("END_DATE") or today.isoformat())
    apply = os.environ.get("APPLY", "").lower() == "true"
    if apply and today < NO_WRITES_BEFORE:
        sys.exit(f"No writes before {NO_WRITES_BEFORE}: the Christmas Eve streams need the quota.")

    ref = os.environ.get("ARCHIVE_REF") or "main"
    url = f"https://raw.githubusercontent.com/cju-media/OW/{ref}/archive/data.json"
    with urllib.request.urlopen(url, timeout=30) as resp:
        services = [s for s in json.load(resp)["services"]
                    if s.get("y") and start.isoformat() <= s["d"] <= end.isoformat()]

    yt, videos = get_youtube(), {}
    for i in range(0, len(services), 50):
        page = yt.videos().list(part="snippet", id=",".join(s["y"] for s in services[i:i + 50])).execute()
        videos.update({v["id"]: v["snippet"] for v in page.get("items", [])})

    report = []
    path = os.environ.get("REPORT_PATH")
    for s in services:
        snip = videos.get(s["y"])
        if snip is None:
            new, status, old, title = "", "VIDEO NOT FOUND", "", s["t"]
        elif snip.get("liveBroadcastContent") != "none":
            new, status, old, title = "", "not over yet", "", snip["title"]
        else:
            old, title = snip["description"], snip["title"]
            new, status = with_details(old, s)
        report.append({"service": s["k"], "id": s["y"], "title": title, "status": status, "old": old, "new": new})
        if path:  # Saved before each write, so the originals survive a failed run.
            with open(path, "w") as f:
                json.dump(report, f, indent=1, ensure_ascii=False)
        if apply and status == "update":
            body = {k: snip[k] for k in WRITABLE_SNIPPET_FIELDS if k in snip}
            body["description"] = new
            yt.videos().update(part="snippet", body={"id": s["y"], "snippet": body}).execute()
            report[-1]["status"] = "UPDATED"

    lines = [f"## Service details ({'apply' if apply else 'dry run'}) {start} .. {end}", ""]
    for r in report:
        lines.append(f"### {r['service']}: {r['status']}\n[{r['title']}](https://youtu.be/{r['id']})")
        if r["status"].lower() in ("update", "updated"):
            lines.append(f"```\n{r['new']}\n```")
    counts = {}
    for r in report:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    lines.insert(1, "\n" + ", ".join(f"{k}: {n}" for k, n in sorted(counts.items())))
    print("\n".join(lines))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
