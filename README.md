# Tech-Info

Automation and dashboards for the AV team at First Congregational
Church of Los Angeles (540 S Commonwealth Ave). The repo is one part public
web app (served from GitHub Pages), one part a fleet of GitHub Actions
workflows that run the weekly Sunday-content pipeline, crew scheduling and
notifications, and one part scripts that live on physical hardware at the
church (a self-hosted macOS runner and a fleet of Raspberry Pi displays).

Repo: `cju-media/Tech-Info` · Pages site: <https://cju-media.github.io/Tech-Info/>

---

## Table of contents

- [The web app](#the-web-app)
- [Sunday content pipeline](#sunday-content-pipeline)
- [YouTube livestream & description automation](#youtube-livestream--description-automation)
- [YouTube OSC timestamp server](#youtube-osc-timestamp-server)
- [Crew scheduling & notifications](#crew-scheduling--notifications)
- [RF coordination](#rf-coordination)
- [Server health monitoring](#server-health-monitoring)
- [RTMP display watchdog (Raspberry Pi fleet)](#rtmp-display-watchdog-raspberry-pi-fleet)
- [Google Drive housekeeping](#google-drive-housekeeping)
- [Montage photos](#montage-photos)
- [Display videos](#display-videos)
- [Video migration](#video-migration)
- [Title graphics (Illustrator)](#title-graphics-illustrator)
- [GitHub Actions workflows](#github-actions-workflows)
- [Workflow architecture](#workflow-architecture)
- [Repository layout](#repository-layout)
- [Infrastructure, secrets & external services](#infrastructure-secrets--external-services)
- [Tests](#tests)

---

## The web app

Static HTML/JS pages deployed to GitHub Pages by `pages_deployment.yml`. They
pull live data at runtime from public Google Sheets (`gviz` JSONP), a secret
GitHub Gist, and the GitHub API — there is no backend.

| Page | Purpose |
| ---- | ------- |
| `index.html` | **Tech Info** — the crew-facing home page. Renders the master Tech Schedule Google Sheet as an upcoming-events grid / card view, with per-event detail modals (call time, speaker info, RF warnings, custom notes). Has an inline "edit mode" that commits per-event overrides (RF warnings, speaker info, custom notes) back to the repo via the GitHub contents API using a PAT the user supplies, plus deep links into the underlying Google Sheet rows. |
| `Utilities/dashboard/index.html` | **Tech Info Dashboard** — hub page: this week's Sunday info, RF coordination conflicts, the Weekly Content Pipeline freshness panel, a "Draft Upcoming Events" button, and a link to the workflows dashboard. |
| `Utilities/dashboard/workflows.html` | **Automated Workflows Dashboard** — live view of every GitHub Actions workflow (last run, next scheduled run, trigger type) drawn as a Mermaid dependency flowchart. Optionally authenticated with a GitHub PAT stored in `localStorage`. |
| `Utilities/uploads/index.html` | **FCCLA Upload Dashboard** — drag-and-drop upload zones for weekly assets: Order of Worship PDF, worship-service and sermon-series thumbnails, event ad flyers, sermon recordings, a `timings.txt` fallback, and livestream settings. Files are committed to an uploads queue (or pushed to the `cju-media/OW` repo) and picked up by workflows. |
| `Utilities/title-graphics/index.html` | **Title graphics picker** — the week's Service/Sermon Title graphics in each suggested panel color; "Use this one" sends it to iCloud, Drive and the livestream, "Use, don't send to Drive" puts it in iCloud only for editing (see `fccla/README.md`). Linked from the text Studio Mini sends. |
| `control/index.html` | **Tech Info controls** — the same controls behind a Google sign-in, so nobody needs a GitHub code. Has the title graphics picker so far. A small Cloudflare service (`control-site/`) checks the sign-in and holds the GitHub code; setup and who can do what are in `control-site/README.md`. |
| `event-draft.html` | Renders `event_draft.json` — a copy-paste draft of upcoming events for the Tech Availability sheet. |
| `event-notes.html` | Renders calendar notes pulled from the published Outlook calendar. |
| `Worship Scripts/upcoming_script.html` | Renders the parsed run-of-show / worship script for the upcoming service. |
| `Youtube Processing/public/index.html` | Web UI for the OSC timestamp server (served by `osc_server.js`, not Pages). |
| `Utilities/Tech-Info-Block.html` | Embeddable snippet that fetches and inlines `index.html` from the GitHub API, for embedding the schedule on the church's main site (`fccla.org/tech-info`). |

## Sunday content pipeline

Turns each week's source documents into the parsed worship script, the
individual "service title" text files, the sermon-series description, and the
YouTube livestream — all committed back into the repo and mirrored to Google
Drive. `Utilities/dashboard/CONTENT_PIPELINE.md` documents how the dashboard
reports freshness for each stage.

| Stage | Script | Trigger | Output |
| ----- | ------ | ------- | ------ |
| **Worship script** | `Worship Scripts/worship workflows/update_worship_scripts.py` | `worship_scripts_checker.yml` (hourly) | Pulls the run-of-show PDF from Drive, parses it (pypdf + Gemini) for communion status, the Coffee Hour room, and mic/speaker assignments, writes `worship_scripts.json` |
| **Order of Worship spelling** | `ow_spelling.py`, `ow_pdf_text.py`, `ow_spelling.json` | `ow_spelling.yml` (`ow_proofread` repository_dispatch from the upload dashboard) | Gemini lists the mistakes in the new OW. Clear ones are corrected in the PDF itself, in `cju-media/OW`; names and anything doubtful are only texted. Words kept on purpose ("kin-dom") are in `ow_spelling.json`. Then sends `ow_uploaded`, also when the check fails |
| **Order of Worship → service titles** | `update_service_titles.py` | `service_titles_checker.yml` (hourly, or `ow_uploaded` repository_dispatch from `ow_spelling.yml`) | Ingests the OW PDF from the `cju-media/OW` repo, sends it to Gemini with `worship-prompt.txt`, writes the per-attribute files under `Worship Scripts/service-titles/` and `service_titles_state.json`. From 1/3/27 a Sunday title reads "Sunday Service \|\| series number: name" (`service_keys.service_title`) |
| **Service titles → Drive** | `sync_service_titles_to_drive.py` | `sync_service_titles.yml` (on push to `service-titles/**`) | Mirrors the title files into the shared Drive folder |
| **Service titles → ProPresenter** | `sync_propresenter.py` (runs `sync_propresenter_prelude.py`, `sync_propresenter_hymns.py`, `sync_propresenter_musical_gift.py`) | Launch agent `com.cju.propresenter-prelude` on the ProPresenter Mac (at login, when the Drive `Worship Titles` folder changes, every 5 min) | Edits the `.pro` files directly, also while ProPresenter is open (quit and reopen to load): disables prelude slides past the OW's piece count (and the slide after each); rebuilds or makes the hymn decks from `hymn-*-lyrics.txt` (written by `update_service_titles.py` via `hymn_lyrics.py`) and puts them in the Sunday Service / Communion Sunday Service playlists; gives the Musical Gift deck one slide per `musical-gift-title-composer*.txt` piece (copying the first, enabling only as many as the OW lists) and adds it to / removes it from the Sunday Service playlist (after the sermon deck) depending on whether the OW has a Musical Gift. Backups in `~/Documents/ProPresenter Sync Backups`; log in `~/Library/Logs/propresenter-prelude.log` |
| **Sermon series description** | `create_sermon_series.py` | `sermon_series.yml` (on push to `sermon-title.txt` / `sermon-minister.txt`) | Generates the Sermon Series title + description files, uploads to Drive, adds the video to the sermon-series playlist |
| **Sermon backlog** | `sermon_backlog.py` | `sermon_backlog.yml` (from 12/26/2026 until its list is done) | Makes all the sermon videos that were never uploaded, one after another, and keeps them in `~/Movies/Sermon Backlog` on Studio Mini. Each Friday it uploads three, private, that go public the next Tue/Thu/Sat at 10am, placed in the sermon playlist by service date; `backfill_choir_links.yml` then puts each on its service's page of the website. The list and its progress: `sermon_backlog.json` |
| **Backfill stream link** | `backfill_sermon_series_link.py` | `backfill_sermon_series_link.yml` (`youtube_stream_created` repository_dispatch) | Replaces the `YOUTUBE SERVICE LINK` placeholder in the sermon-series description once the livestream URL is known |
| **Archive** | `archive_service_files.yml` | Mondays 05:00 UTC | Snapshots `chapters.txt` / `description.txt` / `timings.txt` / `title.txt` into `Utilities/Archives/<date>/` |
| **Coffee Hour push** | `push_coffee_hour.py` | `push_coffee_hour.yml` (after each `worship_scripts_checker.yml` run, Fridays ~8am/11am PT, plus a forced Sunday-morning backstop) | POSTs the on-screen text to the [Content Display](https://github.com/cju-media/content-display) control server's `/api/coffee-hour` endpoint. The room comes from the church calendar first: that Sunday's "M/D Facilities Set Up" event (Sunday Memo "Coffee Hour (Mayflower, Barnum if raining)" or a "Room \| … Coffee Hour" heading; only posted some weeks). If the calendar doesn't name one it uses the next script's `coffeeHourRoom` from `worship_scripts.json`, and then Mayflower Courtyard. When the calendar and script name different rooms, the calendar's room is shown and Cameron gets one iMessage (Friday through Sunday, once per Sunday) to decide; that week the Sunday backstop doesn't force, so a change made in the control app stands. Only re-pushes when the text changes (last push in `~/.cache/content-display-coffee-hour.txt`, notices in `~/.cache/content-display-coffee-hour-notified.json` on the runner) |

Gemini reads are cached (per Drive file id / per content hash) so unchanged
inputs don't cost repeated API calls.

## YouTube livestream & description automation

Under `Youtube Processing/`.

- **`create_youtube_stream.py`** — creates the Sunday-service live broadcast on
  YouTube from that week's title/description, adds it to the playlist, writes
  the `last_stream.json` breadcrumb, and fires a `youtube_stream_created`
  `repository_dispatch`. Exits with a distinct code (`EXIT_NOT_READY`) when the
  week's title/description aren't confirmed yet.
- **`create_pending_stream.py`** (`create_pending_youtube_stream.yml`) — finishes
  a *deferred* stream: when a worship-service thumbnail is uploaded before the
  week's OW exists, `upload_queue_to_drive.py` stashes it in
  `Youtube Processing/pending_stream/` and this script creates the stream once
  title + description are ready. Chained off the hourly description / titles
  workflows.
- **`generate_youtube_description.py`** (`youtube_description.yml`) — assembles
  `Description.txt` and `chapters.txt` from `DescriptionBoiler.txt` /
  `DescriptionTemplate.txt` and the service-title files.
- **`update_youtube_stream.py`** (`update_youtube_stream.yml`) — pushes the
  generated description + timestamped chapters onto the live broadcast. Records
  the hash of each description it applies in `description_push_state.json` so
  the hourly poll never clobbers a manual fix made directly on YouTube until
  the underlying content actually changes again.
- **`get_youtube_credentials.py`** — one-time local helper to mint the OAuth
  refresh token stored in the `YOUTUBE_CREDENTIALS_JSON` secret. See
  `Youtube Processing/YOUTUBE_API_SETUP.md`.

## YouTube OSC timestamp server

`Youtube Processing/osc_server.js` — a Node.js (Express + socket.io + `osc`)
server with a web UI at `http://localhost:3671`, run at the church during the
live service. See `Youtube Processing/README.md`.

- Listens for OSC messages `/timings/forward` and `/timings/back` (from the
  lighting / show-control desk) to timestamp each section of the service as it
  happens; the web UI shows elapsed time, the remaining `chapters.txt`
  sections, and manual next/prev controls.
- Configurable timing offset (default 7s) to compensate for encoder / ingest /
  transcode lag; config saved to `osc_config.json`.
- Reads the live stream's title and start time from the YouTube Data API;
  when it detects the stream has ended it pushes `timings.txt` back to the repo
  (only on Sundays, as a safeguard).
- Weekly auto-reset every Sunday 00:00 Pacific: drops sample/override data and
  fetches the fresh `chapters.txt` for the coming service.

## Crew scheduling & notifications

Under `Utilities/Scheduling/`. Full detail in
`Utilities/Scheduling/SCHEDULING_WORKFLOWS.md`.

`send_weekly_schedule.py` is the unified driver. It runs hourly from two
workflows and dispatches whichever daily notifications are currently *due*.

GitHub's hourly `schedule:` cron is best-effort and drops most firings (this
repo went from ~23 runs a day to ~6, at arbitrary times, in late August 2026),
so each daily notification is a **window** rather than an exact-hour match: it
fires on the first run at or after its trigger, at most once a day, and is
skipped past its deadline rather than run late. `reminder_state.json` and
`email_window_state.json` track what already went out. The two workflows run on
different runners and so do not share a clock — iMessage windows are in church
local time, email windows in UTC. See "Catch-up windows" in
`Utilities/Scheduling/SCHEDULING_WORKFLOWS.md`.

- **`schedule_notifications.yml`** (`ubuntu-latest`, `RUN_MODE=auto`) — email
  notifications:
  - **Availability check** (hourly) — emails when new crew availability appears
    (state: `avail_state.json`).
  - **Daily reminder** (from 10:00 UTC) — emails each assigned member a PDF of
    that day's shifts.
  - **Weekly schedule** (Fridays, from 11:00 UTC) — emails every member a
    personalized PDF of the next 14 days.
- **`imessage_notifications.yml`** (self-hosted macOS, `RUN_MODE=auto_imessage`)
  — native iMessage sends via `osascript` (`send_imessage.py`):
  - iMessage shift reminders — same-day (5 AM local), day-before (3 PM local)
    and an early-shift nudge (8 PM local).
  - **Schedule updates** (daily, from 2 PM local) — diffs the whole schedule
    against `state.json`: new events, new assignments, cancellations, time
    changes; broadcasts a master PDF for new events and emails targeted
    per-member update PDFs. Runs here rather than on `ubuntu-latest` because
    the cancellations go out as texts.
  - iMessage cancellations for removed events.
  - Also the sink for many `repository_dispatch` events across the repo
    (drive-upload complete, stream created, video-migration upload skipped,
    events-folder cleanup needs a human, RTMP watchdog restart / failure, …).

Supporting scripts:

- **`mark_past_events.py`** (`mark_past_sheet_events.yml`, daily) — strikes
  through + reddens past-dated rows on the master Tech Schedule sheet,
  including month-divider rows once their block has passed.
- **`sync_calendar_notes.py`** (`sync_calendar_notes.yml`, daily) — copies each
  published Outlook calendar event's description into column L ("Event Notes")
  of the sheet; Gemini matches calendar events to sheet rows, cached in
  `calendar_notes_state.json`.
- **`sync_tech_links.py`** (`sync_tech_links.yml`, hourly) — publishes the links
  in the sheet's Tech column (smart chips, linked words) to `tech_links.json`,
  which `index.html` shows as buttons on the matching event. The public sheet
  feed the page uses returns only the link text, not its address.
- **`food_at_first.py`** (`sync_food_at_first.yml`, every 3 hours) — works out
  from the Outlook calendar whether a date has a Food@First, whether it needs
  TVs, and where it is, into `food_at_first.json` for the Notes box in
  `index.html`. `send_weekly_schedule.py` uses the same rules, reading the
  calendar live, for the Sunday line in the iMessage digest. The source is that
  Sunday's "M/D Facilities Set Up" event, only posted some weeks; otherwise the
  text is a labelled guess (usually 1st and 3rd Sundays). Custom Notes saved
  from the page's edit mode replace it.
- **`draft_upcoming_events.py`** (`draft_upcoming_events.yml`, daily) — builds a
  copy-paste draft of upcoming events (Outlook `.ics` feed via Gemini, plus
  synthesized weekly "Worship Service" rows) into `event_draft.json`; nothing
  touches the live sheet.
- **`check_disabled_workflows.py`** — iMessages Cameron if any workflow in the
  repo has been auto-disabled by GitHub (state: `disabled_workflows_state.json`).

Team contact info is private: see `Utilities/Scheduling/Event Data/team_contacts.py`. Crew: Cameron, Danny, Jaffe, Kaspar, Marc, Saad.

## RF coordination

`Utilities/Scheduling/RF Coordination/send_rf_coordination.py`
(`rf_coordination.yml`, Wednesdays 17:00 UTC).

Weekly scan for events near the church (within ~1 mi = coordinate frequencies,
~1.6 mi = worth a look) that could cause wireless-mic / IEM interference —
Lafayette Park is one block away. Pulls LA City's public event feed, geocodes
venues (cached in `geocode_cache.json`), projects annually-recurring events
forward, and emails a digest. State/data in `all_la_events.json`,
`public_events.json`.

## Server health monitoring

`Utilities/dashboard/` — see `Utilities/dashboard/SERVER_HEALTH.md`.

Monitors the four Node servers on the church's **Studio Mini** Mac (QR/URL
server :3000, Vertical Stream / ATEM :4200,
[Content Display](https://github.com/cju-media/content-display) control :1031,
YouTube OSC :3671).

- **`check_server_health.py`** (`server_health.yml`, self-hosted, every 10 min)
  — polls each URL in `servers.json`, publishes status to a secret Gist,
  emails on up↔down transitions (after 2 consecutive fails). State:
  `server_status_state.json`. GitHub's `schedule:` trigger drops most of
  this workflow's firings (~1 in 18, measured), so a `launchd` timer on
  Studio Mini (`server-health` in `org.fccla.workflow-schedule`, see
  `Utilities/Scheduling/launchd/`) dispatches it on a real clock instead.
- **`check_health_freshness.py`** (`server_health_watchdog.yml`, GitHub-hosted,
  every 30 min) — reads the Gist and emails once if the poller has gone silent
  >40 min (catches a fully-down Studio Mini). State: `health_watchdog_state.json`.
- The dashboard reads the same Gist (URL in `server-health-config.json`) for
  its status cards.

## RTMP display watchdog (Raspberry Pi fleet)

`Utilities/RTMP Display Watchdog/` — see its `README.md`. The lobby/narthex
video displays (`hallway-display`, `narthex-display`) are Raspberry Pis driven
by **[Content Display](https://github.com/cju-media/content-display)** — that
project sources the on-screen content and publishes the RTMP feed
(`rtmp://192.168.112.33/live/content-display`) plus the control server on
`studio-mini:1031` that the [server health monitor](#server-health-monitoring)
polls. Each Pi pulls that feed with VLC rendered straight to the DRM
framebuffer as `content-display.service`. This directory is the client-side
half of an auto-recovery + notification system layered on top of those Pis.

- **`vlc-watchdog.py`** (systemd timer, every 60s) — checks four independent
  liveness signals (VLC playback clock, process CPU delta, DRM plane
  framebuffer id, and actual hashed pixel content via the `read-plane-hash.c`
  helper built against libdrm). On a stuck signal it force-restarts
  `content-display.service`; only a *failed* recovery fires a
  `repository_dispatch` → iMessage. Local log:
  `/var/log/vlc-watchdog-restarts.log`.
- **`soft-reconnect.py`** — gap-free planned stream reconnect via VLC's CLI
  (no service restart, no black screen).
- **`memory-check.sh`** (systemd timer) — read-only memory snapshot logging,
  investigating a leak theory.
- systemd unit files and the `content-display.service` template are included;
  the README has per-Pi deployment steps and documented hardware quirks
  (WiFi roaming / `brcmfmac` kernel bug, masked `getty@tty1`, cursor
  suppression, an ffplay-vs-VLC experiment on hallway).

## Google Drive housekeeping

`Worship Scripts/worship workflows/`.

- **`cleanup_events_folder.py`** (`cleanup_events_folder.yml`, daily) — trashes
  event-ad flyers from the flat `Events_Ads` Drive folder once the event has
  passed. No date metadata exists, so Gemini vision reads the date printed on
  the flyer image; cached per file id in `events_cleanup_date_cache.json`.
  Has year-misread sanity guards (regression-tested) and iMessages a human
  when it needs manual confirmation.
- **`dedupe_events_folder.py`** (`dedupe_events_folder.yml`, manual) — trashes
  byte-identical (same MD5) duplicate flyers, keeping the earliest copy.
  Cleans up after historical overlapping upload runs.
- **`upload_queue_to_drive.py`** (`process_uploads.yml`, on push to
  `Utilities/uploads_queue/**`) — drains the upload dashboard's queue to the
  right Drive folders (thumbnails, sermon recordings), and either creates the
  YouTube stream directly or defers it to `pending_stream/`. Serialized by a
  concurrency gate so a batch upload can't double-send.

## Montage photos

`Utilities/Montage Photos/collect_montage_photos.py`
(`collect_montage_photos.yml`, every 6 hours). Collects photos for the
annual-meeting montage video. It reads each Meetinghouse issue from Constant
Contact's archive API, which goes back years, unlike the ten issues on the
fccla.org page. Gemini looks at each image where it sits in the issue's text,
keeps only real photographs of church life, and picks a category and an
occasion for each. The original file is uploaded to
`<category>/<occasion>/` in the montage Drive folder, named
`<issue date> <description>`.

- **Categories** are the montage folder's top-level folders, read on every
  run. Adding a folder in Drive adds a category. A photo that fits none of
  them goes to `Other`.
- **Subfolders** (`Worship/Easter`, `Gardens/Saturday Workday`) are created
  as needed. Existing ones are shown to Gemini so later photos reuse them.
- **No duplicates.** Images are keyed by a hash of their bytes, so a photo the
  newsletter reruns is neither re-asked nor re-uploaded. Uploads carry the
  hash in Drive `appProperties` as a backstop. The state lives in
  `montage_photos_state.json`.
- **Fixing a misfiled photo:** add it to `montage_refile.json` (Drive id and
  target `Category/Subfolder`) and run `refile_montage_photos.yml`. It makes
  missing folders, trashes subfolders it empties, and updates the state.
  Moving a file by hand in Drive also works; it just leaves the state file
  out of date.
- **Each year:** create the new year's folder, then update
  `DEFAULT_FOLDER_ID` and `DEFAULT_SINCE` in the script. The current values
  are the "2027 Assets" folder and issues from 2026-05-01 onward.
  `montage_folder_reminder.yml` emails and texts Cameron once each July until
  that change is made.

## Display videos

The lobby screens loop the videos in the Display Videos Drive folder
(`1-0rdd-NWDB9Tfv59HqlWYd0O3Y-g117V`) in alphanumeric order.

- **Shuffling:** `Utilities/Display Videos/shuffle_display_videos.py`
  (`shuffle_display_videos.yml`) puts a random code such as `3F` at the
  front of each name, so the codes set the order. Mode `all` reshuffles the
  whole loop. Mode `new` only gives codes to videos that don't have one, so
  they land at random points and nothing else moves.
  - Each file's own name is kept in Drive `appProperties`. A reshuffle swaps
    the code rather than stacking a second one, and a name like
    `3D Tour.mov` keeps its `3D`.
  - Run it by hand for a new order. It also runs daily in `new` mode.
  - Similar clips are kept apart. Clips are grouped by name without the
    number or "night" (`rose3`, `nightRose2`), each group is spaced evenly
    around the loop, and the order with the fewest same-group neighbours
    wins, counting the last-to-first wrap. `new` places each arrival at a
    free code whose neighbours aren't from its group.
- **Uploading:** the upload dashboard's Display Videos zone can't reach
  Drive itself, since the Drive credentials are Actions secrets. Instead it
  commits each batch to its own short-lived `video-upload/<timestamp>`
  branch, never `main`, so videos don't stay in the history every clone
  downloads.
  - GitHub's API rejects large blobs (a 57 MB video came back "too large"),
    so each video goes up in 10 MB parts plus a `manifest.json` with its
    size and SHA-256.
  - `upload_display_videos.py` (`upload_display_videos.yml`, on push to
    `video-upload/**`, plus a daily sweep) rebuilds and verifies each video,
    uploads it (skipping one already in the folder byte-for-byte), shuffles
    it in with mode `new`, and deletes the branch. A branch that fails is
    kept for the next run.
  - The five path-filtered push workflows ignore `video-upload/**` and `sermon-upload/**`.

## Video migration

`Utilities/Video Migration/migrate_videos.py` (`video_migration.yml`, Mondays
9:00am Pacific). Cuts the sermon out of the livestream's audio, renders it over
a still image and uploads it to YouTube (into the sermon playlist, in its place by service
date: `sermon_playlist.py`; keep that playlist's sorting on Manual in YouTube Studio; `tidy_sermon_playlist.yml` puts the whole of it in order). Writes the
`last_upload.json` breadcrumb on a successful upload; anything that stops the
upload dispatches `video_migration_upload_skipped` → iMessage.

**Is it really the sermon?** The cut comes from the timestamps in the stream's YouTube
description, else `timings.txt`. Before it is rendered, Gemini listens to it
(`sermon_audio.confirm_cut`). If most of it isn't preaching, or it starts or stops in the
wrong place, the whole service is listened to and that cut is used instead. A video found by
listening, or one that is still in doubt, is uploaded as **private** with a text to check it.
If Gemini can't be reached, the timestamps are used and the text says it wasn't checked.
The sermon backlog uses the same check.

**Where the sound comes from.** First a recording someone uploaded for that Sunday (below), then the
sanctuary ATEM's own recording from the NAS, and only then YouTube.
- Mondays at 7:30am `fetch_nas_service.py` copies the sound from
  `NAS Nightly Upload/Sunday Service Archive` to `~/Movies/Sunday Service Sound` on Studio Mini (the last
  4 services are kept). It has its own timer there, `org.fccla.nas-service-sound`, because macOS asks for
  permission again whenever the GitHub runner updates, and a job can't answer.
- The timestamps count from the start of the YouTube video, and the recording starts at another moment each
  week. `nas_recording.py` moves them by the difference between the two start times, read from the recording's timecode
  (right to a tenth of a second on seven past services). A dropout in the stream still moves it some seconds, so Gemini then listens for the preacher's first and last words and the cut is moved there, if they are
  within a minute of the timestamps. Further off, or if it can't listen, the video is private with a text.
  The times on YouTube and the website are never changed.
- If the recording is missing, silent, interrupted or doesn't cover the sermon, YouTube is used and the text says why.

**When YouTube refuses the audio download** (a sign-in check or a 403), the text
says the stream needs uploading and links to it in YouTube Studio and to the
upload dashboard's **Sermon Recording** zone, already set to that service.
- Drop in the full, untrimmed video from Studio (menu > Download). The page
  copies out just the audio (`Utilities/uploads/extract-audio.js`) and sends it
  on a `sermon-upload/<timestamp>` branch, in parts like Display Videos.
- The push starts `video_migration.yml`. `receive_sermon_recording.py` saves the
  audio as `Sermon Recording <date>.m4a` in that Sunday's Drive folder and
  deletes the branch, then the migration runs with it.
- A recording in the Drive folder is always used instead of YouTube, so a plain
  re-run needs no second upload. Uploading again replaces it.
- It must match the stream's length within 10 seconds, because the sermon times
  count from the start of the stream. If not, nothing is published and you get a text.
- **Test only** in the zone uploads a private `[TEST]` copy.

## Title graphics (Illustrator)

`fccla/` holds the weekly Service Title / Sermon Title graphics. `fccla/UpdateWeek.jsx`, run
in Illustrator, updates last week's `.ai` files (photo, text, panel color) from a small
`week-data.txt`. Normally it runs by itself. An OW uploaded on the dashboard (`ow_uploaded`) also
starts `title_graphics.yml` on Studio Mini (`fccla/auto_build.py`), which:
- reads the PDF and has Gemini check the fields;
- builds one version per suggested panel color;
- texts Cameron a link to `Utilities/title-graphics/`.

Each OW is a service with its own options and pick: Christmas Eve's timed OWs
(`12.24.26 5:30pm OW.pdf`) get their own folders (`12-24-26 530pm`) and only the Worship Service
graphic, its header and times set to that service, sent to Drive with its time as soon as it's
picked (see `fccla/README.md`).

Picking one there (`title_graphics_pick`) copies it into the iCloud week folder and queues both
JPGs through `Utilities/uploads_queue/` like a dashboard thumbnail upload, so the Worship
Service one creates the livestream. "Use, don't send to Drive" copies it into iCloud only, to be
edited and uploaded on the dashboard. Every pick and every dashboard Worship Service / Sermon
Series thumbnail replaces that Sunday's thumbnail in Drive and on the stream instead of adding
a second one (`upload_queue_to_drive.py`'s `{"replace": true}` sidecar). Graphics in iCloud
made or edited by hand are only replaced on request. The by-hand route (Gemini CLI + `fccla/GEMINI.md`) uses the same
script from the iCloud "Worship and Sermon Series/Scripts" folder. Details, setup and tests are
in `fccla/README.md`.

## GitHub Actions workflows

All under `.github/workflows/`. Most also expose `workflow_dispatch` with a
`dry_run` input.

| Workflow | Schedule / trigger | Runner |
| -------- | ------------------ | ------ |
| `worship_scripts_checker.yml` | hourly | ubuntu |
| `youtube_description.yml` | after *Check Worship Scripts* | ubuntu |
| `update_youtube_stream.yml` | after *Generate YouTube Description*; push to `timings.txt` | ubuntu |
| `create_pending_youtube_stream.yml` | after *Generate YouTube Description* | ubuntu |
| `ow_spelling.yml` | `ow_proofread` dispatch (OW uploaded on the dashboard); manual | ubuntu |
| `service_titles_checker.yml` | hourly (plus every 30 min from Studio Mini's launchd timer, `service-titles`); `ow_uploaded` dispatch | ubuntu |
| `sync_service_titles.yml` | push to `service-titles/**` | ubuntu |
| `sermon_series.yml` | push to `sermon-title.txt` / `sermon-minister.txt` | ubuntu |
| `backfill_sermon_series_link.yml` | `youtube_stream_created` dispatch | ubuntu |
| `archive_service_files.yml` | Mon 05:00 UTC | ubuntu |
| `push_coffee_hour.yml` | After each `Check Worship Scripts` run; Fri 16:23 and 19:23 UTC; Sun 14:07-17:37 UTC (~7-10:30am PT), every 30 min | self-hosted macOS |
| `schedule_notifications.yml` | hourly | ubuntu |
| `imessage_notifications.yml` | hourly; many `repository_dispatch` types | self-hosted macOS |
| `mark_past_sheet_events.yml` | daily 09:00 UTC | ubuntu |
| `sync_calendar_notes.yml` | daily 09:30 UTC | ubuntu |
| `sync_tech_links.yml` | hourly | ubuntu |
| `sync_food_at_first.yml` | every 3 hours | ubuntu |
| `draft_upcoming_events.yml` | daily 09:45 UTC | ubuntu |
| `cleanup_events_folder.yml` | daily 09:15 UTC | ubuntu |
| `dedupe_events_folder.yml` | manual | ubuntu |
| `process_uploads.yml` | push to `Utilities/uploads_queue/**` | ubuntu |
| `rf_coordination.yml` | Wed 17:00 UTC | ubuntu |
| `video_migration.yml` | Mon 9:00am Pacific from Studio Mini's launchd timer (`sermon-video`); Mon 17:00 UTC cron as a backstop; push to `sermon-upload/**` | self-hosted macOS |
| `collect_montage_photos.yml` | every 6 hours | ubuntu |
| `montage_folder_reminder.yml` | daily in July (sends once a year) | ubuntu |
| `refile_montage_photos.yml` | manual | ubuntu |
| `shuffle_display_videos.yml` | manual; daily (`new` mode) | ubuntu |
| `upload_display_videos.yml` | push to `video-upload/**`; daily sweep | ubuntu |
| `server_health.yml` | every 10 min | self-hosted macOS |
| `server_health_watchdog.yml` | every 30 min | ubuntu |
| `pages_deployment.yml` | push to `main`; after *Check Worship Scripts* | ubuntu |
| `test_sermon_series_logic.yml` | push / PR touching the tested scripts | ubuntu |
| `test_worship_scripts.yml` | manual | ubuntu |

The live state of all of these (last run, next run, dependency graph) is
visible on `Utilities/dashboard/workflows.html`.

## Workflow architecture

How the GitHub Actions workflows feed each other, split into one diagram per
area so each stays readable. Solid arrows are data or trigger flow; dashed
arrows are one workflow running another's script inline. The same graph, all
on one canvas with hover descriptions, last-run status and zoom, is on
`Utilities/dashboard/workflows.html`. Every `imessage_notifications` box below
is the same workflow, repeated where a diagram sends it an alert.

### Overview

```mermaid
graph LR
    OW(["cju-media/OW<br/>Order of Worship PDF"]) --> SUN["Sunday content pipeline"]
    DRV(["Drive worship docs"]) --> SUN
    UP(["/uploads page"]) --> LIVE["Uploads &amp; livestream"]
    SUN --> LIVE
    SUN --> YT(["YouTube"])
    LIVE --> YT
    LIVE --> CARDS["Campus screen cards"]
    SHEET(["Team Schedule sheet"]) --> CREW["Crew scheduling"]
    SHEET --> EVT["Sheet &amp; event draft"]
    CAL(["Outlook calendar"]) --> EVT
    WEB(["fccla.org + newsletter"]) --> CARDS
    CREW --> IM["imessage_notifications"]
    SUN --> IM
    LIVE --> IM
    CARDS --> IM
    EVT --> IM
    MIG["Video migration"] --> YT
    MIG --> IM
    MON["Server health"] --> IM
    MONT["Montage photos"] --> IM
    VID["Display videos"]
    classDef sec fill:#eef,stroke:#557
    class SUN,LIVE,CARDS,CREW,EVT,MIG,MON,MONT,VID,IM sec
```

### Sunday content pipeline

Order of Worship and worship docs become service titles, scripts, the YouTube description and the Drive copies.

```mermaid
graph TD
S1(["cju-media/OW<br/>OW PDF + index.json"])
    S2(["Drive worship docs"])
    C1[service_titles_checker]
    T1[("service-titles/*.txt")]
    C2[sync_service_titles]
    G4[sermon_series]
    A1[worship_scripts_checker]
    T2[("worship_scripts.json +<br/>service-scripts/*.pdf")]
    B2[pages_deployment]
    B1[youtube_description]
    T3[("Description.txt +<br/>chapters.txt")]
    F1[update_youtube_stream]
    F2[Push to timings.txt]
    J1[archive_service_files]
    K4[push_coffee_hour]
    D1{drive_upload_complete}
    E1[imessage_notifications]
    EXT1([YouTube Data API])
    EXT2([Drive sync targets])
    EXT5([Content Display<br/>control server])
    S1 -->|Fetch OW PDF| C1
    C1 -->|Gemini extracts titles| T1
    T1 -->|Uploads| EXT2
    C1 -->|Success| D1
    T1 -->|Manual edit push| C2
    C2 -->|Re-syncs| EXT2
    C2 -->|Success| D1
    T1 -->|Sermon files only| G4
    G4 -->|Looks up stream link| EXT1
    G4 -->|Uploads Sermon-Series file| EXT2
    D1 -->|Triggers| E1
    S2 -->|Fetch service doc| A1
    A1 -->|Gemini: mic assignments| T2
    A1 -->|workflow_run| B2
    A1 -->|workflow_run| B1
    A1 -->|"workflow_run + Sunday backstop"| K4
    K4 -->|"POST /api/coffee-hour"| EXT5
    S1 -->|index.json + SHA gate| B1
    T1 -->|Reads titles| B1
    T2 -->|Reads date map| B1
    B1 --> T3
    B1 -->|Completes| F1
    F2 -->|Triggers| F1
    T3 -->|Reads| F1
    F1 -->|Updates live description| EXT1
    T3 -->|Weekly snapshot| J1
    class C1,C2,G4,A1,B2,B1,F1,F2,J1,K4,E1 wf
    class S1,S2,EXT1,EXT2,EXT5 ext
    classDef wf fill:#fae7e7,stroke:#d93f3f,stroke-width:1.5px
    classDef ext fill:#fff,stroke:#888,stroke-dasharray:4 3
    linkStyle default stroke:#d93f3f,stroke-width:2px
```

### Uploads, title graphics & livestream creation

The /uploads page and the title-graphics picker queue files; the workflows file them in Drive and create the YouTube broadcast.

```mermaid
graph TD
S3(["/uploads page<br/>uploads_queue/"])
    H1[process_uploads]
    TG1[title_graphics]
    C1[service_titles_checker]
    B1[youtube_description]
    K1[create_pending_youtube_stream]
    K2[backfill_sermon_series_link]
    K3[push_sermon_description]
    R1[renumber_rotation]
    D2{youtube_stream_created}
    E1[imessage_notifications]
    E2[imessage_notifications]
    T5[("last_upload.json")]
    EXT1([YouTube Data API])
    EXT2([Drive sync targets])
    EXT3([Drive Events_Ads folder])
    S3 --> H1
    S3 -->|ow_proofread| SP1[ow_spelling]
    SP1 -->|ow_uploaded| TG1
    SP1 -->|ow_uploaded| C1
    SP1 -->|Texts corrections| E2
    TG1 -->|"title_graphics_pick: queues JPGs"| H1
    TG1 -->|Texts picker link| E2
    H1 -->|Uploads thumbnail| EXT2
    H1 -->|Creates broadcast, sets thumbnail| EXT1
    H1 -.->|"Titles missing: runs script inline"| C1
    H1 -.->|"Titles missing: runs script inline"| B1
    H1 -.->|"Defers stream to pending_stream/"| K1
    B1 -->|workflow_run| K1
    C1 -->|workflow_run| K1
    K1 -->|Creates broadcast| EXT1
    K1 -->|Fires| D2
    H1 -->|Fires| D2
    D2 -->|Triggers| E1
    D2 -->|Triggers| K2
    K2 -->|Replaces YOUTUBE SERVICE LINK| EXT2
    T5 -->|Video id by date| K3
    K3 -->|Pushes corrected description| EXT1
    H1 -->|workflow_run| R1
    R1 -->|Renames into order| EXT3
    class H1,TG1,C1,B1,K1,K2,K3,R1,E1,E2 wf
    class S3,EXT1,EXT2,EXT3,T5 ext
    classDef wf fill:#f0e9f8,stroke:#8a4fc9,stroke-width:1.5px
    classDef ext fill:#fff,stroke:#888,stroke-dasharray:4 3
    linkStyle default stroke:#8a4fc9,stroke-width:2px
```

### Crew scheduling & notifications

The Team Schedule sheet drives emails, iMessages, the weekly RF scan and the public-events check.

```mermaid
graph LR
S4(["Google Sheet<br/>Team Schedule"])
    S5(["LA Open Data API<br/>Public Events"])
    G1[schedule_notifications]
    E1[imessage_notifications]
    G3[rf_coordination]
    S4 --> G1
    S4 --> E1
    S4 --> G3
    S5 --> G3
    class G1,E1,G3 wf
    class S4,S5 ext
    classDef wf fill:#e3f3ed,stroke:#1a9e6b,stroke-width:1.5px
    classDef ext fill:#fff,stroke:#888,stroke-dasharray:4 3
    linkStyle default stroke:#1a9e6b,stroke-width:2px
```

### Tech Schedule sheet & event draft

Keeps the master sheet tidy and builds the copy-paste draft of upcoming events.

```mermaid
graph TD
S4(["Google Sheet<br/>Team Schedule"])
    S6(["Outlook calendar<br/>ICS feed"])
    M1[mark_past_sheet_events]
    M2[sync_calendar_notes]
    M3[draft_upcoming_events]
    M4[move_draft_to_sheet]
    M5[sync_tech_links]
    T5[("tech_links.json")]
    M6[sync_food_at_first]
    T6[("food_at_first.json")]
    T4[("event_draft.json")]
    E1[imessage_notifications]
    S4 --> M1
    M1 -->|Strikes through past rows| S4
    S6 --> M2
    S4 --> M2
    M2 -->|Column L Event Notes| S4
    M2 -->|calendar_event_added| E1
    S6 --> M3
    M3 --> T4
    T4 -->|"event-draft.html: check out rows"| M4
    M4 -->|Inserts rows in date order| S4
    S4 -->|Tech column links| M5
    M5 --> T5
    S6 -->|"Food@First, TVs, location"| M6
    M6 --> T6
    class M1,M2,M3,M4,M5,M6,E1 wf
    class S4,S6,T4,T5,T6 ext
    classDef wf fill:#edf2e0,stroke:#6d9a00,stroke-width:1.5px
    classDef ext fill:#fff,stroke:#888,stroke-dasharray:4 3
    linkStyle default stroke:#6d9a00,stroke-width:2px
```

### Campus screen cards

The cards and flyers that loop on the campus screens, all landing in the Events_Ads Drive folder.

```mermaid
graph TD
S7(["fccla.org<br/>calendar + newsletter"])
    S9(["Open-Meteo"])
    EXT1([YouTube Data API])
    H1[process_uploads]
    AD1[generate_events_ad]
    AD2[generate_newsletter_ad]
    AD3[generate_service_ad]
    AD4[generate_weather_ad]
    AD5[audit_newsletter_card]
    R1[renumber_rotation]
    N1[cleanup_events_folder]
    N2[dedupe_events_folder]
    E1[imessage_notifications]
    E2[imessage_notifications]
    EXT3([Drive Events_Ads folder])
    S7 --> AD1
    S7 --> AD2
    S9 --> AD4
    EXT1 -->|Next scheduled broadcast| AD3
    AD1 -->|Queued via uploads_queue| H1
    AD2 --> EXT3
    AD3 --> EXT3
    AD4 --> EXT3
    AD2 -->|Published card record| AD5
    AD5 -->|newsletter_card_stale| E1
    H1 -->|workflow_run| R1
    R1 -->|Renames into info/event order| EXT3
    N1 -->|Trashes past flyers| EXT3
    N1 -->|events_folder_* alerts| E2
    N2 -->|Trashes duplicates| EXT3
    class H1,AD1,AD2,AD3,AD4,AD5,R1,N1,N2,E1,E2 wf
    class S7,S9,EXT1,EXT3 ext
    classDef wf fill:#f7e7e5,stroke:#c0392b,stroke-width:1.5px
    classDef ext fill:#fff,stroke:#888,stroke-dasharray:4 3
    linkStyle default stroke:#c0392b,stroke-width:2px
```

### Video migration & monitoring

The Monday VOD upload, and the watchdogs that notice when something has gone quiet.

```mermaid
graph TD
S2(["Drive VOD folder"])
    G2[video_migration]
    T5[("last_upload.json")]
    W3[video_migration_watchdog]
    W1[server_health]
    W2[server_health_watchdog]
    E1[imessage_notifications]
    EXT1([YouTube podcast playlist])
    EXT4([Secret Gist<br/>server status])
    S2 -.-> G2
    G2 -->|Uploads| EXT1
    G2 --> T5
    G2 -->|video_migration_upload_skipped| E1
    W3 -->|Checks Monday run happened| G2
    W1 -->|Publishes status| EXT4
    EXT4 -->|Freshness check| W2
    class G2,W3,W1,W2,E1 wf
    class S2,T5,EXT1,EXT4 ext
    classDef wf fill:#f7e3eb,stroke:#c2185b,stroke-width:1.5px
    classDef ext fill:#fff,stroke:#888,stroke-dasharray:4 3
    linkStyle default stroke:#c2185b,stroke-width:2px
```

### Montage photos & display videos

Annual-meeting montage collection and the lobby display video loop.

```mermaid
graph TD
S8(["Constant Contact<br/>Meetinghouse archive"])
    S10(["video-upload/* branches<br/>from /uploads"])
    P1[collect_montage_photos]
    P2[montage_folder_reminder]
    P3[refile_montage_photos]
    V1[upload_display_videos]
    V2[shuffle_display_videos]
    E1[imessage_notifications]
    EXT6([Drive montage folder])
    EXT7([Drive Display Videos])
    S8 --> P1
    P1 -->|Gemini sorts photos| EXT6
    P3 -->|Refiles from montage_refile.json| EXT6
    P2 -->|montage_folder_reminder| E1
    S10 --> V1
    V1 -->|Verified upload| EXT7
    V1 -->|"Shuffles in (mode new)"| V2
    V2 -->|Random order codes| EXT7
    class P1,P2,P3,V1,V2,E1 wf
    class S8,S10,EXT6,EXT7 ext
    classDef wf fill:#e0f2f0,stroke:#009688,stroke-width:1.5px
    classDef ext fill:#fff,stroke:#888,stroke-dasharray:4 3
    linkStyle default stroke:#009688,stroke-width:2px
```

## Repository layout

```
index.html                     Crew-facing schedule page (GitHub Pages root)
event-draft.html               Renders event_draft.json
event-notes.html               Renders calendar notes
test_mermaid.js                Playwright snippet for debugging the dashboard's Mermaid render

.github/workflows/             ~24 GitHub Actions workflows

Utilities/
  dashboard/                   Dashboard hub, workflows dashboard, server-health poller + watchdog
  uploads/                     Upload dashboard (drag-and-drop weekly assets)
  Scheduling/
    Event Data/                send_weekly_schedule.py + schedule/notification scripts, state JSON
    RF Coordination/           Weekly RF interference scan
  Video Migration/             migrate_videos.py + last_upload.json breadcrumb
  RTMP Display Watchdog/       Raspberry Pi VLC watchdog, systemd units, read-plane-hash.c
  Archives/<date>/             Weekly snapshots of the YouTube text files

Worship Scripts/
  worship-prompt.txt           Gemini prompt for parsing the Order of Worship
  worship_scripts.json         Parsed run-of-show
  service-titles/              Per-attribute .txt files (one section credit each)
  service-scripts/             Run-of-show PDFs
  Sermon-Series/               Generated sermon-series titles + descriptions
  worship workflows/           All the pipeline + Drive-housekeeping scripts (+ unit tests)

fccla/
  UpdateWeek.jsx               Illustrator script: last week's title graphics -> this week's
  prepare_week.py              OW PDF -> cover photo, panel-color picks, week-data.txt
  auto_build.py                The automatic build run by title_graphics.yml on Studio Mini
  title_graphics_state.json    Current options + pick (+ status/ previews) for the picker page
  GEMINI.md                    What Gemini does each week (only writes week-data.txt)
  test/                        End-to-end Illustrator tests against the hand-made 9-27-26 files

Youtube Processing/
  osc_server.js                Live OSC timestamp server + web UI (Node)
  public/index.html            OSC server web UI
  create_youtube_stream.py     Create the Sunday broadcast
  create_pending_stream.py     Finish a deferred broadcast
  generate_youtube_description.py / update_youtube_stream.py
  get_youtube_credentials.py   One-time OAuth token minting
  Description*.txt / chapters.txt / timings.txt / *_state.json
  YOUTUBE_API_SETUP.md
```

Most `*_state.json` / `*_cache.json` / `last_*.json` files are automation
state committed back by the workflows (`chore:` commits); they are the memory
that keeps hourly jobs idempotent and quiet.

## Infrastructure, secrets & external services

**External services**

- **Google Sheets** — master Tech Schedule + Tech Availability sheets (read by
  `index.html` via `gviz`, written by the scheduling scripts via the Sheets
  API).
- **Google Drive** — run-of-show PDFs, thumbnails, sermon recordings, mirrored
  service-title files.
- **Google Gemini** — parsing OWs / run-of-show PDFs, matching calendar events
  to sheet rows, reading dates off flyer images.
- **YouTube Data API v3** — creating broadcasts, updating descriptions,
  managing playlists.
- **Published Outlook calendar** (`.ics` feed on `outlook.office365.com`) —
  event notes and the upcoming-events draft.
- **GitHub Gist** — server-health heartbeat (`7f410b4a9b15c57104f85ce4f6068d81`).
- **[`cju-media/OW`](https://github.com/cju-media/ow)** — separate repo the upload dashboard pushes Orders of
  Worship into.
- **[`cju-media/content-display`](https://github.com/cju-media/content-display)**
  — drives the on-screen content and the RTMP feed the display Pis render; its
  control server is one of the four monitored by the server-health monitor.
- **SMTP** — outgoing email for all notification workflows.

**Runners**

- GitHub-hosted `ubuntu-latest` for most workflows.
- Self-hosted **macOS** runner ("Studio Mini") at the church for anything that
  needs native iMessage (`osascript`), must poll `localhost` media servers, or drives
  Illustrator (the title graphics).
- Raspberry Pi display fleet (`hallway-display`, `narthex-display`) running the
  VLC watchdog via systemd.

**Repository secrets / variables** (configured in GitHub, not in the repo)

`GDRIVE_SERVICE_ACCOUNT_JSON`, `GDRIVE_OAUTH_JSON`, `GDRIVE_API_KEY`,
`GEMINI_API_KEY`, `YOUTUBE_CREDENTIALS_JSON`, `HEARTBEAT_GIST_TOKEN` (classic
PAT, `gist` scope), `PAT` (for cross-workflow `repository_dispatch` and Pages
deploys off `chore:` commits), `SMTP_EMAIL` / `SMTP_PASSWORD` / `SMTP_SERVER` /
`SMTP_PORT`, and optional `HEALTH_ALERT_EMAIL`. Client-side pages read an
optional GitHub PAT from `localStorage.GITHUB_PAT` to lift the API rate limit.

**Python dependencies** (installed per-workflow): `google-api-python-client`,
`google-auth`, `google-auth-oauthlib`, `google-genai`, `python-dateutil`,
`requests`, `pypdf`, `pandas`, `weasyprint`, `pytz`. Root `Utilities/requirements.txt`
covers the PDF-generation subset.

**Node dependencies** (`Youtube Processing/package.json`): `express`,
`socket.io`, `osc`, `googleapis`, `node-fetch`.

## Tests

- `Worship Scripts/worship workflows/test_create_sermon_series.py` — "which
  Sunday is this run about" guard (regression for the 2026-08-30 miss).
- `Worship Scripts/worship workflows/test_cleanup_events_folder.py` — flyer
  date / year-misread sanity checks (regression for the 2026-08-31 bogus
  deletion alerts).
- `Worship Scripts/worship workflows/test_worship_scripts.py` — end-to-end
  worship-script sync check (`test_worship_scripts.yml`, manual).

```bash
cd "Worship Scripts/worship workflows"
python -m unittest test_create_sermon_series test_cleanup_events_folder -v
```

`test_sermon_series_logic.yml` runs the first two on every push / PR that
touches the relevant scripts.
