'use strict';
// Untrusted data is only ever inserted as text nodes. Secrets live in the URL fragment and are never sent in a URL.
const view = document.getElementById('view');
const SVG = 'http://www.w3.org/2000/svg';
let generation = 0;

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
  return n(value);
}

const day = text => text.slice(0, 10);
const table = (heads, rows) => h('div', { class: 'scroll' }, h('table', {},
  h('thead', {}, h('tr', {}, heads.map(x => h('th', { scope: 'col' }, x)))),
  h('tbody', {}, rows.map(r => h('tr', {}, r.map(c => h('td', {}, c)))))));
const field = (label, control) => h('label', {}, label, control);
const input = (name, value = '', attrs = {}) => h('input', { name, value, ...attrs });
const select = (name, options, value) => h('select', { name }, options.map(o => h('option', { value: o, selected: o === value }, o)));
const server = r => [r.provider || '—', r.region || '—', r.system.cpu_model || r.system.architecture,
  r.system.vcpu_count ?? '—', r.system.ram_gib != null ? `${r.system.ram_gib} GiB` : '—'];
const SERVER_HEADS = ['Provider (claimed)', 'Region (claimed)', 'CPU', 'vCPU', 'RAM'];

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

async function filtered(route, query, title, render) {
  const meta = await api('/api/v1/methodology');
  const metrics = Object.entries(meta.metrics).filter(([, m]) => m.ranked)
    .flatMap(([name, m]) => Object.keys(m.values).map(key => `${name}.${key}`));
  const state = { metric: query.get('metric') || 'cpu_openssl_aes256gcm.bytes_per_second', profile: query.get('profile') || 'quick',
    provider: query.get('provider') || '', region: query.get('region') || '' };
  const form = h('form', { onsubmit: e => {
    e.preventDefault();
    const next = new URLSearchParams([...new FormData(form)].filter(([, v]) => v));
    if (location.hash === `#/${route}?${next}`) navigate(); else location.hash = `#/${route}?${next}`;
  } },
  field('Metric', select('metric', metrics, state.metric)), field('Profile', select('profile', meta.profiles, state.profile)),
  field('Provider', input('provider', state.provider, { maxlength: 40 })), field('Region', input('region', state.region, { maxlength: 40 })),
  h('button', {}, 'Show'));
  const params = new URLSearchParams(Object.entries(state).filter(([, v]) => v));
  return [h('h1', {}, title), form, ...await render(state, params)];
}

