"""Standardized measurement modules. Standard library only; external tools are optional and never installed.

Every module returns one metric record: status, method version, median values, raw samples of the primary
value, coefficient of variation, tool version and the exact command (private paths and hosts redacted).
Changing a command or a parser requires a new method version.
"""
import http.client, importlib, ipaddress, itertools, json, os, pathlib, random, re, shutil, socket, ssl, statistics, subprocess, sys, tempfile, time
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


# ---- Workloads: stand-ins for what a server is used for (not the real software) ---------------

def _python():
    return 'Python ' + '.'.join(map(str, sys.version_info[:3]))


def _optional(module, method):
    """Import a standard-library module that minimal Python builds may lack."""
    try:
        return importlib.import_module(module), None
    except ImportError:
        return None, skipped(method, f'{module}_not_available')


def _rate(work, seconds, per_call=1):
    """Call work() until `seconds` have passed (at least once); return operations per second."""
    start, done = time.perf_counter(), 0
    while True:
        work()
        done += per_call
        elapsed = time.perf_counter() - start
        if elapsed >= seconds:
            return done / elapsed


USERS, ORDERS, LOOKUPS_PER_CALL = 20000, 100000, 50000
SQLITE_SCHEMA = ('CREATE TABLE users(id INTEGER PRIMARY KEY, name TEXT, region INTEGER);'
                 'CREATE TABLE orders(id INTEGER PRIMARY KEY, user_id INTEGER, amount INTEGER);'
                 'CREATE INDEX orders_user ON orders(user_id);')
# Many lookups inside one statement, so Python call overhead stays negligible next to SQLite itself.
SQLITE_LOOKUPS = (f'WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < {LOOKUPS_PER_CALL}) '
                  f'SELECT sum(u.region) FROM n JOIN users u ON u.id = (n.i * 7919) % {USERS} + 1')
SQLITE_AGGREGATE = ('SELECT u.region, count(*), sum(o.amount) FROM orders o JOIN users u ON u.id = o.user_id '
                    'WHERE o.user_id BETWEEN ? AND ? GROUP BY u.region')


def sqlite_queries(seconds, repeats):
    """Point lookups by primary key and an indexed join with totals, in memory: processor and memory, no disk."""
    method = 'sqlite-memory-queries-v1'
    sqlite3, missing = _optional('sqlite3', method)
    if missing:
        return missing
    rng = random.Random(3)
    users = [(i, f'user{i}', i % 50) for i in range(1, USERS + 1)]
    orders = [(rng.randint(1, USERS), rng.randint(1, 10000)) for _ in range(ORDERS)]
    starts = itertools.cycle([rng.randint(1, USERS - 400) for _ in range(256)])
    half = seconds / 2

    def aggregate(db):
        first = next(starts)
        db.execute(SQLITE_AGGREGATE, (first, first + 399)).fetchall()

    def once():
        db = sqlite3.connect(':memory:')
        try:
            db.executescript(SQLITE_SCHEMA)
            db.executemany('INSERT INTO users VALUES (?, ?, ?)', users)
            db.executemany('INSERT INTO orders(user_id, amount) VALUES (?, ?)', orders)
            db.commit()
            return {'lookups_per_second': _rate(lambda: db.execute(SQLITE_LOOKUPS).fetchall(), half, LOOKUPS_PER_CALL),
                    'aggregates_per_second': _rate(lambda: aggregate(db), half)}
        except sqlite3.Error as exc:
            raise RuntimeError(f'sqlite: {exc}') from exc
        finally:
            db.close()

    return measure(method, repeats, once, 'lookups_per_second', version=clean(f'SQLite {sqlite3.sqlite_version} {_python()}'))


