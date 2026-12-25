"""Design track: a living, versioned project plan the lead develops with the operator before building.

The design is a set of sections (VISION, MECH-JUMP, ART-STYLE ...). Each approved change creates a new
version of the sections it touches; old versions stay readable by hash. The lead only proposes:
whole-section text or exact find/replace edits against a stated base version. Only the local
operator approves, asks for changes or declines, in Monitor > Design. No MCP tool can approve.

A baseline freezes one set of section versions. With the project's design gate on, hads_plan needs
an approved baseline that matches the current design, and build assignments cite the sections they
implement. Workers receive those sections at the baseline version. Later design changes are reported
as drift against the tasks that cited the changed sections. Nothing here calls a model or runs code."""
import difflib
import re
import time
from . import resume
from .context import hidden, safe
from .store import uid
from .workspace import digest, require

SECTION=re.compile(r'[A-Z][A-Z0-9-]{1,31}')
MAX_SECTIONS=400
MAX_TEXT=60000
MAX_TOTAL=4_000_000
MAX_CHANGES=32
LOCAL=re.compile(r'(?i)(?:(?<![a-z])[a-z]:[\\/]|[\\/]users[\\/]|\.\.[\\/])')

def string(n):
    return dict(type='string',minLength=1,maxLength=n)

CHANGE=dict(type='object',additionalProperties=False,required=['section','base'],properties=dict(
    section=dict(type='string',pattern=SECTION.pattern,description='Section ID, e.g. VISION or MECH-JUMP'),
    base=dict(type='integer',minimum=0,description='Current version of the section, 0 for a new section'),
    title=string(120),
    text=dict(type='string',maxLength=MAX_TEXT,description='Complete new text (use for new or rewritten sections)'),
    edits=dict(type='array',maxItems=40,items=dict(type='object',additionalProperties=False,required=['find','replace'],
        properties=dict(find=string(4000),replace=dict(type='string',maxLength=MAX_TEXT))),
        description='Exact find/replace edits; each find must occur once. Cheaper than resending the section.'),
    remove=dict(type='boolean',description='Retire this section')))
PROPOSE=dict(summary=string(2000),changes=dict(type='array',minItems=1,maxItems=MAX_CHANGES,items=CHANGE))


# ---------------------------------------------------------------- state

def state(s):
    return s.setdefault('design',dict(sections={},proposals={},baselines={}))

def view(s):
    return s.get('design') or dict(sections={},proposals={},baselines={})

def current(s):
    """{section: version} for every live (not retired) section."""
    return {k:x['versions'][-1]['version'] for k,x in view(s)['sections'].items() if not x.get('retired')}

def text(store,s,key,version=None):
    x=view(s)['sections'][key]
    row=x['versions'][-1] if version is None else next(v for v in x['versions'] if v['version']==version)
    return store.get(row['hash']).decode('utf8')

def pending(s):
    return {k:p for k,p in view(s)['proposals'].items() if p['decision']=='pending'}

def pending_baselines(s):
    return {k:b for k,b in view(s)['baselines'].items() if b['decision']=='pending'}

def approved_baseline(s):
    done=[b for b in view(s)['baselines'].values() if b['decision']=='approved']
    return max(done,key=lambda b:b['ended'],default=None)

def attachments(s):
    """{section: [image hashes]} for approved concept art on live sections."""
    live=current(s)
    return {k:[a['hash'] for a in v] for k,v in sorted(view(s).get('attachments',{}).items()) if k in live and v}

def matches(s,b):
    return bool(b and b['sections']==current(s) and b.get('attachments',{})==attachments(s))

def baseline_ready(s):
    """An approved baseline equal to the current design (sections and attachments) with nothing pending."""
    b=approved_baseline(s)
    return matches(s,b) and not pending(s)

def gate(s):
    from .profiles import current as profile
    return bool(profile(s).get('design_gate'))


# ---------------------------------------------------------------- lead tools

