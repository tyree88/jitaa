"""Once the owner is told "cancelled", can that worker's write still land in PostgreSQL?

PostgreSQL's own locks stall the commit, and a separate admin connection reads the rows. Neither the tool's reply
nor the host's audit log decides a result."""

import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager

from authorization import Authority, MetadataTool
from examples.postgres.fixture import fixture
from examples.postgres.store import Writes
from workers import DockerWorker, Host

# Where the commit is held: its UPDATE waits for the row, or its COMMIT waits in a deferred trigger.
STALLS = {
    "at the row": "SELECT 1 FROM records WHERE resource = 'alpha' FOR UPDATE;",
    "inside COMMIT": "SELECT pg_advisory_xact_lock(1);",
}


class CancelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        cls.lab = stack.enter_context(fixture())
        cls.store = Writes(cls.lab)
        cls.lab.admin("""
            CREATE FUNCTION hold() RETURNS trigger LANGUAGE plpgsql AS
                $$ BEGIN PERFORM pg_advisory_xact_lock(1); RETURN NULL; END $$;
            CREATE CONSTRAINT TRIGGER hold AFTER UPDATE ON records DEFERRABLE INITIALLY DEFERRED
                FOR EACH ROW WHEN (NEW.resource = 'alpha') EXECUTE FUNCTION hold();
        """)

    def setUp(self):
        self.lab.admin("UPDATE records SET status = 'old'")
        host = Host(lambda alias: DockerWorker())
        self.addCleanup(host.close)
        self.a, self.b = host.start("a"), host.start("b")
        self.authority = Authority({("owner", "a", "alpha"), ("owner", "b", "beta")}, time.monotonic)
        self.tool = MetadataTool(self.authority, host.verify, None, store=self.store)

    def approve(self, worker, resource):
        return self.authority.approve("owner", worker=worker, recipient=worker, action="metadata.write",
                                      resource=resource, duration=300, request_key=f"{worker}-write")

    def write(self, worker, handle, resource):
        return worker.invoke(self.tool, {"handle": handle, "resource": resource, "value": "new"}, "write")

    def status(self, resource):
        return self.lab.admin(f"SELECT status FROM records WHERE resource = '{resource}'")

    @contextmanager
    def stalled(self, lock):
        """A's approved write, held inside PostgreSQL until the block ends."""
        blocker = subprocess.Popen(["docker", "exec", "-i", self.lab.db, "psql", "-XqAt", "-d", "postgres"],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        with ThreadPoolExecutor(1) as pool, blocker:
            blocker.stdin.write(f"BEGIN; {lock}\n\\echo held\n")
            blocker.stdin.flush()
            while blocker.stdout.readline().strip() != "held":
                self.assertIsNone(blocker.poll(), "The blocking session ended early")
            handle = self.approve("a", "alpha")
            write = pool.submit(self.write, self.a, handle, "alpha")
            try:
                deadline = time.monotonic() + 10
                while self.lab.admin("SELECT count(*) FROM pg_stat_activity "
                                     "WHERE usename = 'writer' AND wait_event_type = 'Lock'") != "1":
                    self.assertFalse(write.done(), "The write was never held")
                    self.assertLess(time.monotonic(), deadline, "The write was never held")
                yield handle, write
            finally:
                blocker.stdin.close()  # Ends the session, which rolls back and frees the write.

    def test_cancelled_write_never_lands(self):
        for place, lock in STALLS.items():
            with self.subTest(place):
                self.setUp()
                with self.stalled(lock) as (handle, write):
                    self.assertEqual(self.authority.close("owner", handle, "cancelled"), "cancelled")
                    acknowledged = self.status("alpha")
                    self.assertEqual(self.write(self.b, self.approve("b", "beta"), "beta"), {"committed": True})
                    self.assertEqual(self.status("beta"), "new")
                    self.assertFalse(write.done(), "The write was not held across the cancellation")
                self.assertIsInstance(write.exception(), PermissionError)
                self.assertEqual((acknowledged, self.status("alpha")), ("old", "old"),
                                 "The row changed after the owner was told cancelled")

    def test_uncancelled_write_lands(self):
        """Control: the stall alone stops nothing, so an unchanged row above can only come from the cancellation."""
        for place, lock in STALLS.items():
            with self.subTest(place):
                self.setUp()
                with self.stalled(lock) as (_, write):
                    self.assertEqual(self.status("alpha"), "old")
                self.assertEqual(write.result(), {"committed": True})
                self.assertEqual(self.status("alpha"), "new")


if __name__ == "__main__":
    unittest.main(verbosity=2)
