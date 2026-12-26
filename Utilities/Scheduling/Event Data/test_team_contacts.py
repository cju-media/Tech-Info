"""No address or number may reach the public logs, and failed texts must fail the run."""
import contextlib
import datetime
import io
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

os.environ['TEAM_CONTACTS_JSON'] = json.dumps({
    'emails': {'Cameron': 'cam@example.org', 'Danny': 'dan@example.org'},
    'phones': {'Cameron': '+15550000001', 'Danny': '+15550000002'}})
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_disabled_workflows  # noqa: E402
import send_imessage  # noqa: E402
import team_contacts  # noqa: E402
import send_weekly_schedule as sws  # noqa: E402

SECRETS = ('5550000001', '5550000002', 'cam@example.org', 'dan@example.org')


def refused(cmd, **_):
    raise subprocess.CalledProcessError(1, cmd, stderr=f'error: {cmd}')


class LogTests(unittest.TestCase):
    def output(self, call, run):
        out = io.StringIO()
        with mock.patch('subprocess.run', side_effect=run), contextlib.redirect_stdout(out):
            with contextlib.suppress(SystemExit):
                call()
        for s in SECRETS:
            self.assertNotIn(s, out.getvalue())
        return out.getvalue()

    def test_texts(self):
        slow = subprocess.TimeoutExpired(['osascript', '+15550000002'], 60)
        for run in (mock.Mock(), refused, slow):
            out = self.output(lambda: sws.send_imessage('+15550000002', 'hi', False), run)
            self.assertIn('Danny', out)
            self.output(lambda: check_disabled_workflows.send_imessage('+15550000001', 'hi'), run)
        self.assertEqual(sws.FAILED_TEXTS, ['Danny', 'Danny'])

    def test_command_line_failure(self):
        code = ("import sys,subprocess;sys.argv=['x','hi'];"
                "\ndef r(c,**k): raise subprocess.CalledProcessError(1,c,stderr=str(c))\nsubprocess.run=r;"
                "import runpy;runpy.run_path('send_imessage.py',run_name='__main__')")
        r = subprocess.run([sys.executable, '-c', code], cwd=os.path.dirname(os.path.abspath(__file__)),
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        for s in SECRETS:
            self.assertNotIn(s, r.stdout + r.stderr)

    def test_missing_contacts_say_so(self):
        with mock.patch.dict(os.environ, {'TEAM_CONTACTS_JSON': ''}), mock.patch.object(team_contacts, 'FILE', '/none'):
            with self.assertRaisesRegex(RuntimeError, 'No team contacts'):
                team_contacts.phones()


class WindowTests(unittest.TestCase):
    def test_each_timer_run_after_a_window_opens_finds_it(self):
        day = lambda h, m: datetime.datetime(2027, 1, 5, h, m)
        due = lambda h, m, state: [w for w in sws.due_windows(day(h, m), state, sws.IMESSAGE_WINDOWS)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(due(5, 8, {}), [])
            self.assertEqual(due(7, 8, {}), ['morning'])
            self.assertEqual(due(8, 38, {'morning': '2027-01-05'}), [])
            self.assertIn('day_before', due(15, 8, {}))
            self.assertIn('night', due(20, 8, {}))


if __name__ == '__main__':
    unittest.main()
