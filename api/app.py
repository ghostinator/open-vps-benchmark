"""FastAPI service. PostgreSQL is authoritative; bearer capabilities authorize mutations.

The database role used here can only execute the audited functions in db/migrations/002 and read public_results.
"""
import base64, csv, hashlib, io, json, logging, os, secrets, time, uuid
import mimetypes
from pathlib import Path
from typing import Annotated, Literal

import psycopg
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from api import mail
from api.models import METRICS, PROFILE_NAMES, Result, public_view

log = logging.getLogger('ovb.api')
WEB = Path(__file__).parent / 'web'
mimetypes.add_type('font/woff2', '.woff2')  # not known to every Python base image
MAX_RESULT_BYTES = 256 * 1024
MAX_BODY_BYTES = 300 * 1024
DOCS = os.getenv('ENABLE_DOCS') == '1'

app = FastAPI(title='Open VPS Benchmark API', version='0.4.0', docs_url='/docs' if DOCS else None, redoc_url=None)


class BodyLimit:
    """Counts streamed bytes, so chunked requests cannot bypass the cap."""
    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.inner(scope, receive, send)
        body, more = bytearray(), True
        while more:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return
            body += message.get('body', b'')
            more = message.get('more_body', False)
            if len(body) > MAX_BODY_BYTES:
                return await JSONResponse({'detail': 'Request too large'}, 413)(scope, receive, send)
        queued = [{'type': 'http.request', 'body': bytes(body), 'more_body': False}]

        async def replay():
            return queued.pop() if queued else await receive()

        await self.inner(scope, replay, send)


app.add_middleware(BodyLimit)


@app.middleware('http')
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    h = response.headers
    h['X-Content-Type-Options'] = 'nosniff'
    h['Referrer-Policy'] = 'no-referrer'
    h['X-Frame-Options'] = 'DENY'
    if request.url.path != '/docs':
        h['Strict-Transport-Security'] = 'max-age=31536000'  # ignored by browsers over plain HTTP
        h['Content-Security-Policy'] = "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    if request.url.path.startswith(('/api/v1/submissions', '/api/v1/email', '/api/v1/admin', '/api/v1/series')):
        h['Cache-Control'] = 'no-store'
    elif request.url.path == '/' or request.url.path.startswith('/static/'):
        h['Cache-Control'] = 'no-cache'  # revalidate, so a deploy never mixes old and new assets
    return response


def _errors(errors):
    """Never echo submitted values: they may contain tokens, addresses or unserialisable numbers."""
    return [{'loc': [str(p).encode('utf-8', 'replace').decode()[:80] for p in e['loc']], 'msg': str(e['msg'])[:200]}
            for e in errors[:20]]


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    return JSONResponse({'detail': _errors(exc.errors())}, 422)


@app.exception_handler(psycopg.Error)
async def database_error(request, exc):
    known = {'OV404': (404, 'Not found'), 'OV403': (403, 'Publication of this result is blocked by the operator'), 'OV409': (409, 'Management token already used for a different result'),
             'OV429': (429, 'E-mail rate limit reached; try again later')}
    if exc.sqlstate in known:
        status, detail = known[exc.sqlstate]
    elif isinstance(exc, psycopg.DataError):
        status, detail = 422, 'Data contains values that cannot be stored'
    else:
        log.error('database error %s %s', type(exc).__name__, exc.sqlstate)
        status, detail = (503, 'Database unavailable') if isinstance(exc, psycopg.OperationalError) else (500, 'Internal error')
    return JSONResponse({'detail': detail}, status)


def db():
    return psycopg.connect(os.environ['DATABASE_URL'], connect_timeout=5)  # ponytail: no pool until load requires it


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def capability(sid, authorization):
    """Returns (submission uuid, token hash). The database decides whether they match.
    A machine's chart secret (db/migrations/005) also works for the results in that chart: it is swapped for their stored hash."""
    try:
        ident = uuid.UUID(sid)
    except ValueError:
        raise HTTPException(404, 'Not found')
    token = authorization[7:].strip() if authorization and authorization.startswith('Bearer ') else ''
    if not token:
        raise HTTPException(404, 'Not found')
    hashed = digest(token)
    return ident, one('SELECT ovb_owner_hash(%s,%s)', (ident, hashed))[0] or hashed


def one(sql, params=()):
    with db() as conn:
        return conn.execute(sql, params).fetchone()


