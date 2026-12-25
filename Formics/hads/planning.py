"""Planning workers: the lead delegates design work to cheaper models before (or while) building.

Job kinds:
  research  - options, references from the model's own knowledge, trade-offs, a recommendation
  critique  - gaps, contradictions and risks in cited sections, with numbered suggestions
  draft     - the complete text of one design section
  look      - one drawing of a design option, asked for with hads_look (looks.py)

Results never touch the project folder. research and critique produce a read-only report that the lead
reads (hads_design_read {"report": id}) and the operator can see in Monitor > Design. A draft becomes
an ordinary design proposal, so it still needs the operator's approval. The same runner, limits,
spend cap, request cap and worker client as build assignments apply. No tools, files or web access
are given to the worker."""
import time
from . import book, design
from .context import safe
from .store import uid
from .workspace import require

KINDS=('research','critique','draft')
MAX_JOBS=1000
MAX_BATCH=16
MAX_REPORT=60000
CUT='Reply truncated at output limit'
JOB_ID=r'^[a-z][a-z0-9-]{0,23}$'


def string(n):
    return dict(type='string',minLength=1,maxLength=n)


def schema():
    from .auto import provider
    job=dict(type='object',additionalProperties=False,required=['id','kind','brief','model','why'],properties=dict(
        id=dict(type='string',pattern=JOB_ID),kind=dict(type='string',enum=list(KINDS)),
        brief=string(6000),model=dict(type='string',enum=list(provider.GO_MODELS)),why=string(600),
        refs=dict(type='array',maxItems=16,items=dict(type='string'),description='Design sections given as context'),
        section=dict(type='string',pattern=design.SECTION.pattern,description='Target section for a draft'),
        title=string(120)))
    return dict(jobs=dict(type='array',minItems=1,maxItems=MAX_BATCH,items=job))


def jobs(s):
    return design.view(s).get('jobs',{})


def ready(s):
    return sorted((k for k,j in jobs(s).items() if j['status']=='ready'),key=lambda k:jobs(s)[k]['created'])


def running(s):
    return sum(j['status']=='running' for j in jobs(s).values())


def delegate(store,s,args):
    from .auto import provider
    require(isinstance(args,dict) and set(args)=={'jobs'} and isinstance(args['jobs'],list)
            and 1<=len(args['jobs'])<=MAX_BATCH,f'Supply 1-{MAX_BATCH} jobs')
    existing=jobs(s)
    require(len(existing)+len(args['jobs'])<=MAX_JOBS,f'At most {MAX_JOBS} planning jobs per project')
    live=design.current(s)
    clean=[]
    seen=set()
    import re
    for i,j in enumerate(args['jobs']):
        where=f'jobs[{i}]'
        require(isinstance(j,dict) and {'id','kind','brief','model','why'}<=set(j)<=set(schema()['jobs']['items']['properties']),
                where+': supply id, kind, brief, model, why and optionally refs, section, title')
        require(isinstance(j['id'],str) and re.fullmatch(JOB_ID,j['id']) and j['id'] not in existing and j['id'] not in seen,
                where+': use a new id of lowercase letters, digits and -')
        seen.add(j['id'])
        require(j['kind'] in KINDS,where+': kind is research, critique or draft')
        require(j['model'] in provider.GO_MODELS,where+': unknown model')
        for field,n in (('brief',6000),('why',600)):
            require(isinstance(j[field],str) and j[field].strip() and len(j[field])<=n,f'{where}.{field}: 1-{n} characters')
            design.check_text(j[field],f'{where}.{field}')
        refs=j.get('refs',[])
        require(isinstance(refs,list) and len(refs)<=16 and all(isinstance(r,str) and r in live for r in refs)
                and len(set(refs))==len(refs),where+'.refs: cite current section IDs: '+', '.join(sorted(live))[:300])
        if j['kind']=='critique':
            require(refs,where+': a critique needs refs to review')
        if j['kind']=='draft':
            require(isinstance(j.get('section'),str) and design.SECTION.fullmatch(j['section']),
                    where+': a draft needs a target section ID')
            if 'title' in j:
                design.check_text(j['title'],where+'.title')
        else:
            require('section' not in j and 'title' not in j,where+': only drafts take section and title')
        clean.append(dict(id=j['id'],kind=j['kind'],brief=j['brief'].strip(),chosen=j['model'],why=j['why'].strip(),
                          refs={r:live[r] for r in refs},section=j.get('section'),title=j.get('title'),
                          status='ready',attempt=0,owner='',failed_models=[],last_rejection='',reason='',
                          result=None,created=time.time()))
    with store.edit({'planning_jobs':sorted(seen)},'operator',acquire=True) as now:
        require(design.current(now)==live and not set(jobs(now))&seen,'The design changed. Check status and delegate again')
        bucket=design.state(now).setdefault('jobs',{})
        for j in clean:
            bucket[j['id']]=j
    return [j['id'] for j in clean]


