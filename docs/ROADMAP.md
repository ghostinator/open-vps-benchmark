# Roadmap and release gates
## Gate 0: Foundation (current)
Local client, basic FastAPI, SQL migration, consented private upload/publication, initial tests and Docker Compose files. Not production ready.
## Gate 1: Secure API
Postgres integration tests; least-privilege DB roles, safe migration tooling, comprehensive result schema validation, upload limits, proxy rate limits, complete deletion, idempotency and audit trails.
## Gate 2: Standardized benchmarks
Native CPU: sysbench/OpenSSL/compression; memory: STREAM-like bandwidth and latency; disk: fio 4K/64K/sequential with p50/p95/p99; network: authorized iperf3 IPv4/IPv6 upload/download, RTT/jitter/loss, DNS/TLS. Repeated runs, thermal/load/steal tracking. Publish exact commands and versions.
## Gate 3: Postal
Verified recipient, encrypted email queue, consent and suppression, webhook/delivery reconciliation, throttling and anti-abuse. Postal endpoint https://app.ghosties.email/api/v1/send/message.
## Gate 4: Website
Accessible results pages, private management links, public leaderboard, export, provider filters, historical data and transparent scoring.
## Gate 5: Public launch
Threat model, load tests, privacy review, CI, backups, restore drill, disaster recovery, HTTPS, monitoring, abuse response and rollout approvals.
