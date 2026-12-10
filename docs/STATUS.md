# Component status

Verified on macOS with PostgreSQL 16 (local tests), PostgreSQL 17 (Compose smoke test, on Colima) and a pinned
Debian container (real tools). One instance was deployed on 2026-12-05 (Debian 13, x86-64) behind a Cloudflare Tunnel.

| Component | State | Evidence / gap |
|---|---|---|
| Migrations 001 to 006, rollback, re-apply, upgrade repair | Working; all deployed (006 on 2026-12-10) | `tests/test_integration.py` |
| Least-privilege roles and functions | Working | integration tests; smoke test with password logins |
| Upload, private read, publish, unpublish, delete | Working | integration tests, browser walkthrough |
| Validation and body limits | Working | integration tests |
| Public API: list, ranking, history, compare, CSV | Working | integration tests. History tested with one week of data only |
| Rankings overview (best three per headline test, by kind, across all profiles with the profile named) | Working; deployed 2026-12-07 | Chromium on a local server with example data: all five kinds, drill-in and back. Fetches about 16 small requests per view; not load-tested |
| Web interface | Working, manually checked | Chromium on a local server with example data and with none: desktop and 360 px, light and dark, keyboard focus, no console CSP errors; upload, publish, e-mail request (disabled there), unpublish, delete. Name coverage is tested; layout is not. No screen-reader audit, one browser engine |
| Network lookup (`--detect-network`) | Working | mocked tests; one live RIPEstat lookup from a macOS home connection; not run from a VPS. The AS number and name path was shown on pages with example data |
| Readable e-mailed report | Working | 2026-12-05: delivered from the hosted instance and read by the operator. The provider, region and network lines added afterwards are only unit-tested |
| Provider and region boxes on the upload page | Working, manually checked | Chromium, local server: rejected characters, upload, publish |
| One-command script and `client/auto.py` | Working | unit tests; real run from macOS against a local server (upload, publish, two local webhooks); Debian container with systemd (tool install by apt, schedule, one systemd-started run, removal). Disk tests skipped there for lack of space. Root scheduling accepted from a root-owned copy and refused from a user-owned one in the container; its tests also pass on Python 3.9. Not run: server e-mail through this script, a timer firing by itself, non-root user timer, Ubuntu |
| Messages (Slack, Discord, Teams, Telegram, ntfy, webhook, SMTP) | Partly tested | `tests/test_notify.py` sends over real loopback sockets: Slack, Discord, Teams, ntfy and generic webhook bodies, refused redirects, a failing channel not stopping the rest, SMTP with STARTTLS, login and certificate checking (no password to a server without STARTTLS or with an untrusted certificate). Telegram only checks the URL and body against a patched `post`. No real service has received a message |
| Workload tests and `cpu_sustained` | Working, partly checked | Unit tests; real runs on macOS (OpenSSL 4.1.1, SQLite 3.54, SSD) and in the Debian 13 container with pinned tools (OpenSSL 3.5.10, SQLite 3.46; all seven ok, output accepted by the server schema). Container disk tests used tmpfs, so only the Mac run is a real commit measurement. Never run from a VPS; the numbers are not compared with any other benchmark |
| Server tests: nginx + wrk, PostgreSQL + pgbench, Redis (extended profile) | Working in containers, partly checked | Unit tests (parsers from real wrk 4.1.0, pgbench 16.15 and redis-benchmark 7.0 and 8.0 output); real runs on Debian 13 and Ubuntu 24.04 (PostgreSQL 16, Redis 7, nginx 1.24), as root (dropping to `nobody`), as a regular user, and with a scratch directory `nobody` cannot reach (skipped); PostgreSQL also on macOS with Homebrew. `--install-servers` checked in Debian 13 containers with systemd (fresh machine: nothing listening, new units disabled, no cluster, no leftovers; existing nginx stays enabled and running). Container disks were tmpfs. Never run on a VPS with a real disk |
| Operator administration (`/#/admin`, migration 003) | Working; deployed 2026-12-06, token stored the same day | Real-PostgreSQL integration tests (off until a token is stored, wrong tokens 404, list/filter/detail, take-down, hold, release, delete, token rotation, rollback); browser check in Chromium with example data (sign-in, list, detail, take-down, delete confirmation). Live: wrong or missing token answers 404 through the tunnel. Not signed in on the VM yet, not behind Cloudflare Access, no load test. CI's Compose smoke test passed with the proxy rule in `deploy/nginx.conf`. No admin e-mail-suppression management yet |
| Series charts (`--track-server`, `/#/series/<secret>`), operator "mine" flag and publish (migration 004) | Working; deployed 2026-12-06 (migration 004 applied) | Real-PostgreSQL tests (grouping, uniform 404, hash-only storage, no-store, operator publish rules, rollback chain 004 to 002), client test for opt-in and a private stable secret file, Chromium check of metric and profile selectors and of mark-as-mine then publish. Live: one private upload with `--track-server` from a fresh clone was read back by its secret, then deleted. Never from a real scheduled run. E-mail sign-in portal not built |
| Management link printed after upload; full results table on the manage and chart pages; chart secret manages its own results (migration 005) | Working; deployed 2026-12-06 (migration 005 applied) | `tests/test_auto.py` and real-PostgreSQL tests (own results only, other series and unseried results 404, rollback chain 005 to 002); Chromium on a local server: CLI upload, chart page, Manage link, Publish. Sending an e-mail report from that page was not tried |
| Synced-write disk test (`disk_syncwrite_4k`) | Working; deployed 2026-12-07 | Unit tests; real fio 3.39 in the pinned container (output accepted by the server schema, tmpfs scratch so the numbers mean nothing). Seen on real disks in published results, 2026-12-10: the two Contabo plans measured 405 and 25 flushed writes per second |
| Rankings filters by vCPU and RAM; headline numbers on result pages; one ranking entry per tracked machine (migration 006); plan, price and per-price ranking | Working; deployed 2026-12-10 (migration 006 applied) | Live: 19 publications rank as 6 machines, size filters answer, result page shows the headline numbers; no result with a price yet, no live upload from the new client. Real-PostgreSQL tests (filters on all public queries, newest upload wins and the grouping key never leaves, price validation and ordering, rollback of 006); client flag and e-mail report tests; Chromium on a local server with example data: per-price and size rankings, latency note, result page, upload with plan and price, 360 px without sideways scroll, no console errors. History not grouped by design |
| Parallel disk test (`disk_randread_4k_qd32`) | Working in a container; deployed 2026-12-10 | Unit tests; real fio in the pinned container (tmpfs scratch, so the numbers mean nothing). Never run on a real disk |
| `client/manage.py` | Working | end-to-end test against a live server (upload, publish, delete) |
| Native OpenSSL, zlib, Python tests | Working | real runs |
| sysbench, tinymembench, fio, iperf3, CPU steal, Linux system info | Working in a Linux/arm64 container | `tests/tools/check.sh` runs the real client and validates its output with the server schema; fio used tmpfs scratch (command check, not a measurement). iperf3 over loopback only |
| Public iperf3 list (`--public-network`) | TCP working to New York, Los Angeles, Amsterdam and Singapore; UDP to Ashburn, Los Angeles and Amsterdam | one live run from a macOS home connection with iperf3 3.22.1; not run from a VPS; port fallback only unit-tested; no IPv6; third-party servers can change or disappear. Parsers rechecked on Linux/arm64 with iperf3 3.18 (loopback, plus Los Angeles upload and UDP through VM NAT, which makes that RTT meaningless; WAN RTT unverified) |
| IPv6 iperf3 | Working over loopback | one manual run against `::1` via `localhost`; no real IPv6 path |
| TLS timing | Untested | needs a host with a trusted certificate |
| YABS adapter | Untested with real YABS | only checksum refusal is tested; system information only |
| E-mail queue, double opt-in, limits, suppression, purge | Working with a fake sender | integration tests |
| Postal send API | Working | 2026-12-05: confirmation message sent from the hosted instance and delivered. Cloudflare in front of Postal rejects Python's default User-Agent (error 1010), so the adapter sends its own. Confirm-then-report delivered the report the same day; the messages reached the recipient but were filtered as spam, sent from the Postal domain at the time |
| Postal webhooks | Working for delivery | 2026-12-05 on the hosted instance: signed Postal callbacks returned 200 and moved a confirmation message to `delivered`. Bounce and failure events never seen |
| Compose stack, proxy limits, backup/restore | Working locally | `scripts/smoke.sh` |
| Cloudflare Tunnel profile | Working on the hosted instance | Compose smoke test on the host; public readiness, HTTPS redirect, visitor addresses, CLI upload and delete, unsigned webhook rejected, recovery after reboot. Cloudflare injects its own scripts unless disabled; the CSP blocks them |
| Daily retention and backup timer | Working | local dump plus age-encrypted copy to OneDrive. 2026-12-05: one run through systemd, downloaded, decrypted off the server, restored into a scratch database in the same cluster (19 tables, 15 functions, both migrations; no submissions at the time); `.env` identical. A scheduled run after token expiry, remote expiry after 35 days and a restore onto a new machine are not yet observed |
| CI workflow | Passing | first GitHub run 2026-12-05 on x86-64: tests, real-tool check and Compose smoke test (run 47540363738). Debian package pins will break at a point release and need updating |
| Monitoring, load test, privacy notice | Not done | Gate 5 |
| STREAM, Geekbench, YABS benchmarks | Not implemented | |
| Temperature readings | Parser tested with fake sysfs files | never read from a real sensor |
| Accounts, composite scoring, independent verification | Not implemented | tables exist, unused |
| Benchmark client on non-Linux | Partial | runs on macOS (checked with Python 3.9 and 3.12); CPU model and steal are limited. Linux on ARM often reports no CPU model |

## Tests

```bash
uv venv --python 3.12 .venv && VIRTUAL_ENV=.venv uv pip sync --require-hashes requirements.txt requirements-dev.txt
PYTHON=$PWD/.venv/bin/python sh scripts/test.sh     # needs PostgreSQL server binaries (PG_BIN)
PYTHON=$PWD/.venv/bin/python sh tests/tools/check.sh   # needs Docker
PYTHON=$PWD/.venv/bin/python sh scripts/smoke.sh    # needs Docker Compose
```

Without `scripts/test.sh` the database tests are **skipped**, not passed.