def many(sql, params=()):
    with db() as conn:
        return conn.execute(sql, params).fetchall()


POLICY = Field(pattern=r'^v[0-9]+$', max_length=20)


class Submission(BaseModel):
    result: dict
    upload_consent: bool
    policy_version: str = POLICY
    # Optional client-generated token: makes upload retries idempotent and survives a lost response.
    management_token: str | None = Field(None, pattern=r'^[A-Za-z0-9_-]{43,128}$')
    # Optional client-held secret that groups one machine's uploads for a private long-term chart. Only its hash is kept.
    series_token: str | None = Field(None, pattern=r'^[A-Za-z0-9_-]{43,128}$')


class Publish(BaseModel):
    publish_consent: bool
    policy_version: str = POLICY


class EmailRequest(BaseModel):
    recipient: str = Field(min_length=3, max_length=254)
    email_consent: bool
    policy_version: str = POLICY


class LinkToken(BaseModel):
    token: str = Field(max_length=200)


def parse_result(data):
    try:
        return Result.model_validate(data)
    except ValidationError as exc:
        raise HTTPException(422, _errors(exc.errors(include_url=False, include_input=False, include_context=False)))


@app.get('/healthz')
def health():
    return {'status': 'ok'}


@app.get('/readyz')
def ready():
    try:
        one('SELECT 1 FROM public_results LIMIT 1')
    except Exception:
        raise HTTPException(503, 'Database unavailable')
    return {'status': 'ready'}


@app.post('/api/v1/submissions', status_code=201)
def submit(body: Submission):
    if not body.upload_consent:
        raise HTTPException(400, 'Explicit upload consent required')
    try:
        raw = json.dumps(body.result, allow_nan=False)
    except (ValueError, RecursionError):
        raise HTTPException(422, 'Result must be finite, reasonably nested JSON')
    if len(raw.encode()) > MAX_RESULT_BYTES:
        raise HTTPException(413, 'Result too large')
    stored = parse_result(body.result).model_dump(mode='json', exclude_none=True)
    token = body.management_token or secrets.token_urlsafe(32)
    series = digest(body.series_token) if body.series_token else None
    sid = one('SELECT ovb_create_submission(%s,%s::jsonb,%s,%s)', (digest(token), json.dumps(stored), body.policy_version, series))[0]
    return {'id': str(sid), 'management_token': token, 'visibility': 'private',
            'warning': 'Save token now; it cannot be recovered'}


@app.get('/api/v1/submissions/{sid}')
def get_private(sid: str, authorization: str | None = Header(None)):
    return one('SELECT ovb_get_result(%s,%s)', capability(sid, authorization))[0]


@app.get('/api/v1/submissions/{sid}/status')
def get_status(sid: str, authorization: str | None = Header(None)):
    return one('SELECT ovb_get_status(%s,%s)', capability(sid, authorization))[0]


@app.post('/api/v1/submissions/{sid}/publish')
def publish(sid: str, body: Publish, authorization: str | None = Header(None)):
    cap = capability(sid, authorization)
    with db() as conn:  # one transaction: ownership, consent and visibility change together
        stored = conn.execute('SELECT ovb_get_result(%s,%s)', cap).fetchone()[0]
        if not body.publish_consent:
            raise HTTPException(400, 'Explicit publication consent required')
        view = public_view(parse_result(stored))
        if not view['metrics']:
            raise HTTPException(422, 'Result has no publishable measurements')
        pid = conn.execute('SELECT ovb_publish(%s,%s,%s::jsonb,%s)', (*cap, json.dumps(view), body.policy_version)).fetchone()[0]
    return {'published': True, 'public_id': str(pid), 'public_url': f'/api/v1/public/{pid}', 'page': f'/#/r/{pid}'}


@app.post('/api/v1/submissions/{sid}/unpublish')
def unpublish(sid: str, authorization: str | None = Header(None)):
    one('SELECT ovb_unpublish(%s,%s,%s)', (*capability(sid, authorization), 'v1'))
    return {'published': False}


@app.delete('/api/v1/submissions/{sid}')
def delete(sid: str, authorization: str | None = Header(None)):
    one('SELECT ovb_delete(%s,%s)', capability(sid, authorization))
    return {'deleted': True, 'note': 'Removed from the live database. Existing backups expire on the operator retention schedule.'}


# ---- Operator administration (db/migrations/003). The token is checked in the database, next to the data. -----------
# Without a stored token, or with a wrong one, every endpoint answers 404 like any unknown path, and none is in the schema.

