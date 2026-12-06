#!/usr/bin/env python3
"""One command for a benchmark run: save it, optionally upload, publish, e-mail, message you, and repeat on a timer.

Options not listed here go to the benchmark (see client/benchmark.py --help). Everything that leaves the
machine is off unless its own flag is present, including on scheduled runs.
"""
import argparse, datetime, fcntl, json, os, pathlib, shutil, socket, stat, subprocess, sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import benchmark, manage, notify  # noqa: E402
from api import summary  # noqa: E402

SERVER = 'https://vpsbench.sanluisvalley.industries'
UNIT = 'open-vps-benchmark'
HEADLINE = ('sustained_fraction', 'transactions_per_second', 'requests_per_second', 'writes_per_second', 'lookups_per_second', 'commits_per_second', 'signatures_rsa2048_per_second',
            'xz_bytes_per_second', 'events_per_second', 'bytes_per_second', 'mib_per_second', 'bits_per_second', 'iops', 'read_iops', 'write_iops',
            'jitter_ms', 'lost_percent')


def parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--consent-upload', action='store_true', help='Store the complete result privately on --server')
    p.add_argument('--consent-publication', action='store_true', help='Also publish the anonymised summary')
    p.add_argument('--track-server', action='store_true', help='Group this machine\'s uploads with a private secret, so you can chart it over time')
    p.add_argument('--series-file', help=argparse.SUPPRESS)
    p.add_argument('--email', metavar='ADDRESS', help='Ask --server to e-mail the report; you confirm each one by link')
    p.add_argument('--consent-email', action='store_true')
    p.add_argument('--server', default=SERVER)
    p.add_argument('--notify', action='store_true', help='Send a summary to the channels in the notification settings')
    p.add_argument('--notify-config', type=pathlib.Path, default=notify.default_config())
    p.add_argument('--setup-notify', action='store_true', help='Create an empty settings file and stop')
    p.add_argument('--test-notify', action='store_true', help='Send a test message and stop')
    p.add_argument('--results-dir', type=pathlib.Path,
                   default=pathlib.Path(os.environ.get('XDG_DATA_HOME') or pathlib.Path.home() / '.local/share') / UNIT)
    p.add_argument('--schedule', choices=('daily', 'weekly', 'monthly'), help='Run now, then repeat with a systemd timer')
    p.add_argument('--accept-recurring-data-use', action='store_true', help='Needed to schedule --public-network')
    p.add_argument('--unschedule', action='store_true', help='Remove the timer and stop')
    p.add_argument('--scheduled-run', action='store_true', help=argparse.SUPPRESS)
    return p


def editable_by_others(paths):
    """The first path, or folder above it, that someone other than root could change."""
    for path in map(pathlib.Path, paths):
        for chain in (path.absolute(), path.resolve()):
            for item in (chain, *chain.parents):
                if os.path.lexists(item):
                    info = item.lstat()
                    if info.st_uid != 0 or (not stat.S_ISLNK(info.st_mode) and info.st_mode & 0o022):
                        return item
    return None


def root_job_paths(a):
    """Everything a root timer would execute or write through."""
    code = [HERE, HERE.parent / 'api']
    return [sys.executable, *code, *(f for folder in code for f in folder.rglob('*')), a.results_dir,
            *([a.notify_config] if a.notify else [])]


