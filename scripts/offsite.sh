#!/bin/sh
# Encrypt a database dump, and .env, to the operator's age public key and copy both off this machine with rclone.
# Usage: offsite.sh DUMP, with BACKUP_REMOTE (remote:folder) and BACKUP_AGE_RECIPIENT set. The private key must
# never be on this machine.
set -eu
dump=$1
case $dump in /*) ;; *) dump=$PWD/$dump ;; esac
cd "$(dirname "$0")/.."
: "${BACKUP_REMOTE:?}" "${BACKUP_AGE_RECIPIENT:?}"
# A dedicated folder only: expiry deletes files there, so never the root of a drive or filesystem.
[ -n "$(printf %s "${BACKUP_REMOTE#*:}" | tr -d '/.')" ] || { echo 'BACKUP_REMOTE must name a folder, such as remote:vps-backups' >&2; exit 1; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
name=ovb-$(basename "$dump" .dump)
age -r "$BACKUP_AGE_RECIPIENT" -o "$tmp/$name.dump.age" "$dump"
# Without the keys in .env a restored database cannot read stored addresses or honour unsubscribes.
[ ! -f "${ENV_FILE:-.env}" ] || age -r "$BACKUP_AGE_RECIPIENT" -o "$tmp/$name.env.age" "${ENV_FILE:-.env}"
rclone copy "$tmp" "$BACKUP_REMOTE"
# Not 'sync': an emptied local folder must never empty the remote one.
rclone delete --max-depth 1 --min-age "${BACKUP_REMOTE_DAYS:-35}d" --include 'ovb-*.age' "$BACKUP_REMOTE"
