#!/usr/bin/env python3
"""Guarded static release. No removal of older assets, no data/model/service edits.

Input is a verified unpacked release bundle with SHA256SUMS.json mapping
relative asset paths to actual SHA-256. Runtime-managed atlas data is preserved.
Stage all assets atomically, change index last; rollback only to this release's
verified prior state and refuse to overwrite a newer release.
"""
from __future__ import annotations
import argparse, hashlib, json, os, re, shutil, tempfile
from pathlib import Path, PurePosixPath

PRESERVE = {'engels-atlas.json', 'engels-market-archive.json'}

def checked_locations(dist, release, root=None):
    if (dist/'locations').exists() or root is not None and (root/'locations').exists():
        from verify_locations import verify
        return verify(release/'district_boundaries', dist/'locations')
    return None


def sha(path):
    with path.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()

def relative(value):
    p=PurePosixPath(value)
    if p.is_absolute() or any(x in ('.','..','') for x in p.parts) or str(p)!=value or '\\' in value or not p.parts: raise ValueError('unsafe path')
    return Path(*p.parts)

def safe(root, rel):
    p=root/relative(rel)
    if not p.resolve().is_relative_to(root.resolve()) or any(x.is_symlink() for x in (p,*p.parents) if x == root or x.is_relative_to(root)):raise ValueError('unsafe symlink: '+rel)
    return p

def atomic(source, target):
    target.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.geoestate-publish-',dir=target.parent)
    try:
        with os.fdopen(fd,'wb') as out,source.open('rb') as inp:
            shutil.copyfileobj(inp,out);out.flush();os.fsync(out.fileno())
        os.chmod(tmp,0o644);os.replace(tmp,target)
    finally:Path(tmp).unlink(missing_ok=True)

def prepare(dist):
    files={p.relative_to(dist).as_posix():sha(p) for p in dist.rglob('*') if p.is_file() and not p.is_symlink()}
    if 'index.html' not in files:raise ValueError('missing index')
    return files

def restore(root, release, state, *, require_new):
    if require_new and sha(root/'index.html')!=state['new_index']:raise ValueError('a different release is active; refusing rollback')
    for key in [k for k in state['files'] if k!='index.html']+['index.html']:
        row=state['files'][key];target=safe(root,key)
        if row['old'] is not None:
            old=safe(release/'before',key)
            if sha(old)!=row['old']:raise ValueError('backup mismatch '+key)
            atomic(old,target)
        elif target.is_file() and sha(target)==row['new']:
            # Older clients may have cached this new asset. Leave immutable new
            # assets in place; the rolled back index no longer references them.
            continue
    if sha(root/'index.html')!=state['old_index']:raise ValueError('rollback failed')

def publish(root, dist, release, expected):
    if sha(root/'index.html')!=expected:raise ValueError('current index differs from expected revision')
    checked_locations(dist,release,root)
    files=json.loads((release/'SHA256SUMS.json').read_text())
    if files!=prepare(dist):raise ValueError('release manifest mismatch')
    state={'old_index':expected,'new_index':files['index.html'],'files':{},'preserved':{}}
    before=release/'before';before.mkdir(mode=0o700)
    for key,digest in files.items():
        if not re.fullmatch('[0-9a-f]{64}',digest):raise ValueError('bad digest')
        src=safe(dist,key);target=safe(root,key)
        if sha(src)!=digest:raise ValueError('mismatch '+key)
        if key in PRESERVE and target.is_file():state['preserved'][key]=sha(target);continue
        old=sha(target) if target.is_file() else None
        state['files'][key]={'old':old,'new':digest}
        if old is not None:
            path=safe(before,key);path.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(target,path)
            if sha(path)!=old:raise ValueError('backup mismatch '+key)
    (release/'publication.json').write_text(json.dumps(state,indent=2,sort_keys=True))
    try:
        for key in [k for k in state['files'] if k!='index.html']+['index.html']:
            target=safe(root,key);atomic(safe(dist,key),target)
            if sha(target)!=state['files'][key]['new']:raise ValueError('publish mismatch '+key)
        for key,expected_hash in state['preserved'].items():
            if sha(safe(root,key))!=expected_hash:raise ValueError('runtime asset changed '+key)
    except BaseException:
        restore(root,release,state,require_new=False);raise
    return state

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('operation',choices=('manifest','publish','rollback'));p.add_argument('--root',type=Path,default=Path('/var/www/geoestate'));p.add_argument('--dist',type=Path);p.add_argument('--release',type=Path,required=True);p.add_argument('--expected-index');a=p.parse_args()
    if a.operation=='manifest':
        checked_locations(a.dist,a.release)
        (a.release/'SHA256SUMS.json').write_text(json.dumps(prepare(a.dist),sort_keys=True));return
    if a.operation=='publish':
        s=publish(a.root,a.dist,a.release,a.expected_index);print(json.dumps({'new_index':s['new_index'],'files':len(s['files']),'preserved':s['preserved']}));return
    restore(a.root,a.release,json.loads((a.release/'publication.json').read_text()),require_new=True);print('rollback verified')
if __name__=='__main__':main()