def admin_token(authorization):
    token = authorization[7:].strip() if authorization and authorization.startswith('Bearer ') else ''
    if not token:
        raise HTTPException(404, 'Not found')
    return digest(token)


def admin_id(sid):
    try:
        return uuid.UUID(sid)
    except ValueError:
        raise HTTPException(404, 'Not found')


class Takedown(BaseModel):
    hold: bool = True  # also stop the owner from publishing it again


@app.get('/api/v1/admin/overview', include_in_schema=False)
def admin_overview(authorization: str | None = Header(None)):
    return one('SELECT ovb_admin_overview(%s)', (admin_token(authorization),))[0]


@app.get('/api/v1/admin/submissions', include_in_schema=False)
def admin_list(state: Literal['all', 'published', 'private', 'held'] = 'all', q: str = Query('', max_length=80),
               limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0, le=100000),
               authorization: str | None = Header(None)):
    return one('SELECT ovb_admin_list(%s,%s,%s,%s,%s)', (admin_token(authorization), state, q, limit, offset))[0]


@app.get('/api/v1/admin/submissions/{sid}', include_in_schema=False)
def admin_get(sid: str, authorization: str | None = Header(None)):
    return one('SELECT ovb_admin_get(%s,%s)', (admin_token(authorization), admin_id(sid)))[0]


@app.post('/api/v1/admin/submissions/{sid}/takedown', include_in_schema=False)
def admin_takedown(sid: str, body: Takedown, authorization: str | None = Header(None)):
    one('SELECT ovb_admin_takedown(%s,%s,%s)', (admin_token(authorization), admin_id(sid), body.hold))
    return {'published': False, 'held': body.hold}


@app.post('/api/v1/admin/submissions/{sid}/release', include_in_schema=False)
def admin_release(sid: str, authorization: str | None = Header(None)):
    one('SELECT ovb_admin_release(%s,%s)', (admin_token(authorization), admin_id(sid)))
    return {'held': False}


@app.delete('/api/v1/admin/submissions/{sid}', include_in_schema=False)
def admin_delete(sid: str, authorization: str | None = Header(None)):
    one('SELECT ovb_admin_delete(%s,%s)', (admin_token(authorization), admin_id(sid)))
    return {'deleted': True}


class Mine(BaseModel):
    mine: bool


@app.post('/api/v1/admin/submissions/{sid}/mine', include_in_schema=False)
def admin_mine(sid: str, body: Mine, authorization: str | None = Header(None)):
    one('SELECT ovb_admin_set_mine(%s,%s,%s)', (admin_token(authorization), admin_id(sid), body.mine))
    return {'mine': body.mine}


@app.post('/api/v1/admin/submissions/{sid}/publish', include_in_schema=False)
def admin_publish(sid: str, authorization: str | None = Header(None)):
    """Only for results the operator marked as their own: publication still needs the owner's consent."""
    token, uid = admin_token(authorization), admin_id(sid)
    with db() as conn:
        stored = conn.execute('SELECT ovb_admin_get(%s,%s)', (token, uid)).fetchone()[0]
        if not stored['mine']:
            raise HTTPException(404, 'Not found')
        view = public_view(parse_result(stored['result']))
        if not view['metrics']:
            raise HTTPException(422, 'Result has no publishable measurements')
        pid = conn.execute('SELECT ovb_admin_publish(%s,%s,%s::jsonb,%s)', (token, uid, json.dumps(view), 'v1')).fetchone()[0]
    return {'published': True, 'public_id': str(pid), 'page': f'/#/r/{pid}'}


@app.get('/api/v1/series')
def series(authorization: str | None = Header(None)):
    """The private results of one client-held series secret, for the long-term chart."""
    token = authorization[7:].strip() if authorization and authorization.startswith('Bearer ') else ''
    if not token:
        raise HTTPException(404, 'Not found')
    return one('SELECT ovb_series(%s)', (digest(token),))[0]


@app.get('/api/v1/admin/audit', include_in_schema=False)
def admin_audit(limit: int = Query(100, ge=1, le=500), authorization: str | None = Header(None)):
    return one('SELECT ovb_admin_audit(%s,%s)', (admin_token(authorization), limit))[0]


@app.get('/api/v1/admin/emails', include_in_schema=False)
def admin_emails(limit: int = Query(100, ge=1, le=500), authorization: str | None = Header(None)):
    return one('SELECT ovb_admin_emails(%s,%s)', (admin_token(authorization), limit))[0]


