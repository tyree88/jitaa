"""Count what the compiled host decides in each shared case (#130, PFL-177).

    PYTHONPATH=<directory of the extension>:.:tests python -B tests/rust_coverage.py > table.md

One row per case of the Python reference classes. Each case runs alone on the Rust engine with every Python decision
disabled. A case without a compiled decision is uncovered, never passing. Exits 1 when a case fails or contradicts
the list that names it."""

import platform
import sys
import unittest
from collections import Counter

import _ephemeral_authorization
import rust_binding_suite as suite
from authorization import Authority

KINDS = sorted(suite.DECISIONS)


def rows(reference, native):
    """(case, compiled calls, status, note) for every case of the reference class."""
    for name in unittest.TestLoader().getTestCaseNames(reference):
        if name in native.NOT_SHARED:
            checks = "; ".join(f"`{check}`" for check in native.NOT_SHARED[name])
            yield name, Counter(), "not shared", f"Rust checks: {checks}"
            continue
        seen = suite.run(native, name, getattr(reference, name) if name in native.REFUSED else None)
        calls = Counter(suite.Counted.calls)
        stop = seen.refused and f"stops at `{seen.refused[0]}`" + (
            "" if seen.refused[1] == "PermissionError" else f" ({seen.refused[1]}, not the refusal)")
        if seen.problem:
            problem = f"{type(seen.problem).__name__}: {str(seen.problem)[:80]}"
            yield name, calls, "FAILED", f"{stop}; {problem}" if stop else problem
        elif name in native.REFUSED:
            yield name, calls, "refused until #131" if stop else "WRONG LIST", stop or "Rust refused nothing"
        else:
            yield name, calls, "decided by Rust" if suite.DECISIONS & set(calls) else "uncovered", stop or ""


def listed(calls, kinds):
    return ", ".join(f"{kind} {calls[kind]}" for kind in kinds if calls[kind]) or "none"


def main():
    chosen = type(Authority(set(), lambda: 0.0, engine="rust"))
    host = _ephemeral_authorization.Host
    print(f"Python {platform.python_version()} on {platform.platform()}. `Authority(..., engine=\"rust\")` is "
          f"`{chosen.__module__}.{chosen.__name__}`. Its host is `{host.__module__}.{host.__name__}` from "
          f"`{_ephemeral_authorization.__file__}`.\n")
    print("| Case | Compiled decisions | Other compiled calls | Status | Note |\n| --- | --- | --- | --- | --- |")
    statuses, decisions = Counter(), Counter()
    for reference, native in suite.SHARED:
        for name, calls, status, note in rows(reference, native):
            statuses[native.__name__, status] += 1
            if status == "decided by Rust":
                decisions.update({kind: calls[kind] for kind in KINDS})
            print(f"| `{native.__name__}.{name}` | {listed(calls, KINDS)} | "
                  f"{listed(calls, sorted(set(calls) - suite.DECISIONS))} | {status} | {note} |")
    print("\n| Class | Status | Cases |\n| --- | --- | ---: |")
    for (native, status), cases in sorted(statuses.items()):
        print(f"| `{native}` | {status} | {cases} |")
    print(f"| all | all | {sum(statuses.values())} |")
    print(f"\nCompiled decisions in the cases that Rust decides: {listed(decisions, KINDS)}. "
          f"Total {sum(decisions.values())}.")
    return int(any(status in ("FAILED", "WRONG LIST") for _, status in statuses))


if __name__ == "__main__":
    sys.exit(main())
