#!/usr/bin/env python3
"""Build the week's title graphics with nobody at the keyboard (title_graphics.yml, on Studio Mini).

Each OW is a service: the Sunday one, or one with a time in its name ("12.24.26 5:30pm OW.pdf",
Christmas Eve). A service has its own week folder ("12-27-26", "12-24-26 530pm"), its own options
on the picker, and its own pick. A timed or weekday service gets only the Worship Service graphic,
its header and times changed to that day and time.

After an Order of Worship is uploaded on the upload dashboard (ow_uploaded):
  1. find the OW in cju-media/OW: the uploaded file, else the coming Sunday's. Any other OW for
     the coming month that hasn't been read yet is built too (GitHub drops all but the newest of
     the runs waiting their turn, so four OWs uploaded back to back start only two runs);
  2. read the text fields from the PDF and have Gemini check them;
  3. build the graphics once per suggested panel color, in a staging folder on this Mac (not in
     iCloud), and text a link to the picker page (Utilities/title-graphics/). A new OW whose text
     and cover photo match the graphics in use (or the options already built) isn't rebuilt
     unless --force-rebuild (the dashboard's "Rebuild title graphics" box) says so.
When one is picked there (title_graphics_pick):
  4. copy it into the iCloud week folder. Graphics made or edited by hand are never replaced
     unless asked;
  5. queue both JPGs for Drive the way a dashboard upload does (Utilities/uploads_queue/). The
     Worship Service one creates the livestream. They replace that Sunday's thumbnails in Drive
     and on the livestream. Drive only takes the coming Sunday's thumbnails, so an earlier pick
     waits and the schedule sends it when its week comes up. A timed service's one JPG goes at
     once, with its date and time, to that service's own folder and stream. A pick made with --no-drive (the
     picker's "don't send" button) only goes into iCloud, to be edited and then uploaded on the
     dashboard, which replaces the thumbnails the same way.

  python3 fccla/auto_build.py [--ow 10.4.26_OW_Draft.pdf]          # build the options
  python3 fccla/auto_build.py --ow 10.4.26_OW.pdf --force-rebuild   # even if nothing changed
  python3 fccla/auto_build.py --pick 2    |   --pick '#325673'       # use one (a new hex is built first)
  python3 fccla/auto_build.py --pick 2 --no-drive                    # use it in iCloud only
  python3 fccla/auto_build.py --pick 1 --service '12-24-26 530pm'    # which service's options
  python3 fccla/auto_build.py --probe                                # is this Mac set up?
"""

import argparse
import datetime
import glob
import json
import os
import re
import shutil
import sys
import tempfile
import time
import zoneinfo

import requests
from PIL import Image
from pypdf import PdfReader

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import prepare_week as pw  # noqa: E402
sys.path.insert(0, os.path.join(REPO, "Worship Scripts", "worship workflows"))
import service_keys  # noqa: E402
from illustrator import IllustratorError, do_javascript, run_updateweek  # noqa: E402

OW_API = "https://api.github.com/repos/cju-media/OW/contents/OWs"
PICKER_URL = "https://cju-media.github.io/Tech-Info/Utilities/title-graphics/"
DASHBOARD_URL = "https://cju-media.github.io/Tech-Info/Utilities/uploads/"
GEMINI_MODEL = "gemini-3.5-flash"          # same model as update_service_titles.py
FIELDS = ["heading", "dateText", "preacher"]              # heading: its lines joined with " | " while merging
SCRIPT_FILES = ["UpdateWeek.jsx", "prepare_week.py", "service_overrides.json", "GEMINI.md", "README.md"]
TZ = zoneinfo.ZoneInfo("America/Los_Angeles")
EDIT_GRACE = 120                           # seconds between saving the .ai files and writing log.txt
CATCH_UP_SECONDS = 20 * 60                 # no more OWs started after this (the job's timeout is 40 minutes)
# The upload dashboard's Worship Service / Sermon Series thumbnail folders (upload_queue_to_drive.py).
GRAPHICS = [("service", "Worship Service", "Service Title", "1KI_KifGRzRnafb5Z0IuXmdrgIEyB5_3f"),
            ("sermon", "Sermon Series", "Sermon Title", "1Ji2Bbe7vWTcaRCpdQOjzwQgxsIoOWdy4")]


class Stop(Exception):
    """Ends a run: status for the dashboard, message for the text, exit code."""

    def __init__(self, status, message, code=0, notify=True, link=None):
        super().__init__(message)
        self.status, self.message, self.code, self.notify, self.link = status, message, code, notify, link


# Tries again when GitHub is briefly unavailable.
web = requests.Session()
web.mount("https://", requests.adapters.HTTPAdapter(max_retries=requests.adapters.Retry(
    total=4, backoff_factor=3, status_forcelist=(429, 500, 502, 503, 504), raise_on_status=False)))


def root_folder():
    return os.path.expanduser(os.environ.get("TITLE_GRAPHICS_ROOT") or pw.ICLOUD_ROOT)


def staging_folder():
    return os.path.expanduser(os.environ.get("TITLE_GRAPHICS_STAGING")
                              or "~/Library/Application Support/FCCLA Title Graphics")


# ---------------------------------------------------------------- dates

def ow_date(name):
    m = re.match(r"(\d{1,2})\.(\d{1,2})\.(\d{2})[ _]OW", name, re.I)
    try:
        return datetime.date(2000 + int(m.group(3)), int(m.group(1)), int(m.group(2))) if m else None
    except ValueError:
        return None


def coming_sunday(today):
    """The Sunday an OW is being prepared for (on a Sunday, that day), as update_service_titles.py."""
    return today + datetime.timedelta(days=6 - today.weekday())


