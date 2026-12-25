"""Capability catalog, enrollment and requests (phase 1 of docs/EXTERNAL-TOOLS.md).

Scanning is operator-triggered and read-only. It checks standard install locations only (real installs
such as Unity, Unreal, Blender or toolchains). Operator-chosen search folders are optional and empty by
default. It reads version information from folder names and source files. It never executes
anything: no --version calls, no git commands, no installers.

Enrollment is per project and per operator decision. It pins each executable's size, mtime and
SHA-256. A changed file suspends the capability until the operator re-enrolls it. In phase 1,
enrolled capabilities are knowledge for the agents (what exists, which version, which build);
Formics does not run them yet. Operation templates are listed as planned.

Requests travel up the hierarchy: a worker or planning worker replies with HADS-NEED, the lead
answers or escalates, and only the operator enrolls or declines in Monitor > Tools."""
from . import resume
import glob
import hashlib
import json
import os
import re
import time
from pathlib import Path
from .context import safe
from .store import uid
from .workspace import require

NEED='HADS-NEED'
KINDS=('software','library','repo','asset-tool','engine','toolchain','installer','mcp-server')
MAX_NEEDS=200
TEMPLATES={
    'git':['status','diff','worktree (planned)'],
    'cmake':['configure','build target','run tests'],
    'msvc':['compile-only check','build'],
    'dotnet':['build','test'],
    'rust':['check','build','test'],
    'python':['syntax check','run tests'],
    'node':['syntax check'],
    'vscode':['open project for the operator'],
    'winget':['install pinned package (operator only)'],
    'blender':['render thumbnail','convert format','3D-to-sprite render'],
    'godot':['headless import','validate scripts and scenes','run headless tests','export release'],
    'unity':['batchmode compile check','run tests','build player'],
    'unreal':['build','cook','automation tests'],
}
OP_NOTE='Planned operations. Formics does not run this capability yet; it informs planning and assignments.'


# ---------------------------------------------------------------- scanning (read-only)

def _env(name,default=''):
    return os.environ.get(name,default)

def default_probes():
    """(name, kind, family, glob pattern) checked by a scan. Patterns only, nothing executed."""
    pf=_env('ProgramFiles',r'C:\Program Files')
    pf86=_env('ProgramFiles(x86)',r'C:\Program Files (x86)')
    local=_env('LOCALAPPDATA')
    home=str(Path.home())
    return [
        ('Git','vcs','git',pf+r'\Git\cmd\git.exe'),
        ('CMake','build-system','cmake',pf+r'\CMake\bin\cmake.exe'),
        ('MSVC C++','compiler','msvc',pf86+r'\Microsoft Visual Studio\*\*\VC\Tools\MSVC\*\bin\Hostx64\x64\cl.exe'),
        ('MSVC C++','compiler','msvc',pf+r'\Microsoft Visual Studio\*\*\VC\Tools\MSVC\*\bin\Hostx64\x64\cl.exe'),
        ('.NET SDK','sdk','dotnet',pf+r'\dotnet\dotnet.exe'),
        ('Rust (cargo)','toolchain','rust',home+r'\.cargo\bin\cargo.exe'),
        ('Python','runtime','python',local+r'\Programs\Python\Python3*\python.exe'),
        ('VS Code','editor','vscode',local+r'\Programs\Microsoft VS Code\Code.exe'),
        ('winget','package-manager','winget',local+r'\Microsoft\WindowsApps\winget.exe'),
        ('Blender','3d-tool','blender',pf+r'\Blender Foundation\Blender*\blender.exe'),
        ('Graphify','code-map','graphify',home+r'\.local\bin\graphify.exe'),
        ('Godot','engine','godot',pf+r'\Godot*\Godot*.exe'),
        ('Godot','engine','godot',local+r'\Programs\Godot*\Godot*.exe'),
        ('Unity','engine','unity',pf+r'\Unity\Hub\Editor\*\Editor\Unity.exe'),
        ('Unreal Editor','engine','unreal',pf+r'\Epic Games\UE_*\Engine\Binaries\Win64\UnrealEditor.exe'),
    ]

# Executables looked for inside operator-chosen search folders (source builds, portable installs).
SEARCH=[('godot','engine','godot*.exe'),('unreal','engine','UnrealEditor*.exe'),('unity','engine','Unity.exe'),
        ('blender','3d-tool','blender.exe')]
