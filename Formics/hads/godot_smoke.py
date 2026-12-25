"""Operator-only headless Godot launch. Job resource limits are not a security sandbox."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from .workspace import require, file_hash, scoped, digest
from . import capabilities, run_evidence
from .isolation import windows_job

POLICY='Optional local operator Godot smoke test of verified files with per-launch confirmation. No worker execution or publication.'
SCENARIO='tests/formics_smoke.gd'
MARKERS=(b'FORMICS: entered',b'FORMICS: stable',b'FORMICS: returned')
# Start a trusted, idle helper. Its descendants inherit the job before any engine process starts.
BOOT="import subprocess,sys; sys.exit(subprocess.call(sys.argv[1:],stdin=subprocess.DEVNULL) if sys.stdin.buffer.read(1)==b'1' else 1)"


def bounded(command,folder,stop,seconds=30,output_limit=262144):
    require(os.name=='nt','Godot process limits require Windows')
    env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','PATH','TEMP','TMP','USERPROFILE','APPDATA','LOCALAPPDATA')}
    data=bytearray()
    flood=threading.Event()
    proc=subprocess.Popen([sys.executable,'-I','-B','-S','-c',BOOT,*command],cwd=folder,env=env,
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
    release=None
    reader=None
    def drain():
        while chunk:=proc.stdout.read1(8192):
            left=output_limit-len(data)
            data.extend(chunk[:left])
            if len(chunk)>left:
                flood.set()
                break
    status=''
    try:
        release=windows_job(proc,1024**3,seconds+5,tree=True)
        reader=threading.Thread(target=drain,daemon=True)
        reader.start()
        if stop.is_set():
            return 'Stopped',b''
        proc.stdin.write(b'1')
        proc.stdin.close()
        deadline=time.monotonic()+seconds
        while proc.poll() is None:
            if stop.wait(.04):
                status='Stopped'
                break
            if flood.is_set() or time.monotonic()>=deadline:
                status='Output limit reached' if flood.is_set() else 'Time limit reached'
                break
    finally:
        if release:
            release()
        elif proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)
        if reader:
            reader.join(timeout=2)
        proc.stdout.close()
        if not proc.stdin.closed:
            proc.stdin.close()
    if flood.is_set():
        status='Output limit reached'
    if not status and proc.returncode:
        status='Engine exited with an error or resource limit'
    return status,bytes(data)

# Saved after definition so a replaced/stubbed runner is recognisable as a process fixture.
_REAL_BOUNDED=bounded


def assess(status,output,scenario):
    if status:
        return status
    if b'ERROR:' in output or b'SCRIPT ERROR' in output:
        return 'Engine or script error'
    if not scenario:
        return 'Launch completed. Gameplay untested.'
    lines=[line.strip() for line in output.splitlines() if line.strip() in MARKERS]
    return 'Scenario reported entry, stable arrival and return' if tuple(lines)==MARKERS else 'Scenario missing, repeated or out-of-order markers'


def _display_version(value):
    """Enrolled engine version without executable/qualifier suffixes ('4.7.2.exe' -> '4.7.2')."""
    text=str(value or '')
    m=re.match(r'(\d+(?:\.\d+)*)',text)
    return m.group(1) if m else text


def preflight(s, store=None):
    """Read-only launch and portal-scenario preflight. Starts nothing, copies nothing, writes nothing.

    Returns a bounded dict with:
      ok            True when a plain Godot launch could be confirmed now (all launch gates pass)
      scenario_ok   True when the portal scenario could be confirmed now (launch gates + verified scenario)
      blockers      [{code, scope ('launch'|'scenario'), text}] launch blockers in gate order; when launch
                    would pass, scenario-only blockers (e.g. no_scenario) are listed here instead
      notes         [text] accurate facts: exclusions, other engines, engine version, copy scope
      project_root, content_folder, content_prefix, permission, engines, engine, project, scenario,
      tasks, manifest.
    Gates mirror inputs()/run() exactly and never loosen one. With no launch permission only the
    permission blocker is reported (no misleading missing-engine claim). Optional store enables the
    content-store stage/byte check; without it side effects and I/O are identical to a read.
    """
    from . import layout
    from .auto import CLIENT_POLICY
    from .workspace import manifest
    s=s if isinstance(s,dict) else {}
    tasks=s.get('tasks') if isinstance(s.get('tasks'),dict) else {}
    binding=s.get('binding') if isinstance(s.get('binding'),dict) else {}
    repo=binding.get('repo')
    try:
        folder=layout.root(s)
    except (ValueError,TypeError,KeyError):
        folder=''
    blockers,notes=[],[]
    permitted=s.get('constraints')==CLIENT_POLICY[:-1]+[POLICY]
    build=s.get('build') if isinstance(s.get('build'),dict) else {}
    run=((build.get('auto') or {}).get('run') if isinstance(build.get('auto'),dict) else None)
    run=run if isinstance(run,dict) else {}
    caps=capabilities.view(s)
    enrolled=caps.get('enrolled',{}) if isinstance(caps,dict) else {}
    health=capabilities.health(s)
    engines=[e for e in enrolled.values() if e.get('kind')=='engine']
    godot=[e for e in engines if e.get('family')=='godot']
    other=[e for e in engines if e.get('family')!='godot']
    configs=[t for t in tasks.values() if str(t.get('path','')).split('/')[-1]=='project.godot']
    prefix=configs[0]['path'][:-len('project.godot')] if len(configs)==1 else None
    verified=[t for t in tasks.values() if t.get('status')=='verified']
    pending=[t for t in tasks.values() if t.get('status')!='verified']
    live=None
    have_repo=bool(repo) and Path(str(repo)).is_dir()
    if have_repo:
        try:
            live=manifest(repo)
        except (OSError,ValueError,RuntimeError):
            live=None
    engine=None
    if len(godot)==1:
        engine=dict(godot[0])
        engine['health']=health.get(engine.get('id'),'missing')
        engine['version']=_display_version(engine.get('version'))
    if not permitted:
        # Without the optional permission the remaining launch gates are moot: report only this blocker.
        blockers.append(dict(code='no_permission',scope='launch',
            text='Project has no Godot launch permission (the optional Godot smoke constraint is missing from this '
                 'project; create or prepare it with Godot playtest enabled).'))
    else:
        if s.get('owner') or run.get('state')=='starting':
            blockers.append(dict(code='controller_busy',scope='launch',
                text='Controller is busy (an owner session is active or a run is starting); finish or pause it before launching.'))
        if not tasks or pending:
            shown=', '.join(f"{t.get('id')}:{t.get('status')}" for t in pending[:4])+(' …' if len(pending)>4 else '')
            blockers.append(dict(code='unreviewed_files',scope='launch',
                text=f'Finish and review all files first: {len(verified)} of {len(tasks)} verified'
                     +(' ('+shown+')' if pending else '')+'.'))
        if not godot:
            if other:
                blockers.append(dict(code='unsupported_engine',scope='launch',
                    text='Unsupported engine(s) enrolled for this runner: '
                         +', '.join(sorted(str(e.get('name') or e.get('id')) for e in other[:4]))
                         +'. The Godot smoke runner needs exactly one enrolled Godot 4 engine.'))
            else:
                blockers.append(dict(code='no_engine',scope='launch',
                    text='Enroll exactly one Godot engine in Tools (none is enrolled).'))
        elif len(godot)>1:
            blockers.append(dict(code='multiple_engines',scope='launch',
                text='Multiple Godot engines enrolled ('+', '.join(sorted(str(e.get('name') or e.get('id')) for e in godot[:4]))
                     +'); Enroll exactly one Godot engine in Tools.'))
        if other and godot:
            notes.append('Other enrolled engine(s) are ignored by the Godot runner: '
                         +', '.join(sorted(str(e.get('name') or e.get('id')) for e in other[:4]))+'.')
        if engine is not None:
            path=engine.get('path')
            name=engine.get('name') or 'Godot'
            if engine['health']=='missing' or not path or not Path(str(path)).is_file():
                blockers.append(dict(code='engine_missing',scope='launch',
                    text=f'Engine file is missing ({name}: {path or "no path"}). Scan and enroll the engine again in Tools.'))
            elif engine['health']=='changed':
                blockers.append(dict(code='engine_changed',scope='launch',
                    text=f'Engine changed since enrollment ({name}). Enroll it again.'))
            else:
                try:
                    same=file_hash(Path(str(path)))==engine.get('sha256')
                except OSError:
                    same=None
                if same is None:
                    blockers.append(dict(code='engine_missing',scope='launch',
                        text=f'Engine file cannot be read ({name}: {path}). Enroll it again.'))
                elif not same:
                    blockers.append(dict(code='engine_changed',scope='launch',
                        text=f'Engine changed since enrollment ({name}: the pinned file hash differs). Enroll it again.'))
            version=str(engine.get('version') or '')
            if version and not version.startswith('4'):
                notes.append(f'Enrolled Godot version {version} is not 4.x; the portal fixture targets Godot 4 and may be unsupported.')
            elif not version:
                notes.append('Enrolled engine version was not recorded; the Godot portal fixture targets Godot 4.x.')
        if not configs:
            blockers.append(dict(code='no_project',scope='launch',
                text='Expected one verified project.godot; none is in this plan.'))
        elif len(configs)>1:
            blockers.append(dict(code='multiple_projects',scope='launch',
                text='Expected one verified project.godot; found '+str(len(configs))+': '
                     +', '.join(str(t.get('path')) for t in configs[:4])+'.'))
        if not have_repo:
            blockers.append(dict(code='repo_missing',scope='launch',
                text='Project root is not available (checkout not bound or folder missing); refresh the project.'))
        elif live is None:
            blockers.append(dict(code='input_unavailable',scope='launch',
                text='Trusted input could not be read from the project checkout; refresh the project before launching.'))
        elif live!=s.get('snapshot'):
            changed=sorted(set((live.get('dirty') or {}))|set(((s.get('snapshot') or {}).get('dirty') or {})))[:6]
            blockers.append(dict(code='input_changed',scope='launch',
                text='Project changed outside Formics or the ledger snapshot no longer matches the workspace'
                     +(' ('+', '.join(changed)+')' if changed else '')+'; refresh and review before launching.'))
    under=[t for t in tasks.values() if prefix is not None and str(t.get('path','')).startswith(prefix)]
    excluded=[str(t.get('path')) for t in tasks.values() if prefix is not None and not str(t.get('path','')).startswith(prefix)]
    scenario_rel=(prefix or '')+SCENARIO
    scenario_task=next((t for t in tasks.values() if prefix is not None and t.get('path')==scenario_rel),None)
    scenario_present=scenario_task is not None and scenario_task.get('status')=='verified'
    stage_missing,total_bytes=[],0
    if store is not None:
        for t in under:
            try:
                total_bytes+=len(store.get(t.get('stage')))
            except (ValueError,OSError,KeyError,TypeError):
                stage_missing.append(str(t.get('path')))
    dirty=sorted(k for k in ((live or {}).get('dirty') or {}) if k not in {str(t.get('path')) for t in tasks.values()}) if live else []
    if prefix is not None:
        if excluded:
            notes.append('Verified tasks outside the project prefix ('+(prefix or 'project root')+') are excluded from the temporary copy: '
                         +', '.join(excluded[:8])+(' …' if len(excluded)>8 else '')+'.')
        if dirty:
            notes.append('Untracked or external files in the checkout are excluded from the temporary launch copy: '
                         +', '.join(dirty[:8])+(' …' if len(dirty)>8 else '')+'.')
    scenario_blockers=[dict(b) for b in blockers]
    if permitted and prefix is not None and not scenario_present:
        scenario_blockers.append(dict(code='no_scenario',scope='scenario',
            text='No verified portal scenario script (tests/formics_smoke.gd) is in this plan'
                 +(' under '+(prefix or 'the project root') if prefix else '')+'.'))
    if store is not None and stage_missing:
        text=('Staged bytes for verified task(s) are unavailable or corrupt in the content store: '
              +', '.join(stage_missing[:6])+(' …' if len(stage_missing)>6 else '')
              +'; recover or re-run before launching.')
        blockers.append(dict(code='stage_unavailable',scope='launch',text=text))
        scenario_blockers.append(dict(code='stage_unavailable',scope='launch',text=text))
    notes.append('Only verified task files under the project prefix are copied to a fresh temporary folder; '
                 'the operator confirms in the launch dialog and the engine runs headless with limits.')
    launch_ok=not blockers
    scenario_ok=not scenario_blockers
    reported_blockers=blockers if blockers else scenario_blockers
    return dict(ok=launch_ok,scenario_ok=scenario_ok,blockers=reported_blockers,notes=notes,
                project_root=repo,content_folder=folder,content_prefix=prefix,
                permission=dict(required=True,present=permitted),
                engines=[dict(id=e.get('id'),name=e.get('name'),kind=e.get('kind'),family=e.get('family'),
                              health=health.get(e.get('id')),version=_display_version(e.get('version'))) for e in engines[:8]],
                engine=engine,project=dict(task=configs[0].get('id') if len(configs)==1 else None,
                    path=configs[0].get('path') if len(configs)==1 else None,count=len(configs),
                    candidates=[str(t.get('path')) for t in configs[:4]]),
                scenario=dict(required=SCENARIO,relative=scenario_rel if prefix is not None else None,
                    present=scenario_present,task=scenario_task.get('id') if scenario_task else None,
                    status=scenario_task.get('status') if scenario_task else None),
                tasks=dict(total=len(tasks),verified=len(verified),pending=[str(t.get('id')) for t in pending[:8]],
                    under_prefix=len(under),bytes=total_bytes if store is not None else None,
                    stage_missing=stage_missing[:8],excluded=excluded[:8],excluded_count=len(excluded),
                    untracked=dirty[:8],untracked_count=len(dirty)),
                manifest=dict(checked=have_repo,matches=(live==s.get('snapshot')) if live is not None else None))


def inputs(s):
    """Strict launch inputs: the enrolled Godot engine and the project prefix inside this snapshot."""
    pf=preflight(s)
    require(pf['ok'],next((b['text'] for b in pf['blockers'] if b['scope']=='launch'),'Godot launch unavailable'))
    return pf['engine'],pf['content_prefix']


def _outcome(result,status,scenario):
    """Evidence outcome only; the legacy result text is unchanged."""
    kind='scenario' if scenario else 'launch'
    if result in run_evidence.PASSED[kind]:
        return 'passed'
    return 'unconfirmed' if status=='Stopped' else 'failed'


def run(store,s,stop,scenario=False,simulated=None):
    from .claude_project import check_project
    from .workspace import manifest
    repo=Path(s['binding']['repo'])
    current=check_project(store,s['id'],repo)
    require(current['cursor']==s['cursor'] and manifest(repo)==s['snapshot'],'Project changed. Refresh.')
    engine,prefix=inputs(current)
    if simulated is None:
        # A replaced runner function is a bounded process fixture, not a real engine result.
        simulated=bounded is not _REAL_BOUNDED
    with tempfile.TemporaryDirectory(prefix='formics-play-') as folder:
        total=0
        for t in s['tasks'].values():
            if not t['path'].startswith(prefix):
                continue
            raw=store.get(t['stage'])
            total+=len(raw)
            require(total<=256*1024**2,'Fixture exceeds 256 MiB')
            dest=scoped(folder,t['path'][len(prefix):])
            dest.parent.mkdir(exist_ok=True,parents=True)
            with dest.open('xb') as f:
                f.write(raw)
        require(not scenario or (Path(folder)/SCENARIO).is_file(),'No verified portal scenario script')
        args=[engine['path'],'--headless','--path',folder]
        args+=['--script','res://'+SCENARIO] if scenario else ['--quit-after','120']
        status,data=bounded(args,folder,stop)
        result=assess(status,data,scenario)
    kind='scenario' if scenario else 'launch'
    detail=dict(runtime='godot',scenario=bool(scenario),status=status or 'normal exit',bytes=len(data),
                project_prefix=prefix,engine=dict(id=engine['id'],name=engine['name'],
                version=engine.get('version',''),sha256=engine['sha256']))
    with store.edit({'godot_smoke':result},'operator',acquire=True) as now:
        now['godot_smoke']=dict(result=result,scenario=scenario,revision=digest(s['snapshot']),at=time.time())
        # Separate additive record: launch and scenario stay independent kinds tied to the tested snapshot.
        run_evidence.append(now,kind,_outcome(result,status,scenario),result,revision=digest(s['snapshot']),
                            source='godot_smoke',simulated=bool(simulated),detail=detail)
    return result


def launch(app,scenario=False):
    import tkinter as tk
    from tkinter import ttk,messagebox
    from .store import Store
    s=app.data['state']
    try:
        store=Store(app.project,app.home)
        engine,prefix=inputs(s)
    except (ValueError,OSError) as exc:
        messagebox.showerror('Cannot launch',str(exc),parent=app.root)
        return
    mode=SCENARIO if scenario else '120 frames'
    if not messagebox.askyesno('Run local Godot test?',
        f"{engine['path']}\n{prefix}project.godot · {mode}\nVerified task files only, in a temporary copy. "
        "Runs game code with your permissions. No security sandbox. Limits: 30 seconds, 1 GiB and 256 KiB output.",
        parent=app.root):
        return
    from .theme import Window
    win=Window(app.root,dialog=True)
    win.title('Formics · Godot test')
    label=ttk.Label(win,text='Testing…',padding=18)
    label.pack()
    stop=threading.Event()
    button=ttk.Button(win,text='Stop test',command=stop.set)
    button.pack(pady=12)
    win.protocol('WM_DELETE_WINDOW',stop.set)
    result=[]
    def execute():
        try:
            result.append(run(store,s,stop,scenario))
        except Exception as exc:
            result.append(str(exc)[:200] if isinstance(exc,ValueError) else 'Launch failed. Check engine and permissions.')
    def poll():
        if not result:
            win.after(150,poll)
            return
        label.configure(text=result[0])
        button.configure(text='Close',command=win.destroy)
        win.protocol('WM_DELETE_WINDOW',win.destroy)
        app.fetch()
    threading.Thread(target=execute,daemon=True).start()
    poll()
