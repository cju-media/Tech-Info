"""Unit tests for the LAV list in update_worship_scripts: names are normalized, and
scripts are read again when the speaker rules change.

Run from this directory:  python -m unittest test_speaker_names -v
"""

import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))

for name in ("googleapiclient", "googleapiclient.discovery", "google", "google.oauth2",
             "google.oauth2.service_account", "pypdf", "google.genai", "google.genai.types"):
    sys.modules.setdefault(name, types.ModuleType(name))
sys.modules["googleapiclient.discovery"].build = None
sys.modules["google.oauth2"].service_account = sys.modules["google.oauth2.service_account"]
sys.modules["google"].genai = sys.modules["google.genai"]
sys.modules["google.genai"].types = sys.modules["google.genai.types"]

sys.path.insert(0, HERE)
import update_worship_scripts as uws  # noqa: E402

HEAD = "<strong>Speakers - 5 Lavs total</strong>"


class NormalizeSpeakerInfo(unittest.TestCase):
    def test_made_up_surnames_are_replaced(self):
        # What Gemini wrote for 11/29/2026.
        got = uws.normalize_speaker_info(
            HEAD + "\nLAV1: Rev. Laura Vance Fry\nLAV2: Rev. Michael Livingston\n"
            "LAV3: Sarah Fuhrmeister\nLAV4: Claire Kelly\nLAV5: Emily Kang")
        self.assertEqual(got,
            HEAD + "\nLAV1: Rev. Laura Vail Fregin\nLAV2: Rev. Michael Lehman\n"
            "LAV3: Sarah Fuhrmeister\nLAV4: Claire Kelly\nLAV5: Emily Kang")

    def test_first_names_alone_are_completed(self):
        got = uws.normalize_speaker_info("LAV1: Laura\nLAV2: Michael\nLAV3: Shalonda Martin")
        self.assertEqual(got, "LAV1: Rev. Laura Vail Fregin\nLAV2: Rev. Michael Lehman\nLAV3: Shalonda Martin")

    def test_surname_matches_on_any_lav(self):
        got = uws.normalize_speaker_info("LAV2: Rev. Lehman\nLAV3: Pastor Fregin")
        self.assertEqual(got, "LAV2: Rev. Michael Lehman\nLAV3: Rev. Laura Vail Fregin")

    def test_guest_with_same_first_name_keeps_their_name(self):
        line = "LAV3: Michael Smith\nLAV4: Laura Jones"
        self.assertEqual(uws.normalize_speaker_info(line), line)

    def test_staff_short_names_are_spelled_out(self):
        got = uws.normalize_speaker_info("LAV3: Claire\nLAV4: CK\nLAV5: Claire Smith\nLAV6: Emma Hawkes")
        self.assertEqual(got, "LAV3: Claire Kelly\nLAV4: Claire Kelly\nLAV5: Claire Smith\nLAV6: Emma Hawkes")

    def test_correct_names_and_empty_are_unchanged(self):
        line = HEAD + "\nLAV2: Rev. Michael Lehman\nLAV3: Brandon Harris"
        self.assertEqual(uws.normalize_speaker_info(line), line)
        self.assertIsNone(uws.normalize_speaker_info(None))
        self.assertEqual(uws.normalize_speaker_info(""), "")


class LavTotal(unittest.TestCase):
    def test_only_lav_lines_are_counted(self):
        body = "\nLAV1: Rev. Laura Vail Fregin\nLAV2: Rev. Michael Lehman\nLectern: Doug Hart, Cynthia Siadat"
        self.assertEqual(uws.fix_lav_total(HEAD + body),
                         "<strong>Speakers - 2 Lavs total</strong>" + body)

    def test_text_without_heading_is_unchanged(self):
        self.assertEqual(uws.fix_lav_total("LAV1: A"), "LAV1: A")
        self.assertEqual(uws.fix_lav_total(""), "")


DAY = (datetime.now() + timedelta(days=4)).strftime("%Y-%m-%d")
OLD = "LAV1: Rev. Laura Vail Fregin\nLAV3: Rev. Jerod Yates"
NEW = OLD + "\nLAV4: Claire Kelly\nLAV5: Emma Hawkes"


class SpeakerRulesVersion(unittest.TestCase):
    """main() against a fake Drive holding one script, unchanged since it was last read."""

    def run_main(self, gemini, **entry):
        service = mock.MagicMock()
        service.files().list().execute.side_effect = [
            {"files": [{"id": "f", "name": "Series", "mimeType": "application/vnd.google-apps.folder"}]},
            {"files": [{"id": "d", "name": DAY, "modifiedTime": "T1",
                        "mimeType": "application/vnd.google-apps.document"}]},
        ]
        service.files().export_media().execute.return_value = b"pdf"
        today = datetime.now()
        here = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                with open("worship_scripts.json", "w") as f:
                    json.dump({DAY: {"modifiedTime": "T1", "isCommunion": True, "speakerInfo": OLD, **entry}}, f)
                with mock.patch.object(uws, "get_drive_service", return_value=service), \
                     mock.patch.object(uws, "parse_date_range", return_value=(today, today + timedelta(days=9))), \
                     mock.patch.object(uws, "extract_pdf_info", return_value=gemini) as extract, \
                     mock.patch.dict(os.environ, {"GDRIVE_API_KEY": "test"}), \
                     mock.patch.object(uws.time, "sleep"), \
                     mock.patch("builtins.print"):
                    uws.main()
                with open("worship_scripts.json") as f:
                    return json.load(f)[DAY], extract.call_count
            finally:
                os.chdir(here)

    def test_read_again_under_new_rules(self):
        got, calls = self.run_main((True, None, NEW))
        self.assertEqual((got["speakerInfo"], calls), (NEW, 1))
        self.assertEqual(got["speakerRulesVersion"], uws.SPEAKER_RULES_VERSION)

    def test_not_read_again_once_current(self):
        got, calls = self.run_main((True, None, NEW), speakerRulesVersion=uws.SPEAKER_RULES_VERSION)
        self.assertEqual((got["speakerInfo"], calls), (OLD, 0))

    def test_hand_edited_list_is_left_alone(self):
        got, calls = self.run_main((True, None, NEW), manualOverride=True)
        self.assertEqual((got["speakerInfo"], calls), (OLD, 0))

    def test_gemini_outage_keeps_old_list_and_retries(self):
        got, _ = self.run_main((False, None, None))
        self.assertEqual((got["speakerInfo"], got["isCommunion"]), (OLD, True))
        self.assertNotIn("speakerRulesVersion", got)


if __name__ == "__main__":
    unittest.main()
