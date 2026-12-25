"""Emergency stop for autonomous Formics runs. Sets the stop flag in every autonomous project and
terminates Formics runner processes (and their OpenCode workers). Only processes whose command line
runs this installation's auto_runner.py are touched."""
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parent))
from hads.claude_project import STATE
from hads.store import Store

RUNNER=str(Path(__file__).resolve().with_name('auto_runner.py')).lower()
HIDE=getattr(subprocess,'CREATE_NO_WINDOW',0)


def flag_projects(home=STATE):
    stopped=[]
    for folder in sorted(Path(home).iterdir()):
        if folder.name.startswith('_') or not (folder/'ledger.sqlite').is_file():
            continue
        try:
            store=Store(folder.name,home)
            if store.read().get('build',{}).get('auto') is None:
                continue
            with store.edit({'run':'emergency stop'},'operator',acquire=True) as s:
                run=s['build']['auto']['run']
                run['stop']=True
                if run.get('state') in ('starting','running'):
                    run.update(state='stopping',reason='Emergency stop')
            stopped.append(folder.name)
        except Exception as exc:
            print('  could not flag',folder.name,'-',type(exc).__name__)
    return stopped


def clear_stale(home=STATE):
    """Only after every runner process is gone: release ownership left by a killed runner and mark
    its unfinished work interrupted, so status no longer shows it as running."""
    cleared=[]
    for folder in sorted(Path(home).iterdir()):
        if folder.name.startswith('_') or not (folder/'ledger.sqlite').is_file():
            continue
        try:
            store=Store(folder.name,home)
            s=store.read()
            if s.get('build',{}).get('auto') is None:
                continue
            if not (s['owner'] or any(t['status']=='running' for t in s['tasks'].values())):
                continue
            with store.edit({'run':'clear after emergency stop'},'operator',acquire=True) as s:
                for t in s['tasks'].values():
                    if t['status']=='running':
                        if t['owner'] in s['usage'] and s['usage'][t['owner']]['state']=='reserved':
                            s['usage'][t['owner']]['state']='interrupted'
                        t.update(status='ready',owner='',reason='Interrupted')
                run=s['build']['auto']['run']
                if run.get('state') in ('starting','running','stopping'):
                    run.update(state='stopped',reason='Emergency stop',ended=time.time())
                s.update(owner='',lease=0,mode='paused')
            cleared.append(folder.name)
        except Exception as exc:
            print('  could not clear',folder.name,'-',type(exc).__name__)
    return cleared


def runner_pids():
    script=("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine } | "
            "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")
    out=subprocess.run(['powershell','-NoProfile','-NonInteractive','-Command',script],capture_output=True,
                       timeout=60,creationflags=HIDE).stdout.decode('utf8','replace').strip()
    rows=json.loads(out) if out else []
    rows=[rows] if isinstance(rows,dict) else rows
    return [r['ProcessId'] for r in rows if RUNNER in (r.get('CommandLine') or '').lower()]


def kill(pid):
    return subprocess.run(['taskkill','/PID',str(pid),'/T','/F'],capture_output=True,timeout=30,
                          creationflags=HIDE).returncode==0


def main():
    print('Formics emergency stop')
    names=flag_projects()
    print('  stop flag set:',', '.join(names) or 'no autonomous projects')
    pids=runner_pids()
    for pid in pids:
        print('  terminating runner',pid,'and its workers:','done' if kill(pid) else 'already gone')
    time.sleep(1)
    left=runner_pids()
    print('  runners still running:',left or 'none')
    if not left:
        print('  released stale runs:',', '.join(clear_stale()) or 'none')
    print('Auto-requests stay as configured. Use HADS Project Settings to review limits before running again.')
    return 0 if not left else 1


if __name__=='__main__':
    code=main()
    if sys.stdin and sys.stdin.isatty():
        input('Press Enter to close.')
    sys.exit(code)
