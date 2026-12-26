import json
import random
import unittest
from datetime import date, datetime, timedelta

import tidy_sermon_playlist as t


class TidyTest(unittest.TestCase):
    def test_moves_as_few_as_it_can(self):
        day = lambda n: date(2026, 1, 1) + timedelta(days=n)
        rows = [{'id': str(i), 'date': day(n)} for i, n in enumerate([9, 7, 7, 8, 5, 3, 20])]
        todo, after = t.plan(rows)
        self.assertEqual([r['id'] for r, _ in todo], ['3', '6'])
        self.assertEqual([r['id'] for r in after], ['6', '0', '3', '1', '2', '4', '5'])
        self.assertEqual(t.plan(after)[0], [])

    def test_any_order_is_put_right(self):
        rng = random.Random(1)
        for _ in range(200):
            rows = [{'id': str(i), 'date': date(2026, 1, 1) + timedelta(days=rng.randrange(30))} for i in range(rng.randrange(1, 25))]
            todo, after = t.plan(rows)
            now = list(rows)
            for row, to in todo:
                now.remove(row)
                now.insert(to, row)
            self.assertEqual(now, after)
            self.assertEqual([r['date'] for r in now], sorted((r['date'] for r in rows), reverse=True))

    def test_only_a_long_live_video_is_a_full_stream(self):
        long, short = {'duration': 'PT1H50M'}, {'duration': 'PT16M'}
        self.assertTrue(t.is_stream({'contentDetails': long, 'liveStreamingDetails': {}}))
        self.assertFalse(t.is_stream({'contentDetails': long}))
        self.assertFalse(t.is_stream({'contentDetails': short, 'liveStreamingDetails': {}}))

    def test_dates(self):
        self.assertEqual(t.written_dates('Epiphany 5 - 2/1/26, March 24, 2024'), [date(2024, 3, 24), date(2026, 2, 1)])
        self.assertEqual(t.minutes('PT1H2M30S'), 62.5)
        video = {'id': 'x', 'snippet': {'title': 'T', 'description': 'https://youtu.be/abcdefghijk', 'publishedAt': '2024-03-26T18:00:00Z'}}
        self.assertEqual(t.sermon_date(video, {}, {'abcdefghijk': date(2024, 3, 17)}, {})[0], date(2024, 3, 17))
        self.assertEqual(t.sermon_date(video, {}, {}, {})[0], date(2024, 3, 24))
        self.assertEqual(t.sermon_date(video, {}, {}, {'x': '2024-02-04'})[0], '2024-02-04')
        with open(t.DATES_PATH) as f:
            for when in json.load(f).values():
                self.assertEqual(when == 'remove' or datetime.fromisoformat(when).year > 2020, True)


if __name__ == '__main__':
    unittest.main()
