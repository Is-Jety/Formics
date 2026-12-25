"""Staged decisions. Delegated code requires explicit project permission and a matching stage."""
from pathlib import Path
import difflib
import time
from . import profiles, resume
from .context import safe
from .workspace import digest, manifest, require, scoped
from .store import uid


def queue(s,t,reason,stage,call,checks,repair=None):
    key=uid()
    s.setdefault('reviews',{})[key]=dict(task=t['id'],path=t['path'],reason=reason,stage=stage,
        call=call,checks=checks,decision='pending',created=time.time(),repair=repair,
        parent=t['parent'],depth=t['depth'])
    if not repair:
        t.update(status='blocked',reason='Human review: '+reason)
    if call:
        s['usage'][call].update(verified=False,phase='Pending human review')
    return key


def pending(s):
    return {k:v for k,v in s.get('reviews',{}).items() if v['decision']=='pending'}


def waiting(s):
    """Who a stopped run waits for, in words that are true for the lead and the operator."""
    rows=pending(s).values()
    return 'Waiting for the lead to review' if rows and all(r.get('delegated') for r in rows) else 'Awaiting human review'


def checked_by(s,r):
    """The manager that checks this file right now, or ''. The lead leaves it alone meanwhile, or both do the same work."""
    call=s['usage'].get(r.get('review_call') or '')
    return call['task'] if call and call['state']=='reserved' and call.get('generation')==s.get('generation') and s.get('owner') else ''


def summary(s):
    return [dict(id=k,delegated=bool(r.get('delegated')) and not checked_by(s,r),**({'with_manager':m} if (m:=checked_by(s,r)) else {}),**({} if r.get('delegated') else {'advised':bool(r.get('advice'))}),**{p:r[p] for p in ('task','path','reason','parent','depth')})
            for k,r in pending(s).items()]


def revision(store,s,r):
    """For a revised file: the operator's previous feedback and a line diff against the draft it was
    given on. Deterministic and local. None for a first version or a compiler repair."""
    t=s['tasks'].get(r['task'],{})
    prior=t.get('prior_stage')
    if r.get('repair') or not prior or prior==r['stage']:
        return None
    old=store.get(prior).decode('utf8',errors='replace').splitlines()
    new=store.get(r['stage']).decode('utf8',errors='replace').splitlines()
    lines=list(difflib.unified_diff(old,new,'previous draft','this version',lineterm='',n=2))
    text='\n'.join(lines)
    if len(text)>40000:
        text=text[:40000]+'\n... (diff shortened)'
    return dict(note=t.get('operator_note',''),diff=text or '(no line changes)',
                added=sum(x.startswith('+') and not x.startswith('+++') for x in lines),
                removed=sum(x.startswith('-') and not x.startswith('---') for x in lines))


@resume.after('review decision')
def decide(store,key,expected,choice,note='',*,actor='operator'):
    from . import auto,repair
    from .claude_project import check_project
    require(choice in ('approved','changes','declined'),'Invalid decision')
    note=safe(note.strip())
    require(len(note)<=6000 and (note or choice!='changes'),'Supply 1–6000 characters of revision feedback')
    snap=store.read()
    repo=Path(snap['binding']['repo'])
    check_project(store,snap['id'],repo)
    r=pending(snap).get(key)
    require(r and r['stage']==expected,'Review changed or already resolved')
    raw=store.get(expected)
    t=snap['tasks'][r['task']]
    if choice=='approved':
        from . import ahead
        require(not ahead.missing(snap,t),ahead.missing(snap,t))
        text,_=auto.check_file(t['path'],raw)
        auto.accept(text,t['accept'])
        profiles.checks(snap,t,raw)
    with store.edit({'review':key,'decision':choice,'hash':expected},actor,acquire=True) as s:
        from . import notices
        r=s.get('reviews',{}).get(key) or {}
        if actor=='operator':          # notices tell the lead what the user decided
            notices.add(s,'review',f"File review {r.get('task',key[:8])}: {choice}"+(f' · {note[:160]}' if note else ''))
        require(pending(s).get(key)==r and s['tasks'][r['task']]==t and not s.get('recovery_review'),
                'Stale review or recovery in progress')
        t=s['tasks'][r['task']]
        require(t['path']==r['path'] and digest(raw)==expected,'Candidate changed')
        if actor!='operator':
            from . import review_policy,succession
            require(note and succession.epoch(s)==succession.epoch(snap),'Stale reviewer or empty rationale')
            if actor=='lead':
                succession.check(s,s['id'],'hads_review')
            review_policy.authorize(s,r,raw.decode(),actor)
            t['review_rounds']=t.get('review_rounds',0)+1
            if choice=='changes':
                t['fixes']=t.get('fixes',0)+1
        elif choice=='changes':
            t.update(human_only=True,fixes=0)          # the operator's own wish is new work
        from . import book
        fix=r['repair']
        manager=actor.startswith('manager:')         # its remarks are about this one version and never become rules
        if choice=='changes' and not fix and not manager:
            book.note(t,note,'user' if actor=='operator' else 'lead')
        elif choice=='approved' and manager:
            t['open_notes']=[n for n in t.get('open_notes',[]) if n['by']=='user']
        elif choice=='declined' and not fix:
            book.forget(t)
        if fix:
            require(not s['owner'] and s['mode']=='paused' and s['build']['auto']['run']['state']!='starting',
                    'Wait for compiler repair to pause')
            files=repair.sources(s,repo)
            require(digest({k:digest(v) for k,v in files.items()})==fix['base'],'Source changed')
            if choice=='approved':
                repair.install(s,repo,fix['req'],raw,r['checks'],fix['report'],expected,t['stage'],uid())
                s['build']['auto']['run'].update(state='done' if fix['report']['passed'] else 'stopped',
                    reason='Object compiled' if fix['report']['passed'] else 'Reviewed. Request repair to continue.')
            else:
                s['rust_gate'].setdefault('feedback',{})[t['id']]=note or 'Operator declined this repair.'
                s['rust_gate'].setdefault('declined',{})[t['id']]=expected
        else:
            require(t['status']=='blocked' and t['stage']==expected,'Stale task')
            if choice=='approved':
                require(manifest(repo)==s['snapshot'],'External edit. Review the workspace first.')
                auto.write(s,t,repo,raw)
            elif choice=='changes':
                # The operator asked for this revision: it gets a fresh model-attempt allowance.
                t.pop('last_draft',None)
                t.update(status='ready',revision_base=t['attempt'],operator_note=note,
                         reason='Changes requested',last_rejection=note,review=True,prior_stage=expected,stage=None)
            elif t.get('replace'):
                # Declined redo: the written file stays as it was and stays verified.
                t.update(status='verified',reason='Redo declined in review',stage=t.pop('replace'),
                         integration_test=t.pop('replace_test',None))
            else:
                t.update(status='cancelled',reason='Declined in review')
            auto.propagate(s)
        if r['call']:
            s['usage'][r['call']].update(verified=choice=='approved',phase=('Human review' if actor=='operator' else 'Delegated review')+' · '+choice)
        s['reviews'][key].update(decision=choice,note=note,reviewer=actor,ended=time.time())
        if not fix and not s['owner']:
            done=all(x['status']=='verified' for x in s['tasks'].values())
            s['build']['auto']['run'].update(state='done' if done else 'stopped',
                reason='Complete' if done else waiting(s) if pending(s) else 'Reviewed. Check status with lead.')
