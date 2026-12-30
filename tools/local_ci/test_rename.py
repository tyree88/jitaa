"""Offline private-rename regressions; no runner or GitHub calls."""
import base64
import unittest
from unittest.mock import patch

import controller
import snapshot


class PrivateRename(unittest.TestCase):
    def test_registration_and_snapshot_pin_jitaa_identity(self):
        self.assertEqual(controller.REPO, "tyree88/jitaa")
        self.assertEqual(snapshot.REPO, "tyree88/jitaa")
        self.assertEqual(controller.REPO_ID, 1499025359)
        self.assertEqual(snapshot.REPO_ID, controller.REPO_ID)
        script = (controller.HERE / "guest-job.sh").read_text()
        self.assertIn("--url https://github.com/tyree88/jitaa --token", script)
        self.assertNotIn("tyree88/ephemeral-agents", script)

    def test_private_repo_allowed_public_or_changed_identity_refused(self):
        repo = {"id": 1499025359, "private": True, "owner": {"id": 24638772}}
        with patch.object(controller, "api", return_value=repo) as api:
            controller.trusted_repo()
            api.assert_called_once_with("repos/tyree88/jitaa")
        for changed in ({"private": False}, {"id": 2}, {"owner": {"id": 2}}):
            with self.subTest(changed=changed), patch.object(
                    controller, "api", return_value={**repo, **changed}):
                with self.assertRaisesRegex(RuntimeError, "identity or visibility"):
                    controller.trusted_repo()

    def test_push_authorization_uses_new_workflow_ref_and_checks_bytes(self):
        run = {"path": ".github/workflows/offline.yml", "event": "push",
               "head_repository": {"id": controller.REPO_ID},
               "actor": {"id": controller.OWNER_ID},
               "triggering_actor": {"id": controller.OWNER_ID},
               "id": 42, "run_attempt": 1, "head_branch": "dev", "head_sha": "abc"}
        job = {"name": "acceptance", "status": "queued", "run_id": 42,
               "run_attempt": 1, "head_sha": "abc",
               "labels": [controller.label_for(run, "acceptance")]}
        workflow = (controller.HERE.parent.parent / ".github/workflows/offline.yml").read_bytes()
        responses = {
            "repos/tyree88/jitaa": {"id": controller.REPO_ID, "private": True,
                                    "owner": {"id": controller.OWNER_ID}},
            "repos/tyree88/jitaa/git/ref/heads/dev": {"object": {"sha": "abc"}},
            "repos/tyree88/jitaa/contents/.github/workflows/offline.yml?ref=abc": {
                "encoding": "base64", "content": base64.b64encode(workflow).decode()},
        }
        with patch.object(controller, "api", side_effect=responses.__getitem__):
            expected = controller.authorize(run, job)
            self.assertEqual(expected["GITHUB_WORKFLOW_REF"],
                             "tyree88/jitaa/.github/workflows/offline.yml@refs/heads/dev")
            self.assertEqual(expected["GITHUB_SHA"], "abc")
            responses["repos/tyree88/jitaa/contents/.github/workflows/offline.yml?ref=abc"]["content"] = ""
            self.assertIsNone(controller.authorize(run, job))
            with self.assertRaisesRegex(RuntimeError, "snapshot no longer matches"):
                controller.authorize(run, job, fail_on_workflow_mismatch=True)


if __name__ == "__main__":
    unittest.main()
