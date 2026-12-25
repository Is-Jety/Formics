"""Operator reconciliation for media requests and jobs. 3.16.0 · UNTESTED.

rows() derives one record per worker media request and per standalone job that needs attention.
act() applies one explicit operator decision inside a ledger transaction. Nothing here dispatches a
call, retries automatically, deletes stored bytes or rewrites usage records. Every decision appends
to a reconciliation history on the request and job, so earlier evidence stays readable.

States
  open        worker request waiting for the lead (or a department manager's proposal)
  proposed    a department manager proposed tool arguments; waits for operator approval (3.19.0)
  queued      lead proposal approved, job waiting for the runner
  stranded    job refused at dispatch (tool health, permissions, budget). It will not run as is
  running     a call is in flight
  review      a returned file waits in Monitor > Reviews
  uncertain   interrupted: the call may have run and charged. No result is recorded
  late        a result arrived after interruption and is stored, not staged
  failed      the call returned an error or the wrong file type (a recorded outcome)
  stale       the request or job no longer matches its assignment (cancelled, redone or moved on)
  resolved    done, declined, answered, superseded, closed or released

Actions (offered per state, always with an operator note)
  decline     open request: decline for the worker; resumes the blocked assignment
  approve     proposed request: consent to one call with the manager's arguments (same checks as hads_asset)
  withdraw    queued/stranded job: supersede before dispatch; resumes the assignment
  close       stale request: close without touching the assignment
  release     uncertain/failed/late job: free the target path. Prior effects stay recorded
  reopen      uncertain/failed/superseded request: release the job, reopen the request for a new
              lead proposal and consent. Re-blocks the assignment only if it has not moved on
  stage       late result: stage the stored file for normal operator review
  retry       standalone uncertain/failed job: queue one more lead-approved attempt
"""
import json
import time
from . import assets, capabilities, resume
from .context import safe
from .workspace import digest, require

RESOLVED=('done','declined','answered','superseded','closed','released','enrolled')


def _task_waits(s,r,rid):
    t=s['tasks'].get(r['tasks'][0]) if r.get('tasks') else None
    return bool(t and t['status']=='blocked' and t.get('capability_request')==rid)


def _evidence(s,jid):
    calls=[]
    for k,u in s.get('usage',{}).items():
        if u.get('asset')==jid:
            calls.append(dict(call=k[:8],attempt=u.get('attempt'),state=u.get('state'),phase=u.get('phase'),
                              failure=u.get('failure'),cost=u.get('cost'),late=bool(u.get('late')),
                              ended=u.get('ended')))
    items=[dict(id=k[:8],decision=i['decision'],type=i['type'],bytes=i['bytes'],note=i.get('note',''))
           for k,i in assets.view(s)['items'].items() if i['job']==jid]
    return calls,items


def classify(s,r,rid,j):
    """(state, actions). r or j may be None (standalone job, or request without a job)."""
    status=r['status'] if r else None
    if r and status in ('open','escalated'):
        if not _task_waits(s,r,rid):
            return 'stale',['close']
        if r.get('proposal'):
            return 'proposed',['approve','decline']
        return 'open',['decline']
    if j is None:
        return ('resolved',[]) if status in RESOLVED else ('stale',['close'])
    js=j['status']
    late=[x for x in j.get('late',[]) if x.get('hash') and not x.get('staged')]
    standalone=not r
    if js=='ready':
        if r and not _task_waits(s,r,rid):
            return 'stale',['withdraw']
        return ('stranded' if j.get('reason') else 'queued'),['withdraw']
    if js=='running':
        return 'running',[]
    if js=='review':
        return 'review',[]
    if js=='interrupted':
        actions=(['stage'] if late else [])+['release']+(['retry'] if standalone and not late else
                                                         [] if standalone else ['reopen'])
        return ('late' if late else 'uncertain'),actions
    if js=='failed':
        actions=(['stage'] if late else [])+['release']+(['retry'] if standalone else ['reopen'])
        return 'failed',actions
    reopen=['reopen'] if r and status in ('interrupted','failed','superseded') else []
    if js in assets.FREE and (late or reopen):
        return ('late' if late else 'resolved'),(['stage'] if late else [])+reopen
    return 'resolved',[]


def fingerprint(s,rid,jid):
    r=capabilities.view(s)['requests'].get(rid) if rid else None
    j=assets.view(s)['jobs'].get(jid) if jid else None
    t=s['tasks'].get(r['tasks'][0]) if r and r.get('tasks') else None
    return digest(dict(r=r,j=j,t=t and {k:t.get(k) for k in ('status','capability_request','owner','attempt')}))


