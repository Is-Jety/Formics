import re
from .workspace import digest,require

def safe(text):
    require(isinstance(text,str) and not re.search(
        r'(?i)(?:private key-----|sk-[a-z0-9_-]{16,}|ghp_\w+|(?:password|token|secret|api[_-]?key)\s*[:=]\s*\S+|Bearer\s+\S+)',text),
        'Remove possible credentials')
    return text

def record(store,key,text,scope='global',deps=(),kind='requirement'):
    require(safe(key) and safe(scope) and safe(kind) and isinstance(deps,(tuple,list))
            and all(safe(d) for d in deps) and key not in deps,'Invalid knowledge metadata')
    raw=safe(text).encode()
    h=store.put(raw)
    with store.edit({'source':h,'key':key},'operator') as s:
        previous=[x for x in s['knowledge'] if x['key']==key]
        require(all(x['scope']==scope for x in previous),'Cannot change record scope')
        available={x['key'] for x in s['knowledge'] if x['verified'] and x['scope'] in ('global',scope)}
        require(set(deps)<=available,'Unknown or unauthorized dependency')
        stale={key}
        while True:
            more={x['key'] for x in s['knowledge'] if stale.intersection(x['deps'])}
            if more<=stale:
                break
            stale.update(more)
        require(not stale.intersection(deps),'Circular knowledge dependency')
        for x in s['knowledge']:
            if x['key'] in stale:
                x['verified']=False
        version=len(previous)+1
        s['knowledge'].append(dict(key=key,id=f'{key}@{version}',version=version,kind=kind,scope=scope,
            source=h,verified=True,deps=list(deps),revision=s['snapshot']['head'],
            supersedes=previous[-1]['id'] if previous else None,
            sections=[(i,store.put(text[i:i+400].encode())) for i in range(0,len(text),400)]))

def retrieve(store,s,task,query,limit):
    words=set(re.findall(r'\w+',query.lower()))
    candidates=[]
    for x in s['knowledge']:
        if not x['verified'] or x['scope'] not in ('global',task) or x['revision']!=s['snapshot']['head']:
            continue
        for offset,h in x['sections']:
            snippet=store.get(h).decode()
            score=100*(x['id'] in query or x['key'] in query)+10*len(words.intersection(d.lower() for d in x['deps']))
            score+=len(words.intersection(re.findall(r'\w+',snippet.lower())))
            if score:
                candidates.append((score,h,f"{x['id']} {x['source']}+{offset} {snippet}"))
    seen=set()
    results=[]
    for _,h,line in sorted(candidates,reverse=True):
        size=len(line.encode())+1
        if h not in seen and size<=limit:
            results.append(line)
            seen.add(h)
            limit-=size
    return results
