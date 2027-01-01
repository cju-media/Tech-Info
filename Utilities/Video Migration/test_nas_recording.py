"""Tests for using Sunday's ATEM recording from the NAS for the sermon video.

Run from this directory:  python -m unittest test_nas_recording -v

No network and no NAS. The sound tests need ffmpeg and are skipped without it.
"""
import array
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

import fetch_nas_service as fetch
import migrate_videos
import nas_recording as nas
import sermon_audio
import sermon_recording

DAY = date(2027, 1, 3)
NAME = 'SUNDAY SERVICE - 2027-01-03'
STREAM = 'https://www.youtube.com/watch?v=pEK3CN94tH4'
LIVE = datetime(2027, 1, 3, 18, 26, 0, tzinfo=timezone.utc)
TIMINGS = '00:00 Announcements\n2:00 Organ Prelude\n10:00 Sermon - The Door - Rev. X\n20:00 Offering'


def service(started=(), parts=((3600, None),), timecodes=()):
    timecodes = list(timecodes) + [None] * len(parts)
    return {'date': '2027-01-03', 'name': NAME, 'started': list(started), 'folder': '/x',
            'parts': [{'file': f'part-{i:02d}.m4a', 'duration': d, 'created': c,
                       'timecode': timecodes[i - 1]} for i, (d, c) in enumerate(parts, 1)]}


class OffsetTests(unittest.TestCase):
    def test_from_the_recorders_clock(self):
        early = service(['2027-01-03T18:25:00+00:00'], ((60, '2011-01-01T00:00:00.000000Z'),))
        self.assertEqual(nas.offset_seconds(early, LIVE), 56.3)
        self.assertEqual(nas.offset_seconds(service(['2027-01-03T18:30:00+00:00']), LIVE), -243.7)

    def test_started_by_hand_uses_the_atems_clock_if_it_is_set_right(self):
        self.assertEqual(nas.offset_seconds(service(parts=((60, '2027-01-03T18:20:00.000000Z'),)), LIVE), 356.3)
        for bad in ('2027-01-03T10:20:00.000000Z', '2011-01-01T00:00:00Z', None):
            with self.subTest(bad), self.assertRaises(nas.Unusable):
                nas.offset_seconds(service(parts=((60, bad),)), LIVE)

    def test_the_timecode_comes_first_unless_the_recorder_disagrees(self):
        # Christmas Eve 2026, 8 PM: as measured on the real files.
        live = datetime(2026, 12, 25, 3, 25, 21, tzinfo=timezone.utc)
        parts = ((6282.0, '2026-12-25T03:21:22Z'), (1293.52, '2026-12-25T05:06:06Z'))
        codes = ['2026-12-25T03:21:24.433333+00:00', '2026-12-25T05:06:06.433333+00:00']
        self.assertAlmostEqual(nas.offset_seconds(service(parts=parts, timecodes=codes), live), 234.47, places=1)
        nas.check_unbroken(service(parts=parts, timecodes=codes))
        self.assertAlmostEqual(nas.offset_seconds(service(['2026-12-25T03:31:21+00:00'], parts, codes), live), -363.7)
        self.assertAlmostEqual(
            nas.offset_seconds(service(parts=parts, timecodes=['2026-12-25T11:21:24+00:00']), live), 235.3)

    def test_parts_across_midnight(self):
        codes = ['2026-12-25T06:25:19+00:00', '2026-12-24T08:10:01+00:00']
        nas.check_unbroken(service(parts=((6282, None), (1179, None)), timecodes=codes))

    def test_stream_start_unknown(self):
        with self.assertRaises(nas.Unusable):
            nas.offset_seconds(service(['2027-01-03T18:25:00+00:00']), None)

    def test_stopped_and_started_again(self):
        nas.check_unbroken(service(['a'], ((600, '2027-01-03T18:20:00Z'), (600, '2027-01-03T18:30:01Z'))))
        nas.check_unbroken(service(['a'], ((600, '2027-01-03T18:20:00Z'), (600, '2027-01-03T18:20:00Z'))))
        for broken in (service(['a', 'b']), service(['a'], ((600, '2027-01-03T18:20:00Z'), (600, '2027-01-03T18:33:00Z')))):
            with self.assertRaises(nas.Unusable):
                nas.check_unbroken(broken)

    def test_chapters_move_and_keep_their_words(self):
        self.assertEqual(nas.shift('Hello\n' + TIMINGS, 53.4).splitlines()[:4],
                         ['Hello', '0:00:53 Announcements', '0:02:53 Organ Prelude', '0:10:53 Sermon - The Door - Rev. X'])
        self.assertEqual(nas.shift(TIMINGS, -200).splitlines()[0], '0:06:40 Sermon - The Door - Rev. X')
        self.assertEqual(sermon_audio.find_sermon_span(nas.shift(TIMINGS, 3600))[:2], (4200, 4800))

    def test_must_cover_the_sermon(self):
        nas.check_covers(['', TIMINGS], 53, 1300)
        for offset, duration in ((53, 1200), (-700, 1300)):
            with self.subTest(offset), self.assertRaises(nas.Unusable):
                nas.check_covers(['', TIMINGS], offset, duration)
        communion = TIMINGS.replace('Sermon - The Door', 'Communion')
        with self.assertRaises(nas.Unusable):
            nas.check_covers([communion], 53, 900, {'starts_at': 'Communion'})


