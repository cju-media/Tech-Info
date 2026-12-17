import os
import json
import re
from datetime import datetime, timedelta
from googleapiclient.discovery import build
import dateutil.parser
import pypdf
import time
import random
from google import genai
from google.genai import types

ROOT_FOLDER_ID = '1LW_e2qjwXiI5m-TOqbLiuurTO7XzZ4OT'

# The two ministers, as they're printed in the order of service. Gemini is only
# trusted to spot that they're speaking: it has made up surnames for them
# ("Rev. Laura Vance Fry", "Rev. Michael Livingston") or dropped them, so every
# LAV line naming either one is rewritten to these.
# (lav, first name, surname, full name)
MINISTERS = [
    ('1', 'laura', 'fregin', 'Rev. Laura Vail Fregin'),
    ('2', 'michael', 'lehman', 'Rev. Michael Lehman'),
]

# Staff the scripts often refer to by first name or initials alone, so their full
# name may not be printed anywhere in that week's text. Matched against the whole
# name on a LAV line, so "Claire Smith" is left alone.
STAFF_SHORT_NAMES = {
    'claire': 'Claire Kelly',
    'ck': 'Claire Kelly',
}

# Bump when the speaker instructions in get_speaker_info change, so scripts that
# were already read get read once more even though the doc itself hasn't changed.
SPEAKER_RULES_VERSION = 3


def normalize_speaker_info(speaker_info):
    """Rewrite each 'LAVn: ...' line naming one of the MINISTERS to that
    minister's full name. A line counts as naming them if it has their real
    surname, or their first name on their own LAV (Laura on LAV1, Michael on
    LAV2, the way the prompt assigns them), so a guest Michael on LAV3 keeps
    his own name. STAFF_SHORT_NAMES are spelled out too. Other lines are left as
    they are."""
    if not speaker_info:
        return speaker_info
    out = []
    for line in speaker_info.split('\n'):
        m = re.match(r'^(\s*LAV(\d+):\s*)(.*?)\s*$', line)
        if m:
            lav, name = m.group(2), m.group(3).lower()
            for slot, first, last, full in MINISTERS:
                if re.search(rf'\b{last}\b', name) or (lav == slot and re.search(rf'\b{first}\b', name)):
                    line = m.group(1) + full
                    break
            else:
                if name in STAFF_SHORT_NAMES:
                    line = m.group(1) + STAFF_SHORT_NAMES[name]
        out.append(line)
    return '\n'.join(out)


def fix_lav_total(speaker_info):
    """Make the 'Speakers - N Lavs total' heading match the LAV lines under it, so
    people listed on a lectern or handheld mic aren't counted."""
    lavs = len(re.findall(r'^\s*LAV\d+:', speaker_info, re.MULTILINE))
    return re.sub(r'(Speakers - )\d+( Lavs? total)', rf'\g<1>{lavs}\g<2>', speaker_info, count=1)


from google.oauth2 import service_account

def get_drive_service():
    service_account_json = os.environ.get('GDRIVE_SERVICE_ACCOUNT_JSON')
    api_key = os.environ.get('GDRIVE_API_KEY')

    if service_account_json:
        try:
            creds_dict = json.loads(service_account_json)
            creds = service_account.Credentials.from_service_account_info(
                creds_dict, scopes=['https://www.googleapis.com/auth/drive.readonly']
            )
            return build('drive', 'v3', credentials=creds)
        except Exception as e:
            print(f"Error parsing GDRIVE_SERVICE_ACCOUNT_JSON: {e}")
            exit(1)

    if api_key:
        return build('drive', 'v3', developerKey=api_key)

    print("Error: Neither GDRIVE_SERVICE_ACCOUNT_JSON nor GDRIVE_API_KEY environment variable is set.")
    print("Please follow the instructions to create a Google Cloud Service Account and add its JSON key to your GitHub Secrets.")
    exit(1)
