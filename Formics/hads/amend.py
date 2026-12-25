"""Plan amendments: the lead proposes how the build plan should change, the operator decides.

An amendment can add assignments, cancel ones that have not produced a file yet, and redo existing
ones with a note (including files already written), linked to new files and design sections where needed. Nothing changes
until the operator approves in Monitor > Design, or at once under the operator's lead_plan setting. With the design gate on, approval requires an approved baseline matching the
current design, and every added or redone assignment is pinned to that baseline's section versions,
which clears its design drift.

Redoing a written file never edits it in place silently: the new version is always staged for
review, shown as a diff against the current file, and replaces the file only after approval and only
if the file still matches what Formics wrote. Declining a redo keeps the existing file verified."""
import time
from . import ahead, book, departments, design, resume
from .context import safe
from .store import uid
from .workspace import digest, require

def string(n):
    return dict(type='string',minLength=1,maxLength=n)

MAX_ADD=100
MAX_CANCEL=200
MAX_REDO=100
MAX_DEPARTMENTS=32
DONE=('verified',)
LINKS=('add_deps','add_refs','add_contains','drop_contains','new')


def schema():
    from .auto import ASSIGNMENT
    return dict(summary=string(2000),
        add=dict(type='array',maxItems=MAX_ADD,items=ASSIGNMENT,
                 description='New assignments. deps may name existing tasks; parent must be a new assignment.'),
        cancel=dict(type='array',maxItems=MAX_CANCEL,items=dict(type='string'),
                    description='Task IDs without a written file. Cancel their dependents too.'),
        redo=dict(type='array',maxItems=MAX_REDO,items=dict(type='object',additionalProperties=False,
                  required=['task','note'],properties=dict(task=string(80),note=string(6000),
                      memory=dict(type='array',minItems=1,maxItems=4,items=string(200),
                                  description='Refs from memory_gaps to include in full in the redo prompt'),
                      new=dict(type='boolean',description='True when this is a new wish or another approach. Leave it out for a repair of the same thing.'),
                      add_deps=dict(type='array',maxItems=16,items=dict(type='string'),
                                    description='More task IDs whose files this one now uses, also new ones from add. The worker then sees them.'),
                      add_refs=dict(type='array',maxItems=16,items=dict(type='string'),description='More design sections this file now builds'),
                      add_contains=dict(type='array',maxItems=40,items=string(200),description='More text the new version must contain'),
                      drop_contains=dict(type='array',maxItems=40,items=string(200),description='Required text of this file that no longer counts, exactly as planned'))),
                  description='Rework a task with a note. When a file must use something new, link it with add_deps and add_refs. '
                              'The new version of a written file is always reviewed before it replaces the old one.'),
        shared_add=dict(string(4000),description='Text added to the shared notes that every worker sees, for example a new interface'),
        shared_edits=dict(type='array',minItems=1,maxItems=20,description='Changes in the shared notes every worker sees, so that nothing old stays in them. find must occur exactly once',
                          items=dict(type='object',additionalProperties=False,required=['find','replace'],properties=dict(find=string(2000),replace=dict(type='string',maxLength=2000)))),
        run=dict(string(4000),description='Replaces the build, run and test steps of the plan'),
        isolated=dict(type='boolean',description='One redo only. Hold automatic resume for an explicit one-file run.'),
        departments=departments.AMEND)

REQUIRED=['summary']


def pending(s):
    return {k:a for k,a in (s.get('build') or {}).get('amendments',{}).items() if a['decision']=='pending'}

def view(s):
    return (s.get('build') or {}).get('amendments',{})


