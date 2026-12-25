"""Operator-owned project policy. Profiles and checks contain data, never shell commands."""
import ast
import fnmatch
from html.parser import HTMLParser
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import tomllib
from .context import safe
from .contracts import contract
from .verification import test_source
from .workspace import digest, encode, require, scoped, manifest

PRESETS={
    'General':('Any language. File checks and operator examples.',()),
    'Web interface':('Static site. Validate the entry page, navigation and local assets.',('index.html',)),
    'Python app':('Python entry point, syntax, local imports and operator examples.',('main.py',)),
    'Rust game':('Cargo package and module checks. Native play requires separate enrollment.',('Cargo.toml','src/main.rs')),
}
DEFAULT=dict(name='General',version=1,visual=True,patterns='',roles='',
             routing='Lead choice',context=100000,checks=[],design_gate=False,lead_design=False,lead_tools=False)
ROUTING=('Lead choice','Economy','Reliability')
VISUAL=re.compile(r'(?i)(?:^|[^a-z0-9])(ui|ux|gui|hud|visuals?|screens?|widgets?|menu[s]?|sprites?|layout|dashboard|frontend|front.end|render(?:er|ing)?|art|theme|palette|dialog|controls?|buttons?|typography|interface design|user interface|animation[s]?|views?|icons?|canvas|accessibility|graphics|styling|navigation)(?:$|[^a-z0-9])')
MARKUP=('.html','.htm','.css','.scss','.sass','.svg','.jsx','.tsx','.vue','.svelte','.xaml','.qml','.ui')
DRAW=re.compile(r'(?i)\b(draw_\w+|render_\w+|tkinter|pygame\.draw|egui|innerHTML|getElementById|querySelector|createElement|ImGui|QWidget|QMainWindow|ReactDOM|CanvasRenderingContext2D)\b')


def current(s):
    return dict(DEFAULT,**s.get('project_profile',{'name':'Rust game'} if s.get('player') else {}))


def validate(cfg,repo):
    require(set(cfg)==set(DEFAULT) and cfg['name'] in PRESETS and cfg['version']==1,'Unknown project profile')
    require(all(type(cfg[k]) is bool for k in ('lead_design','lead_tools')),'Invalid lead permissions')
    require(type(cfg['visual']) is bool and type(cfg['design_gate']) is bool and cfg['routing'] in ROUTING,
            'Invalid review, design gate or routing choice')
    require(type(cfg['context']) is int and 2000<=cfg['context']<=1000000,'Dependency context must be 2000–1000000 characters')
    for key in ('patterns','roles'):
        require(isinstance(cfg[key],str) and len(cfg[key])<=1000,'Too many review filters')
    rules=cfg['checks']
    require(isinstance(rules,list) and len(rules)<=32 and len(encode(rules))<=65536,'Expected up to 32 checks')
    safe(encode(cfg))
    for rule in rules:
        require(isinstance(rule,dict) and set(rule)=={'path','accept'} and isinstance(rule['path'],str),'Each check needs path and accept')
        scoped(repo,rule['path'])
        contract(rule['accept'])
    return cfg


def configure(store,cfg,values,expected=None):
    from .auto import check_limits,limits
    with store.edit({'settings':digest([cfg,values])},'operator',acquire=True) as s:
        require(s.get('build',{}).get('auto'),'Choose an autonomous project')
        require(not s.get('recovery_review'),'Review recovery first')
        if expected:
            require(digest([current(s),limits(s)])==expected,'Settings changed. Reload before saving.')
        check_change(s,cfg)
        apply(s,cfg,dict(limits(s),**check_limits(values)))


def check_change(s,cfg):
    """Refuse a profile this project can not take, whether or not work is running."""
    validate(cfg,s['binding']['repo'])
    old=current(s)
    from .adopt import work
    if work(s):
        require(cfg['name']==old['name'] and cfg['checks']==old['checks'],
                'Choose the profile and functional checks before planning')
    if s.get('player'):
        require(cfg['name']=='Rust game','Retain the enrolled game profile')


