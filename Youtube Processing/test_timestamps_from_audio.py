"""Tests for timestamps_from_audio.py: python3 "Youtube Processing/test_timestamps_from_audio.py" """
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import timestamps_from_audio as ta  # noqa: E402
from test_check_timestamps import ANSWERS, QUIET, TRUE, WORDS  # noqa: E402

NAMES = [name for _, name in TRUE]


def reply(status, text='', data=None):
    def fail():
        if status >= 400:
            raise ta.requests.HTTPError(str(status))
    return types.SimpleNamespace(status_code=status, text=text, json=lambda: data, raise_for_status=fail)


class Sound(unittest.TestCase):
    def test_silent_recording_is_a_failure(self):
        with self.assertRaises(ta.AudioProblem):
            ta.check_sound(ta.dead_stretches([-100.0] * 1200), 600)

    def test_half_an_hour_lost_is_a_failure(self):
        levels = [-20.0] * 7200 + [-90.0] * 3600
        with self.assertRaises(ta.AudioProblem):
            ta.check_sound(ta.dead_stretches(levels), 5400)

    def test_a_short_dropout_is_a_note(self):
        levels = [-20.0] * 7200 + [-90.0] * 400 + [-20.0] * 2000
        self.assertEqual(ta.check_sound(ta.dead_stretches(levels), 4800), ['no sound from 1:00:00 to 1:03:20'])

    def test_a_quiet_room_is_not_silence(self):
        self.assertEqual(ta.dead_stretches([-55.0] * 1200), [])


class Captions(unittest.TestCase):
    def test_backed_times(self):
        rows = ta.backed_times(NAMES, ANSWERS, WORDS, QUIET)
        found = {name: at for at, name, why in rows if not why}
        self.assertEqual(found, {n: t for t, n in TRUE if n not in ('Hymn of Gathering', 'Postlude')})

    def test_unbacked_time_is_marked(self):
        rows = ta.backed_times(NAMES, {**ANSWERS, 8: (1200, 'words', 'Thank you choir for')}, WORDS, QUIET)
        self.assertEqual(rows[7], (1200, 'Sermon - Hope - C', 'no words or quiet gap at that time'))

    def test_music_heard_late_is_moved_back_and_marked(self):
        rows = ta.backed_times(NAMES, {**ANSWERS, 7: (1010, 'quiet', '')}, WORDS, sorted(QUIET + [(1000, 1010)]))
        self.assertEqual(rows[6], (980, 'Anthem - Choir', 'it could also be 16:50'))

    def test_prelude_pieces(self):
        clear = [(20, 40), (90, 95), (300, 320), (500, 515), (580, 600)]
        self.assertEqual(ta.prelude_starts(3, 600, clear), ([40, 320, 515], True))
        self.assertFalse(ta.prelude_starts(3, 600, sorted(clear + [(400, 413)]))[1])  # a pause inside a piece?
        self.assertEqual(ta.prelude_starts(5, 600, clear), ([], False))
        # As many pauses as pieces, but one is a breath in the talk before: Nov 15, 2026.
        self.assertFalse(ta.prelude_starts(4, 600, clear)[1])

    def test_unclear_prelude_is_marked(self):
        rows = ta.backed_times(NAMES, ANSWERS, WORDS, sorted(QUIET + [(200, 218)]))
        self.assertTrue(rows[1][2] and rows[2][2])

    def test_a_missing_hymn_is_estimated_and_marked(self):
        rows = ta.fill_in([(600, 'Welcome', None), (None, 'Hymn', 'not heard'), (900, 'Prayers', None)], WORDS)
        at, _, why = rows[1]
        self.assertTrue(640 < at < 650, at)
        self.assertIn('estimate', why)

    def work_out(self, words, levels, asker=None, **kw):
        with mock.patch.multiple(ta.ct, fetch_captions=lambda *a: words, fetch_levels=lambda *a: levels), \
                mock.patch.object(ta, 'times_from_captions', asker or (lambda *a: ['rows'])):
            return ta.work_out('v', NAMES, 5400, '', **kw)

    def test_silent_audio_stops_before_gemini(self):
        def never(*a):
            self.fail('asked Gemini')
        with self.assertRaises(ta.AudioProblem):
            self.work_out(WORDS, [-100.0] * 9000, never)

    def test_no_volume_is_said(self):
        rows, notes = self.work_out(WORDS, [])
        self.assertEqual(rows, ['rows'])
        self.assertIn('volume was not measured', notes[0])

    def test_captions_from_the_api_when_the_download_is_refused(self):
        with mock.patch.object(ta, 'captions_from_api', return_value=WORDS) as api:
            self.assertEqual(self.work_out(None, [], youtube='yt')[0], ['rows'])
            api.assert_called_once_with('yt', 'v')

    def test_srt(self):
        text = ('1\r\n00:00:01,000 --> 00:00:05,000\r\nhello there\r\n\r\n'
                '2\r\n01:00:03,500 --> 01:00:05,500\r\nmy friend\r\n')
        self.assertEqual(ta.srt_words(text), [(1, 'hello'), (3, 'there'), (3603.5, 'my'), (3604.5, 'friend')])

    def test_no_captions(self):
        with self.assertRaises(ta.AudioProblem):
            self.work_out(None, [-20.0] * 9000)

    def test_gemini_refusal_is_passed_on(self):
        def refuse(*a):
            raise ta.GeminiRefused('cap')
        with self.assertRaises(ta.GeminiRefused):
            self.work_out(WORDS, [-20.0] * 9000, refuse)