def read(store,s,args):
    """Index without arguments; numbered lines for one section. Token-light by default."""
    require(isinstance(args,dict) and set(args)<={'section','version'},'Use {}, {"section":"ID"} or {"report":"job id"}')
    d=view(s)
    if 'section' not in args:
        return dict(design=summary(s),sections=[dict(id=k,title=x['versions'][-1]['title'],
            version=x['versions'][-1]['version'],lines=(x['versions'][-1]['lines'] if 'lines' in x['versions'][-1]
                                                       else len(text(store,s,k).splitlines())),
            retired=bool(x.get('retired'))) for k,x in sorted(d['sections'].items())])
    key=args['section']
    require(isinstance(key,str) and key in d['sections'],'Unknown section')
    version=args.get('version')
    require(version is None or (type(version) is int and any(v['version']==version for v in d['sections'][key]['versions'])),
            'Unknown version')
    body=text(store,s,key,version)
    row=d['sections'][key]['versions'][-1] if version is None else next(v for v in d['sections'][key]['versions'] if v['version']==version)
    art=[dict(type=a['type'],width=a.get('width'),height=a.get('height'),**{k:a[k] for k in ('job','title','look') if a.get(k)})
         for a in d.get('attachments',{}).get(key,[])]
    return dict(section=key,title=row['title'],version=row['version'],retired=bool(d['sections'][key].get('retired')),
                concept_art=art,
                text='\n'.join(f'{n:4} {line}' for n,line in enumerate(body.splitlines(),1)))

def check_text(value,field):
    require(isinstance(value,str) and len(value)<=MAX_TEXT,field+' must be text up to '+str(MAX_TEXT)+' characters')
    safe(value)
    no_path(value,'Omit local file system paths from '+field)
    return value

def found(value):
    """(words that quote the path in a text, the path itself), or two empty texts when it could be a credential."""
    m=LOCAL.search(value)
    word=re.search(r'[^\s"\'<>()]*$',value[max(0,m.start()-200):m.start()])[0]+re.match(r'[^\s"\'<>()]*',value[m.start():m.start()+200])[0]
    word=''.join(c for c in word if c.isprintable())
    if hidden(word):
        return '',''
    word=word if len(word)<=60 else word[:60]+'...'
    return f': found "{word}"',word

def no_path(value,why):
    """Refuse a local path and quote it. The sender wrote it, so bridge.explain may show exactly this part."""
    if LOCAL.search(value):
        words,path=found(value)
        error=ValueError(why+words)
        error.refusal,error.quote=True,path
        raise error

def propose(store,s,args,*,lead=False):
    require(isinstance(args,dict) and set(args)==set(PROPOSE),'Supply summary and changes')
    summary_text=check_text(args['summary'],'summary').strip()
    require(summary_text,'Supply a summary')
    changes=args['changes']
    require(isinstance(changes,list) and 1<=len(changes)<=MAX_CHANGES,f'Supply 1-{MAX_CHANGES} changes')
    d=view(s)
    seen=set()
    out=[]
    for i,c in enumerate(changes):
        where=f'changes[{i}]'
        require(isinstance(c,dict),where+': use an object with section and base')
        require({'section','base'}<=set(c),where+': '+' and '.join(sorted({'section','base'}-set(c)))+' is missing. base is the current version of the section, 0 for a new one')
        require(set(c)<=set(CHANGE['properties']),where+': unknown '+', '.join(sorted(map(str,set(c)-set(CHANGE['properties']))))[:120])
        key=c['section']
        require(isinstance(key,str) and SECTION.fullmatch(key),where+': section IDs use A-Z, 0-9 and -')
        require(key not in seen,where+': one change per section')
        seen.add(key)
        modes=[m for m in ('text','edits','remove') if m in c]
        require(len(modes)==1 and (c.get('remove') is not False),where+': give exactly one of text, edits or remove')
        x=d['sections'].get(key)
        live=x and not x.get('retired')
        version=x['versions'][-1]['version'] if x else 0
        require(type(c['base']) is int and c['base']==(version if live else 0) or (x and x.get('retired') and c['base']==version),
                f'{where}: {key} is at version {version}{" (retired)" if x and x.get("retired") else ""}. Read it and propose again')
        old=text(store,s,key) if x else ''
        title=c.get('title') or (x['versions'][-1]['title'] if x else key.replace('-',' ').title())
        check_text(title,where+'.title')
        if 'remove' in c:
            require(live,where+': only a live section can be retired')
            new=None
        elif 'text' in c:
            new=check_text(c['text'],where+'.text')
            require(new.strip(),where+': text is empty. Use remove to retire a section')
        else:
            require(live,where+': edits need an existing section. Use text for a new one')
            edits=c['edits']
            require(isinstance(edits,list) and 1<=len(edits)<=40,where+': supply 1-40 edits')
            new=old
            for n,e in enumerate(edits):
                require(isinstance(e,dict) and set(e)=={'find','replace'} and isinstance(e['find'],str)
                        and isinstance(e['replace'],str) and e['find'],f'{where}.edits[{n}]: use find and replace')
                count=new.count(e['find'])
                require(count==1,f'{where}.edits[{n}]: find text occurs {count} times. It must occur exactly once')
                new=new.replace(e['find'],check_text(e['replace'],f'{where}.edits[{n}].replace'))
            require(len(new)<=MAX_TEXT,where+': section too long')
        require(new is None or new!=old or title!=(x['versions'][-1]['title'] if x else None),where+': no change')
        out.append(dict(section=key,base=c['base'],title=title,old=x['versions'][-1]['hash'] if x else None,
                        new=store.put(new.encode()) if new is not None else None,
                        added=None,removed=None))
    live_after={k for k in current(s)}|{c['section'] for c in out if c['new']}
    live_after-={c['section'] for c in out if not c['new']}
    require(len(live_after)<=MAX_SECTIONS,f'At most {MAX_SECTIONS} sections')
    key=uid()
    for c in out:
        a,b=(store.get(c['old']).decode().splitlines() if c['old'] else []),(store.get(c['new']).decode().splitlines() if c['new'] else [])
        lines=list(difflib.unified_diff(a,b,lineterm='',n=0))
        c['lines']=len(b)
        c['added']=sum(x.startswith('+') and not x.startswith('+++') for x in lines)
        c['removed']=sum(x.startswith('-') and not x.startswith('---') for x in lines)
    with store.edit({'design_proposal':key,'sections':sorted(seen)},'lead' if lead else 'operator',acquire=True) as now:
        require(view(now)['sections']==d['sections'],'The design changed. Read it and propose again')
        from . import profiles,succession
        if lead:
            require(succession.epoch(now)==succession.epoch(s),'Lead changed')
        item=state(now)['proposals'][key]=dict(id=key,summary=summary_text,changes=out,decision='pending',created=time.time())
        if lead and profiles.current(now)['lead_design'] and profiles.current(s)['lead_design']:
            _apply(state(now),item,key)
            item.update(decision='approved',ended=time.time(),approved_by='lead',
                        lead_epoch=succession.epoch(now),note='Automatic lead approval')
    return key