def apply(s,cfg,new):
    """Put a checked profile and a full set of limits in the state. Changes nothing when it raises."""
    from .run_limits import resize
    from .adopt import written
    require(new['max_files']>=written(s),'File budget is smaller than the current plan')
    require(new['depth']>=max((t['depth'] for t in s['tasks'].values()),default=1),'Depth is below the existing hierarchy')
    resize(s,new)
    s['project_profile']=cfg
    s['settings_version']=s.get('settings_version',0)+1


def templates(home):
    root=Path(home)/'_profiles'
    if not root.is_dir() or root.is_symlink() or root.is_junction():
        return []
    return sorted(p.stem for p in root.glob('*.json') if p.is_file() and not p.is_symlink())


def template(home,name,settings=None):
    from .auto import check_limits,DEFAULT_LIMITS
    require(re.fullmatch(r'[a-zA-Z0-9_-]{1,40}',name),'Template name needs 1–40 letters, digits, _ or -')
    root=Path(home)/'_profiles'
    root.mkdir(exist_ok=True)
    require(root.resolve()==root and not root.is_junction(),'Unsafe template folder')
    file=scoped(root,name+'.json')
    if settings is not None:
        cfg,limits=settings
        require(not file.exists(),'Template exists. Choose another name.')
        with file.open('x',encoding='utf8') as f:
            f.write(encode(dict(profile=cfg,limits=check_limits(limits))))
    require(file.stat().st_size<=100000,'Template too large')
    data=json.loads(file.read_text(encoding='utf8'))
    # Limits added after a template was saved take their (off) default; unknown or other missing keys still fail.
    from .run_limits import EXTRA
    missing=set(DEFAULT_LIMITS)-set(data['limits'])
    require(not set(data['limits'])-set(DEFAULT_LIMITS) and missing-set(EXTRA)<={'manager_questions','auto_resume','memory_requests','review_memory_gaps'},'Template limits need updating')
    limits={k:DEFAULT_LIMITS[k] for k in missing}|data['limits']
    for k in ('lead_limits','lead_reviews','redo_reviews','manager_reviews','lead_plan','lead_looks','pictures'):
        limits[k]=False
    # Templates saved before a profile field existed get its default.
    return {**DEFAULT,**data['profile'],'lead_design':False,'lead_tools':False},check_limits(limits)


def split_list(text):
    return [p.strip().lower() for p in text.split(',') if p.strip()]


def review_reason(s,t,text=''):
    cfg=current(s)
    if t.get('review'):
        return ('New version of a written file' if t.get('replace') else 'Changes you asked for' if t.get('operator_note') and t.get('prior_stage')
                else 'Lead requested review')
    if any(fnmatch.fnmatchcase(t['path'].lower(),p) or fnmatch.fnmatchcase(t['id'].lower(),p)
           for p in split_list(cfg['patterns'])):
        return 'Operator path or task rule'
    if {t.get('role','worker').lower(),t.get('chosen','').lower(),str(t.get('depth',1))}.intersection(split_list(cfg['roles'])):
        return 'Operator role rule'
    label=re.sub(r'([a-z])([A-Z])',r'\1 \2',t['path']+' '+t.get('goal',''))
    if cfg['visual'] and (t['path'].lower().endswith(MARKUP) or VISUAL.search(label) or DRAW.search(text)):
        return 'Visual or interaction review'
    if not s['build']['auto']['limits'].get('auto_writes',True):
        return 'Manual file approval'
    return ''


def required(cfg):
    return set(PRESETS[cfg['name']][1])|{r['path'] for r in cfg['checks']}


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids=set()
        self.refs=[]
        self.tags=set()
        self.labels=[]
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        self.tags.add(tag)
        if a.get('id'):
            require(a['id'] not in self.ids,'Duplicate HTML id')
            self.ids.add(a['id'])
        if tag=='label' and a.get('for'):
            self.labels.append(a['for'])
        for field in ('href','src'):
            if a.get(field):
                self.refs.append(a[field])


