#!/bin/bash
# Each integration command runs one Python 3.12 unittest suite. unittest can
# exit successfully with "OK (skipped=...)" even when no cases actually ran.
set -euo pipefail
"$@" 2>&1 | awk '
    { print }
    /^Ran [0-9]+ tests? in / { summaries++; count = $2 }
    /^OK/ { results++; passed = ($0 == "OK") }
    END {
        if (summaries != 1 || count < 1 || results != 1 || !passed) {
            print "Expected one nonempty unittest suite with no skips."
            exit 1
        }
    }
'
