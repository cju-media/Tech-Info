import urllib.request
import sys
import team_contacts
import json
import re
import pandas as pd
from datetime import datetime, timedelta
import os
from weasyprint import HTML
import smtplib
from email.message import EmailMessage
import subprocess

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'ci'))
import net  # noqa: E402

import event_matching
import food_at_first

TEAM_MEMBERS = ["Cameron", "Danny", "Jaffe", "Kaspar", "Marc", "Saad"]

FAILED_TEXTS = []     # who could not be texted this run

def send_imessage(to_phone, message, is_dry_run=False):
    """
    Sends an iMessage natively using AppleScript (via osascript).
    """
    if is_dry_run:
        print(f"[DRY RUN] Would send iMessage to {team_contacts.name_of(to_phone)}:\n{message}\n")
        return

    print(f"Sending iMessage to {team_contacts.name_of(to_phone)}...")

    # Properly escape quotes and backslashes for AppleScript string
    escaped_message = message.replace('\\', '\\\\').replace('"', '\\"')

    applescript = f'''
    tell application "Messages"
        set targetService to 1st service whose service type = iMessage
        set targetBuddy to buddy "{to_phone}" of targetService
        send "{escaped_message}" to targetBuddy
    end tell
    '''

    try:
        subprocess.run(['osascript', '-e', applescript], check=True, capture_output=True, text=True, timeout=60)
        print(f"Successfully sent iMessage to {team_contacts.name_of(to_phone)}.")
    except FileNotFoundError:
        print(f"Failed to send iMessage to {team_contacts.name_of(to_phone)}: 'osascript' command not found. Ensure this script is running on a macOS environment.")
        FAILED_TEXTS.append(team_contacts.name_of(to_phone))
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        print(f"Failed to send iMessage to {team_contacts.name_of(to_phone)}. "
              f"Error: {team_contacts.scrub(getattr(e, 'stderr', '') or 'Messages did not answer')}")
        FAILED_TEXTS.append(team_contacts.name_of(to_phone))

def parse_time(time_str):
    if not time_str or time_str == 'None':
        return 9999

    match = re.search(r'(\d{1,2})(?::(\d{2}))?\s*(am|pm|a|p)?', time_str, re.IGNORECASE)
    if not match:
        return 9999

    hour = int(match.group(1))
    minute = int(match.group(2)) if match.group(2) else 0
    modifier = match.group(3).lower() if match.group(3) else None

    if modifier:
        if modifier in ['pm', 'p'] and hour < 12:
            hour += 12
        if modifier in ['am', 'a'] and hour == 12:
            hour = 0
    else:
        if 7 <= hour <= 11:
            pass # assume AM
        elif 1 <= hour <= 6:
            hour += 12 # assume PM
        elif hour == 12:
            pass # assume PM

    return hour * 60 + minute

def fetch_events_from_sheet():
    sheet_id = '1UC8vgy89W14bVEWROqdUc9VgkMTGykC5ZZJqSDmi2-A'
    gid = '251348517'
    url = f'https://docs.google.com/spreadsheets/d/{sheet_id}/gviz/tq?gid={gid}&headers=0'

    data = net.fetch(url)[0].decode('utf-8')

    match = re.search(r'google\.visualization\.Query\.setResponse\((.*)\);', data)
    if not match:
        raise ValueError("Could not find JSON data in Google Sheet response")

    json_data = json.loads(match.group(1))
    rows = json_data['table']['rows']

    events = []

    for index, row in enumerate(rows):
        cells = [cell['v'] if cell else None for cell in row['c']]
        cells += [None] * (10 - len(cells))

        date_str = cells[0]
        if not date_str:
            continue

        date_obj = None
        if isinstance(date_str, str):
            match_date = re.search(r'(\d{1,2}/\d{1,2}/\d{2,4})', date_str)
            if match_date:
                try:
                    date_obj = pd.to_datetime(match_date.group(1)).to_pydatetime()
                except:
                    pass

        if date_obj:
            event_name = str(cells[1] or '')
            sanitized_name = re.sub(r'[^a-z0-9]+', '-', event_name.lower()).strip('-')
            sanitized_date = re.sub(r'[\/\s]+', '-', str(date_str)).lower()
            element_id = f"{sanitized_date}-{sanitized_name}"
            sheet_row = index + 1

            events.append({
                'date_obj': date_obj,
                'Date': date_str,
                'Event': event_name,
                'Venue': str(cells[2] or ''),
                'Call Time': str(cells[3] or ''),
                'Type': str(cells[4] or ''),
                'Availability': str(cells[6] or ''),
                'Assignment': str(cells[7] or ''),
                'Schedule': str(cells[8] or ''),
                'Tech': str(cells[9] or ''),
                'element_id': element_id,
                'sheet_row': sheet_row
            })

    return events

def assigned_members(event):
    """Team members named in an event's Assignment cell."""
    assignment = str(event['Assignment']).lower()
    return [member for member in TEAM_MEMBERS if member.lower() in assignment]

def unstaffed_note(event):
    """
    What the Assignment cell says for an event no team member is on, if it says
    anything useful. Worship Services carry empty "(Live) / (Stream)" role
    scaffolding, which is not worth repeating back; an outside name is.
    """
    raw = ' '.join(str(event['Assignment']).split())
    leftover = re.sub(r'\((?:live|stream)\)', '', raw, flags=re.IGNORECASE).strip(' ,-')
    return f" (sheet says: {leftover})" if leftover else ""

