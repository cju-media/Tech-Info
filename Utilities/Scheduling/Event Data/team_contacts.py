"""The team's emails and phone numbers. They are not in this repository, which is public.

They are read from the TEAM_CONTACTS_JSON secret (GitHub's own machines) or, on Studio Mini,
from ~/.config/fccla/team-contacts.json. Both hold {"emails": {name: ...}, "phones": {name: ...}}.
To change one: edit that file on Studio Mini, then run
    gh secret set TEAM_CONTACTS_JSON --repo cju-media/Tech-Info < ~/.config/fccla/team-contacts.json

Never print what these return: this repository's run logs are public too.
"""
import json
import os

FILE = os.path.expanduser('~/.config/fccla/team-contacts.json')


def load():
    text = os.environ.get('TEAM_CONTACTS_JSON')
    if not text:
        try:
            with open(FILE, encoding='utf-8') as f:
                text = f.read()
        except OSError:
            raise RuntimeError(f'No team contacts: TEAM_CONTACTS_JSON is not set and {FILE} is missing') from None
    try:
        data = json.loads(text)
        return {'emails': dict(data['emails']), 'phones': dict(data['phones'])}
    except (ValueError, KeyError, TypeError):
        raise RuntimeError('The team contacts are not in the expected form (see team_contacts.py)') from None


def emails():
    return load()['emails']


def phones():
    return load()['phones']


def name_of(address):
    """Who an address or number belongs to, for a log line."""
    if address == 'cjohnston@fccla.org':
        return 'Cameron'
    data = load()
    return next((n for d in data.values() for n, a in d.items() if a == address), 'someone not on the team list')


def scrub(text):
    """text (an error message, say) with every address and number replaced by its owner's name."""
    text = str(text)
    for data in load().values():
        for name, address in data.items():
            if address:
                text = text.replace(address, f'<{name}>')
    return text
