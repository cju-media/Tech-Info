# launchd timers for the screen cards (and the server-health poller)

GitHub's `schedule:` trigger is best effort, and on this repo it is not close
to reliable. Measured over 46 hours on 2026-09-20, two workflows each asking
for an hourly run got **about one in four** — an average gap of 3.7 hours and
a worst gap of 6.1.

That is survivable for the weather card. It is not survivable for the service
card: on 2026-09-20 every scheduled run between 09:52 and 11:07 was dropped,
so the card sat on *"Upcoming Service — Today at 10:30 AM"* for 37 minutes of
the service it was advertising.

Adding more cron entries doesn't help, because the scheduler isn't running
late, it's dropping runs. The fix is a clock that doesn't: `launchd` on the
self-hosted Mac, firing a `workflow_dispatch`. The job still runs on GitHub's
runners where the API keys live — this only pulls the trigger.

A second benefit: launchd schedules in **local time**, so "10:27" means 10:27
in Los Angeles year round. The cron entries had to list both `17:xx` and
`18:xx` UTC to hit the same moment either side of daylight saving.

## What's here

One timer, `org.fccla.workflow-schedule`, starts all of these. It runs `run_schedule.py`, which reads
the times in `schedule.json` and calls `dispatch_workflow.py`. (Until 2027-01-01 each had its own plist.)

| Job | Workflow | Fires |
| --- | --- | --- |
| `service-card` | `generate_service_ad.yml` | hourly `:27`, plus Sun 10:42 / 10:57 / 11:12 |
| `weather-card` | `generate_weather_ad.yml` | hourly `:37` |
| `rotation` | `renumber_rotation.yml` | every 15 min |
| `events-card` | `generate_events_ad.yml` | hourly `:47` |
| `server-health` | `server_health.yml` | every 10 min (`:04 :14 :24 :34 :44 :54`) |
| `service-titles` | `service_titles_checker.yml` | every 30 min (`:02 :32`) — moves the live titles/chapters/streams on to the next service; Christmas Eve switches at 7pm and 10pm |
| `sermon-video` | `video_migration.yml` | Mon 9:00am — the sermon upload to YouTube |
| `check-timestamps` | `check_timestamps.yml` | daily 6:30am and 8:00pm — corrects the chapter times of a service that just ended |
| `reminders` | `imessage_notifications.yml` | 7:08, 8:38, 10:08am, 2:08, 3:08, 5:08, 8:08, 9:38pm — the team's reminder texts |
| `schedule-emails` | `schedule_notifications.yml` | 5:21am to 9:21pm, 7 times a day — the team's schedule emails |
| `check-failures` | `check_failures.yml` | hourly `:52` — texts if an automation keeps failing |
| `failure-digest` | `failure_digest.yml` | daily 7:05am — emails what failed since the last digest, grouped by cause |
| `stream-key` | `check_stream_key.yml` | Sun 8:00am — texts if the ATEM has the wrong stream key |

Each job writes its own `~/Library/Logs/fccla-JOB.log`; `fccla-workflow-schedule.log` lists every start.
On the Mac the scripts sit in `~/workflow-schedule`, not in this clone: macOS now and then refused a
timer the script in `~/Documents`, about 70 starts in 32,000.

**To change a time**, edit `schedule.json`, remake the plist, and install it from GitHub (below) once merged:

```bash
python3 run_schedule.py plist > org.fccla.workflow-schedule.plist
python3 run_schedule.py due "2027-01-03 10:42"   # what starts at that minute
```

One is different: `org.fccla.nas-service-sound` (Mon 7:30am) starts no workflow. It runs
`Utilities/Video Migration/fetch_nas_service.py`, which copies the sound of Sunday's recording
from the NAS for the sermon video. Install: copy that script to `~/nas-service-sound/` on Studio
Mini, then the plist as below. Try it with `launchctl start org.fccla.nas-service-sound`; its log is
`~/Library/Logs/fccla-nas-service-sound.log`.

## Install from GitHub

`install_launchd_agent.yml` (Actions → *Install launchd Agent (Studio Mini)*)
installs one of these on the self-hosted Mac by its label, without going to
it, and with *test_run* fires it once and shows its log.

Christmas Eve's timers are made from its plan: see `Utilities/Christmas Eve/README.md`.

## Install (on the self-hosted Mac)

1. **Give it a token.** Any token that can dispatch workflows on this repo —
   a fine-grained PAT with *Actions: read and write* is enough.

   ```bash
   mkdir -p ~/.config/fccla
   printf '%s' 'ghp_yourtokenhere' > ~/.config/fccla/dispatch-token
   chmod 600 ~/.config/fccla/dispatch-token
   ```