def edited(text,edits):
    """The shared notes after exact find and replace edits."""
    from .auto import PlanError
    if not isinstance(edits,list) or not 1<=len(edits)<=20:
        raise PlanError('shared_edits','List 1-20 edits with find and replace.')
    for i,e in enumerate(edits):
        where=f'shared_edits[{i}]'
        if not (isinstance(e,dict) and set(e)=={'find','replace'} and all(isinstance(v,str) and len(v)<=2000 for v in e.values()) and e['find']):
            raise PlanError(where,'Use {"find":"exact text","replace":"new text"}.')
        try:
            safe(e['replace'])
        except ValueError:
            raise PlanError(where,'Possible credential. Remove sensitive text.') from None
        if design.LOCAL.search(e['replace']):
            raise PlanError(where,'Omit local file system paths'+design.found(e['replace'])[0]+'.')
        if text.count(e['find'])!=1:
            raise PlanError(where+'.find',f"This text occurs {text.count(e['find'])} times in the shared notes. It has to occur exactly once.")
        text=text.replace(e['find'],e['replace'])
    if len(text)>16000:
        raise PlanError('shared_edits','The shared notes would get too long.')
    return text


def _dependents(s,keys):
    """Tasks (not in keys) that depend on, or are the parent of, any of keys."""
    out=set()
    for k,t in s['tasks'].items():
        if k in keys or t['status']=='cancelled':
            continue
        if set(t['deps'])&keys or set(t.get('children',[]))&keys:
            out.add(k)
    return out


