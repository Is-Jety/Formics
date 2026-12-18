import ast, time, contextlib
from pathlib import Path
from typing import TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.sqlite import SqliteSaver
from .store import uid,authorize
from .workspace import scoped,manifest,require,digest,encode,source,install
from .policy import route,pressure,MODELS
from .context import retrieve,safe
from .adapters import Script,proposal,extension
from .contracts import contract
from .verification import test_source
from .suites import gate

TERMINAL={'verified','cancelled','failed'}

def plan(store,items):
    """Expand the oldest queued goal into directory groups and bounded leaves."""
    require(isinstance(items,list) and 0<len(items)<=100 and all(isinstance(x,dict) for x in items),'Expected assignments')
    root='plan-'+uid()[:10]
    with store.edit({'plan':root},'operator') as s:
        require(s['mode']=='paused' and s['queue'],'Pause and supply a goal first')
        goal=s['queue'].pop(0)
        class Batch:
            batch=True
            put=store.put
            @contextlib.contextmanager
            def edit(self,*args):
                yield s
        batch=Batch()
        groups={}
        for item in items:
            require('path' in item and 'key' in item and 'goal' in item and
                    not {'parent','role','rulings'}.intersection(item),'Leaf fields only')
            groups.setdefault(str(Path(item['path']).parent),[]).append(item)
        if len(items)>1:
            add(batch,root,goal if isinstance(goal,str) else encode(goal),role='Task President')
        parents={}
        for folder,leaves in groups.items():
            parent=root if len(items)>1 else None
            if len(groups)>1 and len(leaves)>1:
                parent='group-'+uid()[:10]
                add(batch,parent,'Verify '+folder,parent=root,role='manager')
            for leaf in leaves:
                parents[leaf['key']]=parent
        remaining=items.copy()
        while remaining:
            ready=[x for x in remaining if all(d in s['tasks'] for d in
                   [*x.get('deps',[]),*(x.get('requires') or {})])]
            require(ready,'Cycle or missing dependency')
            for item in ready:
                add(batch,**item,parent=parents[item['key']])
                remaining.remove(item)
        s['decisions'].append(dict(goal=goal,assignments=list(parents)))
        advance(s)

