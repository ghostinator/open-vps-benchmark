#!/bin/sh
# Apply pending migrations, then (Compose only) enable the least-privilege login roles.
# Tests override PSQL to target a disposable local database.
set -eu
cd "$(dirname "$0")/.."
compose=0
if [ -z "${PSQL:-}" ]; then
  compose=1
  PSQL="${COMPOSE:-docker compose} exec -T db psql -U benchmark -d benchmark"
fi
q() { $PSQL -X -q -v ON_ERROR_STOP=1 "$@"; }

q -c "SET client_min_messages=warning; CREATE TABLE IF NOT EXISTS schema_migrations(version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
# Databases initialised before the runner existed already contain 001.
q -c "INSERT INTO schema_migrations(version) SELECT '001_initial' WHERE to_regclass('public.submissions') IS NOT NULL ON CONFLICT DO NOTHING"

for file in db/migrations/*.sql; do
  version=$(basename "$file" .sql)
  [ "$(q -At -c "SELECT count(*) FROM schema_migrations WHERE version='$version'")" = "0" ] || continue
  echo "Applying $version"
  if [ "$version" = "001_initial" ]; then
    # 001 carries its own BEGIN/COMMIT.
    q < "$file"
    q -c "INSERT INTO schema_migrations(version) VALUES('$version')"
  else
    { cat "$file"; printf "\nINSERT INTO schema_migrations(version) VALUES('%s');\n" "$version"; } | q --single-transaction
  fi
done

if [ "$compose" = 1 ]; then
  env_file=${ENV_FILE:-.env}
  for pair in ovb_api:API_DB_PASSWORD ovb_worker:WORKER_DB_PASSWORD; do
    role=${pair%%:*}
    password=$(sed -n "s/^${pair#*:}=//p" "$env_file")   # read, never execute, the env file
    case $password in *[!A-Za-z0-9]*|REPLACE*) echo "$role password must be random alphanumeric" >&2; exit 1;; esac
    [ ${#password} -ge 24 ] || { echo "$role password must be at least 24 characters" >&2; exit 1; }
    # Via stdin so the password never appears in a process list.
    printf "ALTER ROLE %s LOGIN PASSWORD '%s';\n" "$role" "$password" | q
  done
fi
echo "Database is current."
