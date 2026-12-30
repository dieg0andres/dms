#!/bin/bash
# Run only at the end of a verified development release from the VPS checkout.
set -euo pipefail
if [[ $# -lt 2 || ! $1 =~ ^[a-f0-9]{40}$ ]]; then
    echo "Expected the verified SHA and this run's snapshot records." >&2
    exit 2
fi
sha=$1
shift
test "$(git branch --show-current)" = master
test "$(git rev-parse HEAD)" = "$sha"
test "$(git rev-parse github/master)" = "$sha"
changes=$(git status --porcelain --untracked-files=all)
test -z "$changes"
./ops/manage migrate --check
./ops/verify-webapp
printf '%s\n' "$@" | ./ops/manage shell -v 0 -c '
import sys
from runpy import run_path
run_path(".agents/skills/deploy-dms/scripts/sqlite_snapshot.py")["cleanup_verified_release"](sys.stdin)'
