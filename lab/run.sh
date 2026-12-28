#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
engine=${EPHEMERAL_ENGINE-python}
image=$(docker build -q --target "$engine" -f lab/Dockerfile rust)
exec docker run --rm --init --network none --read-only --tmpfs /tmp:mode=1777,size=128m -e EPHEMERAL_ENGINE="$engine" -e EA_HOST \
  -v "$PWD/src:/app/src:ro" -v "$PWD/lab:/app/lab:ro" -v "$PWD/tests:/app/tests:ro" \
  -v "$PWD/examples/delegation:/app/examples/delegation:ro" "$image" "$@"
