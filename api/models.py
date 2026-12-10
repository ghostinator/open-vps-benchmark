"""Result schema 0.3.0, the metric registry, and the public allowlist. Client input is untrusted."""
import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

UP, DOWN = 'higher', 'lower'
_FIO = {'iops': UP, 'bandwidth_bytes_per_second': UP, 'latency_p50_ns': DOWN, 'latency_p95_ns': DOWN, 'latency_p99_ns': DOWN}
_MIXED = {f'{side}_{key}': better for side in ('read', 'write') for key, better in _FIO.items()}
_TCP = {'bits_per_second': UP, 'retransmits': DOWN, 'rtt_ms': DOWN}


def _m(method, values, public=True, ranked=True, any_profile=False):
    return {'method': method, 'values': values, 'public': public, 'ranked': public and ranked, 'any_profile': any_profile}


# name -> method version, value keys (with better direction), whether it may be published, whether it may be ranked,
# and whether all profiles rank together.
# network_tcp_* / network_udp_* depend on whichever endpoint the submitter chose, so they are never ranked.
# network_public_* use one fixed server per location (added below) and are ranked per location.
METRICS = {
    'cpu_sysbench_single': _m('sysbench-cpu-prime20000-v1', {'events_per_second': UP}),
    'cpu_sysbench_multi': _m('sysbench-cpu-prime20000-v1', {'events_per_second': UP}),
    'cpu_openssl_aes256gcm': _m('openssl-aes256gcm-16k-v1', {'bytes_per_second': UP}),
    'cpu_zlib': _m('zlib-level6-v1', {'bytes_per_second': UP}),
    'cpu_python_sha256': _m('python-sha256-loop-v1', {'iterations_per_second': UP}, False),
    'memory_sysbench_read': _m('sysbench-memory-seq-1m-v1', {'mib_per_second': UP}),
    'memory_sysbench_write': _m('sysbench-memory-seq-1m-v1', {'mib_per_second': UP}),
    'memory_tinymembench': _m('tinymembench-v1', {'memcpy_bytes_per_second': UP, 'memset_bytes_per_second': UP,
                                                  'extra_latency_64m_ns': DOWN, 'extra_latency_64m_dual_ns': DOWN}),
    'memory_page_touch': _m('python-page-touch-v1', {'pages_per_second': UP}, False),
    'disk_randread_4k': _m('fio-q1-direct-v1', _FIO),
    'disk_randwrite_4k': _m('fio-q1-direct-v1', _FIO),
    'disk_randread_4k_qd32': _m('fio-libaio-q32-direct-v1', _FIO),
    'disk_randread_64k': _m('fio-q1-direct-v1', _FIO),
    'disk_read_1m': _m('fio-q1-direct-v1', _FIO),
    'disk_write_1m': _m('fio-q1-direct-v1', _FIO),
    'disk_randrw_4k': _m('fio-randrw-4k-70read-q1-v1', _MIXED),
    'disk_syncwrite_4k': _m('fio-fsync-write-4k-q1-v1', _FIO),
    'network_tcp_upload_ipv4': _m('iperf3-tcp-single-stream-v1', _TCP, ranked=False),
    'network_tcp_download_ipv4': _m('iperf3-tcp-single-stream-v1', _TCP, ranked=False),
    'network_tcp_upload_ipv6': _m('iperf3-tcp-single-stream-v1', _TCP, ranked=False),
    'network_tcp_download_ipv6': _m('iperf3-tcp-single-stream-v1', _TCP, ranked=False),
    'network_udp_ipv4': _m('iperf3-udp-10mbit-v1', {'jitter_ms': DOWN, 'loss_percent': DOWN}, ranked=False),
    'network_dns': _m('dns-getaddrinfo-v1', {'resolve_ms': DOWN}, False),
    'network_tls': _m('tls-handshake-v1', {'handshake_ms': DOWN}, False),
    'cpu_steal': _m('proc-stat-systemwide-v1', {'fraction': DOWN}),
    'cpu_sustained': _m('sysbench-cpu-prime20000-sustained-v1', {'sustained_fraction': UP, 'first_events_per_second': UP,
                                                                 'last_events_per_second': UP}),
    # Workload-shaped stand-ins. The two Python-bound ones stay private like cpu_python_sha256.
    'workload_sqlite_queries': _m('sqlite-memory-queries-v1', {'lookups_per_second': UP, 'aggregates_per_second': UP}),
    'workload_sqlite_commits': _m('sqlite-wal-full-sync-commit-v1', {'commits_per_second': UP, 'latency_p50_ns': DOWN,
                                                                     'latency_p99_ns': DOWN}),
    'workload_tls_signing': _m('openssl-speed-tls-handshake-ops-v1', {'signatures_rsa2048_per_second': UP,
                                                                      'signatures_ecdsa_p256_per_second': UP,
                                                                      'exchanges_x25519_per_second': UP}),
    'workload_compression': _m('xz-bzip2-weblog-v1', {'xz_bytes_per_second': UP, 'bzip2_bytes_per_second': UP}),
    'workload_nginx_static': _m('nginx-wrk-static-1k-v1', {'requests_per_second': UP, 'latency_p50_ns': DOWN, 'latency_p99_ns': DOWN}),
    'workload_postgresql': _m('pgbench-tpcb-select-scale10-v1', {'transactions_per_second': UP, 'selects_per_second': UP,
                                                                 'transaction_latency_ms': DOWN}),
    'workload_redis': _m('redis-benchmark-set-get-v1', {'writes_per_second': UP, 'reads_per_second': UP}),
    'workload_web_app': _m('python-request-mix-v1', {'requests_per_second': UP}, False),
    'workload_process_spawn': _m('spawn-true-and-pipe-pingpong-v1', {'processes_per_second': UP, 'messages_per_second': UP}, False),
    'yabs': _m('yabs-system-info-only-v1', {}, False),
}
# Mirrors PUBLIC_SERVERS and UDP_SERVERS in client/standard.py (a test keeps them in step; the server image has
# no client code). The test is identical in every profile, so these rank across profiles.
for _location, _operator in (('nyc', 'leaseweb'), ('lax', 'clouvider'), ('ams', 'eranium'), ('sin', 'ovh')):
    for _direction in ('upload', 'download'):
        METRICS[f'network_public_{_location}_tcp_{_direction}_ipv4'] = _m(
            f'iperf3-public-{_location}-{_operator}-tcp8-v1', _TCP, any_profile=True)
