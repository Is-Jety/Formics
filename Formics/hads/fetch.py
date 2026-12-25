"""Repository fetch from the web (phase 5 of docs/EXTERNAL-TOOLS.md).

Two operator-confirmed network steps, both started only from Monitor > Tools:
  1. resolve()  asks the host's API which commit a branch, tag or SHA means, plus size and licence.
  2. download() fetches that exact commit as a zip archive and extracts it read-only into
                state/_vendor/<owner>-<repo>-<sha12>/, with a manifest of file hashes and a report.

No git process runs: no hooks, submodules, LFS or credentials. Nothing from the repository is executed
(no install, build or post-fetch scripts). Extraction refuses absolute paths, '..', links and archives
over the size or file-count limits. The report lists licence files, languages, binaries, build scripts
and files that look like secrets (by name only). A fetched repository becomes a 'repo' capability that
the operator enrolls per project, after which the lead can read its files with hads_repo_read."""
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from .context import safe
from .workspace import require

HOSTS={'github.com'}
API='https://api.github.com'
CODELOAD='https://codeload.github.com'
MAX_ZIP=300<<20
MAX_FILES=60000
MAX_TOTAL=2<<30
TIMEOUT=60
BINARY=('.exe','.dll','.so','.dylib','.a','.lib','.obj','.o','.bin','.jar','.class','.pyd','.node','.wasm')
BUILD=('CMakeLists.txt','SConstruct','Makefile','build.rs','setup.py','pyproject.toml','package.json','meson.build',
       'build.gradle','Cargo.toml','configure','build.sh','build.bat','install.sh')
LICENSE=re.compile(r'(?i)^(license|licence|copying|unlicense)(\.\w+)?$')
LANG={'.c':'C','.h':'C/C++','.cpp':'C++','.cc':'C++','.hpp':'C++','.rs':'Rust','.py':'Python','.js':'JavaScript',
      '.ts':'TypeScript','.cs':'C#','.gd':'GDScript','.go':'Go','.java':'Java','.glsl':'GLSL','.hlsl':'HLSL',
      '.lua':'Lua','.zig':'Zig','.swift':'Swift','.kt':'Kotlin','.m':'Objective-C','.mm':'Objective-C++'}


def parse(url):
    """https://github.com/owner/repo[.git][/tree/ref] -> (owner, repo, ref or None)."""
    m=re.fullmatch(r'https://([A-Za-z0-9.-]+)/([A-Za-z0-9_.-]{1,100})/([A-Za-z0-9_.-]{1,100}?)(?:\.git)?(?:/tree/([\w./-]{1,200}))?/?',
                   (url or '').strip())
    require(m,'Use an https://github.com/owner/repo address')
    host,owner,repo,ref=m.groups()
    require(host.lower() in HOSTS,'Host not allowed: '+host)
    require(not re.fullmatch(r'\.+',owner) and not re.fullmatch(r'\.+',repo) and '..' not in (ref or ''),'Invalid repository address')
    return owner,repo,ref


def _get(url,limit,accept='application/json'):
    req=urllib.request.Request(url,headers={'User-Agent':'hads-fetch','Accept':accept})
    with urllib.request.urlopen(req,timeout=TIMEOUT) as r:
        data=r.read(limit+1)
    require(len(data)<=limit,'Download larger than the limit')
    return data


def resolve(url,ref=None):
    """Network step 1. Returns what the operator confirms before any download."""
    owner,repo,in_url=parse(url)
    ref=ref or in_url
    meta=json.loads(_get(f'{API}/repos/{owner}/{repo}',2<<20))
    ref=ref or meta.get('default_branch') or 'main'
    require(re.fullmatch(r'[\w./-]{1,200}',ref),'Invalid branch, tag or commit')
    commit=json.loads(_get(f'{API}/repos/{owner}/{repo}/commits/{ref}',4<<20))
    sha=commit.get('sha','')
    require(re.fullmatch(r'[0-9a-f]{40}',sha),'The host did not return a commit')
    return dict(owner=owner,repo=repo,ref=ref,sha=sha,url=f'https://github.com/{owner}/{repo}',
                size_kb=meta.get('size'),license=(meta.get('license') or {}).get('spdx_id'),
                description=(meta.get('description') or '')[:300],archived=bool(meta.get('archived')),
                default_branch=meta.get('default_branch'),resolved=time.time())


def folder_for(home,info):
    return Path(home)/'_vendor'/f"{info['owner']}-{info['repo']}-{info['sha'][:12]}"


def download(home,info,max_zip=MAX_ZIP):
    """Network step 2: the confirmed commit only. Returns the catalog entry for the repository."""
    require(re.fullmatch(r'[0-9a-f]{40}',info.get('sha','')),'Resolve the repository first')
    dest=folder_for(home,info)
    if (dest/'manifest.json').is_file():
        return entry(dest)
    data=_get(f"{CODELOAD}/{info['owner']}/{info['repo']}/zip/{info['sha']}",max_zip,'application/zip')
    with tempfile.TemporaryDirectory(prefix='hads-fetch-') as tmp:
        archive=Path(tmp)/'repo.zip'
        archive.write_bytes(data)
        staging=Path(tmp)/'files'
        files=extract(archive,staging)
        report=inspect(staging,files)
        report.update(source=dict(info,archive_sha256=hashlib.sha256(data).hexdigest()),fetched=time.time())
        dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.move(str(staging),str(dest/'files'))
    (dest/'report.json').write_text(json.dumps(report,indent=1,sort_keys=True),encoding='utf8')
    (dest/'manifest.json').write_text(json.dumps(files,indent=0,sort_keys=True),encoding='utf8')
    for p in dest.rglob('*'):
        if p.is_file():
            os.chmod(p,stat.S_IREAD)    # read-only: fetched code is reference material
    return entry(dest)


