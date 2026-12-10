"""Real PostgreSQL tests through the least-privilege roles. Run with scripts/test.sh.

Requires a DISPOSABLE cluster (roles are cluster-wide): OVB_TEST_DISPOSABLE_PG=1 plus PGHOST/PGUSER of a superuser.
"""
import base64, csv, hashlib, io, json, os, pathlib, re, socket, subprocess, sys, tempfile, time, unittest, uuid, urllib.request
from unittest import mock

import psycopg
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from api import mail, postal, worker
from api.app import app
from tests.sample import result
from tests.test_postal import ENV

ROOT = pathlib.Path(__file__).resolve().parents[1]
ENABLED = os.getenv('OVB_TEST_DISPOSABLE_PG') == '1'
secrets_token = lambda: base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip('=')


def psql(database, *args, text=None):
    return subprocess.run(['psql', '-X', '-q', '-v', 'ON_ERROR_STOP=1', '-d', database, *args], input=text,
                          capture_output=True, text=True, check=True).stdout


def migrate(database):
    subprocess.run(['sh', str(ROOT / 'scripts' / 'init-db.sh')], check=True, capture_output=True,
                   env={**os.environ, 'PSQL': f'psql -d {database}'})


def url(database, role):
    return psycopg.conninfo.make_conninfo(dbname=database, user=role)