def check(s,repo,args):
    """Validate an amendment against the current plan. Returns the normalised amendment."""
    from . import auto
    from .auto import PlanError
    require(s['tasks'],'Plan first')
    if not isinstance(args,dict) or not set(REQUIRED)<=set(args)<=set(schema()):
        raise PlanError('amendment','Supply summary and at least one of add, cancel, redo')
    summary=args['summary']
    if not isinstance(summary,str) or not summary.strip() or len(summary)>2000:
        raise PlanError('summary','Supply 1-2000 characters.')
    try:
        safe(summary)
    except ValueError:
        raise PlanError('summary','Possible credential. Remove sensitive text.') from None
    from . import adopt,stages
    if not adopt.work(s) and stages.plan_problem(s):
        raise PlanError('steps',stages.plan_problem(s))
    add=auto.expand_outputs(args.get('add',[]))
    cancel=args.get('cancel',[])
    redo=args.get('redo',[])
    envelopes=args.get('departments',[])
    if (not (isinstance(add,list) and isinstance(cancel,list) and isinstance(redo,list) and isinstance(envelopes,list))
            or not (add or cancel or redo or envelopes or args.get('shared_add') or args.get('shared_edits') or args.get('run'))):
        raise PlanError('amendment','Supply at least one of add, cancel, redo, departments as lists')
    texts={}
    for field in ('shared_add','run'):
        if field in args:
            v=args[field]
            if not isinstance(v,str) or not v.strip() or len(v)>4000:
                raise PlanError(field,'Supply 1-4000 characters.')
            try:
                safe(v)
            except ValueError:
                raise PlanError(field,'Possible credential. Remove sensitive text.') from None
            texts[field]=v.strip()
    if design.LOCAL.search(texts.get('shared_add','')):
        raise PlanError('shared_add','Omit local file system paths'+design.found(texts['shared_add'])[0]+'.')
    if 'shared_edits' in args:
        edited(s['build']['shared'],args['shared_edits'])
        texts['shared_edits']=args['shared_edits']
    if 'shared_add' in texts and len(s['build']['shared'])+len(texts['shared_add'])+2>16000:
        raise PlanError('shared_add','The shared notes would get too long. Shorten the addition.')
    isolated=args.get('isolated',False)
    if type(isolated) is not bool or isolated and (len(redo)!=1 or add or cancel or envelopes):
        raise PlanError('isolated','Use isolated=true only with exactly one redo and no other changes')
    if len(add)>MAX_ADD or len(cancel)>MAX_CANCEL or len(redo)>MAX_REDO:
        raise PlanError('amendment',f'At most {MAX_ADD} additions, {MAX_CANCEL} cancellations, {MAX_REDO} redos')
    tasks=s['tasks']
    if isolated and isinstance(redo[0],dict):
        target=redo[0].get('task')
        if isinstance(target,str) and target in tasks:
            task=tasks[target]
            if any(tasks[k]['status']!='verified' for k in task['deps']+task['children']):
                raise PlanError('isolated','Resolve unfinished prerequisites before an isolated redo')
            if any(r['task']==target and r['decision']=='pending' for r in s.get('reviews',{}).values()):
                raise PlanError('isolated','Resolve the pending review for this file first')
        if isinstance(target,str) and tasks.get(target,{}).get('engine','opencode-go')!='opencode-go':
            raise PlanError('isolated','Use hads_worker for a subscription task')
    L=auto.limits(s)
    # Cancellations: only tasks without a written file, and never leave a live dependent behind.
    if not all(isinstance(k,str) and k in tasks for k in cancel) or len(set(cancel))!=len(cancel):
        raise PlanError('cancel','List distinct existing task IDs.')
    for k in cancel:
        if tasks[k]['status'] in DONE:
            raise PlanError('cancel',f'{k} already wrote its file. Use redo to change it. Formics never deletes files.')
        if tasks[k]['status'] in ('running','cancelled'):
            raise PlanError('cancel',f'{k} is {tasks[k]["status"]}.'+(' A file it needs has failed. It comes back when that one gets a redo.' if tasks[k].get('reason')=='Prerequisite failed' else ''))
    left=_dependents(s,set(cancel))
    if left:
        raise PlanError('cancel','These tasks depend on cancelled ones. Cancel or redo them too: '+', '.join(sorted(left)))
    # Redos.
    seen=set()
    clean=[]
    for i,r in enumerate(redo):
        where=f'redo[{i}]'
        if isinstance(r,dict) and isinstance(r.get('note'),str) and len(r["note"])>6000:
            raise PlanError(where,f"The note has {len(r['note'])} characters. The limit is 6000. Say only what changes, the worker sees the file.")
        if not (isinstance(r,dict) and {'task','note'}<=set(r)<={'task','note','memory',*LINKS} and isinstance(r['task'],str) and r['task'] in tasks
                and isinstance(r['note'],str) and r['note'].strip() and len(r["note"])<=6000):
            raise PlanError(where,'Use {"task":"existing id","note":"what to change"} and optionally new, add_deps, add_refs, add_contains, drop_contains.')
        if r['task'] in seen or r['task'] in cancel:
            raise PlanError(where,'One action per task.')
        if tasks[r['task']]['status'] in ('running','validating'):
            raise PlanError(where,tasks[r['task']]['path']+' is being written right now. Send the rest of the change now, and this part when hads_status shows that the file is finished.')
        from .linked import locked
        if locked(s,tasks[r['task']]):
            raise PlanError(where,locked(s,tasks[r['task']]))
        try:
            safe(r['note'])
        except ValueError:
            raise PlanError(where,'Possible credential. Remove sensitive text.') from None
        pins=None
        if 'memory' in r:
            from .context import resolve_pins
            try:
                pins=resolve_pins(s,r['task'],r['memory'])
            except ValueError as exc:
                raise PlanError(where,str(exc)) from None
        seen.add(r['task'])
        clean.append(dict(task=r['task'],note=r['note'].strip(),state=tasks[r['task']]['status'],
                          **({'memory':pins} if pins else {}),**_links(s,where,r,add,cancel)))
    # Additions: validate like a plan of their own, then check links into the existing plan.
    if add:
        ids={x.get('id') for x in add if isinstance(x,dict)}
        clash=ids & set(tasks)
        if clash:
            raise PlanError('add','IDs already in the plan: '+', '.join(sorted(map(str,clash))))
        if len([t for t in tasks.values() if t['status']!='cancelled' and not t.get('origin')])-len(cancel)+len(add)>L['max_files']:
            raise PlanError('add',f"Plan would exceed the file budget of {L['max_files']}. Ask the user to raise it.")
        local=[dict(x,deps=[d for d in x['deps'] if d in ids]) if isinstance(x,dict) and isinstance(x.get('deps'),list) else x
               for x in add]
        auto.validate(dict(goal=s['goal'],title=s['build']['title'],shared=s['build']['shared'],assignments=local),
                      s['binding']['repo'],dict(L,max_files=MAX_ADD))
        from . import assets
        taken={t['path'].casefold() for t in tasks.values()} | assets.owned_paths(s)
        from .layout import allowed
        # A redo of a failed file brings back what was dropped with it, so a new file may use those.
        back={r['task'] for r in redo if isinstance(r,dict) and isinstance(r.get('task'),str) and r['task'] in tasks}
        while (more:={k for k,t in tasks.items() if k not in back and t['status']=='cancelled' and t.get('reason')=='Prerequisite failed' and back&{*t['deps'],*t['children']}}):
            back|=more
        for i,x in enumerate(add):
            if not allowed(s,x['path']):
                raise PlanError('add','Use the project content folder')
            if assets.conflict(x['path'],taken):
                owner=next((k for k,t in tasks.items() if t['path'].casefold()==x['path'].casefold()),'')
                raise PlanError(f'add[{i}].path','An assignment or media request owns a conflicting path.'+(f' It belongs to {owner}: use redo for it, also when it failed.' if owner else ''))
            for d in x['deps']:
                if d not in ids and (d not in tasks or d in cancel or tasks[d]['status']=='cancelled' and d not in back):
                    raise PlanError(f'add[{i}].deps','Depend on live tasks or other new assignments: '+str(d))
        problem=design.check_refs(s,add)
        if problem:
            raise PlanError(*problem)
    _no_loops(tasks,add,clean)
    # Department envelopes on existing manager tasks (3.18.0). Approval is the operator's decision.
    if len(envelopes)>MAX_DEPARTMENTS:
        raise PlanError('departments',f'At most {MAX_DEPARTMENTS} department changes')
    envs=[]
    for i,e in enumerate(envelopes):
        where=f'departments[{i}]'
        if not (isinstance(e,dict) and set(e)=={'task','department'} and isinstance(e['task'],str) and e['task'] in tasks):
            raise PlanError(where,'Use {"task":"existing manager id","department":{...}}.')
        t=tasks[e['task']]
        if not t.get('children') or t['status']=='cancelled' or e['task'] in cancel or e['task'] in {x['task'] for x in envs}:
            raise PlanError(where+'.task','Name a live task with helpers, once.')
        envs.append(dict(task=e['task'],department=departments.clean(e['department'],where+'.department',L['spend_cap']),
                         before=t.get('department')))
    return dict(summary=summary.strip(),add=add,cancel=list(cancel),redo=clean,departments=envs,isolated=isolated,**texts)


