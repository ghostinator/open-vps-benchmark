'use strict';
// Untrusted data is only ever inserted as text nodes. Secrets live in the URL fragment and are never sent in a URL.
const view = document.getElementById('view');
const SVG = 'http://www.w3.org/2000/svg';
const REPO = 'https://github.com/ghostinator/open-vps-benchmark';
const BRANCH = 'main';
const DOCS = `${REPO}/blob/${BRANCH}/docs`;
let generation = 0;

// Plain-language names. Unknown metrics fall back to their registry name.
let CITIES = {}, METRIC_NAMES = {}, VALUE_NAMES = {};
// One list for the pages and the e-mailed report. If it fails to load, registry names are shown instead.
const named = fetch('/static/names.json').then(r => r.json())
  .then(n => { ({ cities: CITIES, metrics: METRIC_NAMES, values: VALUE_NAMES } = n); }).catch(() => {});
const CATEGORIES = [
  ['cpu', 'CPU', 'cpu_openssl_aes256gcm.bytes_per_second', 'Prime-number maths on one thread and all of them (sysbench), AES-256-GCM encryption (OpenSSL), zlib compression, the time the host takes away from your server, and whether speed holds up over a longer run.'],
  ['memory', 'Memory', 'memory_sysbench_read.mib_per_second', 'Sequential read and write (sysbench). The extended profile adds copy speed and latency (tinymembench).'],
  ['disk', 'Disk', 'disk_randread_4k.iops', 'Random and sequential fio tests with latency percentiles. They only run in a scratch directory you choose, as do the database commits under Workloads.'],
  ['network', 'Network', 'network_public_nyc_tcp_download_ipv4.bits_per_second', 'iperf3 against fixed public servers in New York, Los Angeles, Amsterdam and Singapore, with UDP via Ashburn, Los Angeles and Amsterdam. Opt-in, because it uses a lot of data.'],
  ['workload', 'Workloads', 'workload_sqlite_queries.lookups_per_second', 'Stand-ins for what servers do: database queries and commits that must reach the disk (SQLite), the cryptography behind each new HTTPS connection (OpenSSL), and log and backup compression. Small programs of our own, plus real nginx, PostgreSQL and Redis in the extended profile.'],
];

function metricName(name) {
  const m = /^network_public_([a-z]+)_(tcp_upload|tcp_download|udp)_ipv4$/.exec(name);
  if (!m) return METRIC_NAMES[name] || name;
  return `${CITIES[m[1]] || m[1]}, ${{ tcp_upload: 'upload', tcp_download: 'download', udp: 'UDP quality' }[m[2]]}`;
}
// The mixed disk test prefixes each value with its side.
function valueName(key) {
  const side = /^(read|write)_(.+)$/.exec(key);
  return side ? `${{ read: 'Read', write: 'Write' }[side[1]]} ${valueName(side[2]).toLowerCase()}` : VALUE_NAMES[key] || key;
}
const category = name => CATEGORIES.find(c => name.startsWith(c[0] + '_'));
const categoryName = name => category(name)?.[1] || 'Other';
const testName = full => {
  const [name, key] = full.split('.');
  const value = valueName(key);
  return `${categoryName(name)}: ${metricName(name)} (${value[0].toLowerCase()}${value.slice(1)})`;
};

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
    else if (value !== false && value != null) el.setAttribute(key, value === true ? '' : value);
  }
  el.append(...children.flat().filter(c => c !== null && c !== undefined && c !== false));
  return el;
}

async function api(path, { method = 'GET', body, token } = {}) {
  const headers = {};
  if (body) headers['Content-Type'] = 'application/json';
  if (token) headers.Authorization = 'Bearer ' + token;
  const response = await fetch(path, { method, headers, body: body && JSON.stringify(body) });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map(d => `${d.loc.join('.')}: ${d.msg}`).join('; ') : data.detail;
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return data;
}

function format(key, value) {
  const n = (v, d = 2) => v.toLocaleString(undefined, { maximumFractionDigits: d });
  if (key.endsWith('bandwidth_bytes_per_second')) return `${n(value / 1048576)} MiB/s`;
  if (key.endsWith('bytes_per_second')) return `${n(value / 1e6)} MB/s`;
  if (key === 'bits_per_second') return `${n(value / 1e6)} Mbit/s`;
  if (key.startsWith('extra_latency')) return `${n(value, 1)} ns`;
  if (key.endsWith('_ns')) return `${n(value / 1000)} µs`;
  if (key.endsWith('_ms')) return `${n(value, 3)} ms`;
  if (key === 'mib_per_second') return `${n(value)} MiB/s`;
  if (key.endsWith('fraction')) return `${n(value * 100, 3)} %`;
  if (key.endsWith('percent')) return `${n(value, 3)} %`;
  if (key.endsWith('iops')) return `${n(value, 0)} IOPS`;
  if (key.endsWith('events_per_second')) return `${n(value)} events/s`;
  if (key.endsWith('_per_second')) return `${n(value)} ${key.split('_')[0]}/s`;
  return n(value);
}

const day = text => text.slice(0, 10);
const date = text => h('time', { datetime: text }, day(text));
const table = (heads, rows, attrs = {}) => h('div', { class: 'scroll' }, h('table', attrs,
  h('thead', {}, h('tr', {}, heads.map(x => h('th', { scope: 'col' }, x)))),
  h('tbody', {}, rows.map(r => h('tr', {}, r.map(c => h('td', {}, c)))))));
const field = (label, control) => h('label', {}, label, control);
const input = (name, value = '', attrs = {}) => h('input', { name, value, ...attrs });
const option = (value, selected, text = value) => h('option', { value, selected: value === selected }, text);
const select = (name, options, value) => h('select', { name }, options.map(o => option(o, value)));
const CURRENCIES = ['USD', 'EUR', 'GBP', 'CAD', 'AUD', 'INR', 'BRL', 'JPY'];
const metricSelect = (metrics, value, blank) => h('select', { name: 'metric' }, [blank && option('', value, blank), ...CATEGORIES.map(([id, label]) =>
  h('optgroup', { label }, metrics.filter(full => full.startsWith(id + '_')).map(full => option(full, value, testName(full)))))].filter(Boolean));
