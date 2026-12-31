#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
export PYTHONPATH="$PWD/src:$PWD:$PWD/examples/postgres:$PWD/tests"
python3 examples/postgres/test_postgres.py
exec python3 examples/postgres/test_cancel.py