def _links(s,where,r,add,cancel):
    """The new dependencies, design sections and required text of one redo, checked. Only what is really new is kept."""
    from .auto import PlanError
    tasks,t,out=s['tasks'],s['tasks'][r['task']],{}
    new={x.get('id') for x in add if isinstance(x,dict)}
    deps=r.get('add_deps',[])
    if not (isinstance(deps,list) and all(isinstance(d,str) and d!=r['task'] and d not in cancel and
            (d in new or d in tasks and tasks[d]['status']!='cancelled') for d in deps)):
        raise PlanError(where+'.add_deps','List IDs of other live tasks or of new assignments in add.')
    deps=[d for d in dict.fromkeys(deps) if d not in t['deps']]
    if len(t['deps'])+len(deps)>16:
        raise PlanError(where+'.add_deps','A file can use at most 16 others.')
    refs=r.get('add_refs',[])
    problem=design.check_refs(s,[dict(refs=refs)])
    if problem:
        raise PlanError(where+'.add_refs',problem[1])
    refs=[k for k in refs if k not in (t.get('refs') or {})]
    text=r.get('add_contains',[])
    if not (isinstance(text,list) and all(isinstance(x,str) and 0<len(x)<=200 for x in text)):
        raise PlanError(where+'.add_contains','List short strings.')
    try:
        safe('\n'.join(text))
    except ValueError:
        raise PlanError(where+'.add_contains','Possible credential. Remove sensitive text.') from None
    text=[x for x in dict.fromkeys(text) if x not in t['accept']['contains']]
    gone=r.get('drop_contains',[])
    if not (isinstance(gone,list) and all(x in t['accept']['contains'] for x in gone)):
        raise PlanError(where+'.drop_contains','List required texts this file has now: '+', '.join(t['accept']['contains'])[:300])
    if len(t['accept']['contains'])+len(text)>40:
        raise PlanError(where+'.add_contains','At most 40 required texts for one file.')
    if type(r.get('new',False)) is not bool:
        raise PlanError(where+'.new','Use true or false.')
    return {k:v for k,v in dict(new=r.get('new',False),add_deps=deps,add_refs=refs,add_contains=text,drop_contains=gone).items() if v}