PRUNE={'node_modules','__pycache__','obj','thirdparty','target','appdata','site-packages','_backups','_rust_cache',
       '_rust_audio','_play_audio','objects','venv','build','intermediate','saved','deriveddatacache','library'}


def file_hash(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for chunk in iter(lambda:f.read(1<<20),b''):
            h.update(chunk)
    return h.hexdigest()


def _git_info(root):
    """Commit, branch and origin from .git files. No git process."""
    g=Path(root)/'.git'
    if not g.is_dir():
        return None
    info={}
    try:
        head=(g/'HEAD').read_text(encoding='utf8').strip()
        if head.startswith('ref: '):
            ref=head[5:]
            info['branch']=ref.rsplit('/',1)[-1]
            p=g/ref
            if p.is_file():
                info['commit']=p.read_text(encoding='utf8').strip()[:40]
            elif (g/'packed-refs').is_file():
                for line in (g/'packed-refs').read_text(encoding='utf8').splitlines():
                    if line.endswith(' '+ref):
                        info['commit']=line.split()[0]
        else:
            info['commit']=head[:40]
        cfg=(g/'config').read_text(encoding='utf8') if (g/'config').is_file() else ''
        m=re.search(r'\[remote "origin"\][^\[]*?url\s*=\s*(\S+)',cfg)
        if m:
            info['origin']=re.sub(r'//[^/@]+@','//',m.group(1))
    except (OSError,UnicodeDecodeError):
        pass
    return info


def _source_tree(exe):
    """For an engine binary inside a source checkout (e.g. a Godot fork), describe the checkout."""
    for parent in list(Path(exe).parents)[:4]:
        version=parent/'version.py'
        if (parent/'SConstruct').is_file() and version.is_file():
            fields=dict(re.findall(r'^(\w+)\s*=\s*"?([^"\n]*)"?',version.read_text(encoding='utf8',errors='replace'),re.M))
            out=dict(root=str(parent),engine=fields.get('name'),
                     version='.'.join(x for x in (fields.get('major'),fields.get('minor'),fields.get('patch')) if x),
                     status=fields.get('status'))
            git=_git_info(parent)
            if git:
                out.update(git)
            return out
    return None


def _version(family,path):
    p=str(path)
    patterns={'msvc':r'MSVC[\\/]([\d.]+)','python':r'Python(3\d+)','blender':r'Blender ([\d.]+)',
              'unity':r'Editor[\\/]([^\\/]+)[\\/]Editor','unreal':r'UE_([\d.]+)','godot':r'Godot_v(\d+(?:\.\d+)*)'}
    m=re.search(patterns.get(family,r'$^'),p)
    if m:
        return m.group(1)
    if family=='dotnet':
        sdks=sorted(x.name for x in (Path(path).parent/'sdk').glob('*') if x.is_dir() and x.name[0].isdigit())
        return sdks[-1] if sdks else ''
    if family=='rust':
        chains=sorted(x.name for x in (Path.home()/'.rustup'/'toolchains').glob('*') if x.is_dir())
        return ', '.join(chains)[:120]
    return ''


def describe(name,kind,family,path):
    p=Path(path)
    st=p.stat()
    try:
        sha=file_hash(p)
    except OSError:
        # e.g. Windows app execution aliases (WindowsApps\winget.exe) cannot be read. Listed, not enrollable.
        sha=None
    entry=dict(name=name,kind=kind,family=family,path=str(p),size=st.st_size,mtime=int(st.st_mtime),
               sha256=sha,version=_version(family,p),data_policy='local',
               operations=TEMPLATES.get(family,[]),scanned=time.time())
    src=_source_tree(p)
    if src:
        entry['source']=src
        entry['version']=src.get('version') or entry['version']
        flags=[f for f in ('editor','template','double','debug','release','console') if f in p.name.lower()]
        entry['build']=flags
        entry['name']=f"{name} ({Path(src['root']).name}, source build)"
    entry['id']=family+'-'+hashlib.sha256(str(p).lower().encode()).hexdigest()[:10]
    return entry


def scan(home,roots=None,probes=None,depth=5):
    """Read-only. Returns and saves the catalog in state/_tools/catalog.json."""
    found={}
    for name,kind,family,pattern in (probes if probes is not None else default_probes()):
        for path in sorted(glob.glob(pattern)):
            try:
                if Path(path).is_file():
                    e=describe(name,kind,family,path)
                    found[e['id']]=e
            except OSError:
                continue
    import fnmatch
    for root in roots if roots is not None else load_roots(home):
        base=Path(root)
        if not base.is_dir():
            continue
        for folder,dirs,files in os.walk(base):
            level=len(Path(folder).relative_to(base).parts)
            # Prune: never descend into caches, VCS data or build trees, and stop at depth.
            dirs[:]=[] if level>=depth else [d for d in dirs if d.lower() not in PRUNE and not d.startswith('.')]
            for f in files:
                for family,kind,pattern in SEARCH:
                    if fnmatch.fnmatch(f.lower(),pattern.lower()) and not f.lower().endswith('.console.exe'):
                        try:
                            e=describe(family.title(),kind,family,Path(folder)/f)
                        except OSError:
                            continue
                        found[e['id']]=e
    catalog=dict(scanned=time.time(),items=found)
    folder=Path(home)/'_tools'
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'catalog.json').write_text(json.dumps(catalog,indent=1,sort_keys=True),encoding='utf8')
    return catalog


