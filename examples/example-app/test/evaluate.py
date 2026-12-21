"""Reproduce the local control. Only write counts and the SDK comparison."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parents[1]
REPORT = ROOT / ".scratch/operations/evaluation.json"


def run(*args, cwd=ROOT, stdin=None, **env):
    result = subprocess.run(args, cwd=cwd, input=stdin, encoding="utf8",
                            env={**os.environ, **env}, capture_output=True, timeout=600)
    if result.returncode:
        # No raw browser output, provider payloads or test fixtures in the report.
        print(result.stdout[-1500:], result.stderr[-1500:], file=sys.stderr)
        raise RuntimeError(args[0])
    return result.stdout + result.stderr if args[0] == sys.executable else result.stdout


def python_suite(*extra, **env):
    output = run(sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", *extra, **env)
    return int(re.search(r"Ran (\d+) tests? in .*?\n\nOK\s*$", output).group(1))


def native():
    out = run("cargo", "test", "--release", "--locked", "--offline", "--manifest-path", "rust/Cargo.toml")
    if "decisions_match_python_authority ... ok" not in out:
        raise ValueError("missing parity test")
    return sum(map(int, re.findall(r"test result: ok\. (\d+) passed", out)))


def binding(tmp):
    # Build from the checkout. A preinstalled Python module may be older.
    target = ROOT / "rust/python/target"
    run("cargo", "build", "--release", "--locked", "--offline", "--manifest-path",
        "rust/python/Cargo.toml", "--target-dir", str(target), PYO3_PYTHON=sys.executable)
    ext = ".dylib" if sys.platform == "darwin" else ".so"
    module = target / "release" / ("lib_ephemeral_authorization" + ext)
    (tmp / "_ephemeral_authorization.so").symlink_to(module.resolve(strict=True))
    return python_suite("-p", "rust_binding_suite.py", PYTHONPATH=str(tmp))


def gateway():
    out = run("node", "--test", "--test-reporter=tap", "test/gateway.test.mjs", cwd=APP, PLAY_GATEWAY="")
    if re.findall(r"^ok \d+ - (.*?) # SKIP.*$", out, re.M) != [
            "local agent selects the connected MCP listing from a task and waits for owner fields"]:
        raise ValueError("incomplete gateway suite")
    return int(re.search(r"^# pass (\d+)$", out, re.M).group(1))


def browser(tmp):
    env = dict(EA_EVALUATION_BUILD="1", NEXT_TELEMETRY_DISABLED="1")
    run("npm", "run", "build", cwd=APP, **env)
    dest = tmp / "observations.json"
    run("node_modules/.bin/playwright", "test", "test/baseline.spec.mjs", "--reporter=line",
        cwd=APP, EA_BASELINE_OUTPUT=str(dest), **env)
    return json.loads(dest.read_text())


def comparison():
    text = run(sys.executable, "-B", "rust/bench/report.py",
               stdin=(ROOT / "rust/bench/m4-v1.jsonl").read_text())
    rows = re.findall(r"^\| (\d+) \| (Read p95|Cancel p99|Attempts/s|Peak RSS) \| ([\d.]+) \| .*? \| (pass|miss|inconclusive) \|$", text, re.M)
    if len(rows) != 12:
        raise ValueError("incomplete M4 comparison")
    return [dict(workers=int(w), metric=m, ratio=float(r), outcome=o) for w, m, r, o in rows]


def issues():
    raw = run("gh", "api", "--paginate",
              "repos/tyree88/ephemeral-agents/issues?state=all&per_page=100",
              "--jq", " .[] | select(has(\"pull_request\") | not) | [.number,.state] | @tsv")
    items = [(int(n), state) for n, state in (line.split() for line in raw.splitlines())]
    states = dict(items)
    if len(items) != len(states) or not {1, 125, 201, 216} <= states.keys():
        raise ValueError("incomplete issue inventory")
    return dict(total=len(states), open=sum(v == "open" for v in states.values()),
                rust=states[125], rustIssues=[states[i] for i in range(116, 144)],
                operations=[states[i] for i in range(202, 217)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issues", action="store_true", help="also read public GitHub issue states")
    options = parser.parse_args()
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    revision = run("git", "rev-parse", "HEAD").strip()
    report = dict(revision=revision, dirty=bool(run("git", "status", "--porcelain")), checks={})
    failed = False
    with tempfile.TemporaryDirectory(dir=REPORT.parent) as name:
        tmp = Path(name)
        checks = dict(core=python_suite, rust=native, binding=lambda: binding(tmp), gateway=gateway,
                      comparison=comparison, browser=lambda: browser(tmp))
        if options.issues:
            checks["issues"] = issues
        for key, check in checks.items():
            print("Checking", key, flush=True)
            try:
                value = check()
                if not value:
                    raise ValueError("empty check")
                report["checks"][key] = value
                print(key, value, flush=True)
            except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, AttributeError, KeyError) as exc:
                print(key, "failed", type(exc).__name__, file=sys.stderr)
                report["checks"][key] = None
                failed = True
        report["dirty"] |= bool(run("git", "status", "--porcelain")) or run("git", "rev-parse", "HEAD").strip() != revision
        report["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        path = tmp / "report.json"
        path.write_text(json.dumps(report))
        path.replace(REPORT)
    print("Local evaluation saved. Review /operations?view=evaluation")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