def add(store,key,goal,path='',expected=None,parent=None,deps=(),role='worker',quality=1,limit=2,budget=12000,fixture=None,checks=None,rulings=None,accept=None,decisions=None,choices=None,models=None,engine='script',requires=None):
    safe(goal)
    require(engine=='script' or engine in extension.OFFLINE,'Only offline adapters are enabled')
    if models is None:
        models=[m['name'] for m in MODELS]
    require(isinstance(models,list) and models and all(x in ('routine','reasoning') for x in models),
            'Select authorized local model tiers')
    if expected is not None:
        safe(expected)
    if accept is not None:
        contract(accept)
        safe(encode(accept))
    if path and expected is None:
        require(accept is not None and fixture is not None,'Supply an independent contract and scripted reply')
    require(role!='join' or not path,'A rule join cannot write files')
    if choices is not None:
        require(not path and role in ('manager','reviewer','specialist','CEO','Task President','Context Manager')
                and isinstance(choices,list) and 1<=len(choices)<=10 and all(safe(x) for x in choices)
                and isinstance(fixture,dict),'Invalid read-only decision')
    if decisions is not None:
        require(isinstance(decisions,dict) and role in ('CEO','manager','Task President','Context Manager'),
                'Decision authority requires a parent')
        safe(encode(decisions))
        for question,rule in decisions.items():
            require(question and isinstance(rule,dict) and set(rule)=={'choices','fixture'}
                    and isinstance(rule['choices'],list) and 1<=len(rule['choices'])<=10
                    and all(safe(x) for x in rule['choices']) and isinstance(rule['fixture'],dict),
                    'Define bounded choices and a scripted reply')
    require(all(type(v) is int for v in (quality,limit,budget)),'Expected integer limits')
    require(not rulings or (isinstance(rulings,dict) and all(safe(k) and safe(v) for k,v in rulings.items())),
            'Invalid parent decisions')
    require(isinstance(key,str) and isinstance(path,str) and isinstance(deps,(list,tuple)),'Assignment fields')
    require(not checks or (isinstance(checks,list) and all(c in ('addition','json') for c in checks)),'Unknown test')
    require(role in ('worker','manager','reviewer','specialist','join','CEO','Task President','Context Manager'),'Role')
    require(key and 0<limit<=5 and 0<budget and quality in (1,2),'Invalid assignment')
    with store.edit({'assignment':key,'goal':goal},'operator') as s:
        tasks=s['tasks']
        if requires is not None:
            require(isinstance(requires,dict) and all(i in tasks and v in (tasks[i].get('choices') or [])
                    for i,v in requires.items()),'Invalid decision dependency')
            deps=list(dict.fromkeys([*deps,*requires]))
        require(key not in tasks and all(d in tasks for d in deps),'Duplicate or missing dependency')
        if parent:
            require(not tasks[parent].get('choices') and tasks[parent]['role'] in ('join','manager','Task President','Context Manager','CEO') and
                    tasks[parent]['status'] in ('waiting','ready'),'Parent closed or busy')
            tasks[parent]['status']='waiting'
            models=[m for m in models if m in tasks[parent].get('models',models)]
            require(models,'No model allowed by parent')
        original=None
        if path:
            require(not any(x['path'].casefold()==path.casefold() and x['status'] not in TERMINAL for x in tasks.values()),
                    'Another assignment owns this file')
            prior=source(s['binding']['repo'],path)
            if prior is not None:
                safe(prior.decode())
                original=store.put(prior)
        else:
            require(choices or role in ('join','manager','Task President','Context Manager','CEO'),'Missing path')
        if fixture is not None:
            require(isinstance(fixture,dict),'Invalid fixture')
            safe(encode(fixture))
        tasks[key]=dict(id=key,goal=goal,path=path,parent=parent,deps=list(deps),role=role,original=original,
             expected=digest(expected.encode()) if expected is not None else None,accept=accept,
             tests=(['exact bytes'] if expected is not None else [])+(['Python syntax'] if path.endswith('.py') else [])+(checks or []),
             fixture=fixture if fixture is not None else dict(path=path,content=expected),
             quality=quality,limit=limit,budget=budget,output=2048,attempt=0,owner='',heartbeat=0,rulings=rulings or {},
             choices=choices,decisions=decisions or {},models=models,engine=engine,requires=requires or {},
             revision=digest(s['snapshot']),status='waiting' if deps or not (path or choices) else 'ready',answers=[])
        # Edges include implicit parent joins, so a dependency on an ancestor is a cycle.
        done=set()
        def visit(i,stack):
            require(i not in stack,'Dependency cycle')
            if i in done:
                return
            for d in tasks[i]['deps']+[k for k,t in tasks.items() if t['parent']==i]:
                visit(d,stack|{i})
            done.add(i)
        for i in tasks:
            visit(i,set())
        if deps and not getattr(store,'batch',False):
            advance(s)

def notice(s,t,question=None):
    key=uid()
    s['notices'][key]=dict(id=key,task=t['id'],attempt=t['attempt'],parent=t['parent'],revision=t['revision'],
        outcome=t['status'],evidence=t.get('evidence'),question=question,delivered=False)
    t['owner']=''
    t['heartbeat']=time.time()
    return key

def schedule_decision(s,n,scope,rule):
    """An exception wakes only its nearest authorized role, never an entire subtree."""
    key='decision-'+n['id']
    n['decision_task']=key
    s['tasks'][key]=dict(id=key,goal=n['question'],path='',parent=None,deps=[],role=scope['role'],
        original=None,expected=None,tests=['bounded decision'],fixture=rule['fixture'],quality=scope['quality'],
        limit=scope['limit'],budget=scope['budget'],output=2048,attempt=0,owner='',heartbeat=0,rulings={},
        choices=rule['choices'],event=n['id'],authority=scope['id'],revision=digest(s['snapshot']),
        models=scope.get('models',['routine','reasoning']),engine=scope.get('engine','script'),
        status='ready',answers=[])

