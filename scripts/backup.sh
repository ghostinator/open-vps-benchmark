#!/bin/sh
# Logical backup. Contains private results: store encrypted and expire it (see deploy/README.md).
set -eu
cd "$(dirname "$0")/.."
umask 077
out=${1:-backups/benchmark-$(date -u +%Y%m%dT%H%M%SZ).dump}
mkdir -p "$(dirname "$out")"
${COMPOSE:-docker compose} exec -T db pg_dump -U benchmark -d benchmark -Fc > "$out"
echo "$out"
