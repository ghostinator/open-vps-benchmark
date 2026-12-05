#!/bin/sh
# Retention: expire unverified requests, wipe stored addresses, drop old rate-limit and audit rows. Run daily.
set -eu
cd "$(dirname "$0")/.."
${COMPOSE:-docker compose} exec -T db psql -v ON_ERROR_STOP=1 -U benchmark -d benchmark -qAt -c 'SELECT ovb_purge()'
