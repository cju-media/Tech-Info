"""
Find when each piece starts in older livestreams by reading their lower thirds.

cju-media/OW's archive only has estimates for services streamed before the booth
timestamped every piece. ProPresenter showed each piece's title and composer on
screen as it began, so this downloads a small copy of the stream, reads the
bottom of the picture every two seconds with macOS's own text recognition (no
Gemini), and records when each title first appears. Runs on the self-hosted Mac:
YouTube refuses downloads from GitHub's machines (see video_migration.yml).

Results go to song_times.json, {OW key: {piece title: second, "sermon": second, "reading": second}},
which cju-media/OW copies over. Only confident matches are written; anything else
keeps its estimate. A service is recorded even with no match, so it isn't tried
again.

Env:
  ARCHIVE_REF   cju-media/OW branch to read, default main
  SERVICES      OW keys to do, comma-separated; blank = the next ones without times
  LIMIT         how many services in one run, default 6
  CALIBRATE     "true" = read services whose times are known and print how far
                off the lower thirds are; writes nothing
  YT_DLP, YOUTUBE_COOKIES_TXT   as in video_migration.yml
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
import urllib.request
from datetime import date, datetime
from difflib import SequenceMatcher
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "song_times.json"
STEP = 2             # seconds between the frames read
SURE = .86           # how alike a title and the text on screen must be
WINDOW = 25 * 60     # how far from its estimate a piece is looked for
# The Mac runs the Christmas Eve services, and the livestream on Sundays.
NOT_BEFORE = date(2026, 12, 26)


def plain(text):
    text = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"['’‘]", "", text)).strip()


def alike(wanted, line):
    """How well `line` holds `wanted`, 0..1, allowing for misread letters."""
    if not wanted or len(line) < len(wanted) * .7:
        return 0
    if f" {wanted} " in f" {line} ":
        return 1.0
    words, n = line.split(), len(wanted.split())
    return max((SequenceMatcher(None, wanted, " ".join(words[i:i + size])).ratio()
                for size in (n - 1, n, n + 1) if size > 0
                for i in range(max(1, len(words) - size + 1))), default=0)


def score(piece, screen):
    """0..1 that `screen` (one frame's text) is this piece's lower third."""
    if piece["k"] == "reading":
        # Shown as "Lauren Seely / Gospel of Luke": the book, with who read it.
        who = [n for n in (plain(p).split() for p in re.split(r"&|,| and ", piece["who"])) if n]
        named = max((alike(n[-1] if len(n) > 1 else " ".join(n), screen) for n in who), default=0)
        return min(named, alike(plain(piece["b"]).removesuffix("s") if piece["b"] == "Psalms" else plain(piece["b"]), screen))
    title = plain(re.sub(r"\([^)]*\)|\breprise\b", "", piece["t"], flags=re.I))
    best = alike(title, screen)
    if len(title) >= 12:
        return best
    # "Amen" and "Air" turn up anywhere: they need their composer (or tune) too.
    names = [plain(c).split()[-1] for c in piece.get("c", []) if plain(c)] + ([plain(piece["tune"])] if piece.get("tune") else [])
    return best if any(alike(n, screen) >= .85 for n in names) else 0


def sightings(piece, frames):
    """Seconds at which this piece's title comes up: [start of each showing]."""
    starts, last = [], None
    seen = [sec for sec, text in frames if text and score(piece, text) >= SURE]
    for sec in seen:
        if last is None or sec - last > 60:
            starts.append([sec, 0])
        starts[-1][1] += 1
        last = sec
    # One frame alone is more likely a misreading than a lower third.
    return [sec for sec, count in starts if count >= 2]


def place(pieces, frames):
    """{index: second}: at most one showing for each piece, in service order,
    keeping as many pieces as possible and then those nearest their estimates."""
    options = [(i, sec, abs(sec - p["s"])) for i, p in enumerate(pieces)
               for sec in sightings(p, frames) if abs(sec - p["s"]) <= WINDOW]
    options.sort(key=lambda o: (o[1], o[0]))
    best = []  # (count, -distance, chain) ending at each option
    for n, (i, sec, off) in enumerate(options):
        before = max((best[m] for m in range(n) if options[m][0] < i and options[m][1] < sec),
                     key=lambda b: b[:2], default=(0, 0, ()))
        best.append((before[0] + 1, before[1] - off, before[2] + ((i, sec),)))
    return dict(max(best, key=lambda b: b[:2])[2]) if best else {}


def pieces_of(service):
    """The service's pieces and its sermon, in order, with estimated seconds."""
    pieces = [dict(it) for it in service["m"] if "s" in it]
    sermon = service.get("sermon")
    if sermon and sermon.get("t") and "s" in sermon:
        at = next((i for i, it in enumerate(pieces) if it["k"] == "offertory"), len(pieces))
        pieces.insert(at, {"k": "sermon", "t": sermon["t"], "s": sermon["s"], "c": [sermon.get("by", "")]})
    # The first reading, when its reader is known: a book's name alone is on
    # screen too often. A service of lessons keeps its estimates.
    readings = service.get("r", [])
    if readings and "s" in readings[0] and readings[0].get("who") and not readings[0].get("n"):
        at = next((i for i, it in enumerate(pieces) if it["s"] > readings[0]["s"]), len(pieces))
        pieces.insert(at, {**readings[0], "k": "reading"})
    return pieces


def download(video_id, folder):
    """A small, silent copy of the stream: 480p keeps the lower thirds readable."""
    cmd = [os.environ.get("YT_DLP", "yt-dlp"), "-f", "bv*[height<=480][vcodec^=avc1]/bv*[height<=480]", "--no-playlist",
           "--no-progress", "--concurrent-fragments", "4", "--socket-timeout", "30", "--retries", "10",
           "-o", os.path.join(folder, "stream.%(ext)s")]
    if os.environ.get("YOUTUBE_COOKIES_TXT"):
        cookies = os.path.join(folder, "cookies.txt")
        Path(cookies).write_text(os.environ["YOUTUBE_COOKIES_TXT"])
        cmd += ["--cookies", cookies]
    subprocess.run(cmd + [f"https://www.youtube.com/watch?v={video_id}"], check=True, timeout=30 * 60)
    return next(str(p) for p in Path(folder).iterdir() if p.name.startswith("stream."))


def extract(video, folder):
    """Frames of the lower part of the picture, one every STEP seconds."""
    # round=up and start_time=0 keep frame n at n * STEP seconds.
    subprocess.run(["nice", "-n", "15", "ffmpeg", "-loglevel", "error", "-i", video,
                    "-vf", f"fps=1/{STEP}:start_time=0:round=up,crop=iw:ih*0.45:0:ih*0.55,scale=iw*2:-2", "-q:v", "3",
                    os.path.join(folder, "f%06d.jpg")], check=True, timeout=60 * 60)
    return [(n * STEP, str(p)) for n, p in enumerate(sorted(Path(folder).glob("f*.jpg")))]


def recognise(path):
    """The text in one image, by macOS's Vision framework."""
    import Quartz  # noqa: F401  (loads the image types Vision needs)
    import Vision
    import objc
    from Foundation import NSURL
    with objc.autorelease_pool():
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(False)
        handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(path), None)
        ok, error = handler.performRequests_error_([request], None)
        if not ok:
            raise RuntimeError(f"text recognition failed: {error}")
        return " ".join(str(r.topCandidates_(1)[0].string()) for r in request.results() or [])


