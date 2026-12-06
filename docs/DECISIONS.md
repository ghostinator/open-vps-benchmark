# Architecture decisions

## Foundation
- Python FastAPI + PostgreSQL + Docker Compose for simple self-hosting; alternative Node stack deferred.
- Bearer management capabilities for anonymous submissions; optional accounts later.
- No direct email sends from benchmark client. Postal integration remains backend-only.
- Conservative public sanitizer; no raw YABS output in public results.
- Local-only benchmark is default; uploads and publication require separate opt-in.

## Secure platform (0.4.0)

| Decision | Why | Alternatives not taken |
|---|---|---|
| Audited `SECURITY DEFINER` functions; login roles have no table rights | Capability tokens are checked next to the data; small auditable surface | Row-level security (needs per-request session variables, easy to bypass by mistake); trusting the application role |
| `search_path = pg_catalog, public, pg_temp`, PUBLIC execute and TEMP revoked | Prevents object shadowing in definer functions | |
| Plain SQL migrations applied by `scripts/init-db.sh`, tracked in `schema_migrations` | One small script; works inside the database container | Alembic or Flyway (new dependency and toolchain) |
| Consent ordered by identity column | `now()` ties within a transaction and the old tiebreak was a random UUID | Timestamps |
| 002 deletes orphaned runs and withdraws old publications | Both may hold data users believed removed or never meant to publish | Re-sanitising old JSON in SQL |
| Delete removes the run (cascade) | The result lives there | Soft delete |
| One typed result model (schema 0.3.0) drives validation, publication and ranking; 0.2.0 uploads rejected | The old shape carried untyped fio output and hosts; no server had been deployed | Accepting both shapes |
| Separate publication id; uniform 404 | Public pages never reveal the id used for management; no existence oracle | |
| Optional client-generated token for idempotent upload | A lost response neither duplicates nor orphans a result; the unique hash does the work | Idempotency-key table |
| No composite score; per-metric ranking; submitter-chosen network endpoints never ranked (public list: see below) | Honest comparability | Weighted index (the `scoring_methods` and `leaderboard_snapshots` tables stay unused until one is justified) |
| `benchmark_metrics` not populated; queries read published JSONB | Small data, one source of truth | Normalised copy; add with indexes if queries slow down |
| Measurement logic only in `client/standard.py`; metric names changed (`disk` -> `disk_randread_4k`, ...) | Removed duplicate fio/iperf code that disagreed on sender vs receiver throughput | |
| iperf3 throughput is receiver side | Bytes that arrived | Sender side |
| Static HTML/JS served by the API, hash routing | No build step or supply chain; secrets stay in fragments; strict CSP | React/Vite |
| E-mail: double opt-in per request, AES-256-GCM plus HMAC blind index, HMAC-derived link tokens | Nothing to look up or leak beyond keys; rate limits and suppression need deterministic matching | Remembered verified recipients; storing random tokens; worker-only asymmetric decryption (stronger, later) |
| At most five attempts only when Postal provably never received the request; otherwise `unknown` | Avoids duplicate mail | Retry on timeout |
| Database queue with `FOR UPDATE SKIP LOCKED` | Already have PostgreSQL | Redis/Celery |
| Over-limit and suppressed recipients accepted silently; owners see only the report request state | A submitter must not learn facts about a third party | Explicit errors |
| nginx for edge limits | Standard, no code | In-process limiter (per-process, loses state) |
| No database pool, ORM or async database layer | Not needed at this scale | Add `psycopg_pool` under load |
| `cryptography` added | AES-GCM and webhook RSA verification are not in the standard library | Hand-rolled primitives (never) |
| tinymembench for memory bandwidth and latency, `extended` profile only | Debian main, pinnable, parseable, covers both; it has no options and takes about six minutes | `mbw` (bandwidth only); STREAM (not packaged in Debian main as far as searched; would need compiling) |
| Thermal readings are the hottest `/sys/class/thermal` zone before and after, private only | No tool needed; usually absent on virtual machines | `lm-sensors` |
| Opt-in fixed public iperf3 list, ranked per location, with the operator in the method version | Everyone measures the same endpoint, so one location is comparable; replacing a server cannot silently mix groups | Ookla CLI (licence is personal, non-commercial use on a personal computer); M-Lab (publishes client IP addresses); fetching a server list at run time (unreviewed targets) |
| Separate `--accept-data-use` consent; 8 TCP streams for one 10 s pass; UDP capped at 10 Mbit/s | Transfer is often metered; shared servers must not be flooded | Reusing `--accept-impact`; repeated passes (several times the data); UDP at line rate |
| UDP only where a live test got an answer; separate UDP host list; Ashburn is its own location `iad` | Several listed UDP servers never answered | Registering metrics that fail on every run; labelling Ashburn results as New York |
| Public-server network metrics rank across profiles (`any_profile`) | The test is identical in every profile, so splitting only thins each ranking | Splitting by profile like other metrics |
| Parser fixes made before first release keep method version `v1` (macOS RTT dropped, RTT averaged over streams, UDP read from the receiver summary) | No server has stored results, so nothing can be mixed | Bumping versions; after release every parser change does |
| Public exposure through an opt-in Cloudflare Tunnel container, pinned by digest, on its own internal network to nginx | No open ports or certificate handling; the zone is already on Cloudflare; the connector cannot reach the API or database directly | Open 443 with Caddy or certbot; cloudflared installed on the host by script |
| Tunnel token passed as `TUNNEL_TOKEN` from `.env` | Same handling as the other secrets; the image runs as uid 65532, which cannot read a 0600 secrets file owned by the operator | `--token-file` with an extra chown step |
| Off-machine backups: `age` public-key encryption on the server, then `rclone copy`, 35-day retention | The internet-facing server cannot read its own uploads; rclone covers the chosen storage | `rclone crypt` (decryption secret lives on the server); `rclone sync` (an emptied source would wipe the copies) |
| `.env` is included in the encrypted off-machine backup | Restores are useless without the e-mail keys | Keeping keys only by hand |
| Web UI stays static with no build step; one self-hosted OFL font (Archivo 5.3.0, hash in `api/web/fonts/SOURCE.txt`) and same-origin SVG art | The strict content security policy allows nothing from outside; visitors' addresses never go to a font or CDN host | Google Fonts or a CDN (third-party requests, looser policy); a front-end framework |
| Plain-language test names live in `api/web/names.json`, read by the pages and the e-mailed report, with a test that fails when the registry gains a metric without one | One list; registry names such as `cpu_openssl_aes256gcm.bytes_per_second` are unreadable | Display names in the API (presentation in the data contract); a copy in Python |
| After the merge to `main` (2026-12-05) the site clones and links `main`; the secure platform replaced the 0.2.0 starter there | `main` is the default branch visitors get | Keeping the site on the build branch |
| The home page links `app.js` and `style.css` with a content hash computed at start-up | Cloudflare replaced the origin's `no-cache` with a 4-hour browser cache, pairing the new page with the old script after a deploy | Relying on a zone setting; hand-bumped version strings |
| Hosted backups use a classic X25519 age key and the operator's own OneDrive with `Files.ReadWrite offline_access` | Debian 13's age cannot use post-quantum keys; the operator accepted that root on the server can reach that whole OneDrive rather than pay for a dedicated account | Upstream age binary on the server (revisit when Debian ships 1.3); dedicated backup account |
| E-mailed reports name the provider, region and network, with anything shaped like a link split apart; CPU model and OS strings stay out | The owner wants the host named; the recipient has confirmed first, and mail clients turn bare domains into links | Echoing text unchanged; dropping domain-like names (would lose "Amazon.com, Inc.") |
| Postal Privacy mode on the sending mail server (operator setting) | Otherwise the `Received` header shows the public IP of the server that submitted the message | Sending through a relay |
| Network operator comes from an opt-in lookup in the client (`--detect-network`, RIPEstat), stored as AS number and name, shown beside the claimed provider | The client runs on the measured machine; web uploads come from some other address. RIPEstat needs no key and asks for registration only above 1000 requests a day | Server-side lookup of the uploader (wrong host, sends visitors’ addresses out); filling in the provider automatically (resellers); a bundled IP database (large, stale) |
| Added `system.network_asn` and `system.network_name` within schema 0.3.0 and policy `v1` | Optional fields; no stored results existed. Roll back by deploying the previous release: it rejects uploads that carry them and cannot publish ones already stored (delete those first) | New schema and policy versions |
| RIPEstat data is labelled with its source wherever shown | Its terms require attribution. They also bar commercial use and redistribution without written permission and do not say whether showing two values on a free site counts; the operator has to decide or ask stat@ripe.net | Removing the label; assuming the data is free to republish |
| One user script (`scripts/benchmark.sh` and `client/auto.py`) run from a clone; each outward step keeps its own consent flag, also on schedules | One copy-paste command without piping a download into a shell; reuses the benchmark and `manage.py` code | `curl \| sh` installer; separate scripts with consent built in |
| `--install-tools` installs unpinned versions of the distribution's signed packages, only when asked | Results record tool versions; pinning every distribution release is not maintainable | Installing automatically; pinned downloads |
| Messages are sent by the client to the user's own webhooks and mail account | The server never holds users' tokens or passwords | Server-side integrations |
| Server e-mail stays confirm-per-report and `--email` cannot be scheduled; a root timer is refused if anyone but root can change its code or folders | A schedule would send an unclicked confirmation every run and use up the shared daily limit; standing subscriptions would reverse double opt-in and need a new schema; hands-off mail works through the user's SMTP. A user-editable clone run by root is a local privilege escalation | Remembered verified recipients (open to the owner) |
| Scheduling uses a systemd timer with 6 h random delay and a lock; publication weekly or monthly; recurring public network tests need their own flag | Third-party iperf servers should not be hit at once; transfer repeats; daily publication would crowd rankings | cron (not installed on minimal Debian); no limits |
| Workload-shaped tests (`workload_*`, `cpu_sustained`) built on SQLite, OpenSSL and the Python standard library, in the same registry and schema 0.3.0 | The owner asked for tests that reflect what a VPS runs. They need no new package and run everywhere. Roll back by deploying the previous release: it rejects uploads that carry the new metrics ("unknown metric name"), so delete or re-run such results first | Real PostgreSQL, nginx, Redis (pinned packages, running servers as a helper user; kept for an extended step); stress-ng (many unexplained scores) |
| SQLite lookups run inside one statement; commits use WAL with `synchronous=FULL` and, on macOS, `fullfsync` | A Python call per query would measure the interpreter. Defaults differ between builds, so the method sets them | Row-at-a-time Python loops; default pragmas |
| The two Python-bound workloads stay private and unranked | Like `cpu_python_sha256`: Python version and OS image would decide a public ranking | Publishing them with the Python version as a ranking group |
| `openssl speed` is read from its `+DTP`/`+R` lines | The `+F` summary lines are numbered differently in OpenSSL 3.5 and 4.x | Parsing `+F` by position |
