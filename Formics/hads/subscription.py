"""One locally approved file proposal. Never dispatch subscription clients from the Go pool."""
import threading
import time
from . import agent_clients as clients, auto, consent, profiles
from .claude_project import check_project
from .context import safe
from .store import packet
from .workspace import manifest, require


def propose(store, ident, repo, state, args):
    require(set(args) in ({'task'}, {'task','model'}) and isinstance(args['task'],str),
            'Supply a task ID and optionally a model')
    key=args['task']
    run=state['build']['auto']['run']
    require(not state.get('rust_gate') and not state['owner'] and state['mode']=='paused'
            and run['state'] not in ('starting','running'),'Wait for the active run to finish')
    require(key in auto.interactive(state),'Choose a ready subscription assignment')
    task=state['tasks'][key]
    limits=auto.limits(state)
    require(limits['auto_requests'] and auto.attempts_left(task,limits) and
            len(state['usage'])<auto.request_cap(state,limits),'Requests disabled or limit reached')
    require(not profiles.preflight(state,check_spend=False) and manifest(repo)==state['snapshot'],'Resolve preflight or project changes first')
    client=task['engine']
    setting=auto.budgets.settings(state)[client]['model']
    asked=args.get('model')
    require(asked is None or client not in state.get('provider_limits',{}) or asked==setting,
            'Change the selected model in Settings first')
    # A model the lead names (only where the operator has not configured this provider) is a pin.
    pinned=asked if asked not in (None,auto.model_select.AUTO) else None
    if pinned:
        clients.arguments(client,pinned)
    d=auto.draft(store,state,task,repo,0,pinned)
    if pinned:
        d['reason']='Requested model'
    model,prompt,est=d['model'],d['prompt'],d['estimate']
    clients.arguments(client,model)
    problem=auto.budgets.blocked(state,client,auto.reservations.need(est))
    require(not problem,problem)
    safe(prompt)
    require(len(prompt.encode())<=auto.IN_TOKENS*3,'Reduce context before requesting this file')
    request=auto.request_of(d,task['path'])
    billing=('Uses your signed-in subscription outside the Go dollar cap. ' if client in clients.DEFAULTS else
             f"Uses your {client} connection; reserves up to ${est['usd']:.4f}. " if est.get('usd') else
             f"Uses your {client} connection; its price is unknown (add prices in Connections). ")
    if not consent.review('Send one assignment to '+client+'?',
            f"{store.name} / {task['path']} / {model}. {d['reason']}. Reserves {est['total']:,} tokens "
            f"({est['input']:,} estimated input, {est['output']:,} output bound). "+billing+
            "The client may include its own instructions. Review the proposed file separately in Reviews.",
            clients.SYSTEM+'\n\n'+prompt,'Send once'):
        return {'sent':False,'reason':'Declined'}
    require(check_project(store,ident,repo)==state,'Project changed while reviewing')
    store.takeover((state['owner'],state['generation']),candidate=packet(state))
    stop=threading.Event()
    def renew():
        while not stop.wait(30):
            try:
                with store.edit('lease renewal'):
                    pass
            except Exception:
                return
    req=None
    try:
        with store.edit({'subscription':client,'task':key}) as s:
            require(s['cursor']==state['cursor']+1,'State changed before dispatch')
            s['mode']='running'
            s['build']['auto']['run'].update(state='running',stop=False,started=time.time(),ended=None,reason=None)
        req=auto.reserve(store,key,repo,approved=request)
        require(req and req['client']==client,'Reservation denied')
        threading.Thread(target=renew,daemon=True).start()
        execute(store,repo,req,request)
    finally:
        stop.set()
        with store.edit('release') as s:
            t=s['tasks'][key]
            if req and t.get('owner')==req['id']:
                s['usage'][req['id']]['state']='interrupted'
                t.update(status='failed',owner='',reason='Interrupted. Review before retrying.')
            s['build']['auto']['run'].update(state='stopped',stop=False,ended=time.time(),reason=t['reason'] or 'Check status')
            s.update(owner='',mode='paused')
    return auto.status(store.read())


def execute(store,repo,req,request):
    client=req["client"]
    try:
        with store.edit({'native_invocation':req['id']},dispatch=True) as s:
            require(not s['build']['auto']['run'].get('stop') and auto.limits(s)['auto_requests'],
                    'Request stopped')
            s['usage'][req['id']].update(invocations=1,started=time.time(),phase='Starting '+client)
        def stopped():
            # Polled about once a second while the client runs: hads_stop or the monitor's stop
            # flag ends the process instead of waiting for its deadline.
            try:
                return bool(store.read()['build']['auto']['run'].get('stop'))
            except Exception:
                return False
        reply=clients.worker(client,req.get('output_limit')).generate(request,cancel=stopped)
        with store.edit({'worker_stage':'Received','call':req['id']}) as s:
            # Measured usage is kept even if the reply is rejected below, so admission charges it once.
            s['usage'][req['id']].update(reported_model=reply.actual_model,
                subscription_estimate_usd=reply.estimated_usd,phase='Checking response',
                measured=dict(input=reply.input_tokens,output=reply.output_tokens,cached=reply.cached_tokens))
        require(reply.input_tokens<=auto.IN_TOKENS+auto.reservations.OVERHEAD.get(client,0)*2
                and reply.output_tokens<=auto.OUT_TOKENS,'Usage outside limits')
        # The prompt allows one Markdown code fence; unwrap it exactly as the Go path does.
        text=reply.content if reply.content.lstrip().startswith(('HADS-SPLIT','HADS-NEED')) else auto.provider.unfence(reply.content)
        # Added agents with operator prices are metered: their cost counts toward the project spend cap.
        metered=client not in clients.DEFAULTS and reply.estimated_usd is not None
        result=({'content':text},reply.input_tokens,reply.output_tokens,reply.cached_tokens,
                reply.estimated_usd if metered else 0)
    except Exception as exc:
        result=exc
    auto.finish(store,repo,req,result)
