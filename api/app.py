"""FastAPI service. PostgreSQL is authoritative; bearer capabilities authorize mutations."""
import hashlib, json, os, re, secrets, uuid
from datetime import datetime, timezone
from fastapi import FastAPI, HTTPException, Header, Request
from pydantic import BaseModel, Field

app=FastAPI(title='Open VPS Benchmark API',version='0.3.0',docs_url='/docs' if os.getenv('ENABLE_DOCS')=='1' else None)
MAX_RESULT_BYTES=256*1024
PUBLIC_KEYS={'architecture','os','cpu_model','vcpu_count','ram_bytes','virtualization','provider','region','profile','metrics','methodology_version'}

def db():
    import psycopg
    return psycopg.connect(os.environ['DATABASE_URL'],autocommit=False)

def digest(token): return hashlib.sha256(token.encode()).hexdigest()
def require(token,stored):
    if not token or not secrets.compare_digest(digest(token),stored): raise HTTPException(403,'Invalid management token')

def owned(conn,ident,token,lock=False):
    try: uid=uuid.UUID(ident)
    except ValueError: raise HTTPException(404,'Not found')
    sql='SELECT id, management_token_hash, visibility FROM submissions WHERE id=%s'+(' FOR UPDATE' if lock else '')
    row=conn.execute(sql,(uid,)).fetchone()
    if not row: raise HTTPException(404,'Not found')
    require(token,row[1]); return row

def consent(conn, sid, purpose, decision, version='v1'):
    conn.execute('INSERT INTO consents(submission_id,purpose,decision,policy_version) VALUES(%s,%s,%s,%s)',(sid,purpose,decision,version))

def latest_consent(conn,sid,purpose):
    row=conn.execute('SELECT decision FROM consents WHERE submission_id=%s AND purpose=%s ORDER BY recorded_at DESC,id DESC LIMIT 1',(sid,purpose)).fetchone()
    return bool(row and row[0])

class Submission(BaseModel):
    result:dict
    upload_consent:bool
    policy_version:str=Field(pattern=r'^v[0-9]+$',max_length=20)

class Publish(BaseModel):
    publish_consent:bool
    policy_version:str=Field(pattern=r'^v[0-9]+$',max_length=20)

class EmailRequest(BaseModel):
    recipient:str=Field(min_length=3,max_length=254)
    email_consent:bool
    policy_version:str=Field(pattern=r'^v[0-9]+$',max_length=20)

@app.get('/healthz')
def health(): return {'status':'ok'}

@app.get('/readyz')
def ready():
    try:
        with db() as conn: conn.execute('SELECT 1').fetchone()
    except Exception: raise HTTPException(503,'Database unavailable')
    return {'status':'ready'}

@app.post('/api/v1/submissions',status_code=201)
def submit(body:Submission,request:Request):
    if not body.upload_consent: raise HTTPException(400,'Explicit upload consent required')
    raw=json.dumps(body.result,allow_nan=False)
    if len(raw.encode())>MAX_RESULT_BYTES: raise HTTPException(413,'Result too large')
    if body.result.get('schema_version') not in ('0.2.0','0.3.0'): raise HTTPException(422,'Unsupported schema')
    if not isinstance(body.result.get('metrics'),dict): raise HTTPException(422,'Missing metrics')
    token=secrets.token_urlsafe(32)
    with db() as conn:
        run=conn.execute("INSERT INTO benchmark_runs(started_at,completed_at,status,system_info) VALUES(now(),now(),'completed',%s::jsonb) RETURNING id",(json.dumps(body.result),)).fetchone()[0]
        sid=conn.execute('INSERT INTO submissions(run_id,management_token_hash) VALUES(%s,%s) RETURNING id',(run,digest(token))).fetchone()[0]
        consent(conn,sid,'upload',True,body.policy_version)
    return {'id':str(sid),'management_token':token,'visibility':'private','warning':'Save token now; it cannot be recovered'}

@app.get('/api/v1/submissions/{sid}')
def get_private(sid:str,authorization:str|None=Header(None)):
    token=authorization.removeprefix('Bearer ').strip() if authorization else ''
    with db() as conn:
        owned(conn,sid,token)
        row=conn.execute('SELECT r.system_info FROM submissions s JOIN benchmark_runs r ON r.id=s.run_id WHERE s.id=%s',(uuid.UUID(sid),)).fetchone()
    return row[0]

