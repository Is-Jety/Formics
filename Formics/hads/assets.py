"""Asset pipeline (phase 2 of docs/EXTERNAL-TOOLS.md): non-text outputs from enrolled tools.

The lead requests an asset with hads_asset. The target is a design section (concept art) or a new project
file (a sprite, texture, model or sound). The runner calls the enrolled MCP tool server (mcp_client.py)
with the lead's arguments. Formics checks the bytes by content, never by file name, and stages them.
Every asset waits for the operator in Monitor > Reviews; nothing is written or attached before that.

An approved project asset is written as a new file. An approved concept image is attached to the
section and frozen with the next design baseline."""
import base64
import json
import re
import struct
import time
from . import capabilities, design, resume, worker_tools
from .context import safe
from .store import uid
from .workspace import digest, manifest, require, scoped, source

LIMITS={'png':8<<20,'jpg':8<<20,'gif':8<<20,'webp':8<<20,'glb':64<<20,'wav':32<<20,'ogg':32<<20}
EXT={'png':'png','jpg':'jpg','jpeg':'jpg','gif':'gif','webp':'webp','glb':'glb','wav':'wav','ogg':'ogg'}
MIME={'image/png':'png','image/jpeg':'jpg','image/gif':'gif','image/webp':'webp','model/gltf-binary':'glb',
      'audio/wav':'wav','audio/x-wav':'wav','audio/ogg':'ogg'}
MAX_JOBS=128


def inspect(raw):
    """Type and facts from content alone. Raises ValueError for anything unrecognised."""
    require(isinstance(raw,bytes) and raw,'Empty asset')
    if raw.startswith(b'\x89PNG\r\n\x1a\n') and raw[12:16]==b'IHDR':
        kind,(w,h)='png',struct.unpack('>II',raw[16:24])
    elif raw[:6] in (b'GIF87a',b'GIF89a'):
        kind,(w,h)='gif',struct.unpack('<HH',raw[6:10])
    elif raw.startswith(b'\xff\xd8\xff'):
        kind,(w,h)='jpg',_jpeg_size(raw)
    elif raw[:4]==b'RIFF' and raw[8:12]==b'WEBP':
        kind,w,h='webp',None,None
    elif raw[:4]==b'glTF':
        version,length=struct.unpack('<II',raw[4:12])
        require(version==2 and length==len(raw),'Invalid GLB container')
        chunk,ctype=struct.unpack('<II',raw[12:20])
        require(ctype==0x4E4F534A and 20+chunk<=len(raw),'GLB has no JSON chunk')
        json.loads(raw[20:20+chunk])
        kind,w,h='glb',None,None
    elif raw[:4]==b'RIFF' and raw[8:12]==b'WAVE':
        kind,w,h='wav',None,None
    elif raw[:4]==b'OggS':
        kind,w,h='ogg',None,None
    else:
        raise ValueError('Unrecognised asset type')
    require(len(raw)<=LIMITS[kind],'Asset too large for '+kind)
    if w is not None:
        require(0<w<=16384 and 0<h<=16384,'Unreasonable image size')
    return dict(type=kind,bytes=len(raw),width=w,height=h)


def inspect_verification(raw):
    """Strict validator for the separate synthetic verification-report result kind (not media).

    Only canonical bytes produced by the built-in worker_tools.verification_report fixture are
    accepted. Existing media inspection (inspect/EXT/MIME/limits above and below) is unchanged: it
    never recognises verification reports, and verification-report targets never accept media."""
    return worker_tools.verification_facts(raw)


def _jpeg_size(raw):
    i=2
    while i+9<len(raw):
        require(raw[i]==0xFF,'Invalid JPEG')
        marker=raw[i+1]
        size=struct.unpack('>H',raw[i+2:i+4])[0]
        if 0xC0<=marker<=0xCF and marker not in (0xC4,0xC8,0xCC):
            h,w=struct.unpack('>HH',raw[i+5:i+9])
            return w,h
        i+=2+size
    raise ValueError('JPEG without size')


# ---------------------------------------------------------------- state

def view(s):
    return s.get('assets') or dict(jobs={},items={})

def state(s):
    return s.setdefault('assets',dict(jobs={},items={}))

