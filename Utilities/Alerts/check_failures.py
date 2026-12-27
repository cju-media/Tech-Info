"""Text when a workflow keeps failing, once per breakdown.

Run every hour by check_failures.yml. One bad run of something that runs all day is left
alone: the next run usually repairs it. A workflow is reported when its newest runs failed:
three in a row if it runs hourly or more, two if a few times a day, one if daily or rarer.
A run that hit its time limit counts too: GitHub calls it "cancelled", like a run that was
only replaced by a newer one, so those are told apart by how long their job ran.

Nothing is sent from 10 PM to 7 AM Pacific; it goes out in the morning if it is still
broken. failure_state.json holds what has been reported. Failures of the workflow that
sends the texts can't be texted, so then this run fails, and the morning email
(failure_digest.py) lists it.
"""
import datetime
import json
import os
import sys
import urllib.request
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tech_alert  # noqa: E402

API = 'https://api.github.com/repos/cju-media/Tech-Info/actions/'
STATE_FILE = os.path.join(HERE, 'failure_state.json')
TEXTER = 'iMessage Notifications'
DAYS = 3                 # how far back to look
TIME_LIMIT_MINUTES = 9.5  # the shortest timeout-minutes in use is 10
FAILED = ('failure', 'timed_out', 'startup_failure')


def get(path):
    request = urllib.request.Request(API + path, headers={
        'Authorization': f"Bearer {os.environ['GITHUB_TOKEN']}", 'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(request, timeout=60) as reply:
        return json.load(reply)


def when(text):
    return datetime.datetime.fromisoformat(text.replace('Z', '+00:00'))


def newest_runs(workflow_id, since):
    return get(f'workflows/{workflow_id}/runs?branch=main&status=completed&per_page=60&created=%3E%3D{since}')['workflow_runs']


def ran_out_of_time(run):
    for job in get(f"runs/{run['id']}/jobs")['jobs']:
        if job.get('started_at') and job.get('completed_at') and job['conclusion'] == 'cancelled':
            if (when(job['completed_at']) - when(job['started_at'])).total_seconds() >= TIME_LIMIT_MINUTES * 60:
                return True
    return False


def broken(runs, days=DAYS, timed_out=ran_out_of_time):
    """The newest failed run if the workflow is broken, else None. runs: newest first."""
    runs = [r for r in runs if r['conclusion'] != 'skipped']
    per_day = len(runs) / days
    needed = 3 if per_day >= 12 else 2 if per_day >= 3 else 1
    failed = []
    for run in runs:
        if run['conclusion'] in FAILED or (run['conclusion'] == 'cancelled' and timed_out(run)):
            failed.append(run)
            if len(failed) == needed:
                return failed[0]
        elif run['conclusion'] != 'cancelled':
            return None
    return None


def message(found):
    lines = [f"{r['name']}: {r['html_url']}" for r in found[:5]]
    if len(found) > 5:
        lines.append(f'and {len(found) - 5} more')
    return ('⚠️ This automation keeps failing:\n' if len(found) == 1
            else f'⚠️ {len(found)} automations keep failing:\n') + '\n'.join(lines)


def main(now=None, fetch=newest_runs, workflows=None):
    dry = os.environ.get('DRY_RUN') == '1'
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        with open(STATE_FILE) as f:
            reported = json.load(f)
    except (OSError, ValueError):
        reported = {}
    since = (now - datetime.timedelta(days=DAYS)).strftime('%Y-%m-%dT%H:%M:%SZ')
    if workflows is None:
        workflows = [w for w in get('workflows?per_page=100')['workflows'] if w['state'] == 'active']
    now_broken = {}
    for w in workflows:
        run = broken(fetch(w['id'], since))
        if run:
            now_broken[w['name']] = run
    print(f"{len(workflows)} workflows checked. Broken: {', '.join(now_broken) or 'none'}.")
    # Forgotten once it works again, so the next breakdown is reported.
    kept = {name: url for name, url in reported.items() if name in now_broken}
    new = [run for name, run in now_broken.items() if name not in reported]
    status = 0
    if new and not dry and not 7 <= now.astimezone(ZoneInfo('America/Los_Angeles')).hour < 22:
        print(f'{len(new)} to report, held until 7 AM.')
        new = []
    if new:
        if dry:
            print('Dry run, would text:\n' + message(new))
        elif any(r['name'] == TEXTER for r in new):
            print(message(new))
            status = 1
        elif not tech_alert.send(message(new)):
            return 1             # not recorded, so the next run tries again
        kept.update({r['name']: r['html_url'] for r in new})
    if kept != reported and not dry:
        with open(STATE_FILE, 'w') as f:
            json.dump(kept, f, indent=2, sort_keys=True)
            f.write('\n')
    return status


if __name__ == '__main__':
    sys.exit(main())