@app.post('/api/v1/submissions/{sid}/email', status_code=202)
def email(sid: str, body: EmailRequest, authorization: str | None = Header(None)):
    if not mail.enabled():
        raise HTTPException(501, 'E-mail is not enabled on this server')
    cap = capability(sid, authorization)
    address = body.recipient.strip()
    with db() as conn:
        conn.execute('SELECT ovb_get_status(%s,%s)', cap)  # ownership before anything else
        if not body.email_consent:
            raise HTTPException(400, 'Explicit email consent required')
        if not mail.ADDRESS.fullmatch(address):
            raise HTTPException(422, 'Invalid email')
        rhash = mail.recipient_hash(address)
        conn.execute('SELECT ovb_request_email(%s,%s,%s,%s,%s,%s,%s)',
                     (*cap, uuid.uuid4(), mail.encrypt(address, rhash), rhash, body.policy_version,
                      int(os.getenv('EMAIL_DAILY_CAP', '200'))))
    return {'status': 'verification_pending',
            'note': 'If this address can receive mail from this service, a confirmation message will be sent.'}


@app.post('/api/v1/submissions/{sid}/email/withdraw')
def email_withdraw(sid: str, authorization: str | None = Header(None)):
    one('SELECT ovb_withdraw_email(%s,%s,%s)', (*capability(sid, authorization), 'v1'))
    return {'email_consent': False}


def link_subject(purpose, token):
    try:
        subject = mail.check(purpose, token)
    except (KeyError, ValueError):
        raise HTTPException(501, 'E-mail is not configured on this server')
    if not subject:
        raise HTTPException(404, 'Not found')
    return subject


@app.post('/api/v1/email/verify')
def email_verify(body: LinkToken):
    if not mail.enabled():
        raise HTTPException(501, 'E-mail is not enabled on this server')
    if not one('SELECT ovb_verify_email(%s)', (uuid.UUID(link_subject('verify', body.token)),))[0]:
        raise HTTPException(410, 'Link expired, already used, or consent withdrawn')
    return {'status': 'queued'}


@app.post('/api/v1/email/unsubscribe')
def email_unsubscribe(body: LinkToken):
    one('SELECT ovb_suppress(%s,%s)', (link_subject('unsubscribe', body.token), 'unsubscribe'))
    return {'status': 'unsubscribed'}


@app.post('/api/v1/webhooks/postal')
async def postal_webhook(request: Request, x_postal_signature_256: str | None = Header(None)):
    configured = os.getenv('POSTAL_WEBHOOK_PUBLIC_KEY')
    if not configured:
        raise HTTPException(501, 'Webhooks are not configured')
    body = await request.body()
    try:
        key = serialization.load_der_public_key(base64.b64decode(configured))
        key.verify(base64.b64decode(x_postal_signature_256 or '', validate=True), body, padding.PKCS1v15(), hashes.SHA256())
    except (InvalidSignature, ValueError):
        raise HTTPException(401, 'Invalid signature')
    try:
        event = json.loads(body)
        if abs(time.time() - float(event['timestamp'])) > 86400:
            raise HTTPException(401, 'Stale event')
        kind = {'MessageSent': 'delivered', 'MessageDeliveryFailed': 'failed', 'MessageBounced': 'bounced'}.get(event['event'])
        if not kind:
            return {'status': 'ignored'}
        payload = event['payload']
        message = payload['original_message' if kind == 'bounced' else 'message']
        delivery = uuid.UUID(str(message['tag']))
    except (KeyError, TypeError, ValueError):
        return {'status': 'ignored'}
    await run_in_threadpool(one, 'SELECT ovb_delivery_event(%s,%s)', (delivery, kind))
    return {'status': 'ok'}


# ---- Public, anonymous, read-only -------------------------------------------------------------

# Annotated, because a shared Query() instance keeps the first parameter name it is bound to.
ProfileName = Annotated[str | None, Query(pattern=f'^({"|".join(PROFILE_NAMES)})$')]
Name = Annotated[str | None, Query(max_length=40)]
FILTERS = ("(%s::text IS NULL OR sanitized_data->>'profile'=%s::text) AND "
           "(%s::text IS NULL OR lower(sanitized_data->>'provider')=lower(%s::text)) AND "
           "(%s::text IS NULL OR lower(sanitized_data->>'region')=lower(%s::text)) AND "
           "(%s::int IS NULL OR (sanitized_data->'system'->>'vcpu_count')::numeric=%s::int) AND "
           "(%s::int IS NULL OR (sanitized_data->'system'->>'ram_gib')::numeric>=%s::int) AND "
           "(%s::int IS NULL OR (sanitized_data->'system'->>'ram_gib')::numeric<=%s::int)")