def load_catalog(home):
    p=Path(home)/'_tools'/'catalog.json'
    if not p.is_file():
        return dict(scanned=None,items={})
    return json.loads(p.read_text(encoding='utf8'))


def load_roots(home):
    p=Path(home)/'_tools'/'search.json'
    if p.is_file():
        return [r for r in json.loads(p.read_text(encoding='utf8')) if isinstance(r,str)]
    # No default search folders: other projects on this computer are not a resource pool. Software
    # built from source is fetched and built per project (declared in the design's TOOLCHAIN section).
    return []


def save_roots(home,roots):
    require(isinstance(roots,list) and len(roots)<=16 and all(isinstance(r,str) and Path(r).is_absolute() for r in roots),
            'Use up to 16 absolute folders')
    folder=Path(home)/'_tools'
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'search.json').write_text(json.dumps(roots,indent=1),encoding='utf8')


def add_path(home,path,name,family):
    """Operator adds an executable the scan did not find (e.g. a portable or custom build)."""
    p=Path(path)
    require(p.is_absolute() and p.is_file() and p.suffix.lower()=='.exe','Choose an existing .exe file')
    require(re.fullmatch(r'[A-Za-z0-9 ._()+-]{1,60}',name or ''),'Name: 1-60 letters, digits and simple punctuation')
    family=family if family in TEMPLATES else 'other'
    e=describe(name,'engine' if family in ('godot','unity','unreal') else 'software',family,p)
    catalog=load_catalog(home)
    catalog['items'][e['id']]=e
    folder=Path(home)/'_tools'
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'catalog.json').write_text(json.dumps(catalog,indent=1,sort_keys=True),encoding='utf8')
    return e


# ---------------------------------------------------------------- enrollment (operator, per project)

def view(s):
    return s.get('capabilities') or dict(enrolled={},requests={})

def state(s):
    return s.setdefault('capabilities',dict(enrolled={},requests={}))

def enroll(store,entry,roles=('lead','manager','worker','planner'),notes='',request=None):
    """Operator only. Pins the file and optionally resolves a request with it."""
    require(entry.get('sha256'),'This entry cannot be read for pinning (e.g. a Windows app alias). Add the real executable instead')
    require(Path(entry['path']).is_file(),'File not found. Scan again')
    require(file_hash(entry['path'])==entry['sha256'],'File changed since the scan. Scan again')
    note=safe((notes or '').strip())[:1000]
    with store.edit({'enroll':entry['id']},'operator',acquire=True) as s:
        from . import notices
        notices.add(s,'capability',f"Enrolled {entry['name']} ({entry['id']})")
        c=state(s)
        c['enrolled'][entry['id']]=dict(entry,roles=list(roles),approval='per-call',notes=note,enrolled=time.time())
        if request:
            _resolve(s,request,'enrolled','Capability enrolled: '+entry['name']+(' · '+note if note else ''))

def remove(store,cid):
    with store.edit({'unenroll':cid},'operator',acquire=True) as s:
        require(cid in state(s)['enrolled'],'Not enrolled')
        del state(s)['enrolled'][cid]

