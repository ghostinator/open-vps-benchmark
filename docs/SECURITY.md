# Security model and release gates

## Controls in place (tested; see docs/STATUS.md)

* The API logs in as `ovb_api`: execute on specific `SECURITY DEFINER` functions and `SELECT` on the filtered
  view `public_results`. No table access. The worker (`ovb_worker`) can only claim, finish and purge. Tables
  belong to the non-login `ovb_owner`. The `benchmark` superuser is for migrations and operators.
* Every owner operation checks the token hash inside the database under a row lock; failures are indistinguishable.
* Uploads are validated against a closed schema and metric registry; the public document is built field by field.
* Streamed body limit in the app; request, connection and write rate limits in `deploy/nginx.conf`, which
  overwrites `X-Forwarded-For`. The API trusts forwarded headers only from the proxy's fixed address.
* Operator administration (migration 003) is a separate capability: a SHA-256 token hash stored in `admin_credentials`,
  checked inside every `ovb_admin_*` function (no token stored = all answer 404, like a wrong token). Only the
  superuser can set it; the API role can execute the admin functions but not read the table. Admin functions list,
  read, take down, hold and delete, write an audit event each, never return recipient addresses, and cannot publish.
  A leaked admin token exposes every private result and permits deletion: use a long random token, rotate it, and
  prefer an access proxy in front. Admin paths have their own proxy rate limit and `Cache-Control: no-store`.
* The optional series secret (migration 004) is a capability like the management token: stored as a SHA-256, compared in
  the database, uniform 404, `no-store`. It exposes private results of every upload that used it, so the link must be
  kept secret. Since migration 005 it also stands in for the management token of each result in that series (`capability()` swaps
  it for the stored hash through `ovb_owner_hash`, which answers only for a result inside that series), so anyone who obtains it can
  publish, e-mail or delete those results too. It cannot reach results of another series or results with no series. The operator may publish only
  results flagged `operator_owned`, recorded as an operator-owner consent.
* Strict CSP, no third-party assets, untrusted strings rendered as text only; CSV formula neutralisation.
* Management and e-mail link tokens live in URL fragments and headers/bodies, never in request URLs.
* E-mail: double opt-in, encryption at rest, per-recipient (3/24 h), per-submission (3/24 h) and global daily
  caps that survive deletion; suppression and bounce handling; the API never holds the Postal key; the Postal
  host is pinned and redirects are refused; ambiguous sends are never retried automatically.
* Hardened containers (read only, no capabilities, non-root API/worker), database on an internal network with no
  published port, images pinned by digest, Python packages pinned by hash.

## Accepted risks

* A compromised API process holds the e-mail key and database login: it could read addresses still awaiting
  delivery and call any function the API can, including publishing content for tokens it observes. An
  asymmetric scheme where only the worker decrypts would narrow the first.
* Anyone can upload and publish invented results. Moderation is manual (deploy/README.md).
* Abuse controls are per IP at the proxy plus the e-mail caps. A distributed attacker can fill storage; monitor
  disk and add a global upload cap or proof of work if it happens. The global e-mail cap can be exhausted by an
  abuser, delaying legitimate mail.
* Request bodies are buffered up to 300 KiB per connection; the proxy bounds connections and read time.
* Self-hosters who run the API without the proxy get no rate limiting.
* YABS: a checksum proves which bytes run, not that they are safe. Do not use unreviewed scripts on important hosts.

## Blocking public exposure

The owner approved hosting one instance on 2026-12-05 with items 3 to 6 still open in part.

1. Brandon's approval to deploy, and separately to enable e-mail.
2. HTTPS with real-client-IP: provided by the optional Cloudflare Tunnel profile (Cloudflare terminates TLS and
   can read traffic); verified on the hosted instance.
3. Independent security review and a privacy notice review.
4. Load test on the target host; monitoring and alerting; log retention settings.
5. Scheduled encrypted off-host backups and a restore drill there.
6. Rest of Postal verification: inbox delivery and sender domain (SPF/DKIM/DMARC), webhook signature with the
   server's key. (An API send was accepted on 2026-12-05.)
