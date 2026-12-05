#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
docker compose exec -T db psql -v ON_ERROR_STOP=1 -U benchmark -d benchmark < db/migrations/001_initial.sql
