# Methodology (scoring version 2, result schema 0.3.0)

All results are **self-reported and unverified**. The client runs on a machine the submitter controls.

## Profiles

| Profile | Seconds per sample | Samples | fio file | fio tests | iperf3 UDP |
|---|---|---|---|---|---|
| quick | 2 | 3 | 64 MiB | randread 4k (queue depth 1 and 32), randwrite 4k, randrw 4k, synced write 4k | no |
| standard | 5 | 3 | 128 MiB | quick + read 1m, write 1m | yes |
| extended | 15 | 5 | 256 MiB | standard + randread 64k | yes |

Only `extended` also runs tinymembench (once, several minutes). `standard` and `extended` also run `cpu_sustained`:
six back-to-back all-thread sysbench runs of one sample length each (30 s and 90 s). Every profile runs the workload
tests below, spending half a sample's seconds on each part, in one pass for `quick`, 3 for `standard` and 5 for
`extended` (`workload_tls_signing` never more than 3). Added run time: `quick` about 25 s (measured on a Mac), `standard`
about 2.5 minutes and `extended` about 8 minutes (calculated from the sample lengths, not measured), including `cpu_sustained`.
`disk_randread_4k_qd32` adds about 6 s to `quick`, 15 s to `standard` and 75 s to `extended` when disk tests run
(calculated, not measured).
The server tests add about 6 minutes more to `extended` (nginx 5 passes, PostgreSQL 10 passes plus loading, Redis 5 passes).

`cpu_python_sha256` always takes 3 samples. Each record stores the median of every value, the samples of the
primary value, their coefficient of variation (population standard deviation / mean), the tool version and the
command (scratch path, target host and port replaced by placeholders). Load average and Linux CPU steal are
recorded across the whole run, as are the hottest thermal zone before and after where the system exposes one
(private; usually absent on virtual machines).

## Commands and method versions

