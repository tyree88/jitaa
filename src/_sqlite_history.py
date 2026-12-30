"""Replay the private v1 journal without creating any live authority."""

import hashlib
import hmac
import json
import math
import re
from bisect import bisect_right

from jitaa.authorization import DIGEST, IDENTIFIER, Request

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


def verify(db, keys, store):
    """Check every journal row in one chain anchored to this store, in link order, under trusted keys.

    Return the signatures in order and the order in which keys signed, or None for an unsigned store.
    """
    rows = [(table, row) for table in TABLES for row in db.execute(f"SELECT * FROM {table}")]
    if keys is None:
        if any((row["link"], row["key_id"], row["algorithm"], row["signature"]) != (None,) * 4 for _, row in rows):
            raise ValueError("unverifiable: a signed journal needs its keys")
        return None
    if any(type(row["link"]) is not int for _, row in rows):
        raise ValueError("unverifiable: an unsigned record in a signed journal")
    rows.sort(key=lambda item: item[1]["link"])
    previous, order, signatures = f"genesis:{store}", [], []
    for link, (table, row) in enumerate(rows, 1):
        key_id, algorithm, signed = row["key_id"], row["algorithm"], row["signature"]
        if key_id not in keys or algorithm != ALGORITHM or type(signed) is not str:
            raise ValueError("unverifiable: unknown key, algorithm or missing signature")
        expected = signature(keys[key_id], previous, table, (link, *TABLES[table](row), key_id, algorithm))
        # A gap, a duplicate, a splice or an edit anywhere breaks the chain.
        if row["link"] != link or not hmac.compare_digest(signed, expected):
            raise ValueError("invalid signature")
        # Keys sign in sequence. Once a successor has signed, an earlier key never signs again.
        if key_id in order and order[-1] != key_id:
            raise ValueError("superseded key used again")
        if not order or order[-1] != key_id:
            order.append(key_id)
        previous = signed
        signatures.append(signed)
    return signatures, order


def event_values(row):
    # SQLite returns REAL as float and stores -0.0 as 0.0. Sign the form the row reads back as.
    return (row["event_id"], row["version"], row["phase"], row["reference"], float(row["recorded_at"]) + 0.0,
            row["snapshot"])


def restriction_values(row):
    return (row["action"], row["level"], row["resource"], row["actor"], float(row["recorded_at"]) + 0.0)


def rotation_values(row):
    return (float(row["recorded_at"]) + 0.0,)


TABLES = {"events": event_values, "restriction_events": restriction_values, "rotations": rotation_values}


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
    snapshot.setdefault("unreviewed", 0)  # and before recorded provider failures
    require(snapshot["unreviewed"] == 0)  # Only a recorded failure marks an assignment for review.
    # A pinned assignment names its definition and that definition's digest, or neither.
    require((snapshot["capability"] is None) == (snapshot["definition"] is None))
    require(snapshot["definition"] is None or DIGEST.fullmatch(snapshot["definition"]))
    # The requester is the approving owner or a name the host accepts (P23.3); journals from before it hold none.
    requester = snapshot["requester"]
    require(requester is None or requester == snapshot["owner"]
            or (type(requester) is str and IDENTIFIER.fullmatch(requester)))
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
            # P29's context and unknown writes live in host memory, so replay cannot confirm either. Both grant nothing.
            require(allowed or reason in ("outside_assignment", "budget_exhausted", "review_required",
                                          "narrower_required", "outcome_unknown", *IMPLEMENTATION))
            # Only an assignment with an unreviewed failure can be held for review.
            require(reason != "review_required" or (phase == "invoke" and assignment["unreviewed"] == 1))
            # Only a write can have an undecided earlier write.
            require(reason != "outcome_unknown" or assignment["action"] == "metadata.write")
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
        if allowed and assignment["action"] == "metadata.write":
            # Its commit may still fail. Marked, so a second release for the key is still disputed.
            pending[key] = ("commit", assignment["reference"])


def _restrictions(db):
    """The restriction table must equal the replay of its own journal. Return each restriction's cause key."""
    active, revision, causes = set(), 0, {}
    changes, links = {}, []
    for event in db.execute("SELECT * FROM restriction_events ORDER BY revision"):
        revision += 1
        require(event["revision"] == revision and math.isfinite(event["recorded_at"]))
        require(event["level"] in ("owner", "organization") and type(event["actor"]) is str and event["actor"])
        Request("worker", "metadata.read", event["resource"], "worker", 1, "check")
        key = (event["level"], event["resource"])
        if event["action"] in ("restrict", "suspend"):
            # A repeat on a restricted key only records the cause of what it ended.
            active.add(key)
            causes.setdefault((event["resource"], event["recorded_at"], event["action"]), []).append(revision)
        else:
            require(event["action"] == "lift" and key in active)
            active.remove(key)
        resource = event["resource"]
        clear = all((level, resource) not in active for level in ("owner", "organization"))
        changes.setdefault(resource, []).append((revision, clear))
        if event["link"] is not None:
            require(not links or links[-1] < event["link"])
            links.append(event["link"])
    seq = db.execute("SELECT seq FROM sqlite_sequence WHERE name='restriction_events'").fetchall()
    require([r[0] for r in seq] == ([revision] if revision else []))
    rows = {(r["level"], r["resource"]) for r in db.execute("SELECT * FROM restrictions")}
    require(rows == active)
    return causes, changes, revision, links


def replay(db, keys=None, store=None):
    facts, pending, seen, charged, interrupted = {}, {}, set(), {}, set()
    # Every revocation must have a restriction recorded at the same instant.
    # Verify origin before meaning, so a consistent rewrite is still caught.
    chain = verify(db, keys, store)
    causes, changes, count, links = _restrictions(db)
    cursor, last_resume, suspended_at = 0, {}, {}
    revision = 0
    for event in db.execute("SELECT * FROM events ORDER BY revision"):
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
        elif phase == "failed":
            # A failure ends a pending read with no release, or a write after its commit decision.
            # Its outcome stays uncertain.
            key = snapshot.get("request_id")
            require(set(snapshot) == {"generation", "request_id"} and pending.pop(key, None) in (ref, ("commit", ref)))
            interrupted.discard(key)
            assignment["unreviewed"] = 1
        elif phase == "reviewed":
            require(snapshot == {"generation": assignment["generation"]} and assignment["unreviewed"] == 1)
            require(assignment["state"] in ("active", "suspended") and now < assignment["deadline"])
            assignment["unreviewed"] = 0
        else:
            # "active" is a resumption: only a suspended assignment returns to it.
            sources = {"active": ("suspended",), "suspended": ("active",)}.get(phase, ("active", "suspended"))
            require(phase in ("active", "cancelled", "completed", "expired", "revoked", "suspended", "surrendered"))
            require(assignment["state"] in sources)
            if phase == "suspended":
                suspended_at[ref] = now
            elif phase == "active":
                # Equal timestamps cannot establish order. Signed legacy records have
                # chain links. Unsigned records need the transactional revision.
                position = snapshot.pop("restrictions", None)
                if links:
                    before = bisect_right(links, event["link"])
                    require(position is None or position == before)
                    position = before
                if position is None:
                    raise ValueError("unverifiable: unsigned resumption lacks restriction revision")
                require(type(position) is int and cursor <= position <= count)
                resource = assignment["resource"]
                starts = causes[resource, suspended_at.pop(ref), "suspend"]
                index = bisect_right(starts, position)
                require(index and starts[index - 1] > last_resume.get(ref, 0))
                history = changes[resource]
                require(history[bisect_right(history, (position, True)) - 1][1])
                cursor = last_resume[ref] = position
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
    return chain
