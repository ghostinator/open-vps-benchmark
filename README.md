# Open VPS Benchmark: Phase 1 engineering foundation

This is a **prototype**, not a production-ready benchmark or leaderboard. Native CPU/memory tests are exploratory and must not be compared to Geekbench/STREAM results.

## Local usage

```bash
python3 client/benchmark.py --accept-impact --profile quick --output result.json
python3 client/benchmark.py --accept-impact --profile standard --disk-dir /safe/scratch --output disk.json
python3 client/benchmark.py --accept-impact --network-host your-authorized-iperf-server --output net.json
```

Disk requires an installed `fio`, at least 1 GiB free, and explicitly selected scratch directory. Network requires installed `iperf3` and a user-authorized endpoint. No uploads or email are performed by the client. No packages are installed. Do not run on critical production servers without maintenance approval.

Optional YABS integration requires a separately obtained, inspected local script and its expected SHA256. Current adapter only gathers system info (`-f -i -g -n`) and does not run external YABS tests. It does not provide a complete sandbox: reviewed scripts can still run arbitrary commands. For untrusted scripts, use an isolated VM.

## Postal

Server-side adapter `client/postal.py` is prepared for `https://app.ghosties.email/api/v1/send/message`, but is not wired to a public endpoint or invoked by benchmarks. Set `POSTAL_BASE_URL=https://app.ghosties.email`, `POSTAL_API_KEY` and `POSTAL_FROM` in a secret store, never the browser or CLI. Before production, implement consent checks, verified recipient flow, encrypted address storage, send-job reconciliation, webhook handling, and rate limits. Do not blindly retry ambiguous timeouts.

## Schema

`db/migrations/001_initial.sql` is a first-pass PostgreSQL migration. Application authorization, RLS/DB grants, consent transaction enforcement, and public-field allowlisting must be completed before exposing the API. Migration is not applied to any database.

## Tests

`python3 -m unittest discover -s tests -v`

## Backend deployment starter (not public-launch ready)

```bash
cp .env.example .env
mkdir -p secrets
# Generate a strong password and place the identical value in .env DB_PASSWORD and secrets/db_password.
chmod 600 .env secrets/db_password
docker compose up -d --build
./scripts/init-db.sh
curl http://127.0.0.1:8000/healthz
curl http://127.0.0.1:8000/readyz
```

Do **not** expose port 8000 publicly yet. See `docs/SECURITY.md` and `docs/ROADMAP.md` for blocking release gates. The initial SQL migration must be validated on a disposable PostgreSQL instance before use on a persistent database. Use a reverse proxy with HTTPS and request limits once security gates pass. `client/standard.py` contains opt-in sysbench/OpenSSL/fio/iperf3 modules; integration into CLI profiles and comparable metrics is pending. `CLAUDE.md` and `AGENTS.md` define the next development mission.
