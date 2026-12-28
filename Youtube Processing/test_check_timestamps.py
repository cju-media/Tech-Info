"""Tests for check_timestamps.py: python3 "Youtube Processing/test_check_timestamps.py" """
import datetime
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_timestamps as ct  # noqa: E402


def say(start, text, step=0.5):
    return [(start + i * step, word) for i, word in enumerate(text.split())]


# A service: two prelude pieces, a welcome, a hymn, a prayer, an anthem, a sermon, a postlude.
WORDS = (say(600, 'Good morning and welcome to church today') + say(640, 'please stand for our opening hymn')
         + [(700, '[music]')] + say(900, 'Let us pray together Holy One of hope')
         + say(960, 'Amen and amen') + say(1300, 'Thank you choir for that gift of music')
         + say(1500, 'so let us go on in hope') + say(2000, 'and so we live Amen') + say(2300, 'Thank you'))
QUIET = [(0, 4), (90, 120), (330, 350), (400, 403), (580, 600), (965, 980)]
TRUE = [(0, 'Announcements'), (120, 'Organ Prelude - One'), (350, 'Two - A Composer'), (600, 'Welcome - A Person'),
        (644, 'Hymn of Gathering'), (900, 'Prayers of Awareness - B'), (980, 'Anthem - Choir'),
        (1300, 'Sermon - Hope - C'), (2010, 'Postlude')]
ANSWERS = {2: (120, 'quiet', ''), 3: (350, 'quiet', ''), 4: (600, 'words', 'Good morning and welcome'),
           6: (900, 'words', 'Let us pray together'), 7: (980, 'quiet', ''),
           8: (1300, 'words', 'Thank you choir for')}


def fix(current, answers=ANSWERS):
    return ct.correct(current, answers, WORDS, QUIET)


def moved(**times):
    names = {'one': 1, 'two': 2, 'welcome': 3, 'hymn': 4, 'prayer': 5, 'anthem': 6, 'sermon': 7, 'postlude': 8}
    out = list(TRUE)
    for key, time in times.items():
        out[names[key]] = (time, out[names[key]][1])
    return out


class Lines(unittest.TestCase):
    TEXT = 'A title: 10:30 service\n\nJoin us!\n00:00 Announcements\n9:58 Prelude\n1:07:54 Sermon - X\n\nLinks'

    def test_reads_only_timestamp_lines(self):
        self.assertEqual(ct.chapters(self.TEXT), [(0, 'Announcements'), (598, 'Prelude'), (4074, 'Sermon - X')])

    def test_replaces_only_the_times_that_changed(self):
        new = ct.with_chapters(self.TEXT, [(0, 'Announcements'), (600, 'Prelude'), (4074, 'Sermon - X')])
        self.assertEqual(new, self.TEXT.replace('9:58', '10:00'))

    def test_refuses_a_different_number_of_lines(self):
        with self.assertRaises(ValueError):
            ct.with_chapters(self.TEXT, [(0, 'Announcements')])

    def test_stamp(self):
        self.assertEqual([ct.stamp(x) for x in (0, 65, 3600, 4074.9)], ['0:00', '1:05', '1:00:00', '1:07:54'])


class Evidence(unittest.TestCase):
    def test_quote_must_be_in_the_captions_at_that_time(self):
        self.assertEqual(ct.back_up((1298, 'words', 'Thank you, choir, for'), WORDS, QUIET), 1300)
        self.assertIsNone(ct.back_up((1200, 'words', 'Thank you choir for'), WORDS, QUIET))
        self.assertIsNone(ct.back_up((1300, 'words', 'Friends in Christ today'), WORDS, QUIET))

    def test_one_word_is_not_enough(self):
        self.assertIsNone(ct.back_up((1300, 'words', 'Thank'), WORDS, QUIET))

    def test_quiet_must_end_there(self):
        self.assertEqual(ct.back_up((352, 'quiet', ''), WORDS, QUIET), 350)
        self.assertIsNone(ct.back_up((380, 'quiet', ''), WORDS, QUIET))

    def test_quiet_gaps(self):
        levels = [-20] * 40 + [-60] * 10 + [-20] * 40 + [-60] * 2 + [-20] * 8
        self.assertEqual(ct.quiet_gaps(levels), [(20.0, 25.0)])
        self.assertEqual(ct.quiet_gaps([]), [])

    def test_unusable_reply(self):
        with self.assertRaises(ValueError):
            ct.parse_answers('I cannot help')
        self.assertEqual(ct.parse_answers('```json\n{"items": [{"n": 1, "start": "1:00", "basis": "none"}]}\n```'), {})