def list_files_recursive(service, folder_id):
    files = []
    page_token = None
    while True:
        try:
            results = service.files().list(
                q=f"'{folder_id}' in parents and trashed = false",
                fields="nextPageToken, files(id, name, mimeType, parents)",
                pageToken=page_token,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True
            ).execute()

            items = results.get('files', [])
            for item in items:
                if item['mimeType'] == 'application/vnd.google-apps.folder':
                    files.extend(list_files_recursive(service, item['id']))
                else:
                    item['parent_folder_id'] = folder_id
                    files.append(item)

            page_token = results.get('nextPageToken')
            if not page_token:
                break
        except Exception as e:
            print(f"Error accessing folder {folder_id}: {e}")
            break
    return files
# Services named for a day rather than a date ("Christmas Eve 2026- 8pm").
HOLIDAY_DATES = [
    (r'\bchristmas\s+eve\b', 12, 24),
    (r'\bchristmas\s+day\b', 12, 25),
]


def extract_date(text):
    if not text:
        return None
    for pattern, month, day in HOLIDAY_DATES:
        if re.search(pattern, text, re.IGNORECASE):
            year_match = re.search(r'\b(20\d{2})\b', text)
            year = int(year_match.group(1)) if year_match else datetime.now().year
            return datetime(year, month, day).strftime('%Y-%m-%d')
    patterns = [
        r'\b\d{4}-\d{1,2}-\d{1,2}\b', # YYYY-MM-DD
        r'\b\d{1,2}-\d{1,2}-\d{2,4}\b', # MM-DD-YY or MM-DD-YYYY
        r'\b\d{1,2}\.\d{1,2}\.\d{2,4}\b', # MM.DD.YY
        r'\b\d{1,2}/\d{1,2}/\d{2,4}\b', # MM/DD/YY
        r'\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? \d{1,2}(?:st|nd|rd|th)?(?:,? \d{4})?\b'
    ]

    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            date_str = match.group(0)
            date_str = re.sub(r'(\d+)(st|nd|rd|th)', r'\1', date_str)
            # Tolerate misspelled month names ("Decmber 20, 2026"): the pattern
            # only needs the first three letters, so parse on those.
            date_str = re.sub(r'^([A-Za-z]{3})[a-z]*\.?', r'\1', date_str)
            try:
                dt = dateutil.parser.parse(date_str)
                if dt.year == 1900 or dt.year < 2000:
                    dt = dt.replace(year=datetime.now().year)
                return dt.strftime('%Y-%m-%d')
            except:
                pass
    return None


def script_key(name):
    """The worship_scripts.json key for a script doc: its date ("2026-12-27"),
    plus the time when the name has one ("2026-12-24 8pm", "2026-12-24 5:30pm"),
    so Christmas Eve's scripts don't overwrite each other. The time is
    read the same way service_keys.py reads an OW's."""
    date_str = extract_date(name)
    if not date_str:
        return None
    m = re.search(r'(\d{1,2})(?::?(\d{2}))?\s*(am|pm)\b', name, re.IGNORECASE)
    if not m or not (1 <= int(m.group(1)) <= 12):
        return date_str
    minutes = m.group(2) if m.group(2) and m.group(2) != '00' else ''
    return f"{date_str} {int(m.group(1))}{':' + minutes if minutes else ''}{m.group(3).lower()}"


