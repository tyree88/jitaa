#!/bin/sh
# Build both wheels from the current commit, then rehearse them in new environments. Nothing is published.
set -eu
[ $# = 1 ] || { echo "usage: rust/package.sh NEW_DIRECTORY" >&2; exit 2; }
mkdir "$1"
out=$(cd "$1" && pwd)
cd "$(dirname "$0")/.."
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)
# A target directory of its own, so that no earlier build is reused.
CARGO_TARGET_DIR="$out/source/target"
export SOURCE_DATE_EPOCH CARGO_TARGET_DIR PIP_DISABLE_PIP_VERSION_CHECK=1

python3 -m venv "$out/build"
for wheels in wheels again; do
  # The same path each time: Rust and the wheel's bill of materials both record it.
  rm -rf "$out/source"
  mkdir "$out/source"
  git archive HEAD | tar -x -C "$out/source"
  "$out/build/bin/python" -m pip wheel -q --no-deps --wheel-dir "$out/$wheels" "$out/source" "$out/source/rust/python"
done
diff -r "$out/wheels" "$out/again"

python3 -m venv "$out/rust"
python3 -m venv "$out/python"
"$out/rust/bin/python" -m pip install -q --no-index "$out"/wheels/*.whl
"$out/python/bin/python" -m pip install -q --no-index "$out"/wheels/ephemeral_agents-*.whl
cp rust/rehearse.py "$out/rehearse.py"
cd "$out"
rust/bin/python -I rehearse.py -v
python/bin/python -I -c '
from authorization import Authority
Authority(set(), lambda: 0)
try:
    Authority(set(), lambda: 0, engine="rust")
except ImportError:
    print("Without the extension, a Rust host does not start.")
else:
    raise SystemExit("A Rust host started without its extension.")
'
cd wheels
shasum -a 256 ./*.whl
