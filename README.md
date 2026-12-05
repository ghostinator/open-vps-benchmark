# Open VPS Benchmark

Local-first VPS benchmarking with consented private uploads, anonymous publication and open methodology.
**Pre-release:** launch work is still open. See [docs/STATUS.md](docs/STATUS.md) for what is tested.

## Run a benchmark (local only)

Python 3.9+ and no packages. `openssl`, `sysbench`, `fio`, `iperf3` and (extended profile, adds several minutes)
`tinymembench` are used if installed; nothing is installed for you.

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
Singapore), which see your IP address; it can transfer many gigabytes and its results are ranked per location. Add `--provider` and `--region` to label a result. The benchmark never uploads or
e-mails. Avoid critical production servers without a maintenance window.

Optional YABS integration needs a separately obtained, inspected local script and its SHA-256
(`--yabs-script`, `--yabs-sha256`); it collects system information only (`-f -i -g -n`). This is not a sandbox.

## Share it (optional, each step needs its own consent)

Upload privately, then publish and/or request an e-mail report, from the web page or `client/manage.py`
([docs/API.md](docs/API.md)).

## Run the server

[deploy/README.md](deploy/README.md) covers Compose, upgrades, rollback, TLS, Postal and backups. E-mail is
disabled by default and the worker does not start unless the `email` profile is selected.

## Documentation

[Methodology](docs/METHODOLOGY.md) · [API](docs/API.md) · [Privacy](docs/PRIVACY.md) ·
[Security](docs/SECURITY.md) · [Decisions](docs/DECISIONS.md) · [Roadmap](docs/ROADMAP.md) · [Status and tests](docs/STATUS.md)
