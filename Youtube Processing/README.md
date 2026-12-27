# YouTube OSC Server (Node.js)

The OSC timestamp server has been rewritten in Node.js for improved reliability and the inclusion of a real-time web UI.

## Local Setup Instructions

If you are running the `osc_server.js` script on your local machine (like your MacBook), you need to install the Node.js packages first.

1. **Install Node.js**: Ensure you have Node installed on your system.
2. **Install Dependencies**: Open your terminal, navigate to this directory, and run `npm install` to download all the necessary modules (like `osc`, `express`, etc.):
   ```bash
   cd "Youtube Processing"
   npm install
   ```
3. **Run the server**: You no longer need to pass environment variables in your terminal. You can simply run:
   ```bash
   node osc_server.js
   ```

## Web UI & Configuration

Once running, the web UI will be accessible at:
[http://localhost:3671](http://localhost:3671)

This UI will show the active stream title, calculate the elapsed time, and show the remaining `chapters.txt` sections waiting to be timestamped by an OSC command.

**Important:** Open the hamburger menu (☰) in the top right corner to set up your configuration. You can configure:
- **OSC Port:** The local UDP port to listen for OSC commands (defaults to 8000).
- **YouTube API Key:** Used to securely read the public title and start time of the active YouTube live stream.
- **GitHub PAT:** Used to push the final timestamps securely to GitHub when the stream concludes.
- **Timing Offset (seconds):** Added to every computed elapsed time to compensate for the fixed lag between placing a timing and it actually appearing in the recorded/broadcast video (encoder + ingest + transcode latency). Defaults to `7`, calibrated empirically -- increase it if timings land too early in the video, decrease (or use a negative value) if they land too late.

These values are saved locally to your machine (`osc_config.json`) and will automatically reload every time you start the server.

## Generating a GitHub PAT
To push the timings file to the repository, you must configure a classic GitHub PAT (Personal Access Token).
1. Go to your GitHub account settings > **Developer settings** > **Personal access tokens** > **Tokens (classic)**.
2. Click **Generate new token (classic)**.
3. Give it a descriptive note (e.g., "YouTube OSC Server").
4. Select an expiration (or set it to 'No expiration').
5. Check the `repo` scope (this grants full control of private repositories, which is required to push files to `tech-schedule`).
6. Generate the token, copy it, and paste it into the "GitHub PAT" field in the server's Configuration modal.

## Adding Timestamps via OSC

The server listens for incoming OSC messages on the port you configured (default `8000`).
To prevent crosstalk with other local OSC integrations, the server **only** responds to the following specific OSC addresses:

- `/timings/forward` : Adds a timestamp to the current item and advances the arrow forward.
- `/timings/back` : Reverts the most recent timestamp and moves the arrow backward.

You can also manually click the "Next Timing" or "Previous Timing" arrows on the Web UI if you missed a cue.

## Auto-Reset and End of Service

To ensure a clean slate every week and prevent accidental testing pushes from overwriting a real service, the server features a weekly automatic reset logic:
- Every **Sunday at 12:00 AM Pacific Time**, the server will automatically drop any sample mode data or manual stream overrides.
- It will then automatically fetch the fresh `chapters.txt` for the upcoming Sunday service from GitHub.

Additionally, the server constantly queries the YouTube API. When it detects that the live stream has ended, it will automatically stop the timer and use your configured GitHub PAT to push the `timings.txt` file back to the repository. Note that pushes to GitHub are only permitted for a stream **scheduled within the last day** (a real service: a Sunday, or Christmas Eve on a weekday) to safeguard the system from testing during the week.

## Sanctuary Monitor ATEM

The server also drives the **Sanctuary Monitor ATEM** (an ATEM Mini, Bonjour name `ATEM-AVA-7c2e0d0cc256.local`, normally `192.168.112.31`). It fades program to input **2 (PROG)** when we go live and back to input **1 (BALC)** when the main ATEM (`192.168.112.23`) stops streaming. What counts as going live depends on the time (Pacific):

- **Sundays 8 AM to 1 PM:** the YouTube stream going live. The ATEM starting to stream doesn't move the monitor. This rides on the same YouTube poll as the timer, so it can lag by up to about a minute.
- **Any other time:** the main ATEM starting to stream, wherever it goes, so events that aren't on our YouTube channel show on the monitor too. This is immediate.

The switch back is always the main ATEM stopping, because YouTube runs behind the room. The main ATEM is only read, never changed.

Both switches are AUTO transitions: the server sets the monitor ATEM's transition to Mix, puts the input in preview and presses AUTO. The fade lasts as long as the rate set on that ATEM. If someone's transition is already running, it waits for that to finish.

It only switches on those starts and ends, so a manual change on the monitor is left alone until the next one. At the edges of the Sunday window:

- **8 AM:** if the ATEM is already streaming but YouTube isn't live yet, the monitor goes back to input 1 until YouTube is.
- **1 PM:** a stream still running stays up until the ATEM stops. An ATEM stream that never went to YouTube is shown from 1 PM.

Losing contact with YouTube or the main ATEM changes nothing by itself. (If the server has never reached the main ATEM, it goes by YouTube ending instead.) If the monitor is unreachable when a switch is due, the switch is sent once it reconnects.

Settings → *Sanctuary Monitor ATEM* shows both connections and which source is being followed, lets you change the addresses, inputs and auto-switch, and has two test buttons. If the monitor's Bonjour name won't resolve, the server uses `atemFallbackIp` from `osc_config.json`. Code: `monitor_rule.js` (when) and `atem_monitor.js` (the ATEMs); tests: `npm test`.

## Description Updates Are Applied Exactly Once

`update_youtube_stream.py` also runs on an hourly chain (via "Generate YouTube Description"), not just when `timings.txt` is pushed. To keep that hourly poll from clobbering a manual fix made directly on YouTube (e.g. correcting a mistimed chapter in the description), the script records the hash of each generated description it actually applies to a stream in `description_push_state.json`. Once a given piece of generated content has been applied, later runs leave the live description alone -- even if it now differs from the generated version -- until the underlying content changes again (a fresh `timings.txt` push, an updated `Description.txt`, etc.), at which point it's cleared to update once more.

## Timestamps Are Checked After Each Service

`check_timestamps.py` (workflow "Check Service Timestamps", 6:30 AM and 8 PM daily) looks at each service once, after YouTube has captioned it, and corrects the chapter times that are off in the live description and the saved `timings.txt`:

- Welcome, prayers, readings, sermon and the like follow the captions: moved when 5 seconds or more off.
- Music is moved only when its time is provably out of place (pressed during another item, or together with one), because soft starts and pauses inside a piece look like beginnings.
- Every time must be backed by words in the captions or a quiet gap in the recording. Anything else is left alone, and a text says so if it looks wrong.
- It uses one text-only Gemini request per service. `timestamp_check_state.json` records what was changed. To see what it would do to any stream in the playlist, run the workflow with its `video_id` and `dry_run`.

## Backup: Timestamps From the Audio Alone

When nobody could press the times (another room, no lower thirds), run the workflow "Timestamps From Audio" with the service's date once YouTube has captioned the stream. It prints every item with a time and marks `CHECK` on any that neither the captions' words nor a quiet gap backs up. Nothing changes on YouTube unless `publish` is ticked, and even then not if the description already has times or more than a third of the items need checking.

- It measures the recording's volume first. No sound for more than a quarter of the service stops it, with a text to the tech team; a shorter loss is listed with its times. It runs after the service, so it can't warn anyone during it.
- When YouTube refuses Studio Mini's download, the captions come through the YouTube API (250 of the day's 10,000 units, so not during a service). There is no volume to measure then, and most music can't be placed.
- With `listen` ticked, a refused download makes Gemini listen through the YouTube link instead, twice for each item. That places music much better and costs up to about a dollar. If the two listens mostly disagree, it takes the sound as missing.
- No captions, or Gemini refusing (its monthly spending cap): it says so and changes nothing. In the second case it prints the timed words and quiet gaps, to match by hand.
- Back-to-back prelude pieces have no words to go by, only the pauses between them. They are all marked `CHECK` unless those pauses are clearly longer than any inside a piece, and then `publish` usually refuses. Once someone has checked the list, save it as `Youtube Processing/timings.txt` on `main` the same day, as the booth does.