def ready(s):
    return sorted((k for k,j in view(s)['jobs'].items() if j['status']=='ready'),key=lambda k:view(s)['jobs'][k]['created'])

def running(s):
    return sum(j['status']=='running' for j in view(s)['jobs'].values())

def pending(s):
    return {k:i for k,i in view(s)['items'].items() if i['decision']=='pending'}


# ---------------------------------------------------------------- lead request

# Terminal job states that no longer own their target path. 'released' is an operator decision
# recorded by media_requests.act after an interrupted or failed call (3.16.0, UNTESTED).
FREE=('declined','superseded','released')


def owned_paths(s,exclude=None):
    return {j['target']['path'].casefold() for k,j in view(s)['jobs'].items()
            if 'path' in j['target'] and j['status'] not in FREE and k!=exclude}


REPLACEABLE=('failed','declined','superseded','released')


def replaceable(s,jid):
    """Problem text, or '' when the lead may replace job jid (3.24.0). Interrupted calls need the
    operator first (their external effect is unknown); unstaged late results must be decided first."""
    j=view(s)['jobs'].get(jid)
    if not j or 'path' not in j['target']:
        return 'Replace a project media job by its id'
    if j['status'] not in REPLACEABLE:
        return f"Job {jid} is {j['status']}. Only failed, declined, superseded or released jobs can be replaced"
    if j.get('replaced_by'):
        return f"Job {jid} was already replaced by {j['replaced_by']}"
    if any(x.get('hash') and not x.get('staged') for x in j.get('late',[])):
        return 'A late result for this job is stored. The user decides it in Media requests first'
    r=capabilities.view(s)['requests'].get(j.get('request') or '')
    if r and r['status'] in ('open','escalated','submitted'):
        return 'A worker request still uses this job. Handle that request instead'
    return ''


def requested_paths(s,exclude=None):
    """Paths named by worker media requests still waiting for a lead or operator decision.
    A standalone lead call or another worker must not take them silently."""
    return {r['media']['path'].casefold() for k,r in capabilities.view(s)['requests'].items()
            if r.get('media') and r['status'] in ('open','escalated') and k!=exclude}


def conflict(path,taken):
    name=path.casefold()
    return any(name==p or name.startswith(p+'/') or p.startswith(name+'/') for p in taken)


def terms(cap):
    """Pin the tool configuration without copying machine paths into job summaries. Captured input
    schemas join the pin only when present, so tools without schemas keep their earlier terms."""
    pinned={k:cap.get(k) for k in ('id','path','sha256','kind','args','operations',
                                  'roles','data_policy','cost','timeout')}
    if cap.get('schemas'):
        pinned['schemas']=cap['schemas']
    return digest(pinned)


def offers(s,t):
    caps=capabilities.view(s)
    prior=sum(bool(r.get('media')) and t['id'] in r['tasks'] for r in caps['requests'].values())
    if prior>=3 or len(caps['requests'])>=capabilities.MAX_NEEDS:
        return []
    health=capabilities.health(s)
    from . import departments
    allowed=departments.allowed_tools(s,t)     # a department can only narrow the offer
    return [k+' '+','.join(e['operations'][:8]) for k,e in sorted(caps['enrolled'].items())
            if e.get('kind') in ('mcp-stdio','fake-media',worker_tools.VERIFY_KIND) and e.get('operations') and health.get(k)=='ok'
            and {'lead',capabilities.grant_role(t)}<=set(e['roles']) and (allowed is None or k in allowed)][:4]


def validate_need(s,t,item):
    from .auto import check_path
    spec=item['media']
    key=item['name']
    require(any(line.partition(' ')[0]==key for line in offers(s,t)),'No eligible media offer')
    cap=capabilities.view(s)['enrolled'].get(key)
    require(cap and spec['operation'] in cap['operations'][:8],'Operation not offered')
    path=spec['path']
    from .layout import allowed as in_content
    require(in_content(s,path),'Use the project content folder')
    ext=path.rsplit('.',1)[-1].lower() if isinstance(path,str) else ''
    if cap.get('kind')==worker_tools.VERIFY_KIND:
        require(ext==worker_tools.VERIFY_EXT,'Verification reports end in .'+worker_tools.VERIFY_EXT)
    else:
        require(ext in EXT,'Unsupported media extension')
    issue=check_path(s['binding']['repo'],path,owned_paths(s)|requested_paths(s)|{x['path'].casefold() for x in s['tasks'].values()})
    require(not issue,issue or '')
    item['tool_terms']=terms(cap)


