"""Standardized measurement modules. Standard library only; external tools are optional and never installed.

Every module returns one metric record: status, method version, median values, raw samples of the primary
value, coefficient of variation, tool version and the exact command (private paths and hosts redacted).
Changing a command or a parser requires a new method version.
"""
import contextlib, http.client, importlib, ipaddress, itertools, json, os, pathlib, random, re, shutil, signal, socket, ssl, statistics, subprocess, sys, tempfile, threading, time
import urllib.request, zlib

# name -> (fio --rw, --bs)
FIO_TESTS = {'disk_randread_4k': ('randread', '4k'), 'disk_randread_4k_qd32': ('randread', '4k'), 'disk_randwrite_4k': ('randwrite', '4k'),
             'disk_randrw_4k': ('randrw', '4k'), 'disk_read_1m': ('read', '1m'), 'disk_write_1m': ('write', '1m'),
             'disk_randread_64k': ('randread', '64k'),
             'disk_syncwrite_4k': ('syncwrite', '4k')}  # random 4K writes with fsync after each one (--fsync=1)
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


# ---- Real server software on loopback (extended profile) ---------------------------------------
# nginx, PostgreSQL and Redis are started from a private temporary directory, as the unprivileged user `nobody` when the
# client runs as root, with no network exposure beyond nginx on 127.0.0.1 serving one static file. They are always stopped.

class _Skip(Exception):
    """Raised inside a server test to report a skip reason instead of a failure."""


def _guard(method, work):
    try:
        return work()
    except _Skip as skip:
        return skipped(method, skip.args[0])
    except FAILURES as exc:
        return {'status': 'failed', 'method': method, 'reason': re.sub(r'\S*\.ovb-srv-\w+', '<scratch>', str(exc))[:300]}


def _find(name, *dirs):
    return shutil.which(name) or shutil.which(name, path=os.pathsep.join(dirs))


