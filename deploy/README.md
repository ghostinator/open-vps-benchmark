# Operator runbook

**Do not deploy publicly, enable e-mail or contact Postal without explicit approval.** See the blocking list in
docs/SECURITY.md. Everything below binds to loopback.

## Start (private)

```bash
cp .env.example .env && chmod 600 .env          # set API_DB_PASSWORD and WORKER_DB_PASSWORD (openssl rand -hex 24)
mkdir -p secrets && openssl rand -hex 24 > secrets/db_password && chmod 600 secrets/db_password
docker compose up -d --wait db
./scripts/init-db.sh                            # migrations, then least-privilege logins
docker compose --profile proxy up -d --build    # API on 127.0.0.1:8000, proxy on 127.0.0.1:8080
curl http://127.0.0.1:8080/readyz
```

With the standalone binary use `docker-compose`, and `COMPOSE=docker-compose` for the scripts.
The subnet 172.30.57.0/24 must be free; if you change it, change `FORWARDED_ALLOW_IPS` too.

## Upgrading from the 0.3.0 prototype

Back up first. `init-db.sh` records an existing 001 and applies 002, which **irreversibly** deletes result rows
orphaned by the old delete path and withdraws every existing publication (owners republish). `.env` now needs
`API_DB_PASSWORD` and `WORKER_DB_PASSWORD` instead of `DB_PASSWORD`. Stored 0.2.0 results can be read and deleted
but not published; re-run with the current client.

## Rollback

Stop the API and worker. **Before** checking out the previous release (which lacks the rollback file):

```bash
docker compose exec -T db psql --single-transaction -v ON_ERROR_STOP=1 -U benchmark -d benchmark < db/rollback/002_security.down.sql
```

Then check out the previous release. This drops e-mail rows and suppressions (export suppressions first) and restores the old, unsafe privileges.
The previous application must then connect as `benchmark`. Restoring a pre-upgrade backup is usually better.

## TLS

Terminate HTTPS in a reverse proxy in front of `127.0.0.1:8080` (or add certificates to `nginx.conf`). Then add
to the `server` block, with the address that proxy connects from, or every visitor shares one rate limit:

```nginx
set_real_ip_from 172.30.57.1;
real_ip_header X-Forwarded-For;
```

## E-mail (after approval)

1. Set `EMAIL_ENABLED=1`, two different keys (`openssl rand -base64 32`), `PUBLIC_BASE_URL=https://...`,
   `POSTAL_FROM` (a domain authorised in Postal) and a Postal **server** API key in the private `.env` or a secret manager.
2. Webhooks: on the Postal server, export its signing public key
   (`openssl rsa -in signing.key -pubout -outform DER | base64 | tr -d '\n'`) into `POSTAL_WEBHOOK_PUBLIC_KEY`,
   and point a webhook for MessageSent, MessageDeliveryFailed and MessageBounced at
   `https://YOUR_HOST/api/v1/webhooks/postal`, with signing enabled.
3. `docker compose --profile email up -d`. Send one report to an address you own and check the states.

Losing `EMAIL_INDEX_KEY` invalidates suppressions and unsubscribe links: back both keys up securely.

Deliveries in state `unknown` may or may not have been sent. Look them up in Postal by tag (= delivery id).
Never reset them to `queued` unless Postal has no such message **and** the address is still stored (it is wiped,
so normally the user simply requests again).

## Routine operations

* `./scripts/purge.sh` daily (cron) when the worker is not running.
* `./scripts/backup.sh` then encrypt and move off host; expire after 30 days.
* Restore onto a new cluster, into the empty `benchmark` database, before starting the API:
  as superuser `CREATE ROLE ovb_owner NOLOGIN; CREATE ROLE ovb_api NOLOGIN; CREATE ROLE ovb_worker NOLOGIN;`, then
  `docker compose exec -T db pg_restore -U benchmark -d benchmark --exit-on-error < backup.dump`, then
  `REVOKE TEMPORARY ON DATABASE benchmark FROM PUBLIC;` (database privileges are not in the dump) and
  `./scripts/init-db.sh` to re-enable the logins. The local drill restores within one cluster only.
* Take down a publication (superuser `psql`):

```sql
BEGIN;
UPDATE submissions SET visibility='private' WHERE id=(SELECT submission_id FROM publications WHERE id='PUBLIC_ID');
UPDATE publications SET withdrawn_at=now(), sanitized_data='{}' WHERE id='PUBLIC_ID';
INSERT INTO audit_events(action,subject_id) VALUES('operator_takedown','PUBLIC_ID');
COMMIT;
```

  The owner can republish; to prevent that, delete the run behind the submission instead.