def advance(s):
    tasks=s['tasks']
    while True:
        changed=False
        for n in list(s['notices'].values()):
            if not n['question']:
                n['delivered']=True
            elif not n['delivered'] and not n.get('decision_task'):
                parent=n['parent']
                while parent:
                    scope=tasks[parent]
                    if n['question'] in scope.get('rulings',{}):
                        resolve(s,n,scope['rulings'][n['question']],parent)
                        changed=True
                        break
                    rule=scope.get('decisions',{}).get(n['question'])
                    if rule:
                        schedule_decision(s,n,scope,rule)
                        changed=True
                        break
                    parent=scope['parent']
        for k,t in tasks.items():
            if t['status']!='waiting':
                continue
            children=[v for v in tasks.values() if v['parent']==k]
            deps=children+[tasks[i] for i in t['deps']]
            if any(x['status'] in ('failed','cancelled') and not
                   (x['parent']==k and x.get('reason')=='Decision selected a different action') for x in deps):
                if 'build' in s:
                    # Serial builds stay resumable after a failed predecessor.
                    continue
                t.update(status='failed',reason='Prerequisite failed')
            elif children and all(x.get('reason')=='Decision selected a different action' for x in children):
                t.update(status='cancelled',reason='Decision selected a different action')
            elif not all(x['status']=='verified' or
                    (x['parent']==k and x.get('reason')=='Decision selected a different action') for x in deps):
                continue
            elif any(tasks[i].get('choice')!=value for i,value in t.get('requires',{}).items()):
                t.update(status='cancelled',reason='Decision selected a different action')
            elif t['path'] or t.get('choices'):
                t.update(status='ready',revision=digest(s['snapshot']))
            elif children:
                t.update(status='verified',evidence_refs=[x.get('evidence') or x.get('evidence_refs') for x in children])
            else:
                continue
            changed=True
            if t['status'] in TERMINAL:
                notice(s,t)
        if not changed:
            return

def resolve(s,n,text,authority):
    t=s['tasks'][n['task']]
    require(n['question'] and not n['delivered'] and n['attempt']==t['attempt'] and
            t['status']=='blocked' and t['attempt']<t['limit'],'Stale question')
    n['delivered']=True
    if authority=='operator' and n.get('decision_task'):
        decision=s['tasks'][n['decision_task']]
        if decision['status'] not in TERMINAL:
            decision.update(status='cancelled',owner='',reason='operator answered')
    t['answers'].append(text)
    s['decisions'].append(dict(parent=n['parent'],event=n['id'],authority=authority,answer=text))
    t.update(status='ready',reason='')
    if 'question' in t['fixture']:
        t['fixture']=dict(path=t['path'],content=text)

def answer(store,event,text):
    safe(text)
    require(text.strip(),'Empty decision')
    with store.edit({'answer':text,'event':event},'operator') as s:
        resolve(s,s['notices'][event],text,'operator')

def replace(store,key,cancel=False):
    with store.edit({'cancel' if cancel else 'replace':key},'operator') as s:
        ids=[key]
        for i in ids:
            t=s['tasks'][i]
            require(t['status'] not in TERMINAL,'Closed role')
            if t['owner'] in s['usage']:
                s['usage'][t['owner']]['state']='revoked'
            t.pop('slot',None)
            require(not any(a['task']==i and a['state'] in ('uncertain','started') for a in s['actions'].values()),
                    'Reconcile first')
            for a in s['approvals'].values():
                if a['task']==i and not a['consumed']:
                    a['decision']='revoked'
            for d in s['tasks'].values():
                if d.get('authority')==i and d['status'] not in TERMINAL:
                    if d['owner'] in s['usage']:
                        s['usage'][d['owner']]['state']='revoked'
                    d.update(owner='',status='cancelled' if cancel else 'ready')
            for n in s['notices'].values():
                if n['task']==i:
                    n['delivered']=True
                    if n.get('decision_task'):
                        d=s['tasks'][n['decision_task']]
                        if d['status'] not in TERMINAL:
                            d.update(status='cancelled',owner='',reason='question withdrawn')
            if cancel:
                ids.extend(k for k,v in s['tasks'].items() if v['parent']==i and v['status'] not in TERMINAL)
            t.update(owner='',status='cancelled' if cancel else
                     ('waiting' if not (t['path'] or t.get('choices')) or t['deps'] else 'ready'))
            if cancel:
                notice(s,t)
        advance(s)

