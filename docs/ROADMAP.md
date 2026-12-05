# Roadmap and release gates

Detail per component: [STATUS.md](STATUS.md). "Built" means implemented and tested locally, not launched.

| Gate | Built | Remaining |
|---|---|---|
| 0 Foundation | Local client, API, schema, Compose | — |
| 1 Secure API | PostgreSQL integration tests, least-privilege roles, migration runner and rollback, closed result schema, body and proxy limits, complete deletion, idempotent upload, audit trail | Independent review; global storage quota; connection pooling if load requires |
| 2 Standardized benchmarks | sysbench/OpenSSL/zlib CPU, sysbench memory, tinymembench bandwidth and latency, fio 4K/64K/1M with p50/p95/p99, iperf3 TCP IPv4/IPv6 and UDP, opt-in public servers ranked per location, DNS/TLS, repeats, load, steal and temperature, recorded commands and versions | STREAM itself; reference runs on real VPS hardware; real YABS verification; sandboxed YABS tests |
| 3 Postal | Double opt-in, encrypted queue, consent and suppression, signed webhooks, rate limits, worker | **Approval**, real Postal verification, sender domain setup |
| 4 Website | Leaderboard with provider/region filters, results, comparison, history, CSV export, private management links, methodology | Accessibility audit, automated UI tests, richer history charts |
| 5 Public launch | CI workflow (passing), one hosted instance via Cloudflare Tunnel, daily local backup, backup script and local restore drill, runbook | Threat model review, load tests, privacy notice and review, HTTPS, monitoring, off-host backups, disaster recovery, abuse process, rollout approval |
