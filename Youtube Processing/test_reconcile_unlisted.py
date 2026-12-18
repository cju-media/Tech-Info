"""reconcile_stream leaves a stream that isn't public out of the playlist.

  python3 "Youtube Processing/test_reconcile_unlisted.py"
"""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "Worship Scripts", "worship workflows"))
sys.argv = sys.argv[:1]
import create_youtube_stream as cys  # noqa: E402


class Call:
    def __init__(self, result): self.result = result
    def execute(self): return self.result


def youtube(privacy, readable=True):
    yt = mock.MagicMock()
    item = {"snippet": {"categoryId": "29", "title": "t"}, "status": {"privacyStatus": privacy}}
    yt.videos().list.return_value = Call({"items": [item] if readable else []})
    yt.playlistItems().insert.return_value = Call({})
    yt.playlistItems().insert.reset_mock()
    return yt


class Reconcile(unittest.TestCase):
    def test_public_stream_is_added_to_the_playlist(self):
        yt = youtube("public")
        self.assertEqual(cys.reconcile_stream(yt, "v", in_playlist=False), ["playlist"])
        yt.playlistItems().insert.assert_called_once()

    def test_unlisted_and_private_streams_are_not(self):
        for privacy in ("unlisted", "private"):
            yt = youtube(privacy)
            self.assertEqual(cys.reconcile_stream(yt, "v", in_playlist=False), [])
            yt.playlistItems().insert.assert_not_called()

    def test_unreadable_stream_is_not(self):
        yt = youtube("public", readable=False)
        cys.reconcile_stream(yt, "v", in_playlist=False)
        yt.playlistItems().insert.assert_not_called()


class IsPublic(unittest.TestCase):
    def test_only_a_readable_public_stream_is_public(self):
        self.assertTrue(cys.is_public(youtube("public"), "v"))
        self.assertFalse(cys.is_public(youtube("unlisted"), "v"))
        self.assertFalse(cys.is_public(youtube("public", readable=False), "v"))

    def test_unlisted_id_is_not_logged(self):
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        with redirect_stdout(out):
            cys.reconcile_stream(youtube("unlisted"), "SECRETID", in_playlist=False, name="the unlisted stream")
        self.assertNotIn("SECRETID", out.getvalue())


if __name__ == "__main__":
    unittest.main()
