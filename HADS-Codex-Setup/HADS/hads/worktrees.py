"""Parallel, detached verification checkouts. Only the controller touches the ledger."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from .store import uid
from .workspace import git, digest, manifest, require, scoped
from .suites import evaluate

from .adapters import extension
POOL = Path.home()/extension.WORKTREE_POOL/'worktrees'
MAX_SLOTS = 4


def inspect_checkout(s, slot):
    repo=Path(s['binding']['repo'])
    location=Path(slot['path'])
    require(location==POOL/('hads-'+slot['id'])/repo.name and location.resolve()==location
            and not location.is_junction(),'Unexpected checkout path')
    common=Path(git(location,'rev-parse','--path-format=absolute','--git-common-dir')).resolve()
    require(common==(repo/'.git').resolve(),'Different repository')
    require(git(location,'rev-parse','HEAD')==slot['head'] and not
            git(location,'symbolic-ref','-q','HEAD',optional=True),'Checkout changed')
    require(not git(location,'status','--porcelain','--ignored','--untracked-files=all'),
            'Checkout has changes. Preserve and review it')
    return location


def run_check(s, slot, raw):
    from .scheduler import validate
    root=inspect_checkout(s,slot)
    task=s['tasks'][slot['task']]
    p=scoped(root,task['path'])
    content=p.read_bytes() if p.exists() else None
    if (digest(content) if content is not None else None)!=task['original']:
        # Clean checkouts at one commit can differ under Windows autocrlf.
        # Keep the original byte digest for all primary checkout writes.
        primary=scoped(s['binding']['repo'],task['path']).read_bytes()
        require(content is not None and b'\0' not in content and digest(primary)==task['original']
                and content.replace(b'\r\n',b'\n')==primary.replace(b'\r\n',b'\n'),'Baseline mismatch')
    require(digest(raw)==slot['stage'],'Candidate changed')
    result=validate(task,raw)
    project=evaluate(s,{task['path']:raw},full=True,root=root)
    require(project is None or project['ok'],'Project suite rejected this candidate')
    inspect_checkout(s,slot)
    return {'task_test':result,'project':project}


def stage(store, keys):
    require(0<len(keys)<=MAX_SLOTS and len(set(keys))==len(keys),'Select one to four distinct tasks')
    slots=[]
    with store.edit({'reserve_checkouts':keys},'operator') as s:
        require(s['mode']=='paused' and not s.get('recovery_review'),'Pause first')
        root=Path(s['binding']['repo'])
        snap=s['snapshot']
        require(snap['head'] and manifest(root)==snap and not snap['dirty'] and
                not git(root,'status','--porcelain'),'A clean committed baseline is required')
        require(not any(row.startswith(('120000 ','160000 ')) for row in
                        git(root,'ls-tree','-r','HEAD').splitlines()),'Linked files or submodules need separate review')
        pool=s.setdefault('worktrees',{})
        active=[x for x in pool.values() if x['status'] not in ('released','missing')]
        require(len(active)+len(keys)<=MAX_SLOTS and not set(keys).intersection(x['task'] for x in active),
                'Slot busy or pool full')
        for key in keys:
            task=s['tasks'][key]
            require(task['status']=='blocked' and task.get('reason')=='approval'
                    and task['revision']==digest(snap) and s['approvals'][task['operation']]['decision']=='pending',
                    'Choose staged tasks awaiting approval')
            token=uid()[:16]
            path=POOL/('hads-'+token)/root.name
            require(not path.exists() and path.resolve()==path,'Invalid slot path')
            slot=dict(id=token,path=str(path),task=key,head=snap['head'],attempt=task['attempt'],
                      stage=task['stage'],status='creating',generation=s['generation'])
            slots.append(slot)
            pool[token]=slot
            task['slot']=token
    # Mutate Git's shared worktree registry serially. Only read-only tests run in parallel.
    pending={}
    try:
        with ThreadPoolExecutor(max_workers=len(slots)) as executor:
            for slot in slots:
                with store.edit({'checkout':slot['id']}) as current:
                    require(current['mode']=='paused' and current['snapshot']==snap and
                            current['generation']==slot['generation'],'Ownership or revision changed')
                    path=Path(slot['path'])
                    path.parent.mkdir(parents=True,exist_ok=False)
                    git(root,'worktree','add','--detach',str(path),slot['head'])
                    current['worktrees'][slot['id']]['status']='checking'
            for slot in slots:
                pending[slot['id']]=executor.submit(run_check,s,slot,store.get(slot['stage']))
    finally:
        with store.edit({'checked':[x['id'] for x in slots]}) as current:
            for slot in slots:
                record=current['worktrees'][slot['id']]
                future=pending.get(slot['id'])
                task=current['tasks'][slot['task']]
                if future and not future.exception() and current['snapshot']==snap and task['attempt']==slot['attempt']:
                    record.update(status='passed',proof=future.result())
                else:
                    record.update(status='failed',error=type(future.exception()).__name__ if future else 'Interrupted')
    return [current['worktrees'][x['id']] for x in slots]


def enforce(s,task):
    if not task.get('slot'):
        return
    slot=s['worktrees'][task['slot']]
    require(slot['status']=='passed' and slot['attempt']==task['attempt'] and slot['stage']==task['stage']
            and slot['head']==s['snapshot']['head'],'Worktree check incomplete or stale')
    inspect_checkout(s,slot)


def release(store,token):
    with store.edit({'release_checkout':token},'operator') as s:
        require(s['mode']=='paused','Pause first')
        slot=s['worktrees'][token]
        require(slot['status'] not in ('released','missing'),'Already released')
        task=s['tasks'][slot['task']]
        require(task['status'] in ('verified','failed','cancelled') or task['attempt']!=slot['attempt'],
                'Resolve or cancel the task before release')
        root=s['binding']['repo']
        if not Path(slot['path']).exists():
            require(slot['path'].replace('\\','/') not in git(root,'worktree','list','--porcelain'),
                    'Git still tracks the missing checkout')
            slot['status']='missing'
        else:
            path=inspect_checkout(s,slot)
            git(root,'worktree','remove',str(path))
            slot['status']='released'
        return slot['status']


def recheck(store,tokens):
    require(0<len(tokens)<=MAX_SLOTS and len(set(tokens))==len(tokens),'Select distinct slots')
    with store.edit({'recheck':tokens},'operator') as s:
        require(s['mode']=='paused' and not s.get('recovery_review')
                and manifest(s['binding']['repo'])==s['snapshot'],'Review workspace first')
        for token in tokens:
            slot=s['worktrees'][token]
            task=s['tasks'][slot['task']]
            require(slot['status'] in ('failed','passed') and slot['head']==s['snapshot']['head']
                    and task.get('slot')==token and task['attempt']==slot['attempt']
                    and task['status']=='blocked' and task['reason']=='approval','Stale checkout')
            slot.update(status='checking',generation=s['generation'])
    with ThreadPoolExecutor(max_workers=len(tokens)) as executor:
        jobs={token:executor.submit(run_check,s,s['worktrees'][token],store.get(s['worktrees'][token]['stage']))
              for token in tokens}
    with store.edit({'rechecked':tokens}) as current:
        require(current['generation']==s['generation'] and current['snapshot']==s['snapshot'],'Session changed')
        for token,job in jobs.items():
            slot=current['worktrees'][token]
            if job.exception():
                slot.update(status='failed',error=type(job.exception()).__name__)
            else:
                slot.pop('error',None)
                slot.update(status='passed',proof=job.result())
    return {token:current['worktrees'][token]['status'] for token in tokens}
