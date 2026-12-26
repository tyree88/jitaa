import base64
import unittest
from unittest.mock import patch

import controller
import test_controller


class MergeSnapshot(unittest.TestCase):
    def test_checkout_parents_match_current_base_and_head(self):
        fixture = test_controller.Eligibility("test_current_owner_pr")
        fixture.setUp()
        pr = {**fixture.pr, "merge_commit_sha": "merge"}
        workflow = (controller.HERE.parent.parent / ".github/workflows/offline.yml").read_bytes()
        parents = [["def", "abc"]]
        commit_sha = ["merge"]
        def api(path):
            if path.endswith("/pulls/1"):
                return pr
            if path.endswith("/git/ref/heads/dev"):
                return {"object": {"sha": "def"}}
            if path.endswith("/compare/def...abc"):
                return {"status": "ahead", "base_commit": {"sha": "def"}, "merge_base_commit": {"sha": "def"}}
            if path.endswith("/git/commits/merge"):
                if isinstance(commit_sha[0], Exception):
                    raise commit_sha[0]
                raw_parents = None if parents[0] is None else [{"sha": sha} for sha in parents[0]]
                return {"sha": commit_sha[0], "parents": raw_parents}
            if "/contents/" in path:
                return {"encoding": "base64", "content": base64.b64encode(workflow).decode()}
            raise AssertionError(path)
        with patch.object(controller, "trusted_repo"), patch.object(controller, "api", side_effect=api):
            self.assertEqual(controller.authorize(fixture.run, fixture.job)["GITHUB_SHA"], "merge")
            for invalid in (["old", "abc"], ["def", "old"], ["abc", "def"], ["def"], ["def", "abc", "extra"], None):
                with self.subTest(parents=invalid):
                    parents[0] = invalid
                    self.assertIsNone(controller.authorize(fixture.run, fixture.job))
            parents[0] = ["def", "abc"]
            for invalid_sha in ("other", None):
                commit_sha[0] = invalid_sha
                self.assertIsNone(controller.authorize(fixture.run, fixture.job))
            commit_sha[0] = RuntimeError("commit unavailable")
            with self.assertRaises(RuntimeError):
                controller.authorize(fixture.run, fixture.job)