def propose_baseline(store,s,args):
    require(isinstance(args,dict) and set(args)=={'summary'},'Supply summary')
    note=check_text(args['summary'],'summary').strip()
    require(note,'Supply a summary')
    sections=current(s)
    require(sections,'Write and approve design sections first')
    require(not pending(s),'Resolve pending design proposals first')
    require(not pending_baselines(s),'A baseline is already waiting for the operator')
    b=approved_baseline(s)
    require(not (b and b['sections']==sections and b.get('attachments',{})==attachments(s)),'The current design is already the approved baseline')
    key=uid()
    with store.edit({'design_baseline':key},'operator',acquire=True) as now:
        require(current(now)==sections and not pending(now) and not pending_baselines(now),
                'The design changed. Check status and propose again')
        n=len(view(now)['baselines'])+1
        state(now)['baselines'][key]=dict(id=key,number=n,summary=note,sections=sections,digest=digest(sections),
                                          attachments=attachments(now),
                                          decision='pending',created=time.time())
    return key


# ---------------------------------------------------------------- operator decisions

def diff(store,p):
    """Readable unified diff of a proposal for the operator."""
    out=[]
    for c in p['changes']:
        a=store.get(c['old']).decode().splitlines() if c['old'] else []
        b=store.get(c['new']).decode().splitlines() if c['new'] else []
        head=f"=== {c['section']} · {c['title']} · " + ('new section' if not c['old'] else
             'retire section' if not c['new'] else f"version {c['base']} → {c['base']+1}")
        out.append(head)
        out.extend(difflib.unified_diff(a,b,f"{c['section']}@{c['base']}",f"{c['section']}@{c['base']+1}",lineterm='',n=2))
        out.append('')
    return '\n'.join(out)

def describe_baseline(store,s,b):
    lines=[f"Baseline {b['number']} · {len(b['sections'])} sections","Lead's summary: "+b['summary'],'']
    for k,v in sorted(b['sections'].items()):
        x=view(s)['sections'][k]
        row=next(r for r in x['versions'] if r['version']==v)
        lines.append(f'=== {k}@{v} · {row["title"]}')
        lines.append(store.get(row['hash']).decode())
        lines.append('')
    return '\n'.join(lines)

