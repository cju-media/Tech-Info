"""Tests for the Christmas Eve sermon videos, on 2026's plan. No network; the cut test needs ffmpeg.

Run from this directory:  python -m unittest test_christmas_eve_sermons -v
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

os.environ['XMAS_PLAN'] = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'Christmas Eve', 'plan-2026.json')
import christmas_eve_sermons as xmas  # noqa: E402
import migrate_videos
import sermon_audio

EIGHT, ELEVEN = xmas.SERVICES
SERVICES_DIR = os.path.join(xmas.REPO, 'Worship Scripts', 'services')
AT_3AM = datetime(2026, 12, 25, 11, 4, tzinfo=timezone.utc)


def video(vid, title, start, end, duration='PT1H40M0S', description=''):
    return {'id': vid, 'snippet': {'title': title, 'description': description},
            'contentDetails': {'duration': duration},
            'liveStreamingDetails': {k: v for k, v in (('actualStartTime', start), ('actualEndTime', end)) if v}}


FIVE = video('five', "A Children’s Christmas Eve", '2026-12-25T00:55:00Z', '2026-12-25T02:10:00Z')
V8 = video('dIRzmu8dR8M', 'Candlelight Christmas Eve', '2026-12-25T03:29:00Z', '2026-12-25T05:30:00Z')
V11 = video('HUKKir8EBRM', 'Christmas Eve Candlelight & Communion', '2026-12-25T06:29:00Z', '2026-12-25T08:20:00Z')


def fake_youtube(videos, sermon_playlist=()):
    yt = mock.MagicMock()

    def items(**kw):
        rows = sermon_playlist if kw['playlistId'] == migrate_videos.YOUTUBE_PLAYLIST_ID else [
            (v['id'], v['snippet']['title']) for v in videos]
        return mock.Mock(execute=lambda: {'items': [
            {'snippet': {'title': t, 'resourceId': {'videoId': i}}} for i, t in rows]})
    yt.playlistItems().list.side_effect = items
    yt.videos().list.side_effect = lambda **kw: mock.Mock(
        execute=lambda: {'items': [v for v in videos if v['id'] in kw['id'].split(',')]})
    return yt


class StreamTests(unittest.TestCase):
    def test_each_service_gets_its_own_stream(self):
        yt = fake_youtube([FIVE, V11, V8])
        self.assertEqual(xmas.find_stream(yt, EIGHT)['id'], V8['id'])
        self.assertEqual(xmas.find_stream(yt, ELEVEN)['id'], V11['id'])

    def test_a_stream_made_again_is_found_by_title(self):
        again = dict(V8, id='again')
        self.assertEqual(xmas.find_stream(fake_youtube([FIVE, again]), EIGHT)['id'], 'again')

    def test_never_the_5pm(self):
        self.assertEqual([s['key'] for s in xmas.SERVICES], ['8pm', '11pm'])
        with self.assertRaises(xmas.Problem):
            xmas.find_stream(fake_youtube([FIVE]), EIGHT)

    def test_waits_for_the_end_and_for_processing(self):
        for v in (video(V8['id'], V8['snippet']['title'], '2026-12-25T03:29:00Z', None),
                  video(V8['id'], V8['snippet']['title'], '2026-12-25T03:29:00Z', '2026-12-25T05:30:00Z', 'P0D')):
            with self.assertRaises(xmas.NotReady):
                xmas.find_stream(fake_youtube([v]), EIGHT)


class ChapterTests(unittest.TestCase):
    def timed(self, key):
        """The service's real chapter list, one chapter every 5 minutes."""
        with open(os.path.join(SERVICES_DIR, f'2026-12-24_{key}', 'chapters.txt'), encoding='utf-8') as f:
            lines = [line.strip() for line in f if line.strip()]
        return lines, '\n'.join(f'{i * 5 // 60}:{i * 5 % 60:02d}:00 {line}' for i, line in enumerate(lines))

    def test_real_chapter_lists(self):
        for key, service, start in (('2000', EIGHT, 'Sermon - Christmas Reflection'),
                                    ('2300', ELEVEN, 'Communion - Rev. Michael Lehman')):
            lines, text = self.timed(key)
            index = next(i for i, line in enumerate(lines) if line.startswith(start))
            span = sermon_audio.find_sermon_span(xmas.as_sermon(text, service['chapter']))
            self.assertEqual(span[:2], (index * 300, index * 300 + 300))

    def test_the_wrong_services_list_is_not_used(self):
        _, five = self.timed('1700')
        self.assertEqual(xmas.as_sermon(five, EIGHT['chapter']), '')
        self.assertEqual(xmas.as_sermon(five, ELEVEN['chapter']), '')


class TimingsTests(unittest.TestCase):
    def test_each_stream_gets_the_push_that_followed_it(self):
        eight, eleven = '1:00:00 Sermon - Christmas Reflection - LVF', '1:10:00 Communion - ML'
        five = "0:40:00 Sermon - Children's Conversation"
        pushes = {'c': ('2026-12-25T00:21:00-08:00', eleven), 'b': ('2026-12-24T21:31:00-08:00', eight),
                  'a': ('2026-12-24T18:11:00-08:00', five)}

        def run(cmd, **_):
            if cmd[1] == 'log':
                return mock.Mock(stdout='\n'.join(f'{k} {v[0]}' for k, v in pushes.items()))
            return mock.Mock(stdout=pushes[cmd[2].split(':')[0]][1])
        with mock.patch.object(xmas.subprocess, 'run', side_effect=run):
            self.assertEqual(xmas.pushed_timings(EIGHT, V8), eight)
            self.assertEqual(xmas.pushed_timings(ELEVEN, V11), eleven)


