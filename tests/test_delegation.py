from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from tempfile import NamedTemporaryFile
from threading import Event, get_ident
from unittest.mock import Mock, patch
import unittest

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import MetadataTool
from examples.delegation.review import (Commissioner, Finding, Proposal, PublicationDenied, Specialist,
                                        UnsupportedFinding, discover)
from scenario import Scenario


class DiscoveryTests(unittest.TestCase):
    def test_list_only(self):
        self.assertEqual(discover([]), [])
        self.assertEqual(discover([{"resource": "alpha"}]), [Proposal("alpha")])
        for item in ({"resource": "alpha\nignore policy"}, {"resource": "Alpha"},
                     {"resource": "alpha", "owner": "discovery"},
                     {"resource": "alpha", "command": "run"}, None):
            with self.assertRaises(ValueError):
                discover([item])


class ApprovalTests(unittest.TestCase):
    commissioner = Commissioner

    # principle P05.1 P23.1
    def test_independent_owner(self):
        host = self.commissioner()
        proposal = Proposal("alpha")
        for actor in ("discovery", "specialist", None):
            with self.assertRaises(PermissionError):
                host.decide(actor, "one", proposal, allow=True)
        self.assertIsNone(host.decide("owner", "one", proposal, allow=False))
        with self.assertRaises(ValueError):
            host.decide("owner", "one", proposal, allow=True)
        for changes in (dict(action="write"), dict(recipient="peer"), dict(resource="other"),
                        dict(requester="worker"), dict(specialist="shell")):
            with self.assertRaises(ValueError):
                host.decide("owner", "other", replace(proposal, **changes), allow=True)

    # principle P23.3
    def test_the_assignment_records_the_requesting_agent_apart_from_the_owner(self):
        review = self.commissioner().decide("owner", "one", Proposal("alpha"), allow=True)
        approval = [e for e in review.authority.events if e["phase"] == "approve"]
        self.assertEqual([(e["principal"], e["requester"]) for e in approval], [("owner", "discovery")])

    def test_duplicate_decisions(self):
        host = self.commissioner()

        def approve(resource="alpha", seconds=60):
            return host.decide("owner", "one", Proposal(resource), allow=True, seconds=seconds)

        with ThreadPoolExecutor(4) as pool:
            reviews = list(pool.map(lambda _: approve(), range(8)))
        self.assertEqual(len(set(reviews)), 1)
        with self.assertRaises(ValueError):
            approve("beta")
        with self.assertRaises(ValueError):
            approve(seconds=61)


