"""Parser and safety tests. sysbench/fio fixtures are hand-written from their documented formats;
tests/tools/check.sh runs the same modules against the real tools."""
import contextlib, io, json, pathlib, sys, tempfile, unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'client'))
import standard

from api.models import METRICS, Result, public_view

SYSBENCH_CPU = 'CPU speed:\n    events per second:  1234.56\n'
SYSBENCH_MEM = 'Total operations: 10 ( 5.00 per second)\n\n102400.00 MiB transferred (10234.50 MiB/sec)\n'
OPENSSL = '+H:16384\n+F:22:AES-256-GCM:2000000000.50\n'
SIDE = {'iops': 100.0, 'bw': 400, 'bw_bytes': 409600, 'clat_ns': {'percentile': {'50.000000': 10, '95.000000': 20, '99.000000': 30}}}
FIO = {'jobs': [{'error': 0, 'read': SIDE, 'write': {**SIDE, 'iops': 40.0}}]}
# Lines copied from a real tinymembench 0.4.9 run (normal-page table first, huge-page table second).
TINYMEMBENCH = ('tinymembench v0.4.9 (simple benchmark for memory throughput and latency)\n'
                ' standard memcpy                                      :  29476.9 MB/s (1.6%)\n'
                ' standard memset                                      : 113229.3 MB/s (19.2%)\n'
                '  67108864 :   90.7 ns          /   114.2 ns \n'
                '  67108864 :   90.9 ns          /   107.7 ns \n')
LINUX = mock.patch.object(sys, 'platform', 'linux')  # RTT is only read on Linux
IPERF = {'end': {'sum_sent': {'bits_per_second': 9e9, 'retransmits': 3}, 'sum_received': {'bits_per_second': 8e9},
                 'streams': [{'sender': {'mean_rtt': 1500}}]}}


