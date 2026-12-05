"""Host side of check.sh: every module must have succeeded and the server must accept the real output."""
import json, sys

from api.models import Result, public_view

data = json.load(sys.stdin)
# YABS is not part of this image; steal accounting may be absent in some virtual machines.
bad = {n: m for n, m in data['metrics'].items() if m['status'] != 'ok' and n not in ('yabs', 'cpu_steal')}
view = public_view(Result.model_validate(data))
for name, metric in data['metrics'].items():
    print(name, metric['status'], metric.get('tool_version', ''))
print('system:', data['system'])
print('tools:', data['tools'])
print('server accepts output; publishable metrics:', len(view['metrics']))
print('FAILED:', json.dumps(bad, indent=1) if bad else 'none')
sys.exit(1 if bad else 0)