def reserve(store,key,*,supervised=False):
    with store.edit({'dispatch':key},dispatch=True) as s:
        require(all(a['state']=='done' for a in s['actions'].values()),'Reconcile actions before dispatch')
        t=s['tasks'][key]
        require(t['status']=='ready' and t['attempt']<t['limit'],'Attempt unavailable')
        require(all(s['tasks'][i]['status']=='verified' for i in t['deps']),'Dependency pending')
        require(all(s['tasks'][i].get('choice')==v for i,v in t.get('requires',{}).items()),'Decision mismatch')
        require(not any(x['status']=='running' for x in s['tasks'].values()),'Worker busy')
        require(t['revision']==digest(s['snapshot']),'Stale assignment')
        messages=[s['constraints'],t['goal'],t['tests'],t['answers'],
                  retrieve(store,s,key,t['goal'],3000)]
        if t.get('accept'):
            messages.append(t['accept'])
        if t.get('requires'):
            messages.append({'decisions':t['requires']})
        if t.get('choices'):
            messages.append({'choices':t['choices'],'dependencies':[
                (i,s['tasks'][i].get('evidence')) for i in t['deps']]})
            if t.get('event'):
                n=s['notices'][t['event']]
                require(not n['delivered'],'Question withdrawn')
                messages.append({'question':n['question'],'evidence':n['evidence']})
                t['budget']=min(t['budget'],s['tasks'][t['authority']]['budget'])
        if t['role']=='CEO':
            messages.append([s['goal'],s['last'],s['decisions'][-3:]])
        children=[(x['id'],x.get('evidence')) for x in s['tasks'].values() if x['parent']==key]
        if children:
            messages.append(children)
        if t['original']:
            messages.append(store.get(t['original']).decode())
        if t['attempt']:
            messages.append(dict(previous=t['attempt'],reason=t.get('reason','replacement'),
                                 evidence=t.get('evidence')))
        size=len(encode(messages).encode())
        timeout=60
        engine=t.get('engine','script')
        if engine in extension.HOSTED:
            model,total,why,size,timeout=extension.reserve(s,t,key,supervised)
        else:
            require(engine=='script' or engine in extension.OFFLINE,'Worker adapter unavailable')
            model,total,why=route(s,t,size)
        require(model!='rules','Rules must run in controller')
        if t['role']=='CEO':
            capacity=next(m['context'] for m in MODELS if m['name']==model)
            level=pressure(s['context_used'],total,capacity)
            require(level!='rotate','Rotate CEO or narrow assignment')
            s['context_used']=size if level=='offload' else s['context_used']+size
        call=uid()
        s['remaining']-=total
        if t.get('authority'):
            s['tasks'][t['authority']]['budget']-=total
        t.update(owner=call,attempt=t['attempt']+1,status='running',heartbeat=time.time(),budget=t['budget']-total)
        s['usage'][call]=dict(task=key,role=t['role'],model=model,reason=why,reserved=total,
            input_limit=size+256,output_limit=t['output'],generation=s['generation'],deadline=time.time()+timeout,
            constraints=digest(s['constraints']),attempt=t['attempt'],revision=t['revision'],engine=t.get('engine','script'),
            input=total,cached=0,output=0,retries=t['attempt']-1,cost=0,verified=False,state='reserved')
        return dict(id=call,task=key,attempt=t['attempt'],model=model,role=t['role'],messages=messages,
                    scope=t['path'],tools=['decide'] if t.get('choices') else ['propose'],
                    choices=t.get('choices'),schema='choice+reason' if t.get('choices') else 'path+content or question',input_limit=size,
                    output_limit=t['output'],timeout=timeout,fixture=t['fixture'],reply=t.get('reply','json'))

def validate(t,raw):
    if t['path'].endswith('.py'):
        ast.parse(raw)
    if 'json' in t['tests']:
        import json
        json.loads(raw)
    if 'addition' in t['tests']:
        # Verify only the approved syntax tree. Never execute supplied code.
        reference=ast.parse('def add(a,b): return a+b')
        require(ast.dump(ast.parse(raw))==ast.dump(reference),'Addition contract failed')
    if t['expected'] is not None:
        require(digest(raw)==t['expected'],'Independent acceptance mismatch')
    if t.get('accept'):
        result=test_source(raw,t['accept'])
        if t.get('game_part'):
            require(hasattr(extension,'validate_part'),'File validator unavailable')
            result['passed']+=extension.validate_part(t['path'],raw)
        return result
    require(t['expected'] is not None,'Missing acceptance test')
    return dict(source=digest(raw),passed=len(t['tests']))

