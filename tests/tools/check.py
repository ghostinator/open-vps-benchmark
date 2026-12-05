"""Runs every profile's tools once, briefly, against a loopback iperf3 server. Fails unless all succeed."""
import json, subprocess, sys, tempfile, time

sys.path.insert(0, '/home/bench/client')
import benchmark

server = subprocess.Popen(['iperf3', '-s', '-B', '127.0.0.1', '-p', '5201'], stdout=subprocess.DEVNULL)
time.sleep(1)
cfg = {**benchmark.PROFILES['extended'], 'seconds': 1, 'repeats': 1, 'disk_mib': 16, 'memory_mib': 8}
args = benchmark.parser().parse_args(['--accept-impact', '--disk-dir', '/scratch',
                                      '--network-host', '127.0.0.1'])
metrics = benchmark.collect(args, cfg)
server.terminate()
bad = {n: m for n, m in metrics.items() if m['status'] != 'ok'}
print(json.dumps({n: {k: round(v, 3) for k, v in m.get('values', {}).items()} for n, m in metrics.items()}, indent=1))
for name, m in metrics.items():
    if name in ('disk_randread_4k', 'cpu_sysbench_single'):
        print(name, m.get('tool_version'), m.get('command'))
print('FAILED:', json.dumps(bad, indent=1) if bad else 'none', file=sys.stderr)
sys.exit(1 if bad else 0)