TEXT_ASSETS=('.html','.htm','.css','.js','.mjs','.cjs','.json')


def lead_check_problem(path,spec):
    """None if a lead-declared check is valid for this file, else a fix for the plan."""
    try:
        contract(spec)
    except (ValueError,TypeError):
        return 'Use {"json_fields":{...}} or {"function":"name","cases":[[[args],expected],...]}.'
    if 'function' in spec and not path.endswith('.py'):
        return 'Function checks apply to .py files only.'
    if 'json_fields' in spec and not path.endswith('.json'):
        return 'JSON field checks apply to .json files only.'
    try:
        safe(encode(spec))
    except ValueError:
        return 'Possible credential. Remove sensitive text.'
    return None


def _there(s,paths,dest):
    """Whether a file is in the plan, or was in the project before it. Existing projects hold many files that no plan names."""
    if dest in paths:
        return True
    repo=(s.get('binding') or {}).get('repo')
    if not repo or not dest or dest.startswith(('/','..')) or ':' in dest or '\\' in dest:
        return False
    try:
        root=Path(repo).resolve()
        p=(root/dest).resolve()
        return p.is_relative_to(root) and p.is_file()
    except (OSError,ValueError):
        return False


def checks(s,t,raw):
    """Deterministic checks chosen by file type for every project, plus the preset's extras, the
    operator's examples and the lead's own check for this file. Nothing is executed on the host."""
    cfg=current(s)
    result=[]
    path=t['path']
    text=raw.decode()
    paths={x['path'] for x in s['tasks'].values()}
    if path.lower().endswith(('.htm','.html')):
        page=Page()
        page.feed(text)
        page.close()
        if path=='index.html' and cfg['name']=='Web interface':
            require({'title','body'}<=page.tags,'Entry page needs title and body')
        require(all(x in page.ids for x in page.labels),'Label points to a missing control')
        for ref in page.refs:
            if ref.startswith('#'):
                require(len(ref)==1 or ref[1:] in page.ids,'Missing in-page navigation target')
            elif not re.match(r'^(?:[a-zA-Z]+:|//)',ref):
                target=re.split('[?#]',ref)[0]
                # Workers write text files only, so images and other binary assets are not required in the plan.
                if target and (target.lower().endswith(TEXT_ASSETS) or cfg['name']=='Web interface'):
                    dest=posixpath.normpath(posixpath.join(posixpath.dirname(path),target) if not target.startswith('/') else target[1:])
                    require(_there(s,paths,dest) or _there(s,paths,posixpath.join(dest,'index.html')),'Local link or asset missing from plan')
        result.append('HTML navigation, controls and assets')
    if path.endswith('.py'):
        for n in ast.walk(ast.parse(text)):
            if isinstance(n,ast.ImportFrom) and n.level==1 and n.module:
                dest=str(PurePosixPath(path).parent/n.module.replace('.','/'))
                require(_there(s,paths,dest+'.py') or _there(s,paths,dest+'/__init__.py'),'Missing relative Python module')
        result.append('Relative imports')
    if path=='Cargo.toml':
        manifest_data=tomllib.loads(text)
        package=manifest_data.get('package')
        require((isinstance(package,dict) and package.get('name') and package.get('version'))
                or (cfg['name']!='Rust game' and isinstance(manifest_data.get('workspace'),dict)),
                'Missing Cargo package name or version')
        result.append('Cargo manifest')
    if path=='src/main.rs':
        for name in re.findall(r'(?m)^\s*(?:pub\s+)?mod\s+(\w+)\s*;',text):
            require(f'src/{name}.rs' in paths or f'src/{name}/mod.rs' in paths,'Missing Rust module '+name)
        result.append('Rust module paths')
    for rule in cfg['checks']:
        if rule['path']==path:
            proof=test_source(raw,rule['accept'])
            result.append(f"Operator cases passed ({proof['passed']})")
    if path.lower().endswith(('.cpp','.cc','.cxx','.h','.hpp','.hh','.hxx','.inl')):
        from . import cpp_gate
        if cpp_gate.toolchain(s):
            repo=Path(s['binding']['repo'])
            files={}
            for x in s['tasks'].values():
                if x['path'].lower().endswith(cpp_gate.CPP):
                    try:
                        p=scoped(repo,x['path'])
                        if p.is_file():
                            files[x['path']]=p.read_bytes()
                    except ValueError:
                        pass
            files[path]=raw
            compiled=cpp_gate.check(s,files,path)
            require(compiled['passed'],'C++ compile errors: '+cpp_gate.summary(compiled))
            result_note='C++ compile check (MSVC, sandboxed)'+(' · '+compiled['note'] if compiled['note'] else '')+(
                f" · {compiled['warnings']} warnings" if compiled['warnings'] else '')
            checks_extra=[result_note]
        else:
            checks_extra=[]
    else:
        checks_extra=[]
    if t.get('check'):
        proof=test_source(raw,t['check'])
        result.append(f"Lead check passed ({proof.get('passed',1)})")
    result.extend(checks_extra)
    return result


