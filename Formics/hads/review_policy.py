"""Opt-in code review. Client approvals, explicit gates and media stay operator-owned."""
from pathlib import Path
import time
from . import ahead, book, codegraph, profiles
from .run_limits import limits
from .workspace import require

CODE={'.gd','.py','.js','.ts','.cpp','.c','.h','.hpp','.rs','.cs','.java','.lua','.go','.json','.toml'}
# Pages, styles and documents. The operator sees these first unless "Show me visual work" is off.
PAGES={'.html','.htm','.css','.scss','.sass','.less','.jsx','.tsx','.vue','.svelte','.mjs','.cjs','.kt','.swift','.php','.rb',
       '.gdshader','.md','.txt','.csv','.yaml','.yml','.xml'}


TRIES=4     # times the lead may send one file back for the same work. With the first version that is five tries.


def auto(s):
    """The operator lets the lead approve new files and new versions: then the lead keeps deciding, and only
    the number of tries for the same work is limited."""
    cfg=limits(s)
    return cfg['lead_reviews'] and cfg['redo_reviews']


def stuck(t):
    """Why the lead may not have the same thing tried again, or ''."""
    n=t.get('fixes',0)
    return '' if n<TRIES else (f"{t['path']} was already sent back {n} times for the same work, so do not send it back again. "
        'Accept it if it is good enough, or change the approach: a smaller file, other files, or a new brief. ')


def look_again(s):
    """Finished files that took several tries: worth a look by the operator, but nothing waits for it."""
    return [t for t in s['tasks'].values() if t['status']=='verified' and t.get('fixes',0)>=2]


def why_user(s,t):
    """Why a file comes to the operator although the lead reviews code here, in plain words, or ''."""
    if not limits(s)['lead_reviews'] or auto(s):
        return ''
    if t.get('human_only'):
        return 'You decided on this file before, so its new versions come to you'
    if t.get('review_rounds',0)>=2:
        return 'The lead has already decided on this file twice'
    return ''


def eligible(s,t,text):
    cfg=limits(s)
    free=auto(s)
    if (not cfg['lead_reviews'] or t.get('engine')!='opencode-go' or
        Path(t['path']).suffix.lower() not in (CODE if profiles.current(s)['visual'] else CODE|PAGES) or (t.get('memory') or {}).get('omitted_total') or
        not free and (t.get('human_only') or t.get('review_rounds',0)>=2)):
        return False
    if t.get('replace') and not cfg['redo_reviews']:
        return False
    if t.get('review') and not (t.get('replace') or t.get('review_rounds') or free and t.get('prior_stage')):
        return False
    return profiles.review_reason(s,dict(t,review=False),text) in ('','Manual file approval')


def manager(s,t):
    parent=s['tasks'].get(t.get('parent'))
    if (limits(s)['manager_reviews'] and not stuck(t) and parent and not parent.get('retired') and
        parent['id']!=t['id'] and parent.get('role')=='manager' and
        parent.get('engine')=='opencode-go' and t['id'] in parent.get('children',[])):
        return parent


def authorize(s,r,text,actor):
    t=s['tasks'][r['task']]
    require(r.get('delegated') and not r.get('repair') and eligible(s,t,text),'Operator review required')
    if actor!='lead':
        owner=manager(s,t)
        require(owner and actor=='manager:'+owner['id'],'Reviewer is no longer authorized')


SUGGEST=dict(approved='Approve it',changes='Ask for changes',declined='Decline it')


def advise(store,s,args):
    """The lead tells the user in plain words what a waiting file does and what it would do. The user still decides."""
    from . import reviews,succession
    from .design import check_text
    require(set(args)=={'id','stage','advice','suggest'} and args['suggest'] in SUGGEST,'Advice needs id, stage, advice and suggest')
    require(isinstance(args['advice'],str) and 0<len(args['advice'].strip())<=600,'Use 1 to 600 characters of plain words')
    check_text(args['advice'],'advice')
    with store.edit({'advice':args['id']},'lead',acquire=True) as now:
        require(succession.epoch(now)==succession.epoch(s),'Lead changed')
        r=reviews.pending(now).get(args['id'])
        require(r and r['stage']==args['stage'],'That review changed or was decided. Read it again')
        require(not r.get('delegated'),'This review is yours: decide it')
        r['advice']=dict(text=args['advice'].strip(),suggest=args['suggest'],at=time.time())
    return dict(id=args['id'],advice='saved',note='The user sees it above the decision.')


# Notes of the lead are work orders. What has to stay true for ever is said with keep. Wishes of the user are always kept.


def _drop_orders(store,s,r):
    """An approval without keep: repair notes of the lead do not become rules for ever. True when there was one."""
    from . import succession
    long=lambda n: n['by']!='user'
    if not any(long(n) for n in s['tasks'][r['task']].get('open_notes',[])):
        return False
    with store.edit({'review_keep':r['task']},'lead',acquire=True) as now:
        require(succession.epoch(now)==succession.epoch(s),'Lead changed')
        t=now['tasks'][r['task']]
        t['open_notes']=[n for n in t.get('open_notes',[]) if not long(n)]
    return True