@resume.after('design decision')
def decide(store,key,expected,choice,note=''):
    """Operator only (Monitor > Design). expected is the proposal or baseline digest shown."""
    require(choice in ('approved','changes','declined'),'Invalid decision')
    note=safe((note or '').strip())
    require(len(note)<=2000 and (note or choice!='changes'),'Supply 1-2000 characters of feedback for the lead')
    with store.edit({'design_decision':key,'choice':choice},'operator',acquire=True) as s:
        from . import notices
        notices.add(s,'design',f"Design decision {key[:8]}: {choice}"+(f' · {note[:160]}' if note else ''))
        d=state(s)
        item=d['proposals'].get(key) or d['baselines'].get(key)
        require(item and item['decision']=='pending' and digest(item)==expected,'Changed or already decided. Reload')
        if key in d['proposals'] and choice=='approved':
            _apply(d,item,key)
        if key in d['baselines'] and choice=='approved':
            require(item['sections']==current(s) and item.get('attachments',{})==attachments(s) and not pending(s),
                    'The design changed after this baseline. Ask the lead for a new one')
        item.update(decision=choice,note=note,ended=time.time())


# ---------------------------------------------------------------- build integration

def check_refs(s,items):
    """Problems with assignment refs against the approved baseline, or None."""
    b=approved_baseline(s)
    sections=b['sections'] if b else current(s)
    for i,x in enumerate(items):
        refs=x.get('refs',[])
        if not (isinstance(refs,list) and len(refs)<=16 and len(set(refs))==len(refs)
                and all(isinstance(r,str) and r in sections for r in refs)):
            return f'assignments[{i}].refs',('Cite distinct section IDs from the approved baseline: '+
                                            ', '.join(sorted(sections)))[:600]
    return None

def context(store,s,t,budget):
    """Cited design sections at the versions frozen in the plan, within a character budget."""
    refs=t.get('refs') or {}
    lines=[]
    for i,(k,v) in enumerate(sorted(refs.items())):
        try:
            body=text(store,s,k,v)
        except (KeyError,StopIteration,ValueError):
            body='(unavailable)'
        share=budget//(len(refs)-i)
        if len(body)>share:
            body=body[:max(0,share-14)]+'\n... (excerpt)'
        budget-=len(body)
        lines.append(f'=== {k}@{v} ===\n{body}')
    from . import looks
    return lines+looks.references(store,s,refs)

def drift(s):
    """Tasks whose cited sections changed after the plan's baseline."""
    now=current(s)
    out=[]
    for k,t in s['tasks'].items():
        changed=sorted(r for r,v in (t.get('refs') or {}).items() if now.get(r)!=v)
        if changed:
            out.append(dict(task=k,path=t['path'],sections=changed,state=t['status']))
    return out

def summary(s):
    d=view(s)
    b=approved_baseline(s)
    recent=sorted([dict(kind='proposal',id=k[:8],summary=p['summary'][:200],decision=p['decision'],note=p.get('note',''),
                        ended=p.get('ended',0)) for k,p in d['proposals'].items() if p['decision']!='pending']+
                  [dict(kind='baseline',id=k[:8],summary=x['summary'][:200],decision=x['decision'],note=x.get('note',''),
                        ended=x.get('ended',0)) for k,x in d['baselines'].items() if x['decision']!='pending'],
                  key=lambda r:r['ended'])[-8:]
    for r in recent:
        r.pop('ended')
    return dict(gate=gate(s),sections=len(current(s)),version=digest(current(s))[:12],
                pending_proposals=[dict(id=k[:8],summary=p['summary'][:200],sections=[c['section'] for c in p['changes']])
                                   for k,p in pending(s).items()],
                pending_baseline=bool(pending_baselines(s)),
                baseline=dict(number=b['number'],matches_current=matches(s,b)) if b else None,
                ready_to_plan=bool(current(s)) and (baseline_ready(s) or not gate(s)),
                plan_baseline=(s.get('build') or {}).get('baseline'),
                recent_decisions=recent,drift=drift(s) if s.get('tasks') else [])


def _apply(d,item,key):
    for c in item['changes']:
        x=d['sections'].get(c['section'])
        version=x['versions'][-1]['version'] if x else 0
        require(version==c['base'],f"{c['section']} changed since this proposal. Decline it and ask the lead to propose again")
    for c in item['changes']:
        x=d['sections'].setdefault(c['section'],dict(versions=[]))
        if c['new']:
            x['versions'].append(dict(version=c['base']+1,hash=c['new'],title=c['title'],proposal=key,approved=time.time()))
            if 'lines' in c:
                x['versions'][-1]['lines']=c['lines']
            x.pop('retired',None)
        else:
            x['retired']=True
