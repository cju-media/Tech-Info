import unittest
from datetime import date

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


if __name__ == "__main__":
    unittest.main()