def close_need(s,j):
    if j.get('replaces') and j['status']=='done' and j.get('assignment'):
        # Inform the next attempt only. Never reopen work or overwrite an unrelated decision.
        task = s['tasks'].get(j['assignment'])
        path = j['target']['path']
        if task and task['status'] != 'cancelled':
            old = task.get('capability_note') or ''
            label = _need_label(s, j)
            if not old or old.startswith((f'Media {path} · ', f'Verification report {path} · ',
                                          f'Late media result for {path} · ', f'Late verification report for {path} · ')):
                task['capability_note'] = f'{label} {path} · replacement approved and installed.'
    rid=j.get('request')
    if not rid:
        return
    r=capabilities.state(s)['requests'][rid]
    if r.get('late_job')==j['id'] and j['status'] in ('done','declined'):
        # A late result the operator staged after the request had already closed. The task
        # was resumed earlier, so only inform its next attempt; never re-block it.
        late_label = 'Late media result' if _need_label(s, j) == 'Media' else 'Late verification report'
        note=f"{late_label} for {j['target']['path']} · {j['status']}."+(
            ' Approved and installed.' if j['status']=='done' else ' Do not assume this file exists.')
        r.update(late_outcome=j['status'],note=(r.get('note','')+' '+note).strip()[:600])
        t=s['tasks'].get(j['assignment'])
        if t and t['status'] in ('ready','waiting','blocked'):
            t['capability_note']=note
        return
    if r.get('job')!=j['id'] or r['status']!='submitted':
        return
    note=f"{_need_label(s, j)} {j['target']['path']} · {j['status']}. "+(
        'Approved and installed.' if j['status']=='done' else 'Do not assume this file exists. '+j.get('reason','')[:200])
    r.update(status=j['status'],note=note,ended=time.time())
    t=s['tasks'].get(j['assignment'])
    if t and t.get('capability_request')==rid:
        capabilities._resume(s,[j['assignment']],note)


