# Open VPS Benchmark

Local-first VPS benchmarking with consented private uploads, anonymous publication and open methodology.
**Pre-release:** launch work is still open. See [docs/STATUS.md](docs/STATUS.md) for what is tested.

## Try it

**<https://vpsbench.sanluisvalley.industries>** is a running instance: browse the rankings and methodology, or run the
client and upload a result. Uploads are private until you publish them, and published results are anonymous and
self-reported. [docs/PRIVACY.md](docs/PRIVACY.md) lists exactly what each consent flag sends.

| | |
|---|---|
| [![Home page with the one-line command](docs/screenshots/home.png)](https://vpsbench.sanluisvalley.industries) | [![Recent publications: server, CPU, network and profile](docs/screenshots/recent.png)](https://vpsbench.sanluisvalley.industries/#/recent) |
| Home page: the command to run | Recent publications from the live site |
| [![A full result: CPU, disk, workloads and memory](docs/screenshots/result.png)](https://vpsbench.sanluisvalley.industries/#/recent) | [![One machine over time, with a test selector](docs/screenshots/series.png)](https://vpsbench.sanluisvalley.industries) |
| A published result: every test with its method and variation | A private chart of one machine over time (`--track-server`) |

The recent list and the result page are the live site's own published results (one is a VM on a Starlink connection).
The chart is example data from a local test server, because no tracked machine is published on the live site.

## Run a benchmark (local only)

Python 3.9+ and no packages. `openssl`, `sysbench`, `fio`, `iperf3` and (extended profile, adds several minutes)
`tinymembench` are used if installed; nothing is installed for you. Besides the basic tests there are
workload-shaped ones (SQLite queries and commits, HTTPS handshake cryptography, log compression, web-request handling,
starting programs) and a sustained-speed test. The `extended` profile also runs real nginx, PostgreSQL and Redis
if installed (`sh scripts/benchmark.sh --install-servers` adds them on Debian or Ubuntu without enabling any service). Without `--disk-dir`, disk and SQLite-commit tests are skipped.

```bash
python3 client/benchmark.py --accept-impact --output result.json
python3 client/benchmark.py --accept-impact --profile standard --disk-dir /safe/scratch --output disk.json
python3 client/benchmark.py --accept-impact --network-host your-authorized-iperf-server --network-ipv6 --output net.json
python3 client/benchmark.py --accept-impact --public-network --accept-data-use --output public.json
python3 client/manage.py compare result.json disk.json
```

`--detect-network` (opt-in) asks RIPE NCC's RIPEstat which network the machine's public IP belongs to and saves the
AS number and operator name, not the address.

Disk tests need an explicitly chosen scratch directory with at least 1 GiB free. `--network-host` needs an endpoint
you are authorized to use. `--public-network` tests fixed third-party servers (New York, Los Angeles, Amsterdam,
Singapore), which see your IP address; it can transfer many gigabytes and its results are ranked per location. Add `--provider` and `--region` to label a result, and `--plan`, `--price-month` and `--currency` so it can be ranked per price. The benchmark never uploads or
e-mails. Avoid critical production servers without a maintenance window.

Optional YABS integration needs a separately obtained, inspected local script and its SHA-256
(`--yabs-script`, `--yabs-sha256`); it collects system information only (`-f -i -g -n`). This is not a sandbox.

## One command

For Debian or Ubuntu with `git`. Everything runs locally unless a flag says otherwise; `--install-tools` installs the
measuring tools from your distribution's packages (leave it out to install nothing). If you cloned already, run
`git -C open-vps-benchmark pull` instead of `git clone`: an old copy rejects newer flags such as `--track-server`.

```bash
# Run locally
git clone https://github.com/ghostinator/open-vps-benchmark.git && sh open-vps-benchmark/scripts/benchmark.sh --accept-impact --install-tools

# Run, upload privately, e-mail yourself the report (you confirm by the link sent to you)
git clone https://github.com/ghostinator/open-vps-benchmark.git && sh open-vps-benchmark/scripts/benchmark.sh --accept-impact --install-tools \
  --consent-upload --email you@example.com --consent-email

# Run, upload and publish
git clone https://github.com/ghostinator/open-vps-benchmark.git && sh open-vps-benchmark/scripts/benchmark.sh --accept-impact --install-tools \
  --consent-upload --consent-publication
```

Uploads go to `https://vpsbench.sanluisvalley.industries`; choose another with `--server`. Add `--provider`, `--region`,
`--disk-dir /var/tmp` (needs 1 GiB free) or any other benchmark option. Results and their private credentials files are
kept in `~/.local/share/open-vps-benchmark/`.

**Chart one machine over time:** add `--track-server` (with `--consent-upload`). The client keeps a random secret in
`~/.config/open-vps-benchmark/series-token` and sends it with each upload; the server stores only its hash. The run
prints a private link, `https://…/#/series/<secret>`, that charts any test over time with a test and profile selector and lets you open, publish, add an e-mail report to or delete each run. Keep it secret like a password.
It shows private results too, so keep the link secret. It is not linked to an address or a person. Rankings use the grouping to count the machine once, so someone watching
them could work out that two of your published results are the same machine. Without the flag nothing is grouped.

### Messages and schedules

```bash
sh scripts/benchmark.sh --setup-notify     # creates ~/.config/open-vps-benchmark/notify.conf (mode 600)
sh scripts/benchmark.sh --test-notify      # after filling in the channels you want
sh scripts/benchmark.sh --accept-impact --consent-upload --notify --schedule weekly
sh scripts/benchmark.sh --unschedule
```

`--notify` sends a short summary to Slack (also Mattermost or Google Chat), Discord, Microsoft Teams (Workflows),
Telegram, ntfy, any webhook, and the full report through your own SMTP account. `--schedule daily|weekly|monthly` runs
once now, then installs a systemd timer with up to 6 hours of random delay; the command, consent flags included, is
written into the service file. As a non-root user also run `sudo loginctl enable-linger "$USER"`. Scheduled publication
is weekly or monthly only, and scheduled `--public-network` additionally needs `--accept-recurring-data-use`.
`--email` cannot be scheduled, because every server report needs its own confirmation click; for hands-off mail use
the SMTP settings. Schedule as your normal user: as root it is refused unless the clone, Python and the results folder
can only be changed by root.
Repeated disk tests add write wear. Scheduled runs use the code in your clone; `git pull` when you choose to update.

## Share it (optional, each step needs its own consent)

Upload privately, then publish and/or request an e-mail report, from the web page or `client/manage.py`
([docs/API.md](docs/API.md)). After an interactive upload the client prints a private management link
(`/#/manage/...`) that shows your full results table and has the Publish, e-mail and Delete buttons; scheduled runs
do not print it. On the private chart page, "Show" opens the full results table of any run.

## Run the server

[deploy/README.md](deploy/README.md) covers Compose, upgrades, rollback, TLS, Postal and backups. E-mail is
disabled by default and the worker does not start unless the `email` profile is selected. The operator
administration page (`/#/admin`) is off until `scripts/set-admin-token.sh` stores a token hash.

## Documentation

[Methodology](docs/METHODOLOGY.md) · [API](docs/API.md) · [Privacy](docs/PRIVACY.md) ·
[Security](docs/SECURITY.md) · [Decisions](docs/DECISIONS.md) · [Roadmap](docs/ROADMAP.md) · [Status and tests](docs/STATUS.md)
