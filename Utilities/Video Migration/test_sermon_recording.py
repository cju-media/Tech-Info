"""Tests for the uploaded-recording path: the dashboard's audio extraction, the
hand-off branch, and how migrate_videos.py uses the recording or asks for one.

Run from this directory:  python -m unittest test_sermon_recording -v

No network. The extraction tests need ffmpeg and node, and are skipped without them.
"""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import date
from unittest import mock

import migrate_videos
import receive_sermon_recording as receive
import sermon_audio
import sermon_recording as rec

STREAM = 'https://www.youtube.com/watch?v=pEK3CN94tH4'
HERE = os.path.dirname(os.path.abspath(__file__))
EXTRACTOR = os.path.join(HERE, os.pardir, 'uploads', 'extract-audio.js')


class MessageTests(unittest.TestCase):
    def test_text_asks_for_the_upload_and_links_both_pages(self):
        text = rec.upload_needed_message('12-20-2026', STREAM, 'it asked for a sign-in')
        self.assertTrue(text.startswith('You need to upload the 12-20-2026 stream'))
        self.assertIn('https://studio.youtube.com/video/pEK3CN94tH4/edit', text)
        self.assertIn('https://cju-media.github.io/Tech-Info/Utilities/uploads/?sermon=12-20-2026', text)

    def test_reasons_are_short(self):
        def failure(stderr):
            return subprocess.CalledProcessError(1, ['yt-dlp'], stderr=stderr)
        self.assertEqual(rec.short_reason(failure(
            "ERROR: [youtube] pEK3CN94tH4: Sign in to confirm you\u2019re not a bot. Use --cookies")),
            'it asked for a sign-in')
        self.assertEqual(rec.short_reason(failure(
            'WARNING: x\nERROR: unable to download video data: HTTP Error 403: Forbidden')),
            'unable to download video data: HTTP Error 403: Forbidden')
        self.assertLessEqual(len(rec.short_reason(RuntimeError('x' * 500))), 120)


class LengthTests(unittest.TestCase):
    def test_iso_durations(self):
        self.assertEqual(rec.parse_iso_duration('PT1H32M10S'), 5530)
        self.assertEqual(rec.parse_iso_duration('PT45M'), 2700)
        for unknown in ('P0D', '', None, 'nonsense'):
            self.assertIsNone(rec.parse_iso_duration(unknown))

    def test_whole_stream_passes_and_a_trimmed_one_does_not(self):
        self.assertIsNone(rec.length_problem(5531.2, 5530, '12-20-2026'))
        self.assertIsNone(rec.length_problem(5531.2, None, '12-20-2026'))
        problem = rec.length_problem(4262, 5530, '12-20-2026')
        self.assertIn('1:11:02', problem)
        self.assertIn('1:32:10', problem)
        self.assertIn('?sermon=12-20-2026', problem)


class ReceiveTests(unittest.TestCase):
    def branch(self, **changes):
        data = b'a' * 25 + b'b' * 7
        manifest = {'name': 'Service.m4a', 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                    'parts': 2, 'service_date': '12-20-2026', 'test_run': False, **changes}
        blobs = {'manifest.json': json.dumps(manifest).encode(), 'part-0001': data[:25], 'part-0002': data[25:]}
        gh = mock.Mock()
        gh.listing.return_value = [{'name': n, 'sha': n} for n in blobs]
        gh.blob.side_effect = blobs.__getitem__
        return gh, data

    def test_reassembles(self):
        gh, data = self.branch()
        manifest, received = receive.read_recording(gh, 'sermon-upload/1')
        self.assertEqual(received, data)
        self.assertEqual(manifest['service_date'], '12-20-2026')

    def test_damaged_or_misdated_uploads_are_refused(self):
        for bad in ({'sha256': '0' * 64}, {'parts': 3}, {'service_date': '2026-12-20'},
                    {'service_date': '12-20-2026\nx=1'}, {'service_date': '13-40-2026'}, {'service_date': None}):
            with self.subTest(bad), self.assertRaises(ValueError):
                receive.read_recording(self.branch(**bad)[0], 'sermon-upload/1')

    def run_main(self, gh, drive_error=None):
        with tempfile.TemporaryDirectory() as tmp:
            output = os.path.join(tmp, 'out')
            env = {'BRANCH': 'sermon-upload/1', 'GITHUB_TOKEN': 't', 'GITHUB_REPOSITORY': 'o/r', 'GITHUB_OUTPUT': output}
            with mock.patch.dict(os.environ, env), \
                    mock.patch.object(receive, 'GitHub', return_value=gh), \
                    mock.patch.object(migrate_videos, 'get_drive_service'), \
                    mock.patch.object(migrate_videos, 'get_or_create_folder', return_value='F'), \
                    mock.patch.object(rec, 'save_recording', side_effect=drive_error,
                                      return_value={'name': 'x'}):
                receive.main()
            with open(output) as f:
                return f.read()

    def test_outputs_and_branch_cleanup(self):
        gh, _ = self.branch(test_run=True)
        self.assertEqual(self.run_main(gh), 'service_date=12-20-2026\ntest_run=true\n')
        gh.delete_branch.assert_called_once_with('sermon-upload/1')

    def test_branch_is_kept_when_drive_fails(self):
        gh, _ = self.branch()
        with self.assertRaises(OSError):
            self.run_main(gh, OSError('drive down'))
        gh.delete_branch.assert_not_called()