def _no_loops(tasks,add,redo):
    """Refuse links that would make a file wait for itself."""
    from .auto import PlanError
    graph={k:set(t['deps'])|set(t.get('children',[])) for k,t in tasks.items() if t['status']!='cancelled'}
    for x in add:
        graph.setdefault(x['id'],set()).update(x['deps'])
        if x.get('parent'):
            graph.setdefault(x['parent'],set()).add(x['id'])
    for r in redo:
        t=tasks[r['task']]                    # a cancelled file comes back with its own links
        graph[r['task']]=graph.get(r['task'],set(t['deps'])|set(t.get('children',[])))|set(r.get('add_deps',[]))
    left=dict(graph)
    while left:
        free=[k for k,needs in left.items() if not needs&set(left)]
        if not free:
            raise PlanError('add_deps','These files would wait for each other: '+', '.join(sorted(left)[:8]))
        for k in free:
            del left[k]


def outdated(s,args):
    """Files being written right now that use a file, or the shared notes, this change touches."""
    touched={r['task'] for r in args.get('redo',[])}
    return [t['path'] for t in s['tasks'].values() if t['status']=='running' and (args.get('shared_add') or args.get('shared_edits') or touched & set(t['deps']+t.get('children',[])))]


def request_revision(store,s,key,note):
    """Local Tasks action. Only queue an amendment. No approval, dispatch or file write."""
    task=s['tasks'][key]
    require(task['status']=='verified' and task.get('stage'),'Select a written file')
    require(not pending(s),'Resolve the existing amendment in Design first')
    from .run_scope import active
    args=dict(summary='Revise '+task['path'],isolated=not active(s),redo=[dict(task=key,note=note)])
    return propose(store,s['binding']['repo'],s,args,operator=True)


def propose(store,repo,s,args,*,operator=False):
    body=check(s,repo,args)
    key=uid()
    with store.edit({'amendment':key},'operator',acquire=True) as now:
        # Re-validate against the plan as it is now (a running runner changes the ledger constantly).
        if operator:
            require(now['id']==s['id'] and now['cursor']==s['cursor'],'Project changed. Refresh and retry')
            body['operator_request']=True
        check(now,repo,args)
        now['build'].setdefault('amendments',{})[key]=dict(id=key,decision='pending',created=time.time(),**body)
    return key