class Listening(unittest.TestCase):
    def test_windows_cover_everything(self):
        self.assertEqual(ta.windows(1500), [(0, 630), (600, 1230), (1200, 1500)])

    def test_times_from_the_clip_or_from_the_recording(self):
        def starts(*given):
            return [e[0] for e in ta.read_entries({'entries': [{'start': g} for g in given]}, 600, 1230)]
        self.assertEqual(starts('00:00', '05:00'), [600, 900])
        self.assertEqual(starts('10:00', '15:00'), [600, 900])
        self.assertEqual(ta.recording_time(42, 2300, 2400), 2342)
        self.assertEqual(ta.recording_time(2342, 2300, 2400), 2342)

    def test_a_bare_list(self):
        self.assertEqual(ta.read_entries([{'start': '00:00'}], 0, 60), [(0, '', '', '')])
        self.assertEqual(ta.match(['A'], [], '', lambda parts: [{'n': 1, 'start': '0:05'}]), {1: (5, False)})
        self.assertEqual(ta.listen_again('v', 'A', 100, 0, 900, lambda parts: [{'time': '00:42'}]), 102)

    def test_join_drops_the_repeat_at_a_seam(self):
        first = [(0, 'instrumental', 'organ', ''), (590, 'speech', 'welcome', 'Good morning'), (610, 'singing', 'hymn', '')]
        second = [(600, 'speech', 'someone talking', 'to church'), (610, 'singing', 'hymn', 'Joy')]
        self.assertEqual(ta.join([((0, 630), first), ((600, 1200), second)]), first[:2] + second[1:])

    def test_only_agreeing_times_count(self):
        rows = ta.settle(['Announcements', 'A', 'B', 'C', 'D'],
                         {2: (100, True), 3: (200, True), 4: (300, True)}, {2: 103, 3: 230, 4: None})
        self.assertEqual([(at, bool(why)) for at, _, why in rows],
                         [(0, False), (103, False), (200, True), (300, True), (None, True)])

    def test_two_listens_that_disagree_mean_no_sound(self):
        with mock.patch.multiple(ta, listen=lambda *a: [(0, 'speech', 'x', 'y')], match=lambda *a: {
                n: (n * 100, True) for n in range(1, 6)}, listen_again=lambda *a: None):
            with self.assertRaises(ta.AudioProblem):
                ta.find_times('v', list('ABCDE'), 900, '')

    def test_out_of_order_is_marked(self):
        rows = ta.settle(['A', 'B'], {1: (300, True), 2: (200, True)}, {1: 300, 2: 200})
        self.assertTrue(all(why for _, _, why in rows))