def drive_sunday(today):
    """The Sunday Drive files a Sermon Series thumbnail under: always strictly after today, as
    get_upcoming_sunday() in upload_queue_to_drive.py."""
    return today + datetime.timedelta(days=(6 - today.weekday()) or 7)


def long_date(d):
    return d.strftime("%A, %B ") + str(d.day)


# ---------------------------------------------------------------- which OW

def choose_ow(ows, name=None, today=None):
    """The OW to build from: `name` if given (as uploaded, or as the dashboard renames it), else
    the coming Sunday's, preferring a final over a draft."""
    pdfs = [o for o in ows if o["name"].lower().endswith(".pdf")]
    if name:
        safe = re.sub(r"[^a-zA-Z0-9.-]", "_", name)
        return next((o for o in pdfs if o["name"] in (name, safe)), None)
    sunday = coming_sunday(today or datetime.datetime.now(TZ).date())
    hits = [o for o in pdfs if ow_date(o["name"]) == sunday]
    hits.sort(key=lambda o: ("draft" in o["name"].lower(), o["name"]))
    return hits[0] if hits else None


def service_of(name):
    """(date, "HH:MM" or None) from an OW's file name: "12.24.26 5:30pm OW.pdf" -> Christmas Eve
    at 17:30. The usual 10:30 counts as no time. (None, None) without a date."""
    parsed = service_keys.parse_ow_filename(name)
    if not parsed:
        return None, None
    date, time = parsed
    return date, (None if time == service_keys.DEFAULT_TIME else time)


def service_label(build):
    date = pw.parse_date_text(build["dateText"])
    return long_date(date) + (" at " + service_keys.display_time(build["time"]) if build.get("time") else "")


def graphics_of(build):
    """GRAPHICS for a Sunday build; only the Worship Service one for a timed or weekday service."""
    return GRAPHICS if build.get("both", True) else GRAPHICS[:1]


def catch_up(ows, today, state, skip=None):
    """OWs for services from today through LOOKAHEAD_DAYS ahead (a final before a draft, one per
    service) that haven't been built or read yet, soonest first. skip: the OW this run builds anyway."""
    seen = known_shas(state)
    last = today + datetime.timedelta(days=service_keys.LOOKAHEAD_DAYS)
    services = {}
    for o in ows:
        date, time = service_of(o["name"])
        if o["name"].lower().endswith(".pdf") and date and today <= date <= last:
            services.setdefault((date, time or ""), []).append(o)
    out = []
    for key in sorted(services):
        o = min(services[key], key=lambda o: ("draft" in o["name"].lower(), o["name"]))
        if o["sha"] not in seen and not (skip and service_of(skip["name"]) == (key[0], key[1] or None)):
            out.append(o)
    return out


def known_shas(state):
    return ({(b.get("ow") or {}).get("sha") for b in builds_of(state).values()} |
            set((state.get("seen") or {}).values()))


def builds_of(state):
    """state["builds"]: one build per service, by its week folder ("12-27-26", "12-24-26 530pm").
    An older state's single "build" moves in."""
    builds = state.setdefault("builds", {})
    old = state.pop("build", None)
    if old and old.get("week"):
        builds.setdefault(old["week"], old)
    return builds


def chosen_build(state, service=None):
    """The build a pick is for: `service` (its week folder), else the only one, else the newest."""
    builds = builds_of(state)
    if service:
        return builds.get(service)
    return max(builds.values(), key=lambda b: b.get("built_at") or "", default=None)


