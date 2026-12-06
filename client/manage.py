#!/usr/bin/env python3
"""Compare local results, or manage a submission. Upload, publication and e-mail each need their own consent flag."""
import argparse, json, os, pathlib, secrets, urllib.error, urllib.request
from urllib.parse import urlsplit

POLICY = 'v1'


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # never forward the management token elsewhere
        return None


_open = urllib.request.build_opener(_NoRedirect).open


def server_url(value):
    parts = urlsplit(value)
    if parts.scheme != 'https' and not (parts.scheme == 'http' and parts.hostname in ('127.0.0.1', 'localhost', '::1')):
        raise SystemExit('--server must be https (http only for localhost)')
    return value.rstrip('/')


def call(server, method, path, body=None, token=None):
    headers = {'Content-Type': 'application/json', 'User-Agent': 'open-vps-benchmark/0.4'}  # some proxies block the default
    if token:
        headers['Authorization'] = 'Bearer ' + token
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(server_url(server) + path, data=data, headers=headers, method=method)
    try:
        with _open(req, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise SystemExit(f'Server returned {exc.code}: {exc.read(2000).decode(errors="replace")}')
    except urllib.error.URLError as exc:
        raise SystemExit(f'Could not reach server: {exc.reason}')


def save_private(path, document, create=False):
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if create else os.O_TRUNC)
    with os.fdopen(os.open(str(path), flags, 0o600), 'w') as f:
        json.dump(document, f, indent=2)


def series_secret(path):
    """The per-machine secret that groups your uploads for a private chart. Created once, readable by you only."""
    path = pathlib.Path(path or (os.environ.get('XDG_CONFIG_HOME') or pathlib.Path.home() / '.config') / 'open-vps-benchmark' / 'series-token')
    if path.exists():
        return path.read_text().strip()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    secret = secrets.token_urlsafe(32)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(secret + '\n')
    return secret


def upload(a):
    if not a.consent_upload:
        raise SystemExit('Nothing sent. Add --consent-upload to store this result privately on the server.')
    result = json.loads(pathlib.Path(a.result).read_text())
    path = pathlib.Path(a.credentials or a.result + '.credentials.json')
    if path.exists():
        saved = json.loads(path.read_text())
        if saved.get('id') or saved.get('server') != server_url(a.server):
            raise SystemExit(f'{path} already belongs to an upload; choose another --credentials path')
    else:
        # Saved before sending: a lost response cannot lose the token, and a retry is idempotent.
        saved = {'server': server_url(a.server), 'management_token': secrets.token_urlsafe(32)}
        save_private(path, saved, create=True)
    reply = call(saved['server'], 'POST', '/api/v1/submissions',
                 {'result': result, 'upload_consent': True, 'policy_version': POLICY, 'management_token': saved['management_token'],
                  **({'series_token': series_secret(a.series_file)} if a.track_server else {})})
    saved['id'] = reply['id']
    save_private(path, saved)
    print(f'Uploaded privately. Submission {saved["id"]}. Keep {path} secret: it is the only way to manage or delete it.')
    if not a.no_link:
        print(f'Manage, publish or delete in your browser (the link is a secret): {saved["server"]}/#/manage/{saved["id"]}/{saved["management_token"]}')
    if a.track_server:
        print(f'Private page of this machine over time (the link is a secret and also lets you publish or delete its results): {saved["server"]}/#/series/{series_secret(a.series_file)}')


def remote(a):
    saved = json.loads(pathlib.Path(a.credentials).read_text())
    if not saved.get('id'):
        raise SystemExit('Upload did not complete; run upload again with the same --credentials')
    base = f'/api/v1/submissions/{saved["id"]}'
    if a.command == 'show':
        method, path, body = 'GET', base, None
    elif a.command == 'status':
        method, path, body = 'GET', base + '/status', None
    elif a.command == 'publish':
        if not a.consent_publication:
            raise SystemExit('Nothing sent. Add --consent-publication to publish an anonymised summary.')
        method, path, body = 'POST', base + '/publish', {'publish_consent': True, 'policy_version': POLICY}
    elif a.command == 'unpublish':
        method, path, body = 'POST', base + '/unpublish', None
    elif a.command == 'delete':
        if not a.yes:
            raise SystemExit('Nothing sent. Add --yes: deletion cannot be undone.')
        method, path, body = 'DELETE', base, None
    elif a.command == 'email':
        if not a.consent_email:
            raise SystemExit('Nothing sent. Add --consent-email to request a report by e-mail.')
        method, path, body = 'POST', base + '/email', {'recipient': a.recipient, 'email_consent': True, 'policy_version': POLICY}
    else:
        method, path, body = 'POST', base + '/email/withdraw', None
    reply = call(saved['server'], method, path, body, saved['management_token'])
    print(json.dumps(reply, indent=2))
    return reply


def compare(a):
    documents = [json.loads(pathlib.Path(p).read_text()) for p in a.results]
    names = sorted({n for d in documents for n in d.get('metrics', {})})
    print('metric.value  (change relative to first file; only identical method versions are compared)')
    for name in names:
        records = [d.get('metrics', {}).get(name) or {} for d in documents]
        base = records[0]
        for key in sorted(base.get('values') or {}):
            cells = [f'{base["values"][key]:,.2f}']
            for record in records[1:]:
                value = (record.get('values') or {}).get(key)
                if value is None:
                    cells.append('-')
                elif record.get('method') != base.get('method') or (
                        not name.startswith('network_public_') and len({d.get('profile') for d in documents}) > 1):
                    cells.append(f'{value:,.2f} (not comparable)')
                else:
                    change = f' ({(value / base["values"][key] - 1) * 100:+.1f}%)' if base['values'][key] else ''
                    cells.append(f'{value:,.2f}{change}')
            print(f'{name}.{key}: ' + ' | '.join(cells))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    c = sub.add_parser('compare', help='Local only')
    c.add_argument('results', nargs='+')
    c.set_defaults(run=compare)
    u = sub.add_parser('upload')
    u.add_argument('result')
    u.add_argument('--server', required=True)
    u.add_argument('--credentials')
    u.add_argument('--consent-upload', action='store_true')
    u.add_argument('--track-server', action='store_true', help='Group this machine\'s uploads with a secret kept on this machine, for a private chart')
    u.add_argument('--no-link', action='store_true', help=argparse.SUPPRESS)  # scheduled runs: keep the management link out of the journal
    u.add_argument('--series-file', help='Where that secret is kept (default ~/.config/open-vps-benchmark/series-token)')
    u.set_defaults(run=upload)
    for name in ('show', 'status', 'publish', 'unpublish', 'delete', 'email', 'email-withdraw'):
        s = sub.add_parser(name)
        s.add_argument('--credentials', required=True)
        s.set_defaults(run=remote)
        if name == 'publish':
            s.add_argument('--consent-publication', action='store_true')
        if name == 'delete':
            s.add_argument('--yes', action='store_true')
        if name == 'email':
            s.add_argument('--recipient', required=True)
            s.add_argument('--consent-email', action='store_true')
    a = p.parse_args(argv)
    a.run(a)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
