import unittest

from backfill_service_details import HEADING, with_details

SERVICE = {"lvl": "none", "sermon": {"t": "Hope", "by": "Rev. A"}, "m": [
    {"k": "prelude", "t": "Priere <1>", "by": "Franck"}, {"k": "hymn", "t": "Come, See the Fullness", "tune": "BUNESSAN"},
    {"k": "anthem", "t": "Cantique de Jean Racine", "by": "Fauré"}, {"k": "offertory", "t": "Hope Lingers On", "by": "Ramsey"},
    {"k": "postlude", "t": "Toccata in d", "by": "Bach"}]}
OLD = "Program: https://x\n\n00:00 Announcements\n10:00 Sermon"


class DetailsTest(unittest.TestCase):
    def test_appends_and_keeps_what_was_there(self):
        new, status = with_details(OLD, SERVICE)
        self.assertEqual(status, "update")
        self.assertEqual(new, OLD + f"\n\n{HEADING}\nOrgan Prelude: Priere 1 - Franck\nHymn: Come, See the Fullness (BUNESSAN)\n"
                         "Anthem: Cantique de Jean Racine - Fauré\nSermon: Hope - Rev. A\nOffertory: Hope Lingers On - Ramsey\n"
                         "Postlude: Toccata in d - Bach")

    def test_running_again_changes_nothing_or_only_the_list(self):
        new, _ = with_details(OLD, SERVICE)
        self.assertEqual(with_details(new, SERVICE), (new, "already correct"))
        fixed, _ = with_details(new, {**SERVICE, "sermon": {"t": "Joy", "by": "Rev. A"}})
        self.assertEqual(fixed, new.replace("Sermon: Hope", "Sermon: Joy"))

    def test_leaves_detailed_streams_alone(self):
        self.assertEqual(with_details(OLD, {**SERVICE, "lvl": "full"})[0], OLD)
        said = OLD + "\n12:00 Come, See the Fullness\n13:00 Cantique de Jean Racine\n14:00 Hope Lingers On"
        self.assertEqual(with_details(said, SERVICE), (said, "already lists its music"))
        self.assertEqual(with_details(OLD, {**SERVICE, "m": SERVICE["m"][:2]})[0], OLD)


if __name__ == "__main__":
    unittest.main()