def get_events_in_range(events, start_date, days_ahead=None):
    """Every event in the range, regardless of who - if anyone - is assigned."""
    if days_ahead is not None:
        end_date = start_date + timedelta(days=days_ahead - 1)
        valid_events = [e for e in events if start_date <= e['date_obj'] <= end_date]
    else:
        valid_events = [e for e in events if start_date <= e['date_obj']]
    valid_events.sort(key=lambda x: x['date_obj'])
    return valid_events

def get_events_by_member(events, start_date, days_ahead=None):
    valid_events = get_events_in_range(events, start_date, days_ahead)

    events_by_member = {member: [] for member in TEAM_MEMBERS}

    for e in valid_events:
        for member in assigned_members(e):
            events_by_member[member].append(e)

    return events_by_member

def generate_pdf(member, events, start_date, output_filename, run_mode, new_event_ids=None):
    website_base_url = "https://fccla.org/tech-info"
    sheet_id = '1UC8vgy89W14bVEWROqdUc9VgkMTGykC5ZZJqSDmi2-A'
    gid = '251348517'

    if run_mode == 'update':
        subtitle = "All Upcoming Events"
        empty_msg = "You have no upcoming events."
    elif run_mode == 'daily_reminder':
        subtitle = f"Today's Events ({start_date.strftime('%B %d, %Y')})"
        empty_msg = "You have no events today."
    else:
        subtitle = f"Two Weeks starting {start_date.strftime('%B %d, %Y')}"
        empty_msg = "You have no events in the next two weeks"

    new_event_ids = new_event_ids or set()

    html_content = f"""
    <html>
    <head>
        <style>
            body {{ font-family: -apple-system, sans-serif; margin: 40px; color: #333; }}
            h1 {{ color: #007bff; text-align: center; border-bottom: 2px solid #007bff; padding-bottom: 10px; }}
            h2 {{ color: #555; text-align: center; font-weight: normal; margin-top: -10px; margin-bottom: 30px; }}
            .event {{ margin-bottom: 30px; border: 1px solid #ddd; border-radius: 8px; padding: 20px; page-break-inside: avoid; }}
            .date {{ font-size: 1.2em; font-weight: bold; color: #007bff; margin-bottom: 10px; display: inline-block; }}
            .new-badge {{ background-color: #ffc107; color: #000; font-size: 0.8em; padding: 3px 8px; border-radius: 4px; font-weight: bold; margin-left: 10px; vertical-align: middle; }}
            .title {{ font-size: 1.4em; font-weight: bold; margin-bottom: 15px; }}
            table {{ width: 100%; border-collapse: collapse; margin-top: 10px; }}
            th, td {{ padding: 8px 12px; text-align: left; border-bottom: 1px solid #eee; vertical-align: top; }}
            th {{ width: 120px; color: #666; font-weight: bold; }}
            .no-events {{ text-align: center; font-size: 1.2em; color: #666; margin-top: 50px; font-style: italic; }}

            .button-container {{ margin-top: 20px; display: flex; gap: 15px; }}
            .btn {{ display: inline-block; padding: 10px 15px; border-radius: 5px; text-decoration: none; font-weight: bold; font-size: 0.9em; text-align: center; }}
            .btn-primary {{ background-color: #007bff; color: white; }}
            .btn-success {{ background-color: #28a745; color: white; }}
        </style>
    </head>
    <body>
        <h1>Upcoming Tech Schedule</h1>
        <h2>{member} | {subtitle}</h2>
    """

    if not events:
        html_content += f"<div class='no-events'>{empty_msg}</div>"
    else:
        for e in events:
            website_url = f"{website_base_url}#{e['element_id']}"
            sheet_url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit?gid={gid}&range={e['sheet_row']}:{e['sheet_row']}"

            badge_html = "<span class='new-badge'>*NEW*</span>" if e['element_id'] in new_event_ids else ""

            html_content += f"""
            <div class='event'>
                <div><div class='date'>{e['Date']}</div>{badge_html}</div>
                <div class='title'>{e['Event']}</div>
                <table>
                    <tr><th>Call Time</th><td>{e['Call Time']}</td></tr>
                    <tr><th>Venue</th><td>{e['Venue']}</td></tr>
                    <tr><th>Assignment</th><td>{e['Assignment'].replace(chr(10), '<br>')}</td></tr>
            """
            if e['Schedule']:
                html_content += f"<tr><th>Schedule</th><td>{e['Schedule'].replace(chr(10), '<br>')}</td></tr>"
            if e['Tech']:
                html_content += f"<tr><th>Tech</th><td>{e['Tech'].replace(chr(10), '<br>')}</td></tr>"

            html_content += f"""
                </table>
                <div class="button-container">
                    <a href="{website_url}" class="btn btn-primary">View on Website</a>
                    <a href="{sheet_url}" class="btn btn-success">Open in Google Sheet</a>
                </div>
            </div>
            """

    html_content += "</body></html>"
    HTML(string=html_content).write_pdf(output_filename)

def get_smtp_credentials():
    return {
        'email': os.environ.get('SMTP_EMAIL'),
        'password': os.environ.get('SMTP_PASSWORD'),
        'server': os.environ.get('SMTP_SERVER', 'smtp.gmail.com'),
        'port': int(os.environ.get('SMTP_PORT', 587))
    }

