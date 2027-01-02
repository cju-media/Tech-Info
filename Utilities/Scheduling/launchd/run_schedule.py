"""One timer for the GitHub workflows that Studio Mini starts. Times are in schedule.json. See README.md in
Utilities/Scheduling/launchd. On the Mac it runs from ~/workflow-schedule, with schedule.json and dispatch_workflow.py beside it: macOS
now and then refuses a timer a file in ~/Documents, and that start was lost.
usage: run_schedule.py run                   (what the launchd job does)
       run_schedule.py due "2027-01-03 10:42"  (looks only: what starts at that minute)
       run_schedule.py plist                 (prints the launchd job, made from schedule.json)"""
import concurrent.futures as cf, datetime as dt, json, os, plistlib, re, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); STATE = os.path.join(HERE, "state.json"); LOGS = os.path.expanduser("~/Library/Logs")
DISPATCH = os.path.join(HERE, "dispatch_workflow.py"); LABEL = "org.fccla.workflow-schedule"; HOME = "/Users/soundteam"

def matches(t, when):
    """Same meaning as launchd's StartCalendarInterval: a part left out means every; Sunday is 0 or 7."""
    return all({"Minute": t.minute, "Hour": t.hour, "Weekday": t.isoweekday() % 7}[k] == (v % 7 if k == "Weekday" else v) for k, v in when.items())
def due(jobs, t): return [n for n, j in jobs.items() if any(matches(t, w) for w in j["times"])]
def window(last, now, boot):
    """Minutes to look at: this one, plus any missed while the Mac slept (not while it was off), as launchd does."""
    first = max(last + 1, boot, now - 24 * 60) if last is not None else now
    return range(min(first, now + 1), now + 1)
def collect(jobs, minutes):
    found = []
    for m in minutes: found += [n for n in due(jobs, dt.datetime.fromtimestamp(m * 60)) if n not in found]
    return found
def own_timer(name): return subprocess.run(["/bin/launchctl", "print", f"gui/{os.getuid()}/org.fccla.{name}"], capture_output=True).returncode == 0
def start(name, job):
    with open(f"{LOGS}/fccla-{name}.log", "a") as f: return name, subprocess.run(["/usr/bin/python3", DISPATCH, job["workflow"]], stdout=f, stderr=f).returncode

def plist(jobs):
    log = f"{HOME}/Library/Logs/fccla-workflow-schedule.log"
    return plistlib.dumps({"Label": LABEL, "ProgramArguments": ["/usr/bin/python3", f"{HOME}/workflow-schedule/run_schedule.py", "run"], "RunAtLoad": False,
                           "StandardOutPath": log, "StandardErrorPath": log, "StartCalendarInterval": [w for j in jobs.values() for w in j["times"]]})

def run(jobs):
    now = int(time.time() // 60)
    boot = int(re.search(r"sec = (\d+)", subprocess.run(["/usr/sbin/sysctl", "-n", "kern.boottime"], capture_output=True, text=True).stdout)[1]) // 60
    try: last = json.load(open(STATE))["minute"]
    except (OSError, ValueError, KeyError): last = None
    names = collect(jobs, window(last, now, boot))
    with open(STATE + ".new", "w") as f: json.dump({"minute": now}, f)
    os.replace(STATE + ".new", STATE)
    left = [n for n in names if own_timer(n)]       # put back as a timer of its own: that one does it
    go = [n for n in names if n not in left]; stamp = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}"
    if left: print(stamp, "left to their own timers:", ", ".join(left), flush=True)
    bad = 0
    if go:
        with cf.ThreadPoolExecutor(8) as pool:
            for n, code in pool.map(lambda n: start(n, jobs[n]), go): print(stamp, n, "started" if code == 0 else "FAILED, see its own log", flush=True); bad |= code != 0
    return int(bad)

if __name__ == "__main__":
    jobs = json.load(open(os.path.join(HERE, "schedule.json")))
    if sys.argv[1] == "run": sys.exit(run(jobs))
    if sys.argv[1] == "plist": sys.stdout.write(plist(jobs).decode())
    else: print(due(jobs, dt.datetime.strptime(sys.argv[2], "%Y-%m-%d %H:%M")))