def sqlite_commits(directory, seconds, repeats):
    """One row per transaction, each commit forced to disk (write-ahead log, synchronous=FULL), as a database server does."""
    method = 'sqlite-wal-full-sync-commit-v1'
    if not directory:
        return skipped(method, 'disk_opt_in_required')
    sqlite3, missing = _optional('sqlite3', method)
    if missing:
        return missing
    root = scratch_root(directory)
    if shutil.disk_usage(root).free < 1073741824:
        return skipped(method, 'insufficient_free_space')
    payload, half = bytes(200), seconds / 2

    def once():
        with tempfile.TemporaryDirectory(dir=root, prefix='.ovb-sqlite-') as tmp:
            db = sqlite3.connect(str(pathlib.Path(tmp) / 'commit.db'), isolation_level=None)
            try:
                if db.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower() != 'wal':
                    raise RuntimeError('write-ahead logging is not available in this directory')
                db.execute('PRAGMA synchronous=FULL')
                db.execute('PRAGMA fullfsync=ON')  # macOS only: plain fsync does not reach the disk there
                db.execute('CREATE TABLE log(id INTEGER PRIMARY KEY, payload BLOB)')
                latencies, start = [], time.perf_counter()
                while len(latencies) < 200000 and (len(latencies) < 20 or time.perf_counter() - start < half):
                    began = time.perf_counter_ns()
                    db.execute('BEGIN IMMEDIATE')
                    db.execute('INSERT INTO log(payload) VALUES (?)', (payload,))
                    db.execute('COMMIT')
                    latencies.append(time.perf_counter_ns() - began)
                elapsed = time.perf_counter() - start
            except sqlite3.Error as exc:
                raise RuntimeError(f'sqlite: {str(exc).replace(str(root), "<scratch>")}') from exc
            finally:
                db.close()
        latencies.sort()
        return {'commits_per_second': len(latencies) / elapsed, 'latency_p50_ns': float(latencies[len(latencies) // 2]),
                'latency_p99_ns': float(latencies[min(len(latencies) - 1, int(len(latencies) * 0.99))])}

    return measure(method, repeats, once, 'commits_per_second', version=clean(f'SQLite {sqlite3.sqlite_version} {_python()}'))


TLS_VALUES = ('signatures_rsa2048_per_second', 'signatures_ecdsa_p256_per_second', 'exchanges_x25519_per_second')


def parse_openssl_asymmetric(text):
    """Pair each `+DTP:` label with the `+R<n>:<operations>:...:<seconds>` line after it. The `+F` summary lines are
    numbered differently by OpenSSL 3.5 and 4.x; these are not."""
    out, key = {}, None
    for line in text.splitlines():
        if line.startswith('+DTP:'):
            # RSA signing is the first private-key RSA line: 'rsa' in OpenSSL 3.0, 'rsa sign' (then 'rsa decrypt') later.
            key = (TLS_VALUES[0] if line.startswith('+DTP:2048:private:rsa') and 'decrypt' not in line
                   else TLS_VALUES[1] if line.startswith('+DTP:256:sign:')
                   else TLS_VALUES[2] if line.startswith('+DTP:253::') else None)
        elif line.startswith('+R') and key:
            fields = line.split(':')
            out[key] = float(fields[1]) / float(fields[-1])
            key = None
    if set(out) != set(TLS_VALUES):
        raise ValueError('unexpected openssl speed output')
    return out


def openssl_tls_signing(seconds, repeats):
    """What a web server does for every new HTTPS connection: one signature plus one key exchange."""
    method = 'openssl-speed-tls-handshake-ops-v1'
    if not shutil.which('openssl'):
        return skipped(method, 'openssl_not_installed')
    version = tool_version('openssl')
    if version and 'LibreSSL' in version:
        return skipped(method, 'openssl_not_supported')
    # One second per sub-test is thousands of operations. A pass runs 5 sub-tests on OpenSSL 3.0 and 13 on 3.5 and later.
    cmd = ['openssl', 'speed', '-mr', '-elapsed', '-seconds', '1', 'rsa2048', 'ecdsap256', 'ecdhx25519']
    def once():
        p = subprocess.run(cmd, timeout=90, capture_output=True, text=True, check=False)
        if p.returncode:
            raise RuntimeError(f'openssl exited {p.returncode}: {(p.stderr or p.stdout)[:200]}')
        return parse_openssl_asymmetric(p.stderr + '\n' + p.stdout)  # the per-test lines are written to stderr

    return measure(method, min(repeats, 3), once, TLS_VALUES[0], cmd, version)


def _web_log():
    """A deterministic ~1 MiB web server access log: the kind of text that gets archived."""
    rng = random.Random(2)
    paths = ('/', '/index.php', '/wp-login.php', '/api/v1/items', '/static/app.css', '/static/app.js', '/images/logo.png')
    agents = ('Mozilla/5.0 (X11; Linux x86_64)', 'curl/8.5.0', 'Googlebot/2.1', 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)')
    return '\n'.join(
        f'{rng.randint(1, 223)}.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)} - - '
        f'[05/Dec/2026:12:{i // 140 % 60:02d}:{i % 60:02d} +0000] "GET {rng.choice(paths)}?id={rng.randint(1, 99999)} HTTP/1.1" '
        f'{rng.choice((200, 200, 200, 301, 404, 500))} {rng.randint(200, 90000)} "-" "{rng.choice(agents)}"'
        for i in range(8000)).encode()


def compression(seconds, repeats):
    """xz and bzip2 on a web log, as in backups and log rotation (zlib is measured separately)."""
    method = 'xz-bzip2-weblog-v1'
    lzma, missing = _optional('lzma', method)
    if missing:
        return missing
    bz2, missing = _optional('bz2', method)
    if missing:
        return missing
    data, half = _web_log(), seconds / 2

    def once():
        try:
            return {'xz_bytes_per_second': _rate(lambda: lzma.compress(data), half, len(data)),
                    'bzip2_bytes_per_second': _rate(lambda: bz2.compress(data), half, len(data))}
        except lzma.LZMAError as exc:
            raise RuntimeError(f'xz: {exc}') from exc

    return measure(method, repeats, once, 'xz_bytes_per_second', version=clean(_python()))


def web_app(seconds, repeats):
    """Per request: parse a JSON body, route the path, validate, render HTML, encode JSON. Exploratory: bound by the
    Python interpreter, so it is never published or ranked."""
    import html, string
    method = 'python-request-mix-v1'
    routes = [re.compile(p) for p in (r'^/api/v1/users/(\d+)$', r'^/api/v1/orders/(\d+)/items$',
                                      r'^/blog/(\d{4})/(\d{2})/([a-z0-9-]+)$', r'^/static/.+$', r'^/$')]
    paths = ('/', '/api/v1/orders/4521/items', '/blog/2026/12/hello-world', '/api/v1/users/77', '/static/app.css')
    body = json.dumps({'user': {'id': 77, 'name': 'Ada Lovelace', 'email': 'ada@example.com', 'tags': ['a', 'b', 'c']},
                       'items': [{'sku': f'SKU-{i}', 'qty': i, 'price': i * 1.25} for i in range(20)]})
    email = re.compile(r'^[\w.+-]+@[\w-]+(\.[\w-]+)+$')
    page = string.Template('<html><head><title>$title</title></head><body><h1>$title</h1><p>$user</p><ul>$items</ul></body></html>')

    def request(i):
        path = paths[i % len(paths)]
        route = next((r for r in routes if r.match(path)), None)
        data = json.loads(body)
        if not email.match(data['user']['email']):
            raise ValueError('invalid e-mail address')
        items = ''.join(f'<li>{html.escape(x["sku"])}: {x["qty"]} x {x["price"]:.2f}</li>' for x in data['items'])
        return len(json.dumps({'route': route.pattern if route else None, 'html': page.substitute(
            title=html.escape(path), user=html.escape(data['user']['name']), items=items)}))

    def once():
        start, n = time.perf_counter(), 0
        while time.perf_counter() - start < seconds:
            request(n)
            n += 1
        return {'requests_per_second': n / (time.perf_counter() - start)}

    return measure(method, repeats, once, 'requests_per_second', version=clean(_python()))


def _ping_pong(seconds):
    """Two processes pass one byte back and forth; each trip is two messages and two wake-ups."""
    to_child, from_child = os.pipe(), os.pipe()
    pid = os.fork()
    if pid == 0:  # child: echo until the parent closes its end
        try:
            os.close(to_child[1])
            os.close(from_child[0])
            while os.read(to_child[0], 1):
                os.write(from_child[1], b'x')
        finally:
            os._exit(0)
    os.close(to_child[0])
    os.close(from_child[1])
    try:
        trips, start = 0, time.perf_counter()
        while time.perf_counter() - start < seconds:
            os.write(to_child[1], b'x')
            if not os.read(from_child[0], 1):
                raise RuntimeError('helper process exited')
            trips += 1
        return 2 * trips / (time.perf_counter() - start)
    finally:
        os.close(to_child[1])
        os.close(from_child[0])
        os.waitpid(pid, 0)


def process_spawn(seconds, repeats):
    """Starting short-lived programs (CGI, shell scripts, cron jobs) and waking another process. Exploratory."""
    method = 'spawn-true-and-pipe-pingpong-v1'
    true = shutil.which('true')
    if not true or not hasattr(os, 'fork'):
        return skipped(method, 'not_supported_here')
    half = seconds / 2

    def spawn():
        quiet = {'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL, 'check': True}
        return _rate(lambda: subprocess.run([true], **quiet), half)

    return measure(method, repeats, lambda: {'processes_per_second': spawn(), 'messages_per_second': _ping_pong(half)},
                   'processes_per_second')


def sysbench_sustained(seconds, slices, threads):
    """The same all-thread prime test run back to back; a drop at the end shows throttling or a busy neighbour."""
    method = 'sysbench-cpu-prime20000-sustained-v1'
    if not shutil.which('sysbench'):
        return skipped(method, 'sysbench_not_installed')
    cmd = ['sysbench', 'cpu', f'--threads={threads}', f'--time={seconds}', '--cpu-max-prime=20000', 'run']
    try:
        rates = [parse_sysbench_cpu(execute(cmd, seconds + 30))['events_per_second'] for _ in range(slices)]
    except FAILURES as exc:
        return {'status': 'failed', 'method': method, 'reason': str(exc)[:300]}
    first, last = statistics.mean(rates[:2]), statistics.mean(rates[-2:])
    return {'status': 'ok', 'method': method, 'command': cmd, 'tool_version': tool_version('sysbench'), 'samples': rates,
            'values': {'sustained_fraction': last / first if first else 0.0, 'first_events_per_second': first,
                       'last_events_per_second': last},
            'coefficient_of_variation': statistics.pstdev(rates) / statistics.mean(rates) if statistics.mean(rates) else 0.0}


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


def scratch_root(directory):
    given = pathlib.Path(directory)
    if given.is_symlink():
        raise ValueError('disk-dir must not be a symlink')
    root = given.resolve(strict=True)
    # fio splits --filename on ':' and would write somewhere else.
    if not root.is_dir() or ':' in str(root):
        raise ValueError('disk-dir must be a directory without ":" in its path')
    return root


def fio(directory, name, seconds, size_mib, repeats):
    rw, block = FIO_TESTS[name]
    method = 'fio-randrw-4k-70read-q1-v1' if rw == 'randrw' else 'fio-q1-direct-v1'
    if not directory:
        return skipped(method, 'disk_opt_in_required')
    root = scratch_root(directory)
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
