import subprocess
import tempfile
import shutil
import unittest

from lower_third_times import extract, pieces_of, place, plain, score

PIECES = [{"k": "prelude", "t": "Amen", "c": ["Giovanni Battista Pergolesi"], "s": 300},
          {"k": "hymn", "t": "Come, See the Fullness", "tune": "BUNESSAN", "s": 2400},
          {"k": "sermon", "t": "The Door of Love", "c": ["Rev. A"], "s": 4000},
          {"k": "postlude", "t": "Toccata in C Major - Reprise", "c": ["Johann Sebastian Bach"], "s": 7000}]


def showing(start, text, length=10):
    return [(t, plain(text)) for t in range(start, start + length, 2)]


class LowerThirdTest(unittest.TestCase):
    def test_places_each_title_where_it_first_shows(self):
        frames = sorted(showing(420, "Amen GIOVANNI BATTISTA PERGOLESI") + showing(2510, "Come, See the FuIlness") +
                        showing(4100, "The Door of Love Rev. A") + showing(7100, "Toccata in C Major J.S. BACH"))
        self.assertEqual(place(PIECES, frames), {0: 420, 1: 2510, 2: 4100, 3: 7100})

    def test_ignores_flukes_and_titles_out_of_order(self):
        frames = sorted(showing(500, "let us say amen together") + showing(2510, "Come See the Fullness") +
                        [(4100, plain("The Door of Love"))] +        # a single frame
                        showing(6000, "Come See the Fullness") +      # an hour from its estimate
                        showing(2000, "The Door of Love"))            # announced early
        self.assertEqual(place(PIECES, frames), {1: 2510})

    def test_finds_the_reading_by_its_book_and_reader(self):
        reading = {"t": "Luke 9:51-56", "b": "Luke", "who": "Lauren Seely", "s": 2900, "a": 1}
        pieces = pieces_of({"m": [PIECES[1], PIECES[3]], "r": [reading]})
        self.assertEqual([p["k"] for p in pieces], ["hymn", "reading", "postlude"])
        frames = sorted(showing(2700, "Lauren Seely The Lords Prayer") + showing(3010, "Lauren Seely Gospel of Luke"))
        self.assertEqual(place(pieces, frames), {1: 3010})

    def test_short_titles_need_their_composer(self):
        self.assertEqual(score(PIECES[0], "amen"), 0)
        self.assertEqual(score(PIECES[0], "amen pergolesi"), 1)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_frames_keep_the_streams_clock(self):
        with tempfile.TemporaryDirectory() as folder:
            video = f"{folder}/v.mp4"
            # Black for 20 seconds, then white.
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=320x180:r=30:d=20",
                            "-f", "lavfi", "-i", "color=white:s=320x180:r=30:d=20", "-filter_complex", "concat=n=2", video], check=True)
            frames = extract(video, folder)
            size = lambda p: subprocess.run(["ffmpeg", "-loglevel", "error", "-i", p, "-vf", "scale=1:1,format=gray", "-f", "rawvideo", "-"],
                                            capture_output=True).stdout[0]
            first = next(sec for sec, path in frames if size(path) > 128)
            self.assertLessEqual(abs(first - 20), 2)


if __name__ == "__main__":
    unittest.main()
