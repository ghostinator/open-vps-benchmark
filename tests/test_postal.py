"""Postal adapter and e-mail crypto. No network traffic: the opener is injected."""
import base64, io, json, os, socket, unittest, urllib.error
from unittest import mock

from api import mail, postal

ENV = {'POSTAL_BASE_URL': 'https://app.ghosties.email', 'POSTAL_API_KEY': 'test-key', 'POSTAL_FROM': 'r@example.com',
       'EMAIL_ENABLED': '1', 'EMAIL_ENCRYPTION_KEY': base64.b64encode(b'e' * 32).decode(),
       'EMAIL_INDEX_KEY': base64.b64encode(b'i' * 32).decode(), 'PUBLIC_BASE_URL': 'https://bench.example'}


def replying(payload=None, error=None, seen=None):
    def opener(request, timeout):
        if seen is not None:
            seen.append(request)
        if error:
            raise error
        return io.BytesIO(json.dumps(payload).encode())
    return opener


@mock.patch.dict(os.environ, ENV)
class Postal(unittest.TestCase):
    def send(self, **kwargs):
        return postal.send_report('a@example.com', 's', 'b', tag='t1', opener=replying(**kwargs))

    def outcome(self, **kwargs):
        with self.assertRaises(postal.PostalError) as caught:
            self.send(**kwargs)
        return caught.exception.outcome

    def test_success_and_request_shape(self):
        seen = []
        self.assertEqual(self.send(payload={'status': 'success', 'data': {'message_id': 'm'}}, seen=seen), {'message_id': 'm'})
        self.assertEqual(seen[0].full_url, 'https://app.ghosties.email/api/v1/send/message')
        self.assertEqual(json.loads(seen[0].data)['tag'], 't1')
        self.assertTrue(seen[0].get_header('User-agent').startswith('open-vps-benchmark/'))

    def test_only_provably_unsent_failures_retry(self):
        def http(code):
            return urllib.error.HTTPError('u', code, 'x', {}, None)
        self.assertEqual(self.outcome(error=urllib.error.URLError(ConnectionRefusedError())), 'retry')
        self.assertEqual(self.outcome(error=urllib.error.URLError(socket.gaierror())), 'retry')
        self.assertEqual(self.outcome(error=TimeoutError()), 'unknown')
        self.assertEqual(self.outcome(error=urllib.error.URLError(TimeoutError())), 'unknown')
        self.assertEqual(self.outcome(error=http(502)), 'unknown')
        self.assertEqual(self.outcome(error=http(302)), 'failed')  # redirect is refused, not followed
        self.assertEqual(self.outcome(payload={'status': 'error'}), 'failed')
        with self.assertRaisesRegex(postal.PostalError, r'\(UnauthenticatedFromAddress\)$'):
            self.send(payload={'status': 'error', 'data': {'code': 'UnauthenticatedFromAddress', 'message': 'a@example.com'}})

    def test_host_is_pinned(self):
        with mock.patch.dict(os.environ, {'POSTAL_BASE_URL': 'https://evil.example'}):
            self.assertRaises(ValueError, self.send, payload={})

    def test_header_injection_rejected(self):
        self.assertRaises(ValueError, postal.send_report, 'a@example.com\nbcc:x@y.z', 's', 'b')
        self.assertIsNone(mail.ADDRESS.fullmatch('a@example.com\r\nx'))


@mock.patch.dict(os.environ, ENV)
class Crypto(unittest.TestCase):
    def test_roundtrip_bound_to_recipient_hash(self):
        rhash = mail.recipient_hash('A@Example.com')
        self.assertEqual(rhash, mail.recipient_hash('a@example.com'))
        blob = mail.encrypt('a@example.com', rhash)
        self.assertNotIn(b'example', blob)
        self.assertEqual(mail.decrypt(blob, rhash), 'a@example.com')
        self.assertRaises(Exception, mail.decrypt, blob, mail.recipient_hash('b@example.com'))

    def test_link_tokens_are_purpose_bound(self):
        token = mail.sign('verify', 'abc')
        self.assertEqual(mail.check('verify', token), 'abc')
        self.assertIsNone(mail.check('unsubscribe', token))
        self.assertIsNone(mail.check('verify', 'abd.' + token.split('.')[1]))
        self.assertIsNone(mail.check('verify', 'é.é'))

    def test_disabled_unless_fully_configured(self):
        self.assertTrue(mail.enabled())
        for change in ({'EMAIL_ENABLED': '0'}, {'EMAIL_ENCRYPTION_KEY': 'c2hvcnQ='}, {'PUBLIC_BASE_URL': 'http://bench.example'}):
            with mock.patch.dict(os.environ, change):
                self.assertFalse(mail.enabled(), change)


if __name__ == '__main__':
    unittest.main()
