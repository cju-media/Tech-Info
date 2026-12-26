# Christmas Eve

Several services on one evening need things an ordinary Sunday doesn't. All of it is
run from one file, [`plan.json`](plan.json). For a new year, change its dates, times,
titles and names; no code. [`plan-2026.json`](plan-2026.json) is what ran in 2026.

| What | When | Where it runs |
|---|---|---|
| Release the unlisted streams (public, in the worship playlist) | the Sunday before, 5 PM | GitHub |
| Keep the live or next service on fccla.org/live | noon to 2 AM | GitHub |
| ATEM recording name and stream key | `set_booth_at` of each service; the usual key again at noon on the 25th | Studio Mini |
| Chapter list on the timestamp server | `set_booth_at` of the 2nd and 3rd service | Studio Mini |
| Tower lights | the `tower` list | Studio Mini |
| Sermon videos | 3 AM to noon on the 25th | Studio Mini, through GitHub |
| Copy the recordings to the NAS | from 2 AM on the 25th | Studio Mini, started by hand |

Titles, programs, thumbnails, streams and descriptions follow each service's OW by
themselves (see *Several Services on One Day* in `Youtube Processing/README.md`), and
`check_timestamps.py` corrects the chapter times afterwards.

## 2027: what to do, and when

December 24, 2027 is a **Friday**; the Sunday before is December 19.

**By December 1**
- [ ] Confirm the service times, titles and who is preaching. Put them in `plan.json`.
- [ ] In YouTube Studio, make the streams that are to stay unlisted for now, each with its own stream key.
- [ ] Companion: from Advent (November 28) the evening color is Purple. "Lights On" (Purple) was
      switched off, not deleted, in December 2026; White and Green have triggers of their own.

**By December 17**
- [ ] Upload every OW, including the one for Sunday the 26th.
- [ ] Put the unlisted children's stream's ID in `video_id` once its link is public on the OW page,
      and its window in cju-media/FCCLA-Youtube-Checker's `XMAS_WINDOWS` secret.
- [ ] Give each sermon video its `title`. `chapter` is a pattern for the line in that service's
      `chapters.txt` that holds the sermon. Remove `"sermon"` from a service that gets no video.
- [ ] On Studio Mini, put the stream keys in `~/.config/fccla/christmas-eve-keys.json`. **Never in this
      public repository.**

      {"5pm": "", "8pm": "", "11pm": "", "usual": "the ordinary Service Stream Key"}

- [ ] In Companion, block the light triggers on the 24th and 25th, or they will fight the `tower` list.
- [ ] Set `"ready": true`, push to main, then on Studio Mini:

      git clone --depth 1 https://github.com/cju-media/Tech-Info ~/xmas-setup
      cd ~/xmas-setup/"Utilities/Christmas Eve"
      python3 xmas.py check
      python3 xmas.py install

  `check` prints the whole evening as a timeline and lists what is missing. `install` refuses
  until nothing is.

**December 23**
- [ ] Reboot nothing, update nothing. Free space on the ATEM drive and the NAS: 2026 took 78 files.
- [ ] Look at the evening's streams in YouTube Studio: the right key on each.
- [ ] Before each service, open the timestamp server and compare its list with the program.

**December 24, before you leave**
- [ ] In Terminal on Studio Mini, and leave the window open:

      cd ~/Library/Scripts/ChristmasEve && python3 copy_to_nas.py --wait

**December 26**
- [ ] `python3 xmas.py uninstall`: removes the timers, the copied scripts and the stream keys.
- [ ] Save `plan.json` as `plan-2027.json`, set `"ready": false` and move the dates on a year.
- [ ] Turn the Companion triggers back on. Set the ATEM's recording name.

## What 2026 taught us

- **Leave YouTube alone around the release.** On December 20 the channel's daily API limit ran out in
  the evening. The release had gone out at 5 PM, but every update after about 8:30 PM failed until
  midnight. Do no backfills or test runs in the week before.
- **A stream starts at the prelude, not at the service time** (about 30 minutes early), so nothing may
  match a stream to a service by exact time.
- **Don't trust a chapter list you haven't read.** The timestamp server showed made-up prelude titles.
- **The booth's sermon times were wrong.** Finding the sermon by listening was right, and is now checked
  for every video.
- **YouTube refuses downloads at first** right after a stream ends. Trying again every half hour works.
- **The 11 PM service ends after midnight,** so anything that goes by date has to look at both days.
- **The ATEM stayed on the 11 PM key** after the last service. The plan now puts the usual one back.
- **The ATEM takes only a few network connections.** The shorts server was paused because of it. If the
  ATEM stops answering, close other control apps first.
- **GitHub's own schedule cannot be used** for anything timed: it dropped most runs. Timers live on
  Studio Mini.
- **macOS does not let a timer write to the NAS,** which is why the copy is started by hand.
- **`video_id` is public here.** Only put in one whose link is already public.

## Tests

    python3 -m unittest test_xmas -v

They run 2026's plan against a stand-in ATEM and light console.