def check(p, a, rest):
    """Refuse incomplete consent before spending minutes benchmarking."""
    if any(r == '--output' or r.startswith('--output=') for r in rest):
        p.error('Results are named by time; choose the folder with --results-dir')
    if (a.consent_publication or a.email or a.consent_email) and not a.consent_upload:
        p.error('Publishing and e-mail need the result on the server: add --consent-upload')
    if a.track_server and not a.consent_upload:
        p.error('--track-server needs --consent-upload')
    if bool(a.email) != a.consent_email:
        p.error('E-mail needs both --email ADDRESS and --consent-email')
    if a.consent_upload:
        manage.server_url(a.server)
    if a.schedule:
        if not shutil.which('systemctl'):  # found out now, not after the benchmark
            p.error('--schedule needs a Linux system with systemd')
        if a.email:
            p.error('--email cannot be scheduled: every run would send another confirmation message. '
                    'Use --notify with the SMTP settings instead')
        if os.geteuid() == 0 and (weak := editable_by_others(root_job_paths(a))):
            p.error(f'Not scheduling as root: {weak} can be changed by another user, who could then run code as root. '
                    'Run this as your normal user (without sudo), or use a copy and folders owned only by root')
        if a.consent_publication and a.schedule == 'daily':
            p.error('Daily publication would fill the rankings with one machine: use weekly or monthly')
        if '--public-network' in rest and not a.accept_recurring_data_use:
            runs = {'daily': 30, 'weekly': 5, 'monthly': 1}[a.schedule]
            p.error(f'Scheduled public network tests repeat the transfer: up to about {10 * runs} GB a month at 1 Gbit/s, '
                    f'{100 * runs} GB at 10 Gbit/s. Add --accept-recurring-data-use to accept that.')


def headline(result, public_url=None):
    """A short message: one line per test with its main figures. Never contains the management token or link."""
    who = ', '.join(filter(None, (summary.unlinkable(result.get('provider')), summary.unlinkable(result.get('region')))))
    lines = [f'Open VPS Benchmark: {who or socket.gethostname()} ({result.get("profile")} profile)']
    for name, values in summary.measured(result):
        if name in ('cpu_python_sha256', 'memory_page_touch', 'workload_web_app', 'workload_process_spawn'):  # exploratory, not comparable
            continue
        keys = [k for k in HEADLINE if k in values] or sorted(values)[:1]
        shown = ', '.join(summary.amount(k, values[k]) + (f' {k.split("_")[0]}' if k in ('read_iops', 'write_iops', 'lost_percent') else '')
                          for k in keys[:2])
        lines.append(f'{summary.metric_name(name)}: {shown}')
    failed = [summary.metric_name(n) for n, m in (result.get('metrics') or {}).items() if m.get('status') == 'failed']
    if failed:
        lines.append('Failed: ' + ', '.join(failed))
    lines.append(f'Public page: {public_url}' if public_url else 'Not published.')
    return '\n'.join(lines)


def run(a, rest):
    """Returns (result or None, public page or None, list of problems)."""
    folder = a.results_dir
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    output = folder / f'result-{stamp}.json'  # ponytail: kept forever, a few kB each; prune by hand
    benchmark.main([*rest, '--output', str(output)])
    result, page, problems = json.loads(output.read_text()), None, []
    if a.consent_upload:
        credentials = str(output) + '.credentials.json'
        step = 'Upload'
        try:
            manage.main(['upload', str(output), '--server', a.server, '--credentials', credentials, '--consent-upload',
                         *(['--no-link'] if a.scheduled_run else []),
                         *(['--track-server', *(['--series-file', a.series_file] if a.series_file else [])] if a.track_server else [])])
            remote = lambda command, **extra: manage.remote(argparse.Namespace(command=command, credentials=credentials, **extra))
            if a.consent_publication:
                step = 'Publication'
                page = manage.server_url(a.server) + remote('publish', consent_publication=True)['page']
            if a.email:
                step = 'E-mail request'
                remote('email', recipient=a.email, consent_email=True)
                print('Open the confirmation message within 24 hours to receive the report.')
        except (SystemExit, OSError, ValueError, KeyError) as exc:
            problems.append(f'{step} failed: {str(exc)[:300]}')
    return result, page, problems


def quote(value):
    if '\n' in value or '\r' in value:
        raise SystemExit('Arguments for a scheduled run cannot contain line breaks')
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$') + '"'