def prompt(store,s,j):
    from .auto import MAX_FILE
    from .profiles import current
    d=design.view(s)
    lines=['You are a planning assistant on a software project. You have no tools, files or web access; '
           'use your own knowledge and say when something needs checking. Reply with plain text only. '
           'Markdown headings and lists are fine. Do not use code fences. Be concrete and concise.',
           'Project goal: '+' '.join(str(s.get('goal','')).split())[:2000]]
    index=[f"- {k}: {d['sections'][k]['versions'][-1]['title']}" for k in sorted(design.current(s))]
    if index:
        lines.append('Design sections so far:\n'+'\n'.join(index))
    lines+=book.planning_lines(s,j['refs'] or [])
    if j['refs']:
        lines.append('Design sections for this job (approved by the user):')
        lines.extend(design.context(store,s,dict(refs=j['refs']),current(s)['context']))
    if s.get('knowledge'):
        from .context import hints
        lines.extend(hints(store,s,'global',' '.join([j['brief'],*j['refs']]),current(s)['context']//8,j['refs']))
    if j['kind']=='look':
        from . import looks
        lines[0]='You are an illustrator on a software project. You have no tools, files or web access.'
        lines.extend(looks.prompt(store,s,j))
    elif j['kind']=='research':
        lines.append('Task: research the question below. Compare realistic options with trade-offs, then recommend one '
                     'and list open questions for the user.')
    elif j['kind']=='critique':
        lines.append('Task: critique the design sections above. List gaps, contradictions, risks and scope problems as '
                     'numbered, actionable suggestions, most important first.')
    else:
        x=d['sections'].get(j['section'])
        lines.append(f"Task: write the complete text of design section {j['section']}"+
                     (f" ({j.get('title') or x['versions'][-1]['title']})" if x or j.get('title') else '')+
                     '. Your reply becomes a proposal the user reviews, so write only the section text itself.')
        if x and not x.get('retired'):
            lines.append('Current text of that section (revise it):\n'+design.text(store,s,j['section']))
    from . import capabilities
    tools=capabilities.listing(s,'planner')
    if tools:
        lines.append('Software the user enrolled: '+'; '.join(tools)[:1200])
    if j.get('capability_note'):
        lines.append('Decision on your earlier capability request: '+j['capability_note'][:600])
    if j['kind']!='look':
        lines.append('If this job truly needs software, a library or a repository that is not listed, you may reply instead '
                 'with HADS-NEED on the first line and a JSON object {"kind":"...","name":"...","why":"...","source":"..."}.')
    if j['attempt'] and j.get('last_rejection'):
        lines.append('A previous attempt was rejected: '+j['last_rejection']+'. Fix that.')
    lines.append('Brief from the lead: '+j['brief'])
    if j['kind']=='look':
        return '\n'.join(lines)
    lines.append(f'Keep the reply under {min(MAX_REPORT,MAX_FILE)} characters.')
    return '\n'.join(lines)


def reserve(store,jid,repo,refusals=None):
    """Like auto.reserve for a planning job. Returns a request or None."""
    from . import auto, model_select, reservations
    from .auto import provider
    def refuse(why):
        if refusals is not None:
            refusals['job:'+jid]=why
    with store.edit({'dispatch':'job:'+jid},dispatch=True) as s:
        L=auto.limits(s)
        run=s['build']['auto']['run']
        j=jobs(s).get(jid)
        if (not j or run['state']!='running' or run.get('stop') or not L['auto_requests'] or j['status']!='ready'
                or auto.active_count(s)>=L['concurrency'] or auto.spent(s)+auto.CALL_BOUND>L['spend_cap']
                or len(s['usage'])>=auto.request_cap(s,L)):
            return None
        text=prompt(store,s,j)
        setting=auto.budgets.settings(s)[auto.budgets.GO]['model']
        if setting==model_select.AUTO:
            try:
                choice=model_select.choose(s,dict(j,path=f"design/{j['section'] or jid}.md"),auto.budgets.GO,
                                           text,provider.WORKER_SYSTEM)
            except ValueError as exc:
                return refuse(str(exc)[:300])
            model,why,est=choice['model'],choice['reason'],choice['estimate']
        else:
            model=j['chosen'] if j['attempt']==0 else next(
                (m for m in provider.GO_MODELS if m not in j['failed_models']),j['chosen'])
            model,why=(setting,'Operator pin') if setting else (model,'Planning routing')
            try:
                est=reservations.estimate(s,auto.budgets.GO,model,text,provider.WORKER_SYSTEM)
            except ValueError as exc:
                return refuse(str(exc)[:300])
        problem=auto.budgets.blocked(s,auto.budgets.GO,reservations.need(est))
        if problem or round(auto.spent(s)+est['usd'],6)>L['spend_cap']:
            return refuse(problem or 'Spend cap reached')
        h=store.put(text.encode())
        call=uid()
        j.update(status='running',owner=call,attempt=j['attempt']+1,model=model)
        s['usage'][call]=dict(task='design:'+jid,job=jid,role='planner',model=model,
            reason='Planning / '+j['kind']+' / '+why+' / '+j['why'],
            reserved=est['total'],usd_reserved=est['usd'],estimate=est,input_limit=est['input'],output_limit=est['output'],
            generation=s['generation'],
            deadline=time.time()+auto.run_limits.timers(s)['timeout']+40,attempt=j['attempt'],revision='',engine='opencode-go',
            input=est['total'],cached=0,output=0,retries=j['attempt']-1,cost=0,verified=False,state='reserved',
            profile=provider.GO_PROFILE,prompt=h,prompt_bytes=len(text.encode()),system=provider.WORKER_SYSTEM,
            argv=provider.argv(model)[1:],split_allowed=0,depth=0,phase='Queued',timers=auto.run_limits.timers(s),timeout=auto.run_limits.timers(s)['timeout'])
        return dict(id=call,task='design:'+jid,job=jid,model=model,prompt=text,
                    scope=f"design/{j['section'] or jid}.md",split=0,output_limit=est['output'])


def finish(store,req,result):
    from . import auto
    body=None
    need=None
    usage=None
    made=None
    look=jobs(store.read())[req['job']]['kind']=='look'
    if not isinstance(result,Exception):
        try:
            obj,i,o,cached,cost=result
            usage=(i,o,cached,cost)
            body=obj['content'].strip()
            if body.startswith('HADS-NEED'):
                from .capabilities import parse_need
                need=parse_need(body)
                body=None
            require(need or (body and len(body)<=(80000 if look else MAX_REPORT)),'Reply empty or too long')
            if body:
                safe(body)
                # Every SVG names its standard as http://..., which this pattern takes for a path. Drawings are rebuilt from an allowlist.
                require(look or not design.LOCAL.search(body),'Reply contains local file system paths')
            if body and look:
                from . import looks
                made=looks.make(store,body)       # cleaned and turned into a picture before the ledger is held
        except (ValueError,TypeError,KeyError) as exc:
            result=exc
    with store.edit({'planning_result':req['id']},key=req['id']) as s:
        j=jobs(s)[req['job']]
        u=s['usage'][req['id']]
        require(j['owner']==req['id'] and j['status']=='running','Stale result')
        u['ended']=time.time()
        j['owner']=''
        if usage:
            from .reservations import settle
            settle(u,*usage)
        if need:
            from .capabilities import record_need
            rid=record_need(s,'design:'+j['id'],need,'planner')
            j.update(status='blocked',reason='Needs capability: '+need['name'][:80],attempt=j['attempt']-1,capability_request=rid)
            u.update(phase='Capability requested')
        elif not isinstance(result,Exception):
            h=store.put(body.encode())
            if made:
                from . import looks
                looks.record(s,j,made)
                j.update(status='done',result=dict(report=h,look=j['id']),reason='Drawn. '+made['problem'] if made['problem'] else 'Picture ready')
            elif j['kind']=='draft':
                key=_draft(store,s,j,body)
                j.update(status='done',result=dict(proposal=key,report=h),reason='Draft waiting for the user')
            else:
                j.update(status='done',result=dict(report=h),reason='Report ready')
            u.update(verified=True,phase='Planning result saved')
        else:
            if u['state']!='settled':
                u['state']='error'
            u['failure']=type(result).__name__
            from .agent_clients import category
            u['failure_category']=category(result)
            j['failed_models']=sorted(set(j['failed_models'])|{u['model']})
            reason=str(result)[:200] if getattr(result,'refusal',False) else type(result).__name__
            again=j['attempt']<auto.limits(s)['attempts']
            if CUT in (str(result),(u.get('diagnostic') or {}).get('reason')):
                reason=CUT
                if look:
                    j['cut']=j.get('cut',0)+1       # the next prompt asks for a much simpler drawing
                    if j['cut']>1 or not again:
                        again,reason=False,'Too much to draw: the reply was cut off. Ask again with a simpler brief: one thing, few details'
            j['last_rejection']=reason
            j.update(status='ready' if again else 'failed',reason=reason)


def _draft(store,s,j,body):
    """Turn a draft into a pending design proposal inside the current ledger transaction."""
    d=design.state(s)
    key=j['section']
    x=d['sections'].get(key)
    base=x['versions'][-1]['version'] if x else 0
    old=x['versions'][-1]['hash'] if x else None
    title=j.get('title') or (x['versions'][-1]['title'] if x else key.replace('-',' ').title())
    new=store.put(body.encode()+b'\n' if not body.endswith('\n') else body.encode())
    a=store.get(old).decode().splitlines() if old else []
    b=store.get(new).decode().splitlines()
    import difflib
    lines=list(difflib.unified_diff(a,b,lineterm='',n=0))
    pid=uid()
    d['proposals'][pid]=dict(id=pid,summary=f"Draft of {key} by {j['model']} (planning job {j['id']}): {j['brief'][:160]}",
        changes=[dict(section=key,base=base,title=title,old=old,new=new,
                      added=sum(x.startswith('+') and not x.startswith('+++') for x in lines),
                      removed=sum(x.startswith('-') and not x.startswith('---') for x in lines))],
        decision='pending',created=time.time(),job=j['id'])
    return pid


def report(store,s,jid):
    j=jobs(s).get(jid)
    require(j,'Unknown report')
    require(j['status']=='done','Report not ready: '+j['status'])
    return dict(report=jid,kind=j['kind'],model=j.get('model'),brief=j['brief'],
                proposal=(j['result'].get('proposal') or '')[:8] or None,
                text=store.get(j['result']['report']).decode())


def reconcile(s):
    """After a crash, running jobs become ready again."""
    for j in jobs(s).values():
        if j['status']=='running':
            if j['owner'] in s['usage']:
                s['usage'][j['owner']]['state']='interrupted'
            j.update(status='ready',owner='',reason='Interrupted')


def summary(s):
    rows=sorted(jobs(s).values(),key=lambda j:j['created'])
    return [dict(id=j['id'],kind=j['kind'],state=j['status'],model=j.get('model',j['chosen']),
                 section=j.get('section'),reason=j.get('reason','')[:160]) for j in rows][-24:]
