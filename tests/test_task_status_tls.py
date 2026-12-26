"""Offline loopback TLS verification for examples/example-app/runtime/task_status.py.

Proves pinned-CA acceptance, wrong-CA rejection, and hostname/SAN mismatch
rejection without Docker, k3s, or external network access.
"""
import http.server
import json
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

RUNTIME = Path(__file__).resolve().parents[1] / "examples/example-app/runtime"
if str(RUNTIME) not in sys.path:
    sys.path.insert(0, str(RUNTIME))

import task_status  # noqa: E402

DEPLOYMENT = {
    "kind": "Deployment",
    "metadata": {"namespace": "ops", "name": "ea-alpha", "uid": "uid-alpha"},
    "spec": {"replicas": 2},
    "status": {"readyReplicas": 2},
}
TARGETS = {"alpha": {"kind": "Deployment", "namespace": "ops", "name": "ea-alpha", "uid": "uid-alpha"}}


def generate_ca_and_leaf(directory, *, cn, san):
    ca_key = directory / f"{cn}-ca.key"
    ca_crt = directory / f"{cn}-ca.crt"
    leaf_key = directory / f"{cn}-leaf.key"
    leaf_csr = directory / f"{cn}-leaf.csr"
    leaf_crt = directory / f"{cn}-leaf.crt"
    ext_cfg = directory / f"{cn}-ext.cnf"
    ext_cfg.write_text(f"subjectAltName={san}\nextendedKeyUsage=serverAuth\n", encoding="utf-8")
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-keyout", str(ca_key), "-out", str(ca_crt), "-subj", f"/CN={cn}-ca"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["openssl", "req", "-newkey", "rsa:2048", "-nodes",
         "-keyout", str(leaf_key), "-out", str(leaf_csr), "-subj", f"/CN={cn}"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["openssl", "x509", "-req", "-in", str(leaf_csr), "-CA", str(ca_crt),
         "-CAkey", str(ca_key), "-CAcreateserial", "-out", str(leaf_crt),
         "-days", "1", "-extfile", str(ext_cfg)],
        check=True, capture_output=True,
    )
    return ca_crt.read_text(encoding="utf-8"), leaf_crt, leaf_key


class LoopbackTLSServer:
    def __init__(self, cert_path, key_path):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps(DEPLOYMENT).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
        self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()


class TaskStatusTLSTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._dir = tempfile.TemporaryDirectory()
        root = Path(cls._dir.name)
        cls.good_ca, cls.good_crt, cls.good_key = generate_ca_and_leaf(
            root, cn="good", san="IP:127.0.0.1",
        )
        cls.other_ca, _, _ = generate_ca_and_leaf(
            root, cn="other", san="IP:127.0.0.1",
        )
        # Signed by good_ca, but SAN does not match 127.0.0.1
        wrong_key = root / "wrong-host.key"
        wrong_csr = root / "wrong-host.csr"
        wrong_crt = root / "wrong-host.crt"
        wrong_ext = root / "wrong-host.cnf"
        wrong_ext.write_text("subjectAltName=DNS:wrong-host.invalid\nextendedKeyUsage=serverAuth\n", encoding="utf-8")
        subprocess.run(
            ["openssl", "req", "-newkey", "rsa:2048", "-nodes",
             "-keyout", str(wrong_key), "-out", str(wrong_csr), "-subj", "/CN=wrong-host.invalid"],
            check=True, capture_output=True,
        )
        subprocess.run(
            ["openssl", "x509", "-req", "-in", str(wrong_csr), "-CA", str(root / "good-ca.crt"),
             "-CAkey", str(root / "good-ca.key"), "-CAcreateserial", "-out", str(wrong_crt),
             "-days", "1", "-extfile", str(wrong_ext)],
            check=True, capture_output=True,
        )
        cls.wrong_host_crt = wrong_crt
        cls.wrong_host_key = wrong_key

    @classmethod
    def tearDownClass(cls):
        cls._dir.cleanup()

    def test_tls_context_enforces_cert_and_hostname_verification(self):
        provider = task_status.TaskStatus("https://127.0.0.1:6443", self.good_ca, TARGETS, "synthetic.token")
        self.assertEqual(provider._tls.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(provider._tls.check_hostname)

    def test_accepts_pinned_ca_and_rejects_wrong_ca(self):
        with LoopbackTLSServer(self.good_crt, self.good_key) as srv:
            good = task_status.TaskStatus(f"https://127.0.0.1:{srv.port}", self.good_ca, TARGETS, "synthetic.token")
            self.assertEqual(good.read("alpha", "req-1"), {"status": {"count": 2, "desired": 2}})
            wrong_ca = task_status.TaskStatus(f"https://127.0.0.1:{srv.port}", self.other_ca, TARGETS, "synthetic.token")
            with self.assertRaises(ssl.SSLCertVerificationError):
                wrong_ca.read("alpha", "req-2")

    def test_rejects_hostname_san_mismatch_even_when_signed_by_pinned_ca(self):
        with LoopbackTLSServer(self.wrong_host_crt, self.wrong_host_key) as srv:
            provider = task_status.TaskStatus(f"https://127.0.0.1:{srv.port}", self.good_ca, TARGETS, "synthetic.token")
            with self.assertRaises(ssl.SSLCertVerificationError):
                provider.read("alpha", "req-3")


if __name__ == "__main__":
    unittest.main()