def _keep(store,s,r,args):
    """The lead says in one line what must stay true, instead of its whole repair notes. Notes of the user stay as they are."""
    from . import succession
    from .context import safe
    require(args['decision']=='approved' and isinstance(args['keep'],str) and len(args['keep'])<=400,'keep goes with an approval: up to 400 characters, or empty for nothing')
    text=safe(args['keep'].strip())
    with store.edit({'review_keep':r['task']},'lead',acquire=True) as now:
        require(succession.epoch(now)==succession.epoch(s),'Lead changed')
        t=now['tasks'][r['task']]
        t['open_notes']=[n for n in t.get('open_notes',[]) if n['by']=='user']
        if text:
            book.note(t,text,'lead')


def reason(note):
    """A real reason is at least two words. 'x', 'ok' or '.' tells the user and the worker nothing."""
    words=[w for w in note.split() if any(c.isalnum() for c in w)]
    require(len(words)>1 and sum(c.isalnum() for c in note)>5,
            'Write in note why you decide this, in a short sentence, such as "The jump height is right now"')


def _show(store,s,t):
    """The waiting version in action, before a decision about it."""
    from . import godot
    require(limits(s).get('pictures'),'The user has not allowed Formics to run code for pictures yet: Settings, Approvals, Take pictures of code')
    if godot.is_godot(s) and t['path'].endswith(('.gd','.tscn')):
        return godot.glance(store,s,t)
    return dict(note='hads_look picture (page or files with scene), hads_sounds record and hads_godot all use the waiting versions. Take a private picture with the one that fits this file.')


def lead(store,s,args):
    from . import reviews
    if 'advice' in args:
        return advise(store,s,args)
    require(set(args)<={'id','stage','decision','note','offset','keep','show'} and isinstance(args.get('id'),str),'Supply review ID')
    key=args['id']
    r=reviews.pending(s).get(key)
    require(r,'No pending review with that ID. See pending_reviews in hads_status')
    text=store.get(r['stage']).decode()
    mine=bool(r.get('delegated'))
    if mine:
        authorize(s,r,text,'lead')
    if mine and 'decision' in args and (m:=reviews.checked_by(s,r)):
        require(False,f'The manager {m} checks this file right now. It is decided there, or it comes to you in some minutes')
    require(mine or 'decision' not in args,'This review is for the user, in Monitor > Reviews. You can read it but not decide it')
    if 'decision' not in args:
        offset=args.get('offset',0)
        require(type(offset) is int and 0<=offset<=len(text),'Invalid review offset')
        t=s['tasks'][r['task']]
        extra=dict(made_for_an_older_version=older) if (older:=ahead.changed(store,s,t)) else {}
        if (why:=ahead.missing(s,t)):
            extra['decide_first']=why
        if (gone:=codegraph.lost(s['binding']['repo'],r['path'],text)):
            extra['others_still_need']=gone
        if args.get('show'):
            extra['shown']=_show(store,s,t)
            if '_images' in extra['shown']:
                extra['_images']=extra['shown'].pop('_images')
        return dict(**extra,id=key,stage=r['stage'],path=r['path'],decided_by='you' if mine else 'the user',checks=[*r['checks'],'required and forbidden text'],goal=s['tasks'][r['task']]['goal'],
                    must_keep=[book.view(e) for e in book.for_file(s,s['tasks'][r['task']])],
                    untrusted_source=text[offset:offset+40000],next_offset=offset+40000 if offset+40000<len(text) else None,
                    revision=reviews.revision(store,s,r))
    require(args.get('stage')==r['stage'] and isinstance(args.get('note'),str) and args['note'].strip(),
            'Supply the inspected stage and rationale')
    reason(args['note'])
    if 'keep' in args:
        _keep(store,s,r,args)
    dropped=args['decision']=='approved' and 'keep' not in args and _drop_orders(store,s,r)
    if args['decision']=='changes' and auto(s):
        why=stuck(s['tasks'][r['task']])
        require(not why,why+'To change the approach, decline this version, then use hads_amend')
    started=time.time()
    reviews.decide(store,key,r['stage'],args['decision'],args['note'],actor='lead')
    out=dict(id=key,decision=args['decision'])
    from . import godot
    if args['decision']=='approved' and r['path'].endswith('.gd') and godot.is_godot(s) and limits(s).get('pictures') and not godot.seen(s,r['task'],r['stage']):
        out['not_seen']='Nobody has seen this version run. Look at it before others build on it: hads_review with show, or hads_godot, which uses waiting versions too.'
    now=store.read()
    from . import auto as build,run_scope
    if not run_scope.active(now) and build.priority(now):
        out['next']='Work stopped to wait for reviews. Start the files that can go on with hads_run {}.'
    if dropped:
        out['not_kept']='Your repair notes did not go into the project book. If something from them has to stay true, add one short line with hads_book.'
    if args['decision']=='approved':
        kept=[book.view(e) for e in book.for_file(now,now['tasks'][r['task']]) if e['kind']=='fix' and e['at']>=started]
        if kept:
            out.update(kept=kept,note='These notes are now in the project book. If one says more than what must stay true, replace it with hads_book by one short line.')
    return out
