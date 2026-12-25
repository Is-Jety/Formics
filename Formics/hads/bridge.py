"""Project-scoped Claude Code MCP bridge. One pilot slot, no arbitrary controller commands."""
import json
from pathlib import Path
import re
import sys
import time

from . import VERSION, consent, free_provider
from .build import PlanError,MAX_LINE
from .claude_project import check_project
from .context import safe
from .contracts import contract, unique
from .scheduler import add, run, decide, integrate
from .store import authorize
from .workspace import digest, encode, manifest, require, scoped

VERSIONS=('2026-07-28','2025-11-25','2025-06-18','2025-03-26','2024-11-05')
TOOLS=[
    {'name':'hads_go','description':'Only on explicit operator request after two free timeouts. Review one paid Go Plus attempt of the saved assignment. Never ask for credentials in chat.',
     'inputSchema':{'type':'object','properties':{},'additionalProperties':False}},
    {'name':'hads_retry','description':'Only on explicit operator request after a timeout. Request local approval for one retry of the unchanged assignment. No automatic retries.',
     'inputSchema':{'type':'object','properties':{},'additionalProperties':False}},
    {'name':'hads_status','description':'Read the current Formics pilot status without requesting a worker.',
     'inputSchema':{'type':'object','properties':{},'additionalProperties':False}},
    {'name':'hads_delegate','description':'Submit one self-contained task for local human review. A confirmed request '
     'can send the brief and filename to a hosted free OpenCode worker. A second local review controls creation. '
     'Never submit sensitive data. No retries.',
     'inputSchema':{'type':'object','additionalProperties':False,'required':['goal','path','brief','accept'],
        'properties':{'goal':{'type':'string','maxLength':300},'path':{'type':'string','description':'A new top-level .py, .json or .txt file'},
         'brief':{'type':'string','maxLength':1500,'description':'Exact standalone worker task without secrets or solution'},
         'accept':{'type':'object','description':'Private tests. Use function and cases, json_fields, or contains and excludes. '
             'Python cases are [[arg1,arg2],expected] entries with integers.'}}}}
]


def retryable(s):
    t=s['tasks'].get('first',{})
    p=s.get('pilot',{})
    u=next(iter(s['usage'].values()),{})
    return (s['mode']=='paused' and not s['owner'] and not s.get('recovery_review')
            and not s['actions'] and not s['approvals'] and len(s['tasks'])==len(s['usage'])==1
            and t.get('status')=='failed' and t.get('engine')=='opencode-free'
            and t.get('reason') in ('TimeoutExpired','TimeoutError') and t.get('attempt')==1
            and p.get('state')=='spent' and p.get('task')=='first' and p.get('generation')==s['generation']
            and u.get('state')=='error' and u.get('invocations')==1 and u.get('model')==p.get('model')
            and u.get('reserved')==free_provider.RESERVATION and s['remaining']==50000-u['reserved']
            and t['revision']==p['revision']==digest(s['snapshot'])
            and p['prompt']==digest(free_provider.prompt(t['path'],t['goal'])))


def go_available(s):
    t=s['tasks'].get('first',{})
    p=s.get('pilot',{})
    rows=sorted(s['usage'].values(),key=lambda u:u['attempt'])
    return (s['mode']=='paused' and not s['owner'] and not s.get('recovery_review')
            and not s['actions'] and not s['approvals'] and len(s['tasks'])==1
            and t.get('status')=='failed' and t.get('engine')=='opencode-free'
            and t.get('reason') in ('TimeoutExpired','TimeoutError') and t.get('attempt')==2
            and p.get('state')=='spent' and p.get('task')=='first' and p.get('generation')==s['generation']
            and [u['attempt'] for u in rows]==[1,2] and s['remaining']==0
            and all(u.get('engine')=='opencode-free' and u['state']=='error' and u.get('invocations')==1
                    and u['reserved']==free_provider.RESERVATION and u['model']==p['model']
                    and u.get('failure','TimeoutExpired' if u['attempt']==1 else '') in ('TimeoutExpired','TimeoutError')
                    for u in rows)
            and t['revision']==p['revision']==digest(s['snapshot'])
            and p['prompt']==digest(free_provider.prompt(t['path'],t['goal'])))


