"""Standardized measurement modules. Standard library only; external tools are optional and never installed.

Every module returns one metric record: status, method version, median values, raw samples of the primary
value, coefficient of variation, tool version and the exact command (private paths and hosts redacted).
Changing a command or a parser requires a new method version.
"""
import http.client, ipaddress, json, pathlib, random, re, shutil, socket, ssl, statistics, subprocess, sys, tempfile, time
import urllib.request, zlib

# name -> (fio --rw, --bs)
FIO_TESTS = {'disk_randread_4k': ('randread', '4k'), 'disk_randwrite_4k': ('randwrite', '4k'),
             'disk_randrw_4k': ('randrw', '4k'), 'disk_read_1m': ('read', '1m'), 'disk_write_1m': ('write', '1m'),
             'disk_randread_64k': ('randread', '64k')}
FAILURES = (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError, KeyError, IndexError, TypeError, StopIteration)


def execute(args, timeout):
    p = subprocess.run(args, timeout=timeout, capture_output=True, text=True, check=False)
    if p.returncode:
        raise RuntimeError(f'{args[0]} exited {p.returncode}: {(p.stderr or p.stdout)[:200]}')
    return p.stdout


def clean(text, limit=60, extra=''):
    """Reduce environment strings to the character set the server accepts."""
    return re.sub(r'[^A-Za-z0-9 ._()+' + extra + r'-]', '', str(text)).strip()[:limit]


def tool_version(tool):
    if not shutil.which(tool):
        return None
    try:
        out = execute([tool, 'version' if tool == 'openssl' else '--version'], 10)
        line = out.splitlines()[0]
        if tool == 'openssl':
            line = line.split(' (Library:')[0]  # repeats the version and would be truncated
        return clean(line, extra=':') or None
    except FAILURES:
        return None


def skipped(method, reason):
    return {'status': 'skipped', 'method': method, 'reason': reason}


def measure(method, repeats, once, primary, command=None, version=None):
    try:
        runs = [once() for _ in range(repeats)]
        samples = [r[primary] for r in runs]
        values = {k: statistics.median(r[k] for r in runs if k in r) for k in {k for r in runs for k in r}}
        mean = statistics.mean(samples)
        # One sample says nothing about variation.
        variation = None if len(samples) < 2 else statistics.pstdev(samples) / mean if mean else 0.0
    except FAILURES as exc:
        return {'status': 'failed', 'method': method, 'reason': str(exc)[:300]}
    record = {'status': 'ok', 'method': method, 'values': values, 'samples': samples,
              'coefficient_of_variation': variation}
    if command:
        record['command'] = command
    if version:
        record['tool_version'] = version
    return record


# ---- CPU and memory --------------------------------------------------------------------------

def parse_sysbench_cpu(text):
    return {'events_per_second': float(re.search(r'events per second:\s*([\d.]+)', text)[1])}


def sysbench_cpu(seconds, repeats, threads):
    method = 'sysbench-cpu-prime20000-v1'
    if not shutil.which('sysbench'):
        return skipped(method, 'sysbench_not_installed')
    cmd = ['sysbench', 'cpu', f'--threads={threads}', f'--time={seconds}', '--cpu-max-prime=20000', 'run']
    return measure(method, repeats, lambda: parse_sysbench_cpu(execute(cmd, seconds + 30)),
                   'events_per_second', cmd, tool_version('sysbench'))


def parse_openssl(text):
    # Machine-readable line: +F:<id>:<name>:<bytes per second>
    line = next(x for x in text.splitlines() if x.startswith('+F:'))
    return {'bytes_per_second': float(line.split(':')[-1])}


def openssl_aes(seconds, repeats):
    method = 'openssl-aes256gcm-16k-v1'
    if not shutil.which('openssl'):
        return skipped(method, 'openssl_not_installed')
    cmd = ['openssl', 'speed', '-mr', '-elapsed', '-seconds', str(seconds), '-bytes', '16384', '-evp', 'aes-256-gcm']
    return measure(method, repeats, lambda: parse_openssl(execute(cmd, seconds + 30)),
                   'bytes_per_second', cmd, tool_version('openssl'))


def zlib_compress(seconds, repeats):
    rng = random.Random(1)
    words = [bytes(rng.choices(range(97, 123), k=rng.randint(3, 9))) for _ in range(2048)]
    data = b' '.join(rng.choices(words, k=40000))  # deterministic, compressible, ~280 KiB

    def once():
        start, done = time.perf_counter(), 0
        while time.perf_counter() - start < seconds:
            zlib.compress(data, 6)
            done += len(data)
        return {'bytes_per_second': done / (time.perf_counter() - start)}

    return measure('zlib-level6-v1', repeats, once, 'bytes_per_second', version=clean(zlib.ZLIB_RUNTIME_VERSION))


