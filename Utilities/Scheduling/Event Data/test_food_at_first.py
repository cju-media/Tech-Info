"""Food@First parsing, using text copied (shortened) from real calendar entries."""
import datetime
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

import food_at_first as f

FAF_SECTION = """Stuart Hall | Food@First (11:30am-1:30pm):

  *   6’ table with water station for neighbors (outside 6th street entrance)
  *   (160) chairs in rows, with enough room for carts between the rows
     *   10 chairs per row
"""

# 2026-06-07: F@F with a TV
JUNE_7 = """Facilities Set-up for Worship 6/7

Shatto | Good Neighborhood Church Service (set up by 9:00am):

  *   (50) chairs

""" + FAF_SECTION + """  *   TV set up opposite end from stage
  *   Meg Book table

Sanctuary | Organ Prelude (10:30am), Worship (11:00am):

  *   FKF Check-in (south side)

Sunday Memo | June 7, 2026

Happening today:

  *   Sunday Worship Service
     *   No communion
  *   Coffee Hour (Mayflower)
  *   Food@First (Stuart Hall)

Sanctuary Count:
"""

# 2025-12-21: memo first, F@F on a communion Sunday; the only TV is in Barnum
DEC_21 = """Sunday Memo | December 21, 2025

Happening today:

  *   Advent service with Communion
  *   Coffee Hour (Mayflower)
     *   Rain option: Barnum
  *   Food@First (Stuart Hall)

Sanctuary Count:
Facilities Set-up for Worship 12/21

Barnum | FKF Youth gift exchange (9:00am):

  *   1 large tv
""" + FAF_SECTION + """
LVF Office | Garden Volunteer Party

  *   Laurie Dill will chill wine in F@F storage, then upper kitchen
"""

# 2026-12-13: no F@F, but a "F@F closet" and another room's TV
DEC_13 = """Facilities Set-up for Worship 12/13

Amanda Scott | FKF Youth

  *
Large TV
  *
20 white folding chairs

Mayflower | Morning Drinks (9:00am) and Coffee Hour (12:00pm)

  *   Green cart with jam from F@F closet

Sunday Memo | December 13, 2026

Happening today:

  *   Sunday Worship Service
     *   Communion
  *   Coffee Hour (Mayflower, Barnum if raining)

Sanctuary Count:
"""


def setup(date, notes, summary=None, location=''):
    title = summary or f'{int(date[5:7])}/{int(date[8:])} Facilities Set up'
    return {'date': date, 'summary': title, 'location': location, 'description': notes}


def check(notes, date='2026-06-07', **kw):
    return f.status_for([setup(date, notes, **kw)], date)


class RealEntries(unittest.TestCase):
    def test_tv_location_and_time(self):
        s = check(JUNE_7)
        self.assertEqual((s['happening'], s['tvs'], s['location'], s['time']),
                         ('yes', 'yes', 'Stuart Hall', '11:30am-1:30pm'))
        self.assertEqual(s['tv_note'], 'TV set up opposite end from stage')

    def test_no_tv_line_is_unknown_and_other_rooms_tv_is_ignored(self):
        s = check(DEC_21, '2025-12-21')
        self.assertEqual((s['happening'], s['tvs'], s['location']), ('yes', 'unknown', 'Stuart Hall'))
        self.assertIn('not mentioned on the calendar', f.describe(s))

    def test_complete_entry_without_it_is_no(self):
        self.assertEqual(check(DEC_13, '2026-12-13')['happening'], 'no')


