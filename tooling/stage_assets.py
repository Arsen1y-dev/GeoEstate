#!/usr/bin/env python3
"""One-off root-only staging, no inference/systemd changes. Linux VPS only."""
import grp, os, stat, tempfile, shutil
from pathlib import Path

SRC=Path('/tmp/geoestate-llm-pilot.r3gHKF03')
DEST=Path('/opt/geoestate-qwen-local')
EXPECTED=1282439264


def vet(path, kind):
    s=path.lstat()
    if s.st_uid!=0 or s.st_mode & 0o022 or not kind(s.st_mode):
        raise ValueError(f'unsafe source metadata: {path.name}')
    return s


def link_regular(src, dst):
    s=vet(src,stat.S_ISREG)
    os.link(src,dst,follow_symlinks=False)
    t=dst.lstat()
    if (s.st_dev,s.st_ino,s.st_size)!=(t.st_dev,t.st_ino,t.st_size):
        raise ValueError('inode mismatch')


def link_directory(src,dst,gid):
    vet(src,stat.S_ISDIR)
    dst.mkdir(mode=0o750); os.chown(dst,0,gid)
    for child in src.iterdir():
        if child.is_symlink():
            target=os.readlink(child)
            if '/' in target or target in ('','.','..'): raise ValueError('unsafe runtime symlink')
            final=child.resolve(strict=True)
            if final.parent!=src: raise ValueError('runtime symlink escapes')
            vet(final,stat.S_ISREG)
            os.symlink(target,dst/child.name)
        else: link_regular(child,dst/child.name)


def main():
    if os.geteuid()!=0 or DEST.exists() or DEST.is_symlink(): raise ValueError('root and fresh destination required')
    gid=grp.getgrnam('nogroup').gr_gid
    vet(SRC,stat.S_ISDIR)
    model=vet(SRC/'qwen.gguf',stat.S_ISREG)
    if model.st_size!=EXPECTED or model.st_dev!=DEST.parent.stat().st_dev: raise ValueError('unexpected model size/filesystem')
    staged=Path(tempfile.mkdtemp(prefix='.geoestate-qwen-local-',dir=DEST.parent))
    try:
        os.chown(staged,0,gid); os.chmod(staged,0o750)
        link_regular(SRC/'qwen.gguf',staged/'qwen.gguf')
        for name in ('llama-b13093','runtime-deps'): link_directory(SRC/name,staged/name,gid)
        # Link to hard-coded root-owned source only. No chmod/chown on hardlinks!
        os.rename(staged,DEST)
    finally:
        if staged.exists(): shutil.rmtree(staged)
    print('staged_same_inode_assets; no model load or service alteration')


if __name__=='__main__': main()