for _location in ('iad', 'lax', 'ams'):
    METRICS[f'network_public_{_location}_udp_ipv4'] = _m(
        f'iperf3-public-{_location}-clouvider-udp10m-v1', {'jitter_ms': DOWN, 'loss_percent': DOWN}, any_profile=True)
PROFILE_NAMES = ('quick', 'standard', 'extended')


def Text(length, pattern):
    return Annotated[str, StringConstraints(max_length=length, pattern=pattern)]


Label = Text(80, r'^[A-Za-z0-9 ._,()+:@/_-]*$')
# Publishable free text: no markup, URLs or e-mail addresses.
PublicName = Text(40, r'^[A-Za-z0-9 ._,()+&-]*$')
Version = Text(60, r'^[A-Za-z0-9 ._()+:-]*$')
Num = Annotated[float, Field(ge=0, le=1e18)]
Short = Text(200, r'^[^\x00]*$')


def _depth_ok(value, limit):
    if isinstance(value, (dict, list)):
        return limit > 0 and all(_depth_ok(v, limit - 1) for v in (value.values() if isinstance(value, dict) else value))
    return True


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class System(Strict):
    architecture: PublicName
    os: PublicName
    os_release: Label | None = None
    cpu_model: Label | None = None
    vcpu_count: Annotated[int, Field(ge=1, le=4096)] | None = None
    ram_bytes: Annotated[int, Field(ge=0, le=2**50)] | None = None
    virtualization: PublicName | None = None
    # From the client's opt-in IP lookup. Self-reported like everything else.
    network_asn: Annotated[int, Field(ge=1, le=4294967295)] | None = None
    network_name: Text(80, r'^[A-Za-z0-9 ._,()+&-]*$') | None = None


class Load(Strict):
    before: Annotated[list[Num], Field(max_length=3)] = []
    after: Annotated[list[Num], Field(max_length=3)] = []
    temperature_before_c: Num | None = None
    temperature_after_c: Num | None = None


