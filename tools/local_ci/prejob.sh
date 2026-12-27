#!/bin/bash
set -euo pipefail
# Installed by the trusted controller, not from the candidate checkout.
# A false or missing identity fails the GitHub job before its steps run.
exec /usr/bin/python3 -I - <<'PY'
import json
import os
with open("/etc/ea-ci-job.json") as file:
    expected = json.load(file)
for key, value in expected.items():
    if os.environ.get(key, "") != value:
        raise SystemExit("Local runner refused job: mismatched " + key)
print("Local runner verified the approved job identity.")
PY
