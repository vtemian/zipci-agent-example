"""Verify the tunnel cannot forward requests to ZipCI's operator API."""
import http.client
import http.server
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest


class TestProxy(unittest.TestCase):
    def test_only_the_webhook_is_forwarded(self):
        requests = []

        class FakeZipCI(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, self.headers, self.rfile.read(int(self.headers['Content-Length']))))
                self.send_response(202)
                self.end_headers()

            def log_message(self, *_):
                pass

        body = b'{ "preserve": "body bytes" }\n'
        headers = {
            'Content-Type': 'application/json',
            'X-GitHub-Event': 'pull_request',
            'X-GitHub-Delivery': '123-456',
            'X-Hub-Signature-256': 'sha256=' + 'a' * 64,
        }

        def request(method, path):
            client = http.client.HTTPConnection('127.0.0.1', 18080, timeout=3)
            try:
                client.request(method, path, body, dict(headers, Authorization='secret', Cookie='private'))
                return client.getresponse().status
            finally:
                client.close()

        with tempfile.TemporaryDirectory() as tmp, http.server.HTTPServer(('127.0.0.1', 8080), FakeZipCI) as origin:
            threading.Thread(target=origin.serve_forever, daemon=True).start()
            config = Path(__file__).with_name('webhook.conf').resolve()
            with subprocess.Popen(['nginx', '-e', 'stderr', '-p', tmp, '-c', config]) as proxy:
                try:
                    for _ in range(50):
                        self.assertIsNone(proxy.poll())
                        try:
                            self.assertEqual(request('GET', '/'), 404)
                            break
                        except ConnectionRefusedError:
                            time.sleep(0.05)
                    self.assertEqual(request('POST', '/api/setup'), 404)
                    self.assertEqual(request('POST', '/github/demo?query'), 404)
                    self.assertEqual(request('GET', '/github/demo'), 405)
                    self.assertEqual(request('POST', '/github/demo'), 202)
                    self.assertEqual(len(requests), 1)
                    path, forwarded, data = requests[0]
                    self.assertEqual((path, data), ('/github/demo', body))
                    self.assertNotIn('Authorization', forwarded)
                    self.assertNotIn('Cookie', forwarded)
                    for key, value in headers.items():
                        self.assertEqual(forwarded[key], value)
                finally:
                    proxy.terminate()
                    origin.shutdown()


if __name__ == '__main__':
    unittest.main()
