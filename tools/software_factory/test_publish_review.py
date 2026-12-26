"""Unit and negative-control tests for the Reviewer App publisher boundary.

These tests verify local validation, key-path isolation, RS256 JWT signing,
narrow installation token scoping, mandatory revocation, and fail-closed gates.
They are not a substitute for live GitHub App installation and 403-scope proofs.
"""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import publish_review as pub

HEAD = "b" * 40
DEV = "d" * 40
MERGE = "a" * 40
OLD = "0" * 40


def make_test_rsa_key():
    pem = subprocess.check_output(
        ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"],
        stderr=subprocess.DEVNULL,
    )
    pub_pem = subprocess.check_output(
        ["openssl", "pkey", "-pubout"], input=pem, stderr=subprocess.DEVNULL,
    )
    return pem, pub_pem


class FakeGitHubClient:
    def __init__(self, *, pr=None, dev_sha=DEV, compare=None, merge_commit=None,
                 files=None, comment=None, repo=None,
                 returned_perms=None, returned_repos=None, revoke_status=204):
        self.calls = []
        self.minted = []
        self.revoked = []
        self.repo = repo or {"id": pub.REPO_ID, "private": True, "owner": {"id": pub.OWNER_ID}}
        self.pr = pr or {
            "number": 331, "state": "open", "draft": False,
            "user": {"id": pub.OWNER_ID},
            "base": {"ref": "dev", "sha": dev_sha, "repo": {"id": pub.REPO_ID}},
            "head": {"ref": "feat/test", "sha": HEAD, "repo": {"id": pub.REPO_ID}},
            "merge_commit_sha": MERGE,
        }
        self.dev_ref = {"object": {"type": "commit", "sha": dev_sha}}
        self.compare = compare or {
            "status": "ahead",
            "base_commit": {"sha": dev_sha},
            "merge_base_commit": {"sha": dev_sha},
        }
        self.merge_commit = merge_commit or {
            "sha": MERGE, "parents": [{"sha": dev_sha}, {"sha": HEAD}],
        }
        self.files = files if files is not None else [{"filename": "tools/local_ci/controller.py"}]
        self.comment = comment or {
            "issue_url": f"{pub.API_BASE}/repos/{pub.REPO}/issues/331",
            "html_url": f"https://github.com/{pub.REPO}/pull/331#issuecomment-9001",
            "body": f"Independent review by Reviewer-Beta at exact head {HEAD}. Passed all checks.",
        }
        self.returned_perms = returned_perms
        self.returned_repos = returned_repos
        self.revoke_status = revoke_status
        self._seq = 0

    def request(self, method, path, *, token, body=None):
        self.calls.append((method, path, body))
        if method == "POST" and path.endswith("/access_tokens"):
            self._seq += 1
            tok = f"ghs_synthetic_tok_{self._seq}"
            perms = self.returned_perms if self.returned_perms is not None else body["permissions"]
            repos = self.returned_repos if self.returned_repos is not None else [{"id": pub.REPO_ID}]
            self.minted.append((tok, body))
            return 201, {}, {"token": tok, "permissions": perms, "repositories": repos}
        if method == "DELETE" and path == "installation/token":
            self.revoked.append(token)
            return self.revoke_status, {}, None
        if method == "POST" and path == f"repos/{pub.REPO}/statuses/{HEAD}":
            return 201, {}, {"id": 777, "context": body["context"], "state": body["state"]}
        if method == "GET":
            return 200, {}, self._get(path)
        raise AssertionError(f"Unexpected call: {method} {path}")

    def _get(self, path):
        if path == f"repos/{pub.REPO}":
            return self.repo
        if path == f"repos/{pub.REPO}/pulls/331":
            return self.pr
        if path == f"repos/{pub.REPO}/git/ref/heads/dev":
            return self.dev_ref
        if path.startswith(f"repos/{pub.REPO}/compare/"):
            return self.compare
        if path.startswith(f"repos/{pub.REPO}/git/commits/"):
            return self.merge_commit
        if path.startswith(f"repos/{pub.REPO}/pulls/331/files"):
            return self.files
        if path == f"repos/{pub.REPO}/issues/comments/9001":
            return self.comment
        raise AssertionError(f"Unexpected GET: {path}")

    def get_json(self, path, *, token):
        _, _, data = self.request("GET", path, token=token)
        return data

    def get_pages(self, path, *, token):
        _, _, data = self.request("GET", path, token=token)
        return data


class PublisherBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pem, cls.pub_pem = make_test_rsa_key()

    def setUp(self):
        # Create test fixture directory; isolate forbidden-root checks to a separate dir
        # while explicitly testing real /tmp and TMPDIR rejection in test_key_path_boundary.
        self._tmp = tempfile.TemporaryDirectory(prefix="ea-pub-test-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        os.chmod(self.base, 0o700)
        self.key_dir = self.base / "keydir"
        self.key_dir.mkdir(mode=0o700)
        self.key_file = self.key_dir / "app.pem"
        self.key_file.write_bytes(self.pem)
        os.chmod(self.key_file, 0o600)
        self.state_dir = self.base / "state"
        self.state_dir.mkdir(mode=0o700)
        self.fake_ci = self.base / "ea-local-ci"
        self.fake_ci.mkdir(mode=0o700)
        self._patch_roots = patch.object(
            pub, "_forbidden_roots",
            side_effect=lambda local_ci_state=None: (
                Path("/tmp").resolve(),
                (local_ci_state or self.fake_ci).resolve(),
            ),
        )
        self._patch_roots.start()
        self.addCleanup(self._patch_roots.stop)
        self.artifact = {
            "repository": pub.REPO,
            "pr_number": 331,
            "head_sha": HEAD,
            "author": "Author-Alpha",
            "reviewer": "Reviewer-Beta",
            "verdict": "pass",
            "blocking_findings": [],
            "comment_id": 9001,
            "comment_url": f"https://github.com/{pub.REPO}/pull/331#issuecomment-9001",
            "workflow_audit": None,
        }

    def test_valid_jwt_verifies_with_public_key_and_no_temp_file(self):
        jwt = pub.build_app_jwt(12345, self.pem, now=1_700_000_000)
        h_b64, p_b64, s_b64 = jwt.split(".")
        pad = lambda s: s + "=" * (-len(s) % 4)
        header = json.loads(base64.urlsafe_b64decode(pad(h_b64)))
        payload = json.loads(base64.urlsafe_b64decode(pad(p_b64)))
        sig = base64.urlsafe_b64decode(pad(s_b64))
        self.assertEqual(header, {"alg": "RS256", "typ": "JWT"})
        self.assertEqual(payload, {"iat": 1_699_999_970, "exp": 1_700_000_060, "iss": "12345"})
        pub_path = self.base / "pub.pem"
        sig_path = self.base / "sig.bin"
        pub_path.write_bytes(self.pub_pem)
        sig_path.write_bytes(sig)
        verify = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", str(pub_path), "-signature", str(sig_path)],
            input=f"{h_b64}.{p_b64}".encode("ascii"), capture_output=True, check=True,
        )
        self.assertIn(b"Verified OK", verify.stdout)

    def test_key_path_boundary_rejects_unsafe_locations_and_permissions(self):
        # 1. Real system temp directories (/tmp and TMPDIR) are refused without patch
        self._patch_roots.stop()
        try:
            with self.assertRaises(pub.PublishError):
                pub.load_private_key(f"file:{self.key_file}")
            with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
                p = Path(tmp) / "k.pem"
                p.write_bytes(self.pem)
                os.chmod(p, 0o600)
                with self.assertRaises(pub.PublishError):
                    pub.load_private_key(f"file:{p}")
        finally:
            self._patch_roots.start()
        # 2. Git repo refused
        repo_dir = self.base / "fake-repo"
        repo_dir.mkdir(mode=0o700)
        (repo_dir / ".git").mkdir()
        k_in_repo = repo_dir / "app.pem"
        k_in_repo.write_bytes(self.pem)
        os.chmod(k_in_repo, 0o600)
        with self.assertRaises(pub.PublishError):
            pub.load_private_key(f"file:{k_in_repo}")
        # 3. Shared local CI state directory refused
        k_in_ci = self.fake_ci / "app.pem"
        k_in_ci.write_bytes(self.pem)
        os.chmod(k_in_ci, 0o600)
        with self.assertRaises(pub.PublishError):
            pub.load_private_key(f"file:{k_in_ci}", local_ci_state=self.fake_ci)
        # 4. Symlink refused
        link = self.key_dir / "link.pem"
        link.symlink_to(self.key_file)
        with self.assertRaises(pub.PublishError):
            pub.load_private_key(f"file:{link}")
        # 5. Loose file permissions refused
        os.chmod(self.key_file, 0o644)
        with self.assertRaises(pub.PublishError):
            pub.load_private_key(f"file:{self.key_file}")
        os.chmod(self.key_file, 0o600)
        # 6. Loose parent permissions refused
        os.chmod(self.key_dir, 0o755)
        with self.assertRaises(pub.PublishError):
            pub.load_private_key(f"file:{self.key_file}")
        os.chmod(self.key_dir, 0o700)
        # 7. Valid isolated 0600 file loads cleanly
        self.assertEqual(pub.load_private_key(f"file:{self.key_file}"), self.pem)

    def test_keychain_supports_base64_and_raw_pem_and_rejects_bad_spec(self):
        b64 = base64.b64encode(self.pem)
        fake = subprocess.CompletedProcess([], 0, stdout=b64, stderr=b"")
        with patch.object(pub.subprocess, "run", return_value=fake):
            self.assertEqual(pub.load_private_key("keychain:ea-reviewer-publisher:app-key"), self.pem)
        for bad in ("keychain:bad space:acct", "keychain:onlyone", "env:RAW_KEY", "relative.pem"):
            with self.subTest(bad=bad), self.assertRaises(pub.PublishError):
                pub.load_private_key(bad)

    def test_artifact_rejects_self_review_non_pass_and_blocking_findings(self):
        cases = [
            {"reviewer": "author-alpha"},  # case-insensitive self-review
            {"verdict": "blocked"},
            {"blocking_findings": ["missing live test"]},
            {"head_sha": "not-a-sha"},
            {"comment_url": f"https://github.com/{pub.REPO}/pull/331#issuecomment-9999"},
            {"repository": "other/repo"},
        ]
        for change in cases:
            with self.subTest(change=change):
                bad = {**self.artifact, **change}
                client = FakeGitHubClient()
                with self.assertRaises(pub.PublishError):
                    pub.publish_review(
                        bad, app_id=10, installation_id=20,
                        key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
                        client=client, now=1_700_000_000,
                    )
                self.assertEqual(client.minted, [])  # Zero tokens minted on static rejection

    def test_publish_uses_separate_read_and_statuses_write_tokens_and_revokes_both(self):
        client = FakeGitHubClient()
        record = pub.publish_review(
            self.artifact, app_id=10, installation_id=20,
            key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
            client=client, now=1_700_000_000,
        )
        self.assertEqual(record["state"], "success")
        self.assertEqual(record["status_id"], 777)
        self.assertEqual(len(client.minted), 2)
        self.assertEqual(client.minted[0][1], {"repository_ids": [pub.REPO_ID], "permissions": pub.READ_PERMISSIONS})
        self.assertEqual(client.minted[1][1], {"repository_ids": [pub.REPO_ID], "permissions": pub.WRITE_PERMISSIONS})
        self.assertEqual(client.revoked, [client.minted[0][0], client.minted[1][0]])
        audit_text = (self.state_dir / "audit.jsonl").read_text()
        self.assertNotIn("ghs_synthetic_tok", audit_text)
        self.assertNotIn("PRIVATE KEY", audit_text)

    def test_dry_run_never_mints_write_token_or_posts_status(self):
        client = FakeGitHubClient()
        record = pub.publish_review(
            self.artifact, app_id=10, installation_id=20,
            key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
            client=client, dry_run=True, now=1_700_000_000,
        )
        self.assertEqual(record["state"], "dry-run")
        self.assertEqual(len(client.minted), 1)
        self.assertEqual(client.minted[0][1]["permissions"], pub.READ_PERMISSIONS)
        self.assertEqual(client.revoked, [client.minted[0][0]])
        self.assertFalse(any(m == "POST" and "/statuses/" in p for m, p, _ in client.calls))

    def test_refuses_stale_base_diverged_head_draft_wrong_parents_and_mismatched_comment(self):
        scenarios = [
            ("draft_pr", {"pr": {
                "number": 331, "state": "open", "draft": True, "user": {"id": pub.OWNER_ID},
                "base": {"ref": "dev", "sha": DEV, "repo": {"id": pub.REPO_ID}},
                "head": {"ref": "f", "sha": HEAD, "repo": {"id": pub.REPO_ID}},
                "merge_commit_sha": MERGE,
            }}),
            ("stale_base", {"dev_sha": OLD, "pr": {
                "number": 331, "state": "open", "draft": False, "user": {"id": pub.OWNER_ID},
                "base": {"ref": "dev", "sha": DEV, "repo": {"id": pub.REPO_ID}},
                "head": {"ref": "f", "sha": HEAD, "repo": {"id": pub.REPO_ID}},
                "merge_commit_sha": MERGE,
            }}),
            ("diverged_compare", {"compare": {
                "status": "diverged", "base_commit": {"sha": DEV}, "merge_base_commit": {"sha": OLD},
            }}),
            ("wrong_merge_parents", {"merge_commit": {
                "sha": MERGE, "parents": [{"sha": OLD}, {"sha": HEAD}],
            }}),
            ("comment_missing_sha", {"comment": {
                "issue_url": f"{pub.API_BASE}/repos/{pub.REPO}/issues/331",
                "html_url": f"https://github.com/{pub.REPO}/pull/331#issuecomment-9001",
                "body": "Reviewed by Reviewer-Beta, no SHA cited.",
            }}),
            ("comment_says_blocked", {"comment": {
                "issue_url": f"{pub.API_BASE}/repos/{pub.REPO}/issues/331",
                "html_url": f"https://github.com/{pub.REPO}/pull/331#issuecomment-9001",
                "body": f"Reviewed by Reviewer-Beta at {HEAD}. Verdict: Blocked for merge.",
            }}),
        ]
        for name, kwargs in scenarios:
            with self.subTest(name=name):
                client = FakeGitHubClient(**kwargs)
                with self.assertRaises(pub.PublishError):
                    pub.publish_review(
                        self.artifact, app_id=10, installation_id=20,
                        key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
                        client=client, now=1_700_000_000,
                    )
                # Read token was minted and revoked; NO write token minted, NO status posted
                self.assertEqual(len(client.minted), 1)
                self.assertEqual(client.revoked, [client.minted[0][0]])
                self.assertFalse(any(m == "POST" and "/statuses/" in p for m, p, _ in client.calls))

    def test_workflow_change_requires_exact_workflow_audit_attestation(self):
        files = [{"filename": ".github/workflows/offline.yml"}]
        client = FakeGitHubClient(files=files)
        with self.assertRaises(pub.PublishError):
            pub.publish_review(
                self.artifact, app_id=10, installation_id=20,
                key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
                client=client, now=1_700_000_000,
            )
        self.assertEqual(len(client.minted), 1)
        self.assertEqual(client.revoked, [client.minted[0][0]])

        attested = {
            **self.artifact,
            "workflow_audit": {
                "reviewed": True, "no_check_weakened": True,
                "files": [".github/workflows/offline.yml"],
            },
        }
        client2 = FakeGitHubClient(files=files)
        rec = pub.publish_review(
            attested, app_id=10, installation_id=20,
            key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
            client=client2, now=1_700_000_000,
        )
        self.assertEqual(rec["changed_workflows"], [".github/workflows/offline.yml"])
        self.assertEqual(len(client2.revoked), 2)

    def test_broader_token_permissions_or_extra_repo_fails_closed_and_revokes(self):
        client = FakeGitHubClient(returned_perms={**pub.READ_PERMISSIONS, "contents": "write"})
        with self.assertRaises(pub.PublishError):
            pub.publish_review(
                self.artifact, app_id=10, installation_id=20,
                key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
                client=client, now=1_700_000_000,
            )
        self.assertEqual(client.revoked, [client.minted[0][0]])

        client2 = FakeGitHubClient(returned_repos=[{"id": pub.REPO_ID}, {"id": 999}])
        with self.assertRaises(pub.PublishError):
            pub.publish_review(
                self.artifact, app_id=10, installation_id=20,
                key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
                client=client2, now=1_700_000_000,
            )
        self.assertEqual(client2.revoked, [client2.minted[0][0]])

    def test_failed_token_revocation_raises(self):
        client = FakeGitHubClient(revoke_status=500)
        with self.assertRaises(pub.PublishError):
            pub.publish_review(
                self.artifact, app_id=10, installation_id=20,
                key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
                client=client, now=1_700_000_000,
            )


if __name__ == "__main__":
    unittest.main()
