"""Runs the real client end to end on Linux, briefly, against a loopback iperf3 server.
Prints the result file on stdout so the host can validate it against the server schema."""
import json, pathlib, subprocess, sys, time

sys.path.insert(0, '/home/bench/client')
import benchmark

server = subprocess.Popen(['iperf3', '-s', '-B', '127.0.0.1', '-p', '5201'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(1)
benchmark.PROFILES['extended'] = {**benchmark.PROFILES['extended'], 'seconds': 1, 'repeats': 1, 'disk_mib': 16, 'memory_mib': 8}
output = pathlib.Path('/scratch/out.json')
real_stdout, sys.stdout = sys.stdout, sys.stderr
benchmark.main(['--accept-impact', '--profile', 'extended', '--disk-dir', '/scratch', '--network-host', '127.0.0.1',
                '--output', str(output)])
sys.stdout = real_stdout
server.terminate()
print(output.read_text())
