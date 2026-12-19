"""
Recognise an event whose title was edited on the schedule sheet.

The sheet has no permanent event ID, so send_weekly_schedule.py builds one from
the date and title. Editing a title therefore looks like one event vanishing
and another appearing. follow_renames() pairs those two up and moves the saved
state onto the new ID, so the edit is not announced as a cancellation.
"""
from collections import Counter
from difflib import SequenceMatcher
import re

# How alike two titles must be to count as one event when its call time also
# changed. With the call time unchanged, a lower bar (or none) applies.
SIMILAR_TITLE = 0.7


def _time(details):
    return re.sub(r'\s+', '', str(details.get('call_time') or '')).lower()


def _similarity(old, new):
    old_name, new_name = (' '.join(re.findall(r'\w+', d['name'].lower())) for d in (old, new))
    return SequenceMatcher(None, old_name, new_name, autojunk=False).ratio()


def match_renames(old_details, new_details):
    """
    {old_id: new_id} for events that are the same but changed ID.

    Only events on the same date are paired, each at most once, when either the
    titles are alike, or the call time is unchanged and no other vanished or
    added event shares that slot (so a complete retitle is still followed).
    """
    gone = {i: d for i, d in old_details.items() if i not in new_details}
    added = {i: d for i, d in new_details.items() if i not in old_details}

    def slot(details):
        return details['date'], _time(details)

    gone_slots = Counter(slot(d) for d in gone.values())
    added_slots = Counter(slot(d) for d in added.values())

    candidates = []
    for old_id, old in gone.items():
        for new_id, new in added.items():
            if old['date'] != new['date']:
                continue
            same_time = bool(_time(old)) and _time(old) == _time(new)
            only_one = same_time and gone_slots[slot(old)] == added_slots[slot(new)] == 1
            similarity = _similarity(old, new)
            if only_one or similarity >= SIMILAR_TITLE:
                candidates.append((same_time, similarity, old_id, new_id))

    renames = {}
    for _, _, old_id, new_id in sorted(candidates, reverse=True):
        if old_id not in renames and new_id not in renames.values():
            renames[old_id] = new_id
    return renames


def follow_renames(assignments, old_details, new_details):
    """
    The saved assignments and details re-keyed onto the current IDs, plus
    {new_id: old title} for the events whose title really changed.
    """
    renames = match_renames(old_details, new_details)
    assignments = {member: [renames.get(i, i) for i in ids] for member, ids in assignments.items()}
    details = {renames.get(i, i): d for i, d in old_details.items()}
    old_names = {new_id: old_details[old_id]['name'] for old_id, new_id in renames.items()
                 if old_details[old_id]['name'] != new_details[new_id]['name']}
    return assignments, details, old_names