ANY_SIZE = (None, None, None)


def size_filter(vcpu: int | None = Query(None, ge=1, le=4096), ram_min: int | None = Query(None, ge=0, le=1048576),
                ram_max: int | None = Query(None, ge=0, le=1048576)):
    return vcpu, ram_min, ram_max


Size = Annotated[tuple, Depends(size_filter)]


def filter_params(profile, provider, region, size=ANY_SIZE):
    if '\x00' in f'{provider}{region}':
        raise HTTPException(422, 'Invalid filter')
    return (profile, profile, provider, provider, region, region, *(v for value in size for v in (value, value)))


def entry(row):
    return {'id': str(row[0]), 'result': row[1], 'published_at': row[2].isoformat()}


def listing(limit, offset, profile=None, provider=None, region=None, size=ANY_SIZE):
    return [entry(r) for r in many(
        f'SELECT id,sanitized_data,published_at FROM public_results WHERE {FILTERS} ORDER BY published_at DESC,id LIMIT %s OFFSET %s',
        (*filter_params(profile, provider, region, size), limit, offset))]


def ranked_metric(metric):
    name, _, key = metric.partition('.')
    spec = METRICS.get(name)
    if not spec or not spec['ranked'] or key not in spec['values']:
        raise HTTPException(422, 'Unknown metric; see /api/v1/methodology')
    return name, key, spec


def measured(metric, profile, provider, region, size=ANY_SIZE, across=False):
    """SQL for rows comparable on one metric: same method version, and same profile unless the test ignores it."""
    name, key, spec = ranked_metric(metric)
    if spec['any_profile'] or across:
        profile = None
    elif profile is None:
        raise HTTPException(422, 'Ranking requires a profile')
    sql = ("SELECT id,sanitized_data,published_at,machine,uploaded_at,(sanitized_data->'metrics'->%s::text->'values'->>%s::text)::float8 AS value "
           f"FROM public_results WHERE sanitized_data->'metrics'->%s::text->>'method'=%s::text AND {FILTERS} "
           "AND sanitized_data->'metrics'->%s::text->'values'->>%s::text IS NOT NULL")
    params = (name, key, name, spec['method'], *filter_params(profile, provider, region, size), name, key)
    return sql, params, spec, spec['values'][key]


@app.get('/api/v1/methodology')
def methodology():
    return {'scoring': {'version': 2, 'composite_score': None,
                        'ranking': 'One metric at a time, within one method version and one profile, by the median of repeated samples. '
                                   'A machine uploaded with --track-server is ranked once, by its newest published upload. '
                                   'Public-server network tests are identical in every profile and rank together.',
                        'verification': 'All results are self-reported and unverified.'},
            'profiles': PROFILE_NAMES, 'metrics': METRICS}


@app.get('/api/v1/public')
def public_list(size: Size, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=100000),
                profile: ProfileName = None, provider: Name = None, region: Name = None):
    return listing(limit, offset, profile, provider, region, size)


@app.get('/api/v1/public/{pid}')
def public_result(pid: str):
    try:
        ident = uuid.UUID(pid)
    except ValueError:
        raise HTTPException(404, 'Not found')
    row = one('SELECT sanitized_data FROM public_results WHERE id=%s', (ident,))
    if not row:
        raise HTTPException(404, 'Not found')
    return row[0]


