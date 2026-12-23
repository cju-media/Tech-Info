import json
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

import sermon_backlog as b

FRIDAY = datetime(2027, 1, 1, 18, tzinfo=timezone.utc)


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
            self.assertIn(f"https://www.fccla.org/ows/{e['key']}", text)
            self.assertNotIn(' LINK', text)

    def test_releases_are_tuesday_thursday_saturday_and_never_twice(self):
        first = b.release_times([], FRIDAY, 3)
        self.assertEqual([f'{s:%a %d %H}' for s in first], ['Tue 05 10', 'Thu 07 10', 'Sat 09 10'])
        more = b.release_times([{'release': s.isoformat()} for s in first], FRIDAY, 2)
        self.assertEqual([f'{s:%a %d}' for s in more], ['Tue 12', 'Thu 14'])

    def test_place_in_the_playlist(self):
        d = lambda n: date(2026, 1, n)
        self.assertEqual(b.position_for(d(5), [d(9), None, d(7), d(3)]), 3)  # newest first
        self.assertEqual(b.position_for(d(5), [d(3), d(7), d(9)]), 1)        # oldest first
        self.assertEqual(b.position_for(d(1), [d(9), d(7)]), 2)
        self.assertEqual(b.position_for(d(20), [d(9), d(7)]), 0)
        self.assertEqual(b.position_for(d(1), []), 0)

    def test_one_failure_does_not_stop_or_shift_the_rest(self):
        entries = [{'key': f'1-{n}-26', 'title': f'T{n} || FCCLA Sermon', 'stream': 's'} for n in (4, 11, 18, 25)]
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'list.json')
            with open(path, 'w') as f:
                json.dump(entries, f)

            def publish(drive, youtube, all_entries, entry, release):
                if entry['key'] == '1-4-26':
                    raise ValueError('no sermon')
                entry.update(status='done', video_id='v' + entry['key'], release=release.isoformat())
                return []
            with mock.patch.object(b, 'LIST_PATH', path), mock.patch.object(b, 'publish', publish), \
                    mock.patch.object(b, 'playlist', lambda y: []), mock.patch.object(b.migrate_videos, 'get_drive_service'), \
                    mock.patch.object(b.migrate_videos, 'get_youtube_service'), \
                    mock.patch.object(b.migrate_videos, 'notify_problem') as text, mock.patch.dict(os.environ, {'DRY_RUN': ''}):
                b.main(datetime(2026, 12, 24, tzinfo=timezone.utc))
                text.assert_not_called()
                b.main(FRIDAY)
                b.main(FRIDAY + timedelta(days=7))
            with open(path) as f:
                after = json.load(f)
        self.assertEqual([e['status'] for e in after], ['failed', 'done', 'done', 'done'])
        self.assertEqual([e.get('release', '')[:10] for e in after], ['', '2027-01-05', '2027-01-07', '2027-01-12'])
        self.assertIn('T4 || FCCLA Sermon: not made', text.call_args_list[0][0][1])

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