def rows(s):
    """Worker media requests (newest first), then standalone jobs needing a decision."""
    jobs=assets.view(s)['jobs']
    out=[]
    reqs=sorted(((k,r) for k,r in capabilities.view(s)['requests'].items() if r.get('media')),
                key=lambda kv:-kv[1]['created'])
    linked=set()
    health=capabilities.health(s)       # stat once per listing, not per row
    for rid,r in reqs:
        # The latest job for this request; earlier released jobs stay in history.
        mine=sorted((j for j in jobs.values() if j.get('request')==rid),key=lambda j:j['created'])
        linked.update(j['id'] for j in mine)
        j=jobs.get(r.get('job')) or (mine[-1] if mine else None)
        state,actions=classify(s,r,rid,j)
        out.append(_row(s,'request:'+rid,rid,r,j,mine,state,actions,health))
    for jid,j in sorted(jobs.items(),key=lambda kv:-kv[1]['created']):
        if jid in linked or j.get('request'):
            continue
        state,actions=classify(s,None,None,j)
        if state=='resolved' and not actions:
            continue
        out.append(_row(s,'job:'+jid,None,None,j,[j],state,actions,health))
    return out


def _row(s,key,rid,r,j,history,state,actions,health):
    task=(r['tasks'][0] if r and r.get('tasks') else j.get('assignment') if j else None)
    t=s['tasks'].get(task) if task else None
    cap=capabilities.view(s)['enrolled'].get(j['capability'] if j else r['name']) or {}
    spec=r['media'] if r else dict(operation=j['operation'],path=j['target'].get('path') or 'section '+j['target'].get('section',''))
    calls,items=[],[]
    for h in history:
        c,i=_evidence(s,h['id'])
        calls+= [dict(x,job=h['id']) for x in c]
        items+= [dict(x,job=h['id']) for x in i]
    return dict(key=key,request=rid,job=j and j['id'],state=state,actions=actions,
                task=task,task_status=t and t['status'],tool=cap.get('name') or (r and r['name']) or (j and j['capability']),
                operation=spec['operation'],path=spec['path'],
                estimated_cost=j.get('estimated_cost') if j else cap.get('cost'),
                data_policy=j.get('data_policy') if j else cap.get('data_policy'),
                attempts=sum(h.get('attempt',0) for h in history),
                reason=(j or {}).get('reason') or (r or {}).get('note') or '',
                worker_reason=r and r.get('why'),request_status=r and r['status'],job_status=j and j['status'],
                proposal=r and r.get('proposal'),manager_question=_manager_question(s,r),
                schema_check=_schema_check(cap,r),
                tool_health=health.get(cap.get('id')) if cap else 'not enrolled',
                terms_changed=bool(j and j.get('terms') and cap and assets.terms(cap)!=j['terms']),
                late=[dict(x,hash=x.get('hash','')[:12]) for h in history for x in h.get('late',[])],
                calls=calls,items=items,
                history=(r or j or {}).get('reconciliation',[]),
                created=(r or j)['created'])


def _schema_check(cap,r):
    from . import tool_schema
    p=(r or {}).get('proposal')
    if not p:
        return None
    if not tool_schema.for_operation(cap,r['media']['operation']):
        return 'no schema captured · read tool schemas in Monitor > Tools'
    return tool_schema.validate(cap,r['media']['operation'],p['arguments']) or None


def _manager_question(s,r):
    q=(s.get('questions') or {}).get((r or {}).get('manager_question') or '')
    return q and dict(id=q['id'][:8],holder=q['holder'],status=q['status'],route=q['route'])