class Variations(unittest.TestCase):
    def test_other_spellings(self):
        for name in ('F@F', 'Food at First', 'Food @ First', 'food@first'):
            with self.subTest(name):
                self.assertEqual(check(JUNE_7.replace('Food@First', name))['tvs'], 'yes')

    def test_tv_not_needed(self):
        for line in ('Big TV Not needed', 'No TVs', 'No large TV', "Don't need the TV"):
            with self.subTest(line):
                s = check(JUNE_7.replace('TV set up opposite end from stage', line))
                self.assertEqual(s['tvs'], 'no')

    def test_contradictory_tv_lines_are_unknown(self):
        s = check(JUNE_7.replace('Meg Book table', 'No TV'))
        self.assertEqual(s['tvs'], 'unknown')

    def test_bullet_and_text_on_separate_lines(self):
        s = check(JUNE_7.replace('*   TV set up', '*\nTV set up').replace('*   Food@First', '*\nFood@First'))
        self.assertEqual((s['tvs'], s['location']), ('yes', 'Stuart Hall'))

    def test_memo_only(self):
        s = check(JUNE_7.replace(FAF_SECTION, ''))
        self.assertEqual((s['happening'], s['tvs'], s['location']), ('yes', 'unknown', 'Stuart Hall'))

    def test_rain_option(self):
        for memo in ('Food@First (Stuart Hall, Barnum if raining)',
                     'Food@First (Stuart Hall)\n     *   Rain option: Barnum'):
            with self.subTest(memo):
                s = check(JUNE_7.replace('Food@First (Stuart Hall)', memo))
                self.assertIn('Barnum', s['location'])

    def test_rooms_disagree(self):
        s = check(JUNE_7.replace('Food@First (Stuart Hall)', 'Food@First (Barnum)'))
        self.assertIn('lists both', s['location'])

    def test_no_location(self):
        s = check(JUNE_7.replace(FAF_SECTION, '').replace('Food@First (Stuart Hall)', 'Food@First'))
        self.assertIsNone(s['location'])
        self.assertIn('Location: not listed', f.describe(s))


class CancelledMovedPartial(unittest.TestCase):
    def test_cancelled(self):
        notes = JUNE_7.replace(FAF_SECTION, '')
        for memo in ('No Food@First today', 'Food@First cancelled', 'Canceled: Food@First'):
            with self.subTest(memo):
                self.assertEqual(check(notes.replace('Food@First (Stuart Hall)', memo))['happening'], 'no')

    def test_cancelled_in_one_place_only_is_unknown(self):
        s = check(JUNE_7.replace('Food@First (Stuart Hall)', 'Food@First cancelled'))
        self.assertEqual(s['happening'], 'unknown')

    def test_moved_is_unknown_and_quoted(self):
        s = check(JUNE_7.replace('Food@First (Stuart Hall)', 'Food@First (moved to 6/14)'))
        self.assertEqual(s['happening'], 'unknown')
        self.assertIn('moved to 6/14', f.describe(s))

    def test_partial_or_empty_entry_is_unknown(self):
        self.assertEqual(check('')['happening'], 'unknown')
        self.assertEqual(check('Shatto | GNC\n\n  *   Piano\n')['happening'], 'unknown')

    def test_unrecognised_mention_is_unknown(self):
        s = check(DEC_13.replace('F@F closet', 'the Food@First table'))
        self.assertEqual(s['happening'], 'unknown')

    def test_cancelled_setup_entry_is_ignored(self):
        s = check(DEC_13, summary='Canceled: 6/7 Facilities Set up')
        self.assertEqual(s['happening'], 'likely')

    def test_wrong_date_in_title_is_unknown(self):
        self.assertEqual(check(JUNE_7, summary='6/14 Facilities Set up')['happening'], 'unknown')

    def test_setup_block_of_another_event_is_ignored(self):
        s = check('lunch', summary='Set-up block: UCC Annual Conference (Facilties/Security)')
        self.assertEqual(s['happening'], 'likely')