def _version(cmd):
    """First line of `<tool> --version` (nginx prints it on stderr), reduced to what the server accepts."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
        return clean(((p.stdout or p.stderr).splitlines() or [''])[0].replace('/', ' '), extra=':') or None
    except FAILURES:
        return None


def _identity():
    """Extra Popen arguments, and the account used: the current user, or `nobody` when running as root."""
    if not hasattr(os, 'geteuid'):
        raise _Skip('not_supported_here')
    if os.geteuid() != 0:
        return {}, None
    import pwd
    try:
        user = pwd.getpwnam('nobody')
    except KeyError:
        raise _Skip('no_unprivileged_user') from None
    return {'user': user.pw_uid, 'group': user.pw_gid, 'extra_groups': []}, user


@contextlib.contextmanager
def _sandbox(parent=None):
    """A private directory the server account owns (every parent must be reachable by it); removed afterwards."""
    ids, user = _identity()
    with tempfile.TemporaryDirectory(dir=parent, prefix='.ovb-srv-') as tmp:
        path = pathlib.Path(tmp)
        if not re.fullmatch(r'[A-Za-z0-9/._-]+', str(path)):
            raise _Skip('unusual_scratch_path')
        if user:
            os.chown(path, user.pw_uid, user.pw_gid)
            if subprocess.run(['test', '-w', str(path)], capture_output=True, check=False, **ids).returncode:
                raise _Skip('directory_not_reachable_by_nobody')  # e.g. under /root; use /var/tmp
        yield path, ids


def _terminate(*_):
    raise SystemExit(143)  # lets `finally` stop the servers when the client is killed


@contextlib.contextmanager
def _daemon(cmd, ids, env, log, ready, stop=signal.SIGTERM, wait=30):
    """Run a server as a direct child, wait until `ready()`, and always stop it (terminate, then kill)."""
    on_main = threading.current_thread() is threading.main_thread()
    previous = signal.signal(signal.SIGTERM, _terminate) if on_main else None
    with open(log, 'wb') as out:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=env, **ids)
    try:
        deadline = time.monotonic() + wait
        while not ready():
            if proc.poll() is not None or time.monotonic() > deadline:
                tail = pathlib.Path(log).read_text(errors='replace')[-200:].replace('\n', ' ')
                raise RuntimeError(f'{pathlib.Path(cmd[0]).name} did not start: {tail}')
            time.sleep(0.1)
        yield proc
    finally:
        if proc.poll() is None:
            proc.send_signal(stop)
            try:
                proc.wait(20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if on_main:
            signal.signal(signal.SIGTERM, previous)


def _env(path):
    return {'PATH': os.environ.get('PATH', ''), 'HOME': str(path), 'TMPDIR': str(path), 'LC_ALL': 'C'}


def _port_open(port):
    try:
        socket.create_connection(('127.0.0.1', port), 0.5).close()
        return True
    except OSError:
        return False


def _socket_open(path):
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(0.5)
            s.connect(str(path))
        return True
    except OSError:
        return False


WRK_UNITS = {'us': 1e3, 'ms': 1e6, 's': 1e9}


def parse_wrk(text):
    """Requests per second and latency percentiles (nanoseconds). Any socket error or non-2xx answer is a failure."""
    if re.search(r'Socket errors|Non-2xx', text):
        raise RuntimeError('wrk reported errors')
    out = {'requests_per_second': float(re.search(r'Requests/sec:\s*([\d.]+)', text)[1])}
    for key, percent in (('latency_p50_ns', 50), ('latency_p99_ns', 99)):
        m = re.search(rf'^\s*{percent}%\s+([\d.]+)(us|ms|s)\s*$', text, re.M)
        out[key] = float(m[1]) * WRK_UNITS[m[2]]
    return out


def nginx_static(seconds, repeats):
    """nginx serving a 1 KiB file to wrk over loopback with 64 keep-alive connections: web serving capacity."""
    method = 'nginx-wrk-static-1k-v1'
    nginx = _find('nginx', '/usr/sbin', '/usr/local/sbin', '/opt/homebrew/bin', '/usr/local/bin')
    wrk = shutil.which('wrk')
    if not nginx or not wrk:
        return skipped(method, 'nginx_not_installed' if not nginx else 'wrk_not_installed')

    def work():
        threads = min(os.cpu_count() or 1, 4)
        with _sandbox() as (tmp, ids):
            (tmp / 'www').mkdir()
            (tmp / 'www' / 'index.html').write_text('<html><body>' + 'x' * 1000 + '</body></html>')
            with socket.socket() as s:
                s.bind(('127.0.0.1', 0))
                port = s.getsockname()[1]
            conf = tmp / 'nginx.conf'
            conf.write_text(
                f'daemon off; worker_processes {os.cpu_count() or 1}; pid {tmp}/nginx.pid; error_log {tmp}/error.log;\n'
                f'events {{ worker_connections 1024; }}\n'
                f'http {{ access_log off; sendfile on; client_body_temp_path {tmp}/b; proxy_temp_path {tmp}/p;'
                f' fastcgi_temp_path {tmp}/f; uwsgi_temp_path {tmp}/u; scgi_temp_path {tmp}/s;\n'
                f'  server {{ listen 127.0.0.1:{port}; root {tmp}/www; }} }}\n')
            if ids:
                for child in (tmp / 'www', tmp / 'www' / 'index.html', conf):
                    os.chown(child, ids['user'], ids['group'])
            cmd = [wrk, '-t', str(threads), '-c', '64', '-d', f'{max(1, int(seconds))}s', '--latency', f'http://127.0.0.1:{port}/index.html']
            public = [a.replace(str(port), '<port>') for a in cmd]
            with _daemon([nginx, '-p', str(tmp), '-c', str(conf)], ids, _env(tmp), tmp / 'nginx.log', lambda: _port_open(port)):
                return measure(method, repeats, lambda: parse_wrk(execute(cmd, seconds + 60)), 'requests_per_second',
                               public, _version([nginx, '-v']))

    return _guard(method, work)


def _postgres_dir():
    """The newest PostgreSQL bin directory holding the server programs (Debian keeps them off the PATH)."""
    found = []
    for pattern in ('/usr/lib/postgresql/*/bin', '/usr/pgsql-*/bin', '/opt/homebrew/opt/postgresql*/bin', '/usr/local/opt/postgresql*/bin'):
        found += [p for p in pathlib.Path('/').glob(pattern.lstrip('/')) if (p / 'initdb').exists() and (p / 'postgres').exists()]
    found.sort(key=lambda p: [int(n) for n in re.findall(r'\d+', str(p))])
    return found[-1] if found else None


def parse_pgbench(text):
    """tps and average latency, read by label (older versions have no 'failed transactions' line)."""
    if re.search(r'number of failed transactions:\s*[1-9]', text):
        raise RuntimeError('pgbench transactions failed')
    # PostgreSQL 13 and older print two tps lines (including / excluding connection set-up); take the second.
    out = {'tps': float(re.search(r'^tps = ([\d.]+) \((?:without|excluding)', text, re.M)[1])}
    m = re.search(r'^latency average = ([\d.]+) ms', text, re.M)
    if m:
        out['latency_ms'] = float(m[1])
    return out


PG_SCALE, PG_CLIENTS = 10, 8


def postgresql(directory, seconds, repeats):
    """pgbench against a throwaway PostgreSQL: TPC-B-like read-write transactions (every commit reaches the disk) and
    single-row selects. Needs --disk-dir."""
    method = 'pgbench-tpcb-select-scale10-v1'
    if not directory:
        return skipped(method, 'disk_opt_in_required')
    bin_dir = _postgres_dir()
    pgbench = (bin_dir / 'pgbench') if bin_dir and (bin_dir / 'pgbench').exists() else shutil.which('pgbench')
    if not bin_dir or not pgbench:
        return skipped(method, 'postgresql_not_installed')
    root = scratch_root(directory)
    if shutil.disk_usage(root).free < 2 * 1073741824:
        return skipped(method, 'insufficient_free_space')

    def work():
        jobs = str(min(os.cpu_count() or 1, 4))
        with _sandbox(root) as (tmp, ids):
            data = tmp / 'data'
            quiet = {'capture_output': True, 'text': True, 'timeout': 900, 'check': False, 'env': _env(tmp), **ids}
            init = subprocess.run([str(bin_dir / 'initdb'), '-D', str(data), '-U', 'bench', '--auth=trust', '-E', 'UTF8',
                                   '--no-locale', '--no-sync'], **quiet)
            if init.returncode:
                raise RuntimeError(f'initdb failed: {init.stderr[-200:]}')
            server = [str(bin_dir / 'postgres'), '-D', str(data), '-k', str(tmp), '-c', 'listen_addresses=', '-c', 'fsync=on',
                      '-c', 'synchronous_commit=on', '-c', 'full_page_writes=on', '-c', 'shared_buffers=128MB',
                      '-c', 'max_wal_size=512MB', '-c', 'max_connections=20']

            def accepting():
                isready = bin_dir / 'pg_isready'
                return (subprocess.run([str(isready), '-h', str(tmp), '-U', 'bench'], capture_output=True, check=False, **ids).returncode == 0
                        if isready.exists() else _socket_open(tmp / '.s.PGSQL.5432'))

            def run(*args, timeout):
                p = subprocess.run([str(pgbench), '-h', str(tmp), '-U', 'bench', *args, 'postgres'], **{**quiet, 'timeout': timeout})
                if p.returncode:
                    raise RuntimeError(f'pgbench failed: {(p.stderr or p.stdout)[-200:]}')
                return p.stdout

            with _daemon(server, ids, _env(tmp), tmp / 'postgres.log', accepting, signal.SIGINT, 60):
                run('-i', '-s', str(PG_SCALE), '-q', timeout=900)
                common = ['-n', '-c', str(PG_CLIENTS), '-j', jobs, '-T', str(max(1, int(seconds)))]

                def once():
                    rw, select = parse_pgbench(run(*common, timeout=seconds + 120)), parse_pgbench(run('-S', *common, timeout=seconds + 120))
                    return {'transactions_per_second': rw['tps'], 'selects_per_second': select['tps'],
                            **({'transaction_latency_ms': rw['latency_ms']} if 'latency_ms' in rw else {})}

                public = ['pgbench', '-h', '<scratch>', '-U', 'bench', *common, 'postgres']
                return measure(method, repeats, once, 'transactions_per_second', public, _version([str(pgbench), '--version']))

    return _guard(method, work)


def parse_redis_csv(text):
    """redis-benchmark --csv: a header row, then one row per test. Columns are read by name (older versions have fewer)."""
    rows = [[c.strip('"') for c in line.split(',')] for line in text.splitlines() if line.strip()]
    header = rows[0]
    rps = {row[0]: float(row[header.index('rps')]) for row in rows[1:]}
    return {'writes_per_second': rps['SET'], 'reads_per_second': rps['GET']}


def redis(seconds, repeats):
    """redis-benchmark SET and GET over a unix socket with 50 connections: a cache or session store."""
    method = 'redis-benchmark-set-get-v1'
    server, client = shutil.which('redis-server'), shutil.which('redis-benchmark')
    if not server or not client:
        return skipped(method, 'redis_not_installed')

    def work():
        with _sandbox() as (tmp, ids):
            sock = tmp / 'redis.sock'
            cmd = [client, '-s', str(sock), '-t', 'set,get', '-n', '200000', '-c', '50', '--csv']
            run = [server, '--port', '0', '--unixsocket', str(sock), '--unixsocketperm', '700', '--save', '', '--appendonly', 'no',
                   '--dir', str(tmp), '--daemonize', 'no', '--protected-mode', 'yes']
            with _daemon(run, ids, _env(tmp), tmp / 'redis.log', lambda: _socket_open(sock)):
                return measure(method, repeats, lambda: parse_redis_csv(execute(cmd, 300)), 'writes_per_second',
                               [client, '-s', '<scratch>/redis.sock', *cmd[3:]], _version([server, '--version']))

    return _guard(method, work)


# ---- Disk ------------------------------------------------------------------------------------

def _fio_side(side, latency=None):
    percentiles = (latency or side.get('clat_ns', {})).get('percentile', {})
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
    if rw == 'syncwrite':  # the latency is the time the flush took, not the write
        return _fio_side(job['write'], job['sync']['lat_ns'])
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
    deep = name.endswith('_qd32')  # 32 requests in flight; the rest send one at a time
    method = 'fio-libaio-q32-direct-v1' if deep else \
        {'randrw': 'fio-randrw-4k-70read-q1-v1', 'syncwrite': 'fio-fsync-write-4k-q1-v1'}.get(rw, 'fio-q1-direct-v1')
    if not directory:
        return skipped(method, 'disk_opt_in_required')
    if deep and not sys.platform.startswith('linux'):  # the synchronous engine ignores queue depth
        return skipped(method, 'libaio_needs_linux')
    root = scratch_root(directory)
    if shutil.disk_usage(root).free < max(1073741824, size_mib * 1048576 * 4):
        return skipped(method, 'insufficient_free_space')
    if not shutil.which('fio'):
        return skipped(method, 'fio_not_installed')
    with tempfile.TemporaryDirectory(dir=root, prefix='.ovb-fio-') as tmp:
        cmd = ['fio', '--name=ovb', f'--filename={pathlib.Path(tmp) / "fio.dat"}', f'--size={size_mib}m', f'--rw={"randwrite" if rw == "syncwrite" else rw}',
               f'--bs={block}', f'--ioengine={"libaio" if deep else "sync"}', '--direct=1', f'--iodepth={32 if deep else 1}', '--numjobs=1', '--time_based=1',
               f'--runtime={seconds}', '--group_reporting=1', '--output-format=json', '--eta=never']
        if rw == 'randrw':
            cmd.append('--rwmixread=70')
        if rw == 'syncwrite':
            cmd.append('--fsync=1')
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
