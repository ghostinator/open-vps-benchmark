#!/usr/bin/env python3
"""Local-first VPS benchmark. Standard library only; optional openssl, sysbench, tinymembench, fio and iperf3."""
import argparse, datetime, hashlib, json, os, pathlib, platform, re, shutil, subprocess, sys, tempfile, time, uuid, zlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import standard

DISK_QUICK = ('disk_randread_4k', 'disk_randread_4k_qd32', 'disk_randwrite_4k', 'disk_randrw_4k', 'disk_syncwrite_4k')
DISK_STANDARD = DISK_QUICK + ('disk_read_1m', 'disk_write_1m')
PROFILES = {
    'quick': {'seconds': 2, 'repeats': 3, 'disk_mib': 64, 'memory_mib': 32, 'disk': DISK_QUICK, 'udp': False, 'tinymembench': False, 'sustained': 0, 'workload_repeats': 1, 'servers': False},
    'standard': {'seconds': 5, 'repeats': 3, 'disk_mib': 128, 'memory_mib': 64, 'disk': DISK_STANDARD, 'udp': True, 'tinymembench': False, 'sustained': 6, 'workload_repeats': 3, 'servers': False},
    'extended': {'seconds': 15, 'repeats': 5, 'disk_mib': 256, 'memory_mib': 128, 'disk': DISK_STANDARD + ('disk_randread_64k',), 'udp': True, 'tinymembench': True, 'sustained': 6, 'workload_repeats': 5, 'servers': True},
}
LIMITATIONS = ['Results are self-reported and unverified',
               'cpu_python_sha256, memory_page_touch, workload_web_app and workload_process_spawn are exploratory and not comparable across systems',
               'Most workload tests are small stand-ins written for this project; only nginx, PostgreSQL and Redis (extended profile, when installed) are the real software. SQLite commits and PostgreSQL depend on the scratch directory',
               'Memory latency only in the extended profile with tinymembench; neither memory tool is STREAM',
               'Disk tests may affect production I/O and see provider caches',
               'Results from --network-host are not comparable across endpoints; public-server results only within one location and are noisy',
               'YABS integration is restricted to system information']


PUBLIC_HOSTS = {s[1] for s in (*standard.PUBLIC_SERVERS.values(), *standard.UDP_SERVERS.values())}
DATA_WARNING = (f'--public-network sends traffic to {len(PUBLIC_HOSTS)} third-party iperf3 servers, which see this '
                'machine\'s IP address. About 80 seconds of transfer at full line rate: roughly 1 GB per 100 Mbit/s '
                'of bandwidth (up to 10 GB at 1 Gbit/s, 100 GB at 10 Gbit/s). Check your data allowance.')


def python_sha256(cfg):
    payload = b'open-vps-benchmark' * 4096

    def once():
        start, n = time.monotonic(), 0
        while time.monotonic() - start < cfg['seconds']:
            hashlib.sha256(payload).digest()
            n += 1
        return {'iterations_per_second': n / (time.monotonic() - start)}

    return standard.measure('python-sha256-loop-v1', 3, once, 'iterations_per_second')