| Metric | Method version | Command / procedure | Primary value |
|---|---|---|---|
| cpu_sysbench_single / multi | sysbench-cpu-prime20000-v1 | `sysbench cpu --threads=1\|nproc --time=S --cpu-max-prime=20000 run` | events/s |
| cpu_openssl_aes256gcm | openssl-aes256gcm-16k-v1 | `openssl speed -mr -elapsed -seconds S -bytes 16384 -evp aes-256-gcm` (single process) | bytes/s |
| cpu_zlib | zlib-level6-v1 | Python `zlib.compress(level=6)` on a fixed pseudo-random word corpus (seed 1), one thread | input bytes/s |
| cpu_sustained | sysbench-cpu-prime20000-sustained-v1 | six consecutive `sysbench cpu --threads=<all> --time=S --cpu-max-prime=20000 run`, no repeats | last two slices / first two slices (`sustained_fraction`), plus both averages in events/s; the six rates are the samples |
| workload_sqlite_queries | sqlite-memory-queries-v1 | Python `sqlite3`, `:memory:`, 20,000 users and 100,000 orders (seed 3). Lookups: one statement doing 50,000 primary-key lookups. Aggregates: join of orders to users over 400 users with count and sum, one statement per query | lookups/s; aggregate queries/s |
| workload_sqlite_commits | sqlite-wal-full-sync-commit-v1 | in a scratch directory under `--disk-dir`: `journal_mode=WAL`, `synchronous=FULL`, `fullfsync=ON` (macOS), then repeatedly `BEGIN IMMEDIATE`, insert a 200-byte row, `COMMIT` | commits/s; commit latency p50, p99 |
| workload_tls_signing | openssl-speed-tls-handshake-ops-v1 | `openssl speed -mr -elapsed -seconds 1 rsa2048 ecdsap256 ecdhx25519` (single process, at most 3 passes), read from the `+DTP`/`+R` lines | RSA-2048 and ECDSA P-256 signatures/s, X25519 exchanges/s |
| workload_compression | xz-bzip2-weblog-v1 | Python `lzma.compress` (preset 6) and `bz2.compress` (level 9) of a fixed 1.2 MiB generated web access log (seed 2) | input bytes/s |
| workload_nginx_static (`extended`) | nginx-wrk-static-1k-v1 | nginx on 127.0.0.1 (random port, `worker_processes` = vCPUs, `sendfile on`, no access log) serving a 1,060-byte HTML file; `wrk -t <min(vCPUs,4)> -c 64 -d S --latency http://127.0.0.1:<port>/index.html` | requests/s; latency p50, p99 |
| workload_postgresql (`extended`, needs `--disk-dir`) | pgbench-tpcb-select-scale10-v1 | throwaway cluster in the scratch directory, unix socket only: `fsync=on synchronous_commit=on full_page_writes=on shared_buffers=128MB max_wal_size=512MB max_connections=20`; `pgbench -i -s 10`, then `pgbench -n -c 8 -j <min(vCPUs,4)> -T S` (TPC-B-like) and the same with `-S` (select only) | transactions/s; selects/s; average transaction time |
| workload_redis (`extended`) | redis-benchmark-set-get-v1 | Redis on a unix socket (`--save "" --appendonly no`); `redis-benchmark -t set,get -n 200000 -c 50 --csv` | writes/s; reads/s |
| workload_web_app (exploratory, private) | python-request-mix-v1 | per request: `json.loads` of a 1 KB body, route match over 5 patterns, e-mail regex, escape and template 20 rows, `json.dumps` | requests/s |
| workload_process_spawn (exploratory, private) | spawn-true-and-pipe-pingpong-v1 | `subprocess.run(['true'])`; and one byte passed back and forth between two forked processes over pipes | programs/s; messages/s (two per round trip) |
| memory_sysbench_read / write | sysbench-memory-seq-1m-v1 | `sysbench memory --threads=1 --time=S --memory-block-size=1M --memory-total-size=1024T --memory-oper=read\|write --memory-access-mode=seq run` | MiB/s |
| memory_tinymembench (extended only) | tinymembench-v1 | `tinymembench` (no options; internal repetition) | `standard memcpy` and `standard memset` bytes/s; single and dual random-read time **added beyond L1** for a 64 MiB buffer, normal pages |
| disk_* | fio-q1-direct-v1 | `fio --name=ovb --filename=<scratch>/fio.dat --size=N --rw=R --bs=B --ioengine=sync --direct=1 --iodepth=1 --numjobs=1 --time_based=1 --runtime=S --group_reporting=1 --output-format=json --eta=never` | IOPS, bandwidth, completion latency p50/p95/p99 |
| disk_randread_4k_qd32 | fio-libaio-q32-direct-v1 | as disk_* with `--rw=randread --bs=4k --ioengine=libaio --iodepth=32`: 32 reads in flight, Linux only (skipped elsewhere) | IOPS, bandwidth, completion latency |
| disk_randrw_4k | fio-randrw-4k-70read-q1-v1 | as above with `--rw=randrw --rwmixread=70` | read_* and write_* |
| disk_syncwrite_4k | fio-fsync-write-4k-q1-v1 | as above with `--rw=randwrite --bs=4k --fsync=1`: an fsync after every write | IOPS is write-plus-flush cycles per second; latency percentiles are the flush (fsync) time, from fio's `sync` block. The other disk tests use direct I/O but never flush, so a volume that is quick to accept writes and slow to make them durable looks fast there and slow here, and in SQLite and PostgreSQL commits |
| network_tcp_{upload,download}_{ipv4,ipv6} | iperf3-tcp-single-stream-v1 | `iperf3 -c <target> -p <port> -t S -J -4\|-6 [-R]` | receiver bits/s; sender retransmits; mean RTT (Linux only) |
| network_public_{location}_tcp_{upload,download}_ipv4 | iperf3-public-{location}-{operator}-tcp8-v1 | `iperf3 -c <public server> -p <port> -t 10 -J --connect-timeout 5000 -4 -P 8 [-R]`, one pass | as above, summed over 8 streams; RTT averaged |
| network_public_{iad,lax,ams}_udp_ipv4 | iperf3-public-{location}-clouvider-udp10m-v1 | as above with `-u -b 10M`, one pass | jitter, loss % |
| network_udp_ipv4 | iperf3-udp-10mbit-v1 | `iperf3 ... -4 -u -b 10M` | jitter, loss % |
| network_dns (private) | dns-getaddrinfo-v1 | time of `getaddrinfo(target)`, resolver cache included | ms |
| network_tls (private) | tls-handshake-v1 | TLS handshake after TCP connect to `--tls-host`, certificate verified | ms |
| cpu_steal | proc-stat-systemwide-v1 | steal / total jiffies from `/proc/stat` over the run | fraction |
| cpu_python_sha256 (exploratory, private) | python-sha256-loop-v1 | SHA-256 of a 72 KiB buffer in a Python loop | iterations/s |
| memory_page_touch (exploratory, private) | python-page-touch-v1 | write one byte per 4 KiB page | pages/s |
| yabs (private) | yabs-system-info-only-v1 | `yabs.sh -f -i -g -n -w out.json` from a local script matching `--yabs-sha256` | system information |

