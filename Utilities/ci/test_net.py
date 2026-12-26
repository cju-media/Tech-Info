import contextlib
import http.server
import io
import threading
import unittest
import urllib.error

import net


class NetTests(unittest.TestCase):
    def setUp(self):
        self.answers, self.waits, test = [], [], self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                code, headers = test.answers.pop(0)
                self.send_response(code)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(b'hello')

            def log_message(self, *_):
                pass
        self.server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}/'

    def fetch(self, *answers, url=None):
        self.answers[:] = [(a, {}) if isinstance(a, int) else a for a in answers]
        with contextlib.redirect_stdout(io.StringIO()):
            return net.fetch(url or self.url, sleep=self.waits.append)[0]

    def test_a_brief_problem_is_waited_out(self):
        self.assertEqual(self.fetch(503, 500, 200), b'hello')
        self.assertEqual(len(self.waits), 2)

    def test_waits_as_long_as_it_is_told_within_reason(self):
        self.fetch((429, {'Retry-After': '30'}), (429, {'Retry-After': '9999'}), 200)
        self.assertEqual(self.waits, [30, 90])

    def test_a_real_refusal_is_not_repeated(self):
        for code in (403, 404):
            with self.assertRaises(urllib.error.HTTPError):
                self.fetch(code)
        self.assertEqual(self.waits, [])

    def test_gives_up_in_the_end(self):
        with self.assertRaises(urllib.error.HTTPError):
            self.fetch(503, 503, 503, 503)
        with self.assertRaises(OSError):
            self.fetch(url='http://127.0.0.1:1/')
        self.assertEqual(len(self.waits), 6)


if __name__ == '__main__':
    unittest.main()
