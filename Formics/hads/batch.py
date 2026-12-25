"""One operator-approved wave of ready file assignments. No automatic retries."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import time
from . import auto, subscription, agent_clients as clients, provider_limits as budgets, reservations, departments
from .claude_project import check_project
from .context import safe
from .store import packet
from .workspace import require, manifest


def preview(store,s,keys):
    repo=Path(s['binding']['repo'])
    limits=auto.limits(s)
    run=s['build']['auto']['run']
    require(not run.get('pending_only') and not run.get('only'),'Finish isolated work before a batch')
    if any(s['tasks'].get(k,{}).get('engine')==budgets.GO for k in keys):
        require(not run.get('client_pause'),auto.run_scope.CLIENT_PAUSE)
    require(not s['owner'] and s['mode']=='paused' and not s.get('rust_gate')
            and s['build']['auto']['run']['state'] not in ('starting','running'),'Pause the active project first')
    require(keys and len(keys)==len(set(keys)) and auto.active_count(s)+len(keys)<=limits['concurrency'],
            'Select ready files within project concurrency and free worker slots')
    require(limits['auto_requests'] and len(s['usage'])+len(keys)<=auto.request_cap(s,limits),'Project request limit or disabled')
    require(not auto.profiles.preflight(s,check_spend=False) and manifest(repo)==s['snapshot'],'Resolve project changes or preflight')
    needs={}
    requests={}
    dept_used={}
    for key in keys:
        require(key in auto.priority(s),'Task no longer ready')
        t=s['tasks'][key]
        require(auto.attempts_left(t,limits),'Attempt limit reached')
        c=t['engine']
        d=auto.draft(store,s,t,repo,0)
        safe(d['prompt'])
        require(len(d['prompt'].encode())<=auto.reservations.PROMPT_BYTES,'Prompt too large')
        if clients.manual(c):
            clients.arguments(c,d['model'])
        # Heterogeneous requests add up per provider before admission.
        needs[c]=reservations.add(needs.get(c,{}),reservations.need(d['estimate']))
        problem=budgets.blocked(s,c,needs[c])
        require(not problem,problem)
        requests[key]=auto.request_of(d,t['path'])
        cost=d['estimate'].get('usd') or 0
        if cost:
            # Department envelopes are charged per subtree; preview must add up every selected
            # request the way reserve_batch() does, not only the first one that crosses a budget.
            for manager in departments.chain(s,t):
                dept_used[manager['id']]=round(dept_used.get(manager['id'],0)+cost,6)
    dollars=sum(n.get('usd',0) for n in needs.values())   # Go and priced added agents
    require(not dollars or round(auto.spent(s)+dollars,6)<=limits['spend_cap'],'Project spend cap')
    for manager_id in sorted(dept_used):
        env=(s['tasks'].get(manager_id) or {}).get('department') or {}
        if 'budget' in env:
            projected=round(departments.spent(s,manager_id)+dept_used[manager_id],6)
            require(projected<=env['budget'],
                    f"Department {env['name']} budget reached (${env['budget']:.2f}). Ask the lead to amend it")
    return requests


def totals(requests):
    """Per-provider request count, reserved tokens and Go dollars for the approval screen."""
    out={}
    for r in requests.values():
        row=out.setdefault(r.client,dict(requests=0,tokens=0,usd=0.0))
        row.update(requests=row['requests']+1,tokens=row['tokens']+r.reserve,usd=round(row['usd']+r.usd,4))
    return out


def run(store,s,requests,go_key=None):
    repo=Path(s['binding']['repo'])
    require(check_project(store,s['id'],repo)==s and preview(store,s,list(requests))==requests,'Batch changed. Preview again.')
    if any(r.client==budgets.GO for r in requests.values()):
        require(auto.provider.valid_key(go_key),'Go key required')
    store.takeover((s['owner'],s['generation']),candidate=packet(s))
    reserved={}
    stop=threading.Event()
    def heartbeat():
        while not stop.wait(30):
            try:
                with store.edit('lease renewal'):
                    pass
            except Exception:
                return
    try:
        with store.edit({'approved_batch':list(requests)}) as now:
            require(now['cursor']==s['cursor']+1,'Stale approval')
            now['mode']='running'
            now['build']['auto']['run'].update(state='running',started=time.time(),ended=None,stop=False,reason=None)
        threading.Thread(target=heartbeat,daemon=True).start()
        # One transaction: every request is admitted against the summed provider caps, or none is.
        reserved.update(auto.reserve_batch(store,requests,repo))
        with ThreadPoolExecutor(max_workers=len(reserved)) as pool:
            jobs=[]
            for key,req in reserved.items():
                if req['client']==budgets.GO:
                    jobs.append(pool.submit(auto.worker,store,repo,req,go_key))
                else:
                    jobs.append(pool.submit(subscription.execute,store,repo,req,requests[key]))
            for job in jobs:
                job.result()
    finally:
        stop.set()
        with store.edit('release') as now:
            for key,req in reserved.items():
                t=now['tasks'][key]
                if t.get('owner')==req['id']:
                    now['usage'][req['id']]['state']='interrupted'
                    t.update(status='failed',owner='',reason='Interrupted batch. Review before retrying.')
            now['build']['auto']['run'].update(state='stopped',stop=False,ended=time.time(),reason='Batch ended. Check Reviews and Tasks.')
            now.update(owner='',mode='paused')