Changing a command or parser requires a new method version in `client/standard.py` and `api/models.py`.

## Workload tests

The `workload_*` tests are small programs written for this project that do what a server does: answer database
queries, commit transactions to disk, set up HTTPS connections, compress logs, handle web requests, start programs.
They are stand-ins for the real PostgreSQL, nginx or mail software, not measurements of them. Using SQLite and
Python's standard library means no extra package and the same code everywhere.

* `workload_sqlite_commits` is a storage test as much as a database one: every commit waits for the disk. It writes
  a few megabytes to a scratch directory under `--disk-dir` and removes it. On tmpfs or a ramdisk the commit rate is
  meaningless, as with fio. It needs the same 1 GiB of free space as the fio tests.
* The SQLite and Python versions are stored as each record's tool version; different SQLite builds differ by tens of
  percent.
* The `extended` profile also starts real nginx, PostgreSQL and Redis if they are installed (`scripts/benchmark.sh
  --install-servers` adds them on Debian or Ubuntu). Each runs from a private temporary directory, as `nobody` when the
  client runs as root (and then the directory must be reachable by that user: use `/var/tmp`, not a folder under `/root`),
  and is always stopped afterwards. Only nginx opens a port, on 127.0.0.1, serving one static file for a few seconds;
  PostgreSQL and Redis use unix sockets in a directory only that user can enter. PostgreSQL needs `--disk-dir` with 2 GiB
  free and uses about 160 MB of it plus write-ahead log. It also needs about 1 GiB of memory.
* The server versions come from the operating system (nginx 1.24 to 1.26, PostgreSQL 16 to 17, Redis 7 to 8 so far)
  and decide a lot; they are stored with each result and rankings mix them.
* `workload_web_app` and `workload_process_spawn` depend on the Python interpreter and the operating system image, so
  like `cpu_python_sha256` they stay in your own report and are never published or ranked.
* `workload_tls_signing` parses OpenSSL 3.0.13 (Ubuntu 24.04), 3.5.10 (Debian 13) and 4.1.1 (macOS, Homebrew). LibreSSL
  is skipped; an unrecognised layout is recorded as failed.

## Public network servers

`--public-network --accept-data-use` runs against this fixed list, one test at a time, in any profile. It is never
fetched at run time and cannot be pointed elsewhere. The servers belong to third parties, see your IP address, and
were picked from the community list at github.com/R0GGER/public-iperf3-servers.

| Location | TCP host (ports) | UDP host (ports) |
|---|---|---|
| nyc (New York) | speedtest.nyc1.us.leaseweb.net (5201-5210) | none answered |
| iad (Ashburn, Virginia) | — | ash.speedtest.clouvider.net (5200-5209) |
| lax (Los Angeles) | la.speedtest.clouvider.net (5200-5209) | same host |
| ams (Amsterdam) | iperf-ams-nl.eranium.net (5201-5210) | ams.speedtest.clouvider.net (5200-5209) |
| sin (Singapore) | sgp.proof.ovh.net (5201-5210) | none answered (refused) |

