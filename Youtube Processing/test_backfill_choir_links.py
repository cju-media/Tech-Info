import unittest
from datetime import date
from unittest import mock

import backfill_choir_links as b

SERVICES = {date(2026, 8, 30): 1, date(2026, 10, 11): 1, date(2026, 11, 1): 1, date(2026, 12, 6): 1}
TEXTS = {
    date(2026, 8, 30): b.norm("Anthem Precious Lord Thomas Dorsey"),
    date(2026, 10, 11): b.norm("Introit Iona Alleluia"),
    date(2026, 11, 1): b.norm("Precious Lord"),
    date(2026, 12, 6): b.norm("O Nata Lux, Morten Lauridsen. True Colors shining"),
}


def find(title, desc="", published=date(2026, 12, 7), override=None):
    return b.find_service_date(title, desc, published, SERVICES, TEXTS, override)


class FindServiceDate(unittest.TestCase):
    def test_written_date_wins(self):
        self.assertEqual(find("Iona Hallelujah", "Laude\nOctober 11, 2026")[0], date(2026, 10, 11))

    def test_written_date_without_stream_is_not_guessed(self):
        d, _, candidates = find("O Nata Lux", "December 5, 2026")
        self.assertIsNone(d)
        self.assertEqual(candidates, [date(2026, 12, 5)])

    def test_future_date_is_ignored(self):
        self.assertEqual(find("Trailer (2/8/27)"), (None, "no match", []))

    def test_single_title_match(self):
        self.assertEqual(find("O Nata Lux by Morten Lauridsen")[0], date(2026, 12, 6))

    def test_several_matches_need_review(self):
        d, _, candidates = find("Precious Lord, Thomas Dorsey, arr: Arnold Sevier")
        self.assertIsNone(d)
        self.assertEqual(len(candidates), 2)

    def test_old_single_match_needs_review(self):
        d, _, candidates = find("Precious Lord", published=date(2026, 10, 15))
        self.assertIsNone(d)
        self.assertEqual(candidates, [date(2026, 8, 30)])

    def test_whole_words_only(self):
        self.assertEqual(find("Nata Lu")[2], [])

    def test_override(self):
        self.assertEqual(find("Precious Lord", override="2026-11-01")[0], date(2026, 11, 1))


class Links(unittest.TestCase):
    def test_appends_and_keeps_text(self):
        new = b.add_links("Poem:\nline", "abc", "https://www.fccla.org/ows/12-6-26")
        self.assertTrue(new.startswith("Poem:\nline\n\nWatch the full service: https://www.youtube.com/watch?v=abc\n"))
        self.assertIsNone(b.add_links(new, "abc", "x"))

    def test_program_url(self):
        index = {"12-24-26-8pm": {}, "12-6-26": {}}
        stream = lambda desc: {"snippet": {"description": desc}}
        line = "Download this service's program: https://www.fccla.org/ows/"
        self.assertEqual(b.program_url(stream(line + "12-24-26-8pm"), date(2026, 12, 24), index),
                         "https://www.fccla.org/ows/12-24-26-8pm")
        self.assertEqual(b.program_url(stream(line + "12-24-26-8pm"), date(2026, 12, 6), index),
                         "https://www.fccla.org/ows/12-6-26")
        self.assertIsNone(b.program_url(stream(""), date(2024, 1, 7), index))

    def test_premiere_is_not_a_service(self):
        video = lambda length, live=True: {"contentDetails": {"duration": length},
                                           **({"liveStreamingDetails": {"actualStartTime": "x"}} if live else {})}
        self.assertFalse(b.is_service_stream(video("PT4M9S")))
        self.assertTrue(b.is_service_stream(video("PT1H52M3S")))
        self.assertTrue(b.is_service_stream(video("PT2H")))
        self.assertFalse(b.is_service_stream(video("PT1H52M3S", live=False)))

    def test_sermons_are_not_music(self):
        self.assertTrue(b.NOT_MUSIC.search("The Door of Joy - Rev. Lehman || FCCLA Sermon"))
        self.assertFalse(b.NOT_MUSIC.search("Riu Riu Chiu"))


    def test_promos_are_held_back(self):
        self.assertTrue(b.PROMO.search("Join us for Holy Week at The Cathedral"))
        self.assertTrue(b.PROMO.search("The choir will sing this Sunday, November 2nd"))
        self.assertFalse(b.PROMO.search("Performed by Laude\nDirected by Dr. Ianthe Marini\nOctober 11, 2026"))


