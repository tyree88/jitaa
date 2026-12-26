"""Unit and negative-control tests for the Reviewer App publisher boundary.

These tests verify local validation, key-path isolation, RS256 JWT signing,
HTTP client proxy/redirect/host boundaries, narrow installation token scoping,
mandatory revocation, immutable workflow tree verification, and audit logging.
They are not a substitute for live GitHub App installation and 403-scope proofs.
"""
import base64
import json
import os
from pathlib import Path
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
        [pub.OPENSSL_BIN, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"],
        stderr=subprocess.DEVNULL,
    )
    pub_pem = subprocess.check_output(
        [pub.OPENSSL_BIN, "pkey", "-pubout"], input=pem, stderr=subprocess.DEVNULL,
    )
    return pem, pub_pem


class FakeGitHubClient:
    def __init__(self, *, pr=None, pr_after=None, dev_sha=DEV, compare=None, merge_commit=None,
                 files=None, dev_tree=None, head_tree=None, comment=None, repo=None,
                 returned_perms=None, returned_repos=None, returned_selection="selected",
                 revoke_status=204, revoke_statuses=None):
        self.calls = []
        self.minted = []
        self.revoked = []
        self.repo = repo if repo is not None else {"id": pub.REPO_ID, "private": True, "owner": {"id": pub.OWNER_ID}}
        self.files = files if files is not None else [{"filename": "tools/local_ci/controller.py"}]
        self.pr = pr if pr is not None else {
            "number": 331, "state": "open", "draft": False, "mergeable": True,
            "changed_files": len(self.files),
            "user": {"id": pub.OWNER_ID},
            "base": {"ref": "dev", "sha": dev_sha, "repo": {"id": pub.REPO_ID}},
            "head": {"ref": "feat/test", "sha": HEAD, "repo": {"id": pub.REPO_ID}},
            "merge_commit_sha": MERGE,
        }
        self.pr_after = pr_after
        self._pr_reads = 0
        self.dev_ref = {"object": {"type": "commit", "sha": dev_sha}}
        self.compare = compare if compare is not None else {
            "status": "ahead",
            "base_commit": {"sha": dev_sha},
            "merge_base_commit": {"sha": dev_sha},
        }
        self.merge_commit = merge_commit if merge_commit is not None else {
            "sha": MERGE, "parents": [{"sha": dev_sha}, {"sha": HEAD}],
        }
        default_wf = [
            {"path": ".github", "mode": "040000", "type": "tree", "sha": "e" * 40},
            {"path": ".github/workflows", "mode": "040000", "type": "tree", "sha": "f" * 40},
            {"path": ".github/workflows/offline.yml", "mode": "100644", "type": "blob", "sha": "1" * 40},
        ]
        self.dev_tree = dev_tree if dev_tree is not None else {"truncated": False, "tree": default_wf}
        self.head_tree = head_tree if head_tree is not None else {"truncated": False, "tree": default_wf}
        self.comment = comment if comment is not None else {
            "id": 9001,
            "user": {"id": pub.OWNER_ID},
            "issue_url": f"{pub.API_BASE}/repos/{pub.REPO}/issues/331",
            "html_url": f"https://github.com/{pub.REPO}/pull/331#issuecomment-9001",
            "body": f"Independent review by Reviewer-Beta at exact head {HEAD}. Passed all checks.",
        }
        self.returned_perms = returned_perms
        self.returned_repos = returned_repos
        self.returned_selection = returned_selection
        self.revoke_status = revoke_status
        self.revoke_statuses = list(revoke_statuses) if revoke_statuses is not None else None
        self._seq = 0

    def request(self, method, path, *, token, body=None):
        self.calls.append((method, path, body))
        if method == "POST" and path.endswith("/access_tokens"):
            self._seq += 1
            tok = f"ghs_synthetic_tok_{self._seq}"
            # Real GitHub always includes mandatory metadata:read on repo-scoped tokens.
            perms = (self.returned_perms if self.returned_perms is not None
                     else {"metadata": "read", **body["permissions"]})
            repos = self.returned_repos if self.returned_repos is not None else [{"id": pub.REPO_ID}]
            self.minted.append((tok, body))
            return 201, {}, {
                "token": tok,
                "permissions": perms,
                "repositories": repos,
                "repository_selection": self.returned_selection,
            }
        if method == "DELETE" and path == "installation/token":
            self.revoked.append(token)
            code = self.revoke_statuses.pop(0) if self.revoke_statuses else self.revoke_status
            return code, {}, None
        if method == "POST" and path == f"repos/{pub.REPO}/statuses/{HEAD}":
            return 201, {}, {"id": 777, "context": body["context"], "state": body["state"]}
        if method == "GET":
            return 200, {}, self._get(path)
        raise AssertionError(f"Unexpected call: {method} {path}")

    def _get(self, path):
        if path == f"repos/{pub.REPO}":
            return self.repo
        if path == f"repos/{pub.REPO}/pulls/331":
            self._pr_reads += 1
            if self._pr_reads > 1 and self.pr_after is not None:
                return self.pr_after
            return self.pr
        if path == f"repos/{pub.REPO}/git/ref/heads/dev":
            return self.dev_ref
        if path.startswith(f"repos/{pub.REPO}/compare/"):
            return self.compare
        if path.startswith(f"repos/{pub.REPO}/git/commits/"):
            return self.merge_commit
        if path == f"repos/{pub.REPO}/git/trees/{DEV}?recursive=1":
            return self.dev_tree
        if path == f"repos/{pub.REPO}/git/trees/{HEAD}?recursive=1":
            return self.head_tree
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

    def test_valid_jwt_verifies_with_public_key_and_rejects_bad_clocks(self):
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
            [pub.OPENSSL_BIN, "dgst", "-sha256", "-verify", str(pub_path), "-signature", str(sig_path)],
            input=f"{h_b64}.{p_b64}".encode("ascii"), capture_output=True, check=True,
        )
        self.assertIn(b"Verified OK", verify.stdout)
        for bad_now in (float("nan"), float("inf"), 10**400, 10, 0, -5, True):
            with self.subTest(bad_now=bad_now), self.assertRaises(pub.PublishError):
                pub.build_app_jwt(12345, self.pem, now=bad_now)
        with self.assertRaises(pub.PublishError):
            pub.build_app_jwt(True, self.pem, now=1_700_000_000)

    def test_key_path_boundary_rejects_unsafe_locations_symlinks_hardlinks_fifo_and_perms(self):
        # 1. Real system temp dirs refused without patch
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
        # 4. Leaf, parent, and ancestor symlinks + '..' refused
        link = self.key_dir / "link.pem"
        link.symlink_to(self.key_file)
        with self.assertRaises(pub.PublishError):
            pub.load_private_key(f"file:{link}")
        dir_link = self.base / "linkdir"
        dir_link.symlink_to(self.key_dir)
        with self.assertRaises(pub.PublishError):
            pub.load_private_key(f"file:{dir_link / 'app.pem'}")
        with self.assertRaises(pub.PublishError):
            pub.load_private_key(f"file:{self.key_dir / '..' / 'keydir' / 'app.pem'}")
        # 5. Hardlink refused
        hard = self.key_dir / "hard.pem"
        os.link(self.key_file, hard)
        try:
            with self.assertRaises(pub.PublishError):
                pub.load_private_key(f"file:{self.key_file}")
        finally:
            hard.unlink()
        # 6. FIFO refused without hanging
        fifo = self.key_dir / "key.fifo"
        os.mkfifo(fifo, 0o600)
        with self.assertRaises(pub.PublishError):
            pub.load_private_key(f"file:{fifo}")
        # 7. Non-UTF-8 file fails with PublishError and no raw byte leakage
        bad_bytes = self.key_dir / "binary.pem"
        bad_bytes.write_bytes(b"\xff\xfeSECRET_CANARY")
        os.chmod(bad_bytes, 0o600)
        with self.assertRaises(pub.PublishError) as cm:
            pub.load_private_key(f"file:{bad_bytes}")
        self.assertIsNone(cm.exception.__cause__)
        self.assertNotIn("SECRET_CANARY", str(cm.exception))
        # 8. Loose file and parent perms refused
        os.chmod(self.key_file, 0o644)
        with self.assertRaises(pub.PublishError):
            pub.load_private_key(f"file:{self.key_file}")
        os.chmod(self.key_file, 0o600)
        os.chmod(self.key_dir, 0o755)
        with self.assertRaises(pub.PublishError):
            pub.load_private_key(f"file:{self.key_file}")
        os.chmod(self.key_dir, 0o700)
        # 9. Valid isolated 0600 file loads cleanly
        self.assertEqual(pub.load_private_key(f"file:{self.key_file}"), self.pem)

    def test_keychain_supports_base64_hex_and_raw_pem_and_rejects_bad_spec(self):
        for payload in (base64.b64encode(self.pem), self.pem.hex().encode("ascii"), self.pem):
            fake = subprocess.CompletedProcess([], 0, stdout=payload, stderr=b"")
            with patch.object(pub.subprocess, "run", return_value=fake):
                self.assertEqual(pub.load_private_key("keychain:ea-reviewer-publisher:app-key"), self.pem)
        for bad in ("keychain:bad space:acct", "keychain:onlyone", "env:RAW_KEY", "relative.pem"):
            with self.subTest(bad=bad), self.assertRaises(pub.PublishError):
                pub.load_private_key(bad)

    def test_artifact_rejects_self_review_spoofing_non_pass_and_blocking(self):
        cases = [
            {"reviewer": "author-alpha"},
            {"reviewer": "a"},
            {"reviewer": "Author-Alpha\u200b"},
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
                self.assertEqual(client.minted, [])

    def test_publish_uses_separate_read_and_statuses_write_tokens_and_revokes_both(self):
        client = FakeGitHubClient()
        record = pub.publish_review(
            self.artifact, app_id=10, installation_id=20,
            key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
            client=client, now=1_700_000_000,
        )
        self.assertEqual(record["state"], "success")
        self.assertEqual(record["status_id"], 777)
        self.assertTrue(record["token_revoked"])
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

    def test_refuses_stale_diverged_identical_draft_moved_head_and_bad_comment(self):
        base_pr = {
            "number": 331, "state": "open", "draft": False, "mergeable": True,
            "changed_files": 1, "user": {"id": pub.OWNER_ID},
            "base": {"ref": "dev", "sha": DEV, "repo": {"id": pub.REPO_ID}},
            "head": {"ref": "f", "sha": HEAD, "repo": {"id": pub.REPO_ID}},
            "merge_commit_sha": MERGE,
        }
        good_comment = {
            "id": 9001, "user": {"id": pub.OWNER_ID},
            "issue_url": f"{pub.API_BASE}/repos/{pub.REPO}/issues/331",
            "html_url": f"https://github.com/{pub.REPO}/pull/331#issuecomment-9001",
            "body": f"Reviewed by Reviewer-Beta at {HEAD}.",
        }
        scenarios = [
            ("draft_pr", {"pr": {**base_pr, "draft": True}}),
            ("unmergeable_pr", {"pr": {**base_pr, "mergeable": False}}),
            ("stale_base", {"dev_sha": OLD, "pr": base_pr}),
            ("diverged_compare", {"compare": {"status": "diverged", "base_commit": {"sha": DEV}, "merge_base_commit": {"sha": OLD}}}),
            ("identical_compare", {"compare": {"status": "identical", "base_commit": {"sha": DEV}, "merge_base_commit": {"sha": DEV}}}),
            ("wrong_merge_parents", {"merge_commit": {"sha": MERGE, "parents": [{"sha": OLD}, {"sha": HEAD}]}}),
            ("head_moved_during_files", {"pr_after": {**base_pr, "head": {**base_pr["head"], "sha": OLD}}}),
            ("changed_files_3000_truncation", {"pr": {**base_pr, "changed_files": 3000}}),
            ("changed_files_mismatch", {"pr": {**base_pr, "changed_files": 2}}),
            ("tree_truncated", {"head_tree": {"truncated": True, "tree": []}}),
            ("comment_wrong_author", {"comment": {**good_comment, "user": {"id": 999}}}),
            ("comment_wrong_id", {"comment": {**good_comment, "id": 9002}}),
            ("comment_missing_sha", {"comment": {**good_comment, "body": "Reviewed by Reviewer-Beta."}}),
            ("comment_says_blocked_multiline", {"comment": {**good_comment, "body": f"Reviewer-Beta {HEAD}\nagent-review\nnot set"}}),
            ("comment_says_verdict_blocked", {"comment": {**good_comment, "body": f"Reviewer-Beta {HEAD} Verdict: Blocked"}}),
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
                self.assertEqual(len(client.minted), 1)
                self.assertEqual(client.revoked, [client.minted[0][0]])
                self.assertFalse(any(m == "POST" and "/statuses/" in p for m, p, _ in client.calls))

    def test_workflow_change_caught_via_files_rename_or_immutable_git_tree(self):
        # Realistic recursive tree includes rolling directory tree SHA alongside changed blob
        head_tree = {"truncated": False, "tree": [
            {"path": ".github", "mode": "040000", "type": "tree", "sha": "c" * 40},
            {"path": ".github/workflows", "mode": "040000", "type": "tree", "sha": "9" * 40},
            {"path": ".github/workflows/offline.yml", "mode": "100644", "type": "blob", "sha": "2" * 40},
        ]}
        # 1. Caught via immutable git tree even if pulls/files omitted it
        client = FakeGitHubClient(head_tree=head_tree)
        with self.assertRaises(pub.PublishError):
            pub.publish_review(
                self.artifact, app_id=10, installation_id=20,
                key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
                client=client, now=1_700_000_000,
            )
        # 2. Symlink replacing .github/workflows itself (type=blob, mode=120000) is caught
        sym_tree = {"truncated": False, "tree": [
            {"path": ".github/workflows", "mode": "120000", "type": "blob", "sha": "3" * 40},
        ]}
        client_sym = FakeGitHubClient(head_tree=sym_tree)
        with self.assertRaises(pub.PublishError):
            pub.publish_review(
                self.artifact, app_id=10, installation_id=20,
                key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
                client=client_sym, now=1_700_000_000,
            )
        # 3. Caught via renamed previous_filename
        renamed = [{"filename": "docs/moved.yml", "previous_filename": ".github/workflows/old.yml"}]
        client_ren = FakeGitHubClient(files=renamed)
        with self.assertRaises(pub.PublishError):
            pub.publish_review(
                self.artifact, app_id=10, installation_id=20,
                key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
                client=client_ren, now=1_700_000_000,
            )
        # 4. Passes with exact attestation despite rolling .github/workflows tree SHA
        attested = {
            **self.artifact,
            "workflow_audit": {
                "reviewed": True, "no_check_weakened": True,
                "files": [".github/workflows/offline.yml"],
            },
        }
        client2 = FakeGitHubClient(files=[{"filename": ".github/workflows/offline.yml"}], head_tree=head_tree)
        rec = pub.publish_review(
            attested, app_id=10, installation_id=20,
            key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
            client=client2, now=1_700_000_000,
        )
        self.assertEqual(rec["changed_workflows"], [".github/workflows/offline.yml"])

    def test_broader_scope_wrong_selection_and_post_write_revocation_audit(self):
        # Broader permissions + dual revocation error preserves primary cause
        client = FakeGitHubClient(
            returned_perms={**pub.READ_PERMISSIONS, "contents": "write"},
            revoke_status=500,
        )
        with self.assertRaises(pub.PublishError) as cm:
            pub.publish_review(
                self.artifact, app_id=10, installation_id=20,
                key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
                client=client, now=1_700_000_000,
            )
        self.assertIn("permissions", str(cm.exception))
        self.assertIn("revocation", str(cm.exception))

        # Wrong repository_selection refused and revoked
        client2 = FakeGitHubClient(returned_selection="all")
        with self.assertRaises(pub.PublishError):
            pub.publish_review(
                self.artifact, app_id=10, installation_id=20,
                key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
                client=client2, now=1_700_000_000,
            )
        self.assertEqual(client2.revoked, [client2.minted[0][0]])

        # Post-write revocation failure STILL records audit entry with token_revoked=False
        client3 = FakeGitHubClient(revoke_statuses=[204, 500])
        with self.assertRaises(pub.PublishError):
            pub.publish_review(
                self.artifact, app_id=10, installation_id=20,
                key_spec=f"file:{self.key_file}", state_dir=self.state_dir,
                client=client3, now=1_700_000_000,
            )
        lines = [json.loads(l) for l in (self.state_dir / "audit.jsonl").read_text().splitlines()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["status_id"], 777)
        self.assertFalse(lines[0]["token_revoked"])

    def test_github_client_refuses_redirects_proxies_and_foreign_hosts_and_paginates(self):
        with self.assertRaises(pub.PublishError):
            pub.GitHubClient("http://api.github.com")
        client = pub.GitHubClient()
        with self.assertRaises(pub.PublishError):
            client.request("GET", "https://evil.example/repos/x", token="t")

        # Redirect handler always raises PublishError
        handler = pub._NoRedirectHandler()
        with self.assertRaises(pub.PublishError):
            handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example")

        # Multi-page pagination + foreign pagination host refusal
        responses = [
            (200, {"Link": '<https://api.github.com/repos/tyree88/ephemeral-agents/pulls/331/files?page=2>; rel="next"'}, [{"filename": "a"}]),
            (200, {}, [{"filename": "b"}]),
        ]
        with patch.object(client, "request", side_effect=responses):
            self.assertEqual(client.get_pages("repos/tyree88/ephemeral-agents/pulls/331/files", token="t"),
                             [{"filename": "a"}, {"filename": "b"}])
        with patch.object(client, "request", return_value=(200, {"Link": '<https://evil.example/next>; rel="next"'}, [])):
            with self.assertRaises(pub.PublishError):
                client.get_pages("repos/tyree88/ephemeral-agents/pulls/331/files", token="t")

    def test_github_client_http_error_never_leaks_bearer_token(self):
        import io
        import urllib.error

        secret = "ghs_CANARY_SECRET_TOKEN_1234567890"

        class HttpErrorOpener:
            def open(self, req, timeout=None):
                assert req.get_header("Authorization") == f"Bearer {secret}"
                raise urllib.error.HTTPError(
                    req.full_url, 403, f"Forbidden for {secret}",
                    {"X-Auth-Echo": secret},
                    io.BytesIO(f'{{"message":"bad token {secret}"}}'.encode("utf-8")),
                )

        client = pub.GitHubClient(opener=HttpErrorOpener())
        with self.assertRaises(pub.PublishError) as cm:
            client.request("GET", "repos/tyree88/ephemeral-agents", token=secret)
        self.assertIsNone(cm.exception.__cause__)
        self.assertTrue(cm.exception.__suppress_context__)
        self.assertNotIn(secret, str(cm.exception))
        self.assertIn("HTTP 403", str(cm.exception))

        class UrlErrorOpener:
            def open(self, req, timeout=None):
                assert req.get_header("Authorization") == f"Bearer {secret}"
                raise urllib.error.URLError(f"proxy error carrying {secret}")

        client2 = pub.GitHubClient(opener=UrlErrorOpener())
        with self.assertRaises(pub.PublishError) as cm2:
            client2.request("GET", "repos/tyree88/ephemeral-agents", token=secret)
        self.assertIsNone(cm2.exception.__cause__)
        self.assertTrue(cm2.exception.__suppress_context__)
        self.assertNotIn(secret, str(cm2.exception))

    def test_tls_context_enforces_verification_and_uses_system_ca_fallback_when_default_missing(self):
        import ssl

        ctx = pub._build_tls_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

        fake_missing = ssl.DefaultVerifyPaths(None, None, "SSL_CERT_FILE", "/nonexistent/cert.pem", "SSL_CERT_DIR", "/nonexistent/certs")
        with patch.object(ssl, "get_default_verify_paths", return_value=fake_missing), \
             patch.object(ssl, "create_default_context", wraps=ssl.create_default_context) as spy:
            if os.path.isfile("/etc/ssl/cert.pem"):
                ctx_fb = pub._build_tls_context()
                self.assertEqual(ctx_fb.verify_mode, ssl.CERT_REQUIRED)
                self.assertTrue(ctx_fb.check_hostname)
                spy.assert_called_once_with(cafile="/etc/ssl/cert.pem")

        bad_ca = self.base / "corrupt-ca.pem"
        bad_ca.write_text("NOT A VALID PEM CA BUNDLE\n", encoding="utf-8")
        with patch.object(ssl, "get_default_verify_paths", return_value=fake_missing):
            with self.assertRaises(ssl.SSLError):
                pub._build_tls_context(ca_fallbacks=(str(bad_ca),))


if __name__ == "__main__":
    unittest.main()
