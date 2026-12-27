import datetime
import json
import os
import tempfile
import unittest
from unittest import mock

import failure_digest as fd

UTC = datetime.timezone.utc
SEVEN_AM = datetime.datetime(2027, 1, 5, 15, 5, tzinfo=UTC)
YESTERDAY = SEVEN_AM - datetime.timedelta(days=1)
QUOTA = '2027-01-05T08:00:00.1Z HttpError 403 "you have exceeded your <a href=\\"/x\\">quota</a>."\n2027-01-05T08:00:01.1Z ##[error]Process completed with exit code 1.'


def runs(text, name='Job'):
    """newest first: S success, F failure, C cancelled, T timed out"""
    words = {'S': 'success', 'F': 'failure', 'C': 'cancelled', 'T': 'timed_out'}
    return [{'id': f'{name}{i}', 'conclusion': words[c], 'html_url': f'https://x/{name}/{i}',
             'created_at': '2027-01-05T08:00:00Z', 'updated_at': '2027-01-05T08:01:00Z'} for i, c in enumerate(text)]


class CauseTests(unittest.TestCase):
    def test_known(self):
        self.assertIn('YouTube\'s daily API limit', fd.cause_of(QUOTA))

    def test_falls_back_to_what_the_failed_step_said_last(self):
        log = ('2027-01-05T08:00:00Z ##[group]Run python3 x.py\n2027-01-05T08:00:00Z echo "⚠️ quotaExceeded"\n2027-01-05T08:00:00Z ##[endgroup]\n'
               'Working\nThe playlist is NOT as planned.\n##[error]Process completed with exit code 1.\nSaving failed too')
        self.assertEqual(fd.cause_of(log), 'The playlist is NOT as planned.')

    def test_warnings(self):
        self.assertEqual(fd.warnings_in('⚠️ Off\n⚠️ Off\nfine ⚠️\n##[group]a\n⚠️ code\n##[endgroup]'), ['Off'])


class CollectTests(unittest.TestCase):
    def collect(self, groups, logs=QUOTA, timed_out=False):
        return fd.collect(groups, timed_out=lambda r: timed_out, log=lambda r, failed: logs)

    def test_groups_and_state(self):
        failures, _ = self.collect({'A': runs('SFF', 'A'), 'B': runs('CFS', 'B')})
        self.assertEqual([(r['name'], len(r['runs']), r['now']) for r in failures],
                         [('A', 2, 'Last run worked'), ('B', 1, 'Has not worked since')])
        subject, text, page = fd.compose(failures, [], YESTERDAY, SEVEN_AM)
        self.assertEqual(subject, 'Workflows: 3 failed runs, 1 cause (1 not working yet)')
        self.assertIn('Not working yet: B.', text)
        self.assertIn('https://x/A/1', page)

    def test_cancelled_only_counts_if_it_ran_out_of_time(self):
        self.assertEqual(self.collect({'A': runs('C')})[0], [])
        self.assertIn('ran out of time', self.collect({'A': runs('C')}, timed_out=True)[0][0]['cause'])

    def test_warning_in_a_success(self):
        groups = {'A': runs('S'), 'Busy': runs('S' * 13), 'iMessage Notifications': runs('S')}
        failures, warnings = self.collect(groups, logs='⚠️ Could not <read> it')
        self.assertEqual((failures, [w['name'] for w in warnings]), ([], ['A']))
        self.assertIn('&lt;read&gt;', fd.compose([], warnings, YESTERDAY, SEVEN_AM)[2])

    def test_unreadable_log(self):
        def log(run, failed):
            raise OSError
        self.assertEqual(fd.collect({'A': runs('F')}, log=log)[0][0]['cause'], 'The log could not be read.')

    def test_old_run_whose_logs_were_deleted_is_not_new(self):
        run = dict(runs('F')[0], created_at='2027-01-03T08:00:00Z')
        since = datetime.datetime(2027, 1, 4, 15, tzinfo=UTC)
        for ended, want in (('2027-01-03T08:05:00Z', False), ('2027-01-05T07:00:00Z', True)):
            self.assertEqual(fd.finished_in(run, since, SEVEN_AM, [{'completed_at': ended}]), want)


class MainTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.state = os.path.join(d.name, 's.json')
        patch = mock.patch.object(fd, 'STATE_FILE', self.state)
        patch.start()
        self.addCleanup(patch.stop)
        self.sent, self.windows = [], []

    def go(self, now, found, mail=None):
        def gather(since, until):
            self.windows.append((since, until))
            return found
        return fd.main([], now=now, gather=gather, log=lambda r, f: QUOTA, mail=mail or (lambda *a: self.sent.append(a)))

    def test_once_a_day_and_nothing_missed(self):
        hour = datetime.timedelta(hours=1)
        self.go(SEVEN_AM - hour, {'A': runs('F')})       # 6:05 AM
        self.assertEqual(self.sent, [])
        self.go(SEVEN_AM, {'A': runs('F')})
        self.go(SEVEN_AM + hour, {'A': runs('F')})       # the backup trigger
        self.assertEqual(len(self.sent), 1)
        self.go(SEVEN_AM + 24 * hour, {})                # nothing failed: no email, but it counts
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.windows[1], (SEVEN_AM, SEVEN_AM + 24 * hour))

    def test_not_recorded_if_the_email_fails(self):
        def mail(*a):
            raise OSError('smtp')
        with self.assertRaises(OSError):
            self.go(SEVEN_AM, {'A': runs('F')}, mail)
        self.assertFalse(os.path.exists(self.state))


if __name__ == '__main__':
    unittest.main()