def status(s):
    pilot=s.get('pilot',{})
    t=s['tasks'].get('first',{})
    u=max(s['usage'].values(),key=lambda row:row['attempt'],default={})
    retry=retryable(s)
    go=go_available(s)
    available=not (s['tasks'] or pilot or s['owner'] or s.get('recovery_review')) and s['mode']=='paused'
    return dict(project=s['name'],mode=s['mode'],lead='Claude Code (user-selected model)',
        available=available,retry_available=retry,go_available=go,
        held_total=sum(row['reserved'] for row in s['usage'].values() if row['state']!='settled'),
        guidance=('Idle. Ready for hads_delegate.' if available else
                  'Only hads_retry on explicit user request. Prior held units are reservations, consumption unknown.' if retry
                  else 'Paid hads_go only on explicit operator request. Never request keys in chat.' if go
                  else 'Stop. No dispatch available.'),
        phase=u.get('phase'),diagnostic=u.get('diagnostic'),
        permit=pilot.get('state','none'),worker=pilot.get('model'),attempts=t.get('attempt',0),
        path=t.get('path'),result=t.get('status','no task'),reason=t.get('reason',''),
        written=t.get('status')=='verified',tests=t.get('integration_test') or t.get('stage_test'),
        usage=({k:u[k] for k in ('input','output','cached','cost','state') if k in u} if u.get('state')=='settled'
               else {'state':u.get('state'),'held':u.get('reserved',0)}),
        supervision='One proposal only. No automatic retries or team activation.')


def validate(args):
    require(isinstance(args,dict) and set(args)=={'goal','path','brief','accept'},'Unexpected fields')
    for key,limit in [('goal',300),('path',64),('brief',1500)]:
        text=safe(args[key])
        require(0<len(text.strip())<=limit and text.isascii() and not re.search(r'[\x00-\x09\x0b-\x1f\x7f]',text),
                'Use plain English text without control characters')
    path=args['path']
    require(re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_-]*\.(py|txt|json)',path),'One simple new filename only')
    require(not re.search(r'(?i)(?:[a-z]:[\\/]|https?://|[\\/]users[\\/]|@|\.\.[\\/])',args['brief']),
            'Remove addresses and local references')
    spec=args['accept']
    safe(encode(spec))
    contract(spec)
    if path.endswith('.py'):
        require('function' in spec and len(spec['cases'])>=3,'Give at least three integer examples')
    elif path.endswith('.json'):
        require('json_fields' in spec,'Provide json_fields')
    else:
        require('contains' in spec,'Define text checks')


def dispatch(store,task,model,message,path,attempt,go,key):
    def worker(req):
        state=store.read()
        authorize(state,store.token,True)
        p=state['pilot']
        require(p['state']=='spent' and p['prompt']==digest(message) and p['model']==req['model']
                and req['scope']==path and req['attempt']==attempt and p['expires']>time.time(),'Permit mismatch')
        require(p['go']==go,'Route mismatch')
        if not go:
            require(model in free_provider.catalog(),'Model no longer eligible')
        with store.edit({'native_invocation':req['id']},dispatch=True) as now:
            u=now['usage'][req['id']]
            require(not u.get('invocations') and now['tasks'][task]['owner']==req['id'],'Already invoked')
            u.update(invocations=1,started=time.time(),phase='Starting OpenCode',timeout=free_provider.worker_seconds(go))
            u['meter']='OpenCode CLI reported usage'
            if go:
                u['profile']=free_provider.GO_PROFILE
        def progress(phase,diagnostic=None):
            with store.edit({'worker_stage':phase},dispatch=True) as now:
                row=now['usage'][req['id']]
                require(row['state']=='reserved' and now['tasks'][task]['owner']==req['id'],'Stale worker')
                row.update(phase=phase,diagnostic=diagnostic)
                if diagnostic:
                    history=row.setdefault('signals',[])
                    if len(history)<24:
                        history.append(dict(seconds=round(time.time()-row['started'],1),hint=diagnostic['hint']))
        invocation=dict(req,progress=progress,monitor_streams='build' in state)
        result=(free_provider.invoke(model,message,invocation,key=key) if go else
                free_provider.invoke(model,message,invocation))
        progress('Verifying proposal',store.read()['usage'][req['id']].get('diagnostic'))
        return result
    try:
        run(store,task,worker)
    finally:
        key=None