def extract(archive,dest):
    """Safe extraction. Returns {relative path: sha256}. Refuses anything unsafe or oversized."""
    files={}
    total=0
    with zipfile.ZipFile(archive) as z:
        members=z.infolist()
        require(len(members)<=MAX_FILES,'Too many files')
        roots={m.filename.split('/',1)[0] for m in members}
        require(len(roots)==1,'Unexpected archive layout')
        for m in members:
            name=m.filename.split('/',1)[1] if '/' in m.filename else ''
            if not name or m.is_dir():
                continue
            mode=(m.external_attr>>16)&0o170000
            if mode==0o120000:
                continue    # symbolic link: never recreated
            rel=PurePosixPath(name)
            require(not rel.is_absolute() and '..' not in rel.parts and not re.match(r'^[A-Za-z]:',name)
                    and all(p and not p.endswith(('.',' ')) for p in rel.parts),'Unsafe path in archive: '+name[:80])
            total+=m.file_size
            require(total<=MAX_TOTAL,'Archive too large when extracted')
            out=dest/Path(*rel.parts)
            out.parent.mkdir(parents=True,exist_ok=True)
            h=hashlib.sha256()
            with z.open(m) as src,open(out,'xb') as f:
                for chunk in iter(lambda:src.read(1<<20),b''):
                    h.update(chunk)
                    f.write(chunk)
            files[name]=h.hexdigest()
    return files


def inspect(root,files):
    """Facts for the operator. Never executes or imports anything."""
    langs={}
    binaries=[]
    builds=[]
    licenses=[]
    secrets=[]
    size=0
    for name in files:
        p=root/Path(*PurePosixPath(name).parts)
        n=p.stat().st_size
        size+=n
        base=PurePosixPath(name).name
        ext=PurePosixPath(name).suffix.lower()
        if ext in LANG:
            langs[LANG[ext]]=langs.get(LANG[ext],0)+1
        if LICENSE.match(base):
            licenses.append(name)
        if base in BUILD:
            builds.append(name)
        with p.open('rb') as source:
            head=source.read(4)
        if ext in BINARY or head[:2]==b'MZ' or head==b'\x7fELF':
            binaries.append(name)
        elif n<=1<<20:
            try:
                safe(p.read_text(encoding='utf8'))
            except UnicodeDecodeError:
                pass
            except ValueError:
                secrets.append(name)
    return dict(files=len(files),bytes=size,languages=dict(sorted(langs.items(),key=lambda kv:-kv[1])[:8]),
                licenses=licenses[:10],binaries=binaries[:50],binary_count=len(binaries),build_scripts=builds[:50],
                possible_secrets=secrets[:50],submodules='.gitmodules' in files)


def entry(dest):
    """Catalog entry for a fetched repository (kind 'repo'); pinned by its manifest file."""
    from .capabilities import file_hash
    report=json.loads((dest/'report.json').read_text(encoding='utf8'))
    src=report['source']
    manifest=dest/'manifest.json'
    st=manifest.stat()
    return dict(id='repo-'+src['owner'].lower()+'-'+src['repo'].lower()+'-'+src['sha'][:12],
                name=f"{src['owner']}/{src['repo']}",kind='repo',family='repo',path=str(manifest),size=st.st_size,
                mtime=int(st.st_mtime),sha256=file_hash(manifest),version=src['sha'][:12],data_policy='local',
                operations=['read files (hads_repo_read)','reference in briefs','vendor through a reviewed amendment (planned)',
                            'build in the sandbox (planned)'],
                source=dict(origin=src['url'],commit=src['sha'],ref=src['ref'],license=src.get('license')),
                report={k:report[k] for k in ('files','bytes','languages','licenses','binary_count','build_scripts',
                                              'possible_secrets','submodules')},scanned=time.time())


def read(s,args):
    """hads_repo_read: {"repo": name} lists files; add "path" for one text file (numbered lines)."""
    from . import capabilities
    require(isinstance(args,dict) and 'repo' in args and set(args)<={'repo','path','prefix'},'Supply repo and optionally path or prefix')
    ok=capabilities.health(s)
    hits=[e for k,e in capabilities.view(s)['enrolled'].items() if e.get('kind')=='repo' and args['repo'] in (k,e['name'])]
    require(len(hits)==1,'Unknown repository. Use a name from hads_capabilities')
    e=hits[0]
    require(ok.get(e['id'])=='ok','The repository changed since enrollment')
    root=Path(e['path']).parent
    files=json.loads(Path(e['path']).read_text(encoding='utf8'))
    if 'path' not in args:
        prefix=args.get('prefix','')
        require(isinstance(prefix,str),'prefix must be text')
        names=sorted(n for n in files if n.startswith(prefix))
        return dict(repo=e['name'],commit=e['source']['commit'],license=e['source'].get('license'),
                    files=len(names),listing=names[:400],truncated=len(names)>400)
    name=args['path']
    require(isinstance(name,str) and name in files,'Unknown file')
    raw=(root/'files'/Path(*PurePosixPath(name).parts)).read_bytes()
    require(hashlib.sha256(raw).hexdigest()==files[name],'File changed since the fetch')
    try:
        text=raw.decode('utf8')
    except UnicodeDecodeError:
        return dict(repo=e['name'],path=name,note='Binary file, not shown')
    try:
        safe(text)
    except ValueError:
        return dict(repo=e['name'],path=name,note='Withheld: the file may contain a credential')
    lines=text.splitlines()
    shown='\n'.join(f'{i:5} {l}' for i,l in enumerate(lines[:1500],1))[:60000]
    return dict(repo=e['name'],path=name,lines=len(lines),text=shown,truncated=len(lines)>1500 or len(shown)>=60000)