def send_email(to_email, member, start_date, pdf_filename, run_mode, is_dry_run=False, canceled_events=None, new_assignments=None, time_changed_events=None, renamed_events=None):
    creds = get_smtp_credentials()
    cc_email = "cjohnston@fccla.org"

    if run_mode == 'update':
        has_new = bool(new_assignments)
        has_canceled = bool(canceled_events)
        has_time_change = bool(time_changed_events)

        updates_list = []
        if has_new: updates_list.append("New Assignments")
        if has_canceled: updates_list.append("Cancellations")
        if has_time_change: updates_list.append("Time Changes")
        if renamed_events: updates_list.append("Renamed Events")

        subject_parts = " & ".join(updates_list)
        subject = f"Schedule Update: {subject_parts}"

        body = f"Hi {member},\n\nThere have been updates to your schedule. Your fully updated schedule is attached. (Modified or newly added events are marked with *NEW* in the PDF).\n\n"

        if has_time_change:
            body += "Time Changes:\n"
            for te in time_changed_events:
                body += f"- {te['name']} on {te['date']}\n"
                body += f"  New Time: {te['new_time']} (was: {te['old_time']})\n"
            body += "\n"

        if renamed_events:
            body += "Renamed Events (same event, new title):\n"
            for renamed in renamed_events:
                body += f"- {renamed['name']} on {renamed['date']} (was: {renamed['old_name']})\n"
            body += "\n"

        if has_canceled:
            body += "Canceled Events:\n"
            for ce in canceled_events:
                body += f"- {ce['name']} on {ce['date']}\n"
            body += "\n"

        body += "Best,\nCam-Bot"
    elif run_mode == 'daily_reminder':
        subject = f"Reminder: Your Tech Schedule for Today ({start_date.strftime('%b %d')})"
        body = f"Hi {member},\n\nThis is a reminder for your assigned event(s) happening today. Please find the details attached.\n\nBest,\nCam-Bot"
    else:
        subject = f"Your Tech Schedule - Next Two Weeks ({start_date.strftime('%b %d')})"
        body = f"Hi {member},\n\nPlease find your upcoming schedule for the next two weeks starting {start_date.strftime('%B %d, %Y')} attached.\n\nBest,\nCam-Bot"

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = creds['email'] or "dry-run@example.com"
    msg['To'] = to_email

    # Only CC the admin if it's a daily reminder. Otherwise, suppress individual CCs.
    if run_mode == 'daily_reminder':
        msg['Cc'] = cc_email

    msg.set_content(body)

    with open(pdf_filename, 'rb') as f:
        pdf_data = f.read()
    msg.add_attachment(pdf_data, maintype='application', subtype='pdf', filename=f"{member}_schedule.pdf")

    if is_dry_run or not creds['email'] or not creds['password']:
        cc_log = f" (CC: {cc_email})" if run_mode == 'daily_reminder' else ""
        print(f"DRY RUN: Would send email to {team_contacts.name_of(to_email)}{cc_log}")
        print(f"Subject: {subject}\nBody:\n{body}")
        return

    try:
        with smtplib.SMTP(creds['server'], creds['port']) as server:
            server.starttls()
            server.login(creds['email'], creds['password'])
            to_addrs = [to_email, cc_email] if run_mode == 'daily_reminder' else [to_email]
            server.send_message(msg, to_addrs=to_addrs)
            cc_log = f" (CC: {cc_email})" if run_mode == 'daily_reminder' else ""
            print(f"Successfully sent email to {team_contacts.name_of(to_email)}{cc_log}")
    except Exception as e:
        print(f"Failed to send email to {team_contacts.name_of(to_email)}: {team_contacts.scrub(e)}")
        sys.exit(1)


def send_broadcast_email(team_emails, global_new_events, pdf_filename, is_dry_run=False):
    creds = get_smtp_credentials()
    cc_email = "cjohnston@fccla.org"
    sheet_id = '1UC8vgy89W14bVEWROqdUc9VgkMTGykC5ZZJqSDmi2-A'
    gid = '251348517'
    sheet_url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit?gid={gid}"

    # Extract all valid recipient emails into a list
    to_emails = [email for email in team_emails.values()]

    subject = "ALERT: New Events Added to the Schedule"

    body = "Hi Team,\n\nNew events have been added to the master calendar. Please review the attached PDF for a list of all upcoming events (the newly added events are marked with *NEW*).\n\n"
    body += "New Events:\n"
    for ne in global_new_events:
        body += f"- {ne['name']} on {ne['date']}\n"

    body += f"\nYou can view the full live schedule in the Google Sheet here: {sheet_url}\n\nBest,\nCam-Bot"

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = creds['email'] or "dry-run@example.com"
    msg['To'] = ", ".join(to_emails)
    msg['Cc'] = cc_email
    msg.set_content(body)

    with open(pdf_filename, 'rb') as f:
        pdf_data = f.read()
    msg.add_attachment(pdf_data, maintype='application', subtype='pdf', filename="Master_Upcoming_Schedule.pdf")

    if is_dry_run or not creds['email'] or not creds['password']:
        print(f"DRY RUN: Would send broadcast email to {len(to_emails)} members (CC: {cc_email})")
        print(f"Subject: {subject}")
        print(f"Attachment: {pdf_filename}")
        return

    try:
        with smtplib.SMTP(creds['server'], creds['port']) as server:
            server.starttls()
            server.login(creds['email'], creds['password'])
            server.send_message(msg, to_addrs=to_emails + [cc_email])
        print(f"Successfully sent broadcast email to {len(to_emails)} members (CC: {cc_email})")
    except Exception as e:
        print(f"Failed to send broadcast email: {team_contacts.scrub(e)}")
        sys.exit(1)