def list_ows():
    headers = {"Accept": "application/vnd.github.v3+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    r = web.get(OW_API, headers=headers, timeout=60)
    r.raise_for_status()
    return r.json()


# ---------------------------------------------------------------- hand-made graphics

def graphics_in(week_dir):
    return sorted(glob.glob(os.path.join(week_dir, "Worship Service*", "*.ai")) +
                  glob.glob(os.path.join(week_dir, "Sermon Series*", "*.ai")))


def who_made(week_dir):
    """'none' (nothing there yet), 'script' (put there by UpdateWeek.jsx and untouched since),
    'hand-made' (no UpdateWeek log), or 'edited' (an .ai changed after the script's log)."""
    ais = graphics_in(week_dir)
    if not ais:
        return "none"
    log = os.path.join(week_dir, "log.txt")
    try:
        with open(log, encoding="utf-8") as fh:
            if not fh.readline().startswith("UpdateWeek:"):
                return "hand-made"
    except OSError:
        return "hand-made"
    if any(os.path.getmtime(a) > os.path.getmtime(log) + EDIT_GRACE for a in ais):
        return "edited"
    return "script"


# ---------------------------------------------------------------- text fields + Gemini check

GEMINI_PROMPT = """You are checking the text for a church's weekly title graphic, taken from its
Order of Worship. Reply with JSON only:
{"heading": [], "dateText": "", "preacher": ""}

- heading: the lines at the top of page 1, above the date, in order, one string per line. A line
  written "<Series Name> ~ <Sermon Title>" is two lines. For example ["Fall Series 4",
  "Painting the Stars", "An Anticipatory Universe"], ["Lent 4", "The Only Thing More Powerful Than
  Hate is Love", "Edge Walking"], or just ["Fulfilling The Dream For Freedom"].
- dateText: the service date on page 1, written like "September 27, 2026".
- preacher: the name at the end of the "Sermon" row of the order of service (a "Reflection" or
  "Homily" row if there's no Sermon row; never a musical reflection), with its title (Rev., Dr.,
  ...), e.g. "Rev. Laura Vail Fregin".
Copy words exactly as the PDF has them (spelling, capitalization, punctuation). Ignore the photo
caption and the church address. Use "" for anything that isn't there.

PAGE 1:
%s

WHOLE DOCUMENT:
%s
"""


def pdf_text(pdf):
    reader = PdfReader(pdf)
    return (reader.pages[0].extract_text(extraction_mode="layout"),
            "\n".join(p.extract_text() or "" for p in reader.pages))


def gemini_fields(page1, full):
    """Gemini's reading of the fields, or (None, why not)."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        return None, "Gemini check skipped (no GEMINI_API_KEY)"
    try:
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=120000))
        resp = client.models.generate_content(
            model=GEMINI_MODEL, contents=GEMINI_PROMPT % (page1, full[:60000]),
            config=types.GenerateContentConfig(response_mime_type="application/json"))
        text = re.sub(r"^```(?:json)?|```$", "", (resp.text or "").strip()).strip()
        data = json.loads(text)
        heading = data.get("heading") or []
        if isinstance(heading, str):
            heading = re.split(r"\s*[|\n]\s*", heading)
        out = {k: str(data.get(k) or "").strip() for k in ("dateText", "preacher")}
        out["heading"] = " | ".join(str(h).strip() for h in heading if str(h).strip())
        return out, None
    except Exception as e:                       # the build goes ahead on the PDF parse alone
        return None, "Gemini check failed (%s)" % str(e)[:200]


def any_date(s):
    """A date written 'September 27, 2026' or, as Gemini sometimes copies it from the PDF, '27 September 2026'."""
    d = pw.parse_date_text((s or "").strip())
    m = not d and re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)? (%s),? (\d{4})" % pw.MONTH_RE, (s or "").strip(), re.I)
    m2 = not d and not m and re.fullmatch(r"(%s) (\d{1,2})(?:st|nd|rd|th)?,? (\d{4})" % pw.MONTH_RE, (s or "").strip(), re.I)
    if m2:
        d = datetime.date(int(m2.group(3)), pw.MONTHS.index(m2.group(1).capitalize()) + 1, int(m2.group(2)))
    if m:
        d = datetime.date(int(m.group(3)), pw.MONTHS.index(m.group(2).capitalize()) + 1, int(m.group(1)))
    return d


def norm(s):
    s = (s or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def merge_fields(parsed, gem, full_text):
    """Combine the PDF parse with Gemini's reading. Agreement: the PDF's own text. Only one side
    found it: that side. Disagreement: Gemini's version if it is really in the PDF (it picked a
    different span of real text), else the parse. Every disagreement is reported."""
    merged, notes = {}, []
    in_pdf = norm(full_text)
    for k in FIELDS:
        p, g = parsed.get(k, ""), (gem or {}).get(k, "")
        if k == "dateText":
            gd = any_date(g)
            g = "%s %d, %d" % (pw.MONTHS[gd.month - 1], gd.day, gd.year) if gd else g
            same = pw.parse_date_text(p) == gd
        else:
            same = norm(p) == norm(g)
        if not g or same:
            merged[k] = p
        elif not p:
            merged[k] = g
            notes.append("%s came from Gemini only: %s" % (k, g))
        elif k != "dateText" and all(norm(part) in in_pdf for part in g.split("|")):
            merged[k] = g
            notes.append("%s: the PDF parse read %r, Gemini %r; used Gemini's" % (k, p, g))
        else:
            merged[k] = p
            notes.append("%s: Gemini read %r; used the PDF's %r" % (k, g, p))
    return merged, notes


def read_fields(pdf, name=""):
    """The text fields from the OW. A timed or weekday service needs no preacher (it gets no Sermon
    Series graphic), and takes its date from the file name if the PDF has none."""
    parsed, warn = pw.parse_pdf(pdf)
    parsed = dict(parsed, heading=" | ".join(parsed.get("heading", [])))
    page1, full = pdf_text(pdf)
    gem, gem_note = gemini_fields(page1, full)
    fields, notes = merge_fields(parsed, gem, full)
    fields["heading"] = pw.heading_of(fields)
    fields["title"] = fields["heading"][-1] if fields["heading"] else ""
    notes += ([gem_note] if gem_note else []) + warn
    date, time = service_of(name)
    if date and not pw.parse_date_text(fields.get("dateText")):
        fields["dateText"] = "%s %d, %d" % (pw.MONTHS[date.month - 1], date.day, date.year)
        notes.append("the date came from the file name (%s)" % name)
    when = pw.parse_date_text(fields.get("dateText")) or date
    both = not when or pw.sunday_service(when, time)
    if not both:
        notes = [n for n in notes if "preacher" not in n and "sermon row" not in n]
    missing = [k for k in FIELDS if not fields.get(k) and (both or k != "preacher")]
    if missing or not pw.parse_date_text(fields.get("dateText")):
        raise Stop("failed", "Title graphics: couldn't read %s from the OW. Make this week by hand (see "
                   "fccla/GEMINI.md)." % (", ".join(missing) or "the date"), code=1)
    return fields, notes


# ---------------------------------------------------------------- a new OW that changes nothing

def text_key(s):
    """Text as it reads on a graphic: quotes, dashes and spacing evened out; case kept."""
    s = (s or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s.replace("–", "-").replace("—", "-")).strip()


def same_text(a, b, preacher=True):
    """preacher=False for service-only graphics: the name isn't on them, or in their week-data.txt."""
    return ([text_key(x) for x in pw.heading_of(a)] == [text_key(x) for x in pw.heading_of(b)]
            and pw.parse_date_text(a.get("dateText")) == pw.parse_date_text(b.get("dateText"))
            and (not preacher or text_key(a.get("preacher")) == text_key(b.get("preacher"))))


