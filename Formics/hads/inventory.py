"""Read-only design inventory derived from a single ledger snapshot. Untested."""
import re
from collections import defaultdict, deque
from . import design
from .workspace import require


def crosslinks(store, s):
    """Only explicit [[SECTION]] or [[SECTION@3]] mentions in live design text.
    Mentions do not create build dependencies or grant authority."""
    links = defaultdict(list)
    missing = []
    live = design.current(s)
    sections = design.view(s)['sections']
    for source, revision in sorted(live.items()):
        try:
            body = design.text(store,s,source)
        except (OSError, ValueError):
            missing.append(source)
            continue
        for target, pin in dict.fromkeys(re.findall(r'\[\[([A-Z][A-Z0-9-]{1,31})(?:@([1-9]\d{0,8}))?\]\]',body)):
            version = int(pin) if pin else None
            state = ('unknown' if target not in sections else 'retired' if target not in live else
                     'floating' if version is None else 'current' if live[target]==version else
                     'changed' if any(v['version']==version for v in sections[target]['versions']) else 'unknown revision')
            row = dict(source=source,source_revision=revision,target=target,revision=version,relation=state)
            links[source].append(dict(row,kind='mentions',id=target))
            links[target].append(dict(row,kind='mentioned by',id=source))
    return links, missing


def index(s, links=None):
    d = design.view(s)
    keys = set(d['sections'])
    keys.update(links or {})
    for group in (s.get('tasks', {}), d.get('jobs', {}), s.get('assets',{}).get('jobs',{})):
        for item in group.values():
            keys.update(item.get('refs') or {})
            for previous in item.get('ref_history', []):
                keys.update(previous['refs'])
    for b in d['baselines'].values():
        keys.update(b['sections'])
    keys.update(d.get('attachments', {}))
    for p in design.pending(s).values():
        keys.update(c['section'] for c in p['changes'])
    return sorted(keys)


def impact(s, key, links=None):
    require(isinstance(key, str) and key in index(s,links), 'Unknown design reference')
    d = design.view(s)
    section = d['sections'].get(key)
    versions = {v['version']: v for v in section['versions']} if section else {}
    live = design.current(s).get(key)
    state = 'unknown' if not section else 'retired' if section.get('retired') else 'current'

    def status(v):
        if state != 'current':
            return state
        if v not in versions:
            return 'unknown revision'
        return 'current' if v == live else 'changed'

    baseline = design.approved_baseline(s) or {}
    approved = baseline.get('sections', {}).get(key)
    art = d.get('attachments', {}).get(key, [])
    frozen = baseline.get('attachments', {}).get(key, [])
    plan = (s.get('build') or {}).get('baseline') or {}
    tasks = s.get('tasks', {})
    reverse = defaultdict(list)
    direct = []
    for tid, t in tasks.items():
        for dep in dict.fromkeys(t.get('deps', []) + t.get('children', [])):
            reverse[dep].append(tid)
        if key in (t.get('refs') or {}):
            direct.append(tid)

    # Each path records one shortest chain. Cancelled assignments remain evidence
    # of citations but do not propagate potential work through the active plan.
    via = dict.fromkeys(sorted(direct))
    queue = deque(via)
    while queue:
        tid = queue.popleft()
        if tasks[tid]['status'] == 'cancelled':
            continue
        for child in sorted(reverse[tid]):
            if child not in via and tasks[child]['status'] != 'cancelled':
                via[child] = tid
                queue.append(child)

    rows = []
    for tid, parent in via.items():
        t = tasks[tid]
        v = (t.get('refs') or {}).get(key)
        rows.append(dict(kind='assignment', id=tid, path=t.get('path'), state=t['status'],
                         revision=v, relation=status(v) if parent is None else 'downstream', via=parent,
                         inherited_from=t.get('refs_from') if parent is None else None))
    rows.extend((links or {}).get(key, []))
    from .context import archive
    for note, note_state in archive(s):
        pins=note.get('evidence',{}).get('sections',{})
        if key in pins and note_state!='superseded':
            v=pins[key]['version']
            rows.append(dict(kind=note['kind'],id=note['id'][:200],revision=v,relation=status(v),
                             state=note_state,source=note['source']))
    for tid,t in tasks.items():
        for previous in reversed(t.get('ref_history', [])):
            if key in previous['refs']:
                rows.append(dict(kind='prior citation',id=tid,path=t.get('path'),state='historical',
                                 revision=previous['refs'][key],amendment=previous['amendment']))
    for jid, j in d.get('jobs', {}).items():
        refs = j.get('refs') or {}
        if key in refs or j.get('section') == key:
            rows.append(dict(kind='planning', id=jid, state=j['status'], revision=refs.get(key),
                             relation=status(refs[key]) if key in refs else 'draft target'))
    for a in art:
        v = a.get('section_version')
        rows.append(dict(kind='concept', id=a['job'], revision=v, relation=status(v),
                         hash=a['hash'], in_baseline=a['hash'] in frozen))
    for jid, j in s.get('assets', {}).get('jobs', {}).items():
        if j['target'].get('section') == key:
            v=j.get('requested_revision')
            rows.append(dict(kind='asset request', id=jid, state=j['status'],revision=v,
                             relation=status(v) if v is not None else 'revision unrecorded'))
        elif key in j.get('refs',{}):
            v=j['refs'][key]
            rows.append(dict(kind='asset request',id=jid,state=j['status'],path=j['target'].get('path'),
                             assignment=j.get('assignment'),revision=v,relation=status(v)))
    for pid, p in d['proposals'].items():
        if any(c['section'] == key for c in p['changes']):
            rows.append(dict(kind='proposal', id=pid, state=p['decision']))
    for bid,b in sorted(d['baselines'].items(),key=lambda pair:-pair[1]['number']):
        if key in b['sections']:
            v = b['sections'][key]
            rows.append(dict(kind='baseline',id=bid,state=b['decision'],revision=v,relation=status(v),
                             title=f"Baseline {b['number']} · {b['summary'][:70]}",
                             concept_count=len(b.get('attachments',{}).get(key,[]))))
    for v, r in reversed(list(versions.items())):
        rows.append(dict(kind='revision', id=r['proposal'], revision=v, relation=status(v), title=r['title']))
    return dict(section=key, state=state, current=live, baseline=baseline.get('number'),
                approved_revision=approved, plan_baseline=plan.get('number'),
                plan_revision=d['baselines'].get(plan.get('id'),{}).get('sections',{}).get(key),
                concepts_match_baseline=([a['hash'] for a in art] == frozen if baseline else None),
                citations=len(direct), downstream=len(via)-len(direct), records=rows,
                coverage='Recorded links only. Downstream links indicate possible impact, not confirmed drift.')