@app.post('/api/v1/submissions/{sid}/publish')
def publish(sid:str,body:Publish,authorization:str|None=Header(None)):
    token=authorization.removeprefix('Bearer ').strip() if authorization else ''
    if not body.publish_consent: raise HTTPException(400,'Explicit publication consent required')
    with db() as conn:
        owned(conn,sid,token,True)
        result=conn.execute('SELECT r.system_info FROM submissions s JOIN benchmark_runs r ON r.id=s.run_id WHERE s.id=%s',(uuid.UUID(sid),)).fetchone()[0]
        sanitized={k:v for k,v in result.items() if k in PUBLIC_KEYS}
        # Only explicitly allowed system fields, and metric groups; no raw external engine data.
        system=result.get('system',{})
        sanitized['system']={k:v for k,v in system.items() if k in ('architecture','os','vcpu_count','ram_bytes')}
        sanitized['metrics']={k:v for k,v in result.get('metrics',{}).items() if k in ('cpu','memory','cpu_steal') and isinstance(v,dict) and v.get('status')=='ok' and k!='cpu'}
        consent(conn,uuid.UUID(sid),'publication',True,body.policy_version)
        conn.execute("INSERT INTO publications(submission_id,sanitized_data,withdrawn_at) VALUES(%s,%s::jsonb,NULL) ON CONFLICT(submission_id) DO UPDATE SET sanitized_data=EXCLUDED.sanitized_data, withdrawn_at=NULL, published_at=now()",(uuid.UUID(sid),json.dumps(sanitized)))
        conn.execute("UPDATE submissions SET visibility='public' WHERE id=%s",(uuid.UUID(sid),))
    return {'published':True,'public_url':f'/api/v1/public/{sid}'}

@app.post('/api/v1/submissions/{sid}/unpublish')
def unpublish(sid:str,authorization:str|None=Header(None)):
    token=authorization.removeprefix('Bearer ').strip() if authorization else ''
    with db() as conn:
        owned(conn,sid,token,True)
        consent(conn,uuid.UUID(sid),'publication',False)
        conn.execute("UPDATE submissions SET visibility='private' WHERE id=%s",(uuid.UUID(sid),))
        conn.execute('UPDATE publications SET withdrawn_at=now() WHERE submission_id=%s',(uuid.UUID(sid),))
    return {'published':False}

@app.get('/api/v1/public/{sid}')
def public_result(sid:str):
    try: uid=uuid.UUID(sid)
    except ValueError: raise HTTPException(404,'Not found')
    with db() as conn:
        row=conn.execute('SELECT sanitized_data FROM public_results WHERE id IN (SELECT id FROM publications WHERE submission_id=%s)',(uid,)).fetchone()
    if not row: raise HTTPException(404,'Not found')
    return row[0]

@app.get('/api/v1/leaderboard')
def leaderboard(limit:int=20):
    if not 1<=limit<=100: raise HTTPException(422,'Invalid limit')
    with db() as conn:
        rows=conn.execute('SELECT id,sanitized_data FROM public_results ORDER BY published_at DESC LIMIT %s',(limit,)).fetchall()
    return [{'id':str(i),'result':v} for i,v in rows]

@app.delete('/api/v1/submissions/{sid}')
def delete(sid:str,authorization:str|None=Header(None)):
    token=authorization.removeprefix('Bearer ').strip() if authorization else ''
    with db() as conn:
        owned(conn,sid,token,True)
        conn.execute('DELETE FROM submissions WHERE id=%s',(uuid.UUID(sid),))
    return {'deleted':True,'note':'Run and associated retained records require separate retention cleanup'}

@app.post('/api/v1/submissions/{sid}/email',status_code=202)
def email(sid:str,body:EmailRequest,authorization:str|None=Header(None)):
    token=authorization.removeprefix('Bearer ').strip() if authorization else ''
    if not body.email_consent: raise HTTPException(400,'Explicit email consent required')
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',body.recipient): raise HTTPException(422,'Invalid email')
    # Encryption is performed by application KMS in production; do not store plaintext email in DB.
    raise HTTPException(501,'Email queue disabled until encryption, recipient verification, and worker are configured')
