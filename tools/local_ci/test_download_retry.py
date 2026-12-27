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
        self.assertEqual(len(commands), 5)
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

    def test_checksums_are_pinned_not_fetched_from_same_host(self):
        text = SCRIPT.read_text()
        self.assertNotIn("rustup-init.sha256", text)
        self.assertNotIn("SHASUMS256.txt", text)
        self.assertIn("https://static.rust-lang.org/rustup/archive/1.29.4/aarch64-unknown-linux-gnu/rustup-init", text)
        self.assertNotIn("rustup/dist/", text)
        self.assertIn('"62688ed6e38d7331725d3d7d6029811188350be85d74f07f6edf22929a8a9125  rustup-init" | sha256sum -c', text)
        self.assertIn('"9e5b85bcf94d014fa1790a3215f9d72974ad5832fa9f9b9459fa01d415fd30af  node-v26.15.0-linux-arm64.tar.xz" | sha256sum -c', text)

if __name__ == "__main__":
    unittest.main()
