"""Plain-text rendering of a result, shared by the e-mailed report and the client. Standard library only."""
import json, re
from pathlib import Path

NAMES = json.loads((Path(__file__).parent / 'web' / 'names.json').read_text(encoding='utf-8'))  # shared with the web pages
CATEGORIES = (('cpu', 'CPU'), ('memory', 'Memory'), ('disk', 'Disk'), ('network', 'Network'), ('workload', 'Workloads'))


def metric_name(name):
    public = re.fullmatch(r'network_public_([a-z]+)_(tcp_upload|tcp_download|udp)_ipv4', name)
    if not public:
        return NAMES['metrics'].get(name, name)
    kind = {'tcp_upload': 'upload', 'tcp_download': 'download', 'udp': 'UDP quality'}[public[2]]
    return f"{NAMES['cities'].get(public[1], public[1])}, {kind}"


def value_name(key):
    side = re.fullmatch(r'(read|write)_(.+)', key)  # the mixed disk test prefixes each value with its side
    return f'{side[1].title()} {value_name(side[2]).lower()}' if side else NAMES['values'].get(key, key)


def amount(key, value):
    """Same units as format() in web/app.js."""
    def n(v, digits=2, unit=''):
        text = f'{v:,.{digits}f}'
        return (text.rstrip('0').rstrip('.') if digits else text) + unit
    if key.endswith('bandwidth_bytes_per_second'):
        return n(value / 1048576, unit=' MiB/s')
    if key.endswith('bytes_per_second'):
        return n(value / 1e6, unit=' MB/s')
    if key == 'bits_per_second':
        return n(value / 1e6, unit=' Mbit/s')
    if key.startswith('extra_latency'):
        return n(value, 1, ' ns')
    if key.endswith('_ns'):
        return n(value / 1000, unit=' \u00b5s')
    if key.endswith('_ms'):
        return n(value, 3, ' ms')
    if key == 'mib_per_second':
        return n(value, unit=' MiB/s')
    if key.endswith('fraction'):
        return n(value * 100, 3, ' %')
    if key.endswith('percent'):
        return n(value, 3, ' %')
    if key.endswith('iops'):
        return n(value, 0, ' IOPS')
    if key.endswith('events_per_second'):
        return n(value, unit=' events/s')
    if key.endswith('_per_second'):
        return n(value, unit=f" {key.split('_')[0]}/s")
    return n(value)


def unlinkable(text):
    """Submitted names in plain-text mail must not become links: split anything shaped like a domain or URL."""
    return re.sub(r'(?<=\w)\.(?=\w{2})|[/@:]+', ' ', str(text or '')).strip()[:80]


def measured(result):
    return sorted((name, m['values']) for name, m in (result.get('metrics') or {}).items()
                  if m.get('status') == 'ok' and m.get('values'))


def result_lines(result):
    """Date, server and every measurement. Provider, region and network are the only submitted text."""
    system = result.get('system') or {}
    size = []
    if system.get('vcpu_count'):
        size.append(f"{int(system['vcpu_count'])} vCPU")
    if system.get('ram_bytes'):
        size.append(f"{round(system['ram_bytes'] / 2**30)} GiB RAM")
    day = re.match(r'\d{4}-\d{2}-\d{2}', str(result.get('timestamp_utc', '')))
    lines = [f"Test run: {day[0] if day else 'date unknown'} (UTC), {result.get('profile')} profile"]
    for label, value in (('Provider (as entered)', result.get('provider')), ('Region (as entered)', result.get('region'))):
        if unlinkable(value):
            lines.append(f'{label}: {unlinkable(value)}')
    if unlinkable(result.get('plan')):
        lines.append(f"Plan (as entered): {unlinkable(result['plan'])}")
    if result.get('price_month'):
        lines.append(f"Price (as entered): {float(result['price_month']):.2f} {unlinkable(result.get('currency'))} a month")
    if system.get('network_asn'):
        network = f"AS{int(system['network_asn'])}"
        name = unlinkable(system.get('network_name'))
        lines.append(f'Network (from RIPE NCC RIPEstat): {name} ({network})' if name else f'Network (from RIPE NCC RIPEstat): {network}')
    if size:
        lines.append(f"Server: {', '.join(size)}")
    for prefix, label in CATEGORIES:
        group = [item for item in measured(result) if item[0].startswith(prefix + '_')]
        if group:
            lines += ['', label, '-' * len(label)]
        for name, values in group:
            lines.append(metric_name(name))
            lines += [f'    {value_name(key)}: {amount(key, value)}' for key, value in sorted(values.items())]
    return lines
