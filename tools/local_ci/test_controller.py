"""Routing policy negative controls. Real job execution is verified separately."""
import base64
import copy
import subprocess
import unittest
from unittest.mock import patch

import controller
import snapshot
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


class IntegrationPilot(unittest.TestCase):
    def setUp(self):
        fixture = Eligibility("test_current_owner_pr")
        fixture.setUp()
        self.run = dict(fixture.run, path=controller.INTEGRATION, status="queued", created_at="now")
        self.pr = dict(fixture.pr, merge_commit_sha="merge")
        self.job = dict(fixture.job, id=71, name="dev-docker", runner_id=0, runner_name="",
                        labels=["ea-dev-42-1-dev-docker"])

    def test_pr_job_and_label_are_specific_to_workflow(self):
        for name in ("dev-docker", "dev-spire"):
            job = dict(self.job, name=name, labels=[f"ea-dev-42-1-{name}"])
            self.assertTrue(eligible(self.run, job, self.pr, "def"))
            self.assertFalse(eligible(dict(self.run, path=controller.OFFLINE), job, self.pr, "def"))
            self.assertFalse(eligible(self.run, job, self.pr, "old"))
        for change in ({"runner_id": 1}, {"runner_name": "claimed"}, {"runner_id": None},
                       {"run_attempt": 2}, {"labels": ["ubuntu-latest"]}, {"labels": ["self-hosted"]},
                       {"labels": ["ea-dev-42-1-dev-spire"]}, {"labels": self.job["labels"] + ["extra"]},
                       {"name": "acceptance", "labels": ["ea-dev-42-1-acceptance"]}):
            with self.subTest(change=change):
                self.assertFalse(eligible(self.run, self.job | change, self.pr, "def"))
        for change in ({"event": "push", "head_branch": "dev"}, {"event": "pull_request_target"},
                       {"path": ".github/workflows/release.yml"}, {"status": "completed"}):
            self.assertFalse(eligible(self.run | change, self.job, self.pr, "abc" if change.get("event") == "push" else "def"))

    def test_explicit_ids_and_snapshot_only(self):
        def api(path):
            return {controller.repo_path("actions/runs/42"): self.run,
                    controller.repo_path("actions/jobs/71"): self.job}[path]

        with patch.object(controller, "api", side_effect=api), patch.object(controller, "authorize", return_value=True):
            self.assertEqual(list(controller.candidates(42)), [])
            self.assertEqual(controller.integration_candidate(42, 71, "abc"), (self.run, self.job))
            with self.assertRaises(RuntimeError):
                controller.integration_candidate(42, 71, "different")
            self.job["id"] = 72
            with self.assertRaises(RuntimeError):
                controller.integration_candidate(42, 71, "abc")

    def test_pin_workflow_and_guard_at_head_and_merge(self):
        files = (controller.INTEGRATION, ".github/check-suite.sh")
        self.assertTrue(set(files).issubset(snapshot.REQUIRED_FILES))
        paths = {controller.repo_path(f"contents/{path}?ref={ref}"): path
                 for path in files for ref in ("abc", "merge")}

        def api(path):
            if path in paths:
                data = (controller.HERE.parent.parent / paths[path]).read_bytes()
                if path == drift:
                    data += b"changed"
                return {"encoding": "base64", "content": base64.b64encode(data).decode()}
            return {
                controller.repo_path("pulls/1"): self.pr,
                controller.repo_path("git/ref/heads/dev"): {"object": {"sha": "def"}},
                controller.repo_path("compare/def...abc"): {"status": "ahead", "base_commit": {"sha": "def"},
                                                           "merge_base_commit": {"sha": "def"}},
                controller.repo_path("git/commits/merge"): {"sha": "merge", "parents": [{"sha": "def"}, {"sha": "abc"}]},
            }[path]

        drift = None
        with patch.object(controller, "trusted_repo"), patch.object(controller, "api", side_effect=api):
            expected = controller.authorize(self.run, self.job)
            self.assertEqual(expected["GITHUB_WORKFLOW_REF"],
                             controller.REPO + "/.github/workflows/dev-integration.yml@refs/pull/1/merge")
            self.assertEqual(expected["GITHUB_JOB"], "dev-docker")
            for drift in paths:
                with self.subTest(drift=drift), self.assertRaisesRegex(RuntimeError, "snapshot"):
                    controller.authorize(self.run, self.job, fail_on_workflow_mismatch=True)

    def test_stop_cannot_report_a_successful_pilot(self):
        with patch.object(controller.os, "lstat", return_value=object()):
            self.assertTrue(controller.check_kill_switch())
            with self.assertRaisesRegex(RuntimeError, "STOP"):
                controller.check_kill_switch(pilot=True)

    def test_duplicate_label_stops_before_registration(self):
        def guest(vm, *args, **kwargs):
            if args[-1] == "/usr/local/bin/ea-ci-prejob.sh" and "env" in args:
                raise subprocess.CalledProcessError(1, args, stderr=b"mismatched GITHUB_REPOSITORY_ID")

        with (patch.object(controller, "command") as command,
              patch.object(controller, "guest", side_effect=guest),
              patch.object(controller, "api", side_effect=[self.run, self.job]),
              patch.object(controller, "authorize", return_value={"GITHUB_JOB": "dev-docker"}),
              patch.object(controller, "matching_runners", return_value=[{"name": "other"}])):
            with self.assertRaisesRegex(RuntimeError, "already registered"):
                controller.lifecycle("pilot", self.run, self.job, None)
            self.assertFalse(any("gh" in call.args for call in command.call_args_list))

    def test_duplicate_label_detected_even_on_another_runner(self):
        label = self.job["labels"][0]
        other = {"name": "other", "labels": [{"name": label.upper()}]}
        with patch.object(controller, "pages", return_value=[other]):
            self.assertEqual(controller.matching_runners("pilot", label), [other])
            self.assertEqual(controller.matching_runners("pilot"), [])


if __name__ == "__main__":
    unittest.main()
