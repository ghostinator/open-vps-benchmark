#!/bin/sh
# Build the pinned tool image, run the real client in it and validate its output with the server schema.
# Needs Docker, and PYTHON with requirements.txt installed. Takes about 8 minutes (tinymembench).
set -eu
cd "$(dirname "$0")/../.."
# Separate build context: the root .dockerignore deliberately excludes client/ from the server image.
context=$(mktemp -d "$PWD/.smoke.XXXXXX")
trap 'rm -rf "$context"; docker rmi -f ovb-toolcheck >/dev/null 2>&1 || true' EXIT
cp tests/tools/Dockerfile "$context/"
mkdir "$context/client"
cp client/*.py "$context/client/"
docker build -t ovb-toolcheck "$context" > "$context/build.log" 2>&1 || { tail -30 "$context/build.log" >&2; exit 1; }
# tmpfs scratch: parser/command check only (PostgreSQL needs 2 GiB "free"), not a storage measurement. Requires Linux >= 6.6 for O_DIRECT.
docker run --rm -i --tmpfs /scratch:rw,size=3000m,mode=1777 ovb-toolcheck python - < tests/tools/check.py > "$context/result.json"
# The same server tests as root, which drops to `nobody` for nginx, PostgreSQL and Redis (the run above is an ordinary user).
docker run --rm -i --user 0 --tmpfs /scratch:rw,size=3000m,mode=1777 ovb-toolcheck python - < tests/tools/servers.py
"${PYTHON:-python3}" -m tests.tools.validate < "$context/result.json"