class Metric(Strict):
    status: Literal['ok', 'skipped', 'failed', 'unavailable']
    method: Label | None = None
    reason: Annotated[str, Field(max_length=300)] | None = None
    values: Annotated[dict[str, Num], Field(max_length=16)] = {}
    samples: Annotated[list[Num], Field(max_length=20)] = []
    coefficient_of_variation: Num | None = None
    tool_version: Version | None = None
    command: Annotated[list[Short], Field(max_length=40)] = []
    script_sha256: Text(64, r'^[0-9a-f]{64}$') | None = None
    data: dict | None = None  # YABS system information only; never published.

    @field_validator('data')
    @classmethod
    def shallow(cls, value):
        if not _depth_ok(value, 8):
            raise ValueError('nested too deeply')
        return value


class Consent(Strict):
    resource_impact_approved: bool = False
    upload_approved: bool = False
    publication_approved: bool = False
    email_approved: bool = False


class Result(Strict):
    schema_version: Literal['0.3.0']
    run_id: UUID
    timestamp_utc: datetime
    profile: Literal['quick', 'standard', 'extended']
    duration_seconds: Num
    system: System
    provider: PublicName | None = None
    region: PublicName | None = None
    # What the submitter says they pay. Self-reported like everything else.
    plan: PublicName | None = None
    price_month: Annotated[float, Field(gt=0, le=1e8)] | None = None
    currency: Text(3, r'^[A-Z]{3}$') | None = None
    load: Load | None = None
    tools: Annotated[dict[Literal['python', 'zlib', 'openssl', 'sysbench', 'fio', 'iperf3'], Version], Field(max_length=6)] = {}
    metrics: Annotated[dict[str, Metric], Field(max_length=len(METRICS))]
    consent: Consent | None = None
    limitations: Annotated[list[Annotated[str, Field(max_length=300)]], Field(max_length=12)] = []

    @model_validator(mode='after')
    def price_has_a_currency(self):
        if (self.price_month is None) != (self.currency is None):
            raise ValueError('price_month and currency go together')
        return self

    @model_validator(mode='after')
    def registered_metrics_only(self):
        for name, metric in self.metrics.items():
            spec = METRICS.get(name)
            if not spec:
                raise ValueError('unknown metric name')
            if metric.method is not None and metric.method != spec['method']:
                raise ValueError(f'{name}: unknown method version')
            if set(metric.values) - set(spec['values']):
                raise ValueError(f'{name}: unknown value key')
            if metric.status == 'ok' and (metric.method is None or (name != 'yabs' and not metric.values)):
                raise ValueError(f'{name}: successful metric needs a method and values')
            if metric.data is not None and name != 'yabs':
                raise ValueError(f'{name}: free-form data is not accepted')
        return self


def public_view(result: Result) -> dict:
    """Build the publishable document field by field; nothing is copied wholesale."""
    s = result.system
    # CPU model strings legitimately contain "@ 2.40GHz"; drop anything shaped like an address or URL.
    cpu_model = None if not s.cpu_model or re.search(r'\S@\S|//|www\.', s.cpu_model, re.I) else s.cpu_model
    metrics = {}
    for name, m in result.metrics.items():
        if m.status == 'ok' and METRICS[name]['public'] and m.values:
            metrics[name] = {'method': m.method, 'values': dict(m.values), 'samples': list(m.samples),
                             'coefficient_of_variation': m.coefficient_of_variation, 'tool_version': m.tool_version}
    return {
        'schema_version': result.schema_version,
        'profile': result.profile,
        'verification': 'self_reported',
        'provider': result.provider or None,
        'region': result.region or None,
        'plan': result.plan or None,
        'price_month': result.price_month,
        'currency': result.currency,
        'system': {'architecture': s.architecture, 'os': s.os, 'cpu_model': cpu_model, 'vcpu_count': s.vcpu_count,
                   # Rounded so exact memory size is not a machine fingerprint.
                   'ram_gib': round(s.ram_bytes / 2**30) if s.ram_bytes else None,
                   'virtualization': s.virtualization,
                   'network_asn': s.network_asn, 'network_name': s.network_name if s.network_asn else None},
        'metrics': metrics,
    }
