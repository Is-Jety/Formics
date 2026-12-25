"""Background runner for one autonomous HADS project. Started only by the project's hads_run tool.
It has no console, so start-up failures are recorded in the ledger and in the project's runner.log."""
import sys
import time
import traceback
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from hads.claude_project import STATE, check_project
from hads.store import Store

if __name__=='__main__':
    name,ident,repo,*extra=sys.argv[1:]
    store=Store(name,STATE)
    try:
        from hads import auto
        check_project(store,ident,repo)
        if extra:
            from hads.repair import run
            run(store,ident,repo,*extra)
        else:
            auto.run(store,ident,repo)
        from hads import codegraph
        codegraph.freshen(repo)            # the code graph, in projects that have one
    except Exception as exc:
        with (store.folder/'runner.log').open('a',encoding='utf8') as log:
            log.write(time.strftime('%Y-%m-%d %H:%M:%S')+' runner failed\n'+traceback.format_exc()+'\n')
        try:
            with store.edit({'run':'failed','error':type(exc).__name__},'operator',acquire=True) as s:
                run=s['build']['auto']['run']
                if run.get('state') in ('starting','running'):
                    run.update(state='failed',reason='Runner error: '+type(exc).__name__+'. See runner.log in the project state folder.',
                               ended=time.time())
        except Exception:
            pass
        raise