def describe(s,a):
    """Plain text for the operator."""
    tasks=s['tasks']
    title="OPERATOR REQUEST: " if a.get('operator_request') else "LEAD'S SUMMARY: "
    lines=[title+a['summary'],'']
    if a.get('isolated'):
        lines.append('One file only. After approval ask the lead to run only '+a['redo'][0]['task']+'.')
    gate=design.gate(s)
    if gate:
        lines.append('Design baseline: '+('approved and current' if design.baseline_ready(s)
                     else 'NOT READY. Approve a baseline matching the current design first.'))
        lines.append('')
    for x in a['add']:
        lines.append(f"ADD    {x['id']}  →  {x['path']}"+(f"   (after {', '.join(x['deps'])})" if x['deps'] else '')
                     +(f"   for {x['parent']}" if x.get('parent') else '')+('   human review' if x.get('review') else '')
                     +(f"   implements {', '.join(x['refs'])}" if x.get('refs') else ''))
        lines.append('       '+' '.join(x['brief'].split())[:400])
    if a.get('shared_add'):
        lines.append('SHARED NOTES, added for every worker: '+a['shared_add'])
    for e in a.get('shared_edits',[]):
        lines.append(f"SHARED NOTES, changed: {e['find']}  →  {e['replace']}")
    if a.get('run'):
        lines.append('RUN STEPS, new: '+a['run'])
    for k in a['cancel']:
        lines.append(f"CANCEL {k}  ({tasks[k]['path']}, currently {tasks[k]['status']})")
    for e in a.get('departments',[]):
        d,b=e['department'],e.get('before') or {}
        lines.append(f"DEPARTMENT {e['task']}  {b.get('name','none')} → {d['name']}   budget "
                     f"{b.get('budget','none')} → {d.get('budget','none')}   tools {b.get('tools','any')} → {d.get('tools','any')}")
    for r in a['redo']:
        t=tasks[r['task']]
        lines.append(f"REDO   {r['task']}  ({t['path']}, currently {t['status']})"+
                     ('   The new version needs your review before it replaces the written file.' if t['status'] in DONE else ''))
        lines.append('       Note: '+r['note'])
        for field,words in (('add_deps','Now also uses'),('add_refs','Now also builds'),('add_contains','Must also contain'),('drop_contains','No longer has to contain')):
            if r.get(field):
                lines.append(f"       {words}: {', '.join(r[field])}")
        if r.get('memory'):
            lines.append(f"       Includes {len(r['memory'])} omitted requirement record(s) in full")
    return '\n'.join(lines)


def rewait(s):
    """A ready task whose prerequisites are no longer all verified goes back to waiting."""
    for t in s['tasks'].values():
        if t['status']=='ready' and not ahead.usable(s,t):
            t.update(status='waiting',reason='Waiting for amended prerequisites')


REMAKES=3     # times the lead alone may have one file made again


def lead_may(s,body):
    """'' when the operator's setting lets the lead make this change alone, else why the operator decides."""
    from . import auto,review_policy
    if not auto.limits(s)['lead_plan']:
        return 'off'
    # The limit of the whole project stays the user's, so how it is shared between teams may follow the lead. Tools of a team may not.
    if any(e['department'].get('tools')!=(e.get('before') or {}).get('tools') for e in body['departments']):
        return 'The tools of a team are the user\'s decision.'
    if review_policy.auto(s):
        return ''          # by_lead limits the tries for the same work instead
    made=[r['task'] for a in view(s).values() if a.get('approved_by')=='lead' for r in a['redo']]
    often=[r['task'] for r in body['redo'] if made.count(r['task'])>=REMAKES]
    if often:
        return f"{', '.join(often)} was already made again {REMAKES} times without the user."
    return ''


def by_lead(store,s,args):
    """Propose a change and, under the operator's setting, apply it at once. Same checks as an operator approval.
    Returns (key, applied, why the user has to decide)."""
    from . import auto,review_policy,run_scope,succession
    body=check(s,s['binding']['repo'],args)
    why=lead_may(s,body)
    if why:
        return propose(store,s['binding']['repo'],s,args),False,'' if why=='off' else why
    for r in body['redo'] if review_policy.auto(s) else []:
        stop='' if r.get('new') else review_policy.stuck(s['tasks'][r['task']])
        require(not stop,stop+'Mark the redo with new=true if it is a new wish or another approach')
    require(not (body['isolated'] and run_scope.active(s)),'Work is running. Leave isolated out: the change joins the run')
    if design.gate(s):
        require(design.baseline_ready(s),'The design changed. Ask for a new baseline first')
    key=propose(store,s['binding']['repo'],s,args)
    now=store.read()
    require(succession.epoch(now)==succession.epoch(s),'Lead changed')
    settle(store,key,digest(view(now)[key]),'approved','Automatic lead approval',lead=True)
    return key,True,''