def parse_sysbench_memory(text):
    return {'mib_per_second': float(re.search(r'\(([\d.]+) MiB/sec\)', text)[1])}


def sysbench_memory(operation, seconds, repeats):
    method = 'sysbench-memory-seq-1m-v1'
    if not shutil.which('sysbench'):
        return skipped(method, 'sysbench_not_installed')
    cmd = ['sysbench', 'memory', '--threads=1', f'--time={seconds}', '--memory-block-size=1M', '--memory-total-size=1024T',
           f'--memory-oper={operation}', '--memory-access-mode=seq', 'run']
    return measure(method, repeats, lambda: parse_sysbench_memory(execute(cmd, seconds + 30)),
                   'mib_per_second', cmd, tool_version('sysbench'))


def parse_tinymembench(text):
    def bandwidth(name):
        return float(re.search(rf'^ {name}\s+:\s+([\d.]+) MB/s', text, re.M)[1]) * 1e6  # tool's MB is 10^6 bytes

    # First 64 MiB row belongs to the first latency table (normal pages). Values are time added beyond L1.
    latency = re.search(r'^\s*67108864 :\s+([\d.]+) ns\s+/\s+([\d.]+) ns', text, re.M)
    return {'memcpy_bytes_per_second': bandwidth('standard memcpy'), 'memset_bytes_per_second': bandwidth('standard memset'),
            'extra_latency_64m_ns': float(latency[1]), 'extra_latency_64m_dual_ns': float(latency[2])}


def tinymembench():
    method = 'tinymembench-v1'
    if not shutil.which('tinymembench'):
        return skipped(method, 'tinymembench_not_installed')
    version = []

    def once():  # takes several minutes and repeats internally; it has no options, not even --version
        out = execute(['tinymembench'], 1800)
        version.append(clean(out.splitlines()[0].split(' (')[0]))
        return parse_tinymembench(out)

    record = measure(method, 1, once, 'memcpy_bytes_per_second', ['tinymembench'])
    if version:
        record['tool_version'] = version[0]
    return record


# ---- Disk ------------------------------------------------------------------------------------

def _fio_side(side):
    percentiles = side.get('clat_ns', {}).get('percentile', {})
    out = {'iops': float(side['iops']),
           'bandwidth_bytes_per_second': float(side['bw_bytes'] if 'bw_bytes' in side else side['bw'] * 1024)}
    for name, key in (('latency_p50_ns', '50.000000'), ('latency_p95_ns', '95.000000'), ('latency_p99_ns', '99.000000')):
        if key in percentiles:
            out[name] = float(percentiles[key])
    return out


def parse_fio(obj, rw):
    job = obj['jobs'][0]
    if job.get('error'):
        raise RuntimeError(f'fio job error {job["error"]}')
    if rw == 'randrw':
        return {f'{side}_{k}': v for side in ('read', 'write') for k, v in _fio_side(job[side]).items()}
    return _fio_side(job['write' if 'write' in rw else 'read'])


def fio(directory, name, seconds, size_mib, repeats):
    rw, block = FIO_TESTS[name]
    method = 'fio-randrw-4k-70read-q1-v1' if rw == 'randrw' else 'fio-q1-direct-v1'
    if not directory:
        return skipped(method, 'disk_opt_in_required')
    given = pathlib.Path(directory)
    if given.is_symlink():
        raise ValueError('disk-dir must not be a symlink')
    root = given.resolve(strict=True)
    # fio splits --filename on ':' and would write somewhere else.
    if not root.is_dir() or ':' in str(root):
        raise ValueError('disk-dir must be a directory without ":" in its path')
    if shutil.disk_usage(root).free < max(1073741824, size_mib * 1048576 * 4):
        return skipped(method, 'insufficient_free_space')
    if not shutil.which('fio'):
        return skipped(method, 'fio_not_installed')
    with tempfile.TemporaryDirectory(dir=root, prefix='.ovb-fio-') as tmp:
        cmd = ['fio', '--name=ovb', f'--filename={pathlib.Path(tmp) / "fio.dat"}', f'--size={size_mib}m', f'--rw={rw}',
               f'--bs={block}', '--ioengine=sync', '--direct=1', '--iodepth=1', '--numjobs=1', '--time_based=1',
               f'--runtime={seconds}', '--group_reporting=1', '--output-format=json', '--eta=never']
        if rw == 'randrw':
            cmd.append('--rwmixread=70')
        public = ['--filename=<scratch>/fio.dat' if a.startswith('--filename=') else a for a in cmd]
        primary = 'read_iops' if rw == 'randrw' else 'iops'
        record = measure(method, repeats, lambda: parse_fio(json.loads(execute(cmd, seconds + 90)), rw),
                         primary, public, tool_version('fio'))
    if 'reason' in record:
        record['reason'] = record['reason'].replace(str(root), '<scratch>')
    return record


