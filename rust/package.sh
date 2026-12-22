#!/bin/sh
# Build both wheels from the current commit, then rehearse them in new environments. Nothing is published.
set -eu
[ $# = 1 ] || { echo "usage: rust/package.sh NEW_DIRECTORY" >&2; exit 2; }
mkdir "$1"
out=$(cd "$1" && pwd -P)
cd "$(dirname "$0")/.."
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)
# A target directory of its own, so that no earlier build is reused.
CARGO_TARGET_DIR="$out/source/target"
cargo=$(cd "${CARGO_HOME:-$HOME/.cargo}" && pwd -P)
# No path of this machine may ship. The last match wins, so the widest comes first.
CARGO_ENCODED_RUSTFLAGS=$(printf '%s=%s=/home\037%s=%s=/cargo\037%s=%s=/source' \
  --remap-path-prefix "$HOME" --remap-path-prefix "$cargo" --remap-path-prefix "$out/source")
export SOURCE_DATE_EPOCH CARGO_TARGET_DIR CARGO_ENCODED_RUSTFLAGS PIP_DISABLE_PIP_VERSION_CHECK=1

for environment in build rust python other; do python3 -m venv "$out/$environment"; done
for wheels in wheels again; do
  # The same path each time: Rust hashes it into the extension.
  rm -rf "$out/source"
  mkdir "$out/source"
  git archive HEAD | tar -x -C "$out/source"
  "$out/build/bin/python" -m pip wheel -q --no-deps --wheel-dir "$out/$wheels" "$out/source" "$out/source/rust/python"
done
diff -r "$out/wheels" "$out/again"
for wheel in "$out"/wheels/*.whl; do python3 -m zipfile -e "$wheel" "$out/files"; done
if grep -rlF -e "$HOME" -e "$cargo" -e "$out" "$out/files"; then
  echo "These built files hold a path of this machine." >&2
  exit 1
fi

# The Python package as another commit builds it.
mv "$out/source/_rust_authority.py" "$out/this"
sed "s/$(git rev-parse HEAD)/0000000000000000000000000000000000000000/" "$out/this" > "$out/source/_rust_authority.py"
"$out/build/bin/python" -m pip wheel -q --no-deps --wheel-dir "$out/another" "$out/source"

cd "$out"
refused='
import sys
from authorization import Authority
Authority(set(), lambda: 0)
try:
    Authority(set(), lambda: 0, engine="rust")
except ImportError as error:
    if sys.argv[1] not in str(error):
        raise
    print("A Rust host does not start:", error)
else:
    raise SystemExit("A Rust host started. Expected: " + sys.argv[1])
'
rust/bin/python -m pip install -q --no-index wheels/*.whl
rust/bin/python -I source/rust/rehearse.py -v
python/bin/python -m pip install -q --no-index wheels/ephemeral_agents-*.whl
python/bin/python -I -c "$refused" "No module named '_ephemeral_authorization'"
other/bin/python -m pip install -q --no-index another/*.whl wheels/ephemeral_authorization_python-*.whl
other/bin/python -I -c "$refused" "another build"
# Go back to an earlier pair, then to Python alone.
other/bin/python -m pip install -q --no-index --force-reinstall wheels/*.whl
other/bin/python -I source/rust/rehearse.py
other/bin/python -m pip uninstall -q -y ephemeral-authorization-python
other/bin/python -I -c "$refused" "No module named '_ephemeral_authorization'"

(cd source && python3 -V && rustc -V && cargo -V)
grep -h Generator files/*.dist-info/WHEEL
find wheels files -type f | LC_ALL=C sort | xargs shasum -a 256 | tee SHA256SUMS