def delegate(store,ident,repo,args,*,retry=False,go=False):
    s=check_project(store,ident,repo)
    require('build' not in s,'Use the project plan')
    extra=0
    require(not (retry and go),'Conflicting routes')
    if retry or go:
        require(args=={} and (go_available(s) if go else retryable(s)),'Retry unavailable')
        previous=s['tasks']['first']
        args=dict(goal=s['goal'],path=previous['path'],brief=previous['goal'],accept=previous['accept'])
        extra=free_provider.RESERVATION-s['remaining']
    else:
        require(status(s)['available'] and not s['usage'] and not s['actions'],'Trial already used or in progress')
    validate(args)
    path=args['path']
    target=scoped(repo,path)
    require(not target.exists() and manifest(repo)==s['snapshot'],'Workspace has changed')
    free_provider.preflight()
    key=None
    if go:
        model=free_provider.GO_MODEL
        attempt=3
    else:
        candidates=free_provider.catalog()
        require(candidates,'No eligible zero-price chat model. No paid fallback.')
        model=s['pilot']['model'] if retry else candidates[0]
        require(model in candidates,'Original model no longer eligible')
        attempt=2 if retry else 1
    message=free_provider.prompt(path,args['brief'])
    note=(f'Prior usage unknown. Keep 26,880 held and increase the project budget by {extra:,} units to reserve one more attempt. ' if retry else '')
    title='Retry saved assignment once?' if retry else 'Send one proposal request?'
    action='Approve one retry' if retry else 'Send once to OpenCode'
    explanation=(note+f'Project {store.name} / opencode/{model}\n'
                 'Hosted service. The worker receives the text below plus OpenCode system instructions. '
                 'No project files or saved API keys are attached. Listed price is zero. Claude usage is separate.')
    if go:
        title='Review paid Go Plus attempt'
        action='Approve one Go request'
        explanation=(f'{store.name} / {free_provider.GO_TARGET}\n'
            'One hosted invocation with this brief and OpenCode instructions. Uses subscription quota. '
            'Overages can draw on your balance if enabled. No Formics dollar cap. '
            'Adds 26,880 internal budget units and keeps both earlier reservations. '
            'Uses your saved Formics key immediately if available, otherwise prompts for one. '
            'File creation requires separate approval.')
    if not consent.review(title,explanation,
            message+'\n\n--- Local tests only ---\n'+json.dumps(args['accept'],indent=2),action):
        return {'sent':False,'written':False,'reason':'Operator declined or review expired. Stop.'}
    if go:
        key=consent.go_key()
        if not free_provider.valid_key(key):
            return {'sent':False,'written':False,'reason':'Key entry cancelled. Stop.'}
    # Do not transfer an existing controller's authority. Race losers fail before dispatch.
    store.takeover((s['owner'],s['generation']))
    try:
        current=check_project(store,ident,repo)
        require(current['snapshot']==manifest(repo) and current['tasks']==s['tasks']
                and current.get('pilot')==s.get('pilot') and current['usage']==s['usage']
                and current['remaining']==s['remaining'] and not current['actions']
                and not current['approvals'] and not current.get('recovery_review'),'State changed before dispatch')
        if not (retry or go):
            add(store,'first',args['brief'],path,accept=args['accept'],fixture={},budget=30000,limit=1)
        with store.edit({'one_proposal':digest(message),'model':model,'attempt':attempt,'budget_added':extra},'operator') as current:
            t=current['tasks']['first']
            if retry or go:
                current['remaining']+=extra
                t.update(status='ready',limit=attempt,budget=free_provider.RESERVATION,reason='')
            t.update(engine='opencode-go' if go else 'opencode-free',fixture=None)
            current.update(goal=args['goal'],last=args['goal'],mode='running',
                pilot=dict(model=model,go=go,task='first',state='authorized',generation=current['generation'],
                    attempt=attempt,expires=time.time()+75,revision=t['revision'],prompt=digest(message)))
        dispatch(store,'first',model,message,path,attempt,go,key)
        key=None
        with store.edit('End supervised dispatch') as current:
            current['mode']='paused'
        t=current['tasks']['first']
        if t.get('operation'):
            content=store.get(t['stage']).decode()
            require(content.isascii() and not re.search(r'[\x00-\x08\x0b-\x1f\x7f]',content),
                    'Proposal cannot be displayed safely')
            op=t['operation']
            yes=consent.review('Create the verified file?',
                f'{target}\n{t["stage_test"]["passed"]} checks passed. Review the exact proposal below. '
                'Formics will create only this file. It will not execute it.',
                content,'Create '+path,seconds=45)
            decide(store,op,yes)
            if yes:
                with store.edit('One supervised integration') as current:
                    current['mode']='running'
                integrate(store,op)
    finally:
        with store.edit('release') as current:
            current.update(mode='paused',owner='')
            if current.get('pilot',{}).get('state')=='authorized':
                current['pilot']['state']='expired'
    return status(store.read())


def auto_plan_error():
    from .auto import PlanError as AutoPlanError
    return AutoPlanError


LOCAL=re.compile(r'(?i)(?:[a-z]:/|\\|/users/|https?://|@)')

