"""A Sunday whose OW has no sermon or reflection gets no sermon video (migrate_videos.has_no_sermon)."""
import datetime
import os
import tempfile
import unittest
from unittest import mock

import migrate_videos as mv

SUNDAY = datetime.date(2026, 12, 27)


class NoSermon(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.object(mv.service_keys, "SERVICES_DIR", tmp.name)
        patch.start()
        self.addCleanup(patch.stop)

    def service(self, key, title, minister):
        folder = mv.service_keys.titles_dir(key)
        os.makedirs(folder)
        mv.service_keys.write_state(key, {"key": key})
        for name, text in (("sermon-title.txt", title), ("sermon-minister.txt", minister)):
            if text is not None:
                with open(os.path.join(folder, name), "w") as f:
                    f.write(text)

    def test_blank_sermon(self):
        self.service("2026-12-27", "", "")
        self.assertTrue(mv.has_no_sermon(SUNDAY))

    def test_sermon_or_reflection(self):
        self.service("2026-12-27", "Sermon - Reflection", "Rev. Lehman")
        self.assertFalse(mv.has_no_sermon(SUNDAY))

    def test_ow_never_processed(self):
        self.assertFalse(mv.has_no_sermon(SUNDAY))

    def test_half_read_sermon_is_a_problem_not_a_skip(self):
        self.service("2026-12-27", "", "Rev. Lehman")
        self.assertFalse(mv.has_no_sermon(SUNDAY))

    def test_sermon_inside_another_item(self):
        self.service("2026-12-27", "", "")
        with open(os.path.join(mv.service_keys.service_dir("2026-12-27"), "sermon.json"), "w") as f:
            f.write('{"title": "Reflection", "minister": "Rev. Lehman", "starts_at": "Communion"}')
        self.assertFalse(mv.has_no_sermon(SUNDAY))
        self.assertEqual(mv.sermon_in_another_item(SUNDAY)["starts_at"], "Communion")

    def test_missing_files(self):
        self.service("2026-12-27", None, None)
        self.assertFalse(mv.has_no_sermon(SUNDAY))

    def test_one_of_two_services_has_a_sermon(self):
        self.service("2026-12-27_0900", "", "")
        self.service("2026-12-27_1100", "Sermon - Hope", "Rev. Fregin")
        self.assertFalse(mv.has_no_sermon(SUNDAY))

    def run_main(self, recording):
        with mock.patch.dict(os.environ, {"SERVICE_DATE": "12-27-2026"}), \
                mock.patch.object(mv, "RECORDING_UPLOADED", recording), \
                mock.patch.object(mv, "get_drive_service", return_value=object()), \
                mock.patch.object(mv, "get_or_create_folder", side_effect=AssertionError("went on")), \
                mock.patch.object(mv, "dispatch_event") as sent:
            mv.main()
        return sent

    def test_main_stops_quietly(self):
        self.service("2026-12-27", "", "")
        self.run_main(recording=False).assert_not_called()

    def test_main_answers_an_uploaded_recording(self):
        self.service("2026-12-27", "", "")
        self.run_main(recording=True).assert_called_once()


if __name__ == "__main__":
    unittest.main()