class Correcting(unittest.TestCase):
    def test_right_times_stay(self):
        self.assertEqual(fix(TRUE), (TRUE, [], []))

    def test_a_late_sermon_is_moved(self):
        new, changed, unsure = fix(moved(sermon=1360))
        self.assertEqual((new, unsure), (TRUE, []))
        self.assertEqual(changed, [(1360, 1300, 'Sermon - Hope - C')])

    def test_a_few_seconds_are_left(self):
        self.assertEqual(fix(moved(sermon=1304))[1], [])

    def test_music_is_not_moved_on_the_answer_alone(self):
        """A soft start or a pause inside a piece looks like its beginning."""
        answers = {**ANSWERS, 3: (403, 'quiet', '')}
        self.assertEqual(fix(TRUE, answers)[1], [])
        self.assertEqual(fix(moved(two=370), answers)[1], [])

    def test_shifted_presses_are_all_fixed(self):
        """Advent 1 2026: two presses at once, then everything minutes early."""
        new, changed, unsure = fix(moved(one=120, two=121, welcome=350, hymn=400, prayer=600, anthem=650, sermon=905))
        self.assertEqual([n for _, n in new], [n for _, n in TRUE])
        self.assertTrue(all(abs(a - b) <= 4 for (a, _), (b, _) in zip(new, TRUE)), new)
        self.assertEqual(unsure, [])

    def test_closing_items_after_a_wrong_one(self):
        """The hymn was pressed during the sermon, the postlude soon after it began."""
        current = TRUE[:8] + [(1320, 'Closing Hymn'), (1510, 'Postlude'), (1700, 'Postroll Chat')]
        answers = {**ANSWERS, 11: (2300, 'words', 'Thank you')}
        new, _, unsure = fix(moved(sermon=1250)[:8] + current[8:], answers)
        self.assertEqual(dict((n, t) for t, n in new)['Sermon - Hope - C'], 1300)
        self.assertEqual(unsure, [])

    def test_trusted_item_keeps_its_time(self):
        # A reflection opens Communion: the liturgy the program prints comes minutes later.
        current = [(t, n.replace('Sermon - Hope', 'Communion')) for t, n in moved(sermon=1200)]
        self.assertTrue(ct.correct(current, ANSWERS, WORDS, QUIET)[1])
        new, changed, unsure = ct.correct(current, ANSWERS, WORDS, QUIET, 'Communion')
        self.assertEqual((new, changed, unsure), (current, [], []))

    def test_unplaceable_sermon_is_reported(self):
        _, changed, unsure = fix(TRUE, {n: a for n, a in ANSWERS.items() if n != 8})
        self.assertEqual((changed, unsure), ([], [(1300, 'Sermon - Hope - C')]))

    def test_items_in_another_order_than_planned(self):
        swapped = TRUE[:5] + [TRUE[7], TRUE[5], TRUE[6], TRUE[8]]
        answers = {**ANSWERS, 6: ANSWERS[8], 7: ANSWERS[6], 8: ANSWERS[7]}
        new, changed, _ = ct.correct(swapped, answers, WORDS, QUIET)
        self.assertEqual((new, changed), (TRUE, []))


class Problems(unittest.TestCase):
    def test_collision(self):
        new = moved(anthem=1295)
        self.assertIn('same time', ct.problem_with(TRUE, new, [(980, 1295, 'Anthem - Choir')], []))

    def test_too_many_unknown(self):
        self.assertIn('too many', ct.problem_with(TRUE, TRUE, [], TRUE[:5]))

    def test_nothing_is_published_with_a_problem(self):
        text = '\n'.join(f'{ct.stamp(t)} {n}' for t, n in TRUE)
        reply = json.dumps({'items': []})
        new, _, _, problem = ct.check(text, WORDS, QUIET, '', ask=lambda prompt: reply)
        self.assertEqual(new, text)
        self.assertTrue(problem)


