"""One email each morning about the workflow runs that failed, grouped by cause.

Run by failure_digest.yml. It replaces GitHub's own email per failed run; check_failures.py
still texts during the day when something stays broken. It covers everything that finished
since the last digest, and sends nothing if all is well. A few causes are known by name
(CAUSES); any other is shown as the error line from the log.

It also reads the logs of successful runs of workflows that run at most a dozen times a day,
and reports the lines that start with a warning sign: a check that couldn't check still ends
as a success.

failure_digest_state.json holds how far the last digest got. If the email can't be sent this
run fails, and check_failures.py texts about that.

  python3 failure_digest.py --since 2026-12-26T15:00:00Z --until 2026-12-27T15:00:00Z --out folder
writes the email to a folder instead of sending it.
"""
import argparse
import datetime
import html
import json
import os
import re
import smtplib
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, os.pardir, 'Scheduling', 'Event Data'))
import check_failures as cf  # noqa: E402

STATE_FILE = os.path.join(HERE, 'failure_digest_state.json')
PACIFIC = ZoneInfo('America/Los_Angeles')
SEND_HOUR = 7
MAX_DAYS = 4             # after a long gap, don't go back further than this
LONGEST_RUN_HOURS = 24   # a run can start this long before the digest it finishes in
LOGS_PER_WORKFLOW = 25   # GitHub allows 1,000 requests an hour for the whole repository
WARN_MAX_RUNS = 12
# These repeat what others found, so their warnings would be listed twice.
NO_WARNINGS_FROM = ('iMessage Notifications', 'Check Failures', 'Workflow Failure Digest')

CAUSES = (  # (pattern in the log, what it means)
    (r'exceeded your.{0,60}quota|quotaExceeded', "YouTube's daily API limit was used up. It resets at midnight."),
    (r'confirm you.{1,3}re not a bot|--cookies for the authentication', 'YouTube refused the download and asked for a sign-in.'),
    (r'RESOURCE_EXHAUSTED', "Gemini's limit was used up."),
    (r'invalid_grant|RefreshError', 'A Google sign-in has expired and needs renewing.'),
    (r'No space left on device', 'The computer it ran on is out of disk space.'),
    (r'Could not save: ', "The result couldn't be saved to the repository."),
)
STAMP = re.compile(r'^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?')
COLOR = re.compile(r'\x1b\[[\d;]*m')
ERROR = re.compile(r'(\b\w*(Error|Exception)\b|^::error|^error:|^fatal:|\bfailed\b)', re.I)


def lines_of(log):
    """The log without times, colors, or GitHub's echo of the commands it is about to run."""
    out, in_group = [], False
    for line in log.splitlines():
        line = COLOR.sub('', STAMP.sub('', line)).rstrip()
        if line.startswith('##[group]'):
            in_group = True
        elif line.startswith('##[endgroup]'):
            in_group = False
        elif line and not in_group and not line.startswith('[command]'):
            out.append(line)
    return out


def shorten(text, limit=220):
    text = ' '.join(text.replace('##[error]', '').replace('::error::', '').split())
    return text if len(text) <= limit else text[:limit].rsplit(' ', 1)[0] + '…'


def cause_of(log):
    lines = lines_of(log)
    text = '\n'.join(lines)
    for pattern, meaning in CAUSES:
        if re.search(pattern, text):
            return meaning
    # The last thing it said is usually the reason; GitHub's own closing line never is.
    # Steps after the failed one (saving, cleaning up) say nothing about it.
    end = next((i for i, x in enumerate(lines) if 'Process completed with exit code' in x), len(lines))
    lines = [x for x in lines[:end] if not x.startswith('##[warning]')]
    warned = [x for x in lines if x.startswith(('⚠️', '##[error]'))]
    errors = [x for x in lines if ERROR.search(x)]
    best = (warned or errors or lines or ['No reason was given in the log.'])[-1]
    return shorten(best.removeprefix('⚠️').strip())


def warnings_in(log):
    found = [shorten(x.removeprefix('⚠️').strip(), 300) for x in lines_of(log) if x.startswith('⚠️')]
    return list(dict.fromkeys(found))


def fetch_log(job_id):
    """A job's log. GitHub answers with a link to storage that must not be sent our token."""
    class Stop(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None
    request = urllib.request.Request(f'{cf.API}jobs/{job_id}/logs', headers={
        'Authorization': f"Bearer {os.environ['GITHUB_TOKEN']}"})
    try:
        reply = urllib.request.build_opener(Stop).open(request, timeout=60)
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 307):
            raise
        reply = urllib.request.urlopen(e.headers['Location'], timeout=60)
    with reply:
        return reply.read().decode('utf-8', 'replace')


def run_log(run, only_failed):
    jobs = cf.get(f"runs/{run['id']}/jobs")['jobs']
    if only_failed:
        jobs = [j for j in jobs if j['conclusion'] in cf.FAILED + ('cancelled',)]
    return '\n'.join(fetch_log(j['id']) for j in jobs if j['conclusion'] != 'skipped')


