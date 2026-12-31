"""Private single-host fixture. Trusted local POSIX directory, one host generation."""

import hashlib
import hmac
import os
from pathlib import Path

from _sqlite_history import ALGORITHM, event_values, replay, restriction_values, rotation_values, signature
import json
import math
import re
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import replace

from jitaa.authorization import IDENTIFIER, OPEN, TERMINAL, UNDATED, Assignment, Authority, Request, usable


# The revocation registry: one row per restricted or suspended resource and level, in its own file, so a
# restriction outlives a failed journal (P22, P31.7). Entries are signed when the journal is.
_REGISTRY = """CREATE TABLE IF NOT EXISTS revocations (
    level TEXT NOT NULL, resource TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL, recorded_at REAL NOT NULL,
    key_id TEXT, algorithm TEXT, signature TEXT, PRIMARY KEY (level, resource))"""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS disputes (
    id INTEGER PRIMARY KEY,
    generation TEXT NOT NULL,
    evidence TEXT NOT NULL,
    resolved_by TEXT,
    resolved_at REAL
);
CREATE TABLE IF NOT EXISTS disputed_keys (
    owner TEXT NOT NULL,
    key_hash TEXT NOT NULL,
    PRIMARY KEY(owner, key_hash)
);
CREATE TABLE IF NOT EXISTS assignments (
    reference TEXT PRIMARY KEY NOT NULL,
    generation TEXT NOT NULL,
    owner TEXT NOT NULL,
    worker TEXT NOT NULL,
    recipient TEXT NOT NULL,
    action TEXT NOT NULL,
    resource TEXT NOT NULL,
    duration INTEGER NOT NULL,
    deadline REAL NOT NULL,
    state TEXT NOT NULL,
    reads INTEGER,
    requester TEXT,
    capability TEXT,
    definition TEXT
);
CREATE TABLE IF NOT EXISTS retries (
    owner TEXT NOT NULL,
    key_hash TEXT NOT NULL,
    reference TEXT UNIQUE NOT NULL REFERENCES assignments(reference),
    PRIMARY KEY(owner, key_hash)
);
CREATE TABLE IF NOT EXISTS restrictions (
    level TEXT NOT NULL,
    resource TEXT NOT NULL,
    PRIMARY KEY(level, resource)
);
CREATE TABLE IF NOT EXISTS restriction_events (
    revision INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL,
    level TEXT NOT NULL,
    resource TEXT NOT NULL,
    actor TEXT NOT NULL,
    recorded_at REAL NOT NULL,
    link INTEGER,
    key_id TEXT,
    algorithm TEXT,
    signature TEXT
);
CREATE TABLE IF NOT EXISTS rotations (
    link INTEGER PRIMARY KEY,
    recorded_at REAL NOT NULL,
    key_id TEXT NOT NULL,
    algorithm TEXT NOT NULL,
    signature TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    revision INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT UNIQUE NOT NULL,
    version INTEGER NOT NULL,
    phase TEXT NOT NULL,
    reference TEXT NOT NULL REFERENCES assignments(reference),
    recorded_at REAL NOT NULL,
    snapshot TEXT NOT NULL,
    link INTEGER,
    key_id TEXT,
    algorithm TEXT,
    signature TEXT
);
CREATE INDEX IF NOT EXISTS events_reference ON events(reference);
"""


class _Connection(sqlite3.Connection):
    """Report each successful commit, so the host knows which signed rows it wrote."""
    on_commit = None

    def __exit__(self, kind, value, trace):
        result = super().__exit__(kind, value, trace)
        if kind is None and self.on_commit:
            self.on_commit()
        return result


class _InvalidTime(ValueError):
    """An invalid clock sample denies the operation without a storage fault."""


class _ClockUnavailable(OSError):
    """The clock raised. Every raising clock is one fault, so the host fences wherever it fences on OSError."""


class _SQLiteApprovals(Authority):
    """One instance per host generation. Open a separate connection per operation."""

    LEASE_WAIT = 1  # Seconds to wait for a lease that a just-forked child may still share

    def __init__(self, path, permissions, clock, *, reviewers=(), reconcilers=(), keys=None, signing=None,
                 store=None, registry=None, **options):
        """keys: key id -> secret bytes. signing names the key for new records. store names this journal,
        so its chain cannot be spliced into another. All three come from host configuration, never the file.
        registry: the path of a separate revocation registry, or None for none."""
        if registry is not None and Path(registry).resolve() == Path(path).resolve():
            raise ValueError("The registry must be its own store")
        self._registry = None if registry is None else Path(registry).resolve()
        if keys is not None or signing is not None or store is not None:
            keys = dict(keys or {})
            if (not all(type(key_id) is str and IDENTIFIER.fullmatch(key_id) and type(secret) is bytes
                        and len(secret) >= 32 for key_id, secret in keys.items())
                    or signing not in keys or type(store) is not str or not IDENTIFIER.fullmatch(store)):
                raise ValueError("Invalid journal keyring")
        self._keys, self._signing, self._store = keys, signing, store
        self._head = self._pending = None  # The newest record this generation committed, and one in flight
        self._order = []

        def checked_clock():
            try:
                now = clock()
            except Exception as error:  # Any type, not only OSError (EA-REV-001, PFL-059).
                raise _ClockUnavailable("Authority clock unavailable") from error
            if not usable(now):
                raise _InvalidTime("Invalid authority time")
            return now

        super().__init__(permissions, checked_clock, **options)
        import fcntl

        self.path = Path(path).resolve()
        self.generation = secrets.token_hex(16)
        self._pid = os.getpid()
        self._reviewers = frozenset(reviewers)
        self._reconcilers = frozenset(reconcilers)
        self._fenced = False
        self._lease = Path(str(self.path) + ".host.lock").open("ab")
        try:
            # A child forked while an earlier generation held the lease shares the lock until it closes its
            # copy, so wait briefly. A host that still holds the lease keeps it, and this one fails.
            deadline = time.monotonic() + self.LEASE_WAIT
            while True:
                try:
                    fcntl.flock(self._lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
            with closing(self._connect()) as db, db:
                db.executescript(_SCHEMA)
                signed = (("key_id", "TEXT"), ("algorithm", "TEXT"), ("signature", "TEXT"))
                for table, added in (("assignments", (("reads", "INTEGER"), ("requester", "TEXT"),
                                                      ("capability", "TEXT"), ("definition", "TEXT"),
                                                      ("unreviewed", "INTEGER NOT NULL DEFAULT 0"))),
                                     ("events", (("link", "INTEGER"), *signed)),
                                     ("restriction_events", (("link", "INTEGER"), *signed))):
                    columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                    for column, kind in added:
                        if column not in columns:
                            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
                db.execute("BEGIN IMMEDIATE")
                self._fenced = not self._consistent(db)
                if not self._fenced:
                    self._restrictions = {(r["level"], r["resource"])
                                          for r in db.execute("SELECT level, resource FROM restrictions")}
            if self._keys is not None and not self._fenced and self._order[-1:] != [self._signing]:
                # A host configured back to an older key would sign records its own replay rejects.
                if self._signing in self._order:
                    raise ValueError("Signing key superseded")
                # Mark the rotation in the chain, so the old key can never append after this point.
                if self._order:
                    with closing(self._connect()) as db, db:
                        self._begin(db)
                        values = rotation_values({"recorded_at": self.clock()})
                        db.execute("INSERT INTO rotations (recorded_at, link, key_id, algorithm, signature) "
                                   "VALUES (?, ?, ?, ?, ?)", (*values, *self._sign(db, "rotations", values)))
            if self._registry is not None and not self._fenced:
                try:
                    self._apply_registry()
                except Exception:
                    # A registry the host cannot read or trust leaves its revocation state unknown (P22).
                    self._fenced = True
        except BaseException:
            self._lease.close()
            raise

    def shutdown(self):
        with self._lock:
            self._fenced = True
            self._handles.clear()
            self._assignments.clear()
            self._lease.close()

    def _live(self):
        return not self._lease.closed and self._pid == os.getpid()

    def _consistent(self, db):
        if db.execute("SELECT 1 FROM disputes WHERE resolved_by IS NULL").fetchone():
            return False
        try:
            chain = replay(db, self._keys, self._store)
            if self._head and (len(chain[0]) < self._head[0] or chain[0][self._head[0] - 1] != self._head[1]):
                raise ValueError("missing: a record this host committed is gone")
            self._order = chain[1] if chain else []
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as error:
            self._fenced = True
            # Preserve both accounts before an operator repairs the working tables.
            evidence = {t: [dict(r) for r in db.execute(f"SELECT * FROM {t}")]
                        for t in ("assignments", "retries", "events", "restrictions",
                                  "restriction_events", "rotations", "sqlite_sequence")}
            # Say why, so unverifiable evidence is reported as such, not as a plain conflict.
            evidence["reason"] = str(error) or type(error).__name__
            saved = db.execute("INSERT INTO disputes(generation, evidence) VALUES (?, ?)",
                               (self.generation, repr(evidence)))
            if saved.rowcount != 1:
                raise sqlite3.IntegrityError("Missing dispute")
            # Keep retry tombstones even if repair discards a disputed row.
            keys = {(r["owner"], r["key_hash"]) for r in evidence["retries"]}
            for row in evidence["events"]:
                try:
                    snapshot = json.loads(row["snapshot"])
                    owner, digest = snapshot["owner"], snapshot["key_hash"]
                    if isinstance(owner, str) and isinstance(digest, str):
                        keys.add((owner, digest))
                except (TypeError, KeyError, ValueError, RecursionError):
                    continue
            db.executemany("INSERT INTO disputed_keys VALUES (?, ?) ON CONFLICT DO NOTHING", keys)
            return False
        return True

    def _begin(self, db):
        self._pending = None
        db.execute("BEGIN IMMEDIATE")
        if not self._consistent(db):
            self._fenced = True
            db.commit()  # Only the dispute was written. Keep it across denial.
            raise PermissionError("Access denied")

    def _audit(self, event, *, stands=False):
        # The journal has already committed these changes, so their records are owed, not required first.
        super()._audit(event, stands=stands or event["decision"] == "allow"
                       and event["phase"] in ("approve", "lift", "resume", "review"))

    def discover(self, worker, resource, request_id):
        """A fenced or stopped host lists nothing, as it grants nothing."""
        with self._lock:
            if worker is not None and (not self._live() or self._fenced):
                self.record_denial("discover", "authority_unavailable", request_id, worker)
                raise PermissionError("Access denied")
            return super().discover(worker, resource, request_id)

    def escalate(self, worker, resource, question, request_id):
        with self._lock:
            if not self._live() or self._fenced:
                self.record_denial("escalate", "unverified" if worker is None else "authority_unavailable",
                                   request_id, worker, resource)
                raise PermissionError("Access denied")
            return super().escalate(worker, resource, question, request_id)

    def escalations(self, owner):
        with self._lock:
            if not self._live() or self._fenced:
                raise PermissionError("Escalations denied")
            return super().escalations(owner)

    def offer(self, owner, reference, *, duration, reads):
        with self._lock:
            if not self._live() or self._fenced:
                raise PermissionError("Offer denied")
            return super().offer(owner, reference, duration=duration, reads=reads)

    def decline(self, owner, reference):
        with self._lock:
            if not self._live() or self._fenced:
                raise PermissionError("Decline denied")
            return super().decline(owner, reference)

    def settle(self, owner, resource):
        with self._lock:
            if not self._live() or self._fenced:
                raise PermissionError("Settle denied")
            return super().settle(owner, resource)

    def history(self, actor):
        """Trusted host supplies authenticated actors. No approval confers inspection."""
        with self._lock:
            if not self._live() or actor not in self._reviewers:
                raise PermissionError("History denied")
            with closing(self._connect()) as db:
                return [dict(r) for r in db.execute(
                    "SELECT id, generation, evidence, resolved_by, resolved_at FROM disputes ORDER BY id")]

    def reconcile(self, actor, dispute):
        """Attest an independently repaired store. Never unfreeze this generation."""
        with self._lock:
            if not self._live() or actor not in self._reconcilers or not self._fenced:
                raise PermissionError("Reconciliation denied")
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                replay(db, self._keys, self._store)
                changed = db.execute("""UPDATE disputes SET resolved_by=?, resolved_at=?
                                        WHERE id=? AND resolved_by IS NULL""",
                                     (actor, self.clock(), dispute))
                if changed.rowcount != 1:
                    raise PermissionError("Reconciliation denied")

    def _connect(self):
        db = sqlite3.connect(self.path, isolation_level=None, factory=_Connection)
        db.on_commit = self._promote
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    def approve(self, owner, *, requester=None, preapproved=False, **fields):
        request = Request(**fields)
        asked = self._requester(owner, requester)
        if ((owner, request.worker, request.resource) not in self.permissions
                or request.recipient != request.worker):
            raise PermissionError("Approval denied")
        digest = hashlib.sha256(request.request_key.encode("ascii")).hexdigest()
        # Serialize commit and publication of the in-memory binding. A retry
        # cannot observe the committed row before its live handle is registered.
        with closing(self._connect()) as db, self._lock:
            if not self._live() or self._fenced:
                raise PermissionError("Approval denied")
            with db:
                self._begin(db)
                try:
                    now = self.clock()
                except (_InvalidTime, _ClockUnavailable):
                    # Refused without fencing, as in memory. Nothing was written.
                    raise ValueError("Invalid authority time") from None
                # A committed restriction refuses new approvals and retries alike.
                if db.execute("SELECT 1 FROM restrictions WHERE resource=?",
                              (request.resource,)).fetchone():
                    raise PermissionError("Approval denied")
                # P29: a required narrower operation refuses new approvals and retries alike.
                if self._narrower_required(owner, request.resource):
                    raise PermissionError("Approval denied")
                # An unreviewed failure under mandatory review survives restarts. A preapproved
                # request cannot step around it; only the owner's own approval can.
                if (preapproved and self.recovery.get(request.resource) == "review"
                        and db.execute("SELECT 1 FROM assignments WHERE worker=? AND resource=? AND unreviewed=1",
                                       (request.worker, request.resource)).fetchone()):
                    raise PermissionError("Approval denied")
                if db.execute("SELECT 1 FROM disputed_keys WHERE owner=? AND key_hash=?",
                              (owner, digest)).fetchone():
                    raise PermissionError("Approval denied")
                prior = db.execute(
                    "SELECT reference FROM retries WHERE owner = ? AND key_hash = ?",
                    (owner, digest),
                ).fetchone()
                if prior is not None:
                    return self._retry(owner, prior["reference"], request, asked)
                definition = self._definition(request)
                adapter = self._serving(request, definition)
                lapsed = []
                self._reserve(owner, request, now, self._holdings(db, now, lapsed))
                deadline = float(now) + request.duration
                if not math.isfinite(deadline) or deadline <= now:
                    raise ValueError("Invalid deadline")
                assignment = Assignment(owner, request, secrets.token_hex(12), deadline, definition=definition,
                                        requester=asked, projection=self._projection, adapter=adapter)
                self._insert(db, assignment, digest, now)

            for ended in lapsed:
                ended.state = "expired"
                self._record(ended, owner, "expired", "approved", secrets.token_hex(12), now=now)
            handle = secrets.token_urlsafe()
            self._assignments[handle] = assignment
            self._handles[assignment.reference] = handle
            self._record(assignment, owner, "approve", "approved", secrets.token_hex(12), now=now, adapter=adapter)
            return handle

    def _holdings(self, db, now, lapsed):
        """Earlier generations ended at restart and keep only spent reads. Lapsed ones expire in this transaction."""
        for row in db.execute("""
            SELECT reference, owner, reads, state, deadline, generation,
                   (SELECT count(*) FROM events e WHERE e.reference = a.reference AND e.phase = 'invoke'
                      AND json_extract(e.snapshot, '$.decision') = 'allow') AS charges
            FROM assignments a WHERE reads IS NOT NULL
        """).fetchall():
            live = row["generation"] == self.generation and row["state"] in OPEN
            if live and now >= row["deadline"]:
                # Record expiry before freeing reads, so a clock that steps back cannot reuse them.
                assignment = self._assignments.get(self._handles.get(row["reference"]))
                if assignment:
                    self._transition(db, assignment, "expired", now)
                    lapsed.append(assignment)
                live = False
            yield row["owner"], row["reads"] if live else row["charges"]

    def _retry(self, owner, reference, request, asked):
        # Never reconstruct a handle or compare a previous generation's clock.
        handle = self._handles.get(reference)
        assignment = self._assignments.get(handle)
        if not assignment or assignment.owner != owner or assignment.reference != reference:
            raise PermissionError("Approval denied")
        if assignment.request != request or assignment.requester != asked:
            raise ValueError("Request key already used with different inputs")
        return handle

    def _insert(self, db, assignment, digest, now):
        request = assignment.request
        snapshot = dict(
            reference=assignment.reference, generation=self.generation,
            owner=assignment.owner, worker=request.worker, recipient=request.recipient,
            action=request.action, resource=request.resource, duration=request.duration,
            deadline=assignment.deadline, state=assignment.state, key_hash=digest, reads=request.reads,
            requester=assignment.requester, capability=request.capability, definition=assignment.definition, unreviewed=0,
        )
        inserted = db.execute("""
            INSERT INTO assignments
            (reference, generation, owner, worker, recipient, action, resource, duration, deadline, state, reads,
             requester, capability, definition)
            VALUES (:reference, :generation, :owner, :worker, :recipient, :action, :resource,
                    :duration, :deadline, :state, :reads, :requester, :capability, :definition)
        """, snapshot)
        if inserted.rowcount != 1:
            raise sqlite3.IntegrityError("Missing assignment")
        mapped = db.execute("""
            INSERT INTO retries (owner, key_hash, reference)
            VALUES (:owner, :key_hash, :reference)
        """, snapshot)
        if mapped.rowcount != 1:
            raise sqlite3.IntegrityError("Missing retry mapping")
        self._append(db, assignment, "approve", now, snapshot)

    def _sign(self, db, table, values):
        """Link a new row after the newest row of any journal table, under the signing key."""
        if self._keys is None:
            return None, None, None, None
        head = db.execute("""SELECT link, signature FROM (SELECT link, signature FROM events
                             UNION ALL SELECT link, signature FROM restriction_events
                             UNION ALL SELECT link, signature FROM rotations) ORDER BY link DESC LIMIT 1""").fetchone()
        link, previous = (head[0] + 1, head[1]) if head else (1, f"genesis:{self._store}")
        signed = signature(self._keys[self._signing], previous, table, (link, *values, self._signing, ALGORITHM))
        self._pending = (link, signed)
        return link, self._signing, ALGORITHM, signed

    def _promote(self):
        """After a commit, remember the newest signed row, so its later removal is caught."""
        if self._pending:
            self._head, self._pending = self._pending, None

    def _append(self, db, assignment, phase, now, snapshot):
        row = {"event_id": secrets.token_hex(16), "version": 1, "phase": phase, "reference": assignment.reference,
               "recorded_at": now, "snapshot": json.dumps(snapshot, allow_nan=False)}
        event = db.execute("""
            INSERT INTO events (event_id, version, phase, reference, recorded_at, snapshot,
                                link, key_id, algorithm, signature)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (*event_values(row), *self._sign(db, "events", event_values(row))))
        if event.rowcount != 1:
            raise sqlite3.IntegrityError("Missing journal entry")

    def _refresh(self, db, handle):
        assignment = self._assignments.get(handle)
        if assignment is None:
            return None
        req = assignment.request
        row = db.execute("""
            SELECT state, unreviewed FROM assignments
            WHERE reference=? AND generation=? AND owner=? AND worker=? AND recipient=?
              AND action=? AND resource=? AND duration=? AND deadline=? AND reads IS ?
              AND capability IS ? AND definition IS ?
        """, (assignment.reference, self.generation, assignment.owner, req.worker,
              req.recipient, req.action, req.resource, req.duration, assignment.deadline,
              req.reads, req.capability, assignment.definition)).fetchone()
        if not row or row["state"] not in (*OPEN, *TERMINAL):
            raise PermissionError("Access denied")
        if assignment.state != "active" and assignment.state != row["state"]:
            raise PermissionError("Access denied")
        assignment.state, assignment.unreviewed = row["state"], bool(row["unreviewed"])
        return assignment

    def _recovery_step(self, handle, phase, actor, step):
        """Journal a failure or a review with its row change in one transaction. Fence on any fault."""
        try:
            with closing(self._connect()) as db, db:
                self._begin(db)
                assignment = self._refresh(db, handle)
                now = self.clock()
                snapshot = step(assignment, now)
                if snapshot is None:
                    return None, now
                changed = db.execute("UPDATE assignments SET unreviewed=? WHERE reference=? AND generation=?",
                                     (int(phase == "failed"), assignment.reference, self.generation))
                if changed.rowcount != 1:
                    raise sqlite3.IntegrityError("Missing assignment")
                self._append(db, assignment, phase, now, {"generation": self.generation, **snapshot})
        except _InvalidTime:
            if phase == "reviewed":
                return None, None  # A review waits for a valid clock.
            raise PermissionError("Access denied") from None  # The caller fences: a failure must be kept.
        except (sqlite3.Error, ValueError, OSError, PermissionError) as error:
            if phase == "reviewed" and isinstance(error, _ClockUnavailable):
                return None, None  # An owner's review waits for a working clock too, without fencing.
            self._fenced = True
            self.record_denial(phase, "authority_unavailable", secrets.token_hex(12), actor)
            raise PermissionError("Access denied") from None
        assignment.unreviewed = phase == "failed"
        return assignment, now

    def _receivable(self, assignment, now):
        # A fenced host, stopped ones included, cannot place a returned commit against anything it may have missed.
        return not self._fenced and super()._receivable(assignment, now)

    def fail(self, handle, request_id):
        with self._lock:
            bound = self._failed(handle, request_id)
            if not bound:
                return
            worker = bound.request.worker
            try:
                if not self._live() or self._fenced:
                    raise PermissionError("Authority unavailable")
                self._recovery_step(handle, "failed", worker, lambda assignment, now: {"request_id": request_id})
            except Exception:
                self._fenced = True  # An unrecorded failure could skip a mandatory review.
            else:
                self._record(bound, worker, "failed",
                             "review_required" if self._mandatory_review(bound) else "retry_permitted",
                             request_id, bound.request.resource)

    def review(self, owner, handle):
        with self._lock:
            bound, reviewed, now, decided = self._assignments.get(handle), None, None, False
            if self._live() and not self._fenced and bound and bound.owner == owner:
                # Decide on the stored row, inside the transaction that records the review.
                decided = True
                reviewed, now = self._recovery_step(handle, "reviewed", owner, lambda assignment, now: (
                    {} if self._reviewable(assignment, owner, now) else None))
            if reviewed is None:
                # After a failed reading the denial does not read the clock again.
                self.record_denial("review", "nothing_to_review", secrets.token_hex(12), owner,
                                   now=UNDATED if decided and now is None else now)
                raise PermissionError("Review denied")
            self._record(bound, owner, "review", "approved", secrets.token_hex(12), now=now)

    def _transition(self, db, assignment, state, now):
        changed = db.execute("""
            UPDATE assignments SET state=?
            WHERE reference=? AND generation=? AND state=?
        """, (state, assignment.reference, self.generation, assignment.state))
        if changed.rowcount != 1:
            raise sqlite3.IntegrityError("Conflicting terminal state")
        snapshot = {"generation": self.generation, "state": state}
        if state == "active":
            # Tie resumption to the restriction history visible in this transaction.
            snapshot["restrictions"] = db.execute("SELECT MAX(revision) FROM restriction_events").fetchone()[0]
        self._append(db, assignment, state, now, snapshot)

    def retire(self, abandon=()):
        # SQLITE API REQUIRED: a retirement that the store records, for every generation that opens it (#139, #142).
        raise NotImplementedError("SQLite retirement API required")

    def close(self, owner, handle, outcome):
        if outcome not in ("cancelled", "completed"):
            raise ValueError("Invalid outcome")
        with self._lock:
            bound = self._assignments.get(handle)
            if not self._live() or self._fenced or not bound or bound.owner != owner:
                raise PermissionError("Closure denied")
            self._drain(lambda: {bound.reference})
            # The host may have stopped or fenced while the lock was released.
            if not self._live() or self._fenced:
                raise PermissionError("Closure denied")
            try:
                with closing(self._connect()) as db, db:
                    self._begin(db)
                    assignment = self._refresh(db, handle)
                    state = assignment.state
                    if state in OPEN:
                        now = self.clock()
                        state = "expired" if now >= assignment.deadline else outcome
                        self._transition(db, assignment, state, now)
            except (_InvalidTime, _ClockUnavailable):
                # An owner's change that cannot be dated is refused without fencing, as in memory (PFL-054).
                raise ValueError("Invalid authority time") from None
            except PermissionError:
                raise
            except (sqlite3.Error, ValueError, OSError):
                self._fenced = True
                raise
            if assignment.state != state:
                assignment.state = state
                self._record(assignment, owner, state, "approved", secrets.token_hex(12), now=now)
            self._confirm({assignment.reference})
            return state

    def _registered(self):
        db = sqlite3.connect(self._registry, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous = FULL")  # Confirmed means on disk.
        db.execute(_REGISTRY)
        return db

    def _seal(self, values):
        if self._keys is None:
            return None, None, None
        return self._signing, ALGORITHM, signature(self._keys[self._signing], f"registry:{self._store}", "revocations",
                                                   (*values, self._signing, ALGORITHM))

    def _register(self, phase, level, resource, actor, now):
        """Record a restriction or suspension in the registry, keeping the stronger action. True once it holds.

        A lift deletes the entry first and raises if it cannot, so nothing changes."""
        try:
            with closing(self._registered()) as registry:
                if phase == "lift":
                    registry.execute("DELETE FROM revocations WHERE level=? AND resource=?", (level, resource))
                    return False
                held = registry.execute("SELECT action FROM revocations WHERE level=? AND resource=?",
                                        (level, resource)).fetchone()
                if held is None or (held["action"], phase) == ("suspend", "restrict"):
                    values = (phase, level, resource, actor, float(now) + 0.0)
                    registry.execute("INSERT OR REPLACE INTO revocations (action, level, resource, actor, recorded_at, "
                                     "key_id, algorithm, signature) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                     (*values, *self._seal(values)))
                return True
        except (sqlite3.Error, OSError):
            if phase == "lift":
                raise
            return False  # The journal may still confirm it (P22.2).

    def _trusted(self, row):
        """One registry entry's values, or ValueError for an entry the host would not have written."""
        values = (row["action"], row["level"], row["resource"], row["actor"], row["recorded_at"])
        if (row["action"] not in ("restrict", "suspend") or row["level"] not in ("owner", "organization")
                or type(row["actor"]) is not str or not row["actor"] or not usable(row["recorded_at"])):
            raise ValueError("Invalid registry entry")
        Request("worker", "metadata.read", row["resource"], "worker", 1, "check")
        if self._keys is not None:
            secret = self._keys.get(row["key_id"])
            if (secret is None or row["algorithm"] != ALGORITHM or type(row["signature"]) is not str
                    or not hmac.compare_digest(row["signature"], signature(
                        secret, f"registry:{self._store}", "revocations", (*values, row["key_id"], ALGORITHM)))):
                raise ValueError("Unsigned registry entry")
        return values

    def _apply_registry(self):
        """At start, journal each registry entry the journal lacks, once, dated by the entry (P22.3)."""
        with closing(self._registered()) as registry:
            entries = [self._trusted(row) for row in registry.execute(
                "SELECT * FROM revocations ORDER BY recorded_at, level, resource")]
        with closing(self._connect()) as db, db:
            self._begin(db)
            for action, level, resource, actor, recorded_at in entries:
                held = db.execute("SELECT 1 FROM restrictions WHERE level=? AND resource=?", (level, resource)).fetchone()
                latest = db.execute("SELECT action FROM restriction_events WHERE level=? AND resource=? "
                                    "ORDER BY revision DESC LIMIT 1", (level, resource)).fetchone()
                if held is None:
                    db.execute("INSERT INTO restrictions VALUES (?, ?)", (level, resource))
                elif (latest[0], action) != ("suspend", "restrict"):
                    continue  # Journaled already. An escalation the journal missed is journaled below.
                self._journal_restriction(db, action, level, resource, actor, recorded_at)
        self._restrictions.update((level, resource) for _, level, resource, _, _ in entries)

    def _restriction(self, actor, level, resource, change):
        """Commit one restriction change and its journal entry, or fence the host.

        With a registry, a restriction or suspension is recorded there first, so it is confirmed even when the
        journal then fails or the host is already fenced (P22.1, P31.7). Without one, an unconfirmed restriction
        blocks the host."""
        phase = change.__name__
        self._steward(phase, actor, level, resource)
        emergency = self._registry is not None and phase != "lift"
        with self._lock:
            if not self._live() or (self._fenced and not emergency):
                self.record_denial(phase, "authority_unavailable", secrets.token_hex(12), actor, resource)
                raise PermissionError("Restriction denied")
            if phase != "lift":  # A lift ends nothing, so it must not refuse a write.
                self._drain(lambda: self._on(resource))
            if not self._live() or (self._fenced and not emergency):
                self.record_denial(phase, "authority_unavailable", secrets.token_hex(12), actor, resource)
                raise PermissionError("Restriction denied")
            now = self._restriction_time(phase, actor, resource)
            try:
                registered = self._registry is not None and self._register(phase, level, resource, actor, now)
            except (sqlite3.Error, OSError):
                self.record_denial(phase, "authority_unavailable", secrets.token_hex(12), actor, resource)
                raise PermissionError("Restriction denied") from None
            if self._fenced and not registered:
                self.record_denial(phase, "authority_unavailable", secrets.token_hex(12), actor, resource)
                raise PermissionError("Restriction denied")
            ended = []
            try:
                if not self._fenced:
                    with closing(self._connect()) as db, db:
                        self._begin(db)
                        ended = change(db, now)
            except BaseException as error:
                # An unconfirmed restriction blocks the host. One the registry confirmed still fences it.
                self._fenced = True
                if not (registered and isinstance(error, Exception)):
                    self.record_denial(phase, "authority_unavailable", secrets.token_hex(12), actor, resource)
                    raise
            if phase == "lift":
                self._restrictions.discard((level, resource))
            else:
                self._restrictions.add((level, resource))
            self._record(None, actor, phase, "approved", secrets.token_hex(12), resource, now=now)
            for assignment, state in ended:
                self._apply(assignment, state)
                self._record(assignment, actor, state, "approved", secrets.token_hex(12), now=now)
            if phase != "lift":
                self._confirm(self._on(resource))

    def _journal_restriction(self, db, action, level, resource, actor, now):
        values = restriction_values({"action": action, "level": level, "resource": resource,
                                     "actor": actor, "recorded_at": now})
        added = db.execute("""INSERT INTO restriction_events
                              (action, level, resource, actor, recorded_at, link, key_id, algorithm, signature)
                              VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", (*values, *self._sign(db, "restriction_events", values)))
        if added.rowcount != 1:
            raise sqlite3.IntegrityError("Missing restriction entry")

    def restrict(self, actor, level, resource):
        self._restriction(actor, level, resource, self._narrowing("restrict", actor, level, resource, "revoked"))

    def suspend(self, actor, level, resource):
        self._restriction(actor, level, resource, self._narrowing("suspend", actor, level, resource, "suspended"))

    def _narrowing(self, action, actor, level, resource, ending):
        def change(db, now):
            new = not db.execute("SELECT 1 FROM restrictions WHERE level=? AND resource=?",
                                 (level, resource)).fetchone()
            if new:
                db.execute("INSERT INTO restrictions VALUES (?, ?)", (level, resource))
            ended = []
            for handle, assignment in list(self._assignments.items()):
                if assignment.request.resource != resource:
                    continue
                state = self._narrowed(self._refresh(db, handle), now, ending)
                if state:
                    self._transition(db, assignment, state, now)
                    ended.append((assignment, state))
            # A repeat at the same level still journals, so replay finds the cause of what it ended.
            if new or ended:
                self._journal_restriction(db, action, level, resource, actor, now)
            return ended

        change.__name__ = action
        return change

    def resume(self, owner, handle):
        with self._lock:
            bound = self._assignments.get(handle)
            if (not self._live() or self._fenced or not bound or bound.owner != owner
                    or bound.state != "suspended"):
                self.record_denial("resume", "not_resumable", secrets.token_hex(12), owner)
                raise PermissionError("Resumption denied")
            now = self._restriction_time("resume", owner, bound.request.resource)
            try:
                with closing(self._connect()) as db, db:
                    self._begin(db)
                    candidate = replace(self._refresh(db, handle))
                    restricted = db.execute("SELECT 1 FROM restrictions WHERE resource=?",
                                            (bound.request.resource,)).fetchone()
                    reason = self._resumption(candidate, now, restricted is not None)
                    if candidate.state != bound.state:
                        self._transition(db, bound, candidate.state, now)
            except (sqlite3.Error, ValueError, OSError, PermissionError):
                self._fenced = True
                self.record_denial("resume", "authority_unavailable", secrets.token_hex(12), owner)
                raise PermissionError("Resumption denied") from None
            bound.state = candidate.state
            if bound.state == "expired":
                self._record(bound, owner, "expired", "approved", secrets.token_hex(12), now=now)
            self._record(bound, owner, "resume", reason, secrets.token_hex(12), now=now)
            if reason != "approved":
                raise PermissionError("Resumption denied")

    def lift(self, actor, level, resource):
        def lift(db, now):
            if db.execute("DELETE FROM restrictions WHERE level=? AND resource=?",
                          (level, resource)).rowcount == 1:
                self._journal_restriction(db, "lift", level, resource, actor, now)
            return []

        self._restriction(actor, level, resource, lift)

    def _own(self, phase, worker, handle, request_id, step):
        with self._lock:
            bound, now = self._assignments.get(handle), None
            before = bound and bound.state
            # Check identity before reading the store or the clock.
            if not self._live() or self._fenced:
                reason = "authority_unavailable"
            elif not bound:
                reason = "unknown_assignment"
            elif worker != bound.request.worker:
                reason = "wrong_worker"
            else:
                try:
                    with closing(self._connect()) as db, db:
                        self._begin(db)
                        assignment = self._refresh(db, handle)
                        now = self.clock()
                        reason, state = step(assignment, now)
                        if state != assignment.state:
                            self._transition(db, assignment, state, now)
                except _InvalidTime:
                    reason, now = "invalid_time", None
                except PermissionError:
                    # PermissionError is an OSError. A row that disagrees with memory
                    # denies, as in authorize. Fencing is left to the consistency check.
                    reason, now = "authority_unavailable", None
                except (sqlite3.Error, ValueError, OSError):
                    self._fenced = True
                    reason, now = "authority_unavailable", None
                else:
                    # Publish a transition only after it commits.
                    assignment.state = state
            self._record(bound, worker, phase, reason, request_id, now=now,
                         stands=bool(bound) and bound.state != before)
            return reason

    def authorize(self, worker, handle, action, resource, request_id, phase, adapter=None):
        # Commit intent before returning to MetadataTool. A provider call or
        # receipt by a worker is a separate observation, never inferred here.
        if type(phase) is not str or phase not in ("invoke", "release"):
            raise ValueError("Invalid metadata phase")
        if type(request_id) is not str or not re.fullmatch(r"[a-f0-9]{24}", request_id):
            raise ValueError("Invalid request ID")
        with self._lock:
            if not self._live() or self._fenced:
                self.record_denial(phase, "authority_unavailable", request_id, worker, resource)
                raise PermissionError("Access denied")
            assignment, changed = None, False
            try:
                with closing(self._connect()) as db, db:
                    self._begin(db)
                    assignment = self._refresh(db, handle)
                    now = self.clock()
                    # The engine can expire its input. Publish the new state
                    # only after both the transition and decision commit.
                    candidate = replace(assignment) if assignment else None
                    reason = self._evaluate(candidate, worker, action, resource, phase, now, adapter)
                    reason = self._since_invoke(candidate, phase, reason, request_id)
                    event = self._event(candidate, worker, phase, reason, request_id, resource, now, adapter)
                    if assignment:
                        if candidate.state != assignment.state:
                            self._transition(db, assignment, candidate.state, now)
                        self._append(db, assignment, phase, now, {
                            **event, "generation": self.generation, "kind": "authorization",
                        })
            except _InvalidTime:
                event = self._event(assignment, worker, phase, "invalid_time", request_id, resource, None, adapter)
            except (sqlite3.Error, ValueError, OSError):
                # No independent revocation store. The same lock gates every
                # connection, including reads waiting to release a result.
                self._fenced = True
                event = self._event(assignment, worker, phase, "authority_unavailable",
                                    request_id, resource, None, adapter)
            else:
                if assignment:
                    changed = candidate.state != assignment.state
                    assignment.state, assignment.charges = candidate.state, candidate.charges
            if event["decision"] != "allow" and phase == "release":
                self._invoked.pop(request_id, None)  # A denied release ends its invoke, so nothing waits on it.
            self._audit(event, stands=changed)
            if event["decision"] != "allow":
                # A write whose commit decision did not commit has no commit to wait for.
                if self._committing.pop(request_id, None):
                    self._commits_done.notify_all()
                raise PermissionError("Access denied")
            return self._released(assignment)
