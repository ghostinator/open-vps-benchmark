"""Server-side only Postal adapter. One attempt per call; callers decide whether a retry is safe."""
import json, os, re, socket, ssl, urllib.error, urllib.request

POSTAL_HOST = 'https://app.ghosties.email'
USER_AGENT = 'open-vps-benchmark/0.4'  # the Cloudflare proxy rejects Python's default (error 1010)


class PostalError(RuntimeError):
    """outcome: 'retry' (provably never received), 'failed' (rejected) or 'unknown' (may have been accepted)."""
    def __init__(self, outcome, message):
        super().__init__(message)
        self.outcome = outcome


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a redirect must never receive the server API key
        return None


_open = urllib.request.build_opener(_NoRedirect).open


def send_report(recipient, subject, body, tag=None, opener=None):
    url = os.environ['POSTAL_BASE_URL'].rstrip('/')
    if url != POSTAL_HOST:
        raise ValueError(f'Postal host must be {POSTAL_HOST}')
    key = os.environ['POSTAL_API_KEY']
    sender = os.environ['POSTAL_FROM']
    if not recipient or '\n' in recipient or '\r' in recipient:
        raise ValueError('Invalid recipient')
    message = {'to': [recipient], 'from': sender, 'subject': subject, 'plain_body': body}
    if tag:
        message['tag'] = tag  # echoed in webhooks for reconciliation
    req = urllib.request.Request(url + '/api/v1/send/message', data=json.dumps(message).encode(),
                                 headers={'Content-Type': 'application/json', 'User-Agent': USER_AGENT,
                                          'X-Server-API-Key': key}, method='POST')
    try:
        with (opener or _open)(req, timeout=15) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise PostalError('unknown' if exc.code >= 500 else 'failed', f'Postal HTTP {exc.code}') from None
    except urllib.error.URLError as exc:
        # DNS, refused connection and TLS verification all fail before the request is written.
        unsent = isinstance(exc.reason, (socket.gaierror, ConnectionRefusedError, ssl.SSLCertVerificationError))
        raise PostalError('retry' if unsent else 'unknown', 'Postal connection failed') from None
    except (OSError, ValueError):
        raise PostalError('unknown', 'Postal response missing or unreadable') from None
    if not isinstance(payload, dict) or payload.get('status') != 'success':
        data = payload.get('data') if isinstance(payload, dict) else None
        code = data.get('code') if isinstance(data, dict) else None  # e.g. AccessDenied; letters only, safe to log
        raise PostalError('failed', f'Postal rejected message ({re.sub("[^A-Za-z]", "", str(code))[:40]})')
    return payload.get('data') or {}
