"""Plain-language names (web pages and e-mailed report) must keep up with the metric registry."""
import json, os, pathlib, re, unittest
from unittest import mock

from api import mail, summary
from api.models import METRICS
from tests.sample import result
from tests.test_postal import ENV

WEB = pathlib.Path(__file__).resolve().parents[1] / 'api/web'
JS = (WEB / 'app.js').read_text()


NAMES = json.loads((WEB / 'names.json').read_text())


class Names(unittest.TestCase):
    def test_every_metric_value_and_location_has_a_name(self):
        for metric, spec in METRICS.items():
            public = re.match(r'network_public_([a-z]+)_', metric)
            self.assertIn(public[1] if public else metric, NAMES['cities' if public else 'metrics'])
            for key in spec['values']:
                self.assertIn(re.sub('^(read|write)_', '', key), NAMES['values'])

    def test_report_is_readable_and_carries_nothing_the_submitter_typed(self):
        data = result()
        data['system']['os'] = 'visit evil.example'
        data['metrics']['disk_randrw_4k'] = {'status': 'ok', 'values': {'read_iops': 41000.4, 'write_latency_p99_ns': 320000.0}}
        data['metrics']['network_public_nyc_tcp_download_ipv4'] = {'status': 'ok', 'values': {'bits_per_second': 9.4e8}}
        with mock.patch.dict(os.environ, ENV):
            subject, body = mail.report_message(data, None, 'hash')
        for expected in ('Test run: 2026-01-01 (UTC), quick profile', 'Server: 4 vCPU, 8 GiB RAM', 'AES-256-GCM encryption',
                         'Throughput: 0 MB/s', 'Read operations per second: 41,000 IOPS', 'Write latency, 99th percentile: 320 \u00b5s',
                         'New York, download', 'Speed: 940 Mbit/s', '/#/methodology', '/#/unsubscribe/', 'not published',
                         'Provider (as entered): ExampleHost', 'Region (as entered): eu-1'):
            self.assertIn(expected, body)
        for banned in ('cpu_', 'bytes_per_second', 'evil', 'Xeon', 'SECRET', 'iperf.internal', 'RIPEstat'):
            self.assertNotIn(banned, body)
        self.assertEqual(summary.amount('bytes_per_second', 8750001544.28), '8,750 MB/s')

    def test_workloads_have_a_heading_and_readable_names_in_the_report(self):
        data = result()
        data['metrics']['workload_sqlite_queries'] = {'status': 'ok', 'values': {'lookups_per_second': 4.7e6}}
        data['metrics']['workload_tls_signing'] = {'status': 'ok', 'values': {'signatures_rsa2048_per_second': 2900.2}}
        data['metrics']['cpu_sustained'] = {'status': 'ok', 'values': {'sustained_fraction': 0.973, 'last_events_per_second': 880.5}}
        with mock.patch.dict(os.environ, ENV):
            body = mail.report_message(data, None, 'hash')[1]
        for expected in ('\nWorkloads\n---------\n', 'Database queries (SQLite)', 'Lookups per second: 4,700,000 lookups/s',
                         'RSA-2048 signatures per second: 2,900.2 signatures/s', 'Speed over time, all threads',
                         'Speed at the end compared with the start: 97.3 %', 'Events per second at the end: 880.5 events/s'):
            self.assertIn(expected, body)
        self.assertNotIn('workload_', body)

    def test_report_shows_the_claimed_plan_and_price(self):
        data = result()
        data.update(plan='visit evil.example', price_month=5.9, currency='EUR')
        with mock.patch.dict(os.environ, ENV):
            body = mail.report_message(data, None, 'hash')[1]
        self.assertIn('Plan (as entered): visit evil example', body)
        self.assertIn('Price (as entered): 5.90 EUR a month', body)

    def test_submitted_names_in_mail_cannot_become_links(self):
        data = result(provider='visit evil.example.com')
        data['system'].update(network_asn=14618, network_name='Amazon.com, Inc.')
        with mock.patch.dict(os.environ, ENV):
            body = mail.report_message(data, None, 'hash')[1]
        self.assertIn('Provider (as entered): visit evil example com', body)
        self.assertIn('Network (from RIPE NCC RIPEstat): Amazon com, Inc. (AS14618)', body)

    def test_no_markup_injection_or_inline_style(self):
        for banned in ('innerHTML', 'insertAdjacentHTML', "setAttribute('style'", 'style:'):
            self.assertNotIn(banned, JS)


if __name__ == '__main__':
    unittest.main()
