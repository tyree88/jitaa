#!/bin/sh
# Build the wheels of jitaa and jitaa-client from the current commit, and try each in a new environment. Publishes nothing.
set -eu
[ $# = 1 ] || { echo "usage: tools/build_python.sh NEW_DIRECTORY" >&2; exit 2; }
mkdir "$1"
out=$(cd "$1" && pwd -P)
cd "$(dirname "$0")/.."
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)
export SOURCE_DATE_EPOCH PIP_DISABLE_PIP_VERSION_CHECK=1
commit=$(git rev-parse HEAD)
# An archive, not the checkout: it writes the commit into the library, which a matching Rust engine compares (PFL-198).
mkdir "$out/source"
git archive HEAD | tar -x -C "$out/source"
for environment in build library client; do python3 -m venv "$out/$environment"; done
"$out/build/bin/python" -m pip install -q twine==7.0.0
"$out/build/bin/python" -m pip wheel -q --no-deps --wheel-dir "$out/dist" "$out/source" "$out/source/sdk/python"
"$out/build/bin/python" -m twine check --strict "$out"/dist/*.whl

cd "$out"
library/bin/python -m pip install -q --no-index dist/jitaa-*.whl
# The example of the PyPI page, as the wheel carries it. -I keeps the checkout out of the import path.
library/bin/python -I - "$commit" <<'PY' > example.txt
import sys
from importlib.metadata import metadata
from jitaa import authorization
assert authorization.BUILD == sys.argv[1], authorization.BUILD
exec(metadata("jitaa").get_payload().split("```python\n")[1].split("```")[0])
PY
diff - example.txt <<'EXPECTED'
{'status': 'packed'}
{'error': 'Access ended. Do not retry.'}
{'status': 'packed'}
EXPECTED
client/bin/python -m pip install -q --no-index dist/jitaa_client-*.whl
client/bin/python -I -c 'from jitaa_client import Agent, ToolFailed; from jitaa_client.host import Worker'
cd dist && shasum -a 256 *.whl
