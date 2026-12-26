"""Tests for the Christmas Eve plan, on 2026's plan and what really ran that night.
The ATEM and the timestamp server are stand-ins.  Run here:  python3 -m unittest test_xmas -v
"""
import contextlib
import datetime
import io
import json
import os
import shutil
import socket
import subprocess
import tempfile
import unittest
from unittest import mock

import xmas

HERE = os.path.dirname(os.path.abspath(__file__))
PLAN = xmas.load(os.path.join(HERE, 'plan-2026.json'))
KEYS = {'5pm': 'aaaa-0005', '8pm': 'aaaa-0008', '11pm': 'aaaa-0011', 'usual': 'aaaa-0000'}
T = datetime.datetime.fromisoformat

FAKE_ATEM = """
const fs = require('fs')
class Atem {
  constructor() { this.h = {}; this.state = JSON.parse(fs.readFileSync(process.env.FAKE)); this.n = 0
    setInterval(() => { if (++this.n === 15) { this.state.recording.status.state = 0; this.state.streaming.status.state = 1 } }, 20) }
  on(e, f) { this.h[e] = f }
  async connect() { this.h.connected() }
  async disconnect() {}
  save(what) { console.log('SET ' + what + ' rec=' + this.state.recording.status.state + ' str=' + this.state.streaming.status.state) }
  async setRecordingSettings(p) { Object.assign(this.state.recording.properties, p); this.save(p.filename) }
  async setStreamingService(p) { Object.assign(this.state.streaming.service, p); this.save('key') }
}
module.exports = { Atem }
"""


class PlanTests(unittest.TestCase):
    def test_2026_is_complete_and_2027_is_not_yet(self):
        self.assertEqual(xmas.problems(PLAN, KEYS), [])
        coming = xmas.load(os.path.join(HERE, 'plan.json'))
        if not coming['ready']:
            self.assertTrue(xmas.problems(coming, {}))
            self.assertIn('ORDER_NOT_AFTER=2000-01-01', xmas.env(coming))

    def test_mistakes_are_caught(self):
        def broken(change):
            plan = json.loads(json.dumps(PLAN))
            change(plan)
            return xmas.problems(plan, KEYS)
        for change in (lambda p: p.update(date='2027-12-24'),                      # last year's times left in
                       lambda p: p.update(release='2026-12-24T09:00'),
                       lambda p: p['tower'].reverse(),
                       lambda p: p['tower'].append(['2026-12-25T17:00', 'Whte']),
                       lambda p: p['services'][1].update(set_booth_at='20:30'),
                       lambda p: p['services'][2].update(set_booth_at='19:30'),
                       lambda p: p['services'][1]['sermon'].update(title='')):
            self.assertTrue(broken(change))
        self.assertTrue(xmas.problems(PLAN, dict(KEYS, **{'8pm': KEYS['5pm']})))    # same key twice
        self.assertTrue(xmas.problems(PLAN, {}))

    def test_same_times_as_2026(self):
        self.assertEqual([t.strftime('%d %H:%M') for t in xmas.times(PLAN, 'atem')],
                         ['24 12:00', '24 19:00', '24 22:15', '25 12:00'])
        jobs = xmas.github(PLAN)
        order = [t for t, w in jobs if w.startswith('order')]
        for t in ('2026-12-20T17:10', '2026-12-24T15:03', '2026-12-24T19:03', '2026-12-24T22:00', '2026-12-25T01:30'):
            self.assertIn(T(t), order)
        self.assertEqual([t for t, w in jobs if w.startswith('release')], [T('2026-12-20T17:00'), T('2026-12-20T17:20')])

    def test_settings_for_github_are_2026s(self):
        out = xmas.env(PLAN)
        self.assertIn('RELEASE_STREAMS<<END_OF_LIST\nCandlelight Christmas Eve @ 2026-12-24T20:00\n'
                      'Christmas Eve Candlelight & Communion @ 2026-12-24T23:00\nEND_OF_LIST', out)
        self.assertIn('ykDHiyGqRv0 2026-12-24T15:00 2026-12-24T19:00', out)
        self.assertIn('RELEASE_NOT_AFTER=2026-12-26', out)

    def test_github_jobs_only_near_their_time(self):
        with mock.patch.object(xmas.subprocess, 'run', return_value=mock.Mock(returncode=0)) as run:
            xmas.run_github(PLAN, T('2026-12-20T17:00:04'))
            self.assertEqual(run.call_args[0][0][-1], 'release_unlisted_stream.yml')
            run.reset_mock()
            with contextlib.redirect_stdout(io.StringIO()):
                xmas.run_github(PLAN, T('2027-12-20T17:00:04'))
                xmas.run_github(PLAN, T('2026-12-20T18:00'))
            run.assert_not_called()

    def test_timer_files_are_valid(self):
        for job in xmas.JOBS:
            self.assertTrue(xmas.agent(PLAN, job)['StartCalendarInterval'])


