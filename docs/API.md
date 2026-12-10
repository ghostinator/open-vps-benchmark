# HTTP API

The machine-readable schema is at `/openapi.json`; `/docs` exists only with `ENABLE_DOCS=1` (never behind the proxy).
Bodies over 300 KiB are rejected (413). Results over 256 KiB are rejected. Validation errors never echo input.

## Private (capability required: `Authorization: Bearer <management token>`)

A missing submission, a wrong token and a missing header all return the same `404`.

| Method and path | Body | Effect |
|---|---|---|
| POST `/api/v1/submissions` | `result`, `upload_consent: true`, `policy_version`, optional `management_token` (43–128 URL-safe chars) | Stores privately. Same token + same result returns the same id; same token + different result is 409. |
| GET `/api/v1/submissions/{id}` | | The stored result |
| GET `/api/v1/submissions/{id}/status` | | Visibility, public id, state of report requests |
| POST `/api/v1/submissions/{id}/publish` | `publish_consent: true`, `policy_version` | Publishes the allowlisted summary under a separate public id |
| POST `/api/v1/submissions/{id}/unpublish` | | Withdraws it and erases the published copy |
| DELETE `/api/v1/submissions/{id}` | | Removes result, run, consents, publication and e-mail rows |
| POST `/api/v1/submissions/{id}/email` | `recipient`, `email_consent: true`, `policy_version` | 202; queues a confirmation. 501 while e-mail is disabled, 429 over limits |
| POST `/api/v1/submissions/{id}/email/withdraw` | | Withdraws e-mail consent and cancels unsent mail |

## E-mail links and webhooks

| Method and path | Authentication |
|---|---|
| POST `/api/v1/email/verify` `{token}` | HMAC link token, 24 h, single use |
| POST `/api/v1/email/unsubscribe` `{token}` | HMAC link token, permanent |
| POST `/api/v1/webhooks/postal` | `X-Postal-Signature-256` (RSA-SHA256), event no older than 24 h; 501 until a key is configured |

## Public and anonymous (read only)

| Path | Parameters |
|---|---|
| GET `/api/v1/public` | `limit` ≤100, `offset`, `profile`, `provider`, `region`, `vcpu` (exact), `ram_min`, `ram_max` (GiB) |
| GET `/api/v1/public/{public_id}` | |
| GET `/api/v1/leaderboard` | without `metric`: recent publications. With `metric=name.value` and `profile` (ignored and optional for `network_public_*`; `across_profiles=true` ranks every profile together): ranked, one entry per tracked machine. Takes the same filters. `per_price=USD` (any three-letter code) ranks by value divided by the claimed monthly price and adds `per_price` to each entry; 422 where lower is better |
| GET `/api/v1/history` | `metric`, `profile` (as above), optional `provider`, `region`, `vcpu`, `ram_min`, `ram_max`; weekly count/median/min/max |
| GET `/api/v1/compare` | `id` repeated 2–4 times |
| GET `/api/v1/export.csv` | `limit` ≤1000, `offset`, filters; one row per value, including `plan`, `price_month`, `currency`, `network_asn` and `network_name` when present |
| GET `/api/v1/methodology` | Metric registry and ranking rules |
| GET `/healthz`, `/readyz` | |

A result may carry `plan` (up to 40 plain characters) and `price_month` with `currency` (three capital letters, both or
neither). There is no endpoint that starts a benchmark: the client runs on the machine being measured, and `--schedule`
repeats it.

### Reading published results for reports

```bash
curl -s 'https://HOST/api/v1/export.csv?limit=1000&offset=0' -o results.csv
curl -s 'https://HOST/api/v1/history?metric=cpu_sysbench_multi.events_per_second&profile=standard'
```

`export.csv` returns the newest publications first and one row per measured value; raise `offset` by `limit` to page.
It lists every publication, so a scheduled machine has many rows. There is no date filter or monthly bucket yet:
filter on `published_at`.

## Operator administration (not in the OpenAPI description)

`Authorization: Bearer <admin token>` on every request; 404 when no token is stored or the token is wrong. Set up with
`scripts/set-admin-token.sh`. Responses are `no-store`.

* `GET /api/v1/admin/overview`, `GET /api/v1/admin/submissions?state=all|published|private|held&q=&limit=&offset=`
* `GET /api/v1/admin/submissions/{id}`: complete result, consents, delivery states (never addresses), events
* `POST /api/v1/admin/submissions/{id}/takedown` `{"hold": true}`, `POST .../release`, `DELETE /api/v1/admin/submissions/{id}`
* `GET /api/v1/admin/audit?limit=`, `GET /api/v1/admin/emails?limit=`

An owner whose result is held gets 403 when publishing it.

## Long-term chart of one machine (secret in the header)

`POST /api/v1/submissions` accepts an optional `series_token` (43-128 URL-safe characters, client-generated). Only its
hash is stored. `GET /api/v1/series` with `Authorization: Bearer <series token>` returns up to the 120 newest results
that used it (private ones included, no management tokens), oldest first, each with profile, claimed provider and region,
visibility and the measured values by test and method version. Unknown or missing secrets get 404; responses are `no-store`.
The same secret also works as the bearer token of the management endpoints below, but only for results uploaded with it
(migration 005); for any other result it is just an unknown token (404). The web page is `/#/series/<token>`, with a Manage link per result.

Operator additions (admin token): `POST /api/v1/admin/submissions/{id}/mine` `{"mine": true}` marks a result as the
operator's own; `POST .../publish` publishes only such a result (404 for anyone else's, 403 under a hold).

## Command line

```bash
python3 client/manage.py upload result.json --server https://HOST --consent-upload   # plan and price come from the benchmark flags
python3 client/manage.py publish   --credentials result.json.credentials.json --consent-publication
python3 client/manage.py status    --credentials result.json.credentials.json
python3 client/manage.py email     --credentials result.json.credentials.json --recipient you@example.com --consent-email
python3 client/manage.py unpublish --credentials result.json.credentials.json
python3 client/manage.py delete    --credentials result.json.credentials.json --yes
python3 client/manage.py compare before.json after.json     # local only
```