def cover_of(pdf):
    try:
        return pw.upscale(pw.extract_cover(pdf))[0]
    except (Exception, SystemExit):
        return None


def same_picture(a, b):
    """Same cover photo, allowing for resampling differences between machines."""
    if a is None or b is None or a.size != b.size:
        return False
    a, b = (im.convert("RGB").resize((64, 64)) for im in (a, b))
    pa, pb = a.tobytes(), b.tobytes()
    return sum(abs(x - y) for x, y in zip(pa, pb)) / len(pa) < 2


def unchanged(ctx, build, fields, pdf, time=None):
    """A new OW whose text and cover photo match what's already there doesn't need its graphics
    rebuilt. "There" is the graphics in use (UpdateWeek's week-data.txt and cover in the iCloud
    week folder), or else the options already built for that week. Returns (message, link) when
    nothing would change, else None."""
    date = pw.parse_date_text(fields["dateText"])
    week = pw.week_name(date, time)
    what = long_date(date) + (" at " + service_keys.display_time(time) if time else "")
    data_path = os.path.join(ctx.root, week, "week-data.txt")
    cover_path = os.path.join(ctx.root, week, "Cover_%s.png" % week)
    tail = " To rebuild them anyway, upload the OW again with \"Rebuild title graphics\" ticked."
    if os.path.exists(data_path) and os.path.exists(cover_path):
        for p in (data_path, cover_path):
            pw.ensure_local(p)
        in_use = pw.read_data(data_path)
        try:
            picture = Image.open(cover_path)
        except OSError:
            return None
        if same_text(fields, in_use, in_use.get("graphics") != "service") and same_picture(cover_of(pdf), picture):
            return ("The new OW for %s reads the same as the graphics in use (%s), with the same photo, so the "
                    "thumbnails weren't rebuilt." % (what, in_use.get("panelColor") or "in iCloud") + tail,
                    None)
        return None
    staged = os.path.join(ctx.staging, week, "ow.pdf")
    if build.get("week") == week and build.get("options") and os.path.exists(staged):
        if (same_text(fields, build.get("fields") or {}, build.get("both", True))
                and same_picture(cover_of(pdf), cover_of(staged))):
            return ("The new OW for %s reads the same as the options already built, with the same photo, so they "
                    "weren't rebuilt. Pick one at the link below." % what + tail, PICKER_URL)
    return None


# ---------------------------------------------------------------- building options

def save_previews(week_dir, week, dest, n):
    os.makedirs(dest, exist_ok=True)
    out = {}
    for key, sub, name, _ in GRAPHICS:
        jpg = os.path.join(week_dir, "%s %s" % (sub, week), "%s_%s.jpg" % (name, week))
        if os.path.exists(jpg):
            im = Image.open(jpg).convert("RGB")
            im.thumbnail((800, 450))
            im.save(os.path.join(dest, "%d-%s.jpg" % (n, key)), quality=72)
            out[key] = os.path.relpath(os.path.join(dest, "%d-%s.jpg" % (n, key)), REPO)
    return out


def build_option(ctx, build, n, color, label):
    """Build option n (UpdateWeek.jsx in Illustrator) into staging and add it to build["options"]."""
    wdir = os.path.join(ctx.staging, build["week"])
    out = os.path.join(wdir, "option-%d" % n, build["week"])
    if os.path.isdir(os.path.dirname(out)):
        shutil.rmtree(os.path.dirname(out))
    try:
        prep = pw.prepare(os.path.join(wdir, "ow.pdf"), ctx.root, out_root=wdir,
                          data_path=os.path.join(wdir, "option-%d.txt" % n), color=color,
                          fields=build["fields"], write=True, output_dir=out, time=build.get("time"))
    except pw.PrepareError as e:
        raise Stop("failed", "Title graphics for %s: %s" % (build["week"], e), code=1)
    if prep["problems"]:
        raise Stop("failed", "Title graphics for %s weren't built; week-data.txt has problems:\n%s"
                   % (build["week"], "\n".join(prep["problems"])), code=1)
    try:
        log = run_updateweek(prep["data_path"])
    except IllustratorError as e:
        raise Stop("failed", "Title graphics for %s: Illustrator failed: %s" % (build["week"], e), code=1)
    print(log)
    if not log.startswith("UpdateWeek:"):
        raise Stop("failed", "Title graphics for %s: the script stopped early: %s" % (build["week"], log[:300]), code=1)
    option = {"n": n, "hex": prep["color"], "label": label,
              "problems": [l.strip()[3:] for l in log.splitlines() if l.startswith("  !! ")]}
    option.update(save_previews(out, build["week"], os.path.join(ctx.status_dir, build["id"]), n))
    build["options"].append(option)
    return prep


