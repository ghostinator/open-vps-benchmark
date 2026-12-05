"""Recipient encryption, blind index, signed e-mail links and message text."""
import base64, hashlib, hmac, json, os, re, secrets
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ADDRESS = re.compile(r'[A-Za-z0-9.!#$%&\'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+')


def _key(name):
    key = base64.b64decode(os.environ[name], validate=True)
    if len(key) != 32:
        raise ValueError(f'{name} must be 32 base64-encoded bytes')
    return key


def base_url():
    url = os.environ['PUBLIC_BASE_URL'].rstrip('/')
    parts = urlsplit(url)
    if parts.scheme != 'https' and parts.hostname not in ('127.0.0.1', 'localhost'):
        raise ValueError('PUBLIC_BASE_URL must be https')
    return url


def enabled():
    if os.getenv('EMAIL_ENABLED') != '1':
        return False
    try:
        _key('EMAIL_ENCRYPTION_KEY'), _key('EMAIL_INDEX_KEY'), base_url()
    except (KeyError, ValueError):
        return False
    return True


def _mac(label, value):
    return hmac.new(_key('EMAIL_INDEX_KEY'), f'{label}:{value}'.encode(), hashlib.sha256).hexdigest()


def recipient_hash(address):
    return _mac('recipient', address.strip().lower())


def encrypt(address, rhash):
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(_key('EMAIL_ENCRYPTION_KEY')).encrypt(nonce, address.encode(), rhash.encode())


def decrypt(blob, rhash):
    blob = bytes(blob)
    return AESGCM(_key('EMAIL_ENCRYPTION_KEY')).decrypt(blob[:12], blob[12:], rhash.encode()).decode()


def sign(purpose, subject):
    return f'{subject}.{_mac(purpose, subject)}'


def check(purpose, token):
    if not token.isascii():
        return None
    subject, _, mac = token.rpartition('.')
    if subject and secrets.compare_digest(mac.encode(), _mac(purpose, subject).encode()):
        return subject
    return None


def _footer(rhash):
    # Links use the URL fragment, which browsers never send to servers or in Referer headers.
    return f'\n\nNever want mail from this service? {base_url()}/#/unsubscribe/{sign("unsubscribe", rhash)}\n'


def verification_message(report_id, rhash):
    return ('Confirm your benchmark report request',
            'Someone asked Open VPS Benchmark to send a benchmark report to this address.\n'
            'If that was you, confirm within 24 hours:\n\n'
            f'{base_url()}/#/verify/{sign("verify", report_id)}\n\n'
            'If not, ignore this message and nothing else will be sent.' + _footer(rhash))


NAMES = json.loads((Path(__file__).parent / 'web' / 'names.json').read_text())  # shared with the web pages
CATEGORIES = (('cpu', 'CPU'), ('memory', 'Memory'), ('disk', 'Disk'), ('network', 'Network'))


def metric_name(name):
    public = re.fullmatch(r'network_public_([a-z]+)_(tcp_upload|tcp_download|udp)_ipv4', name)
    if not public:
        return NAMES['metrics'].get(name, name)
    kind = {'tcp_upload': 'upload', 'tcp_download': 'download', 'udp': 'UDP quality'}[public[2]]
    return f"{NAMES['cities'].get(public[1], public[1])}, {kind}"


def value_name(key):
    side = re.fullmatch(r'(read|write)_(.+)', key)  # the mixed disk test prefixes each value with its side
    return f'{side[1].title()} {value_name(side[2]).lower()}' if side else NAMES['values'].get(key, key)


def amount(key, value):
    """Same units as format() in web/app.js."""
    def n(v, digits=2, unit=''):
        text = f'{v:,.{digits}f}'
        return (text.rstrip('0').rstrip('.') if digits else text) + unit
    if key.endswith('bandwidth_bytes_per_second'):
        return n(value / 1048576, unit=' MiB/s')
    if key.endswith('bytes_per_second'):
        return n(value / 1e6, unit=' MB/s')
    if key == 'bits_per_second':
        return n(value / 1e6, unit=' Mbit/s')
    if key.startswith('extra_latency'):
        return n(value, 1, ' ns')
    if key.endswith('_ns'):
        return n(value / 1000, unit=' \u00b5s')
    if key.endswith('_ms'):
        return n(value, 3, ' ms')
    if key == 'mib_per_second':
        return n(value, unit=' MiB/s')
    if key.endswith('fraction'):
        return n(value * 100, 3, ' %')
    if key.endswith('percent'):
        return n(value, 3, ' %')
    if key.endswith('iops'):
        return n(value, 0, ' IOPS')
    if key.endswith('_per_second'):
        return n(value, unit=f" {key.split('_')[0]}/s")
    return n(value)


def unlinkable(text):
    """Submitted names in plain-text mail must not become links: split anything shaped like a domain or URL."""
    return re.sub(r'(?<=\w)\.(?=\w{2})|[/@:]+', ' ', str(text or '')).strip()[:80]


def report_message(result, public_id, rhash):
    """Metrics use registry names and numbers. Provider, region and network are the only submitted text."""
    system = result.get('system') or {}
    size = []
    if system.get('vcpu_count'):
        size.append(f"{int(system['vcpu_count'])} vCPU")
    if system.get('ram_bytes'):
        size.append(f"{round(system['ram_bytes'] / 2**30)} GiB RAM")
    day = re.match(r'\d{4}-\d{2}-\d{2}', str(result.get('timestamp_utc', '')))
    lines = ['Hello,', '', 'Here is the Open VPS Benchmark report that you asked for and confirmed.', '',
             f"Test run: {day[0] if day else 'date unknown'} (UTC), {result.get('profile')} profile"]
    for label, value in (('Provider (as entered)', result.get('provider')), ('Region (as entered)', result.get('region'))):
        if unlinkable(value):
            lines.append(f'{label}: {unlinkable(value)}')
    if system.get('network_asn'):
        network = f"AS{int(system['network_asn'])}"
        name = unlinkable(system.get('network_name'))
        lines.append(f'Network (from RIPE NCC RIPEstat): {name} ({network})' if name else f'Network (from RIPE NCC RIPEstat): {network}')
    if size:
        lines.append(f"Server: {', '.join(size)}")
    measured = sorted((name, m['values']) for name, m in (result.get('metrics') or {}).items()
                      if m.get('status') == 'ok' and m.get('values'))
    for prefix, label in CATEGORIES:
        group = [item for item in measured if item[0].startswith(prefix + '_')]
        if group:
            lines += ['', label, '-' * len(label)]
        for name, values in group:
            lines.append(metric_name(name))
            lines += [f'    {value_name(key)}: {amount(key, value)}' for key, value in sorted(values.items())]
    lines += ['', 'These numbers come from the machine that ran the test and have not been verified.',
              f'How each test works: {base_url()}/#/methodology', '',
              f'Public page: {base_url()}/#/r/{public_id}' if public_id
              else 'This result was not published when this report was written.']
    return 'Your Open VPS Benchmark report', '\n'.join(lines) + _footer(rhash)
