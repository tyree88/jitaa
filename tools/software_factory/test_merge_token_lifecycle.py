"""Fake-credential, fake-API unit and negative-control tests for U9 ephemeral merge tokens.

Uses ONLY synthetic ephemeral RSA-2048 keys generated in memory / throwaway temp dirs
and fake in-process GitHub APIs. Zero real credentials, zero Keychain access, zero
live GitHub API calls. Does NOT constitute live platform proof (`U9-H1`, `U9-H2`, Step 0).
"""
import base64
import copy
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

import merge_coordinator as mc
import merge_token_lifecycle as mtl
import test_merge_coordinator as tmc

NOW = 1_700_000_000
EXP_OK = datetime.fromtimestamp(NOW + 3600, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
MERGE_APP_ID = 88801
REVIEWER_APP_ID = 77701
INSTALL_ID = 55501


def _make_synthetic_rsa_key():
    pem = subprocess.check_output(
        [mtl.OPENSSL_BIN, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"],
        stderr=subprocess.DEVNULL,
    )
    pub_pem = subprocess.check_output(
        [mtl.OPENSSL_BIN, "pkey", "-pubout"], input=pem, stderr=subprocess.DEVNULL,
    )
    return pem, pub_pem


class FakeAppApiHarness:
    """In-process fake GitHub App + Repo REST API verifying two-phase token lifecycle."""

    def __init__(self, *, returned_perms=None, returned_perms_by_phase=None,
                 returned_repos=None, returned_selection="selected",
                 returned_expires_at=EXP_OK, mint_status=201, revoke_statuses=None,
                 stateless_token=False, returned_token_override=None,
                 merge_client_kwargs=None, on_phase1_read=None):
        self.events = []
        self.mint_requests = []
        self.revocations = []
        self.returned_perms = returned_perms
        self.returned_perms_by_phase = returned_perms_by_phase
        self.returned_repos = returned_repos
        self.returned_selection = returned_selection
        self.returned_expires_at = returned_expires_at
        self.mint_status = mint_status
        self.revoke_statuses = list(revoke_statuses) if revoke_statuses is not None else [204, 204]
        self.stateless_token = stateless_token
        self.returned_token_override = returned_token_override
        self.merge_client = tmc.FakeMergeClient(**(merge_client_kwargs or {}))
        self.on_phase1_read = on_phase1_read
        self._seq = 0
        self._tokens = {}  # token -> {"phase": "read"|"write", "revoked": bool}

    def client_factory(self, bearer_token):
        return _HarnessBoundClient(self, bearer_token)

    def handle_request(self, bearer_token, method, path, body=None):
        if method == "POST" and path == f"app/installations/{INSTALL_ID}/access_tokens":
            self._seq += 1
            phase = "write" if (body or {}).get("permissions", {}).get("contents") == "write" else "read"
            self.mint_requests.append({"seq": self._seq, "phase": phase, "body": copy.deepcopy(body), "jwt": bearer_token})
            self.events.append(("mint", phase))
            if self.mint_status != 201:
                return self.mint_status, {}, {"message": "mint denied"}
            if self.returned_token_override is not None:
                tok = self.returned_token_override
            elif self.stateless_token:
                pad = "A" * 440
                tok = f"ghs_{MERGE_APP_ID}_eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ7c2VxfSJ9.{pad}{self._seq}"
            else:
                tok = f"ghs_synthetic_merge_{phase}_{self._seq}"
            if self.returned_perms_by_phase is not None and phase in self.returned_perms_by_phase:
                perms = self.returned_perms_by_phase[phase]
            elif self.returned_perms is not None:
                perms = self.returned_perms
            else:
                perms = dict(body["permissions"])
            repos = self.returned_repos if self.returned_repos is not None else [{"id": mtl.REPO_ID, "full_name": mtl.REPO}]
            self._tokens[tok] = {"phase": phase, "revoked": False}
            return 201, {}, {
                "token": tok,
                "expires_at": self.returned_expires_at,
                "permissions": perms,
                "repository_selection": self.returned_selection,
                "repositories": repos,
            }

        if method == "DELETE" and path == "installation/token":
            info = self._tokens.get(bearer_token)
            assert info is not None, "DELETE /installation/token called with unknown token"
            next_status = self.revoke_statuses.pop(0) if self.revoke_statuses else 204
            self.events.append(("revoke", info["phase"], next_status))
            if isinstance(next_status, BaseException):
                raise next_status
            if next_status == 204:
                info["revoked"] = True
            self.revocations.append({"token": bearer_token, "phase": info["phase"], "status": next_status})
            return next_status, {}, None

        # Enforce token must not be revoked & Phase 1 read token can never PUT /merge
        info = self._tokens.get(bearer_token)
        assert info is not None, f"API call {method} {path} used non-installation token"
        assert not info["revoked"], f"API call {method} {path} used an already-revoked token"
        if method == "PUT":
            assert info["phase"] == "write", "Phase 1 read-only token attempted PUT /merge"
            self.events.append(("put_merge", info["phase"]))
        if info["phase"] == "read" and self.on_phase1_read is not None:
            self.on_phase1_read(path)
        return self.merge_client.request(method, path, body=body)


class _HarnessBoundClient:
    def __init__(self, harness, token):
        self._harness = harness
        self._token = token

    def request(self, method, path, *, body=None):
        return self._harness.handle_request(self._token, method, path, body=body)

    def get_json(self, path):
        _, _, data = self.request("GET", path)
        return data

    def get_pages(self, path, *, items_key=None):
        info = self._harness._tokens.get(self._token)
        assert info is not None and not info["revoked"]
        if info["phase"] == "read" and self._harness.on_phase1_read is not None:
            self._harness.on_phase1_read(path)
        return self._harness.merge_client.get_pages(path, items_key=items_key)


class MergeTokenLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pem, cls.pub_pem = _make_synthetic_rsa_key()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ea-u9-test-")
        self.base = Path(self._tmp.name).resolve()
        self.addCleanup(self._tmp.cleanup)
        self.state = self.base / "state"
        self.state.mkdir(mode=0o700)

    def _provider(self, harness, **overrides):
        kw = {
            "app_id": MERGE_APP_ID,
            "installation_id": INSTALL_ID,
            "pem_bytes": self.pem,
            "reviewer_app_id": REVIEWER_APP_ID,
            "client_factory": harness.client_factory,
            **overrides,
        }
        return mtl.GitHubAppMergeTokenProvider(**kw)

    def _assert_fenced(self, state_dir, *, label):
        h_next = FakeAppApiHarness()
        with self.assertRaisesRegex(mc.MergeRefusedError, "Unreconciled uncertain", msg=label):
            mc.coordinate_merge(
                pr_number=337, head_sha="e" * 40, execute=False,
                token_provider=self._provider(h_next), state_dir=state_dir,
                now=NOW + 10, **tmc.PINNED,
            )
        self.assertEqual(h_next.mint_requests, [], msg=label)
        self.assertEqual(h_next.merge_client.calls, [], msg=label)

    def test_jwt_rs256_verifies_with_synthetic_pubkey_and_rejects_bad_app_id_and_clocks(self):
        jwt_str = mtl.build_app_jwt(MERGE_APP_ID, self.pem, now=NOW)
        h_b64, p_b64, s_b64 = jwt_str.split(".")
        header = json.loads(base64.urlsafe_b64decode(h_b64 + "=="))
        payload = json.loads(base64.urlsafe_b64decode(p_b64 + "=="))
        self.assertEqual(header, {"alg": "RS256", "typ": "JWT"})
        self.assertEqual(payload, {"iat": NOW - 30, "exp": NOW + 60, "iss": str(MERGE_APP_ID)})

        sig = base64.urlsafe_b64decode(s_b64 + "=" * (-len(s_b64) % 4))
        pub_path = self.base / "pub.pem"
        sig_path = self.base / "sig.bin"
        pub_path.write_bytes(self.pub_pem)
        sig_path.write_bytes(sig)
        verify = subprocess.run(
            [mtl.OPENSSL_BIN, "dgst", "-sha256", "-verify", str(pub_path), "-signature", str(sig_path)],
            input=f"{h_b64}.{p_b64}".encode("ascii"), capture_output=True, check=False,
        )
        self.assertEqual(verify.returncode, 0, msg=verify.stderr.decode("utf-8", "replace"))

        for bad_app in (0, -1, True, mtl.OWNER_ID, "88801"):
            with self.assertRaises(mtl.TokenLifecycleError):
                mtl.build_app_jwt(bad_app, self.pem, now=NOW)
        for bad_now in (True, False, float("nan"), float("inf"), 10, -5, 10**400, "now"):
            with self.assertRaises(mtl.TokenLifecycleError):
                mtl.build_app_jwt(MERGE_APP_ID, self.pem, now=bad_now)
        with self.assertRaises(mtl.TokenLifecycleError):
            mtl.build_app_jwt(MERGE_APP_ID, b"", now=NOW)
        with self.assertRaises(mtl.TokenLifecycleError):
            mtl.build_app_jwt(MERGE_APP_ID, b"x" * (mtl.MAX_PEM_BYTES + 1), now=NOW)

    def test_key_path_boundary_and_keychain_spec_negative_controls(self):
        # 1. Temp directory, relative, '..', symlink, git repo, hardlink, FIFO, permissive perms rejected
        key_dir = self.base / "priv"
        key_dir.mkdir(mode=0o700)
        key_file = key_dir / "merge.pem"
        key_file.write_bytes(self.pem)
        os.chmod(key_file, 0o600)

        # Unpatched: inside system temp dir MUST be rejected
        with self.assertRaisesRegex(mtl.TokenLifecycleError, "forbidden temporary"):
            mtl.load_merge_private_key(f"file:{key_file}")

        for bad_spec in ("", "env:EA_MERGE_TOKEN", "file:relative.pem", f"file:{key_dir}/../priv/merge.pem",
                         "file:/Users/bad\x00key.pem",
                         "keychain:onlyone", "keychain:bad;cmd:acct", "keychain:a:b:c"):
            with self.assertRaises(mtl.TokenLifecycleError):
                mtl.load_merge_private_key(bad_spec)

        # Patch ONLY temp-dir check for isolated synthetic file-boundary checks below:
        with patch.object(mtl, "FORBIDDEN_KEY_ROOTS", ()), patch.object(tempfile, "gettempdir", return_value="/nonexistent-tmp"):
            # Positive load with strict 0700 dir & 0600 file
            loaded = mtl.load_merge_private_key(f"file:{key_file}")
            self.assertEqual(loaded, self.pem)

            # Shared state dir rejected via extra_forbidden_roots
            with self.assertRaisesRegex(mtl.TokenLifecycleError, "forbidden"):
                mtl.load_merge_private_key(f"file:{key_file}", extra_forbidden_roots=(key_dir,))

            # Inside a git repo rejected
            git_dir = self.base / "fake-repo"
            (git_dir / ".git").mkdir(parents=True)
            repo_key_dir = git_dir / "sec"
            repo_key_dir.mkdir(mode=0o700)
            repo_key = repo_key_dir / "k.pem"
            repo_key.write_bytes(self.pem)
            os.chmod(repo_key, 0o600)
            with self.assertRaisesRegex(mtl.TokenLifecycleError, "git repository"):
                mtl.load_merge_private_key(f"file:{repo_key}")

            # Broken .git symlink inside ancestor dir MUST also be rejected (U9-NB3)
            broken_git = self.base / "broken-git-repo"
            broken_git.mkdir(mode=0o700)
            (broken_git / ".git").symlink_to(self.base / "nonexistent-git-dir")
            bg_dir = broken_git / "sec"
            bg_dir.mkdir(mode=0o700)
            bg_key = bg_dir / "k.pem"
            bg_key.write_bytes(self.pem)
            os.chmod(bg_key, 0o600)
            with self.assertRaisesRegex(mtl.TokenLifecycleError, "git repository"):
                mtl.load_merge_private_key(f"file:{bg_key}")

            # Symlink leaf rejected
            sym = key_dir / "sym.pem"
            sym.symlink_to(key_file)
            with self.assertRaisesRegex(mtl.TokenLifecycleError, "symlink"):
                mtl.load_merge_private_key(f"file:{sym}")
            sym.unlink()

            # Hardlink rejected
            hl = key_dir / "hl.pem"
            os.link(key_file, hl)
            with self.assertRaisesRegex(mtl.TokenLifecycleError, "hard links"):
                mtl.load_merge_private_key(f"file:{key_file}")
            hl.unlink()

            # FIFO rejected
            fifo = key_dir / "fifo.pem"
            os.mkfifo(fifo, 0o600)
            with self.assertRaisesRegex(mtl.TokenLifecycleError, "regular file"):
                mtl.load_merge_private_key(f"file:{fifo}")
            fifo.unlink()

            # Permissive file mode (0644) and parent dir mode (0755) rejected
            os.chmod(key_file, 0o644)
            with self.assertRaisesRegex(mtl.TokenLifecycleError, "private"):
                mtl.load_merge_private_key(f"file:{key_file}")
            os.chmod(key_file, 0o600)
            os.chmod(key_dir, 0o755)
            with self.assertRaisesRegex(mtl.TokenLifecycleError, "private"):
                mtl.load_merge_private_key(f"file:{key_file}")
            os.chmod(key_dir, 0o700)

        # 2. Mocked keychain decoding (raw PEM, hex PEM, base64 PEM) — zero real Keychain calls
        for encoded in (self.pem, self.pem.hex().encode("ascii"), base64.b64encode(self.pem)):
            fake_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout=encoded, stderr=b"")
            with patch.object(subprocess, "run", return_value=fake_proc):
                self.assertEqual(mtl.load_merge_private_key("keychain:ea-merge-test:app-key"), self.pem)

    def test_installation_token_scope_ttl_syntax_and_over_scope_revocation_controls(self):
        # 1. Distinct mandatory reviewer_app_id check against merge app_id and OWNER_ID
        h = FakeAppApiHarness()
        with self.assertRaisesRegex(mtl.TokenLifecycleError, "distinct"):
            self._provider(h, app_id=REVIEWER_APP_ID, reviewer_app_id=REVIEWER_APP_ID)
        with self.assertRaisesRegex(mtl.TokenLifecycleError, "Reviewer App ID"):
            self._provider(h, reviewer_app_id=None)
        with self.assertRaisesRegex(mtl.TokenLifecycleError, "Reviewer App ID"):
            self._provider(h, reviewer_app_id=mtl.OWNER_ID)
        with self.assertRaisesRegex(mtl.TokenLifecycleError, "non-owner"):
            self._provider(h, app_id=mtl.OWNER_ID)

        # 2. Stateless 2026 ghs_<APP_ID>_<JWT> token (~520 chars) succeeds & revokes cleanly
        h_stateless = FakeAppApiHarness(stateless_token=True)
        rev = {}
        with self._provider(h_stateless).write_client(now=NOW, revocation_state=rev) as wc:
            self.assertGreater(len(wc._token), 450)
        self.assertTrue(rev["revoked"])
        self.assertEqual(len(h_stateless.revocations), 1)

        # 3. Over-scoped perms, wrong selection, multi-repo, wrong repo, expired/excessive TTL ALL fail AND still revoke!
        bad_responses = [
            ("pr-write-overscope", {"returned_perms": {"metadata": "read", "contents": "write", "pull_requests": "write"}}),
            ("statuses-write-overscope", {"returned_perms": {"metadata": "read", "contents": "write", "pull_requests": "read", "statuses": "write"}}),
            ("workflows-write-overscope", {"returned_perms": {"metadata": "read", "contents": "write", "pull_requests": "read", "workflows": "write"}}),
            ("admin-overscope", {"returned_perms": {"metadata": "read", "contents": "write", "pull_requests": "read", "administration": "write"}}),
            ("all-repos-selection", {"returned_selection": "all"}),
            ("multi-repo", {"returned_repos": [{"id": mtl.REPO_ID}, {"id": 999}]}),
            ("wrong-repo", {"returned_repos": [{"id": 999}]}),
            ("wrong-repo-full-name", {"returned_repos": [{"id": mtl.REPO_ID, "full_name": "other/repo"}]}),
            ("bool-repo-id", {"returned_repos": [{"id": True}]}),
            ("expired-ttl", {"returned_expires_at": datetime.fromtimestamp(NOW - 1, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}),
            ("excessive-ttl", {"returned_expires_at": datetime.fromtimestamp(NOW + 7200, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}),
            ("malformed-ttl", {"returned_expires_at": "not-a-timestamp"}),
        ]
        for label, kw in bad_responses:
            h_bad = FakeAppApiHarness(**kw)
            rev_bad = {}
            with self.assertRaises(mtl.TokenLifecycleError, msg=label):
                with self._provider(h_bad).write_client(now=NOW, revocation_state=rev_bad):
                    self.fail(f"Over-scoped token unexpectedly yielded for {label}")
            # Over-scoped token MUST still be revoked immediately in finally!
            self.assertEqual(len(h_bad.revocations), 1, msg=label)
            self.assertTrue(rev_bad["revoked"], msg=label)

        # 4. Malformed token syntax (CR/LF, spaces, non-ASCII, >2048 chars) refused without echoing token
        for bad_tok in ("ghs_abc\n", "ghs_abc def", "ghs_abc\u2603", "g" * (mtl.MAX_TOKEN_CHARS + 1)):
            h_tok = FakeAppApiHarness(returned_token_override=bad_tok)
            with self.assertRaises(mtl.TokenLifecycleError) as ctx:
                with self._provider(h_tok).write_client(now=NOW):
                    self.fail("Malformed token unexpectedly yielded")
            self.assertNotIn(bad_tok, str(ctx.exception))

    def test_two_phase_coordinate_merge_success_dry_run_and_zero_write_token_on_early_abort(self):
        # 1. Full two-phase execute: Phase 1 mint -> verify -> Phase 1 revoke -> Phase 2 mint -> PUT -> Phase 2 revoke -> 'merged'
        h_ok = FakeAppApiHarness(stateless_token=True)
        res = mc.coordinate_merge(
            pr_number=336, head_sha=tmc.HEAD, execute=True,
            token_provider=self._provider(h_ok), state_dir=self.state,
            now=NOW, **tmc.PINNED,
        )
        self.assertEqual(res["state"], "merged")
        self.assertEqual(res["merged_sha"], tmc.LANDED)
        self.assertTrue(res["read_token_revoked"])
        self.assertTrue(res["write_token_revoked"])
        # Verify strict phase ordering: read mint -> read revoke -> write mint -> put_merge -> write revoke
        self.assertEqual(
            h_ok.events,
            [("mint", "read"), ("revoke", "read", 204), ("mint", "write"), ("put_merge", "write"), ("revoke", "write", 204)],
        )
        self.assertEqual(h_ok.mint_requests[0]["body"], {"repository_ids": [mtl.REPO_ID], "permissions": mtl.MERGE_READ_PERMISSIONS})
        self.assertEqual(h_ok.mint_requests[1]["body"], {"repository_ids": [mtl.REPO_ID], "permissions": mtl.MERGE_WRITE_PERMISSIONS})
        # Zero tokens, JWTs, or PEM bytes persisted to merges.jsonl
        raw_log = (self.state / "merges.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("ghs_", raw_log)
        self.assertNotIn("BEGIN ", raw_log)
        for mr in h_ok.mint_requests:
            self.assertNotIn(mr["jwt"], raw_log)

        # 2. --dry-run (execute=False): mints & revokes ONLY Phase 1 read token; zero write tokens, zero PUTs
        sdir_dry = self.base / "dry"
        sdir_dry.mkdir(mode=0o700)
        h_dry = FakeAppApiHarness()
        res_dry = mc.coordinate_merge(
            pr_number=336, head_sha=tmc.HEAD, execute=False,
            token_provider=self._provider(h_dry), state_dir=sdir_dry,
            now=NOW, **tmc.PINNED,
        )
        self.assertEqual(res_dry["state"], "dry-run-eligible")
        self.assertTrue(res_dry["read_token_revoked"])
        self.assertFalse(res_dry["write_token_minted"])
        self.assertEqual(h_dry.events, [("mint", "read"), ("revoke", "read", 204)])

        # 3. Pre-existing STOP halts BEFORE minting any token (0 read, 0 write)
        sdir_stop0 = self.base / "stop-before"
        sdir_stop0.mkdir(mode=0o700)
        (sdir_stop0 / "STOP").write_text("stop\n", encoding="utf-8")
        h_stop0 = FakeAppApiHarness()
        with self.assertRaisesRegex(mc.MergeRefusedError, "kill switch"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h_stop0), state_dir=sdir_stop0,
                now=NOW, **tmc.PINNED,
            )
        self.assertEqual(h_stop0.mint_requests, [])

        # 4. Failed Phase 1 verification (stale dev base) revokes read token and mints ZERO write tokens
        sdir_fail1 = self.base / "fail-phase1"
        sdir_fail1.mkdir(mode=0o700)
        h_fail1 = FakeAppApiHarness(merge_client_kwargs={"compare": {"status": "behind", "base_commit": {"sha": tmc.DEV}, "merge_base_commit": {"sha": "0" * 40}}})
        with self.assertRaisesRegex(mc.MergeRefusedError, "strictly ahead"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h_fail1), state_dir=sdir_fail1,
                now=NOW, **tmc.PINNED,
            )
        self.assertEqual(h_fail1.events, [("mint", "read"), ("revoke", "read", 204)])

        # 5. STOP appearing during Phase 1 revokes read token and mints ZERO write tokens
        sdir_stop1 = self.base / "stop-phase1"
        sdir_stop1.mkdir(mode=0o700)
        h_stop1 = FakeAppApiHarness(
            on_phase1_read=lambda p: (sdir_stop1 / "STOP").write_text("mid\n") if "/statuses" in p else None,
        )
        with self.assertRaisesRegex(mc.MergeRefusedError, "kill switch"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h_stop1), state_dir=sdir_stop1,
                now=NOW, **tmc.PINNED,
            )
        self.assertEqual(h_stop1.events, [("mint", "read"), ("revoke", "read", 204)])

        # 6. Phase 1 read-token revocation failure (500) blocks Phase 2 (ZERO write tokens minted)
        sdir_rrev = self.base / "read-revoke-fail"
        sdir_rrev.mkdir(mode=0o700)
        h_rrev = FakeAppApiHarness(revoke_statuses=[500, 204])
        with self.assertRaisesRegex(mc.MergeRefusedError, "revoke"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h_rrev), state_dir=sdir_rrev,
                now=NOW, **tmc.PINNED,
            )
        self.assertEqual(h_rrev.events, [("mint", "read"), ("revoke", "read", 500)])

    def test_write_token_revocation_failure_and_interruption_fence_uncertain_preserving_landed_sha(self):
        # 1. PUT returns 200 (LANDED) + Phase 2 revoke returns 500 -> fences 'uncertain' AND preserves merged_sha=LANDED!
        sdir1 = self.base / "rev-fail-200"
        sdir1.mkdir(mode=0o700)
        h1 = FakeAppApiHarness(revoke_statuses=[204, 500])
        with self.assertRaisesRegex(mc.MergeRefusedError, "revocation failed"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h1), state_dir=sdir1,
                now=NOW, **tmc.PINNED,
            )
        rows1 = [json.loads(line) for line in (sdir1 / "merges.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual([r["state"] for r in rows1], ["merging", "uncertain"])
        self.assertEqual(rows1[-1]["merged_sha"], tmc.LANDED)
        self.assertFalse(rows1[-1]["write_token_revoked"])
        self.assertEqual(rows1[-1]["error_class"], "write_token_revocation_failed")
        self._assert_fenced(sdir1, label="rev-fail-200")

        # 2. Corroborated benign 409 + Phase 2 revoke 500 -> fences 'uncertain' (NOT non-fencing merge-error!)
        sdir2 = self.base / "rev-fail-409"
        sdir2.mkdir(mode=0o700)
        pr_head_post = copy.deepcopy(tmc.FakeMergeClient().pr)
        pr_head_post["head"]["sha"] = "e" * 40
        h2 = FakeAppApiHarness(
            revoke_statuses=[204, 500],
            merge_client_kwargs={
                "merge_response": (409, {}, {"message": "Head branch was modified. Review and try the merge again."}),
                "pr_post": pr_head_post,
            },
        )
        with self.assertRaisesRegex(mc.MergeRefusedError, "revocation failed"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h2), state_dir=sdir2,
                now=NOW, **tmc.PINNED,
            )
        rows2 = [json.loads(line) for line in (sdir2 / "merges.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual([r["state"] for r in rows2], ["merging", "uncertain"])
        self.assertFalse(rows2[-1]["write_token_revoked"])
        self._assert_fenced(sdir2, label="rev-fail-409")

        # 3. Corroborated benign 409 + Phase 2 revoke 204 -> records 'merge-error' with write_token_revoked=True
        sdir2b = self.base / "rev-ok-409"
        sdir2b.mkdir(mode=0o700)
        h2b = FakeAppApiHarness(
            revoke_statuses=[204, 204],
            merge_client_kwargs={
                "merge_response": (409, {}, {"message": "Head branch was modified. Review and try the merge again."}),
                "pr_post": pr_head_post,
            },
        )
        with self.assertRaisesRegex(mc.MergeRefusedError, "head_sha_mismatch"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h2b), state_dir=sdir2b,
                now=NOW, **tmc.PINNED,
            )
        rows2b = [json.loads(line) for line in (sdir2b / "merges.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual([r["state"] for r in rows2b], ["merging", "merge-error"])
        self.assertTrue(rows2b[-1]["write_token_revoked"])

        # 4. Pre-PUT abort (dev advanced) + Phase 2 revoke 500 -> fences 'uncertain' (live write token!)
        sdir3 = self.base / "rev-fail-preput"
        sdir3.mkdir(mode=0o700)
        h3 = FakeAppApiHarness(revoke_statuses=[204, 500], merge_client_kwargs={"final_dev_sha": "9" * 40})
        with self.assertRaisesRegex(mc.MergeRefusedError, "revocation failed"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h3), state_dir=sdir3,
                now=NOW, **tmc.PINNED,
            )
        rows3 = [json.loads(line) for line in (sdir3 / "merges.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual([r["state"] for r in rows3], ["uncertain"])
        self.assertFalse(rows3[-1]["write_token_revoked"])
        self._assert_fenced(sdir3, label="rev-fail-preput")

        # 5. Over-scoped Phase 2 write token + revoke 500 -> fences 'uncertain' with 0 PUTs!
        sdir4 = self.base / "rev-fail-overscope"
        sdir4.mkdir(mode=0o700)
        h4 = FakeAppApiHarness(
            revoke_statuses=[204, 500],
            returned_perms_by_phase={"write": {"metadata": "read", "contents": "write", "pull_requests": "write"}},
        )
        with self.assertRaisesRegex(mc.MergeRefusedError, "revocation failed"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h4), state_dir=sdir4,
                now=NOW, **tmc.PINNED,
            )
        self.assertFalse(any(m == "PUT" for m, _, _ in h4.merge_client.calls))
        self._assert_fenced(sdir4, label="rev-fail-overscope")

        # 5b. Over-scoped Phase 1 token (could hold write!) + revoke 500 -> fences 'uncertain' with 0 write tokens!
        sdir4b = self.base / "rev-fail-phase1-overscope"
        sdir4b.mkdir(mode=0o700)
        h4b = FakeAppApiHarness(
            revoke_statuses=[500],
            returned_perms_by_phase={"read": {**mtl.MERGE_READ_PERMISSIONS, "contents": "write"}},
        )
        with self.assertRaisesRegex(mc.MergeRefusedError, "revocation failed"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h4b), state_dir=sdir4b,
                now=NOW, **tmc.PINNED,
            )
        self.assertEqual(h4b.events, [("mint", "read"), ("revoke", "read", 500)])
        self._assert_fenced(sdir4b, label="rev-fail-phase1-overscope")

        # 6. KeyboardInterrupt during Phase 2 revocation -> fences 'uncertain' preserving landed_sha
        sdir5 = self.base / "rev-interrupt"
        sdir5.mkdir(mode=0o700)
        h5 = FakeAppApiHarness(revoke_statuses=[204, KeyboardInterrupt()])
        with self.assertRaisesRegex(mc.MergeRefusedError, "revocation failed"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h5), state_dir=sdir5,
                now=NOW, **tmc.PINNED,
            )
        rows5 = [json.loads(line) for line in (sdir5 / "merges.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual([r["state"] for r in rows5], ["merging", "uncertain"])
        self.assertEqual(rows5[-1]["merged_sha"], tmc.LANDED)
        self._assert_fenced(sdir5, label="rev-interrupt")

        # 7. Malformed Phase 2 token syntax fences 'uncertain' (cannot revoke unsendable token!)
        sdir5b = self.base / "rev-malformed-write-tok"
        sdir5b.mkdir(mode=0o700)
        h5b = FakeAppApiHarness()
        orig_handle = h5b.handle_request
        def _bad_write_tok(bearer, method, path, body=None):
            if (method == "POST" and path == f"app/installations/{INSTALL_ID}/access_tokens"
                    and (body or {}).get("permissions", {}).get("contents") == "write"):
                return 201, {}, {
                    "token": "ghs_bad\r\ninjected",
                    "expires_at": EXP_OK,
                    "permissions": mtl.MERGE_WRITE_PERMISSIONS,
                    "repository_selection": "selected",
                    "repositories": [{"id": mtl.REPO_ID, "full_name": mtl.REPO}],
                }
            return orig_handle(bearer, method, path, body=body)
        h5b.handle_request = _bad_write_tok
        with self.assertRaisesRegex(mc.MergeRefusedError, "revocation failed"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h5b), state_dir=sdir5b,
                now=NOW, **tmc.PINNED,
            )
        self._assert_fenced(sdir5b, label="rev-malformed-write-tok")

        # 7b. Anomalous HTTP 201 with missing token field fences 'uncertain' (U9-NB2)
        sdir5c = self.base / "rev-201-missing-tok"
        sdir5c.mkdir(mode=0o700)
        h5c = FakeAppApiHarness()
        orig_handle_5c = h5c.handle_request
        def _missing_write_tok(bearer, method, path, body=None):
            if (method == "POST" and path == f"app/installations/{INSTALL_ID}/access_tokens"
                    and (body or {}).get("permissions", {}).get("contents") == "write"):
                return 201, {}, {"expires_at": EXP_OK}
            return orig_handle_5c(bearer, method, path, body=body)
        h5c.handle_request = _missing_write_tok
        with self.assertRaisesRegex(mc.MergeRefusedError, "revocation failed"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h5c), state_dir=sdir5c,
                now=NOW, **tmc.PINNED,
            )
        self._assert_fenced(sdir5c, label="rev-201-missing-tok")

        # 8. Transport error during PUT /merge fences 'uncertain' with both revoke=204 and revoke=500
        def _fail_put(_path, _body):
            raise mc.MergeRefusedError("GitHub API PUT request failed")
        for label, rstat, exp_revoked in (("put-err-rev-ok", [204, 204], True), ("put-err-rev-fail", [204, 500], False)):
            sdir_pe = self.base / label
            sdir_pe.mkdir(mode=0o700)
            h_pe = FakeAppApiHarness(
                revoke_statuses=rstat,
                merge_client_kwargs={"on_merge_put": _fail_put},
            )
            with self.assertRaises(mc.MergeRefusedError):
                mc.coordinate_merge(
                    pr_number=336, head_sha=tmc.HEAD, execute=True,
                    token_provider=self._provider(h_pe), state_dir=sdir_pe,
                    now=NOW, **tmc.PINNED,
                )
            rows_pe = [json.loads(line) for line in (sdir_pe / "merges.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual([r["state"] for r in rows_pe], ["merging", "uncertain"], msg=label)
            self.assertIs(rows_pe[-1]["write_token_revoked"], exp_revoked, msg=label)
            self._assert_fenced(sdir_pe, label=label)

        # 9. Stateless ghs_<APP_ID>_<JWT> and dotted/hyphenated ghs_ tokens are scrubbed end-to-end (not just prefix)
        for idx, leaked_tok in enumerate((
            f"ghs_{MERGE_APP_ID}_eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxIn0.secretPayload987654321",
            "ghs_12.v2-opaque-secretPayload987654321",
        )):
            scrubbed, was_redacted = mc._sanitize_diagnostic_text(f"prefix {leaked_tok} suffix")
            self.assertTrue(was_redacted)
            self.assertNotIn("secretPayload987654321", scrubbed)
            self.assertNotIn("opaque", scrubbed)
            sdir6 = self.base / f"stateless-leak-{idx}"
            sdir6.mkdir(mode=0o700)
            h6 = FakeAppApiHarness(
                stateless_token=True,
                merge_client_kwargs={"merge_response": (405, {}, {"message": f"Error echoing {leaked_tok}"})},
            )
            with self.assertRaises(mc.MergeRefusedError) as ctx6:
                mc.coordinate_merge(
                    pr_number=336, head_sha=tmc.HEAD, execute=True,
                    token_provider=self._provider(h6), state_dir=sdir6,
                    now=NOW, **tmc.PINNED,
                )
            raw6 = (sdir6 / "merges.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("secretPayload987654321", str(ctx6.exception))
            self.assertNotIn("secretPayload987654321", raw6)
            self.assertIn("merge_error_body_redacted", raw6)
            self._assert_fenced(sdir6, label=f"stateless-leak-{idx}")

    def test_cli_prohibits_static_ea_merge_token_and_requires_complete_ephemeral_flags(self):
        script = str(Path(mc.__file__).resolve())
        base_args = [
            "--pr", "336", "--head-sha", tmc.HEAD,
            "--reviewer-bot-id", str(tmc.BOT_ID),
            "--reviewer-bot-login", tmc.BOT_LOGIN,
        ]
        # 1. Ambient EA_MERGE_TOKEN is rejected on BOTH --dry-run and --execute
        for extra in ([], ["--execute"]):
            proc = subprocess.run(
                [sys.executable, script, *base_args, *extra],
                env={"PATH": "/usr/bin:/bin", "EA_MERGE_TOKEN": "ghp_static_forbidden_token_123"},
                capture_output=True, text=True, timeout=10,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertNotIn("Traceback", proc.stderr)
            self.assertIn("EA_MERGE_TOKEN", proc.stderr)
            self.assertNotIn("ghp_static_forbidden_token_123", proc.stderr)

        # 2. --execute without ephemeral App credentials (or with partial/invalid credentials) fails closed
        tmp_key = self.base / "cli-forbidden.pem"
        tmp_key.write_bytes(self.pem)
        os.chmod(tmp_key, 0o600)
        for bad_exec_args, expected_substrs in (
            (["--execute"], ("ephemeral App credentials",)),
            (["--execute", "--merge-app-id", str(MERGE_APP_ID)], ("Partial merge App",)),
            (["--execute", "--merge-app-id", str(MERGE_APP_ID), "--merge-installation-id", str(INSTALL_ID)], ("Partial merge App",)),
            (["--merge-app-id", str(MERGE_APP_ID)], ("Partial merge App",)),
            (["--reviewer-app-id", str(mtl.OWNER_ID)], ("--reviewer-app-id must be a positive non-owner integer",)),
            (["--reviewer-app-id", "0"], ("--reviewer-app-id must be a positive non-owner integer",)),
            (["--execute", "--merge-app-id", str(MERGE_APP_ID), "--merge-installation-id", str(INSTALL_ID),
             "--merge-key-spec", "file:/tmp/forbidden-merge-key.pem"], ("Partial merge App",)),
            (["--execute", "--merge-app-id", str(MERGE_APP_ID), "--merge-installation-id", str(INSTALL_ID),
             "--merge-key-spec", "file:/tmp/forbidden-merge-key.pem", "--reviewer-app-id", str(REVIEWER_APP_ID)],
             ("symlink", "does not exist", "forbidden temporary")),
            (["--execute", "--merge-app-id", str(MERGE_APP_ID), "--merge-installation-id", str(INSTALL_ID),
             "--merge-key-spec", f"file:{tmp_key}", "--reviewer-app-id", str(REVIEWER_APP_ID)], ("forbidden temporary",)),
        ):
            proc = subprocess.run(
                [sys.executable, script, *base_args, *bad_exec_args],
                env={"PATH": "/usr/bin:/bin"},
                capture_output=True, text=True, timeout=10,
            )
            self.assertNotEqual(proc.returncode, 0, msg=f"CLI unexpectedly exited 0 for {bad_exec_args}")
            self.assertNotIn("Traceback", proc.stderr, msg=f"CLI crashed with Traceback for {bad_exec_args}: {proc.stderr}")
            self.assertTrue(
                any(s in proc.stderr for s in expected_substrs),
                msg=f"Unexpected CLI stderr for {bad_exec_args}: {proc.stderr}",
            )

        # 2b. U9-B1 & U9-NB1: invalid --pr/--head-sha, same app ID, active STOP, and key in --state-dir refuse BEFORE key load
        stop_dir = self.base / "cli-stop"
        stop_dir.mkdir(mode=0o700)
        (stop_dir / "STOP").write_text("halt\n", encoding="utf-8")
        sentinel_key = "keychain:never-call-security:sentinel"
        for cli_args, expected_substr in (
            (["--pr", "0", "--head-sha", tmc.HEAD, "--reviewer-bot-id", str(tmc.BOT_ID),
              "--reviewer-bot-login", tmc.BOT_LOGIN, "--execute",
              "--merge-app-id", str(MERGE_APP_ID), "--merge-installation-id", str(INSTALL_ID),
              "--merge-key-spec", sentinel_key, "--reviewer-app-id", str(REVIEWER_APP_ID)], "--pr must be a positive integer"),
            (["--pr", "336", "--head-sha", "not-a-sha", "--reviewer-bot-id", str(tmc.BOT_ID),
              "--reviewer-bot-login", tmc.BOT_LOGIN, "--execute",
              "--merge-app-id", str(MERGE_APP_ID), "--merge-installation-id", str(INSTALL_ID),
              "--merge-key-spec", sentinel_key, "--reviewer-app-id", str(REVIEWER_APP_ID)], "--head-sha must be a 40-character"),
            ([*base_args, "--execute", "--merge-app-id", str(REVIEWER_APP_ID),
              "--merge-installation-id", str(INSTALL_ID), "--merge-key-spec", sentinel_key,
              "--reviewer-app-id", str(REVIEWER_APP_ID)], "--merge-app-id must be distinct"),
            ([*base_args, "--state-dir", str(stop_dir), "--execute",
              "--merge-app-id", str(MERGE_APP_ID), "--merge-installation-id", str(INSTALL_ID),
              "--merge-key-spec", sentinel_key, "--reviewer-app-id", str(REVIEWER_APP_ID)], "kill switch"),
        ):
            proc = subprocess.run(
                [sys.executable, script, *cli_args],
                env={"PATH": "/usr/bin:/bin"},
                capture_output=True, text=True, timeout=10,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertNotIn("Keychain", proc.stderr, msg=f"Loaded key prematurely for {cli_args}: {proc.stderr}")
            self.assertIn(expected_substr, proc.stderr, msg=f"Wrong refusal for {cli_args}: {proc.stderr}")

        # U9-NB1: main() passes state_dir/local_ci_state/trusted_snapshot into extra_forbidden_roots
        with patch.object(mtl, "FORBIDDEN_KEY_ROOTS", ()), patch.object(tempfile, "gettempdir", return_value="/nonexistent-tmp"):
            st_key = self.state / "merge.pem"
            st_key.write_bytes(self.pem)
            os.chmod(st_key, 0o600)
            with self.assertRaisesRegex(mc.MergeRefusedError, "forbidden"):
                mc.main([
                    *base_args, "--state-dir", str(self.state), "--execute",
                    "--merge-app-id", str(MERGE_APP_ID), "--merge-installation-id", str(INSTALL_ID),
                    "--merge-key-spec", f"file:{st_key}", "--reviewer-app-id", str(REVIEWER_APP_ID),
                ])

        # U9-B1: coordinate_merge refuses invalid pr_number/head_sha with 0 mint requests & 0 log writes
        sdir_bad_args = self.base / "bad-args"
        sdir_bad_args.mkdir(mode=0o700)
        for bad_pr, bad_sha in ((0, tmc.HEAD), (True, tmc.HEAD), (336, "not-a-sha")):
            h_bad = FakeAppApiHarness(revoke_statuses=[500], returned_perms_by_phase={"read": {**mtl.MERGE_READ_PERMISSIONS, "contents": "write"}})
            with self.assertRaises(mc.MergeRefusedError):
                mc.coordinate_merge(
                    pr_number=bad_pr, head_sha=bad_sha, execute=True,
                    token_provider=self._provider(h_bad), state_dir=sdir_bad_args,
                    now=NOW, **tmc.PINNED,
                )
            self.assertEqual(h_bad.mint_requests, [])
            self.assertFalse((sdir_bad_args / "merges.jsonl").exists())

        # 3. Python API execute=True without token_provider or explicit HTTPS client fails closed
        with self.assertRaisesRegex(mc.MergeRefusedError, "ephemeral token_provider"):
            mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                client=None, token_provider=None, state_dir=self.state,
                now=NOW, **tmc.PINNED,
            )

        # 4. U9-B2: slow Phase 1 (>= 65s) with production now=None mints a FRESH Phase 2 App JWT (not expired!)
        clock = [NOW]
        advanced = [False]
        def _advance_clock_in_phase1(path):
            if not advanced[0] and "/statuses" in path:
                clock[0] = NOW + 65
                advanced[0] = True
        exp_after = datetime.fromtimestamp(NOW + 65 + 3600, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        h_slow = FakeAppApiHarness(returned_expires_at=exp_after, on_phase1_read=_advance_clock_in_phase1)
        sdir_slow = self.base / "slow-phase1"
        sdir_slow.mkdir(mode=0o700)
        with patch.object(mc.time, "time", side_effect=lambda: clock[0]), \
             patch.object(mtl.time, "time", side_effect=lambda: clock[0]):
            res_slow = mc.coordinate_merge(
                pr_number=336, head_sha=tmc.HEAD, execute=True,
                token_provider=self._provider(h_slow), state_dir=sdir_slow,
                now=None, **tmc.PINNED,
            )
        self.assertEqual(res_slow["state"], "merged")
        self.assertEqual(len(h_slow.mint_requests), 2)
        p1_payload = json.loads(base64.urlsafe_b64decode(h_slow.mint_requests[0]["jwt"].split(".")[1] + "=="))
        p2_payload = json.loads(base64.urlsafe_b64decode(h_slow.mint_requests[1]["jwt"].split(".")[1] + "=="))
        self.assertEqual(p1_payload["exp"], NOW + 60)
        self.assertEqual(p2_payload["exp"], NOW + 65 + 60)
        self.assertGreater(p2_payload["exp"], NOW + 65)

    def test_real_https_client_integration_with_fake_opener_for_201_204_and_error_redaction(self):
        class _FakeResp:
            def __init__(self, status, body_bytes, headers=None):
                self.status = status
                self._body = body_bytes
                self.headers = headers or {}

            def read(self, n=-1):
                return self._body if n < 0 else self._body[:n]

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

        stateless_tok = f"ghs_{MERGE_APP_ID}_eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxIn0.secretHttpsPayload99"
        seen = []
        fail_delete = [False]

        class _FakeOpener:
            def open(self, req, timeout=30):
                auth = req.get_header("Authorization")
                seen.append((req.get_method(), req.full_url, auth, req.get_header("X-github-api-version")))
                if req.get_method() == "POST" and req.full_url.endswith(f"/app/installations/{INSTALL_ID}/access_tokens"):
                    body = json.loads(req.data.decode("utf-8"))
                    payload = json.dumps({
                        "token": stateless_tok,
                        "expires_at": EXP_OK,
                        "permissions": body["permissions"],
                        "repository_selection": "selected",
                        "repositories": [{"id": mtl.REPO_ID}],
                    }).encode("utf-8")
                    return _FakeResp(201, payload, {"Content-Type": "application/json"})
                if req.get_method() == "DELETE" and req.full_url.endswith("/installation/token"):
                    if fail_delete[0]:
                        raise urllib.error.HTTPError(
                            req.full_url, 500, "Internal Server Error", {},
                            io.BytesIO(json.dumps({"message": f"oops {stateless_tok}"}).encode("utf-8")),
                        )
                    return _FakeResp(204, b"")
                raise AssertionError(f"Unexpected request: {req.get_method()} {req.full_url}")

        provider = mtl.GitHubAppMergeTokenProvider(
            app_id=MERGE_APP_ID, installation_id=INSTALL_ID, pem_bytes=self.pem,
            reviewer_app_id=REVIEWER_APP_ID,
            client_factory=lambda tok: mc.GitHubHttpsClient(token=tok, opener=_FakeOpener()),
        )

        # Happy path: POST 201 + DELETE 204 empty body via real GitHubHttpsClient
        rev_ok = {}
        with provider.write_client(now=NOW, revocation_state=rev_ok) as hc:
            self.assertIsInstance(hc, mc.GitHubHttpsClient)
        self.assertTrue(rev_ok["revoked"])
        self.assertEqual(rev_ok["revoke_http_status"], 204)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0][0], "POST")
        self.assertTrue(seen[0][2].startswith("Bearer eyJ"))
        self.assertEqual(seen[0][3], "2022-11-28")
        self.assertEqual(seen[1][0], "DELETE")
        self.assertEqual(seen[1][2], f"Bearer {stateless_tok}")

        # Negative control: DELETE 500 echoing stateless token raises TokenRevocationError with zero leak
        fail_delete[0] = True
        rev_fail = {}
        with self.assertRaises(mtl.TokenRevocationError) as ctx:
            with provider.write_client(now=NOW, revocation_state=rev_fail):
                pass
        self.assertFalse(rev_fail["revoked"])
        self.assertEqual(rev_fail["revoke_http_status"], 500)
        self.assertNotIn("secretHttpsPayload99", str(ctx.exception))

    def test_tls_context_enforces_verification_and_uses_system_ca_fallback_when_default_missing(self):
        import ssl

        # 1. Default context always requires strict certificate and hostname verification
        ctx = mc._build_tls_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

        # 2. When Python's default cafile/capath are missing (macOS python.org 3.12 case), fallback CA is used
        fake_missing = ssl.DefaultVerifyPaths(None, None, "SSL_CERT_FILE", "/nonexistent/cert.pem", "SSL_CERT_DIR", "/nonexistent/certs")
        with patch.object(ssl, "get_default_verify_paths", return_value=fake_missing), \
             patch.object(ssl, "create_default_context", wraps=ssl.create_default_context) as spy:
            if os.path.isfile("/etc/ssl/cert.pem"):
                ctx_fb = mc._build_tls_context()
                self.assertEqual(ctx_fb.verify_mode, ssl.CERT_REQUIRED)
                self.assertTrue(ctx_fb.check_hostname)
                spy.assert_called_once_with(cafile="/etc/ssl/cert.pem")

        # 3. Negative control: corrupt fallback CA file fails closed (never silently disables TLS verification)
        bad_ca = self.base / "corrupt-ca.pem"
        bad_ca.write_text("NOT A VALID PEM CA BUNDLE\n", encoding="utf-8")
        with patch.object(ssl, "get_default_verify_paths", return_value=fake_missing):
            with self.assertRaises(ssl.SSLError):
                mc._build_tls_context(ca_fallbacks=(str(bad_ca),))


if __name__ == "__main__":
    unittest.main()
