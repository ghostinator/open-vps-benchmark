import contextlib, io, json, os, pathlib, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'client'))
import auto, notify  # noqa: E402
from tests.sample import result  # noqa: E402

TOKEN = 'SECRET-management-token'
SECRET_URL = 'https://hooks.invalid/services/SECRET-PATH'


class Auto(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = pathlib.Path(self.dir.name)
        self.calls, self.sent, self.bodies = [], [], []

    def go(self, *args, fail=None, config=None):
        def bench(argv):
            pathlib.Path(argv[argv.index('--output') + 1]).write_text(json.dumps(result()))
        def call(server, method, path, body=None, token=None):
            self.calls.append(path)
            self.bodies.append(body)
            if fail and path.endswith(fail):
                raise SystemExit('Server returned 429: slow down')
            return {'id': 'abc', 'page': '/#/r/public-id'}
        def post(url, data, content_type='application/json'):
            self.sent.append((url, data))
        extra = ['--notify', '--notify-config', str(config)] if config else []
        out = io.StringIO()
        with mock.patch.object(auto.benchmark, 'main', side_effect=bench), mock.patch.object(auto.manage, 'call', side_effect=call), \
                mock.patch.object(auto.manage.secrets, 'token_urlsafe', return_value=TOKEN), \
                mock.patch.object(notify, 'post', side_effect=post), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = auto.main(['--accept-impact', '--results-dir', str(self.path), *args, *extra])
        return code, out.getvalue()

    def config(self, text, mode=0o600):
        path = self.path / 'notify.conf'
        path.write_text(text)
        path.chmod(mode)
        return path

    def test_server_tracking_is_opt_in_and_the_secret_stays_private_and_stable(self):
        file = self.path / 'series-token'
        self.go('--consent-upload')
        self.assertNotIn('series_token', self.bodies[-1])
        self.assertFalse(file.exists())
        with self.assertRaises(SystemExit):
            self.go('--track-server')  # tracking needs the upload it is attached to
        _, output = self.go('--consent-upload', '--track-server', '--series-file', str(file))
        first = self.bodies[-1]['series_token']
        self.assertEqual(oct(file.stat().st_mode & 0o777), '0o600')
        self.assertIn(f'/#/series/{first}', output)
        self.go('--consent-upload', '--track-server', '--series-file', str(file))
        self.assertEqual(self.bodies[-1]['series_token'], first)

    def test_nothing_leaves_without_its_flag(self):
        self.assertEqual(self.go()[0], 0)
        self.assertEqual((self.calls, self.sent), ([], []))
        self.go('--consent-upload')
        self.assertEqual(self.calls, ['/api/v1/submissions'])
        for incomplete in (['--consent-publication'], ['--email', 'a@example.com', '--consent-email'],
                           ['--consent-upload', '--email', 'a@example.com'], ['--consent-upload', '--consent-email'],
                           ['--output', 'x.json']):
            self.calls.clear()
            with self.assertRaises(SystemExit, msg=incomplete):
                self.go(*incomplete)
            self.assertEqual(self.calls, [])

    def test_scheduled_runs_keep_the_management_link_out_of_the_journal(self):
        code, output = self.go('--consent-upload', '--scheduled-run')
        self.assertEqual(code, 0, output)
        self.assertNotIn('/#/manage', output)
        self.assertNotIn(TOKEN, output)

    def test_upload_publish_email_and_messages_carry_no_secret(self):
        config = self.config(f'SLACK_WEBHOOK_URL={SECRET_URL}\nTEAMS_WEBHOOK_URL={SECRET_URL}\nDISCORD_WEBHOOK_URL={SECRET_URL}\n'
                             'TELEGRAM_BOT_TOKEN=123:abc\nTELEGRAM_CHAT_ID=42\n#NTFY_URL=https://off.invalid\n')
        code, output = self.go('--consent-upload', '--track-server', '--series-file', str(self.path / 'series'), '--consent-publication', '--email', 'a@example.com', '--consent-email', config=config)
        self.assertEqual(code, 0, output)
        self.assertEqual([c.rsplit('/', 1)[1] for c in self.calls], ['submissions', 'publish', 'email'])
        self.assertEqual(len(self.sent), 4)
        for url, data in self.sent:
            text = json.dumps(data)
            self.assertIn('ExampleHost', text)
            self.assertIn('/#/r/public-id', text)
            for secret in (TOKEN, '/#/manage', 'SECRET', 'a@example.com'):
                self.assertNotIn(secret, text)
        self.assertEqual(output.count(TOKEN), 2)  # the management link and the chart link, printed on the console only; never in a message above
        self.assertIn('/#/manage/abc/' + TOKEN, output)
        self.assertNotIn('SECRET-PATH', output)
        by_url = {url: data for url, data in self.sent if 'telegram' not in url}
        self.assertEqual(len(by_url), 1)  # same address for all three here; check shapes instead
        shapes = [set(data) for _, data in self.sent]
        for expected in ({'text'}, {'content', 'allowed_mentions'}, {'type', 'attachments'}, {'chat_id', 'text', 'disable_web_page_preview'}):
            self.assertIn(expected, shapes)

    def test_failures_are_reported_and_secrets_stay_out_of_errors(self):
        config = self.config(f'SLACK_WEBHOOK_URL={SECRET_URL}\n')
        code, output = self.go('--consent-upload', fail='submissions', config=config)
        self.assertEqual(code, 1)
        self.assertIn('Upload failed', self.sent[0][1]['text'])
        with mock.patch.object(notify, 'post', side_effect=OSError(SECRET_URL)), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(notify.send(notify.load(config), 's', 'x', 'x'), ['slack'])
        self.assertNotIn('SECRET', out.getvalue())
        with self.assertRaisesRegex(ValueError, 'https'):
            notify.post('http://example.com/hook', {})

    def test_settings_must_be_private(self):
        with self.assertRaisesRegex(SystemExit, 'chmod 600'):
            notify.load(self.config(f'SLACK_WEBHOOK_URL={SECRET_URL}\n', 0o644))
        created = self.path / 'new' / 'notify.conf'
        notify.create(created)
        self.assertEqual(created.stat().st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(SystemExit, 'No channel'):
            notify.load(created)

    def test_email_uses_encryption_before_login(self):
        smtp = mock.MagicMock()
        with mock.patch.object(notify.smtplib, 'SMTP', return_value=smtp):
            notify.mail({'SMTP_HOST': 'mail.invalid', 'SMTP_TO': 'a@example.com', 'SMTP_USER': 'u@example.com', 'SMTP_PASSWORD': 'p'}, 's', 'b')
        self.assertEqual([c[0] for c in smtp.method_calls], ['starttls', 'login', 'send_message'])

    def test_schedule_rules_and_units(self):
        systemd = mock.patch.object(auto.shutil, 'which', return_value='/usr/bin/systemctl')
        systemd.start()
        self.addCleanup(systemd.stop)
        for refused in (['--schedule', 'daily', '--consent-upload', '--consent-publication'],
                        ['--schedule', 'weekly', '--public-network', '--accept-data-use']):
            with self.assertRaises(SystemExit):
                self.go(*refused)
        argv = ['--accept-impact', '--schedule', 'weekly', '--provider', 'A "b" $HOME 5%', '--consent-upload']
        service, timer = auto.units('weekly', argv, '/srv/x')
        self.assertIn(r'"--provider" "A \"b\" $$HOME 5%%" "--consent-upload" "--scheduled-run"', service)
        self.assertNotIn('--schedule"', service)
        self.assertNotIn('--consent-publication', service)
        for line in ('OnCalendar=weekly', 'RandomizedDelaySec=6h', 'Persistent=true'):
            self.assertIn(line, timer)
        with mock.patch.object(auto, 'schedule') as install:
            self.go('--schedule', 'weekly')
            self.go('--schedule', 'weekly', '--scheduled-run')
            self.go('--schedule', 'weekly', '--consent-upload', fail='submissions')
        self.assertEqual(install.call_count, 1)

    def test_email_is_never_scheduled(self):
        with mock.patch.object(auto.shutil, 'which', return_value='/usr/bin/systemctl'), self.assertRaises(SystemExit):
            self.go('--schedule', 'weekly', '--consent-upload', '--email', 'a@example.com', '--consent-email')
        self.assertEqual(self.calls, [])

    @unittest.skipIf(os.geteuid() == 0, 'needs files owned by an ordinary user')
    def test_root_timer_refuses_code_or_folders_others_can_change(self):
        self.assertIsNone(auto.editable_by_others(['/usr/bin/env']))
        self.assertIsNotNone(auto.editable_by_others([self.path]))
        with mock.patch.object(auto.shutil, 'which', return_value='/usr/bin/systemctl'), \
                mock.patch.object(auto.os, 'geteuid', return_value=0), mock.patch.object(auto, 'schedule') as install:
            with self.assertRaises(SystemExit):
                self.go('--schedule', 'weekly')
        install.assert_not_called()

    def test_only_one_run_at_a_time(self):
        import fcntl
        with open(self.path / 'run.lock', 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(SystemExit, 'Another run'):
                self.go()

    def test_shell_script_installs_only_when_asked(self):
        fake = self.path / 'bin'
        fake.mkdir()
        for name, body in (('apt-get', f'echo "$@" >> {self.path}/apt.log'), ('python3', 'echo "python $*"'), ('sudo', '"$@"')):
            (fake / name).write_text(f'#!/bin/sh\n{body}\n')
            (fake / name).chmod(0o755)
        for tool in ('id', 'dirname', 'env'):
            os.symlink(subprocess.check_output(['/bin/sh', '-c', f'command -v {tool}'], text=True).strip(), fake / tool)
        run = lambda *a: subprocess.run(['/bin/sh', str(ROOT / 'scripts/benchmark.sh'), *a], env={'PATH': str(fake)},
                                        capture_output=True, text=True, check=True)
        done = run('--accept-impact', '--provider', 'Two words')
        self.assertIn('--accept-impact --provider Two words', done.stdout)
        self.assertIn('Not installed', done.stderr)
        self.assertFalse((self.path / 'apt.log').exists())
        done = run('--install-tools', '--accept-impact')
        self.assertIn('install -y --no-install-recommends openssl sysbench fio iperf3', (self.path / 'apt.log').read_text())
        self.assertNotIn('--install-tools', done.stdout)

    def test_server_software_is_installed_only_with_its_own_flag(self):
        fake = self.path / 'bin2'
        fake.mkdir()
        for name, body in (('python3', 'echo "python $*"'), ('openssl', ':'), ('sysbench', ':'), ('fio', ':'), ('iperf3', ':')):
            (fake / name).write_text(f'#!/bin/sh\n{body}\n')
            (fake / name).chmod(0o755)
        os.symlink(subprocess.check_output(['/bin/sh', '-c', 'command -v dirname'], text=True).strip(), fake / 'dirname')
        run = lambda *a: subprocess.run(['/bin/sh', str(ROOT / 'scripts/benchmark.sh'), *a], env={'PATH': str(fake)},
                                        capture_output=True, text=True)
        done = run('--accept-impact', '--install-tools')  # --install-tools alone never installs servers
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn('Installing', done.stdout)
        done = run('--accept-impact', '--install-servers')  # no apt-get on this PATH: refuses, runs nothing
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('Debian and Ubuntu only', done.stderr)
        self.assertNotIn('python', done.stdout)
        script = (ROOT / 'scripts/install-servers.sh').read_text()
        for guard in ('policy-rc.d', 'create_main_cluster = false', 'systemctl disable --now', 'trap cleanup EXIT'):
            self.assertIn(guard, script)


if __name__ == '__main__':
    unittest.main()