def request(store,s,args,*,proposer='lead',consented=False):
    """hads_asset. Validates against the enrolled tool's allowlist and stores a ready job.
    proposer 'manager:<task>' with consented=True: the operator approved a department manager's
    proposal in Media requests, which showed the same terms as consent.review (3.19.0)."""
    require(isinstance(args,dict) and {'id','target','capability','operation','arguments','why'}==set(args)-{'assignment','request','replaces'},
            'Supply id, target, capability, operation, arguments and why')
    old=args.get('replaces')
    if old is not None:
        require(isinstance(old,str) and 'request' not in args,'replaces takes a job id, without request')
        problem=replaceable(s,old)
        require(not problem,problem)
        prior=view(s)['jobs'][old]
        require(args['target']=={'path':prior['target']['path']},'A replacement targets the same path: '+prior['target']['path'])
        require(args.get('assignment')==prior.get('assignment'),
                'A replacement keeps the assignment link: '+str(prior.get('assignment')))
    require(isinstance(args['id'],str) and re.fullmatch(r'[a-z][a-z0-9-]{0,23}',args['id']) and args['id'] not in view(s)['jobs'],
            'Use a new id of lowercase letters, digits and -')
    require(len(view(s)['jobs'])<MAX_JOBS,'Too many asset jobs')
    target=args['target']
    target_ext=''
    require(isinstance(target,dict) and len(target)==1 and set(target)<={'section','path'},'target is {"section":"ID"} or {"path":"assets/x.png"}')
    related=args.get('assignment')
    if 'assignment' in args:
        require('path' in target and isinstance(related,str) and related in s['tasks']
                and s['tasks'][related]['status']!='cancelled','Link project media to a non-cancelled task')
    if 'section' in target:
        require(isinstance(target['section'],str) and target['section'] in design.current(s),'Attach concept art to an existing design section')
    else:
        path=target['path']
        target_ext=path.rsplit('.',1)[-1].lower() if isinstance(path,str) else ''
        from .layout import allowed as in_content
        require(in_content(s,path),'Use the project content folder')
        require(isinstance(path,str) and (target_ext in EXT or target_ext==worker_tools.VERIFY_EXT),
                'Asset paths end in '+', '.join(sorted(EXT)))
        from .auto import check_path
        problem=check_path(s['binding']['repo'],path,owned_paths(s,old)|{t['path'].casefold() for t in s['tasks'].values()})
        require(not problem,problem or '')
        if 'request' not in args:
            # A lead call for a path a worker is waiting on must link that request, or the worker
            # stays blocked and two jobs could target one path.
            require(not conflict(path,requested_paths(s)),
                    'A worker media request names this path. Pass its request ID, or answer or decline it first')
    cap=_capability(s,args['capability'])
    if cap.get('kind')==worker_tools.VERIFY_KIND:
        require('path' in target and target_ext==worker_tools.VERIFY_EXT,
                'The built-in fake-verifier only returns .'+worker_tools.VERIFY_EXT+' verification reports at a project path')
    else:
        require(target_ext!=worker_tools.VERIFY_EXT,
                'Verification reports (.'+worker_tools.VERIFY_EXT+') require the built-in fake-verifier fixture')
    require(args['operation'] in cap.get('operations',[]),'Operation not enrolled for '+cap['name']+': use one of '+', '.join(cap.get('operations',[])))
    arguments=args['arguments']
    require(isinstance(arguments,dict) and len(json.dumps(arguments))<=8000,'arguments: an object up to 8000 characters')
    from . import tool_schema
    mismatch=tool_schema.validate(cap,args['operation'],arguments)
    require(not mismatch,"Arguments do not fit the tool's input schema: "+mismatch[:600])
    safe(json.dumps(arguments))
    design.no_path(json.dumps(arguments),'Omit local file system paths from arguments')
    if cap.get('kind')==worker_tools.VERIFY_KIND:
        # Fixture-specific strict input validation (stripped safe text, unique names, bounds) before consent.
        worker_tools.validate_verification(arguments)
    why=args['why']
    require(isinstance(why,str) and why.strip() and len(why)<=600,'why: 1-600 characters')
    rid=None
    if 'request' in args:
        from . import consent
        rid=capabilities._find(s,args['request'])
        r=capabilities.view(s)['requests'][rid]
        if proposer!='lead':
            from . import departments
            p=r.get('proposal') or {}
            require(consented and proposer=='manager:'+p.get('by','') and p.get('arguments')==args['arguments']
                    and p.get('tool_terms')==r.get('tool_terms') and 'manager' in cap.get('roles',[]),
                    'Manager proposal changed. Review it again')
            limit=departments.refusal(s,s['tasks'][related],cap.get('cost',0))
            require(not limit,limit or '')
        require(related and r['status']=='open' and r['tasks']==[related] and
                r.get('media')==dict(operation=args['operation'],path=target['path']) and
                r['name']==cap['id'] and r.get('tool_terms')==terms(cap) and
                s['tasks'][related].get('capability_request')==rid and s['tasks'][related]['status']=='blocked',
                'Worker request, task or tool changed. Review the request again')
        require(consented or consent.review('Allow one media tool call?',
            f"{related} · {cap['name']} · {args['operation']} · estimated ${cap.get('cost',0):.4f} · "
            f"data policy {cap.get('data_policy','local')}. Review the result separately before installation.",
            json.dumps(dict(project=s['name'],worker_reason=r['why'],proposal=args),indent=2),'Allow one call'),
            'Call declined or timed out. Answer or decline the open worker request')
    if old is not None and not consented:
        from . import consent
        was=capabilities.view(s)['enrolled'].get(prior['capability'],{}).get('name',prior['capability'])
        require(consent.review('Replace a media call?',
            f"{prior['target']['path']} · job {old} {prior['status']}: {prior.get('reason','')[:160]} · "
            f"was {was} {prior['operation']} at ${prior.get('estimated_cost',0):.4f}, now {cap['name']} "
            f"{args['operation']} at ${cap.get('cost',0):.4f} · data policy {cap.get('data_policy','local')}. "
            "The result needs separate review.",
            json.dumps(dict(project=s['name'],replaces=old,proposal=args),indent=2),'Allow one call'),
            'Replacement declined or timed out')
    with store.edit({'asset_job':args['id']},'operator',acquire=True) as now:
        if rid:
            require(capabilities.view(now)['requests'].get(rid)==r and now.get('lead')==s.get('lead'),
                    'Request or lead changed. Review again')
        require(args['id'] not in view(now)['jobs'] and design.current(now)==design.current(s)
                and len(view(now)['jobs'])<MAX_JOBS and owned_paths(now)==owned_paths(s)
                and (old is None or view(now)['jobs'].get(old)==prior)
                and (not related or now['tasks'].get(related)==s['tasks'][related])
                and capabilities.view(now)['enrolled']==capabilities.view(s)['enrolled']
                and requested_paths(now,rid)==requested_paths(s,rid)
                and {t['path'] for t in now['tasks'].values()}=={t['path'] for t in s['tasks'].values()},
                'Design, tools or plan changed. Check status and try again')
        state(now)['jobs'][args['id']]=dict(id=args['id'],target=target,capability=cap['id'],operation=args['operation'],
            terms=terms(cap),estimated_cost=cap.get('cost',0),data_policy=cap.get('data_policy','local'),
            arguments=arguments,why=why.strip(),status='ready',attempt=0,owner='',reason='',created=time.time(),
            proposer=proposer)
        if related:
            state(now)['jobs'][args['id']].update(assignment=related, refs=dict(s['tasks'][related].get('refs') or {}))
        if old is not None:
            # Lineage both ways. A failed job stops owning the path; its evidence stays.
            state(now)['jobs'][args['id']]['replaces']=old
            was=state(now)['jobs'][old]
            was['replaced_by']=args['id']
            if was['status']=='failed':
                was.update(status='released',reason='Replaced by '+args['id']+' after failure: '+was.get('reason','')[:160])
        if rid:
            state(now)['jobs'][args['id']]['request']=rid
            capabilities.state(now)['requests'][rid].update(status='submitted',job=args['id'],approved=time.time())
        if 'section' in target:
            state(now)['jobs'][args['id']]['requested_revision']=design.current(now)[target['section']]
    return args['id']