def health(s):
    """{id: 'ok'|'changed'|'missing'} using size and mtime only (cheap; hashing happens on enroll)."""
    out={}
    for k,e in view(s)['enrolled'].items():
        if e.get('builtin'):
            # Built-in synthetic fixture capabilities (worker_tools) have no file to pin.
            out[k]='ok'
            continue
        try:
            st=Path(e['path']).stat()
            out[k]='ok' if (st.st_size,int(st.st_mtime))==(e['size'],e['mtime']) else 'changed'
        except OSError:
            out[k]='missing'
    return out

def grant_role(t):
    """Enrollment roles name lead, manager, worker and planner. Helpers (split or planned children) write
    files exactly as workers do, so they use worker grants. 3.22.0: before this, helpers saw no enrolled
    software and could never be offered a media tool."""
    role=t.get('role','worker')
    return 'worker' if role=='helper' else role


def listing(s,role=None):
    """Short lines for prompts and status: enrolled and healthy capabilities only."""
    ok=health(s)
    lines=[]
    for k,e in sorted(view(s)['enrolled'].items(),key=lambda kv:kv[1]['name']):
        if ok.get(k)!='ok' or (role and role not in e['roles']):
            continue
        src=e.get('source') or {}
        if e.get('kind')=='repo':
            extra=f" · repository {src.get('origin','')} @ {src.get('commit','')[:12]} · licence {src.get('license') or 'unknown'} · read with hads_repo_read"
        else:
            extra=(f" · {src.get('engine')} {src.get('version')} fork {src.get('origin','')} @ {src.get('commit','')[:10]} · build {'+'.join(e.get('build',[]))}"
                   if src else '')
        lines.append(f"{e['name']} {e.get('version','')}".strip()+extra+(' · '+e['notes'] if e.get('notes') else ''))
    return lines


# ---------------------------------------------------------------- requests (agents → lead → operator)

def parse_need(content,*,media=False):
    """HADS-NEED followed by one JSON object. Returns a clean request or raises ValueError."""
    body=content.strip()[len(NEED):].strip()
    m=re.fullmatch(r'```[A-Za-z0-9_-]*\s*\n(.*?)\n?```',body,re.S)
    if m:
        body=m.group(1)
    try:
        item=json.loads(body)
    except ValueError:
        raise ValueError('Invalid capability request') from None
    allowed={'kind','name','why','source','alternatives','blocking','version','access','cost'}
    if media:
        allowed.add('media')
    require(isinstance(item,dict) and {'name','why'}<=set(item)<=allowed,'Invalid capability request')
    kind=item.get('kind','software')
    require(kind in KINDS,'Invalid capability request')
    out=dict(kind=kind)
    for field,n in (('name',120),('why',2000),('source',400),('alternatives',1000)):
        v=item.get(field,'')
        require(isinstance(v,str) and len(v)<=n and (v.strip() or field not in ('name','why')),'Invalid capability request')
        out[field]=safe(v.strip())
    out['blocking']=bool(item.get('blocking',True))
    for field,n in (('version',60),('access',200)):
        if field in item:
            v=item.get(field)
            require(isinstance(v,str) and 0<len(v)<=n and v.strip(),'Invalid capability request')
            out[field]=safe(v.strip())
    if 'cost' in item:
        c=item.get('cost')
        require(isinstance(c,(int,float)) and not isinstance(c,bool) and 0<=c<=5,'Invalid capability request')
        out['cost']=float(c)
    if 'media' in item:
        spec=item['media']
        require(kind=='asset-tool' and isinstance(spec,dict) and set(spec)=={'operation','path'}
                and isinstance(spec['operation'],str) and re.fullmatch(r'[\w.-]{1,64}',spec['operation'])
                and isinstance(spec['path'],str) and len(spec['path'])<=120,
                'Supply a media operation and project output path')
        out['media']=spec
    return out

def record_need(s,origin,item,role):
    """Inside a ledger transaction: merge into an open request with the same name, else create one."""
    c=state(s)
    require(len(c['requests'])<MAX_NEEDS,'Too many capability requests')
    key=re.sub(r'\W+','-',item['name'].lower()).strip('-')
    if item.get('media'):
        # Never merge independent output requests by tool name.
        key='media:'+uid()
    for rid,r in c['requests'].items():
        if r['key']==key and r['status'] in ('open','escalated'):
            if origin not in r['tasks']:
                r['tasks'].append(origin)
            r['notes'].append(dict(origin=origin,why=item['why'][:400]))
            return rid
    rid=uid()
    c['requests'][rid]=dict(id=rid,key=key,status='open',created=time.time(),tasks=[origin],role=role,
                            notes=[dict(origin=origin,why=item['why'][:400])],**item)
    return rid

