"""Tests for push_coffee_hour.py's calendar parsing and disagreement rules.

  cd "Worship Scripts/worship workflows" && python3 -m unittest test_push_coffee_hour -v
"""
import unittest

import push_coffee_hour as pch

# Laid out like the facilities set-up notes in the calendar feed.
SETUP_WITH_MEMO = """\
Facilities Set-up for Worship 12/13

Mayflower | Morning Drinks (9:00am) and Coffee Hour (12:00pm)

  *   Morning Coffee and Water set-up (9:00-11:30am)
  *   Coffee Hour (regular set-up):
     *   (4) tables for Coffee and Food (white tablecloth)

Sunday Memo | December 13, 2026

Happening today:

  *   Sunday Worship Service
  *   Coffee Hour (Mayflower, Barnum if raining)
"""

SETUP_HEADING_ONLY = """\
Facilities Set-up for Worship 6/14

Barnum | Morning Drinks (9:00am) and Coffee Hour (12:00pm):

  *   Morning Coffee and Water set-up (9:00-11:30am)
  *   Coffee Hour (12:00pm)
"""

SETUP_NO_COFFEE_HOUR = """\
Facilities Set-up for Worship 11/29

Mayflower | Morning Drinks (9:00am)

  *   Morning Coffee and Water set-up (9:00-11:30am)
"""


class RoomFromNotes(unittest.TestCase):
    def test_memo_wins_and_keeps_rain_plan(self):
        self.assertEqual(pch.room_from_notes(SETUP_WITH_MEMO),
                         ('Mayflower Courtyard', 'Barnum if raining'))

    def test_room_heading(self):
        self.assertEqual(pch.room_from_notes(SETUP_HEADING_ONLY), ('Barnum', None))

    def test_morning_drinks_alone_is_not_coffee_hour(self):
        self.assertEqual(pch.room_from_notes(SETUP_NO_COFFEE_HOUR), (None, None))

    def test_empty(self):
        self.assertEqual(pch.room_from_notes(''), (None, None))


class CalendarRoom(unittest.TestCase):
    def test_prefers_facilities_entry_on_that_date(self):
        events = [
            {'date': '2026-12-13', 'summary': 'Wedding', 'description': 'Coffee Hour (Shatto)'},
            {'date': '2026-12-13', 'summary': '12/13 Facilities Set Up', 'description': SETUP_WITH_MEMO},
            {'date': '2026-12-20', 'summary': '12/20 Facilities Set Up', 'description': SETUP_HEADING_ONLY},
        ]
        self.assertEqual(pch.calendar_room(events, '2026-12-13')[0], 'Mayflower Courtyard')
        self.assertEqual(pch.calendar_room(events, '2026-12-20')[0], 'Barnum')
        self.assertEqual(pch.calendar_room(events, '2026-12-27'), (None, None))


class CanonicalRoom(unittest.TestCase):
    def test_aliases(self):
        self.assertEqual(pch.canonical_room('Mayflower'), 'Mayflower Courtyard')
        self.assertEqual(pch.canonical_room('mayflower courtyard'), 'Mayflower Courtyard')
        self.assertEqual(pch.canonical_room('Barnum Room'), 'Barnum')
        self.assertEqual(pch.canonical_room('Shatto Chapel'), 'Shatto Chapel')
        self.assertIsNone(pch.canonical_room(None))


class ShouldNotify(unittest.TestCase):
    def test_sunday_service_from_friday(self):
        self.assertFalse(pch.should_notify('2026-12-10', '2026-12-13'))  # Thu
        self.assertTrue(pch.should_notify('2026-12-11', '2026-12-13'))   # Fri
        self.assertTrue(pch.should_notify('2026-12-12', '2026-12-13'))   # Sat
        self.assertTrue(pch.should_notify('2026-12-13', '2026-12-13'))   # Sun

    def test_weekday_service_two_days_before(self):
        self.assertFalse(pch.should_notify('2026-12-21', '2026-12-24'))  # Mon, Christmas Eve Thu
        self.assertTrue(pch.should_notify('2026-12-22', '2026-12-24'))


if __name__ == '__main__':
    unittest.main()