def _capability(s,ref):
    enrolled=capabilities.view(s)['enrolled']
    hits=[e for k,e in enrolled.items() if k==ref or e['name']==ref]
    require(len(hits)==1,'Unknown capability. Use a name from hads_capabilities')
    e=hits[0]
    require(e.get('kind') in ('mcp-stdio','fake-media',worker_tools.VERIFY_KIND),'This capability is not a tool server or built-in fixture')
    require('lead' in e.get('roles',[]),'This tool is not enrolled for the lead')
    require(capabilities.health(s).get(e['id'])=='ok','The tool changed since enrollment. Ask the user to re-enroll it')
    return e


# ---------------------------------------------------------------- runner

def reserve(store,jid,refusals=None):
    from . import auto
    with store.edit({'dispatch':'asset:'+jid},dispatch=True) as s:
        L=auto.limits(s)
        run=s['build']['auto']['run']
        j=view(s)['jobs'].get(jid)
        cap=capabilities.view(s)['enrolled'].get(j['capability']) if j else None
        cost=float(cap.get('cost',0)) if cap else 0
        if (not j or run['state']!='running' or run.get('stop') or not L['auto_requests'] or j['status']!='ready'
                or auto.active_count(s)>=L['concurrency'] or len(s['usage'])>=auto.request_cap(s,L)):
            return None
        refusal=None
        linked=s['tasks'].get(j.get('assignment'),{})
        obsolete=bool(j.get('request') and (linked.get('status')!='blocked'
                      or linked.get('capability_request')!=j['request'] or j['attempt']>0))
        if obsolete:
            refusal='Worker request no longer pending or its single attempt was used'
        elif (not cap or cap.get('kind') not in ('mcp-stdio','fake-media',worker_tools.VERIFY_KIND) or 'lead' not in cap.get('roles',[])
                or j['operation'] not in cap.get('operations',[]) or capabilities.health(s).get(j['capability'])!='ok'):
            refusal='Review missing or changed media tool permissions'
        elif j.get('terms') and terms(cap)!=j['terms']:
            refusal='Media tool configuration or cost changed. Replan with the lead'
        elif auto.spent(s)+cost>L['spend_cap']:
            refusal='Media request exceeds remaining spend cap'
        elif linked and departments_refusal(s,linked,cost):
            refusal=departments_refusal(s,linked,cost)
        elif j.get('assignment') and s['tasks'].get(j['assignment'],{}).get('status') in (None,'cancelled'):
            refusal='Linked assignment is missing or cancelled'
        if refusal:
            j['reason']=refusal
            if (obsolete or j.get('request') and not cap
                    or j.get('assignment') and s['tasks'].get(j['assignment'],{}).get('status') in (None,'cancelled')
                    or cap and j.get('terms') and terms(cap)!=j['terms']):
                j.update(status='superseded',reason='Controller stopped before dispatch. '+refusal)
                close_need(s,j)
            if refusals is not None:
                refusals['asset:'+jid]=refusal
            return None
        call=uid()
        j.update(status='running',owner=call,attempt=j['attempt']+1)
        s['usage'][call]=dict(task='asset:'+jid,asset=jid,role='tool',model=cap['name'],reason='Asset / '+j['why'],
            engine='tool:'+cap['name'],state='reserved',reserved=0,input=0,output=0,cached=0,cost=cost,retries=j['attempt']-1,
            verified=False,attempt=j['attempt'],generation=s['generation'],deadline=time.time()+cap.get('timeout',120)+30,
            phase='Calling tool',operation=j['operation'],arguments=digest(j['arguments']),data_policy=cap.get('data_policy','local'))
        builtin=bool(cap.get('builtin'))
        verification=bool(cap.get('kind')==worker_tools.VERIFY_KIND)
        return dict(id=call,asset=jid,task='asset:'+jid,command=None if builtin else cap['path'],
                    sha256=None if builtin else cap.get('sha256'),args=[] if builtin else list(cap.get('args',[])),
                    operation=j['operation'],arguments=j['arguments'],timeout=cap.get('timeout',120),builtin=builtin,
                    result_kind=worker_tools.VERIFY_RESULT if verification else 'media')