class SettleTests(unittest.TestCase):
    """Timestamps that are a little off, against where the preacher is really heard."""

    def settle(self, start, end, first, last, slack=60):
        sermon_audio.NOTES.clear()
        replies = [first, last]
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'k'}), \
                mock.patch.object(sermon_audio, 'probe_duration', return_value=7000), \
                mock.patch.object(sermon_audio, 'ask_gemini_for_boundary', side_effect=replies):
            return sermon_audio.settle_edges('audio', start, end, 'X', slack)

    def test_a_late_start_or_early_end_never_clips_the_sermon(self):
        self.assertEqual(self.settle(1000, 2000, 994, 2010), (992, 2012))
        self.assertEqual(sermon_audio.NOTES, [])

    def test_a_good_cut_is_left_alone(self):
        self.assertEqual(self.settle(1000, 2000, 1005, 1995), (1000, 2000))

    def test_a_loose_cut_is_tightened_and_a_big_move_is_mentioned(self):
        self.assertEqual(self.settle(1000, 2000, 1040, 1970), (1038, 1972))
        self.assertIn('38s later', sermon_audio.NOTES[0])

    def test_too_far_off_or_not_heard_is_left_for_confirm_cut(self):
        self.assertEqual(self.settle(1000, 2000, 1090, 2000), (1000, 2000))
        self.assertEqual(self.settle(1000, 2000, ValueError('null'), 2000), (1000, 2000))

    def test_unchecked_is_private_only_when_the_timestamps_are_approximate(self):
        for slack, private in ((0, False), (60, True)):
            with self.subTest(slack), mock.patch.dict(os.environ, {'GEMINI_API_KEY': ''}), \
                    mock.patch.object(sermon_audio, 'trim_trailing_silence', side_effect=lambda a, s, e: e):
                sermon_audio.find_cut(TIMINGS, 'audio', slack=slack)
                self.assertEqual(sermon_audio.RESULT['private'], private)
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'k'}), \
                mock.patch.object(sermon_audio, 'trim_after_speech', side_effect=lambda a, s, e: e), \
                mock.patch.object(sermon_audio, 'trim_trailing_silence', side_effect=lambda a, s, e: e), \
                mock.patch.object(sermon_audio, 'settle_edges', side_effect=lambda a, s, e, t, k: (s, e)), \
                mock.patch.object(sermon_audio, 'cut_problem', side_effect=sermon_audio.requests.ConnectionError('down')):
            sermon_audio.find_cut(TIMINGS, 'audio', slack=60)
            self.assertTrue(sermon_audio.RESULT['private'])