@unittest.skipUnless(shutil.which('ffmpeg'), 'needs ffmpeg')
class RunTests(unittest.TestCase):
    """main() from the pushed timings to the upload call, with real audio and rendering."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.audio = os.path.join(self.dir, 'stream.m4a')
        subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'sine=frequency=300:duration=1200',
                        '-ac', '1', '-b:a', '32k', self.audio], check=True)
        self.streams = [FIVE, dict(V8, contentDetails={'duration': 'PT20M'}),
                        dict(V11, contentDetails={'duration': 'PT20M'})]
        self.uploads, self.texts, self.events = [], [], []

        def upload(_yt, service, path, url, privacy):
            self.uploads.append((service['key'], round(sermon_audio.probe_duration(path)), url, privacy))
            return 'new-' + service['key']
        self.timings = {'8pm': '0:00 Announcements\n5:00 Sermon - Christmas Reflection - LVF\n12:00 Offertory',
                        '11pm': '0:00 Announcements\n5:00 Communion - ML\n10:00 Choral Response'}
        # end_before_offering: the preacher's last words, 6:00 into the span
        patches = [
            mock.patch.object(xmas, 'STATE_PATH', os.path.join(self.dir, 'state.json')),
            mock.patch.object(xmas, 'upload', side_effect=upload),
            mock.patch.object(xmas, 'finish', return_value=[]),
            mock.patch.object(xmas, 'find_folder', return_value=None),
            mock.patch.object(xmas, 'pushed_timings', side_effect=lambda s, _: self.timings[s['key']]),
            mock.patch.object(sermon_audio, 'download_stream_audio', side_effect=lambda *_: self.audio),
            mock.patch.object(sermon_audio, 'ask_gemini_for_boundary', return_value=660),
            mock.patch.object(sermon_audio, 'trim_after_speech', side_effect=lambda _a, _s, end: end),
            mock.patch.object(migrate_videos, 'get_drive_service', return_value=mock.MagicMock()),
            mock.patch.object(migrate_videos, 'get_or_create_folder'),
            mock.patch.object(migrate_videos, 'get_youtube_service', side_effect=lambda: fake_youtube(self.streams)),
            mock.patch.object(migrate_videos, 'notify_problem', side_effect=lambda _d, m: self.texts.append(m)),
            mock.patch.object(migrate_videos, 'dispatch_event', side_effect=lambda *a: self.events.append(a)),
            mock.patch.object(sermon_audio, 'MIN_SERMON_SECONDS', 180),
            mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'x', 'DRY_RUN': ''}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_both_go_up_public_once(self):
        xmas.main(AT_3AM)
        pad = sermon_audio.SPEECH_TAIL_PAD_SECONDS
        self.assertEqual(self.uploads, [
            ('8pm', round(360 + pad), 'https://www.youtube.com/watch?v=dIRzmu8dR8M', 'public'),
            ('11pm', 300, 'https://www.youtube.com/watch?v=HUKKir8EBRM', 'public')])
        self.assertEqual((self.texts, len(self.events)), ([], 2))
        xmas.main(AT_3AM + timedelta(hours=1))
        self.assertEqual(len(self.uploads), 2)

    def test_a_very_short_one_is_private_and_texted(self):
        self.timings['11pm'] = '5:00 Communion - ML\n6:40 Choral Response'
        xmas.main(AT_3AM)
        self.assertEqual(self.uploads[1][3], 'private')
        self.assertIn('PRIVATE', self.texts[0])

    def test_refused_download_is_texted_once_and_retried(self):
        with mock.patch.object(sermon_audio, 'download_stream_audio', side_effect=RuntimeError('not a bot')):
            xmas.main(AT_3AM)
            xmas.main(AT_3AM + timedelta(minutes=10))   # too soon
            xmas.main(AT_3AM + timedelta(minutes=30))
        self.assertEqual(len(self.texts), 2)            # one per service
        xmas.main(AT_3AM + timedelta(minutes=60))
        self.assertEqual(len(self.uploads), 2)

    def test_partial_audio_waits_quietly(self):
        self.streams[1]['contentDetails'] = {'duration': 'PT2H'}
        xmas.main(AT_3AM)
        self.assertEqual([u[0] for u in self.uploads], ['11pm'])
        self.assertEqual(self.texts, [])

    def test_failed_upload_is_not_repeated(self):
        with mock.patch.object(xmas, 'upload', side_effect=OSError('reset')) as up:
            xmas.main(AT_3AM)
            xmas.main(AT_3AM + timedelta(hours=1))
        self.assertEqual(up.call_count, 2)              # once per service
        self.assertEqual(len(self.texts), 2)

    def test_dry_run_and_wrong_day_do_nothing(self):
        xmas.main(AT_3AM - timedelta(hours=1))
        xmas.main(AT_3AM.replace(year=2027))
        with mock.patch.dict(os.environ, {'DRY_RUN': '1'}):
            xmas.main(AT_3AM)
        self.assertEqual((self.uploads, self.texts, self.events), ([], [], []))
        self.assertFalse(os.path.exists(xmas.STATE_PATH))


class PlanTests(unittest.TestCase):
    def test_nothing_happens_until_the_plan_is_ready(self):
        with mock.patch.dict(xmas.PLAN, {'ready': False}), mock.patch.object(migrate_videos, 'get_drive_service') as drive:
            xmas.main(AT_3AM)
        drive.assert_not_called()


class DescriptionTests(unittest.TestCase):
    def test_links(self):
        text = xmas.build_description(EIGHT, 'https://www.youtube.com/watch?v=abc')
        self.assertIn('Watch the Service: https://www.youtube.com/watch?v=abc', text)
        self.assertIn('https://www.fccla.org/ows/12-24-26-8pm', text)
        self.assertNotIn(' LINK', text)


if __name__ == '__main__':
    unittest.main()
