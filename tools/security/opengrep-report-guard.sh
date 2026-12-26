#!/usr/bin/env bash
set -eu

if [ "$#" -ne 2 ]; then
  printf '%s\n' 'Expected report path and process exit code' >&2
  exit 2
fi
case "$2" in
  0|[1-9]|[1-9][0-9]|[12][0-9][0-9]) ;;
  *) printf '%s\n' 'Invalid process exit code' >&2; exit 2 ;;
esac
if [ "$2" -gt 255 ]; then
  printf '%s\n' 'Invalid process exit code' >&2
  exit 2
fi
printf 'OpenGrep process exit: %s\n' "$2"
if [ ! -f "$1" ] || [ -L "$1" ] || [ ! -s "$1" ]; then
  printf '%s\n' 'OpenGrep report missing, empty or not a regular file; raw log withheld' >&2
  exit 1
fi