def departments_refusal(s,t,cost):
    from . import departments
    return departments.refusal(s,t,cost)


def execute(store,req):
    """Worker thread: one tool call, then stage the result for review."""
    from . import mcp_client
    try:
        if req.get('builtin'):
            # Built-in bounded fixtures: deterministic in-process bytes, no external process or network.
            from . import worker_tools
            if req.get('result_kind')==worker_tools.VERIFY_RESULT:
                require(req.get('operation')==worker_tools.VERIFY_OPERATION,
                        'The synthetic verification fixture only offers '+worker_tools.VERIFY_OPERATION)
                raw=worker_tools.produce(req['operation'],req['arguments'])
                facts=inspect_verification(raw)
            else:
                require(req.get('result_kind','media')=='media','Unknown fixture result kind')
                raw=worker_tools.produce(req['operation'],req['arguments'])
                facts=inspect(raw)
        else:
            require(req.get('sha256') and capabilities.file_hash(req['command'])==req['sha256'],
                    'Media tool executable changed. Review enrollment')
            content=mcp_client.call(req['command'],req['args'],req['operation'],req['arguments'],req['timeout'])
            raw=_first_binary(content)
            facts=inspect(raw)
        result=(raw,facts)
    except Exception as exc:   # stored by type or fixed message only
        result=exc
    finish(store,req,result)

def _first_binary(content):
    for block in content:
        if isinstance(block,dict) and block.get('type') in ('image','audio') and isinstance(block.get('data'),str):
            return base64.b64decode(block['data'],validate=True)
        if isinstance(block,dict) and block.get('type')=='resource':
            blob=(block.get('resource') or {}).get('blob')
            if isinstance(blob,str):
                return base64.b64decode(blob,validate=True)
    raise ValueError('The tool returned no file')

