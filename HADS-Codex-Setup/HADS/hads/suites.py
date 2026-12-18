"""Operator-owned, versioned acceptance rules. A project cannot install its own tests."""
import re
from .workspace import digest, encode, require, scoped
from .context import safe
from .contracts import contract
from .verification import test_source


def register(store, rules):
    require(isinstance(rules,list) and 1<=len(rules)<=32,'Expected 1 to 32 checks')
    require(len(encode(rules))<=65536,'Suite too large')
    safe(encode(rules))
    with store.edit({'suite':digest(rules)},'operator') as s:
        require(s['mode']=='paused' and not s.get('recovery_review'),'Pause and review recovery first')
        require(all(t['status'] in ('verified','failed','cancelled') for t in s['tasks'].values()),
                'Resolve pending assignments before changing the suite')
        names=set()
        for r in rules:
            require(isinstance(r,dict) and set(r)=={'name','path','accept'} and
                    re.fullmatch(r'[\w -]{1,60}',r['name']) and r['name'] not in names,'Invalid test name or fields')
            names.add(r['name'])
            scoped(s['binding']['repo'],r['path'])
            contract(r['accept'])
        s['suite']={'hash':digest(rules),'rules':rules,'version':s.get('suite',{}).get('version',0)+1}
        s.pop('suite_run',None)


def evaluate(s, overlay=None, full=False, root=None):
    """Overlay unintegrated bytes without modifying the main checkout."""
    suite=s.get('suite')
    if not suite:
        return None
    root=root or s['binding']['repo']
    require(digest(suite['rules'])==suite['hash'],'Project suite changed')
    overlay=overlay or {}
    rows=[]
    for rule in suite['rules']:
        path=rule['path']
        if not full and path not in overlay:
            continue
        try:
            if path in overlay:
                raw=overlay[path]
            else:
                p=scoped(root,path)
                require(p.is_file() and p.stat().st_size<=65536,'Missing or large file')
                raw=p.read_bytes()
            result=test_source(raw,rule['accept'])
            rows.append(dict(name=rule['name'],path=path,ok=True,**result))
        except (ValueError,OSError,UnicodeError):
            rows.append(dict(name=rule['name'],path=path,ok=False))
    return dict(hash=suite['hash'],revision=digest(s['snapshot']),checks=rows,
                ok=bool(rows) and all(r['ok'] for r in rows),full=full)


def gate(s,path,raw):
    proof=evaluate(s,{path:raw})
    if proof is not None:
        require(proof['ok'],'No matching project check or project test failed')
    return proof


def run_suite(store):
    from .workspace import manifest
    snapshot=store.read()
    require(snapshot.get('suite'),'No project suite configured')
    require(snapshot['snapshot']==manifest(snapshot['binding']['repo']),'Workspace drift')
    report=evaluate(snapshot,full=True)
    with store.edit({'test_suite':report['hash'],'passed':report['ok']},'operator') as s:
        require(s['suite']==snapshot['suite'] and s['snapshot']==snapshot['snapshot']==manifest(s['binding']['repo']),
                'Workspace or suite changed during checks')
        s['suite_run']=report
    return report