const pages = {
  '': (arg, query) => filtered('leaderboard', query, 'Leaderboard', async (state, params) => {
    params.set('limit', '100');
    const data = await api(`/api/v1/leaderboard?${params}`);
    const chosen = new Set();
    const key = state.metric.split('.')[1];
    const rows = data.entries.map(e => [
      h('input', { type: 'checkbox', 'aria-label': `Compare rank ${e.rank}`, onchange: ev => ev.target.checked ? chosen.add(e.id) : chosen.delete(e.id) }),
      e.rank, h('a', { href: `#/r/${e.id}` }, format(key, e.value)), ...server(e.result), day(e.published_at)]);
    const exportParams = new URLSearchParams([['profile', state.profile]]);
    return [h('p', { class: 'muted' }, `Method ${data.method}. ${data.better === 'higher' ? 'Higher' : 'Lower'} is better. Only identical methods${data.profile ? ' and profiles' : ''} are ranked together.`),
      state.metric.startsWith('network_public_') && h('p', { class: 'muted' }, 'Measured against one shared public server per location, with all profiles ranked together. Server load and time of day affect results.'),
      rows.length ? table(['Compare', '#', 'Result', ...SERVER_HEADS, 'Published'], rows) : h('p', {}, 'No published results match yet.'),
      action('Compare selected', () => {
        if (chosen.size < 2 || chosen.size > 4) throw new Error('Select two to four results.');
        location.hash = `#/compare/${[...chosen].join(',')}`;
      }),
      h('p', {}, h('a', { href: `/api/v1/export.csv?${exportParams}` }, 'Download CSV for this profile'))];
  }),

  async recent() {
    const items = await api('/api/v1/public?limit=50');
    return [h('h1', {}, 'Recent publications'), items.length ? table(['Result', 'Profile', ...SERVER_HEADS, 'Published'],
      items.map(e => [h('a', { href: `#/r/${e.id}` }, 'View'), e.result.profile, ...server(e.result), day(e.published_at)])) : h('p', {}, 'Nothing published yet.')];
  },

  async r(id) {
    const r = await api(`/api/v1/public/${encodeURIComponent(id)}`);
    const rows = Object.entries(r.metrics).flatMap(([name, m]) => Object.entries(m.values).map(([key, v]) => [
      `${name}.${key}`, format(key, v), m.coefficient_of_variation != null ? `${(m.coefficient_of_variation * 100).toFixed(1)} %` : '—', m.method, m.tool_version || '—']));
    return [h('h1', {}, 'Published result'), table(['Profile', ...SERVER_HEADS], [[r.profile, ...server(r)]]),
      table(['Metric', 'Median', 'Variation', 'Method', 'Tool'], rows),
      h('p', {}, h('a', { href: `/api/v1/public/${encodeURIComponent(id)}` }, 'JSON'))];
  },

  async compare(ids) {
    const query = new URLSearchParams(String(ids).split(',').map(i => ['id', i]));
    const items = await api(`/api/v1/compare?${query}`);
    const keys = [...new Set(items.flatMap(e => Object.entries(e.result.metrics).flatMap(([n, m]) => Object.keys(m.values).map(k => `${n}.${k}`))))].sort();
    const rows = keys.map(full => {
      const [name, key] = full.split('.');
      const base = items[0].result.metrics[name];
      return [full, ...items.map((e, i) => {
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
      table(['Metric', ...items.map(e => h('a', { href: `#/r/${e.id}` }, `${e.result.provider || 'Unnamed'} · ${e.result.profile} · ${day(e.published_at)}`))], rows)];
  },

  history: (arg, query) => filtered('history', query, 'History', async (state, params) => {
    const data = await api(`/api/v1/history?${params}`);
    if (!data.points.length) return [h('p', {}, 'No published results match yet.')];
    const key = state.metric.split('.')[1];
    const top = Math.max(...data.points.map(p => p.median)) || 1;
    const x = i => data.points.length === 1 ? 400 : 20 + i * 760 / (data.points.length - 1);
    const y = v => 210 - v / top * 180;
    const shape = (tag, attrs, text) => {
      const el = document.createElementNS(SVG, tag);
      for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
      if (text) el.textContent = text;
      return el;
    };
    const chart = shape('svg', { viewBox: '0 0 800 240', role: 'img', 'aria-label': `Weekly median of ${state.metric}; values in the table below` });
    chart.append(shape('line', { class: 'axis', x1: 20, x2: 780, y1: 210, y2: 210 }), shape('text', { x: 20, y: 20 }, `max ${format(key, top)}`),
      shape('polyline', { class: 'line', points: data.points.map((p, i) => `${x(i)},${y(p.median)}`).join(' ') }),
      ...data.points.map((p, i) => shape('circle', { class: 'dot', cx: x(i), cy: y(p.median), r: 3 })),
      shape('text', { x: 20, y: 232 }, data.points[0].week), shape('text', { x: 780, y: 232, 'text-anchor': 'end' }, data.points.at(-1).week));
    return [h('p', { class: 'muted' }, `Median per ${data.bucket}. This reflects who published that week, not one machine over time.`), chart,
      table(['Week', 'Results', 'Median', 'Min', 'Max'], data.points.map(p => [p.week, p.count, format(key, p.median), format(key, p.min), format(key, p.max)]))];
  }),

  submit() {
    const file = h('input', { type: 'file', accept: '.json,application/json' });
    const consent = h('input', { type: 'checkbox' });
    const out = h('div', {});
    // Generated once per page view, so retrying after a lost response is idempotent.
    const token = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32)))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    return [h('h1', {}, 'Upload a result privately'),
      h('p', {}, 'Run the client locally, then choose its JSON file. Uploading does not publish it or send e-mail.'),
      h('form', {}, field('Result file', file), h('label', { class: 'check' }, consent, 'I consent to storing this complete result privately on this server.')),
      action('Upload', async () => {
        if (!consent.checked) throw new Error('Consent is required.');
        if (!file.files[0]) throw new Error('Choose a file.');
        if (file.files[0].size > 256 * 1024) throw new Error('File is larger than 256 KiB.');
        const reply = await api('/api/v1/submissions', { method: 'POST', body: { result: JSON.parse(await file.files[0].text()), upload_consent: true, policy_version: 'v1', management_token: token } });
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
    return [h('h1', {}, 'Manage your result'), h('p', {}, `Visibility: ${status.visibility}. Uploaded ${day(status.created_at)}.`),
      status.public_id ? h('p', {}, h('a', { href: `#/r/${status.public_id}` }, 'View the public page')) : null,
      h('section', {}, h('h2', {}, 'Publication'),
        h('label', { class: 'check' }, publishOk, 'I consent to publishing an anonymised summary (measurements, CPU model, vCPU, rounded RAM, claimed provider and region).'),
        action('Publish', async () => {
          if (!publishOk.checked) throw new Error('Consent is required.');
          await api(`${base}/publish`, { method: 'POST', token, body: { publish_consent: true, policy_version: 'v1' } });
          navigate();
        }),
        action('Unpublish', async () => { await api(`${base}/unpublish`, { method: 'POST', token }); navigate(); })),
      h('section', {}, h('h2', {}, 'Optional e-mail report'),
        field('Recipient address', recipient),
        h('label', { class: 'check' }, emailOk, 'I consent to a confirmation message, and after confirmation one report, being sent to this address.'),
        action('Request e-mail', async () => {
          if (!emailOk.checked) throw new Error('Consent is required.');
          return (await api(`${base}/email`, { method: 'POST', token, body: { recipient: recipient.value, email_consent: true, policy_version: 'v1' } })).note;
        }),
        action('Withdraw e-mail consent', async () => { await api(`${base}/email/withdraw`, { method: 'POST', token }); }),
        status.emails.length ? table(['Report requested', 'State'], status.emails.map(e => [day(e.requested_at), e.state])) : null),
      h('section', {}, h('h2', {}, 'Private data'), h('details', {}, h('summary', {}, 'Show stored result'), h('pre', {}, JSON.stringify(result, null, 2)))),
      h('section', {}, h('h2', {}, 'Delete'),
        action('Delete permanently', async () => {
          if (!confirm('Delete this result and its publication permanently?')) return 'Cancelled.';
          await api(base, { method: 'DELETE', token });
          location.hash = '#/';
        }, { class: 'danger' }))];
  },

  // E-mail links require a click, so mail scanners that open links cannot confirm or unsubscribe anyone.
  verify: token => [h('h1', {}, 'Confirm e-mail report'), action('Yes, send me this report', async () => {
    await api('/api/v1/email/verify', { method: 'POST', body: { token } });
    return 'Confirmed. The report is queued.';
  })],
  unsubscribe: token => [h('h1', {}, 'Unsubscribe'), action('Stop all e-mail to this address', async () => {
    await api('/api/v1/email/unsubscribe', { method: 'POST', body: { token } });
    return 'This address will not receive further mail.';
  })],

  async methodology() {
    const meta = await api('/api/v1/methodology');
    return [h('h1', {}, 'Methodology'), h('p', {}, meta.scoring.ranking), h('p', {}, 'There is deliberately no composite score. ' + meta.scoring.verification),
      h('p', {}, 'Exact commands, limitations and comparability rules are in docs/METHODOLOGY.md in the source repository.'),
      table(['Metric', 'Method version', 'Values (better)', 'Published', 'Ranked'], Object.entries(meta.metrics).map(([name, m]) =>
        [name, m.method, Object.entries(m.values).map(([k, v]) => `${k} (${v})`).join(', ') || '—', m.public ? 'optional' : 'never', m.ranked ? 'yes' : 'no']))];
  },
};
pages.leaderboard = pages[''];

async function navigate() {
  const current = ++generation;
  const [path, search = ''] = location.hash.replace(/^#\/?/, '').split('?');
  const [name, arg, secret] = path.split('/');
  view.replaceChildren(h('p', {}, 'Loading…'));
  let content;
  try {
    if (!Object.hasOwn(pages, name)) throw new Error('Page not found.');
    content = await pages[name](arg, new URLSearchParams(search), secret);
  } catch (error) {
    content = [h('p', { class: 'error', role: 'alert' }, error.message)];
  }
  if (current === generation) {
    view.replaceChildren(...content.filter(Boolean));
    view.focus();
  }
}

document.getElementById('skip').addEventListener('click', e => { e.preventDefault(); view.focus(); });
addEventListener('hashchange', navigate);
navigate();