def _result_type_problem(cap_kind,want,facts):
    """None when facts fit the capability's result kind and target extension, else a reason.

    Existing media checks are unchanged; verification reports are a separate additive kind accepted
    only from the built-in fake-verification fixture at an explicit .vjson target."""
    if cap_kind==worker_tools.VERIFY_KIND:
        if facts.get('type')!=worker_tools.VERIFY_TYPE or want!=worker_tools.VERIFY_EXT:
            return ('The synthetic verification fixture returns a verification-report; the target needs .'
                    +worker_tools.VERIFY_EXT)
        return None
    if facts.get('type')==worker_tools.VERIFY_TYPE:
        return 'Synthetic verification reports are only accepted from the built-in fake-verifier fixture'
    if want and want not in EXT:
        return 'The target extension is not allowed for the returned result type'
    if want and EXT[want]!=facts['type']:
        return f"The tool returned {facts['type']}, the target needs {EXT[want]}"
    return None


def _need_label(s,j):
    """User-facing noun for a staged job's result kind; existing media wording is unchanged."""
    kind=(capabilities.view(s)['enrolled'].get(j.get('capability')) or {}).get('kind')
    return 'Verification report' if kind==worker_tools.VERIFY_KIND else 'Media'


def finish(store,req,result):
    from . import auto
    staged=None
    if not isinstance(result,Exception):
        raw,facts=result
        staged=(store.put(raw),facts)
    current=view(store.read())['jobs'].get(req['asset'])
    if current and (current['owner']!=req['id'] or current['status']!='running'):
        # The runner released the project (release_runner clears the session) while this call was
        # in flight. A normal edit would be refused as a stale session and the result lost, so record
        # the evidence only, without the runner's authority. Nothing is staged or resumed.
        with store.edit({'asset_late_result':req['id']},acquire=True) as s:
            _late(s,req,staged,result)
        return
    with store.edit({'asset_result':req['id']},key=req['id']) as s:
        j=view(s)['jobs'][req['asset']]
        u=s['usage'][req['id']]
        if j['owner']!=req['id'] or j['status']!='running':
            _late(s,req,staged,result)
            return
        j['owner']=''
        u['ended']=time.time()
        if staged:
            h,facts=staged
            want=(j['target'].get('path') or '').rsplit('.',1)[-1].lower()
            cap_kind=(capabilities.view(s)['enrolled'].get(j.get('capability')) or {}).get('kind')
            problem=_result_type_problem(cap_kind,want,facts)
            if problem:
                result=ValueError(problem)
            else:
                key=uid()
                state(s)['items'][key]=dict(id=key,job=j['id'],hash=h,target=j['target'],decision='pending',
                                            created=time.time(),call=req['id'],**facts)
                j.update(status='review',reason='Waiting for the user')
                u.update(state='settled',verified=False,phase='Pending human review',output=facts['bytes'])
        if isinstance(result,Exception):
            u.update(state='error',failure=type(result).__name__,phase='Tool failed')
            reason=str(result)[:200] if getattr(result,'refusal',False) else type(result).__name__
            j.update(status='ready' if not j.get('request') and j['attempt']<auto.limits(s)['attempts'] else 'failed',reason=reason)
        if j['status']=='failed':
            close_need(s,j)


def _late(s,req,staged,result):
    """The call returned after reconcile marked it interrupted. Keep the evidence: the external call
    did complete. The operator decides in Media requests."""
    j=view(s)['jobs'][req['asset']]
    u=s['usage'].get(req['id'],{})
    if any(x['call']==req['id'] for x in j.get('late',[])):
        return
    late=dict(call=req['id'],at=time.time(),status_then=j['status'])
    if staged:
        late.update(hash=staged[0],type=staged[1]['type'],bytes=staged[1]['bytes'])
    else:
        late.update(failure=type(result).__name__)
    j.setdefault('late',[]).append(late)
    u.update(late=dict((k,v) for k,v in late.items() if k!='status_then'),
             phase='Returned after interruption'+(' · file stored' if staged else ' · '+late['failure']))