def build_options(ctx, ow, pdf, fields, notes, previous, time=None):
    """Every suggested color (plus last pick for this service, if the OW changed), in staging."""
    date = pw.parse_date_text(fields["dateText"])
    week = pw.week_name(date, time)
    wdir = os.path.join(ctx.staging, week)
    if os.path.isdir(wdir):
        shutil.rmtree(wdir)
    os.makedirs(wdir)
    shutil.copyfile(pdf, os.path.join(wdir, "ow.pdf"))
    build = {"id": "%s_%s" % (week.replace(" ", "_"), ctx.now.strftime("%m%d-%H%M")), "week": week,
             "dateText": fields["dateText"], "time": time, "both": pw.sunday_service(date, time),
             "fields": fields, "ow": ow, "built_at": ctx.now.isoformat(timespec="seconds"),
             "notes": notes, "options": [], "pick": None}
    build["heading"], build["title"], build["preacher"] = fields["heading"], fields["title"], fields["preacher"]
    if previous and previous.get("week") == week and (previous.get("pick") or previous.get("previous_pick")):
        build["previous_pick"] = previous.get("pick") or previous.get("previous_pick")

    first = build_option(ctx, build, 1, "1", None)
    picks = first["picks"]
    build["options"][0]["label"] = picks[0][0]
    build["notes"] = notes + first["warnings"]
    for n, (label, hexc) in enumerate(picks[1:], 2):
        build_option(ctx, build, n, hexc, label)
    earlier = (build.get("previous_pick") or {}).get("hex")
    if earlier and earlier not in [o["hex"] for o in build["options"]]:
        build_option(ctx, build, len(build["options"]) + 1, earlier, "your earlier pick")
    cover = first["cover"].copy()
    cover.thumbnail((360, 420))
    cover.save(os.path.join(ctx.status_dir, build["id"], "cover.jpg"), quality=75)
    build["cover"] = os.path.relpath(os.path.join(ctx.status_dir, build["id"], "cover.jpg"), REPO)
    return build


def clean_up(ctx, state):
    """Builds for services that have passed leave the state; only the previews of the builds
    still there stay in the repo; staged weeks go after three weeks."""
    builds = builds_of(state)
    for week, b in list(builds.items()):
        if pw.parse_date_text(b.get("dateText")) and pw.parse_date_text(b["dateText"]) < ctx.today:
            del builds[week]
    seen = state.get("seen") or {}
    for name in list(seen):
        date = service_of(name)[0]
        if not date or date < ctx.today:
            del seen[name]
    keep = {b.get("id") for b in builds.values()}
    for d in glob.glob(os.path.join(ctx.status_dir, "*")):
        if os.path.basename(d) not in keep:
            shutil.rmtree(d) if os.path.isdir(d) else os.remove(d)
    for d in glob.glob(os.path.join(ctx.staging, "*")):
        wd = (pw.parse_folder_name(os.path.basename(d)) or (None,))[0]
        if wd and (ctx.today - wd).days > 21:
            shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- using a pick

def queue_for_drive(week_dir, week, date, chosen_at, queue_dir, service_time=None):
    """Queue the JPGs like the upload dashboard's thumbnail drop zones (TIMESTAMP---FOLDER---NAME).

    The .meta.json sidecar carries the date the way the dashboard writes it (MM-DD-YYYY), and a
    timed service's time ("17:30"), so each files under that service's Drive folder and stream. It
    asks Drive to replace whatever thumbnail that service already has (and the livestream's),
    unless something was uploaded after chosen_at: an upload made on the dashboard after the pick
    wins over a pick that waited for its week. Only the Sunday service has a Sermon Series JPG to
    send: Drive files that one under the coming Sunday whatever the sidecar says."""
    os.makedirs(queue_dir, exist_ok=True)
    stamp, queued = int(time.time() * 1000), []
    chosen = chosen_at.astimezone(datetime.timezone.utc).isoformat(timespec="seconds")
    graphics = GRAPHICS if pw.sunday_service(date, service_time) else GRAPHICS[:1]
    for i, (_, sub, name, folder) in enumerate(graphics):
        src = os.path.join(week_dir, "%s %s" % (sub, week), "%s_%s.jpg" % (name, week))
        safe = re.sub(r"[^a-zA-Z0-9.-]", "_", os.path.basename(src))
        dst = os.path.join(queue_dir, "%d---%s---%s" % (stamp + i, folder, safe))
        shutil.copyfile(src, dst)
        meta = {"date": date.strftime("%m-%d-%Y"), "replace": True, "chosen_at": chosen}
        if service_time:
            meta["time"] = service_time
        with open(dst + ".meta.json", "w") as fh:
            json.dump(meta, fh)
        queued.append(dst)
    return queued


def send_to_drive(ctx, build, chosen_at):
    """Queue the picked graphics for Drive if their week is the one Drive files under now. A timed
    or weekday service has no Sermon Series JPG to wait for, so it goes now, until it starts."""
    date = pw.parse_date_text(build["dateText"])
    if not build.get("both", True):
        if ctx.now >= service_keys.service_start(date, build.get("time")):
            return "not sent", "Not sent to Drive: that service has already started."
        queue_for_drive(os.path.join(ctx.root, build["week"]), build["week"], date, chosen_at, ctx.queue_dir,
                        build.get("time"))
        return "sent", ("Sent to Drive (Worship Service, for that service's own folder and livestream; there's no "
                        "Sermon Series graphic for it). The livestream gets it as soon as its title and "
                        "description are ready.")
    if date == drive_sunday(ctx.today):
        queue_for_drive(os.path.join(ctx.root, build["week"]), build["week"], date, chosen_at, ctx.queue_dir)
        return "sent", ("Sent to Drive (Worship Service + Sermon Series). The livestream gets it as soon as this "
                        "week's title and description are ready (the description needs the worship script).")
    if date < ctx.today:
        return "not sent", "Not sent to Drive: that Sunday has passed."
    if date == ctx.today:
        return "not sent", "Not sent to Drive: it's already that Sunday, so upload them by hand if they're still needed."
    send_on = date - datetime.timedelta(days=6)
    return "waiting", "Drive gets them on %s (it only takes the coming Sunday's)." % long_date(send_on)


