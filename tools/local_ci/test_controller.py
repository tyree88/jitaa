"""Routing policy negative controls. Real job execution is verified separately."""
import copy
import unittest
from controller import OWNER_ID, REPO_ID, eligible, label_for


class Eligibility(unittest.TestCase):
    def setUp(self):
        self.run = {
            "path": ".github/workflows/offline.yml", "event": "pull_request",
            "head_repository": {"id": REPO_ID}, "actor": {"id": OWNER_ID},
            "triggering_actor": {"id": OWNER_ID}, "id": 42, "run_attempt": 1,
            "head_branch": "feature", "head_sha": "abc",
            "pull_requests": [{"number": 1, "head": {"ref": "feature", "sha": "abc"},
                               "base": {"ref": "dev", "sha": "def"}}],
        }
        self.job = {"name": "acceptance", "status": "queued", "run_id": 42,
                    "run_attempt": 1, "head_sha": "abc",
                    "labels": [label_for(self.run, "acceptance")]}
        self.pr = {"number": 1, "state": "open", "user": {"id": OWNER_ID},
                   "base": {"ref": "dev", "sha": "def", "repo": {"id": REPO_ID}},
                   "head": {"ref": "feature", "sha": "abc", "repo": {"id": REPO_ID}}}

    def test_current_owner_pr(self):
        self.assertTrue(eligible(self.run, self.job, self.pr, dev_sha="def"))

    def test_denies_stale_or_other_job(self):
        for changed in ({"run_attempt": 2}, {"run_id": 43}, {"head_sha": "other"},
                        {"status": "completed"}, {"name": "arbitrary"}, {"labels": ["self-hosted"]}):
            with self.subTest(changed=changed):
                self.assertFalse(eligible(self.run, {**self.job, **changed}, self.pr, dev_sha="def"))

    def test_denies_other_actor_repo_event_or_workflow(self):
        for changed in ({"actor": {"id": 2}}, {"triggering_actor": {"id": 2}},
                        {"head_repository": {"id": 2}}, {"path": ".github/workflows/evil.yml"},
                        {"event": "workflow_dispatch"}, {"pull_requests": []}):
            with self.subTest(changed=changed):
                self.assertFalse(eligible({**self.run, **changed}, self.job, self.pr, dev_sha="def"))

    def test_denies_main_fork_and_changed_pr(self):
        for key, field, value in (("base", "ref", "main"), ("head", "repo", {"id": 2}),
                                  ("head", "sha", "other"), ("base", "sha", "other")):
            pr = copy.deepcopy(self.pr)
            pr[key][field] = value
            self.assertFalse(eligible(self.run, self.job, pr, dev_sha="def"))

    def test_pr_requires_live_dev_base(self):
        for live in (None, "", "other"):
            with self.subTest(live=live):
                self.assertFalse(eligible(self.run, self.job, self.pr, dev_sha=live))
        run = copy.deepcopy(self.run)
        run["pull_requests"][0]["base"]["sha"] = "stale"
        self.assertFalse(eligible(run, self.job, self.pr, dev_sha="def"))

    def test_push_only_current_dev(self):
        run = {**self.run, "event": "push", "head_branch": "dev"}
        self.assertTrue(eligible(run, self.job, dev_sha="abc"))
        self.assertFalse(eligible(run, self.job, dev_sha="other"))
        self.assertFalse(eligible({**run, "head_branch": "main"}, self.job, dev_sha="abc"))


    def test_authorize_refreshes_pr_base(self):
        import base64
        from unittest.mock import patch
        import controller

        pr = {**self.pr, "merge_commit_sha": "merge"}
        workflow = (controller.HERE.parent.parent / ".github/workflows/offline.yml").read_bytes()
        live = ["def"]
        def api(path):
            if path.endswith("/pulls/1"):
                return pr
            if path.endswith("/git/ref/heads/dev"):
                if isinstance(live[0], Exception):
                    raise live[0]
                return {"object": {"sha": live[0]}}
            if path.endswith("/compare/def...abc"):
                return {"status": "ahead", "base_commit": {"sha": "def"}, "merge_base_commit": {"sha": "def"}}
            if path.endswith("/git/commits/merge"):
                return {"sha": "merge", "parents": [{"sha": "def"}, {"sha": "abc"}]}
            if "/contents/" in path:
                return {"encoding": "base64", "content": base64.b64encode(workflow).decode()}
            raise AssertionError(path)
        with patch.object(controller, "trusted_repo"), patch.object(controller, "api", side_effect=api) as mock_api:
            expected = controller.authorize(self.run, self.job)
            self.assertEqual(expected["GITHUB_SHA"], "merge")
            self.assertEqual(expected["GITHUB_WORKFLOW_REF"],
                             "tyree88/jitaa/.github/workflows/offline.yml@refs/pull/1/merge")
            self.assertTrue(all(c.args[0].startswith("repos/tyree88/jitaa/")
                                for c in mock_api.call_args_list))
            mock_api.reset_mock()
            live[0] = "new"
            self.assertIsNone(controller.authorize(self.run, self.job))
            self.assertFalse(any("/contents/" in c.args[0] for c in mock_api.call_args_list))
            live[0] = RuntimeError("unavailable")
            with self.assertRaises(RuntimeError):
                controller.authorize(self.run, self.job)


if __name__ == "__main__":
    unittest.main()
