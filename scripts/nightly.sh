#!/bin/sh
# Daily host job: retention purge, then a rotated local backup (keeps KEEP, default 7).
set -eu
cd "$(dirname "$0")/.."
dir=${BACKUP_DIR:-/var/backups/open-vps-benchmark}
umask 077
mkdir -p "$dir"
sh scripts/purge.sh >/dev/null
out="$dir/benchmark-$(date -u +%Y%m%dT%H%M%SZ).dump"
sh scripts/backup.sh "$out.part" >/dev/null || { rm -f "$out.part"; exit 1; }
mv "$out.part" "$out"
ls -1t "$dir"/benchmark-*.dump | tail -n +$((${KEEP:-7} + 1)) | xargs -r rm --
echo "$out"
# Off-machine copy when configured. A failure fails the job; the local dump is already in place.
[ -z "${BACKUP_REMOTE:-}" ] || sh scripts/offsite.sh "$out"