def use_pick(ctx, state, sel, replace_hand_edits, send=True, service=None):
    """Copies the chosen version of a service's graphics (service: its week folder) into iCloud, and
    sends it to Drive unless send is False (the picker's "don't send" button: edit it first, then
    upload it on the dashboard). Returns (message, link for a second text or None)."""
    build = chosen_build(state, service)
    if not build:
        raise Stop("failed", "Title graphics: nothing has been built yet to pick from%s."
                   % (" for %s" % service if service else ""), code=1)
    week = build["week"]
    if not os.path.exists(os.path.join(ctx.staging, week, "ow.pdf")):
        raise Stop("failed", "Title graphics for %s: the options aren't on Studio Mini any more; upload "
                   "the OW again to rebuild them." % week, code=1)
    sel = sel.strip()
    if re.fullmatch(r"\d+", sel):
        option = next((o for o in build["options"] if o["n"] == int(sel)), None)
        if not option:
            raise Stop("failed", "Title graphics for %s: there's no option %s." % (week, sel), code=1)
    elif re.fullmatch(r"#?[0-9A-Fa-f]{6}", sel):
        hexc = "#" + sel.lstrip("#").upper()
        option = next((o for o in build["options"] if o["hex"] == hexc), None)
        if not option:                                  # a color of your own: build it first
            build_option(ctx, build, len(build["options"]) + 1, hexc, "your color")
            option = build["options"][-1]
    else:
        raise Stop("failed", "Title graphics: %r isn't an option number or a color like #325673." % sel, code=1)

    target = os.path.join(ctx.root, week)
    made = who_made(target)
    if made in ("hand-made", "edited") and not replace_hand_edits:
        how = "were made by hand" if made == "hand-made" else "were edited by hand after they were built"
        raise Stop("skipped", "The %s graphics in iCloud %s, so %s wasn't copied over them. Tick \"Replace "
                   "hand edits\" on the picker to use it anyway." % (week, how, option["hex"]))

    # the week-data.txt record and the cover in iCloud, then the chosen graphics and their log
    try:
        prep = pw.prepare(os.path.join(ctx.staging, week, "ow.pdf"), ctx.root,
                          data_path=os.path.join(ctx.root, "Scripts", "week-data.txt"), color=option["hex"],
                          fields=build["fields"], write=True, time=build.get("time"))
    except pw.PrepareError as e:
        raise Stop("failed", "Title graphics for %s: %s" % (week, e), code=1)
    staged = os.path.join(ctx.staging, week, "option-%d" % option["n"], week)
    for _, sub, _, _ in graphics_of(build):
        folder = "%s %s" % (sub, week)
        os.makedirs(os.path.join(target, folder), exist_ok=True)
        for f in sorted(os.listdir(os.path.join(staged, folder))):
            if f.lower().endswith((".ai", ".jpg")):
                shutil.copyfile(os.path.join(staged, folder, f), os.path.join(target, folder, f))
    shutil.copyfile(os.path.join(staged, "log.txt"), os.path.join(target, "log.txt"))
    shutil.copyfile(prep["data_path"], os.path.join(target, "week-data.txt"))
    sync_scripts(ctx.root)

    earlier = build.get("pick") or build.get("previous_pick") or {}
    link = None
    if send:
        drive, drive_msg = send_to_drive(ctx, build, ctx.now)
    else:
        drive, link = "held", DASHBOARD_URL
        zones = ("Worship Service and Sermon Series thumbnails" if build.get("both", True) else
                 "Worship Service thumbnail, with the date and %s set" %
                 (service_keys.display_time(build["time"]) if build.get("time") else "time"))
        if earlier.get("drive") == "sent" and earlier.get("hex") != option["hex"]:
            drive_msg = ("Not sent to Drive: Drive and the livestream keep %s until you upload the edited JPGs on "
                         "the upload dashboard (%s)." % (earlier["hex"], zones))
        else:
            drive_msg = ("Not sent to Drive, so you can edit them first. When they're ready, upload the JPGs on the "
                         "upload dashboard (%s)." % zones)
    build["pick"] = {"n": option["n"], "hex": option["hex"], "label": option["label"],
                     "at": ctx.now.isoformat(timespec="seconds"), "drive": drive}
    name = (option["label"] or "").split(",")[0]
    return "Using %s%s for %s. Saved to iCloud (%s). %s" % (
        option["hex"], " (%s)" % name if name else "", service_label(build), week, drive_msg), link


def send_waiting(ctx, state):
    """Schedule: picks waiting for their week to come up go to Drive now."""
    out = []
    for build in sorted(builds_of(state).values(), key=lambda b: b["week"]):
        pick = build.get("pick") or {}
        if pick.get("drive") != "waiting":
            continue
        at = pick.get("at")
        drive, msg = send_to_drive(ctx, build, datetime.datetime.fromisoformat(at) if at else ctx.now)
        if drive == "waiting":
            continue
        pick["drive"] = drive
        out.append("Title graphics for %s (%s): %s" % (service_label(build), pick["hex"], msg))
    return "\n".join(out) or None


def sync_scripts(root):
    """Keep the iCloud Scripts copy (used when running by hand) the same as the repo's."""
    dest = os.path.join(root, "Scripts")
    if not os.path.isdir(dest):
        return []
    changed = []
    for f in SCRIPT_FILES:
        src, dst = os.path.join(HERE, f), os.path.join(dest, f)
        if not os.path.exists(dst) or open(src, "rb").read() != open(dst, "rb").read():
            shutil.copyfile(src, dst)
            changed.append(f)
    return changed


# ---------------------------------------------------------------- probe

