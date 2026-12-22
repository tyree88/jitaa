"""The Rust engine alone. A missing native extension must fail this suite."""

import json
import logging
import random
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import astuple
from inspect import isbuiltin
from itertools import product
from threading import Barrier, Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

import _ephemeral_authorization
import test_authorization
import test_broken_sdk
import workers
from _rust_authority import RustAuthority
from _sqlite_approval import _SQLiteApprovals
from authorization import Authority, Capability, MetadataTool, Request, Unconfirmed, binding
from scenario import LocalWorker, Scenario
from test_authorization import AuthorizationCases, EXAMPLE, LocalWorkerCases, MemoryClockCases
from test_broken_sdk import BrokenSDKCases

READ = dict(action="metadata.read", resource="alpha")


class Log(list):
    """A log that can refuse records."""

    refuses = False

    def append(self, event):
        if self.refuses:
            raise OSError("private-audit-detail")
        super().append(event)


class Counted:
    """Pass every call through to the compiled host, and count each kind it decides."""

    def __init__(self, native):
        self.native, self.decided = native, Counter()

    def __getattr__(self, call):
        method = getattr(self.native, call)

        def counted(*args):
            self.decided[call] += 1
            return method(*args)

        return counted


class Inspected(RustAuthority):
    """What the shared cases look at inside the Python host, read from the compiled one."""

    def __init__(self, *args, **policy):
        self.issued = []
        super().__init__(*args, **policy)
        assert type(self._host) is _ephemeral_authorization.Host and isbuiltin(self._host.authorize)
        self._host = Counted(self._host)

    def approve(self, *args, **fields):
        handle = super().approve(*args, **fields)
        if handle not in self.issued:
            self.issued.append(handle)
        return handle

    def held(self):
        return {handle: SimpleNamespace(state=self._host.native.state(handle)) for handle in self.issued}

    def pending(self, name):
        return self._host.native.pending()[name]

    _assignments = _requests = _handles = property(held)
    _owed = property(lambda self: [{"phase": phase} for phase in self.pending("owed")])
    _restrictions = property(lambda self: {tuple(entry.split("/")) for entry in self.pending("restrictions")})
    _asking = property(lambda self: set(self.pending("asking")))
    _ending = property(lambda self: set(self.pending("ending")))
    _commits_done = property(lambda self: self)

    def wait_for(self, check, limit):
        end = monotonic() + limit
        while not check() and monotonic() < end:
            sleep(0.001)
        return check()


for name in ("invoked", "committing", "late", "failing", "fences"):
    setattr(Inspected, f"_{name}", property(lambda self, name=name: dict.fromkeys(self.pending(name))))

# What the compiled host is asked to decide. The rest sets policy or reads back.
DECISIONS = {"approve", "read", "write", "authorize", "close", "surrender", "status", "resume", "restrict", "suspend",
             "lift", "review", "settle", "discover", "refuse", "fail", "committed", "commit_failed"}


class RustBrokenSDKTests(BrokenSDKCases, unittest.TestCase):
    engine = "rust"
    # Both replace a decision of the Python host, which this engine never asks for.
    NOT_SHARED = {
        "test_control_trusting_cached_allow_discloses_canary": "each Rust guard removed once (rust/README.md)",
        "test_outage_after_admission_and_stale_retry": "test_verifier_unavailable_at_release_withholds_result",
    }


class RustAuthorizationTests(LocalWorkerCases, MemoryClockCases, AuthorizationCases, unittest.TestCase):
    """The shared cases with Rust deciding and no Python decision behind it (#129)."""

    # Cases that steer the Python host from inside. Each names the check of the same rule on the Rust host.
    NOT_SHARED = {
        **dict.fromkeys((
            "test_a_log_that_approves_during_a_restriction_leaves_none_of_it_undone",
            "test_a_log_that_calls_back_into_the_host_records_an_ending_once",
            "test_a_restriction_made_while_a_grant_is_logged_still_applies",
        ), "test_a_log_or_clock_that_calls_the_host_back_is_refused"),
        "test_a_grant_cannot_be_recorded_without_a_usable_time": "tests.rs: only the host makes a record",
        "test_a_changed_registry_entry_denies_the_pinned_assignment":
            "tests.rs: a_version_never_changes_meaning_and_a_removed_one_is_refused",
        **dict.fromkeys((
            "test_an_interrupt_anywhere_in_an_approval_leaves_no_live_assignment_without_its_record",
            # Rust ends every assignment of a restriction in one call, which no interrupt can split.
            "test_an_interrupt_between_the_endings_of_a_restriction_loses_no_record",
        ), "test_an_interrupt_reaches_the_caller_after_the_decision"),
        "test_an_interrupt_while_the_store_is_asked_still_keeps_the_failure":
            "gate_tests.rs: an_unknown_outcome_blocks_the_next_use_of_that_assignment_only",
        "test_an_ending_asks_again_when_an_older_question_fails":
            "gate_tests.rs: an_ending_asks_again_when_an_older_question_fails",
        "test_a_write_started_while_an_ending_waits_is_waited_for_or_quarantined":
            "gate_tests.rs: a_write_started_while_an_ending_waits_is_waited_for_too",
        "test_outage_recovery_and_restart": "test_an_outage_denies_and_a_restart_forgets_every_handle",
        "test_pools_refuse_while_an_unbudgeted_assignment_is_live": "test_the_compiled_host_alone_decides_like_python",
    }
    # Requests under a preapproval and cases for broader authority. Rust refuses them all until #131.
    REFUSED = frozenset({
        "test_a_case_for_more_authority_grants_nothing_until_an_offer_is_freshly_approved",
        "test_a_change_that_restores_access_needs_its_record_first",
        "test_a_clock_fault_after_a_grant_commits_keeps_the_handle",
        "test_a_recommended_narrower_operation_leaves_the_choice_to_the_agent",
        "test_a_required_narrower_operation_blocks_broader_access_without_a_provider_call",
        "test_a_taken_offer_cannot_step_around_a_mandatory_review",
        "test_a_withdrawn_or_overtaken_offer_restores_nothing",
        "test_a_worker_cannot_flood_the_owner_queue",
        "test_an_explanation_alone_never_makes_an_exception",
        "test_an_owner_decision_reads_the_clock_once_and_any_fault_changes_nothing",
        "test_discovery_grants_nothing_and_reads_nothing",
        "test_discovery_keeps_its_policy_and_issues_nothing",
        "test_eligibility_is_not_a_grant",
        "test_every_outcome_short_of_a_grant_looks_the_same",
        "test_malformed_or_unverified_requests_are_denied",
        "test_naming_a_requester_changes_the_record_not_the_decision",
        "test_one_preapproval_issues_one_assignment",
        "test_only_an_owner_who_governs_a_case_sees_or_answers_it",
        "test_preapproved_request_obeys_restrictions_and_budgets",
        "test_preapproved_worker_requests_a_bounded_assignment",
        "test_request_survives_a_clock_fault_after_approval",
        "test_withdrawal_waits_for_a_request_in_progress",
        "test_worker_request_keys_never_reach_the_owner_keys",
    })
    # Shared cases that end before any decision: they check a shape, a digest or the provider itself.
    UNDECIDED = frozenset({
        "test_agent_identities_are_validated", "test_bounded_request", "test_digests_cover_name_version_and_fields",
        "test_provider_itself_allows_both_buckets", "test_recovery_policy_is_validated",
        "test_recovery_policy_names_known_resources", "test_steward_policy_names_real_actors_and_resources",
    })

    def open_authority(self):
        return Inspected(self.permissions, self.lab.clock)

    def bindings(self):
        return _ephemeral_authorization.Workers()

    def tearDown(self):
        decided = DECISIONS & set(self.auth._host.decided)
        name = self._testMethodName
        self.assertEqual(bool(decided), name not in self.UNDECIDED, f"{name}: Rust decided {sorted(decided)}")