# ---- Network (a user-authorised endpoint, or the fixed public list on explicit opt-in) --------

def parse_iperf_tcp(obj):
    if obj.get('error'):
        raise RuntimeError(str(obj['error']))
    end = obj['end']
    out = {'bits_per_second': float(end['sum_received']['bits_per_second'])}  # receiver side: bytes that arrived
    if 'retransmits' in end.get('sum_sent', {}):
        out['retransmits'] = float(end['sum_sent']['retransmits'])
    rtts = [rtt for s in end.get('streams') or [] if (rtt := s.get('sender', {}).get('mean_rtt'))]
    if rtts and sys.platform.startswith('linux'):  # microseconds on Linux; macOS reports another unit
        out['rtt_ms'] = statistics.mean(rtts) / 1000
    return out


def parse_iperf_udp(obj):
    if obj.get('error'):
        raise RuntimeError(str(obj['error']))
    total = obj['end'].get('sum_received') or obj['end']['sum']  # older iperf3 only has 'sum'
    if total.get('packets') == 0:
        raise RuntimeError('no UDP packets reported')
    return {'jitter_ms': float(total['jitter_ms']), 'loss_percent': float(total['lost_percent'])}


def iperf_json(cmd, timeout):
    p = subprocess.run(cmd, timeout=timeout, capture_output=True, text=True, check=False)
    try:
        obj = json.loads(p.stdout)
    except ValueError:
        raise RuntimeError(f'iperf3 exited {p.returncode}: {(p.stderr or p.stdout)[:200]}') from None
    if p.returncode and not obj.get('error'):  # with -J, failures are explained inside the JSON
        raise RuntimeError(f'iperf3 exited {p.returncode}')
    return obj


def _iperf(method, host, port, seconds, repeats, flags, parse, primary):
    if not host:
        return skipped(method, 'network_opt_in_required')
    if not shutil.which('iperf3'):
        return skipped(method, 'iperf3_not_installed')
    cmd = ['iperf3', '-c', host, '-p', str(port), '-t', str(seconds), '-J', *flags]
    public = [*cmd[:2], '<target>', '-p', '<port>', *cmd[5:]]
    record = measure(method, repeats, lambda: parse(iperf_json(cmd, seconds + 25)),
                     primary, public, tool_version('iperf3'))
    if 'reason' in record:
        record['reason'] = record['reason'].replace(host, '<target>')
    return record


def iperf_tcp(host, port, seconds, repeats, download=False, ipv6=False):
    flags = ['-6' if ipv6 else '-4'] + (['-R'] if download else [])
    return _iperf('iperf3-tcp-single-stream-v1', host, port, seconds, repeats, flags, parse_iperf_tcp, 'bits_per_second')


def iperf_udp(host, port, seconds, repeats):
    return _iperf('iperf3-udp-10mbit-v1', host, port, seconds, repeats, ['-4', '-u', '-b', '10M'],
                  parse_iperf_udp, 'jitter_ms')


# Fixed lists, never fetched at run time: location -> (operator, host, first port, last port).
# Chosen from github.com/R0GGER/public-iperf3-servers. The operator is part of the method version, so a
# replacement server must change it and starts a new ranking group. Keep api/models.py in step.
PUBLIC_SERVERS = {  # TCP
    'nyc': ('leaseweb', 'speedtest.nyc1.us.leaseweb.net', 5201, 5210),
    'lax': ('clouvider', 'la.speedtest.clouvider.net', 5200, 5209),
    'ams': ('eranium', 'iperf-ams-nl.eranium.net', 5201, 5210),
    'sin': ('ovh', 'sgp.proof.ovh.net', 5201, 5210),
}
# UDP only where a live test got an answer (2026-12-05), whatever the list claims. No New York or Singapore
# server answered; 'iad' (Ashburn, Virginia) is its own location rather than a stand-in for New York.
UDP_SERVERS = {
    'iad': ('clouvider', 'ash.speedtest.clouvider.net', 5200, 5209),
    'lax': ('clouvider', 'la.speedtest.clouvider.net', 5200, 5209),
    'ams': ('clouvider', 'ams.speedtest.clouvider.net', 5200, 5209),
}
PUBLIC_LOCATIONS = ('nyc', 'iad', 'lax', 'ams', 'sin')
# kind -> (method tag, iperf3 flags, parser, primary value)
PUBLIC_TESTS = {
    'tcp_upload': ('tcp8', ['-P', '8'], parse_iperf_tcp, 'bits_per_second'),
    'tcp_download': ('tcp8', ['-P', '8', '-R'], parse_iperf_tcp, 'bits_per_second'),
    'udp': ('udp10m', ['-u', '-b', '10M'], parse_iperf_udp, 'jitter_ms'),  # never flood a shared server
}
PUBLIC_SECONDS = 10
# Another port may help: the server is busy, or that port in its range is not listening.
PORT_ERRORS = ('busy', 'unable to connect to server', 'unable to receive control message')


