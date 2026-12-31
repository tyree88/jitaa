"""Run the public authorization contract against the private SQLite fixture."""

import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier, Event, Timer
import unittest.mock
from unittest.mock import Mock

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from _sqlite_history import ALGORITHM, replay, signature
from _sqlite_approval import _SQLiteApprovals
from scenario import LocalWorker
from workers import Host
from test_authorization import CLOCK_FAULTS, AuthorizationCases, reading


class SQLiteAuthorizationTests(AuthorizationCases, unittest.TestCase):
    keyring = None  # (keys, signing key, store id) for a signed journal; None keeps it unsigned

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "authority.db"
        super().setUp()

    def launch(self, alias):
        return LocalWorker()

    registry = None  # The independent revocation registry's path, when a test uses one (P22, P31.7)

    def open_authority(self, clock=None):
        keys, signing, store = self.keyring or (None, None, None)
        authority = _SQLiteApprovals(self.path, self.permissions, clock or self.lab.clock,
                                     reviewers={"reviewer"}, reconcilers={"reconciler"},
                                     keys=keys, signing=signing, store=store, registry=self.registry)
        self.addCleanup(authority.shutdown)
        return authority

    def restart_authority(self):
        self.auth.shutdown()
        # Previous workers remain alive on their original channels until cleanup.
        super().restart_authority()
        self.host = Host(self.launch)
        self.addCleanup(self.host.close)
        for alias in self.lab.workers:
            self.host.start(alias)
        self.tool.verify = self.host.verify

    # SQLITE API REQUIRED: these shared cases run here once the store records a retirement (#139, #142). Each override
    # replaces its case in the SQLite classes, so no principle counts a skipped run as evidence.
    def test_a_retired_authority_admits_nothing_and_no_handle_revives(self):
        self.skipTest("SQLite retirement API required (#139)")

    def test_a_read_in_flight_when_its_authority_retires_blocks_it_and_no_other_authority_decides_it(self):
        self.skipTest("SQLite retirement API required (#139)")

    def test_a_commit_in_flight_when_its_authority_retires_blocks_it_until_the_store_reports(self):
        self.skipTest("SQLite retirement API required (#139)")

    def test_a_retirement_asks_the_store_to_refuse_a_write_that_has_not_reported(self):
        self.skipTest("SQLite retirement API required (#139)")

    def test_a_retirement_waits_for_its_records_and_keeps_an_abandoned_call_as_a_failure(self):
        self.skipTest("SQLite retirement API required (#139)")

    def test_a_commit_that_an_earlier_ending_stopped_waiting_for_blocks_retirement_until_its_store_reports(self):
        self.skipTest("SQLite retirement API required (#139)")

    def test_a_fenced_write_that_an_earlier_ending_left_unknown_blocks_retirement_until_its_store_answers(self):
        self.skipTest("SQLite retirement API required (#139)")

    def test_a_retirement_ends_a_suspended_assignment_and_nothing_resumes_it(self):
        self.skipTest("SQLite retirement API required (#139)")

    def test_a_log_or_a_clock_that_retires_its_own_authority_is_refused(self):
        self.skipTest("SQLite retirement API required (#139)")

    def test_retirement_is_refused_until_the_store_records_it(self):
        handle = self.approval()
        with self.assertRaisesRegex(NotImplementedError, "^SQLite retirement API required$"):
            self.auth.retire()
        self.assertEqual(self.read(handle), {"region": "east"})  # Nothing ended, so nothing pretends to be retired.

    def assert_history(self, state, phases):
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT state FROM assignments").fetchall(), [(state,)])
            rows = db.execute("""SELECT phase FROM events
                                 WHERE phase NOT IN ('invoke', 'release')
                                 ORDER BY revision""").fetchall()
            self.assertEqual([row[0] for row in rows], phases)

    # principle P07
    def test_a_failed_commit_decision_leaves_no_wait_behind(self):
        handle = self.writer()
        append = self.auth._append

        def failing(db, assignment, phase, now, snapshot):
            if phase == "release":
                raise sqlite3.OperationalError("disk I/O error")
            return append(db, assignment, phase, now, snapshot)

        with unittest.mock.patch.object(self.auth, "_append", failing):
            self.denied_write(handle, staged=1)
        # The host fenced. An ending finds no commit left to wait for.
        with unittest.mock.patch("jitaa.authorization.COMMIT_WAIT", 5), ThreadPoolExecutor(1) as pool:
            with self.assertRaises(PermissionError):
                pool.submit(self.auth.surrender, self.a, handle, "host").result(timeout=1)

    # principle P07
    def test_a_host_that_stops_during_the_wait_ends_nothing(self):
        handle = self.writer()
        paused, entered, resume = self.paused_commit()
        with paused, ThreadPoolExecutor(2) as executor:
            write = executor.submit(self.write, handle)
            try:
                self.assertTrue(entered.wait(5))
                ending = executor.submit(self.auth.close, self.owner, handle, "cancelled")
                with self.assertRaises(TimeoutError):
                    ending.result(timeout=0.3)
                self.auth.shutdown()
            finally:
                resume.set()
            # A stopped host cannot place the returned commit, so its receipt is quarantined (P20.3).
            with self.assertRaises(PermissionError):
                write.result(timeout=5)
            with self.assertRaises(PermissionError):
                ending.result(timeout=5)

    # principle P32
    def test_competing_terminal_reasons(self):
        handle = self.approval()
        barrier = Barrier(2)

        def close(reason):
            barrier.wait(timeout=5)
            return self.auth.close(self.owner, handle, reason)

        with ThreadPoolExecutor(2) as pool:
            first, second = pool.map(close, ("completed", "cancelled"))
        self.assertIn(first, ("completed", "cancelled"))
        self.assertEqual(first, second)
        self.lab.now = 301
        self.denied(handle)
        self.assert_history(first, ["approve", first])

    # principle P37
    def test_surrender_survives_restart_and_replays(self):
        handle = self.approval()
        self.assertEqual(self.surrender(handle), {"active": False})
        self.assert_history("surrendered", ["approve", "surrendered"])
        self.restart_authority()
        # Replay accepts the surrender, so the next generation is not fenced.
        self.assert_history("surrendered", ["approve", "surrendered"])
        self.assertEqual(self.read(self.approval(request_key="after-restart")), {"region": "east"})

    def test_failed_surrender_fences_and_keeps_the_row(self):
        handle = self.approval()
        with unittest.mock.patch.object(self.auth, "_transition", side_effect=sqlite3.OperationalError):
            with self.assertRaises(PermissionError):
                self.surrender(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "authority_unavailable")
        self.assert_history("active", ["approve"])
        self.denied(handle)

    def test_invalid_clock_denies_surrender_without_change(self):
        super().test_invalid_clock_denies_surrender_without_change()
        self.assert_history("active", ["approve"])

    def test_surrender_at_the_deadline_records_expiry(self):
        super().test_surrender_at_the_deadline_records_expiry()
        # The peer attempt committed nothing. The worker's own call committed expiry once.
        self.assert_history("expired", ["approve", "expired"])
        self.restart_authority()
        self.assert_history("expired", ["approve", "expired"])
        self.assertEqual(self.read(self.approval(request_key="after-restart")), {"region": "east"})

    # principle P28
    def test_status_commits_the_expiry_it_reports(self):
        handle = self.approval()
        self.lab.now = 300
        self.assertEqual(self.status(handle), {"active": False})
        # The expiry the worker is told of is committed once (PFL-139), so the next decision adds no transition.
        self.assert_history("expired", ["approve", "expired"])
        self.denied(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "expired")
        self.assert_history("expired", ["approve", "expired"])
        self.auth.shutdown()
        with self.assertRaises(PermissionError):
            self.status(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "authority_unavailable")

    def test_tampered_row_denies_status_and_is_disputed(self):
        handle = self.approval()
        other = self.approval(request_key="other")
        self.auth.close(self.owner, handle, "cancelled")
        self.change("UPDATE assignments SET state='active' WHERE state='cancelled'")
        with self.assertRaises(PermissionError):
            self.status(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "authority_unavailable")
        # The consistency check records a dispute and blocks other work too.
        self.denied(other)
        self.assertEqual(len(self.auth.history("reviewer")), 1)

    # principle P31.2
    def test_restriction_survives_restart_and_tampering_is_disputed(self):
        self.auth.stewards = self.STEWARDS
        self.approval()
        self.auth.restrict("organization", "organization", "alpha")
        self.assert_history("revoked", ["approve", "revoked"])
        self.restart_authority()
        self.auth.stewards = self.STEWARDS
        # A new generation still enforces the committed restriction.
        with self.assertRaises(PermissionError):
            self.approval(request_key="after-restart")
        # Deleting the restriction row disagrees with its journal.
        self.change("DELETE FROM restrictions")
        with self.assertRaises(PermissionError):
            self.approval(request_key="after-tampering")
        self.assertEqual(len(self.auth.history("reviewer")), 1)

    # principle P31
    def test_deleted_restriction_journal_is_disputed(self):
        self.auth.stewards = self.STEWARDS
        self.approval()
        self.auth.restrict("organization", "organization", "alpha")
        # Removing every trace of the restriction leaves a revocation with no cause.
        self.change("DELETE FROM restriction_events")
        self.change("DELETE FROM restrictions")
        self.change("DELETE FROM sqlite_sequence WHERE name='restriction_events'")
        with self.assertRaises(PermissionError):
            self.approval(request_key="after-tampering")
        self.assertEqual(len(self.auth.history("reviewer")), 1)

    # principle P31 P22.2
    def test_failed_restriction_fences_and_withholds(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        with unittest.mock.patch.object(self.auth, "_transition", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                self.auth.restrict("organization", "organization", "alpha")
        # An unconfirmed restriction blocks the host rather than allowing the read.
        self.denied(handle)
        self.assert_history("active", ["approve"])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM restrictions").fetchone()[0], 0)

    def use_registry(self):
        self.registry = self.path.with_name("revocations.db")
        self.restart_authority()
        self.auth.stewards = self.STEWARDS

    def journal_down(self):
        """The journal's store fails every write and read; the registry is a separate file."""
        return unittest.mock.patch.object(self.auth, "_connect", side_effect=sqlite3.OperationalError("disk I/O"))

    def registry_down(self):
        return unittest.mock.patch.object(self.auth, "_registered", side_effect=sqlite3.OperationalError("registry"))

    def restrictions_journaled(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT action, level, resource FROM restriction_events ORDER BY revision").fetchall()

    def registry_entries(self):
        with closing(sqlite3.connect(self.registry)) as db:
            return db.execute("SELECT action, level, resource FROM revocations ORDER BY level, resource").fetchall()

    def restarted(self):
        self.restart_authority()
        self.auth.stewards = self.STEWARDS

    # principle P07 P24
    def test_a_write_denied_for_an_undecided_one_replays_after_restart(self):
        handle = self.writer()
        with unittest.mock.patch.object(self.lab, "revoke", side_effect=TimeoutError("unreachable"), create=True), \
                unittest.mock.patch.object(self.lab, "commit", side_effect=TimeoutError("reply lost")):
            with self.assertRaises(TimeoutError):
                self.write(handle)
            self.denied_write(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "outcome_unknown")
        self.restart_authority()  # Verifies the journal before it opens.
        self.assertTrue(self.approval(request_key="after"))

    # principle P07 P24
    def test_a_read_denied_for_an_undecided_write_is_disputed(self):
        handle = self.approval()
        self.denied(handle, resource="beta")
        self.change("UPDATE events SET snapshot=json_set(snapshot, '$.reason', 'outcome_unknown') WHERE phase='invoke'")
        self.assert_disputed()

    # principle P22 P07.2
    def test_a_fenced_host_still_asks_the_store_to_refuse_a_write(self):
        self.use_registry()
        self.auth.stewards = self.STEWARDS
        handle, asked = self.writer(), []

        def during():
            self.auth._fenced = True
            self.auth.restrict("organization", "organization", "alpha")

        with unittest.mock.patch.object(self.lab, "revoke", lambda request_id: asked.append(request_id) or "revoked",
                                        create=True):
            reply, request_id = self.late_commit(handle, "alpha", during)
        self.assertIsInstance(reply, PermissionError)
        self.assertEqual(asked, [request_id])

    # principle P22.1 P31.7
    def test_a_restriction_is_confirmed_by_the_registry_while_the_journal_fails(self):
        # PFL-153: a restriction whose journal write failed raised and fenced the host in memory only, so a restart
        # forgot it and approvals on the resource resumed.
        self.use_registry()
        handle = self.approval()
        entered, resume = Event(), Event()

        def paused_read(resource, request_id):
            entered.set()
            self.assertTrue(resume.wait(5))
            return self.lab.metadata(resource, request_id)

        self.tool.provider = paused_read
        with ThreadPoolExecutor(1) as executor:
            pending = executor.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                with self.journal_down():
                    # Confirmed by the registry: no error, though the journal could not record it.
                    self.auth.restrict("organization", "organization", "alpha")
            finally:
                resume.set()
            # The pending release and the next read are both refused.
            with self.assertRaises(PermissionError):
                pending.result(timeout=5)
        self.tool.provider = self.lab.metadata
        self.denied(handle)
        self.assertEqual(self.registry_entries(), [("restrict", "organization", "alpha")])
        # Restarted on a working journal, twice: the restriction holds and is journaled once.
        for attempt in range(2):
            self.restarted()
            with self.assertRaises(PermissionError):
                self.approval(request_key=f"after-{attempt}")
        self.assertEqual(self.restrictions_journaled(), [("restrict", "organization", "alpha")])

    # principle P22.3 P31.7
    def test_after_recovery_one_revocation_holds_and_a_replay_adds_none(self):
        self.use_registry()
        with self.journal_down():
            self.auth.restrict("organization", "organization", "alpha")
            # The failed write fenced the host. The registry still confirms an emergency suspension.
            self.auth.suspend("beta-owner", "owner", "beta")
        self.restarted()
        # The stewards replay both requests on the recovered host: nothing more is recorded anywhere.
        self.auth.restrict("organization", "organization", "alpha")
        self.auth.suspend("beta-owner", "owner", "beta")
        self.restarted()
        expected = [("restrict", "organization", "alpha"), ("suspend", "owner", "beta")]
        self.assertEqual(self.restrictions_journaled(), expected)
        self.assertEqual(self.registry_entries(), expected)
        for resource in ("alpha", "beta"):
            with self.subTest(resource=resource), self.assertRaises(PermissionError):
                self.approval(request_key=f"blocked-{resource}", resource=resource)
        # A lift the registry cannot record changes nothing.
        with self.registry_down(), self.assertRaises(PermissionError):
            self.auth.lift("organization", "organization", "alpha")
        self.assertEqual(self.restrictions_journaled(), expected)
        # A lift clears the registry first, so a restart does not bring the restriction back.
        self.auth.lift("organization", "organization", "alpha")
        self.restarted()
        self.assertEqual(self.registry_entries(), [("suspend", "owner", "beta")])
        self.assertEqual(self.read(self.approval(request_key="fresh")), {"region": "east"})

    # principle P22.2
    def test_a_restriction_neither_store_confirms_is_reported_and_one_store_suffices(self):
        self.use_registry()
        handle = self.approval()
        with self.journal_down(), self.registry_down(), self.assertRaises(sqlite3.OperationalError):
            self.auth.restrict("organization", "organization", "alpha")
        self.denied(handle)
        self.assertTrue(self.auth._fenced)
        self.restarted()
        self.assertEqual(self.restrictions_journaled(), [])
        # With only the registry down, the journal confirms it.
        with self.registry_down():
            self.auth.restrict("organization", "organization", "alpha")
        self.assertFalse(self.auth._fenced)
        self.assertEqual(self.restrictions_journaled(), [("restrict", "organization", "alpha")])

    # principle P31.7
    def test_an_escalation_from_suspension_survives_a_journal_failure(self):
        self.use_registry()
        self.auth.suspend("organization", "organization", "alpha")
        with self.journal_down():
            self.auth.restrict("organization", "organization", "alpha")
        self.restarted()
        self.assertEqual(self.restrictions_journaled(), [("suspend", "organization", "alpha"),
                                                         ("restrict", "organization", "alpha")])

    # principle P22.1
    def test_an_interruption_after_the_registry_write_fences_the_host(self):
        self.use_registry()
        with unittest.mock.patch.object(self.auth, "_journal_restriction", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.auth.restrict("organization", "organization", "alpha")
        self.assertTrue(self.auth._fenced)
        self.restarted()
        self.assertEqual(self.restrictions_journaled(), [("restrict", "organization", "alpha")])

    # principle P22.1 P20.2
    def test_an_undatable_restriction_writes_no_registry_entry(self):
        self.use_registry()
        for fault in (float("nan"), 10 ** 400):
            with self.subTest(fault=fault):
                self.lab.now = fault
                with self.journal_down(), self.assertRaises(PermissionError):
                    self.auth.restrict("organization", "organization", "alpha")
        self.lab.now = 0
        self.assertEqual(self.registry_entries(), [])
        self.assertFalse(self.auth._fenced)

    # principle P22.3 P31.7
    def test_a_registry_entry_the_host_cannot_trust_fences_and_applies_nothing(self):
        self.use_registry()
        with self.journal_down():
            self.auth.restrict("organization", "organization", "alpha")
        self.auth.shutdown()
        original = self.registry.read_bytes()
        edits = ["UPDATE revocations SET recorded_at='NaN'", "UPDATE revocations SET action='lift'",
                 "UPDATE revocations SET level='team'", "UPDATE revocations SET actor=''",
                 "UPDATE revocations SET resource='Bad Name'"]
        if self.keyring:
            # A signed registry also refuses a well-formed entry it did not sign.
            edits += ["UPDATE revocations SET actor='alpha-owner'", "UPDATE revocations SET signature=NULL"]
        for edit in edits:
            with self.subTest(edit=edit):
                self.registry.write_bytes(original)
                with closing(sqlite3.connect(self.registry)) as db, db:
                    db.execute(edit)
                self.restart_authority()
                self.assertTrue(self.auth._fenced)
                self.assertEqual(self.restrictions_journaled(), [])
        # The untouched entry applies.
        self.registry.write_bytes(original)
        self.restarted()
        self.assertEqual(self.restrictions_journaled(), [("restrict", "organization", "alpha")])

    # principle P22.3
    def test_a_lift_the_registry_never_saw_leaves_the_restriction_in_force(self):
        # Review finding on PFL-153: every generation of a store must open the same registry. A lift by a generation
        # opened without it cannot clear the entry, so the next generation with it restricts again: closed, not open.
        self.use_registry()
        self.auth.restrict("organization", "organization", "alpha")
        self.registry = None
        self.restarted()
        self.auth.lift("organization", "organization", "alpha")
        self.assertTrue(self.approval(request_key="without-registry"))
        self.registry = self.path.with_name("revocations.db")
        self.restarted()
        with self.assertRaises(PermissionError):
            self.approval(request_key="with-registry")
        # A lift on a generation with the registry clears it.
        self.auth.lift("organization", "organization", "alpha")
        self.restarted()
        self.assertTrue(self.approval(request_key="lifted"))

    def test_the_registry_must_be_its_own_store(self):
        with self.assertRaises(ValueError):
            _SQLiteApprovals(self.path.with_name("other.db"), self.permissions, self.lab.clock,
                             registry=self.path.with_name("other.db"))

    # principle P24
    def test_read_budget_survives_restart(self):
        self.auth.organization_reads = 3
        handle = self.approval(reads=1)
        self.read(handle)
        self.denied(handle)
        # An unspent reservation of the old generation returns at restart.
        self.approval(request_key="unspent", reads=2)
        self.restart_authority()
        self.auth.organization_reads = 3
        # The old generation's assignment ended at restart and keeps the read it spent.
        self.assertEqual(self.read(self.approval(request_key="after", reads=2)), {"region": "east"})
        with self.assertRaises(PermissionError):
            self.approval(request_key="over", reads=1)

    # principle P24.4 P26.1
    def test_a_consistent_rewrite_is_disputed_only_when_signed(self):
        # Stop after admission, before any result or failure record exists.
        self.auth.organization_reads = 1
        handle = self.approval(reads=1)
        self.auth.authorize(self.a, handle, "metadata.read", "alpha", "a" * 24, "invoke")
        self.auth.close(self.owner, handle, "cancelled")
        with self.assertRaises(PermissionError):
            self.approval(request_key="next", reads=1)
        self.change("UPDATE events SET snapshot=json_set(snapshot, '$.reason', 'outside_assignment', "
                    "'$.decision', 'deny') WHERE phase='invoke'")
        if self.keyring:
            with self.assertRaises(PermissionError):
                self.approval(request_key="next", reads=1)
            self.assertIn("invalid signature", self.dispute())
        else:
            self.assertEqual(self.read(self.approval(request_key="next", reads=1)), {"region": "east"})

    def tamper_reads(self, reads):
        self.change(f"UPDATE assignments SET reads={reads}")
        self.change(f"UPDATE events SET snapshot=json_set(snapshot, '$.reads', {reads}) WHERE phase='approve'")

    # principle P24
    def test_journal_with_more_reads_than_its_limit_is_disputed(self):
        handle = self.approval(reads=2)
        self.read(handle)
        self.read(handle)
        self.tamper_reads(1)
        with self.assertRaises(PermissionError):
            self.approval(request_key="after-edit", resource="beta")
        self.assertEqual(len(self.auth.history("reviewer")), 1)

    # principle P24
    def test_exhaustion_below_its_limit_is_disputed(self):
        handle = self.approval(reads=1)
        self.read(handle)
        self.denied(handle)
        self.tamper_reads(2)
        with self.assertRaises(PermissionError):
            self.approval(request_key="after-edit", resource="beta")
        self.assertEqual(len(self.auth.history("reviewer")), 1)

    # principle P24
    def test_store_from_before_read_budgets_opens(self):
        self.approval()
        self.auth.shutdown()
        self.change("ALTER TABLE assignments DROP COLUMN reads")
        self.change("UPDATE events SET snapshot=json_remove(snapshot, '$.reads') WHERE phase='approve'")
        self.restart_authority()
        self.auth.organization_reads = 2
        self.assertEqual(self.read(self.approval(request_key="after", reads=2)), {"region": "east"})

    # principle P24
    def test_edited_read_budget_is_disputed(self):
        self.approval(reads=1)
        self.change("UPDATE assignments SET reads=5")
        with self.assertRaises(PermissionError):
            self.approval(request_key="after-edit")
        self.assertEqual(len(self.auth.history("reviewer")), 1)

    # principle P37
    def test_journal_records_who_requested(self):
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 1)}
        self.tool.request(self.host.worker(self.a).channel, {"resource": "alpha", "request_key": "k"})
        self.approval()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(set(db.execute("SELECT requester FROM assignments").fetchall()),
                             {(self.owner,), (self.a,)})
        self.restart_authority()
        self.assertEqual(self.read(self.approval(request_key="after")), {"region": "east"})

    # principle P32
    def test_suspension_and_resumption_replay(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        self.auth.suspend("organization", "organization", "alpha")
        self.auth.lift("organization", "organization", "alpha")
        self.auth.resume(self.owner, handle)
        self.read(handle)
        self.assert_history("active", ["approve", "suspended", "active"])
        self.restart_authority()
        self.assertEqual(self.read(self.approval(request_key="after")), {"region": "east"})

    # principle P32.2
    def test_resume_before_last_lift_is_disputed_even_at_equal_times(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        self.auth.suspend("organization", "organization", "alpha")
        self.auth.suspend("alpha-owner", "owner", "alpha")
        self.auth.lift("organization", "organization", "alpha")
        self.auth.lift("alpha-owner", "owner", "alpha")
        self.auth.resume(self.owner, handle)
        self.read(handle)
        self.change("UPDATE events SET snapshot=json_set(snapshot, '$.restrictions', 3) WHERE phase='active'")
        self.assert_disputed()

    # principle P32.2
    def test_a_resumption_moved_out_of_order_is_disputed(self):
        self.auth.stewards = self.STEWARDS | {("organization", "organization", "beta")}
        alpha, beta = self.approval(), self.approval(request_key="beta", resource="beta")
        for resource in ("alpha", "beta"):  # Every record shares one timestamp. Revisions 1 to 4.
            self.auth.suspend("organization", "organization", resource)
            self.auth.lift("organization", "organization", resource)
        self.auth.resume(self.owner, beta)
        self.auth.resume(self.owner, alpha)
        self.auth.suspend("organization", "organization", "alpha")  # Revisions 5 and 6
        self.auth.lift("organization", "organization", "alpha")
        self.auth.resume(self.owner, alpha)
        self.assertEqual(self.read(alpha), {"region": "east"})
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT revision, json_extract(snapshot, '$.restrictions') FROM events "
                              "WHERE phase='active' ORDER BY revision").fetchall()
        self.assertEqual([position for _, position in rows], [4, 4, 6])
        for event, position in ((rows[1][0], 2),   # before a resumption already recorded
                                (rows[2][0], 4),   # before the suspension it lifts
                                (rows[2][0], 7)):  # after the last restriction change
            with self.subTest(event=event, position=position), closing(sqlite3.connect(self.path)) as db:
                db.row_factory = sqlite3.Row
                replay(db, self.auth._keys, self.auth._store)
                db.execute("UPDATE events SET snapshot=json_set(snapshot, '$.restrictions', ?) WHERE revision=?",
                           (position, event))
                with self.assertRaises((ValueError, sqlite3.Error)):
                    replay(db, self.auth._keys, self.auth._store)

    # principle P32.2
    def test_a_host_that_resumes_under_a_restriction_is_disputed(self):
        # A faulty host signs its own record, so only the order check can object.
        self.auth.stewards = self.STEWARDS
        handle, order = self.approval(), self.auth._resumption
        self.auth.suspend("organization", "organization", "alpha")
        with unittest.mock.patch.object(self.auth, "_resumption", lambda bound, now, _: order(bound, now, False)):
            self.auth.resume(self.owner, handle)
        self.assert_disputed()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertNotIn("invalid signature", db.execute("SELECT evidence FROM disputes").fetchone()[0])

    def test_a_release_on_a_fenced_host_is_recorded_and_keeps_nothing_pending(self):
        handle = self.approval()
        with self.assertRaises(PermissionError):
            with self.auth.reading(lambda: self.a, handle, "alpha"):
                self.auth._fenced = True
        self.assertFalse(self.auth._invoked)
        self.assertEqual([(event["phase"], event["reason"]) for event in self.auth.events[-2:]],
                         [("invoke", "approved"), ("release", "authority_unavailable")])

    def test_legacy_resumption_at_restart(self):
        # Data rows exported from 544e364 after suspend, lift and resume at time zero.
        fixture = "legacy-signed.sql" if self.keyring else "legacy.sql"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(Path(__file__).with_name(fixture).read_text())
        self.restart_authority()
        if self.keyring:
            self.assertEqual(self.read(self.approval()), {"region": "east"})
        else:
            self.assert_disputed()
            with closing(sqlite3.connect(self.path)) as db:
                self.assertIn("unsigned resumption lacks restriction revision",
                              db.execute("SELECT evidence FROM disputes").fetchone()[0])

    def assert_disputed(self):
        with self.assertRaises(PermissionError):
            self.approval(request_key="after-edit", resource="beta")
        self.assertEqual(len(self.auth.history("reviewer")), 1)

    # principle P20.3
    def test_a_commit_that_returns_to_a_stopped_host_is_quarantined(self):
        handle = self.writer()
        reply, request_id = self.late_commit(handle, "alpha", self.auth.shutdown)
        self.assertIsInstance(reply, PermissionError)
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]), ("commit", "quarantined"))

    # principle P20.3
    def test_a_commit_that_returns_to_a_fenced_host_is_quarantined(self):
        handle = self.writer()

        def fence():
            self.auth._fenced = True  # As a failed journal write leaves it.

        reply, request_id = self.late_commit(handle, "alpha", fence)
        self.assertIsInstance(reply, PermissionError)
        self.assertEqual((self.auth.events[-1]["phase"], self.auth.events[-1]["reason"]), ("commit", "quarantined"))
        self.assertEqual(self.lab.statuses["alpha"], "held")

    # principle P38
    def test_a_fenced_or_stopped_host_lists_nothing(self):
        self.wire(self.REGION)
        self.auth.discoverable = {(self.a, "alpha", "metadata-region@1")}
        self.assertTrue(self.discover())
        self.approval()
        self.change("UPDATE assignments SET resource='beta'")
        self.assert_disputed()
        with self.assertRaises(PermissionError):
            self.discover()
        self.assertEqual(self.auth.events[-1]["reason"], "authority_unavailable")
        self.auth.shutdown()
        with self.assertRaises(PermissionError):
            self.discover()

    def test_fenced_host_refuses_resumption(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        self.auth.suspend("organization", "organization", "alpha")
        self.auth.lift("organization", "organization", "alpha")
        self.auth._fenced = True
        with self.assertRaises(PermissionError):
            self.auth.resume(self.owner, handle)
        self.auth._fenced = False
        self.auth.resume(self.owner, handle)
        self.assertEqual(self.read(handle), {"region": "east"})

    # principle P32
    def test_same_level_escalation_replays(self):
        self.auth.stewards = self.STEWARDS
        self.approval()
        self.auth.suspend("organization", "organization", "alpha")
        self.auth.restrict("organization", "organization", "alpha")
        self.assert_history("revoked", ["approve", "suspended", "revoked"])
        self.restart_authority()
        other = self.approval(request_key="after", resource="beta")
        self.assertEqual(self.read(other, resource="beta"), {"region": "west"})

    def test_repeated_transition_is_disputed(self):
        self.auth.stewards = self.STEWARDS
        self.approval()
        self.auth.suspend("organization", "organization", "alpha")
        # Rewrite the suspension as a resumption of an active assignment.
        self.change("UPDATE events SET phase='active', snapshot=json_set(snapshot, '$.state', 'active') "
                    "WHERE phase='suspended'")
        self.change("UPDATE assignments SET state='active'")
        self.assert_disputed()

    def test_repeated_suspension_is_disputed(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        self.lab.now = 1
        self.auth.suspend("organization", "organization", "alpha")
        self.auth.lift("organization", "organization", "alpha")
        self.lab.now = 2
        self.auth.resume(self.owner, handle)
        self.lab.now = 3
        self.auth.suspend("organization", "organization", "alpha")
        # Rewrite the resumption as a second suspension at the first one's instant.
        self.change("UPDATE events SET phase='suspended', recorded_at=1, "
                    "snapshot=json_set(snapshot, '$.state', 'suspended') WHERE phase='active'")
        self.assert_disputed()

    def test_suspension_cannot_cause_a_revocation(self):
        self.auth.stewards = self.STEWARDS
        self.approval()
        self.auth.restrict("organization", "organization", "alpha")
        self.change("UPDATE restriction_events SET action='suspend'")
        self.assert_disputed()

    def test_suspension_without_a_matching_record_is_disputed(self):
        self.auth.stewards = self.STEWARDS
        self.approval()
        self.auth.suspend("organization", "organization", "alpha")
        self.change("UPDATE restriction_events SET recorded_at=5")
        self.assert_disputed()

    # principle P32
    def test_release_after_suspension_and_resumption_is_disputed(self):
        self.auth.stewards = self.STEWARDS
        handle = self.approval()
        self.read(handle)
        self.lab.now = 1
        self.auth.suspend("organization", "organization", "alpha")
        self.auth.lift("organization", "organization", "alpha")
        self.auth.resume(self.owner, handle)
        # Move the release after the suspension and resumption, as if a resumed read released it.
        with closing(sqlite3.connect(self.path)) as db, db:
            order = [r[0] for r in db.execute("SELECT phase FROM events ORDER BY revision")]
            self.assertEqual(order, ["approve", "invoke", "release", "suspended", "active"])
            db.execute("UPDATE events SET revision=100 WHERE phase='release'")
            db.execute("UPDATE events SET revision=revision-1 WHERE phase IN ('suspended', 'active')")
            db.execute("UPDATE events SET revision=5, recorded_at=1, snapshot=json_set(snapshot, '$.time', 1) "
                       "WHERE phase='release'")
        self.assert_disputed()

    # principle P46.2 P46.3
    def test_pinned_definition_survives_restart_and_edits_are_disputed(self):
        self.wire(self.REGION)
        handle = self.approval(capability="metadata-region@1")
        self.tool.adapter = "other"
        self.denied(handle)
        self.tool.adapter = "region-adapter"
        self.assertEqual(self.read(handle), {"region": "east"})
        self.restart_authority()
        self.wire(self.REGION)
        self.assertEqual(self.read(self.approval(request_key="after", capability="metadata-region@1")),
                         {"region": "east"})
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT DISTINCT definition FROM assignments").fetchall(),
                             [(self.REGION.digest,)])
        self.change(f"UPDATE assignments SET definition='{self.BROAD.digest}'")
        self.assert_disputed()

    # principle P23.3
    def test_journal_with_a_requester_the_host_would_refuse_is_disputed(self):
        self.approval(requester="discovery")
        self.edit_approval(requester="'Bad Name'")
        self.assert_disputed()

    def edit_approval(self, **values):
        for column, value in values.items():
            self.change(f"UPDATE assignments SET {column}={value}")
            self.change(f"UPDATE events SET snapshot=json_set(snapshot, '$.{column}', {value}) WHERE phase='approve'")

    # principle P30
    def test_failures_and_reviews_replay_after_restart(self):
        self.auth.recovery = {"alpha": "review"}
        self.failing_handle = reviewed = self.approval()
        self.fail_next_read()
        self.auth.review(self.owner, reviewed)
        self.assertEqual(self.read(reviewed), {"region": "east"})
        self.failing_handle = self.approval(request_key="pending", resource="alpha")
        self.fail_next_read()
        self.restart_authority()
        self.assertEqual(self.auth.history("reviewer"), [])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(sorted(db.execute("SELECT unreviewed FROM assignments")), [(0,), (1,)])
            self.assertEqual([p for (p,) in db.execute("SELECT phase FROM events WHERE phase IN ('failed', 'reviewed')")],
                             ["failed", "reviewed", "failed"])

    # principle P30
    def test_a_failure_under_a_broken_clock_fences_the_host(self):
        self.auth.recovery = {"alpha": "review"}
        handle = self.approval()

        def failing(resource, request_id):
            self.lab.now = float("nan")
            raise ZeroDivisionError("provider failed")

        self.tool.provider = failing
        with self.assertRaises(ZeroDivisionError):
            self.direct(handle)
        self.lab.now = 0
        self.tool.provider = self.lab.metadata
        with self.assertRaises(PermissionError):
            self.approval(request_key="after", resource="beta")

    # principle P30
    def test_an_unreviewed_failure_blocks_a_preapproved_request_after_restart(self):
        self.auth.recovery = {"alpha": "review"}
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 5)}
        request = dict(resource="alpha", request_key="first")
        self.failing_handle = self.host.worker(self.a).invoke(self.tool, request, method="request")["handle"]
        self.fail_next_read()
        self.restart_authority()
        self.auth.recovery = {"alpha": "review"}
        self.auth.preapproved = {(self.a, "alpha"): (self.owner, 30, 5)}
        with self.assertRaises(PermissionError):
            self.host.worker(self.a).invoke(self.tool, dict(request, request_key="second"), method="request")
        # The owner may still approve directly; that is the owner's own decision.
        self.assertTrue(self.approval(request_key="owner-decides"))

    # principle P30
    def test_a_forged_review_or_failed_approval_is_disputed(self):
        for edit in ("UPDATE events SET phase='reviewed', snapshot=json_object('generation', "
                     "json_extract(snapshot, '$.generation')) WHERE phase='failed'",
                     "UPDATE events SET snapshot=json_set(snapshot, '$.unreviewed', 1) WHERE phase='approve'"):
            with self.subTest(edit=edit):
                self.setUp()
                self.auth.recovery = {"alpha": "review"}
                self.failing_handle = self.approval()
                self.fail_next_read()
                self.change(edit)
                self.assert_disputed()

    # principle P30
    def test_clearing_or_inventing_a_failure_is_disputed(self):
        for setup, edit in ((True, "UPDATE assignments SET unreviewed=0"), (False, "UPDATE assignments SET unreviewed=1")):
            with self.subTest(edit=edit):
                self.setUp()
                self.auth.recovery = {"alpha": "review"}
                self.failing_handle = self.approval()
                if setup:
                    self.fail_next_read()
                self.change(edit)
                self.assert_disputed()

    # principle P30.2
    def test_store_from_before_recovery_opens(self):
        self.approval()
        self.auth.shutdown()
        self.change("ALTER TABLE assignments DROP COLUMN unreviewed")
        self.restart_authority()
        self.auth.recovery = {"alpha": "review"}
        self.failing_handle = self.approval(request_key="after")
        self.fail_next_read()
        self.denied(self.failing_handle)
        self.assertEqual(self.auth.events[-1]["reason"], "review_required")

    def test_pinned_capability_and_digest_must_appear_together(self):
        self.wire(self.REGION)
        self.approval(capability="metadata-region@1")
        self.edit_approval(definition="NULL")
        self.assert_disputed()

    def test_malformed_pinned_digest_is_disputed(self):
        self.wire(self.REGION)
        self.approval(capability="metadata-region@1")
        self.edit_approval(definition="'sha256:x'")
        self.assert_disputed()

    def test_malformed_pinned_capability_is_disputed(self):
        self.wire(self.REGION)
        self.approval(capability="metadata-region@1")
        self.edit_approval(capability="'Bad@1'")
        self.assert_disputed()

    # principle P46
    def test_decision_must_name_its_assignments_definition(self):
        self.wire(self.REGION)
        self.read(self.approval(capability="metadata-region@1"))
        self.change("UPDATE events SET snapshot=json_set(snapshot, '$.capability', NULL) WHERE phase='release'")
        self.assert_disputed()

    # principle P46.2
    def test_store_from_before_capabilities_opens(self):
        self.approval()
        self.auth.shutdown()
        for column in ("capability", "definition"):
            self.change(f"ALTER TABLE assignments DROP COLUMN {column}")
        self.restart_authority()
        self.wire(self.REGION)
        self.assertEqual(self.read(self.approval(request_key="after", capability="metadata-region@1")),
                         {"region": "east"})

    # principle P46
    def test_unpinned_assignment_cannot_record_an_adapter_denial(self):
        handle = self.approval()
        self.denied(handle, resource="beta")
        self.change("UPDATE events SET snapshot=json_set(snapshot, '$.reason', 'adapter_unapproved') "
                    "WHERE phase='invoke'")
        self.assert_disputed()

    def test_store_opened_with_an_unknown_keyring_is_disputed(self):
        self.approval()
        self.keyring = ({"other": b"o" * 32}, "other", "store-a")
        self.restart_authority()
        self.assert_disputed()

    # principle P32
    def test_resumed_row_without_a_record_is_disputed(self):
        self.auth.stewards = self.STEWARDS
        self.approval()
        self.auth.suspend("organization", "organization", "alpha")
        self.change("UPDATE assignments SET state='active'")
        with self.assertRaises(PermissionError):
            self.approval(request_key="after-edit", resource="beta")
        self.assertEqual(len(self.auth.history("reviewer")), 1)

    def test_stopped_or_fenced_host_refuses_surrender(self):
        handle = self.approval()
        self.auth._fenced = True
        with self.assertRaises(PermissionError):
            self.surrender(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "authority_unavailable")
        self.auth._fenced = False
        self.auth.shutdown()
        with self.assertRaises(PermissionError):
            self.surrender(handle)
        self.assertEqual(self.auth.events[-1]["reason"], "authority_unavailable")
        self.assert_history("active", ["approve"])

    def test_failed_surrender_withholds_a_pending_release(self):
        entered, resume = Event(), Event()
        handle = self.approval()

        def paused(resource, request_id):
            result = self.lab.metadata(resource, request_id)
            entered.set()
            self.assertTrue(resume.wait(5))
            return result

        self.tool.provider = paused
        channel = self.host.worker(self.a).channel
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                with unittest.mock.patch.object(self.auth, "_transition",
                                                side_effect=sqlite3.OperationalError):
                    with self.assertRaises(PermissionError):
                        self.tool.surrender(channel, {"handle": handle})
            finally:
                resume.set()
            # An unconfirmed surrender fences the host, so the release is withheld.
            with self.assertRaises(PermissionError):
                future.result(timeout=5)
        self.assertEqual(len(self.lab.calls), 1)
        # A fenced host refuses before recording a decision (PFL-066).
        self.assertFalse(any(e["phase"] == "release" and e["decision"] == "allow"
                             for e in self.auth.events))
        self.assert_history("active", ["approve"])

    def test_single_expiry_after_identity_check(self):
        handle = self.approval(duration=1)
        self.lab.now = 1
        self.denied(handle, caller=self.b)
        self.assert_history("active", ["approve"])
        self.denied(handle, resource="beta")
        self.denied(handle)
        self.assertEqual(self.auth.close(self.owner, handle, "completed"), "expired")
        self.assert_history("expired", ["approve", "expired"])

    # principle P06.2 P28.1 P28.4
    def test_cancellation_during_read_withholds_result(self):
        super().test_cancellation_during_read_withholds_result()
        self.denied(self.approval())
        self.assertEqual(len(self.lab.calls), 1)
        self.assert_history("cancelled", ["approve", "cancelled"])

    # principle P22.2
    def test_terminal_journal_failure_rolls_back_and_blocks_retry(self):
        handle = self.approval()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER fail BEFORE INSERT ON events
                          BEGIN SELECT RAISE(ABORT, 'injected'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.auth.close(self.owner, handle, "cancelled")
        self.assert_history("active", ["approve"])
        self.denied(handle)
        with self.assertRaises(PermissionError):
            self.approval()

    def test_invalid_time_cannot_release_data(self):
        def invalid_clock(resource, request_id):
            self.lab.now = float("nan")
            return self.lab.metadata(resource, request_id)

        self.tool.provider = invalid_clock
        with self.assertRaises(PermissionError):
            self.read(self.approval())
        self.assertEqual(len(self.lab.calls), 1)

        event = self.auth.events[-1]
        self.assertEqual((event["time"], event["phase"], event["reason"]),
                         (None, "release", "invalid_time"))
        self.lab.now = 1
        self.tool.provider = self.lab.metadata
        self.assertEqual(self.read(self.approval()), {"region": "east"})

    def test_changed_scope_between_decisions_blocks_release(self):
        def change_scope(resource, request_id):
            result = self.lab.metadata(resource, request_id)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE assignments SET resource='beta'")
            return result

        self.tool.provider = change_scope
        handle = self.approval()
        with self.assertRaises(PermissionError):
            self.read(handle)
        self.denied(handle)
        self.assertEqual(len(self.lab.calls), 1)

    # principle P20.2
    def test_every_clock_fault_is_refused_before_a_change_or_denied_and_recorded(self):
        """PFL-059, PFL-134: any fault, not only OSError and ValueError. A clock that raises fences the host, as
        before (EA-REV-001); a reading no comparison can use is recorded as invalid_time. Owner and steward changes
        refuse without fencing, as in memory."""
        self.auth.shutdown()
        stores = iter(range(10 ** 6))

        def fresh(fault):
            clock = Mock(return_value=0)
            self.path = self.path.with_name(f"faults-{next(stores)}.db")
            self.auth = self.tool.authority = self.open_authority(clock)
            self.auth.stewards = self.STEWARDS
            handle = self.approval()
            clock.side_effect = reading(fault)
            return clock, handle, len(self.auth.events)

        def worker_denial(call, fault, start, before):
            with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                call()
            raised = isinstance(fault, BaseException)
            events = self.auth.events[start:]
            self.assertEqual([(e["decision"], e["reason"], e["time"]) for e in events],
                             [("deny", "authority_unavailable" if raised else "invalid_time", None)])
            self.assertEqual(self.auth._fenced, raised)
            self.assertEqual(len(self.lab.calls), before)
            self.assertNotIn("synthetic-clock-detail", json.dumps(self.auth.events))

        for fault in CLOCK_FAULTS:
            with self.subTest(fault=repr(fault)[:24], step="approve"):
                clock, _, start = fresh(fault)
                assignments = dict(self.auth._assignments)
                with self.assertRaisesRegex(ValueError, "^Invalid authority time$"):
                    self.approval(request_key="faulted")
                self.assertEqual((self.auth._assignments, len(self.auth.events), self.auth._fenced),
                                 (assignments, start, False))
                clock.side_effect = None
                self.approval(request_key="faulted")
            with self.subTest(fault=repr(fault)[:24], step="close"):
                clock, handle, start = fresh(fault)
                with self.assertRaisesRegex(ValueError, "^Invalid authority time$"):
                    self.auth.close(self.owner, handle, "cancelled")
                self.assertEqual((self.auth._assignments[handle].state, len(self.auth.events), self.auth._fenced),
                                 ("active", start, False))
                clock.side_effect = None
                self.assertEqual(self.auth.close(self.owner, handle, "cancelled"), "cancelled")
            with self.subTest(fault=repr(fault)[:24], step="status"):
                clock, handle, start = fresh(fault)
                worker_denial(lambda: self.status(handle), fault, start, len(self.lab.calls))
            with self.subTest(fault=repr(fault)[:24], step="read"):
                clock, handle, start = fresh(fault)
                worker_denial(lambda: self.read(handle), fault, start, len(self.lab.calls))
            with self.subTest(fault=repr(fault)[:24], step="release"):
                clock, handle, start = fresh(fault)
                clock.side_effect = [0, fault]  # The invoke reads a good clock; the release reads the fault.
                before = len(self.lab.calls)
                with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                    self.read(handle)
                raised = isinstance(fault, BaseException)
                self.assertEqual((len(self.lab.calls) - before, self.auth.events[-1]["reason"], self.auth._fenced),
                                 (1, "authority_unavailable" if raised else "invalid_time", raised))
                self.assertEqual(self.auth._invoked, {}, "the release left its invoke waiting")
            with self.subTest(fault=repr(fault)[:24], step="review"):
                clock, handle, _ = fresh(fault)
                clock.side_effect = None
                self.auth.recovery = {"alpha": "review"}
                self.failing_handle = handle
                self.fail_next_read()
                start, reads = len(self.auth.events), clock.call_count
                clock.side_effect = reading(fault)
                with self.assertRaises(PermissionError):
                    self.auth.review(self.owner, handle)
                # A review waits for a working clock. It does not fence the host or read the clock again.
                self.assertEqual((clock.call_count - reads, self.auth._fenced), (1, False))
                self.assertEqual([(e["phase"], e["reason"], e["time"]) for e in self.auth.events[start:]],
                                 [("review", "nothing_to_review", None)])
            with self.subTest(fault=repr(fault)[:24], step="restrict"):
                clock, handle, start = fresh(fault)
                with self.assertRaises(PermissionError):
                    self.auth.restrict("alpha-owner", "owner", "alpha")
                self.assertEqual([(e["phase"], e["reason"], e["time"]) for e in self.auth.events[start:]],
                                 [("restrict", "invalid_time", None)])
                self.assertEqual((self.auth._assignments[handle].state, self.auth._fenced), ("active", False))

    # principle P20.2
    def test_expiry_and_audit_share_one_time_sample(self):
        clock = Mock(return_value=0)
        self.auth.shutdown()
        # Workers spawned in setUp can still hold the old lease until they exec (PFL-074).
        self.path = self.path.with_name("mock-clock.db")
        self.auth = _SQLiteApprovals(self.path, self.permissions, clock)
        self.addCleanup(self.auth.shutdown)
        self.tool.authority = self.auth
        handle = self.approval(duration=1)
        clock.side_effect = [1, float("nan")]
        self.denied(handle)
        self.assert_history("expired", ["approve", "expired"])
        self.assertEqual(self.auth.events[-1]["time"], 1)
        self.assertEqual(clock.call_count, 2)
        clock.side_effect = None
        clock.return_value = 2
        self.denied(handle)
        self.assert_history("expired", ["approve", "expired"])

    def decisions(self):
        with closing(sqlite3.connect(self.path)) as db:
            return [json.loads(row[0]) for row in db.execute("""
                SELECT snapshot FROM events WHERE phase IN ('invoke', 'release')
                ORDER BY revision
            """)]

    def fail_insert(self, phase, failure="ABORT, 'injected'"):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(f"""CREATE TRIGGER fail_insert BEFORE INSERT ON events
                           WHEN NEW.phase = '{phase}'
                           BEGIN SELECT RAISE({failure}); END""")

    # principle P08.2 P21.1
    def test_durable_intent_precedes_provider_and_distinguishes_failure(self):
        handle = self.approval()
        original = self.tool.provider

        def failed_provider(resource, request_id):
            self.lab.calls.append((resource, request_id))
            self.assertEqual(self.decisions()[0]["request_id"], request_id)
            raise RuntimeError("provider failed")

        self.tool.provider = failed_provider
        # Invoke the tool directly so the local worker need not wait for a
        # reply when this synthetic provider raises instead of returning.
        with self.assertRaisesRegex(RuntimeError, "provider failed"):
            self.tool.invoke(self.host.worker(self.a).channel, {
                "handle": handle, "action": "metadata.read", "resource": "alpha",
            })
        self.assertEqual(len(self.lab.calls), 1)
        self.tool.provider = original
        self.assertEqual(self.read(handle), {"region": "east"})
        self.denied(handle, resource="beta")
        events = self.decisions()
        self.assertEqual([(e["phase"], e["decision"]) for e in events],
                         [("invoke", "allow"), ("invoke", "allow"),
                          ("release", "allow"), ("invoke", "deny")])
        self.assertTrue(all(e["kind"] == "authorization" for e in events))
        failed, succeeded = self.lab.calls
        self.assertEqual(failed, ("alpha", events[0]["request_id"]))
        self.assertEqual(succeeded, ("alpha", events[1]["request_id"]))
        self.assertNotEqual(failed[1], succeeded[1])
        self.assertEqual(events[2]["request_id"], succeeded[1])
        self.assertNotIn(events[3]["request_id"], (failed[1], succeeded[1]))
        self.assertEqual(events[3]["requested_resource"], "beta")
        self.assertEqual(events[3]["approved_resource"], "alpha")
        for secret in (handle, "synthetic-private-field", "east"):
            self.assertFalse(secret in json.dumps(events))

    # principle P21.2
    def test_missing_invocation_record_prevents_provider_call(self):
        handle = self.approval()
        self.fail_insert("invoke")
        self.denied(handle)
        self.assertEqual(self.decisions(), [])
        self.assertEqual(self.auth.events[-1]["reason"], "authority_unavailable")

    # principle P21.3
    def test_silently_skipped_release_record_withholds_result(self):
        handle = self.approval()
        self.fail_insert("release", "IGNORE")
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.read(handle)
        self.assertEqual(len(self.lab.calls), 1)
        self.assertEqual([e["phase"] for e in self.decisions()], ["invoke"])
        self.assertEqual(self.auth.events[-1]["decision"], "deny")
        self.denied(handle)

    # principle P22.2
    def test_failed_cancellation_fences_pending_release_and_survives_restart(self):
        handle = self.approval()
        entered, resume = Event(), Event()

        def paused(resource, request_id):
            result = self.lab.metadata(resource, request_id)
            entered.set()
            self.assertTrue(resume.wait(5))
            return result

        self.tool.provider = paused
        self.fail_insert("cancelled")
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.read, handle)
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(sqlite3.IntegrityError):
                    self.auth.close(self.owner, handle, "cancelled")
                self.assert_history("active", ["approve"])
                with closing(sqlite3.connect(self.path)) as db:
                    db.execute("DROP TRIGGER fail_insert")
            finally:
                resume.set()
            with self.assertRaises(PermissionError):
                future.result(timeout=5)
        self.denied(handle)
        self.assertEqual([e["phase"] for e in self.decisions()], ["invoke"])
        self.restart_authority()
        self.denied(handle)
        with self.assertRaises(PermissionError):
            self.approval()
        self.assertEqual(len(self.lab.calls), 1)
        self.assertEqual(self.read(self.approval(request_key="fresh")), {"region": "east"})

    # principle P21.3
    def test_release_commit_failure_cannot_publish_a_staged_allow(self):
        handle = self.approval()
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE deferred_check (
                    ref TEXT REFERENCES assignments(reference) DEFERRABLE INITIALLY DEFERRED
                );
                CREATE TRIGGER fail_commit AFTER INSERT ON events WHEN NEW.phase='release'
                BEGIN INSERT INTO deferred_check VALUES ('missing'); END;
            """)
        with self.assertRaisesRegex(PermissionError, "^Access denied$"):
            self.read(handle)
        self.assertEqual(len(self.lab.calls), 1)
        self.assertEqual([e["phase"] for e in self.decisions()], ["invoke"])
        self.assertEqual([(e["phase"], e["decision"]) for e in self.auth.events],
                         [("approve", "allow"), ("invoke", "allow"), ("release", "deny")])
        self.denied(handle)

    def change(self, sql):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(sql)

    def test_a_briefly_shared_lease_does_not_block_a_restart(self):
        # A child forked while the lease is held shares the lock until it closes its copy (PFL-096).
        shared = os.dup(self.auth._lease.fileno())
        self.auth.shutdown()
        release = Timer(0.1, os.close, (shared,))
        release.start()
        self.addCleanup(release.join)
        self.restart_authority()
        self.assertTrue(self.approval(request_key="after"))

    # principle P03.3
    def test_exclusive_generation_and_fresh_channel(self):
        old = self.approval()
        previous = self.host.worker(self.a)
        with self.assertRaises(BlockingIOError):
            self.open_authority()
        self.assertTrue(self.approval() == old)
        self.restart_authority()
        fresh = self.approval(request_key="fresh")
        with self.assertRaises(PermissionError):
            previous.invoke(self.tool, dict(handle=fresh, action="metadata.read", resource="alpha"))
        self.assertTrue(previous.process.is_alive())
        self.denied(old)
        self.assertFalse(self.lab.calls)
        self.assertEqual(self.read(fresh), {"region": "east"})

    # principle P27.1 P27.2
    def test_repair_requires_independent_attestation_then_restart(self):
        handle = self.approval()
        self.auth.close(self.owner, handle, "cancelled")
        self.change("UPDATE assignments SET state='active'")
        self.restart_authority()
        self.denied(handle)
        for actor in (self.owner, "reconciler", self.a):
            with self.assertRaises(PermissionError):
                self.auth.history(actor)
        dispute, = self.auth.history("reviewer")
        self.assertTrue("active" in dispute["evidence"])
        self.assertTrue("cancelled" in dispute["evidence"])
        self.assertFalse(handle in dispute["evidence"])
        with self.assertRaises(ValueError):
            self.auth.reconcile("reconciler", dispute["id"])
        self.change("UPDATE assignments SET state='cancelled'")
        self.restart_authority()
        with self.assertRaises(PermissionError):
            self.approval(request_key="fresh")
        for actor in (self.owner, "reviewer", self.a):
            with self.assertRaises(PermissionError):
                self.auth.reconcile(actor, dispute["id"])
        self.auth.reconcile("reconciler", dispute["id"])
        with self.assertRaises(PermissionError):
            self.approval(request_key="fresh")
        self.restart_authority()
        resolved, = self.auth.history("reviewer")
        self.assertEqual(resolved["resolved_by"], "reconciler")
        self.assertTrue(resolved["evidence"] == dispute["evidence"])
        self.denied(handle)
        with self.assertRaises(PermissionError):
            self.approval()
        self.assertFalse(self.lab.calls)
        self.assertEqual(self.read(self.approval(request_key="fresh")), {"region": "east"})

    # principle P27.1
    def test_disagreement_at_release_blocks_pending_result_even_after_repair(self):
        handle = self.approval()

        def paused(resource, request_id):
            result = self.lab.metadata(resource, request_id)
            self.change("UPDATE assignments SET state='cancelled'")
            self.denied(handle, caller=self.b)
            self.change("UPDATE assignments SET state='active'")
            self.auth.reconcile("reconciler", 1)
            return result

        self.tool.provider = paused
        with self.assertRaises(PermissionError):
            self.read(handle)
        self.assertEqual(len(self.lab.calls), 1)
        self.assertEqual([e["phase"] for e in self.decisions()], ["invoke"])
        self.restart_authority()
        self.denied(handle)
        with self.assertRaises(PermissionError):
            self.approval()

    def test_release_itself_replays_before_delivery(self):
        handle = self.approval()

        def changed(resource, request_id):
            self.change("DELETE FROM events WHERE phase='invoke'")
            return self.lab.metadata(resource, request_id)

        self.tool.provider = changed
        with self.assertRaises(PermissionError):
            self.read(handle)
        self.assertEqual(len(self.lab.calls), 1)
        self.assertEqual(len(self.auth.history("reviewer")), 1)

    # principle P28
    def test_consistent_prefix_is_history_only(self):
        old = self.approval()
        self.auth.close(self.owner, old, "cancelled")
        self.change("DELETE FROM events WHERE phase='cancelled'")
        self.change("UPDATE sqlite_sequence SET seq=1 WHERE name='events'")
        self.change("UPDATE assignments SET state='active'")
        self.restart_authority()
        self.assertEqual(self.auth.history("reviewer"), [])
        self.denied(old)
        with self.assertRaises(PermissionError):
            self.approval()
        self.assertFalse(self.lab.calls)

    def test_denial_must_match_invocation_identity(self):
        handle = self.approval()
        self.denied(handle, resource="beta")
        self.change("""UPDATE events SET snapshot=replace(snapshot, 'outside_assignment',
                       'wrong_worker') WHERE phase='invoke'""")
        self.denied(handle)
        self.assertEqual(len(self.auth.history("reviewer")), 1)

    def test_recipient_denial_cannot_describe_invocation(self):
        handle = self.approval()
        self.denied(handle, caller=self.b)
        self.change("""UPDATE events SET snapshot=replace(snapshot, 'wrong_worker',
                       'wrong_recipient') WHERE phase='invoke'""")
        self.denied(handle)
        self.assertEqual(len(self.auth.history("reviewer")), 1)

    # Shared cases that the register also cites as evidence on the durable store.
    # principle P39.1
    def test_a_case_for_more_authority_grants_nothing_until_an_offer_is_freshly_approved(self):
        super().test_a_case_for_more_authority_grants_nothing_until_an_offer_is_freshly_approved()

    # principle P33.3
    def test_a_shared_limit_admits_one_of_two_concurrent_reservations(self):
        super().test_a_shared_limit_admits_one_of_two_concurrent_reservations()

    # principle P47.1 P47.2 P47.4
    def test_an_agent_outlives_its_executions_but_only_an_execution_holds_authority(self):
        super().test_an_agent_outlives_its_executions_but_only_an_execution_holds_authority()

    # principle P38.1
    def test_discovery_lists_only_what_policy_allows(self):
        super().test_discovery_lists_only_what_policy_allows()

    # principle P17.1
    def test_shared_read_contract(self):
        super().test_shared_read_contract()

    # principle P29
    def test_a_required_narrower_operation_blocks_broader_access_without_a_provider_call(self):
        super().test_a_required_narrower_operation_blocks_broader_access_without_a_provider_call()

    # principle P29
    def test_a_suspension_still_outranks_a_requirement_at_release(self):
        super().test_a_suspension_still_outranks_a_requirement_at_release()

    # principle P20.2
    def test_a_change_the_journal_holds_stands_and_its_record_follows(self):
        # EA-REV-010: the transaction commits first, so a refused record may not hide or half undo the change.
        self.auth.stewards = self.STEWARDS
        self.auth.recovery = {"alpha": "review"}
        with self.refusing():
            handle = self.approval()
        self.assertEqual(self.approval(), handle)
        self.assertEqual(len(self.auth._assignments), 1)
        self.auth.suspend("organization", "organization", "alpha")
        with self.refusing():
            self.auth.lift("organization", "organization", "alpha")
            self.auth.resume(self.owner, handle)
        self.failing_handle = handle
        self.fail_next_read()
        with self.refusing():
            self.auth.review(self.owner, handle)
        self.assertEqual(self.read(handle), {"region": "east"})
        phases = [e["phase"] for e in self.auth.events if e["decision"] == "allow"]
        self.assertEqual([phases.count(p) for p in ("approve", "lift", "resume", "review")], [1, 1, 1, 1])

    def test_sqlite_authorize_refuses_launch_and_bind_without_fencing(self):
        # SQLite replay() only accepts invoke/release; reject launch/bind/typo up front without fencing.
        for phase in ("launch", "bind", "typo"):
            with self.subTest(phase=phase):
                self.setUp()
                handle = self.approval()
                with self.assertRaisesRegex(ValueError, "^Invalid metadata phase$"):
                    self.auth.authorize(self.a, handle, "metadata.read", "alpha", "a" * 24, phase)
                self.assertFalse(self.auth._fenced)
                self.assertEqual(self.auth.history("reviewer"), [])
                # The store stays healthy: new approvals and valid invoke/release still succeed (unpinned returns None).
                fresh = self.approval(request_key="after-bad-phase")
                self.assertIsNone(self.auth.authorize(self.a, fresh, "metadata.read", "alpha", "b" * 24, "invoke"))
                self.assertIsNone(self.auth.authorize(self.a, fresh, "metadata.read", "alpha", "b" * 24, "release"))

    def test_sqlite_authorize_refuses_malformed_request_id_without_fencing(self):
        # SQLite replay() requires 24 lowercase hex chars for request_id; reject others up front without fencing.
        for bad_id in ("short", "g" * 24, "A" * 24, "", None):
            with self.subTest(request_id=bad_id):
                self.setUp()
                handle = self.approval()
                with self.assertRaisesRegex(ValueError, "^Invalid request ID$"):
                    self.auth.authorize(self.a, handle, "metadata.read", "alpha", bad_id, "invoke")
                self.assertFalse(self.auth._fenced)
                self.assertEqual(self.auth.history("reviewer"), [])
                fresh = self.approval(request_key="after-bad-request-id")
                self.assertIsNone(self.auth.authorize(self.a, fresh, "metadata.read", "alpha", "c" * 24, "invoke"))
                self.assertIsNone(self.auth.authorize(self.a, fresh, "metadata.read", "alpha", "c" * 24, "release"))

    def test_fenced_and_stopped_sqlite_store_refuses_escalations_and_settle(self):
        # Accepted controls before fencing.
        first = self.auth.escalate(self.a, "alpha", "Need read?", "a" * 24)["reference"]
        second = self.auth.escalate(self.a, "beta", "Need beta?", "b" * 24)["reference"]
        self.assertEqual(len(self.auth.escalations(self.owner)), 2)
        self.auth.offer(self.owner, first, duration=10, reads=1)
        self.auth.decline(self.owner, first)
        self.auth.settle(self.owner, "alpha")
        # Fence via real store dispute, then check all five methods fail closed (P22, PFL-088).
        handle = self.approval(request_key="to-tamper")
        self.auth.close(self.owner, handle, "cancelled")
        self.change("UPDATE assignments SET state='active' WHERE state='cancelled'")
        with self.assertRaises(PermissionError):
            self.approval(request_key="trigger-fence")
        self.assertTrue(self.auth._fenced)
        for name, call in (
            ("escalate", lambda: self.auth.escalate(self.a, "alpha", "After fence?", "c" * 24)),
            ("escalations", lambda: self.auth.escalations(self.owner)),
            ("offer", lambda: self.auth.offer(self.owner, second, duration=10, reads=1)),
            ("decline", lambda: self.auth.decline(self.owner, second)),
            ("settle", lambda: self.auth.settle(self.owner, "beta")),
        ):
            with self.subTest(state="fenced", call=name), self.assertRaises(PermissionError):
                call()
        # Same for a stopped (shutdown) host that is not fenced via dispute.
        self.setUp()
        third = self.auth.escalate(self.a, "alpha", "Before stop?", "d" * 24)["reference"]
        self.auth.shutdown()
        for name, call in (
            ("escalate", lambda: self.auth.escalate(self.a, "alpha", "After stop?", "e" * 24)),
            ("escalations", lambda: self.auth.escalations(self.owner)),
            ("offer", lambda: self.auth.offer(self.owner, third, duration=10, reads=1)),
            ("decline", lambda: self.auth.decline(self.owner, third)),
            ("settle", lambda: self.auth.settle(self.owner, "alpha")),
        ):
            with self.subTest(state="stopped", call=name), self.assertRaises(PermissionError):
                call()

    def test_sqlite_unsettled_tracks_restrictions_across_restart_and_lift(self):
        # P45: unsettled()["restrictions"] reflects live SQLite restrictions across restrict, suspend, restart, lift.
        self.auth.stewards = self.STEWARDS
        self.assertEqual(self.auth.unsettled()["restrictions"], [])
        self.auth.restrict("organization", "organization", "alpha")
        self.assertEqual(set(self.auth.unsettled()["restrictions"]), {"organization/alpha"})
        self.auth.suspend("alpha-owner", "owner", "alpha")
        self.assertEqual(set(self.auth.unsettled()["restrictions"]), {"organization/alpha", "owner/alpha"})
        self.restart_authority()
        self.auth.stewards = self.STEWARDS
        self.assertEqual(set(self.auth.unsettled()["restrictions"]), {"organization/alpha", "owner/alpha"})
        self.auth.lift("organization", "organization", "alpha")
        self.assertEqual(set(self.auth.unsettled()["restrictions"]), {"owner/alpha"})
        self.auth.lift("alpha-owner", "owner", "alpha")
        self.assertEqual(self.auth.unsettled()["restrictions"], [])

    def test_sqlite_unsettled_tracks_registry_restriction_on_startup(self):
        # A registry entry applied on startup via _apply_registry() also populates unsettled()["restrictions"].
        self.use_registry()
        with self.journal_down():
            self.auth.restrict("organization", "organization", "alpha")
        self.assertEqual(set(self.auth.unsettled()["restrictions"]), {"organization/alpha"})
        self.restarted()
        self.assertEqual(set(self.auth.unsettled()["restrictions"]), {"organization/alpha"})

    def test_close_does_not_self_fence_on_permission_error_from_refresh(self):
        # PFL-073: PermissionError from _refresh must deny close() without fencing the host.
        handle = self.approval(request_key="one")
        other = self.approval(request_key="two")
        self.auth._assignments[handle].state = "cancelled"
        with self.assertRaises(PermissionError):
            self.auth.close(self.owner, handle, "cancelled")
        self.assertFalse(self.auth._fenced)
        self.assertEqual(self.auth.history("reviewer"), [])
        self.assertEqual(self.read(other), {"region": "east"})
        self.assertEqual(self.auth.close(self.owner, other, "completed"), "completed")
        # Control: real store tampering still fences on close() and writes a dispute.
        third = self.approval(request_key="three")
        self.auth.close(self.owner, third, "cancelled")
        self.change("UPDATE assignments SET state='active' WHERE state='cancelled'")
        with self.assertRaises(PermissionError):
            self.auth.close(self.owner, third, "cancelled")
        self.assertTrue(self.auth._fenced)
        self.assertEqual(len(self.auth.history("reviewer")), 1)

    def test_events_reference_index_is_used_by_holdings(self):
        self.auth.owner_reads = {self.owner: 3}
        handle = self.approval(reads=2)
        self.assertEqual(self.read(handle), {"region": "east"})
        with closing(sqlite3.connect(self.path)) as db:
            indexes = {row[1] for row in db.execute("PRAGMA index_list(events)").fetchall()}
            self.assertIn("events_reference", indexes)
            plan = [row[3] for row in db.execute("""
                EXPLAIN QUERY PLAN
                SELECT reference, owner, reads, state, deadline, generation,
                       (SELECT count(*) FROM events e WHERE e.reference = a.reference AND e.phase = 'invoke'
                          AND json_extract(e.snapshot, '$.decision') = 'allow') AS charges
                FROM assignments a WHERE reads IS NOT NULL
            """).fetchall()]
        self.assertTrue(any("events_reference" in step for step in plan), plan)
        self.assertFalse(any(step == "SCAN e" for step in plan), plan)
        # Budget accounting through _holdings() remains intact across restart.
        self.restart_authority()
        self.auth.owner_reads = {self.owner: 3}
        self.approval(request_key="fits", reads=2)
        with self.assertRaises(PermissionError):
            self.approval(request_key="over", reads=1)


K1, K2 = b"1" * 32, b"2" * 32


class SignedSQLiteAuthorizationTests(SQLiteAuthorizationTests):
    """Every shared and SQLite case again, on a journal the host signs and chains (P26)."""
    keyring = ({"k1": K1}, "k1", "store-a")

    def rows(self, table="events"):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(f"SELECT link, key_id, algorithm, signature FROM {table} ORDER BY link").fetchall()

    def dispute(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT evidence FROM disputes").fetchone()[0]

    def disputed_because(self, reason):
        self.assert_disputed()
        self.assertIn(reason, self.dispute())

    def signed_history(self):
        self.auth.stewards = self.STEWARDS
        self.read(self.approval(resource="beta"), resource="beta")
        self.auth.restrict("organization", "organization", "alpha")
        self.approval(request_key="later", resource="beta")

    def forge(self, table, values, key=K1, key_id="k1"):
        """Append a row signed with a key the attacker holds, linked to the current head."""
        with closing(sqlite3.connect(self.path)) as db:
            head = db.execute("""SELECT link, signature FROM (SELECT link, signature FROM events
                                 UNION ALL SELECT link, signature FROM restriction_events
                                 UNION ALL SELECT link, signature FROM rotations) ORDER BY link DESC""").fetchone()
            link = head[0] + 1
            signed = signature(key, head[1], table, (link, *values, key_id, ALGORITHM))
            with db:
                db.execute(f"INSERT INTO {table} (action, level, resource, actor, recorded_at, link, key_id, "
                           "algorithm, signature) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (*values, link, key_id, ALGORITHM, signed))

    # principle P26
    def test_every_record_is_signed_in_one_chain(self):
        self.signed_history()
        rows = sorted(self.rows() + self.rows("restriction_events"))
        self.assertEqual([link for link, *_ in rows], list(range(1, len(rows) + 1)))
        self.assertTrue(all(k == "k1" and a == "hmac-sha256" and len(sig) == 64 for _, k, a, sig in rows))

    # principle P26.1
    def test_deleting_a_record_this_host_wrote_is_disputed_while_it_runs(self):
        # PFL-078 by truncation: remove the uncertain read itself.
        handle = self.approval(reads=1)
        self.tool.provider = lambda resource, request_id: 1 / 0
        with self.assertRaises(ZeroDivisionError):
            self.read(handle)
        with closing(sqlite3.connect(self.path)) as db, db:
            # Remove the uncertain read and everything recorded after it, leaving a valid chain.
            db.execute("DELETE FROM events WHERE revision >= (SELECT revision FROM events WHERE phase='invoke')")
            db.execute("UPDATE sqlite_sequence SET seq=(SELECT max(revision) FROM events) WHERE name='events'")
            db.execute("UPDATE assignments SET unreviewed=0")  # Hide the recorded failure too.
        with self.assertRaises(PermissionError):
            self.approval(request_key="after", resource="beta")
        self.assertIn("missing", self.dispute())

    # principle P26.1
    def test_dropping_the_latest_restriction_is_disputed(self):
        self.signed_history()
        self.auth.shutdown()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM restriction_events")
            db.execute("DELETE FROM restrictions")
            db.execute("DELETE FROM sqlite_sequence WHERE name='restriction_events'")
        self.restart_authority()
        self.disputed_because("invalid signature")

    # principle P26.1
    def test_a_chain_from_another_store_is_disputed(self):
        self.signed_history()
        self.keyring = ({"k1": K1}, "k1", "store-b")
        self.restart_authority()
        self.disputed_because("invalid signature")

    # principle P26.1
    def test_a_deleted_middle_record_is_disputed(self):
        self.signed_history()
        self.auth.shutdown()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM events WHERE revision=2")
            db.execute("UPDATE events SET revision=revision-1, link=link-1 WHERE revision>2")
            db.execute("UPDATE restriction_events SET link=link-1 WHERE link>2")
            db.execute("UPDATE sqlite_sequence SET seq=seq-1 WHERE name='events'")
        self.restart_authority()
        self.disputed_because("invalid signature")

    def test_store_from_before_read_budgets_opens(self):
        # A signed store cannot be migrated by editing its rows.
        self.approval()
        self.auth.shutdown()
        self.change("UPDATE events SET snapshot=json_remove(snapshot, '$.reads') WHERE phase='approve'")
        self.restart_authority()
        self.disputed_because("invalid signature")

    # principle P26.2
    def test_rotation_keeps_history_verifiable_and_signs_new_records_with_the_new_key(self):
        self.read(self.approval())
        self.keyring = ({"k1": K1, "k2": K2}, "k2", "store-a")
        self.restart_authority()
        rotation = self.rows("rotations")
        self.assertEqual([k for _, k, _, _ in rotation], ["k2"])
        self.assertEqual(self.read(self.approval(request_key="after")), {"region": "east"})
        keys = [k for _, k, _, _ in self.rows()]
        self.assertEqual(keys[:3], ["k1"] * 3)
        self.assertEqual(set(keys[3:]), {"k2"})
        self.assertGreater(self.rows()[3][0], rotation[0][0])
        self.restart_authority()
        self.assertEqual(self.auth.history("reviewer"), [])
        # Restarting with the same key adds no further rotation.
        self.assertEqual(len(self.rows("rotations")), 1)

    # principle P26.3
    def test_a_superseded_key_cannot_sign_again(self):
        self.approval()
        self.keyring = ({"k1": K1, "k2": K2}, "k2", "store-a")
        self.restart_authority()
        # A host configured back to the old key refuses to start instead of fencing itself.
        self.keyring = ({"k1": K1, "k2": K2}, "k1", "store-a")
        self.auth.shutdown()
        with self.assertRaisesRegex(ValueError, "superseded"):
            self.open_authority()
        # Whoever still holds the old key cannot append, even with a backdated record.
        self.keyring = ({"k1": K1, "k2": K2}, "k2", "store-a")
        self.restart_authority()
        self.auth.shutdown()
        self.forge("restriction_events", ("lift", "organization", "alpha", "organization", 0.0))
        self.restart_authority()
        self.disputed_because("superseded key")

    # principle P26.4
    def test_an_unknown_key_is_reported_unverifiable(self):
        self.approval()
        self.keyring = ({"k2": K2}, "k2", "store-a")
        self.restart_authority()
        self.disputed_because("unverifiable")

    # principle P26.4
    def test_a_signed_store_opened_without_keys_is_unverifiable(self):
        self.approval()
        self.keyring = None
        self.restart_authority()
        self.disputed_because("unverifiable")

    # principle P26.1 P26.4
    def test_a_stripped_signature_is_disputed(self):
        self.signed_history()
        self.change("UPDATE events SET signature=NULL, key_id=NULL, algorithm=NULL, link=NULL WHERE revision=2")
        self.disputed_because("unverifiable")

    # principle P26.1
    def test_an_edited_restriction_record_is_disputed(self):
        self.signed_history()
        self.change("UPDATE restriction_events SET actor='organization2'")
        self.disputed_because("invalid signature")

    # principle P26
    def test_a_negative_zero_clock_does_not_fence_the_host(self):
        self.lab.now = -0.0
        self.read(self.approval())
        self.restart_authority()
        self.assertEqual(self.auth.history("reviewer"), [])

    # principle P26
    def test_keyrings_are_validated(self):
        for keys, signing, store in (({"k1": b"short"}, "k1", "s"), ({"k1": "1" * 32}, "k1", "s"),
                                     ({"K1": K1}, "K1", "s"), ({"k1": K1}, "k2", "s"), ({}, None, "s"),
                                     ({"k1": K1}, "k1", None), ({"k1": K1}, "k1", "Bad Store"),
                                     ({"k1": (K1, None)}, "k1", "s")):
            with self.subTest(keys=keys, signing=signing, store=store), self.assertRaises(ValueError):
                _SQLiteApprovals(self.path.with_name("other.db"), self.permissions, self.lab.clock,
                                 keys=keys, signing=signing, store=store)