@unittest.skipUnless(ENABLED, 'set OVB_TEST_DISPOSABLE_PG=1 (see scripts/test.sh)')
class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.name = 'ovb_test_' + uuid.uuid4().hex[:8]
        psql('postgres', '-c', f'CREATE DATABASE {cls.name}')
        migrate(cls.name)
        psql(cls.name, '-c', 'ALTER ROLE ovb_api LOGIN; ALTER ROLE ovb_worker LOGIN')
        cls.env = mock.patch.dict(os.environ, {**ENV, 'DATABASE_URL': url(cls.name, 'ovb_api'), 'EMAIL_ENABLED': '0'})
        cls.env.start()
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        psql('postgres', '-c', f'DROP DATABASE {cls.name} WITH (FORCE)')

    def setUp(self):
        self.sql('TRUNCATE benchmark_runs, email_suppressions, email_rate_events, audit_events, admin_credentials CASCADE')

    # helpers -----------------------------------------------------------------------------------
    def sql(self, statement, params=()):
        with psycopg.connect(url(self.name, os.getenv('PGUSER')), autocommit=True) as conn:
            cursor = conn.execute(statement, params or None)
            return cursor.fetchall() if cursor.description else None

    def count(self, table):
        return self.sql(f'SELECT count(*) FROM {table}')[0][0]

    def upload(self, data=None, **extra):
        reply = self.client.post('/api/v1/submissions', json={'result': data or result(), 'upload_consent': True,
                                                             'policy_version': 'v1', **extra})
        self.assertEqual(reply.status_code, 201, reply.text)
        body = reply.json()
        return body['id'], {'Authorization': 'Bearer ' + body['management_token']}

    def publish(self, sid, auth):
        reply = self.client.post(f'/api/v1/submissions/{sid}/publish', headers=auth, json={'publish_consent': True, 'policy_version': 'v1'})
        self.assertEqual(reply.status_code, 200, reply.text)
        return reply.json()['public_id']

    # authorization, privacy, deletion ----------------------------------------------------------
    def test_ready(self):
        self.assertEqual(self.client.get('/readyz').status_code, 200)

    def test_private_by_default_and_uniform_denial(self):
        sid, auth = self.upload()
        other, other_auth = self.upload()
        self.assertEqual(self.client.get(f'/api/v1/submissions/{sid}', headers=auth).json()['provider'], 'ExampleHost')
        missing = str(uuid.uuid4())
        replies = [self.client.get(f'/api/v1/submissions/{sid}'), self.client.get(f'/api/v1/submissions/{sid}', headers=other_auth),
                   self.client.get(f'/api/v1/submissions/{missing}', headers=auth), self.client.get('/api/v1/submissions/zzz', headers=auth),
                   self.client.get(f'/api/v1/submissions/{sid}', headers={'Authorization': auth['Authorization'][7:]})]
        self.assertEqual({(r.status_code, r.text) for r in replies}, {(404, '{"detail":"Not found"}')})
        for method, suffix, body in (('delete', '', None), ('post', '/unpublish', None), ('post', '/email/withdraw', None),
                                     ('post', '/publish', {'publish_consent': True, 'policy_version': 'v1'})):
            reply = self.client.request(method, f'/api/v1/submissions/{sid}{suffix}', headers=other_auth, json=body)
            self.assertEqual(reply.status_code, 404, suffix)
        self.assertEqual(self.client.get('/api/v1/public').json(), [])
        self.assertEqual(self.count('submissions'), 2)

    def test_publication_lifecycle(self):
        sid, auth = self.upload()
        refused = self.client.post(f'/api/v1/submissions/{sid}/publish', headers=auth, json={'publish_consent': False, 'policy_version': 'v1'})
        self.assertEqual(refused.status_code, 400)
        pid = self.publish(sid, auth)
        self.assertNotEqual(pid, sid)
        public = self.client.get(f'/api/v1/public/{pid}')
        self.assertEqual(public.status_code, 200)
        self.assertNotIn('SECRET', public.text)
        self.assertNotIn(sid, self.client.get('/api/v1/leaderboard').text)
        self.assertEqual(self.client.get(f'/api/v1/public/{sid}').status_code, 404)
        self.client.post(f'/api/v1/submissions/{sid}/unpublish', headers=auth)
        self.assertEqual(self.client.get(f'/api/v1/public/{pid}').status_code, 404)
        self.assertEqual(self.sql('SELECT sanitized_data FROM publications')[0][0], {})
        self.assertEqual(self.publish(sid, auth), pid)

    def test_view_requires_latest_consent(self):
        sid, auth = self.upload()
        pid = self.publish(sid, auth)
        self.sql("INSERT INTO consents(submission_id,purpose,decision,policy_version) VALUES(%s,'publication',false,'v1')", (sid,))
        self.assertEqual(self.client.get(f'/api/v1/public/{pid}').status_code, 404)

    def test_delete_removes_every_trace_of_the_result(self):
        sid, auth = self.upload()
        pid = self.publish(sid, auth)
        self.assertEqual(self.client.delete(f'/api/v1/submissions/{sid}', headers=auth).status_code, 200)
        for table in ('benchmark_runs', 'submissions', 'consents', 'publications', 'email_deliveries'):
            self.assertEqual(self.count(table), 0, table)
        self.assertEqual(self.client.get(f'/api/v1/public/{pid}').status_code, 404)
        self.assertEqual(self.sql("SELECT count(*) FROM audit_events WHERE action='delete'")[0][0], 1)

    def test_upload_retry_is_idempotent(self):
        token = 'a' * 43
        first, _ = self.upload(management_token=token)
        self.assertEqual(self.upload(management_token=token)[0], first)
        clash = self.client.post('/api/v1/submissions', json={'result': result(5), 'upload_consent': True, 'policy_version': 'v1', 'management_token': token})
        self.assertEqual(clash.status_code, 409)
        self.assertEqual(self.count('benchmark_runs'), 1)

    # validation --------------------------------------------------------------------------------
    def rejected(self, mutate):
        data = result()
        mutate(data)
        raw = json.dumps({'result': data, 'upload_consent': True, 'policy_version': 'v1'})
        return self.client.post('/api/v1/submissions', content=raw, headers={'Content-Type': 'application/json'})

    def test_invalid_results_are_422_and_store_nothing(self):
        cases = {
            'unknown field': lambda d: d.update(extra=1),
            'unknown metric': lambda d: d['metrics'].update(evil={'status': 'ok'}),
            'unknown value': lambda d: d['metrics']['cpu_openssl_aes256gcm']['values'].update(x=1),
            'wrong method': lambda d: d['metrics']['cpu_openssl_aes256gcm'].update(method='mine-v9'),
            'negative': lambda d: d['metrics']['cpu_openssl_aes256gcm']['values'].update(bytes_per_second=-1),
            'nan': lambda d: d['metrics']['yabs']['data'].update(x=float('nan')),
            'infinity': lambda d: d.update(duration_seconds=float('inf')),
            'markup': lambda d: d.update(provider='<script>'),
            'nul': lambda d: d['metrics']['yabs']['data'].update(x='\x00'),
            'surrogate': lambda d: d['metrics']['yabs']['data'].update(x='\ud800'),
            'data elsewhere': lambda d: d['metrics']['network_dns'].update(data={'a': 1}),
            'deep data': lambda d: d['metrics']['yabs'].update(data=json.loads('{"a":' * 400 + '1' + '}' * 400)),
            'old schema': lambda d: d.update(schema_version='0.2.0'),
        }
        for label, mutate in cases.items():
            with self.subTest(label):
                self.assertEqual(self.rejected(mutate).status_code, 422)
        self.assertEqual(self.count('benchmark_runs'), 0)

    def test_hostile_bodies(self):
        headers = {'Content-Type': 'application/json'}
        chunks = (b'x' * 65536 for _ in range(8))  # chunked: no Content-Length to trust
        self.assertEqual(self.client.post('/api/v1/submissions', content=chunks, headers=headers).status_code, 413)
        deep = b'{"result":' + b'[' * 100000 + b']' * 100000 + b'}'
        self.assertIn(self.client.post('/api/v1/submissions', content=deep, headers=headers).status_code, (400, 422))
        reply = self.client.post('/api/v1/submissions', content=b'{"result":1,"upload_consent":"SECRETVALUE"}', headers=headers)
        self.assertEqual(reply.status_code, 422)
        self.assertNotIn('SECRETVALUE', reply.text)

    # database roles ----------------------------------------------------------------------------
    def test_roles_are_least_privilege(self):
        denied = {
            'ovb_api': ['SELECT * FROM submissions', 'SELECT * FROM benchmark_runs', 'DELETE FROM publications',
                        'SELECT * FROM email_deliveries', 'SELECT * FROM ovb_claim_email()', 'SELECT ovb_purge()',
                        "SELECT ovb_auth(gen_random_uuid(),'x')", 'CREATE TABLE x(y int)', 'CREATE TEMP TABLE x(y int)',
                        'SELECT * FROM admin_credentials', "SELECT ovb_admin_set_token(repeat('a',64))", "SELECT ovb_admin_check('x')"],
            'ovb_worker': ['SELECT * FROM email_deliveries', "SELECT ovb_delete(gen_random_uuid(),'x')",
                           "SELECT ovb_create_submission('x','{}','v1')", 'SELECT * FROM public_results'],
        }
        for role, statements in denied.items():
            for statement in statements:
                with self.subTest(f'{role}: {statement}'), psycopg.connect(url(self.name, role)) as conn:
                    self.assertRaises(psycopg.errors.InsufficientPrivilege, conn.execute, statement)
        unsafe = self.sql("SELECT proname FROM pg_proc WHERE proname LIKE 'ovb\\_%' AND (NOT prosecdef OR proconfig IS NULL "
                          "OR has_function_privilege('public', oid, 'execute') OR pg_get_userbyid(proowner)<>'ovb_owner')")
        self.assertEqual(unsafe, [])

    # operator administration -------------------------------------------------------------------
    def admin_login(self, token='operator-secret-token'):
        self.sql('SELECT ovb_admin_set_token(%s)', (hashlib.sha256(token.encode()).hexdigest(),))
        return {'Authorization': 'Bearer ' + token}

    def test_admin_is_off_until_a_token_is_stored_and_wrong_tokens_look_like_nothing(self):
        paths = ['/api/v1/admin/overview', '/api/v1/admin/submissions', '/api/v1/admin/audit', '/api/v1/admin/emails',
                 f'/api/v1/admin/submissions/{uuid.uuid4()}']
        sid, _ = self.upload()
        for token in (None, 'anything', 'operator-secret-token'):
            for path in paths + [f'/api/v1/admin/submissions/{sid}']:
                headers = {'Authorization': f'Bearer {token}'} if token else {}
                self.assertEqual(self.client.get(path, headers=headers).status_code, 404, (token, path))
        self.assertEqual(self.client.delete(f'/api/v1/admin/submissions/{sid}', headers={'Authorization': 'Bearer operator-secret-token'}).status_code, 404)
        self.assertEqual(self.count('submissions'), 1)
        admin = self.admin_login()
        self.assertEqual(self.client.get('/api/v1/admin/overview', headers={'Authorization': 'Bearer wrong'}).status_code, 404)
        self.assertEqual(self.client.get('/api/v1/admin/overview', headers=admin).status_code, 200)
        self.assertNotIn('/api/v1/admin', json.dumps(self.client.get('/openapi.json').json()) if app.openapi_url else '')

    def test_admin_sees_everything_with_filters_and_never_an_address(self):
        admin = self.admin_login()
        private, private_auth = self.upload(result(provider='PrivateCo'))
        shown, shown_auth = self.upload(result(provider='ShownCo'))
        self.publish(shown, shown_auth)
        self.client.post(f'/api/v1/submissions/{shown}/email', headers=shown_auth, json={'recipient': 'owner@example.com', 'email_consent': True, 'policy_version': 'v1'})
        listing = lambda **q: self.client.get('/api/v1/admin/submissions', headers=admin, params=q).json()
        everything = listing()
        self.assertEqual((everything['total'], {i['provider'] for i in everything['items']}), (2, {'PrivateCo', 'ShownCo'}))
        self.assertEqual([i['provider'] for i in listing(state='private')['items']], ['PrivateCo'])
        self.assertEqual([i['provider'] for i in listing(state='published')['items']], ['ShownCo'])
        self.assertEqual(listing(q='shown')['total'], 1)
        self.assertEqual(listing(q='%')['total'], 0)  # a search is text, not a pattern
        self.assertEqual(len(listing(limit=1)['items']), 1)
        self.assertEqual(self.client.get('/api/v1/admin/submissions', headers=admin, params={'state': 'bogus'}).status_code, 422)
        detail = self.client.get(f'/api/v1/admin/submissions/{private}', headers=admin).json()
        self.assertEqual((detail['result']['provider'], detail['visibility'], detail['held']), ('PrivateCo', 'private', False))
        self.assertEqual([c['purpose'] for c in detail['consents']], ['upload'])
        mail_detail = self.client.get(f'/api/v1/admin/submissions/{shown}', headers=admin).text
        self.assertNotIn('owner@example.com', mail_detail)
        self.assertNotIn('recipient', self.client.get('/api/v1/admin/emails', headers=admin).text.replace('recipient_', ''))
        self.assertIn('admin_view', [e['action'] for e in self.client.get('/api/v1/admin/audit', headers=admin).json()])
        overview = self.client.get('/api/v1/admin/overview', headers=admin).json()
        self.assertEqual((overview['submissions'], overview['published'], overview['held']), (2, 1, 0))

    def test_takedown_hides_the_result_and_a_hold_stops_the_owner_publishing_again(self):
        admin = self.admin_login()
        sid, auth = self.upload()
        public = self.publish(sid, auth)
        self.assertEqual(self.client.get(f'/api/v1/public/{public}').status_code, 200)
        self.assertEqual(self.client.post(f'/api/v1/admin/submissions/{sid}/takedown', headers=admin, json={'hold': False}).status_code, 200)
        self.assertEqual(self.client.get(f'/api/v1/public/{public}').status_code, 404)
        self.assertEqual(self.client.get('/api/v1/public').json(), [])
        self.publish(sid, auth)  # no hold: the owner may publish again
        self.client.post(f'/api/v1/admin/submissions/{sid}/takedown', headers=admin, json={'hold': True})
        blocked = self.client.post(f'/api/v1/submissions/{sid}/publish', headers=auth, json={'publish_consent': True, 'policy_version': 'v1'})
        self.assertEqual(blocked.status_code, 403, blocked.text)
        self.assertEqual(self.client.get('/api/v1/admin/submissions', headers=admin, params={'state': 'held'}).json()['total'], 1)
        events = self.client.get(f'/api/v1/admin/submissions/{sid}', headers=admin).json()
        self.assertIn({'actor': 'operator'}, [c['evidence'] for c in events['consents']])
        self.assertEqual(self.client.post(f'/api/v1/admin/submissions/{sid}/release', headers=admin).status_code, 200)
        self.publish(sid, auth)
        self.assertEqual(self.client.post(f'/api/v1/admin/submissions/{uuid.uuid4()}/takedown', headers=admin, json={}).status_code, 404)

    def test_admin_delete_removes_every_trace_and_is_audited(self):
        admin = self.admin_login()
        sid, auth = self.upload()
        self.publish(sid, auth)
        self.assertEqual(self.client.delete(f'/api/v1/admin/submissions/{sid}', headers=admin).json(), {'deleted': True})
        self.assertEqual([self.count(t) for t in ('submissions', 'benchmark_runs', 'publications', 'consents')], [0, 0, 0, 0])
        self.assertEqual(self.client.get(f'/api/v1/submissions/{sid}', headers=auth).status_code, 404)
        self.assertEqual(self.client.delete(f'/api/v1/admin/submissions/{sid}', headers=admin).status_code, 404)
        self.assertIn('admin_delete', [e['action'] for e in self.client.get('/api/v1/admin/audit', headers=admin).json()])

    def test_rotating_the_token_locks_out_the_old_one(self):
        old = self.admin_login('old-operator-token')
        self.assertEqual(self.client.get('/api/v1/admin/overview', headers=old).status_code, 200)
        new = self.admin_login('new-operator-token')
        self.assertEqual(self.client.get('/api/v1/admin/overview', headers=old).status_code, 404)
        self.assertEqual(self.client.get('/api/v1/admin/overview', headers=new).status_code, 200)

    def test_series_groups_one_machines_uploads_privately(self):
        secret = secrets_token()
        other = secrets_token()
        for series in (secret, secret, other, None):
            reply = self.client.post('/api/v1/submissions', json={'result': result(), 'upload_consent': True, 'policy_version': 'v1', **({'series_token': series} if series else {})})
            self.assertEqual(reply.status_code, 201, reply.text)
        mine = self.client.get('/api/v1/series', headers={'Authorization': 'Bearer ' + secret})
        self.assertEqual(mine.status_code, 200)
        self.assertEqual(len(mine.json()), 2)
        self.assertTrue(all(i['visibility'] == 'private' and i['metrics']['cpu_openssl_aes256gcm']['values']['bytes_per_second'] == 100.0 for i in mine.json()))
        self.assertNotIn('management', mine.text)
        for headers in ({}, {'Authorization': 'Bearer ' + secrets_token()}, {'Authorization': 'Bearer x'}):
            self.assertEqual(self.client.get('/api/v1/series', headers=headers).status_code, 404)
        self.assertEqual(self.client.post('/api/v1/submissions', json={'result': result(), 'upload_consent': True, 'series_token': 'short'}).status_code, 422)
        self.assertEqual(self.sql("SELECT count(*) FROM submissions WHERE series_hash = %s", (secret,))[0][0], 0)  # only the hash is stored
        self.assertEqual(self.client.get('/api/v1/series', headers={'Authorization': 'Bearer ' + secret}).headers['cache-control'], 'no-store')

    def test_a_chart_secret_manages_only_the_results_in_its_own_chart(self):
        secret, other = secrets_token(), secrets_token()
        ids = {}
        for label, series in (('mine', secret), ('theirs', other), ('none', None)):
            reply = self.client.post('/api/v1/submissions', json={'result': result(), 'upload_consent': True, 'policy_version': 'v1',
                                                                  **({'series_token': series} if series else {})})
            ids[label] = reply.json()['id']
        owner = {'Authorization': 'Bearer ' + secret}
        self.assertEqual(self.client.get(f"/api/v1/submissions/{ids['mine']}/status", headers=owner).status_code, 200)
        self.assertEqual(self.client.get(f"/api/v1/submissions/{ids['mine']}", headers=owner).json()['provider'], 'ExampleHost')
        for label in ('theirs', 'none'):  # another chart's result, and one that is in no chart
            self.assertEqual(self.client.get(f'/api/v1/submissions/{ids[label]}/status', headers=owner).status_code, 404, label)
            self.assertEqual(self.client.delete(f'/api/v1/submissions/{ids[label]}', headers=owner).status_code, 404, label)
        body = {'publish_consent': True, 'policy_version': 'v1'}
        self.assertEqual(self.client.post(f"/api/v1/submissions/{ids['theirs']}/publish", headers=owner, json=body).status_code, 404)
        self.assertEqual(self.client.post(f"/api/v1/submissions/{ids['mine']}/publish", headers=owner, json=body).status_code, 200)
        self.assertEqual(self.sql("SELECT count(*) FROM public_results")[0][0], 1)
        self.assertEqual(self.client.delete(f"/api/v1/submissions/{ids['mine']}", headers=owner).status_code, 200)
        self.assertEqual(self.sql("SELECT count(*) FROM submissions")[0][0], 2)
        self.assertEqual(self.sql("SELECT count(*) FROM public_results")[0][0], 0)

    def test_old_three_argument_upload_call_still_works_during_a_deploy(self):
        with psycopg.connect(url(self.name, 'ovb_api')) as conn:
            sid = conn.execute("SELECT ovb_create_submission(%s,%s::jsonb,'v1')", (hashlib.sha256(b'old-api').hexdigest(), json.dumps(result()))).fetchone()[0]
        self.assertEqual(self.sql('SELECT series_hash FROM submissions WHERE id=%s', (sid,))[0][0], None)

    def test_operator_publishes_only_results_marked_as_theirs(self):
        admin = self.admin_login()
        sid, auth = self.upload()
        publish = lambda: self.client.post(f'/api/v1/admin/submissions/{sid}/publish', headers=admin)
        self.assertEqual(publish().status_code, 404)  # somebody else's result: consent is theirs
        self.assertEqual(self.client.get('/api/v1/public').json(), [])
        self.assertEqual(self.client.post(f'/api/v1/admin/submissions/{sid}/mine', headers=admin, json={'mine': True}).status_code, 200)
        reply = publish()
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(self.client.get(f'/api/v1/public/{reply.json()["public_id"]}').status_code, 200)
        detail = self.client.get(f'/api/v1/admin/submissions/{sid}', headers=admin).json()
        self.assertEqual((detail['mine'], detail['visibility']), (True, 'public'))
        self.assertIn('operator-owner', [c['evidence'].get('actor') for c in detail['consents']])
        self.client.post(f'/api/v1/admin/submissions/{sid}/takedown', headers=admin, json={'hold': True})
        self.assertEqual(publish().status_code, 403)  # a hold still applies
        self.assertEqual(self.client.get('/api/v1/admin/submissions', headers=admin).json()['items'][0]['mine'], True)

    # public queries ----------------------------------------------------------------------------
    def test_commas_in_provider_and_region_survive_filters_and_csv(self):
        data = result(100, 'quick', 'Hetzner, Inc')
        data['region'] = 'Dallas, TX'
        self.publish(*self.upload(data))
        rows = list(csv.reader(io.StringIO(self.client.get('/api/v1/export.csv').text)))
        header = rows[0]
        self.assertEqual([(r[header.index('provider')], r[header.index('region')]) for r in rows[1:]], [('Hetzner, Inc', 'Dallas, TX')])
        query = '/api/v1/leaderboard?metric=cpu_openssl_aes256gcm.bytes_per_second&profile=quick&provider=hetzner,%20inc&region=Dallas,%20TX'
        self.assertEqual([e['value'] for e in self.client.get(query).json()['entries']], [100])

    def test_leaderboard_history_compare_export(self):
        ids = []
        for value, profile, provider in ((100, 'quick', 'Alpha'), (300, 'quick', '+Beta'), (900, 'standard', 'Alpha')):
            ids.append(self.publish(*self.upload(result(value, profile, provider))))
        query = '/api/v1/leaderboard?metric=cpu_openssl_aes256gcm.bytes_per_second&profile=quick'
        board = self.client.get(query).json()
        every = self.client.get(query.replace('&profile=quick', '&across_profiles=true')).json()  # best across profiles, each row names its own
        self.assertEqual([(e['value'], e['result']['profile']) for e in every['entries']], [(900, 'standard'), (300, 'quick'), (100, 'quick')])
        self.assertIsNone(every['profile'])
        self.assertEqual([e['value'] for e in board['entries']], [300, 100])
        self.assertEqual([e['value'] for e in self.client.get(query + '&provider=alpha').json()['entries']], [100])
        history = self.client.get(query.replace('leaderboard', 'history')).json()
        self.assertEqual((history['points'][0]['count'], history['points'][0]['median']), (2, 200))
        self.assertEqual(len(self.client.get(f'/api/v1/compare?id={ids[0]}&id={ids[2]}').json()), 2)
        self.assertEqual(self.client.get(f'/api/v1/compare?id={ids[0]}&id={uuid.uuid4()}').status_code, 404)
        self.assertIn(",'+Beta,", self.client.get('/api/v1/export.csv').text)
        named = result(100, 'quick', 'Gamma')
        named['system'].update(network_asn=64500, network_name='+Net')
        self.publish(*self.upload(named))
        self.assertIn(",64500,'+Net,", self.client.get('/api/v1/export.csv').text)
        for bad in ('metric=cpu_python_sha256.iterations_per_second&profile=quick', 'metric=nope&profile=quick',
                    'metric=network_tcp_upload_ipv4.bits_per_second&profile=quick',
                    "metric=cpu_zlib.bytes_per_second'--&profile=quick", 'metric=cpu_zlib.bytes_per_second', 'limit=1000'):
            self.assertEqual(self.client.get('/api/v1/leaderboard?' + bad).status_code, 422, bad)

    def ranked(self, extra='', metric='cpu_openssl_aes256gcm.bytes_per_second'):
        reply = self.client.get(f'/api/v1/leaderboard?metric={metric}&profile=quick{extra}')
        self.assertEqual(reply.status_code, 200, reply.text)
        return [e['value'] for e in reply.json()['entries']]

    def test_filters_by_machine_size(self):
        for value, vcpus, gib in ((100, 1, 2), (200, 4, 8), (300, 8, 32)):
            data = result(value)
            data['system'].update(vcpu_count=vcpus, ram_bytes=gib * 2**30)
            self.publish(*self.upload(data))
        self.assertEqual(self.ranked('&vcpu=4'), [200])
        self.assertEqual(self.ranked('&ram_min=8'), [300, 200])
        self.assertEqual(self.ranked('&ram_max=8'), [200, 100])
        self.assertEqual(self.ranked('&vcpu=8&ram_max=8'), [])
        self.assertEqual(len(self.client.get('/api/v1/public?vcpu=1').json()), 1)
        self.assertEqual(len(self.client.get('/api/v1/export.csv?ram_min=32').text.splitlines()), 2)
        history = self.client.get('/api/v1/history?metric=cpu_openssl_aes256gcm.bytes_per_second&profile=quick&vcpu=1')
        self.assertEqual(history.json()['points'][0]['count'], 1)
        for bad in ('vcpu=0', 'vcpu=x', 'ram_min=-1'):
            self.assertEqual(self.client.get('/api/v1/public?' + bad).status_code, 422, bad)

    def test_a_tracked_machine_is_ranked_once_by_its_newest_upload(self):
        series = secrets_token()
        older = self.upload(result(900), series_token=series)
        newer = self.upload(result(500), series_token=series)
        self.publish(*newer)
        self.publish(*older)  # publishing an old lucky run later must not bring it to the top
        self.publish(*self.upload(result(100)))
        self.assertEqual(self.ranked(), [500, 100])
        self.assertEqual(self.ranked('&across_profiles=true'), [500, 100])
        history = self.client.get('/api/v1/history?metric=cpu_openssl_aes256gcm.bytes_per_second&profile=quick').json()
        self.assertEqual(history['points'][0]['count'], 3)  # history describes what was published
        stored = hashlib.sha256(series.encode()).hexdigest()
        with psycopg.connect(url(self.name, 'ovb_api')) as conn:  # the API role must not learn the chart hash
            keys = [r[0] for r in conn.execute('SELECT machine FROM public_results').fetchall()]
        shared = {k for k in keys if len(k) == 64}  # an untracked result's key is just its public id
        self.assertEqual((len(shared), len(keys)), (1, 3))
        self.assertNotIn(stored, shared)
        for path in ('/api/v1/public', '/api/v1/export.csv', '/api/v1/leaderboard?metric=cpu_openssl_aes256gcm.bytes_per_second&profile=quick'):
            text = self.client.get(path).text
            for secret in (stored, *shared, 'machine'):
                self.assertNotIn(secret, text, path)
        self.client.delete(f'/api/v1/submissions/{newer[0]}', headers=newer[1])
        self.assertEqual(self.ranked(), [900, 100])

    def test_plan_and_price_are_published_and_rank_per_price(self):
        for value, price, currency in ((100, 2, 'USD'), (300, 30, 'USD'), (900, 1, 'EUR'), (500, None, None)):
            data = result(value)
            if price:
                data.update(plan='VPS 10', price_month=price, currency=currency)
            self.publish(*self.upload(data))
        reply = self.client.get('/api/v1/leaderboard?metric=cpu_openssl_aes256gcm.bytes_per_second&profile=quick&per_price=USD').json()
        self.assertEqual([(e['value'], e['per_price']) for e in reply['entries']], [(100, 50), (300, 10)])
        self.assertEqual(reply['per_price'], 'USD')
        self.assertEqual((reply['entries'][0]['result']['plan'], reply['entries'][0]['result']['price_month'],
                          reply['entries'][0]['result']['currency']), ('VPS 10', 2, 'USD'))
        self.assertEqual(self.ranked(), [900, 500, 300, 100])
        rows = list(csv.reader(io.StringIO(self.client.get('/api/v1/export.csv').text)))
        columns = [rows[0].index(name) for name in ('plan', 'price_month', 'currency')]
        self.assertIn(('VPS 10', '2.0', 'USD'), {tuple(r[i] for i in columns) for r in rows[1:]})
        for bad in ('metric=disk_randread_4k.latency_p99_ns&profile=quick&per_price=USD',  # lower is better
                    'metric=cpu_zlib.bytes_per_second&profile=quick&per_price=usd', 'per_price=USD'):
            self.assertEqual(self.client.get('/api/v1/leaderboard?' + bad).status_code, 422, bad)

    def test_plan_and_price_validation(self):
        for change in ({'price_month': 5}, {'currency': 'USD'}, {'price_month': 0, 'currency': 'USD'},
                       {'price_month': 5, 'currency': 'dollars'}, {'plan': 'see http://x.example'}, {'price_month': 1e9, 'currency': 'USD'}):
            self.rejected(lambda data, change=change: data.update(change))

    def test_public_network_results_rank_per_location(self):
        ids = []
        for nyc, lax, profile in ((100e6, 900e6, 'quick'), (300e6, 50e6, 'extended')):
            data = result(profile=profile)
            for location, operator, value in (('nyc', 'leaseweb', nyc), ('lax', 'clouvider', lax)):
                data['metrics'][f'network_public_{location}_tcp_download_ipv4'] = {
                    'status': 'ok', 'method': f'iperf3-public-{location}-{operator}-tcp8-v1', 'values': {'bits_per_second': value},
                    'command': ['iperf3', '-c', 'SECRET.example']}
            ids.append(self.publish(*self.upload(data)))
        for location, order in (('nyc', [ids[1], ids[0]]), ('lax', [ids[0], ids[1]])):
            reply = self.client.get(f'/api/v1/leaderboard?metric=network_public_{location}_tcp_download_ipv4.bits_per_second&profile=quick')
            self.assertEqual([e['id'] for e in reply.json()['entries']], order, reply.text)
            self.assertNotIn('SECRET', reply.text)
            self.assertIsNone(reply.json()['profile'])  # both profiles rank together
        metric = 'metric=network_public_nyc_tcp_download_ipv4.bits_per_second'
        self.assertEqual(self.client.get('/api/v1/history?' + metric).json()['points'][0]['count'], 2)
        for route in ('leaderboard', 'history'):  # other metrics still need a profile
            self.assertEqual(self.client.get(f'/api/v1/{route}?metric=cpu_zlib.bytes_per_second').status_code, 422)

    def test_web_and_headers(self):
        page = self.client.get('/')
        self.assertIn("default-src 'self'", page.headers['content-security-policy'])
        self.assertIn('max-age=', page.headers['strict-transport-security'])
        for name in ('app.js', 'style.css'):  # fingerprinted, so a cache cannot pair a new page with an old asset
            address = re.search(rf'"(/static/{name}\?v=[0-9a-f]{{12}})"', page.text).group(1)
            asset = self.client.get(address)
            self.assertEqual(address[-12:], hashlib.sha256(asset.content).hexdigest()[:12])
        self.assertEqual(self.client.get('/static/fonts/archivo-latin.woff2').headers['content-type'], 'font/woff2')
        for asset in ('mark.svg', 'contours.svg'):
            self.assertEqual(self.client.get('/static/' + asset).headers['content-type'], 'image/svg+xml')
        self.assertEqual(self.client.get('/static/../app.py').status_code, 404)
        self.assertEqual(self.client.get('/redoc').status_code, 404)
        self.assertEqual(self.client.get('/docs').status_code, 404)

    # e-mail ------------------------------------------------------------------------------------
    def enabled(self):
        return mock.patch.dict(os.environ, {'EMAIL_ENABLED': '1'})

    def request_mail(self, sid, auth, address='person@example.com', consent=True):
        return self.client.post(f'/api/v1/submissions/{sid}/email', headers=auth,
                                json={'recipient': address, 'email_consent': consent, 'policy_version': 'v1'})

    def drain(self, error=None):
        sent = []

        def send(recipient, subject, body, tag=None):
            sent.append((recipient, body, tag))
            if error:
                raise error
            return {'message_id': 'm-1'}

        with psycopg.connect(url(self.name, 'ovb_worker'), autocommit=True) as conn:
            while worker.process_one(conn, send):
                pass
        return sent

    @staticmethod
    def link(body, kind):
        return body.split(f'/#/{kind}/')[1].split()[0]

    def states(self):
        return sorted(self.sql('SELECT kind,state,recipient_ciphertext IS NULL FROM email_deliveries'))

    def test_email_disabled_by_default(self):
        sid, auth = self.upload()
        self.assertEqual(self.request_mail(sid, auth).status_code, 501)
        self.assertEqual(self.count('email_deliveries'), 0)

    def test_email_double_opt_in_flow(self):
        sid, auth = self.upload()
        with self.enabled():
            self.assertEqual(self.request_mail(sid, {'Authorization': 'Bearer nope'}, consent=False).status_code, 404)
            self.assertEqual(self.request_mail(sid, auth, consent=False).status_code, 400)
            self.assertEqual(self.request_mail(sid, auth, 'bad').status_code, 422)
            self.assertEqual(self.request_mail(sid, auth).status_code, 202)
            self.assertNotIn(b'person', bytes(self.sql('SELECT recipient_ciphertext FROM email_deliveries LIMIT 1')[0][0]))
            first = self.drain()
            self.assertEqual(len(first), 1)  # only the confirmation; the report waits
            token = self.link(first[0][1], 'verify')
            self.assertEqual(self.client.post('/api/v1/email/verify', json={'token': token + 'x'}).status_code, 404)
            self.assertEqual(self.client.post('/api/v1/email/verify', json={'token': token}).status_code, 200)
            self.assertEqual(self.client.post('/api/v1/email/verify', json={'token': token}).status_code, 410)
            second = self.drain()
            self.assertEqual((len(second), second[0][0]), (1, 'person@example.com'))
            self.assertIn('AES-256-GCM encryption', second[0][1])
            self.assertEqual(self.states(), [('report', 'accepted', True), ('verify', 'accepted', True)])
            self.assertEqual(self.drain(), [])

    def test_ambiguous_send_is_never_repeated(self):
        sid, auth = self.upload()
        with self.enabled():
            self.request_mail(sid, auth)
            self.assertEqual(len(self.drain(postal.PostalError('unknown', 'timeout'))), 1)
            self.assertEqual(self.drain(), [])
        self.assertIn(('verify', 'unknown', True), self.states())

    def test_unsent_failure_backs_off_and_gives_up(self):
        sid, auth = self.upload()
        with self.enabled():
            self.request_mail(sid, auth)
            for _ in range(5):
                self.assertEqual(len(self.drain(postal.PostalError('retry', 'refused'))), 1)
                self.assertEqual(self.drain(), [])  # waits for available_at
                self.sql('UPDATE email_deliveries SET available_at=now()')
        self.assertIn(('verify', 'failed', True), self.states())

    def test_crashed_worker_job_becomes_unknown(self):
        sid, auth = self.upload()
        with self.enabled():
            self.request_mail(sid, auth)
            self.sql("UPDATE email_deliveries SET state='sending', updated_at=now()-interval '1 hour' WHERE kind='verify'")
            self.assertEqual(self.drain(), [])
        self.assertIn(('verify', 'unknown', True), self.states())

    def test_concurrent_workers_do_not_share_a_job(self):
        sid, auth = self.upload()
        with self.enabled():
            self.request_mail(sid, auth)
        with psycopg.connect(url(self.name, 'ovb_worker')) as first, psycopg.connect(url(self.name, 'ovb_worker')) as second:
            self.assertIsNotNone(first.execute('SELECT * FROM ovb_claim_email()').fetchone())
            self.assertIsNone(second.execute('SELECT * FROM ovb_claim_email()').fetchone())

    def test_withdrawal_and_unsubscribe_stop_mail(self):
        sid, auth = self.upload()
        with self.enabled():
            self.request_mail(sid, auth)
            self.client.post(f'/api/v1/submissions/{sid}/email/withdraw', headers=auth)
            self.assertEqual(self.drain(), [])
            self.request_mail(sid, auth, 'two@example.com')
            token = self.link(self.drain()[0][1], 'unsubscribe')
            self.assertEqual(self.client.post('/api/v1/email/unsubscribe', json={'token': token}).status_code, 200)
            # A suppressed recipient must look exactly like one who has not clicked yet.
            suppressed, suppressed_auth = self.upload()
            fresh, fresh_auth = self.upload()
            self.assertEqual(self.request_mail(suppressed, suppressed_auth, 'TWO@example.com').status_code, 202)
            self.assertEqual(self.request_mail(fresh, fresh_auth, 'three@example.com').status_code, 202)
            self.assertEqual([m[0] for m in self.drain()], ['three@example.com'])

            def seen(s, a):
                return [e['state'] for e in self.client.get(f'/api/v1/submissions/{s}/status', headers=a).json()['emails']]

            self.assertEqual(seen(suppressed, suppressed_auth), seen(fresh, fresh_auth))
            self.assertEqual(self.sql('SELECT count(*) FROM email_deliveries WHERE submission_id=%s AND recipient_ciphertext IS NOT NULL', (suppressed,))[0][0], 0)

    def test_rate_limits_survive_deletion(self):
        with self.enabled():
            sent = 0
            for _ in range(5):
                sid, auth = self.upload()
                self.assertEqual(self.request_mail(sid, auth, 'victim@example.com').status_code, 202)
                sent += len(self.drain())
                self.client.delete(f'/api/v1/submissions/{sid}', headers=auth)
            self.assertEqual(sent, 3)
            sid, auth = self.upload()
            codes = [self.request_mail(sid, auth, f'n{i}@example.com').status_code for i in range(4)]
            self.assertEqual(codes, [202, 202, 202, 429])
            with mock.patch.dict(os.environ, {'EMAIL_DAILY_CAP': '1'}):
                self.assertEqual(self.request_mail(*self.upload(), 'z@example.com').status_code, 429)

    def test_purge_wipes_expired_addresses(self):
        sid, auth = self.upload()
        with self.enabled():
            self.request_mail(sid, auth)
        self.sql("UPDATE email_deliveries SET created_at=now()-interval '8 days'")
        with psycopg.connect(url(self.name, 'ovb_worker')) as conn:
            conn.execute('SELECT ovb_purge()')
        self.assertEqual(self.states(), [('report', 'cancelled', True), ('verify', 'cancelled', True)])

    def test_non_ascii_link_token_is_just_wrong(self):
        with self.enabled():
            self.assertEqual(self.client.post('/api/v1/email/verify', json={'token': 'é.é'}).status_code, 404)

    def test_signed_webhooks(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
        sid, auth = self.upload()
        with self.enabled():
            self.request_mail(sid, auth)
            tag = self.drain(postal.PostalError('unknown', 'timeout'))[0][2]

        def post(event, message_key, stamp=None, signature=None):
            body = json.dumps({'event': event, 'timestamp': stamp or time.time(), 'payload': {message_key: {'tag': tag}}}).encode()
            signature = signature or base64.b64encode(key.sign(body, padding.PKCS1v15(), hashes.SHA256())).decode()
            return self.client.post('/api/v1/webhooks/postal', content=body, headers={'X-Postal-Signature-256': signature}).status_code

        self.assertEqual(post('MessageSent', 'message'), 501)
        with mock.patch.dict(os.environ, {'POSTAL_WEBHOOK_PUBLIC_KEY': public}):
            self.assertEqual(post('MessageSent', 'message', signature=base64.b64encode(b'x' * 256).decode()), 401)
            self.assertEqual(post('MessageSent', 'message', stamp=1), 401)
            self.assertEqual(post('MessageSent', 'message'), 200)
            self.assertIn(('verify', 'delivered', True), self.states())
            self.assertEqual(post('MessageBounced', 'original_message'), 200)
        self.assertIn(('verify', 'failed', True), self.states())
        self.assertEqual(self.sql('SELECT reason FROM email_suppressions'), [('bounce',)])

    # command line client against a real server ---------------------------------------------------
    def test_manage_cli_end_to_end(self):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'api.app:app', '--port', str(port), '--log-level', 'warning'], cwd=ROOT)
        try:
            base = f'http://127.0.0.1:{port}'
            for _ in range(100):
                try:
                    urllib.request.urlopen(base + '/readyz', timeout=1)
                    break
                except OSError:
                    time.sleep(0.1)
            with tempfile.TemporaryDirectory() as d:
                path = pathlib.Path(d) / 'r.json'
                path.write_text(json.dumps(result()))
                creds = str(path) + '.credentials.json'

                def cli(*args):
                    return subprocess.run([sys.executable, str(ROOT / 'client' / 'manage.py'), *args], capture_output=True, text=True, timeout=30)

                self.assertNotEqual(cli('upload', str(path), '--server', base).returncode, 0)
                self.assertEqual(self.count('submissions'), 0)
                done = cli('upload', str(path), '--server', base, '--consent-upload')
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(os.stat(creds).st_mode & 0o777, 0o600)
                self.assertNotEqual(cli('publish', '--credentials', creds).returncode, 0)
                published = cli('publish', '--credentials', creds, '--consent-publication')
                self.assertEqual(published.returncode, 0, published.stderr)
                self.assertEqual(cli('delete', '--credentials', creds, '--yes').returncode, 0)
                self.assertEqual(self.count('benchmark_runs'), 0)
        finally:
            server.terminate()
            server.wait(10)


