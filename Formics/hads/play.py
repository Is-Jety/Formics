"""Operator-only native Windows builds. No model or worker access."""
import ctypes as ct
from ctypes import wintypes as w
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

from . import run_evidence
from .claude_project import check_project
from .repair import sources
from .store import uid
from .workspace import digest, require, scoped

BUSY={'building','testing','playing','recovering','unresponsive'}
ROOT=Path(__file__).resolve().parents[1]


def live_pid(pid):
    if not pid:
        return False
    kernel=ct.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.restype=w.HANDLE
    handle=kernel.OpenProcess(0x100000,False,pid)  # SYNCHRONIZE only
    if not handle:
        return ct.get_last_error()==5
    try:
        return kernel.WaitForSingleObject(w.HANDLE(handle),0)==258
    finally:
        kernel.CloseHandle(w.HANDLE(handle))


def interrupted(runtime):
    return (runtime.get('state') in BUSY and not live_pid(runtime.get('runner'))
            and not live_pid(runtime.get('pid')))


def start(home,name):
    exe=Path(sys.executable).with_name('pythonw.exe')
    return subprocess.Popen([str(exe),'-I','-B',str(ROOT/'play_runner.py'),str(home),name],
        cwd=ROOT,creationflags=subprocess.DETACHED_PROCESS|subprocess.CREATE_NEW_PROCESS_GROUP,
        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


def environment():
    env={k:v for k,v in os.environ.items() if k.upper() in
         ('SYSTEMROOT','WINDIR','TEMP','TMP','APPDATA','LOCALAPPDATA','USERPROFILE',
          'PROGRAMDATA','HOMEDRIVE','HOMEPATH','USERNAME','PROGRAMFILES','PROGRAMFILES(X86)',
          'PROGRAMW6432','COMSPEC','PATHEXT','NUMBER_OF_PROCESSORS','PROCESSOR_ARCHITECTURE')}
    system=Path(os.environ['SystemRoot'])
    env.update(PATH=os.pathsep.join(map(str,[Path.home()/'.cargo/bin',system/'System32',system])),
               CARGO_NET_OFFLINE='true',RUST_BACKTRACE='1')
    return env


def inputs(store):
    s=store.read()
    repo=Path(s['binding']['repo'])
    check_project(store,s['id'],repo)
    require(not s['owner'] and s['mode']=='paused' and not s.get('recovery_review')
            and s['build']['auto']['run']['state'] not in ('running','starting'),'Controller busy')
    files=sources(s,repo)
    gate=s['rust_gate']
    require(gate['passed'] and digest({k:digest(v) for k,v in files.items()})==gate['revision'],
            'Run compiler repair before playing')
    profile=s['player']
    require(re.fullmatch(r'[A-Za-z0-9_-]+',profile['binary']),'Invalid game profile')
    for name in ('Cargo.toml','Cargo.lock'):
        data=scoped(repo,name).read_bytes()
        require(digest(data)==profile['approved'][name],'Review manifest or lockfile change')
        files[name]=data
    return files,profile


def build(store,files,binary,folder):
    # Only approved source and manifests. No project build.rs, local Cargo config or target tree.
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        root=Path(tmp)
        (root/'src').mkdir()
        for path,raw in files.items():
            scoped(root,path).write_bytes(raw)
        cargo=Path.home()/'.cargo/bin/cargo.exe'
        proc=subprocess.run([str(cargo),'build','--release','--frozen','--bin',binary,
            '--message-format','short'],cwd=root,env=environment(),stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=480,creationflags=subprocess.CREATE_NO_WINDOW)
        log=proc.stdout.decode('utf8','replace')
        scoped(folder,'build.log').write_text(log[-128000:],encoding='utf8')
        if proc.returncode:
            error=next((x for x in log.splitlines() if 'error' in x),'Build failed')
            raise ValueError(error[:180])
        raw=(root/'target/release'/f'{binary}.exe').read_bytes()
        return dict(exe=store.put(raw),warnings=len(re.findall(r'^src.*warning:',log,re.M)))


def responsive(pid):
    user=ct.WinDLL('user32')
    found=[]
    for fn in ('GetWindowThreadProcessId','IsWindowVisible','IsHungAppWindow','GetWindowTextLengthW'):
        getattr(user,fn).argtypes=[w.HWND,ct.POINTER(w.DWORD)] if fn=='GetWindowThreadProcessId' else [w.HWND]
    @ct.WINFUNCTYPE(w.BOOL,w.HWND,w.LPARAM)
    def visit(hwnd,_):
        owner=w.DWORD()
        user.GetWindowThreadProcessId(hwnd,ct.byref(owner))
        if (owner.value==pid and user.IsWindowVisible(hwnd) and user.GetWindowTextLengthW(hwnd)>0
                and not user.IsHungAppWindow(hwnd)):
            found.append(hwnd)
        return True
    user.EnumWindows(visit,0)
    return bool(found)


def diagnose(log,code):
    match=re.search(r'panicked at (src[/\\]\w+\.rs):(\d+):(\d+)',log)
    location=match[1].replace('\\','/')+':'+match[2] if match else ''
    audio=bool(re.search(r'wasapi_snd\.rs|Audio thread died|GetDefaultAudioEndPoint failed|audio_client.Initialize failed',log))
    if not (code or audio or 'panicked at' in log):
        return None
    kind='Audio device failure' if audio else 'Rust panic' if 'panicked at' in log else f'Exit code {code}'
    return dict(reason=kind,location=location,audio=audio)


def watch(proc,update,clock=time.monotonic,sleep=time.sleep,probe=responsive):
    start=clock()
    last=start
    stable=None
    passed=hung=False
    while proc.poll() is None:
        now=clock()
        if probe(proc.pid):
            last=now
            if stable is None:
                stable=now
            if now-stable>=6 and (not passed or hung):
                passed=True
                hung=False
                update('playing','Launch passed. Game window responding.',tested=True)
        else:
            stable=None
        if not passed and now-start>35:
            proc.kill()
            proc.wait()
            return False,'Launch timed out'
        elif passed and not hung and now-last>12:
            hung=True
            update('unresponsive','Game window stopped responding. Waiting for recovery.')
        sleep(0.75)
    return passed,None


def launch(store,folder,artifact,update):
    raw=store.get(artifact['exe'])
    path=scoped(folder,artifact['exe']+'.exe')
    if not path.exists():
        with path.open('xb') as out:
            out.write(raw)
    require(digest(scoped(folder,path.name).read_bytes())==artifact['exe'],'Executable changed')
    proc=subprocess.Popen([str(path)],cwd=folder,env=environment(),stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
    buf=bytearray()
    def capture():
        with proc.stdout as stream:
            while chunk:=stream.read1(8192):
                buf.extend(chunk)
                del buf[:-128000]
    thread=threading.Thread(target=capture,daemon=True)
    thread.start()
    update('testing','Checking for a responsive game window…',pid=proc.pid,tested=False,
           executable=path.name,warnings=artifact['warnings'])
    passed,timeout=watch(proc,update)
    thread.join(timeout=2)
    log=buf.decode('utf8','replace')
    failure=diagnose(log,proc.returncode)
    if timeout:
        failure=dict(reason=timeout,location='',audio=False)
    return passed,failure,log


def bounds_fix(files,failure):
    # A single exact Rust off-by-one loop. Never change the managed source during play.
    if not failure.get('location'):
        return
    path,num=failure['location'].rsplit(':',1)
    if path not in files:
        return
    lines=files[path].decode().splitlines(keepends=True)
    i=int(num)-1
    if not 0<i<len(lines):
        return
    m=re.fullmatch(r'for (\w+) in 0\.\.=([a-zA-Z_]\w*)\.len\(\) \{',lines[i-1].strip())
    if not m or not re.search(rf'(?<![\w.]){m[2]}\[{m[1]}\]',lines[i].split('//')[0]):
        return
    lines[i-1]=lines[i-1].replace('0..=','0..')
    return {**files,path:''.join(lines).encode()}

# Saved after definition so a replaced/stubbed builder or launcher is recognisable as a fixture.
_REAL_BUILD=build
_REAL_LAUNCH=launch


def session(store,update,folder):
    files,profile=inputs(store)
    binary=profile['binary']
    revision=digest({k:digest(v) for k,v in files.items()})
    state=store.read()
    snapshot_revision=digest(state['snapshot'])
    # A patched build or launch is a scripted fixture, never a real native build/window result.
    simulated=build is not _REAL_BUILD or launch is not _REAL_LAUNCH
    def evidence(kind,state,result,detail=None):
        return dict(kind=kind,state=state,result=result,simulated=simulated,
                    revision=snapshot_revision,detail=detail)
    previous=state.get('last_playable')
    prior=state.get('playback',{})
    update('building','Building locked release offline…',revision=revision)
    # Never force a restart after gameplay. Apply a pending repair on the next
    # operator-confirmed launch only, and only against the original revision.
    pending=prior.get('pending') if prior.get('revision')==revision else None
    try:
        if pending:
            candidate=recover(store,files,profile,pending,update,folder)
        else:
            candidate=build(store,files,binary,folder)
    except ValueError as exc:
        update('failed',str(exc)[:180],evidence=[evidence('artifact','failed',str(exc)[:180])])
        return
    # Artifact creation is recorded separately from launch/scenario and from static checks.
    update('building','Release binary built. Checking for a responsive game window…',revision=revision,
           evidence=[evidence('artifact','passed','Release binary built',
                              dict(object=candidate.get('exe'),warnings=candidate.get('warnings'),revision=revision))])
    for attempt in range(int(bool(pending)),2):
        require(inputs(store)==(files,profile),'Project changed during build')
        passed,failure,log=launch(store,folder,candidate,update)
        logfile='retry.log' if attempt else 'runtime.log'
        scoped(folder,logfile).write_text(log[-128000:] or
            (failure['reason'] if failure else 'Normal exit'),encoding='utf8')
        if not failure:
            if passed:
                update('closed','Launch passed. Game closed normally.',
                       good=None if attempt else dict(candidate,revision=revision),
                       evidence=[evidence('launch','passed','Launch passed. Game closed normally.',
                                          dict(runtime='native-rust',executable=profile['binary'],revision=revision))])
            else:
                update('closed','Closed before launch test finished.',
                       evidence=[evidence('launch','unconfirmed','Closed before launch test finished.')])
            return
        reason=(failure['reason']+' '+failure['location']).strip()
        if attempt:
            update('failed',reason+' · Recovery stopped. Review retry.log.',failure=failure,
                   evidence=[evidence('launch','failed',reason,dict(failure=failure))])
            return
        plan=None
        if failure['audio'] and profile.get('silent'):
            plan=dict(kind='audio',failure=failure)
        elif 'index out of bounds' in log and bounds_fix(files,failure):
            plan=dict(kind='bounds',failure=failure)
        elif not passed and previous and previous['revision']!=revision:
            plan=dict(kind='rollback',failure=failure)
        if not plan:
            update('failed',reason+' · Manual review needed.',failure=failure,
                   evidence=[evidence('launch','failed',reason,dict(failure=failure))])
            return
        if passed:
            update('failed',reason+' · Use Build & Play to try recovery.',failure=failure,pending=plan,
                   evidence=[evidence('launch','failed',reason,dict(failure=failure,pending=plan['kind']))])
            return
        candidate=recover(store,files,profile,plan,update,folder)


def recover(store,files,profile,plan,update,folder):
    kind=plan['kind']
    action={'audio':'Retry with audio disabled','bounds':'Repair loop boundary in temporary build',
            'rollback':'Restore previous tested binary'}[kind]
    update('recovering',action,failure=plan['failure'],recovery=action)
    if kind=='rollback':
        return store.read()['last_playable']
    if kind=='audio':
        patch={**files,**{k:store.get(profile['silent'][k]) for k in ('Cargo.toml','Cargo.lock')}}
    else:
        patch=bounds_fix(files,plan['failure'])
        require(patch is not None,'Repair no longer matches source')
    return build(store,patch,profile['binary'],folder)


def run(store):
    import msvcrt
    folder=store.folder/'play'
    folder.mkdir(exist_ok=True)
    require(folder.resolve()==folder and not folder.is_junction(),'Unsafe play folder')
    with scoped(folder,'session.lock').open('a+b') as lock:
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            return
        runtime=store.read().get('playback',{})
        if runtime.get('state') in BUSY and live_pid(runtime.get('pid')):
            return
        key=uid()
        def update(state,message,**details):
            good=details.pop('good',None)
            evidence=details.pop('evidence',())
            with store.edit({'play':state,'session':key,'message':message},'operator',acquire=True) as s:
                if s.get('playback',{}).get('session')!=key:
                    s['playback']=dict(session=key,started=time.time(),runner=os.getpid())
                s['playback'].update(state=state,message=message,updated=time.time(),**details)
                if good:
                    s['last_playable']=good
                for item in evidence:
                    run_evidence.append(s,item['kind'],item['state'],item['result'],
                                        revision=item.get('revision'),source='play',
                                        simulated=item.get('simulated'),detail=item.get('detail'))
        try:
            session(store,update,folder)
        except Exception as exc:
            update('failed',str(exc)[:180] if isinstance(exc,ValueError) else type(exc).__name__+': '+str(exc)[:140])
