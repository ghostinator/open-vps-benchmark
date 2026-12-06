"""Notification channels over real sockets on 127.0.0.1: what each service would receive, not mocks of post()."""
import base64, json, pathlib, shutil, socket, socketserver, ssl, subprocess, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'client'))
import notify  # noqa: E402

SHORT, FULL = 'Server A <@everyone>\nCPU: 100 MB/s', 'Subject body\nCPU: 100 MB/s'


class Catcher(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        self.server.seen.append((self.path, self.headers.get('Content-Type'), body))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


class Http(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(('127.0.0.1', 0), Catcher)
        self.server.seen = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def test_each_web_channel_receives_its_own_shape_without_markup(self):
        settings = {'SLACK_WEBHOOK_URL': self.base + '/slack', 'DISCORD_WEBHOOK_URL': self.base + '/discord',
                    'TEAMS_WEBHOOK_URL': self.base + '/teams', 'NTFY_URL': self.base + '/ntfy', 'WEBHOOK_URL': self.base + '/hook'}
        self.assertEqual(notify.send(settings, 'subject', SHORT, FULL), [])
        got = {path: (kind, body) for path, kind, body in self.server.seen}
        self.assertEqual(set(got), {'/slack', '/discord', '/teams', '/ntfy', '/hook'})
        text = 'Server A @everyone\nCPU: 100 MB/s'  # angle brackets removed so no mention or markup survives
        self.assertEqual(json.loads(got['/slack'][1]), {'text': text})
        self.assertEqual(json.loads(got['/hook'][1]), {'text': text})
        self.assertEqual(json.loads(got['/discord'][1]), {'content': text, 'allowed_mentions': {'parse': []}})
        self.assertEqual(got['/ntfy'], ('text/plain', text.encode()))
        card = json.loads(got['/teams'][1])['attachments'][0]
        self.assertEqual(card['contentType'], 'application/vnd.microsoft.card.adaptive')
        self.assertEqual([b['text'] for b in card['content']['body']], text.split('\n'))
        self.assertTrue(all(kind == 'application/json' for path, (kind, _) in got.items() if path != '/ntfy'))

    def test_a_failing_channel_does_not_stop_the_others_and_is_named(self):
        class Refuse(Catcher):
            def do_POST(self):
                self.send_response(500)
                self.end_headers()
        bad = HTTPServer(('127.0.0.1', 0), Refuse)
        threading.Thread(target=bad.serve_forever, daemon=True).start()
        self.addCleanup(bad.server_close)
        self.addCleanup(bad.shutdown)
        settings = {'DISCORD_WEBHOOK_URL': f'http://127.0.0.1:{bad.server_port}/x', 'SLACK_WEBHOOK_URL': self.base + '/slack'}
        self.assertEqual(notify.send(settings, 's', 'x', 'x'), ['discord'])
        self.assertEqual([p for p, _, _ in self.server.seen], ['/slack'])

    def test_a_redirect_is_not_followed(self):
        class Redirect(Catcher):
            def do_POST(self):
                self.send_response(302)
                self.send_header('Location', 'http://127.0.0.1:1/elsewhere')
                self.end_headers()
        moved = HTTPServer(('127.0.0.1', 0), Redirect)
        threading.Thread(target=moved.serve_forever, daemon=True).start()
        self.addCleanup(moved.server_close)
        self.addCleanup(moved.shutdown)
        self.assertEqual(notify.send({'WEBHOOK_URL': f'http://127.0.0.1:{moved.server_port}/x'}, 's', 'x', 'x'), ['webhook'])

    def test_telegram_url_and_body(self):
        sent = []
        settings = {'TELEGRAM_BOT_TOKEN': '123456:ABC-def_ghi', 'TELEGRAM_CHAT_ID': '-1001'}
        with mock.patch.object(notify, 'post', side_effect=lambda url, data, kind='application/json': sent.append((url, data))):
            self.assertEqual(notify.send(settings, 's', SHORT, FULL), [])
        self.assertEqual(sent, [('https://api.telegram.org/bot123456:ABC-def_ghi/sendMessage',
                                 {'chat_id': '-1001', 'text': 'Server A @everyone\nCPU: 100 MB/s', 'disable_web_page_preview': True})])
        settings['TELEGRAM_BOT_TOKEN'] = 'not a token/../x'
        with mock.patch.object(notify, 'post') as post:
            self.assertEqual(notify.send(settings, 's', 'x', 'x'), ['telegram'])
        post.assert_not_called()


class Smtp(socketserver.StreamRequestHandler):
    """Just enough SMTP: EHLO, STARTTLS (when offered), AUTH PLAIN, MAIL, RCPT, DATA, QUIT."""
    def reply(self, text):
        self.wfile.write(text.encode() + b'\r\n')
        self.wfile.flush()

    def handle(self):
        box = self.server.box
        self.reply('220 localhost ready')
        while True:
            line = self.rfile.readline().decode().rstrip()
            word = line.split(' ')[0].upper()
            if not line or word == 'QUIT':
                return self.reply('221 bye')
            if word == 'EHLO':
                encrypted = isinstance(self.connection, ssl.SSLSocket)
                self.wfile.write(b'250-localhost\r\n' + (b'250-STARTTLS\r\n' if self.server.starttls and not encrypted else b'')
                                 + (b'250-AUTH PLAIN\r\n' if encrypted or not self.server.starttls else b'') + b'250 OK\r\n')
                self.wfile.flush()
            elif word == 'STARTTLS':
                self.reply('220 go ahead')
                try:
                    self.connection = self.server.tls.wrap_socket(self.connection, server_side=True)
                except ssl.SSLError:  # the client refused our certificate: expected in one test
                    return
                self.rfile, self.wfile = self.connection.makefile('rb'), self.connection.makefile('wb')
            elif word == 'AUTH':
                box['auth'] = base64.b64decode(line.split(' ')[2]).split(b'\0')
                self.reply('235 ok')
            elif word in ('MAIL', 'RCPT'):
                box.setdefault(word, line)
                self.reply('250 OK')
            elif word == 'DATA':
                self.reply('354 end with .')
                body = []
                while (row := self.rfile.readline().decode().rstrip('\r\n')) != '.':
                    body.append(row)
                box['data'] = '\n'.join(body)
                self.reply('250 queued')
            else:
                self.reply('250 OK')


class Mail(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('openssl'):
            raise unittest.SkipTest('openssl is needed to make a test certificate')
        cls.dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.dir.cleanup)
        d = pathlib.Path(cls.dir.name)
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=localhost',
                        '-addext', 'subjectAltName=DNS:localhost', '-keyout', d / 'k.pem', '-out', d / 'c.pem'],
                       check=True, capture_output=True)
        cls.cert = d / 'c.pem'
        cls.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.tls.load_cert_chain(d / 'c.pem', d / 'k.pem')

    def serve(self, starttls=True):
        server = socketserver.ThreadingTCPServer(('127.0.0.1', 0), Smtp)
        server.box, server.starttls, server.tls = {}, starttls, self.tls
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def settings(self, server):
        return {'SMTP_HOST': 'localhost', 'SMTP_PORT': str(server.server_address[1]), 'SMTP_USER': 'me@example.com',
                'SMTP_PASSWORD': 'pw', 'SMTP_TO': 'you@example.com'}

    def test_message_is_sent_over_verified_starttls_with_login(self):
        server = self.serve()
        trusting = ssl.create_default_context(cafile=str(self.cert))
        with mock.patch.object(notify.ssl, 'create_default_context', return_value=trusting):
            self.assertEqual(notify.send(self.settings(server), 'The subject', 'short', 'The full text\nline two'), [])
        box = server.box
        self.assertEqual(box['auth'], [b'', b'me@example.com', b'pw'])
        self.assertIn('me@example.com', box['MAIL'])
        self.assertIn('you@example.com', box['RCPT'])
        self.assertIn('Subject: The subject', box['data'])
        self.assertIn('The full text', box['data'])

    def test_a_certificate_that_is_not_trusted_is_refused_before_login(self):
        server = self.serve()
        self.assertEqual(notify.send(self.settings(server), 's', 'x', 'x'), ['email'])  # default trust store does not know the test certificate
        self.assertNotIn('auth', server.box)

    def test_a_server_without_starttls_gets_no_password(self):
        server = self.serve(starttls=False)
        self.assertEqual(notify.send(self.settings(server), 's', 'x', 'x'), ['email'])
        self.assertNotIn('auth', server.box)


if __name__ == '__main__':
    unittest.main()
