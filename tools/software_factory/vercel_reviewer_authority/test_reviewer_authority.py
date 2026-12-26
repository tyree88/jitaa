"""Offline fake-key, fake-API negative-control tests for Project 2 (ea-reviewer-authority).

Uses ONLY synthetic throwaway RSA keys, fake HMAC secrets, InMemoryReceiptStore,
and FakeReviewerGitHubClient. Zero real credentials, zero Vercel calls, zero network.
"""
import base64
import copy
from datetime import datetime, timezone
from email.message import Message
import hashlib
import hmac
import http.client
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_SF_DIR = _HERE.parent
for p in (str(_HERE), str(_SF_DIR), str(_HERE / "api")):
    if p not in sys.path:
        sys.path.insert(0, p)

import publish_review as pub
import review_publish as api_mod
import reviewer_authority_core as core

HEAD = "b" * 40
DEV = "d" * 40
MERGE = "a" * 40
HEAD_TREE = "c" * 40
OTHER_TREE = "9" * 40
NOW = 1_750_000_000
REVIEWER_APP_ID = 777001
REVIEWER_INSTALL_ID = 888001
BUILDER_BOT_ID = 999001
CONTROLLER_ID = "ea-review-controller-prod-1"
INGEST_SECRET = "synthetic-reviewer-ingest-hmac-secret-0123456789abcdef"


def _make_rsa_key(bits=2048):
    priv = subprocess.check_output(
        [pub.OPENSSL_BIN, "genpkey", "-algorithm", "RSA", "-pkeyopt", f"rsa_keygen_bits:{bits}"],
        stderr=subprocess.DEVNULL,
    )
    pub_pem = subprocess.check_output(
        [pub.OPENSSL_BIN, "pkey", "-pubout"], input=priv, stderr=subprocess.DEVNULL,
    )
    return priv, pub_pem


def _hmac_sig(raw_body, secret=INGEST_SECRET):
    return "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