def finish(store,req,result):
    call=req['id']
    with store.edit({'result':call},key=call) as s:
        t=s['tasks'][req['task']]
        require(t['owner']==call and t['attempt']==req['attempt'] and t['status']=='running','Stale result')
        u=s['usage'][call]
        require(u['generation']==s['generation'] and u['revision']==t['revision'],'Superseded assignment')
        if u.get('engine') in extension.HOSTED:
            u['ended']=time.time()
        if time.time()>u['deadline']:
            result=TimeoutError()
        if digest(s['constraints'])!=u['constraints']:
            result=PermissionError()
        if not isinstance(result,Exception):
            try:
                obj,i,o,*extra=result
                cached=extra[0] if extra else 0
                if u.get('engine') in extension.METERED:
                    import math
                    require(len(extra)==2 and type(extra[1]) in (int,float) and math.isfinite(extra[1])
                            and extra[1]>=0,'Missing worker cost')
                    u['cost']=extra.pop()
                require(len(extra)<=1 and all(type(x) is int for x in (i,o,cached)) and
                        0<=cached<=i<=u['input_limit'] and 0<=o<=u['output_limit'],'Usage outside reservation')
                policy={'scope':t['path'],'tools':['decide'] if t.get('choices') else ['propose'],
                        'choices':t.get('choices'),'output_limit':u['output_limit']}
                obj=proposal(policy,encode(obj))
            except (ValueError,TypeError,KeyError,UnicodeError) as exc:
                result=exc
                s['mode']='paused'
        if isinstance(result,Exception):
            t.update(status='blocked' if t['attempt']<t['limit'] else 'failed',reason=type(result).__name__)
            u.update(state='error')
            if u.get('engine') in extension.HOSTED:
                u['failure']=t['reason']
                if u.get('phase') not in ('Timed out','Stalled','Client error','Client launch failed','Reply rejected'):
                    u['phase']='Failed during '+u.get('phase','price check')
            notice(s,t)
        else:
            refund=u['reserved']-i-o
            require(i>=0 and o>=0 and refund>=0,'Invalid usage')
            s['remaining']+=refund
            t['budget']+=refund
            if t.get('authority'):
                s['tasks'][t['authority']]['budget']+=refund
            u.update(input=i,output=o,cached=cached,state='settled')
            t['evidence']=store.put(encode(obj).encode())
            if t.get('choices'):
                require(obj['choice'] in t['choices'],'Unauthorized decision')
                t.update(status='verified',last_call=call,choice=obj['choice'])
                s['decisions'].append(dict(task=t['id'],choice=obj['choice'],evidence=t['evidence']))
                if t.get('event'):
                    resolve(s,s['notices'][t['event']],obj['choice'],t['authority'])
                u['verified']=True
                notice(s,t)
            elif 'question' in obj:
                t.update(status='blocked' if t['attempt']<t['limit'] else 'failed',reason='decision')
                notice(s,t,obj['question'] if t['status']=='blocked' else None)
            else:
                data=obj['content'].encode()
                t.update(stage=store.put(data),status='validating',last_call=call,owner='')
                try:
                    require(obj['path']==t['path'],'Scope change')
                    t['stage_test']=validate(t,data)
                    t['project_test']=gate(s,t['path'],data)
                    prior=source(s['binding']['repo'],t['path'])
                    require((digest(prior) if prior is not None else None)==t['original'],'Changed scope')
                except (ValueError,SyntaxError) as e:
                    u['checks_failed']=True
                    t.update(status='failed',reason=str(e))
                    notice(s,t)
                else:
                    request_write(s,t)
        advance(s)

def request_write(s,t):
    op=uid()
    s['approvals'][op]=dict(project=s['id'],operator=s['operator'],action='edit' if t['original'] else 'create',
        original=t['original'],scope=t['path'],constraints=digest(s['constraints']),
        revision=t['revision'],task=t['id'],attempt=t['attempt'],digest=t['stage'],
        expiry=time.time()+3600,decision='pending',consumed=False)
    t.update(status='blocked',reason='approval',operation=op)

