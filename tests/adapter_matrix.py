"""One contract for both provider adapters, and what a real run of each proves of it (#267).

    PYTHONPATH=src:.:tests python3 -B tests/adapter_matrix.py [RESULT ...]

RESULT is what a run wrote with `--record`: `apps/playground/test/task_status_live.py` against Kubernetes and
`examples/postgres/prove.py` against PostgreSQL. A line counts only by the rows of such a run, made with the engine
and the adapter files of this tree. Everything else is unverified. Exits 1 when a line is unverified, when any row of a run
failed, or when the installed engine is not the commit of this tree. docs/adapter-matrix.md explains the words."""

import hashlib
import json
import re
import sys
from pathlib import Path

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
import authorization

ROOT = Path(__file__).resolve().parents[1]
ENFORCED, PARTIAL, OBSERVED, UNSUPPORTED, UNVERIFIED = (
    "enforced", "partially enforced", "observed only", "unsupported", "unverified")

# What the counts of a row must be: calls that the engine admitted, requests to the provider, requests that the
# provider served or updates that landed, and replies that workers received.
SHAPES = {
    "served": lambda *counts: counts == (1, 1, 1, 1),
    "denied": lambda *counts: counts == (0, 0, 0, 0),
    "withheld": lambda admitted, asked, done, replies: admitted == 1 and done <= asked <= 1 and replies == 0,
    "refused outside": lambda admitted, asked, done, replies: (admitted, done, replies) == (0, 0, 0),
    # A control. It goes around the engine, and the count must notice it.
    "around": lambda admitted, asked, done, replies: admitted == 0 and done == asked >= 1,
}
BYPASS = "A bypass attempt fails, and the count would notice one"
CONTRACT = {  # Each line with the kinds of rows that it needs.
    "Only the verified worker that a grant names can use it": ("denied",),
    "The grant fixes the action, resource and route": ("denied",),
    "The decision comes before the provider call": ("served", "denied", "around"),
    "Only the approved output leaves": ("served", "denied"),
    "A second check comes before the release": ("withheld",),
    "An expired grant stops, and an unrelated task goes on": ("denied", "served"),
    "An ended task stops, and an unrelated task goes on": ("denied", "served"),
    BYPASS: ("refused outside", "around"),
    "Loss of the engine stops every call": ("denied",),
    "Loss of the adapter or the provider delivers nothing": ("withheld",),
    "The provider itself counts one call for each admitted one": ("served", "around"),
    "The provider itself counts the committed effects": ("served",),
    "An unknown outcome is not repeated blindly": ("withheld", "denied"),
}

ONE_PROCESS = "The run ends the host. It does not kill the process, which holds the engine and the adapter together."

# For each line of the contract, in its order: the best word that the rows can give, why it is not more, and the rows.
ADAPTERS = {
    "kubernetes": dict(
        title="Kubernetes read",
        files=["apps/playground/runtime/task_status.py", "apps/playground/runtime/cluster.py",
               "apps/playground/test/task_status_live.py"],
        command="PYTHONPATH=src:.:apps/playground/runtime python3 -B apps/playground/test/task_status_live.py "
                "--record FILE",
        claims=[
            (ENFORCED, "", dict(denied=["denied: worker B with task A's grant", "denied: worker A with task B's grant",
                                        "denied: verifier unavailable"])),
            (ENFORCED, "", dict(denied=["denied: wrong resource", "denied: wrong action",
                                        "denied: extra field with a path", "denied: changed route"])),
            (ENFORCED, "", dict(served=["one approved read of one object"],
                                denied=["denied: clock unavailable", "denied: log unavailable"],
                                around=["the same read of A without the engine"])),
            (ENFORCED, "", dict(served=["one approved read of one object"],
                                denied=["no private text in records or replies"])),
            (ENFORCED, "", dict(withheld=["task A ends while its next answer is held"])),
            (ENFORCED, "", dict(denied=["an expired grant"], served=["task B reads"])),
            (ENFORCED, "", dict(denied=["task A asks again"], served=["task B reads"])),
            (ENFORCED, "", {"refused outside": ["a worker connects to the API server",
                                                "a process with its own account and a network",
                                                "no token or address in a worker's container"],
                            "around": ["the same read of A without the engine",
                                       "that process with the adapter's role"]}),
            (PARTIAL, ONE_PROCESS, dict(denied=["denied: retired host"])),
            (PARTIAL, "The run stops the API server and pins another certificate. The adapter alone cannot be lost, "
                      "because it runs in the process of the engine.",
             dict(withheld=["the server's certificate is not the pinned one", "the API server is stopped"])),
            (ENFORCED, "", dict(served=["one approved read of one object", "task A reads", "task B reads"],
                                around=["the same read of A without the engine"])),
            (UNSUPPORTED, "The adapter only reads, so it commits nothing.", {}),
            (UNSUPPORTED, "A read commits nothing, so no effect can stay unknown.", {}),
        ]),
    "postgres": dict(
        title="PostgreSQL write",
        files=["examples/postgres/store.py", "examples/postgres/fixture.py", "examples/postgres/prove.py"],
        command="PYTHONPATH=src:.:tests python3 -B -m examples.postgres.prove --record FILE",
        claims=[
            (ENFORCED, "", dict(denied=["denied: worker B with task A's grant", "denied: worker A with task B's grant",
                                        "denied: verifier unavailable"])),
            (PARTIAL, "The engine refuses a changed route label. The store does not read that label, so a store that "
                      "points at another server is not noticed.",
             dict(denied=["denied: wrong resource", "denied: wrong action", "denied: extra field",
                          "denied: changed route"])),
            (ENFORCED, "", dict(served=["one approved write of one resource"],
                                denied=["denied: clock unavailable", "denied: log unavailable"],
                                around=["the same write of A without the engine"])),
            (ENFORCED, "", dict(served=["one approved write of one resource"],
                                denied=["no private text in records or replies"])),
            (ENFORCED, "", dict(withheld=["a task ends while its write is staged",
                                          "task A ends while its write is held at the row"])),
            (ENFORCED, "", dict(denied=["an expired grant"], served=["task B writes"])),
            (ENFORCED, "", dict(denied=["task A tries again"], served=["task B writes"])),
            (ENFORCED, "", {"refused outside": ["a worker connects to the database",
                                                "the writer credential cannot touch the tables or the ledger",
                                                "no password or address in a worker's container"],
                            "around": ["the same write of A without the engine"]}),
            (PARTIAL, ONE_PROCESS, dict(denied=["denied: retired host"])),
            (PARTIAL, "The run pauses the database, and once makes the client's call fail before it is sent. The "
                      "adapter alone cannot be lost, because it runs in the process of the engine.",
             dict(withheld=["the database is paused before the write", "the connection fails before the request"])),
            (ENFORCED, "", dict(served=["one approved write of one resource", "task B writes"],
                                around=["the same write of A without the engine"])),
            (ENFORCED, "", dict(served=["one approved write of one resource", "the reply is lost after the commit",
                                        "task B writes"])),
            (PARTIAL, "Only for the same grant, only with the review policy that the run sets, and only while the "
                      "host runs, because it keeps the failure in memory. A new grant can write again.",
             dict(withheld=["the outcome stays unknown while the database cannot answer"],
                  denied=["the next write after an unknown outcome"])),
        ]),
}