class TowerTests(unittest.TestCase):
    def send(self, now):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s, contextlib.redirect_stdout(io.StringIO()):
            s.bind(('127.0.0.1', 0))
            s.settimeout(0.2)
            xmas.run_tower(PLAN, T(now), s.getsockname()[1])
            got = []
            with contextlib.suppress(socket.timeout):
                while True:
                    got.append(s.recv(200).split(b'\0')[0].decode().replace('/live/Control_Panel/cue/', ''))
            return got

    def test_the_new_look_on_and_every_other_one_off(self):
        self.assertEqual(self.send('2026-12-24T19:00:03'),
                         ['/output/master', 'White/activate', 'Christmas/deactivate', 'Purple/deactivate', 'Green/deactivate'])
        self.assertIn('Christmas/activate', self.send('2026-12-25T00:00:01'))

    def test_nothing_at_other_times_or_in_another_year(self):
        for now in ('2026-12-24T12:00', '2026-12-25T09:00', '2027-12-24T19:00', '2026-12-26T16:00'):
            self.assertEqual(self.send(now), [])


@unittest.skipUnless(os.path.exists(xmas.NODE), 'needs node')
class AtemTests(unittest.TestCase):
    def go(self, recording=0, streaming=1, rows=None):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with open(f'{d}/atem.js', 'w') as f:
            f.write(FAKE_ATEM)
        with open(f'{d}/state.json', 'w') as f:
            json.dump({'recording': {'status': {'state': recording}, 'properties': {'filename': 'old'}},
                       'streaming': {'status': {'state': streaming}, 'service': {'key': 'zzzz-9999'}}}, f)
        rows = rows or [{'from': '2020-01-01T00:00', 'recording': 'new name', 'keyName': '8pm', 'key': 'aaaa-0008'}]
        return subprocess.run([xmas.NODE, os.path.join(HERE, 'atem.js')], text=True, capture_output=True, timeout=20,
                              input=json.dumps({'rows': rows, 'until': '2099-01-01T00:00'}),
                              env=dict(os.environ, ATEM_LIB=f'{d}/atem.js', FAKE=f'{d}/state.json', TICK='20'))

    def test_sets_both_and_never_prints_a_key(self):
        r = self.go()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn('confirmed: next recording is "new name", stream key is ...0008 (8pm)', r.stdout)
        self.assertNotIn('aaaa', r.stdout + r.stderr)

    def test_waits_for_recording_and_streaming_to_stop(self):
        out = self.go(recording=2, streaming=4).stdout
        self.assertIn('waiting for the ATEM to stop recording and streaming', out)
        sets = [l for l in out.splitlines() if l.startswith('SET')]
        self.assertEqual(len(sets), 2)
        self.assertTrue(all(l.endswith('rec=0 str=1') for l in sets), sets)

    def test_back_to_the_usual_key_leaves_the_name(self):
        out = self.go(rows=[{'from': '2020-01-01T00:00', 'recording': None, 'keyName': 'usual', 'key': 'aaaa-0000'}]).stdout
        self.assertNotIn('changing the name', out)
        self.assertIn('...0000 (usual)', out)


if __name__ == '__main__':
    unittest.main()