class FetchTests(unittest.TestCase):
    def test_parts_in_order(self):
        files = [NAME + ' 02.mp4', NAME + ' 01.mp4', NAME + ' 10.mp4.part', 'SUNDAY SERVICE - 2026-12-27 01.mp4']
        self.assertEqual(fetch.parts_of(NAME, files), [NAME + ' 01.mp4', NAME + ' 02.mp4'])
        self.assertEqual(fetch.parts_of(NAME, [NAME + '.mp4']), [NAME + '.mp4'])
        self.assertEqual(fetch.parts_of(NAME, []), [])
        with self.assertRaises(RuntimeError):
            fetch.parts_of(NAME, [NAME + ' 02.mp4'])

    def test_timecode(self):
        with mock.patch.dict(os.environ, {'TZ': 'America/Los_Angeles'}):
            time.tzset()
            try:
                self.assertEqual(fetch.timecode_time('2026-12-24', '19:21:24:30', '60/1'), '2026-12-25T03:21:24.500000+00:00')
                for bad in (None, '', '99:00:00:00', 'x'):
                    self.assertIsNone(fetch.timecode_time('2026-12-24', bad, '60/1'))
            finally:
                os.environ.pop('TZ')
                time.tzset()

    def test_last_sunday(self):
        for today in ('2027-01-03', '2027-01-04', '2027-01-09'):
            self.assertEqual(fetch.last_sunday(date.fromisoformat(today)), '2027-01-03')

    def test_names_and_start_from_the_recorder(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, log = os.path.join(tmp, 'state.json'), os.path.join(tmp, 'log')
            with open(state, 'w') as f:
                json.dump({'services': {'2027-01-03': ['By Hand', NAME]}}, f)
            with open(log, 'w') as f:
                f.write(f'2026-12-27 10:25:02 recording "SUNDAY SERVICE - 2026-12-27", ISO off\n'
                        f'2027-01-03 10:25:07 recording "{NAME}", ISO off\n2027-01-03 10:25:40 live on YouTube\n')
            self.assertEqual(fetch.recording_names('2027-01-03', state), [NAME, 'By Hand'])
            self.assertEqual(fetch.recording_names('2027-01-03', '/none'), [NAME])
            with mock.patch.dict(os.environ, {'TZ': 'America/Los_Angeles'}):
                time.tzset()
                try:
                    self.assertEqual(fetch.started_times(NAME, '2027-01-03', log), ['2027-01-03T18:25:07+00:00'])
                finally:
                    os.environ.pop('TZ')
                    time.tzset()

    def test_a_hanging_read_is_given_up(self):
        began = time.time()
        with self.assertRaisesRegex(RuntimeError, 'asking'):
            fetch.run(['sleep', '30'], 0.3)
        self.assertLess(time.time() - began, 5)

    def test_no_room_and_a_failure_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder, out = os.path.join(tmp, 'nas'), os.path.join(tmp, 'out')
            os.mkdir(folder)
            open(os.path.join(folder, NAME + ' 01.mp4'), 'w').close()
            with mock.patch.object(fetch, 'archive_folder', return_value=(folder, os.listdir(folder))), \
                    mock.patch.object(fetch, 'OUT_DIR', out), \
                    mock.patch.object(fetch.fetch, '__defaults__', (out, '/none', '/none')):
                with mock.patch.object(fetch.shutil, 'disk_usage', return_value=mock.Mock(free=10**9)), \
                        self.assertRaisesRegex(RuntimeError, 'GB free'):
                    fetch.fetch('2027-01-03')
                self.assertEqual(fetch.main(['2027-01-03']), 1)     # an empty file is no recording
            self.assertEqual(os.listdir(out), [])

    def test_only_the_system_copier_reads_the_nas(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, NAME + ' 01.mp4'), 'w') as f:
                f.write('x')
            ran = []

            def run(cmd, timeout):
                ran.append(cmd)
                if cmd[0] == '/bin/cp':
                    shutil.copy(cmd[1], cmd[2])
                return json.dumps({'format': {'duration': '60'}})
            with mock.patch.object(fetch, 'archive_folder', return_value=(tmp, os.listdir(tmp))), \
                    mock.patch.object(fetch, 'KEEP_FREE_BYTES', 0), mock.patch.object(fetch, 'run', side_effect=run):
                target = fetch.fetch('2027-01-03', os.path.join(tmp, 'out'), '/none', '/none')
            nas_file = os.path.join(tmp, NAME + ' 01.mp4')
            self.assertEqual([cmd[0] for cmd in ran if nas_file in cmd], ['/bin/cp'])
            self.assertEqual(os.listdir(target), ['service.json'])

    def test_tidy_keeps_the_newest(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ('2027-01-03', '2027-01-10', '2027-01-17', 'Mine'):
                os.mkdir(os.path.join(tmp, name))
            fetch.tidy(tmp, keep=2)
            self.assertEqual(sorted(os.listdir(tmp)), ['2027-01-10', '2027-01-17', 'Mine'])


class BuildTests(unittest.TestCase):
    """Which sound build_sermon_video uses."""

    def build(self, prepared, uploaded=None, cut_errors=(None,), youtube_error=None):
        raised = prepared if isinstance(prepared, Exception) else None
        with mock.patch.object(migrate_videos, 'find_timings_path', return_value=None), \
                mock.patch.object(migrate_videos, 'find_worship_stream_url', return_value=STREAM), \
                mock.patch.object(migrate_videos, 'fetch_stream_description', return_value=TIMINGS), \
                mock.patch.object(migrate_videos, 'dispatch_event') as self.dispatch, \
                mock.patch.object(migrate_videos, 'SAVED_SERVICES_DIR', '/none'), \
                mock.patch.object(nas, 'prepare', return_value=prepared, side_effect=raised) as self.prepare, \
                mock.patch.object(sermon_recording, 'find_recording', return_value=uploaded), \
                mock.patch.object(sermon_recording, 'download_recording', return_value='from-drive'), \
                mock.patch.object(sermon_recording, 'stream_length', return_value=5530), \
                mock.patch.object(sermon_audio, 'probe_duration', return_value=5530), \
                mock.patch.object(sermon_audio, 'cut_sermon', side_effect=list(cut_errors)) as self.cut, \
                mock.patch.object(sermon_audio, 'download_stream_audio', return_value='from-youtube',
                                  side_effect=youtube_error) as self.download:
            sermon_audio.NOTES.clear()
            return migrate_videos.build_sermon_video('drive', 'F', 'yt', DAY, '01-03-2027')

    def test_the_nas_comes_first_with_moved_times(self):
        self.assertTrue(self.build(('from-nas', ['', 'moved'])))
        self.download.assert_not_called()
        self.assertEqual(self.cut.call_args.args[1], 'from-nas')
        self.assertEqual(self.cut.call_args.kwargs['description'], 'moved')
        self.assertEqual(self.cut.call_args.kwargs['slack'], nas.SLACK_SECONDS)
        self.assertEqual(sermon_audio.NOTES, [])

    def test_youtube_is_the_backup_with_its_own_times(self):
        for prepared, errors in ((nas.Unusable('the recording has no sound'), [None]),
                                 (('from-nas', ['', 'moved']), [ValueError('no sermon'), None])):
            with self.subTest(prepared):
                self.assertTrue(self.build(prepared, cut_errors=errors))
                self.assertEqual(self.cut.call_args.args[1], 'from-youtube')
                self.assertEqual(self.cut.call_args.kwargs['description'], TIMINGS)
                self.assertNotIn('slack', self.cut.call_args.kwargs)
                self.assertIn("NAS recording wasn't used", sermon_audio.NOTES[0])

    def test_both_refused_says_so(self):
        self.assertIsNone(self.build(nas.Unusable('the recording has no sound'), youtube_error=RuntimeError('403')))
        message = self.dispatch.call_args.args[1]['message']
        self.assertIn('You need to upload', message)
        self.assertIn('the recording has no sound', message)

    def test_an_uploaded_recording_still_wins(self):
        self.assertTrue(self.build(nas.Unusable('x'), uploaded={'id': '1', 'name': 'Sermon Recording.m4a'}))
        self.prepare.assert_not_called()
        self.assertEqual(self.cut.call_args.args[1], 'from-drive')


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'needs ffmpeg')
class WholePathTests(unittest.TestCase):
    """A split ATEM recording on a pretend NAS, through to the finished sermon video. The
    sermon is the only 440 Hz tone, so the cut can be measured."""
    SERMON = (480.0, 800.0)     # where it really is in the recording

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.nas = os.path.join(cls.tmp.name, 'nas')
        os.mkdir(cls.nas)
        a, b = cls.SERMON
        sound = f"aevalsrc='0.3*sin(2*PI*t*if(between(t,{a},{b}),440,2000))':s=16000:d=1000"
        whole = os.path.join(cls.tmp.name, 'whole.mp4')
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=s=64x36:r=5:d=1000',
                        '-f', 'lavfi', '-i', sound, '-c:v', 'libx264', '-preset', 'ultrafast', '-g', '5', '-c:a', 'aac', whole],
                       check=True)
        for number, cut in ((1, ['-t', '600']), (2, ['-ss', '600'])):
            subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', *cut, '-i', whole, '-c', 'copy',
                            os.path.join(cls.nas, f'{NAME} 0{number}.mp4')], check=True)

        cls.sounds = os.path.join(cls.tmp.name, 'sounds')
        started = (LIVE - timedelta(seconds=63.7)).isoformat()      # so the offset by the clocks is 60
        with mock.patch.object(fetch, 'KEEP_FREE_BYTES', 0), \
                mock.patch.object(fetch, 'archive_folder', return_value=(cls.nas, os.listdir(cls.nas))), \
                mock.patch.object(fetch, 'started_times', return_value=[started]):
            fetch.fetch('2027-01-03', cls.sounds, '/none', '/none')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.work = tempfile.mkdtemp(dir=self.tmp.name)
        self.youtube = mock.Mock()
        self.youtube.videos().list().execute.return_value = {
            'items': [{'liveStreamingDetails': {'actualStartTime': '2027-01-03T18:26:00Z'}}]}

    def cut(self, error):
        """The finished video, when the clocks are `error` seconds wrong about the recording."""
        start = int(self.SERMON[0] - 60 + error)
        timings = f'00:00 Announcements\n{start // 60}:{start % 60:02d} Sermon - X\n{(start + 320) // 60}:{(start + 320) % 60:02d} Offering'
        out = os.path.join(self.work, 'out.wav')
        def sound_only(audio, image, start, end, path):      # the picture would take minutes
            subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-ss', str(start), '-t', str(end - start),
                            '-i', audio, path], check=True)

        def heard(audio, around, duration, prompt, key):
            at = self.SERMON[0] if 'begins the sermon' in prompt else self.SERMON[1]
            if abs(at - around) > sermon_audio.BOUNDARY_WINDOW_SECONDS:
                raise ValueError('null')
            return at
        with mock.patch.object(nas, 'SOUND_DIR', self.sounds), \
                mock.patch.object(nas.find, '__defaults__', (self.sounds,)), \
                mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'k'}), \
                mock.patch.object(sermon_audio, 'render_sermon_video', side_effect=sound_only), \
                mock.patch.object(sermon_audio, 'ask_gemini_for_boundary', side_effect=heard), \
                mock.patch.object(sermon_audio, 'label_sermon', return_value=[self.SERMON]), \
                mock.patch.object(sermon_audio, 'trim_after_speech', side_effect=lambda a, s, e: e):
            path, (moved, _) = nas.prepare(DAY, self.youtube, STREAM, (timings, ''), self.work)
            sermon_audio.cut_sermon(moved, path, 'image', out, slack=nas.SLACK_SECONDS)
        return out

    def sermon_seconds(self, path):
        """(seconds before the 440 Hz tone, seconds of it, seconds after it)."""
        pcm = subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', path, '-vn', '-ac', '1', '-ar', '8000', '-f', 's16le', '-'],
                             check=True, capture_output=True).stdout
        samples = array.array('h', pcm)
        kinds = []
        for i in range(0, len(samples) - 800, 800):
            block = samples[i:i + 800]
            crossings = sum((a < 0) != (b < 0) for a, b in zip(block, block[1:]))
            kinds.append(crossings < 200)
        return kinds.index(True) / 10, sum(kinds) / 10, kinds[::-1].index(True) / 10

    def test_the_whole_sermon_is_in_the_video_however_the_clocks_disagree(self):
        for error in (0, 12, -12, 45, -45):
            with self.subTest(error):
                before, sermon, after = self.sermon_seconds(self.cut(error))
                self.assertFalse(sermon_audio.RESULT['private'])
                self.assertAlmostEqual(sermon, 320, delta=1)
                self.assertLess(before, sermon_audio.EDGE_LOOSE_SECONDS + 1)
                self.assertLess(after, sermon_audio.EDGE_LOOSE_SECONDS + 1)

    def test_far_off_is_found_by_listening_and_private(self):
        _, sermon, _ = self.sermon_seconds(self.cut(100))
        self.assertAlmostEqual(sermon, 320, delta=1)
        self.assertTrue(sermon_audio.RESULT['private'])

    def test_silent_recording(self):
        quiet = os.path.join(self.work, 'quiet.m4a')
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'anullsrc=d=5', '-c:a', 'aac', quiet], check=True)
        with self.assertRaisesRegex(nas.Unusable, 'no sound'):
            nas.check_sound(quiet)


if __name__ == '__main__':
    unittest.main()
