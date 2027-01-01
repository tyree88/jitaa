"""Offline loopback TLS verification for examples/example-app/runtime/task_status.py.

Proves pinned-CA acceptance, wrong-CA rejection, and hostname/SAN mismatch
rejection without Docker, k3s, or external network access, and confirms zero
HTTP requests or tokens reach the server when TLS verification fails.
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
from unittest.mock import patch

RUNTIME = Path(__file__).resolve().parents[1] / "examples/example-app/runtime"

DEPLOYMENT = {
    "kind": "Deployment",
    "metadata": {"namespace": "ops", "name": "ea-alpha", "uid": "uid-alpha"},
    "spec": {"replicas": 2},
    "status": {"readyReplicas": 2},
}
TARGETS = {"alpha": {"kind": "Deployment", "namespace": "ops", "name": "ea-alpha", "uid": "uid-alpha"}}


def generate_ca(directory, name):
    ca_key = directory / f"{name}-ca.key"
    ca_crt = directory / f"{name}-ca.crt"
    ca_ext = directory / f"{name}-ca.cnf"
    ca_ext.write_text(
        "[req]\ndistinguished_name=dn\nx509_extensions=v3_ca\nprompt=no\n"
        f"[dn]\nCN={name}-ca\n"
        "[v3_ca]\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-config", str(ca_ext), "-keyout", str(ca_key), "-out", str(ca_crt)],
        check=True, capture_output=True,
    )
    return ca_crt, ca_key, ca_crt.read_text(encoding="utf-8")


def generate_leaf(directory, name, *, ca_crt, ca_key, cn, san):
    leaf_key = directory / f"{name}.key"
    leaf_csr = directory / f"{name}.csr"
    leaf_crt = directory / f"{name}.crt"
    ext_cfg = directory / f"{name}.ext"
    ext_cfg.write_text(
        f"basicConstraints=critical,CA:FALSE\nsubjectAltName={san}\nextendedKeyUsage=serverAuth\n",
        encoding="utf-8",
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
    return leaf_crt, leaf_key


class LoopbackTLSServer:
    def __init__(self, cert_path, key_path):
        self.requests = 0
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests += 1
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
        with patch.object(sys, "path", [*sys.path, str(RUNTIME)]):
            import task_status
        cls.task_status = task_status
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        good_ca_crt, good_ca_key, cls.good_ca = generate_ca(root, "good")
        _, _, cls.other_ca = generate_ca(root, "other")
        cls.good_crt, cls.good_key = generate_leaf(
            root, "good-leaf", ca_crt=good_ca_crt, ca_key=good_ca_key,
            cn="127.0.0.1", san="IP:127.0.0.1",
        )
        cls.wrong_host_crt, cls.wrong_host_key = generate_leaf(
            root, "wrong-host", ca_crt=good_ca_crt, ca_key=good_ca_key,
            cn="wrong-host.invalid", san="DNS:wrong-host.invalid",
        )

    def test_tls_context_enforces_cert_and_hostname_verification(self):
        provider = self.task_status.TaskStatus("https://127.0.0.1:6443", self.good_ca, TARGETS, "synthetic.token")
        self.assertEqual(provider._tls.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(provider._tls.check_hostname)

    def test_accepts_pinned_ca_and_rejects_wrong_ca(self):
        with LoopbackTLSServer(self.good_crt, self.good_key) as srv:
            good = self.task_status.TaskStatus(f"https://127.0.0.1:{srv.port}", self.good_ca, TARGETS, "synthetic.token")
            self.assertEqual(good.read("alpha", "req-1"), {"status": {"count": 2, "desired": 2}})
            self.assertEqual(srv.requests, 1)
            wrong_ca = self.task_status.TaskStatus(f"https://127.0.0.1:{srv.port}", self.other_ca, TARGETS, "synthetic.token")
            with self.assertRaises(ssl.SSLCertVerificationError) as cm:
                wrong_ca.read("alpha", "req-2")
            self.assertIn("certificate verify failed", str(cm.exception).lower())
            self.assertEqual(srv.requests, 1)

    def test_rejects_hostname_san_mismatch_even_when_signed_by_pinned_ca(self):
        with LoopbackTLSServer(self.wrong_host_crt, self.wrong_host_key) as srv:
            provider = self.task_status.TaskStatus(f"https://127.0.0.1:{srv.port}", self.good_ca, TARGETS, "synthetic.token")
            with self.assertRaises(ssl.SSLCertVerificationError) as cm:
                provider.read("alpha", "req-3")
            self.assertIn("ip address mismatch", str(cm.exception).lower())
            self.assertEqual(srv.requests, 0)


if __name__ == "__main__":
    unittest.main()
