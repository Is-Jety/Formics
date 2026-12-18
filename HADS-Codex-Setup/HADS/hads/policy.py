from .workspace import require

MODELS=[
 dict(name='routine',local=True,tools={'propose','decide'},quality=1,context=8192,price=1),
 dict(name='reasoning',local=True,tools={'propose','decide'},quality=2,context=32768,price=4)]

def route(s,t,size,models=MODELS):
    if t['role']=='join' or t.get('deterministic'):
        return 'rules',0,'objective check'
    choices=[]
    for m in models:
        if m['name'] not in t.get('models',['routine','reasoning']):
            continue
        tool='decide' if t.get('choices') else 'propose'
        if not m['local'] or tool not in m['tools'] or m['quality']<t['quality']:
            continue
        reserve=size+t['output']+256
        if t['role']=='CEO' and reserve>=m['context']*.75:
            continue
        if reserve>m['context'] or reserve>min(t['budget'],s['remaining']):
            continue
        history=[u for u in s['usage'].values() if u['model']==m['name'] and u['role']==t['role']]
        # One prior successful attempt avoids treating a cold model as free.
        rate=(reserve+sum(u['input']+u['output'] for u in history))/(1+sum(u['verified'] for u in history))
        choices.append((rate*m['price'],m['name'],reserve))
    require(choices,'Budget, privacy, quality or context limit')
    score,model,reserve=min(choices)
    return model,reserve,f'lowest eligible estimated retry-adjusted score {score:.2f}'

def pressure(used,incoming,capacity):
    ratio=(used+incoming)/capacity
    return 'rotate' if ratio>=.75 else 'offload' if ratio>=.6 else 'normal'

def report(s):
    """Reserved or interrupted calls remain charged at their upper bound."""
    totals={}
    for u in s['usage'].values():
        key=u['role']+'/'+u['model']
        row=totals.setdefault(key,dict(calls=0,input=0,cached=0,output=0,unsettled=0,
                                       retries=0,verified=0,errors=0,cost=0))
        row['calls']+=1
        row['retries']+=int(u['retries']>0)
        row['verified']+=int(u['verified'])
        row['cost']+=u['cost']
        if u['state']=='settled':
            for field in ('input','cached','output'):
                row[field]+=u[field]
        else:
            row['unsettled']+=u['reserved']
            row['errors']+=int(u['state']!='reserved')
    return dict(by_role_model=totals,remaining=s['remaining'],units='Worker reported tokens and held units' if s.get('pilot') else 'offline estimates',
                charged=sum(r['input']+r['output']+r['unsettled'] for r in totals.values()))
