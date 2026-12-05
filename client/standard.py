"""Optional established-tool measurements. Explicitly scoped, bounded, local-first."""
import json, shutil, subprocess, tempfile, pathlib

def execute(args,timeout):
    p=subprocess.run(args,timeout=timeout,capture_output=True,text=True,check=False)
    if p.returncode: raise RuntimeError(f'{args[0]} failed: {p.stderr[:180]}')
    return p.stdout

def sysbench_cpu(seconds=10,threads=1):
    if not shutil.which('sysbench'): return {'status':'skipped','reason':'sysbench_not_installed'}
    try:
        text=execute(['sysbench','cpu','--threads='+str(threads),'--time='+str(seconds),'--cpu-max-prime=20000','run'],seconds+20)
        line=next(x for x in text.splitlines() if 'events per second:' in x)
        return {'status':'ok','method':'sysbench-prime-20000-v1','threads':threads,'events_per_second':float(line.split(':',1)[1]),'duration_seconds':seconds}
    except (RuntimeError,StopIteration,ValueError,subprocess.TimeoutExpired) as e: return {'status':'failed','reason':str(e)[:200]}

def openssl_speed(seconds=10):
    if not shutil.which('openssl'): return {'status':'skipped','reason':'openssl_not_installed'}
    try:
        text=execute(['openssl','speed','-seconds',str(max(1,min(seconds,15))),'-evp','aes-256-gcm'],seconds+30)
        return {'status':'ok','method':'openssl-aes-256-gcm-v1','output':text[-3000:]}
    except (RuntimeError,subprocess.TimeoutExpired) as e: return {'status':'failed','reason':str(e)[:200]}

def fio_profile(directory,seconds=10,size_mib=128,pattern='randread',block='4k'):
    if pattern not in ('randread','randwrite','read','write','randrw') or block not in ('4k','64k','1m'): raise ValueError('Unsupported fio profile')
    if not shutil.which('fio'): return {'status':'skipped','reason':'fio_not_installed'}
    root=pathlib.Path(directory).resolve(strict=True)
    if not root.is_dir() or shutil.disk_usage(root).free < max(1073741824,size_mib*1048576*4): return {'status':'skipped','reason':'insufficient_space'}
    with tempfile.TemporaryDirectory(dir=root,prefix='.ovb-fio-') as tmp:
        cmd=['fio','--name=ovb','--filename='+str(pathlib.Path(tmp)/'test'),'--size='+str(size_mib)+'m','--rw='+pattern,'--bs='+block,'--direct=1','--ioengine=sync','--iodepth=1','--numjobs=1','--runtime='+str(seconds),'--time_based=1','--output-format=json','--group_reporting=1','--eta=never','--unlink=1']
        try:
            obj=json.loads(execute(cmd,seconds+40)); j=obj['jobs'][0]
            return {'status':'ok','method':'fio-q1-direct-v1','pattern':pattern,'block':block,'read':j['read'],'write':j['write'],'fio_version':obj.get('fio version')}
        except (RuntimeError,subprocess.TimeoutExpired,KeyError,ValueError) as e: return {'status':'failed','reason':str(e)[:200]}

def iperf(host,port=5201,seconds=10,reverse=False,ipv6=False):
    if not host: return {'status':'skipped','reason':'explicit_authorized_host_required'}
    if not shutil.which('iperf3'): return {'status':'skipped','reason':'iperf3_not_installed'}
    args=['iperf3','-c',host,'-p',str(port),'-t',str(seconds),'-J']
    if reverse: args.append('-R')
    if ipv6: args.append('-6')
    try:
        obj=json.loads(execute(args,seconds+25))
        if obj.get('error'): raise RuntimeError(obj['error'])
        return {'status':'ok','method':'iperf3-tcp-single-stream-v1','reverse':reverse,'ipv6':ipv6,'bits_per_second':obj['end']['sum_received']['bits_per_second']}
    except (RuntimeError,subprocess.TimeoutExpired,ValueError,KeyError) as e: return {'status':'failed','reason':str(e)[:200]}
