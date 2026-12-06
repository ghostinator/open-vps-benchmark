"""Recipient encryption, blind index, signed e-mail links and message text."""
import base64, hashlib, hmac, os, re, secrets
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .summary import result_lines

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


def report_message(result, public_id, rhash):
    lines = ['Hello,', '', 'Here is the Open VPS Benchmark report that you asked for and confirmed.', '', *result_lines(result)]
    lines += ['', 'These numbers come from the machine that ran the test and have not been verified.',
              f'How each test works: {base_url()}/#/methodology', '',
              f'Public page: {base_url()}/#/r/{public_id}' if public_id
              else 'This result was not published when this report was written.']
    return 'Your Open VPS Benchmark report', '\n'.join(lines) + _footer(rhash)