// Headline tests shown on the rankings overview: the best few results for each kind of test, side by side.
const OVERVIEW = [
  ['cpu', ['cpu_sysbench_multi.events_per_second', 'cpu_sysbench_single.events_per_second', 'cpu_openssl_aes256gcm.bytes_per_second']],
  ['memory', ['memory_sysbench_read.mib_per_second', 'memory_sysbench_write.mib_per_second']],
  ['disk', ['disk_randread_4k.iops', 'disk_randread_4k_qd32.iops', 'disk_randwrite_4k.iops', 'disk_syncwrite_4k.iops', 'disk_read_1m.bandwidth_bytes_per_second', 'disk_write_1m.bandwidth_bytes_per_second']],
  ['network', ['network_public_nyc_tcp_download_ipv4.bits_per_second', 'network_public_nyc_tcp_upload_ipv4.bits_per_second', 'network_public_ams_tcp_download_ipv4.bits_per_second']],
  ['workload', ['workload_sqlite_commits.commits_per_second', 'workload_nginx_static.requests_per_second', 'workload_postgresql.transactions_per_second', 'workload_redis.reads_per_second']]];
// The few numbers a visitor looks for first, picked from the overview list: two for CPU, one for each other kind.
function headline(metrics) {
  const picked = OVERVIEW.flatMap(([id, tests]) => tests.filter(full => {
    const [name, key] = full.split('.');
    return metrics[name]?.values?.[key] != null;
  }).slice(0, id === 'cpu' ? 2 : 1));
  return picked.length ? h('dl', { class: 'headline' }, picked.map(full => {
    const [name, key] = full.split('.');
    return h('div', {}, h('dt', {}, testName(full)), h('dd', {}, format(key, metrics[name].values[key])));
  })) : null;
}
// Every measured test of one result, headline numbers first: public pages, the manage page and the series page.
function resultTables(metrics) {
  const groups = {};
  const order = Object.keys(METRIC_NAMES);  // names.json lists the main tests first
  const measured = Object.entries(metrics).filter(([, m]) => m.values && Object.keys(m.values).length)
    .sort(([a], [b]) => order.indexOf(a) - order.indexOf(b));
  for (const [name, m] of measured) {
    (groups[categoryName(name)] ||= []).push([
      h('div', {}, h('span', { class: 'who' }, metricName(name)), h('span', { class: 'spec' }, m.method), h('span', { class: 'spec' }, m.tool_version || '')),
      h('ul', { class: 'values' }, Object.entries(m.values).map(([key, v]) => h('li', {}, h('span', {}, valueName(key)), h('strong', {}, format(key, v))))),
      m.coefficient_of_variation != null ? `${(m.coefficient_of_variation * 100).toFixed(1)} %` : '—']);
  }
  return [headline(metrics), ...CATEGORIES.map(([, label]) => label).filter(label => groups[label])
    .map(label => h('section', {}, h('h2', {}, label), table(['Test, method and tool', 'Median', 'Variation'], groups[label], { class: 'detail' })))].filter(Boolean);
}
const who = r => [r.provider || 'Unnamed provider', r.region].filter(Boolean).join(', ');
const specs = r => [r.system.cpu_model || r.system.architecture,
  r.system.vcpu_count != null && `${r.system.vcpu_count} vCPU`, r.system.ram_gib != null && `${r.system.ram_gib} GiB RAM`].filter(Boolean).join(', ');
// Shown beside the claimed provider, never instead of it: many hosts rent space on another company's network.
const network = r => r.system.network_asn && `Network (from RIPE NCC RIPEstat): ${[r.system.network_name, `AS${r.system.network_asn}`].filter(Boolean).join(', ')}`;
const paid = r => [r.plan, r.price_month != null && `${r.price_month} ${r.currency} a month`].filter(Boolean).join(', ');
const server = (r, href) => h('div', {}, h('span', { class: 'who' }, href ? h('a', { href }, who(r)) : who(r)), h('span', { class: 'spec' }, specs(r)),
  paid(r) && h('span', { class: 'spec' }, paid(r)), network(r) && h('span', { class: 'spec' }, network(r)));
const SERVER_HEAD = 'Server (provider and region as claimed)';

function shape(tag, attrs, ...children) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  el.append(...children);
  return el;
}
// Presentation attributes, not style attributes: the content security policy blocks the latter.
const bar = share => shape('svg', { class: 'bar', viewBox: '0 0 100 1', preserveAspectRatio: 'none', 'aria-hidden': 'true' },
  shape('rect', { width: Math.max(1, Math.min(100, share * 100)), height: 1 }));
const empty = (title, text) => h('div', { class: 'empty' }, h('h2', {}, title), h('p', {}, text),
  h('p', {}, h('a', { class: 'button', href: '#/' }, 'See how to run it')));

// Runs a button action once, showing success or failure next to it.
function action(label, run, attrs = {}) {
  const status = h('span', { role: 'status' });
  const button = h('button', { type: 'button', ...attrs, onclick: async () => {
    button.disabled = true;
    status.className = '';
    status.textContent = ' Working…';
    try { status.textContent = ' ' + (await run() || 'Done.'); }
    catch (error) { status.className = 'error'; status.textContent = ' ' + error.message; }
    button.disabled = false;
  } }, label);
  return h('p', {}, button, status);
}

function commands(text) {
  return [h('pre', { class: 'command', tabindex: 0 }, h('code', {}, text)),
    h('div', { class: 'copy' }, action('Copy commands', async () => { await navigator.clipboard.writeText(text); return 'Copied.'; }, { class: 'quiet' }))];
}

async function filtered(route, query, title, render, overview = false) {
  const meta = await api('/api/v1/methodology');
  const metrics = Object.entries(meta.metrics).filter(([, m]) => m.ranked)
    .flatMap(([name, m]) => Object.keys(m.values).map(key => `${name}.${key}`));
  const state = { metric: query.get('metric') ?? (overview ? '' : CATEGORIES[0][2]), profile: query.get('profile') || 'quick',
    provider: query.get('provider') || '', region: query.get('region') || '', vcpu: query.get('vcpu') || '',
    ram_min: query.get('ram_min') || '', ram_max: query.get('ram_max') || '', per_price: route === 'leaderboard' ? query.get('per_price') || '' : '' };
  const number = (name, min) => input(name, state[name], { type: 'number', min, step: 1, inputmode: 'numeric', class: 'short' });
  const form = h('form', { class: 'filters', onsubmit: e => {
    e.preventDefault();
    const next = new URLSearchParams([...new FormData(form)].filter(([, v]) => v));
    if (location.hash === `#/${route}?${next}`) navigate(); else location.hash = `#/${route}?${next}`;
  } },
  field('Test', metricSelect(metrics, state.metric, overview && 'Overview: best of each type')), field('Profile', select('profile', meta.profiles, state.profile)),
  field('Provider', input('provider', state.provider, { maxlength: 40 })), field('Region', input('region', state.region, { maxlength: 40 })),
  field('vCPUs', number('vcpu', 1)), field('RAM from (GiB)', number('ram_min', 0)), field('RAM to (GiB)', number('ram_max', 0)),
  route === 'leaderboard' && field('Rank by', h('select', { name: 'per_price' }, option('', state.per_price, 'Measured value'),
    CURRENCIES.map(c => option(c, state.per_price, `Value per ${c} a month`)))),
  h('button', {}, 'Show'));
  // Dividing a latency by a price means nothing, so those rankings stay by measured value.
  const [name, key] = state.metric.split('.');
  const ignored = state.per_price && state.metric && meta.metrics[name]?.values[key] !== 'higher';
  if (ignored) state.per_price = '';
  const params = new URLSearchParams(Object.entries(state).filter(([, v]) => v));
  return [h('h1', {}, title), form, ignored && h('p', { class: 'muted' }, 'Ranking per price applies only where higher is better, so this test is ranked by its measured value.'),
    ...await render(state, params, metrics)];
}

