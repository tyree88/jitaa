#!/usr/bin/env bash
set -eu
guard="$(dirname "$0")/opengrep-report-guard.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

expect_rejected() {
  if bash "$guard" "$@" >"$tmp/stdout" 2>"$tmp/stderr"; then
    printf '%s\n' 'Expected guard rejection' >&2
    exit 1
  fi
}

expect_rejected "$tmp/missing" 125
grep -Fxq 'OpenGrep process exit: 125' "$tmp/stdout"
grep -q 'report missing' "$tmp/stderr"
: >"$tmp/empty"
expect_rejected "$tmp/empty" 0
expect_rejected "$tmp" 0
printf '%s\n' 'CANARY_DO_NOT_PRINT' >"$tmp/report"
ln -s "$tmp/report" "$tmp/link"
expect_rejected "$tmp/link" 0
for code in '' x -1 00 01 256 999999999999999999999; do
  expect_rejected "$tmp/report" "$code"
done
expect_rejected
bash "$guard" "$tmp/report" 0 >"$tmp/stdout" 2>"$tmp/stderr"
grep -Fxq 'OpenGrep process exit: 0' "$tmp/stdout"
if grep -q 'CANARY_DO_NOT_PRINT' "$tmp/stdout" "$tmp/stderr"; then
  printf '%s\n' 'Report contents leaked' >&2
  exit 1
fi
bash "$guard" "$tmp/report" 1 >"$tmp/stdout" 2>"$tmp/stderr"
grep -Fxq 'OpenGrep process exit: 1' "$tmp/stdout"
printf '%s\n' 'OpenGrep report guard tests passed'