class Running(unittest.TestCase):
    NOW = datetime.datetime(2027, 1, 3, 23, 0, tzinfo=datetime.timezone.utc)

    def setUp(self):
        import dateutil.parser  # noqa: F401
        self.updater = types.SimpleNamespace(
            dateutil=sys.modules['dateutil'], content_hash=lambda text: 'hash',
            stream_service=lambda s: (s['key'], datetime.date.fromisoformat(s['key'][:10]), '10:30', None))

    def due(self, state=None, **stream):
        stream = dict({'id': 'v', 'title': 't', 'key': '2027-01-03', 'actualEndTime': '2027-01-03T20:12:00Z'}, **stream)
        with mock.patch.object(ct.service_keys, 'stream_belongs', return_value=True):
            return len(ct.due([stream], state or {}, self.NOW, self.updater))

    def test_due(self):
        self.assertEqual(self.due(), 1)
        self.assertEqual(self.due(actualEndTime=None), 0)
        self.assertEqual(self.due(state={'v': {}}), 0)
        self.assertEqual(self.due(actualEndTime='2026-12-20T20:12:00Z', key='2026-12-20'), 0)
        self.assertEqual(self.due(actualEndTime='2026-12-28T20:12:00Z', key='2026-12-28'), 0)

    def run_check(self, description, live=None, overdue=False, words=WORDS, dry_run=False):
        """(entry, published descriptions, texts) of one check."""
        answers = json.dumps({'items': [dict(n=n, start=ct.stamp(t), basis=b, quote=q)
                                        for n, (t, b, q) in ANSWERS.items()]})
        texts, sent = [], []
        videos = iter([{'title': 't', 'description': description}, {'title': 't', 'description': live or description}])
        with mock.patch.multiple(
                ct, fetch_video=lambda *a: next(videos), fetch_captions=lambda *a: words, fetch_levels=lambda *a: [],
                quiet_gaps=lambda levels: QUIET, fetch_program=lambda key: '', save_timings=mock.DEFAULT,
                check=lambda d, w, q, p, real=ct.check, **kw: real(d, w, q, p, ask=lambda prompt: answers, **kw),
                publish=lambda y, v, s, d: sent.append(d), text_problem=lambda m: texts.append(m)), \
                mock.patch.object(ct.service_keys, 'description_for', return_value='x'):
            return ct.check_video(None, 'v', '2027-01-03', overdue, dry_run, self.updater), sent, texts

    def text(self, chapters):
        return 'Welcome!\n\n' + '\n'.join(f'{ct.stamp(t)} {n}' for t, n in chapters)

    def test_corrects_once(self):
        entry, sent, texts = self.run_check(self.text(moved(sermon=1360)))
        self.assertEqual((entry['result'], sent, texts), ('corrected', [self.text(TRUE)], []))

    def test_fine_changes_nothing(self):
        entry, sent, _ = self.run_check(self.text(TRUE))
        self.assertEqual((entry['result'], sent), ('fine', []))

    def test_dry_run_changes_nothing(self):
        self.assertEqual(self.run_check(self.text(moved(sermon=1360)), dry_run=True)[:2], (None, []))

    def test_edit_during_the_check_wins(self):
        entry, sent, _ = self.run_check(self.text(moved(sermon=1360)), live='edited by hand')
        self.assertEqual((entry, sent), (None, []))

    def test_waits_for_captions_then_texts(self):
        self.assertEqual(self.run_check(self.text(TRUE), words=None), (None, [], []))
        entry, _, texts = self.run_check(self.text(TRUE), words=None, overdue=True)
        self.assertEqual((entry['result'], len(texts)), ('no captions', 1))

    def test_saved_copies(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(ct.service_keys, 'SERVICES_DIR', folder), \
                mock.patch.object(ct, 'ARCHIVES', os.path.join(folder, 'none')):
            os.mkdir(os.path.join(folder, 'k'))
            path = os.path.join(folder, 'k', 'timings.txt')
            open(path, 'w').close()
            self.assertTrue(ct.save_timings('k', TRUE[:2]))
            with open(path) as f:
                self.assertEqual(f.read(), '00:00 Announcements\n2:00 Organ Prelude - One\n')


if __name__ == '__main__':
    unittest.main()
