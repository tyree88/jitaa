#!/bin/sh
# Build both wheels from the current commit, then rehearse them in new environments. Nothing is published.
set -eu
[ $# = 1 ] || { echo "usage: rust/package.sh NEW_DIRECTORY" >&2; exit 2; }
mkdir "$1"
out=$(cd "$1" && pwd -P)
cd "$(dirname "$0")/.."
commit=$(git rev-parse HEAD)
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)
# A target directory of its own, so that no earlier build is reused.
CARGO_TARGET_DIR="$out/source/target"
cargo=$(cd "${CARGO_HOME:-$HOME/.cargo}" && pwd -P)
# No path of this machine may ship. The last match wins, so the widest comes first.
CARGO_ENCODED_RUSTFLAGS=$(printf '%s=%s=/home\037%s=%s=/cargo\037%s=%s=/source' \
  --remap-path-prefix "$HOME" --remap-path-prefix "$cargo" --remap-path-prefix "$out/source")
export SOURCE_DATE_EPOCH CARGO_TARGET_DIR CARGO_ENCODED_RUSTFLAGS PIP_DISABLE_PIP_VERSION_CHECK=1

for environment in build rust python other; do python3 -m venv "$out/$environment"; done
# The only step that needs a package index: the build tools that both pyproject.toml files pin. Every build below
# takes them from this folder.
tools=$(git show HEAD:pyproject.toml HEAD:rust/python/pyproject.toml |
  sed -n 's/^requires = \[\(.*\)\]$/\1/p' | tr -d '",')
# $tools is not quoted: one word for each tool.
"$out/build/bin/python" -m pip download -q --no-deps --dest "$out/tools" $tools || {
  echo "The build tools are missing:" $tools >&2
  echo "pip takes them from PyPI. With no network: PIP_NO_INDEX=1 PIP_FIND_LINKS=FOLDER_WITH_THEIR_WHEELS" >&2
  exit 1
}
export PIP_NO_INDEX=1 PIP_FIND_LINKS="$out/tools"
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

cd "$out"
# No class starts on Rust. The Python engine of each one still does.
refused='
import sys
from authorization import Authority, Conversations, Declassifier
for start in (lambda **rust: Authority(set(), lambda: 0, **rust),
              lambda **rust: Conversations(set(), lambda: 0, str, **rust),
              lambda **rust: Declassifier(set(), lambda: 0, str, **rust)):
    name = type(start()).__name__
    try:
        start(engine="rust")
    except ImportError as error:
        if sys.argv[1] not in str(error):
            raise
        print(name, "does not start on Rust:", error)
    else:
        raise SystemExit(name + " started on Rust. Expected: " + sys.argv[1])
'
rust/bin/python -m pip install -q --no-index wheels/*.whl
rust/bin/python -I source/rust/rehearse.py -v
python/bin/python -m pip install -q --no-index wheels/ephemeral_agents-*.whl
python/bin/python -I -c "$refused" "No module named '_ephemeral_authorization'"
# One stamped file at a time as another commit builds it, installed with the rest of this build (PFL-198).
for file in authorization.py _rust_authority.py rust/python/src/lib.rs; do
  rm -rf mixed
  cp -R wheels mixed
  sed -i.this "s/$commit/0000000000000000000000000000000000000000/" "source/$file"
  case $file in *.py) package=$out/source ;; *) package=$out/source/rust/python ;; esac
  build/bin/python -m pip wheel -q --no-deps --wheel-dir mixed "$package"
  # Newer than the copy that this build kept, or the next build would ship that copy.
  mv "source/$file.this" "source/$file" && touch "source/$file"
  other/bin/python -m pip install -q --no-index --force-reinstall mixed/*.whl
  # Only that file changed: the other two still hold this commit.
  [ $(grep -rlF --include='*.py' --include='*.so' "$commit" other/lib | wc -l) -eq 2 ] ||
    { echo "The build that changed $file does not differ in that file alone." >&2; exit 1; }
  echo "With $file from another build:"
  other/bin/python -I -c "$refused" "another build"
done
# Go back to an earlier pair, then to Python alone.
other/bin/python -m pip install -q --no-index --force-reinstall wheels/*.whl
other/bin/python -I source/rust/rehearse.py
other/bin/python -m pip uninstall -q -y ephemeral-authorization-python
other/bin/python -I -c "$refused" "No module named '_ephemeral_authorization'"

(cd source && python3 -V && rustc -V && cargo -V)
grep -h Generator files/*.dist-info/WHEEL
find wheels files -type f | LC_ALL=C sort | xargs shasum -a 256 | tee SHA256SUMS