def read_stream(video_id):
    with tempfile.TemporaryDirectory(dir=os.environ.get("RUNNER_TEMP")) as folder:
        video = download(video_id, folder)
        frames = extract(video, folder)
        os.remove(video)
        return [(sec, plain(recognise(path))) for sec, path in frames]


def main():
    today = datetime.now().date()
    if today < NOT_BEFORE or today.weekday() == 6:
        sys.exit(f"Not on Sundays, or before {NOT_BEFORE}: the Mac is needed for services.")
    ref, calibrate = os.environ.get("ARCHIVE_REF") or "main", os.environ.get("CALIBRATE", "").lower() == "true"
    url = f"https://raw.githubusercontent.com/cju-media/OW/{ref}/archive/data.json"
    with urllib.request.urlopen(url, timeout=30) as resp:
        services = [s for s in json.load(resp)["services"] if s.get("y")]
    times = json.loads(OUT.read_text()) if OUT.exists() else {}
    wanted = [k.strip() for k in os.environ.get("SERVICES", "").split(",") if k.strip()]
    if wanted:
        todo = [s for s in services if s["k"] in wanted]
    else:
        todo = [s for s in services if (s["lvl"] == "full") == calibrate and (calibrate or s["k"] not in times)]
    todo = todo[:int(os.environ.get("LIMIT") or 6)]

    lines, errors, failed = [], [], 0
    for s in todo:
        pieces = pieces_of(s)
        try:
            found = place(pieces, read_stream(s["y"]))
        except Exception as e:  # The rest of the batch still gets its turn.
            failed += 1
            lines.append(f"- {s['k']}: FAILED, {type(e).__name__}: {e}")
            continue
        if calibrate:
            off = [sec - pieces[i]["s"] for i, sec in found.items() if not pieces[i].get("a")]
            errors += off
            lines.append(f"- {s['k']}: {len(found)} of {len(pieces)} found; seconds off: {off}")
            continue
        times[s["k"]] = {pieces[i]["k"] if pieces[i]["k"] in ("sermon", "reading") else pieces[i]["t"]: sec for i, sec in found.items()}
        OUT.write_text(json.dumps(times, indent=1, ensure_ascii=False) + "\n")
        missed = [p["t"] for i, p in enumerate(pieces) if i not in found]
        lines.append(f"- {s['k']}: {len(found)} of {len(pieces)} placed" + (f"; still estimated: {'; '.join(missed)}" if missed else ""))
    if errors:
        ranked = sorted(map(abs, errors))
        lines.append(f"\nHalf within {ranked[len(ranked) // 2]}s, 9 in 10 within {ranked[int(len(ranked) * .9)]}s "
                     f"({len(ranked)} pieces; typically {sorted(errors)[len(errors) // 2]:+}s).")
    lines.insert(0, f"## Lower-third times{' (calibration)' if calibrate else ''}\n")
    print("\n".join(lines))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write("\n".join(lines) + "\n")
    if todo and failed == len(todo):
        sys.exit("Every service failed.")


if __name__ == "__main__":
    main()
