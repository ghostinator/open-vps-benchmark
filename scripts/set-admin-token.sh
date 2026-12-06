#!/bin/sh
# Stores the SHA-256 of an admin token you generated, so the API can check it. The token itself never reaches the server.
#   python3 -c "import secrets,hashlib;t=secrets.token_urlsafe(32);print('token:',t);print('hash: ',hashlib.sha256(t.encode()).hexdigest())"
#   sh scripts/set-admin-token.sh <the hash>            (run in the checkout on the server; repeat to rotate)
# Remove admin access with:  docker compose exec -T db psql -U benchmark -d benchmark -c 'DELETE FROM admin_credentials'
set -eu
cd "$(dirname "$0")/.."
hash=${1:-}
case $hash in *[!0-9a-f]*|'') echo 'Give the 64-character lowercase hex SHA-256 of your token.' >&2; exit 1;; esac
[ ${#hash} -eq 64 ] || { echo 'Give the 64-character lowercase hex SHA-256 of your token.' >&2; exit 1; }
${PSQL:-docker compose exec -T db psql -U benchmark -d benchmark} -X -q -v ON_ERROR_STOP=1 -c "SELECT ovb_admin_set_token('$hash')" >/dev/null
echo 'Admin token stored. Sign in at /#/admin.'