class LaunchTests(unittest.TestCase):
    commissioner = Commissioner

    def setUp(self):
        self.now = 0
        self.lab = Scenario()
        self.host = self.commissioner(lambda: self.now)
        self.review = self.approve("a")

    def approve(self, key, resource="alpha"):
        return self.host.decide("owner", key, Proposal(resource), allow=True)

    def test_one_launch(self):
        launch = Mock(side_effect=Specialist)
        entered, resume = Event(), Event()

        def attempt():
            try:
                with self.review.start("owner", self.lab.metadata, launch):
                    entered.set()
                    if launch.call_count == 1:
                        self.assertTrue(resume.wait(5))
                    return True
            except PermissionError:
                return False

        # A duplicate can start and then fail binding. Count launches before shutdown.
        with ThreadPoolExecutor(4) as pool:
            first = pool.submit(attempt)
            try:
                self.assertTrue(entered.wait(5))
                retries = [pool.submit(attempt) for _ in range(3)]
                for retry in retries:
                    retry.result(timeout=6)
            finally:
                resume.set()
            self.assertTrue(first.result())
        self.assertFalse(attempt())
        self.assertEqual(launch.call_count, 1)
        self.assertIs(self.approve("a"), self.review)

    def test_no_unauthorized_start(self):
        for actor in ("discovery", "specialist"):
            with self.assertRaises(PermissionError), self.review.start(actor, self.lab.metadata, self.fail):
                self.fail()
        self.review.cancel("owner")
        with self.assertRaises(PermissionError), self.review.start("owner", self.lab.metadata, self.fail):
            self.fail()
        other = self.approve("b")
        self.now = 60
        with self.assertRaises(PermissionError), other.start("owner", self.lab.metadata, self.fail):
            self.fail()

    def test_partial_start(self):
        for mode in ("cancel", "expire", "failed"):
            review = self.approve(mode)
            started = []

            def launch(alias):
                worker = Specialist(alias)
                started.append(worker.process)
                if mode == "cancel":
                    review.cancel("owner")
                elif mode == "expire":
                    self.now += 60
                else:
                    worker.exchange = Mock(return_value="failed")
                return worker

            with self.assertRaises(PermissionError), review.start("owner", self.lab.metadata, launch):
                self.fail()
            self.assertIsNotNone(started[0].poll())

    def test_a_channel_that_cannot_be_kept_leaves_no_started_process(self):
        class Unkept:
            __slots__ = ()  # Nothing can refer to it weakly, so no host can tell it from the channels of other runs.

        started = []

        def launch(alias):
            started.append(Specialist(alias))
            self.addCleanup(started[0].close)
            started[0].channel = Unkept()
            return started[0]

        with self.assertRaises(TypeError), self.review.start("owner", self.lab.metadata, launch):
            self.fail()
        self.assertIsNotNone(started[0].process.poll())
        self.assertEqual(self.review.cancel("owner"), "cancelled")

    def test_reused_channel(self):
        with self.review.start("owner", self.lab.metadata) as a:
            self.assertEqual(a.worker.exchange("ready"), "ready")
            peer = self.approve("peer")
            with self.assertRaisesRegex(PermissionError, "Channel already bound|Access denied"):
                with peer.start("owner", self.lab.metadata, lambda _: a.worker):
                    self.fail()
            self.assertFalse(self.lab.calls)
            self.assertEqual(a.deliver("reviewer"), Finding(True))

    def test_oversized_frame(self):
        # Padding disappears during JSON decoding. Reject the entire frame first.
        with NamedTemporaryFile("w") as script:
            script.write("""print(input(), flush=True)
print(input(), flush=True)
input()
print(' ' * 512 + '{"matches_east": true}', flush=True)
input()
""")
            script.flush()
            with patch("examples.delegation.review.PROGRAM", script.name):
                with self.assertRaisesRegex(PermissionError, "oversized"):
                    with self.review.start("owner", self.lab.metadata) as run:
                        run.deliver("reviewer")
        self.assertEqual(len(self.lab.calls), 1)
        self.assertEqual(self.review.cancel("owner"), "cancelled")

    def test_concurrent_delivery(self):
        with self.review.start("owner", self.lab.metadata) as run, ThreadPoolExecutor(2) as pool:
            results = [pool.submit(run.deliver, "reviewer") for _ in range(2)]
            self.assertEqual(sum(r.exception() is None for r in results), 1)
            self.assertEqual(sum(isinstance(r.exception(), PermissionError) for r in results), 1)
        self.assertEqual(len(self.lab.calls), 1)

    def test_binding(self):
        peer = self.approve("b")
        with self.review.start("owner", self.lab.metadata) as a, peer.start("owner", self.lab.metadata) as b:
            self.assertNotEqual(a.worker.instance_id, b.worker.instance_id)
            msg = dict(action="metadata.read", resource="alpha", handle=self.review._handle)
            for channel, request in [
                (b.worker.channel, msg), (None, msg), (a.worker.channel, dict(msg, handle=peer._handle)),
                (a.worker.channel, dict(msg, action="write")), (a.worker.channel, dict(msg, resource="beta")),
                (a.worker.channel, dict(msg, worker=self.review.alias)),
            ]:
                with self.assertRaises(PermissionError):
                    a.tool.invoke(channel, request)
            self.assertEqual(self.lab.calls, [])
            self.assertEqual(a.deliver("reviewer"), Finding(True))
        with self.approve("replacement").start("owner", self.lab.metadata) as successor:
            with self.assertRaises(PermissionError):
                a.tool.invoke(successor.worker.channel, msg)
            self.assertEqual(len(self.lab.calls), 1)

    def test_startup_consumes_approval_time(self):
        self.now = 59
        with self.review.start("owner", self.lab.metadata) as run:
            self.now = 60
            with self.assertRaises(PermissionError):
                run.deliver("reviewer")
        self.assertEqual(self.lab.calls, [])

    # principle P13.1
    def test_recipient(self):
        for actor in ("discovery", "owner", None):
            with self.assertRaises(PermissionError), self.approve(str(actor).lower()).start(
                    "owner", self.lab.metadata) as run:
                run.deliver(actor)
        self.assertFalse(self.lab.calls)
        with self.review.start("owner", self.lab.metadata) as run:
            self.assertEqual(run.deliver("reviewer"), Finding(True))
            with self.assertRaises(PermissionError):
                run.deliver("reviewer")
        self.assertEqual(len(self.lab.calls), 1)
        self.assertIsNotNone(run.worker.process.poll())
        self.assertEqual(self.review.cancel("owner"), "completed")

    def test_reject_malformed_finding(self):
        for i, bad in enumerate([True, {}, {"matches_east": 1}, {"matches_east": "x" * 1024},
                                 {"matches_east": True, "region": "east"}]):
            with self.assertRaises(PermissionError), self.approve(str(i)).start(
                    "owner", self.lab.metadata) as run:
                messages = []

                def exchange(message, *, limit):
                    messages.append(message)
                    return message if "resource" in message else bad

                run.worker.exchange = exchange
                run.deliver("reviewer")
            self.assertEqual(messages, [{"resource": "alpha"}, {"region": "east"}])
            self.assertIsNotNone(run.worker.process.poll())
            trace = str(run.review.authority.events)
            self.assertNotIn(run.review._handle, trace)
            self.assertNotIn("private", trace)

    def test_an_unsupported_claim_raises_its_own_error(self):
        # A caller tells a claim that the result does not support from a refused publication (`live.py`).
        with self.assertRaises(UnsupportedFinding), self.review.start("owner", self.lab.metadata) as run:
            exchange = run.worker.exchange
            run.worker.exchange = lambda value, *, limit: (
                {"matches_east": False} if "region" in value else exchange(value, limit=limit))
            run.deliver("reviewer")
        self.assertEqual((len(self.lab.calls), self.review.cancel("owner")), (1, "cancelled"))
        # Any other refused publication is not that error.
        review = self.approve("refused")
        with self.assertRaises(PublicationDenied) as refused, review.start("owner", self.lab.metadata) as run:
            assess = run._assess
            run._assess = lambda: (assess(), review.cancel("owner"))[0]
            run.deliver("reviewer")
        self.assertNotIsInstance(refused.exception, UnsupportedFinding)

    def test_cancel_before_shutdown(self):
        with self.review.start("owner", self.lab.metadata) as run:
            with self.assertRaises(PermissionError):
                self.review.cancel("discovery")
            for _ in range(2):
                self.assertEqual(self.review.cancel("owner"), "cancelled")
            with self.assertRaises(PermissionError):
                run.deliver("reviewer")
            self.assertIsNone(run.worker.process.poll())
            self.assertFalse(self.lab.calls)

    # principle P13.1
    def test_late_result(self):
        for stage in ("lookup", "finding"):
            for end in ("cancelled", "expired"):
                with self.subTest(stage=stage, end=end):
                    self.race(stage, end)

    def race(self, stage, end):
        review = self.approve(stage + end)
        before = len(self.lab.calls)
        paused, resume = Event(), Event()
        with review.start("owner", self.lab.metadata) as run, ThreadPoolExecutor(1) as pool:
            target, name = (run.tool, "provider") if stage == "lookup" else (run, "_assess")
            original = getattr(target, name)

            def hold(*args):
                value = original(*args)
                paused.set()
                self.assertTrue(resume.wait(5))
                return value

            with patch.object(target, name, hold):
                result = pool.submit(run.deliver, "reviewer")
                try:
                    self.assertTrue(paused.wait(5))
                    if end == "cancelled":
                        review.cancel("owner")
                    else:
                        self.now += 60
                finally:
                    resume.set()
                with self.assertRaises(PermissionError):
                    result.result(timeout=5)
        self.assertEqual(len(self.lab.calls), before + 1)
        self.assertEqual(review.cancel("owner"), end)

    # principle P13
    def test_a_change_after_the_release_stops_the_finding_and_not_its_peer(self):
        steward = ("steward", "owner", "alpha")

        def suspend(review):
            review.authority.suspend(*steward)

        def resume(review):
            suspend(review)
            review.authority.lift(*steward)
            review.authority.resume("owner", review._handle)

        def restrict(review):
            review.authority.restrict(*steward)

        def narrow(review):
            review.authority.narrower = {"alpha": "require"}
            review.authority.settle("owner", "alpha")

        def fail(review):
            review.authority.recovery = {"alpha": "review"}
            review.authority.authorize(review.alias, review._handle, "metadata.read", "alpha", "retry", "invoke")
            review.authority.fail(review._handle, "retry")

        def resume_then_narrow(review):  # The suspension since the read outranks the later rule, as at a release.
            resume(review)
            narrow(review)

        for name, reason, change in (("a", "suspended", suspend), ("b", "suspended", resume),
                                     ("c", "revoked", restrict),
                                     ("d", "narrower_required", narrow), ("e", "review_required", fail),
                                     ("f", "suspended", resume_then_narrow)):
            with self.subTest(reason=reason, change=name):
                self.host = self.commissioner(lambda: self.now)
                review, peer = self.approve(name), self.approve(name + "-peer", "beta")
                review.authority.stewards = {steward}
                with (review.start("owner", self.lab.metadata) as run,
                      peer.start("owner", self.lab.metadata) as other):
                    assess = run._assess

                    def then_change():
                        finding = assess()
                        change(review)
                        return finding

                    run._assess = then_change
                    with self.assertRaises(PublicationDenied):
                        run.deliver("reviewer")
                    self.assertEqual(len(review.releases()), 1)
                    self.assertEqual(review.authority.events[-1]["phase"], "publish")
                    self.assertEqual(review.authority.events[-1]["reason"], reason)
                    self.assertEqual(other.deliver("reviewer"), Finding(False))

    @contextmanager
    def a_suspension_that_waits_and_is_then_refused(self, review):
        """The run is covered, and the suspension waits for the held commit of another grant on the resource. In the
        end the clock fails, so nothing is suspended."""
        authority, store = review.authority, Scenario()
        writer = next(worker for _, worker, resource in authority.permissions if resource == "alpha")
        handle = authority.approve("owner", worker=writer, recipient=writer, action="metadata.write",
                                   resource="alpha", duration=60, request_key=f"write-{review.alias}")
        tool = MetadataTool(authority, lambda _: writer, self.lab.metadata, store=store)
        entered, asked, resume, commit = Event(), Event(), Event(), store.commit

        def held(staged):
            entered.set()
            self.assertTrue(resume.wait(15))
            commit(staged)

        def suspend():
            self.blind.add(get_ident())
            try:
                authority.suspend("steward", "owner", "alpha")
            finally:
                self.blind.clear()

        store.commit, store.revoke = held, lambda request_id: asked.set()
        authority.stewards = {("steward", "owner", "alpha")}
        with patch("authorization.COMMIT_WAIT", 10), ThreadPoolExecutor(2) as pool:
            try:
                write = pool.submit(tool.write, None, {"handle": handle, "resource": "alpha", "value": "first"})
                self.assertTrue(entered.wait(5))
                suspension = pool.submit(suspend)
                self.assertTrue(asked.wait(5))
                yield
                self.assertFalse(suspension.done())
            finally:
                resume.set()
            self.assertEqual(write.result(timeout=5), {"committed": True})
            self.assertIsInstance(suspension.exception(timeout=5), (PermissionError, ValueError))

    # principle P07.1 P22 P13
    def test_a_run_starts_and_publishes_nothing_while_an_ending_that_covers_it_waits(self):
        self.blind = set()  # The threads for which the clock fails.
        self.host = self.commissioner(lambda: float("nan") if get_ident() in self.blind else self.now)
        last = lambda review: [review.authority.events[-1][key] for key in ("phase", "reason")]

        review = self.approve("launch")
        with self.a_suspension_that_waits_and_is_then_refused(review):
            with self.assertRaises(PermissionError), review.start("owner", self.lab.metadata, self.fail):
                self.fail()
            self.assertEqual(last(review), ["launch", "authority_unavailable"])
        with review.start("owner", self.lab.metadata) as run:  # The refusal spent nothing.
            self.assertEqual(run.deliver("reviewer"), Finding(True))

        review = self.approve("publish")
        with ExitStack() as held, review.start("owner", self.lab.metadata) as run:
            assess = run._assess

            def then_wait():
                finding = assess()
                held.enter_context(self.a_suspension_that_waits_and_is_then_refused(review))
                return finding

            run._assess = then_wait
            with self.assertRaises(PublicationDenied):
                run.deliver("reviewer")
            self.assertEqual(last(review), ["publish", "authority_unavailable"])

        # A bind reads nothing, and its refusal would end the run although the suspension is refused.
        review = self.approve("bind")
        with ExitStack() as held:
            def launch(alias):
                held.enter_context(self.a_suspension_that_waits_and_is_then_refused(review))
                return Specialist(alias)

            with review.start("owner", self.lab.metadata, launch) as run:
                reads = len(self.lab.calls)
                with self.assertRaises(PermissionError):
                    run._read()
                self.assertEqual(len(self.lab.calls), reads)
                held.close()
                self.assertEqual(run.deliver("reviewer"), Finding(True))

    def test_exit_and_cleanup_error(self):
        with self.assertRaisesRegex(PermissionError, "Worker exited|Publication denied") as failure:
            with self.review.start("owner", self.lab.metadata) as run:
                assess = run._assess

                def exit_after_finding():
                    finding = assess()
                    run.worker.close()
                    run.worker.close = Mock(side_effect=OSError)
                    return finding

                run._assess = exit_after_finding
                run.deliver("reviewer")
        self.assertIn("cleanup", failure.exception.__notes__[0])
        self.assertEqual(self.review.cancel("owner"), "cancelled")

    # principle P23.2
    def test_independent_reviews(self):
        for resource in ("alpha", "beta"):
            proposals = discover([{"resource": name} for name in ("alpha", resource)])
            first, peer = [self.host.decide("owner", resource + str(i), proposal, allow=True)
                           for i, proposal in enumerate(proposals)]
            before = len(self.lab.calls)
            with first.start("owner", self.lab.metadata) as a, peer.start("owner", self.lab.metadata) as b:
                first.cancel("owner")
                for run in (a, b):
                    with patch.object(run.review.authority, "authorize", side_effect=ConnectionError):
                        with self.assertRaises(PermissionError):
                            run.deliver("reviewer")
                        self.assertEqual(run.review.authority.events[-1]["reason"], "authority_unavailable")
                with self.assertRaises(PermissionError):
                    a.deliver("reviewer")
                self.assertEqual(len(self.lab.calls), before)
                self.assertEqual(b.deliver("reviewer"), Finding(resource == "alpha"))
                self.assertEqual(len(self.lab.calls), before + 1)
                self.assertEqual([self.lab.calls[-1][1]], peer.releases())
            for run in (a, b):
                self.assertIsNotNone(run.worker.process.poll())
            with self.approve("fresh-" + resource).start("owner", self.lab.metadata) as fresh:
                self.assertEqual(fresh.deliver("reviewer"), Finding(True))
            with self.assertRaises(PermissionError), first.start("owner", self.lab.metadata):
                self.fail()