class BuildTests(unittest.TestCase):
    """build_sermon_video with everything outside this machine replaced."""

    def build(self, recording=None, recorded=5530, download_error=None):
        with mock.patch.object(migrate_videos, 'find_timings_path', return_value=None), \
                mock.patch.object(migrate_videos, 'find_worship_stream_url', return_value=STREAM), \
                mock.patch.object(migrate_videos, 'fetch_stream_description', return_value=''), \
                mock.patch.object(migrate_videos, 'dispatch_event') as self.dispatch, \
                mock.patch.object(rec, 'find_recording', return_value=recording), \
                mock.patch.object(rec, 'download_recording', return_value='from-drive'), \
                mock.patch.object(rec, 'stream_length', return_value=5530), \
                mock.patch.object(sermon_audio, 'probe_duration', return_value=recorded), \
                mock.patch.object(sermon_audio, 'cut_sermon') as self.cut, \
                mock.patch.object(sermon_audio, 'download_stream_audio', return_value='from-youtube',
                                  side_effect=download_error) as self.download:
            return migrate_videos.build_sermon_video('drive', 'F', 'yt', date(2026, 12, 20), '12-20-2026')

    def test_recording_is_used_instead_of_youtube(self):
        self.assertTrue(self.build({'id': '1', 'name': 'Sermon Recording 12-20-2026.m4a'}))
        self.download.assert_not_called()
        self.assertEqual(self.cut.call_args.args[1], 'from-drive')

    def test_normal_week_still_downloads(self):
        self.assertTrue(self.build())
        self.assertEqual(self.cut.call_args.args[1], 'from-youtube')
        self.dispatch.assert_not_called()

    def test_refused_download_texts_for_the_upload(self):
        error = subprocess.CalledProcessError(1, ['yt-dlp'], stderr='ERROR: HTTP Error 403: Forbidden')
        self.assertIsNone(self.build(download_error=error))
        event, payload = self.dispatch.call_args.args
        self.assertEqual(event, 'video_migration_upload_skipped')
        self.assertIn('You need to upload the 12-20-2026 stream', payload['message'])
        self.assertNotIn('yt-dlp', payload['message'])

    def test_service_saved_from_studio_is_used(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(migrate_videos, 'SAVED_SERVICES_DIR', folder), \
                mock.patch.object(migrate_videos.subprocess, 'run') as ffmpeg:
            saved = os.path.join(folder, rec.video_id_of(STREAM) + '.mp4')
            open(saved, 'w').close()
            self.assertTrue(self.build())
            self.download.assert_not_called()
            self.assertIn(saved, ffmpeg.call_args.args[0])
            self.assertEqual(os.path.basename(self.cut.call_args.args[1]), 'service-audio.m4a')
            self.assertIsNone(self.build(recorded=1200))

    def test_trimmed_recording_is_not_cut(self):
        self.assertIsNone(self.build({'id': '1', 'name': 'Sermon Recording 12-20-2026.m4a'}, recorded=1200))
        self.cut.assert_not_called()
        self.assertIn('nothing was published', self.dispatch.call_args.args[1]['message'])


@unittest.skipUnless(all(map(shutil.which, ('ffmpeg', 'ffprobe', 'node'))), 'needs ffmpeg and node')
class ExtractionTests(unittest.TestCase):
    def run_extractor(self, source, target):
        script = ("const fs=require('fs');const {extractAudio}=require(process.argv[1]);"
                  "fs.openAsBlob(process.argv[2]).then(extractAudio)"
                  ".then(async b=>fs.writeFileSync(process.argv[3],Buffer.from(await b.arrayBuffer())))"
                  ".catch(e=>{console.error(e.message);process.exit(1)})")
        return subprocess.run(['node', '-e', script, EXTRACTOR, source, target], capture_output=True, text=True)

    def make(self, tmp, name, *options, audio=True):
        path = os.path.join(tmp, name)
        sound = ['-f', 'lavfi', '-i', 'anoisesrc=d=30:c=pink:r=44100'] if audio else []
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc=d=30:s=320x180:r=30',
                        *sound, '-c:v', 'libx264', '-preset', 'ultrafast', '-c:a', 'aac', *options, path], check=True)
        return path

    def decoded(self, path):
        return subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', path, '-map', '0:a', '-f', 'md5', '-'],
                              check=True, capture_output=True, text=True).stdout

    def test_audio_is_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, options in (('index-last.mp4', []), ('index-first.mp4', ['-movflags', '+faststart']),
                                  ('quicktime.mov', [])):
                with self.subTest(name):
                    source, target = self.make(tmp, name, *options), os.path.join(tmp, name + '.m4a')
                    result = self.run_extractor(source, target)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(self.decoded(target), self.decoded(source))
                    self.assertAlmostEqual(sermon_audio.probe_duration(target), 30, delta=0.1)
                    streams = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type',
                                              '-of', 'csv=p=0', target], capture_output=True, text=True)
                    self.assertEqual((streams.stdout.split(), streams.stderr), (['audio'], ''))

    def test_unusable_files_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            whole = self.make(tmp, 'whole.mp4', '-movflags', '+faststart')
            cut_short = os.path.join(tmp, 'cut.mp4')
            with open(whole, 'rb') as f, open(cut_short, 'wb') as out:
                out.write(f.read()[:os.path.getsize(whole) // 2])
            text = os.path.join(tmp, 'text.mp4')
            with open(text, 'w') as f:
                f.write('not a video at all, just some words')
            for source, message in ((cut_short, 'incomplete'), (text, ''),
                                    (self.make(tmp, 'silent.mp4', audio=False), 'no audio track')):
                with self.subTest(source):
                    result = self.run_extractor(source, os.path.join(tmp, 'out'))
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(message, result.stderr)


if __name__ == '__main__':
    unittest.main()