def decide(store,op,allow):
    with store.edit({'approve' if allow else 'reject':op},'operator') as s:
        a=s['approvals'][op]
        require(a['decision']=='pending' and not a['consumed'],'Already decided')
        t=s['tasks'][a['task']]
        if allow:
            from .worktrees import enforce
            enforce(s,t)
            require(a.get('constraints')==digest(s['constraints']),'Changed constraints. Replace this assignment')
            require(a['expiry']>time.time() and a['revision']==digest(manifest(s['binding']['repo'])),'Expired or stale')
        a['decision']='approved' if allow else 'rejected'
        if not allow:
            t.update(status='cancelled',reason='rejected')
            notice(s,t)
            advance(s)

def receipt(s,t,a,op,path):
    raw=path.read_bytes()
    t['integration_test']=validate(t,raw)
    t['project_test']=gate(s,t['path'],raw)
    if t.get('slot') and s.get('suite'):
        from .suites import evaluate
        t['integrated_suite']=evaluate(s,full=True)
        require(t['integrated_suite']['ok'],'Post-write integration suite failed')
    require(digest(raw)==a['digest'],'Reconciliation mismatch')
    after=manifest(s['binding']['repo'])
    before=s['snapshot']
    def others(snapshot):
        return {k:v for k,v in snapshot['dirty'].items() if k!=a['scope']}
    require(after['head']==before['head'] and after['index']==before['index'] and
            others(before)==others(after),'Unrelated changes require separate review')
    s['actions'][op].update(state='done',receipt=digest(raw))
    t.update(status='verified',reason='',evidence=t['stage'])
    if not ('build' in s and t['id']=='package' and t['path']=='index.html' and t['expected']==t['stage']):
        s['usage'][t['last_call']]['verified']=True
    before=digest(s['snapshot'])
    s['snapshot']=after
    s.pop('suite_run',None)
    if t.get('integrated_suite'):
        t['integrated_suite']['revision']=digest(after)
        s['suite_run']=t['integrated_suite']
    t['integration_test']['revision']=digest(after)
    t['integration_test']['operation']=op
    for other in s['tasks'].values():
        if other['revision']!=before or other['id']==t['id']:
            continue
        if other['status']=='blocked' and other.get('reason')=='approval':
            old=s['approvals'][other['operation']]
            old['decision']='revoked'
            new=uid()
            other['operation']=new
            s['approvals'][new]=dict(old,decision='pending',revision=digest(s['snapshot']))
        if other['status'] in ('blocked','ready','waiting'):
            other['revision']=digest(s['snapshot'])
    notice(s,t)
    advance(s)

def integrate(store,op,crash=False):
    with store.edit({'intent':op},dispatch=True) as s:
        require(all(a['state']=='done' for a in s['actions'].values()),'Reconcile actions before integration')
        a=s['approvals'][op]
        t=s['tasks'][a['task']]
        from .worktrees import enforce
        enforce(s,t)
        require(a['decision']=='approved' and a['expiry']>time.time() and not a['consumed'] and
                a.get('constraints')==digest(s['constraints']) and
                a['project']==s['id'] and a['operator']==s['operator'] and a['revision']==digest(s['snapshot'])
                and (a['attempt'],a['digest'],a['scope'])==(t['attempt'],t['stage'],t['path']) and
                t['status']=='blocked' and op not in s['actions'],'Denied or replayed')
        a['consumed']=True
        s['actions'][op]=dict(state='started',task=t['id'],generation=s['generation'],digest=digest(a))
    with store.edit({'effect':op},dispatch=True) as s:
        a=s['approvals'][op]
        t=s['tasks'][a['task']]
        action=s['actions'][op]
        require(action['state']=='started' and a['expiry']>time.time() and action['digest']==digest(a)
                and action['generation']==s['generation'] and a['constraints']==digest(s['constraints'])
                and a['revision']==digest(s['snapshot']),'Intent unavailable')
        p=scoped(s['binding']['repo'],a['scope'])
        data=store.get(a['digest'])
        validate(t,data)
        gate(s,a['scope'],data)
        if t.get('slot'):
            from .suites import evaluate
            suite=evaluate(s,{t['path']:data},full=True)
            require(suite is None or suite['ok'],'Integration suite failed')
        install(s['binding']['repo'],a['scope'],data,a['original'],op)
        if crash:
            raise RuntimeError('Simulated crash')
        receipt(s,t,a,op,p)

