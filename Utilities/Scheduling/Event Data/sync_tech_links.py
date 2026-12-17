"""
Publishes the links in the Tech column (J) of the master Tech Schedule
Google Sheet to tech_links.json, so the Tech Info page (index.html) can
show them as buttons on the matching event.

The page reads the sheet through the public gviz feed, which returns only
a cell's text: the target of a smart chip, a linked word or a HYPERLINK()
formula is dropped. Only the Sheets API has it. (A bare URL typed into the
cell is still in the text, so the page handles that one on its own.)

Entries are identified by date + event name + tech text, not by row number,
because rows move. If any of the three is edited, the page ignores the old
entry until the next run instead of putting a link on the wrong event.

Auth:
    GDRIVE_SERVICE_ACCOUNT_JSON  Sheets read

Env:
    DRY_RUN   "1" (default) = print the links, write nothing.
              "0" = write tech_links.json.
"""

import json
import os
import sys

from sync_calendar_notes import SHEET_ID, get_sheet_props, get_sheets_service

TECH_COLUMN_INDEX = 9          # 0-based, column J
OUTPUT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           'tech_links.json')
FIELDS = ('sheets.data.rowData.values(formattedValue,hyperlink,'
          'textFormatRuns(startIndex,format.link.uri),'
          'chipRuns(startIndex,chip.richLinkProperties.uri))')


def _run_links(text, runs, get_uri):
    """Return [(start, text, url)]. A run lasts until the next one starts;
    the API counts in UTF-16 units, so slice the encoded text."""
    encoded = text.encode('utf-16-le')
    merged = []
    for run in runs:
        start, uri = run.get('startIndex', 0), get_uri(run)
        if merged and merged[-1][1] == uri:
            continue           # same link, only the formatting changed
        merged.append((start, uri))

    links = []
    for i, (start, uri) in enumerate(merged):
        end = merged[i + 1][0] if i + 1 < len(merged) else len(encoded) // 2
        label = encoded[start * 2:end * 2].decode('utf-16-le', 'replace').strip()
        if uri and label:
            links.append((start, label, uri))
    return links


def cell_links(cell):
    """Return [{text, url}] for every web link in a cell, in reading order."""
    text = cell.get('formattedValue') or ''
    links = _run_links(
        text, cell.get('chipRuns', []),
        lambda r: r.get('chip', {}).get('richLinkProperties', {}).get('uri'))
    links += _run_links(
        text, cell.get('textFormatRuns', []),
        lambda r: r.get('format', {}).get('link', {}).get('uri'))
    if not links and cell.get('hyperlink') and text.strip():
        links = [(0, text.strip(), cell['hyperlink'])]
    return [{'text': label, 'url': url} for _start, label, url in sorted(links)
            if url.lower().startswith(('http://', 'https://'))]


def collect(row_data):
    entries = []
    for row in row_data:
        cells = row.get('values', [])
        if len(cells) <= TECH_COLUMN_INDEX:
            continue
        tech = cells[TECH_COLUMN_INDEX]
        links = cell_links(tech)
        if links:
            entries.append({
                'date': cells[0].get('formattedValue', ''),
                'event': cells[1].get('formattedValue', ''),
                'tech': tech['formattedValue'],
                'links': links,
            })
    return entries


def main():
    service = get_sheets_service()
    if not service:
        print("GDRIVE_SERVICE_ACCOUNT_JSON not set; cannot read the links.")
        sys.exit(1)

    title, _count = get_sheet_props(service)
    result = service.spreadsheets().get(
        spreadsheetId=SHEET_ID, ranges=[f"'{title}'!A:J"], fields=FIELDS,
    ).execute()
    entries = collect(result['sheets'][0]['data'][0].get('rowData', []))

    for entry in entries:
        for link in entry['links']:
            print(f"  {entry['date']}  {entry['event']!r}: {link['text']!r} -> {link['url']}")
    print(f"{len(entries)} event(s) with links in the Tech column.")

    if os.environ.get('DRY_RUN', '1') == '1':
        print("DRY RUN: nothing written. Set DRY_RUN=0 to apply.")
        return
    with open(OUTPUT_FILE, 'w') as f:
        json.dump(entries, f, indent=2, ensure_ascii=False)
        f.write('\n')


if __name__ == '__main__':
    main()