def describe(row):
    """Plain text for the Monitor."""
    lines=[f"{row['state'].upper()} · {row['tool']} · {row['operation']} → {row['path']}",
           f"Assignment {row['task'] or '—'} ({row['task_status'] or 'none'}) · request {(row['request'] or '—')[:8]}"
           f" · job {row['job'] or '—'}",
           f"Estimated ${float(row['estimated_cost'] or 0):.4f} per call · data policy {row['data_policy'] or 'unknown'}"
           f" · {row['attempts']} attempt(s) · tool {row['tool_health']}"+(' · terms changed since approval' if row['terms_changed'] else '')]
    if row['worker_reason']:
        lines.append('Worker reason · '+row['worker_reason'][:400])
    if row['reason']:
        lines.append('Latest reason · '+row['reason'][:400])
    if row.get('manager_question'):
        q=row['manager_question']
        lines.append(f"Department manager · {q['holder']} · {q['status']} · route {' → '.join(q['route'])}")
    if row.get('proposal'):
        p=row['proposal']
        lines.append(f"Proposed by manager {p['by']} · arguments:\n"+json.dumps(p['arguments'],indent=2)[:2400])
        lines.append('Input schema check · '+(row.get('schema_check') or 'fits the captured schema'))
    guidance={'open':'Waiting for the lead or a department manager. You may decline for the worker; the assignment resumes without the file.',
              'proposed':'Approve to allow one call with these arguments at the cost shown, or decline. The result still needs review.',
              'queued':'Approved for one call and waiting for the runner.',
              'stranded':'Refused at dispatch and will not run as is. Fix enrollment or budget, or withdraw it.',
              'running':'A call is in flight. Wait for the result.',
              'review':'Open Monitor > Reviews to inspect the returned file.',
              'uncertain':'Interrupted. The tool may have run and charged. Check the tool before releasing or reopening.',
              'late':'A result arrived after interruption and is stored. Stage it for review or release the path.',
              'failed':'The call returned an error or the wrong file type. Release the path or reopen the request.',
              'stale':'The assignment no longer waits on this. Close or withdraw it.',
              'resolved':'No action needed.'}
    lines.append(guidance[row['state']])
    for c in row['calls']:
        lines.append(f"Call {c['call']} · job {c['job']} · attempt {c['attempt']} · {c['state']} · {c['phase'] or ''}"
                     +(' · '+c['failure'] if c['failure'] else '')+(' · late result' if c['late'] else ''))
    for x in row['late']:
        lines.append(f"Late result · {x.get('type') or x.get('failure')} · {x.get('bytes') or ''} {x['hash']}"
                     +(' · staged' if x.get('staged') else ''))
    for i in row['items']:
        lines.append(f"Review {i['id']} · job {i['job']} · {i['type']} {i['bytes']:,} bytes · {i['decision']}"
                     +(' · '+i['note'][:160] if i['note'] else ''))
    for h in row['history']:
        lines.append(f"Operator {h['action']} · {h.get('prior','')} → {h.get('after','')} · {h['note'][:200]}")
    if not row['calls']:
        lines.append('No call recorded.')
    return '\n'.join(lines)


# ---------------------------------------------------------------- operator decisions

def _approve(store,rid,expected,note):
    """Operator consent for a department manager's proposal. assets.request repeats every lead-path
    check (tool, terms, path, task, request unchanged) inside its own transaction."""
    s=store.read()
    r=capabilities.view(s)['requests'].get(rid)
    require(r and r.get('media'),'Unknown request')
    j=None
    require(fingerprint(s,rid,None)==expected or fingerprint(s,rid,r.get('job'))==expected,
            'Changed since you looked. Refresh and review again')
    state,actions=classify(s,r,rid,j)
    require('approve' in actions,f'Not available while {state}')
    p=r['proposal']
    jid='m'+rid[:12].lower()
    n=1
    while jid in assets.view(s)['jobs']:
        n+=1
        jid=f"m{rid[:12].lower()}-{n}"
    args=dict(id=jid,target=dict(path=r['media']['path']),capability=r['name'],operation=r['media']['operation'],
              arguments=p['arguments'],why=('Manager '+p['by']+' for '+r['tasks'][0]+': '+r['why'])[:600],
              assignment=r['tasks'][0],request=rid)
    assets.request(store,s,args,proposer='manager:'+p['by'],consented=True)
    record=dict(action='approve',note=note,at=time.time(),state=state,prior='open/—',after='submitted/ready',job=jid)
    with store.edit({'media_reconcile':'request:'+rid,'action':'approve'},'operator',acquire=True) as now:
        from . import notices
        notices.add(now,'media',f"Approved manager {p['by']}'s media call for {r['media']['path']} · {note[:160]}")
        rr=capabilities.state(now)['requests'][rid]
        rr['proposal']['approved']=record['at']
        rr.setdefault('reconciliation',[]).append(record)
        assets.state(now)['jobs'][jid].setdefault('reconciliation',[]).append(record)
    return record


