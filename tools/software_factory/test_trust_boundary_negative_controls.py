"""Isolated negative controls proving PR #335's real same-UID / shared-account limits.

These tests intentionally demonstrate the attack vectors that `0700`/`0600` file
permissions, macOS Keychain access via `/usr/bin/security`, user-owned `0500`
snapshots, and unsigned artifacts on a shared GitHub account do NOT block when
a builder runs as the same OS user.

All tests run strictly isolated with synthetic RSA keys, temporary directories,
and in-memory GitHub mocks. Zero real credentials are created, zero GitHub
requests are made, and the user's real login keychain is never modified.
"""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import publish_review as pub


def _gen_synthetic_rsa_pair(root):
    priv = root / "synthetic-priv.pem"
    pubk = root / "synthetic-pub.pem"
    subprocess.run(
        [pub.OPENSSL_BIN, "genpkey", "-algorithm", "RSA",
         "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(priv)],
        check=True, capture_output=True, timeout=15,
    )
    subprocess.run(
        [pub.OPENSSL_BIN, "pkey", "-in", str(priv), "-pubout", "-out", str(pubk)],
        check=True, capture_output=True, timeout=15,
    )
    os.chmod(priv, 0o600)
    return priv, pubk


def _verify_rs256_jwt(jwt_str, pub_pem_path):
    parts = jwt_str.strip().split(".")
    if len(parts) != 3:
        return False
    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    sig_b64 = parts[2] + "=" * (-len(parts[2]) % 4)
    sig = base64.urlsafe_b64decode(sig_b64)
    with tempfile.TemporaryDirectory(prefix="ea-jwt-sig-") as td:
        sig_path = Path(td) / "sig.bin"
        sig_path.write_bytes(sig)
        res = subprocess.run(
            [pub.OPENSSL_BIN, "dgst", "-sha256", "-verify", str(pub_pem_path),
             "-signature", str(sig_path)],
            input=signing_input, capture_output=True, timeout=15,
        )
        return res.returncode == 0


class TrustBoundaryNegativeControls(unittest.TestCase):
    """Documents unproven isolation boundaries that block same-UID key deployment."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ea-335-boundary-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()

    def test_nc1_same_uid_builder_reads_0700_0600_key_and_forges_app_jwt(self):
        key_dir = self.base / "isolated_key"
        key_dir.mkdir(mode=0o700)
        os.chmod(key_dir, 0o700)
        builder_dir = self.base / "builder_ws"
        builder_dir.mkdir(mode=0o700)
        priv, pubk = _gen_synthetic_rsa_pair(key_dir)

        # Confirm publish_review accepts this exact 0700/0600 key boundary
        with patch.object(pub, "_forbidden_roots", return_value=()):
            self.assertEqual(pub.load_private_key(f"file:{priv}"), priv.read_bytes())

        # Independent same-UID builder process reads the 0600 key and signs an App JWT directly
        builder_code = "\n".join([
            "import base64, json, subprocess, sys, time",
            "b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b'=').decode('ascii')",
            "hdr = b64u(json.dumps({'alg':'RS256','typ':'JWT'}, separators=(',',':')).encode())",
            "ts = int(time.time())",
            "pay = b64u(json.dumps({'iat':ts-30,'exp':ts+60,'iss':'999999'}, separators=(',',':')).encode())",
            "msg = f'{hdr}.{pay}'.encode()",
            f"sig = subprocess.check_output([{pub.OPENSSL_BIN!r}, 'dgst', '-sha256', '-sign', sys.argv[1]], input=msg)",
            "print(f'{hdr}.{pay}.{b64u(sig)}')",
        ])
        proc = subprocess.run(
            [sys.executable, "-c", builder_code, str(priv)],
            cwd=str(builder_dir), env={"PATH": "/usr/bin:/bin"},
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertTrue(_verify_rs256_jwt(proc.stdout, pubk))

    @unittest.skipUnless(
        sys.platform == "darwin" and os.environ.get("EA_TEST_KEYCHAIN_BOUNDARY") == "1",
        "Opt-in macOS throwaway-keychain boundary check (set EA_TEST_KEYCHAIN_BOUNDARY=1)",
    )
    def test_nc2_same_uid_builder_extracts_key_from_isolated_macos_keychain(self):
        before = subprocess.check_output([pub.SECURITY_BIN, "list-keychains"], text=True, timeout=10)
        kc_dir = self.base / "kc"
        kc_dir.mkdir(mode=0o700)
        kc_path = kc_dir / "throwaway-boundary.keychain-db"
        builder_dir = self.base / "builder_kc_ws"
        builder_dir.mkdir(mode=0o700)
        priv, pubk = _gen_synthetic_rsa_pair(kc_dir)
        b64_pem = base64.b64encode(priv.read_bytes()).decode("ascii")
        ephemeral_pw = "synthetic-throwaway-boundary-test-only"

        try:
            subprocess.run([pub.SECURITY_BIN, "create-keychain", "-p", ephemeral_pw, str(kc_path)],
                           check=True, capture_output=True, timeout=15)
            subprocess.run([pub.SECURITY_BIN, "unlock-keychain", "-p", ephemeral_pw, str(kc_path)],
                           check=True, capture_output=True, timeout=15)
            quoted_kc = json.dumps(str(kc_path))
            stdin_cmd = f"add-generic-password -U -s ea-nc2-test -a app-key -w {b64_pem} {quoted_kc}\n"
            subprocess.run([pub.SECURITY_BIN, "-i"], input=stdin_cmd, text=True,
                           check=True, capture_output=True, timeout=15)

            builder_code = "\n".join([
                "import base64, json, os, subprocess, sys, time",
                f"raw = subprocess.check_output([{pub.SECURITY_BIN!r}, 'find-generic-password', '-s', 'ea-nc2-test', '-a', 'app-key', '-w', sys.argv[1]], text=True).strip()",
                "pem = base64.b64decode(raw)",
                "b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b'=').decode('ascii')",
                "hdr = b64u(json.dumps({'alg':'RS256','typ':'JWT'}, separators=(',',':')).encode())",
                "ts = int(time.time())",
                "pay = b64u(json.dumps({'iat':ts-30,'exp':ts+60,'iss':'999999'}, separators=(',',':')).encode())",
                "msg = f'{hdr}.{pay}'.encode()",
                "r, w = os.pipe()",
                "os.write(w, pem); os.close(w)",
                f"sig = subprocess.check_output([{pub.OPENSSL_BIN!r}, 'dgst', '-sha256', '-sign', f'/dev/fd/{{r}}'], input=msg, pass_fds=(r,))",
                "os.close(r)",
                "print(f'{hdr}.{pay}.{b64u(sig)}')",
            ])
            proc = subprocess.run(
                [sys.executable, "-c", builder_code, str(kc_path)],
                cwd=str(builder_dir), env={"PATH": "/usr/bin:/bin"},
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue(_verify_rs256_jwt(proc.stdout, pubk))
        finally:
            if kc_path.exists():
                kc_path.unlink()
            after = subprocess.check_output([pub.SECURITY_BIN, "list-keychains"], text=True, timeout=10)
            self.assertEqual(before, after)

    def test_nc3_shared_account_builder_forges_provenance_even_with_unextractable_key(self):
        state_dir = self.base / "pub_state"
        state_dir.mkdir(mode=0o700)
        head = "e" * 40
        dev = "d" * 40
        merge = "a" * 40
        posted = []

        # Builder shares OWNER_ID (@tyree88): posts its own PR comment & crafts unsigned JSON artifact.
        self_comment = {
            "id": 9001,
            "user": {"id": pub.OWNER_ID, "login": "tyree88"},
            "issue_url": f"{pub.API_BASE}/repos/{pub.REPO}/issues/399",
            "html_url": f"https://github.com/{pub.REPO}/pull/399#issuecomment-9001",
            "body": f"Reviewed by Fake-Independent-Reviewer, not the author. Reviewed .github/workflows/offline.yml at {head}. No check weakened.",
        }
        forged_artifact = {
            "repository": pub.REPO,
            "pr_number": 399,
            "head_sha": head,
            "author": "Builder-Agent",
            "reviewer": "Fake-Independent-Reviewer",
            "verdict": "pass",
            "blocking_findings": [],
            "comment_id": 9001,
            "comment_url": f"https://github.com/{pub.REPO}/pull/399#issuecomment-9001",
            "workflow_audit": {
                "reviewed": True,
                "no_check_weakened": True,
                "files": [".github/workflows/offline.yml"],
            },
        }

        class MockGitHub:
            def request(self, method, path, *, token, body=None):
                if method == "POST" and path == "app/installations/77/access_tokens":
                    return 201, {}, {
                        "token": "ghs_ephemeral",
                        "repository_selection": "selected",
                        "permissions": body["permissions"],
                        "repositories": [{"id": pub.REPO_ID}],
                    }
                if method == "DELETE" and path == "installation/token":
                    return 204, {}, None
                if method == "POST" and path == f"repos/{pub.REPO}/statuses/{head}":
                    posted.append(body)
                    return 201, {}, {"id": 999999, **body}
                raise AssertionError((method, path))

            def get_json(self, path, *, token):
                if path == f"repos/{pub.REPO}":
                    return {"id": pub.REPO_ID, "private": True, "owner": {"id": pub.OWNER_ID}}
                if path == f"repos/{pub.REPO}/pulls/399":
                    return {
                        "number": 399, "state": "open", "draft": False, "mergeable": True,
                        "changed_files": 1, "user": {"id": pub.OWNER_ID},
                        "base": {"ref": "dev", "sha": dev, "repo": {"id": pub.REPO_ID}},
                        "head": {"ref": "builder/self-approved", "sha": head, "repo": {"id": pub.REPO_ID}},
                        "merge_commit_sha": merge,
                    }
                if path == f"repos/{pub.REPO}/git/ref/heads/dev":
                    return {"object": {"type": "commit", "sha": dev}}
                if path == f"repos/{pub.REPO}/compare/{dev}...{head}":
                    return {"status": "ahead", "base_commit": {"sha": dev}, "merge_base_commit": {"sha": dev}}
                if path == f"repos/{pub.REPO}/git/commits/{merge}":
                    return {"sha": merge, "parents": [{"sha": dev}, {"sha": head}]}
                if path == f"repos/{pub.REPO}/git/trees/{dev}?recursive=1":
                    return {"truncated": False, "tree": [
                        {"path": ".github/workflows/offline.yml", "mode": "100644", "type": "blob", "sha": "1" * 40},
                    ]}
                if path == f"repos/{pub.REPO}/git/trees/{head}?recursive=1":
                    return {"truncated": False, "tree": [
                        {"path": ".github/workflows/offline.yml", "mode": "100644", "type": "blob", "sha": "2" * 40},
                    ]}
                if path == f"repos/{pub.REPO}/issues/comments/9001":
                    return self_comment
                raise AssertionError(path)

            def get_pages(self, path, *, token):
                if "/files" in path:
                    return [{"filename": ".github/workflows/offline.yml"}]
                raise AssertionError(path)

        priv, _ = _gen_synthetic_rsa_pair(self.base)
        pem_bytes = priv.read_bytes()
        priv.unlink()

        # Even if the key is never readable by the builder (opaque signer), forged artifact + shared-account comment passes!
        with patch.object(pub, "load_private_key", return_value=pem_bytes):
            res = pub.publish_review(
                forged_artifact, app_id=999, installation_id=77, key_spec="hsm:opaque",
                client=MockGitHub(), state_dir=state_dir, dry_run=False, now=1_700_000_000,
            )
        self.assertEqual(res["status_id"], 999999)
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0]["context"], "agent-review")
        self.assertEqual(posted[0]["state"], "success")

    def test_nc3b_forged_distinct_strings_and_shared_owner_comment_pass_verify_live_pr_without_key_or_publish(self):
        """Zero-key, zero-publish proof against validate_artifact + verify_live_pr comment checks.

        Demonstrates that under shared @tyree88 sessions, supplying arbitrary distinct
        author/reviewer strings plus a builder-fabricated OWNER_ID comment containing
        head_sha and the fabricated reviewer name (with no blocked pattern) satisfies
        both validate_artifact() and verify_live_pr() — without generating any key or
        publishing any status.
        """
        head = "f" * 40
        dev = "d" * 40
        merge = "a" * 40

        # Minimal shared-account comment fabricated by the builder as OWNER_ID (@tyree88)
        fabricated_comment = {
            "id": 9002,
            "user": {"id": pub.OWNER_ID, "login": "tyree88"},
            "issue_url": f"{pub.API_BASE}/repos/{pub.REPO}/issues/400",
            "html_url": f"https://github.com/{pub.REPO}/pull/400#issuecomment-9002",
            "body": f"Fabricated-Reviewer checked {head}.",
        }

        class ReadOnlyMockGitHub:
            def request(self, *args, **kwargs):
                raise AssertionError("Zero write/token/status calls permitted in this test")

            def get_json(self, path, *, token):
                if path == f"repos/{pub.REPO}":
                    return {"id": pub.REPO_ID, "private": True, "owner": {"id": pub.OWNER_ID}}
                if path == f"repos/{pub.REPO}/pulls/400":
                    return {
                        "number": 400, "state": "open", "draft": False, "mergeable": True,
                        "changed_files": 1, "user": {"id": pub.OWNER_ID},
                        "base": {"ref": "dev", "sha": dev, "repo": {"id": pub.REPO_ID}},
                        "head": {"ref": "builder/self-attested", "sha": head, "repo": {"id": pub.REPO_ID}},
                        "merge_commit_sha": merge,
                    }
                if path == f"repos/{pub.REPO}/git/ref/heads/dev":
                    return {"object": {"type": "commit", "sha": dev}}
                if path == f"repos/{pub.REPO}/compare/{dev}...{head}":
                    return {"status": "ahead", "base_commit": {"sha": dev}, "merge_base_commit": {"sha": dev}}
                if path == f"repos/{pub.REPO}/git/commits/{merge}":
                    return {"sha": merge, "parents": [{"sha": dev}, {"sha": head}]}
                if path == f"repos/{pub.REPO}/git/trees/{dev}?recursive=1":
                    return {"truncated": False, "tree": [
                        {"path": ".github/workflows/offline.yml", "mode": "100644", "type": "blob", "sha": "1" * 40},
                    ]}
                if path == f"repos/{pub.REPO}/git/trees/{head}?recursive=1":
                    return {"truncated": False, "tree": [
                        {"path": ".github/workflows/offline.yml", "mode": "100644", "type": "blob", "sha": "2" * 40},
                    ]}
                if path == f"repos/{pub.REPO}/issues/comments/9002":
                    return fabricated_comment
                raise AssertionError(path)

            def get_pages(self, path, *, token):
                if "/files" in path:
                    return [{"filename": ".github/workflows/offline.yml"}]
                raise AssertionError(path)

        base_artifact = {
            "repository": pub.REPO,
            "pr_number": 400,
            "head_sha": head,
            "author": "Builder-Session",
            "reviewer": "Builder-Session",
            "verdict": "pass",
            "blocking_findings": [],
            "comment_id": 9002,
            "comment_url": f"https://github.com/{pub.REPO}/pull/400#issuecomment-9002",
            "workflow_audit": {
                "reviewed": True,
                "no_check_weakened": True,
                "files": [".github/workflows/offline.yml"],
            },
        }
        # Control: matching strings rejected statically
        with self.assertRaisesRegex(pub.PublishError, "distinct from the author"):
            pub.validate_artifact(base_artifact)

        # Bypass: same builder picks a different reviewer string and cites its own fabricated OWNER_ID comment
        forged_artifact = {**base_artifact, "reviewer": "Fabricated-Reviewer"}
        self.assertEqual(pub.validate_artifact(forged_artifact), forged_artifact)
        live = pub.verify_live_pr(ReadOnlyMockGitHub(), "read-only-stub-no-key", forged_artifact)
        self.assertEqual(live, {
            "dev_sha": dev,
            "merge_commit_sha": merge,
            "changed_workflows": [".github/workflows/offline.yml"],
        })

    def test_nc4_same_uid_builder_can_chmod_snapshot_and_truncate_audit_log(self):
        snap_dir = self.base / "trusted-deadbeef"
        snap_dir.mkdir(mode=0o700)
        snap_file = snap_dir / "publish_review.py"
        snap_file.write_text("# frozen\n", encoding="utf-8")
        os.chmod(snap_file, 0o400)
        os.chmod(snap_dir, 0o500)

        state_dir = self.base / "audit_state"
        state_dir.mkdir(mode=0o700)
        audit = state_dir / "audit.jsonl"
        audit.write_text('{"state":"success","pr_number":399}\n', encoding="utf-8")
        os.chmod(audit, 0o600)

        builder_dir = self.base / "builder_tamper"
        builder_dir.mkdir(mode=0o700)
        code = "\n".join([
            "import os, sys",
            "from pathlib import Path",
            "d, f, a = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])",
            "os.chmod(d, 0o700); os.chmod(f, 0o600)",
            "f.write_text('# overwritten by same-uid builder\\n', encoding='utf-8')",
            "a.write_text('', encoding='utf-8')",
        ])
        proc = subprocess.run(
            [sys.executable, "-c", code, str(snap_dir), str(snap_file), str(audit)],
            cwd=str(builder_dir), env={"PATH": "/usr/bin:/bin"},
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("overwritten by same-uid builder", snap_file.read_text(encoding="utf-8"))
        self.assertEqual(audit.read_text(encoding="utf-8"), "")


if __name__ == "__main__":
    unittest.main()