def explain(e):
    """Show the lead why a request was refused when the text is a fixed controller message.
    Library errors, Git output and anything resembling a path, URL or credential stay hidden."""
    generic=type(e).__name__+': request blocked. Check hads_status and local monitor. Stop without retrying.'
    if isinstance(e,(KeyError,TypeError,AttributeError,IndexError)):
        generic=(type(e).__name__+': request blocked by a mistake inside Formics, not by a rule or by the user. Check hads_status to see whether anything changed. '
                 'You may send one smaller or different request, for example without the part that is unusual. Tell the user if that fails too.')
    text=str(e) if isinstance(e,ValueError) and getattr(e,'refusal',False) else ''
    own=getattr(e,'quote','') or ''             # a path the lead itself sent, see design.no_path
    if not text or len(text)>300 or text.startswith('Git failed') or LOCAL.search(text.replace(own,'') if own else text) or not text.isprintable():
        return generic
    try:
        safe(text)
    except ValueError:
        return generic
    return 'Refused: '+text+'. Check hads_status before trying anything else. Do not retry automatically.'


def respond(store,ident,repo,request,initialized):
    method=request.get('method')
    key=request.get('id')
    if 'id' not in request:
        return None
    out={'jsonrpc':'2.0','id':key}
    params=request.get('params',{})
    if method=='initialize':
        v=params.get('protocolVersion')
        out['result']={'protocolVersion':v if v in VERSIONS else '2025-11-25',
            'capabilities':{'tools':{'listChanged':False}},'serverInfo':{'name':'hads','version':VERSION}}
    elif method=='ping':
        out['result']={}
    elif not initialized:
        out['error']={'code':-32600,'message':'Initialize first'}
    elif method=='tools/list':
        from . import build
        s=store.read()
        if s.get('build',{}).get('auto'):
            from . import auto
            tools=list(auto.TOOLS)
            if auto.codegraph.there(repo):
                tools.append(auto.GRAPH_TOOL)
            if s.get('rust_gate'):
                tools.append(auto.tool('hads_repair','Only on explicit user request. Confirm one bounded Go repair session locally. Recompile after each proposed Rust file change.',{}))
            out['result']={'tools':tools}
        else:
            out['result']={'tools':build.TOOLS if 'build' in s else TOOLS}
    elif method=='tools/call':
        try:
            args=params.get('arguments',{})
            current=store.read()
            if current.get('build',{}).get('auto'):
                from . import auto
                from .lead_view import slim
                data=slim(params.get('name'),args,auto.call(store,ident,repo,params.get('name'),args))
            elif 'build' in current:
                from . import build
                data=build.call(store,ident,repo,params.get('name'),args)
            elif params.get('name')=='hads_status' and args=={}:
                data=status(check_project(store,ident,repo))
            elif params.get('name')=='hads_go':
                data=delegate(store,ident,repo,args,go=True)
            elif params.get('name')=='hads_retry':
                data=delegate(store,ident,repo,args,retry=True)
            elif params.get('name')=='hads_delegate':
                data=delegate(store,ident,repo,args)
            else:
                raise ValueError('Unknown tool or arguments')
            pictures=data.pop('_images',[]) if isinstance(data,dict) else []
            import base64
            result={'content':[{'type':'text','text':encode(data)},*(
                {'type':'image','data':base64.b64encode(p).decode(),'mimeType':'image/png'} for p in pictures)],'isError':False}
        except (PlanError,auto_plan_error()) as e:
            result={'content':[{'type':'text','text':encode(e.detail)}],'isError':True}
        except Exception as e:
            # No exception payload, credential, raw model output or stack trace enters chat.
            result={'content':[{'type':'text','text':explain(e)}],'isError':True}
        out['result']=result
    else:
        out['error']={'code':-32601,'message':'Method not found'}
    return out


def serve(store,ident,repo):
    initialized=False
    for line in iter(lambda:sys.stdin.buffer.readline(MAX_LINE+1), b''):
        if len(line)>MAX_LINE:
            while line and not line.endswith(b'\n'):
                line=sys.stdin.buffer.readline(MAX_LINE+1)
            print(encode({'jsonrpc':'2.0','id':None,'error':{'code':-32600,
                          'message':f'Request exceeds {MAX_LINE} bytes. Reduce message size.'}}),flush=True)
            continue
        try:
            request=json.loads(line,object_pairs_hook=unique)
            require(request.get('jsonrpc')=='2.0' and isinstance(request.get('params',{}),dict),'Invalid RPC')
            out=respond(store,ident,repo,request,initialized)
            if request.get('method')=='initialize' and out:
                initialized=True
        except Exception:
            out={'jsonrpc':'2.0','id':None,'error':{'code':-32700,'message':'Invalid JSON-RPC input'}}
        if out:
            print(encode(out),flush=True)
