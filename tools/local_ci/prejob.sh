#!/bin/bash
set -euo pipefail
# Installed by the trusted controller, not from the candidate checkout.
# A failed hook alone does not stop a job: steps with always() or failure() still run. So a false or missing identity
# also kills the runner: every ancestor of this process that belongs to the runner user, top first.
exec /usr/bin/python3 -I - <<'PY'
import json
import os
import signal
import sys


def stop_runner():
    chain, pid = [], os.getppid()
    while pid > 1:
        with open(f"/proc/{pid}/status") as file:
            status = dict(line.split(":", 1) for line in file if ":" in line)
        if int(status["Uid"].split()[1]) != os.geteuid():
            break
        chain.append(pid)
        pid = int(status["PPid"])
    for pid in reversed(chain):
        os.kill(pid, signal.SIGKILL)


with open("/etc/ea-ci-job.json") as file:
    expected = json.load(file)
for key, value in expected.items():
    if os.environ.get(key, "") != value:
        print("Local runner refused job: mismatched " + key, file=sys.stderr, flush=True)
        stop_runner()
        raise SystemExit(1)
print("Local runner verified the approved job identity.")
PY
