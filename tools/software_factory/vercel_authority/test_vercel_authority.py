"""Offline fake-credential, fake-API negative-control tests for Option A Vercel Authority Service.

Uses ONLY synthetic throwaway RSA-2048 keys, fake HMAC secrets, InMemoryFenceStore,
and FakeAppApiHarness. Zero real credentials, zero Vercel API calls, zero network.
"""
import base64
import copy
from email.message import Message
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_SF_DIR = _HERE.parent
for p in (str(_HERE), str(_SF_DIR), str(_HERE / "api")):
    if p not in sys.path:
        sys.path.insert(0, p)

import authority_core as core
import merge_token_lifecycle as mtl
import merge_webhook as api_mod
import test_merge_coordinator as tmc
import test_merge_token_lifecycle as tmtl

WEBHOOK_SECRET = "synthetic-webhook-hmac-secret-0123456789abcdef"


def _sig(raw_body, secret=WEBHOOK_SECRET):
    return "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


class VercelAuthorityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pem, _ = tmtl._make_synthetic_rsa_key()
        cls.pem_b64 = base64.b64encode(cls.pem).decode("ascii")

    def _env(self, **overrides):
        env = {
            "MERGE_APP_ID": str(tmtl.MERGE_APP_ID),
            "MERGE_INSTALLATION_ID": str(tmtl.INSTALL_ID),
            "REVIEWER_APP_ID": str(tmtl.REVIEWER_APP_ID),
            "REVIEWER_BOT_ID": str(tmc.BOT_ID),
            "REVIEWER_BOT_LOGIN": tmc.BOT_LOGIN,
            "GITHUB_WEBHOOK_SECRET": WEBHOOK_SECRET,
            "MERGE_APP_PRIVATE_KEY_B64": self.pem_b64,
            "EA_ALLOW_LIVE_MERGE": "0",
            "AUTHORITY_KILL_SWITCH": "0",
        }
        env.update(overrides)
        return env

    def _pr_webhook(self, *, action="synchronize", repo_id=core.REPO_ID, full_name=core.REPO, pr_num=336, sha=tmc.HEAD):
        return json.dumps({
            "action": action,
            "repository": {"id": repo_id, "full_name": full_name},
            "pull_request": {"number": pr_num, "head": {"sha": sha}},
        }).encode("utf-8")

    def _headers(self, raw_body, *, event="pull_request", delivery="deliv-12345678", sig=None):
        return {
            "X-GitHub-Event": event,
            "X-GitHub-Delivery": delivery,
            "X-Hub-Signature-256": _sig(raw_body) if sig is None else sig,
        }

    def test_unauthenticated_forged_oversized_wrong_repo_and_config_guards_mint_zero_tokens(self):
        raw = self._pr_webhook()
        cases = [
            ("wrong-method", "GET", self._headers(raw), raw, self._env(), 405),
            ("missing-sig", "POST", {"X-GitHub-Event": "pull_request", "X-GitHub-Delivery": "deliv-12345678"}, raw, self._env(), 401),
            ("forged-sig", "POST", self._headers(raw, sig=_sig(raw, "wrong-builder-secret-000000000000")), raw, self._env(), 401),
            # OA-NB1: unsigned request for unhandled event MUST still return 401, not 202!
            ("unsigned-unhandled-event", "POST", {"X-GitHub-Event": "ping", "X-GitHub-Delivery": "deliv-12345678"}, raw, self._env(), 401),
            ("bad-sig-fmt", "POST", self._headers(raw, sig="sha1=" + "a" * 40), raw, self._env(), 401),
            ("bad-delivery", "POST", self._headers(raw, delivery="../bad"), raw, self._env(), 400),
            ("oversized-body", "POST", self._headers(b"x" * (core.MAX_WEBHOOK_BYTES + 1)), b"x" * (core.MAX_WEBHOOK_BYTES + 1), self._env(), 413),
            ("wrong-repo-id", "POST", self._headers(self._pr_webhook(repo_id=999999)), self._pr_webhook(repo_id=999999), self._env(), 403),
            ("kill-switch", "POST", self._headers(raw), raw, self._env(AUTHORITY_KILL_SWITCH="1"), 503),
            ("static-ea-merge-token", "POST", self._headers(raw), raw, self._env(EA_MERGE_TOKEN="ghp_forbidden"), 500),
            ("forbidden-reviewer-key-cohabitation", "POST", self._headers(raw), raw, self._env(REVIEWER_APP_PRIVATE_KEY_B64=self.pem_b64), 500),
            ("forbidden-reviewer-hmac-cohabitation", "POST", self._headers(raw), raw, self._env(REVIEW_INGEST_HMAC_SECRET="synthetic-reviewer-secret-0123456789"), 500),
            ("same-app-id", "POST", self._headers(raw), raw, self._env(MERGE_APP_ID=str(tmtl.REVIEWER_APP_ID)), 500),
            ("bad-approved-wf-sha", "POST", self._headers(raw), raw, self._env(APPROVED_WORKFLOW_SHA256="not-64-hex"), 500),
            ("missing-prod-secrets-preview-sim", "POST", self._headers(raw), raw, {}, 500),
            # OA-NB5: non-eligible PR action ('closed', 'labeled') returns 202 with 0 token mints
            ("ignored-pr-closed", "POST", self._headers(self._pr_webhook(action="closed")), self._pr_webhook(action="closed"), self._env(), 202),
            ("ignored-pr-labeled", "POST", self._headers(self._pr_webhook(action="labeled")), self._pr_webhook(action="labeled"), self._env(), 202),
        ]
        for label, method, hdrs, body, env, expected_code in cases:
            harness = tmtl.FakeAppApiHarness(stateless_token=True)
            store = core.InMemoryFenceStore()
            status, resp = core.handle_merge_webhook(
                method=method, headers=hdrs, raw_body=body,
                fence_store=store, environ=env,
                client_factory=harness.client_factory, now=tmtl.NOW,
            )
            self.assertEqual(status, expected_code, msg=f"{label}: {resp}")
            self.assertEqual(harness.mint_requests, [], msg=f"{label} minted token unexpectedly!")
            dumped = json.dumps(resp)
            self.assertNotIn(WEBHOOK_SECRET, dumped)
            self.assertNotIn("BEGIN ", dumped)
            self.assertNotIn("ghs_", dumped)
            self.assertNotIn("MERGE_APP_ID", dumped)

    def test_default_dry_run_mints_zero_write_tokens_and_blocks_delivery_replay(self):
        harness = tmtl.FakeAppApiHarness(stateless_token=True)
        store = core.InMemoryFenceStore()
        raw = self._pr_webhook()
        status, resp = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-dryrun-001"),
            raw_body=raw, fence_store=store, environ=self._env(EA_ALLOW_LIVE_MERGE="0"),
            client_factory=harness.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(status, 200, msg=resp)
        self.assertEqual(resp["mode"], "dry-run")
        self.assertEqual(resp["state"], "dry-run-eligible")
        self.assertTrue(resp["read_token_revoked"])
        self.assertFalse(resp["write_token_minted"])
        self.assertEqual(harness.events, [("mint", "read"), ("revoke", "read", 204)])

        status2, resp2 = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-dryrun-001"),
            raw_body=raw, fence_store=store, environ=self._env(EA_ALLOW_LIVE_MERGE="0"),
            client_factory=harness.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(status2, 409)
        self.assertEqual(resp2["error"], "duplicate_delivery")
        self.assertEqual(len(harness.mint_requests), 1)

    def test_oa_b1_b2_b3_crash_safe_global_fence_corrupt_attempt_and_merge_commit_sha_controls(self):
        raw = self._pr_webhook()

        # 1. Happy path execute sets global 'merging' fence BEFORE write mint and clears it AFTER revoke 204 + merged record
        harness = tmtl.FakeAppApiHarness(stateless_token=True)
        store = core.InMemoryFenceStore()
        status, resp = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-exec-001"),
            raw_body=raw, fence_store=store, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
            client_factory=harness.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(status, 200, msg=resp)
        self.assertEqual(resp["state"], "merged")
        self.assertEqual(resp["merged_sha"], tmc.LANDED)
        self.assertTrue(resp["write_token_revoked"])
        self.assertEqual(
            harness.events,
            [("mint", "read"), ("revoke", "read", 204), ("mint", "write"), ("put_merge", "write"), ("revoke", "write", 204)],
        )
        self.assertIsNone(store.get_fence())  # Cleared only after 204 + merged record!
        self.assertEqual(store.history[0][0], "fence")
        self.assertEqual(store.history[0][1]["state"], "merging")
        self.assertEqual(store.history[-1][0], "clear_fence")

        # OA-NB8: Duplicate attempt for same (pr, head, dev) rejected 409 with 0 write tokens
        h_dup = tmtl.FakeAppApiHarness(stateless_token=True)
        st_dup, r_dup = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-exec-002"),
            raw_body=raw, fence_store=store, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
            client_factory=h_dup.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(st_dup, 409)
        self.assertEqual(r_dup["error"], "duplicate_attempt")
        self.assertEqual(h_dup.events, [("mint", "read"), ("revoke", "read", 204)])

        # 2. OA-B1: Crash/interrupt (SystemExit) mid-PUT leaves global 'merging' fence ACTIVE blocking ALL future PRs (423)!
        store_crash = core.InMemoryFenceStore()
        h_crash = tmtl.FakeAppApiHarness(
            stateless_token=True,
            merge_client_kwargs={"on_merge_put": lambda _p, _b: (_ for _ in ()).throw(SystemExit(9))},
        )
        with self.assertRaises(SystemExit):
            core.handle_merge_webhook(
                method="POST", headers=self._headers(raw, delivery="deliv-crash-001"),
                raw_body=raw, fence_store=store_crash, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
                client_factory=h_crash.client_factory, now=tmtl.NOW,
            )
        self.assertEqual(store_crash.get_fence()["state"], "merging")
        # Even after lock expires/releases, a DIFFERENT PR webhook is blocked 423 with 0 token mints!
        other_raw = self._pr_webhook(pr_num=337, sha="e" * 40)
        h_next = tmtl.FakeAppApiHarness()
        st_next, r_next = core.handle_merge_webhook(
            method="POST", headers=self._headers(other_raw, delivery="deliv-crash-002"),
            raw_body=other_raw, fence_store=store_crash, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
            client_factory=h_next.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(st_next, 423)
        self.assertEqual(r_next["fence_state"], "merging")
        self.assertEqual(h_next.mint_requests, [])

        # 3. OA-B1: Post-merge record_attempt failure does NOT clear global fence (returns 503 & stays fenced!)
        store_pm = core.InMemoryFenceStore()
        orig_rec = store_pm.record_attempt
        calls = [0]
        def _fail_second_rec(k, r):
            calls[0] += 1
            if calls[0] == 2:
                raise core.FenceStoreError("post-merge store error")
            return orig_rec(k, r)
        store_pm.record_attempt = _fail_second_rec
        h_pm = tmtl.FakeAppApiHarness(stateless_token=True)
        st_pm, r_pm = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-pm-001"),
            raw_body=raw, fence_store=store_pm, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
            client_factory=h_pm.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(st_pm, 503)
        self.assertEqual(r_pm["merged_sha"], tmc.LANDED)
        self.assertIsNotNone(store_pm.get_fence())

        # 4. OA-B2: Corrupted or unknown attempt state fails closed (503) with ZERO Phase 2 write tokens!
        for bad_attempt in ({"state": "unknown-corrupt"}, ["not-a-dict"], 123):
            store_bad = core.InMemoryFenceStore()
            store_bad.attempts[f"336:{tmc.HEAD}:{tmc.DEV}"] = bad_attempt
            h_bad = tmtl.FakeAppApiHarness(stateless_token=True)
            st_bad, r_bad = core.handle_merge_webhook(
                method="POST", headers=self._headers(raw, delivery="deliv-corrupt-01"),
                raw_body=raw, fence_store=store_bad, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
                client_factory=h_bad.client_factory, now=tmtl.NOW,
            )
            self.assertEqual(st_bad, 503, msg=f"{bad_attempt}: {r_bad}")
            self.assertEqual(h_bad.events, [("mint", "read"), ("revoke", "read", 204)])

        # 5. OA-B3: Changed merge_commit_sha between Phase 1 and Phase 2 aborts pre-PUT (0 PUTs, clean fence clear)
        pr_changed_merge = copy.deepcopy(tmc.FakeMergeClient().pr)
        pr_changed_merge["merge_commit_sha"] = "f" * 40
        h_mc = tmtl.FakeAppApiHarness(stateless_token=True, merge_client_kwargs={"pr_final": pr_changed_merge})
        store_mc = core.InMemoryFenceStore()
        st_mc, r_mc = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-msha-01"),
            raw_body=raw, fence_store=store_mc, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
            client_factory=h_mc.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(st_mc, 409)
        self.assertEqual(r_mc["error"], "pre_put_aborted")
        self.assertTrue(r_mc["write_token_revoked"])
        self.assertIsNone(store_mc.get_fence())
        self.assertFalse(any(m == "PUT" for m, _, _ in h_mc.merge_client.calls))

        # 6. Phase 2 revocation failure (500) upgrades global fence to 'uncertain' preserving merged_sha
        h_rf = tmtl.FakeAppApiHarness(revoke_statuses=[204, 500], stateless_token=True)
        store_rf = core.InMemoryFenceStore()
        st_rf, r_rf = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-revfail-01"),
            raw_body=raw, fence_store=store_rf, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
            client_factory=h_rf.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(st_rf, 503)
        self.assertEqual(r_rf["state"], "uncertain")
        self.assertEqual(r_rf["merged_sha"], tmc.LANDED)
        self.assertFalse(r_rf["write_token_revoked"])
        self.assertEqual(store_rf.get_fence()["state"], "uncertain")

        # OA-NB8: Any subsequent webhook after 'uncertain' fence is blocked 423 with 0 token mints
        h_after = tmtl.FakeAppApiHarness()
        st_after, r_after = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-revfail-02"),
            raw_body=raw, fence_store=store_rf, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
            client_factory=h_after.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(st_after, 423)
        self.assertEqual(r_after["error"], "coordinator_fenced")
        self.assertEqual(h_after.mint_requests, [])

        # OA-NB8: Live Ruleset 2 405 payload fences durable store 'uncertain'
        h_405 = tmtl.FakeAppApiHarness(
            stateless_token=True,
            merge_client_kwargs={"merge_response": (405, {}, {"message": "Repository rule violations found Cannot update this protected ref."})},
        )
        store_405 = core.InMemoryFenceStore()
        st_405, r_405 = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-405-01"),
            raw_body=raw, fence_store=store_405, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
            client_factory=h_405.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(st_405, 503)
        self.assertEqual(r_405["error"], "ruleset_or_branch_update_denied")
        self.assertEqual(store_405.get_fence()["state"], "uncertain")

        # OA-NB8: FenceStore outage or concurrent lock fails closed (503 / 409) with 0 token mints
        for op in ("delivery", "get_fence", "acquire_lock"):
            h_out = tmtl.FakeAppApiHarness()
            st_out, _ = core.handle_merge_webhook(
                method="POST", headers=self._headers(raw, delivery="deliv-out-01"),
                raw_body=raw, fence_store=core.InMemoryFenceStore(fail_on={op}),
                environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
                client_factory=h_out.client_factory, now=tmtl.NOW,
            )
            self.assertEqual(st_out, 503, msg=op)
            self.assertEqual(h_out.mint_requests, [], msg=op)

        locked_store = core.InMemoryFenceStore()
        locked_store.acquire_lock("other-invocation")
        h_lk = tmtl.FakeAppApiHarness()
        st_lk, r_lk = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-lock-01"),
            raw_body=raw, fence_store=locked_store, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
            client_factory=h_lk.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(st_lk, 409)
        self.assertEqual(r_lk["error"], "concurrent_merge_locked")
        self.assertEqual(h_lk.mint_requests, [])

        # OA-NB9: Atomic SET ... NX refuses to overwrite an 'uncertain' fence appearing before Phase 2
        store_nx = core.InMemoryFenceStore()
        orig_get_attempt = store_nx.get_attempt_state
        def _inject_fence_mid_phase1(attempt_key):
            store_nx.fence = {"state": "uncertain", "owner": "prior-crash"}
            return orig_get_attempt(attempt_key)
        store_nx.get_attempt_state = _inject_fence_mid_phase1
        h_nx = tmtl.FakeAppApiHarness(stateless_token=True)
        st_nx, r_nx = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-nx-01"),
            raw_body=raw, fence_store=store_nx, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
            client_factory=h_nx.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(st_nx, 423)
        self.assertEqual(r_nx["error"], "coordinator_fenced")
        self.assertEqual(r_nx["fence_state"], "uncertain")
        self.assertEqual(store_nx.get_fence()["owner"], "prior-crash")
        self.assertEqual(h_nx.events, [("mint", "read"), ("revoke", "read", 204)])

        # 7. Pre-PUT FenceStore error during record_attempt returns 503 (OA-NB2) and cleans merging fence
        store_pre = core.InMemoryFenceStore(fail_on={"record_attempt"})
        h_pre = tmtl.FakeAppApiHarness(stateless_token=True)
        st_pre, r_pre = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-pre-01"),
            raw_body=raw, fence_store=store_pre, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
            client_factory=h_pre.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(st_pre, 503)
        self.assertEqual(r_pre["error"], "fence_store_unavailable")
        self.assertIsNone(store_pre.get_fence())
        self.assertFalse(any(m == "PUT" for m, _, _ in h_pre.merge_client.calls))

    def test_upstash_rest_fence_store_validation_and_roundtrip_offline(self):
        # Reject http://, URL credentials, query, fragment, and invalid token (all as FenceStoreError!)
        for bad_url, bad_tok in (
            ("http://example.upstash.io", "tok"),
            ("https://user:pass@example.upstash.io", "tok"),
            ("https://example.upstash.io?q=1", "tok"),
            ("https://example.upstash.io#frag", "tok"),
            ("https://example.upstash.io", "bad\ntok"),
        ):
            with self.assertRaises(core.FenceStoreError, msg=bad_url):
                core.UpstashRestFenceStore(rest_url=bad_url, rest_token=bad_tok)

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

        class _FakeUpstashOpener:
            def open(self, req, timeout=10):
                assert req.get_header("Authorization") == "Bearer upstash-synthetic-token"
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
                        if obj.get("state") == "merging" and obj.get("owner") == expected:
                            del kv[key]
                            return _FakeResp({"result": 1})
                        return _FakeResp({"result": 0})
                    if cur == expected:
                        del kv[key]
                        return _FakeResp({"result": 1})
                    return _FakeResp({"result": 0})
                raise AssertionError(cmd)

        store = core.UpstashRestFenceStore(
            rest_url="https://example.upstash.io", rest_token="upstash-synthetic-token",
            opener=_FakeUpstashOpener(),
        )
        self.assertTrue(store.check_and_record_delivery("deliv-1"))
        self.assertFalse(store.check_and_record_delivery("deliv-1"))
        self.assertTrue(store.acquire_lock("owner-a"))
        self.assertFalse(store.acquire_lock("owner-b"))
        store.release_lock("owner-b")
        self.assertFalse(store.acquire_lock("owner-b"))
        store.release_lock("owner-a")
        self.assertTrue(store.acquire_lock("owner-b"))

        # OA-NB9: Atomic set_fence_if_absent (SET ... NX) + compare-and-delete clear_fence
        self.assertTrue(store.set_fence_if_absent({"state": "merging", "owner": "owner-a"}))
        self.assertFalse(store.set_fence_if_absent({"state": "merging", "owner": "owner-b"}))
        self.assertEqual(store.get_fence()["owner"], "owner-a")
        self.assertFalse(store.clear_fence("owner-b"))
        self.assertEqual(store.get_fence()["state"], "merging")
        self.assertTrue(store.clear_fence("owner-a"))
        self.assertIsNone(store.get_fence())
        store.set_fence({"state": "uncertain", "owner": "owner-a"})
        self.assertFalse(store.set_fence_if_absent({"state": "merging", "owner": "owner-b"}))
        self.assertFalse(store.clear_fence("owner-a"))
        self.assertEqual(store.get_fence()["state"], "uncertain")

        # OA-B2: UpstashRestFenceStore rejects malformed/unknown attempt states
        kv["ea:merge:attempt:bad1"] = json.dumps({"state": "bogus"})
        kv["ea:merge:attempt:bad2"] = json.dumps([1, 2, 3])
        with self.assertRaises(core.FenceStoreError):
            store.get_attempt_state("bad1")
        with self.assertRaises(core.FenceStoreError):
            store.get_attempt_state("bad2")

    def test_api_merge_webhook_http_handler_framing_and_error_safety(self):
        """OA-B4 & OA-NB6: direct tests on api/merge_webhook.py handler."""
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

        # 1. GET liveness discloses only minimal ok/service (no mode/repo_id/kill-switch)
        st_g, body_g = _invoke("GET", {}, b"", self._env(EA_ALLOW_LIVE_MERGE="1"))
        self.assertEqual(st_g, 200)
        self.assertEqual(body_g, {"ok": True, "service": "ea-remote-merge-authority"})

        # 2. OA-B4: Unicode superscript '²' Content-Length returns clean 400 JSON (no ValueError crash)
        st_u, body_u = _invoke("POST", {"Content-Length": "\u00b2"}, b"ab", self._env())
        self.assertEqual(st_u, 400)
        self.assertEqual(body_u["error"], "invalid_content_length")

        # 3. Duplicate Content-Length header rejected 411
        st_dup, body_dup = _invoke("POST", {"Content-Length": ["5", "5"]}, b"hello", self._env())
        self.assertEqual(st_dup, 411)

        # 4. Truncated body (Content-Length=20, only 5 bytes) rejected 400
        st_tr, body_tr = _invoke("POST", {"Content-Length": "20"}, b"short", self._env())
        self.assertEqual(st_tr, 400)
        self.assertEqual(body_tr["error"], "truncated_request_body")

        # 5. OA-B4: Invalid UPSTASH_REDIS_REST_TOKEN (CR/LF) returns clean 503 JSON (no unhandled TokenLifecycleError)
        raw = self._pr_webhook()
        st_tok, body_tok = _invoke(
            "POST",
            {"Content-Length": str(len(raw)), **self._headers(raw)},
            raw,
            self._env(UPSTASH_REDIS_REST_URL="https://example.upstash.io", UPSTASH_REDIS_REST_TOKEN="bad\ntoken"),
        )
        self.assertEqual(st_tok, 503)
        self.assertEqual(body_tok["error"], "fence_store_unavailable")


if __name__ == "__main__":
    unittest.main()