def _resume(s,origins,note):
    from . import planning
    for o in origins:
        if o.startswith('design:'):
            j=planning.jobs(s).get(o[7:])
            if j and j['status']=='blocked':
                j.update(status='ready',reason='Capability decision',capability_note=note)
        else:
            t=s['tasks'].get(o)
            if t and t['status']=='blocked' and t.get('reason','').startswith('Needs capability'):
                t.update(status='ready',reason='Capability decision',capability_note=note)

def _resolve(s,rid,status,note):
    r=state(s)['requests'].get(rid)
    require(r and r['status'] in ('open','escalated'),'Request is not open')
    require(not r.get('media') or status!='enrolled','This tool is already enrolled. Review the requested operation.')
    r.update(status=status,note=note,ended=time.time())
    _resume(s,r['tasks'],note)

def lead_answer(store,s,args):
    """hads_capability_answer: the lead resolves a worker request itself or escalates it."""
    require(isinstance(args,dict) and set(args)<={'request','action','note','source','alternatives'}
            and {'request','action','note'}<=set(args),'Supply request, action (answer|decline|escalate) and note')
    require(args['action'] in ('answer','decline','escalate'),'action is answer, decline or escalate')
    note=args['note']
    require(isinstance(note,str) and note.strip() and len(note)<=2000,'note: 1-2000 characters')
    safe(note)
    rid=_find(s,args['request'])
    with store.edit({'capability_answer':rid,'action':args['action']},'operator',acquire=True) as now:
        r=state(now)['requests'][rid]
        require(r['status']=='open','Request already handled')
        if args['action']=='escalate':
            require(not r.get('media'),'Use hads_asset with this request for operator review, or answer or decline it')
            for f in ('source','alternatives'):
                if f in args:
                    require(isinstance(args[f],str) and len(args[f])<=1000,f+' too long')
                    r[f]=safe(args[f])
            r.update(status='escalated',lead_note=note.strip(),escalated=time.time())
        else:
            _resolve(now,rid,'answered' if args['action']=='answer' else 'declined',note.strip())
    return rid

def match(request,entry):
    """Exact, related (requires confirmation), or unrelated."""
    name=request['name'].casefold().strip()
    tool=entry['name'].casefold().strip()
    version=str(entry.get('version') or '').casefold()
    if name in (tool,(tool+' '+version).strip()):
        return 'exact'
    first=re.split(r'\W+',tool)[0]
    return 'related' if first and re.search(r'\b'+re.escape(first)+r'\b',name) else 'other'


def local_catalog(store):
    return [e for e in load_catalog(store.folder.parent)['items'].values()
            if e.get('sha256') and e.get('data_policy')=='local' and e['kind'] not in ('repo','mcp-stdio')]


def for_lead(store,s):
    from .profiles import current
    result=summary(s)
    result.update({k:current(s)[k] for k in ('lead_design','lead_tools')})
    if result['lead_tools']:
        result['catalog']=[dict(name=e['name'],version=e.get('version'),kind=e['kind']) for e in local_catalog(store)[:80]]
    return result


def lead_request(store,s,args):
    """hads_capability_request: the lead itself asks the operator for a capability."""
    allowed={'kind','name','why','source','alternatives'}
    require(isinstance(args,dict) and {'name','why'}<=set(args)<=allowed,'Supply name and why, optionally kind, source, alternatives')
    item=parse_need(NEED+json.dumps(dict(args,blocking=False)))
    from . import profiles,succession
    matches=[]
    if profiles.current(s)['lead_tools'] and item['kind'] in ('software','engine','toolchain'):
        matches=[e for e in local_catalog(store) if match(item,e)=='exact'
                 and (item['kind']=='software' or item['kind']==e['kind'])]
    with store.edit({'capability_request':item['name'][:60]},'lead',acquire=True) as now:
        require(succession.epoch(now)==succession.epoch(s),'Lead changed')
        rid=record_need(now,'lead',item,'lead')
        r=state(now)['requests'][rid]
        r.update(status='escalated',lead_note=item['why'],escalated=time.time())
        if (len(matches)==1 and profiles.current(now)['lead_tools'] and r['role']=='lead'
                and r['tasks']==['lead'] and r['name']==item['name'] and r['kind']==item['kind']):
            e=matches[0]
            try:
                valid=Path(e['path']).is_file() and file_hash(e['path'])==e['sha256']
            except OSError:
                valid=False
            previous=state(now)['enrolled'].get(e['id'])
            if valid and (not previous or previous['sha256']==e['sha256']):
                if not previous:
                    state(now)['enrolled'][e['id']]=dict(e,roles=['lead','manager','worker','planner'],
                        approval='per-call',notes='Lead enrollment',enrolled=time.time(),approved_by='lead')
                r.update(approved_by='lead',lead_epoch=succession.epoch(now),entry=e['id'])
                _resolve(now,rid,'enrolled','Lead enrolled '+e['name']+' '+str(e.get('version') or ''))
    return rid