def public_server(location, kind):
    return (UDP_SERVERS if kind == 'udp' else PUBLIC_SERVERS)[location]


def public_kinds(location):
    return [kind for kind in PUBLIC_TESTS if location in (UDP_SERVERS if kind == 'udp' else PUBLIC_SERVERS)]


def public_name(location, kind):
    return (f'network_public_{location}_{kind}_ipv4',
            f'iperf3-public-{location}-{public_server(location, kind)[0]}-{PUBLIC_TESTS[kind][0]}-v1')


def public_iperf(location, kind):
    _, host, first, last = public_server(location, kind)
    method = public_name(location, kind)[1]
    _, flags, parse, primary = PUBLIC_TESTS[kind]
    if not shutil.which('iperf3'):
        return skipped(method, 'iperf3_not_installed')
    ports = random.sample(range(first, last + 1), 3)
    used = []

    def once():
        for attempt, port in enumerate(ports, 1):
            cmd = ['iperf3', '-c', host, '-p', str(port), '-t', str(PUBLIC_SECONDS), '-J',
                   '--connect-timeout', '5000', '-4', *flags]
            used[:] = cmd
            try:
                return parse(iperf_json(cmd, PUBLIC_SECONDS + 30))
            except RuntimeError as exc:
                if attempt == len(ports) or not any(text in str(exc) for text in PORT_ERRORS):
                    raise
                time.sleep(3)

    record = measure(method, 1, once, primary, version=tool_version('iperf3'))
    if record['status'] == 'ok':
        record['command'] = list(used)
    return record


def public_network(progress=print):
    metrics = {}
    for location in PUBLIC_LOCATIONS:
        for kind in public_kinds(location):  # strictly one at a time
            name = public_name(location, kind)[0]
            progress(f'  {name} ...')
            metrics[name] = public_iperf(location, kind)
            if metrics[name]['status'] != 'skipped':
                time.sleep(2)
    return metrics


def dns_lookup(host, repeats):
    method = 'dns-getaddrinfo-v1'
    if not host:
        return skipped(method, 'network_opt_in_required')

    def once():
        start = time.perf_counter()
        socket.getaddrinfo(host, None)
        return {'resolve_ms': (time.perf_counter() - start) * 1000}  # includes any resolver cache

    return measure(method, repeats, once, 'resolve_ms')


def tls_handshake(host, port, repeats):
    method = 'tls-handshake-v1'
    if not host:
        return skipped(method, 'tls_opt_in_required')
    context = ssl.create_default_context()

    def once():
        with socket.create_connection((host, port), timeout=10) as raw:
            start = time.perf_counter()
            with context.wrap_socket(raw, server_hostname=host):
                return {'handshake_ms': (time.perf_counter() - start) * 1000}

    record = measure(method, repeats, once, 'handshake_ms')
    if 'reason' in record:
        record['reason'] = record['reason'].replace(host, '<target>')
    return record


# Opt-in network lookup. Two requests to RIPE NCC's free RIPEstat API; the IP address is not kept.
RIPESTAT = 'https://stat.ripe.net/data/'
NETWORK_NAME = r'[A-Za-z0-9 ._,()+&-]{1,80}'  # mirrors the server's schema


def ripestat(call, query=''):
    request = urllib.request.Request(f'{RIPESTAT}{call}/data.json{query}', headers={'User-Agent': 'open-vps-benchmark/0.4'})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read(1 << 20))['data']


def network_operator():
    """AS number and operator name for this machine's public address, or None if the lookup fails."""
    try:
        address = ipaddress.ip_address(ripestat('whats-my-ip')['ip'])
        entry = ripestat('prefix-overview', f'?resource={address.compressed}')['asns'][0]
        found = {'network_asn': int(entry['asn'])}
        if not 1 <= found['network_asn'] <= 4294967295:  # the server would reject the whole upload
            return None
        name = str(entry.get('holder', '')).split(' - ', 1)[-1].strip()  # "SHORT-NAME - Company, Inc."
    except (*FAILURES, http.client.HTTPException):
        return None
    if re.fullmatch(NETWORK_NAME, name):
        found['network_name'] = name
    return found
