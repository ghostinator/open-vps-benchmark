#!/usr/bin/env python3
"""Local-first VPS benchmark. Standard library only; optional fio and iperf3."""
import argparse, datetime, hashlib, json, os, pathlib, platform, shutil, socket, statistics, subprocess, tempfile, time, uuid

PROFILES={'quick':{'seconds':2,'disk_mib':64,'memory_mib':32},'standard':{'seconds':5,'disk_mib':128,'memory_mib':64},'extended':{'seconds':15,'disk_mib':256,'memory_mib':128}}
def run(cmd, timeout=60):
    p=subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    if p.returncode: raise RuntimeError(f'{cmd[0]} exited {p.returncode}: {p.stderr[:250]}')
    return p.stdout

def cpu(cfg):
    payload=b'open-vps-benchmark'*4096; values=[]
    for _ in range(3):
        start=time.monotonic(); n=0
        while time.monotonic()-start<cfg['seconds']:
            hashlib.sha256(payload).digest(); n+=1
        values.append(n/(time.monotonic()-start))
    return {'status':'ok','method':'python-sha256-loop-v1','iterations_per_second':values,'median_iterations_per_second':statistics.median(values),'coefficient_of_variation':statistics.pstdev(values)/statistics.mean(values)}

def memory(cfg):
    size=cfg['memory_mib']*1048576
    try: data=bytearray(size)
    except MemoryError: return {'status':'skipped','reason':'insufficient_memory'}
    t=time.monotonic()
    for i in range(0,size,4096): data[i]=i%251
    elapsed=time.monotonic()-t
    return {'status':'ok','method':'python-page-touch-v1','bytes':size,'elapsed_seconds':elapsed,'pages_per_second':(size//4096)/elapsed,'warning':'Page-touch allocation metric, not memory bandwidth or latency'}

def cpu_steal():
    try:
        line=next(x for x in pathlib.Path('/proc/stat').read_text().splitlines() if x.startswith('cpu '))
        a=list(map(int,line.split()[1:])); return (a[7],sum(a)) if len(a)>7 else None
    except (OSError,ValueError,StopIteration): return None

def disk(cfg, directory):
    if not directory: return {'status':'skipped','reason':'disk_opt_in_required'}
    root=pathlib.Path(directory).resolve(strict=True)
    if not root.is_dir() or root.is_symlink(): raise ValueError('disk-dir must be a directory')
    free=shutil.disk_usage(root).free
    size=cfg['disk_mib']*1048576
    if free < max(size*4,1073741824): return {'status':'skipped','reason':'insufficient_free_space'}
    if not shutil.which('fio'): return {'status':'skipped','reason':'fio_not_installed'}
    with tempfile.TemporaryDirectory(prefix='.ovb-',dir=root) as td:
        file=str(pathlib.Path(td)/'fio.dat')
        cmd=['fio','--name=ovb','--filename='+file,'--size='+str(size),'--rw=randrw','--rwmixread=70','--bs=4k','--ioengine=sync','--direct=1','--iodepth=1','--numjobs=1','--time_based=1','--runtime='+str(cfg['seconds']),'--group_reporting=1','--output-format=json','--eta=never','--unlink=1']
        try:
            obj=json.loads(run(cmd,timeout=cfg['seconds']+45)); job=obj['jobs'][0]
            return {'status':'ok','method':'fio-randrw-4k-70read-q1-v1','fio_version':obj.get('fio version'),'read_iops':job['read']['iops'],'write_iops':job['write']['iops'],'read_bw_kib_s':job['read']['bw'],'write_bw_kib_s':job['write']['bw'],'raw':{'read':job['read'],'write':job['write']}}
        except (RuntimeError,subprocess.TimeoutExpired,KeyError,ValueError) as exc: return {'status':'failed','reason':str(exc)[:300]}

def network(target, seconds):
    if not target: return {'status':'skipped','reason':'network_opt_in_required'}
    if not shutil.which('iperf3'): return {'status':'skipped','reason':'iperf3_not_installed'}
    host,port=target
    try:
        obj=json.loads(run(['iperf3','-c',host,'-p',str(port),'-t',str(seconds),'-J'],timeout=seconds+25))
        if 'error' in obj: raise RuntimeError(str(obj['error']))
        return {'status':'ok','method':'iperf3-tcp-single-stream-v1','bits_per_second':obj['end']['sum_sent']['bits_per_second'],'target':host,'port':port}
    except (RuntimeError,subprocess.TimeoutExpired,ValueError,KeyError) as exc: return {'status':'failed','reason':str(exc)[:300]}

def yabs(script,sha256,work,seconds):
    if not script: return {'status':'skipped','reason':'verified_local_yabs_not_configured'}
    path=pathlib.Path(script).resolve(strict=True)
    if not sha256 or len(sha256)!=64 or any(c not in '0123456789abcdef' for c in sha256.lower()): raise ValueError('valid --yabs-sha256 required')
    actual=hashlib.sha256(path.read_bytes()).hexdigest()
    if actual!=sha256.lower(): raise ValueError('YABS checksum mismatch')
    outfile=pathlib.Path(work)/'yabs.json'
    # -f -i -g disables fio, iperf, Geekbench. -n disables geolocation. External tests are not implicitly enabled.
    try:
        run(['bash',str(path),'-f','-i','-g','-n','-w',str(outfile)],timeout=max(90,seconds+30))
        return {'status':'ok','method':'yabs-system-info-only-v1','script_sha256':actual,'data':json.loads(outfile.read_text())}
    except (RuntimeError,subprocess.TimeoutExpired,ValueError,OSError) as exc: return {'status':'failed','reason':str(exc)[:300]}

def main(argv=None):
    p=argparse.ArgumentParser(description='Local-only Open VPS Benchmark client; never uploads or emails')
    p.add_argument('--profile',choices=PROFILES,default='quick'); p.add_argument('--output',default='benchmark-result.json')
    p.add_argument('--disk-dir',help='Explicit opt-in to bounded fio writes in this directory')
    p.add_argument('--network-host',help='Explicit opt-in to iperf3 traffic to this server')
    p.add_argument('--network-port',type=int,default=5201)
    p.add_argument('--yabs-script',help='Previously downloaded, reviewed local YABS script')
    p.add_argument('--yabs-sha256',help='Expected SHA256 of local YABS script')
    p.add_argument('--accept-impact',action='store_true',help='Acknowledge CPU/memory resource impact')
    a=p.parse_args(argv)
    if not a.accept_impact: p.error('Resource impact approval required: --accept-impact')
    if not 1<=a.network_port<=65535: p.error('Invalid network port')
    if a.yabs_sha256 and not a.yabs_script: p.error('YABS checksum supplied without script')
    output=pathlib.Path(a.output)
    if output.exists(): p.error('Output exists; will not overwrite')
    cfg=PROFILES[a.profile]
    print('Running locally. No data will be uploaded or emailed.',flush=True)
    start=cpu_steal(); before=time.monotonic()
    metrics={'cpu':cpu(cfg),'memory':memory(cfg),'disk':disk(cfg,a.disk_dir),'network':network((a.network_host,a.network_port) if a.network_host else None,cfg['seconds'])}
    end=cpu_steal(); duration=time.monotonic()-before
    if start and end and end[1]>start[1]: metrics['cpu_steal']={'status':'ok','fraction':(end[0]-start[0])/(end[1]-start[1]),'method':'proc-stat-systemwide-v1'}
    else: metrics['cpu_steal']={'status':'unavailable'}
    with tempfile.TemporaryDirectory(prefix='ovb-yabs-') as td: metrics['yabs']=yabs(a.yabs_script,a.yabs_sha256,td,cfg['seconds'])
    result={'schema_version':'0.2.0','run_id':str(uuid.uuid4()),'timestamp_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'profile':a.profile,'duration_seconds':duration,'system':{'architecture':platform.machine(),'os':platform.system()},'metrics':metrics,'consent':{'resource_impact_approved':True,'upload_approved':False,'publication_approved':False,'email_approved':False},'limitations':['Native CPU and memory tests are exploratory, not standardized cross-provider scores','Disk tests may affect production I/O','Network tests use a user-approved endpoint only','YABS integration is restricted to system information until separately approved test execution is designed']}
    fd=os.open(str(output),os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,'w') as f: json.dump(result,f,indent=2); f.write('\n')
    print('Saved:',output,'(local only)')
    return 0
if __name__=='__main__': raise SystemExit(main())
