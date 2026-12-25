import argparse, json, sys, sqlite3, platform, time, threading, subprocess
from pathlib import Path
from importlib.metadata import version
from .store import HOME, Store, init, packet, restore, uid
from .context import record,safe,retrieve
from .workspace import require,manifest,encode,digest
from .scheduler import add,answer,replace,decide,reconcile,drain,advance,plan

ROOT=Path(__file__).resolve().parents[1]
def doctor():
    db=sqlite3.connect(':memory:')
    try:
        db.execute('create virtual table probe using fts5(body)')
        fts=True
    except sqlite3.Error:
        fts=False
    finally:
        db.close()
    def ver(*args):
        return subprocess.check_output(args,timeout=30,text=True).strip()
    return dict(python=platform.python_version(),sqlite=sqlite3.sqlite_version,fts5=fts,
        langgraph=version('langgraph'),saver=version('langgraph-checkpoint-sqlite'),
        git=ver('git','--version'),provider='offline',live=False)

def command(store,line):
    safe(line)
    cmd,_,arg=line.strip().partition(' ')
    if cmd=='/status':
        return packet(store.read())
    if cmd=='/worktrees':
        return store.read().get('worktrees',{})
    if cmd=='/stage':
        from .worktrees import stage
        return stage(store,arg.split())
    if cmd=='/recheck':
        from .worktrees import recheck
        return recheck(store,arg.split())
    if cmd=='/release':
        from .worktrees import release
        return release(store,arg)
    if cmd=='/suite':
        from .suites import register
        if arg:
            register(store,json.loads(arg))
        return store.read().get('suite')
    if cmd=='/test':
        from .suites import run_suite
        return run_suite(store)
    if cmd=='/packet':
        from .recovery import brief
        return brief(store.read())
    if cmd=='/review-recovery':
        with store.edit({'recovery_review':arg},'operator') as s:
            require(arg and arg==s.get('recovery_review') and s['mode']=='paused','Review digest mismatch')
            require(all(a['state']=='done' for a in s['actions'].values()) and
                    manifest(s['binding']['repo'])==s['snapshot'],'Reconcile effects and drift first')
            s.pop('recovery_review')
        return packet(store.read())
    if cmd=='/events':
        return store.events(int(arg or 0))
    if cmd=='/usage':
        from .policy import report
        return report(store.read())
    if cmd=='/changes':
        from .audit import changes
        return changes(store.read())
    if cmd=='/accept-revision':
        from .audit import accept_changes
        accept_changes(store,arg)
        return packet(store.read())
    if cmd=='/lessons-export':
        from .lessons import export
        return export(store,arg.split())
    if cmd=='/lessons-library':
        from .lessons import browse
        return [dict(id=e['id'],title=e['title'],origin=e['origin'],text=e['text'][:300]) for e in browse(arg)[:20]]
    if cmd=='/lessons-import':
        from .lessons import import_
        return import_(store,arg.split())
    if cmd=='/knowledge':
        record(store,**json.loads(arg))
        return packet(store.read())
    if cmd=='/backup':
        return str(store.backup())
    if cmd=='/rotate':
        return store.rotate()
    if cmd=='/budget' and not arg:
        return store.read()['remaining']
    if cmd=='/show':
        return store.read()['tasks'][arg]
    if cmd=='/page':
        h,_,offset=arg.partition(' ')
        start=int(offset or 0)
        return store.get(h).decode()[start:start+2000]
    if cmd=='/find':
        return retrieve(store,store.read(),'global',arg,3000)
    if cmd=='/plan':
        plan(store,json.loads(arg))
    elif cmd=='/task':
        add(store,**json.loads(arg))
    elif cmd=='/answer':
        event,_,reply=arg.partition(' ')
        answer(store,event,reply)
    elif cmd in ('/cancel','/replace'):
        replace(store,arg,cmd=='/cancel')
    elif cmd in ('/approve','/reject'):
        decide(store,arg,cmd=='/approve')
    elif cmd=='/reconcile':
        reconcile(store,arg)
    elif cmd=='/remember':
        key,_,body=arg.partition(' ')
        record(store,key,body)
    elif cmd=='/help':
        return '/status /pause /resume /suite [JSON] /test /worktrees /stage TASKS /recheck SLOTS /release SLOT /budget [remaining] /usage /backup /task JSON /plan ARRAY /approve ID /reject ID /rotate /packet /events OFFSET /show TASK /answer EVENT TEXT /replace TASK /cancel TASK /reconcile ID /constraint TEXT /remember KEY TEXT /knowledge JSON /find TEXT /page HASH OFFSET /changes /accept-revision DIGEST /review-recovery DIGEST /quit'
    else:
        require(cmd in ('/resume','/pause','/quit','/budget','/constraint') or not cmd.startswith('/'),'Unknown command')
        body=line if len(line)<2000 else {'object':store.put(line.encode())}
        with store.edit(body,'operator') as s:
            if cmd=='/resume':
                require(not s.get('recovery_review'),'Review restored history first')
                require(not any(x['status'] in ('creating','checking') for x in s.get('worktrees',{}).values()),
                        'Checkouts need reconciliation')
                require(manifest(s['binding']['repo'])==s['snapshot'],'Workspace drift')
                require(all(a['state']=='done' for a in s['actions'].values()),'Reconcile first')
                s['mode']='running'
                advance(s)
            elif cmd in ('/pause','/quit'):
                s['mode']='paused'
            elif cmd=='/budget':
                require(int(arg)>=0,'Negative budget')
                s['remaining']=int(arg)
                for t in s['tasks'].values():
                    if t.get('reason')=='Budget, privacy, quality or context limit' and t['status']=='blocked':
                        t.update(status='ready',reason='')
            elif cmd=='/constraint':
                require(arg,'Missing restriction')
                s['constraints'].append(arg)
                s['mode']='paused'
                s['last']=line
            else:
                s['last']=body
                s['queue'].append(body)
                s['mode']='paused'
                return 'Recorded and paused. Use /plan with a JSON array of file assignments or /task for one.'
    return packet(store.read())