def reconcile(s):
    for j in view(s)['jobs'].values():
        if j['status']=='running':
            if j['owner'] in s['usage']:
                s['usage'][j['owner']]['state']='interrupted'
            # The call may already have run and charged. Never replay it silently: linked and
            # standalone jobs alike wait for an operator decision in Media requests (3.16.0).
            j.update(status='interrupted',owner='',reason='Interrupted · external effect unknown')
            close_need(s,j)


# ---------------------------------------------------------------- operator decision (Monitor > Reviews)

@resume.after('media review decision')
def decide(store,key,expected,choice,note=''):
    require(choice in ('approved','declined'),'Invalid decision')
    note=safe((note or '').strip())[:2000]
    with store.edit({'asset_decision':key,'choice':choice},'operator',acquire=True) as s:
        from . import notices
        item=view(s)['items'].get(key) or {}
        notices.add(s,'asset',f"Media result for {item.get('target')}: {choice}"+(f' · {note[:160]}' if note else ''))
        item=view(s)['items'].get(key)
        require(item and item['decision']=='pending' and item['hash']==expected,'Changed or already decided. Reload')
        j=view(s)['jobs'][item['job']]
        if choice=='approved':
            raw=store.get(item['hash'])
            if 'path' in item['target']:
                require(not conflict(item['target']['path'],{t['path'].casefold() for t in s['tasks'].values()}),
                        'A file assignment now owns this path')
                repo=s['binding']['repo']
                require(manifest(repo)==s['snapshot'],'External edit. Review the workspace first.')
                p=scoped(repo,item['target']['path'])
                p.parent.mkdir(parents=True,exist_ok=True)
                p=scoped(repo,item['target']['path'])
                require(source(repo,item['target']['path']) is None,'Path not allowed')
                with p.open('xb') as f:
                    f.write(raw)
                s['snapshot']=manifest(repo)
                s.pop('profile_report',None)
            else:
                sec=item['target']['section']
                version=design.current(s).get(sec)
                require(version,'That design section no longer exists')
                design.state(s).setdefault('attachments',{}).setdefault(sec,[]).append(
                    dict(hash=item['hash'],type=item['type'],width=item.get('width'),height=item.get('height'),
                         job=j['id'],section_version=version,approved=time.time()))
        j.update(status='done' if choice=='approved' else 'declined',reason=note or choice)
        close_need(s,j)
        item.update(decision=choice,note=note,ended=time.time())
        if item.get('call') in s['usage']:
            s['usage'][item['call']].update(verified=choice=='approved',phase='Human review · '+choice)


def summary(s,rows=None):
    v=view(s)
    results={i['job']:dict(type=i['type'],bytes=i['bytes'],decision=i['decision'])
             for i in v['items'].values()}
    return dict(jobs=[dict(id=k,state=j['status'],target=j['target'],assignment=j.get('assignment'),request=j.get('request'),
                           late_results=len(j.get('late',[])) or None,
                           replaceable=not replaceable(s,k) or None,replaced_by=j.get('replaced_by'),
                           requested_revision=j.get('requested_revision'),result=results.get(k),
                           estimated_cost=j.get('estimated_cost'),data_policy=j.get('data_policy'),
                           operation=j['operation'],reason=j.get('reason','')[:160])
                      for k,j in sorted(v['jobs'].items(),key=lambda kv:kv[1]['created'])][-24:],
                pending_reviews=[dict(id=k[:8],job=i['job'],type=i['type'],target=i['target']) for k,i in pending(s).items()],
                decisions=[dict(job=i['job'],decision=i['decision'],note=i.get('note',''))
                           for i in sorted(v['items'].values(),key=lambda i:i['created']) if i['decision']!='pending'][-8:],
                # Operator reconciliation is needed (Monitor > Design > Inventory > Outputs > Media requests).
                # The lead cannot act on these; tell the user rather than resubmitting.
                operator_attention=_attention(s,rows))


def _attention(s,rows=None):
    from . import media_requests
    return [dict(state=r['state'],request=(r['request'] or '')[:8] or None,job=r['job'],assignment=r['task'],path=r['path'])
            for r in (media_requests.rows(s) if rows is None else rows) if r['state'] in ('stranded','uncertain','late','failed','stale')][:12]
