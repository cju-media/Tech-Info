import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import order_worship_playlist as owp  # noqa: E402


class Call:
    def __init__(self, r): self.r = r
    def execute(self): return self.r


def video(vid, state, sched, actual=None):
    d = {"scheduledStartTime": sched}
    if actual:
        d["actualStartTime"] = actual
    return {"id": vid, "snippet": {"liveBroadcastContent": state}, "liveStreamingDetails": d}


class FakeYT:
    """A playlist (top first) and its videos; playlistItems.update moves an item up."""
    def __init__(self, order, videos):
        self.order, self.vids, self.updates = list(order), {v["id"]: v for v in videos}, []

    def playlistItems(self):
        fake = self
        class P:
            def list(self, **kw):
                return Call({"items": [{"id": "pi-" + v, "contentDetails": {"videoId": v},
                                        "snippet": {"position": i, "title": "T " + v,
                                                    "resourceId": {"kind": "youtube#video", "videoId": v}}}
                                       for i, v in enumerate(fake.order)]})
            def update(self, part, body):
                v = body["snippet"]["resourceId"]["videoId"]
                fake.updates.append((v, body["snippet"]["position"]))
                fake.order.remove(v); fake.order.insert(body["snippet"]["position"], v)
                return Call({})
        return P()

    def videos(self):
        fake = self
        class V:
            def list(self, id, **kw):
                return Call({"items": [fake.vids[i] for i in id.split(",") if i in fake.vids]})
        return V()


XMAS_EVE = [video("n27", "upcoming", "2026-12-27T18:30:00Z"),
            video("e11", "upcoming", "2026-12-25T06:30:00Z"),
            video("e8", "upcoming", "2026-12-25T03:30:00Z"),
            video("a4", "none", "2026-12-20T18:30:00Z", "2026-12-20T18:25:00Z")]
NOW = datetime.datetime(2026, 12, 24, 19, 0, tzinfo=owp.TZ)


class Order(unittest.TestCase):
    def setUp(self):
        os.environ["ORDER_NOT_AFTER"] = "2026-12-31"

    def test_soonest_upcoming_goes_on_top(self):
        yt = FakeYT(["n27", "e11", "e8", "a4"], XMAS_EVE)
        owp.main(NOW, yt)
        self.assertEqual(yt.order[0], "e8")

    def test_live_beats_upcoming(self):
        vids = [video("e11", "upcoming", "2026-12-25T06:30:00Z"),
                video("e8", "live", "2026-12-25T03:30:00Z", "2026-12-25T03:29:00Z")]
        yt = FakeYT(["e11", "e8"], vids)
        owp.main(NOW, yt)
        self.assertEqual(yt.order[0], "e8")

    def test_after_the_8pm_the_11pm_goes_on_top(self):
        vids = [video("e8", "none", "2026-12-25T03:30:00Z", "2026-12-25T03:29:00Z"),
                video("n27", "upcoming", "2026-12-27T18:30:00Z"),
                video("e11", "upcoming", "2026-12-25T06:30:00Z")]
        yt = FakeYT(["e8", "n27", "e11"], vids)
        owp.main(NOW, yt)
        self.assertEqual(yt.order[0], "e11")

    def test_already_on_top_changes_nothing(self):
        yt = FakeYT(["e8", "e11", "n27"], XMAS_EVE)
        owp.main(NOW, yt)
        self.assertEqual(yt.updates, [])

    def test_nothing_live_or_upcoming_changes_nothing(self):
        yt = FakeYT(["a4"], [XMAS_EVE[3]])
        owp.main(NOW, yt)
        self.assertEqual(yt.updates, [])

    def test_next_year_does_nothing(self):
        yt = FakeYT(["n27", "e11", "e8"], XMAS_EVE)
        owp.main(datetime.datetime(2027, 12, 24, 19, 0, tzinfo=owp.TZ), yt)
        self.assertEqual(yt.updates, [])


if __name__ == "__main__":
    unittest.main()