def units(frequency, argv, directory):
    """systemd service and timer text. The consent flags are visible in the service file."""
    kept, skip = [], False
    for item in argv:
        if skip or item == '--schedule' or item.startswith('--schedule='):
            skip = item == '--schedule'
            continue
        kept.append(item)
    command = ' '.join(quote(v) for v in (sys.executable, str(HERE / 'auto.py'), *kept, '--scheduled-run'))
    service = (f'[Unit]\nDescription=Open VPS Benchmark run\nWants=network-online.target\nAfter=network-online.target\n\n'
               f'[Service]\nType=oneshot\nWorkingDirectory={directory.replace("%", "%%")}\nExecStart={command}\n')
    timer = (f'[Unit]\nDescription=Open VPS Benchmark {frequency} run\n\n[Timer]\nOnCalendar={frequency}\n'
             f'RandomizedDelaySec=6h\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n')
    return service, timer


def systemd():
    root = os.geteuid() == 0
    folder = pathlib.Path('/etc/systemd/system') if root else pathlib.Path.home() / '.config/systemd/user'
    def control(*args):
        try:
            subprocess.run(['systemctl', *([] if root else ['--user']), *args], check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise SystemExit(f'systemd is needed for scheduling: {exc}')
    return root, folder, control


def schedule(a, argv):
    root, folder, control = systemd()
    folder.mkdir(parents=True, exist_ok=True)
    pinned = ['--results-dir', str(a.results_dir.absolute()), '--notify-config', str(a.notify_config.absolute())]
    service, timer = units(a.schedule, [*argv, *pinned], os.getcwd())
    (folder / f'{UNIT}.service').write_text(service)
    (folder / f'{UNIT}.timer').write_text(timer)
    control('daemon-reload')
    control('enable', '--now', f'{UNIT}.timer')
    print(f'Scheduled {a.schedule}, at a random time within 6 hours. Remove with --unschedule.')
    if not root:
        print(f'So it also runs while you are logged out: sudo loginctl enable-linger {os.environ.get("USER", "$USER")}')


def unschedule():
    _, folder, control = systemd()
    if not (folder / f'{UNIT}.timer').exists():
        print('No schedule is installed for this user.')
        return
    control('disable', '--now', f'{UNIT}.timer')
    for suffix in ('service', 'timer'):
        (folder / f'{UNIT}.{suffix}').unlink(missing_ok=True)
    control('daemon-reload')
    print('Schedule removed.')


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    p = parser()
    a, rest = p.parse_known_args(argv)
    a.results_dir, a.notify_config = a.results_dir.expanduser(), a.notify_config.expanduser()
    if a.setup_notify:
        if a.notify_config.exists():
            print(f'Already there: {a.notify_config}')
        else:
            notify.create(a.notify_config)
            print(f'Created {a.notify_config}. Fill in the channels you want, then run with --test-notify.')
        return 0
    if a.unschedule:
        unschedule()
        return 0
    settings = notify.load(a.notify_config) if a.notify or a.test_notify else None
    if a.test_notify:
        text = f'Open VPS Benchmark test message from {socket.gethostname()}.'
        return 1 if notify.send(settings, 'Open VPS Benchmark test', text, text) else 0
    check(p, a, rest)
    a.results_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(a.results_dir / 'run.lock', 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit('Another run is still going; not starting a second one.')
        try:
            result, page, problems = run(a, rest)
        except BaseException as exc:
            if settings and not (isinstance(exc, SystemExit) and exc.code == 2):  # 2: bad options, shown on screen
                text = f'Open VPS Benchmark run FAILED on {socket.gethostname()}: {type(exc).__name__}'
                notify.send(settings, 'Open VPS Benchmark run failed', text, text)
            raise
    if settings:
        short = '\n'.join([headline(result, page), *problems])
        full = '\n'.join([*summary.result_lines(result), '', f'Public page: {page}' if page else 'Not published.', *problems,
                          '', 'These numbers have not been verified.'])
        problems += [f'Notification failed: {name}' for name in notify.send(settings, 'Open VPS Benchmark results', short, full)]
    if a.schedule and not a.scheduled_run:
        if problems:
            print('Not scheduled: fix the problems below and run the same command again.')
        else:
            schedule(a, argv)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
