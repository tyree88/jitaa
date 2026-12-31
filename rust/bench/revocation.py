"""Revocation latency on both engines in one run: the M4 cancellation workload, interleaved, with the machine's load.

Each trial is `protected.measure(engine, lanes, True)` in a fresh process. Every read goes from a client process
through the tool to the host. Its provider asks the owner to cancel and waits for the confirmed close, so nothing is
delivered. Pairs alternate which engine runs first, as M4 did, so load hits both alike.

    python -B rust/bench/revocation.py            # 1, 10 and 100 workers, as M4
    python -B rust/bench/revocation.py 1 10
    python -B rust/bench/revocation.py --table < rust/bench/m6-revocation-loaded.jsonl
"""
from fractions import Fraction
import json
import os
from statistics import median
import subprocess
import sys

from report import assess
from run import LOADS, PAIRS, ROOT
from workload import SAMPLES, require


def trial(engine, lanes):
    sys.path[:0] = [str(ROOT / "src"), str(ROOT), str(ROOT / "tests")]
    import protected
    row = protected.measure(engine, lanes, True)
    counts = tuple(row[k] for k in ("attempts", "errors", "reads", "delivered", "early", "withheld"))
    require(counts == (SAMPLES, 0, SAMPLES, 0, 0, SAMPLES), "a cancelled read was delivered or lost")
    require(row["native_calls"] == (2 * SAMPLES if engine == "rust" else 0), "wrong engine decided")
    return row


def table(rows):
    print("\n| Workers | Engine | Closes | Close µs p50 / p95 / p99 | Whole attempt µs p50 / p95 / p99 | Load, 1 min |")
    print("| ---: | --- | ---: | ---: | ---: | ---: |")
    groups = {}
    for row in rows:
        groups.setdefault((row["lanes"], row["engine"]), []).append(row)
    for (lanes, engine), trials in groups.items():
        def trio(field):
            return " / ".join(f"{median(t[field][i] for t in trials) / 1000:,.1f}" for i in range(3))
        loads = [load for t in trials for load in t["load"]]
        print(f"| {lanes} | {engine} | {len(trials) * SAMPLES:,} | {trio('cancel_ns')} | {trio('all_ns')} | "
              f"{min(loads):.1f}–{max(loads):.1f} |")
    print("\n| Workers | Close | Rust ÷ Python, median of pairs | Range | Pairs over 1.10 | M4 budget |")
    print("| ---: | --- | ---: | ---: | --- | --- |")
    for lanes in dict.fromkeys(lanes for lanes, _ in groups):
        for i, name in enumerate(("p50", "p95", "p99")):
            ratios = [Fraction(rust["cancel_ns"][i], python["cancel_ns"][i]) for python, rust in
                      zip(groups[lanes, "python"], groups[lanes, "rust"], strict=True)]
            status, misses = assess(ratios, Fraction("1.10"))
            print(f"| {lanes} | {name} | {float(median(ratios)):.4f} | {float(min(ratios)):.4f}–"
                  f"{float(max(ratios)):.4f} | {', '.join(map(str, misses)) or '—'} | "
                  f"{status if name == 'p99' else 'not budgeted'} |")


def main():
    if sys.argv[1:2] == ["--trial"]:
        print(json.dumps(trial(sys.argv[2], int(sys.argv[3])), separators=(",", ":")))
        return
    if sys.argv[1:2] == ["--table"]:
        return table([json.loads(line) for line in sys.stdin if line.startswith("{")])
    rows = []
    for lanes in map(int, sys.argv[1:] or LOADS):
        for pair in PAIRS:
            for engine in ("python", "rust") if pair % 2 else ("rust", "python"):
                before = os.getloadavg()[0]
                out = subprocess.run([sys.executable, "-B", __file__, "--trial", engine, str(lanes)],
                                     check=True, capture_output=True, text=True).stdout
                rows.append(dict(json.loads(out), lanes=lanes, pair=pair, engine=engine,
                                 load=[before, os.getloadavg()[0]]))
                print(json.dumps(rows[-1], separators=(",", ":")), flush=True)
    table(rows)


if __name__ == "__main__":
    main()
