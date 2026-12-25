import base64
import unittest
from unittest.mock import patch

import controller
import test_controller


class Ancestry(unittest.TestCase):
    def test_authorize_requires_current_dev_in_pr_head(self):
        fixture = test_controller.Eligibility("test_current_owner_pr")
        fixture.setUp()
        pr = {**fixture.pr, "merge_commit_sha": "merge"}
        workflow = (controller.HERE.parent.parent / ".github/workflows/offline.yml").read_bytes()
        comparison = [{"status": "diverged", "base_commit": {"sha": "def"}, "merge_base_commit": {"sha": "old"}}]
        def api(path):
            if path.endswith("/pulls/1"):
                return pr
            if path.endswith("/git/ref/heads/dev"):
                return {"object": {"sha": "def"}}
            if path.endswith("/compare/def...abc"):
                if isinstance(comparison[0], Exception):
                    raise comparison[0]
                return comparison[0]
            if path.endswith("/git/commits/merge"):
                return {"sha": "merge", "parents": [{"sha": "def"}, {"sha": "abc"}]}
            if "/contents/" in path:
                return {"encoding": "base64", "content": base64.b64encode(workflow).decode()}
            raise AssertionError(path)
        with patch.object(controller, "trusted_repo"), patch.object(controller, "api", side_effect=api):
            self.assertIsNone(controller.authorize(fixture.run, fixture.job))
            comparison[0] = {"status": "ahead", "base_commit": {"sha": "def"}, "merge_base_commit": {"sha": "def"}}
            self.assertEqual(controller.authorize(fixture.run, fixture.job)["GITHUB_SHA"], "merge")
            comparison[0] = {"status": "behind", "base_commit": {"sha": "def"}, "merge_base_commit": {"sha": "def"}}
            self.assertIsNone(controller.authorize(fixture.run, fixture.job))
            comparison[0] = {"status": "ahead", "base_commit": {"sha": "other"}, "merge_base_commit": {"sha": "def"}}
            self.assertIsNone(controller.authorize(fixture.run, fixture.job))
            comparison[0] = {"status": "ahead", "base_commit": {"sha": "def"}, "merge_base_commit": {"sha": "old"}}
            self.assertIsNone(controller.authorize(fixture.run, fixture.job))
            comparison[0] = {"status": "ahead", "base_commit": {"sha": "def"}}
            self.assertIsNone(controller.authorize(fixture.run, fixture.job))
            comparison[0] = RuntimeError("compare unavailable")
            with self.assertRaises(RuntimeError):
                controller.authorize(fixture.run, fixture.job)
