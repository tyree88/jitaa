"""Once the owner is told "cancelled", can that worker's write still land in PostgreSQL?

PostgreSQL's own locks stall the commit, and a separate admin connection reads the rows. Neither the tool's reply
nor the host's audit log decides a result."""

import os
import random
import signal
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[2] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from jitaa import Authority, MetadataTool, Unconfirmed
from examples.postgres import store
from examples.postgres.fixture import docker, fixture, sql
from examples.postgres.provider import Unavailable
from examples.postgres.store import Writes, install
from engine import EngineProof
from workers import DockerWorker, ENGINE, Host, bindings

# Where the commit is held: its UPDATE waits for the row, or its COMMIT waits in a deferred trigger.
STALLS = {
    "at the row": "SELECT 1 FROM records WHERE resource = 'alpha' FOR UPDATE;",
    "inside COMMIT": "SELECT pg_advisory_xact_lock(1);",
}

# A whole host in its own process, so a test can kill it. It writes alpha once.
HOST = """
import sys, time
from jitaa import Authority, MetadataTool
from examples.postgres.store import Writes
from workers import ENGINE
authority = Authority({("owner", "a", "alpha")}, time.monotonic, engine=ENGINE)
tool = MetadataTool(authority, lambda channel: channel, None, store=Writes(sys.argv[1], sys.stdin.readline().strip()))
handle = authority.approve("owner", worker="a", recipient="a", action="metadata.write", resource="alpha",
                           duration=300, request_key="write")
tool.write("a", {"handle": handle, "resource": "alpha", "value": "new"})
"""


