import unittest
from fastapi.testclient import TestClient
from api.app import app
class APIContract(unittest.TestCase):
 def setUp(self): self.client=TestClient(app)
 def test_health(self): self.assertEqual(self.client.get('/healthz').json(),{'status':'ok'})
 def test_upload_consent_required(self):
  r=self.client.post('/api/v1/submissions',json={'result':{'schema_version':'0.2.0','metrics':{}},'upload_consent':False,'policy_version':'v1'})
  self.assertEqual(r.status_code,400)
 def test_email_not_enabled(self):
  r=self.client.post('/api/v1/submissions/00000000-0000-0000-0000-000000000000/email',json={'recipient':'test@example.com','email_consent':True,'policy_version':'v1'})
  self.assertEqual(r.status_code,501)
if __name__=='__main__': unittest.main()