@unittest.skipUnless(ENABLED, 'set OVB_TEST_DISPOSABLE_PG=1 (see scripts/test.sh)')
class Migrations(unittest.TestCase):
    def test_upgrade_repairs_privacy_then_rolls_back_and_reapplies(self):
        name = 'ovb_mig_' + uuid.uuid4().hex[:8]
        psql('postgres', '-c', f'CREATE DATABASE {name}')
        try:
            psql(name, '-f', str(ROOT / 'db' / 'migrations' / '001_initial.sql'))  # initialised before the runner existed
            psql(name, '-c', "INSERT INTO benchmark_runs(started_at,status,system_info) VALUES(now(),'completed','{\"orphan\":1}')")
            migrate(name)
            self.assertEqual(psql(name, '-At', '-c', 'SELECT count(*) FROM benchmark_runs').strip(), '0')
            migrate(name)  # idempotent
            psql(name, '--single-transaction', '-f', str(ROOT / 'db' / 'rollback' / '006_one_per_machine.down.sql'))
            psql(name, '--single-transaction', '-f', str(ROOT / 'db' / 'rollback' / '005_series_manage.down.sql'))
            psql(name, '--single-transaction', '-f', str(ROOT / 'db' / 'rollback' / '004_series.down.sql'))
            psql(name, '--single-transaction', '-f', str(ROOT / 'db' / 'rollback' / '003_admin.down.sql'))
            self.assertEqual(psql(name, '-At', '-c', "SELECT count(*) FROM pg_proc WHERE proname LIKE 'ovb\\_admin\\_%'").strip(), '0')
            migrate(name)  # 003 to 006 again, then roll back all five
            psql(name, '--single-transaction', '-f', str(ROOT / 'db' / 'rollback' / '006_one_per_machine.down.sql'))
            psql(name, '--single-transaction', '-f', str(ROOT / 'db' / 'rollback' / '005_series_manage.down.sql'))
            psql(name, '--single-transaction', '-f', str(ROOT / 'db' / 'rollback' / '004_series.down.sql'))
            psql(name, '--single-transaction', '-f', str(ROOT / 'db' / 'rollback' / '003_admin.down.sql'))
            psql(name, '--single-transaction', '-f', str(ROOT / 'db' / 'rollback' / '002_security.down.sql'))
            self.assertEqual(psql(name, '-At', '-c', "SELECT count(*) FROM pg_proc WHERE proname LIKE 'ovb\\_%'").strip(), '0')
            migrate(name)
            self.assertEqual(psql(name, '-At', '-c', 'SELECT count(*) FROM schema_migrations').strip(), '6')
        finally:
            psql('postgres', '-c', f'DROP DATABASE {name} WITH (FORCE)')


if __name__ == '__main__':
    unittest.main()
