#!/bin/sh
# Docker Compose smoke test in an isolated, throwaway project. Binds loopback ports only and removes
# its containers, volumes and image tags afterwards. Does not read or write ./.env or ./secrets.
set -eu
cd "$(dirname "$0")/.."
PYTHON=${PYTHON:-python3}
export COMPOSE="${COMPOSE:-docker compose}"   # e.g. COMPOSE=docker-compose
tmp=$(mktemp -d "$PWD/.smoke.XXXXXX")   # inside the repo so VM engines can mount it
export COMPOSE_PROJECT_NAME=ovbsmoke COMPOSE_ENV_FILES="$tmp/env" ENV_FILE="$tmp/env" DB_PASSWORD_FILE="$tmp/db_password"
export API_PORT=${API_PORT:-18000} PROXY_PORT=${PROXY_PORT:-18080}
openssl rand -hex 24 > "$tmp/db_password"
printf 'API_DB_PASSWORD=%s\nWORKER_DB_PASSWORD=%s\n' "$(openssl rand -hex 24)" "$(openssl rand -hex 24)" > "$tmp/env"
trap '$COMPOSE --profile proxy --profile email --profile tunnel down -v --rmi local >/dev/null 2>&1 || true; rm -rf "$tmp"' EXIT
fail() { echo "SMOKE FAIL: $*" >&2; $COMPOSE logs --tail 30 >&2; exit 1; }

$COMPOSE --profile email build -q
$COMPOSE up -d --wait db
sh scripts/init-db.sh
sh scripts/init-db.sh
$COMPOSE --profile proxy up -d api proxy
base="http://127.0.0.1:$PROXY_PORT"
n=0; until curl -fsS "$base/readyz" >/dev/null 2>&1; do n=$((n+1)); [ $n -lt 60 ] || fail "not ready"; sleep 1; done
echo "ok ready through proxy"
curl -fsS "$base/" | grep -q 'Open VPS Benchmark' || fail "web page"

"$PYTHON" -c "import json; from tests.sample import result; json.dump(result(), open('$tmp/r.json','w'))"
"$PYTHON" client/manage.py upload "$tmp/r.json" --server "$base" --consent-upload >/dev/null || fail upload
creds="$tmp/r.json.credentials.json"
"$PYTHON" client/manage.py publish --credentials "$creds" --consent-publication >/dev/null || fail publish
curl -fsS "$base/api/v1/leaderboard?metric=cpu_openssl_aes256gcm.bytes_per_second&profile=quick" | grep -q '"rank":1' || fail leaderboard
echo "ok upload, publish, leaderboard (ovb_api password login)"

# The application login must not reach tables, even with its real password.
$COMPOSE exec -T api python -c "
import os, psycopg
try:
    psycopg.connect(os.environ['DATABASE_URL']).execute('SELECT * FROM submissions')
except psycopg.errors.InsufficientPrivilege:
    raise SystemExit(0)
raise SystemExit(1)" || fail "api role can read tables"
echo "ok table access denied to application login"

sh scripts/backup.sh "$tmp/backup.dump" >/dev/null
$COMPOSE exec -T db createdb -U benchmark restore_drill
$COMPOSE exec -T db pg_restore -U benchmark -d restore_drill --exit-on-error < "$tmp/backup.dump"
[ "$($COMPOSE exec -T db psql -U benchmark -d restore_drill -qAt -c 'SELECT count(*) FROM public_results')" = 1 ] || fail restore
echo "ok backup and restore drill"

"$PYTHON" client/manage.py delete --credentials "$creds" --yes >/dev/null || fail delete
sh scripts/purge.sh >/dev/null || fail purge
code=0; $COMPOSE --profile email run --rm worker python -m api.worker --once >/dev/null 2>&1 || code=$?
[ "$code" = 2 ] || fail "worker should refuse to run while e-mail is disabled (exit $code)"
echo "ok delete, purge, worker refuses while disabled"

codes=$(for i in $(seq 1 30); do curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'Content-Type: application/json' -H "X-Forwarded-For: 10.0.0.$i" -H "CF-Connecting-IP: 10.1.0.$i" -d '{}' "$base/api/v1/submissions"; done | sort | uniq -c | tr '\n' ' ')
case $codes in *429*) echo "ok write rate limit despite spoofed address headers ($codes)";; *) fail "no 429: $codes";; esac
# From the tunnel connector's address, and only there, nginx takes the visitor address from Cloudflare's header.
docker run --rm --network "${COMPOSE_PROJECT_NAME}_tunnel" --ip 172.30.58.10 "$($COMPOSE images -q api)" python -c "
import urllib.request
urllib.request.urlopen(urllib.request.Request('http://proxy:8080/readyz', headers={'CF-Connecting-IP': '203.0.113.9'}))" || fail "tunnel network"
$COMPOSE logs proxy | grep -q '203\.0\.113\.9 - ' || fail "visitor address from the tunnel was not used"
$COMPOSE logs proxy | grep -q '10\.1\.0\.' && fail "spoofed CF-Connecting-IP was believed"
echo "ok visitor address taken from the tunnel connector only"
head -c 400000 /dev/zero | curl -s -o /dev/null -w '%{http_code}' -H 'Transfer-Encoding: chunked' --data-binary @- "http://127.0.0.1:$API_PORT/api/v1/submissions" | grep -q 413 || fail "body limit"
echo "ok body limit"
echo "SMOKE PASSED"