def send_admin_email(start_date, pdf_filenames, is_dry_run=False):
    creds = get_smtp_credentials()
    to_email = "cameron@cju.media"
    cc_email = "cjohnston@fccla.org"

    subject = f"All Team Tech Schedules - Next Two Weeks ({start_date.strftime('%b %d')})"
    body = f"Hi Cameron,\n\nPlease find the generated team schedules for the next two weeks starting {start_date.strftime('%B %d, %Y')} attached.\n\nBest,\nCam-Bot"

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = creds['email'] or "dry-run@example.com"
    msg['To'] = to_email
    msg['Cc'] = cc_email
    msg.set_content(body)

    for filename in pdf_filenames:
        with open(filename, 'rb') as f:
            pdf_data = f.read()
        basename = os.path.basename(filename)
        msg.add_attachment(pdf_data, maintype='application', subtype='pdf', filename=basename)

    if is_dry_run or not creds['email'] or not creds['password']:
        print(f"DRY RUN: Would send ADMIN email to {team_contacts.name_of(to_email)}")
        print(f"CC: {cc_email}")
        print(f"Subject: {subject}\nBody:\n{body}")
        return

    try:
        with smtplib.SMTP(creds['server'], creds['port']) as server:
            server.starttls()
            server.login(creds['email'], creds['password'])
            server.send_message(msg, to_addrs=[to_email, cc_email])
        print(f"Successfully sent admin email to {team_contacts.name_of(to_email)} (CC: {cc_email})")
    except Exception as e:
        print(f"Failed to send admin email to {team_contacts.name_of(to_email)}: {team_contacts.scrub(e)}")
        sys.exit(1)

def send_availability_email(changes, is_dry_run=False):
    creds = get_smtp_credentials()
    to_email = "cjohnston@fccla.org"
    sheet_id = '1UC8vgy89W14bVEWROqdUc9VgkMTGykC5ZZJqSDmi2-A'
    gid = '251348517'

    subject = "New Tech Availability Added"

    body = "Hi,\n\nThe following team members have added their availability:\n\n"

    for change in changes:
        sheet_url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit?gid={gid}&range=G{change['sheet_row']}"
        added_names = ", ".join(change['added_names'])
        body += f"• {added_names} added to '{change['event_name']}' on {change['date']} ({change['call_time']})\n"
        body += f"  Link: {sheet_url}\n\n"

    body += "Best,\nCam-Bot"

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = creds['email'] or "dry-run@example.com"
    msg['To'] = to_email
    msg.set_content(body)

    if is_dry_run or not creds['email'] or not creds['password']:
        print(f"DRY RUN: Would send availability email to {team_contacts.name_of(to_email)}")
        print(f"Subject: {subject}\nBody:\n{body}")
        print(f"Body:\n{body}")
        return

    try:
        with smtplib.SMTP(creds['server'], creds['port']) as server:
            server.starttls()
            server.login(creds['email'], creds['password'])
            server.send_message(msg)
        print(f"Successfully sent availability email to {team_contacts.name_of(to_email)}")
    except Exception as e:
        print(f"Failed to send availability email to {team_contacts.name_of(to_email)}: {team_contacts.scrub(e)}")
        sys.exit(1)

def send_test_email(start_date, pdf_filenames, is_dry_run=False):
    creds = get_smtp_credentials()
    to_email = "cjohnston@fccla.org"

    subject = f"TEST: All Upcoming Events Marked as NEW ({start_date.strftime('%b %d')})"
    body = f"Hi,\n\nThis is a manual test run. Attached are PDFs for each team member showing ALL upcoming events, with every event marked as *NEW*.\n\nBest,\nCam-Bot"

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = creds['email'] or "dry-run@example.com"
    msg['To'] = to_email
    msg.set_content(body)

    for filename in pdf_filenames:
        with open(filename, 'rb') as f:
            pdf_data = f.read()
        basename = os.path.basename(filename)
        msg.add_attachment(pdf_data, maintype='application', subtype='pdf', filename=basename)

    if is_dry_run or not creds['email'] or not creds['password']:
        print(f"DRY RUN: Would send TEST email to {team_contacts.name_of(to_email)}")
        print(f"Subject: {subject}\nBody:\n{body}")
        return

    try:
        with smtplib.SMTP(creds['server'], creds['port']) as server:
            server.starttls()
            server.login(creds['email'], creds['password'])
            server.send_message(msg)
        print(f"Successfully sent test email to {team_contacts.name_of(to_email)}")
    except Exception as e:
        print(f"Failed to send test email to {team_contacts.name_of(to_email)}: {team_contacts.scrub(e)}")
        sys.exit(1)

def get_assignment_state():
    if os.path.exists('state.json'):
        with open('state.json', 'r') as f:
            data = json.load(f)
            # Migration check: if it's the old format (just mapping members to lists), wrap it.
            if "event_details" not in data and "assignments" not in data:
                return {"assignments": data, "event_details": {}}
            return data
    return {"assignments": {member: [] for member in TEAM_MEMBERS}, "event_details": {}}

def save_assignment_state(state):
    with open('state.json', 'w') as f:
        json.dump(state, f, indent=4)