def page(store, s, key, offset):
    links, missing = crosslinks(store,s)
    result = impact(s, key, links)
    result['unreadable_sections'] = missing
    rows = result['records']
    result.update(total=len(rows), records=rows[offset:offset+20],
                  next_offset=offset+20 if offset+20 < len(rows) else None)
    return result


def outputs(s, root, offset=0, size=20):
    """Recorded output ownership only. Never claim that a file is still on disk."""
    tasks=s.get('tasks',{})
    require(isinstance(root,str) and root in tasks,'Supply an existing assignment ID')
    pending=defaultdict(list)
    for rid,r in s.get('reviews',{}).items():
        if r['decision']=='pending':
            pending[r['task']].append(rid)
    media=defaultdict(list)
    for j in s.get('assets',{}).get('jobs',{}).values():
        if j.get('assignment'):
            media[j['assignment']].append(j)
    seen=set()
    queue=deque([root])
    rows=[]
    while queue:
        tid=queue.popleft()
        if tid in seen or tid not in tasks:
            continue
        seen.add(tid)
        t=tasks[tid]
        queue.extend(t.get('children',[]))
        rows.append(dict(kind='file',id=tid,path=t['path'],state=t['status'],parent=t.get('parent'),
                         model=t.get('chosen'),deps=t.get('deps',[]),refs=t.get('refs',{}),
                         review_requested=t.get('review',False),pending_reviews=pending[tid],
                         reason=t.get('reason','')[:160],prior_version=bool(t.get('prior_stage'))))
        for j in media[tid]:
            rows.append(dict(kind='media',id=j['id'],path=j['target']['path'],state=j['status'],
                             parent=tid,operation=j['operation'],refs=j.get('refs',{}),
                             reason=j.get('reason','')[:160]))
    return dict(assignment=root,total=len(rows),files=len(seen),media=len(rows)-len(seen),
                pending=sum(bool(r.get('pending_reviews')) or r['state']=='review' for r in rows),
                records=rows[offset:offset+size],next_offset=offset+size if offset+size<len(rows) else None,
                policy='Each output is applied separately. Linked media is independently reviewed. No group rollback.')


