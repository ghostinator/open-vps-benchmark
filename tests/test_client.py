import json,pathlib,subprocess,sys,tempfile,unittest
CLIENT=pathlib.Path(__file__).resolve().parents[1]/'client'/'benchmark.py'
class ClientTests(unittest.TestCase):
 def test_consent_required(self):
  p=subprocess.run([sys.executable,str(CLIENT)],capture_output=True,text=True)
  self.assertNotEqual(p.returncode,0)
 def test_local_run_and_no_overwrite(self):
  with tempfile.TemporaryDirectory() as d:
   out=pathlib.Path(d)/'out.json'; cmd=[sys.executable,str(CLIENT),'--accept-impact','--output',str(out)]
   p=subprocess.run(cmd,capture_output=True,text=True,timeout=35); self.assertEqual(p.returncode,0,p.stderr)
   data=json.loads(out.read_text()); self.assertFalse(data['consent']['upload_approved']); self.assertEqual(data['metrics']['disk']['status'],'skipped')
   self.assertNotEqual(subprocess.run(cmd,capture_output=True).returncode,0)
 def test_yabs_hash_required(self):
  with tempfile.TemporaryDirectory() as d:
   s=pathlib.Path(d)/'yabs.sh'; s.write_text('echo unsafe')
   p=subprocess.run([sys.executable,str(CLIENT),'--accept-impact','--yabs-script',str(s),'--yabs-sha256','0'*64,'--output',str(pathlib.Path(d)/'out.json')],capture_output=True,text=True,timeout=35)
   self.assertNotEqual(p.returncode,0)
if __name__=='__main__': unittest.main()