2. **Install and load it** from this folder:

   ```bash
   mkdir -p ~/workflow-schedule
   cp run_schedule.py dispatch_workflow.py schedule.json ~/workflow-schedule/
   cp org.fccla.workflow-schedule.plist ~/Library/LaunchAgents/
   launchctl unload ~/Library/LaunchAgents/org.fccla.workflow-schedule.plist 2>/dev/null
   launchctl load ~/Library/LaunchAgents/org.fccla.workflow-schedule.plist
   ```

3. **Prove it works** at the next start (`server-health`, every 10 minutes):

   ```bash
   tail -3 ~/Library/Logs/fccla-workflow-schedule.log ~/Library/Logs/fccla-server-health.log
   ```

   You want a line like
   `2026-09-20 11:04:08 PDT  dispatched server_health.yml (main)`,
   and a new run at
   <https://github.com/cju-media/Tech-Info/actions/workflows/server_health.yml>.

## Schedule

| When | Why |
| --- | --- |
| Every hour at `:27` | Keeps the card current the rest of the week. |
| Sunday 10:42, 10:57, 11:12 | The service. The hourly `:27` is the first attempt; these follow so one failure isn't a dead card. |

Dispatching more often than strictly needed costs nothing — a run whose
render is byte identical skips the Drive write entirely.

## What GitHub was actually delivering

Measured 2026-09-20:

| Workflow | Asks for | Was getting |
| --- | --- | --- |
| `generate_service_ad.yml` | hourly | ~1 in 4 (avg gap 3.8h, worst 6.1h) |
| `generate_weather_ad.yml` | hourly | ~1 in 4 (avg gap 3.6h, worst 5.0h) |
| `renumber_rotation.yml` | every 15 min | ~1 in 14 (gaps of 3.3h and 4.4h) |
| `generate_events_ad.yml` | daily 08:45 UTC | arrived, ~4h late |
| `server_health.yml` | every 10 min | ~1 in 18 (avg gap 3.1h, worst 4.7h) |

The events card has since been moved to hourly, so that gap now applies to
the "new event on the calendar" text as well as the card itself.

`server_health.yml` is the odd one out here: it already ran on this same
self-hosted Mac (it has to, to reach `localhost:3000/4200/1031/3671`), and
every run that fired succeeded. Measured over the 44 hours ending
2026-09-20T19:15Z via `gh run list`, it got 15 of the ~264 runs it asked
for. The dashboard marks a server STALE after 12 minutes
(`dashboardStaleMinutes` in `server-health-config.json`) against a 10-minute
ask, so it read as stale almost the entire time — not because Studio Mini or
the network were down, but because GitHub's scheduler wasn't firing the job.

The rotation was hit hardest by a wide margin: 96 requested runs a day,
about seven delivered. That gap is how long a newly uploaded flyer sat at
the back of the lap instead of in its slot.

Leave the `schedule:` blocks in the workflows as they are. They cost nothing
when they do fire and are a useful backstop if the Mac is off.

## Minutes in use

The jobs that run most often each sit on their own minute, so they don't fire together:

| Minute | Job |
| --- | --- |
| `:00` (Mon 9am only) | sermon video |
| `:11` `:26` `:41` `:56` | rotation |
| `:27` | service card |
| `:37` | weather card |
| `:47` | events card |
| `:02` `:32` | service titles |
| `:52` | check failures |
| `:04` `:14` `:24` `:34` `:44` `:54` | server health |

The events card is hourly rather than daily because it also sends the "new
event on the calendar" text, and daily meant that text could be a day behind.
An unchanged calendar skips the Gemini call, the Drive write and the state
commit, so an idle hourly run is one scrape and a fingerprint comparison.

The **newsletter card has no timer here on purpose.** It runs on GitHub's
hourly cron at `:53` and nothing else. Its content changes twice: when a new
issue goes out on Thursday, and at midnight, when an item whose date has
passed drops off. Neither is tied to a minute the way the Sunday service is,
and at roughly a one-in-four delivery rate an hourly cron still lands about
six runs a day. Add a timer for it here only if the card is seen carrying a
stale item into a second day.

## Caveats

- A **LaunchAgent** runs only while that user is logged in. The Mac already
  stays logged in for the Actions runner, so this is the same assumption the
  runner makes. If that ever stops being true, this belongs in
  `/Library/LaunchDaemons` instead.
- If the Mac is asleep at the scheduled moment, launchd runs the job once
  when it wakes rather than skipping it.
