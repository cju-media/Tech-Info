"""Unit tests for where the sermon's times come from when timings.txt is wrong.

Run from this directory:  python -m unittest test_sermon_fallbacks -v

Gemini and ffmpeg are mocked, so this needs neither a key nor the network.
"""
import os
import unittest
from unittest import mock

import sermon_audio
from sermon_audio import (choose_sermon_span, find_sermon_by_ear, longest_sermon,
                          parse_sermon_stretches, parse_times)

# 2026-12-13: the next item was tapped 18 seconds into the sermon. The YouTube
# description was corrected by hand; timings.txt was not.
BAD_TIMINGS = """50:56 Prayers, Readings, Meditations
1:08:43 Sermon - The Door of Joy - Rev. Lehman
1:09:01 O Magnum Mysterium - Morten Lauridsen
1:30:19 Mary Had a Baby - Traditional Spiritual"""
FIXED_DESCRIPTION = """Download this service's program: https://www.fccla.org/ows/12-13-26
Follow us on Instagram: https://www.instagram.com/1stChurchLA/

50:56 Prayers, Readings, Meditations
1:09:06 Sermon - The Door of Joy - Rev. Lehman
1:22:35 O Magnum Mysterium - Morten Lauridsen
1:30:19 Mary Had a Baby - Traditional Spiritual"""
GOOD_TIMINGS = "00:00 Announcements\n1:00:00 Sermon - X\n1:20:00 Offering"


class ChooseSpanTests(unittest.TestCase):
    def choose(self, timings, description='', by_ear=None):
        side_effect = by_ear if isinstance(by_ear, Exception) else None
        with mock.patch.object(sermon_audio, 'find_sermon_by_ear', return_value=by_ear,
                               side_effect=side_effect) as ear:
            try:
                return choose_sermon_span(timings, 'audio', description, 'The Door of Joy')
            finally:
                self.ear = ear

    def test_december_13_uses_the_corrected_description(self):
        self.assertEqual(self.choose(BAD_TIMINGS, FIXED_DESCRIPTION), (4146, 4955, 'description'))
        self.ear.assert_not_called()

    def test_a_correction_wins_over_plausible_timings(self):
        self.assertEqual(self.choose(GOOD_TIMINGS, FIXED_DESCRIPTION)[2], 'description')

    def test_description_without_chapters_uses_timings(self):
        self.assertEqual(self.choose(GOOD_TIMINGS, 'Make a donation'), (3600, 4800, 'timings'))
        self.ear.assert_not_called()

    def test_listens_when_both_are_bad(self):
        self.assertEqual(self.choose(BAD_TIMINGS, BAD_TIMINGS, by_ear=(4146, 4955)),
                         (4146, 4955, 'audio'))
        self.ear.assert_called_once_with('audio', 'The Door of Joy')

    def test_listens_when_there_are_no_timings_at_all(self):
        self.assertEqual(self.choose('', '', by_ear=(4146, 4955))[2], 'audio')

    def test_every_reason_is_reported_when_all_fail(self):
        with self.assertRaises(ValueError) as caught:
            self.choose(BAD_TIMINGS, '', by_ear=ValueError('not heard'))
        for part in ('YouTube description', 'timings.txt', '0.3 minutes', 'not heard'):
            self.assertIn(part, str(caught.exception))


class ParseTimesTests(unittest.TestCase):
    def test_hours_and_fences(self):
        reply = '```json\n{"start": "1:09:06", "end": "1:22:35"}\n```'
        self.assertEqual(parse_times(reply, 'start', 'end'), [4146, 4955])

    def test_null_missing_and_garbage_are_errors(self):
        for reply in ('{"time": null}', '{}', 'no idea', '[]'):
            with self.assertRaises(ValueError):
                parse_times(reply, 'time')


