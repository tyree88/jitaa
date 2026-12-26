import http.server
import pathlib
import shlex
import subprocess
import tempfile
import threading
import unittest

SCRIPT = pathlib.Path(__file__).with_name("provision.sh")

def downloads():
    return [shlex.split(line.strip()) for line in SCRIPT.read_text().splitlines()
            if line.strip().startswith("curl -") and "https://" in line]

class DownloadRetryTests(unittest.TestCase):
    def test_downloads_have_bounded_transient_retries(self):
        commands = downloads()
        self.assertEqual(len(commands), 7)
        for cmd in commands:
            with self.subTest(cmd=cmd):
                self.assertEqual(cmd[1], "-q")
                for flag, value in (("--retry", "3"), ("--retry-delay", "2"),
                                    ("--retry-max-time", "600"),
                                    ("--connect-timeout", "15"), ("--max-time", "180")):
                    self.assertIn(flag, cmd)
                    self.assertEqual(cmd[cmd.index(flag) + 1], value)
                self.assertIn("--retry-connrefused", cmd)
                self.assertNotIn("--retry-all-errors", cmd)

    def run_download(self, statuses):
        calls = []
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append(self.path)
                status = statuses[min(len(calls) - 1, len(statuses) - 1)]
                body = b"verified payload" if status == 200 else b"error"
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cmd = downloads()[0]
                cmd.extend(["--noproxy", "*"])
                url_index = next(i for i, arg in enumerate(cmd) if arg.startswith("https://"))
                cmd[url_index] = f"http://127.0.0.1:{server.server_port}/artifact"
                output = pathlib.Path(tmp) / "artifact"
                cmd[cmd.index("-o") + 1] = str(output)
                result = subprocess.run(cmd, capture_output=True, timeout=20)
                data = output.read_bytes() if output.exists() else None
                return result.returncode, len(calls), data
        finally:
            server.shutdown()
            thread.join()
            server.server_close()

    def test_transient_error_recovers(self):
        code, calls, data = self.run_download([503, 503, 200])
        self.assertEqual((code, calls, data), (0, 3, b"verified payload"))

    def test_persistent_transient_error_is_bounded(self):
        code, calls, _ = self.run_download([503])
        self.assertNotEqual(code, 0)
        self.assertEqual(calls, 4)

    def test_permanent_http_error_is_not_retried(self):
        code, calls, _ = self.run_download([404])
        self.assertNotEqual(code, 0)
        self.assertEqual(calls, 1)

if __name__ == "__main__":
    unittest.main()
