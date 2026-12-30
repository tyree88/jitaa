#!/bin/sh
# Build one local package from the current commit: the wheels of the Python package, the Rust extension and the worker's
# SDK, the standalone service and the JavaScript client. Then rehearse it in new environments. Nothing is published.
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

for environment in build rust python other clients; do python3 -m venv "$out/$environment"; done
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
for package in package again; do
  # The same path each time: Rust hashes it into the extension.
  rm -rf "$out/source"
  mkdir "$out/source"
  git archive HEAD | tar -x -C "$out/source"
  for crate in python service; do cargo fetch -q --locked --manifest-path "$out/source/rust/$crate/Cargo.toml"; done
  export CARGO_NET_OFFLINE=true  # The builds, and the second fetch, take the crates from Cargo's cache.
  "$out/build/bin/python" -m pip wheel -q --no-deps --wheel-dir "$out/$package" \
    "$out/source" "$out/source/rust/python" "$out/source/sdk/python"
  # Inside the source, because rustup reads the Rust version from the directory that Cargo runs in.
  (cd "$out/source" && cargo build -q --release --locked --manifest-path rust/service/Cargo.toml)
  cp "$CARGO_TARGET_DIR/release/ephemeral-service" "$out/$package"
  cp "$out/source/sdk/js/client.mjs" "$out/$package"
  cp "$out/source/LICENSE" "$out/source/NOTICE" "$out/$package"
done
diff -r "$out/package" "$out/again"
for wheel in "$out"/package/*.whl; do python3 -m zipfile -e "$wheel" "$out/files"; done
if grep -rlF -e "$HOME" -e "$cargo" -e "$out" "$out/files" "$out/package"; then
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
rust/bin/python -m pip install -q --no-index package/*.whl
rust/bin/python -I source/rust/rehearse.py -v
python/bin/python -m pip install -q --no-index package/ephemeral_agents-*.whl
python/bin/python -I -c "$refused" "No module named '_ephemeral_authorization'"
# One stamped file at a time as another commit builds it, installed with the rest of this build (PFL-198).
for file in src/authorization.py src/_rust_authority.py rust/python/src/lib.rs; do
  rm -rf mixed
  cp -R package mixed
  sed -i.this "s/$commit/0000000000000000000000000000000000000000/" "source/$file"
  case $file in *.py) changed=$out/source ;; *) changed=$out/source/rust/python ;; esac
  build/bin/python -m pip wheel -q --no-deps --wheel-dir mixed "$changed"
  # Newer than the copy that this build kept, or the next build would ship that copy.
  mv "source/$file.this" "source/$file" && touch "source/$file"
  other/bin/python -m pip install -q --no-index --force-reinstall mixed/*.whl
  # Only that file changed: the other two still hold this commit.
  [ $(grep -rlF --include='*.py' --include='*.so' "$commit" other/lib | wc -l) -eq 2 ] ||
    { echo "The build that changed $file does not differ in that file alone." >&2; exit 1; }
  echo "With $file from another build:"
  other/bin/python -I -c "$refused" "another build"
done
# A second pair that works: the same source with another commit in all three files. It is no build of another commit.
for file in src/authorization.py src/_rust_authority.py rust/python/src/lib.rs; do
  sed -i.this "s/$commit/0000000000000000000000000000000000000000/" "source/$file"
done
build/bin/python -m pip wheel -q --no-deps --wheel-dir restamped "$out/source" "$out/source/rust/python"
for file in src/authorization.py src/_rust_authority.py rust/python/src/lib.rs; do mv "source/$file.this" "source/$file" && touch "source/$file"; done
# Go back to an earlier pair, then to Python alone.
other/bin/python -m pip install -q --no-index --force-reinstall package/*.whl
other/bin/python -I source/rust/rehearse.py
other/bin/python -m pip uninstall -q -y ephemeral-authorization-python
other/bin/python -I -c "$refused" "No module named '_ephemeral_authorization'"

# The tests of this commit and the host code that they start, with no product file of the source beside them: no engine,
# no SDK and no service. The JavaScript client there is the packaged one.
unset PYTHONPATH EA_RUST_SERVICE
mkdir -p suite/src suite/sdk/js suite/apps/playground
cp -R source/tests source/examples suite
cp source/src/workers.py source/src/_sqlite_*.py suite/src
cp -R source/apps/playground/test suite/apps/playground/test
cp package/client.mjs suite/sdk/js/client.mjs
# M3 and M7 on the installed extension: `1,0,1,1`, also beside the frozen control `1,1,1,1`, the broken client, and what
# was read, released and published in each commissioned run.
(cd suite
 ../rust/bin/python -B -m unittest discover -s tests -p rust_replay_suite.py -v -k BrokenClientReplay -k t4_ -k t9_
 ../rust/bin/python -B -m unittest discover -s tests -p cutover_rehearsal.py -v -k m7_outcomes -k a_held_read_and
 # The switch from one of the two installed pairs to the other and back, with a stop of the host process between them.
 EA_PREVIOUS="$out/restamped" EA_CANDIDATE="$out/package" \
   ../rust/bin/python -B -m unittest discover -s tests -p installed_switch.py -v)
# Both clients against the packaged service. Their environment has the SDK and no engine that could decide in Python.
clients/bin/python -m pip install -q --no-index package/ephemeral_agents_local-*.whl
clients/bin/python -I -c '
import sys
from importlib.util import find_spec
from ephemeral_agents import host
if not host.__file__.startswith(sys.prefix):
    raise SystemExit("The SDK is not the installed one: " + host.__file__)
for engine in ("authorization", "_rust_authority", "_ephemeral_authorization"):
    if find_spec(engine):
        raise SystemExit("The clients could load an engine: " + engine)
'
clients() {
  environment=$1 && shift
  "$environment/bin/python" -B -m unittest discover -s suite/tests -p rust_client_suite.py "$@"
}
export EA_RUST_SERVICE="$out/package/ephemeral-service"
clients clients -v
# Nothing starts with a part missing or with a part that speaks another version of the protocol.
stops() {
  expected=$1 environment=$2 client=$3
  if said=$(clients "$environment" -k "$client.test_not_cancelled" 2>&1); then
    echo "$client ran. Expected: $expected" >&2
    exit 1
  fi
  case $said in
    *"$expected"*) echo "$client does not start: $expected" ;;
    *) echo "$said" >&2; exit 1 ;;
  esac
}
lost="{'lost': 'Host unavailable'} != {'ready': True}"
js=suite/sdk/js/client.mjs
echo "Without the service, the SDK and the JavaScript client:"
(unset EA_RUST_SERVICE; stops "No such file or directory: '$out/suite/rust/service/" clients ClientTests)
stops "No module named 'ephemeral_agents'" python PythonClientTests
rm $js
stops ERR_MODULE_NOT_FOUND clients JavaScriptClientTests
echo "With clients of another protocol version:"
sed -i.this 's/^VERSION = 1$/VERSION = 2/' other/lib/python*/site-packages/ephemeral_agents/host.py
sed 's/^const VERSION = 1$/const VERSION = 2/' package/client.mjs > $js
stops "$lost" other PythonClientTests
stops "$lost" clients JavaScriptClientTests
cp package/client.mjs $js

(cd source && python3 -V && rustc -V && cargo -V && echo "Node $(node -v)")
grep -h Generator files/*.dist-info/WHEEL
diff -r package again  # No step above changed the package.
find package files -type f | LC_ALL=C sort | xargs shasum -a 256 | tee SHA256SUMS