@resume.after('amendment decision')
def decide(store,key,expected,choice,note=''):
    """Operator only (Monitor > Design)."""
    settle(store,key,expected,choice,note)


def settle(store,key,expected,choice,note='',lead=False):
    from . import auto,run_scope
    require(choice in ('approved','changes','declined'),'Invalid decision')
    note=safe((note or '').strip())
    require(len(note)<=6000 and (note or choice!='changes'),'Supply 1-6000 characters of feedback for the lead')
    snap=store.read()
    a=view(snap).get(key)
    require(a and a['decision']=='pending' and digest(a)==expected,'Changed or already decided. Reload')
    def still_fits(now):
        # Validated in the transaction that applies it: work may be running, and the plan as it is then counts.
        if design.gate(now):
            require(design.baseline_ready(now),'Approve a design baseline matching the current design first')
        args=dict(summary=a['summary'],isolated=a.get('isolated',False),add=a['add'],cancel=a['cancel'],redo=[dict(task=r['task'],note=r['note'],**{k:r[k] for k in LINKS if k in r}) for r in a['redo']],
                  departments=[dict(task=e['task'],department=e['department']) for e in a.get('departments',[])],
                  **{k:a[k] for k in ('shared_add','shared_edits','run') if a.get(k)})
        try:
            check(now,now['binding']['repo'],args)
        except auto.PlanError as e:
            raise ValueError('The plan changed since this amendment: '+e.detail['field']+' '+e.detail['fix'][:200]) from None
    with store.edit({'amendment_decision':key,'choice':choice},'lead' if lead else 'operator',acquire=True) as s:
        from . import notices
        if not lead:
            notices.add(s,'amendment',f"Amendment {key[:8]}: {choice}"+(f' · {note[:160]}' if note else ''))
        a=s['build']['amendments'][key]
        require(a['decision']=='pending' and digest(a)==expected,'Changed or already decided. Reload')
        if choice=='approved':
            still_fits(s)
        if lead:
            require(not lead_may(s,a),'The user\'s setting changed. Send this change again')
            a['approved_by']='lead'
        if choice=='approved':
            apply(s,a)
            if a.get('isolated') and not run_scope.active(s):
                key=a['redo'][0]['task']
                s['build']['auto']['run'].update(hold_resume=True,pending_only=key,
                    reason='Approved. Ask the lead to run only '+key+' with hads_run task.')
            elif not a.get('isolated'):
                s['build']['auto']['run'].pop('pending_only',None)
        a.update(decision=choice,note=note,ended=time.time())