class CancelTests(EngineProof, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        cls.lab = stack.enter_context(fixture())
        cls.password = install(cls.lab)
        cls.shipped = cls.lab.admin("SELECT split_part(rolconfig[1], '=', 2) FROM pg_roles WHERE rolname = 'writer'")
        cls.lab.admin("""
            CREATE FUNCTION hold() RETURNS trigger LANGUAGE plpgsql AS
                $$ BEGIN PERFORM pg_advisory_xact_lock(1); RETURN NULL; END $$;
            CREATE CONSTRAINT TRIGGER hold AFTER UPDATE ON records DEFERRABLE INITIALLY DEFERRED
                FOR EACH ROW WHEN (NEW.resource = 'alpha') EXECUTE FUNCTION hold();
        """)

    def setUp(self):
        super().setUp()
        self.lab.admin("UPDATE records SET status = 'old'")
        self.limit("30s")
        self.store = Writes(self.lab.reader, self.password)
        host = Host(lambda alias: DockerWorker(), bindings=bindings())
        self.addCleanup(host.close)
        self.a, self.b = host.start("a"), host.start("b")
        self.authority = Authority({("owner", "a", "alpha"), ("owner", "b", "beta")}, time.monotonic,
                                   engine=ENGINE)
        self.tool = MetadataTool(self.authority, host.verify, None, store=self.store)

    def approve(self, worker, resource):
        return self.authority.approve("owner", worker=worker, recipient=worker, action="metadata.write",
                                      resource=resource, duration=300, request_key=f"{worker}-write")

    def write(self, worker, handle, resource):
        return worker.invoke(self.tool, {"handle": handle, "resource": resource, "value": "new"}, "write")

    def status(self, resource):
        return self.lab.admin(f"SELECT status FROM records WHERE resource = '{resource}'")

    def writers(self, condition="true"):
        return self.lab.admin(f"SELECT count(*) FROM pg_stat_activity WHERE usename = 'writer' AND {condition}")

    def wait(self, condition, message):
        deadline = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), deadline, message)

    @contextmanager
    def held(self, lock):
        """Whatever needs this lock waits inside PostgreSQL until the block ends."""
        blocker = subprocess.Popen(["docker", "exec", "-i", self.lab.db, "psql", "-XqAt", "-d", "postgres"],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        with blocker:
            try:
                blocker.stdin.write(f"BEGIN; {lock}\n\\echo held\n")
                blocker.stdin.flush()
                while blocker.stdout.readline().strip() != "held":
                    self.assertIsNone(blocker.poll(), "The blocking session ended early")
                yield
            finally:
                blocker.stdin.close()  # Ends the session, which rolls back and frees the write.

    def wait_until_held(self):
        self.wait(lambda: self.writers("wait_event_type = 'Lock'") == "1", "The write was never held")

    @contextmanager
    def stalled(self, lock):
        """A's approved write, held inside PostgreSQL until the block ends."""
        with ThreadPoolExecutor(1) as pool, self.held(lock):
            handle = self.approve("a", "alpha")
            write = pool.submit(self.write, self.a, handle, "alpha")
            self.wait_until_held()
            yield handle, write

    @contextmanager
    def orphaned(self, lock):
        """Another host's write, held inside PostgreSQL after that host was killed."""
        with self.held(lock):
            host = subprocess.Popen([sys.executable, "-B", "-c", HOST, self.lab.reader], stdin=subprocess.PIPE,
                                    text=True, start_new_session=True)
            try:
                host.stdin.write(self.password + "\n")
                host.stdin.flush()
                self.wait_until_held()
            finally:
                os.killpg(host.pid, signal.SIGKILL)  # Its docker client dies with it.
                host.communicate()
            self.assertEqual(self.writers(), "1", "The write did not outlive its host")
            yield
        self.wait(lambda: self.writers() == "0", "A write never ended")

    def limit(self, timeout):
        """How long PostgreSQL lets a write run. 30 seconds outlasts a test, so only the ledger can stop the write."""
        self.lab.admin(f"ALTER ROLE writer SET transaction_timeout = '{timeout}'")

    def cancel(self, handle):
        return self.authority.close("owner", handle, "cancelled")

    def test_cancelled_write_never_lands(self):
        with patch("jitaa.authorization.COMMIT_WAIT", 5), self.stalled(STALLS["at the row"]) as (handle, write):
            self.assertEqual(self.cancel(handle), "cancelled")
            acknowledged = self.status("alpha")
            self.assertEqual(self.write(self.b, self.approve("b", "beta"), "beta"), {"committed": True})
            self.assertEqual(self.status("beta"), "new")
            self.assertFalse(write.done(), "The write was not held across the cancellation")
        self.assertIsInstance(write.exception(), PermissionError)
        self.assertEqual((acknowledged, self.status("alpha")), ("old", "old"),
                         "The row changed after the owner was told cancelled")
        with self.assertRaises(PermissionError):
            self.write(self.a, handle, "alpha")

    def test_the_server_ends_a_write_stuck_inside_commit(self):
        """A commit past its ledger entry makes the cancellation wait. PostgreSQL ends the commit, not the host."""
        self.limit(self.shipped)
        with patch("jitaa.authorization.COMMIT_WAIT", 5), self.stalled(STALLS["inside COMMIT"]) as (handle, write):
            self.assertEqual(self.cancel(handle), "cancelled")
            self.assertEqual(self.status("alpha"), "old")
        self.assertIsInstance(write.exception(), PermissionError)
        self.assertEqual(self.status("alpha"), "old")

    def test_an_undecided_write_is_never_reported_as_cancelled(self):
        with self.stalled(STALLS["inside COMMIT"]) as (handle, write):
            with self.assertRaises(Unconfirmed):
                self.cancel(handle)
            with self.assertRaises(PermissionError):  # Access has ended even so.
                self.write(self.a, handle, "alpha")
        write.exception()
        with patch("jitaa.authorization.COMMIT_WAIT", 5):
            self.assertEqual(self.cancel(handle), "cancelled")
        # It landed before the owner was told, so the row holds still from here on.
        self.assertEqual(self.status("alpha"), "new")

    def test_a_write_the_server_timed_out_leaves_nothing_to_review(self):
        """No cancellation. PostgreSQL ends the write and the ledger refuses it, so the next one needs no review."""
        self.limit(self.shipped)
        self.authority.recovery = {"alpha": "review"}
        with self.stalled(STALLS["at the row"]) as (handle, write):
            self.assertIsInstance(write.exception(timeout=30), Unavailable)
        self.assertEqual(self.status("alpha"), "old")
        self.assertNotIn("failed", [event["phase"] for event in self.authority.events])
        self.assertEqual(self.write(self.a, handle, "alpha"), {"committed": True})

    def test_a_cancellation_during_a_database_outage_is_unconfirmed(self):
        with self.stalled(STALLS["at the row"]) as (handle, write):
            docker("pause", self.lab.db)
            try:
                with self.assertRaises(Unconfirmed):
                    self.cancel(handle)
                with self.assertRaises(PermissionError):
                    self.write(self.a, handle, "alpha")
            finally:
                docker("unpause", self.lab.db)
            with patch("jitaa.authorization.COMMIT_WAIT", 5):
                self.assertEqual(self.cancel(handle), "cancelled")
            self.assertEqual(self.status("alpha"), "old")
        self.assertIsNotNone(write.exception())
        self.assertEqual(self.status("alpha"), "old")

    def test_uncancelled_write_lands(self):
        """Control: the stall alone stops nothing, so an unchanged row above can only come from the cancellation."""
        for place, lock in STALLS.items():
            with self.subTest(place):
                self.setUp()
                with self.stalled(lock) as (_, write):
                    self.assertEqual(self.status("alpha"), "old")
                self.assertEqual(write.result(), {"committed": True})
                self.assertEqual(self.status("alpha"), "new")

    def replacement(self):
        """A new host that knows nothing about the dead one. Return its restriction, once acknowledged."""
        Writes(self.lab.reader, self.password)
        authority = Authority(set(), time.monotonic, engine=ENGINE,
                              stewards={("organization", "organization", "alpha")})
        authority.restrict("organization", "organization", "alpha")

    def test_a_dead_hosts_write_never_lands_after_its_replacement_restricts(self):
        with self.orphaned(STALLS["at the row"]):
            self.replacement()
            acknowledged = self.status("alpha")
        self.assertEqual((acknowledged, self.status("alpha")), ("old", "old"),
                         "The row changed after the replacement acknowledged a restriction")

    def test_a_replacement_does_not_start_while_a_dead_hosts_commit_is_undecided(self):
        with self.orphaned(STALLS["inside COMMIT"]):
            with self.assertRaises(Unavailable):
                self.replacement()
        self.replacement()  # Decided now, either way.

    def test_a_replacement_starts_once_the_server_ends_a_dead_hosts_commit(self):
        self.limit("3s")  # Longer than shipped, so killing the host fits inside it.
        with self.orphaned(STALLS["inside COMMIT"]):
            self.replacement()
            self.assertEqual(self.status("alpha"), "old")
        self.assertEqual(self.status("alpha"), "old")

    def test_a_takeover_that_arrives_late_does_not_replace_the_live_host(self):
        """A host killed while opening the store can leave its takeover running."""
        call = Writes._call

        def overtaken(store_, function, *values):
            if function == "take_over":  # Another host opens the store before this takeover reaches PostgreSQL.
                with patch.object(Writes, "_call", call):
                    self.tool.store = Writes(self.lab.reader, self.password)
            return call(store_, function, *values)

        with patch.object(Writes, "_call", overtaken), self.assertRaises(Unavailable):
            Writes(self.lab.reader, self.password)
        self.assertEqual(self.write(self.b, self.approve("b", "beta"), "beta"), {"committed": True})

    def test_a_busy_host_cannot_keep_a_replacement_out(self):
        """Its later commits queue behind the takeover instead of joining the commit the takeover waits for."""
        with ThreadPoolExecutor(2) as pool:
            with self.stalled(STALLS["inside COMMIT"]) as (_, write):
                replacement = pool.submit(Writes, self.lab.reader, self.password)
                self.wait(lambda: self.writers("wait_event_type = 'Lock'") == "2", "The takeover never waited")
                later = pool.submit(self.write, self.b, self.approve("b", "beta"), "beta")
                self.wait(lambda: later.done() or self.writers("wait_event_type = 'Lock'") == "3", "Never queued")
                self.assertFalse(later.done(), "A later commit overtook the waiting replacement")
            self.assertEqual(write.result(), {"committed": True})
            replacement.result()
            self.assertIsInstance(later.exception(), Unavailable)
        self.assertEqual(self.status("beta"), "old")

    def test_a_dead_hosts_write_lands_when_nothing_replaces_it(self):
        """Control: killing the host does not stop its write."""
        with self.orphaned(STALLS["at the row"]):
            self.assertEqual(self.status("alpha"), "old")
        self.assertEqual(self.status("alpha"), "new")

    def test_a_replaced_host_that_is_still_running_cannot_write(self):
        replacement = Writes(self.lab.reader, self.password)
        with self.assertRaises(Unavailable):
            self.write(self.a, self.approve("a", "alpha"), "alpha")
        self.assertEqual(self.status("alpha"), "old")
        self.tool.store = replacement
        self.assertEqual(self.write(self.b, self.approve("b", "beta"), "beta"), {"committed": True})

    def test_a_lost_reply_is_settled_by_the_ledger(self):
        """The client fails around the commit. Only PostgreSQL knows whether the write landed."""
        for landed in (True, False):
            with self.subTest(landed=landed):
                self.setUp()

                def lost(*args, **options):
                    if "commit_write" not in options["stdin"]:
                        return docker(*args, **options)
                    if landed:
                        docker(*args, **options)
                    raise subprocess.TimeoutExpired("psql", 5)

                with patch.object(store, "docker", lost):
                    if landed:
                        self.assertEqual(self.write(self.a, self.approve("a", "alpha"), "alpha"), {"committed": True})
                    else:
                        with self.assertRaises(Unavailable):
                            self.write(self.a, self.approve("a", "alpha"), "alpha")
                self.assertEqual(self.status("alpha"), "new" if landed else "old")

    def test_no_way_around_the_ledger(self):
        # The tool's own credential can only take over, and commit or revoke by request ID.
        for statement in ("UPDATE records SET status = 'x'", "SELECT * FROM records", "SELECT * FROM writes",
                          "DELETE FROM writes", "UPDATE host SET number = 0", "INSERT INTO writes VALUES ('x', 'committed')"):
            with self.subTest(statement), self.assertRaises(subprocess.CalledProcessError) as failure:
                docker("exec", "-i", "-e", "PGUSER=writer", "-e", "PGPASSWORD", self.lab.reader, "psql", "-XqAt",
                       "-v", "ON_ERROR_STOP=1", "-d", "postgres", stdin=statement,
                       env={"PGPASSWORD": self.store.password})
            self.assertIn("permission denied", failure.exception.stderr)
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            sql(self.lab.reader, "SELECT commit_write('x', 'alpha', 'x', 1)")
        self.assertIn("permission denied", failure.exception.stderr)
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            sql(self.lab.reader, "SELECT take_over(1)")
        self.assertIn("permission denied", failure.exception.stderr)
        # The worker has no route to the database that the tool's client reaches at the same address.
        ip = docker("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", self.lab.db)
        docker("exec", self.lab.reader, "nc", "-z", "-w", "2", ip, "5432")
        with self.assertRaises(subprocess.CalledProcessError):
            docker("exec", self.a.instance_id, "nc", "-z", "-w", "2", ip, "5432")

    def test_random_races_never_change_an_acknowledged_row(self):
        """Cancel at random moments around the commit, in parallel lanes with one row each, at the shipped limits."""
        self.limit(self.shipped)
        lanes, rounds, seed = 8, 30, random.randrange(10**6)
        self.lab.admin("".join(f"INSERT INTO records VALUES ('lane{lane}', 'east', 'x', 'old') "
                               "ON CONFLICT DO NOTHING;" for lane in range(lanes)))

        def race(lane):
            row, rng, landed, unconfirmed = f"lane{lane}", random.Random(seed + lane), 0, 0
            jitter = random.Random(seed - lane - 1)

            class Slow:
                """The real store, reached over a client that is late by a random moment."""
                prepare, abort, revoke = self.store.prepare, self.store.abort, self.store.revoke

                def commit(_, staged):
                    time.sleep(jitter.uniform(0, 0.3))
                    self.store.commit(staged)

            authority = Authority({("owner", "a", row)}, time.monotonic, engine=ENGINE)
            tool = MetadataTool(authority, lambda channel: channel, None, store=Slow())
            with ThreadPoolExecutor(1) as pool:
                for turn in range(rounds):
                    before, value = self.status(row), f"v{turn}"
                    handle = authority.approve("owner", worker="a", recipient="a", action="metadata.write",
                                               resource=row, duration=300, request_key=value)
                    write = pool.submit(tool.write, "a", {"handle": handle, "resource": row, "value": value})
                    time.sleep(rng.uniform(0, 0.3))
                    for _ in range(10):
                        try:
                            self.assertEqual(authority.close("owner", handle, "cancelled"), "cancelled")
                            break
                        except Unconfirmed:
                            unconfirmed += 1  # A slow machine. The owner asks again.
                    else:
                        self.fail("Never confirmed")
                    acknowledged = self.status(row)
                    failed = write.exception() is not None
                    self.assertEqual(self.status(row), acknowledged, f"seed {seed}, {row}, round {turn}")
                    self.assertIn(acknowledged, (before, value))
                    if not failed:
                        self.assertEqual(acknowledged, value, "A receipt for a write that did not land")
                    landed += acknowledged == value
            revoked = sum(event["reason"] == "revoked" and event["phase"] == "commit" for event in authority.events)
            return landed, revoked, unconfirmed

        with ThreadPoolExecutor(lanes) as pool:
            landed, revoked, unconfirmed = map(sum, zip(*pool.map(race, range(lanes))))
        print(f"races: {lanes * rounds}, landed {landed}, revoked in PostgreSQL {revoked}, "
              f"asked again {unconfirmed}, seed {seed}")
        self.assertGreater(landed, 20, "Too few writes won for the race to test anything")
        self.assertGreater(revoked, 20, "Too few cancellations won in PostgreSQL for the race to test anything")


if __name__ == "__main__":
    unittest.main(verbosity=2)
