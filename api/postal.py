"""Server-side only Postal adapter. No automatic sends or retries."""
import json, os, urllib.request

def send_report(recipient, subject, body):
    url=os.environ['POSTAL_BASE_URL'].rstrip('/')
    if url!='https://app.ghosties.email':
        raise ValueError('Postal host must be https://app.ghosties.email')
    key=os.environ['POSTAL_API_KEY']; sender=os.environ['POSTAL_FROM']
    if not recipient or '\n' in recipient or '\r' in recipient: raise ValueError('Invalid recipient')
    data=json.dumps({'to':[recipient],'from':sender,'subject':subject,'plain_body':body}).encode()
    req=urllib.request.Request(url+'/api/v1/send/message',data=data,headers={'Content-Type':'application/json','X-Server-API-Key':key},method='POST')
    with urllib.request.urlopen(req,timeout=15) as response: payload=json.load(response)
    if payload.get('status')!='success': raise RuntimeError('Postal rejected message')
    return payload.get('data',{})
