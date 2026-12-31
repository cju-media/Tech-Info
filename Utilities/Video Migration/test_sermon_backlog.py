import json
import os
import subprocess
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

import sermon_backlog as b
import sermon_playlist as p

FRIDAY = datetime(2027, 1, 1, 22, tzinfo=timezone.utc)


class BacklogTest(unittest.TestCase):
    def test_the_list_is_ready(self):
        with open(b.LIST_PATH, encoding='utf-8') as f:
            entries = json.load(f)
        self.assertEqual(len({e['key'] for e in entries}), len(entries))
        self.assertEqual(entries, sorted(entries, key=lambda e: b.service_day(e['key'])))
        for e in entries:
            self.assertLessEqual(len(e['title']), 100)
            self.assertIn(' || FCCLA Sermon', e['title'])
            text = b.build_description(e)
            # The website has no programs from before 2025.
            self.assertEqual(f"https://www.fccla.org/ows/{e['key']}" in text, b.service_day(e['key']).year >= 2025)
            self.assertNotIn(' LINK', text)

    def test_releases_are_tuesday_thursday_saturday_and_never_twice(self):
        first = b.release_times([], FRIDAY, 3)
        self.assertEqual([f'{s:%a %d %H}' for s in first], ['Tue 05 10', 'Thu 07 10', 'Sat 09 10'])
        more = b.release_times([{'release': s.isoformat()} for s in first], FRIDAY, 2)
        self.assertEqual([f'{s:%a %d}' for s in more], ['Tue 12', 'Thu 14'])

    def test_moves_or_adds_a_sermon(self):
        rows = [{'id': 'i-' + v, 'snippet': {'title': v, 'resourceId': {'videoId': v}}} for v in ('x', 'new', 'mid', 'old')]
        youtube = mock.MagicMock()
        youtube.playlistItems().list().execute.return_value = {'items': rows}
        ranks = {'new': (date(2026, 1, 25), 1), 'mid': (date(2026, 1, 18), 1), 'old': (date(2026, 1, 4), 1)}
        with mock.patch.object(p, 'known_ranks', return_value=ranks):
            youtube.playlistItems().update().execute.side_effect = OSError('manualSortRequired')
            self.assertFalse(p.place(youtube, 'x', date(2026, 1, 11)))
            youtube.playlistItems().update().execute.side_effect = None
            self.assertTrue(p.place(youtube, 'x', date(2026, 1, 11)))
            body = youtube.playlistItems().update.call_args[1]['body']
            self.assertEqual((body['id'], body['snippet']['position']), ('i-x', 2))
            youtube.playlistItems().insert.assert_not_called()
            self.assertTrue(p.place(youtube, 'sunday', date(2026, 12, 27)))
            self.assertEqual(youtube.playlistItems().insert.call_args[1]['body']['snippet']['position'], 0)

    def test_place_in_the_playlist(self):
        d = lambda n, kind=1: (date(2026, 1, n), kind)
        self.assertEqual(p.position_for(d(5), [d(9), None, d(7), d(3)]), 3)  # newest first
        self.assertEqual(p.position_for(d(5), [d(3), d(7), d(9)]), 1)        # oldest first
        self.assertEqual(p.position_for(d(1), [d(9), d(7)]), 2)
        self.assertEqual(p.position_for(d(20), [d(9), d(7)]), 0)
        self.assertEqual(p.position_for(d(1), []), 0)
        # Above its own livestream, and not misled by a new one left at the end.
        self.assertEqual(p.position_for(d(5), [d(9), d(9, 0), d(5, 0), d(3), d(20)]), 2)
        # Nor by an old one near the top.
        self.assertEqual(p.position_for(d(5), [d(9), d(1), d(8), d(7), d(3)]), 4)

    def test_every_backlog_sermon_goes_above_its_own_service(self):
        """In the playlist as it is: each livestream below its sermon, newest first."""
        ranks = p.known_ranks()
        order = sorted(ranks, key=ranks.get, reverse=True)
        with open(b.LIST_PATH, encoding='utf-8') as f:
            for e in json.load(f):
                if e['stream'] not in ranks:  # not on the website's list, so nothing to go above
                    continue
                if e.get('replaces'):  # it goes above the video it replaces, too
                    continue
                there = [v for v in order if v not in (e.get('video_id'),)]
                day = b.service_day(e['key'])
                below = there[p.position_for((day, 1), [ranks[v] for v in there])]
                self.assertEqual(ranks[below], (day, 0), e['key'])

    def run_backlog(self, entries, mode, now, **patches):
        """Runs main() on a list of its own. Returns (the list after, the pause asked for, the texts)."""
        with tempfile.TemporaryDirectory() as folder:
            path, output = os.path.join(folder, 'list.json'), os.path.join(folder, 'output')
            with open(path, 'w') as f:
                json.dump(entries, f)
            env = {'DRY_RUN': '', 'MODE': mode, 'GITHUB_OUTPUT': output}
            with mock.patch.multiple(b, LIST_PATH=path, playlist=lambda y: [], **patches), \
                    mock.patch.object(b.migrate_videos, 'get_drive_service'), \
                    mock.patch.object(b.migrate_videos, 'get_youtube_service'), \
                    mock.patch.object(b.migrate_videos, 'notify_problem') as text, mock.patch.dict(os.environ, env):
                b.main(now)
            with open(path) as f:
                after = json.load(f)
            wait = None
            if os.path.exists(output):
                with open(output) as f:
                    wait = f.read().strip()
        return after, wait, [call[0][1] for call in text.call_args_list]

    @staticmethod
    def sermons(*days, **more):
        return [{'key': f'1-{n}-26', 'title': f'T{n} || FCCLA Sermon', 'stream': 's', **more} for n in days]

    def test_makes_one_at_a_time_until_all_are_made(self):
        def make(youtube, entry):
            if entry['key'] == '1-4-26':
                raise ValueError('no sermon')
            entry.update(status='made', notes=[])
        entries, order = self.sermons(4, 11), []
        for _ in range(4):
            entries, wait, texts = self.run_backlog(entries, 'make', FRIDAY, make_and_keep=make)
            order.append(([e.get('status') for e in entries], wait))
        # The failed one goes last, and is given up after three tries.
        self.assertEqual(order, [(['failed', None], 'wait=30'), (['failed', 'made'], 'wait=30'),
                                 (['failed', 'made'], 'wait=30'), (['failed', 'made'], None)])
        self.assertEqual(entries[0]['tries'], 3)
        self.assertIn('giving up', texts[0])
        self.assertIn('1 are waiting', texts[1])

    def test_fills_this_week_first(self):
        jan1 = [{'release': '2027-01-01T10:00:00-08:00'}]
        sunday = b.TZ.localize(datetime(2026, 12, 27, 0, 12))
        self.assertEqual([f'{s:%a %d}' for s in b.release_times(jan1, sunday, 4)], ['Tue 29', 'Thu 31', 'Tue 05', 'Thu 07'])

    def test_a_remake_comes_first_and_ignores_the_wrong_copy(self):
        made = []

        def make(youtube, entry):
            made.append(entry['key'])
            entry.update(status='made', notes=[])
        entries = self.sermons(4, 11) + self.sermons(18, remake_of='wrong')
        with mock.patch.object(b, 'save'), mock.patch.object(b.migrate_videos, 'notify_problem'), \
                mock.patch.object(b, 'playlist', lambda y: [('wrong', entries[2]['title'])]), \
                mock.patch.object(b, 'make_and_keep', make):
            b.run_make(entries, None, FRIDAY)
            b.run_make(entries, None, FRIDAY)
        self.assertEqual(made, ['1-18-26', '1-4-26'])

    def test_a_saved_service_is_used_instead_of_a_download(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(b, 'SERVICES_DIR', folder):
            entries = self.sermons(4) + self.sermons(11, replaces='flawed') + self.sermons(18, remake_of='wrong')
            entries[0]['stream'], entries[1]['stream'], entries[2]['stream'] = 'one', 'two', 'three'
            self.assertEqual([e['stream'] for e in b.to_make(entries)], ['three', 'two', 'one'])
            path = os.path.join(folder, 'one.mp4')
            subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=s=64x64:d=2', '-f', 'lavfi', '-i', 'sine=d=2',
                            '-shortest', '-c:a', 'aac', path], check=True)
            entries[0].update(status='failed', tries=1)
            self.assertEqual(b.to_make(entries)[0]['stream'], 'one')
            with mock.patch.object(b.sermon_audio, 'download_stream_audio', return_value='downloaded') as download:
                audio = b.service_audio(entries[0], folder)
                download.assert_not_called()
                self.assertAlmostEqual(b.sermon_audio.probe_duration(audio), 2, delta=0.2)
                self.assertEqual(b.service_audio(entries[1], folder), 'downloaded')
            self.assertTrue(os.path.exists(path))

    def test_waits_out_the_service_and_the_monday_upload(self):
        at = lambda *when: b.quiet_minutes(b.TZ.localize(datetime(2027, 1, *when)))
        self.assertEqual([at(3, 4, 59), at(3, 5), at(3, 12, 30), at(3, 13)], [0, 480, 30, 0])
        self.assertEqual([at(4, 9), at(4, 11), at(5, 9)], [120, 0, 0])
        make = mock.Mock()
        _, wait, _ = self.run_backlog(self.sermons(4), 'make', b.TZ.localize(datetime(2027, 1, 3, 5)), make_and_keep=make)
        self.assertEqual(wait, 'wait=300')
        make.assert_not_called()

    def test_a_refused_download_is_not_the_sermons_fault(self):
        make = mock.Mock(side_effect=subprocess.CalledProcessError(1, ['yt-dlp'], stderr="ERROR: confirm you're not a bot"))
        entries, waits, texts = self.sermons(4), [], []
        for _ in range(b.STOP_AFTER_REFUSALS):
            entries, wait, text = self.run_backlog(entries, 'make', FRIDAY, make_and_keep=make)
            waits.append(wait)
            texts += text
        self.assertEqual(entries[0].get('tries', 0), 0)
        self.assertEqual(waits, ['wait=180'] * (b.STOP_AFTER_REFUSALS - 1) + [None])
        self.assertEqual(len(texts), 2)

    def test_uploads_three_a_week(self):
        with tempfile.TemporaryDirectory() as folder:
            entries = self.sermons(4, 11, 18, 25, status='made', notes=['check it'])
            entries[1]['status'] = 'failed'
            entries += self.sermons(26, 27, status='made', notes=[])
            for e in entries:
                if e['key'] != '1-27-26':
                    open(os.path.join(folder, e['key'] + '.mp4'), 'w').close()
            patches = dict(VIDEOS_DIR=folder, upload=lambda y, entry, path, release: 'v' + entry['key'],
                           add_to_playlist=mock.Mock(return_value=[]), artwork=mock.Mock(), get_stream=mock.Mock())
            with mock.patch.object(b.migrate_videos, 'MediaFileUpload'):
                once, wait, texts = self.run_backlog(entries, 'upload', FRIDAY, **patches)
                again, _, none = self.run_backlog(once, 'upload', FRIDAY + timedelta(days=1), **patches)
                later, _, _ = self.run_backlog(again, 'upload', FRIDAY + timedelta(days=7), **patches)
            self.assertEqual([e.get('release', '')[:10] for e in once], ['2027-01-05', '', '2027-01-07', '2027-01-09', '', ''])
            self.assertEqual(once[5].get('status'), None)  # its file is gone, so it is made again
            self.assertEqual(wait, 'wait=1')
            self.assertIn('T4, https://youtu.be/v1-4-26 (check it)', texts[0])
            self.assertEqual((again, none), (once, []))
            self.assertEqual(later[4]['release'][:10], '2027-01-12')
            self.assertEqual(os.listdir(folder), ['1-11-26.mp4'])

    def test_one_already_on_youtube_gets_a_day(self):
        now = datetime(2026, 12, 26, 22, tzinfo=timezone.utc)
        entries = self.sermons(4, status='done', video_id='a', release='2027-01-01T10:00:00-08:00') + self.sermons(11, 18, 25)
        found = {'v11': {'privacyStatus': 'private', 'license': 'youtube'}, 'v18': {'privacyStatus': 'unlisted'}, 'v25': {'privacyStatus': 'public'}}
        youtube = mock.MagicMock()
        youtube.videos().list.side_effect = lambda part, id: mock.Mock(execute=lambda: {'items': [{'status': found[id]}]})
        there = [('v' + e['key'].split('-')[1], e['title']) for e in entries[1:]]
        with mock.patch.object(b, 'playlist', lambda y: there), mock.patch.object(b, 'save'):
            with mock.patch.object(b.migrate_videos, 'notify_problem') as text:
                b.run_upload(entries, None, youtube, now)
                b.run_upload(entries, None, youtube, now)
        self.assertEqual([e.get('release', '')[:10] for e in entries], ['2027-01-01', '2026-12-29', '2026-12-31', ''])
        self.assertEqual({e['status'] for e in entries}, {'done'})
        bodies = [c[1]['body'] for c in youtube.videos().update.call_args_list]
        self.assertEqual(bodies[0], {'id': 'v11', 'status': {'license': 'youtube', 'privacyStatus': 'private', 'publishAt': '2026-12-29T18:00:00Z'}})
        self.assertEqual(len(bodies), 2)
        text.assert_called_once()

    def test_uploads_nothing_before_the_sunday_service_is_over(self):
        touched = mock.Mock(side_effect=AssertionError)
        for hour in (0, 12):
            sunday = b.TZ.localize(datetime(2026, 12, 27, hour, 30))
            with mock.patch.object(b, 'run_upload', touched):
                after, wait, texts = self.run_backlog(self.sermons(4), 'upload', sunday)
            self.assertEqual((after, wait, texts), (self.sermons(4), None, []))

    def test_waits_for_gemini_unless_the_times_are_known(self):
        made = mock.Mock(side_effect=lambda y, e: e.update(status='made'))
        with mock.patch.object(b, 'save'), mock.patch.object(b, 'playlist', lambda y: []), \
                mock.patch.object(b, 'gemini_answers', lambda: False), mock.patch.object(b, 'make_and_keep', made):
            entries = self.sermons(4) + self.sermons(11, remake_of='wrong', timings='1:00 Sermon')
            b.run_make(entries, None, FRIDAY)
            self.assertEqual(b.run_make(entries, None, FRIDAY), b.REFUSED_PAUSE_MINUTES)
        self.assertEqual([e.get('status') for e in entries], [None, 'made'])

    def test_a_replacement_waits_for_approval_and_then_takes_the_place(self):
        with tempfile.TemporaryDirectory() as folder:
            open(os.path.join(folder, '1-4-26.mp4'), 'w').close()
            entries = self.sermons(4, status='made', replaces='old')
            youtube = mock.MagicMock()
            youtube.videos().list().execute.return_value = {'items': [{'snippet': {}, 'status': {'privacyStatus': 'public'}}]}
            with mock.patch.object(b, 'save'), mock.patch.object(b.migrate_videos, 'notify_problem') as text, \
                    mock.patch.object(b, 'VIDEOS_DIR', folder), mock.patch.object(b, 'upload', return_value='new') as upload, \
                    mock.patch.object(b, 'artwork', return_value=b.__file__), \
                    mock.patch.object(b.sermon_playlist, 'items', lambda y: [('old', entries[0]['title'], 'item')]), \
                    mock.patch.object(b.sermon_playlist, 'place', return_value=True) as place:
                b.run_upload(entries, None, youtube, FRIDAY)
                b.run_upload(entries, None, youtube, FRIDAY)
                self.assertEqual((entries[0]['status'], entries[0].get('release')), ('waiting', None))
                self.assertIsNone(upload.call_args[0][3])
                place.assert_not_called()
                youtube.videos().update.assert_not_called()
                entries[0]['approved'] = True
                b.run_upload(entries, None, youtube, FRIDAY)
        self.assertEqual(entries[0]['status'], 'done')
        self.assertEqual(place.call_args[0][1], 'new')
        self.assertEqual([(c[1]['body']['id'], c[1]['body']['status']['privacyStatus']) for c in youtube.videos().update.call_args_list],
                         [('new', 'public'), ('old', 'private')])
        youtube.playlistItems().delete.assert_called_once_with(id='item')
        self.assertEqual(text.call_count, 2)

    def test_a_remake_gets_no_day_until_it_is_approved(self):
        with tempfile.TemporaryDirectory() as folder:
            open(os.path.join(folder, '1-4-26.mp4'), 'w').close()
            entries = self.sermons(4, status='made', remake_of='wrong') \
                + self.sermons(11, status='waiting', remake_of='bad', video_id='dated', release='2027-01-05T10:00:00-08:00')
            youtube = mock.MagicMock()
            youtube.videos().list().execute.return_value = {'items': [{'status': {'privacyStatus': 'private'}}]}
            with mock.patch.object(b, 'save'), mock.patch.object(b.migrate_videos, 'notify_problem'), \
                    mock.patch.object(b, 'VIDEOS_DIR', folder), mock.patch.object(b, 'upload', return_value='new') as upload, \
                    mock.patch.object(b, 'artwork', return_value=b.__file__), mock.patch.object(b, 'playlist', lambda y: []), \
                    mock.patch.object(b, 'add_to_playlist') as add:
                b.run_upload(entries, None, youtube, FRIDAY)
                b.run_upload(entries, None, youtube, FRIDAY)
                self.assertEqual([(e['status'], e.get('release')) for e in entries], [('waiting', None)] * 2)
                self.assertIsNone(upload.call_args[0][3])
                add.assert_not_called()
                youtube.videos().update.assert_called_once_with(
                    part='status', body={'id': 'dated', 'status': {'privacyStatus': 'private'}})
                entries[0]['approved'] = True
                b.run_upload(entries, None, youtube, FRIDAY)
                add.assert_called_once()
        self.assertEqual((entries[0]['status'], entries[0]['release'][:10]), ('done', '2027-01-05'))
        self.assertEqual(entries[1]['status'], 'waiting')

    def test_waits_for_midnight_when_the_allowance_is_used_up(self):
        class HttpError(Exception):
            pass
        spent = mock.Mock(side_effect=HttpError('you have exceeded your quota'))
        evening = b.TZ.localize(datetime(2026, 12, 26, 22, 10))
        after, wait, texts = self.run_backlog(self.sermons(4), 'make', evening, make_and_keep=spent)
        self.assertEqual((after, wait, texts), (self.sermons(4), 'wait=120', []))
        with tempfile.TemporaryDirectory() as folder:
            entries = self.sermons(4, 11, status='made', notes=[])
            for e in entries:
                open(os.path.join(folder, e['key'] + '.mp4'), 'w').close()
            after, _, texts = self.run_backlog(entries, 'upload', FRIDAY, VIDEOS_DIR=folder, upload=spent, get_stream=mock.Mock())
        self.assertEqual([e['status'] for e in after], ['made', 'made'])
        self.assertEqual(len(texts), 1)

    def test_a_day_set_by_hand_is_used(self):
        entry = self.sermons(4, release='2026-12-29T10:00:00-08:00')[0]
        youtube = mock.MagicMock()
        youtube.videos().list().execute.return_value = {'items': [{'status': {'privacyStatus': 'private'}}]}
        for now, day in ((datetime(2026, 12, 27, 8, tzinfo=timezone.utc), '2026-12-29'), (FRIDAY, '2027-01-05')):
            again = dict(entry)
            b.schedule_existing(youtube, [], again, 'v', now)
            self.assertEqual(again['release'][:10], day)

    def test_a_broken_upload_is_not_repeated(self):
        with tempfile.TemporaryDirectory() as folder:
            entries = self.sermons(4, status='made', notes=[])
            open(os.path.join(folder, '1-4-26.mp4'), 'w').close()
            upload = mock.Mock(side_effect=OSError('gone'))
            for _ in range(2):
                entries, _, _ = self.run_backlog(entries, 'upload', FRIDAY, VIDEOS_DIR=folder, upload=upload, get_stream=mock.Mock())
            self.assertEqual(entries[0]['status'], 'check')
            upload.assert_called_once()
            self.assertTrue(os.listdir(folder))

    def test_keeps_the_video_and_what_to_check(self):
        with tempfile.TemporaryDirectory() as folder:
            def make(youtube, entry, work_dir):
                b.sermon_audio.NOTES[:] = ['It is PRIVATE: x', 'music at the end']
                b.sermon_audio.RESULT.update(source='audio', private=True)
                path = os.path.join(work_dir, 'sermon.mp4')
                open(path, 'w').close()
                return path
            entry = self.sermons(4)[0]
            videos = os.path.join(folder, 'videos')
            with mock.patch.multiple(b, VIDEOS_DIR=videos, make=make, MIN_FREE_BYTES=0):
                b.make_and_keep(None, entry)
            self.assertEqual(os.listdir(videos), ['1-4-26.mp4'])
            self.assertEqual((entry['status'], len(entry['notes'])), ('made', 2))

    def test_title_graphic(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {'TITLE_GRAPHICS_ROOT': root}):
            def add(*parts):
                path = os.path.join(root, *parts)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                open(path, 'w').close()
                return path
            sermon = add('Past Weeks', '9-28-25 ', 'Sermon Series 9-28-25', 'SermonSeries_9-28-25.jpg')
            add('Past Weeks', '9-28-25 ', 'Worship Service 9-28-25', 'Service Title_9-28-25.jpg')
            add('Past Weeks', '9-28-25 ', 'Sermon Series 9-28-25', 'SermonSeries_9-28-25.ai')
            service = add('Past Weeks', '12-24-25 8pm', 'Worship Service 12-24-25 8pm', 'x.jpg')
            add('11-8-26', 'Cover_11-8-26.png')
            self.assertEqual(b.title_graphic('9-28-25'), sermon)
            self.assertEqual(b.title_graphic('12-24-25-8pm'), service)
            self.assertIsNone(b.title_graphic('12-24-25-11pm'))
            self.assertIsNone(b.title_graphic('11-8-26'))
            self.assertIsNone(b.title_graphic('8-2-26'))
            with tempfile.TemporaryDirectory() as work:
                self.assertTrue(b.artwork(None, {'key': '9-28-25'}, None, work).startswith(work))

    def test_upload_is_private_until_its_day(self):
        youtube = mock.MagicMock()
        youtube.videos().insert().next_chunk.return_value = (None, {'id': 'new'})
        with mock.patch.object(b.migrate_videos, 'MediaFileUpload'):
            b.upload(youtube, {'key': '9-28-25', 'title': 'T', 'stream': 'abc'}, 'x', b.release_times([], FRIDAY, 1)[0])
        body = youtube.videos().insert.call_args[1]['body']
        self.assertEqual((body['status']['privacyStatus'], body['status']['publishAt']), ('private', '2027-01-05T18:00:00Z'))
        self.assertEqual(body['recordingDetails']['recordingDate'], '2025-09-28T18:30:00Z')

    def test_a_homily_counts_as_the_sermon(self):
        self.assertIn('10:00 Sermon - Homily', b.as_sermon('0:00 Welcome\n10:00 Homily\n20:00 Offertory'))
        self.assertEqual(b.as_sermon('5:00 Sermon - A\n9:00 Homily'), '5:00 Sermon - A\n9:00 Homily')


if __name__ == '__main__':
    unittest.main()
