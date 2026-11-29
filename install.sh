#!/bin/sh
set -eu
src=$(CDPATH='' cd -- "$(dirname -- "$0")/skills/opentenbase-ops/scripts" && pwd)
exec python3 -B "$src/skill_install.py" "$@"