WORSHIP_SCRIPTS_PATH = '../../../Worship Scripts/worship_scripts.json'

def get_sunday_status(target_date):
    """
    Communion and Food@First/TV lines for a Sunday's digest. A hand-edited
    customNotes in worship_scripts.json replaces all of it, as on the schedule
    page (index.html). Otherwise communion comes from worship_scripts.json and
    Food@First (on or off, TVs, location) from the church calendar.
    """
    entry = {}
    if os.path.exists(WORSHIP_SCRIPTS_PATH):
        with open(WORSHIP_SCRIPTS_PATH, 'r') as f:
            entry = json.load(f).get(target_date.strftime('%Y-%m-%d')) or {}
    custom_notes = entry.get('customNotes')
    if custom_notes:
        return custom_notes
    lines = ["Communion Sunday"] if entry.get('isCommunion') else []
    lines.append(food_at_first.status_line(target_date))
    return "\n".join(lines)

def get_avail_state():
    if os.path.exists('avail_state.json'):
        with open('avail_state.json', 'r') as f:
            return json.load(f)
    return {}

def save_avail_state(state):
    with open('avail_state.json', 'w') as f:
        json.dump(state, f, indent=4)

# --- Daily notification windows (catch-up guard) -----------------------------
#
# GitHub's hourly `schedule:` trigger is best-effort, and for this repo it is
# currently only firing ~6 times a day at arbitrary minutes past arbitrary
# hours. Matching on an exact hour therefore dropped almost every daily
# notification, so each one is a *window* instead: it fires on the first run at
# or after `trigger`, as long as we are still before `deadline` and it has not
# already gone out today. A JSON state file records the last date each window
# ran on, and the workflow commits it back.
#
# Past its deadline a window is skipped, not run late - a reminder about a
# shift that already started is worse than no reminder.
#
# Windows are evaluated against `datetime.now()` on whichever runner is
# executing, the same clock the rest of the script uses to decide what "today"
# and "tomorrow" mean:
#   * IMESSAGE_WINDOWS runs on the church's self-hosted macOS box, so these are
#     America/Los_Angeles wall-clock times and they stay put across DST.
#   * EMAIL_WINDOWS runs on ubuntu-latest, which is UTC. Their deadlines stay
#     inside 07:00-23:59 UTC, the span where the UTC date still matches the
#     church's local date, so `today` keeps meaning the right day.
IMESSAGE_WINDOWS = {
    'morning':        {'trigger': (7, 0),  'deadline': (11, 0),
                       'desc': "day-of reminder, shifts calling after 7:00 AM"},
    'update':         {'trigger': (14, 0), 'deadline': (23, 59),
                       'desc': "schedule-diff update"},
    'day_before':     {'trigger': (15, 0), 'deadline': (21, 0),
                       'desc': "day-before reminder, all of tomorrow's shifts"},
    'night':          {'trigger': (20, 0), 'deadline': (23, 59),
                       'desc': "evening nudge, tomorrow's shifts calling by 7:00 AM"},
}
IMESSAGE_STATE_FILE = 'reminder_state.json'

EMAIL_WINDOWS = {
    'daily_reminder': {'trigger': (10, 0), 'deadline': (18, 0),
                       'desc': "emailed PDF of today's shifts"},
    'weekly':         {'trigger': (11, 0), 'deadline': (23, 0), 'weekday': 4,
                       'desc': "emailed PDF of the next 14 days, Fridays only"},
}
EMAIL_STATE_FILE = 'email_window_state.json'

def get_window_state(path):
    if os.path.exists(path):
        with open(path, 'r') as f:
            return json.load(f)
    return {}

def save_window_state(path, state):
    with open(path, 'w') as f:
        json.dump(state, f, indent=4)

def due_windows(now, state, windows):
    """Window keys that should fire on this run, in trigger order."""
    today_str = now.strftime('%Y-%m-%d')
    due = []
    for key, w in sorted(windows.items(), key=lambda kv: kv[1]['trigger']):
        desc = w['desc']
        if state.get(key) == today_str:
            continue  # already went out today
        if 'weekday' in w and now.weekday() != w['weekday']:
            continue  # not this window's day of the week
        th, tm = w['trigger']
        dh, dm = w['deadline']
        trigger = now.replace(hour=th, minute=tm, second=0, microsecond=0)
        deadline = now.replace(hour=dh, minute=dm, second=59, microsecond=999999)
        if trigger <= now <= deadline:
            print(f"Window '{key}' is due ({desc}); trigger was {th:02d}:{tm:02d}.")
            due.append(key)
        elif now > deadline:
            print(f"Window '{key}' ({desc}) was missed - no run landed between "
                  f"{th:02d}:{tm:02d} and {dh:02d}:{dm:02d}. Skipping rather than "
                  f"running it late.")
    return due

