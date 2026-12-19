"""Replay the private v1 journal without creating any live authority."""

import hashlib
import hmac
import json
import math
import re

from authorization import DIGEST, Request

# Policy denials replay cannot derive from the journal: a changed definition or an unapproved adapter.
IMPLEMENTATION = ("capability_unverified", "adapter_unapproved")


def require(ok):
    if not ok:
        raise ValueError("Inconsistent authorization history")


ALGORITHM = "hmac-sha256"


def signature(secret, previous, table, values):
    """Chain one journal row to the row before it under the host's key."""
    message = json.dumps([table, previous, *values], separators=(",", ":"), allow_nan=False)
    return hmac.new(secret, message.encode(), hashlib.sha256).hexdigest()


class _Chain:
    """Verify each row's signature, key and place in its table's chain under trusted policy."""

    def __init__(self, keys):
        self.keys = keys  # key id -> (secret, retired_at or None); None for an unsigned store
        self.previous, self.order = {}, {}

    def check(self, table, row, values):
        key_id, algorithm, signed = row["key_id"], row["algorithm"], row["signature"]
        if self.keys is None:
            if (key_id, algorithm, signed) != (None, None, None):
                raise ValueError("unverifiable: a signed journal needs its keys")
            return
        if key_id not in self.keys or algorithm != ALGORITHM or type(signed) is not str:
            raise ValueError("unverifiable: unknown key, algorithm or missing signature")
        secret, retired = self.keys[key_id]
        expected = signature(secret, self.previous.get(table, ""), table, (*values, key_id, algorithm))
        if not hmac.compare_digest(signed, expected):
            raise ValueError("invalid signature")
        if retired is not None and row["recorded_at"] >= retired:
            raise ValueError("retired key used after its retirement")
        # Once another key has signed in this table, an earlier key never signs again.
        order = self.order.setdefault(table, [])
        if key_id in order and order[-1] != key_id:
            raise ValueError("superseded key used again")
        if not order or order[-1] != key_id:
            order.append(key_id)
        self.previous[table] = signed


def event_values(row):
    # SQLite returns REAL as float. Sign the same form the row will read back as.
    return (row["event_id"], row["version"], row["phase"], row["reference"], float(row["recorded_at"]),
            row["snapshot"])


def restriction_values(row):
    return (row["action"], row["level"], row["resource"], row["actor"], float(row["recorded_at"]))


def _unique(items):
    obj = dict(items)
    require(len(obj) == len(items))
    return obj


def _approval(snapshot, ref, now):
    require(snapshot["reference"] == ref and re.fullmatch("[a-f0-9]{24}", ref))
    require(re.fullmatch("[a-f0-9]{32}", snapshot["generation"]))
    require(re.fullmatch("[a-f0-9]{64}", snapshot["key_hash"]))
    require(snapshot["state"] == "active" and snapshot["worker"] == snapshot["recipient"])
    snapshot.setdefault("reads", None)  # Journals from before read budgets
    snapshot.setdefault("requester", None)  # and before preapproved requests
    snapshot.setdefault("capability", None)  # and before pinned capability definitions
    snapshot.setdefault("definition", None)
    # A pinned assignment names its definition and that definition's digest, or neither.
    require((snapshot["capability"] is None) == (snapshot["definition"] is None))
    require(snapshot["definition"] is None or DIGEST.fullmatch(snapshot["definition"]))
    # A preapproved request names the worker that asked, which must be the assigned worker.
    require(snapshot["requester"] in (None, snapshot["worker"]))
    Request(snapshot["worker"], snapshot["action"], snapshot["resource"], snapshot["recipient"],
            snapshot["duration"], "check", snapshot["reads"], snapshot["capability"])
    require(type(snapshot["owner"]) is str and snapshot["owner"])
    require(math.isfinite(snapshot["deadline"]) and snapshot["deadline"] == now + snapshot["duration"] > now)