class StretchTests(unittest.TestCase):
    def test_keeps_only_sermon_and_clamps_to_the_piece(self):
        reply = ('{"stretches": [{"start": "00:00", "end": "03:00", "kind": "reading"},'
                 '{"start": "03:10", "end": "10:30", "kind": "sermon"}]}')
        self.assertEqual(parse_sermon_stretches(reply, 600), [(190, 600)])

    def test_garbage_is_an_error(self):
        for reply in ('no idea', '{}', '{"stretches": [{"kind": "sermon"}]}'):
            with self.assertRaises(ValueError):
                parse_sermon_stretches(reply, 600)

    def test_joins_across_pieces_and_ignores_a_stray_stretch(self):
        self.assertEqual(longest_sermon([(100, 160), (4146, 4200), (4200, 4790), (4830, 4842)]),
                         (4146, 4842))

    def test_a_long_gap_is_not_joined(self):
        self.assertEqual(longest_sermon([(0, 300), (500, 1300)]), (500, 1300))

    def test_no_sermon_is_an_error(self):
        with self.assertRaises(ValueError):
            longest_sermon([])

    def test_pieces_are_offset_into_the_service(self):
        replies = {0: '{"stretches": []}',
                   600: '{"stretches": [{"start": "05:00", "end": "10:00", "kind": "sermon"}]}',
                   1200: '{"stretches": [{"start": "00:00", "end": "04:00", "kind": "sermon"}]}'}
        with mock.patch.object(sermon_audio, '_extract_mp3',
                               side_effect=lambda a, out, b, start, n: open(out, 'w').write(str(start))), \
                mock.patch.object(sermon_audio, '_inline_audio', side_effect=lambda p: int(open(p).read())), \
                mock.patch.object(sermon_audio, '_ask_gemini', side_effect=lambda q, piece, k: replies[piece]):
            self.assertEqual(sermon_audio.ask_gemini_for_sermon('audio', '', 1500.0, 'k'), (900, 1440))


class FindByEarTests(unittest.TestCase):
    def find(self, rough, replies, key='k'):
        """Run with Gemini's rough span and its replies for the two boundary clips."""
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': key}), \
                mock.patch.object(sermon_audio, 'probe_duration', return_value=7900.0), \
                mock.patch.object(sermon_audio, 'ask_gemini_for_sermon', return_value=rough), \
                mock.patch.object(sermon_audio, '_extract_mp3'), \
                mock.patch.object(sermon_audio, '_inline_audio', return_value={}), \
                mock.patch.object(sermon_audio, '_ask_gemini', side_effect=replies):
            return find_sermon_by_ear('audio', 'The Door of Joy')

    def test_boundaries_refine_the_rough_times(self):
        # Clips start 180s before each rough time: 3960 and 4790.
        start, end = self.find((4140, 4970), ['{"time": "03:06"}', '{"time": "02:45"}'])
        self.assertEqual(start, 3960 + 186 - 1)
        self.assertEqual(end, 4790 + 165 + sermon_audio.SPEECH_TAIL_PAD_SECONDS)

    def test_a_boundary_gemini_cannot_confirm_is_an_error(self):
        with self.assertRaises(ValueError):
            self.find((4140, 4970), ['{"time": null}'])

    def test_a_time_outside_the_clip_is_an_error(self):
        with self.assertRaises(ValueError):
            self.find((4140, 4970), ['{"time": "09:00"}'])

    def test_implausible_rough_times_are_an_error(self):
        with self.assertRaises(ValueError):
            self.find((4140, 4150), [])

    def test_network_failure_is_a_value_error(self):
        with self.assertRaises(ValueError):
            self.find((4140, 4970), [sermon_audio.requests.ConnectionError('down')])

    def test_no_key(self):
        with self.assertRaises(ValueError):
            self.find((4140, 4970), [], key='')


class CutSermonTests(unittest.TestCase):
    def cut(self, span):
        with mock.patch.object(sermon_audio, 'choose_sermon_span', return_value=span), \
                mock.patch.object(sermon_audio, 'trim_after_speech', side_effect=lambda a, s, e: e), \
                mock.patch.object(sermon_audio, 'trim_trailing_silence', side_effect=lambda a, s, e: e), \
                mock.patch.object(sermon_audio, 'render_sermon_video'):
            sermon_audio.cut_sermon('', 'audio', 'image', 'out')

    def test_a_cut_found_by_ear_asks_for_a_check(self):
        self.cut((4146, 4955, 'audio'))
        self.assertEqual(sermon_audio.RESULT['source'], 'audio')
        self.assertIn('PRIVATE', sermon_audio.NOTES[0])

    def test_a_cut_from_the_description_does_not(self):
        self.cut((4146, 4955, 'description'))
        self.assertEqual((sermon_audio.RESULT['source'], sermon_audio.NOTES), ('description', []))


if __name__ == '__main__':
    unittest.main()
