#!/usr/bin/env python3
"""Bounded advisory-only classification of native, completed suspicious card samples.
No network calls other than the existing isolated local Qwen listener. Never
updates any parser, queue, catalogue, filter, prediction, or listing record.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile
import time

CITIES = ('moscow', 'spb', 'saratov')  # Engels intake/geography is not fully admitted yet.
CLASSES = frozenset(('whole', 'room', 'share', 'auction', 'unknown'))
POLICY = 'qwen-shadow-canonical-cues-v1'
MAX_PER_DAY = 1  # counts reservations, failures, and interrupted requests
GRAMMAR = 'root ::= "whole" | "room" | "share" | "auction" | "unknown"'
# Fixed phrases only: never copy raw words/groups from listing text. A cue is
# NOT a ground-truth label, especially ownership references and negations.
RULES = (
    ('sale_share', r'\b(?:прода[её]тся|прода[её]м|продам|продаю)\s+(?:\d{1,4}\s*/\s*\d{1,4}\s+)?дол[яюи]\b', 'упомянута продажа доли'),
    ('fraction', r'\b\d{1,4}\s*/\s*\d{1,4}\s+дол[яюи]\b', 'упомянута дробная доля'),
    ('share_word', r'\bдол(?:я|ю|и|ей|евая|евой)\b', 'встречается слово доля'),
    ('ownership', r'\b(?:сособственник\w*|долев\w*\s+собственност\w*)\b', 'упомянута долевая собственность'),
    ('sale_room', r'\b(?:прода[её]тся|прода[её]м|продам|продаю)\s+комнат[ау]\b', 'упомянута продажа комнаты'),
    ('communal', r'\b(?:коммунальн\w*\s+квартир\w*|коммуналк\w*|общежити\w*)\b', 'упомянута коммунальная квартира или общежитие'),
    ('auction', r'\b(?:на\s+торгах|с\s+торгов|через\s+торги|торги\s+по\s+банкротству|аукцион\w*)\b', 'упомянут аукцион или торги'),
    ('neg_share', r'\b(?:не\s+доля|не\s+долю|без\s+доли)\b', 'упомянуто отрицание доли'),
    ('neg_room', r'\bне\s+комнат[ау]\b', 'упомянуто отрицание комнаты'),
    ('neg_auction', r'\b(?:без\s+торгов|не\s+аукцион)\b', 'упомянуто отрицание торгов'),
    ('whole_explicit', r'\b(?:вся\s+квартира|всю\s+квартиру|квартир[ау]\s+целиком|целая\s+квартира)\b', 'упомянута квартира целиком'),
    ('whole_cue', r'\b(?:прода[её]тся|прода[её]м|продам|продаю)\s+(?:квартир[ау]|студи[яю])\b', 'упомянута продажа квартиры или студии'),
)
SUSPICIOUS = frozenset(k for k, _, _ in RULES if k not in ('whole_explicit', 'whole_cue'))
RUN_ID = re.compile(r'^\d{8}T\d{6}Z$')
MODEL_DIGEST = re.compile(r'^[0-9a-f]{64}$')


def utc(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except ValueError:
        return None


def cues(row):
    # Only these fields are used; title and description are never persisted or
    # supplied verbatim. Each finite output phrase is manually specified above.
    text = '\n'.join(str(row.get(k, '') or '')[:8192].casefold() for k in ('title','description','sale_method'))
    hits = [(key, phrase) for key, pattern, phrase in RULES if re.search(pattern, text)]
    if row.get('is_share') is True or str(row.get('is_share')).casefold() in ('true','1','1.0','да'):
        hits.append(('share_flag','извлечён булев флаг доли'))
    if not any(k in SUSPICIOUS or k == 'share_flag' for k, _ in hits):
        return None
    # A finite set of short approved phrases; no arbitrary text survives.
    return '\n'.join(phrase for _, phrase in hits)


def parse_label(content):
    # No punctuation, aliases, JSON, explanation, thinking text or multiple labels.
    if not isinstance(content, str):
        return 'unknown', True
    token = content.strip()
    if token not in CLASSES:
        return 'unknown', True
    return token, token == 'unknown'


def safe_read(path, root, limit):
    """No symlink / path escape, complete bounded file and stable stat."""
    path, root = Path(path), Path(root).resolve()
    if not path.is_relative_to(root) or any(p.is_symlink() for p in (path,*path.parents) if p == root or p.is_relative_to(root)):
        raise ValueError('unsafe path')
    if not path.resolve().is_relative_to(root):
        raise ValueError('unsafe root')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as f:
        before = os.fstat(f.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError('not bounded regular file')
        blob = f.read(limit+1)
        after = os.fstat(f.fileno())
        if len(blob)>limit or before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns or not blob.endswith(b'\n'):
            raise ValueError('unstable or incomplete file')
        return blob


def journal_tail(path, limit=2*1024*1024):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd,'rb') as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('journal not regular')
        start=max(0,info.st_size-limit)
        f.seek(start)
        raw=f.read(info.st_size-start)
    lines=raw.split(b'\n')
    if start: lines=lines[1:]
    # Always discard last split: empty if fully written, partial otherwise.
    return lines[:-1]


def batch_candidates(root, now, max_batches=32):
    root=Path(root).resolve()
    seen_runs=set(); attempted_batches=0
    for line in reversed(journal_tail(root/'data/monitoring/runs.jsonl')):
        try: event=json.loads(line)
        except (ValueError,TypeError):continue
        run=event.get('run') if isinstance(event,dict) else None
        if not isinstance(run,str) or not RUN_ID.fullmatch(run):continue
        if run in seen_runs:continue
        seen_runs.add(run)
        start,end=utc(event.get('started_at')),utc(event.get('finished_at'))
        if not start or not end or end<start or end>now or end<now-timedelta(hours=48):continue
        if run!=start.strftime('%Y%m%dT%H%M%SZ'):continue
        expected=f'data/raw/batches/yandex_{run}'
        if event.get('batch')!=expected or not isinstance(event.get('collection'),list):continue
        for city in CITIES:
            p=[r for r in event['collection'] if isinstance(r,dict) and r.get('city')==city and r.get('source')=='yandex']
            if len(p)!=1:continue
            row=p[0]; n=row.get('success')
            if row.get('status')!='completed' or type(n) is not int or not 1<=n<=100 or type(row.get('errors')) is not int or row['errors']!=0 or row.get('captcha_stopped') is not False:continue
            attempted_batches+=1
            if attempted_batches>max_batches:return
            try:
                rows=[json.loads(line) for line in safe_read(root/expected/city/'details.jsonl',root,2*1024*1024).splitlines()]
            except (OSError,ValueError,TypeError):continue
            if len(rows)!=n:continue
            # Entire batch must match successful city/source evidence. Reject
            # duplicates or timestamp conflicts rather than treating as rows.
            ids=set(); valid=True
            for r in rows:
                if not isinstance(r,dict):valid=False;break
                oid=r.get('offer_id'); captured=utc(r.get('parsed_at'))
                if not isinstance(oid,str) or not re.fullmatch(r'[0-9]{1,32}',oid) or oid in ids or r.get('city')!=city or r.get('source')!='yandex' or captured is None or not start<=captured<=end:
                    valid=False;break
                ids.add(oid)
            if not valid:continue
            for r in rows:
                if r.get('is_closed') is not False:continue
                snippet=cues(r)
                if snippet:yield ('yandex:'+r['offer_id'],snippet)


def command(args, *, body=None, timeout=8):
    # No raw stderr or request contents are emitted to service logs.
    p=subprocess.run(args,input=body,capture_output=True,timeout=timeout,check=True)
    if len(p.stdout)>65536:raise ValueError('response too large')
    return p.stdout


def systemd_properties():
    raw=command(['/usr/bin/systemctl','show','geoestate-qwen-local.service','-p','ActiveState','-p','PrivateNetwork','-p','MainPID']).decode()
    return dict(line.split('=',1) for line in raw.splitlines() if '=' in line)


def local_model_pid():
    props=systemd_properties()
    if props.get('ActiveState')!='active' or props.get('PrivateNetwork')!='yes':raise ValueError('model not isolated')
    pid=int(props['MainPID'])
    if pid<=1 or os.readlink(f'/proc/{pid}/ns/net')==os.readlink('/proc/self/ns/net'):raise ValueError('model namespace not private')
    return pid


def guarded_completion(args, body, timeout):
    """Cancel the local HTTP client if host pressure increases during inference.
    llama.cpp may briefly finish a disconnected request; decoding is always
    bounded by n_predict and we never restart/kill the shared model service.
    """
    deadline=time.monotonic()+timeout+3
    with subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as process:
        initial=True
        try:
            while True:
                remaining=deadline-time.monotonic()
                if remaining<=0:raise ValueError('inference deadline')
                try:
                    output,_=process.communicate(input=body if initial else None,timeout=min(10,remaining))
                    if process.returncode or len(output)>65536:raise ValueError('local completion failed')
                    return output
                except subprocess.TimeoutExpired:
                    initial=False
                    if not resources_ok():raise ValueError('resource pressure during inference')
        finally:
            if process.poll() is None:
                process.terminate()
                try:process.communicate(timeout=2)
                except subprocess.TimeoutExpired:process.kill();process.communicate()


def local_request(pid,path,body=None,timeout=8):
    assert path in ('/health','/v1/models','/completion')
    if local_model_pid()!=pid:raise ValueError('model restarted')
    args=['/usr/bin/nsenter','-t',str(pid),'-n','/usr/bin/curl','-fsS','--noproxy','*','--max-time',str(timeout),'http://127.0.0.1:19091'+path]
    if body is not None:args.extend(['-H','Content-Type: application/json','--data-binary','@-'])
    payload=json.dumps(body).encode() if body is not None else None
    data=guarded_completion(args,payload,timeout) if path=='/completion' else command(args,body=payload,timeout=timeout+3)
    if local_model_pid()!=pid:raise ValueError('model restarted')
    return json.loads(data)


def model_id_digest():
    pid=local_model_pid()
    health=local_request(pid,'/health')
    models=local_request(pid,'/v1/models').get('data',[])
    if health.get('status')!='ok' or len(models)!=1 or not isinstance(models[0].get('id'),str) or not models[0]['id']:
        raise ValueError('unexpected model endpoint')
    # Identity of the endpoint's advertised model ID, NOT a hash of weights.
    return pid,hashlib.sha256(models[0]['id'].encode()).hexdigest()


def infer(pid,snippet):
    instruction=('Классифицируй только объект продажи по обезличенным подсказкам. '
                 'whole — вся квартира; room — отдельная комната; share — доля; auction — продажа на торгах; unknown — недостаточно данных или противоречие. '
                 'Упоминание собственности не доказывает продажу доли. Ответ только одним английским классом.')
    prompt=('<|im_start|>system\n'+instruction+'<|im_end|>\n<|im_start|>user\n'+snippet+
            '\n/no_think<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n')
    result=local_request(pid,'/completion',{'prompt':prompt,'temperature':0,'n_predict':8,'grammar':GRAMMAR,'cache_prompt':False,'stop':['\n']},timeout=150)
    return parse_label(result.get('content'))


def pressure():
    meminfo=Path('/proc/meminfo').read_text()
    available=int(re.search(r'^MemAvailable:\s+(\d+)',meminfo,re.M)[1])
    def avg(name,kind):return float(re.search(r'^'+kind+r' avg10=([0-9.]+)',Path('/proc/pressure/'+name).read_text(),re.M)[1])
    swapout=int(re.search(r'^pswpout\s+(\d+)',Path('/proc/vmstat').read_text(),re.M)[1])
    return available,avg('cpu','some'),avg('io','some'),avg('memory','full'),swapout


def resources_ok():
    # Fail closed if observability fails. Docker is queried read-only by the
    # explicit command; no images, container lifecycle or socket writes.
    try:
        units=command(['/usr/bin/systemctl','list-units','--type=service','--state=running,activating','--no-legend','--plain','--full','--no-pager']).decode().casefold()
        if re.search(r'geoestate[^\s]*(?:radar-batch|canary|training|model-dev|backup|restore)',units):return False
        containers=command(['/usr/bin/docker','ps','--format','{{.Names}}']).decode().casefold()
        if any('canary' in s or 'stage3-check' in s or 'benchmark' in s for s in containers.splitlines()):return False
        a=pressure();time.sleep(3);b=pressure()
        return all(x[0]>=3500*1024 and x[1]<15 and x[2]<2 and x[3]<0.1 for x in (a,b)) and a[4]==b[4]
    except (OSError,ValueError,TypeError,KeyError,IndexError,subprocess.SubprocessError):return False


def private_state(root):
    root=Path(root)
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if root.is_symlink() or stat.S_IMODE(root.stat().st_mode)!=0o700 or root.stat().st_uid!=os.geteuid():raise ValueError('unsafe state directory')
    return root


def state_file(root,name):
    path=root/name
    if path.exists() or path.is_symlink():
        st=path.lstat()
        if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode)!=0o600 or st.st_uid!=os.geteuid():raise ValueError('unsafe state file')
    return path


def write_state(root,records):
    path=state_file(root,'observations.json')
    fd,temp=tempfile.mkstemp(prefix='.shadow-',dir=root)
    try:
        with os.fdopen(fd,'w') as f:
            json.dump(records,f,ensure_ascii=True,separators=(',',':'),allow_nan=False);f.flush();os.fsync(f.fileno())
        os.chmod(temp,0o600);os.replace(temp,path)
        d=os.open(root,os.O_DIRECTORY);os.fsync(d);os.close(d)
    finally:Path(temp).unlink(missing_ok=True)


def run(root,state,expected_model,*,now=None,resource_check=resources_ok,model_check=model_id_digest,generate=infer):
    now=now or datetime.now(timezone.utc)
    state=private_state(state)
    lock_fd=os.open(state_file(state,'lock'),os.O_CREAT|os.O_NOFOLLOW|os.O_RDWR,0o600)
    with os.fdopen(lock_fd,'r+') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return 'busy'
        ledger=state_file(state,'observations.json')
        if ledger.exists():
            if ledger.stat().st_size>16*1024*1024:raise ValueError('ledger too large')
            records=json.loads(ledger.read_text())
            if not isinstance(records,list) or any(not isinstance(x,dict) or not isinstance(x.get('identity_hash'),str) or not isinstance(x.get('day'),str) for x in records):raise ValueError('ledger invalid')
        else:records=[]
        day=now.date().isoformat()
        if sum(x['day']==day for x in records)>=MAX_PER_DAY:return 'daily_budget'
        if not resource_check():return 'resource_guard'
        key_file=state_file(state,'identity.key')
        if not key_file.exists():
            fd=os.open(key_file,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            with os.fdopen(fd,'wb') as f:f.write(secrets.token_bytes(32));f.flush();os.fsync(f.fileno())
        key=key_file.read_bytes()
        if len(key)!=32:raise ValueError('bad identity key')
        seen={x['identity_hash'] for x in records}
        try:
            for identity,snippet in batch_candidates(root,now):
                digest=hmac.new(key,identity.encode(),hashlib.sha256).hexdigest()
                if digest not in seen:break
            else:return 'no_approved_samples'
        except (OSError,ValueError):return 'source_unavailable'
        pid,model=model_check()
        if not MODEL_DIGEST.fullmatch(model) or not hmac.compare_digest(model,expected_model):return 'model_identity_mismatch'
        if not resource_check():return 'resource_guard'
        # Reserve before invoking Qwen. Crash/timeout consumes the daily budget
        # and the identity permanently, preventing duplicate model requests.
        record={'day':day,'identity_hash':digest,'model_id_hash':model,'policy':POLICY,'status':'reserved','label':'unknown','abstention':True,'confidence':None}
        records.append(record);write_state(state,records)
        try:
            label,abstention=generate(pid,snippet)
            if label not in CLASSES or type(abstention) is not bool:raise ValueError('bad model response')
            record.update(status='advisory',label=label,abstention=bool(abstention or label=='unknown'))
        except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):record['status']='inference_failed'
        write_state(state,records)
        return record['status']


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,default=Path('/opt/geoestate'))
    p.add_argument('--state',type=Path,default=Path('/var/lib/geoestate-qwen-shadow'))
    p.add_argument('--expected-model-id-sha256',default=os.getenv('GEOESTATE_QWEN_MODEL_ID_SHA256',''))
    p.add_argument('--probe',action='store_true',help='Read-only endpoint identity; no generation or state changes')
    a=p.parse_args()
    try:
        if a.probe:print('endpoint_model_id_sha256='+model_id_digest()[1]);return 0
        if not MODEL_DIGEST.fullmatch(a.expected_model_id_sha256):raise ValueError('pin expected model ID')
        print(run(a.root,a.state,a.expected_model_id_sha256,now=datetime.now(timezone.utc)))
        return 0
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):
        # Never output exception details; may include raw source text.
        print('shadow_unavailable')
        return 1

if __name__=='__main__':raise SystemExit(main())