def show(value):
    print(json.dumps(value,indent=2,ensure_ascii=True),flush=True)

def chat(store,force):
    s=store.read()
    show(store.takeover((s['owner'],s['generation']),force))
    wake=threading.Event()
    stop=threading.Event()
    def work():
        while not stop.is_set():
            if not wake.wait(30):
                try:
                    with store.edit('lease renewal'):
                        pass
                except Exception as e:
                    show(str(e))
                    return
                continue
            wake.clear()
            if stop.is_set():
                return
            try:
                drain(store)
                show(packet(store.read()))
            except Exception as e:
                show(str(e))
                try:
                    command(store,'/pause')
                except ValueError:
                    return
    worker=threading.Thread(target=work)
    worker.start()
    print('Offline controller. /help lists commands.')
    try:
        while True:
            try:
                line=input('Formics> ').strip()
                if not line:
                    continue
                if line=='/quit':
                    break
                show(command(store,line))
                if line.split()[0] in ('/resume','/task','/answer','/approve','/replace','/budget'):
                    wake.set()
            except (EOFError,KeyboardInterrupt):
                break
            except Exception as e:
                show(str(e))
    finally:
        stop.set()
        wake.set()
        try:
            command(store,'/quit')
        finally:
            worker.join()
        with store.edit('release') as s:
            s['owner']=''
        print('Paused and closed')

def main():
    p=argparse.ArgumentParser(description='Formics project controller')
    actions=['doctor','monitor','init','status','verify','chat','backup','restore','recover','migrate']
    if (ROOT/'tests').is_dir():
        actions.append('selftest')
        p.add_argument('--isolated',action='store_true')
    p.add_argument('action',choices=actions)
    p.add_argument('--id')
    p.add_argument('--home',type=Path,default=HOME)
    p.add_argument('--project')
    p.add_argument('--repo',type=Path)
    p.add_argument('--goal',default='Verify the offline Formics controller')
    p.add_argument('--provider',choices=['fake'],default='fake')
    p.add_argument('--takeover',action='store_true')
    p.add_argument('--source',type=Path)
    p.add_argument('--dest',type=Path)
    a=p.parse_args()
    if a.action=='selftest':
        import unittest
        require(a.isolated,'Use --isolated')
        suite=unittest.defaultTestLoader.discover(str(ROOT/'tests'))
        require(suite.countTestCases()>0,'Missing tests')
        sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
    if a.action=='monitor':
        if (ROOT/'hads'/'monitor.py').is_file():
            from .monitor import launch
        else:
            from .core_monitor import launch
        return launch(a.home.resolve(),a.project or 'hads-local')
    if a.action=='doctor':
        return show(doctor())
    if a.action=='restore':
        require(a.source and a.dest,'Supply --source and a new --dest')
        return show(str(restore(a.source,a.dest)))
    require(a.project,'Supply --project')
    if a.action=='recover':
        from .recovery import recover
        require(a.source and a.dest and a.id,'Supply --source, new --dest and --id')
        return show(recover(a.source,a.dest,a.project,a.id))
    if a.action=='init':
        require(a.repo,'Supply --repo')
        return show(init(a.project,a.repo,safe(a.goal),a.home))
    store=Store(a.project,a.home.resolve())
    if a.id:
        require(a.id==store.read()['id'],'Project ID mismatch')
    if a.action=='status':
        show(packet(store.read()))
    elif a.action=='verify':
        from .recovery import verify_history
        show(verify_history(store))
    elif a.action=='migrate':
        show(store.migrate())
    elif a.action=='backup':
        show(str(store.backup()))
    elif a.action=='chat':
        chat(store,a.takeover)
if __name__=='__main__':
    try:
        main()
    except (ValueError,OSError,sqlite3.Error) as e:
        sys.exit(str(e))