def row(vid, title, key=None, status="already linked"):
    desc = b.add_links("Laude", "abc", f"https://www.fccla.org/ows/{key}") if key else "Laude"
    r = {"id": vid, "title": title, "status": status, "original_description": desc}
    if status in ("would update", "UPDATED"):
        r.update(original_description="Laude", new_description=desc)
    return r


class SongList(unittest.TestCase):
    TEXTS = {"12-6-26": b.norm("O Nata Lux then Blow Ye the Trumpet")}

    def test_program_order_newest_service_first(self):
        songs = b.build_song_list([
            row("3", "Gather at the River", "10-18-26"),
            row("1", "Blow Ye the Trumpet, from John Brown", "12-6-26", "UPDATED"),
            row("2", "O  Nata Lux by Morten Lauridsen", "12-6-26"),
            row("4", "Unlinked", None, "no match"),
            row("5", "Undecided", None, "REVIEW"),
        ], self.TEXTS)
        self.assertEqual(list(songs), ["12-6-26", "10-18-26"])
        self.assertEqual([v["id"] for v in songs["12-6-26"]], ["2", "1"])
        self.assertEqual(songs["12-6-26"][0]["title"], "O Nata Lux by Morten Lauridsen")

    def test_refuses_bad_lists(self):
        old = {"12-6-26": [{"id": str(i), "title": "x"} for i in range(6)]}
        with self.assertRaises(RuntimeError):
            b.check_song_list(old, {})
        with self.assertRaises(RuntimeError):
            b.check_song_list(old, {"12-6-26": old["12-6-26"][:2]})
        self.assertEqual(b.check_song_list(old, {"12-6-26": old["12-6-26"][:5]}), (set(), {"5"}))


class SermonList(unittest.TestCase):
    INDEX = {"12-6-26": {}, "12-13-26": {}, "12-24-26-8pm": {}, "2-1-26": {}}
    STREAMS = {date(2026, 12, 6): [{"id": "stream_1206", "snippet": {"description": ""}}]}
    OW = "Download this service's program: https://www.fccla.org/ows/"
    STREAM = "Watch the Service: https://youtube.com/watch?v=stream_1206\n"

    def key(self, desc, override=None):
        video = {"id": "x", "snippet": {"title": "T || FCCLA Sermon", "description": desc}}
        return b.sermon_ow(video, self.STREAMS, self.INDEX, override)[0]

    def test_finds_the_ow(self):
        self.assertEqual(self.key(self.STREAM + self.OW + "12-6-26\n\nGive"), "12-6-26")
        self.assertEqual(self.key(self.OW + "12-24-26-8pm"), "12-24-26-8pm")
        self.assertEqual(self.key(self.STREAM + "Download this service's program: "
                                  "https://www.fccla.org/live"), "12-6-26")
        self.assertEqual(self.key("Preached February 1, 2026"), "2-1-26")
        self.assertEqual(self.key("", "2026-12-13"), "12-13-26")

    def test_does_not_guess(self):
        self.assertIsNone(self.key(""))
        self.assertIsNone(self.key(self.STREAM + self.OW + "12-13-26"))
        self.assertIsNone(self.key("2/1/26 and 12/6/26"))


class ServiceList(unittest.TestCase):
    def test_chapters(self):
        self.assertEqual(b.chapters("Hi 10:30am\n00:00 Announcements\n4:42 - Prelude\n1:10:56 Communion\n\nGive"),
                         [[0, "Announcements"], [282, "Prelude"], [4256, "Communion"]])
        self.assertEqual(b.chapters("10:30 service"), [])

    def test_stream_matched_by_time(self):
        index = {"12-24-25-5pm": {}, "12-24-25-8pm": {}}
        stream = {"snippet": {"description": ""},
                  "liveStreamingDetails": {"actualStartTime": "2025-12-25T03:50:00Z"}}
        self.assertEqual(b.stream_ow(stream, date(2025, 12, 24), index), "12-24-25-8pm")


class ListVideos(unittest.TestCase):
    def test_a_video_that_one_reading_skips_is_still_found(self):
        yt = mock.MagicMock()
        yt.videos().list.side_effect = lambda part, id: mock.Mock(execute=lambda: {"items": [
            {"id": v, "snippet": {"publishedAt": f"2026-01-0{v[-1]}T00:00:00Z"}} for v in id.split(",") if v != "gone5"]})
        with mock.patch.object(b, "playlist_video_ids", side_effect=[{"a1", "b2"}, {"b2", "c3"}, {"a1"}]):
            found = b.list_videos(yt, {"d4", "gone5"})
        self.assertEqual([v["id"] for v in found], ["d4", "c3", "b2", "a1"])


if __name__ == "__main__":
    unittest.main()