def probe(root, staging):
    """Checklist for the Mac running the workflow. Returns (ok, lines)."""
    lines, ok = [], True

    def item(good, text):
        nonlocal ok
        ok = ok and good
        lines.append(("OK   " if good else "FIX  ") + text)
    item(os.path.isdir(os.path.join(root, "Past Weeks")),
         "Worship and Sermon Series folder at %s (set the TITLE_GRAPHICS_ROOT variable if it's elsewhere)" % root)
    item(os.path.isdir(os.path.join(root, "Scripts")), "Scripts folder in it")
    try:
        os.makedirs(staging, exist_ok=True)
        item(os.access(staging, os.W_OK), "staging folder %s" % staging)
    except OSError as e:
        item(False, "staging folder %s: %s" % (staging, e))
    apps = glob.glob("/Applications/Adobe Illustrator*/Adobe Illustrator.app")
    item(bool(apps), "Illustrator installed" + (": " + apps[0] if apps else ""))
    if apps:
        try:
            v = do_javascript("app.version", timeout=180)
            item(True, "Illustrator answers scripts (version %s)" % v)
        except IllustratorError as e:
            item(False, "Illustrator answers scripts: %s. If macOS asked whether this runner may "
                        "control Adobe Illustrator, allow it (System Settings > Privacy & Security > "
                        "Automation)." % e)
    try:
        from google import genai  # noqa: F401
        item(True, "google-genai installed")
    except ImportError:
        item(False, "google-genai installed (pip3 install google-genai)")
    item(bool(os.environ.get("GEMINI_API_KEY")), "GEMINI_API_KEY available")
    item(shutil.which("brctl") is not None, "brctl available (downloads cloud-only iCloud files)")
    return ok, lines


# ---------------------------------------------------------------- main

class Context:
    def __init__(self, a):
        self.root = os.path.abspath(os.path.expanduser(a.root))
        self.staging = os.path.abspath(os.path.expanduser(a.staging))
        self.status_dir = os.path.abspath(a.status_dir)
        self.queue_dir = os.path.abspath(a.queue_dir)
        self.now = datetime.datetime.now(TZ) if not a.today else \
            datetime.datetime.combine(datetime.date.fromisoformat(a.today), datetime.time(12), TZ)
        self.today = self.now.date()


def build_message(build, notes_prefix=""):
    opts = " · ".join("%d %s %s" % (o["n"], (o["label"] or "").split(",")[0], o["hex"]) for o in build["options"])
    what = service_label(build) + ("" if build.get("both", True) else " (Worship Service only)")
    lines = [notes_prefix + "Title graphics for %s are ready to pick (link below)." % what, opts]
    if build.get("previous_pick"):
        lines.append("The OW changed after you picked %s, so pick again to update iCloud and Drive."
                     % build["previous_pick"]["hex"])
    for o in build["options"]:
        lines += ["Check (option %d): %s" % (o["n"], p) for p in o["problems"]]
    lines += ["Note: " + n for n in build["notes"]]
    return "\n".join(lines)


def build_ow(a, ctx, state, ow):
    """Reads one OW and builds its service's options (replacing that service's build, and no other).
    Returns the new build, or raises Stop."""
    builds = builds_of(state)
    svc_time = service_of(ow["name"])[1]
    ow = {"name": ow["name"], "sha": ow["sha"], "download_url": ow["download_url"]}
    state.setdefault("seen", {})[ow["name"]] = ow["sha"]      # catch_up doesn't read it again, even if it fails
    work = tempfile.mkdtemp(prefix="title-graphics-")
    try:
        pdf = os.path.join(work, ow["name"])
        r = web.get(ow.pop("download_url"), timeout=120)
        r.raise_for_status()
        with open(pdf, "wb") as fh:
            fh.write(r.content)
        fields, notes = read_fields(pdf, ow["name"])
        build = builds.get(pw.week_name(pw.parse_date_text(fields["dateText"]), svc_time)) or {}
        same = None if a.force_rebuild else unchanged(ctx, build, fields, pdf, svc_time)
        if same:
            if build:
                build["ow"] = ow                        # seen: the schedule won't read this OW again
            message, link = same
            raise Stop("unchanged", message, notify=a.trigger != "schedule", link=link)
        new = build_options(ctx, ow, pdf, fields, notes, build, svc_time)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    builds[new["week"]] = new
    return new