def preflight(s,*,check_spend=True):
    from .auto import limits,spent,CALL_BOUND
    cfg=current(s)
    paths={t['path'] for t in s['tasks'].values()}
    issues=[]
    if s['tasks']:
        issues.extend('Missing '+p for p in sorted(required(cfg)-paths))
    if s.get('recovery_review'):
        issues.append('Review recovery first')
    if check_spend and spent(s)+CALL_BOUND>limits(s)['spend_cap']:
        issues.append('Spend cap would be exceeded')
    if any(p.endswith(('.js','.cjs','.mjs')) for p in paths):
        from .game import NODE
        if not Path(NODE).is_file() and not shutil.which(str(NODE)):
            issues.append('Node syntax checker unavailable')
    if cfg['name']=='Rust game' and not (Path.home()/'.cargo/bin/cargo.exe').is_file() and not shutil.which('cargo'):
        issues.append('Cargo unavailable')
    return issues


def verify(store):
    from .auto import check_file,accept
    s=store.read()
    repo=s['binding']['repo']
    require(not s['owner'] and s['tasks'] and all(t['status']=='verified' for t in s['tasks'].values()),
            'Complete outstanding assignments and reviews first')
    def unchanged():
        return manifest(repo,rust_outputs=bool(s.get('rust_gate')))==s['snapshot']
    require(unchanged(),'Project changed outside Formics')
    rows=[]
    for k,t in s['tasks'].items():
        try:
            raw=scoped(repo,t['path']).read_bytes()
            require(digest(raw)==t['stage'],'Source changed')
            text,ran=check_file(t['path'],raw)
            accept(text,t['accept'])
            ran+=checks(s,t,raw)
            rows.append(dict(task=k,path=t['path'],passed=True,checks=ran))
        except (ValueError,OSError,SyntaxError) as exc:
            rows.append(dict(task=k,path=t['path'],passed=False,reason=str(exc)[:160]))
    report=dict(rows=rows,passed=all(r['passed'] for r in rows),revision=digest(s['snapshot']))
    with store.edit({'profile_checks':report['passed']},'operator',acquire=True) as now:
        require(now==s and unchanged(),'Project changed during verification')
        now['profile_report']=report
        from . import run_evidence
        run_evidence.append(now,'static','passed' if report['passed'] else 'failed',
            f"{sum(bool(r['passed']) for r in report['rows'])} of {len(report['rows'])} files passed checks",
            source='profiles.verify',simulated=False,
            detail=dict(failed=[r['path'] for r in report['rows'] if not r['passed']][:8],files=len(report['rows'])))
    return report
