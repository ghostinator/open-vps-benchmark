#!/bin/sh
# Full test run against a throwaway, socket-only PostgreSQL cluster that is removed afterwards.
# Needs PostgreSQL server binaries (PG_BIN) and a Python with requirements-dev.txt installed (PYTHON).
set -eu
cd "$(dirname "$0")/.."
PG_BIN=${PG_BIN:-$(pg_config --bindir)}
PYTHON=${PYTHON:-python3}
dir=$(mktemp -d /tmp/ovbpg.XXXXXX)   # short path: Unix socket names are length limited
trap '"$PG_BIN/pg_ctl" -D "$dir/data" -m immediate stop >/dev/null 2>&1 || true; rm -rf "$dir"' EXIT
"$PG_BIN/initdb" -D "$dir/data" -U benchmark --auth=trust -E UTF8 --no-locale >/dev/null
"$PG_BIN/pg_ctl" -D "$dir/data" -o "-c listen_addresses='' -k $dir" -l "$dir/log" -w start >/dev/null
PATH="$PG_BIN:$PATH" PGHOST="$dir" PGUSER=benchmark OVB_TEST_DISPOSABLE_PG=1 "$PYTHON" -m unittest discover -s tests -t . "$@"