def _decision(snapshot, assignment, phase, now, pending, seen, charged, interrupted):
    require(snapshot["kind"] == "authorization" and snapshot["phase"] == phase and snapshot["time"] == now)
    require(snapshot["assignment"] == assignment["reference"] and snapshot["worker"] == assignment["worker"])
    require(snapshot["operation"] == assignment["action"] and snapshot["approved_resource"] == assignment["resource"])
    key = snapshot["request_id"]
    require(re.fullmatch("[a-f0-9]{24}", key))
    # Each decision names the definition its assignment pinned (none before P46).
    require(snapshot.get("capability") == assignment["definition"])
    reason = snapshot["reason"]
    allowed = reason == "approved"
    require(snapshot["decision"] == ("allow" if allowed else "deny"))
    # A binding failure may deny independently of identity or state.
    if reason != "authority_unavailable":
        if snapshot["principal"] != assignment["worker"]:
            require(reason == ("wrong_worker" if phase == "invoke" else "wrong_recipient"))
        elif assignment["state"] != "active":
            require(reason == assignment["state"])
        elif phase == "release" and key in interrupted:
            # A suspension since the invoke withholds its release, even after resumption.
            require(reason == "suspended")
        else:
            require(now < assignment["deadline"])
            # The raw requested action is intentionally redacted. A matching
            # resource alone cannot rule out assignment denied out-of-scope action.
            require(allowed or reason in ("outside_assignment", "budget_exhausted", *IMPLEMENTATION))
            # Only a pinned assignment can fail its definition or adapter check.
            require(reason not in IMPLEMENTATION or assignment["definition"] is not None)
            if allowed:
                require(snapshot["requested_resource"] == assignment["resource"])
                # A pinned allow names the adapter that was approved for it.
                require(assignment["definition"] is None or type(snapshot.get("adapter")) is str)
            budget, used = assignment["reads"], charged.get(assignment["reference"], 0)
            if reason == "budget_exhausted":
                require(phase == "invoke" and budget is not None and used >= budget)
            elif allowed and phase == "invoke" and budget is not None:
                require(used < budget)
    if phase == "invoke":
        require(key not in seen)
        seen.add(key)
        if allowed:
            pending[key] = assignment["reference"]
            charged[assignment["reference"]] = charged.get(assignment["reference"], 0) + 1
    else:
        require(pending.pop(key, None) == assignment["reference"])
        interrupted.discard(key)


def _restrictions(db, chain):
    """The restriction table must equal the replay of its own journal. Return each restriction's cause key."""
    active, revision, causes = set(), 0, set()
    for event in db.execute("SELECT * FROM restriction_events ORDER BY revision"):
        chain.check("restriction_events", event, restriction_values(event))
        revision += 1
        require(event["revision"] == revision and math.isfinite(event["recorded_at"]))
        require(event["level"] in ("owner", "organization") and type(event["actor"]) is str and event["actor"])
        Request("worker", "metadata.read", event["resource"], "worker", 1, "check")
        key = (event["level"], event["resource"])
        if event["action"] in ("restrict", "suspend"):
            # A repeat on a restricted key only records the cause of what it ended.
            active.add(key)
            causes.add((event["resource"], event["recorded_at"], event["action"]))
        else:
            require(event["action"] == "lift" and key in active)
            active.remove(key)
    seq = db.execute("SELECT seq FROM sqlite_sequence WHERE name='restriction_events'").fetchall()
    require([r[0] for r in seq] == ([revision] if revision else []))
    rows = {(r["level"], r["resource"]) for r in db.execute("SELECT * FROM restrictions")}
    require(rows == active)
    return causes


def replay(db, keys=None):
    facts, pending, seen, charged, interrupted = {}, {}, set(), {}, set()
    # Every revocation must have a restriction recorded at the same instant.
    chain = _Chain(keys)
    causes = _restrictions(db, chain)
    revision = 0
    for event in db.execute("SELECT * FROM events ORDER BY revision"):
        # Verify origin before meaning, so a consistent rewrite is still caught.
        chain.check("events", event, event_values(event))
        revision += 1
        require(event["revision"] == revision and event["version"] == 1)
        require(re.fullmatch("[a-f0-9]{32}", event["event_id"]))
        ref, phase, now = event["reference"], event["phase"], event["recorded_at"]
        require(math.isfinite(now))
        snapshot = json.loads(event["snapshot"], object_pairs_hook=_unique)
        if phase == "approve":
            require(ref not in facts)
            _approval(snapshot, ref, now)
            facts[ref] = snapshot
            continue
        assignment = facts[ref]
        require(snapshot["generation"] == assignment["generation"])
        if phase in ("invoke", "release"):
            _decision(snapshot, assignment, phase, now, pending, seen, charged, interrupted)
        else:
            # "active" is a resumption: only a suspended assignment returns to it.
            sources = {"active": ("suspended",), "suspended": ("active",)}.get(phase, ("active", "suspended"))
            require(phase in ("active", "cancelled", "completed", "expired", "revoked", "suspended", "surrendered"))
            require(assignment["state"] in sources)
            require(snapshot == {"generation": assignment["generation"], "state": phase})
            require((phase == "expired") == (now >= assignment["deadline"]))
            cause = {"revoked": "restrict", "suspended": "suspend"}.get(phase)
            require(cause is None or (assignment["resource"], now, cause) in causes)
            assignment["state"] = phase
            if phase == "suspended":
                interrupted.update(key for key, held in pending.items() if held == ref)

    seq = db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchall()
    require([r[0] for r in seq] == ([revision] if revision else []))
    for table in ("assignments", "retries"):
        require(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == len(facts))
    for row in db.execute("""SELECT a.*, r.key_hash FROM assignments a
                             JOIN retries r USING (owner, reference)"""):
        require(facts.pop(row["reference"]) == dict(row))
    require(not facts)
