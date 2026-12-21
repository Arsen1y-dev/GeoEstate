#!/usr/bin/env python3
"""Root-owned timer publishes only bounded aggregate facts; no private data or Docker access given to web app."""
import json, os, re, subprocess, tempfile, socket, ssl
from urllib.parse import urlsplit
from datetime import datetime, timezone
from pathlib import Path

ROOT=Path('/var/lib/geoestate-operator')

def command(*args):
    p=subprocess.run(args,text=True,capture_output=True,timeout=8,check=True)
    return p.stdout.strip()

def value(path):
    try:
        raw=path.read_text().strip();return int(raw) if re.fullmatch(r'[0-9]{1,15}',raw) else None
    except OSError:return None

def cgroup_stats(group):
    # group is kernel-derived; refuse malformed/escaping paths
    if not group.startswith('/') or '..' in group.split('/'):return {}
    path=Path('/sys/fs/cgroup')/group.lstrip('/')
    out={k:value(path/name) for k,name in [('memory_bytes','memory.current'),('memory_limit_bytes','memory.max'),('swap_bytes','memory.swap.current')]}
    try:
        out['oom_kill']=int(dict(line.split() for line in (path/'memory.events').read_text().splitlines())['oom_kill'])
    except (OSError,ValueError,KeyError):pass
    return out

def container(name):
    try:
        raw=command('docker','inspect','--format','{{.State.Status}} {{.State.Pid}}',name).split()
        state,pid=raw[0],int(raw[1]);out={'state':state}
        if pid>0:
            for line in Path(f'/proc/{pid}/cgroup').read_text().splitlines():
                if line.startswith('0::'):out.update(cgroup_stats(line[3:]));break
        return out
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):return {'state':'unknown'}

def qwen():
    try:
        raw=dict(line.split('=',1) for line in command('systemctl','show','geoestate-qwen-local.service','-p','ActiveState','-p','ControlGroup').splitlines())
        return {'state':raw['ActiveState'],**cgroup_stats(raw.get('ControlGroup',''))}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):return {'state':'unknown'}

def airflow():
    try:
        p=Path('/var/lib/geoestate-airflow-ops/reports/operational-summary.json')
        with p.open('rb') as f:raw=f.read(65537)
        if len(raw)>65536:return {}
        obj=json.loads(raw); out={k:obj.get(k) for k in ('generated_at','quality_checked_at','status','window_hours')}
        out['cities']={k:{field:obj['cities'][k].get(field) for field in ('quality','accepted_cards','confirmed_rechecks','unknown_rechecks')} for k in ('moscow','spb','saratov','engels') if k in obj['cities']};return out
    except (OSError,ValueError,TypeError,KeyError):return {}

def tls():
    # Verify the actually served certificate against system trust via loopback, not disk metadata.
    try:
        lines=Path('/etc/geoestate-admin.env').read_text().splitlines()
        origin=next(line.split('=',1)[1].strip() for line in lines if line.startswith('GEOESTATE_ADMIN_ORIGIN='))
        url=urlsplit(origin)
        if url.scheme!='https' or not url.hostname:return {'status':'unknown'}
        with socket.create_connection(('127.0.0.1',url.port or 443),timeout=4) as raw:
            with ssl.create_default_context().wrap_socket(raw,server_hostname=url.hostname) as conn:
                expiry=ssl.cert_time_to_seconds(conn.getpeercert()['notAfter'])
        return {'status':'verified','expires_at':datetime.fromtimestamp(expiry,timezone.utc).isoformat()}
    except (OSError,ValueError,KeyError,StopIteration):return {'status':'unavailable'}


def publish(root=ROOT):
    result={'observed_at':datetime.now(timezone.utc).isoformat(),'services':{key:container(name) for key,name in {'monitoring':'geoestate-monitoring','api':'geoestate-ml-service','clickhouse':'geoestate-clickhouse','airflow':'geoestate-airflow-ops'}.items()},'airflow':airflow()}
    result['services']['qwen']=qwen(); result['tls']=tls()
    raw=json.dumps(result,allow_nan=False).encode()+b'\n'
    if len(raw)>4096:raise ValueError('oversized facts')
    fd,tmp=tempfile.mkstemp(prefix='.ops-facts-',dir=root)
    try:
        with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno());os.fchmod(f.fileno(),0o644)
        os.replace(tmp,root/'operations.json')
    finally:Path(tmp).unlink(missing_ok=True)

if __name__=='__main__':publish()
