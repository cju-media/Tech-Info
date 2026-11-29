"""Unit tests for working out a series folder's dates from its name.

Run: cd "Worship Scripts/worship workflows" && python -m unittest test_season_dates -v
"""
import unittest
from datetime import date

from update_worship_scripts import (
    advent_sunday, easter_date, infer_season_range, parse_date_range,
)


def dates(pair):
    start, end = pair
    return (start.date() if start else None, end.date() if end else None)


class TestCalendar(unittest.TestCase):
    def test_easter(self):
        self.assertEqual(easter_date(2026).date(), date(2026, 4, 5))
        self.assertEqual(easter_date(2027).date(), date(2027, 3, 28))
        self.assertEqual(easter_date(2025).date(), date(2025, 4, 20))

    def test_advent_sunday(self):
        self.assertEqual(advent_sunday(2026).date(), date(2026, 11, 29))
        self.assertEqual(advent_sunday(2022).date(), date(2022, 11, 27))  # Christmas on a Sunday
        self.assertEqual(advent_sunday(2027).date(), date(2027, 11, 28))


class TestInferSeasonRange(unittest.TestCase):
    def test_advent_christmastide(self):
        self.assertEqual(dates(infer_season_range('Advent-Christmastide 2026')),
                         (date(2026, 11, 29), date(2027, 1, 5)))

    def test_single_seasons(self):
        self.assertEqual(dates(infer_season_range('Advent 2026')),
                         (date(2026, 11, 29), date(2026, 12, 24)))
        self.assertEqual(dates(infer_season_range('Lent 2027')),
                         (date(2027, 2, 10), date(2027, 3, 27)))
        self.assertEqual(dates(infer_season_range('Lenten Series 2027')),
                         (date(2027, 2, 10), date(2027, 3, 27)))

    def test_eastertide_and_pentecost(self):
        # Matches the hand-written range used for the 2026 folder's end date.
        start, end = dates(infer_season_range('Eastertide and Pentecost 2026'))
        self.assertEqual(start, date(2026, 4, 5))
        self.assertEqual(end, date(2026, 5, 24))

    def test_christmas_epiphany_rolls_into_next_year(self):
        start, end = dates(infer_season_range('Christmas-Epiphany 2026'))
        self.assertEqual(start, date(2026, 12, 24))
        self.assertEqual(end, date(2027, 2, 9))  # Shrove Tuesday 2027

    def test_needs_year_and_season(self):
        self.assertEqual(infer_season_range('Advent-Christmastide'), (None, None))
        self.assertEqual(infer_season_range('Fall Series 2026'), (None, None))
        self.assertEqual(infer_season_range('ARCHIVE Hymns'), (None, None))
        self.assertEqual(infer_season_range(''), (None, None))


class TestParseDateRange(unittest.TestCase):
    def test_explicit_range_still_wins(self):
        start, end = dates(parse_date_range('Eastertide and Pentecost 2026 (April 12-May 24)'))
        self.assertEqual(start.month, 4)
        self.assertEqual(start.day, 12)
        self.assertEqual((end.month, end.day), (5, 24))

    def test_falls_back_to_season(self):
        self.assertEqual(dates(parse_date_range('Advent-Christmastide 2026')),
                         (date(2026, 11, 29), date(2027, 1, 5)))

    def test_unrelated_folder(self):
        self.assertEqual(parse_date_range('Monday Meeting Agendas'), (None, None))


if __name__ == '__main__':
    unittest.main()
