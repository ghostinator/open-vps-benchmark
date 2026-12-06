# Methodology (scoring version 1, result schema 0.3.0)

All results are **self-reported and unverified**. The client runs on a machine the submitter controls.

## Profiles

| Profile | Seconds per sample | Samples | fio file | fio tests | iperf3 UDP |
|---|---|---|---|---|---|
| quick | 2 | 3 | 64 MiB | randread 4k, randwrite 4k, randrw 4k | no |
| standard | 5 | 3 | 128 MiB | quick + read 1m, write 1m | yes |
| extended | 15 | 5 | 256 MiB | standard + randread 64k | yes |

Only `extended` also runs tinymembench (once, several minutes).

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
| memory_sysbench_read / write | sysbench-memory-seq-1m-v1 | `sysbench memory --threads=1 --time=S --memory-block-size=1M --memory-total-size=1024T --memory-oper=read\|write --memory-access-mode=seq run` | MiB/s |
| memory_tinymembench (extended only) | tinymembench-v1 | `tinymembench` (no options; internal repetition) | `standard memcpy` and `standard memset` bytes/s; single and dual random-read time **added beyond L1** for a 64 MiB buffer, normal pages |
| disk_* | fio-q1-direct-v1 | `fio --name=ovb --filename=<scratch>/fio.dat --size=N --rw=R --bs=B --ioengine=sync --direct=1 --iodepth=1 --numjobs=1 --time_based=1 --runtime=S --group_reporting=1 --output-format=json --eta=never` | IOPS, bandwidth, completion latency p50/p95/p99 |
| disk_randrw_4k | fio-randrw-4k-70read-q1-v1 | as above with `--rw=randrw --rwmixread=70` | read_* and write_* |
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

* **No composite score.** Weighting unlike measurements hides the trade-offs and invites gaming.
* A leaderboard ranks one value of one metric, within one method version and one profile, by the median.
  Public-server network tests are the exception to the profile rule (see above).
* `network_public_*` metrics are ranked and compared per location, with all profiles together (the test is identical). `network_tcp_*` and `network_udp_*` (your own
  `--network-host`) are published but never ranked, nor compared as percentages in the web UI: endpoints differ.
* History buckets public results by **week of publication**. It describes the submission population,
  not one machine over time. To track your own machine, keep result files and run `client/manage.py compare`.

## Known limitations

* Provider, region, hardware and every number are claims. Nothing detects fabricated or repeated submissions.
* A machine that publishes on a schedule appears once per run, in rankings and history alike. The client only allows
  weekly or monthly scheduled publication, which the server does not enforce.
* The optional network lookup (`--detect-network`) runs on the submitter's machine, so it can be forged too. It names
  who announces the IP address, which need not be the company you buy the server from; a VPN or proxy changes it.
  Source: [RIPEstat](https://stat.ripe.net/), RIPE NCC, under its
  [terms](https://www.ripe.net/about-us/legal/ripestat-service-terms-and-conditions): attribution is required, and
  commercial use or redistribution needs RIPE NCC's written permission.
* Ranking does not separate tool builds: OpenSSL releases, CPU features and zlib vs zlib-ng change results.
  The tool version is published next to each result.
* fio files are small and queue depth is 1; hypervisor or controller caches can dominate. Not a durability or
  sustained-write test. Time-based writes add wear and can disturb production I/O.
* Neither sysbench nor tinymembench is STREAM. Latency needs the `extended` profile; on CPUs whose last-level
  cache approaches or exceeds 64 MiB it does not reflect DRAM latency.
* `--network-host` iperf3 is single-stream; DNS/TLS timings include the path to an arbitrary host.
* Public servers are shared and some are 1 Gbit/s (sin). One 10-second pass has no variation figure, and load, time of
  day and routing can change results several-fold. A faster client than the server measures the server. IPv4 only.
* Geekbench and YABS disk/network tests are not integrated.