class OwnEvent(unittest.TestCase):
    def test_titled_event(self):
        s = check('Two TVs', summary='Food@First', location='Barnum')
        self.assertEqual((s['happening'], s['tvs'], s['location']), ('yes', 'yes', 'Barnum'))

    def test_cancelled_event(self):
        self.assertEqual(check('', summary='Canceled: Food@First')['happening'], 'no')

    def test_disagreement_is_unknown(self):
        events = [setup('2026-06-07', JUNE_7), setup('2026-06-07', '', 'Canceled: Food@First')]
        self.assertEqual(f.status_for(events, '2026-06-07')['happening'], 'unknown')


class NotOnCalendar(unittest.TestCase):
    def test_guess_is_labelled(self):
        for iso, guess in (('2026-12-20', 'likely'), ('2027-01-03', 'likely'),
                           ('2026-12-27', 'unlikely'), ('2027-01-31', 'unlikely')):
            s = f.status_for([], iso)
            self.assertEqual(s['happening'], guess)
            self.assertIn('a guess', f.describe(s))

    def test_build_covers_sundays(self):
        data = f.build([setup('2026-12-13', DEC_13)], datetime.date(2026, 12, 16))
        self.assertIn('Food at First: no', data['2026-12-13']['text'])
        self.assertIn('2026-12-20', data)
        self.assertNotIn('2026-12-24', data)


class CalendarDown(unittest.TestCase):
    DAY = datetime.datetime(2026, 12, 13)

    def line(self, saved):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'food_at_first.json')
            if saved:
                with open(path, 'w', encoding='utf-8') as out:
                    out.write('{"2026-12-13": {"text": "Food at First: yes"}}')
            with mock.patch.object(f, 'OUTPUT_FILE', path), \
                    mock.patch.object(f, 'read_calendar', side_effect=OSError('down')):
                return f.status_line(self.DAY)

    def test_uses_last_saved_copy(self):
        self.assertIn('last saved copy', self.line(True))

    def test_guess_says_calendar_unreachable(self):
        text = self.line(False)
        self.assertIn('a guess', text)
        self.assertIn("couldn't reach the church calendar", text)

    def test_empty_feed_counts_as_down_and_keeps_the_file(self):
        with mock.patch('sync_calendar_notes.fetch_events', return_value={}):
            self.assertRaises(ValueError, f.read_calendar)
            with mock.patch.dict(os.environ, DRY_RUN='0'), \
                    mock.patch('builtins.open', side_effect=AssertionError('wrote')):
                self.assertRaises(SystemExit, f.main)


class Digest(unittest.TestCase):
    """get_sunday_status in send_weekly_schedule.py."""

    @classmethod
    def setUpClass(cls):
        # weasyprint and pandas are only needed for its PDFs
        stubs = {'weasyprint': types.SimpleNamespace(HTML=None), 'pandas': types.SimpleNamespace()}
        with mock.patch.dict(sys.modules, stubs):
            import send_weekly_schedule
        cls.mod = send_weekly_schedule

    def status(self, scripts):
        with tempfile.NamedTemporaryFile('w', suffix='.json') as tmp:
            tmp.write(scripts)
            tmp.flush()
            with mock.patch.object(self.mod, 'WORSHIP_SCRIPTS_PATH', tmp.name), \
                    mock.patch.object(f, 'read_calendar', return_value=[setup('2026-06-07', JUNE_7)]) as cal:
                return self.mod.get_sunday_status(datetime.datetime(2026, 6, 7)), cal

    def test_override_wins(self):
        text, cal = self.status('{"2026-06-07": {"customNotes": "No F@F, TVs in Barnum", "isCommunion": true}}')
        self.assertEqual(text, 'No F@F, TVs in Barnum')
        cal.assert_not_called()

    def test_communion_and_food_at_first_together(self):
        text, _ = self.status('{"2026-06-07": {"isCommunion": true}}')
        self.assertTrue(text.startswith('Communion Sunday\nFood at First: yes'))
        self.assertIn('TVs: needed', text)

    def test_no_worship_script_yet(self):
        self.assertIn('Stuart Hall', self.status('{}')[0])


if __name__ == '__main__':
    unittest.main()
