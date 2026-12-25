from .workspace import require
import time

OFFLINE=('opencode-fixture',)
HOSTED=('opencode-free','opencode-go')
METERED=('opencode-go',)
WORKTREE_POOL='.codex'

def lease_seconds():
    from .free_provider import GO_WORKER_SECONDS
    return max(240,GO_WORKER_SECONDS+120)

def reserve(s,t,key,supervised):
    from .free_provider import (PREFERENCE, WORKER_SECONDS, RESERVATION, GO_MODEL, GO_MODELS,
                                BUILD_RESERVE, BUILD_MAX_ATTEMPTS, worker_seconds)
    timeout=worker_seconds(t['engine']=='opencode-go')+40
    permit=s.get('pilot',{})
    go=t['engine']=='opencode-go'
    if 'build' in s:
        previous=s['usage'].get(t.get('retry_of'),{})
        allowed=(go and permit.get('go') and permit.get('model') in GO_MODELS
                 and permit['model']==t.get('chosen') and key in s['build']['order']
                 and (permit['attempt']==1 or (2<=permit['attempt']<=BUILD_MAX_ATTEMPTS and
                      permit.get('retry_of')==t.get('retry_of') and
                      previous.get('task')==key and previous.get('attempt')==permit['attempt']-1))
                 and permit.get('prompt')==t.get('prompt_hash'))
    else:
        allowed=(permit.get('model')==GO_MODEL and permit.get('go') and permit['attempt']==3 if go
                 else permit.get('model') in PREFERENCE and permit['attempt']<=2)
    require(supervised and permit.get('state')=='authorized' and allowed
            and permit['task']==key and permit['generation']==s['generation'] and permit['attempt']==t['attempt']+1
            and permit['revision']==t['revision'] and permit['expires']>time.time(),'No current trial permit')
    model=permit['model']
    # Build calls keep the fixed reservation and split it between input and output.
    size=BUILD_RESERVE-t['output']-256 if 'build' in s else 24576
    total=size+t['output']+256
    require(total==(BUILD_RESERVE if 'build' in s else RESERVATION) and total<=min(s['remaining'],t['budget']),'Insufficient trial budget')
    why=t.get('retry_reason') or t.get('why') or ('Operator approved one Go Plus proposal' if go else 'Operator approved one native free-tier proposal')
    permit['state']='spent'

    return model,total,why,size,timeout

def offline_engine(store,req):
    from .local import offline_engine
    return offline_engine(store,req)

def validate_part(path,raw):
    from .game import check_part
    return check_part(path,raw)

import tempfile,threading
from pathlib import Path
from http.server import ThreadingHTTPServer
from .workspace import encode
class OpenCodeFixture:
    """A new tool-denied CLI process for one synthetic addition task."""
    def __call__(self,req):
        from .adapters import proposal
        from smoke import Provider,invoke,ANSWER
        require(req['fixture']==dict(path='add.py',content='def add(a, b):\n    return a + b\n'),'Synthetic fixture only')
        with tempfile.TemporaryDirectory() as d, ThreadingHTTPServer(('127.0.0.1',0),Provider) as server:
            server.calls=0
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                line=invoke(Path(d),server.server_port)
                require(server.calls==1 and line==ANSWER,'Unexpected helper or response')
            finally:
                server.shutdown()
        text=encode(dict(path='add.py',content='def add(a, b):\n    '+line+'\n'))
        return proposal(req,text),len(encode(req['messages']).encode()),len(text.encode())

def reliability(s,profile=None):
    """Project-local evidence only. A held reservation is never a cost observation.
    With profile, only calls made under that worker profile count. Rows without one are legacy."""
    from .free_provider import LEGACY_PROFILE
    rows={}
    for u in s['usage'].values():
        if u.get('engine')!='opencode-go' or not u.get('invocations'):
            continue
        if profile is not None and u.get('profile',LEGACY_PROFILE)!=profile:
            continue
        row=rows.setdefault(u['model'],dict(calls=0,verified=0,failed=0,timeouts=0,
                                            settled=0,estimated_cost=0,held=0))
        row['calls']+=1
        row['verified']+=int(u['verified'])
        row['failed']+=int(u['state']=='error' or u.get('checks_failed',False))
        row['timeouts']+=int(u.get('failure') in ('TimeoutExpired','TimeoutError','WorkerStalled'))
        if u['state']=='settled':
            row['settled']+=1
            row['estimated_cost']+=u['cost']
        else:
            row['held']+=u['reserved']
    return rows

def worker_rows(s,now):
    rows=[]
    for u in sorted(s['usage'].values(),key=lambda row:row.get('deadline',0),reverse=True):
        if u.get('engine') not in ('opencode-free','opencode-go'):
            continue
        # Planning jobs have no build task. They are shown by their design scope.
        task=s['tasks'].get(u['task']) or dict(status='verified' if u.get('verified') else 'failed',path=u['task'])
        phase=u.get('phase','Checking price')
        diagnostic=u.get('diagnostic') or {}
        detail=diagnostic.get('hint','Awaiting client output')
        if diagnostic:
            detail+=f" · {diagnostic['stdout_bytes']} B out / {diagnostic['stderr_bytes']} B err"
            if diagnostic.get('exit_code') is not None:
                detail+=' · exit '+str(diagnostic['exit_code'])
            stream=diagnostic.get('stream') or {}
            if stream.get('chunks'):
                detail+=f" · {stream['reasoning_chars']:,} reasoning / {stream['answer_chars']:,} answer chars"
                if stream.get('idle_seconds') is not None:
                    detail+=f" · idle {stream['idle_seconds']:.0f}s"
            if stream.get('provider_error'):
                detail+=' · '+stream['provider_error'][:80]
            if diagnostic.get('reason'):
                detail+=' · '+str(diagnostic['reason'])[:60]
            if diagnostic.get('reported'):
                detail+=f" · reported {diagnostic['reported'].get('output',0)} out tokens"
            if diagnostic.get('stages') and diagnostic['stages'][-1]!=diagnostic.get('hint'):
                detail+=' · reached '+diagnostic['stages'][-1]
        if (u.get('repair') or s.get('build',{}).get('auto')) and u['state']=='settled' and not u.get('checks_failed'):
            phase=u['phase']
            detail=u.get('review',detail)
        elif u.get('checks_failed'):
            phase='Checks failed'
        elif u['state']=='settled':
            phase={'verified':'File verified','failed':'Checks failed','blocked':'Review'}.get(task['status'],task['status'])
            if task.get('operation'):
                choice=s['approvals'][task['operation']]['decision']
                if choice in ('rejected','denied'):
                    phase='Write declined'
            if task.get('stage_test'):
                detail=str(task['stage_test']['passed'])+' checks passed'
        elif u['state']=='error' and not diagnostic:
            detail=u.get('failure','No client diagnostics recorded')
            if 'phase' not in u:
                phase='Timeout (legacy)' if u.get('invocations') else 'Price check failed'
        if u['engine']=='opencode-go':
            phase='Go · '+phase
        elapsed='-'
        if u.get('started'):
            seconds=max(0,int(u.get('ended',now)-u['started']))
            elapsed=f"{seconds}s / {u['timeout']}s"
        elif u.get('invocations'):
            elapsed='50s limit'
        rows.append([task['path']+' #'+str(u['attempt']) if 'build' in s else u['attempt'],phase,elapsed,detail])
    return rows