def get_speaker_info(text, date_str):
    """Returns (is_communion, coffee_hour_room, speaker_info_html). is_communion is
    None if Gemini couldn't be reached, so the caller can fall back to the keyword
    heuristic. coffee_hour_room is None if there's no Coffee Hour mention this week
    (or Gemini was unreachable)."""
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        print("No GEMINI_API_KEY found, skipping speaker info extraction.")
        return None, None, None

    # 1. Calculate a dynamic delay to stay under the 250,000 TPM limit
    # (Approx. 4 characters = 1 token). We calculate how much of our TPM bucket
    # this massive text consumes and wait that proportion of 60 seconds.
    char_count = len(text)
    estimated_tokens = int(char_count / 4)
    print(f"[Gemini] Full PDF size: {char_count} chars (~{estimated_tokens} tokens).")

    # Calculate delay (Minimum 15 seconds, maximum 50 seconds based on file size)
    safe_delay = max(15, min(50, int((estimated_tokens / 250000) * 60) + 5))
    print(f"[Gemini] Resting for {safe_delay}s to safeguard the TPM rate limit...")
    time.sleep(safe_delay)

    # 2. Configure the client to fail fast using an explicit timeout (e.g., 30,000 milliseconds)
    from google.genai import types
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=600000) # Prevents 15-minute hanging
    )
    model_name = 'gemini-3.5-flash'

    prompt = f"""
    You are analyzing the full script for one Sunday worship service. Do two things:

    1. Determine whether this service includes Communion (also called the Eucharist,
       the Lord's Supper, or the Lord's Table). Look at the *content* of the order of
       service, not just whether the literal word "Communion" appears - this church's
       script sometimes labels the section "The Eucharist and Blessings", "Sharing of
       the Bread and the Cup", or similar sacramental language instead of the word
       "Communion" itself. If the service includes any such element, treat it as
       Communion.

    2. Look in the "Life at First Church" announcements section for the sentence
       inviting people to Coffee Hour, and extract ONLY the room/location named in
       it (e.g. "Mayflower Courtyard"). If there is no Coffee Hour mention that week,
       use "None".

    3. List EVERY person who has a speaking part anywhere in the service, from the
       first page to the last. Each of them needs a lav, unless the script's own
       mic notes say otherwise (see "Mic notes" below).
       The "Preaching" and "Worship Leading" (or Worship Leaders) lines on the first
       page are only a starting point: they often leave out people who speak later.
       Go through the whole script section by section and also include anyone who:
       - is named or initialed beside a spoken section, such as the Words of
         Gathering, candle lighting, a prayer, a reading, the Invitation to
         Generosity, a children's message or the Blessing (e.g. "Words of Gathering
         CK and Emma Hawkes" means both of them speak);
       - has lines of their own, marked with a name or initials and a colon
         (e.g. "Emma: ..." or "CK: ...").
       People are often called by their full name in one place and by first name or
       initials in another ("Rev. Jerod Yates", "Jerod", "JY"). Match these up, list
       each person only once, and use the fullest form of the name in the text.
       LVF is Rev. Laura Vail Fregin, ML is Rev. Michael Lehman, and CK or Claire is
       Claire Kelly.

       Do NOT include:
       - people who only play, sing, conduct or direct music, light candles, or serve
         as deacons or ushers, unless they also have spoken words;
       - people only mentioned in an announcement, or invited up during the
         announcements to share something;
       - authors, composers, artists, Bible characters, or groups such as "All",
         "Both" or "Choir";
       - anyone the script says is away.

       Instead of just listing the names, you need to assign them to microphones based on these rules:
       - If Rev. Laura Vail Fregin is speaking, she is always LAV1. Write her name
         exactly as "Rev. Laura Vail Fregin".
       - If Rev. Michael Lehman is speaking, he is always LAV2. Write his name
         exactly as "Rev. Michael Lehman".
       - Apart from the names given above, copy every speaker's name exactly as
         printed in the text. Never guess or complete a name that isn't written there.
       - Any additional speakers should be numbered sequentially in any order (LAV3, LAV4, etc.).

       Mic notes: some scripts, mostly for special services, say which microphones
       are planned, e.g. "2 Minister Mics", "All Speakers from Lectern", "2 handheld
       mics on stands for Quintet to speak", "3 Minister Lavs" or "Scott stage left
       mic #7". When there are notes like these, follow them:
       - "Minister Mics" and "Minister Lavs" are lavs.
       - A speaker the notes put on the lectern mic, a handheld or a mic on a stand
         gets NO LAV line. List them on a "Lectern:" or "Handheld:" line instead,
         with any mic numbers given. Ministers with a minister mic keep their LAV
         line even if a note says all speakers use the lectern.
       - If the notes give a number of lavs but don't say who wears them, don't
         guess: still give every speaker who isn't on another mic a LAV line.
       - Add a "Script mic notes:" line copying the notes about speakers' mics.
       - Mics only for singing or instruments don't count. Leave them out.
       A stage direction that only says where someone stands, such as "[Jerod to
       lectern]", is NOT a mic note: that person still gets a LAV line.
       If there are no mic notes, leave out the "Lectern:", "Handheld:" and
       "Script mic notes:" lines completely.

    Format the output EXACTLY like this, on multiple lines, with nothing before the
    first line and nothing after the last:
    Communion: [Yes or No]
    CoffeeHour: [Room name, or None]
    <strong>Speakers - [X] Lavs total</strong>
    LAV1: [Name]
    LAV2: [Name]
    LAV3: [Name]
    Lectern: [Names, only if the mic notes put them there]
    Handheld: [Names and mic numbers, only if the mic notes put them there]
    Script mic notes: [only if there are any]

    Text:
    {text}
    """

    # User requested: "Only use Gemini 3.5 flash once per request"
    try:
        print(f"[Gemini] Requesting analysis for {date_str}...")
        response = client.models.generate_content(
            model=model_name,
            contents=prompt
        )

        if response and response.text:
            result = response.text.strip()
            print(f"[Gemini] Successfully parsed: {result}")

            is_communion = None
            coffee_hour_room = None
            lines = result.split('\n')

            if lines and lines[0].strip().lower().startswith('communion:'):
                is_communion = 'yes' in lines[0].lower()
                lines = lines[1:]

            if lines and lines[0].strip().lower().startswith('coffeehour:'):
                room = lines[0].split(':', 1)[1].strip()
                coffee_hour_room = None if room.lower() == 'none' else room
                lines = lines[1:]

            # Whatever's left (the LAV assignment block) is what downstream
            # consumers of speakerInfo expect.
            result = fix_lav_total(normalize_speaker_info('\n'.join(lines).strip()))

            return is_communion, coffee_hour_room, result

    except Exception as e:
        error_msg = str(e)
        print(f"[Gemini] API error: {error_msg}")

    print(f"[Gemini] Failed to process {date_str}.")
    return None, None, None