for name in RustBrokenSDKTests.NOT_SHARED:
    setattr(RustBrokenSDKTests, name, None)
for name in (*RustAuthorizationTests.NOT_SHARED, *RustAuthorizationTests.REFUSED):
    setattr(RustAuthorizationTests, name, None)


class RustHostTests(unittest.TestCase):
    """The public API with Rust deciding, and the binding without the API."""

    REGION = Capability("region", 1, ("region",))
    GOOD = binding("good", {})
    STEWARD = ("organization", "organization", "alpha")
    ENDINGS = ("cancelled", "completed", "surrender", "restrict", "suspend", "status")
    TIMES = (0, 1, 5, 9, 10, 11, float("nan"), float("inf"), None)

    def setUp(self):
        self.lab = Scenario()
        self.owner, (self.a, self.b) = self.lab.owner, self.lab.workers
        self.owners = (self.owner, "backup")
        # An owner is matched against policy, so its name need not be an alias.
        self.permissions = {(o, w, r) for o in (*self.owners, "Alice Example") for w in (self.a, self.b)
                            for r in ("alpha", "beta")}
        self.auth = self.authority()

    def authority(self, **policy):
        return Authority(self.permissions, self.lab.clock, engine="rust", stewards=(self.STEWARD,),
                         capabilities=(self.REGION,), **policy)

    def bare(self, log):
        return _ephemeral_authorization.Host(self.permissions, log, self.lab.clock)

    def test_the_engine_is_chosen_once_and_never_falls_back(self):
        self.assertIs(type(self.auth), RustAuthority)
        self.assertIs(type(Authority(self.permissions, self.lab.clock)), Authority)
        with self.assertRaisesRegex(ValueError, "^Unknown authorization engine$"):
            Authority(self.permissions, self.lab.clock, engine="other")

        class Custom(Authority):
            """Its own decisions would be skipped, so it is not quietly replaced."""

        with self.assertRaisesRegex(ValueError, "^This authority has no Rust engine$"):
            Custom(self.permissions, self.lab.clock, engine="rust")
        with self.assertRaisesRegex(ValueError, "^This authority has no Rust engine$"):
            _SQLiteApprovals(engine="rust")  # SQLite keeps its own Python checks until #139.

    def test_the_compiled_host_alone_decides_approvals_like_python(self):
        # Two independent authorities see the same requests. The compiled host runs without the Python checks.
        python = Authority(self.permissions, lambda: self.now, capabilities=(self.REGION,))
        rust = _ephemeral_authorization.Host(self.permissions, [].append, lambda: self.now)
        rust.define([(self.REGION.reference, self.REGION.digest, self.REGION.fields)])
        changes = [{}, *({field: value} for field, values in {
            "worker": ("worker-b", "*", "", "a" * 65, "Worker-a"),
            "action": ("metadata.write", "write", "*", ""),
            "resource": ("beta", "gamma", "alpha ", "../alpha", "alph\u00e4", ""),
            "recipient": ("worker-b", "*"),
            "duration": (1, 300, 0, -1, 301, True, 1.5, "5", None, 2 ** 70),
            "request_key": ("key-2", "a" * 64, "a" * 65, "", "Key"),
            "reads": (1, 1000, 0, -1, 1001, True, 1.5, "1", 2 ** 70),
            "capability": ("region@1", "region@2", "region@01", "region@0", "region@1000", "region", "@1", "region@1@1"),
        }.items() for value in values)]
        nan, inf = float("nan"), float("inf")
        seen = {"python": {}, "rust": {}}
        outcomes = []
        # Each change meets a key other changes already used, and a key of its own.
        for owner, requester, now, (index, change), shared in product(
                (self.owner, "Alice Example", "unknown"), (None, self.owner, "discovery", "Bad Name", ""),
                (nan, None, 1e20, inf, 7, 9), enumerate(changes), (True, False)):
            self.now = now
            key = "shared" if shared else f"own-{index}"
            fields = {**EXAMPLE, "worker": self.a, "recipient": self.a, "request_key": key, **change}

            def by_python():
                handle = python.approve(owner, requester=requester, **fields)
                held = python._assignments[handle]
                return handle, held.reference, held.deadline, held.definition

            def by_rust():
                request = tuple({"reads": None, "capability": None, **fields}[f] for f in Request.__dataclass_fields__)
                return rust.approve(owner, requester, request)

            row = []
            for engine, decide in (("python", by_python), ("rust", by_rust)):
                try:
                    handle, reference, deadline, definition = decide()
                    # Random IDs differ between the runs, so compare which approval each one belongs to.
                    issued = seen[engine].setdefault((handle, reference), len(seen[engine]))
                    row.append((issued, deadline, definition))
                except (PermissionError, ValueError) as error:
                    row.append(PermissionError if isinstance(error, PermissionError) else ValueError)
            self.assertEqual(row[0], row[1], (owner, requester, now, change))
            outcomes.append(row[0])
        # Guard against a table that never approves, retries or refuses.
        approved = [outcome for outcome in outcomes if type(outcome) is tuple]
        self.assertGreater(len(outcomes), 5000)
        self.assertGreater(len(seen["rust"]), 20)
        self.assertGreater(len(approved), len(seen["rust"]))
        self.assertLessEqual({PermissionError, ValueError}, set(outcomes) - set(approved))
        self.assertLessEqual({None, self.REGION.digest}, {definition for _, _, definition in approved})


    def test_a_receipt_is_kept_by_rust_alone(self):
        fields = dict(EXAMPLE, action="metadata.write", reads=3, capability=self.REGION.reference)
        self.lab.now = 2
        handle = self.auth.approve("Alice Example", requester="discovery", **fields)
        self.lab.now = 5
        self.assertTrue(handle == self.auth.approve("Alice Example", requester="discovery", **fields), "retry changed handle")
        _, reference, deadline, definition = self.auth._host.approve(
            "Alice Example", "discovery", astuple(Request(**fields)))
        self.assertEqual((deadline, definition), (2 + EXAMPLE["duration"], self.REGION.digest))
        event, = self.auth.events
        self.assertEqual((event["assignment"], event["time"], event["requester"]), (reference, 2, "discovery"))
        self.assertNotIn(handle, json.dumps(self.auth.events))
        self.assertNotIn(handle, repr(vars(self.auth)))
        self.assertEqual(dict(self.auth._assignments), {})

    def test_the_first_of_any_two_endings_stays(self):
        final = {"surrender": "surrendered", "restrict": "revoked", "suspend": "suspended", "status": "active"}
        for first, second in product(self.ENDINGS, repeat=2):
            with self.subTest(first=first, second=second):
                auth = self.authority()
                handle = auth.approve(self.owner, **EXAMPLE)
                peer = auth.approve(self.owner, **dict(EXAMPLE, worker=self.b, recipient=self.b, resource="beta",
                                                       request_key="peer"))
                self.act(auth, handle, first)
                self.act(auth, handle, second)
                one, two = final.get(first, first), final.get(second, second)
                expected = one if one not in ("active", "suspended") else two if two != "active" else one
                self.assertEqual((auth._host.state(handle), auth._host.state(peer)), (expected, "active"))

    def act(self, auth, handle, act):
        """One public call by whoever may make it."""
        try:
            if act in ("cancelled", "completed"):
                auth.close(self.owner, handle, act)
            elif act in ("surrender", "status"):
                getattr(auth, act)(self.a, handle, "request")
            else:
                getattr(auth, act)(*self.STEWARD)
        except (PermissionError, ValueError):
            pass

    def test_racing_endings_agree_on_one_terminal_state(self):
        endings = [ending for ending in self.ENDINGS if ending not in ("suspend", "status")]
        for _ in range(40):
            auth = self.authority()
            handle, start = auth.approve(self.owner, **EXAMPLE), Barrier(len(endings))

            def end(ending):
                start.wait()
                self.act(auth, handle, ending)
                return auth._host.state(handle)

            with ThreadPoolExecutor(len(endings)) as pool:
                states = set(pool.map(end, endings))
            self.assertEqual(states, {auth._host.state(handle)})
            self.assertNotIn("active", states)
            ended = {event["phase"] for event in auth.events if event["assignment"] and event["decision"] == "allow"}
            self.assertEqual(len(ended - {"approve"}), 1)

    def test_only_the_named_caller_moves_an_assignment(self):
        auth, handle = self.auth, self.auth.approve(self.owner, **EXAMPLE)
        for actor in (self.b, "backup", self.owner, self.a, "Alice Example"):
            calls = {"close": lambda: auth.close(actor, handle, "cancelled"), "resume": lambda: auth.resume(actor, handle),
                     "surrender": lambda: auth.surrender(actor, handle, "r"), "status": lambda: auth.status(actor, handle, "r"),
                     "review": lambda: auth.review(actor, handle)}
            for name, call in calls.items():
                if actor != (self.a if name in ("surrender", "status") else self.owner):
                    with self.subTest(actor=actor, call=name), self.assertRaises(PermissionError):
                        call()
        for steward in (("owner", "organization", "alpha"), ("organization", "owner", "alpha"),
                        ("organization", "organization", "beta")):
            for call in (auth.restrict, auth.suspend, auth.lift):
                with self.assertRaises(PermissionError):
                    call(*steward)
        self.assertEqual(auth._host.state(handle), "active")
        self.assertIsNone(auth._host.state("unknown"))

    def test_an_outage_denies_and_a_restart_forgets_every_handle(self):
        auth, proof = self.auth, [self.a]

        def verify(_):
            if not proof:
                raise ConnectionError("private-verifier-detail")
            return proof[0]

        tool = MetadataTool(auth, verify, self.lab.metadata, store=self.lab)
        handle, writer = (auth.approve(self.owner, **dict(EXAMPLE, action=f"metadata.{key}", request_key=key))
                          for key in ("read", "write"))
        proof.clear()
        for call in (lambda: tool.invoke(None, dict(READ, handle=handle)),
                     lambda: tool.write(None, dict(handle=writer, resource="alpha", value="held"))):
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                call()
            self.assertEqual((auth.events[-1]["reason"], auth.events[-1]["decision"]), ("verifier_unavailable", "deny"))
        self.assertEqual((self.lab.calls, self.lab.writes), ([], []))
        proof.append(self.a)
        self.assertEqual(tool.invoke(None, dict(READ, handle=handle)), {"region": "east"})
        tool.authority = self.authority()
        with self.assertRaises(PermissionError):
            tool.invoke(None, dict(READ, handle=handle))
        fresh = tool.authority.approve(self.owner, **EXAMPLE)
        self.assertEqual(tool.invoke(None, dict(READ, handle=fresh)), {"region": "east"})

    def test_a_log_or_clock_that_calls_the_host_back_is_refused(self):
        # The host is deciding, so it cannot answer. It must neither wait for itself nor change under the decision.
        auth, handle = self.auth, self.auth.approve(self.owner, **EXAMPLE)
        calls = {
            "approve": lambda: auth.approve(self.owner, **EXAMPLE),
            "close": lambda: auth.close(self.owner, handle, "cancelled"),
            "restrict": lambda: auth.restrict(*self.STEWARD),
            "lift": lambda: auth.lift(*self.STEWARD),
            "resume": lambda: auth.resume(self.owner, handle),
            "authorize": lambda: auth.authorize(self.a, handle, "metadata.read", "alpha", "r", "invoke"),
            "stewards": lambda: setattr(auth, "stewards", ()),
            "discover": lambda: auth.discover(self.a, "alpha", "r"),
        }

        class Calling(list):
            def append(self, event):
                super().append(event)
                refused.append(attempt(call))

        def attempt(call):
            try:
                return call()
            except (ConnectionError, PermissionError) as error:
                return type(error)

        for name, call in calls.items():
            refused = []
            with self.subTest(call=name):
                auth.events = Calling()
                auth.authorize(self.a, handle, "metadata.read", "alpha", name, "invoke")
                auth.events = []
                auth.clock = lambda: refused.append(attempt(call)) or 0
                auth.authorize(self.a, handle, "metadata.read", "alpha", name, "release")
                auth.clock = self.lab.clock
                self.assertEqual(len(refused), 2)
                self.assertLessEqual(set(refused), {ConnectionError, PermissionError})
        self.assertEqual((auth._host.state(handle), auth.stewards), ("active", {self.STEWARD}))

    def test_an_interrupt_reaches_the_caller_after_the_decision(self):
        written, interrupts = [], True

        def log(event):
            if interrupts:
                raise KeyboardInterrupt
            written.append(event)

        host = self.bare(log)
        host.govern({self.STEWARD})
        request = lambda key: astuple(Request(**dict(EXAMPLE, request_key=key)))
        with self.assertRaises(KeyboardInterrupt):
            host.approve(self.owner, None, request("one"))
        interrupts, self.lab.now = False, None
        with self.assertRaises(ValueError):  # Without a reading, the host can only repeat an approval it holds.
            host.approve(self.owner, None, request("one"))
        self.lab.now = 0
        handles = [host.approve(self.owner, None, request(key))[0] for key in ("one", "two")]
        self.assertEqual(host.authorize("invoke", self.a, handles[1], "metadata.read", "alpha", "call-1"), "approved")
        interrupts = True
        with self.assertRaises(KeyboardInterrupt):  # The failure is kept. A later call must not get this interrupt.
            host.fail(handles[1], "call-1")
        self.assertEqual(host.pending()["owed"], ["failed"])
        with self.assertRaises(KeyboardInterrupt):
            host.restrict(*self.STEWARD, 0)
        self.assertEqual([host.state(handle) for handle in handles], ["revoked"] * 2)
        with self.assertRaises(KeyboardInterrupt):
            host.close(self.owner, handles[0], "cancelled", 0)
        interrupts = False
        self.assertEqual(host.close(self.owner, handles[0], "cancelled", 0), "revoked")
        self.assertEqual([event["phase"] for event in written],
                         ["approve"] * 2 + ["invoke", "failed", "restrict"] + ["revoked"] * 2)

    def test_an_interrupted_provider_or_proof_reaches_the_caller_and_releases_nothing(self):
        def stop(*_):
            raise KeyboardInterrupt

        for at in ("provider", "verify"):
            with self.subTest(at=at):
                auth = self.authority()
                handle = auth.approve(self.owner, **EXAMPLE)
                tool = MetadataTool(auth, lambda _: self.a, self.lab.metadata)
                setattr(tool, at, stop)
                with self.assertRaises(KeyboardInterrupt):
                    tool.invoke(None, dict(READ, handle=handle))
                reasons = [(event["phase"], event["reason"]) for event in auth.events[1:]]
                self.assertEqual(reasons, [("invoke", "approved"), ("failed", "retry_permitted")] if at == "provider"
                                 else [("invoke", "verifier_unavailable")])
                self.assertEqual(auth._host.pending()["invoked"], [])

    def test_an_interrupted_commit_reaches_the_caller_though_its_assignment_ended(self):
        tool = MetadataTool(self.auth, lambda _: self.a, self.lab.metadata, store=self.lab)
        handle = self.auth.approve(self.owner, **dict(EXAMPLE, action="metadata.write"))

        def commit(_):
            self.auth.close(self.owner, handle, "cancelled")
            raise KeyboardInterrupt

        # The worker of an ended assignment gets only a denial. The host's caller still gets the interrupt.
        with patch.object(self.lab, "commit", commit), patch("authorization.COMMIT_WAIT", 0.05), \
                self.assertRaises(KeyboardInterrupt):
            tool.write(None, dict(handle=handle, resource="alpha", value="held"))
        self.assertEqual(self.auth._host.state(handle), "cancelled")

    def test_input_that_is_not_exactly_a_known_one_is_refused(self):
        # No Python check stands before these calls, so Rust refuses each itself.
        class Text(str):
            """A subclass can compare as it likes."""

        auth, tool = self.auth, MetadataTool(self.auth, lambda _: self.a, self.lab.metadata)
        handle, writer = (auth.approve(self.owner, **dict(EXAMPLE, action=f"metadata.{key}", request_key=key))
                          for key in ("read", "write"))
        for name, call in {
            "a str subclass": lambda: tool.invoke(None, dict(READ, handle=Text(handle))),
            "a write without a store": lambda: tool.write(None, dict(handle=writer, resource="alpha", value="held")),
        }.items():
            with self.subTest(name), self.assertRaisesRegex(PermissionError, "^Access denied$"):
                call()
            self.assertEqual(auth.events.pop()["reason"], "malformed_request")
        for name, call in {
            "phase": lambda: auth.authorize(self.a, handle, "metadata.read", "alpha", "r", "raw message"),
            "outcome": lambda: auth.close(self.owner, handle, "raw message"),
            "record phase": lambda: auth.record_denial("raw message", "malformed_request", "r"),
            "record reason": lambda: auth.record_denial("invoke", "raw message", "r"),
        }.items():
            with self.subTest(name), self.assertRaises(ValueError):
                call()
        self.assertEqual((len(auth.events), auth._host.state(handle), self.lab.calls), (2, "active", []))

    def test_a_reading_is_an_exact_number_that_a_float_can_hold(self):
        # A subclass can answer each comparison as it likes. Beyond 2^53 a float skips integers.
        for reading in (type("Float", (float,), {})(1), type("Int", (int,), {})(1), 2 ** 53 + 1):
            self.lab.now = reading
            with self.subTest(reading=type(reading).__name__), self.assertRaises(ValueError):
                self.auth.approve(self.owner, **EXAMPLE)
        self.lab.now = 2 ** 53
        self.auth.approve(self.owner, **EXAMPLE)
        self.assertEqual([event["time"] for event in self.auth.events], [2 ** 53])

    def test_a_worker_that_cannot_be_asked_proves_nothing(self):
        def proves(channel):
            raise ConnectionError("private-runtime-detail")

        bound = _ephemeral_authorization.Workers()
        self.assertTrue(bound.bind(self.a, SimpleNamespace(instance_id="one", proves=proves)))
        with self.assertRaisesRegex(OSError, "^Worker verification unavailable$"):
            bound.verify("channel")

    def test_two_clients_work_with_every_python_decision_disabled(self):
        # Two real client processes. Any call that Python would decide fails this test.
        def decided(*_, **__):
            raise AssertionError("Python decided")

        off = {name: decided for name in (
            "_evaluate", "_since_invoke", "_implementation", "_narrower_required", "_mandatory_review", "_undecided",
            "_reserve", "_memory_holdings", "_steward", "_narrow", "_drain", "_own", "_live_state", "_receivable",
            "_sample", "_decision_time", "_event", "_record", "_audit", "_released", "_projection_for", "_definition")}
        host = workers.Host(lambda alias: LocalWorker(), bindings=_ephemeral_authorization.Workers())
        self.addCleanup(host.close)
        with patch.multiple(Authority, **off), patch.object(workers.Host, "_prove", decided, create=True):
            first, second = host.start(self.a), host.start(self.b)
            tool = MetadataTool(self.auth, host.verify, self.lab.metadata, store=self.lab)
            handle = self.auth.approve(self.owner, **EXAMPLE)
            writer = self.auth.approve(self.owner, **dict(EXAMPLE, worker=self.b, recipient=self.b, request_key="w",
                                                          action="metadata.write"))
            self.assertEqual(first.invoke(tool, dict(READ, handle=handle)), {"region": "east"})
            for client, resource in ((second, "alpha"), (first, "beta")):
                with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                    client.invoke(tool, dict(READ, handle=handle, resource=resource))
            self.assertEqual(tool.write(second.channel, dict(handle=writer, resource="alpha", value="held")),
                             {"committed": True})
            host.unbind(self.a)
            with self.assertRaises(PermissionError):
                first.invoke(tool, dict(READ, handle=handle))
            with self.assertRaises(ValueError):  # A retired alias never names another worker.
                host.start(self.a)
            self.auth.close(self.owner, handle, "cancelled")
        self.assertEqual((len(self.lab.calls), self.lab.statuses["alpha"]), (1, "held"))
        self.assertEqual([(event["phase"], event["reason"]) for event in self.auth.events], [
            ("approve", "approved"), ("approve", "approved"), ("invoke", "approved"), ("release", "approved"),
            ("invoke", "wrong_worker"), ("invoke", "outside_assignment"), ("invoke", "approved"), ("release", "approved"),
            ("invoke", "wrong_worker"), ("cancelled", "approved")])

    def test_a_hung_store_blocks_neither_other_assignments_nor_the_ending(self):
        tool = MetadataTool(self.auth, lambda channel: channel, self.lab.metadata, store=self.lab)
        handle = self.auth.approve(self.owner, **dict(EXAMPLE, action="metadata.write"))
        peer = self.auth.approve(self.owner, **dict(EXAMPLE, worker=self.b, recipient=self.b, request_key="peer"))
        entered, resume = Event(), Event()
        self.addCleanup(resume.set)

        def commit(_):
            entered.set()
            resume.wait(10)
            raise OSError("private-store-detail")

        with patch.object(self.lab, "commit", commit), patch("authorization.COMMIT_WAIT", 0.2), \
                ThreadPoolExecutor(1) as executor:
            try:
                write = executor.submit(tool.write, self.a, dict(handle=handle, resource="alpha", value="held"))
                self.assertTrue(entered.wait(5))
                self.assertEqual(tool.invoke(self.b, dict(READ, handle=peer)), {"region": "east"})
                self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")
            finally:
                resume.set()
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                write.result(5)

    def test_every_provider_call_and_released_result_has_its_record(self):
        # Reconcile the redacted records with what the provider saw and what the worker got.
        auth, released, during = self.auth, [], [lambda: None]

        def provider(resource, request_id):
            result = self.lab.metadata(resource, request_id)
            during[0]()
            return result

        tool = MetadataTool(auth, lambda _: self.a, provider)
        handles = {key: auth.approve(self.owner, **dict(EXAMPLE, request_key=key)) for key in ("private-one", "private-two")}

        def read(key):
            try:
                released.append(tool.invoke(None, dict(READ, handle=handles[key])))
            except PermissionError:
                pass

        read("private-one")
        during[0] = lambda: auth.close(self.owner, handles["private-one"], "cancelled")
        read("private-one")
        during[0] = lambda: None
        read("private-one")
        read("private-two")
        calls = [request_id for _, request_id in self.lab.calls]
        allowed = lambda phase: [e["request_id"] for e in auth.events if (e["phase"], e["decision"]) == (phase, "allow")]
        self.assertEqual((allowed("invoke"), len(calls)), (calls, 3))
        self.assertEqual((allowed("release"), len(released)), ([calls[0], calls[2]], 2))
        self.assertEqual([(e["phase"], e["reason"]) for e in auth.events if e["decision"] == "deny"],
                         [("release", "cancelled"), ("invoke", "cancelled")])
        text = json.dumps(auth.events)
        for secret in (*handles, *handles.values(), *(str(value) for result in released for value in result.values())):
            self.assertNotIn(secret, text)

    def test_two_requests_for_the_last_pool_reads_admit_one(self):
        for _ in range(40):
            auth, start = self.authority(organization_reads=3), Barrier(2)

            def ask(key):
                start.wait()
                try:
                    return auth.approve(self.owner, **dict(EXAMPLE, reads=2, request_key=key))
                except PermissionError:
                    return None

            with ThreadPoolExecutor(2) as pool:
                self.assertEqual(sorted(map(bool, pool.map(ask, ("one", "two")))), [False, True])

    def test_a_policy_rust_refuses_changes_neither(self):
        auth = self.auth
        auth.approve(self.owner, **EXAMPLE)  # Without a read limit, so no pool can count it.
        changed = Capability("region", 1, ("region", "status"))
        for name, value in {"organization_reads": 5, "owner_reads": {self.owner: 5}, "capabilities": (changed,)}.items():
            before = getattr(auth, name)
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    setattr(auth, name, value)
                self.assertEqual(getattr(auth, name), before)

    def test_what_rust_does_not_decide_yet_is_refused(self):
        with self.assertRaisesRegex(PermissionError, "^The Rust engine does not decide this yet$"):
            self.authority(preapproved={(self.a, "alpha"): (self.owner, 5, 1)})
        for name in ("request", "escalate", "escalations", "offer", "decline", "take"):
            with self.subTest(name=name), self.assertRaises(PermissionError):
                getattr(self.auth, name)()

    def pair(self):
        """A Python authority and a bare compiled host under the same policy, each with a log. Neither sees the other."""
        python = Authority(self.permissions, self.lab.clock, stewards=(self.STEWARD,), capabilities=(self.REGION,),
                           adapters={self.GOOD: {self.REGION.digest}})
        python.events, records = Log(), Log()
        rust = self.bare(records.append)
        python.projection = "region"
        rust.project("region")
        rust.govern({self.STEWARD})
        rust.define([(self.REGION.reference, self.REGION.digest, self.REGION.fields)])
        rust.adapt({(self.GOOD, self.REGION.digest)})
        return python, rust, records

    @staticmethod
    def told(log, ids):
        """The records since the last call. Only random IDs are replaced, each by the order it first appeared in.
        Failures that one ending keeps are independent, so their order says nothing."""
        events = [dict(event, assignment=event["assignment"] and ids.setdefault(event["assignment"], len(ids)),
                       request_id=event["request_id"] if (event["request_id"] or "").startswith("call") else None)
                  for event in log]
        log.clear()
        kept = iter(sorted((event for event in events if event["phase"] == "failed"), key=lambda e: e["request_id"]))
        return [next(kept) if event["phase"] == "failed" else event for event in events]

    def step(self, pick, python, rust, pairs, calls):
        """One random call, made to both. Returns what it was and the two answers."""
        owner, resource = pick(self.owners), pick(("alpha", "alpha", "beta"))
        answers_outcome, rust_asks = lambda _: self.outcome, self.asked.append
        policy = {
            "recovery": ({"alpha": "review"}, {"alpha": "retry"}),
            "narrower": ({"alpha": "require"}, {"alpha": "recommend"}, {}),
            "adapters": ({self.GOOD: {self.REGION.digest}}, {self.GOOD: {self.REGION.digest}}, {}),
            "capabilities": ((self.REGION,), (self.REGION,), ()),
            "organization_reads": (None, 2, 4),
            "owner_reads": ({}, {self.owner: 2}),
            "discoverable": ((), {(self.a, "alpha", "region@1"), (self.b, "beta", "region@2")}),
            "projection": ("region", "status"),
        }
        act = pick((*("invoke",) * 12, *("release",) * 9, *("approve",) * 8, "launch", "bind", "discover",
                    "fence", *("committed",) * 4, *("commit_failed",) * 3, *("answer",) * 4, *("fail",) * 6, "review", "review",
                    "settle", "suspend", "suspend", *("lift",) * 4, *("resume",) * 6, "restrict", "cancelled", "completed",
                    "surrender", "status", "status", *policy))
        ours, theirs = pick(pairs[-3:]) if pairs else ("unknown", "unknown")  # Mostly live ones.
        held = python._assignments.get(ours)
        if held and act != "approve":
            owner = pick((held.owner,) * 7 + (owner,))
        # The host never reuses a request ID. A release or failure names a recent one, or one never used.
        used = pick((*calls[-3:], "call"))
        if act == "approve":
            worker = pick((self.a, self.a, self.b))
            request = Request(worker, pick(("metadata.read",) * 4 + ("metadata.write",) * 3), resource, worker, 10,
                              f"k{pick(range(12))}", pick((None, 1, 2, 3)), pick((None, None, "region@1")))
            requester, preapproved = pick(((None, False), (worker, True)))
            both = (lambda: python.approve(owner, requester=requester, preapproved=preapproved, **vars(request)),
                    lambda: rust.approve(owner, requester, astuple(request), preapproved)[0])
        elif act in ("invoke", "release", "launch", "bind"):
            # Most calls are right, so the later rules decide them too.
            worker = pick((held.request.worker if held else self.a,) * 9 + (self.a, self.b, None))
            resource = pick((held.request.resource if held else resource,) * 9 + ("alpha", "beta", "raw message"))
            action = pick((held.request.action if held else "metadata.read",) * 11 + ("metadata.read", "metadata.write"))
            adapter = pick((self.GOOD,) * 6 + ("other", None))
            if act == "invoke":
                calls.append(f"call-{len(calls)}")
                used = calls[-1]
                if action == "metadata.write" and pick((True, True, False)):
                    python.fence(used, answers_outcome)
                    rust.fence(used, rust_asks)
            elif act != "release" or used in python._committing:  # A write has one commit check.
                used = "call"


            def by_python():
                fields = python.authorize(worker, ours, action, resource, used, act, adapter)
                return str(fields or (python._assignments[ours].projection,)) if act in ("invoke", "release") else None

            def by_rust():
                self.allowed(rust.authorize(act, worker, theirs, action, resource, used, adapter))
                return str(tuple(rust.fields(theirs))) if act in ("invoke", "release") else None

            both = by_python, by_rust
        elif act == "fail":
            both = lambda: python.fail(ours, used), lambda: rust.fail(theirs, used)
        elif act == "fence":
            stores = pick(((answers_outcome, rust_asks), (None, None)))
            both = lambda: python.fence(used, stores[0]), lambda: rust.fence(used, stores[1])
        elif act == "committed":
            both = lambda: python.committed(used), lambda: rust.committed(used)
        elif act == "commit_failed":
            both = lambda: python.commit_failed(ours, used), lambda: rust.commit_failed(theirs, used, 0)
        elif act == "answer":
            self.outcome = outcome = pick(("revoked", "revoked", "committed", None))
            if not self.questions:
                return act, [None, None]
            asked = pick(sorted(self.asked))
            self.asked.remove(asked)
            both = lambda: self.questions.pop(asked)(), lambda: rust.answered(asked, outcome)
        elif act == "discover":
            by = pick((self.a, self.b))
            both = (lambda: str([tuple(found.values()) for found in python.discover(by, resource, "call")["capabilities"]]),
                    lambda: str(rust.discover(by, resource, "call")))
        elif act in policy:
            value = pick(policy[act])
            both = lambda: setattr(python, act, value), {
                "recovery": lambda: rust.require_review({r for r, mode in value.items() if mode == "review"}),
                "narrower": lambda: rust.require_narrower({r for r, mode in value.items() if mode == "require"}),
                "adapters": lambda: rust.adapt({(name, digest) for name in value for digest in value[name]}),
                "capabilities": lambda: rust.define([(c.reference, c.digest, c.fields) for c in value]),
                "organization_reads": lambda: rust.pool(value, python.owner_reads),
                "owner_reads": lambda: rust.pool(python.organization_reads, value),
                "discoverable": lambda: rust.disclose(set(value)),
                "projection": lambda: rust.project(value),
            }[act]
        elif act in ("settle", "review"):
            both = (lambda: getattr(python, act)(owner, resource if act == "settle" else ours),
                    lambda: getattr(rust, act)(owner, resource if act == "settle" else theirs))
        elif act in ("restrict", "suspend", "lift"):
            steward = pick((self.STEWARD,) * 9 + (("stranger", *self.STEWARD[1:]), (*self.STEWARD[:2], "raw message")))
            both = lambda: getattr(python, act)(*steward), lambda: getattr(rust, act)(*steward, *(() if act == "lift" else (0,)))
        else:
            by = pick((self.a, self.b)) if act in ("surrender", "status") else owner
            both = {
                "surrender": lambda: python.surrender(by, ours, "call"),
                "status": lambda: python.status(by, ours, "call")["active"],
                "resume": lambda: python.resume(by, ours),
            }.get(act, lambda: python.close(by, ours, act)), {
                "surrender": lambda: rust.surrender(by, theirs, "call", 0) and None,
                "status": lambda: rust.status(by, theirs, "call") == "active",
                "resume": lambda: self.allowed(rust.resume(by, theirs)),
            }.get(act, lambda: rust.close(by, theirs, act, 0))
        answers = []
        for call in both:
            try:
                answers.append(call())
            except (PermissionError, ValueError) as error:
                # Only an approval tells its owner why. Elsewhere the two hosts name an unusable time differently.
                answers.append(ValueError if act == "approve" and isinstance(error, ValueError) else PermissionError)
            except RuntimeError as error:
                answers.append(str(error))
        return act, answers

    @staticmethod
    def allowed(answer):
        if answer not in ("approved", "active"):
            raise PermissionError

    def test_the_compiled_host_alone_decides_like_python(self):
        choose, seen, states, lost, answered = random.Random(127), set(), set(), set(), set()
        logging.disable(logging.ERROR)  # Python reports each refused record to the operator.
        self.addCleanup(logging.disable, logging.NOTSET)
        # Questions to a store wait here until a step answers them, so both hosts hear the same answer.
        thread = lambda target, args, daemon: SimpleNamespace(
            start=lambda: self.questions.update({args[0]: lambda: target(*args)}))
        for changed in (patch("authorization.Thread", thread), patch("authorization.COMMIT_WAIT", 0)):
            changed.start()
            self.addCleanup(changed.stop)
        for round_ in range(8000):
            self.lab.now, pairs, calls, ids, self.questions, self.asked = 0, [], [], ({}, {}), {}, []
            python, rust, records = self.pair()
            logs = python.events, records
            for step in range(30):
                self.lab.now = choose.choice(self.TIMES[:3] * 12 + self.TIMES)
                for log in logs:
                    log.refuses = False
                python.events.refuses = records.refuses = refuses = not choose.randrange(12)
                act, answers = self.step(choose.choice, python, rust, pairs, calls)
                where = (round_, step, act, self.lab.now, refuses)
                if act == "approve" and all(type(answer) is str for answer in answers):
                    if answers not in pairs:  # A retry returns the same handle on both sides.
                        self.assertFalse({handle for pair in pairs for handle in pair} & set(answers))
                        self.assertFalse(refuses, "an approval without its record")
                        pairs.append(answers)
                    answers = ["approved"] * 2
                self.assertEqual(*answers, where)
                answered.add((act, answers[0]) if type(answers[0]) in (bool, str) else act)
                owed = len(python._owed)
                issued = {theirs for _, theirs in pairs}
                for event in records:  # Rust names every record, and never by a handle.
                    self.assertTrue(event["request_id"] and event["request_id"] not in issued, where)
                events, others = map(self.told, logs, ids)
                self.assertEqual(events, others, where)
                self.assertFalse(refuses and events)
                # The same writes are unsettled, and the same questions went to their store.
                unsettled = {name: sorted(ids) for name, ids in rust.pending().items()}
                self.assertEqual(unsettled, {
                    **{name: sorted(getattr(python, f"_{name}")) for name in unsettled if name != "owed"},
                    "owed": sorted(event["phase"] for event in python._owed),
                    "restrictions": sorted(map("/".join, python._restrictions))}, where)
                self.assertEqual(sorted(self.asked), sorted(self.questions), where)
                if refuses:
                    lost.add((act, answers[0], owed > 0))
                seen |= {(event["phase"], event["reason"]) for event in events}
                seen |= {(event["phase"], "untimed") for event in events if event["time"] is None}
                for ours, theirs in pairs:
                    self.assertEqual(rust.state(theirs), python._assignments[ours].state, where)
                    states.add((act, rust.state(theirs)))
        # Guard against a run that never reaches a rule.
        use = ("approved", "untimed", "unknown_assignment", "outside_assignment", "invalid_time", "clock_unavailable",
               "expired", "suspended", "revoked", "cancelled", "completed", "surrendered", "capability_unverified",
               "adapter_unapproved", "narrower_required", "outcome_unknown")
        own = ("approved", "untimed", "unknown_assignment", "wrong_worker", "invalid_time", "clock_unavailable",
               "expired", "revoked", "cancelled", "completed", "surrendered")
        self.assertEqual(set(), {(phase, reason) for phase, reasons in {
            "approve": ("approved",),
            "invoke": (*use, "wrong_worker", "review_required", "budget_exhausted"),
            "release": (*use, "wrong_recipient"),
            "failed": ("review_required", "retry_permitted", "untimed"),
            "review": ("approved", "nothing_to_review", "untimed"),
            "settle": ("approved", "untimed"),
            "commit": ("revoked", "quarantined", "untimed"),
            "launch": ("approved", "wrong_worker", "suspended"),
            "bind": ("approved", "wrong_worker", "suspended"),
            "discover": ("approved", "nothing_discoverable", "untimed"),
            "surrender": own,
            "status": (*own, "suspended"),
            "resume": ("approved", "not_resumable", "invalid_time", "restricted", "expired"),
            **dict.fromkeys(("restrict", "suspend", "lift"), ("approved", "not_steward", "invalid_time")),
            **dict.fromkeys(("cancelled", "completed", "expired", "revoked", "suspended"), ("approved",)),
        }.items() for reason in reasons} - seen)
        # What a refused record does: nothing is granted, and an ending is not confirmed.
        self.assertEqual(set(), {(act, PermissionError, False) for act in (
            "approve", "invoke", "release", "review", "settle", "lift", "resume", "status")} - lost)
        endings = ("cancelled", "completed", "restrict", "suspend")
        unwritten = "Access ended, but its record is not written yet"
        self.assertEqual(set(), {(act, unwritten, True) for act in endings} - lost)
        may_land = "Access ended, but a write may still land"
        self.assertEqual(set(), {*product(("committed", "commit_failed"), (True, False)),
                                 *((act, may_land) for act in endings)} - answered)
        self.assertGreater(len(states), 60)


class ReferenceCoverageTests(unittest.TestCase):
    """PFL-177: a case defined on the Python class alone never reaches the binding, and a green run hides it."""

    def test_native_classes_collect_every_local_reference_case(self):
        # A fresh loader: -k filters the default one, which would compare two empty lists.
        names = unittest.TestLoader().getTestCaseNames
        for reference, native in (
            (test_authorization.AuthorizationTests, RustAuthorizationTests),
            (test_broken_sdk.PythonBrokenSDKTests, RustBrokenSDKTests),
        ):
            with self.subTest(native=native.__name__):
                named = {*getattr(native, "NOT_SHARED", ()), *getattr(native, "REFUSED", ())}
                self.assertEqual(set(names(reference)) - set(names(native)), named)