def manager_proposal(s,manager_id,item):
    """Inside a ledger transaction: record a bounded acquisition proposal from an active manager.

    Accepts only the existing capability-request fields (kind, name, why, source, alternatives) for
    non-media acquisition, validates the manager is an active assignment with a department envelope
    and that the request is within that envelope (department budget not exhausted; an already
    enrolled healthy exact match is not an acquisition; an enrolled tool outside the department's
    tools list needs an approved amendment), then records it through the existing request state
    with proposed_by='manager:<id>'. It routes to the lead/operator like a worker HADS-NEED;
    nothing is installed, enrolled, retried, amended or granted."""
    from . import departments
    tasks=s.get('tasks') or {}
    t=tasks.get(manager_id) if isinstance(manager_id,str) else None
    require(t and t.get('role')=='manager' and not t.get('retired') and t.get('status') not in ('failed','cancelled'),
            'Only an active manager assignment can propose an acquisition')
    d=t.get('department')
    require(isinstance(d,dict) and d.get('name'),'A manager needs a department envelope to propose an acquisition')
    require(isinstance(item,dict) and not item.get('media')
            and {'name','why'}<=set(item)<={'kind','name','why','source','alternatives','blocking','version','access','cost'},
            'Supply only the bounded capability request fields: kind, name, why, source, alternatives')
    kind=item.get('kind','software')
    require(kind in KINDS,'Invalid capability request')
    name=safe(str(item.get('name','')).strip())
    why=safe(str(item.get('why','')).strip())
    require(0<len(name)<=120 and 0<len(why)<=2000,'Supply a name (1-120) and why (1-2000 characters)')
    opts={}
    for field,n in (('source',400),('alternatives',1000),('version',60),('access',200)):
        if field in item and item[field] not in (None,''):
            v=item[field]
            require(isinstance(v,str) and 0<len(v)<=n,'Invalid '+field+' in proposal')
            opts[field]=safe(v.strip())
    if item.get('cost') is not None:
        c=item['cost']
        require(isinstance(c,(int,float)) and not isinstance(c,bool) and 0<=c<=5,'Invalid cost in proposal')
        opts['cost']=float(c)
    require(opts.get('source') or kind not in ('repo','installer','mcp-server'),
            'A repository, installer or MCP server proposal needs a source')
    scope=sorted(departments.subtree(s,manager_id)-{manager_id})
    require(scope,'The department has no assignments to scope the proposal to')
    allowed=departments.allowed_tools(s,t)
    allowed_ids=None if allowed is None else sorted(allowed)
    if 'budget' in d:
        spent=departments.spent(s,manager_id)
        require(round(spent,6)<float(d['budget']),
                f"Department {d['name']} budget is already reached (${float(d['budget']):.2f}); ask the lead to amend it before acquiring")
    enrolled=view(s)['enrolled']
    exact=[e for e in enrolled.values() if match({'name':name},e)=='exact']
    healthy=[e for e in exact if health(s).get(e.get('id'))=='ok']
    if healthy:
        e=healthy[0]
        if allowed is not None and e.get('id') not in allowed:
            raise ValueError("Already enrolled but outside this department's tools envelope ("
                             +str(e.get('name'))+'); ask the lead to amend the department')
        raise ValueError('Already enrolled and healthy ('+str(e.get('name'))
                         +'); use hads_capabilities or the existing tool instead of requesting acquisition')
    c=state(s)
    require(len(c['requests'])<MAX_NEEDS,'Too many capability requests')
    rid=record_need(s,manager_id,dict(opts,kind=kind,name=name,why=why,blocking=bool(item.get('blocking',True))),'manager')
    r=c['requests'][rid]
    r['proposal_terms']=dict(source=opts.get('source',''),version=opts.get('version',''),
                             access=opts.get('access',''),cost=opts.get('cost'))
    proposals=r.setdefault('acquisition_proposals',[])
    if not any(p.get('by')==manager_id for p in proposals):
        require(len(proposals)<8,'Too many manager acquisition proposals for this request')
        proposals.append(dict(by=manager_id,at=time.time(),department=d['name'],scope=scope,
                              kind=r.get('kind'),name=r.get('name'),reason=why[:400],
                              requested_version=opts.get('version',''),requested_access=opts.get('access',''),
                              requested_cost=opts.get('cost'),allowed_tools=allowed_ids,
                              re_enroll=[str(e.get('name')) for e in exact]))
    r['proposed_by']='manager:'+manager_id
    r.setdefault('manager_note',why[:400])
    r['proposal_scope']=dict(manager=manager_id,department=d['name'],assignments=scope)
    r['proposal_route']='manager -> lead -> operator'
    return rid


