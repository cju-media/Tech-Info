"""Tests: python3 Utilities/Alerts/test_alerts.py"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_gemini as cg  # noqa: E402
import check_stream_key as ck  # noqa: E402

CAP = '{"error": {"message": "Your project has exceeded its monthly spending cap."}}'
KEYS = {'a': ('Service Stream Key', 'aaaa-1111'), 'b': ('Christmas Eve 11pm', 'bbbb-2222')}


class Gemini(unittest.TestCase):
    def test_judge(self):
        self.assertEqual(cg.judge(200, '{}'), 'ok')
        self.assertEqual(cg.judge(429, CAP), 'capped')
        self.assertIsNone(cg.judge(429, 'Resource exhausted, try again in 20s'))
        self.assertIsNone(cg.judge(503, 'overloaded'))
        self.assertIsNone(cg.judge(0, 'timed out'))
        self.assertEqual(cg.judge(400, 'API key not valid'), 'refused')

    def run_all(self, replies, accepted=True):
        """The texts sent over several runs."""
        sent = []
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(cg, 'STATE_FILE', os.path.join(folder, 's.json')), \
                mock.patch.object(cg.tech_alert, 'send', side_effect=lambda m: sent.append(m) or accepted):
            for reply in replies:
                with mock.patch.object(cg, 'ask', return_value=reply):
                    try:
                        cg.main()
                    except SystemExit:
                        pass
        return sent

    def test_texts_each_change_once(self):
        sent = self.run_all([(200, ''), (429, CAP), (429, CAP), (503, ''), (429, CAP), (200, ''), (200, '')])
        self.assertEqual([m[0] for m in sent], ['⚠', '✅'])

    def test_a_text_that_failed_is_sent_again(self):
        self.assertEqual(len(self.run_all([(429, CAP), (429, CAP)], accepted=False)), 2)


class StreamKey(unittest.TestCase):
    def test_right_key(self):
        self.assertIsNone(ck.verdict('aaaa-1111', 'a', KEYS))

    def test_wrong_keys_are_named_never_shown(self):
        for key, words in (('bbbb-2222', 'Christmas Eve 11pm'), ('zzzz-9999', 'not on our'), ('', 'no key'),
                           (None, 'Could not read')):
            text = ck.verdict(key, 'a', KEYS)
            self.assertIn(words, text)
            self.assertIn('Service Stream Key', text)
            for secret in ('aaaa', '1111', 'bbbb', '2222', 'zzzz', '9999'):
                self.assertNotIn(secret, text)

    def test_reads_the_last_line(self):
        reply = mock.Mock(stdout='library noise\n\n' + json.dumps({'key': 'k'}) + '\n')
        with mock.patch.object(ck.subprocess, 'run', return_value=reply):
            self.assertEqual(ck.read_atem_key(), 'k')
        with mock.patch.object(ck.subprocess, 'run', return_value=mock.Mock(stdout='')):
            self.assertIsNone(ck.read_atem_key())


if __name__ == '__main__':
    unittest.main()