def digests(adapter):
    return {Path(file).name: hashlib.sha256((ROOT / file).read_bytes()).hexdigest()
            for file in ADAPTERS[adapter]["files"]}


def refusal(adapter, record, commit):
    """Why a result is no evidence for this tree, or None."""
    if not record:
        return "There is no result of a real run."
    if record["engine"] != commit:
        return f"The result is from another engine, {record['engine']}."
    if record["files"] != digests(adapter):
        return "The result is from another version of the adapter or of its run."


def judge(kinds, claim, rows):
    """The word for one line, and why it is not more. A row that is absent, or there twice, is no evidence."""
    word, why, cases = claim
    for kind in () if word == UNSUPPORTED else kinds:
        for name in cases.get(kind) or [f"any case of the kind {kind}"]:
            found = [row for row in rows if row["name"] == name]
            if len(found) != 1:
                return UNVERIFIED, f"The run has no single row for: {name}."
            if found[0]["ok"] is not True or not SHAPES[kind](*found[0]["counts"]):
                return UNVERIFIED, f"Failed: {name}, counts {found[0]['counts']}."
    return word, why


def column(adapter, record, commit):
    """One (word, why) for each line of the contract, and the rows that failed."""
    reason = refusal(adapter, record, commit)
    if reason:
        return [(UNVERIFIED, reason)] * len(CONTRACT), []
    rows = record["rows"]
    words = {line: judge(kinds, claim, rows)
             for (line, kinds), claim in zip(CONTRACT.items(), ADAPTERS[adapter]["claims"], strict=True)}
    strays = [row["name"] for row in rows if not row["control"] and row["counts"][2] > row["counts"][0]]
    if strays:
        words[BYPASS] = UNVERIFIED, f"The provider served more than the engine admitted: {', '.join(strays)}."
    return list(words.values()), [row["name"] for row in rows if row["ok"] is not True]


def load(paths):
    records = {}
    for path in paths:
        try:
            record = json.loads(Path(path).read_text())
            known = record["adapter"] in ADAPTERS and {"engine", "provider", "date", "files", "rows"} <= set(record)
        except (OSError, ValueError, KeyError, TypeError):
            known = False
        if not known:
            raise SystemExit(f"Not a result of a finished run: {path}")
        if record["adapter"] in records:
            raise SystemExit("Give one result for each adapter.")
        records[record["adapter"]] = record
    return records


def main(paths):
    try:
        import _rust_authority  # noqa: F401 (It refuses an extension from another build than authorization.py.)
    except ImportError as error:
        raise SystemExit(f"No result counts here. {error}") from None
    commit, records = authorization.BUILD, load(paths)
    if not re.fullmatch("[0-9a-f]{40}", commit):
        records = {}
        print("This tree names no commit, so no result counts. Build from `git archive`.\n")
    columns = {adapter: column(adapter, records.get(adapter), commit) for adapter in ADAPTERS}
    print("| The contract |", " | ".join(at["title"] for at in ADAPTERS.values()), "|\n| --- | --- | --- |")
    for number, line in enumerate(CONTRACT):
        print(f"| {number + 1}. {line} |", " | ".join(words[number][0] for words, _ in columns.values()), "|")
    for adapter, (words, failed) in columns.items():
        print(f"\n{ADAPTERS[adapter]['title']}:\n")
        if refusal(adapter, records.get(adapter), commit):
            print(f"- {words[0][1]} The run: `{ADAPTERS[adapter]['command']}`")
            continue
        record = records[adapter]
        print(f"- Engine `{commit}`. {record['provider']}. Python {record['python']}. {record['date']}.")
        print(f"- `{ADAPTERS[adapter]['command']}`: {len(record['rows'])} rows, {len(failed)} failed.")
        print("- SHA-256:", ", ".join(f"`{name}` `{digest}`" for name, digest in record["files"].items()))
        for number, (word, why) in enumerate(words):
            if why:
                print(f"- Line {number + 1}, {word}: {why}")
        for name in failed:
            print(f"- FAILED: {name}")
    return int(any(failed or any(word == UNVERIFIED for word, _ in words) for words, failed in columns.values()))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