def manager_propose(store,manager_id,args):
    """Entry helper: validate trusted inputs, then record a manager-scoped acquisition proposal.

    Only kind, name, why, source and alternatives are accepted (no media arguments, paths, costs,
    commands or installers). Returns the request id. The lead/operator decides through existing
    request/enrollment paths; nothing is installed or enrolled here."""
    from .claude_project import check_project
    from .workspace import manifest
    from pathlib import Path
    require(isinstance(args,dict) and set(args)<={'kind','name','why','source','alternatives','version','access','cost'},
            'Supply only kind, name, why, source or alternatives')
    item=parse_need(NEED+json.dumps(dict(args,blocking=False)))
    before=store.read()
    check_project(store,before['id'],Path(before['binding']['repo']))
    require(manifest(before['binding']['repo'])==before['snapshot'],'Project changed outside Formics. Refresh before proposing.')
    with store.edit({'manager_acquisition':manager_id},'controller',acquire=True) as now:
        require(now['cursor']==before['cursor'],'Project changed. Refresh before proposing.')
        return manager_proposal(now,manager_id,item)


@resume.after('capability decision')
def operator_decide(store,rid,choice,note=''):
    """Monitor > Tools. 'declined' or 'deferred' with a note; enrolling resolves through enroll()."""
    require(choice in ('declined','deferred'),'Invalid decision')
    note=safe((note or '').strip())
    require(note and len(note)<=2000,'Supply 1-2000 characters for the lead and the requesting tasks')
    with store.edit({'capability_decision':rid,'choice':choice},'operator',acquire=True) as s:
        from . import notices
        notices.add(s,'capability',f"Capability request {rid[:8]}: {choice} · {note[:160]}")
        r=state(s)['requests'].get(rid)
        require(r and r['status']=='escalated','Request is not waiting for you')
        if choice=='declined':
            _resolve(s,rid,'declined','Operator declined: '+note)
        else:
            r.update(operator_note=note)

def _find(s,ref):
    require(isinstance(ref,str) and len(ref)>=6,'Unknown request')
    hits=[k for k in view(s)['requests'] if k.startswith(ref)]
    require(len(hits)==1,'Unknown request')
    return hits[0]

def _inputs(e):
    if e.get('kind') not in ('mcp-stdio','fake-media','fake-verification'):
        return None
    from . import tool_schema
    return {o:tool_schema.summary(e,o)[:400] for o in e.get('operations',[])[:8]}


def summary(s):
    ok=health(s)
    req=sorted(view(s)['requests'].values(),key=lambda r:r['created'])
    return dict(enrolled=[dict(id=k,name=e['name'],version=e.get('version',''),state=ok.get(k),
                               operations=e.get('operations',[]),source=e.get('source'),roles=e.get('roles',[]),
                               data_policy=e.get('data_policy'),estimated_cost=e.get('cost'),
                               inputs=_inputs(e))
                          for k,e in sorted(view(s)['enrolled'].items())],
                note='Run a Godot 4 project with hads_godot. The operations of other entries are plans only: Formics does not run them.'
                     if any(e.get('family')=='godot' for e in view(s)['enrolled'].values()) else OP_NOTE,
                requests=[dict(id=r['id'][:8],name=r['name'],kind=r['kind'],status=r['status'],tasks=r['tasks'],
                               why=r['why'][:200],note=r.get('note') or r.get('operator_note',''),
                               media=r.get('media'),job=r.get('job'),
                               proposed_by=((r.get('proposal') or {}).get('by') or r.get('proposed_by')),
                               acquisition=len(r.get('acquisition_proposals') or []) or None)
                          for r in req if r['status'] in ('open','escalated','submitted')]+
                         [dict(id=r['id'][:8],name=r['name'],status=r['status'],note=r.get('note',''))
                          for r in req if r['status'] not in ('open','escalated','submitted')][-6:])