@app.get('/api/v1/leaderboard')
def leaderboard(size: Size, limit: int = Query(20, ge=1, le=100), metric: str | None = Query(None, max_length=80),
                profile: ProfileName = None, provider: Name = None, region: Name = None, across_profiles: bool = False,
                per_price: str | None = Query(None, pattern='^[A-Z]{3}$')):
    if metric is None:
        if per_price:
            raise HTTPException(422, 'Ranking per price needs a metric')
        return listing(limit, 0, profile, provider, region, size)
    sql, params, spec, direction = measured(metric, None if across_profiles else profile, provider, region, size, across_profiles)
    profile = None if spec['any_profile'] or across_profiles else profile
    # One row per machine first (the newest upload), then rank: a weekly schedule is one server, not fifty.
    latest = f'SELECT DISTINCT ON (machine) * FROM ({sql}) m ORDER BY machine,uploaded_at DESC,published_at DESC,id'
    score, priced = 'value', ''
    if per_price:
        if direction != 'higher':
            raise HTTPException(422, 'Ranking per price needs a value where higher is better')
        score, priced = "value/(sanitized_data->>'price_month')::float8", "WHERE sanitized_data->>'currency'=%s"
        params = (*params, per_price)
    order = 'DESC' if direction == 'higher' else 'ASC'
    rows = many(f'SELECT id,sanitized_data,published_at,value,{score} AS score FROM ({latest}) l {priced} '
                f'ORDER BY score {order},published_at,id LIMIT %s', (*params, limit))
    return {'metric': metric, 'profile': profile, 'method': spec['method'], 'better': direction, 'per_price': per_price,
            'verification': 'self_reported',
            'entries': [{'rank': i, 'value': r[3], **({'per_price': r[4]} if per_price else {}), **entry(r)}
                        for i, r in enumerate(rows, 1)]}


@app.get('/api/v1/history')
def history(size: Size, metric: str = Query(max_length=80), profile: ProfileName = None,
            provider: Name = None, region: Name = None):
    sql, params, spec, direction = measured(metric, profile, provider, region, size)
    profile = None if spec['any_profile'] else profile
    rows = many("SELECT date_trunc('week',published_at AT TIME ZONE 'UTC')::date AS week,count(*),"
                'percentile_cont(0.5) WITHIN GROUP (ORDER BY value),min(value),max(value) '
                f'FROM ({sql}) m GROUP BY week ORDER BY week DESC LIMIT 104', params)
    return {'metric': metric, 'profile': profile, 'method': spec['method'], 'better': direction,
            'bucket': 'week of publication (UTC)',
            'points': [{'week': r[0].isoformat(), 'count': r[1], 'median': r[2], 'min': r[3], 'max': r[4]} for r in reversed(rows)]}


@app.get('/api/v1/compare')
def compare(id: list[uuid.UUID] = Query(min_length=2, max_length=4)):
    rows = {r[0]: r for r in many('SELECT id,sanitized_data,published_at FROM public_results WHERE id=ANY(%s)', (id,))}
    if any(i not in rows for i in id):
        raise HTTPException(404, 'Not found')
    return [entry(rows[i]) for i in id]


def csv_cell(value):
    text = '' if value is None else str(value)
    return "'" + text if text[:1] in ('=', '+', '-', '@') else text  # spreadsheet formula injection


@app.get('/api/v1/export.csv')
def export(size: Size, limit: int = Query(500, ge=1, le=1000), offset: int = Query(0, ge=0, le=100000),
           profile: ProfileName = None, provider: Name = None, region: Name = None):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['id', 'published_at', 'profile', 'provider', 'region', 'plan', 'price_month', 'currency', 'architecture', 'os', 'cpu_model', 'vcpu_count',
                     'ram_gib', 'network_asn', 'network_name', 'metric', 'method', 'value_key', 'value'])
    for item in listing(limit, offset, profile, provider, region, size):
        r, s = item['result'], item['result'].get('system', {})
        head = [item['id'], item['published_at'], r.get('profile'), r.get('provider'), r.get('region'), r.get('plan'),
                r.get('price_month'), r.get('currency'), s.get('architecture'),
                s.get('os'), s.get('cpu_model'), s.get('vcpu_count'), s.get('ram_gib'), s.get('network_asn'), s.get('network_name')]
        for name, m in sorted(r.get('metrics', {}).items()):
            for key, value in sorted(m['values'].items()):
                writer.writerow([csv_cell(v) for v in (*head, name, m['method'], key)] + [value])
    return Response(out.getvalue(), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="ovb-results.csv"'})


def _index_page():
    """Fingerprint the script and stylesheet addresses: a CDN may tell browsers to cache them for hours whatever we send."""
    page = (WEB / 'index.html').read_text()
    for name in ('app.js', 'style.css'):
        digest = hashlib.sha256((WEB / name).read_bytes()).hexdigest()[:12]
        page = page.replace(f'"/static/{name}"', f'"/static/{name}?v={digest}"')
    return page


INDEX = _index_page()


@app.get('/', include_in_schema=False)
def index():
    return HTMLResponse(INDEX)


app.mount('/static', StaticFiles(directory=WEB), name='static')
