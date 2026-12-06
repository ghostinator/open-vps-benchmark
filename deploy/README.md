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

## Publishing through a Cloudflare Tunnel

No inbound ports are opened. Cloudflare terminates HTTPS and can therefore see all traffic, including management
tokens and e-mail addresses in request bodies.

1. In Cloudflare Zero Trust, create a tunnel (connector type cloudflared). Do **not** run the install command it
   shows; Compose runs a pinned container. Put the token in `.env` as `TUNNEL_TOKEN=`.
2. Add a public hostname to the tunnel: your subdomain, service type **HTTP**, URL **`proxy:8080`** (never
   `api:8000`, which bypasses the limits). Cloudflare creates the DNS record.
3. Zone settings for that hostname: Always Use HTTPS **on**; Rocket Loader and Email Address Obfuscation **off**
   (they inject scripts that the Content-Security-Policy blocks).
4. Set `PUBLIC_BASE_URL=https://YOUR_HOST` in `.env`, then
   `docker compose --profile tunnel up -d --build` (add `--profile email` for e-mail).
5. Check from outside: `/readyz` answers, `/docs` is 404, and `docker compose logs proxy` shows real visitor
   addresses. If Postal webhooks stay undelivered, check Cloudflare security events and skip bot checks for
   `POST /api/v1/webhooks/postal` only (the application verifies its signature).

Take it offline with `docker compose --profile tunnel stop cloudflared`. The subnet 172.30.58.0/24 must be free;
`deploy/nginx.conf` trusts the connector's fixed address in it.

For another TLS proxy in front of `127.0.0.1:8080` instead, replace the two `real_ip` lines in `nginx.conf` with
that proxy's address and `X-Forwarded-For`, or every visitor shares one rate limit.

## Daily backup and retention

With the checkout at `/opt/open-vps-benchmark`:

```bash
cp deploy/ovb-nightly.* /etc/systemd/system/ && systemctl daemon-reload && systemctl enable --now ovb-nightly.timer
systemctl start ovb-nightly.service && ls -l /var/backups/open-vps-benchmark
```

Keeps seven root-only dumps on the same machine.

### Off-machine copies (optional)

Each run can also encrypt the dump and `.env` with [age](https://age-encryption.org) and upload both with rclone,
keeping 35 days in a folder used for nothing else. The server holds only the public key, so it cannot decrypt what it uploaded.

1. On your own computer: `age-keygen -o backup.agekey` (use `-pq=false` if the server's age is older than 1.3).
   Keep that file in a password manager; without it the copies are unreadable.
2. On the server install `age` and `rclone`, and configure a remote in `/root/.config/rclone/rclone.conf`.
   An account or token limited to the backup location is strongly preferable: this machine faces the internet.
3. Create `/etc/open-vps-benchmark/backup.env` (mode 600) with `BACKUP_AGE_RECIPIENT=age1...` and
   `BACKUP_REMOTE=remote:folder`, then `systemctl start ovb-nightly.service`.

Restore: `age -d -i backup.agekey FILE.dump.age > backup.dump`, then follow the restore steps below.
A failed upload leaves the unit failed (`systemctl --failed`).

## E-mail (after approval)

1. Generate this application's two keys. They are **not** from Postal. The first encrypts stored recipient
   addresses; the second fingerprints addresses for rate limits and suppression and signs e-mail links.
   This fills only lines that are still empty and prints nothing:

   ```bash
   for name in EMAIL_ENCRYPTION_KEY EMAIL_INDEX_KEY; do
     sed -i.bak "s|^$name=$|$name=$(openssl rand -base64 32)|" .env
   done; rm .env.bak
   ```

   Back both up securely. Changing them strands queued mail and breaks unsubscribe links and suppressions.
   Then set `EMAIL_ENABLED=1`, `PUBLIC_BASE_URL` (the https address of this benchmark site, **not** of Postal; e-mail links use it), `POSTAL_API_KEY` (an API
   credential created on your mail server in the Postal web interface) and `POSTAL_FROM` (optionally `"Name <address>"`; an address on a domain
   verified for that mail server).
2. Webhooks. On the **Postal** host, print the public half of Postal's signing key. In a standard Docker install
   the file is `/opt/postal/config/signing.key` on the host (mounted into the containers as `/config`), and the
   command works from any directory:

   ```bash
   openssl rsa -in /opt/postal/config/signing.key -pubout -outform DER | base64 | tr -d '\n'; echo
   ```

   If the file is elsewhere, read it through any running Postal container
   (`docker ps --format '{{.Names}}' | grep -i postal`):

   ```bash
   docker exec CONTAINER_NAME cat /config/signing.key | openssl rsa -pubout -outform DER | base64 | tr -d '\n'; echo
   ```

   Put the one-line output in `POSTAL_WEBHOOK_PUBLIC_KEY` here. It is a public key; never copy `signing.key`
   itself. In Postal, add a webhook for MessageSent, MessageDeliveryFailed and MessageBounced pointing at
   `https://YOUR_HOST/api/v1/webhooks/postal`, with signing enabled.
3. `docker compose --profile email up -d`. Send one report to an address you own and check the states.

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
* Administration page (`/#/admin`), from migration 003. Off until you store a token hash: generate a token yourself
  (`python3 -c "import secrets,hashlib;t=secrets.token_urlsafe(32);print(t);print(hashlib.sha256(t.encode()).hexdigest())"`),
  keep the token in your password manager, and on the server run `sh scripts/set-admin-token.sh <hash>`. Repeat with a
  new hash to rotate; `DELETE FROM admin_credentials` turns administration off. Without a stored token, and with a
  wrong one, every `/api/v1/admin/*` URL answers 404. The page lists every submission, private ones included, filters
  by state and provider/region/CPU text, shows the complete stored result, consents, delivery states and activity,
  and can **take down** (optionally also **block publishing**, which stops the owner re-publishing), **allow
  publishing again**, and **delete permanently**. It cannot publish anyone's result (that needs their consent) and
  never shows e-mail addresses. Every view and action is written to `audit_events`. The
  token alone is the only protection, and the proxy allows 30 requests a minute per address on that path. A second
  factor can only gate the path `/api/v1/admin/*` (browsers never send the `#/admin` part to any server), for example
  with Cloudflare Access; the page's requests then fail until you have opened one admin API URL in the same browser to
  get the Access cookie. That setup is untested here. Upgrading to 003 needs `./scripts/init-db.sh` (the upgrade
  does not run migrations by itself), and the token is a separate step.
* Take down a publication by hand (superuser `psql`), if the page is unavailable:

```sql
BEGIN;
UPDATE submissions SET visibility='private' WHERE id=(SELECT submission_id FROM publications WHERE id='PUBLIC_ID');
UPDATE publications SET withdrawn_at=now(), sanitized_data='{}' WHERE id='PUBLIC_ID';
INSERT INTO audit_events(action,subject_id) VALUES('operator_takedown','PUBLIC_ID');
COMMIT;
```