const recentTable = items => table([SERVER_HEAD, 'Profile', 'Published'],
  items.map(e => [server(e.result, `#/r/${e.id}`), e.result.profile, date(e.published_at)]));

// Operator administration (#/admin). The token lives in this tab's session storage only; nothing here links to it.
function adminSignIn(message) {
  const input = h('input', { type: 'password', autocomplete: 'off', required: true, spellcheck: 'false' });
  const out = h('p', { role: 'alert', class: 'error' }, message || '');
  return [h('h1', {}, 'Administration'),
    h('p', {}, 'Sign in with the operator token. It is kept in this browser tab only and shown nowhere.'),
    h('form', { onsubmit: async e => {
      e.preventDefault();
      const token = input.value.trim();
      try { await api('/api/v1/admin/overview', { token }); sessionStorage.setItem('ovb-admin', token); navigate(); }
      catch { out.textContent = 'That token was not accepted, or administration is not set up on this server.'; }
    } }, field('Operator token', input), h('button', { type: 'submit' }, 'Sign in'), out)];
}
const stamp = text => String(text).slice(0, 16).replace('T', ' ');
const yesNo = value => value === true ? 'Yes' : value === false ? 'No' : '—';

const pages = {
  async ''() {
    const origin = location.origin;
    let latest = null;
    try { latest = await api('/api/v1/public?limit=5'); } catch { /* The instructions still work; say so below. */ }
    const run = `git -C open-vps-benchmark pull -q --ff-only 2>/dev/null || git clone -q ${REPO}.git
cd open-vps-benchmark
python3 client/benchmark.py --accept-impact --output result.json`;
    const start = `git -C open-vps-benchmark pull -q --ff-only 2>/dev/null || git clone -q ${REPO}.git\nsh open-vps-benchmark/scripts/benchmark.sh`;
    return [
      h('div', { class: 'hero' }, h('div', { class: 'wrap' },
        h('h1', {}, 'Open, repeatable benchmarks for virtual servers'),
        h('p', {}, 'A small Python client measures your server. The result stays on that machine unless you upload it, and stays private unless you publish it.'),
        commands(run),
        h('p', { class: 'muted' }, 'Takes about 2 minutes. --accept-impact confirms that you know the run will load the server while it measures.'),
        h('p', { class: 'actions' }, h('a', { class: 'button', href: '#/leaderboard' }, 'See the rankings'), h('a', { href: '#/methodology' }, 'How tests are run')))),
      h('div', { class: 'wrap' },
        h('section', {}, h('h2', {}, 'From your terminal to the rankings'), h('ol', { class: 'steps' },
          h('li', {}, h('h3', {}, 'Run it'), h('p', {}, 'Use the commands above on the server you want to measure. You need Python 3.9 or newer. openssl, sysbench, fio and iperf3 are used when installed; nothing is installed for you.')),
          h('li', {}, h('h3', {}, 'Upload privately'), h('p', {}, h('a', { href: '#/submit' }, 'Upload result.json'), ' here, or from the server. You get a private link that is the only way to manage the result.'),
            commands(`python3 client/manage.py upload result.json \\\n  --server ${origin} \\\n  --credentials ovb.json --consent-upload`)),
          h('li', {}, h('h3', {}, 'Publish, if you want to'), h('p', {}, 'Publishing adds an anonymised summary to the rankings. An e-mailed report is a separate choice. You can unpublish or delete at any time.')))),
        h('section', {}, h('h2', {}, 'One command, including upload and schedule'),
          h('p', {}, 'For Debian or Ubuntu with git. Nothing leaves your server unless the command says so: each consent flag allows one thing. --install-tools installs the measuring tools with apt. Already cloned? Leave out the first line. Each of the next three commands takes about 2 minutes (the quick profile) plus the time apt needs to install tools.'),
          h('h3', {}, 'Run it; nothing is uploaded'),
          commands(`${start} --accept-impact --install-tools`),
          h('h3', {}, 'Run it and get the report by e-mail'),
          h('p', {}, 'Uploads privately. You confirm by the link we send, then the report follows.'),
          commands(`${start} --accept-impact --install-tools \\\n  --server ${origin} --consent-upload \\\n  --email you@example.com --consent-email`),
          h('h3', {}, 'Run it, upload and publish'),
          commands(`${start} --accept-impact --install-tools \\\n  --server ${origin} --consent-upload --consent-publication`),
          h('h3', {}, 'Run every test, and chart this server over time'),
          h('p', { class: 'muted' }, 'Takes about 35 minutes on a 4-vCPU machine (33 minutes measured), plus about 3 minutes for the public network tests and the time apt needs for packages. Fewer cores or a slow disk take longer. For about 6 minutes, leave out --install-servers and use --profile standard.'),
          h('p', {}, 'The extended profile adds real nginx, PostgreSQL and Redis tests: --install-servers adds them with apt without starting them as services. Disk tests need a scratch folder with 2 GiB free. --public-network sends several GB to public iperf3 servers, which see your IP address. --detect-network asks RIPE NCC which network that address belongs to. --track-server keeps a secret on this machine so your uploads share one private chart; the run prints its link, which anyone who has it can open.'),
          commands(`mkdir -p /var/tmp/ovb-scratch\n${start} --accept-impact --install-tools --install-servers \\\n  --profile extended --disk-dir /var/tmp/ovb-scratch \\\n  --public-network --accept-data-use --detect-network \\\n  --provider "Your provider" --region "Your region" \\\n  --server ${origin} --consent-upload --track-server`),
          h('h3', {}, 'Repeat every week and message you'),
          h('p', {}, 'Works with Slack, Discord, Microsoft Teams, Telegram, ntfy, any webhook, or your own mail account. The first command creates a private settings file; fill it in, then run the second.'),
          commands(`sh open-vps-benchmark/scripts/benchmark.sh --setup-notify\n\nsh open-vps-benchmark/scripts/benchmark.sh --accept-impact \\\n  --server ${origin} --consent-upload --track-server \\\n  --notify --schedule weekly`),
          h('p', { class: 'muted' }, 'Each run takes about 2 minutes.'),
          h('p', {}, 'Scheduling needs systemd. Stop it with --unschedule. With --track-server, each run adds a point to the same private chart.')),
        h('section', {}, h('h2', {}, 'What leaves your server'),
          h('p', {}, 'Each option below sends only what it says, and only if you add its flag. Without --server nothing goes to this site.'),
          h('ul', {}, [
            ['--install-tools, --install-servers', 'Download packages from your distribution with apt. They send nothing about you.'],
            ['--server with --consent-upload', 'Your full result, stored privately on this site: CPU model, memory size, operating system version, the measurements, and any --provider, --region, --plan and --price-month you typed. It holds no host name and no IP address.'],
            ['--consent-publication', 'Lets this site show an anonymised summary in the rankings.'],
            ['--track-server', 'A random secret, sent only to this site, which keeps only a hash of it. Rankings use it to count this server once, so a watcher could work out that two of your published results came from the same server.'],
            ['--email and --consent-email', 'Your address to this site, which sends the report only after you confirm by link.'],
            ['--public-network and --accept-data-use', 'Test traffic to six public iperf3 servers: speedtest.nyc1.us.leaseweb.net, la.speedtest.clouvider.net, ash.speedtest.clouvider.net, ams.speedtest.clouvider.net, iperf-ams-nl.eranium.net and sgp.proof.ovh.net. That is 11 tests of 10 seconds: TCP upload and download to New York, Los Angeles, Amsterdam and Singapore, and 10 Mbit/s UDP to Ashburn, Los Angeles and Amsterdam. The operators see your IP address, the time and the test settings and counters that iperf3 itself exchanges. They never receive your results or anything from this site. About 1 GB per 100 Mbit/s of bandwidth, so up to 10 GB at 1 Gbit/s.'],
            ['--detect-network', 'Two requests to stat.ripe.net (whats-my-ip and prefix-overview). RIPE NCC sees your IP address. Only the network number and operator name are kept in your result.'],
            ['--notify', 'A summary to the chat or mail services you set up. Their operators can read it. It names your provider and region, or this machine\'s host name if you set neither.']
          ].map(([flag, text]) => h('li', {}, h('strong', {}, flag + ': '), text)))),
        h('section', {}, h('h2', {}, 'What gets measured'), h('dl', { class: 'measures' }, CATEGORIES.map(([, label, metric, text]) =>
          h('div', {}, h('dt', {}, h('a', { href: `#/leaderboard?metric=${metric}` }, label)), h('dd', {}, text)))),
          h('details', {}, h('summary', {}, 'More options: disk, network and your provider'),
            h('p', {}, 'Disk tests write to the directory you name, which needs at least 1 GiB free. The standard profile with disk tests takes about 6 minutes. Public network tests can transfer several gigabytes, and those servers see your IP address. Avoid busy production machines.'),
            commands(`python3 client/benchmark.py --accept-impact --profile standard \\\n  --disk-dir /path/to/scratch --output result.json\n\npython3 client/benchmark.py --accept-impact \\\n  --public-network --accept-data-use --output result.json`),
            h('p', {}, 'To say who hosts the server, add --provider and --region. To let it be ranked per price, add --plan, --price-month and --currency. --detect-network also looks up which network its public IP belongs to: RIPE NCC (stat.ripe.net) sees the address, and only the network number and operator name are saved.'),
            commands(`python3 client/benchmark.py --accept-impact \\\n  --provider "Your provider" --region "Your region" --detect-network \\\n  --plan "Your plan" --price-month 5 --currency USD \\\n  --output result.json`))),
        h('section', {}, h('h2', {}, 'Latest published results'),
          latest === null ? h('p', { class: 'error' }, 'The latest results could not be loaded. Reload to try again.')
            : latest.length ? recentTable(latest)
              : h('div', { class: 'empty' }, h('h3', {}, 'Nothing published yet'), h('p', {}, 'Run the benchmark and publish your result to put the first server on the map.'))))];
  },

  leaderboard: (arg, query) => filtered('leaderboard', query, 'Rankings', async (state, params, ranked) => {
    if (!state.metric) {
      params.set('limit', '3');
      params.delete('profile');
      params.set('across_profiles', 'true');
      const sections = await Promise.all(OVERVIEW.map(async ([id, tests]) => {
        const rows = (await Promise.all(tests.filter(full => ranked.includes(full)).map(async full => {
          const data = await api(`/api/v1/leaderboard?${params}&metric=${encodeURIComponent(full)}`).catch(() => null);
          if (!data?.entries.length) return null;
          const key = full.split('.')[1];
          return [h('a', { href: `#/leaderboard?${new URLSearchParams({ metric: full, profile: data.entries[0].result.profile })}` }, testName(full).replace(/^[^:]+: /, '')),
            h('ul', { class: 'values' }, data.entries.map(e => h('li', {}, h('span', {}, h('a', { href: `#/r/${e.id}` }, `${e.rank}. ${who(e.result)}`), h('span', { class: 'spec' }, e.result.profile)),
              h('strong', {}, state.per_price ? `${format(key, e.per_price)} per ${state.per_price}` : format(key, e.value)))))];
        }))).filter(Boolean);
        return h('section', {}, h('h2', {}, CATEGORIES.find(c => c[0] === id)[1]),
          rows.length ? table(['Test (full ranking)', 'Top results'], rows, { class: 'detail' }) : h('p', { class: 'muted' }, 'No published results for this kind of test yet.'));
      }));
      return [h('p', { class: 'muted' }, `The best three published results for the main tests of each kind, across all profiles, with the profile named beside each result. A test name opens its full ranking, which compares one profile at a time. A tracked server counts once, by its newest published upload. Results are self-reported and unverified.`), ...sections];
    }
    params.set('limit', '100');
    const data = await api(`/api/v1/leaderboard?${params}`);
    const chosen = new Set();
    const key = state.metric.split('.')[1];
    const score = e => state.per_price ? e.per_price : e.value;
    const top = Math.max(...data.entries.map(score)) || 1;
    const rows = data.entries.map(e => [
      h('input', { type: 'checkbox', 'aria-label': `Compare rank ${e.rank}`, onchange: ev => ev.target.checked ? chosen.add(e.id) : chosen.delete(e.id) }),
      e.rank, h('div', { class: 'result' }, h('a', { href: `#/r/${e.id}` }, state.per_price ? `${format(key, e.per_price)} per ${state.per_price}` : format(key, e.value)),
        state.per_price && h('span', { class: 'spec' }, `measured ${format(key, e.value)}`), bar(score(e) / top)), server(e.result), date(e.published_at)]);
    const exportParams = new URLSearchParams(Object.entries(state).filter(([k, v]) => v && !['metric', 'per_price'].includes(k)));
    return [h('p', { class: 'muted' }, `${data.better === 'higher' ? 'Higher' : 'Lower'} is better, and bar length shows the value. Only identical methods${data.profile ? ' and profiles' : ''} are ranked together (method ${data.method}). A tracked server counts once, by its newest published upload.`),
      state.per_price && h('p', { class: 'muted' }, `Value divided by the monthly price in ${state.per_price} that each submitter typed. Only results with a price in that currency appear.`),
      state.metric.startsWith('network_public_') && h('p', { class: 'muted' }, 'Measured against one shared public server per location, with all profiles ranked together. Server load and time of day affect results.'),
      rows.length ? table(['Compare', 'Rank', 'Result', SERVER_HEAD, 'Published'], rows, { class: 'ranking' })
        : empty('No published results for this test yet', 'Run the benchmark on your server and publish the result to start this ranking. You can also pick another test or profile above.'),
      rows.length > 1 && action('Compare selected', () => {
        if (chosen.size < 2 || chosen.size > 4) throw new Error('Select two to four results.');
        location.hash = `#/compare/${[...chosen].join(',')}`;
      }),
      rows.length > 0 && h('p', {}, h('a', { href: `/api/v1/export.csv?${exportParams}` }, 'Download published results matching these filters as CSV'))];
  }, true),

  async recent() {
    const items = await api('/api/v1/public?limit=50');
    return [h('h1', {}, 'Recent publications'), items.length ? recentTable(items)
      : empty('Nothing published yet', 'Published results appear here, newest first.')];
  },

  async r(id) {
    const r = await api(`/api/v1/public/${encodeURIComponent(id)}`);
    return [h('h1', {}, who(r)), h('p', {}, specs(r)), paid(r) && h('p', {}, `Plan and price as claimed: ${paid(r)}`), network(r) && h('p', {}, network(r)), h('p', { class: 'muted' }, `Published result, ${r.profile} profile. Self-reported and unverified.`),
      ...resultTables(r.metrics),
      h('p', {}, h('a', { href: `/api/v1/public/${encodeURIComponent(id)}` }, 'This result as JSON'))];
  },

  async compare(ids) {
    const query = new URLSearchParams(String(ids).split(',').map(i => ['id', i]));
    const items = await api(`/api/v1/compare?${query}`);
    const keys = [...new Set(items.flatMap(e => Object.entries(e.result.metrics).flatMap(([n, m]) => Object.keys(m.values).map(k => `${n}.${k}`))))].sort();
    const rows = keys.map(full => {
      const [name, key] = full.split('.');
      const base = items[0].result.metrics[name];
      return [testName(full), ...items.map((e, i) => {
        const m = e.result.metrics[name];
        if (!m || m.values[key] == null) return '—';
        let text = format(key, m.values[key]);
        if (i && base && base.values[key]) {
          const publicServer = name.startsWith('network_public_');
          const same = m.method === base.method && (publicServer || (!name.startsWith('network_') && e.result.profile === items[0].result.profile));
          const change = (m.values[key] / base.values[key] - 1) * 100;
          text += same ? ` (${change >= 0 ? '+' : ''}${change.toFixed(1)} %)` : ' (not comparable)';
        }
        return text;
      })];
    });
    return [h('h1', {}, 'Comparison'), h('p', { class: 'muted' }, 'Percentages are relative to the first column. Network results against a submitter-chosen server are not compared; public-server results are compared per location.'),
      table(['Test', ...items.map(e => h('a', { href: `#/r/${e.id}` }, `${who(e.result)} (${e.result.profile}, ${day(e.published_at)})`))], rows)];
  },

  history: (arg, query) => filtered('history', query, 'History', async (state, params) => {
    const data = await api(`/api/v1/history?${params}`);
    if (!data.points.length) return [empty('No history for this test yet', 'The weekly chart starts once results are published.')];
    const key = state.metric.split('.')[1];
    const top = Math.max(...data.points.map(p => p.median)) || 1;
    const x = i => data.points.length === 1 ? 400 : 20 + i * 760 / (data.points.length - 1);
    const y = v => 210 - v / top * 180;
    const chart = shape('svg', { class: 'chart', viewBox: '0 0 800 240', role: 'img', 'aria-label': `Weekly median, ${testName(state.metric)}; values in the table below` });
    chart.append(shape('line', { class: 'axis', x1: 20, x2: 780, y1: 210, y2: 210 }), shape('text', { x: 20, y: 20 }, `max ${format(key, top)}`),
      shape('polyline', { class: 'line', points: data.points.map((p, i) => `${x(i)},${y(p.median)}`).join(' ') }),
      ...data.points.map((p, i) => shape('circle', { class: 'dot', cx: x(i), cy: y(p.median), r: 4 })),
      shape('text', { x: 20, y: 232 }, data.points[0].week));
    if (data.points.length > 1) chart.append(shape('text', { x: 780, y: 232, 'text-anchor': 'end' }, data.points.at(-1).week));
    return [h('p', { class: 'muted' }, `Median per ${data.bucket}. This reflects who published that week, not one machine over time.`), chart,
      table(['Week', 'Results', 'Median', 'Min', 'Max'], data.points.map(p => [p.week, p.count, format(key, p.median), format(key, p.min), format(key, p.max)]))];
  }),

  submit() {
    const file = h('input', { type: 'file', accept: '.json,application/json' });
    const consent = h('input', { type: 'checkbox' });
    const claim = (name, placeholder) => input(name, '', { maxlength: 40, placeholder, pattern: '[A-Za-z0-9 ._,\\(\\)+&\\-]*' });
    const provider = claim('provider', 'for example Hetzner');
    const region = claim('region', 'for example Dallas, TX');
    const plan = claim('plan', 'for example Cloud VPS 10');
    const price = input('price_month', '', { type: 'number', min: 0.01, step: 'any', inputmode: 'decimal' });
    const currency = h('select', { name: 'currency' }, CURRENCIES.map(c => option(c, 'USD')));
    const out = h('div', {});
    // Generated once per page view, so retrying after a lost response is idempotent.
    const token = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32)))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    return [h('h1', {}, 'Upload a result privately'),
      h('p', {}, 'Run the client on your server, then choose the JSON file it wrote. Uploading does not publish anything or send e-mail. ', h('a', { href: '#/' }, 'How to run the client'), '.'),
      h('form', { onsubmit: e => e.preventDefault() }, field('Result file', file), field('Provider (optional)', provider), field('Region (optional)', region), field('Plan name (optional)', plan),
        field('Price per month (optional)', price), field('Currency of that price', currency), h('label', { class: 'check' }, consent, 'I consent to storing this complete result privately on this server.')),
      action('Upload', async () => {
        if (!consent.checked) throw new Error('Consent is required.');
        if (!file.files[0]) throw new Error('Choose a file.');
        if (file.files[0].size > 256 * 1024) throw new Error('File is larger than 256 KiB.');
        const result = JSON.parse(await file.files[0].text());
        for (const box of [provider, region, plan]) {
          if (!box.validity.valid) throw new Error('Provider, region and plan may use letters, digits, spaces and . , _ ( ) + & - only (up to 40 characters).');
          if (box.value.trim()) result[box.name] = box.value.trim();  // otherwise keep what the file says
        }
        if (!price.validity.valid) throw new Error('Price must be a number above zero.');
        if (price.value) Object.assign(result, { price_month: Number(price.value), currency: currency.value });
        const reply = await api('/api/v1/submissions', { method: 'POST', body: { result, upload_consent: true, policy_version: 'v1', management_token: token } });
        const link = `${location.origin}/#/manage/${reply.id}/${token}`;
        out.replaceChildren(h('p', {}, h('strong', {}, 'Save this private link now. It cannot be recovered, and anyone holding it controls this result.')),
          h('p', { class: 'secret' }, h('a', { href: link }, link)));
        return 'Stored privately.';
      }), out];
  },

  async manage(sid, query, token) {
    const base = `/api/v1/submissions/${encodeURIComponent(sid)}`;
    const [status, result] = await Promise.all([api(`${base}/status`, { token }), api(base, { token })]);
    const publishOk = h('input', { type: 'checkbox' });
    const emailOk = h('input', { type: 'checkbox' });
    const recipient = h('input', { type: 'email', maxlength: 254, autocomplete: 'email' });
    return [h('h1', {}, 'Manage your result'), h('p', {}, `Visibility: ${status.visibility}. Uploaded ${day(status.created_at)}. Keep this page's address private.`),
      status.public_id ? h('p', {}, h('a', { href: `#/r/${status.public_id}` }, 'View the public page')) : null,
      h('section', { class: 'panel' }, h('h2', {}, 'Publication'),
        h('label', { class: 'check' }, publishOk, 'I consent to publishing an anonymised summary (measurements, CPU model, vCPU, rounded RAM, claimed provider, region, plan and price, and the network operator if the client looked it up).'),
        action('Publish', async () => {
          if (!publishOk.checked) throw new Error('Consent is required.');
          await api(`${base}/publish`, { method: 'POST', token, body: { publish_consent: true, policy_version: 'v1' } });
          navigate();
        }),
        action('Unpublish', async () => { await api(`${base}/unpublish`, { method: 'POST', token }); navigate(); }, { class: 'quiet' })),
      h('section', { class: 'panel' }, h('h2', {}, 'Optional e-mail report'),
        field('Recipient address', recipient),
        h('label', { class: 'check' }, emailOk, 'I consent to a confirmation message, and after confirmation one report, being sent to this address.'),
        action('Request e-mail', async () => {
          if (!emailOk.checked) throw new Error('Consent is required.');
          return (await api(`${base}/email`, { method: 'POST', token, body: { recipient: recipient.value, email_consent: true, policy_version: 'v1' } })).note;
        }),
        action('Withdraw e-mail consent', async () => { await api(`${base}/email/withdraw`, { method: 'POST', token }); }, { class: 'quiet' }),
        status.emails.length ? table(['Report requested', 'State'], status.emails.map(e => [day(e.requested_at), e.state])) : null),
      h('section', { class: 'panel' }, h('h2', {}, 'Your results'),
        h('p', { class: 'muted' }, `${result.profile} profile. ${status.visibility === 'public' ? 'Published.' : 'Only you can see this until you publish.'}`), ...resultTables(result.metrics)),
      h('section', { class: 'panel' }, h('h2', {}, 'Private data'), h('details', {}, h('summary', {}, 'Show stored result'), h('pre', { class: 'json', tabindex: 0 }, JSON.stringify(result, null, 2)))),
      h('section', { class: 'panel danger-zone' }, h('h2', {}, 'Delete'),
        action('Delete permanently', async () => {
          if (!confirm('Delete this result and its publication permanently?')) return 'Cancelled.';
          await api(base, { method: 'DELETE', token });
          location.hash = '#/';
        }, { class: 'danger' }))];
  },

  // E-mail links require a click, so mail scanners that open links cannot confirm or unsubscribe anyone.
  verify: token => [h('h1', {}, 'Confirm e-mail report'), h('p', {}, 'Someone asked for a benchmark report to be sent to this address. If that was not you, close this page and nothing more is sent.'), action('Yes, send me this report', async () => {
    await api('/api/v1/email/verify', { method: 'POST', body: { token } });
    return 'Confirmed. The report is queued.';
  })],
  unsubscribe: token => [h('h1', {}, 'Unsubscribe'), h('p', {}, 'This blocks all future e-mail from this service to your address.'), action('Stop all e-mail to this address', async () => {
    await api('/api/v1/email/unsubscribe', { method: 'POST', body: { token } });
    return 'This address will not receive further mail.';
  })],

  async admin(sid, query) {
    const token = sessionStorage.getItem('ovb-admin');
    if (!token) return adminSignIn();
    const call = (path, options = {}) => api('/api/v1/admin' + path, { ...options, token });
    const view = query.get('view') || '';
    const menu = h('p', { class: 'actions' }, ...[['', 'Overview'], ['submissions', 'All submissions'], ['emails', 'E-mail'], ['activity', 'Activity']]
      .map(([v, label]) => h('a', { href: v ? `#/admin?view=${v}` : '#/admin', ...((sid ? '' : view) === v && { 'aria-current': 'page' }) }, label)),
      action('Sign out', () => { sessionStorage.removeItem('ovb-admin'); navigate(); }, { class: 'quiet' }));
    const link = id => h('a', { href: `#/admin/${id}` }, id.slice(0, 8));
    try {
      if (sid) {
        const d = await call(`/submissions/${encodeURIComponent(sid)}`);
        const r = d.result, sys = r.system || {};
        const sure = h('input', { type: 'checkbox' });
        const done = () => navigate();
        return [h('h1', {}, 'Submission'), menu,
          h('p', {}, `Uploaded ${stamp(d.created_at)} UTC. ${d.visibility === 'public' ? 'Published' : 'Private'}${d.held ? ', publishing blocked' : ''}. `,
            d.public_id ? h('a', { href: `#/r/${d.public_id}` }, 'Public page') : null),
          h('section', { class: 'panel' }, h('h2', {}, 'Actions'),
            h('p', {}, d.mine ? 'This is marked as your own result.' : 'Not marked as yours.'),
            action(d.mine ? 'Not mine' : 'Mark as mine', async () => { await call(`/submissions/${sid}/mine`, { method: 'POST', body: { mine: !d.mine } }); done(); }, { class: 'quiet' }),
            d.mine ? action('Publish my result', async () => { await call(`/submissions/${sid}/publish`, { method: 'POST' }); done(); }) : null,
            action('Take down', async () => { await call(`/submissions/${sid}/takedown`, { method: 'POST', body: { hold: false } }); done(); }, { disabled: d.visibility !== 'public' }),
            action('Take down and block publishing', async () => { await call(`/submissions/${sid}/takedown`, { method: 'POST', body: { hold: true } }); done(); }, { class: 'quiet' }),
            d.held ? action('Allow publishing again', async () => { await call(`/submissions/${sid}/release`, { method: 'POST' }); done(); }, { class: 'quiet' }) : null,
            h('label', { class: 'check' }, sure, 'I understand that deleting removes the result for good, including from the owner'),
            action('Delete permanently', async () => {
              if (!sure.checked) throw new Error('Tick the box first.');
              await call(`/submissions/${sid}`, { method: 'DELETE' });
              location.hash = '#/admin?view=submissions';
            }, { class: 'danger' })),
          h('h2', {}, 'Claimed'), h('p', {}, [r.provider, r.region].filter(Boolean).join(', ') || 'No provider or region given'),
          h('p', {}, [sys.cpu_model, sys.vcpu_count && `${sys.vcpu_count} vCPU`, r.profile && `${r.profile} profile`].filter(Boolean).join(', ')),
          h('h2', {}, 'Consents'),
          table(['When (UTC)', 'Purpose', 'Decision', 'Policy', 'By'], d.consents.map(c => [stamp(c.at), c.purpose, c.decision ? 'Granted' : 'Withdrawn', c.policy_version, c.evidence.actor || 'owner'])),
          h('h2', {}, 'E-mail'), d.emails.length ? table(['Kind', 'State', 'Attempts', 'Created (UTC)'], d.emails.map(e => [e.kind, e.state, String(e.attempts), stamp(e.created_at)])) : h('p', {}, 'None requested.'),
          h('h2', {}, 'Activity'), table(['When (UTC)', 'Action'], d.events.map(e => [stamp(e.at), e.action])),
          h('h2', {}, 'Complete stored result'), h('pre', { class: 'command', tabindex: 0 }, h('code', {}, JSON.stringify(r, null, 2)))];
      }
      if (view === 'submissions') {
        const state = query.get('state') || 'all', q = query.get('q') || '', page = Math.max(0, Number(query.get('page')) || 0), size = 25;
        const list = await call(`/submissions?state=${encodeURIComponent(state)}&q=${encodeURIComponent(q)}&limit=${size}&offset=${page * size}`);
        const picker = h('select', { name: 'state' }, ...[['all', 'All'], ['published', 'Published'], ['private', 'Private'], ['held', 'Publishing blocked']]
          .map(([v, label]) => h('option', { value: v, selected: v === state }, label)));
        const search = h('input', { type: 'search', maxlength: 80, value: q, placeholder: 'Provider, region or CPU' });
        const go = n => `#/admin?view=submissions&state=${encodeURIComponent(picker.value)}&q=${encodeURIComponent(search.value)}&page=${n}`;
        return [h('h1', {}, 'All submissions'), menu,
          h('form', { class: 'filters', onsubmit: e => { e.preventDefault(); location.hash = go(0); } }, field('Show', picker), field('Search', search), h('button', { type: 'submit' }, 'Show')),
          h('p', {}, `${list.total} found. Private results are visible here to you as the operator.`),
          list.items.length ? table(['Uploaded (UTC)', 'Provider and region as claimed', 'Server', 'Profile', 'Tests', 'State', 'Publish consent', 'Report e-mail', ''],
            list.items.map(i => [stamp(i.created_at), [i.provider, i.region].filter(Boolean).join(', ') || '—', [i.cpu_model, i.vcpu_count && `${i.vcpu_count} vCPU`].filter(Boolean).join(', ') || '—',
              i.profile || '—', String(i.measurements), (i.held ? 'Blocked' : i.visibility === 'public' ? 'Published' : 'Private') + (i.mine ? ' (mine)' : ''), yesNo(i.publication_consent),
              i.report_emails.length ? i.report_emails.join(', ') : '—', link(i.id)])) : h('p', {}, 'Nothing matches.'),
          h('p', { class: 'actions' }, page > 0 ? h('a', { href: go(page - 1) }, 'Newer') : null, (page + 1) * size < list.total ? h('a', { href: go(page + 1) }, 'Older') : null)];
      }
      if (view === 'emails') {
        const rows = await call('/emails?limit=200');
        return [h('h1', {}, 'E-mail'), menu, h('p', {}, 'Delivery states only. Addresses are never shown, even to you.'),
          rows.length ? table(['Created (UTC)', 'Kind', 'State', 'Attempts', 'Submission'], rows.map(e => [stamp(e.created_at), e.kind, e.state, String(e.attempts), link(e.submission_id)])) : h('p', {}, 'No e-mail yet.')];
      }
      if (view === 'activity') {
        const rows = await call('/audit?limit=200');
        return [h('h1', {}, 'Activity'), menu, h('p', {}, 'Uploads, publications, deletions and every administrative action, kept for 365 days.'),
          table(['When (UTC)', 'Action', 'Submission'], rows.map(e => [stamp(e.at), e.action, e.subject_id ? link(e.subject_id) : '—']))];
      }
      const o = await call('/overview');
      return [h('h1', {}, 'Administration'), menu,
        table(['', 'Count'], [['Submissions', o.submissions], ['Published', o.published], ['Publishing blocked', o.held], ['Uploaded in the last 24 hours', o.uploaded_24h],
          ['Suppressed e-mail recipients', o.suppressed_recipients], ...Object.entries(o.email).map(([k, v]) => [`E-mail ${k.replaceAll('_', ' ')}`, v])].map(([a, b]) => [a, String(b)])),
        h('p', {}, h('a', { href: '#/admin?view=submissions' }, 'See every submission'), '.')];
    } catch (error) {
      if (!sid && error.message === 'Not found') { sessionStorage.removeItem('ovb-admin'); return adminSignIn('That token was not accepted.'); }
      throw error;
    }
  },

  // The private long-term chart of one machine. The secret in the address never leaves this browser except as a header.
  async series(secret) {
    const items = await api('/api/v1/series', { token: secret });
    const full = [...new Set(items.flatMap(i => Object.entries(i.metrics).flatMap(([n, m]) => Object.keys(m.values || {}).map(k => `${n}.${k}`))))];
    const profiles = [...new Set(items.map(i => i.profile))];
    const metric = metricSelect(full, full.find(f => f.startsWith('cpu_')) || full[0]);
    const profile = h('select', { name: 'profile' }, profiles.map(p => h('option', { value: p }, p)));
    const area = h('div');
    const detail = h('div');
    const visibility = Object.fromEntries(items.map(i => [i.id, i.visibility]));
    const draw = () => {
      const [name, key] = metric.value.split('.');
      const rows = items.filter(i => i.profile === profile.value && i.metrics[name]?.values?.[key] != null);
      const method = rows.at(-1)?.metrics[name].method;
      const points = rows.filter(i => i.metrics[name].method === method).map(i => ({ id: i.id, t: Date.parse(i.created_at), v: i.metrics[name].values[key], day: day(i.created_at) }));
      if (!points.length) return area.replaceChildren(h('p', {}, 'No results for this test and profile.'));
      const t0 = points[0].t, span = (points.at(-1).t - t0) || 1, top = Math.max(...points.map(p => p.v)) || 1;
      const x = p => points.length === 1 ? 400 : 20 + (p.t - t0) / span * 760, y = p => 210 - p.v / top * 180;
      const chart = shape('svg', { class: 'chart', viewBox: '0 0 800 240', role: 'img', 'aria-label': `${testName(metric.value)} over time; values in the table below` },
        shape('line', { class: 'axis', x1: 20, x2: 780, y1: 210, y2: 210 }), shape('text', { x: 20, y: 20 }, `max ${format(key, top)}`),
        shape('polyline', { class: 'line', points: points.map(p => `${x(p)},${y(p)}`).join(' ') }),
        ...points.map(p => shape('circle', { class: 'dot', cx: x(p), cy: y(p), r: 4 })), shape('text', { x: 20, y: 232 }, points[0].day));
      if (points.length > 1) chart.append(shape('text', { x: 780, y: 232, 'text-anchor': 'end' }, points.at(-1).day));
      const older = rows.length - points.length;
      area.replaceChildren(...[chart, older ? h('p', { class: 'muted' }, `${older} older result${older > 1 ? 's' : ''} used an earlier method version and ${older > 1 ? 'are' : 'is'} left out.`) : null,
        table(['Date', 'Value', 'Result', 'All tests', 'Manage'], points.map(p => [p.day, format(key, p.v), visibility[p.id] === 'public' ? h('a', { href: `#/r/${p.id}` }, 'Public page') : 'Private',
          h('a', { href: `#/manage/${p.id}/${secret}` }, 'Publish, e-mail or delete'),
          action('Show', async () => { const run = items.find(i => i.id === p.id); detail.replaceChildren(h('h2', {}, `All tests, ${p.day}`), ...resultTables(run.metrics)); detail.scrollIntoView(); }, { class: 'quiet' })]))].filter(Boolean));
    };
    metric.addEventListener('change', draw);
    profile.addEventListener('change', draw);
    draw();
    return [h('h1', {}, 'This machine over time'),
      h('p', { class: 'muted' }, `${items.length} result${items.length > 1 ? 's' : ''}, private unless you published them. Keep this address secret: anyone with it can see these results, publish them, ask for e-mail reports and delete them.`),
      h('div', { class: 'filters' }, field('Test', metric), field('Profile', profile)), area,
      h('p', { class: 'muted' }, 'To publish a run, add an e-mail report or delete it, use its Manage link above. The management link printed after the upload works too.'), detail];
  },

  async methodology() {
    const meta = await api('/api/v1/methodology');
    const groups = {};
    for (const [name, m] of Object.entries(meta.metrics)) {
      (groups[categoryName(name)] ||= []).push([h('div', {}, metricName(name), h('span', { class: 'spec' }, m.method)),
        Object.entries(m.values).map(([k, v]) => `${valueName(k)} (${v} is better)`).join('; ') || '—', m.public ? 'If you publish' : 'Never', m.ranked ? 'Yes' : 'No']);
    }
    return [h('h1', {}, 'Methodology'), h('p', {}, meta.scoring.ranking), h('p', {}, 'There is deliberately no composite score. ' + meta.scoring.verification),
      h('p', {}, h('a', { href: `${DOCS}/METHODOLOGY.md` }, 'Exact commands, limitations and comparability rules'), ' are documented with the source.'),
      ...Object.entries(groups).map(([label, rows]) => h('section', {}, h('h2', {}, label), table(['Test and method version', 'Measures', 'Published', 'Ranked'], rows)))];
  },
};