def extract_pdf_info(pdf_path, date_str):
    is_communion = False
    coffee_hour_room = None
    speaker_info = None
    try:
        reader = pypdf.PdfReader(pdf_path)
        if len(reader.pages) > 0:
            full_text = ""
            for page in reader.pages:
                page_text = page.extract_text()
                if page_text:
                    full_text += page_text + "\n"

            gemini_is_communion = None
            if full_text:
                gemini_is_communion, coffee_hour_room, speaker_info = get_speaker_info(full_text, date_str)

            if gemini_is_communion is not None:
                is_communion = gemini_is_communion
            else:
                # Gemini wasn't available (missing key or API error) - fall back to a
                # broader, case-insensitive keyword scan of the whole document instead
                # of just the cover page, covering the phrasings this church actually uses.
                COMMUNION_KEYWORDS = ['communion', 'eucharist', "lord's supper", "lord's table"]
                lower_text = full_text.lower()
                is_communion = any(keyword in lower_text for keyword in COMMUNION_KEYWORDS)
                print(f"[Fallback] Gemini unavailable for {date_str}; keyword heuristic set isCommunion={is_communion}")
    except Exception as e:
        print(f"Error reading PDF {pdf_path}: {e}")
    return is_communion, coffee_hour_room, speaker_info

def easter_date(year):
    """Gregorian Easter Sunday (anonymous Gregorian / Meeus algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return datetime(year, month, day + 1)


def advent_sunday(year):
    """First Sunday of Advent: the fourth Sunday before Christmas Day."""
    christmas = datetime(year, 12, 25)
    # Sunday on or before Dec 24, then back three more weeks.
    last_sunday = christmas - timedelta(days=(christmas.weekday() + 1) % 7 or 7)
    return last_sunday - timedelta(weeks=3)


def season_range(season, year):
    """(start, end) of a liturgical season named for `year`, or None."""
    easter = easter_date(year)
    if season == 'advent':
        return advent_sunday(year), datetime(year, 12, 24)
    if season == 'christmas':
        return datetime(year, 12, 24), datetime(year + 1, 1, 5)
    if season == 'epiphany':
        return datetime(year, 1, 6), easter - timedelta(days=47)   # through Shrove Tuesday
    if season == 'lent':
        return easter - timedelta(days=46), easter - timedelta(days=1)  # Ash Wed - Holy Saturday
    if season == 'holy week':
        return easter - timedelta(days=7), easter - timedelta(days=1)
    if season == 'easter':
        return easter, easter + timedelta(days=48)
    if season == 'pentecost':
        # Pentecost Sunday itself, matching how series folders have been named
        # (e.g. "Eastertide and Pentecost 2026 (April 12-May 24)").
        pentecost = easter + timedelta(days=49)
        return pentecost, pentecost
    return None


# Order matters: "holy week" before anything else that might share words.
SEASON_PATTERNS = [
    ('advent', r'\badvent'),
    ('christmas', r'\bchristmas'),          # Christmas, Christmastide
    ('epiphany', r'\bepiphany'),
    ('lent', r'\blent(?:en)?\b'),
    ('holy week', r'\bholy\s+week\b'),
    ('easter', r'\beaster'),                # Easter, Eastertide
    ('pentecost', r'\bpentecost'),
]


def infer_season_range(text):
    """Work out a series folder's dates from liturgical season names and a year,
    e.g. "Advent-Christmastide 2026" -> (2026-11-29, 2027-01-05).

    Returns (None, None) unless the name has both a 4-digit year and at least one
    recognised season. Several seasons in one name span from the earliest start
    to the latest end.
    """
    if not text:
        return None, None
    year_match = re.search(r'\b(20\d{2})\b', text)
    if not year_match:
        return None, None
    year = int(year_match.group(1))
    lowered = text.lower()
    seasons = [season for season, pattern in SEASON_PATTERNS if re.search(pattern, lowered)]
    # The year names the series' start: in "Christmas-Epiphany 2026" the
    # Epiphany part falls in January 2027.
    rolls_over = 'advent' in seasons or 'christmas' in seasons
    ranges = [season_range(season, year + 1 if rolls_over and season not in ('advent', 'christmas') else year)
              for season in seasons]
    ranges = [r for r in ranges if r]
    if not ranges:
        return None, None
    return min(r[0] for r in ranges), max(r[1] for r in ranges)


def parse_date_range(text):
    # Try to find (Start Date - End Date)
    match = re.search(r'\((.*?)-(.*?)\)', text)
    if match:
        try:
            start_dt = dateutil.parser.parse(match.group(1).strip())
            end_dt = dateutil.parser.parse(match.group(2).strip())

            # Fallback for missing year logic
            if start_dt.year == 1900 or start_dt.year < 2000:
                start_dt = start_dt.replace(year=datetime.now().year)
            if end_dt.year == 1900 or end_dt.year < 2000:
                end_dt = end_dt.replace(year=datetime.now().year)

            return start_dt, end_dt
        except:
            pass

    # Try just looking for two dates in the string if the format is slightly different
    dates = []
    # Match basic date patterns
    for date_match in re.finditer(r'\d{1,2}/\d{1,2}/\d{2,4}', text):
        try:
            dt = dateutil.parser.parse(date_match.group(0))
            if dt.year == 1900 or dt.year < 2000:
                dt = dt.replace(year=datetime.now().year)
            dates.append(dt)
        except:
            pass

    if len(dates) >= 2:
        return min(dates), max(dates)

    # No explicit dates: fall back to season names ("Advent-Christmastide 2026").
    start_dt, end_dt = infer_season_range(text)
    if start_dt and end_dt:
        return start_dt, end_dt

    return None, None
def get_files_in_folder(service, folder_id):
    files = []
    page_token = None
    while True:
        try:
            results = service.files().list(
                q=f"'{folder_id}' in parents and trashed = false",
                fields="nextPageToken, files(id, name, mimeType, shortcutDetails, modifiedTime)",
                pageToken=page_token,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True
            ).execute()
            files.extend(results.get('files', []))
            page_token = results.get('nextPageToken')
            if not page_token:
                break
        except Exception as e:
            print(f"Error accessing folder {folder_id}: {e}")
            break
    return files
def main():
    if not os.environ.get('GDRIVE_API_KEY') and not os.environ.get('GDRIVE_SERVICE_ACCOUNT_JSON'):
        with open('worship_scripts.json', 'w') as out:
            json.dump({}, out)
        print("Created empty worship_scripts.json for testing")
        return

    service = get_drive_service()

    # Add this before hitting Gemini:
    print("[System] Adding startup jitter to bypass shared IP rate-limiting blocks...")
    time.sleep(random.randint(10, 30))

    print("Fetching series folders from Google Drive root...")

    # We should search for any folder within the shared drive
    # But since it's a specific folder we want to search in, let's stick to ROOT_FOLDER_ID.
    # Wait, the user said: "Make sure it is looking in this folder: https://drive.google.com/drive/u/0/folders/1LW_e2qjwXiI5m-TOqbLiuurTO7XzZ4OT"
    # That is exactly what ROOT_FOLDER_ID is set to.

    # Maybe the folder has folders inside it that we aren't finding because they are shortcuts?
    # Let's ensure we fetch shortcuts too. Or maybe we need `supportsAllDrives=True`.

    folders = []
    page_token = None
    while True:
        try:
            results = service.files().list(
                q=f"'{ROOT_FOLDER_ID}' in parents and trashed = false",
                fields="nextPageToken, files(id, name, mimeType, shortcutDetails, modifiedTime)",
                pageToken=page_token,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True
            ).execute()
            folders.extend(results.get('files', []))
            page_token = results.get('nextPageToken')
            if not page_token:
                break
        except Exception as e:
            print(f"Error accessing folder {ROOT_FOLDER_ID}: {e}")
            break


    print(f"Discovered {len(folders)} files/folders.")
    print("--- RAW DISCOVERED FILES ---")
    for folder in folders:
        print(f"Name: {folder.get('name')}, MimeType: {folder.get('mimeType')}")
    print("----------------------------")
    now = datetime.now()
    active_folders = []

    for folder in folders:
        if 'folder' in folder['mimeType'] or 'shortcut' in folder['mimeType']:
            start_dt, end_dt = parse_date_range(folder['name'])
            if start_dt and end_dt:
                if now.date() <= end_dt.date(): # Only filter out old series folders, allow future ones
                    print(f"Found active folder: {folder['name']} "
                          f"({start_dt.date()} to {end_dt.date()})")
                    active_folders.append(folder)
            else:
                print(f"Skipping folder with no dates or season+year in its name: {folder['name']}")


    worship_scripts = {}
    if os.path.exists('worship_scripts.json'):
        try:
            with open('worship_scripts.json', 'r') as f:
                worship_scripts = json.load(f)
                # Handle old format which was just string paths
                for k, v in worship_scripts.items():
                    if isinstance(v, str):
                        worship_scripts[k] = {'path': v, 'modifiedTime': None}
        except:
            pass
    worship_scripts_new = {}


    output_dir = 'service-scripts'
    os.makedirs(output_dir, exist_ok=True)

    for active_folder in active_folders:
        print(f"Searching docs in: {active_folder['name']}")

        target_id = active_folder['id']
        if active_folder['mimeType'] == 'application/vnd.google-apps.shortcut':
            target_id = active_folder.get('shortcutDetails', {}).get('targetId', target_id)

        docs = []
        page_token = None
        while True:
            try:
                results = service.files().list(
                    q=f"'{target_id}' in parents and trashed = false",
                    fields="nextPageToken, files(id, name, mimeType, shortcutDetails, modifiedTime)",
                    pageToken=page_token,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True
                ).execute()
                docs.extend(results.get('files', []))
                page_token = results.get('nextPageToken')
                if not page_token:
                    break
            except Exception as e:
                print(f"Error accessing folder {target_id}: {e}")
                break

        print(f"  {len(docs)} item(s) in {active_folder['name']}")
        for doc in docs:
            if doc['mimeType'] != 'application/vnd.google-apps.document':
                print(f"  [Skip] '{doc['name']}': not a Google Doc ({doc['mimeType']})")
                continue
            date_str = script_key(doc['name'])
            if not date_str:
                print(f"  [Skip] '{doc['name']}': no parseable date in name")
                continue
            if dateutil.parser.parse(date_str.split(' ')[0]).date() < now.date():
                print(f"  [Skip] '{doc['name']}': date {date_str} is in the past")
                continue

            modified_time = doc.get('modifiedTime')

            # Check against previous state
            should_download = True
            if date_str in worship_scripts:
                old_modified_time = worship_scripts[date_str].get('modifiedTime')

                # Only download/process if the file is new/modified, or was last
                # read under older speaker rules (hand-edited entries keep their list)
                rules_current = (worship_scripts[date_str].get('manualOverride')
                                 or worship_scripts[date_str].get('speakerRulesVersion') == SPEAKER_RULES_VERSION)
                if old_modified_time == modified_time and rules_current:
                    # File hasn't changed, skip download but keep in new state
                    # Ensure we don't lose old custom properties if they aren't fully merged.
                    # Actually, worship_scripts[date_str] already has everything from the file.
                    worship_scripts_new[date_str] = worship_scripts[date_str]
                    # Fix names Gemini got wrong on an earlier run, without
                    # spending a Gemini call (hand-edited entries are left alone).
                    entry = worship_scripts_new[date_str]
                    if not entry.get('manualOverride') and entry.get('speakerInfo'):
                        entry['speakerInfo'] = normalize_speaker_info(entry['speakerInfo'])
                    print(f"Skipping {date_str} (No changes since last run)")
                    should_download = False

            if should_download:
                try:
                    pdf_path = f"{output_dir}/{date_str}.pdf"
                    request = service.files().export_media(fileId=doc['id'], mimeType='application/pdf')
                    pdf_content = request.execute()
                    with open(pdf_path, 'wb') as pdf_file:
                        pdf_file.write(pdf_content)

                    is_communion, coffee_hour_room, speaker_info = extract_pdf_info(pdf_path, date_str)

                    # Save URL encoded path for the web and modifiedTime
                    new_entry = {
                        'path': pdf_path,
                        'modifiedTime': modified_time,
                        'isCommunion': is_communion,
                        'coffeeHourRoom': coffee_hour_room,
                        'speakerInfo': speaker_info
                    }
                    if speaker_info is not None:
                        new_entry['speakerRulesVersion'] = SPEAKER_RULES_VERSION

                    # Preserve manual overrides and other keys if they exist
                    if date_str in worship_scripts:
                        old_entry = worship_scripts[date_str]
                        if old_entry.get('manualOverride'):
                            new_entry['manualOverride'] = True
                            new_entry['speakerInfo'] = old_entry.get('speakerInfo', speaker_info)
                            if 'customNotes' in old_entry:
                                new_entry['customNotes'] = old_entry['customNotes']
                        elif speaker_info is None and old_entry.get('speakerInfo'):
                            # Gemini was unavailable: keep the last good list. With no
                            # speakerRulesVersion on it, the next run tries again.
                            new_entry['speakerInfo'] = normalize_speaker_info(old_entry['speakerInfo'])
                            new_entry['isCommunion'] = old_entry.get('isCommunion', is_communion)
                        # coffeeHourRoom has no manual-override flag of its own;
                        # only fall back to the previously recorded value when
                        # this run didn't extract one at all.
                        if coffee_hour_room is None and old_entry.get('coffeeHourRoom'):
                            new_entry['coffeeHourRoom'] = old_entry['coffeeHourRoom']
                        if 'youtubeDescriptionModifiedTime' in old_entry:
                            new_entry['youtubeDescriptionModifiedTime'] = old_entry['youtubeDescriptionModifiedTime']

                    worship_scripts_new[date_str] = new_entry
                    print(f"Downloaded upcoming script for {date_str}: {pdf_path}")
                    print(f"[Record] Recorded into repo JSON for {date_str}: isCommunion={is_communion}, coffeeHourRoom='{coffee_hour_room}', speakerInfo='{speaker_info}'")
                except Exception as e:
                    print(f"Error downloading {doc['name']}: {e}")
                    # Keep old data if it fails
                    if date_str in worship_scripts:
                        worship_scripts_new[date_str] = worship_scripts[date_str]

    with open('worship_scripts.json', 'w') as out:
        json.dump(worship_scripts_new, out, indent=2)
    print(f"Saved {len(worship_scripts_new)} scripts to worship_scripts.json")

    # Cleanup old scripts
    for filename in os.listdir(output_dir):
        if filename.endswith('.pdf'):
            date_str = filename[:-4]
            if date_str not in worship_scripts_new:
                file_path = os.path.join(output_dir, filename)
                try:
                    os.remove(file_path)
                    print(f"Deleted old script: {file_path}")
                except Exception as e:
                    print(f"Error deleting old script {file_path}: {e}")

if __name__ == '__main__':
    main()