class FakeReviewerGitHubClient:
    def __init__(
        self,
        *,
        pr=None,
        pr_after=None,
        dev_sha=DEV,
        head_tree_sha=HEAD_TREE,
        compare=None,
        merge_commit=None,
        files=None,
        dev_tree=None,
        head_tree=None,
        comment=None,
        repo=None,
        returned_perms=None,
        returned_repos=None,
        returned_selection="selected",
        returned_expires_at=None,
        mint_token_override=None,
        revoke_statuses=None,
        status_response=None,
        on_status_post=None,
    ):
        self.calls = []
        self.events = []
        self.mint_requests = []
        self.repo = repo if repo is not None else {"id": pub.REPO_ID, "private": True, "owner": {"id": pub.OWNER_ID}}
        self.files = files if files is not None else [{"filename": "tools/local_ci/controller.py"}]
        self.pr = pr if pr is not None else {
            "number": 336, "state": "open", "draft": False, "mergeable": True,
            "changed_files": len(self.files),
            "user": {"id": BUILDER_BOT_ID},
            "base": {"ref": "dev", "sha": dev_sha, "repo": {"id": pub.REPO_ID}},
            "head": {"ref": "feat/test", "sha": HEAD, "repo": {"id": pub.REPO_ID}},
            "merge_commit_sha": MERGE,
        }
        self.pr_after = pr_after
        self._pr_reads = 0
        self.dev_ref = {"object": {"type": "commit", "sha": dev_sha}}
        self.head_commit = {"sha": HEAD, "tree": {"sha": head_tree_sha}}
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
            "issue_url": f"{pub.API_BASE}/repos/{pub.REPO}/issues/336",
            "html_url": f"https://github.com/{pub.REPO}/pull/336#issuecomment-9001",
            "body": f"Independent review by Reviewer-Beta at exact head {HEAD}. Passed all checks.",
        }
        self.returned_perms = returned_perms
        self.returned_repos = returned_repos
        self.returned_selection = returned_selection
        self.returned_expires_at = returned_expires_at
        self.mint_token_override = mint_token_override
        self.revoke_statuses = list(revoke_statuses) if revoke_statuses is not None else [204, 204]
        self.status_response = status_response
        self.on_status_post = on_status_post
        self._seq = 0
        self._tok_phase = {}

    def request(self, method, path, *, token, body=None):
        self.calls.append((method, path, body))
        if method == "POST" and path.endswith("/access_tokens"):
            self._seq += 1
            phase = "write" if "statuses" in body.get("permissions", {}) else "read"
            tok = f"ghs_synthetic_rev_{phase}_{self._seq}"
            if self.mint_token_override is not None:
                tok = self.mint_token_override(phase, self._seq, tok)
            if isinstance(tok, str):
                self._tok_phase[tok] = phase
            self.mint_requests.append((phase, body))
            self.events.append(("mint", phase))
            perms = (self.returned_perms if self.returned_perms is not None
                     else {"metadata": "read", **body["permissions"]})
            repos = self.returned_repos if self.returned_repos is not None else [{"id": pub.REPO_ID, "full_name": pub.REPO}]
            exp = (self.returned_expires_at if self.returned_expires_at is not None
                   else datetime.fromtimestamp(NOW + 3600, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
            payload = {
                "permissions": perms,
                "repositories": repos,
                "repository_selection": self.returned_selection,
                "expires_at": exp,
            }
            if tok is not None:
                payload["token"] = tok
            return 201, {}, payload
        if method == "DELETE" and path == "installation/token":
            phase = self._tok_phase.get(token, "unknown")
            code = self.revoke_statuses.pop(0) if self.revoke_statuses else 204
            self.events.append(("revoke", phase, code))
            return code, {}, None
        if method == "POST" and path == f"repos/{pub.REPO}/statuses/{HEAD}":
            self.events.append(("post_status", self._tok_phase.get(token, "unknown")))
            if self.on_status_post is not None:
                return self.on_status_post(path, body)
            if self.status_response is not None:
                return self.status_response
            return 201, {}, {"id": 77701, "context": body["context"], "state": body["state"]}
        if method == "GET":
            return 200, {}, self._get(path)
        raise AssertionError(f"Unexpected call: {method} {path}")

    def _get(self, path):
        if path == f"repos/{pub.REPO}":
            return self.repo
        if path == f"repos/{pub.REPO}/pulls/336":
            self._pr_reads += 1
            if self._pr_reads > 1 and self.pr_after is not None:
                return self.pr_after
            return self.pr
        if path == f"repos/{pub.REPO}/git/ref/heads/dev":
            return self.dev_ref
        if path == f"repos/{pub.REPO}/git/commits/{HEAD}":
            return self.head_commit
        if path.startswith(f"repos/{pub.REPO}/compare/"):
            return self.compare
        if path == f"repos/{pub.REPO}/git/commits/{MERGE}":
            return self.merge_commit
        if path == f"repos/{pub.REPO}/git/trees/{DEV}?recursive=1":
            return self.dev_tree
        if path == f"repos/{pub.REPO}/git/trees/{HEAD}?recursive=1":
            return self.head_tree
        if path.startswith(f"repos/{pub.REPO}/pulls/336/files"):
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


def _sign_test_receipt(receipt, controller_priv_pem):
    """Test-only signing of arbitrary inputs. No issuer exists in the service."""
    if not isinstance(controller_priv_pem, (bytes, bytearray)) or not (0 < len(controller_priv_pem) <= pub.MAX_PEM_BYTES):
        raise ValueError("Controller private key bytes are out of bounds")
    msg = core.canonical_receipt_bytes(receipt)
    r_fd, w_fd = os.pipe()
    try:
        pub._write_all(w_fd, controller_priv_pem)
        os.close(w_fd)
        w_fd = None
        proc = subprocess.run(
            [pub.OPENSSL_BIN, "dgst", "-sha256", "-sign", f"/dev/fd/{r_fd}"],
            input=msg, capture_output=True, check=True, timeout=15, pass_fds=(r_fd,),
        )
    finally:
        os.close(r_fd)
        if w_fd is not None:
            os.close(w_fd)
    if not proc.stdout:
        raise RuntimeError("Empty receipt signature")
    return {
        "receipt": receipt,
        "signature_alg": "RS256",
        "signature_b64": base64.b64encode(proc.stdout).decode("ascii"),
    }


class ReviewerAuthorityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app_priv, _ = _make_rsa_key(2048)
        cls.app_priv_b64 = base64.b64encode(cls.app_priv).decode("ascii")
        cls.ctrl_priv, cls.ctrl_pub = _make_rsa_key(2048)
        cls.ctrl_pub_b64 = base64.b64encode(cls.ctrl_pub).decode("ascii")
        cls.rogue_priv, _ = _make_rsa_key(2048)
        _, cls.weak_1024_pub = _make_rsa_key(1024)
        cls.weak_1024_pub_b64 = base64.b64encode(cls.weak_1024_pub).decode("ascii")

    def setUp(self):
        # Exercise downstream protocol with an explicitly simulated independent store.
        self.records = {}
        lookup = patch.object(core, "_trusted_session_record", side_effect=self.records.get)
        lookup.start()
        self.addCleanup(lookup.stop)

    def _env(self, **overrides):
        env = {
            "REVIEWER_APP_ID": str(REVIEWER_APP_ID),
            "REVIEWER_INSTALLATION_ID": str(REVIEWER_INSTALL_ID),
            "EXPECTED_CONTROLLER_ID": CONTROLLER_ID,
            "REVIEW_INGEST_HMAC_SECRET": INGEST_SECRET,
            "ALLOWED_PR_AUTHOR_IDS": f"{pub.OWNER_ID},{BUILDER_BOT_ID}",
            "ALLOWED_COMMENT_AUTHOR_IDS": str(pub.OWNER_ID),
            "REVIEWER_APP_PRIVATE_KEY_B64": self.app_priv_b64,
            "REVIEW_CONTROLLER_PUBLIC_KEY_B64": self.ctrl_pub_b64,
            "EA_ALLOW_LIVE_REVIEW_PUBLISH": "0",
            "REVIEW_AUTHORITY_KILL_SWITCH": "0",
        }
        env.update(overrides)
        return env

    def _receipt(self, **overrides):
        rec = {
            "schema_version": core.SCHEMA_VERSION,
            "receipt_id": "rcpt-2026-12-26-0001",
            "controller_id": CONTROLLER_ID,
            "repository": pub.REPO,
            "repository_id": pub.REPO_ID,
            "pr_number": 336,
            "head_sha": HEAD,
            "base_sha": DEV,
            "reviewed_checkout_tree_sha": HEAD_TREE,
            "author_session_id": "sess-author-0001",
            "reviewer_session_id": "sess-reviewer-9999",
            "author_principal": "Builder-Alpha",
            "reviewer_principal": "Reviewer-Beta",
            "issued_at": NOW - 60,
            "expires_at": NOW + 300,
            "verdict": "pass",
            "blocking_findings": [],
            "comment_id": 9001,
            "comment_body_sha256": hashlib.sha256(
                FakeReviewerGitHubClient().comment["body"].encode()).hexdigest(),
            "comment_url": f"https://github.com/{pub.REPO}/pull/336#issuecomment-9001",
            "workflow_audit": None,
        }
        rec.update(overrides)
        return rec

    def _signed_body(self, receipt=None, *, priv_key=None, mutate_after_sign=None):
        rec = self._receipt() if receipt is None else copy.deepcopy(receipt)
        self.records[rec["receipt_id"]] = copy.deepcopy(rec)
        envl = _sign_test_receipt(rec, self.ctrl_priv if priv_key is None else priv_key)
        if mutate_after_sign is not None:
            mutate_after_sign(envl)
        return json.dumps(envl, sort_keys=True).encode("utf-8")

    def _headers(self, raw_body, *, req_id="req-2026-0001", sig=None):
        return {
            "X-EA-Request-Id": req_id,
            "X-EA-Controller-Signature-256": _hmac_sig(raw_body) if sig is None else sig,
        }

    def test_auth_key_isolation_cohabitation_and_forged_receipt_controls_mint_zero_tokens(self):
        raw = self._signed_body()
        # Builder forges valid-looking receipt & distinct reviewer strings using its own RSA key (NC-3!)
        builder_forged = self._signed_body(priv_key=self.rogue_priv)

        cases = [
            ("wrong-method", "GET", self._headers(raw), raw, self._env(), 405),
            ("missing-req-id", "POST", {"X-EA-Controller-Signature-256": _hmac_sig(raw)}, raw, self._env(), 400),
            ("bad-req-id", "POST", self._headers(raw, req_id="../bad"), raw, self._env(), 400),
            ("missing-hmac", "POST", {"X-EA-Request-Id": "req-2026-0001"}, raw, self._env(), 401),
            ("forged-hmac", "POST", self._headers(raw, sig=_hmac_sig(raw, "wrong-secret-0123456789abcdef01234567")), raw, self._env(), 401),
            ("bad-hmac-fmt", "POST", self._headers(raw, sig="sha1=" + "a" * 40), raw, self._env(), 401),
            ("oversized-body", "POST", self._headers(b"x" * (core.MAX_REQUEST_BYTES + 1)), b"x" * (core.MAX_REQUEST_BYTES + 1), self._env(), 413),
            ("kill-switch", "POST", self._headers(raw), raw, self._env(REVIEW_AUTHORITY_KILL_SWITCH="1"), 503),
            ("missing-prod-secrets-preview-sim", "POST", self._headers(raw), raw, {}, 500),
            ("owner-as-reviewer-app-id", "POST", self._headers(raw), raw, self._env(REVIEWER_APP_ID=str(pub.OWNER_ID)), 500),
            ("weak-1024-controller-pubkey", "POST", self._headers(raw), raw, self._env(REVIEW_CONTROLLER_PUBLIC_KEY_B64=self.weak_1024_pub_b64), 500),
            ("private-key-in-pubkey-slot", "POST", self._headers(raw), raw, self._env(REVIEW_CONTROLLER_PUBLIC_KEY_B64=self.app_priv_b64), 500),
            # RA-NB2: non-ASCII characters inside raw PEM MUST return clean 500 (no uncaught UnicodeEncodeError)
            ("non-ascii-raw-pubkey", "POST", self._headers(raw), raw, self._env(REVIEW_CONTROLLER_PUBLIC_KEY_B64="-----BEGIN PUBLIC KEY-----\n\u00e9\n-----END PUBLIC KEY-----"), 500),
            # NC-3 negative control: builder-signed receipt rejected 401 with ZERO GitHub calls even with valid HMAC!
            ("builder-rogue-rsa-key", "POST", self._headers(builder_forged), builder_forged, self._env(), 401),
            ("wrong-sig-alg", "POST", self._headers(self._signed_body(mutate_after_sign=lambda e: e.__setitem__("signature_alg", "none"))),
             self._signed_body(mutate_after_sign=lambda e: e.__setitem__("signature_alg", "none")), self._env(), 401),
            ("extra-envelope-key", "POST", self._headers(self._signed_body(mutate_after_sign=lambda e: e.__setitem__("extra", 1))),
             self._signed_body(mutate_after_sign=lambda e: e.__setitem__("extra", 1)), self._env(), 400),
        ]
        # Every forbidden merge-authority or controller-private env var MUST fail closed 500!
        for forbidden_var in sorted(core.FORBIDDEN_COHABITATION_VARS):
            cases.append((f"cohabitation-{forbidden_var}", "POST", self._headers(raw), raw, self._env(**{forbidden_var: "present"}), 500))

        # 1-byte tamper of EVERY critical signed field MUST fail 401 with zero GitHub calls!
        tamper_mutations = [
            ("tamper-pr", lambda e: e["receipt"].__setitem__("pr_number", 337)),
            ("tamper-head", lambda e: e["receipt"].__setitem__("head_sha", "e" * 40)),
            ("tamper-base", lambda e: e["receipt"].__setitem__("base_sha", "f" * 40)),
            ("tamper-tree", lambda e: e["receipt"].__setitem__("reviewed_checkout_tree_sha", OTHER_TREE)),
            ("tamper-rev-sess", lambda e: e["receipt"].__setitem__("reviewer_session_id", "sess-reviewer-tampered")),
            ("tamper-rev-prin", lambda e: e["receipt"].__setitem__("reviewer_principal", "Reviewer-Tampered")),
            ("tamper-expires", lambda e: e["receipt"].__setitem__("expires_at", NOW + 301)),
            ("tamper-rcpt-id", lambda e: e["receipt"].__setitem__("receipt_id", "rcpt-2026-12-26-9999")),
        ]
        for label, mut in tamper_mutations:
            mutated = self._signed_body(mutate_after_sign=mut)
            cases.append((label, "POST", self._headers(mutated), mutated, self._env(), 401))

        for label, method, hdrs, body, env, expected_code in cases:
            gh = FakeReviewerGitHubClient()
            store = core.InMemoryReceiptStore()
            status, resp = core.handle_review_publish(
                method=method, headers=hdrs, raw_body=body,
                receipt_store=store, environ=env, client=gh, now=NOW,
            )
            self.assertEqual(status, expected_code, msg=f"{label}: {resp}")
            self.assertEqual(gh.calls, [], msg=f"{label} made GitHub API call unexpectedly!")
            dumped = json.dumps(resp)
            self.assertNotIn(INGEST_SECRET, dumped)
            self.assertNotIn("BEGIN ", dumped)
            self.assertNotIn("ghs_", dumped)

    def test_receipt_independence_freshness_schema_and_p11_expiry_controls(self):
        bad_receipts = [
            ("self-review-session", {"reviewer_session_id": "SESS-AUTHOR-0001"}, 422, "self_review_rejected"),
            ("self-review-principal", {"reviewer_principal": "builder-alpha"}, 422, "self_review_rejected"),
            ("wrong-controller", {"controller_id": "other-controller"}, 403, "wrong_controller"),
            ("wrong-repo-id", {"repository_id": 999999}, 403, "wrong_repository"),
            ("non-pass-verdict", {"verdict": "blocked"}, 422, "non_passing_verdict"),
            ("blocking-findings", {"blocking_findings": ["B1"]}, 422, "blocking_findings_present"),
            ("ttl-exceeds-900s", {"issued_at": NOW - 10, "expires_at": NOW + 950}, 422, "invalid_receipt_ttl"),
            ("future-issued-at", {"issued_at": NOW + 60, "expires_at": NOW + 300}, 422, "receipt_not_yet_valid"),
            # P11.2 exact boundary: now == expires_at is refused!
            ("exact-expiry-boundary", {"issued_at": NOW - 60, "expires_at": NOW}, 422, "receipt_expired"),
            ("head-equals-base", {"head_sha": DEV, "base_sha": DEV}, 422, "invalid_receipt_schema"),
        ]
        for label, overrides, expected_code, expected_err in bad_receipts:
            raw = self._signed_body(self._receipt(**overrides))
            gh = FakeReviewerGitHubClient()
            store = core.InMemoryReceiptStore()
            st, resp = core.handle_review_publish(
                method="POST", headers=self._headers(raw), raw_body=raw,
                receipt_store=store, environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
                client=gh, now=NOW,
            )
            self.assertEqual(st, expected_code, msg=f"{label}: {resp}")
            self.assertEqual(resp["error"], expected_err, msg=label)
            self.assertEqual(gh.calls, [], msg=label)

        # P11.2: Accepted at now == expires_at - 1 in dry-run (0 write tokens)
        raw_ok = self._signed_body(self._receipt(issued_at=NOW - 60, expires_at=NOW + 1))
        gh_ok = FakeReviewerGitHubClient()
        st_ok, resp_ok = core.handle_review_publish(
            method="POST", headers=self._headers(raw_ok), raw_body=raw_ok,
            receipt_store=core.InMemoryReceiptStore(), environ=self._env(),
            client=gh_ok, now=NOW,
        )
        self.assertEqual(st_ok, 200, msg=resp_ok)
        self.assertEqual(resp_ok["mode"], "dry-run")
        self.assertEqual(gh_ok.events, [("mint", "read"), ("revoke", "read", 204)])

        # P06/P11: Receipt expiring DURING Phase 1 live verification is rejected BEFORE Phase 2 write mint!
        ticks = iter([NOW, NOW + 301])  # initial check before Phase 1, fresh recheck before Phase 2
        raw_mid = self._signed_body(self._receipt(issued_at=NOW - 60, expires_at=NOW + 300))
        gh_mid = FakeReviewerGitHubClient()
        st_mid, resp_mid = core.handle_review_publish(
            method="POST", headers=self._headers(raw_mid), raw_body=raw_mid,
            receipt_store=core.InMemoryReceiptStore(),
            environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
            client=gh_mid, now=lambda: next(ticks),
        )
        self.assertEqual(st_mid, 422, msg=resp_mid)
        self.assertEqual(resp_mid["error"], "receipt_expired")
        self.assertEqual(gh_mid.events, [("mint", "read"), ("revoke", "read", 204)])

    def test_live_pr_checkout_tree_workflow_and_comment_mismatch_refusals(self):
        raw = self._signed_body()
        # 1. Reviewed checkout tree SHA mismatch against live GitHub head commit tree!
        gh_tree = FakeReviewerGitHubClient(head_tree_sha=OTHER_TREE)
        st, resp = core.handle_review_publish(
            method="POST", headers=self._headers(raw), raw_body=raw,
            receipt_store=core.InMemoryReceiptStore(),
            environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
            client=gh_tree, now=NOW,
        )
        self.assertEqual(st, 422, msg=resp)
        self.assertIn("reviewed_checkout_tree_sha", resp["message"])
        self.assertEqual(gh_tree.events, [("mint", "read"), ("revoke", "read", 204)])

        # 2. Stale base_sha (live dev moved) refused with 0 write tokens
        gh_stale = FakeReviewerGitHubClient(dev_sha="1" * 40)
        st_s, _ = core.handle_review_publish(
            method="POST", headers=self._headers(raw), raw_body=raw,
            receipt_store=core.InMemoryReceiptStore(),
            environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
            client=gh_stale, now=NOW,
        )
        self.assertEqual(st_s, 422)
        self.assertEqual(gh_stale.events, [("mint", "read"), ("revoke", "read", 204)])

        # 3. Unauthorized PR author ID refused
        pr_unauth = copy.deepcopy(FakeReviewerGitHubClient().pr)
        pr_unauth["user"]["id"] = 123456
        gh_unauth = FakeReviewerGitHubClient(pr=pr_unauth)
        st_u, _ = core.handle_review_publish(
            method="POST", headers=self._headers(raw), raw_body=raw,
            receipt_store=core.InMemoryReceiptStore(),
            environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
            client=gh_unauth, now=NOW,
        )
        self.assertEqual(st_u, 422)
        self.assertEqual(gh_unauth.events, [("mint", "read"), ("revoke", "read", 204)])

        # 4. Unaudited workflow tree change refused even if absent from pulls/files
        head_wf_changed = {
            "truncated": False,
            "tree": [{"path": ".github/workflows/offline.yml", "mode": "100644", "type": "blob", "sha": "2" * 40}],
        }
        gh_wf = FakeReviewerGitHubClient(head_tree=head_wf_changed)
        st_w, resp_w = core.handle_review_publish(
            method="POST", headers=self._headers(raw), raw_body=raw,
            receipt_store=core.InMemoryReceiptStore(),
            environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
            client=gh_wf, now=NOW,
        )
        self.assertEqual(st_w, 422)
        self.assertIn("workflow_audit", resp_w["message"])
        self.assertEqual(gh_wf.events, [("mint", "read"), ("revoke", "read", 204)])

        # 5. Blocked review comment rejected even with valid controller signature!
        blocked_comment = copy.deepcopy(FakeReviewerGitHubClient().comment)
        blocked_comment["body"] = f"Reviewer-Beta inspected {HEAD}. Verdict: blocked — do not merge."
        gh_blk = FakeReviewerGitHubClient(comment=blocked_comment)
        st_b, _ = core.handle_review_publish(
            method="POST", headers=self._headers(raw), raw_body=raw,
            receipt_store=core.InMemoryReceiptStore(),
            environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
            client=gh_blk, now=NOW,
        )
        self.assertEqual(st_b, 422)
        self.assertEqual(gh_blk.events, [("mint", "read"), ("revoke", "read", 204)])

    def test_dry_run_execute_replay_crash_fence_and_revocation_failure_controls(self):
        # 1. Dry-run default mints 0 write tokens and consumes receipt_id against replay (409)
        store_dr = core.InMemoryReceiptStore()
        gh_dr = FakeReviewerGitHubClient()
        raw_dr = self._signed_body(self._receipt(receipt_id="rcpt-dryrun-000001"))
        st1, r1 = core.handle_review_publish(
            method="POST", headers=self._headers(raw_dr, req_id="req-dryrun-001"),
            raw_body=raw_dr, receipt_store=store_dr, environ=self._env(),
            client=gh_dr, now=NOW,
        )
        self.assertEqual(st1, 200, msg=r1)
        self.assertEqual(r1["mode"], "dry-run")
        self.assertFalse(r1["write_token_minted"])
        self.assertEqual(gh_dr.events, [("mint", "read"), ("revoke", "read", 204)])

        gh_rep = FakeReviewerGitHubClient()
        st2, r2 = core.handle_review_publish(
            method="POST", headers=self._headers(raw_dr, req_id="req-dryrun-002"),
            raw_body=raw_dr, receipt_store=store_dr, environ=self._env(),
            client=gh_rep, now=NOW,
        )
        self.assertEqual(st2, 409)
        self.assertEqual(r2["error"], "duplicate_receipt")
        self.assertEqual(gh_rep.calls, [])

        # 2. Happy path live publish: atomic 'publishing' fence -> POST /statuses -> revoke 204 -> clear_fence
        store_ok = core.InMemoryReceiptStore()
        gh_ok = FakeReviewerGitHubClient()
        raw_ok = self._signed_body(self._receipt(receipt_id="rcpt-exec-00000001"))
        st_ok, r_ok = core.handle_review_publish(
            method="POST", headers=self._headers(raw_ok, req_id="req-exec-001"),
            raw_body=raw_ok, receipt_store=store_ok,
            environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
            client=gh_ok, now=NOW,
        )
        self.assertEqual(st_ok, 200, msg=r_ok)
        self.assertEqual(r_ok["state"], "published")
        self.assertEqual(r_ok["status_id"], 77701)
        self.assertTrue(r_ok["write_token_revoked"])
        self.assertIsNone(store_ok.get_fence())
        self.assertEqual(
            gh_ok.events,
            [("mint", "read"), ("revoke", "read", 204), ("mint", "write"), ("post_status", "write"), ("revoke", "write", 204)],
        )
        # Second fresh receipt for exact same (pr, head, base) refused 409 duplicate_publish (0 GitHub calls!)
        raw_dup_pub = self._signed_body(self._receipt(receipt_id="rcpt-exec-00000002"))
        gh_dup = FakeReviewerGitHubClient()
        st_dp, r_dp = core.handle_review_publish(
            method="POST", headers=self._headers(raw_dup_pub, req_id="req-exec-002"),
            raw_body=raw_dup_pub, receipt_store=store_ok,
            environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
            client=gh_dup, now=NOW,
        )
        self.assertEqual(st_dp, 409)
        self.assertEqual(r_dp["error"], "duplicate_publish")
        self.assertEqual(gh_dup.calls, [])

        # 3. Crash/SystemExit mid-POST leaves durable global 'publishing' fence blocking ALL future PRs (423)!
        store_cr = core.InMemoryReceiptStore()
        gh_cr = FakeReviewerGitHubClient(
            on_status_post=lambda _p, _b: (_ for _ in ()).throw(SystemExit(9)),
        )
        raw_cr = self._signed_body(self._receipt(receipt_id="rcpt-crash-0000001"))
        with self.assertRaises(SystemExit):
            core.handle_review_publish(
                method="POST", headers=self._headers(raw_cr, req_id="req-crash-001"),
                raw_body=raw_cr, receipt_store=store_cr,
                environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
                client=gh_cr, now=NOW,
            )
        self.assertEqual(store_cr.get_fence()["state"], "publishing")
        raw_next = self._signed_body(self._receipt(receipt_id="rcpt-crash-0000002", pr_number=337, comment_url=f"https://github.com/{pub.REPO}/pull/337#issuecomment-9001"))
        gh_next = FakeReviewerGitHubClient()
        st_n, r_n = core.handle_review_publish(
            method="POST", headers=self._headers(raw_next, req_id="req-crash-002"),
            raw_body=raw_next, receipt_store=store_cr,
            environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
            client=gh_next, now=NOW,
        )
        self.assertEqual(st_n, 423)
        self.assertEqual(r_n["fence_state"], "publishing")
        self.assertEqual(gh_next.calls, [])

        # 4. Write-token revocation failure (500) upgrades global fence to 'uncertain' preserving status_id!
        store_rf = core.InMemoryReceiptStore()
        gh_rf = FakeReviewerGitHubClient(revoke_statuses=[204, 500])
        raw_rf = self._signed_body(self._receipt(receipt_id="rcpt-revfail-00001"))
        st_rf, r_rf = core.handle_review_publish(
            method="POST", headers=self._headers(raw_rf, req_id="req-revfail-001"),
            raw_body=raw_rf, receipt_store=store_rf,
            environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
            client=gh_rf, now=NOW,
        )
        self.assertEqual(st_rf, 503)
        self.assertEqual(r_rf["state"], "uncertain")
        self.assertEqual(r_rf["status_id"], 77701)
        self.assertFalse(r_rf["write_token_revoked"])
        self.assertEqual(store_rf.get_fence()["state"], "uncertain")

        # 5. Atomic SET ... NX refuses to overwrite an 'uncertain' fence appearing before Phase 2!
        store_nx = core.InMemoryReceiptStore()
        orig_gps = store_nx.get_publish_state
        def _inject_fence(pk):
            res = orig_gps(pk)
            store_nx.fence = {"state": "uncertain", "owner": "prior-incident"}
            return res
        store_nx.get_publish_state = _inject_fence
        gh_nx = FakeReviewerGitHubClient()
        raw_nx = self._signed_body(self._receipt(receipt_id="rcpt-nx-0000000001"))
        st_nx, r_nx = core.handle_review_publish(
            method="POST", headers=self._headers(raw_nx, req_id="req-nx-001"),
            raw_body=raw_nx, receipt_store=store_nx,
            environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
            client=gh_nx, now=NOW,
        )
        self.assertEqual(st_nx, 423)
        self.assertEqual(r_nx["fence_state"], "uncertain")
        self.assertEqual(store_nx.get_fence()["owner"], "prior-incident")
        self.assertEqual(gh_nx.events, [("mint", "read"), ("revoke", "read", 204)])

        # 6. Store outages (503) & concurrent lock (409) fail closed with 0 GitHub calls
        for op in ("get_fence", "receipt", "acquire_lock"):
            gh_o = FakeReviewerGitHubClient()
            st_o, _ = core.handle_review_publish(
                method="POST", headers=self._headers(raw_ok, req_id="req-out-001"),
                raw_body=raw_ok, receipt_store=core.InMemoryReceiptStore(fail_on={op}),
                environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"), client=gh_o, now=NOW,
            )
            self.assertEqual(st_o, 503, msg=op)
            self.assertEqual(gh_o.calls, [], msg=op)

        locked = core.InMemoryReceiptStore()
        locked.acquire_lock("pr:336", "other-owner")
        gh_lk = FakeReviewerGitHubClient()
        st_lk, r_lk = core.handle_review_publish(
            method="POST", headers=self._headers(raw_ok, req_id="req-lk-001"),
            raw_body=raw_ok, receipt_store=locked,
            environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"), client=gh_lk, now=NOW,
        )
        self.assertEqual(st_lk, 409)
        self.assertEqual(r_lk["error"], "concurrent_review_publish")
        self.assertEqual(gh_lk.calls, [])

        # 7. RA-B1: HTTP 201 with missing OR >2048-char token fences BOTH Phase 1 and Phase 2 'uncertain' (never clears fence!)
        for phase_target, override_fn in (
            ("read-missing-tok", lambda phase, _s, tok: None if phase == "read" else tok),
            ("read-oversized-tok", lambda phase, _s, tok: ("x" * 2049) if phase == "read" else tok),
            ("write-missing-tok", lambda phase, _s, tok: None if phase == "write" else tok),
            ("write-oversized-tok", lambda phase, _s, tok: ("x" * 2049) if phase == "write" else tok),
        ):
            st_b1_store = core.InMemoryReceiptStore()
            gh_b1 = FakeReviewerGitHubClient(mint_token_override=override_fn)
            raw_b1 = self._signed_body(self._receipt(receipt_id=f"rcpt-b1-{phase_target}"))
            st_b1, r_b1 = core.handle_review_publish(
                method="POST", headers=self._headers(raw_b1, req_id=f"req-{phase_target}"),
                raw_body=raw_b1, receipt_store=st_b1_store,
                environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"), client=gh_b1, now=NOW,
            )
            self.assertEqual(st_b1, 503, msg=f"{phase_target}: {r_b1}")
            self.assertEqual(st_b1_store.get_fence()["state"], "uncertain", msg=phase_target)

        # 8. RA-B2: POST /statuses returning state != 'success' or invalid id (None/0/True/'bad') fences 'uncertain'!
        for label, bad_body in (
            ("state-failure", {"id": 77701, "context": core.STATUS_CONTEXT, "state": "failure"}),
            ("id-none", {"id": None, "context": core.STATUS_CONTEXT, "state": "success"}),
            ("id-zero", {"id": 0, "context": core.STATUS_CONTEXT, "state": "success"}),
            ("id-bool", {"id": True, "context": core.STATUS_CONTEXT, "state": "success"}),
            ("id-str", {"id": "77701", "context": core.STATUS_CONTEXT, "state": "success"}),
        ):
            st_b2_store = core.InMemoryReceiptStore()
            gh_b2 = FakeReviewerGitHubClient(status_response=(201, {}, bad_body))
            raw_b2 = self._signed_body(self._receipt(receipt_id=f"rcpt-b2-{label}-0001"))
            st_b2, r_b2 = core.handle_review_publish(
                method="POST", headers=self._headers(raw_b2, req_id=f"req-b2-{label}"),
                raw_body=raw_b2, receipt_store=st_b2_store,
                environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"), client=gh_b2, now=NOW,
            )
            self.assertEqual(st_b2, 503, msg=f"{label}: {r_b2}")
            self.assertEqual(r_b2["state"], "uncertain", msg=label)
            self.assertEqual(st_b2_store.get_fence()["state"], "uncertain", msg=label)

        # 9. RA-NB3 & RA-NB5: rogue non-dict repo entry, bad full_name, overlong expires_at, bool pr_user_id, and secret redaction
        for label, kwargs in (
            ("rogue-repo-entry", {"returned_repos": [{"id": pub.REPO_ID, "full_name": pub.REPO}, "rogue"]}),
            ("wrong-repo-full-name", {"returned_repos": [{"id": pub.REPO_ID, "full_name": "evil/repo"}]}),
            ("overlong-token-ttl", {"returned_expires_at": datetime.fromtimestamp(NOW + 7200, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}),
            ("expired-token-ttl", {"returned_expires_at": datetime.fromtimestamp(NOW - 5, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}),
        ):
            gh_sc = FakeReviewerGitHubClient(**kwargs)
            st_sc, r_sc = core.handle_review_publish(
                method="POST", headers=self._headers(raw_ok, req_id=f"req-sc-{label}"),
                raw_body=raw_ok, receipt_store=core.InMemoryReceiptStore(),
                environ=self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"), client=gh_sc, now=NOW,
            )
            self.assertEqual(st_sc, 422, msg=f"{label}: {r_sc}")
            self.assertEqual(gh_sc.events, [("mint", "read"), ("revoke", "read", 204)], msg=label)

        # RA-NB5: bool True MUST NOT match integer 1 in ALLOWED_PR_AUTHOR_IDS!
        pr_bool = copy.deepcopy(FakeReviewerGitHubClient().pr)
        pr_bool["user"]["id"] = True
        gh_bool = FakeReviewerGitHubClient(pr=pr_bool)
        st_bl, _ = core.handle_review_publish(
            method="POST", headers=self._headers(raw_ok, req_id="req-bool-001"),
            raw_body=raw_ok, receipt_store=core.InMemoryReceiptStore(),
            environ=self._env(ALLOWED_PR_AUTHOR_IDS="1", EA_ALLOW_LIVE_REVIEW_PUBLISH="1"),
            client=gh_bool, now=NOW,
        )
        self.assertEqual(st_bl, 422)

        # RA-NB4: _safe_error_message redacts JWTs, Bearer headers, and URL credentials
        self.assertEqual(core._safe_error_message("bad eyJhbGciOiJSUzI1NiJ9.eyJpc3MiOiIxIn0.c2ln"), "Verification refused")
        self.assertEqual(core._safe_error_message("Authorization: Bearer supersecret"), "Verification refused")
        self.assertEqual(core._safe_error_message("https://user:pass@api.github.com/"), "Verification refused")

        # RA-NB3: publish_review.GitHubClient wraps http.client.IncompleteRead cleanly into PublishError
        class _IncompleteOpener:
            def open(self, req, timeout=30):
                raise http.client.IncompleteRead(b"partial")
        gh_inc = pub.GitHubClient(opener=_IncompleteOpener())
        with self.assertRaises(pub.PublishError):
            gh_inc.get_json(f"repos/{pub.REPO}", token="ghs_synthetic")

    def test_upstash_rest_receipt_store_validation_and_roundtrip_offline(self):
        for bad_url, bad_tok in (
            ("http://rev.upstash.io", "tok"),
            ("https://user:pass@rev.upstash.io", "tok"),
            ("https://rev.upstash.io?q=1", "tok"),
            ("https://rev.upstash.io#frag", "tok"),
            ("https://rev.upstash.io", "bad\ntok"),
        ):
            with self.assertRaises(core.ReceiptStoreError, msg=bad_url):
                core.UpstashRestReceiptStore(rest_url=bad_url, rest_token=bad_tok)

        kv = {}

        class _FakeResp:
            def __init__(self, payload):
                self._raw = json.dumps(payload).encode("utf-8")
            def read(self, n=-1):
                return self._raw if n < 0 else self._raw[:n]
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False

        class _FakeOpener:
            def open(self, req, timeout=10):
                assert req.get_header("Authorization") == "Bearer rev-upstash-token"
                cmd = json.loads(req.data.decode("utf-8"))
                op = cmd[0]
                if op == "SET":
                    key, val = cmd[1], cmd[2]
                    if "NX" in cmd and key in kv:
                        return _FakeResp({"result": None})
                    kv[key] = val
                    return _FakeResp({"result": "OK"})
                if op == "GET":
                    return _FakeResp({"result": kv.get(cmd[1])})
                if op == "EVAL":
                    key, expected = cmd[3], cmd[4]
                    cur = kv.get(key)
                    if cur is None:
                        return _FakeResp({"result": 0})
                    if key.endswith("fence"):
                        obj = json.loads(cur)
                        if obj.get("state") == "publishing" and obj.get("owner") == expected:
                            del kv[key]
                            return _FakeResp({"result": 1})
                        return _FakeResp({"result": 0})
                    if cur == expected:
                        del kv[key]
                        return _FakeResp({"result": 1})
                    return _FakeResp({"result": 0})
                raise AssertionError(cmd)

        store = core.UpstashRestReceiptStore(
            rest_url="https://rev.upstash.io", rest_token="rev-upstash-token", opener=_FakeOpener(),
        )
        self.assertTrue(store.check_and_record_receipt("rcpt-1"))
        self.assertFalse(store.check_and_record_receipt("rcpt-1"))
        self.assertTrue(store.acquire_lock("pr:336", "owner-a"))
        self.assertFalse(store.acquire_lock("pr:336", "owner-b"))
        store.release_lock("pr:336", "owner-b")
        self.assertFalse(store.acquire_lock("pr:336", "owner-b"))
        store.release_lock("pr:336", "owner-a")
        self.assertTrue(store.acquire_lock("pr:336", "owner-b"))

        self.assertTrue(store.set_fence_if_absent({"state": "publishing", "owner": "owner-a"}))
        self.assertFalse(store.set_fence_if_absent({"state": "publishing", "owner": "owner-b"}))
        self.assertFalse(store.clear_fence("owner-b"))
        self.assertTrue(store.clear_fence("owner-a"))
        self.assertIsNone(store.get_fence())
        store.set_fence({"state": "uncertain", "owner": "owner-a"})
        self.assertFalse(store.set_fence_if_absent({"state": "publishing", "owner": "owner-b"}))
        self.assertFalse(store.clear_fence("owner-a"))

        kv["ea:reviewer:publish:bad"] = json.dumps({"state": "bogus"})
        with self.assertRaises(core.ReceiptStoreError):
            store.get_publish_state("bad")

    def test_api_review_publish_http_handler_framing_and_error_safety(self):
        def _invoke(method, headers_dict, body_bytes, env_override):
            h = api_mod.handler.__new__(api_mod.handler)
            msg = Message()
            for k, v in headers_dict.items():
                if isinstance(v, list):
                    for item in v:
                        msg[k] = item
                else:
                    msg[k] = v
            h.headers = msg
            h.rfile = io.BytesIO(body_bytes)
            h.wfile = io.BytesIO()
            captured = {"status": None}
            h.send_response = lambda code, *_a: captured.__setitem__("status", code)
            h.send_header = lambda *_a: None
            h.end_headers = lambda: None
            with patch.dict(os.environ, env_override, clear=True):
                if method == "GET":
                    h.do_GET()
                else:
                    h.do_POST()
            return captured["status"], json.loads(h.wfile.getvalue().decode("utf-8"))

        st_g, body_g = _invoke("GET", {}, b"", self._env(EA_ALLOW_LIVE_REVIEW_PUBLISH="1"))
        self.assertEqual(st_g, 200)
        self.assertEqual(body_g, {"ok": True, "service": "ea-remote-reviewer-authority"})

        st_u, body_u = _invoke("POST", {"Content-Length": "\u00b2"}, b"ab", self._env())
        self.assertEqual(st_u, 400)
        self.assertEqual(body_u["error"], "invalid_content_length")

        st_dup, _ = _invoke("POST", {"Content-Length": ["5", "5"]}, b"hello", self._env())
        self.assertEqual(st_dup, 411)

        st_tr, body_tr = _invoke("POST", {"Content-Length": "20"}, b"short", self._env())
        self.assertEqual(st_tr, 400)
        self.assertEqual(body_tr["error"], "truncated_request_body")

        raw = self._signed_body()
        st_tok, body_tok = _invoke(
            "POST",
            {"Content-Length": str(len(raw)), **self._headers(raw)},
            raw,
            self._env(REVIEWER_REDIS_REST_URL="https://rev.upstash.io", REVIEWER_REDIS_REST_TOKEN="bad\ntok"),
        )
        self.assertEqual(st_tok, 503)
        self.assertEqual(body_tok["error"], "receipt_store_unavailable")


if __name__ == "__main__":
    unittest.main()