async function navigate() {
  const current = ++generation;
  const [path, search = ''] = location.hash.replace(/^#\/?/, '').split('?');
  const [name, arg, secret] = path.split('/');
  for (const link of document.querySelectorAll('nav a')) link.toggleAttribute('aria-current', link.hash === `#/${name}`);
  view.replaceChildren(h('p', { class: 'wrap' }, 'Loading…'));
  let content;
  try {
    if (!Object.hasOwn(pages, name)) throw new Error('Page not found.');
    content = await pages[name](arg, new URLSearchParams(search), secret);
  } catch (error) {
    content = [h('p', { class: 'error', role: 'alert' }, error.message)];
  }
  if (current === generation) {
    content = content.flat().filter(Boolean);
    // The home page lays out its own full-width bands.
    view.replaceChildren(...(name === '' ? content : [h('div', { class: 'wrap' }, content)]));
    const heading = view.querySelector('h1');
    document.title = name && heading ? `${heading.textContent} | Open VPS Benchmark` : 'Open VPS Benchmark';
    scrollTo(0, 0);
    view.focus({ preventScroll: true });
  }
}

document.getElementById('skip').addEventListener('click', e => { e.preventDefault(); view.focus(); view.scrollIntoView(); });
addEventListener('hashchange', navigate);
named.then(navigate);
