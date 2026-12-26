import datetime
import json
import os
import tempfile
import unittest
from unittest import mock

import check_failures as cf

DAY = datetime.datetime(2027, 1, 5, 20, tzinfo=datetime.timezone.utc)   # noon Pacific
NIGHT = datetime.datetime(2027, 1, 5, 8, tzinfo=datetime.timezone.utc)  # midnight


def runs(text, name='Job'):
    """'FFS': newest first. S success, F failure, C cancelled, K skipped."""
    words = {'S': 'success', 'F': 'failure', 'C': 'cancelled', 'K': 'skipped'}
    return [{'id': i, 'conclusion': words[c], 'name': name, 'html_url': f'https://x/{name}/{i}'} for i, c in enumerate(text)]


class BrokenTests(unittest.TestCase):
    def is_broken(self, text, timed_out=False):
        return cf.broken(runs(text), timed_out=lambda r: timed_out) is not None

    def test_how_many_in_a_row(self):
        for text, want in (('F', True), ('S', False), ('FS', True), ('SF', False),        # daily
                           ('F' + 'S' * 12, False), ('FF' + 'S' * 12, True),                # a few a day
                           ('FF' + 'S' * 50, False), ('FFF' + 'S' * 50, True),              # hourly
                           ('FKFKF' + 'S' * 50, True), ('FSF' + 'S' * 50, False), ('', False), ('KKK', False)):
            self.assertEqual(self.is_broken(text), want, text[:6])

    def test_cancelled(self):
        self.assertFalse(self.is_broken('CC'))
        self.assertTrue(self.is_broken('CC', timed_out=True))
        self.assertTrue(self.is_broken('CF'))                 # a replaced run says nothing either way


class MainTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.sent = []
        for p in (mock.patch.object(cf, 'STATE_FILE', os.path.join(d.name, 's.json')),
                  mock.patch.object(cf.tech_alert, 'send', side_effect=lambda m: self.sent.append(m) or True),
                  mock.patch.dict(os.environ, {'DRY_RUN': ''})):
            p.start()
            self.addCleanup(p.stop)

    def go(self, jobs, now=DAY):
        return cf.main(now, lambda i, since: runs(jobs[i], i), [{'id': n, 'name': n} for n in jobs])

    def test_once_per_breakdown(self):
        self.go({'A': 'F', 'B': 'S'})
        self.go({'A': 'FF', 'B': 'S'})
        self.assertEqual(len(self.sent), 1)
        self.assertIn('https://x/A/0', self.sent[0])
        self.go({'A': 'SFF', 'B': 'S'})
        self.go({'A': 'FSFF', 'B': 'S'})
        self.assertEqual(len(self.sent), 2)

    def test_waits_for_the_morning(self):
        self.go({'A': 'F'}, NIGHT)
        self.assertEqual(self.sent, [])
        self.go({'A': 'F'})
        self.assertEqual(len(self.sent), 1)

    def test_a_refused_text_is_tried_again(self):
        with mock.patch.object(cf.tech_alert, 'send', return_value=False):
            self.assertEqual(self.go({'A': 'F'}), 1)
        self.go({'A': 'F'})
        self.assertEqual(len(self.sent), 1)

    def test_when_the_texts_themselves_fail(self):
        self.assertEqual(self.go({cf.TEXTER: 'F'}), 1)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.go({cf.TEXTER: 'F'}), 0)


if __name__ == '__main__':
    unittest.main()
