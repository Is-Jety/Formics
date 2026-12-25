import hashlib, json, os, re, subprocess, shutil
from pathlib import Path

def require(ok, why):
    if not ok:
        error=ValueError(why)
        # Controller-authored refusal text, safe to show the lead (see bridge.explain).
        error.refusal=True
        raise error

def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(',',':'))

def digest(value):
    return hashlib.sha256(value if isinstance(value,bytes) else encode(value).encode()).hexdigest()

def git(root,*args,optional=False):
    p=subprocess.run(['git','--no-optional-locks','-c','core.hooksPath=NUL' if os.name=='nt' else 'core.hooksPath=/dev/null',
                      '-c','core.fsmonitor=false','-C',str(root),*args],capture_output=True,timeout=60,
                     # A console-less process (the background runner) would otherwise open a terminal
                     # window for every git call.
                     creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if p.returncode and optional:
        return ''
    require(not p.returncode,'Git failed: '+p.stderr.decode(errors='replace')[:250])
    return p.stdout.decode().rstrip('\n')

def binding(root):
    root=Path(root).resolve(strict=True)
    require(Path(git(root,'rev-parse','--show-toplevel')).resolve()==root,'Select repository root')
    require((root/'.git').is_dir(),'Use primary checkout')
    return dict(repo=str(root),branch=git(root,'symbolic-ref','HEAD'),
                identity=os.stat(root/'.git').st_ino,base=git(root,'rev-parse','--verify','HEAD',optional=True))

def check(b):
    current=binding(b['repo'])
    require(all(current[k]==b[k] for k in ('repo','branch','identity')),'Repository binding changed')
    if b['base']:
        git(b['repo'],'merge-base','--is-ancestor',b['base'],'HEAD')
    return current['base']

def manifest(root,*,rust_outputs=False):
    paths=git(root,'ls-files','-z','--modified','--others','--exclude-standard').split('\0')
    data={}
    for name in set(paths)-{''}:
        if name.startswith('graphify-out/'):         # the code graph (codegraph.py): made from the code, so never a change of the project
            continue
        if rust_outputs and (name.startswith('target/') or name=='Cargo.lock'):
            continue
        p=Path(root)/name
        require(p.resolve().is_relative_to(root) and not p.is_symlink(),'Unsafe dirty path')
        data[name]=digest(p.read_bytes()) if p.is_file() else 'deleted'
    return dict(head=git(root,'rev-parse','--verify','HEAD',optional=True),
                index=digest(git(root,'ls-files','-s','-z')),dirty=data)

def scoped(root,name):
    root=Path(root).resolve()
    require(re.fullmatch(r'[\w./-]+',name) and not name.startswith('/'),'Invalid path')
    p=root
    for part in name.split('/'):
        require(part and not part.startswith('.') and not part.endswith('.') and not Path(part).is_reserved()
                and part.lower() not in ('node_modules','__pycache__'),'Restricted path')
        p=p/part
        require(not p.is_symlink() and not p.is_junction() and p.resolve().is_relative_to(root),'Path escape')
    require(not p.exists() or (p.is_file() and p.stat().st_nlink==1),'Unsafe file')
    return p

def source(root,name):
    p=scoped(root,name)
    require(p.parent.is_dir(),'Missing parent directory')
    require(not git(root,'check-ignore','--no-index','--',name,optional=True),'Ignored file')
    if not p.exists():
        require(not git(root,'ls-files','--',name) and not git(root,'status','--porcelain','--',name),
                'Preserve a pending deletion')
        return None
    require(git(root,'ls-files','--error-unmatch','--',name,optional=True) and
            not git(root,'status','--porcelain','--',name),'Preserve uncommitted work')
    require(p.stat().st_size<=65536,'Scope too large')
    return p.read_bytes()

def install(root,name,raw,original,op):
    """Only create or replace an explicitly reviewed clean tracked file."""
    p=scoped(root,name)
    prior=source(root,name)
    require((digest(prior) if prior is not None else None)==original,'Source changed')
    if prior is None:
        with p.open('xb') as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        return
    tmp=p.with_name('.hads-'+op)
    with tmp.open('xb') as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    shutil.copymode(p,tmp)
    require(scoped(root,name).read_bytes()==prior,'Source changed before replacement')
    os.replace(tmp,p)

def tree(root,skip_links=False):
    root=Path(root)
    result={}
    for p in root.rglob('*'):
        if skip_links and p.is_relative_to(root/'.git'/'worktrees'):
            continue
        require(not p.is_symlink() and not p.is_junction(),'Backup needs review of linked files')
        if p.is_file():
            result[p.relative_to(root).as_posix()]=file_hash(p)
    return result

def copy_verified(src,dest,skip_links=False):
    before=tree(src,skip_links)
    def ignore(folder,names):
        return ['worktrees'] if skip_links and Path(folder)==Path(src)/'.git' else []
    shutil.copytree(src,dest,symlinks=True,ignore=ignore)
    require(before==tree(dest)==tree(src,skip_links),'Snapshot changed during copy')
    return before

def file_hash(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()