class Asking(unittest.TestCase):
    def ask(self, answer):
        with mock.patch.object(ta.requests, 'post', return_value=answer) as post, \
                mock.patch.object(ta.time, 'sleep'), mock.patch.dict(os.environ, GEMINI_API_KEY='k'):
            try:
                return ta.ask([]), post.call_count
            except Exception as e:
                return type(e), post.call_count

    def test_spending_cap_is_not_retried(self):
        for answer in (reply(429, 'exceeded its monthly spending cap'), reply(402, 'Payment Required')):
            self.assertEqual(self.ask(answer), (ta.GeminiRefused, 1))

    def test_busy_is_retried(self):
        self.assertEqual(self.ask(reply(429, 'busy')), (ValueError, 4))

    def test_unopenable_recording(self):
        self.assertEqual(self.ask(reply(403, 'private')), (ta.AudioProblem, 1))


class Publishing(unittest.TestCase):
    ROWS = [(at, name, None) for at, name in TRUE]

    def test_pressed_times_win(self):
        text = '0:00 Announcements\n5:00 Prelude\n9:00 Welcome'
        self.assertIn('already has times', ta.why_not_publish(self.ROWS, text))
        self.assertIsNone(ta.why_not_publish(self.ROWS, 'Welcome!'))

    def test_too_many_doubts(self):
        rows = [(at, name, 'x') for at, name, _ in self.ROWS[:4]] + self.ROWS[4:]
        self.assertIn('need checking', ta.why_not_publish(rows, ''))

    def test_lines_are_far_enough_apart(self):
        self.assertEqual(ta.chapter_text([(0, 'A', None), (None, 'B', 'x'), (50, 'D', None), (45, 'C', None)]),
                         [(0, 'A'), (45, 'C')])


class Running(unittest.TestCase):
    def run_main(self, *args, description='Welcome!', result=None, state='none'):
        """(exit code, descriptions published, texts sent)."""
        video = {'snippet': {'description': description, 'title': 't', 'liveBroadcastContent': state},
                 'contentDetails': {'duration': 'PT1H40M'}}
        call = types.SimpleNamespace(execute=lambda: {'items': [video]})
        youtube = types.SimpleNamespace(videos=lambda: types.SimpleNamespace(list=lambda **kw: call))
        updater = types.SimpleNamespace(get_youtube_service=lambda: youtube)
        sent, texts = [], []

        def work_out(*a):
            if isinstance(result, Exception):
                raise result
            return [(at, name, None) for at, name in TRUE], []
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(ta, 'work_out', work_out), \
                mock.patch.dict(sys.modules, update_youtube_stream=updater), \
                mock.patch.object(sys, 'argv', ['x', '--service', '2027-01-03', *args]), \
                mock.patch.multiple(ta.service_keys, read_stream=lambda key: {'video_id': 'v'},
                                    read_text=lambda path: '\n'.join(NAMES), service_dir=lambda key: folder), \
                mock.patch.multiple(ta.ct, fetch_program=lambda key: '', text_problem=texts.append,
                                    publish=lambda y, v, s, d: sent.append(d)):
            try:
                ta.main()
                code = 0
            except SystemExit as e:
                code = e.code
        return code, sent, texts

    def test_only_prints_unless_told_to_publish(self):
        self.assertEqual(self.run_main(), (0, [], []))

    def test_publishes_every_item(self):
        code, sent, texts = self.run_main('--publish')
        self.assertEqual((code, texts), (0, []))
        self.assertTrue(sent[0].startswith('Welcome!\n\n00:00 Announcements\n2:00 Organ Prelude'))
        self.assertEqual(len(ta.ct.chapters(sent[0])), len(TRUE))

    def test_pressed_times_are_left(self):
        code, sent, texts = self.run_main('--publish', description='0:00 A\n1:00 B\n2:00 C')
        self.assertEqual((code, sent, len(texts)), (1, [], 1))

    def test_a_failure_is_texted(self):
        for problem in (ta.AudioProblem('90% of the recording has no sound'), ta.GeminiRefused('cap'), ValueError('x')):
            code, sent, texts = self.run_main('--publish', result=problem)
            self.assertEqual((code, sent), (1, []))
            self.assertIn(str(problem), texts[0])

    def test_still_live(self):
        self.assertIn('not ready', self.run_main('--publish', state='live')[0])


if __name__ == '__main__':
    unittest.main()