def add_mcp(store,name,command,args,operations,data_policy,cost,timeout=120,notes='',request=None,expected_hash=None):
    """Operator only (Tools > By hand > Connect a tool server). Enrolls a local stdio MCP server for this
    project with an allowlist of its tool names. The command file is pinned like any executable."""
    p=Path(command)
    require(p.is_absolute() and p.is_file(),'Choose the server executable (absolute path)')
    require(re.fullmatch(r'[A-Za-z0-9 ._()+-]{1,60}',name or ''),'Name: 1-60 letters, digits and simple punctuation')
    require(isinstance(args,list) and len(args)<=16 and all(isinstance(a,str) and len(a)<=400 for a in args),'Up to 16 arguments')
    require(isinstance(operations,list) and 1<=len(operations)<=32 and all(isinstance(o,str) and re.fullmatch(r'[\w.-]{1,64}',o) for o in operations),
            'Allow 1-32 tool names')
    require(isinstance(data_policy,str) and 1<=len(data_policy)<=200,'Say where data goes: local, or the service name')
    require(isinstance(cost,(int,float)) and 0<=cost<=5,'Cost per call: 0-5 USD')
    require(isinstance(timeout,int) and 5<=timeout<=900,'Timeout: 5-900 seconds')
    safe(' '.join(args)+' '+notes)
    e=describe(name,'mcp-stdio','mcp',p)
    require(expected_hash is None or e['sha256']==expected_hash,'Server changed. Scan again')
    e.update(id='mcp-'+hashlib.sha256((name+str(p)+json.dumps(args)).encode()).hexdigest()[:10],kind='mcp-stdio',
             args=list(args),operations=list(operations),data_policy=data_policy,cost=float(cost),timeout=timeout)
    enroll(store,e,notes=notes,request=request)
    return e


def read_schemas(store,cid,lister=None):
    """Operator only (Tools > By hand > Ask servers what they can do). Starts the enrolled server once for
    tools/list (no tools/call) after re-checking its pinned hash, and records input schemas for the
    allowed operations. A changed schema changes the tool terms, so undispatched jobs pinned to the old
    terms are superseded rather than run with arguments the tool no longer accepts. 3.20.0."""
    from . import mcp_client, tool_schema
    e=view(store.read())['enrolled'].get(cid)
    require(e and e.get('kind')=='mcp-stdio','Not an enrolled tool server')
    require(file_hash(e['path'])==e['sha256'],'Tool server changed since enrollment. Re-enroll it')
    listing=(lister or mcp_client.list_tools)(e['path'],list(e.get('args',[])),min(e.get('timeout',120),60))
    schemas=tool_schema.capture(listing,e['operations'])
    missing=[o for o in e['operations'] if o not in schemas]
    with store.edit({'tool_schemas':cid},'operator',acquire=True) as s:
        from . import notices
        notices.add(s,'capability',f"Input schemas read for {cid}: {len(schemas)} operation(s)")
        now=state(s)['enrolled'].get(cid)
        require(now and now['sha256']==e['sha256'],'Enrollment changed. Try again')
        if now.get('schemas')!=schemas:
            if now.get('schemas'):
                now.setdefault('schema_history',[]).append(dict(schemas=now['schemas'],read=now.get('schemas_read')))
            now['schemas']=schemas
        now.update(schemas_read=time.time(),schemas_missing=missing)
    return dict(read=sorted(schemas),missing=missing)


def add_to_catalog(home,entry):
    """Record a fetched repository (or other prepared entry) in the operator's catalog."""
    catalog=load_catalog(home)
    catalog['items'][entry['id']]=entry
    folder=Path(home)/'_tools'
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'catalog.json').write_text(json.dumps(catalog,indent=1,sort_keys=True),encoding='utf8')
    return entry