def page_touch(cfg):
    method = 'python-page-touch-v1'
    size = cfg['memory_mib'] * 1048576
    try:
        data = bytearray(size)
    except MemoryError:
        return standard.skipped(method, 'insufficient_memory')

    def once():
        start = time.monotonic()
        for i in range(0, size, 4096):
            data[i] = i % 251
        return {'pages_per_second': (size // 4096) / (time.monotonic() - start)}

    return standard.measure(method, cfg['repeats'], once, 'pages_per_second')


def cpu_steal():
    try:
        line = next(x for x in pathlib.Path('/proc/stat').read_text().splitlines() if x.startswith('cpu '))
        a = list(map(int, line.split()[1:]))
        return (a[7], sum(a)) if len(a) > 7 else None
    except (OSError, ValueError, StopIteration):
        return None


def temperature(root='/sys/class/thermal'):
    """Hottest thermal zone in Celsius, or None. Most virtual machines expose none."""
    readings = []
    for path in pathlib.Path(root).glob('thermal_zone*/temp'):
        try:
            value = int(path.read_text()) / 1000
        except (OSError, ValueError):
            continue
        if 0 <= value <= 200:
            readings.append(value)
    return max(readings, default=None)


def yabs(script, sha256, work, seconds):
    method = 'yabs-system-info-only-v1'
    if not script:
        return standard.skipped(method, 'verified_local_yabs_not_configured')
    path = pathlib.Path(script).resolve(strict=True)
    if not sha256 or not re.fullmatch(r'[0-9a-fA-F]{64}', sha256):
        raise ValueError('valid --yabs-sha256 required')
    content = path.read_bytes()
    actual = hashlib.sha256(content).hexdigest()
    if actual != sha256.lower():
        raise ValueError('YABS checksum mismatch')
    verified = pathlib.Path(work) / 'yabs.sh'
    verified.write_bytes(content)  # execute exactly the bytes that were hashed
    outfile = pathlib.Path(work) / 'yabs.json'
    # -f -i -g disables fio, iperf and Geekbench; -n disables geolocation. External tests are not implicitly enabled.
    try:
        standard.execute(['bash', str(verified), '-f', '-i', '-g', '-n', '-w', str(outfile)], max(90, seconds + 30))
        data = json.loads(outfile.read_text())
        if not isinstance(data, dict):
            raise ValueError('YABS output is not an object')
        return {'status': 'ok', 'method': method, 'script_sha256': actual, 'data': data}
    except standard.FAILURES as exc:
        return {'status': 'failed', 'method': method, 'reason': str(exc)[:300]}


def system_info():
    info = {'architecture': standard.clean(platform.machine(), 40), 'os': standard.clean(platform.system(), 40),
            'os_release': standard.clean(platform.release(), 80), 'vcpu_count': os.cpu_count() or 1}
    try:
        info['ram_bytes'] = os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES')
    except (ValueError, OSError, AttributeError):
        pass
    try:
        model = re.search(r'^model name\s*:\s*(.+)$', pathlib.Path('/proc/cpuinfo').read_text(), re.M)[1]
    except (OSError, TypeError):
        model = platform.processor()
    if model:
        info['cpu_model'] = standard.clean(model, 80, extra='@/')
    if shutil.which('systemd-detect-virt'):
        p = subprocess.run(['systemd-detect-virt'], capture_output=True, text=True, timeout=10, check=False)
        if p.stdout.strip():
            info['virtualization'] = standard.clean(p.stdout, 40)
    return info


def collect(a, cfg):
    s, n = cfg['seconds'], cfg['repeats']
    metrics = {
        'cpu_python_sha256': python_sha256(cfg),
        'cpu_openssl_aes256gcm': standard.openssl_aes(s, n),
        'cpu_zlib': standard.zlib_compress(s, n),
        'cpu_sysbench_single': standard.sysbench_cpu(s, n, 1),
        'cpu_sysbench_multi': standard.sysbench_cpu(s, n, os.cpu_count() or 1),
        'memory_page_touch': page_touch(cfg),
        'memory_sysbench_read': standard.sysbench_memory('read', s, n),
        'memory_sysbench_write': standard.sysbench_memory('write', s, n),
    }
    if cfg['tinymembench']:
        metrics['memory_tinymembench'] = standard.tinymembench()
    if cfg['sustained']:
        metrics['cpu_sustained'] = standard.sysbench_sustained(s, cfg['sustained'], os.cpu_count() or 1)
    w = cfg['workload_repeats']  # one pass in quick keeps it quick
    if cfg['servers']:  # real nginx, PostgreSQL and Redis on loopback, only when installed; see docs/METHODOLOGY.md
        metrics.update({'workload_nginx_static': standard.nginx_static(s, w), 'workload_postgresql': standard.postgresql(a.disk_dir, s, w),
                        'workload_redis': standard.redis(s, w)})
    metrics.update({
        'workload_sqlite_queries': standard.sqlite_queries(s, w),
        'workload_sqlite_commits': standard.sqlite_commits(a.disk_dir, s, w),
        'workload_tls_signing': standard.openssl_tls_signing(s, w),
        'workload_compression': standard.compression(s, w),
        'workload_web_app': standard.web_app(s, w),
        'workload_process_spawn': standard.process_spawn(s, w),
    })
    for name in cfg['disk']:
        metrics[name] = standard.fio(a.disk_dir, name, s, cfg['disk_mib'], n)
    host, port = a.network_host, a.network_port
    for family, ipv6 in (('ipv4', False), ('ipv6', True)):
        if ipv6 and not a.network_ipv6:
            continue
        metrics[f'network_tcp_upload_{family}'] = standard.iperf_tcp(host, port, s, n, False, ipv6)
        metrics[f'network_tcp_download_{family}'] = standard.iperf_tcp(host, port, s, n, True, ipv6)
    if host:
        if cfg['udp']:
            metrics['network_udp_ipv4'] = standard.iperf_udp(host, port, s, n)
        metrics['network_dns'] = standard.dns_lookup(host, n)
    if a.tls_host:
        metrics['network_tls'] = standard.tls_handshake(a.tls_host, a.tls_port, n)
    if a.public_network:
        metrics.update(standard.public_network())
    return metrics


def parser():
    p = argparse.ArgumentParser(description='Local-only Open VPS Benchmark client; never uploads or emails')
    p.add_argument('--profile', choices=PROFILES, default='quick')
    p.add_argument('--output', default='benchmark-result.json')
    p.add_argument('--provider', help='Self-reported provider name')
    p.add_argument('--region', help='Self-reported region')
    p.add_argument('--plan', help="Self-reported name of the provider's plan")
    p.add_argument('--price-month', type=float, help='What you pay per month, with --currency')
    p.add_argument('--currency', type=str.upper, help='Three-letter code for --price-month, such as USD or EUR')
    p.add_argument('--detect-network', action='store_true',
                   help="Explicit opt-in: ask RIPEstat (stat.ripe.net) which network this machine's public IP belongs to. "
                        'RIPE NCC sees the address; only the AS number and operator name are saved')
    p.add_argument('--disk-dir', help='Explicit opt-in to bounded-size fio and SQLite writes in this directory')
    p.add_argument('--network-host', help='Explicit opt-in to iperf3 traffic to this server (you must be authorized)')
    p.add_argument('--network-port', type=int, default=5201)
    p.add_argument('--network-ipv6', action='store_true', help='Also run iperf3 over IPv6')
    p.add_argument('--public-network', action='store_true',
                   help='Explicit opt-in to iperf3 tests against a fixed list of public servers (uses much data)')
    p.add_argument('--accept-data-use', action='store_true', help='Acknowledge the data used by --public-network')
    p.add_argument('--tls-host', help='Explicit opt-in to TLS handshake timing against this host')
    p.add_argument('--tls-port', type=int, default=443)
    p.add_argument('--yabs-script', help='Previously downloaded, reviewed local YABS script')
    p.add_argument('--yabs-sha256', help='Expected SHA256 of local YABS script')
    p.add_argument('--accept-impact', action='store_true', help='Acknowledge CPU/memory resource impact')
    return p


def main(argv=None):
    p = parser()
    a = p.parse_args(argv)
    if not a.accept_impact:
        p.error('Resource impact approval required: --accept-impact')
    if a.public_network and not a.accept_data_use:
        p.error(DATA_WARNING + ' Add --accept-data-use to proceed.')
    if not (1 <= a.network_port <= 65535 and 1 <= a.tls_port <= 65535):
        p.error('Invalid port')
    for host in (a.network_host, a.tls_host):
        if host and not re.fullmatch(r'[A-Za-z0-9_:][A-Za-z0-9._:-]{0,252}', host):  # never starts with '-'
            p.error('Invalid host name or address')
    for value in (a.provider, a.region, a.plan):
        if value and not re.fullmatch(r'[A-Za-z0-9 ._,()+&-]{1,40}', value):
            p.error('--provider/--region/--plan: up to 40 letters, digits, spaces or . , _ ( ) + & -')
    if (a.price_month is None) != (a.currency is None):
        p.error('--price-month and --currency go together')
    if a.currency is not None and not (0 < a.price_month <= 1e8 and re.fullmatch(r'[A-Z]{3}', a.currency)):
        p.error('--price-month must be above 0, and --currency a three-letter code such as USD')
    if a.yabs_sha256 and not a.yabs_script:
        p.error('YABS checksum supplied without script')
    output = pathlib.Path(a.output)
    if output.exists():
        p.error('Output exists; will not overwrite')
    cfg = PROFILES[a.profile]
    print('Benchmarking locally. The benchmark itself uploads and e-mails nothing.', flush=True)
    if a.public_network:
        print(DATA_WARNING, flush=True)
    network = None
    if a.detect_network:
        network = standard.network_operator()
        print(f"Network lookup: AS{network['network_asn']} {network.get('network_name', '')}" if network
              else 'Network lookup failed; continuing without it.', flush=True)
    with tempfile.TemporaryDirectory(prefix='ovb-yabs-') as td:
        # Verify YABS first so a bad checksum fails before minutes of load.
        yabs_record = yabs(a.yabs_script, a.yabs_sha256, td, cfg['seconds'])
    load = lambda: list(os.getloadavg()) if hasattr(os, 'getloadavg') else []
    load_before, heat_before, steal_before, began = load(), temperature(), cpu_steal(), time.monotonic()
    metrics = collect(a, cfg)
    steal_after, duration = cpu_steal(), time.monotonic() - began
    if steal_before and steal_after and steal_after[1] > steal_before[1]:
        fraction = max(0, steal_after[0] - steal_before[0]) / (steal_after[1] - steal_before[1])
        metrics['cpu_steal'] = {'status': 'ok', 'method': 'proc-stat-systemwide-v1', 'values': {'fraction': fraction}}
    else:
        metrics['cpu_steal'] = {'status': 'unavailable'}
    metrics['yabs'] = yabs_record
    tools = {'python': standard.clean(platform.python_version()), 'zlib': standard.clean(zlib.ZLIB_RUNTIME_VERSION)}
    tools.update({t: v for t in ('openssl', 'sysbench', 'fio', 'iperf3') if (v := standard.tool_version(t))})
    result = {'schema_version': '0.3.0', 'run_id': str(uuid.uuid4()),
              'timestamp_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'profile': a.profile,
              'duration_seconds': duration, 'system': system_info(),
              'load': {'before': load_before, 'after': load(), 'temperature_before_c': heat_before, 'temperature_after_c': temperature()},
              'tools': tools, 'metrics': metrics,
              'consent': {'resource_impact_approved': True, 'upload_approved': False, 'publication_approved': False, 'email_approved': False},
              'limitations': LIMITATIONS}
    if network:
        result['system'].update(network)
    if a.provider:
        result['provider'] = a.provider
    if a.region:
        result['region'] = a.region
    if a.plan:
        result['plan'] = a.plan
    if a.currency:
        result.update(price_month=a.price_month, currency=a.currency)
    fd = os.open(str(output), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(result, f, indent=2, allow_nan=False)
        f.write('\n')
    print('Saved:', output, '(local only)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