def safely(read, run):
    try:
        return read(run)
    except (OSError, KeyError, ValueError) as e:
        print(f"Could not read the log of {run['html_url']}: {type(e).__name__}")
        return None


def every_page(path, key):
    items, page = [], 1
    while True:
        got = cf.get(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")[key]
        items += got
        if len(got) < 100:
            return items
        page += 1


def finished_in(run, since, until, jobs=None):
    """GitHub also moves updated_at when a run's logs are deleted, so for a run that started
    before the window, its jobs say when it really finished."""
    if not since < cf.when(run['updated_at']) <= until:
        return False
    if cf.when(run['created_at']) >= since:
        return True
    ends = [cf.when(j['completed_at']) for j in (jobs or cf.get(f"runs/{run['id']}/jobs")['jobs']) if j.get('completed_at')]
    return bool(ends) and since < max(ends) <= until


def finished_runs(since, until):
    """{workflow name: its runs that finished in the window, newest first}"""
    start = (since - datetime.timedelta(hours=LONGEST_RUN_HOURS)).strftime('%Y-%m-%dT%H:%M:%SZ')

    def of(workflow):
        runs = every_page(f"workflows/{workflow['id']}/runs?status=completed&created=%3E%3D{start}", 'workflow_runs')
        return workflow['name'], [r for r in runs if finished_in(r, since, until)]
    with ThreadPoolExecutor(8) as pool:
        return {name: runs for name, runs in pool.map(of, every_page('workflows', 'workflows')) if runs}


def collect(by_workflow, timed_out=cf.ran_out_of_time, log=run_log):
    """(failures, warnings). failures: [{name, runs, cause, now}], warnings: [{name, run, text}]"""
    failures, to_read = [], []
    for name, runs in by_workflow.items():
        bad = []
        for run in runs:
            if run['conclusion'] in cf.FAILED:
                bad.append(run)
            elif run['conclusion'] == 'cancelled' and timed_out(run):
                bad.append(dict(run, conclusion='timed_out'))
        if bad:
            latest = next((r for r in runs if r['conclusion'] == 'success' or r['id'] in {b['id'] for b in bad}), None)
            now = 'Last run worked' if latest['conclusion'] == 'success' else 'Has not worked since'
            failures.append((name, bad, now))
        ran = [r for r in runs if r['conclusion'] != 'skipped']
        if len(ran) <= WARN_MAX_RUNS and name not in NO_WARNINGS_FROM:
            to_read += [(name, r) for r in ran if r['conclusion'] == 'success']

    def reason(item):
        place, run = item
        if run['conclusion'] == 'timed_out':
            return 'It ran out of time and was stopped.'
        if run['conclusion'] == 'startup_failure':
            return 'GitHub could not start it. The workflow file may have a mistake.'
        if place >= LOGS_PER_WORKFLOW:
            return 'Too many failures to read every log.'
        text = safely(lambda r: log(r, True), run)
        return cause_of(text) if text else 'The log could not be read.'

    with ThreadPoolExecutor(8) as pool:
        grouped = {}
        for name, bad, now in failures:
            for run, cause in zip(bad, pool.map(reason, enumerate(bad))):
                row = grouped.setdefault((cause, name), {'name': name, 'cause': cause, 'now': now, 'runs': []})
                row['runs'].append(run)
        texts = pool.map(lambda item: safely(lambda r: log(r, False), item[1]), to_read)
        warnings = {}
        for (name, run), text in zip(to_read, texts):
            for line in warnings_in(text or ''):
                warnings.setdefault((name, line), {'name': name, 'run': run, 'text': line})  # newest first
    return list(grouped.values()), list(warnings.values())


def clock(moment):
    return moment.astimezone(PACIFIC).strftime('%a %-I:%M %p')


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def by_cause(failures):
    causes = {}
    for row in failures:
        causes.setdefault(row['cause'], []).append(row)
    for rows in causes.values():
        rows.sort(key=lambda r: -len(r['runs']))
    # What still doesn't work comes first, then what failed most.
    return sorted(causes.items(), key=lambda c: (all(r['now'] == 'Last run worked' for r in c[1]),
                                                 -sum(len(r['runs']) for r in c[1])))


def compose(failures, warnings, since, until):
    """(subject, plain text, html)"""
    total = sum(len(r['runs']) for r in failures)
    causes = by_cause(failures)
    broken = sorted({r['name'] for r in failures if r['now'] != 'Last run worked'})
    parts = []
    if total:
        parts.append(f"{plural(total, 'failed run')}, {plural(len(causes), 'cause')}")
    if warnings:
        parts.append(plural(len(warnings), 'warning'))
    subject = 'Workflows: ' + ', '.join(parts)
    if broken:
        subject += f' ({len(broken)} not working yet)'
    period = f'{clock(since)} to {clock(until)}'
    state = ('Not working yet: ' + ', '.join(broken) + '.') if broken else \
        'Everything that failed has worked since.' if total else 'No runs failed.'
    text, page = [period, state], [f'<p style="color:#666;margin:0 0 8px">{period}</p>',
                                   f'<p style="font-size:16px;margin:0 0 20px"><b>{html.escape(state)}</b></p>']
    for cause, rows in causes:
        count = sum(len(r['runs']) for r in rows)
        text += ['', f"{cause} ({plural(count, 'failure')})"]
        page.append(f'<h3 style="font-size:16px;margin:20px 0 4px">{html.escape(cause)}</h3>'
                    f'<p style="color:#666;margin:0 0 6px">{plural(count, "failed run")}</p><ul style="margin:0;padding-left:20px">')
        for row in rows:
            newest, oldest = row['runs'][0], row['runs'][-1]
            times = clock(cf.when(newest['created_at']))
            if len(row['runs']) > 1:
                times = f"{len(row['runs'])} times, {clock(cf.when(oldest['created_at']))} to {times}"
            text.append(f"- {row['name']}: {times}. {row['now']}. {newest['html_url']}")
            page.append(f'<li style="margin:4px 0"><a href="{html.escape(newest["html_url"])}">{html.escape(row["name"])}</a>: '
                        f'{times}. {row["now"]}.</li>')
        page.append('</ul>')
    if warnings:
        text += ['', 'Finished, but reported a problem']
        page.append('<h3 style="font-size:16px;margin:24px 0 4px">Finished, but reported a problem</h3><ul style="margin:0;padding-left:20px">')
        for w in warnings:
            at = clock(cf.when(w['run']['created_at']))
            text.append(f"- {w['name']}, {at}: {w['text']} {w['run']['html_url']}")
            page.append(f'<li style="margin:4px 0"><a href="{html.escape(w["run"]["html_url"])}">{html.escape(w["name"])}</a>, {at}: '
                        f'{html.escape(w["text"])}</li>')
        page.append('</ul>')
    body = ('<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"></head>'
            '<body style="font:15px/1.45 -apple-system,Helvetica,Arial,sans-serif;color:#222;max-width:620px;margin:0;padding:16px">'
            + ''.join(page) + '</body></html>')
    return subject, '\n'.join(text) + '\n', body


def send(subject, text, page):
    import team_contacts
    message = EmailMessage()
    message['Subject'], message['From'] = subject, os.environ['SMTP_EMAIL']
    message['To'] = team_contacts.emails()['Cameron']
    message.set_content(text)
    message.add_alternative(page, subtype='html')
    server = os.environ.get('SMTP_SERVER') or 'smtp.gmail.com'
    with smtplib.SMTP(server, int(os.environ.get('SMTP_PORT') or 587), timeout=60) as smtp:
        smtp.starttls()
        smtp.login(os.environ['SMTP_EMAIL'], os.environ['SMTP_PASSWORD'])
        smtp.send_message(message)
    print('Sent to Cameron.')


def last_digest():
    try:
        with open(STATE_FILE) as f:
            return cf.when(json.load(f)['until'])
    except (OSError, ValueError, KeyError):
        return None


def due(now, last):
    """Several triggers fire each morning in case one is dropped. Only the first counts."""
    today = now.astimezone(PACIFIC).replace(hour=SEND_HOUR, minute=0, second=0, microsecond=0)
    return now >= today and (last is None or last < today)


def main(argv=None, now=None, gather=finished_runs, log=run_log, mail=send):
    options = argparse.ArgumentParser()
    options.add_argument('--since', type=cf.when)
    options.add_argument('--until', type=cf.when)
    options.add_argument('--out', help='write the email here instead of sending it')
    options.add_argument('--force', action='store_true', help='send even if today\'s was sent')
    args = options.parse_args(argv)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    last = last_digest()
    if not (args.out or args.force or due(now, last)):
        print('Not due.')
        return 0
    until = args.until or now
    since = args.since or max(last or until - datetime.timedelta(days=1), until - datetime.timedelta(days=MAX_DAYS))
    failures, warnings = collect(gather(since, until), log=log)
    print(f"{sum(len(r['runs']) for r in failures)} failed runs, {len(warnings)} warnings.")
    if failures or warnings:
        subject, text, page = compose(failures, warnings, since, until)
        if args.out:
            os.makedirs(args.out, exist_ok=True)
            for name, content in (('email.txt', f'Subject: {subject}\n\n{text}'), ('email.html', page)):
                with open(os.path.join(args.out, name), 'w', encoding='utf-8') as f:
                    f.write(content)
            print(subject)
            return 0
        mail(subject, text, page)
    if not args.out:
        with open(STATE_FILE, 'w') as f:
            json.dump({'until': until.strftime('%Y-%m-%dT%H:%M:%SZ')}, f)
            f.write('\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
