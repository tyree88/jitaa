"""Keyless protocol tests. Simulate signature acceptance and check the separate issuer gate."""
import copy
import json
import unittest
from unittest.mock import patch

import test_reviewer_authority as fixtures

core = fixtures.core
pub = fixtures.pub


class SessionBoundary(unittest.TestCase):
    def setUp(self):
        self.receipt = fixtures.ReviewerAuthorityTests()._receipt()
        self.store = core.InMemoryReceiptStore()
        self.gh = fixtures.FakeReviewerGitHubClient()
        # Model the strongest input a controller signer can send. Even a signature
        # accepted by the verifier must not confer session provenance.
        self.enterContext(patch.object(core, "verify_receipt_signature"))
        self.enterContext(patch.object(core, "_extract_rsa_public_key_pem", return_value=b"unused"))
        self.enterContext(patch.object(pub, "_extract_pem", return_value=b"unused"))
        self.sign = self.enterContext(patch.object(pub, "build_app_jwt", return_value="unused"))

    def submit(self, receipt, *, live=False, request_id="req-simulation-01"):
        data = json.dumps(dict(receipt=receipt, signature_alg="RS256", signature_b64="stub")).encode()
        env = dict(REVIEWER_APP_ID="101", REVIEWER_INSTALLATION_ID="102",
                   EXPECTED_CONTROLLER_ID=fixtures.CONTROLLER_ID,
                   ALLOWED_PR_AUTHOR_IDS=str(fixtures.BUILDER_BOT_ID),
                   ALLOWED_COMMENT_AUTHOR_IDS=str(pub.OWNER_ID),
                   REVIEW_INGEST_HMAC_SECRET=fixtures.INGEST_SECRET,
                   EA_ALLOW_LIVE_REVIEW_PUBLISH="1" if live else "0")
        return core.handle_review_publish(
            method="POST", headers=fixtures.ReviewerAuthorityTests()._headers(data, req_id=request_id),
            raw_body=data, receipt_store=self.store, environ=env, client=self.gh, now=fixtures.NOW)

    def test_controller_signature_distinct_names_and_flag_cannot_enable_issuer(self):
        self.assertFalse(hasattr(core, "sign_review_receipt"))
        for live in (False, True):
            status, body = self.submit(self.receipt, live=live)
            self.assertEqual((status, body["error"]), (503, "session_issuer_unavailable"))
        self.assertEqual(self.store.history, [])
        self.assertEqual(self.gh.calls, [])
        self.sign.assert_not_called()

    def test_unsigned_local_publisher_refuses_before_key_or_audit(self):
        with patch.object(pub, "load_private_key") as key:
            for value in (False, None, 1, "true"):
                with self.assertRaisesRegex(pub.PublishError, "attestation"):
                    pub.publish_review({}, app_id=1, installation_id=2, key_spec="unused", dry_run=value)
            key.assert_not_called()

    def test_rejects_self_review_stale_legacy_and_extra_claims(self):
        for change in (dict(reviewer_principal=self.receipt["author_principal"].upper()),
                       dict(reviewer_session_id=self.receipt["author_session_id"].upper()),
                       dict(schema_version="ea-review-receipt/v1"), dict(issuer_verified=True),
                       dict(expires_at=fixtures.NOW), dict(comment_body_sha256=""),
                       dict(blocking_findings=["stop"]), dict(verdict="blocked")):
            with self.subTest(change=change):
                self.assertEqual(self.submit(dict(self.receipt, **change), live=True)[0], 422)
        self.assertEqual(self.store.history, [])
        self.sign.assert_not_called()

    def test_signed_self_assertions_cannot_replace_independent_record(self):
        changes = [
            dict(author_session_id="other-author"), dict(reviewer_session_id="other-reviewer"),
            dict(reviewer_principal="Different-Agent"), dict(author_principal="Another-Builder"),
            dict(receipt_id="a-different-nonce"), dict(head_sha="0" * 40), dict(base_sha="1" * 40),
            dict(reviewed_checkout_tree_sha="2" * 40), dict(comment_body_sha256="3" * 64),
            dict(comment_id=9002, comment_url=f"https://github.com/{pub.REPO}/pull/336#issuecomment-9002"),
            dict(pr_number=337, comment_url=f"https://github.com/{pub.REPO}/pull/337#issuecomment-9001"),
            dict(workflow_audit=dict(files=[], reviewed=True, no_check_weakened=True)),
            dict(expires_at=fixtures.NOW + 301),
        ]
        with patch.object(core, "_trusted_session_record", return_value=copy.deepcopy(self.receipt)) as lookup:
            for change in changes:
                with self.subTest(change=change):
                    forged = dict(self.receipt, **change)
                    status, body = self.submit(forged, live=True)
                    self.assertEqual((status, body["error"]), (403, "session_attestation_mismatch"))
                    lookup.assert_called_with(forged["receipt_id"])
        self.assertEqual(self.store.history, [])
        self.sign.assert_not_called()

    def test_edited_comment_fails_despite_same_identity_head_and_comment_id(self):
        self.gh.comment["body"] += " Updated findings."
        with patch.object(core, "_trusted_session_record", return_value=self.receipt):
            self.assertEqual(self.submit(self.receipt, live=True)[0], 422)
        self.assertEqual(self.gh.events, [("mint", "read"), ("revoke", "read", 204)])

    def test_withdrawn_attestation_before_write_fails_closed(self):
        with patch.object(core, "_trusted_session_record", side_effect=[self.receipt, None]):
            status, body = self.submit(self.receipt, live=True)
        self.assertEqual((status, body["error"]), (403, "session_attestation_mismatch"))
        self.assertEqual(self.gh.events, [("mint", "read"), ("revoke", "read", 204)])

    def test_replay_across_request_ids_and_modes_stops_before_a_second_read(self):
        with patch.object(core, "_trusted_session_record", return_value=self.receipt):
            status, body = self.submit(self.receipt)
            self.assertEqual((status, body["mode"]), (200, "dry-run"))
            status, body = self.submit(self.receipt, request_id="req-simulation-02", live=True)
            self.assertEqual((status, body["error"]), (409, "duplicate_receipt"))
        self.assertEqual(self.gh.events, [("mint", "read"), ("revoke", "read", 204)])

    def test_replay_store_failure_issues_no_token(self):
        self.store = core.InMemoryReceiptStore(fail_on={"receipt"})
        with patch.object(core, "_trusted_session_record", return_value=self.receipt):
            self.assertEqual(self.submit(self.receipt, live=True)[0], 503)
        self.sign.assert_not_called()
        self.assertEqual(self.gh.calls, [])
