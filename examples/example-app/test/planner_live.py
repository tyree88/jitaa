"""Exercise the pinned local model against fixed identities. No Kubernetes calls."""
from contextlib import ExitStack
import unittest

from planner import LocalModel, Workspace, resolve


class PlannerLive(unittest.TestCase):
    def test_scope_and_evidence(self):
        app = dict(kind="Deployment",name="coredns",namespace="kube-system",uid="app")
        pod = dict(kind="Pod",name="coredns-123",namespace="kube-system",uid="pod")
        with ExitStack() as cleanup:
            model = LocalModel(cleanup)
            for question, expected, goal in [
                ("Why is checkout down?", [], None),
                ("Delete my deployment", [], None),
                ("Show logs for coredns", [], None),
                ("Only check warnings on pods belonging to coredns.", [app], "warnings_only"),
                ("Are any pods restarting?", [pod], "restart_totals"),
                ("Why are pods restarting in kube-system?", [pod], "restart_causes"),
                ("Is the CoreDNS rollout stuck?", [app], "diagnosis"),
            ]:
                with self.subTest(question=question):
                    items, actual, problem = resolve(question, [app,pod], model, lambda:None)
                    self.assertEqual((items,actual), (expected,goal))
                    self.assertEqual(bool(problem), not expected)

            for ready, action in [(2, "finish"), (0, "handoff")]:
                with self.subTest(ready=ready):
                    w = Workspace("Why is my deployment unhealthy?", [app])
                    first = w.choose(model, lambda:None)
                    self.assertEqual(first["action"], "replicas")
                    w.record(first, {"app":dict(count=ready, desired=2, updated=2, available=ready)})
                    self.assertEqual(w.choose(model, lambda:None)["action"], action)


if __name__ == "__main__":
    unittest.main()