@resume.after('media request decision')
def act(store,key,expected,action,note):
    """One operator decision. expected is the fingerprint the operator saw; any change rejects."""
    note=safe((note or '').strip())
    require(note and len(note)<=1000,'Supply a 1-1000 character note. It is kept with the request')
    kind,_,ident=key.partition(':')
    require(kind in ('request','job') and ident,'Unknown entry')
    if action=='approve':
        return _approve(store,ident,expected,note)
    with store.edit({'media_reconcile':key,'action':action},'operator',acquire=True) as s:
        reqs=capabilities.state(s)['requests']
        jobs=assets.state(s)['jobs']
        r=reqs.get(ident) if kind=='request' else None
        rid=ident if r else None
        if kind=='request':
            require(r and r.get('media'),'Unknown request')
            j=jobs.get(r.get('job')) or next(iter(sorted((x for x in jobs.values() if x.get('request')==rid),
                                                          key=lambda x:-x['created'])),None)
        else:
            j=jobs.get(ident)
            require(j and not j.get('request'),'Unknown job')
        require(fingerprint(s,rid,j and j['id'])==expected,'Changed since you looked. Refresh and review again')
        state,actions=classify(s,r,rid,j)
        require(action in actions,f'Not available while {state}')
        from . import notices
        notices.add(s,'media',f"Media request {key}: {action} · {note[:160]}")
        record=dict(action=action,note=note,at=time.time(),state=state,
                    prior=f"{r['status'] if r else '—'}/{j['status'] if j else '—'}")
        now=time.time()
        if action=='decline':
            capabilities._resolve(s,rid,'declined','Operator declined: '+note)
        elif action=='close':
            r.update(status='closed',note='Closed as stale: '+note,ended=now)
            if j and j['status']=='ready':
                j.update(status='superseded',reason='Closed as stale: '+note)
        elif action=='withdraw':
            require(j['status']=='ready' and not j['owner'],'Already dispatched')
            j.update(status='superseded',reason='Operator withdrew before dispatch: '+note)
            if r and r['status']=='submitted' and _task_waits(s,r,rid):
                assets.close_need(s,j)
            elif r and r['status']=='submitted':
                r.update(status='closed',note='Withdrawn after the assignment moved on: '+note,ended=now)
        elif action=='release':
            j.update(status='released',reason='Path released by operator: '+note,released=now)
        elif action=='retry':
            require(not any(x.get('hash') and not x.get('staged') for x in j.get('late',[])),
                    'A stored late result exists. Stage or release it first')
            require(not assets.conflict(j['target']['path'],{t['path'].casefold() for t in s['tasks'].values()})
                    if 'path' in j['target'] else True,'A file assignment now owns this path')
            # One further attempt. The cost and terms are rechecked by assets.reserve.
            j.update(status='ready',reason='',owner='',retry_approved=now)
        elif action=='stage':
            late=next(x for x in j.get('late',[]) if x.get('hash') and not x.get('staged'))
            raw=store.get(late['hash'])            # verifies the stored bytes
            cap=capabilities.view(s)['enrolled'].get(j.get('capability'),{})
            want=(j['target'].get('path') or '').rsplit('.',1)[-1].lower()
            if cap.get('kind')=='fake-verification':
                facts=assets.inspect_verification(raw)
                require(want=='vjson','The late verification report has the wrong target type')
            else:
                facts=assets.inspect(raw)
                require(not want or assets.EXT[want]==facts['type'],'The late file has the wrong type for its target')
            if 'path' in j['target']:
                others={p for k,x in jobs.items() if k!=j['id'] and 'path' in x['target'] and x['status'] not in assets.FREE
                        for p in [x['target']['path'].casefold()]}
                require(not assets.conflict(j['target']['path'],others|{t['path'].casefold() for t in s['tasks'].values()}),
                        'Another job or assignment now owns this path')
            item=assets.uid()
            assets.state(s)['items'][item]=dict(id=item,job=j['id'],hash=late['hash'],target=j['target'],decision='pending',
                                                created=now,call=late['call'],late=True,**facts)
            late['staged']=item
            j.update(status='review',reason='Late result staged for review: '+note)
            if r and r['status']!='submitted':
                r['late_job']=j['id']
        elif action=='reopen':
            cap=capabilities.view(s)['enrolled'].get(r['name'])
            require(cap and r['media']['operation'] in cap.get('operations',[])[:8]
                    and capabilities.health(s).get(r['name'])=='ok','The tool no longer offers this operation')
            t=s['tasks'].get(r['tasks'][0])
            require(t and not t.get('owner') and (t['status']=='ready' or _task_waits(s,r,rid)),
                    'The assignment has moved on and no longer waits for this file')
            path=r['media']['path']
            others={x['target']['path'].casefold() for k,x in jobs.items()
                    if (not j or k!=j['id']) and 'path' in x['target'] and x['status'] not in assets.FREE}
            require(not assets.conflict(path,others|assets.requested_paths(s,rid)),'Another job or request now owns this path')
            if j and j['status'] not in assets.FREE:
                j.update(status='released',reason='Released to reopen the request: '+note,released=now)
            old=r.get('tool_terms')
            r['tool_terms']=assets.terms(cap)
            if old!=r['tool_terms']:
                record['terms_before']=old
            if r.get('proposal'):
                r.setdefault('proposal_history',[]).append(r.pop('proposal'))
            r.update(status='open',job=None,note='Reopened by operator: '+note,reopened=now)
            r.pop('ended',None)
            if t['status']=='ready':
                t.update(status='blocked',reason='Needs capability: '+r['name'][:80],capability_request=rid)
                record['reblocked']=t['id']
        record['after']=f"{r['status'] if r else '—'}/{j['status'] if j else '—'}"
        for holder in (r,j):
            if holder is not None:
                holder.setdefault('reconciliation',[]).append(record)
    return record