Up to three random ports are tried when a server is busy or a port is not listening. Any other error records a
failed measurement. A full run is about 80 seconds of TCP at line rate (up to 10 GB at 1 Gbit/s) plus a little UDP.
Replacing a server changes its operator tag in the method version, so old and new results are never ranked together.

## Scoring and ranking

Scoring version 2 added the one-entry-per-tracked-machine rule and the per-price ranking.

* A machine uploaded with `--track-server` appears **once** in a ranking, represented by its newest uploaded result
  among those that are published and match the test and filters. Newest, not best, so repeating a run until it gets
  lucky does not help. Results uploaded without the flag cannot be grouped and each count. History is not grouped: it
  describes what was published.
* Rankings can be narrowed by vCPU count (exact) and RAM (a range in GiB). RAM is what the operating system reports,
  rounded, so a plan sold as 8 GB may show 7 or 8: filter a range.
* **Per price** (`per_price=USD`) divides one measured value by the monthly price the submitter typed, for results in
  that currency only, and only where higher is better. Currencies are never converted. It is one measurement over a
  claimed price, not a composite score, and the price is as easy to fake as the provider name.
* **No composite score.** Weighting unlike measurements hides the trade-offs and invites gaming.
* A leaderboard ranks one value of one metric, within one method version and one profile, by the median.
  Public-server network tests are the exception to the profile rule (see above).
* `network_public_*` metrics are ranked and compared per location, with all profiles together (the test is identical). `network_tcp_*` and `network_udp_*` (your own
  `--network-host`) are published but never ranked, nor compared as percentages in the web UI: endpoints differ.
* History buckets public results by **week of publication**. It describes the submission population,
  not one machine over time. To track your own machine, keep result files and run `client/manage.py compare`.

## Known limitations

* Provider, region, hardware and every number are claims. Nothing detects fabricated or repeated submissions.
* A machine that publishes on a schedule appears once per run in history, and in rankings too unless it uses
  `--track-server`. The client only allows weekly or monthly scheduled publication, which the server does not enforce.
* Plan names and prices are typed by the submitter and never checked.
* The optional network lookup (`--detect-network`) runs on the submitter's machine, so it can be forged too. It names
  who announces the IP address, which need not be the company you buy the server from; a VPN or proxy changes it.
  Source: [RIPEstat](https://stat.ripe.net/), RIPE NCC, under its
  [terms](https://www.ripe.net/about-us/legal/ripestat-service-terms-and-conditions): attribution is required, and
  commercial use or redistribution needs RIPE NCC's written permission.
* `cpu_sustained` shows throttling and noisy neighbours over 30 to 90 seconds. It does not drain the CPU credits of
  burstable plans, which can last much longer; a ratio near 100% does not prove a plan is unthrottled.
* Ranking does not separate tool builds: OpenSSL releases, CPU features and zlib vs zlib-ng change results.
  The tool version is published next to each result.
* fio files are small and every test but `disk_randread_4k_qd32` uses queue depth 1; hypervisor or controller caches can dominate. Not a durability or
  sustained-write test. Time-based writes add wear and can disturb production I/O.
* Neither sysbench nor tinymembench is STREAM. Latency needs the `extended` profile; on CPUs whose last-level
  cache approaches or exceeds 64 MiB it does not reflect DRAM latency.
* `--network-host` iperf3 is single-stream; DNS/TLS timings include the path to an arbitrary host.
* Public servers are shared and some are 1 Gbit/s (sin). One 10-second pass has no variation figure, and load, time of
  day and routing can change results several-fold. A faster client than the server measures the server. IPv4 only.
* Geekbench and YABS disk/network tests are not integrated.