def reconcile(store,op):
    with store.edit({'reconcile':op},'operator') as s:
        require(s['actions'][op]['state'] in ('started','uncertain'),'Already settled')
        a=s['approvals'][op]
        p=scoped(s['binding']['repo'],a['scope'])
        if (not p.exists() and a['original'] is None) or (p.is_file() and digest(p.read_bytes())==a['original']):
            require(s['snapshot']==manifest(s['binding']['repo']),'Unexpected changes')
            # Confirmed absence permits a new explicit approval of the same operation.
            s['decisions'].append(dict(operation=op,prior=s['actions'].pop(op),finding='effect absent'))
            a.update(consumed=False,decision='pending',expiry=time.time()+3600)
            return
        receipt(s,s['tasks'][a['task']],a,op,p)

class State(TypedDict,total=False):
    task:str
    call:str
    done:bool

def run(store,key,adapter=None):
    current=store.read()['tasks'][key]
    if current.get('original') and current['status']=='ready':
        # If the checked-out file already satisfies every test, no assignment is needed.
        try:
            baseline=store.get(current['original'])
            proof=validate(current,baseline)
            project_test=gate(store.read(),current['path'],baseline)
        except (SyntaxError,ValueError):
            pass
        else:
            with store.edit({'verified_existing':key},dispatch=True) as s:
                t=s['tasks'][key]
                require(t==current and t['revision']==digest(s['snapshot']) and
                        source(s['binding']['repo'],t['path'])==baseline,'Stale assignment')
                require(all(a['state']=='done' for a in s['actions'].values()),'Reconcile first')
                proof.update(revision=t['revision'],operation='existing')
                t.update(status='verified',evidence=t['original'],stage=t['original'],
                         integration_test=proof,project_test=project_test,reason='already satisfied')
                notice(s,t)
                advance(s)
            return
    # Never resume an inference node after an interruption. The ledger fences
    # attempts independently of the graph and holds the full request context.
    pending={}
    def prepare(state):
        req=reserve(store,state['task'],supervised=adapter is not None)
        pending[req['id']]=req
        return {'call':req['id']}
    def execute(state):
        req=pending.pop(state['call'])
        s=store.read()
        require(s['tasks'][key]['owner']==req['id'],'Revoked')
        try:
            authorize(s,store.token,True)
            if adapter is None and s['tasks'][key].get('engine') in extension.OFFLINE:
                result=extension.offline_engine(store,req)
            else:
                result=(adapter or Script())(req)
        except Exception as e:
            result=e
        finish(store,req,result)
        return {'done':True}
    graph=StateGraph(State)
    graph.add_node('reserve',prepare)
    graph.add_node('bounded_call',execute)
    graph.add_edge(START,'reserve')
    graph.add_edge('reserve','bounded_call')
    graph.add_edge('bounded_call',END)
    with SqliteSaver.from_conn_string(str(store.folder/'graph.sqlite')) as saver:
        graph.compile(checkpointer=saver).invoke({'task':key},{'configurable':{'thread_id':uid()}})

def drain(store):
    while True:
        s=store.read()
        if s['mode']!='running':
            return
        op=next((k for k,a in s['approvals'].items() if a['decision']=='approved' and not a['consumed']),None)
        if op:
            integrate(store,op)
            continue
        key=next((k for k,t in s['tasks'].items() if t['status']=='ready' and t.get('event')),None)
        if key is None:
            key=next((k for k,t in s['tasks'].items() if t['status']=='ready'),None)
        if not key:
            return
        try:
            run(store,key)
        except ValueError as exc:
            if str(exc)=='Rotate CEO or narrow assignment':
                store.rotate()
                return
            if str(exc) not in ('Budget, privacy, quality or context limit','Attempt unavailable','Stale assignment'):
                raise
            with store.edit({'blocked':key,'reason':str(exc)}) as current:
                t=current['tasks'][key]
                if t['status']=='ready':
                    t.update(status='blocked',reason=str(exc))
