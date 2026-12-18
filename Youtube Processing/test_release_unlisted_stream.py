import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import release_unlisted_stream as rel  # noqa: E402

TZ = rel.TZ


class Call:
    def __init__(self, result): self.result = result
    def execute(self): return self.result


class FakeYouTube:
    """Privacy and playlist membership per video; privacy / in_playlist are every video's start."""
    def __init__(self, broadcasts, privacy="unlisted", in_playlist=False):
        self.broadcasts = broadcasts
        self.privacy = {b["id"]: privacy for b in broadcasts}
        self.playlist = {b["id"] for b in broadcasts} if in_playlist else set()
        self.updates, self.inserts = [], []

    def liveBroadcasts(self):
        fake = self
        class B:
            def list(self, broadcastStatus, **kw):
                return Call({"items": [b for b in fake.broadcasts if b["_status"] == broadcastStatus]})
        return B()

    def videos(self):
        fake = self
        class V:
            def list(self, id, **kw):
                return Call({"items": [{"status": {"privacyStatus": fake.privacy[id], "embeddable": True,
                                                   "selfDeclaredMadeForKids": False}}]})
            def update(self, part, body):
                fake.updates.append(body); fake.privacy[body["id"]] = body["status"]["privacyStatus"]; return Call({})
        return V()

    def playlistItems(self):
        fake = self
        class P:
            def list(self, videoId, **kw): return Call({"items": [{"id": "x"}] if videoId in fake.playlist else []})
            def insert(self, part, body):
                fake.inserts.append(body); fake.playlist.add(body["snippet"]["resourceId"]["videoId"]); return Call({})
        return P()


def broadcast(vid, title, start_utc, status="upcoming"):
    return {"id": vid, "_status": status, "snippet": {"title": title, "scheduledStartTime": start_utc}}


ENV = {"RELEASE_TITLE": "Candlelight Christmas Eve", "RELEASE_START": "2026-12-24T20:00",
       "RELEASE_NOT_AFTER": "2026-12-31"}
SUNDAY = datetime.datetime(2026, 12, 20, 17, 0, tzinfo=TZ)


class Release(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ); os.environ.update(ENV)

    def tearDown(self):
        os.environ.clear(); os.environ.update(self._env)

    def test_makes_public_and_adds_to_playlist(self):
        yt = FakeYouTube([broadcast("a", "A Children\u2019s Christmas Eve", "2026-12-25T00:45:00Z"),
                          broadcast("b", "Candlelight Christmas Eve", "2026-12-25T04:00:00Z")])
        self.assertEqual(rel.main(SUNDAY, yt), 0)
        self.assertEqual(yt.updates[0]["id"], "b")
        self.assertEqual(yt.updates[0]["status"], {"privacyStatus": "public", "embeddable": True,
                                                   "selfDeclaredMadeForKids": False})
        self.assertEqual(yt.inserts[0]["snippet"]["resourceId"]["videoId"], "b")

    def test_second_run_changes_nothing(self):
        yt = FakeYouTube([broadcast("b", "Candlelight Christmas Eve", "2026-12-25T04:00:00Z")],
                         privacy="public", in_playlist=True)
        self.assertEqual(rel.main(SUNDAY, yt), 0)
        self.assertEqual((yt.updates, yt.inserts), ([], []))

    def test_start_moved_by_hand_is_still_found(self):
        yt = FakeYouTube([broadcast("b", "Candlelight Christmas Eve", "2026-12-25T03:30:00Z")])   # 7:30pm
        self.assertEqual(rel.main(SUNDAY, yt), 0)
        self.assertEqual(yt.updates[0]["id"], "b")

    def test_several_streams(self):
        os.environ.pop("RELEASE_TITLE"); os.environ.pop("RELEASE_START")
        os.environ["RELEASE_STREAMS"] = ("Candlelight Christmas Eve @ 2026-12-24T20:00\n"
                                         "Christmas Eve Candlelight & Communion @ 2026-12-24T23:00\n")
        yt = FakeYouTube([broadcast("b", "Candlelight Christmas Eve", "2026-12-25T03:30:00Z"),
                          broadcast("f", "Christmas Eve Candlelight & Communion", "2026-12-25T07:00:00Z"),
                          broadcast("a", "A Children\u2019s Christmas Eve", "2026-12-25T00:45:00Z")])
        self.assertEqual(rel.main(SUNDAY, yt), 0)
        self.assertEqual([u["id"] for u in yt.updates], ["b", "f"])

    def test_one_missing_still_releases_the_other_and_fails(self):
        os.environ["RELEASE_STREAMS"] = ("Candlelight Christmas Eve @ 2026-12-24T20:00\n"
                                         "Christmas Eve Candlelight & Communion @ 2026-12-24T23:00")
        yt = FakeYouTube([broadcast("f", "Christmas Eve Candlelight & Communion", "2026-12-25T07:00:00Z")])
        self.assertEqual(rel.main(SUNDAY, yt), 1)
        self.assertEqual([u["id"] for u in yt.updates], ["f"])

    def test_wrong_time_or_title_is_not_touched(self):
        yt = FakeYouTube([broadcast("c", "Candlelight Christmas Eve", "2026-12-25T07:00:00Z"),
                          broadcast("d", "Christmas Eve", "2026-12-25T04:00:00Z")])
        self.assertEqual(rel.main(SUNDAY, yt), 1)
        self.assertEqual((yt.updates, yt.inserts), ([], []))

    def test_two_matches_refuse(self):
        yt = FakeYouTube([broadcast("b", "Candlelight Christmas Eve", "2026-12-25T04:00:00Z"),
                          broadcast("e", "Candlelight Christmas Eve", "2026-12-25T04:00:00Z")])
        with self.assertRaises(SystemExit):
            rel.main(SUNDAY, yt)
        self.assertEqual(yt.updates, [])

    def test_next_years_cron_does_nothing(self):
        yt = FakeYouTube([broadcast("b", "Candlelight Christmas Eve", "2026-12-25T04:00:00Z")])
        self.assertEqual(rel.main(datetime.datetime(2027, 12, 20, 17, 0, tzinfo=TZ), yt), 0)
        self.assertEqual((yt.updates, yt.inserts), ([], []))

    def test_cron_is_5pm_pacific_on_dec_20(self):
        fire = datetime.datetime(2026, 12, 21, 1, 0, tzinfo=datetime.timezone.utc).astimezone(TZ)
        self.assertEqual((fire.month, fire.day, fire.hour, fire.minute), (12, 20, 17, 0))


if __name__ == "__main__":
    unittest.main()