def apply(s,a):
    from . import auto
    tasks=s['tasks']
    frozen=design.approved_baseline(s)
    versions=frozen['sections'] if frozen else design.current(s)
    if frozen:
        s['build']['baseline']=dict(number=frozen['number'],id=frozen['id'])
    if a.get('shared_edits'):
        s['build']['shared']=edited(s['build']['shared'],a['shared_edits'])
    if a.get('shared_add'):
        s['build']['shared']+='\n\n'+a['shared_add']
    if a.get('run'):
        s['build']['run']=a['run']
    from . import reviews
    for k,r in reviews.pending(s).items():
        if r['task'] in {*a['cancel'],*(x['task'] for x in a['redo'])} and not r.get('repair'):
            r.update(decision='replaced',note='The plan changed before this version was decided',reviewer='plan change',ended=time.time())
    for k in a['cancel']:
        tasks[k].update(status='cancelled',reason='Cancelled by plan amendment',owner='')
    for r in a['redo']:
        t=tasks[r['task']]
        t.pop('last_draft',None)
        t.pop('too_long',None)
        t['fixes']=t.get('fixes',0)+1 if a.get('approved_by')=='lead' and not r.get('new') else 0
        t['deps']=t['deps']+[d for d in r.get('add_deps',[]) if d not in t['deps']]
        if r.get('add_contains'):
            t['accept']=dict(t['accept'],contains=t['accept']['contains']+r['add_contains'])
        if r.get('drop_contains'):
            t['accept']=dict(t['accept'],contains=[x for x in t['accept']['contains'] if x not in r['drop_contains']])
        if t.get('refs') or r.get('add_refs'):
            updated={k:versions[k] for k in [*(t.get('refs') or {}),*r.get('add_refs',[])] if k in versions}
            if updated!=(t.get('refs') or {}):
                t.setdefault('ref_history',[]).append(dict(refs=dict(t.get('refs') or {}),amendment=a['id'],
                                                            inherited_from=t.pop('refs_from',None)))
                t['refs']=updated
        if not (t['status']=='cancelled' and not t['attempt']):          # a file nobody tried yet has nothing to correct
            book.note(t,r['note'],'user' if a.get('operator_request') else 'lead')
        common=dict(revision_base=t['attempt'],operator_note=r['note'],last_rejection=r['note'],owner='',
                    reason='Redo: '+r['note'][:120])
        if r.get('memory'):
            # Resolved at proposal time in the task's own scope; recheck when applied.
            from .context import active
            current={x['id'] for x in active(s,t['id']).values()}
            common['memory_pins']=[i for i in r['memory'] if i in current]
        if t['status'] in DONE:
            # Revise the written file. Always reviewed; replaced only if unchanged since Formics wrote it.
            if t.get('review') and not t.get('review_rounds') and not t.get('previous_redo'):
                t['human_only']=True
            t['previous_redo']=True
            t.update(common,status='ready',review=True,prior_stage=t['stage'],replace=t['stage'],stage=None,
                     replace_test=t.pop('integration_test',None))
        else:
            t.update(common,status='ready',stage=None)
    roots={x['id']:x.get('parent') for x in a['add']}
    for x in a['add']:
        cursor=x.get('parent')
        depth=1
        while cursor:
            depth+=1
            cursor=roots[cursor]
        t=auto.new_task(x['id'],x['path'],x['brief'],x['model'],x['why'],x['deps'],x['accept'],depth,
                        x.get('parent'),'helper' if x.get('parent') else 'worker')
        t.update(review=x.get('review',False),children=[k for k,v in roots.items() if v==x['id']],
                 output=x.get('output',auto.OUT_TOKENS))
        if t['children']:
            t['role']='manager'
        if x.get('refs'):
            t['refs']={r:versions[r] for r in x['refs']}
        if 'check' in x:
            t['check']=x['check']
            t['tests'].append('lead check')
        if 'department' in x:
            departments.attach(t,x['department'],auto.limits(s)['spend_cap'],'amendment '+a['id'])
        tasks[x['id']]=t
        s['build']['order'].append(x['id'])
    for e in a.get('departments',[]):
        if e['task'] in tasks and tasks[e['task']]['status']!='cancelled':
            departments.attach(tasks[e['task']],e['department'],auto.limits(s)['spend_cap'],'amendment '+a['id'])
    # Files that were dropped only because one of these had failed come back with it.
    back,grown={r['task'] for r in a['redo']},True
    while grown:
        grown=False
        for k,t in tasks.items():
            if k not in back and t['status']=='cancelled' and t.get('reason')=='Prerequisite failed' and back&{*t['deps'],*t['children']}:
                t.update(status='waiting',reason='')
                back.add(k)
                grown=True
    rewait(s)
    auto.propagate(s)
    run=s['build']['auto']['run']
    if run['state'] in ('done','stopped','idle') or not s['owner'] and run['state']!='starting':
        run.update(state='stopped',reason='Plan amended. Ask the lead to resume with hads_run.')


def summary(s):
    rows=sorted(view(s).values(),key=lambda a:a['created'])
    return dict(pending=[dict(id=a['id'][:8],summary=a['summary'][:200]) for a in rows if a['decision']=='pending'],
                recent=[dict(id=a['id'][:8],summary=a['summary'][:200],decision=a['decision'],note=a.get('note',''))
                        for a in rows if a['decision']!='pending'][-6:])