## Several Services on One Day (Christmas Eve)

Every OW gets its own generated folder, `Worship Scripts/services/<key>/` (title files, `Description.txt`, `chapters.txt`, and the `timings.txt` pushed after its stream), keyed by date, plus time when the OW's name has one: `2026-12-27` for a Sunday, `2026-12-24_1730` for `12.24.26 5:30pm OW.pdf`. OWs are processed as soon as they're uploaded, up to 30 days ahead, so all of Christmas Eve's and the Sunday after's can go up early. See `Worship Scripts/worship workflows/service_keys.py`.

- **Naming:** `12.24.26 5:30pm OW.pdf`, `12.24.26 8pm OW.pdf`, `12.24.26 11pm OW.pdf` (`530pm`, `_` separators, Draft/Final all work). The program link becomes `fccla.org/ows/12-24-26-530pm`.
- **Thumbnails:** drop each one on the dashboard. The livestream settings list the upcoming services and pre-select the next one without a thumbnail; left untouched, the uploader works out the service itself from the filename (`..._12-24-26_530pm.jpg`), else by having Gemini read the date, time and name on the image, and holds the thumbnail and sends a text if it can't tell. Pick a service in the settings to skip the check. Each service gets its own Drive folder (`12-24-2026 5:30pm`) and its own stream, created as soon as its OW has been processed.
- **Live set:** `service-titles/`, `Description.txt` and `chapters.txt` hold the next service, switching an hour before the next one starts (or 3 hours after the last one started), never mid-stream. On Christmas Eve that's 5:30 → 8pm at 7pm → 11pm at 10pm → the Sunday at 2am.
- **Chapter order:** `chapters.txt` follows `DescriptionTemplate.txt`'s order. When a service runs differently, put its list in `services/<key>/chapters-fixed.txt` (first line blank, then Announcements): it is used as is, and has to be edited by hand if the OW changes. Keep one line per "Timing Forward" slide in the ProPresenter deck, in the same order.
- **Timings:** each push is filed under the stream that ended most recently, so the server works the same on any day a service streams; it follows the soonest upcoming stream and stays on one that just ended until its timings are pushed.

## Unlisted Streams Released Later

A stream can be made by hand, unlisted and kept off the worship playlist, and
made public later. `.github/workflows/release_unlisted_stream.yml` runs
`release_unlisted_stream.py`: it finds the stream by its exact title and
scheduled start (so the unlisted link never goes in this public repo), makes it
public and adds it to the playlist. The start may be off by up to
`RELEASE_WINDOW` minutes, so one moved by hand is still found. Running it again
changes nothing. Titles, times and the release time come from
`Utilities/Christmas Eve/plan.json` (see the README there).

A service marked `unlisted` in the plan is never released, like the 5pm
children's service in 2026; its Watch Service link on the OW page comes from
`manual_streams.json` in cju-media/OW.