if __name__ == "__main__":
    is_dry_run = os.environ.get('DRY_RUN', '1') == '1'
    run_mode_env = os.environ.get('RUN_MODE', 'auto') # 'auto', 'weekly', 'admin', 'update', 'test', 'avail_check', 'daily_reminder'

    run_modes_to_execute = []
    fired_windows = []
    window_state = {}
    window_state_file = None
    if run_mode_env == 'auto':
        # The availability check is a diff against avail_state.json, so it is
        # self-healing and simply runs on every pass.
        run_modes_to_execute.append('avail_check')

        window_state_file = EMAIL_STATE_FILE
        window_state = get_window_state(window_state_file)
        # These window keys are the mode names, so they dispatch directly.
        fired_windows = due_windows(datetime.now(), window_state, EMAIL_WINDOWS)
        run_modes_to_execute.extend(fired_windows)

    elif run_mode_env == 'auto_imessage':
        window_state_file = IMESSAGE_STATE_FILE
        window_state = get_window_state(window_state_file)
        fired_windows = due_windows(datetime.now(), window_state, IMESSAGE_WINDOWS)

        # A caught-up day_before already covers every one of tomorrow's shifts,
        # early call times included, so drop a night nudge that lands in the
        # same run rather than double-texting the early crew.
        if 'day_before' in fired_windows and 'night' in fired_windows:
            print("day_before and night are both due this run; skipping the night "
                  "nudge since day_before already covers tomorrow.")
            fired_windows.remove('night')

        for key in fired_windows:
            if key == 'update':
                run_modes_to_execute.append('update')
            else:
                run_modes_to_execute.append(f'imessage_reminder:{key}')
    else:
        run_modes_to_execute = [run_mode_env]

    print(f"Modes to execute: {run_modes_to_execute}")

    if not run_modes_to_execute:
        print("Nothing due on this run.")
        sys.exit(0)

    print("Fetching events...")
    events = fetch_events_from_sheet()

    team_emails = team_contacts.emails()
    team_phones = team_contacts.phones()

    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    os.makedirs('pdfs', exist_ok=True)

    # Compute State
    needs_state_update = 'update' in run_modes_to_execute or 'test' in run_modes_to_execute

    state_changed = False
    members_with_updates = {}
    new_event_ids_globally = set()
    global_new_events = []
    all_upcoming_events = {}

    if needs_state_update:
        current_state = get_assignment_state()
        current_assignments = current_state.get("assignments", {})
        current_details = current_state.get("event_details", {})

        all_upcoming_events = get_events_by_member(events, today, days_ahead=None)

        new_assignments = {member: [e['element_id'] for e in all_upcoming_events[member]] for member in TEAM_MEMBERS}
        new_details = {e['element_id']: {'date': e['date_obj'].strftime("%Y-%m-%d"), 'name': e['Event'], 'call_time': e['Call Time']} for e in events if e['date_obj'] and e['date_obj'] >= today}

        new_state = {"assignments": new_assignments, "event_details": new_details}

        # IDs contain the title, so carry the saved state over to the new ID of
        # any retitled event before diffing; otherwise it reads as a cancellation.
        current_assignments, current_details, old_names = event_matching.follow_renames(
            current_assignments, current_details, new_details)

        new_event_ids_globally = set(new_details.keys()) - set(current_details.keys())
        if new_event_ids_globally:
            global_new_events = [new_details[eid] for eid in new_event_ids_globally]
            state_changed = True

        for member in TEAM_MEMBERS:
            old_ids = set(current_assignments.get(member, []))
            new_ids = set(new_assignments[member])
            added_ids = new_ids - old_ids
            removed_ids_raw = old_ids - new_ids
            retained_ids = old_ids.intersection(new_ids)

            canceled_events = []
            for rid in removed_ids_raw:
                if rid in current_details:
                    event_date_str = current_details[rid]['date']
                    event_date = datetime.strptime(event_date_str, "%Y-%m-%d")
                    if event_date >= today:
                        canceled_events.append(current_details[rid])

            time_changed_events = []
            time_changed_ids = set()
            for eid in retained_ids:
                if eid in current_details and eid in new_details:
                    old_time = current_details[eid].get('call_time', '')
                    new_time = new_details[eid].get('call_time', '')
                    if old_time != new_time:
                        time_changed_ids.add(eid)
                        time_changed_events.append({
                            'name': new_details[eid]['name'],
                            'date': new_details[eid]['date'],
                            'old_time': old_time,
                            'new_time': new_time
                        })

            renamed_ids = retained_ids & old_names.keys()
            renamed_events = [{**new_details[eid], 'old_name': old_names[eid]} for eid in renamed_ids]

            if added_ids or canceled_events or time_changed_events or renamed_events:
                members_with_updates[member] = {
                    'added': added_ids,
                    'canceled': canceled_events,
                    'time_changed_ids': time_changed_ids,
                    'time_changed': time_changed_events,
                    'renamed_ids': renamed_ids,
                    'renamed': renamed_events
                }
                state_changed = True

        save_assignment_state(new_state)

    for run_mode in run_modes_to_execute:
        generated_pdfs = []
        print(f"\n--- Executing Mode: {run_mode} ---")

        if run_mode == 'update':
            if not state_changed:
                print("No schedule updates detected. Skipping update notifications.")
                continue

            if new_event_ids_globally:
                print("Globally new events detected. Sending broadcast to team.")
                master_filename = "pdfs/master_schedule.pdf"
                all_upcoming = [e for e in events if e['date_obj'] >= today]
                all_upcoming.sort(key=lambda x: x['date_obj'])
                generate_pdf("All Team", all_upcoming, today, master_filename, run_mode, new_event_ids=new_event_ids_globally)
                send_broadcast_email(team_emails, global_new_events, master_filename, is_dry_run)

            if members_with_updates:
                print("Schedule assignment updates detected. Sending specific updates to affected members.")
                for member, updates in members_with_updates.items():
                    if member in team_emails:
                        filename = f"pdfs/{member}_schedule.pdf"
                        all_highlight_ids = updates['added'] | updates['time_changed_ids'] | updates['renamed_ids']
                        generate_pdf(member, all_upcoming_events[member], today, filename, run_mode, new_event_ids=all_highlight_ids)
                        send_email(team_emails[member], member, today, filename, run_mode, is_dry_run, canceled_events=updates['canceled'], new_assignments=updates['added'], time_changed_events=updates['time_changed'], renamed_events=updates['renamed'])
                    else:
                        print(f"No email configured for {member}, skipping.")

                    if updates.get('canceled') and member in team_phones:
                        for ce in updates['canceled']:
                            member_text = f"Hi {member},\n\nYour shift for \"{ce['name']}\" on {ce['date']} has been CANCELLED.\n\nBest,\nCam-Bot"
                            send_imessage(team_phones[member], member_text, is_dry_run)

                            if "Cameron" in team_phones:
                                admin_text = f"Notification: {member} was just notified that their shift for \"{ce['name']}\" on {ce['date']} was cancelled."
                                send_imessage(team_phones["Cameron"], admin_text, is_dry_run)

        elif run_mode == 'avail_check':
            print("Running in Availability Check Mode.")
            current_avail_state = get_avail_state()
            new_avail_state = {}
            changes = []

            upcoming_events = [e for e in events if e['date_obj'] >= today]

            for e in upcoming_events:
                if not e['element_id']:
                    continue

                avail_str = e['Availability']
                if avail_str:
                    names = set([n.strip() for n in re.split(r'[,&]', avail_str) if n.strip()])
                else:
                    names = set()

                new_avail_state[e['element_id']] = list(names)

                old_names = set(current_avail_state.get(e['element_id'], []))
                added_names = names - old_names
                if added_names:
                    changes.append({
                        'event_name': e['Event'],
                        'date': e['Date'],
                        'call_time': e['Call Time'],
                        'sheet_row': e['sheet_row'],
                        'added_names': list(added_names)
                    })

            save_avail_state(new_avail_state)

            if changes:
                print(f"Found {len(changes)} new availability additions.")
                send_availability_email(changes, is_dry_run)
            else:
                print("No new availability found.")

        elif run_mode == 'admin':
            print("Running in Admin Mode: Sending batched email.")
            two_week_events = get_events_by_member(events, today, days_ahead=14)
            for member in TEAM_MEMBERS:
                filename = f"pdfs/{member}_schedule.pdf"
                generate_pdf(member, two_week_events[member], today, filename, run_mode)
                generated_pdfs.append(filename)
            send_admin_email(today, generated_pdfs, is_dry_run)

        elif run_mode == 'test':
            print("Running in Test Mode: Simulating 'update' mode for all members and sending batched to cjohnston@fccla.org")
            for member in TEAM_MEMBERS:
                filename = f"pdfs/{member}_schedule.pdf"
                all_ids_for_member = {e['element_id'] for e in all_upcoming_events[member]}
                generate_pdf(member, all_upcoming_events[member], today, filename, 'update', new_event_ids=all_ids_for_member)
                generated_pdfs.append(filename)
            send_test_email(today, generated_pdfs, is_dry_run)

        elif run_mode == 'daily_reminder':
            print("Running in Daily Reminder Mode.")
            todays_events = get_events_by_member(events, today, days_ahead=1)

            sent_any = False
            for member in TEAM_MEMBERS:
                if member in team_emails and todays_events[member]:
                    filename = f"pdfs/{member}_schedule.pdf"
                    generate_pdf(member, todays_events[member], today, filename, run_mode)
                    send_email(team_emails[member], member, today, filename, run_mode, is_dry_run)
                    sent_any = True
                elif member not in team_emails and todays_events[member]:
                    print(f"No email configured for {member}, skipping today's reminder.")

            if not sent_any:
                print("No events scheduled for today.")

        elif run_mode == 'imessage_test':
            print("Running in iMessage Test Mode.")
            if "Cameron" not in team_phones:
                print("Cameron's phone not configured. Cannot send test message.")
            else:
                upcoming_events = get_events_by_member(events, today, days_ahead=30)
                earliest_date = None
                for member in TEAM_MEMBERS:
                    for ev in upcoming_events[member]:
                        if earliest_date is None or ev['date_obj'] < earliest_date:
                            earliest_date = ev['date_obj']

                if not earliest_date:
                    msg_body = "This is a test message from Cam-Bot!\n\nThere are no upcoming events in the next 30 days to generate a sample digest."
                    send_imessage(team_phones["Cameron"], msg_body, is_dry_run)
                else:
                    target_date_events = get_events_by_member(events, earliest_date, days_ahead=1)
                    summary_lines = []
                    for member in TEAM_MEMBERS:
                        if member in team_phones and target_date_events[member]:
                            summary_lines.append(f"{member}:")
                            for ev in target_date_events[member]:
                                summary_lines.append(f"- {ev['Event']} @ {ev['Call Time']}")
                    formatted_date = earliest_date.strftime('%B %d')
                    msg_body = f"Test Message - Sample Digest for next active day ({formatted_date}):\n\nThe following team members are working:\n" + "\n".join(summary_lines)
                    send_imessage(team_phones["Cameron"], msg_body, is_dry_run)

        elif run_mode == 'imessage_reminder' or run_mode.startswith('imessage_reminder:'):
            print("Running in iMessage Reminder Mode.")

            if ':' in run_mode:
                # Dispatched by the catch-up guard, which already picked the window.
                window = run_mode.split(':', 1)[1]
            else:
                # Bare manual dispatch: honour a legacy CRON_SCHEDULE if one is
                # set, otherwise infer the window from the local clock.
                cron_schedule = os.environ.get('CRON_SCHEDULE', '')
                if cron_schedule == '0 3 * * *':
                    window = 'night'
                elif cron_schedule == '0 12 * * *':
                    window = 'morning'
                elif cron_schedule == '0 17 * * *':
                    window = 'day_before'
                else:
                    hour_local = datetime.now().hour
                    if hour_local >= 19:
                        window = 'night'
                    elif hour_local >= 14:
                        window = 'day_before'
                    else:
                        window = 'morning'

            print(f"Reminder window: {window}")
            is_night_cron = window == 'night'
            is_morning_cron = window == 'morning'
            is_day_before_cron = window == 'day_before'

            if is_day_before_cron:
                print("Day-before window. Checking for all shifts tomorrow...")
                target_date = today + timedelta(days=1)
                date_word = "tomorrow"
                in_window = lambda ev: True
            elif is_night_cron:
                print("Night window. Checking for tomorrow's early shifts (<= 7:00 AM)...")
                target_date = today + timedelta(days=1)
                date_word = "tomorrow"
                in_window = lambda ev: parse_time(ev['Call Time']) <= 420
            else:
                print("Morning window. Checking for today's regular shifts (> 7:00 AM)...")
                target_date = today
                date_word = "today"
                in_window = lambda ev: parse_time(ev['Call Time']) > 420

            target_events = {member: [e for e in evs if in_window(e)]
                             for member, evs
                             in get_events_by_member(events, target_date, days_ahead=1).items()}
            # Every event in this window, including ones with nobody on them.
            # get_events_by_member only sees events a team member is named on,
            # so an unstaffed event is invisible to it.
            all_window_events = [e for e in get_events_in_range(events, target_date, days_ahead=1)
                                 if in_window(e)]

            summary_lines = []
            unreachable_lines = []
            for member in TEAM_MEMBERS:
                member_events = target_events.get(member)
                if not member_events:
                    continue
                if member not in team_phones:
                    print(f"No phone configured for {member}, skipping {date_word}'s iMessage.")
                    unreachable_lines += [f"- {ev['Event']} @ {ev['Call Time']} "
                                          f"({member} has no number on file)"
                                          for ev in member_events]
                    continue

                msg_body = f"Hi {member},\n\nJust a quick reminder you have an event {date_word}:\n"
                summary_lines.append(f"{member}:")
                for ev in member_events:
                    msg_body += f"- {ev['Event']} @ {ev['Call Time']}\n"
                    summary_lines.append(f"- {ev['Event']} @ {ev['Call Time']}")
                msg_body += "\nHave a great shift!\nBest,\nCam-Bot"

                send_imessage(team_phones[member], msg_body, is_dry_run)

            # Events with nobody from the team on them get no reminder of their
            # own, so the digest is the only thing that will surface them.
            unstaffed_lines = [f"- {e['Event']} @ {e['Call Time']}{unstaffed_note(e)}"
                               for e in all_window_events if not assigned_members(e)]

            if not all_window_events:
                print(f"No events scheduled for {date_word}.")
            elif "Cameron" not in team_phones:
                print("Cameron's phone not configured. Skipping summary message.")
            else:
                # At least one of these is non-empty whenever there are events:
                # an event either has team members on it (reachable or not), or
                # it has none and counts as unstaffed.
                parts = [f"Summary ({date_word.capitalize()}):"]
                if summary_lines:
                    parts.append("The following team members are working:")
                    parts += summary_lines
                if unstaffed_lines:
                    parts += ["", f"\u26a0\ufe0f Nobody assigned {date_word}:"] + unstaffed_lines
                if unreachable_lines:
                    parts += ["", "\u26a0\ufe0f Assigned but not textable:"] + unreachable_lines
                if target_date.weekday() == 6:  # Sunday
                    parts += ["", f"\U0001f4fa {get_sunday_status(target_date)}"]
                send_imessage(team_phones["Cameron"], "\n".join(parts), is_dry_run)

        elif run_mode == 'weekly':
            print("Running in Weekly Mode.")
            two_week_events = get_events_by_member(events, today, days_ahead=14)
            for member in TEAM_MEMBERS:
                if member in team_emails:
                    filename = f"pdfs/{member}_schedule.pdf"
                    generate_pdf(member, two_week_events[member], today, filename, run_mode)
                    send_email(team_emails[member], member, today, filename, run_mode, is_dry_run)
                else:
                    print(f"No email configured for {member}, skipping.")

    # Record which daily windows actually ran so a later run today does not
    # repeat them. Written only once every mode has finished, so a crash
    # part-way through leaves the window due and the next run retries it.
    if fired_windows:
        if is_dry_run:
            print(f"Dry run - not recording windows {fired_windows} as sent.")
        else:
            today_str = datetime.now().strftime('%Y-%m-%d')
            for key in fired_windows:
                window_state[key] = today_str
            save_window_state(window_state_file, window_state)
            print(f"Recorded windows {fired_windows} as sent for {today_str}.")

    if FAILED_TEXTS:
        # After the state is saved, so nobody else is texted twice; the failed run is what raises the alarm.
        sys.exit(f"{len(FAILED_TEXTS)} text(s) could not be sent, to: {', '.join(FAILED_TEXTS)}")
