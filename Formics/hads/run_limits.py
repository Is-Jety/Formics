"""Validated project controls shared by the monitor, lead and worker admission."""
from .workspace import require,digest
from . import notices

DEFAULT_LIMITS=dict(auto_requests=True,auto_writes=True,spend_cap=5.0,concurrency=8,depth=3,
                    max_files=500,max_children=8,attempts=2,manager_questions=False,auto_resume=False,
                    memory_requests=False,review_memory_gaps=True)
RANGES=dict(spend_cap=(0.0,1000.0),concurrency=(1,16),depth=(1,3),max_files=(1,10000),max_children=(1,16),attempts=(1,10))
LABELS=dict(auto_requests='Auto-accept worker requests',auto_writes='Auto-write checked files',
            spend_cap='Project spend cap (USD)',concurrency='Active worker slots',
            depth='Levels below lead',max_files='Files including helpers',
            max_children='Children per split',attempts='Attempts per file',
            manager_questions='Managers answer technical questions',
            auto_resume='Resume the run after my decisions',
            memory_requests='Workers may request omitted memory (extra calls)',
            review_memory_gaps='Review files written without a requirement')
def limits(s):
    saved=dict(s['build']['auto']['limits'])
    if 'max_agents' in saved:
        saved.setdefault('max_files',saved.pop('max_agents'))
    return dict(DEFAULT_LIMITS,**saved)

def check_limits(values):
    out={}
    for k,v in values.items():
        require(k in DEFAULT_LIMITS,'Unknown limit '+k)
        if isinstance(DEFAULT_LIMITS[k],bool):
            require(type(v) is bool,k+' must be true or false')
        else:
            lo,hi=RANGES[k]
            kind=float if isinstance(DEFAULT_LIMITS[k],float) else int
            require(type(v) in (int,float) and not isinstance(v,bool) and lo<=v<=hi,f'{k} must be {lo}-{hi}')
            if kind is int:
                require(float(v).is_integer(),k+' must be a whole number')
            v=kind(v)
        out[k]=v
    return out

def words(values):
    """Settings in plain words, for the lead and for records."""
    from .guide import NAMES
    return ', '.join(f"{LABELS.get(k) or NAMES.get(k,k)}: {('on' if v else 'off') if type(v) is bool else v}" for k,v in sorted(values.items()))


def set_limits(store,values):
    """Operator-only change from the local settings window. Takes effect before the next request."""
    clean=check_limits(values)
    with store.edit({'limits':clean},'operator',acquire=True) as s:
        notices.add(s,'settings','Project limits changed: '+words(clean))
        require(s.get('build',{}).get('auto') is not None,'Not an autonomous project')
        resize(s,dict(limits(s),**clean))
    return limits(store.read())


def resize(s,new):
    old=limits(s)
    if old['lead_reviews'] and not new['lead_reviews']:
        for r in s.get('reviews',{}).values():
            if r.get('delegated') and r['decision']=='pending':
                r.update(delegated=False,reason='Delegation withdrawn')
                s['tasks'][r['task']]['reason']='Human review: delegation withdrawn'
    from .adopt import written
    require(new['max_files']>=written(s),'File budget smaller than saved plan')
    require(new['depth']>=max((t['depth'] for t in s['tasks'].values()),default=1),'Existing hierarchy is deeper')
    # No separate token allowance. Spend cap and the
    # request cap (files x (attempts + 1)) bound autonomous work. Per-request token limits still apply.
    s['build']['auto']['limits']=new



EXTRA = {
    'request_ceiling': (0,0,100000,'Request ceiling (0 = derived)'),
    'go_input': (0,0,1000000,'Go estimated input tokens (0 = model)'),
    'go_output': (131072,4096,384000,'Go output tokens per request'),
    'go_timeout': (1800,30,7200,'Go total runtime · seconds'),
    'go_first': (150,10,1800,'First response · seconds'),
    'go_idle': (120,10,1800,'Stream silence · seconds'),
    'lead_limits': (False,None,None,'Lead can lower numerical limits'),
    'lead_reviews': (False,None,None,'Delegate routine code review'),
    'redo_reviews': (False,None,None,'Include code replacements'),
    'manager_reviews': (False,None,None,'Use metered managers for helpers'),
    'lead_plan': (False,None,None,'Lead can change the plan'),
    'lead_looks': (False,None,None,'Lead can choose design pictures'),
    'pictures': (False,None,None,'Take pictures of code'),
    'go_ahead': (True,None,None,'Files go on during a lead review'),
}
for key,(default,lo,hi,title) in EXTRA.items():
    DEFAULT_LIMITS[key]=default
    LABELS[key]=title
    if lo is not None:
        RANGES[key]=(lo,hi)


def controls(s):
    return s.get('build',{}).get('auto',{}).get('limits',{})


def timers(s):
    values=controls(s)
    total=values.get('go_timeout',1800)
    return dict(timeout=total,first=min(total,values.get('go_first',150)),idle=min(total,values.get('go_idle',120)))


def cap(s, values, extra_jobs):
    derived=values['max_files']*(values['attempts']+1)+extra_jobs*values['attempts']
    return min(derived,values.get('request_ceiling') or derived)


def schema():
    return dict(changes=dict(type='object',additionalProperties=False,properties={
        k:dict(type='number' if k=='spend_cap' else 'integer',minimum=lo,maximum=hi)
        for k,(lo,hi) in RANGES.items()}),apply=dict(type='boolean'),revision=dict(type='string'))


def lead(store,s,args):
    from . import consent,succession
    require(set(args)<=set(schema()) and type(args.get('apply',False)) is bool,'Invalid settings request')
    before=limits(s)
    values=args.get('changes',{})
    require(isinstance(values,dict) and set(values)<=set(RANGES),'Only numeric project limits may be requested')
    changes=check_limits(values)
    after=before|changes
    revision=digest([s['id'],before,changes])
    delegated=before['lead_limits'] and all(0 < v <= before[k] for k,v in changes.items())
    result=dict(current=before,proposed=changes,revision=revision,requires_confirmation=not delegated,
                effective_timers=timers(s),applied=False)
    if not args.get('apply'):
        return result
    require(changes and args.get('revision')==revision,'Preview these settings again before applying')
    if not delegated:
        lines=[f'{LABELS[k]}: {before[k]} → {v}' for k,v in changes.items()]
        if not consent.review('Change project limits · '+s['name'],'Applies to future calls in this project.',
                              '\n'.join(lines),'Apply changes'):
            return result
    with store.edit({'limits':changes},'lead',acquire=True) as now:
        require(succession.epoch(now)==succession.epoch(s) and limits(now)==before and not now.get('recovery_review'),'Settings changed or recovery pending')
        resize(now,after)
        notices.add(now,'settings','Lead changed project limits: '+str(changes)[:220])
        result.update(current=after,effective_timers=timers(now),applied=True)
    return result
