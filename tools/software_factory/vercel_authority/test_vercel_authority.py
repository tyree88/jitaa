"""Offline fake-credential, fake-API negative-control tests for Option A Vercel Authority Service.

Uses ONLY synthetic throwaway RSA-2048 keys, fake HMAC secrets, InMemoryFenceStore,
and FakeAppApiHarness. Zero real credentials, zero Vercel API calls, zero network.
"""
import base64
import hashlib
import hmac
import json
from pathlib import Path
import subprocess
import sys
import unittest

_HERE = Path(__file__).resolve().parent
_SF_DIR = _HERE.parent
for p in (str(_HERE), str(_SF_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import authority_core as core
import merge_token_lifecycle as mtl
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

    def _pr_webhook(self, *, repo_id=core.REPO_ID, full_name=core.REPO, pr_num=336, sha=tmc.HEAD):
        return json.dumps({
            "action": "synchronize",
            "repository": {"id": repo_id, "full_name": full_name},
            "pull_request": {"number": pr_num, "head": {"sha": sha}},
        }).encode("utf-8")

    def _headers(self, raw_body, *, event="pull_request", delivery="deliv-12345678", sig=None):
        return {
            "X-GitHub-Event": event,
            "X-GitHub-Delivery": delivery,
            "X-Hub-Signature-256": _sig(raw_body) if sig is None else sig,
        }

    def test_unauthenticated_forged_oversized_wrong_repo_replay_and_kill_switch_mint_zero_tokens(self):
        raw = self._pr_webhook()
        cases = [
            ("wrong-method", "GET", self._headers(raw), raw, self._env(), 405),
            ("missing-sig", "POST", {"X-GitHub-Event": "pull_request", "X-GitHub-Delivery": "deliv-12345678"}, raw, self._env(), 401),
            ("forged-sig", "POST", self._headers(raw, sig=_sig(raw, "wrong-builder-secret-000000000000")), raw, self._env(), 401),
            ("bad-sig-fmt", "POST", self._headers(raw, sig="sha1=" + "a" * 40), raw, self._env(), 401),
            ("bad-delivery", "POST", self._headers(raw, delivery="../bad"), raw, self._env(), 400),
            ("oversized-body", "POST", self._headers(b"x" * (core.MAX_WEBHOOK_BYTES + 1)), b"x" * (core.MAX_WEBHOOK_BYTES + 1), self._env(), 413),
            ("wrong-repo-id", "POST", self._headers(self._pr_webhook(repo_id=999999)), self._pr_webhook(repo_id=999999), self._env(), 403),
            ("kill-switch", "POST", self._headers(raw), raw, self._env(AUTHORITY_KILL_SWITCH="1"), 503),
            ("static-ea-merge-token", "POST", self._headers(raw), raw, self._env(EA_MERGE_TOKEN="ghp_forbidden"), 500),
            ("same-app-id", "POST", self._headers(raw), raw, self._env(MERGE_APP_ID=str(tmtl.REVIEWER_APP_ID)), 500),
            ("missing-prod-secrets-preview-sim", "POST", self._headers(raw), raw, {}, 500),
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

        # Replaying exact delivery ID is rejected 409 with zero new token mints
        status2, resp2 = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-dryrun-001"),
            raw_body=raw, fence_store=store, environ=self._env(EA_ALLOW_LIVE_MERGE="0"),
            client_factory=harness.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(status2, 409)
        self.assertEqual(resp2["error"], "duplicate_delivery")
        self.assertEqual(len(harness.mint_requests), 1)

    def test_execute_mode_two_phase_merge_durable_fence_and_revocation_failure(self):
        # 1. Happy path execute with EA_ALLOW_LIVE_MERGE=1
        harness = tmtl.FakeAppApiHarness(stateless_token=True)
        store = core.InMemoryFenceStore()
        raw = self._pr_webhook()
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
        # Duplicate attempt for same (pr, head, dev) rejected 409 with 0 write tokens
        h_dup = tmtl.FakeAppApiHarness(stateless_token=True)
        st_dup, r_dup = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-exec-002"),
            raw_body=raw, fence_store=store, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
            client_factory=h_dup.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(st_dup, 409)
        self.assertEqual(r_dup["error"], "duplicate_attempt")
        self.assertEqual(h_dup.events, [("mint", "read"), ("revoke", "read", 204)])

        # 2. Phase 2 revocation failure (500) persists durable 'uncertain' fence preserving merged_sha & blocks future webhooks (423)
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
        self.assertIsNotNone(store_rf.get_fence())

        # Any subsequent webhook is blocked 423 with ZERO token mints
        h_after = tmtl.FakeAppApiHarness()
        st_after, r_after = core.handle_merge_webhook(
            method="POST", headers=self._headers(raw, delivery="deliv-revfail-02"),
            raw_body=raw, fence_store=store_rf, environ=self._env(EA_ALLOW_LIVE_MERGE="1"),
            client_factory=h_after.client_factory, now=tmtl.NOW,
        )
        self.assertEqual(st_after, 423)
        self.assertEqual(r_after["error"], "coordinator_fenced")
        self.assertEqual(h_after.mint_requests, [])

        # 3. Live Ruleset 2 405 payload fences durable store 'uncertain'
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
        self.assertIsNotNone(store_405.get_fence())

        # 4. FenceStore outage or concurrent lock fails closed (503 / 409) with 0 token mints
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

    def test_upstash_rest_fence_store_validation_and_roundtrip_offline(self):
        import io
        # Reject insecure http:// URL and CR/LF token
        with self.assertRaises(core.FenceStoreError):
            core.UpstashRestFenceStore(rest_url="http://example.upstash.io", rest_token="tok")
        with self.assertRaises(mtl.TokenLifecycleError):
            core.UpstashRestFenceStore(rest_url="https://example.upstash.io", rest_token="bad\ntok")

        kv = {}
        seen_cmds = []

        class _FakeResp:
            def __init__(self, payload):
                self._raw = json.dumps(payload).encode("utf-8")
            def read(self):
                return self._raw
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False

        class _FakeUpstashOpener:
            def open(self, req, timeout=10):
                assert req.get_header("Authorization") == "Bearer upstash-synthetic-token"
                cmd = json.loads(req.data.decode("utf-8"))
                seen_cmds.append(cmd)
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
                    if kv.get(key) == expected:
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
        self.assertIsNone(store.get_fence())
        self.assertTrue(store.acquire_lock("owner-a"))
        self.assertFalse(store.acquire_lock("owner-b"))
        store.release_lock("owner-b")  # Wrong owner MUST NOT release lock!
        self.assertFalse(store.acquire_lock("owner-b"))
        store.release_lock("owner-a")
        self.assertTrue(store.acquire_lock("owner-b"))
        store.set_fence({"state": "uncertain", "reason": "test"})
        self.assertEqual(store.get_fence()["state"], "uncertain")


if __name__ == "__main__":
    unittest.main()