class Parsers(unittest.TestCase):
    def test_sysbench(self):
        self.assertEqual(standard.parse_sysbench_cpu(SYSBENCH_CPU), {'events_per_second': 1234.56})
        self.assertEqual(standard.parse_sysbench_memory(SYSBENCH_MEM), {'mib_per_second': 10234.5})

    def test_tinymembench_takes_first_latency_table(self):
        parsed = standard.parse_tinymembench(TINYMEMBENCH)
        self.assertEqual((parsed['extra_latency_64m_ns'], parsed['memcpy_bytes_per_second']), (90.7, 29476.9e6))
        self.assertEqual(set(parsed), set(METRICS['memory_tinymembench']['values']))
        self.assertRaises(TypeError, standard.parse_tinymembench, 'tinymembench v0.4.9\n')

    def test_openssl(self):
        self.assertEqual(standard.parse_openssl(OPENSSL), {'bytes_per_second': 2000000000.5})

    def test_fio_sides(self):
        self.assertEqual(standard.parse_fio(FIO, 'randread')['iops'], 100)
        self.assertEqual(standard.parse_fio(FIO, 'randwrite')['iops'], 40)
        mixed = standard.parse_fio(FIO, 'randrw')
        self.assertEqual((mixed['read_iops'], mixed['write_latency_p99_ns']), (100, 30))
        self.assertRaises(RuntimeError, standard.parse_fio, {'jobs': [{'error': 5}]}, 'read')

    def test_rtt_ignored_off_linux(self):
        with mock.patch.object(sys, 'platform', 'darwin'):
            self.assertNotIn('rtt_ms', standard.parse_iperf_tcp(IPERF))

    def test_udp_prefers_receiver_summary(self):
        end = {'sum': {'jitter_ms': 9, 'lost_percent': 9}, 'sum_received': {'jitter_ms': 1, 'lost_percent': 2, 'packets': 5}}
        self.assertEqual(standard.parse_iperf_udp({'end': end}), {'jitter_ms': 1.0, 'loss_percent': 2.0})
        end['sum_received']['packets'] = 0
        self.assertRaises(RuntimeError, standard.parse_iperf_udp, {'end': end})

    @LINUX
    def test_iperf_uses_receiver_side(self):
        self.assertEqual(standard.parse_iperf_tcp(IPERF), {'bits_per_second': 8e9, 'retransmits': 3, 'rtt_ms': 1.5})
        self.assertRaises(RuntimeError, standard.parse_iperf_tcp, {'error': 'busy'})

    @LINUX
    def test_rtt_is_averaged_over_parallel_streams(self):
        obj = {'end': {**IPERF['end'], 'streams': [{'sender': {'mean_rtt': 1000}}, {'sender': {'mean_rtt': 3000}}]}}
        self.assertEqual(standard.parse_iperf_tcp(obj)['rtt_ms'], 2.0)

    def test_public_servers_match_server_registry(self):
        expected = dict(standard.public_name(loc, kind) for loc in standard.PUBLIC_LOCATIONS for kind in standard.public_kinds(loc))
        self.assertEqual(set(standard.PUBLIC_LOCATIONS), {*standard.PUBLIC_SERVERS, *standard.UDP_SERVERS})
        self.assertTrue(all(METRICS[n]['any_profile'] for n in expected))
        registered = {n: m['method'] for n, m in METRICS.items() if n.startswith('network_public_')}
        self.assertEqual(registered, expected)
        self.assertTrue(all(METRICS[n]['ranked'] for n in expected))
        self.assertFalse(any(METRICS[n]['ranked'] for n in METRICS if n.startswith(('network_tcp_', 'network_udp_'))))

    def test_public_network_retries_only_port_errors(self):
        replies = [{'error': 'the server is busy running a test. try again later'}, IPERF]
        with mock.patch.object(standard, 'iperf_json', side_effect=replies) as run, mock.patch.object(standard.time, 'sleep'), \
                mock.patch.object(standard.shutil, 'which', return_value='/x'), mock.patch.object(standard, 'tool_version', return_value=None):
            record = standard.public_iperf('nyc', 'tcp_upload')
        self.assertEqual((record['status'], run.call_count), ('ok', 2))
        ports = [int(c.args[0][c.args[0].index('-p') + 1]) for c in run.call_args_list]
        self.assertTrue(len(set(ports)) == 2 and all(5201 <= p <= 5210 for p in ports))
        with mock.patch.object(standard, 'iperf_json', return_value={'error': 'unable to read from stream socket'}) as run, \
                mock.patch.object(standard.shutil, 'which', return_value='/x'), mock.patch.object(standard, 'tool_version', return_value=None):
            record = standard.public_iperf('iad', 'udp')
        self.assertEqual((record['status'], run.call_count), ('failed', 1))
        self.assertIn('-b', run.call_args.args[0])

    def test_public_network_needs_data_consent(self):
        import benchmark
        with mock.patch.object(standard, 'public_network') as run, contextlib.redirect_stderr(io.StringIO()):
            self.assertRaises(SystemExit, benchmark.main, ['--accept-impact', '--public-network'])
        run.assert_not_called()

    def test_network_lookup_keeps_operator_not_address(self):
        replies = {'whats-my-ip': {'ip': '203.0.113.9'}, 'prefix-overview': {'asns': [{'asn': 14061, 'holder': 'DIGITALOCEAN-ASN - DigitalOcean, LLC'}]}}
        with mock.patch.object(standard, 'ripestat', side_effect=lambda call, query='': replies[call]):
            found = standard.network_operator()
        self.assertEqual(found, {'network_asn': 14061, 'network_name': 'DigitalOcean, LLC'})
        data = __import__('tests.sample', fromlist=['result']).result()
        data['system'].update(found)
        self.assertEqual(public_view(Result.model_validate(data))['system']['network_name'], 'DigitalOcean, LLC')
        replies['prefix-overview']['asns'][0]['holder'] = 'X - <b>http://evil</b>'
        with mock.patch.object(standard, 'ripestat', side_effect=lambda call, query='': replies[call]):
            self.assertEqual(standard.network_operator(), {'network_asn': 14061})
        replies['prefix-overview']['asns'][0]['asn'] = 0
        with mock.patch.object(standard, 'ripestat', side_effect=lambda call, query='': replies[call]):
            self.assertIsNone(standard.network_operator())
        with mock.patch.object(standard, 'ripestat', side_effect=OSError('offline')):
            self.assertIsNone(standard.network_operator())

    def test_network_lookup_only_with_flag(self):
        import benchmark
        with tempfile.TemporaryDirectory() as d, mock.patch.object(standard, 'ripestat') as call, \
                mock.patch.object(benchmark, 'collect', return_value={}), contextlib.redirect_stdout(io.StringIO()):
            benchmark.main(['--accept-impact', '--output', str(pathlib.Path(d) / 'r.json')])
        call.assert_not_called()

    @LINUX
    def test_every_parser_key_is_registered(self):
        for name in standard.FIO_TESTS:
            self.assertEqual(set(standard.parse_fio(FIO, standard.FIO_TESTS[name][0])), set(METRICS[name]['values']), name)
        self.assertEqual(set(standard.parse_iperf_tcp(IPERF)), set(METRICS['network_tcp_upload_ipv4']['values']))

    def test_single_sample_has_no_variation(self):
        self.assertIsNone(standard.measure('zlib-level6-v1', 1, lambda: {'bytes_per_second': 1.0}, 'bytes_per_second')['coefficient_of_variation'])

    def test_temperature_reads_hottest_zone_or_nothing(self):
        import benchmark
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(benchmark.temperature(d))
            for index, text in enumerate(('41000', '55500', 'garbage')):
                zone = pathlib.Path(d) / f'thermal_zone{index}'
                zone.mkdir()
                (zone / 'temp').write_text(text)
            self.assertEqual(benchmark.temperature(d), 55.5)

    def test_failure_is_a_record_not_a_crash(self):
        def boom():
            raise RuntimeError('x' * 1000)
        record = standard.measure('zlib-level6-v1', 3, boom, 'bytes_per_second')
        self.assertEqual((record['status'], len(record['reason'])), ('failed', 300))

    def test_disk_needs_opt_in_and_safe_directory(self):
        self.assertEqual(standard.fio(None, 'disk_randread_4k', 1, 8, 1)['reason'], 'disk_opt_in_required')
        with tempfile.TemporaryDirectory() as d:
            bad = pathlib.Path(d) / 'a:b'
            bad.mkdir()
            self.assertRaises(ValueError, standard.fio, str(bad), 'disk_randread_4k', 1, 8, 1)
            link = pathlib.Path(d) / 'link'
            link.symlink_to(d)
            self.assertRaises(ValueError, standard.fio, str(link), 'disk_randread_4k', 1, 8, 1)


class Privacy(unittest.TestCase):
    def test_public_view_drops_private_fields(self):
        from tests.sample import result
        text = json.dumps(public_view(Result.model_validate(result())))
        for secret in ('SECRET', 'iperf.internal', 'cpu_python_sha256', 'network_dns', 'yabs', 'command', 'os_release', '8589934592'):
            self.assertNotIn(secret, text)

    def test_address_like_cpu_model_is_not_published(self):
        from tests.sample import result
        data = result()
        data['system']['cpu_model'] = 'mail someone@example.com'
        self.assertIsNone(public_view(Result.model_validate(data))['system']['cpu_model'])


if __name__ == '__main__':
    unittest.main()