def run(a, ctx, state):
    """Does the work for one trigger; returns (status, message, notify, link) or raises Stop."""
    if a.pick:
        message, link = use_pick(ctx, state, a.pick, a.replace_hand_edits, send=not a.no_drive, service=a.service)
        return "picked", message, True, link

    waiting = send_waiting(ctx, state) if a.trigger == "schedule" else None
    if a.trigger == "schedule" and ctx.today.weekday() == 6:
        if waiting:
            return "sent", waiting, True, None
        raise Stop("idle", "Sunday: the schedule doesn't build on service day.", notify=False)

    try:
        ows = list_ows()
    except requests.RequestException as e:
        raise Stop("failed", "Title graphics: couldn't list the OWs in cju-media/OW (%s)" % e, code=1)
    ow = choose_ow(ows, a.ow, ctx.today)
    builds = builds_of(state)
    more = catch_up(ows, ctx.today, state, skip=ow) if a.trigger in ("upload", "schedule") else []
    if ow and a.trigger in ("upload", "schedule") and not a.force_rebuild:
        done = next((b for b in builds.values() if (b.get("ow") or {}).get("sha") == ow["sha"]), None)
        if done and not more:
            if waiting:
                return "sent", waiting, True, None
            raise Stop("idle" if a.trigger == "schedule" else "skipped",
                       "Title graphics for %s are already built from %s (link below)." % (done["week"], ow["name"]),
                       notify=a.trigger != "schedule", link=PICKER_URL)
        if done:
            ow = None
    if not ow and not more:
        if waiting:
            return "sent", waiting, True, None
        msg = "Title graphics: no OW %s in cju-media/OW." % ("named %s" % a.ow if a.ow else "for the coming Sunday")
        raise Stop("idle" if a.trigger == "schedule" else "skipped", msg, notify=a.trigger != "schedule")

    # The OW asked for, then any others not read yet, each on its own: one that fails stops no other.
    todo, built, stops, began = ([ow] if ow else []) + more, [], [], time.monotonic()
    for i, o in enumerate(todo):
        if i and time.monotonic() - began > CATCH_UP_SECONDS:
            stops.append(Stop("skipped", "Not built yet, for lack of time (the next run builds them): %s."
                              % ", ".join(x["name"] for x in todo[i:])))
            break
        try:
            built.append(build_ow(a, ctx, state, o))
        except Stop as s:
            if ow and i == 0 or s.status == "failed":   # a catch-up OW that reads the same isn't news
                stops.append(s)
    if built:
        clean_up(ctx, state)
    prefix = (waiting + "\n\n") if waiting else ""
    if not built and len(stops) == 1:
        s = stops[0]
        s.message, s.notify = prefix + s.message, s.notify or bool(waiting)
        raise s
    if not built and not stops:
        if waiting:
            return "sent", waiting, True, None
        raise Stop("idle", "Title graphics: nothing new to build.", notify=False)
    message = prefix + "\n\n".join([build_message(b) for b in built] + [s.message for s in stops if s.notify])
    link = PICKER_URL if built else next((s.link for s in stops if s.link), None)
    failed = any(s.status == "failed" for s in stops)
    status = "built" if built else "failed" if failed else stops[0].status
    if failed:
        raise Stop(status, message, code=1, link=link)
    return status, message, True, link


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ow", default=os.environ.get("OW_FILENAME") or None, help="OW file name in cju-media/OW/OWs")
    ap.add_argument("--pick", default=os.environ.get("PICK") or None, help="option number, or '#RRGGBB'")
    ap.add_argument("--service", default=os.environ.get("SERVICE") or None,
                    help="with --pick: the service's week folder, e.g. '12-24-26 530pm' (default: the newest build)")
    ap.add_argument("--replace-hand-edits", action="store_true",
                    default=os.environ.get("REPLACE_HAND_EDITS", "").lower() == "true")
    ap.add_argument("--force-rebuild", action="store_true",
                    default=os.environ.get("FORCE_REBUILD", "").lower() == "true",
                    help="build the options even if the OW reads the same as what's already there")
    ap.add_argument("--no-drive", action="store_true",
                    default=os.environ.get("SEND_TO_DRIVE", "").lower() == "false",
                    help="with --pick: copy it into iCloud only, to edit before uploading it on the dashboard")
    ap.add_argument("--trigger", default=os.environ.get("TRIGGER", "manual"),
                    choices=["upload", "pick", "manual", "schedule"])
    ap.add_argument("--root", default=root_folder())
    ap.add_argument("--staging", default=staging_folder())
    ap.add_argument("--state", default=os.path.join(HERE, "title_graphics_state.json"))
    ap.add_argument("--status-dir", default=os.path.join(HERE, "status"))
    ap.add_argument("--queue-dir", default=os.path.join(REPO, "Utilities", "uploads_queue"))
    ap.add_argument("--message", default=os.path.join(HERE, ".message.txt"),
                    help="iMessage text is written here, and a link to send separately to <name>-link.txt")
    ap.add_argument("--today", help=argparse.SUPPRESS)          # tests: pretend it's this date
    ap.add_argument("--probe", action="store_true")
    a = ap.parse_args()
    ctx = Context(a)
    link_file = os.path.splitext(a.message)[0] + "-link.txt"
    for f in (a.message, link_file):
        if os.path.exists(f):
            os.remove(f)

    def say(msg, link=None):
        """iMessage sent by osascript doesn't turn URLs into links unless a message is just the URL,
        so a link goes in a second message."""
        print(msg + ("\n" + link if link else ""))
        with open(a.message, "w", encoding="utf-8") as fh:
            fh.write(msg)
        if link:
            with open(link_file, "w", encoding="utf-8") as fh:
                fh.write(link)

    if a.probe:
        ok, lines = probe(ctx.root, ctx.staging)
        say(("Title graphics: Studio Mini is ready." if ok else "Title graphics: Studio Mini needs setup:") +
            "\n" + "\n".join(lines))
        sys.exit(0 if ok else 1)

    try:
        state = json.load(open(a.state))
    except (OSError, ValueError):
        state = {}
    before = json.dumps(state, sort_keys=True)
    try:
        status, message, notify, link = run(a, ctx, state)
        code = 0
    except Stop as s:
        status, message, notify, link, code = s.status, s.message, s.notify, s.link, s.code
    if status != "idle":                         # quiet schedule runs leave no trace (and no commit)
        state["last_run"] = {"at": ctx.now.isoformat(timespec="seconds"), "trigger": a.trigger,
                             "status": status, "message": message}
    if status != "idle" or json.dumps(state, sort_keys=True) != before:   # an OW read quietly is remembered
        with open(a.state, "w") as fh:
            json.dump(state, fh, indent=2)
            fh.write("\n")
    say(message, link) if notify else print(message)
    sys.exit(code)


if __name__ == "__main__":
    main()
