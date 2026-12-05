"""A valid 0.3.0 result containing private values that must never become public."""
import copy

_RESULT = {
    'schema_version': '0.3.0', 'run_id': '11111111-1111-1111-1111-111111111111', 'timestamp_utc': '2026-01-01T00:00:00+00:00',
    'profile': 'quick', 'duration_seconds': 10.0, 'provider': 'ExampleHost', 'region': 'eu-1',
    'system': {'architecture': 'x86_64', 'os': 'Linux', 'os_release': 'SECRET-kernel', 'cpu_model': 'Xeon CPU @ 2.20GHz',
               'vcpu_count': 4, 'ram_bytes': 8589934592},
    'tools': {'openssl': 'OpenSSL 3.0.0'},
    'metrics': {
        'cpu_openssl_aes256gcm': {'status': 'ok', 'method': 'openssl-aes256gcm-16k-v1', 'values': {'bytes_per_second': 100.0},
                                  'samples': [100.0], 'command': ['openssl', 'SECRET-arg']},
        'cpu_python_sha256': {'status': 'ok', 'method': 'python-sha256-loop-v1', 'values': {'iterations_per_second': 1.0}},
        'network_dns': {'status': 'ok', 'method': 'dns-getaddrinfo-v1', 'values': {'resolve_ms': 1.0}},
        'network_tcp_upload_ipv4': {'status': 'failed', 'method': 'iperf3-tcp-single-stream-v1', 'reason': 'SECRET iperf.internal'},
        'yabs': {'status': 'ok', 'method': 'yabs-system-info-only-v1', 'data': {'ip': 'SECRET'}},
    },
}


def result(value=100.0, profile='quick', provider='ExampleHost'):
    data = copy.deepcopy(_RESULT)
    data['metrics']['cpu_openssl_aes256gcm']['values']['bytes_per_second'] = value
    data['profile'], data['provider'] = profile, provider
    return data
