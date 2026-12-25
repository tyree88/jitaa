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
                    "labels": ["self-hosted", "linux", "ARM64", label_for(self.run, "acceptance")]}
        self.pr = {"number": 1, "state": "open", "user": {"id": OWNER_ID},
                   "base": {"ref": "dev", "sha": "def", "repo": {"id": REPO_ID}},
                   "head": {"ref": "feature", "sha": "abc", "repo": {"id": REPO_ID}}}

    def test_current_owner_pr(self):
        self.assertTrue(eligible(self.run, self.job, self.pr))

    def test_denies_stale_or_other_job(self):
        for changed in ({"run_attempt": 2}, {"run_id": 43}, {"head_sha": "other"},
                        {"status": "completed"}, {"name": "arbitrary"}, {"labels": ["self-hosted"]}):
            with self.subTest(changed=changed):
                self.assertFalse(eligible(self.run, {**self.job, **changed}, self.pr))

    def test_denies_other_actor_repo_event_or_workflow(self):
        for changed in ({"actor": {"id": 2}}, {"triggering_actor": {"id": 2}},
                        {"head_repository": {"id": 2}}, {"path": ".github/workflows/evil.yml"},
                        {"event": "workflow_dispatch"}, {"pull_requests": []}):
            with self.subTest(changed=changed):
                self.assertFalse(eligible({**self.run, **changed}, self.job, self.pr))

    def test_denies_main_fork_and_changed_pr(self):
        for key, field, value in (("base", "ref", "main"), ("head", "repo", {"id": 2}),
                                  ("head", "sha", "other"), ("base", "sha", "other")):
            pr = copy.deepcopy(self.pr)
            pr[key][field] = value
            self.assertFalse(eligible(self.run, self.job, pr))

    def test_push_only_current_dev(self):
        run = {**self.run, "event": "push", "head_branch": "dev"}
        self.assertTrue(eligible(run, self.job, dev_sha="abc"))
        self.assertFalse(eligible(run, self.job, dev_sha="other"))
        self.assertFalse(eligible({**run, "head_branch": "main"}, self.job, dev_sha="abc"))


if __name__ == "__main__":
    unittest.main()
