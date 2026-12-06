"""Runs the three server tests as root, where they must switch to `nobody`; every one must succeed and leave nothing behind."""
import os, sys

sys.path.insert(0, '/home/bench/client')
import standard

assert os.geteuid() == 0, 'run as root'
failed = []
for name, record in (('nginx', standard.nginx_static(2, 1)), ('postgresql', standard.postgresql('/scratch', 2, 1)),
                     ('redis', standard.redis(2, 1))):
    print(name, record['status'], record.get('values') or record.get('reason'), flush=True)
    if record['status'] != 'ok':
        failed.append(name)
names = [open(f'/proc/{d}/comm').read().strip() for d in os.listdir('/proc') if d.isdigit() and os.path.exists(f'/proc/{d}/comm')]
stray = [n for n in names if n in ('nginx', 'postgres', 'redis-server')]
print('scratch contents:', os.listdir('/scratch'), 'stray processes:', stray)
sys.exit(1 if failed or stray or os.listdir('/scratch') else 0)
