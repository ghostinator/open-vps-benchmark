# Data, consent and retention

This describes what the software does. It is not a published privacy notice; one must be written and reviewed
before public launch (Gate 5).

## Consent

Upload, publication and e-mail are three separate, default-off decisions, each recorded in `consents` in the
same database transaction as the action. The latest decision per purpose (by sequence number) wins. The public
view requires both public visibility and a current publication consent.

## What is stored

| Data | Where | Visibility | Removed |
|---|---|---|---|
| Complete result (system info, commands, failure reasons, which may name your iperf host; optional YABS system info, which may include network details) | `benchmark_runs` | token holder, database operator | on delete |
| SHA-256 of the management token | `submissions` | operator | on delete |
| Published summary: profile, claimed provider/region, plan name and monthly price if you typed them, network number and operator if looked up, architecture, OS family, CPU model, vCPU, RAM rounded to GiB, virtualization, measurements, tool versions | `publications` | everyone | erased on unpublish or delete |
| Recipient address, AES-256-GCM encrypted | `email_deliveries` | API and worker holding the key | wiped once the send attempt ends, on withdrawal or unsubscribe, 24 h if unconfirmed (by purge) |
| Recipient HMAC | `email_deliveries`, `email_rate_events` (48 h), `email_suppressions` (permanent) | operator | see left |
| Delivery rows without addresses | `email_deliveries` | operator | 90 days |
| Audit events: action, submission id, time. Operator views, take-downs and deletions are recorded too | `audit_events` | operator | 365 days |
| Operator take-down: a withdrawal of publication consent marked as made by the operator, and a flag that blocks re-publishing | `consents`, `submissions` | operator | on delete |
| Client IP addresses | proxy and server access logs only | operator | per host log rotation (configure) |

Purge runs hourly while the e-mail worker runs; otherwise schedule `scripts/purge.sh` daily.

## Long-term chart (opt-in)

With `--track-server` the client sends a random per-machine secret, and the server keeps only its SHA-256 on each
uploaded result. Whoever holds the secret link can read those results, private ones included, as a chart, and can also publish, e-mail or delete them (migration 005): it works like the management link of every result in the chart. Treat it as a password and do not share it to show a chart off; publish a result instead. It is not tied
to an e-mail address, a name or an IP address, and deleting a result removes it from the chart. Without the flag nothing
links two uploads. Rankings use the grouping to count the machine once, by its newest published upload. The grouping key
is never shown, but someone watching a ranking could work out that two of your published results are the same machine.
A user who typed no address can add one later from a result's management page, which the chart page links to. An e-mail sign-in portal is not built; if added it will need its own explicit consent.

## Operator access

The operator can read every complete stored result, private or published, through an authenticated administration
page, and can take a result down or delete it, for example after abuse or a request. Each view and action is logged
in the audit events. The operator cannot publish somebody else's result and the page never shows e-mail addresses. The operator can mark results as their own and publish only those.

## Network lookup (opt-in)

`--detect-network` sends two requests from the benchmarked machine to RIPE NCC's RIPEstat API, which therefore sees
its public IP address. The result stores only the network (AS) number and operator name, never the address. Both are
published if you publish, and appear in your e-mailed report. For a hosting company or home ISP this names that
company; if your organisation runs its own network, it names your organisation.

## Messages and scheduled runs (client side)

`--notify` sends a summary (provider and region, or the machine's host name if neither is set; measurements; the
public page if published) to the services you list, and their operators can read it. The e-mail channel sends the full
report through your own mail account. Messages never contain the management token or private link. Webhook addresses,
tokens and passwords stay in a settings file on your machine that must be readable by you alone.

Scheduled runs keep every result and credentials file in the results folder, and each scheduled upload is a separate
private submission on the server until you delete it.

## Deletion and backups

Deletion removes the live rows immediately. Rows survive in backups and PostgreSQL WAL until those expire:
keep backups encrypted, short-lived (suggested 30 days), and re-apply deletions after any restore (there is
currently no automated deletion ledger for that). Already downloaded or cached public data cannot be recalled.
Sent e-mail also exists in Postal under Postal's own retention.

## Limits of anonymity

Published results carry no account, address or hostname, but an unusual hardware combination, exact
measurements and publication time can still be recognisable.

## Backups

The hosted instance keeps seven daily database dumps on the server and copies each one, encrypted before upload,
to Microsoft OneDrive. Off-machine copies are kept for 35 days; a storage provider's recycle bin or versioning may keep them longer. Deleting a
submission removes it from the live database at once and from backups when they expire.

## Public network tests

Off unless both `--public-network` and `--accept-data-use` are given. The operators of the listed servers see the
machine's IP address and test traffic under their own policies. The result stores the server name and port, which
are not published; published values name only the location. No IP address is added to the result.
