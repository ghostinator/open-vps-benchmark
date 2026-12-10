"""Parser and safety tests. sysbench/fio fixtures are hand-written from their documented formats;
tests/tools/check.sh runs the same modules against the real tools."""
import contextlib, io, json, pathlib, shutil, sys, tempfile, unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'client'))
import standard

from api.models import METRICS, Result, public_view

SYSBENCH_CPU = 'CPU speed:\n    events per second:  1234.56\n'
SYSBENCH_MEM = 'Total operations: 10 ( 5.00 per second)\n\n102400.00 MiB transferred (10234.50 MiB/sec)\n'
OPENSSL = '+H:16384\n+F:22:AES-256-GCM:2000000000.50\n'
SIDE = {'iops': 100.0, 'bw': 400, 'bw_bytes': 409600, 'clat_ns': {'percentile': {'50.000000': 10, '95.000000': 20, '99.000000': 30}}}
FIO = {'jobs': [{'error': 0, 'read': SIDE, 'write': {**SIDE, 'iops': 40.0},
                 'sync': {'lat_ns': {'percentile': {'50.000000': 1000, '95.000000': 2000, '99.000000': 3000}}}}]}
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
        flushed = standard.parse_fio(FIO, 'syncwrite')  # IOPS from the write side, latency from the flush
        self.assertEqual((flushed['iops'], flushed['latency_p50_ns'], flushed['latency_p99_ns']), (40, 1000, 3000))
        self.assertRaises(RuntimeError, standard.parse_fio, {'jobs': [{'error': 5}]}, 'read')

    def test_each_disk_test_records_its_registered_method(self):
        for name in standard.FIO_TESTS:
            self.assertEqual(standard.fio(None, name, 1, 8, 1)['method'], METRICS[name]['method'], name)

    def test_queue_depth_32_uses_libaio_and_needs_linux(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(shutil, 'which', return_value='/usr/bin/fio'), \
                mock.patch.object(shutil, 'disk_usage', return_value=mock.Mock(free=2**40)), \
                mock.patch.object(standard, 'tool_version', return_value='fio-3'), \
                mock.patch.object(standard, 'execute', return_value=json.dumps(FIO)):
            run = lambda name: standard.fio(str(pathlib.Path(d).resolve()), name, 1, 8, 1)
            with mock.patch.object(sys, 'platform', 'linux'):
                deep, shallow = run('disk_randread_4k_qd32'), run('disk_randread_4k')
            self.assertEqual(deep['status'], 'ok')
            self.assertLessEqual({'--ioengine=libaio', '--iodepth=32', '--rw=randread', '--direct=1'}, set(deep['command']))
            self.assertLessEqual({'--ioengine=sync', '--iodepth=1'}, set(shallow['command']))
            with mock.patch.object(sys, 'platform', 'darwin'):
                self.assertEqual(run('disk_randread_4k_qd32')['reason'], 'libaio_needs_linux')

    def test_plan_and_price_flags(self):
        import benchmark
        with tempfile.TemporaryDirectory() as d, mock.patch.object(benchmark, 'collect', return_value={}), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            out = pathlib.Path(d) / 'r.json'
            benchmark.main(['--accept-impact', '--output', str(out), '--plan', 'VPS 10', '--price-month', '5.99', '--currency', 'eur'])
            saved = json.loads(out.read_text())
            self.assertEqual((saved['plan'], saved['price_month'], saved['currency']), ('VPS 10', 5.99, 'EUR'))
            for bad in (['--price-month', '5'], ['--currency', 'USD'], ['--price-month', '0', '--currency', 'USD'],
                        ['--price-month', '5', '--currency', 'US$'], ['--plan', 'a/b']):
                with self.assertRaises(SystemExit, msg=bad):
                    benchmark.main(['--accept-impact', '--output', str(pathlib.Path(d) / 'x.json'), *bad])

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


# `openssl speed -mr` writes these lines to stderr. Copied from real runs: OpenSSL 3.5.10 (Debian 13) and 4.1.1 (macOS, Homebrew).
OPENSSL_35 = ('+DTP:2048:private:rsa sign:1\n+R1:1968:2048:1.00\n+DTP:2048:public:rsa verify:1\n+R2:88050:2048:1.00\n'
              '+DTP:256:sign:ecdsa:1\n+R7:88508:256:1.00\n+DTP:256:verify:ecdsa:1\n+R8:28150:256:1.00\n'
              '+DTP:253::ecdh:1\n+R9:54748:253:1.00\n+DTP:rsa2048:signs:1\n+R19:2829:rsa2048:1.00\n'
              '+F2:2:2048:1968.000000:88050.000000\n')
OPENSSL_41 = ('+DTP:2048:private:rsa sign:1\n+R1:3195:2048:1.00\n+DTP:256:sign:prime256v1:1\n+R7:96217:prime256v1:1.01\n'
              '+DTP:253::X25519:1\n+R9:55559:X25519:1.01\n+DTP:rsa2048:signs:1\n+R19:2780:rsa2048:1.01\n')
# OpenSSL 3.0.13 (Ubuntu 24.04): the RSA lines are labelled 'rsa', not 'rsa sign'.
OPENSSL_30 = ('+DTP:2048:private:rsa:2\n+R1:5880:2048:2.00\n+DTP:2048:public:rsa:2\n+R2:234096:2048:2.00\n'
              '+DTP:256:sign:ecdsa:2\n+R5:188573:256:2.00\n+DTP:256:verify:ecdsa:2\n+R6:62144:256:2.00\n'
              '+DTP:253::ecdh:2\n+R7:111018:253:2.00\n')
SYSBENCH_TEXT = 'CPU speed:\n    events per second: {}\n'


class Workloads(unittest.TestCase):
    def test_openssl_asymmetric_parses_both_layouts_and_rejects_the_rest(self):
        a, b = standard.parse_openssl_asymmetric(OPENSSL_35), standard.parse_openssl_asymmetric(OPENSSL_41)
        self.assertEqual(standard.parse_openssl_asymmetric(OPENSSL_30), {
            'signatures_rsa2048_per_second': 2940.0, 'signatures_ecdsa_p256_per_second': 94286.5,
            'exchanges_x25519_per_second': 55509.0})
        self.assertEqual(set(a), set(standard.TLS_VALUES))
        self.assertAlmostEqual(a['signatures_rsa2048_per_second'], 1968.0)  # not the later 'rsa decrypt' line (2731)
        self.assertAlmostEqual(b['exchanges_x25519_per_second'], 55559 / 1.01)
        self.assertRaises(ValueError, standard.parse_openssl_asymmetric, '+F2:2:2048:1968.000000\n')
        self.assertRaises(ValueError, standard.parse_openssl_asymmetric, OPENSSL_35.replace('+R9:54748:253:1.00\n', ''))

    def test_libressl_is_skipped_not_failed(self):
        with mock.patch.object(standard.shutil, 'which', return_value='/usr/bin/openssl'), \
                mock.patch.object(standard, 'tool_version', return_value='LibreSSL 3.3.6'):
            self.assertEqual(standard.openssl_tls_signing(2, 1)['reason'], 'openssl_not_supported')

    def test_every_workload_reports_exactly_the_registered_values(self):
        records = {'workload_sqlite_queries': standard.sqlite_queries(0.2, 1), 'workload_compression': standard.compression(0.2, 1),
                   'workload_web_app': standard.web_app(0.2, 1), 'workload_process_spawn': standard.process_spawn(0.2, 1)}
        with tempfile.TemporaryDirectory() as d:
            records['workload_sqlite_commits'] = standard.sqlite_commits(d, 0.2, 1)
            self.assertEqual(list(pathlib.Path(d).iterdir()), [], 'scratch files must be removed')
        for name, record in records.items():
            self.assertEqual(record['status'], 'ok', (name, record))
            self.assertEqual(set(record['values']), set(METRICS[name]['values']), name)
            self.assertEqual(record['method'], METRICS[name]['method'], name)
            self.assertTrue(all(v > 0 for v in record['values'].values()), name)
        from tests.sample import result
        data = result()
        data['metrics'] = records
        Result.model_validate(data)  # the server accepts what the client produces
        self.assertEqual(standard.parse_openssl_asymmetric(OPENSSL_35).keys(), set(METRICS['workload_tls_signing']['values']))

    def test_private_and_public_workloads(self):
        self.assertFalse(any(METRICS[n]['public'] for n in ('workload_web_app', 'workload_process_spawn')))
        self.assertTrue(all(METRICS[n]['ranked'] for n in ('workload_sqlite_queries', 'workload_sqlite_commits',
                                                           'workload_tls_signing', 'workload_compression', 'cpu_sustained')))

    def test_commits_need_opt_in_and_a_safe_directory(self):
        self.assertEqual(standard.sqlite_commits(None, 1, 1)['reason'], 'disk_opt_in_required')
        with tempfile.TemporaryDirectory() as d:
            link = pathlib.Path(d) / 'link'
            link.symlink_to(d)
            self.assertRaises(ValueError, standard.sqlite_commits, str(link), 1, 1)
            with mock.patch.object(standard.shutil, 'disk_usage', return_value=mock.Mock(free=1000)):
                self.assertEqual(standard.sqlite_commits(d, 1, 1)['reason'], 'insufficient_free_space')

    def test_missing_standard_library_module_skips_the_test(self):
        real = standard.importlib.import_module

        def without(name):
            if name in ('sqlite3', 'lzma'):
                raise ImportError(name)
            return real(name)

        with mock.patch.object(standard.importlib, 'import_module', without), tempfile.TemporaryDirectory() as d:
            self.assertEqual(standard.sqlite_queries(1, 1)['reason'], 'sqlite3_not_available')
            self.assertEqual(standard.sqlite_commits(d, 1, 1)['reason'], 'sqlite3_not_available')
            self.assertEqual(standard.compression(1, 1)['reason'], 'lzma_not_available')

    def test_sustained_compares_the_end_with_the_start(self):
        rates = iter(SYSBENCH_TEXT.format(r) for r in (100, 100, 90, 80, 60, 60))
        with mock.patch.object(standard.shutil, 'which', return_value='/usr/bin/sysbench'), \
                mock.patch.object(standard, 'execute', lambda *_: next(rates)), mock.patch.object(standard, 'tool_version', return_value='sysbench 1.0'):
            record = standard.sysbench_sustained(5, 6, 4)
        self.assertEqual(record['values'], {'sustained_fraction': 0.6, 'first_events_per_second': 100.0, 'last_events_per_second': 60.0})
        self.assertEqual(record['samples'], [100.0, 100.0, 90.0, 80.0, 60.0, 60.0])
        self.assertEqual(set(record['values']), set(METRICS['cpu_sustained']['values']))
        with mock.patch.object(standard.shutil, 'which', return_value='/usr/bin/sysbench'), \
                mock.patch.object(standard, 'execute', side_effect=RuntimeError('boom')):
            self.assertEqual(standard.sysbench_sustained(5, 6, 4)['status'], 'failed')

    def test_ping_pong_leaves_no_helper_process_behind(self):
        import os
        self.assertGreater(standard._ping_pong(0.1), 0)
        with self.assertRaises(ChildProcessError):
            os.waitpid(-1, os.WNOHANG)


# Real outputs: wrk 4.1.0 on Debian 13; pgbench 16.15 on Ubuntu 24.04; redis-benchmark 7.0 (Ubuntu) and 8.0 (Debian 13).
WRK = ('Running 3s test @ http://127.0.0.1:18080/index.html\n  2 threads and 64 connections\n  Thread Stats   Avg      Stdev     Max   +/- Stdev\n'
       '    Latency   264.52us  145.02us   4.59ms   94.31%\n    Req/Sec   123.30k     9.74k  154.00k    75.00%\n  Latency Distribution\n'
       '     50%  245.00us\n     75%  272.00us\n     90%  314.00us\n     99%  727.00us\n  734340 requests in 3.01s, 745.84MB read\n'
       'Requests/sec: 243679.70\nTransfer/sec:    247.50MB\n')
PGBENCH_16 = ('pgbench (16.15 (Ubuntu 16.15-0ubuntu0.24.04.1))\ntransaction type: <builtin: TPC-B (sort of)>\nduration: 2 s\n'
              'number of transactions actually processed: 8810\nnumber of failed transactions: 0 (0.000%)\nlatency average = 1.819 ms\n'
              'initial connection time = 4.878 ms\ntps = 4399.138148 (without initial connection time)\n')
PGBENCH_13 = ('duration: 2 s\nnumber of transactions actually processed: 8810\nlatency average = 1.819 ms\n'
              'tps = 4300.1 (including connections establishing)\ntps = 4399.1 (excluding connections establishing)\n')
REDIS_8 = ('"test","rps","avg_latency_ms","min_latency_ms","p50_latency_ms","p95_latency_ms","p99_latency_ms","max_latency_ms"\n'
           '"SET","298507.47","0.092","0.040","0.079","0.199","0.383","0.799"\n"GET","289855.09","0.095","0.032","0.079","0.199","0.319","0.639"\n')
REDIS_OLD = '"test","rps"\n"SET","100000.00"\n"GET","120000.50"\n'


class Servers(unittest.TestCase):
    def test_wrk(self):
        self.assertEqual(standard.parse_wrk(WRK), {'requests_per_second': 243679.70, 'latency_p50_ns': 245000.0, 'latency_p99_ns': 727000.0})
        self.assertEqual(standard.parse_wrk(WRK.replace('99%  727.00us', '99%    1.50ms'))['latency_p99_ns'], 1.5e6)
        for bad in ('Socket errors: connect 0, read 5, write 0, timeout 0\n', 'Non-2xx or 3xx responses: 12\n'):
            self.assertRaises(RuntimeError, standard.parse_wrk, WRK + bad)
        self.assertRaises(TypeError, standard.parse_wrk, 'garbage')

    def test_pgbench_by_label_across_versions(self):
        self.assertEqual(standard.parse_pgbench(PGBENCH_16), {'tps': 4399.138148, 'latency_ms': 1.819})
        self.assertEqual(standard.parse_pgbench(PGBENCH_13)['tps'], 4399.1)
        self.assertRaises(RuntimeError, standard.parse_pgbench, PGBENCH_16.replace('failed transactions: 0 (0.000%)', 'failed transactions: 3 (0.1%)'))

    def test_redis_csv_by_header_name(self):
        self.assertEqual(standard.parse_redis_csv(REDIS_8), {'writes_per_second': 298507.47, 'reads_per_second': 289855.09})
        self.assertEqual(standard.parse_redis_csv(REDIS_OLD), {'writes_per_second': 100000.0, 'reads_per_second': 120000.5})

    def test_parser_keys_are_registered(self):
        self.assertEqual(set(standard.parse_wrk(WRK)), set(METRICS['workload_nginx_static']['values']))
        self.assertEqual(set(standard.parse_redis_csv(REDIS_8)), set(METRICS['workload_redis']['values']))
        self.assertEqual({'transactions_per_second', 'selects_per_second', 'transaction_latency_ms'}, set(METRICS['workload_postgresql']['values']))
        self.assertTrue(all(METRICS[n]['ranked'] for n in ('workload_nginx_static', 'workload_postgresql', 'workload_redis')))

    def test_missing_software_and_opt_in_are_skips(self):
        with mock.patch.object(standard, '_find', return_value=None), mock.patch.object(standard.shutil, 'which', return_value=None):
            self.assertEqual(standard.nginx_static(1, 1)['reason'], 'nginx_not_installed')
            self.assertEqual(standard.redis(1, 1)['reason'], 'redis_not_installed')
        self.assertEqual(standard.postgresql(None, 1, 1)['reason'], 'disk_opt_in_required')
        with mock.patch.object(standard, '_postgres_dir', return_value=None):
            self.assertEqual(standard.postgresql('/tmp', 1, 1)['reason'], 'postgresql_not_installed')
        with tempfile.TemporaryDirectory() as d, mock.patch.object(standard.shutil, 'disk_usage', return_value=mock.Mock(free=1)), \
                mock.patch.object(standard, '_postgres_dir', return_value=pathlib.Path('/usr/bin')), mock.patch.object(standard.shutil, 'which', return_value='/usr/bin/pgbench'):
            self.assertEqual(standard.postgresql(d, 1, 1)['reason'], 'insufficient_free_space')

    def test_a_directory_nobody_cannot_reach_is_a_skip(self):
        user = mock.Mock(pw_uid=65534, pw_gid=65534)
        ids = {'user': 65534, 'group': 65534, 'extra_groups': []}
        with mock.patch.object(standard, '_identity', return_value=(ids, user)), mock.patch.object(standard.os, 'chown'), \
                mock.patch.object(standard.subprocess, 'run', return_value=mock.Mock(returncode=1)):
            with self.assertRaises(standard._Skip) as caught, standard._sandbox():
                pass
        self.assertEqual(caught.exception.args[0], 'directory_not_reachable_by_nobody')

    def test_servers_always_stop_and_sigterm_handler_is_restored(self):
        import signal
        before = signal.getsignal(signal.SIGTERM)
        with tempfile.TemporaryDirectory() as d:
            log = pathlib.Path(d) / 'log'
            with standard._daemon(['sleep', '60'], {}, {}, log, lambda: True) as proc:
                self.assertIsNone(proc.poll())
            self.assertIsNotNone(proc.poll())
            with self.assertRaises(KeyError), standard._daemon(['sleep', '60'], {}, {}, log, lambda: True) as proc:
                raise KeyError('boom')
            self.assertIsNotNone(proc.poll())
            with self.assertRaises(RuntimeError):  # never ready
                with standard._daemon(['sleep', '60'], {}, {}, log, lambda: False, wait=0.3) as proc:
                    pass
            self.assertIsNotNone(proc.poll())
            with self.assertRaisesRegex(RuntimeError, 'did not start'):  # exits at once
                with standard._daemon(['false'], {}, {}, log, lambda: False):
                    pass
        self.assertEqual(signal.getsignal(signal.SIGTERM), before)

    def test_failure_reasons_do_not_reveal_the_scratch_path(self):
        record = standard._guard('m', lambda: (_ for _ in ()).throw(RuntimeError('cannot open /var/tmp/.ovb-srv-ab_c1/data/x')))
        self.assertEqual((record['status'], record['reason']), ('failed', 'cannot open <scratch>/data/x'))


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