def removal(s, path, offset=0, store=None):
    """Read-only preview before retiring a file or media path (3.29). Formics never deletes:
    this lists what depends on the path and how its recorded content could be recovered.
    Task-private and department memory appear only as opaque handles.

    Optional store: additive `facts` from file_map.file_links() keeps verified source references
    (Godot literal res:// and bounded static Python imports), design citations/mentions, scheduler
    dependencies, owning tasks and recorded verification as separate labelled facts. `records` and
    its totals are unchanged. Without a store, source text, mentions and referenced-by links are
    reported as not inspected."""
    from .context import handle
    require(isinstance(path,str) and 0<len(path)<=400,'Supply a project path')
    norm = lambda p: p.replace('\\','/').casefold()
    want = norm(path)
    tasks = s.get('tasks',{})
    owners = [t for t in tasks.values() if norm(t['path'])==want]
    owner_ids = {t['id'] for t in owners}
    rows = []
    for t in owners:
        rows.append(dict(kind='owner',id=t['id'],state=t['status'],
                         recover=('last written content is in the Formics content store' if t.get('stage') else
                                  'no written content recorded')+('; an earlier draft is kept' if t.get('prior_stage') else '')))
    stem = want.rsplit('/',1)[-1]
    for t in tasks.values():
        if t['id'] in owner_ids or t.get('status')=='cancelled':
            continue
        why = []
        if owner_ids & set(t.get('deps',[])):
            why.append('depends on it')
        if owner_ids & set(t.get('children',[])):
            why.append('its helper')
        if t.get('parent') in owner_ids:
            why.append('helper of it')
        if not why and (want in t.get('goal','').casefold() or (len(stem)>4 and stem in t.get('goal','').casefold())):
            why.append('mentions it in the brief (text match)')
        if why:
            rows.append(dict(kind='assignment',id=t['id'],path=t['path'],state=t['status'],why=', '.join(why)))
    for x in s.get('knowledge',[]):
        files = (x.get('evidence') or {}).get('files') or {}
        if any(norm(f)==want for f in files):
            rows.append(dict(kind='memory',ref=x['id'] if x['scope']=='global' else handle(x),
                             scope='global' if x['scope']=='global' else
                                   'department' if x['scope'].startswith('department:') else 'assignment',
                             why='cites it as evidence; removal makes it need review'))
    for j in (s.get('assets') or {}).get('jobs',{}).values():
        target = (j.get('target') or {}).get('path','')
        if norm(target)==want or j.get('assignment') in owner_ids:
            rows.append(dict(kind='media',id=j['id'][:12],path=target,state=j['status'],
                             why='produces it' if norm(target)==want else 'linked to its assignment'))
    from . import file_map
    try:
        facts = file_map.file_links(store, s, path)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        facts = dict(path=path, owned=bool(owners), available=False,
                     note='File link facts unavailable (' + type(exc).__name__ + ').')
    require(type(offset) is int and offset>=0,'Invalid offset')
    return dict(path=path,owned=bool(owners),total=len(rows),records=rows[offset:offset+20],
                next_offset=offset+20 if offset+20<len(rows) else None,
                note='Read only. Formics never deletes files. An empty list does not prove nothing uses the path: '
                     'only recorded links and brief text are checked, not code imports. '
                     'See facts for labelled source, design, scheduler and verification facts; Godot res:// '
                     'literals and static Python/JavaScript/TypeScript/Rust/C/C++ imports/includes '
                     '(facts.python/javascript/rust/c) plus Go, C#/.NET, Java/Kotlin imports, shader includes, '
                     'Godot scene/resource ext_resource and local media references '
                     '(facts.go/csharp/java/kotlin/shader/scene/media_refs) are hints only; dynamic links, '
                     'dynamic imports/macros/includes, execution dependencies, other formats and source '
                     'references outside those bounded adapters remain unverified.',
                recover='Use hads_amend redo or cancel for assignments, and Memory history for records that need review.',
                facts=facts,
                facts_note='Labelled recorded facts only. Mentions, citations, scheduler links, source '
                           'references and verification are separate and grant no authority; Python, '
                           'JavaScript/TypeScript, Rust, C/C++, Go, C#/.NET, Java/Kotlin, shader, Godot '
                           'scene/resource and local media edges are static source hints, not execution '
                           'dependencies.')
