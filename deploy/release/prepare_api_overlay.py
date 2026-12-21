#!/usr/bin/env python3
"""Stage a tested release API archive into a new private directory (no runtime mutations)."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import tarfile


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def prepare(bundle: Path, release: Path):
    # No extra/untrusted paths or remote file lookups via manifest.
    expected = {}
    for line in (bundle/'SHA256SUMS').read_text().splitlines():
        m = re.fullmatch(r'([a-f0-9]{64}) [ *](dist.tar.gz|api.tar.gz|BUILD.txt)', line)
        if not m or m[2] in expected:
            raise ValueError('invalid bundle manifest')
        expected[m[2]] = m[1]
    if set(expected) != {'dist.tar.gz','api.tar.gz','BUILD.txt'}:
        raise ValueError('incomplete bundle manifest')
    for name, value in expected.items():
        p=bundle/name
        if p.is_symlink() or not p.is_file() or digest(p) != value:
            raise ValueError('bundle checksum mismatch')
    meta=dict(line.split('=',1) for line in (bundle/'BUILD.txt').read_text().splitlines())
    if not re.fullmatch(r'[a-f0-9]{40}', meta.get('commit','')):
        raise ValueError('invalid source commit')
    release=release.resolve()
    # Caller must supply a new, dedicated /var/lib/geoestate-releases/<...> on VPS.
    release.mkdir(mode=0o700)
    try:
        index={}
        total=0
        with tarfile.open(bundle/'api.tar.gz') as tar:
            for number,info in enumerate(tar,1):
                if number > 256: raise ValueError('too many API files')
                parts=PurePosixPath(info.name).parts
                if tuple(parts[:2]) not in (('ml_service','api'),) and not (parts==('ml_service',) and info.isdir()):
                    raise ValueError('non-API archive path')
                if any(v in ('.','..') for v in parts) or info.name.startswith('/') or not (info.isfile() or info.isdir()):
                    raise ValueError('unsafe API archive')
                if info.isdir():
                    continue
                rel=PurePosixPath(*parts[2:])
                total+=info.size
                if total > 12*1024*1024: raise ValueError('oversized API archive')
                if not rel.parts or rel.suffix not in {'.py','.js','.json','.geojson','.md'} or rel in index or info.size > 20*1024*1024:
                    raise ValueError('unexpected API file')
                f=tar.extractfile(info)
                output=release/'api'/Path(rel)
                output.parent.mkdir(parents=True,exist_ok=True)
                output.write_bytes(f.read())
                output.chmod(0o644)
                index[rel]=digest(output)
        if not all(PurePosixPath(name) in index for name in ('main.py','inference.py','schemas.py')):
            raise ValueError('API entry points missing')
        # Last Compose override changes one mount only; no service, volume, environment or image setup.
        # JSON string quoting is valid YAML and avoids shell interpolation.
        overlay={'services':{'ml_service':{'volumes':[{'type':'bind','source':str(release/'api'),'target':'/app/ml_service/api','read_only':True,'bind':{'create_host_path':False}}]}}}
        (release/'api-overlay.yml').write_text(json.dumps(overlay,indent=2)+'\n')
        (release/'api-manifest.json').write_text(json.dumps({
            'commit':meta['commit'],'archive_sha256':expected['api.tar.gz'],
            'files':{str(k):v for k,v in sorted(index.items(),key=lambda x:str(x[0]))}},indent=2,sort_keys=True)+'\n')
    except BaseException:
        # Keep failed staging directory as evidence, never remove an existing release.
        (release/'STAGING_FAILED').touch()
        raise
    print('staged API source only:',meta['commit'],len(index),'files')


if __name__=='__main__':
    args=argparse.ArgumentParser(description=__doc__)
    args.add_argument('bundle',type=Path);args.add_argument('release',type=Path)
    p=args.parse_args();prepare(p.bundle,p.release)
