"""Operator-only output inspection. No restore operations. 3.15.0, group summary 3.16.0 · UNTESTED."""
from collections import defaultdict, deque
import re
from . import inventory
from .workspace import file_hash, scoped


def disk_state(repo, path, expected, staged, uncertain):
    if not repo:
        return 'unavailable · checkout not bound'
    try:
        p = scoped(repo, path)
        if not p.exists():
            if uncertain:
                return 'unavailable · unresolved action'
            if expected:
                return 'missing since recorded write'
            return 'staged only' if staged else 'untouched · no recorded write'
        before = p.stat()
        actual = file_hash(p)
        after = scoped(repo, path).stat()
        if (before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_ino,after.st_size,after.st_mtime_ns):
            return 'unavailable · changed during inspection'
    except (OSError, ValueError, RuntimeError):
        return 'unavailable · unsafe or unreadable path'
    if uncertain:
        return 'unavailable · unresolved action'
    if not expected:
        return 'occupied · no recorded write'
    return 'written · matches recorded bytes' if actual==expected else 'externally changed · differs from recorded write'


def object_state(store, hashes):
    """Read-only hash check of content-store objects. {hash: {available, bytes, error}}.

    Uses the store's own hash verification; never restores, copies or deletes anything. Bounded by
    the caller's hash set (distribution: recorded stage, evidence, review and receipt hashes)."""
    out = {}
    for h in sorted({x for x in hashes if isinstance(x, str) and re.fullmatch(r'[a-f0-9]{64}', x)}):
        try:
            raw = store.get(h)
            out[h] = dict(available=True, bytes=len(raw), error=None)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            out[h] = dict(available=False, bytes=None, error=type(exc).__name__)
    return out


def preview(store, s, root, *, bound):
    """Inspect only paths owned by this subtree. Use done receipts, never review
    candidates, to reconstruct applied work. Ledger order is not chronological."""
    tasks = s['tasks']
    media = s.get('assets',{})
    group = inventory.outputs(s,root,size=len(tasks)+len(media.get('jobs',{})))
    reverse = defaultdict(set)
    for tid,t in tasks.items():
        for dep in t.get('deps',[])+t.get('children',[]):
            reverse[dep].add(tid)
    actions = defaultdict(list)
    reviews = defaultdict(list)
    items = defaultdict(list)
    for a in s.get('actions',{}).values():
        actions[a.get('task')].append(a)
    for r in s.get('reviews',{}).values():
        reviews[r['task']].append(r)
    for item in media.get('items',{}).values():
        items[item['job']].append(item)
    repo = s['binding']['repo'] if bound else None
    checked = {}
    observed_rows = []
    lines = ['Read-only recovery preview · ledger event '+str(s['cursor']),
             'Object availability means the stored bytes passed the hash check.',
             'No files will be restored. Review drafts may never have been installed.']
    for row in group['records']:
        key = row['id']
        sources = defaultdict(set)
        def remember(h, label):
            if h:
                sources[h].add(label)
        expected = None
        staged = uncertain = False
        if row['kind']=='file':
            t = tasks[key]
            expected = t.get('replace') or t.get('evidence') or (t.get('stage') if t['status']=='verified' else None)
            remember(t.get('prior_stage'),'prior draft or previous file')
            for action in actions[key]:
                if action.get('state')!='done':
                    uncertain = True
                    continue
                remember(action.get('receipt'),'write receipt')
                remember(action.get('previous'),'before repair')
            for review in reviews[key]:
                staged |= review['decision']=='pending'
                remember(review.get('stage'),'review '+review['decision'])
            if t.get('stage')!=expected:
                remember(t.get('stage'),'candidate')
        else:
            for item in items[key]:
                decision = item['decision']
                remember(item['hash'],'media '+decision)
                staged |= decision=='pending'
                if decision=='approved':
                    expected = item['hash']
        remember(expected,'recorded on disk')
        observed = disk_state(repo,row['path'],expected,staged,uncertain)
        observed_rows.append((row,observed))
        lines.extend(['',f"{key} · {row['path']} · {row['state']}",observed])
        if staged:
            lines.append('Pending operator review')
        if row['kind']=='file':
            visited = {key}
            queue = deque([key])
            while queue:
                for dep in reverse[queue.popleft()]-visited:
                    visited.add(dep)
                    queue.append(dep)
            users = sorted(visited-{key})
            lines.append('Recorded downstream tasks · '+(', '.join(
                f"{k} ({tasks[k]['status']})" for k in users) or 'none recorded'))
        else:
            lines.append('Linked assignment · '+row['parent']+' · no dependency implied')
        if not sources:
            lines.append('No stored version recorded')
        for h,labels in sources.items():
            if h not in checked:
                try:
                    checked[h] = f'available · {len(store.get(h)):,} bytes'
                except (ValueError,OSError):
                    checked[h] = 'unavailable or corrupt'
            lines.append(', '.join(sorted(labels))+' · '+checked[h]+'\n'+h)
    return '\n'.join(lines[:3]+group_summary(s,root,observed_rows)+lines[3:])


BLOCKING = ('failed','blocked','cancelled')


def group_summary(s, root, observed_rows):
    """Classify a coordinated group as complete, partial or not started from the disk
    comparison above, and name what holds the rest back. Guidance only; no action."""
    from . import media_requests
    tasks = s['tasks']
    tally = defaultdict(list)
    for row,observed in observed_rows:
        tally[observed.split(' · ')[0]].append(row['id'])
    written = tally.get('written',[])
    others = [r['id'] for r,o in observed_rows if not o.startswith('written')]
    shape = ('complete · every recorded output matches' if written and not others else
             'partially applied · some outputs written, others not' if written else
             'nothing confirmed written')
    out = ['', 'Group '+root+' · '+shape]
    for k in sorted(tally):
        out.append(f"  {k} · {len(tally[k])} · "+', '.join(tally[k][:12])+(' …' if len(tally[k])>12 else ''))
    ids = {r['id'] for r,_ in observed_rows if r['kind']=='file'}
    stuck = [k for k in sorted(ids) if tasks[k]['status'] in BLOCKING]
    for k in stuck:
        t = tasks[k]
        waiting = [p for p in ids if k in tasks[p].get('children',[])+tasks[p].get('deps',[])
                   and tasks[p]['status'] not in ('verified','cancelled')]
        out.append(f"  Holding back · {k} ({t['status']}) · {t.get('reason','')[:120]}"
                   +(' · waited on by '+', '.join(sorted(waiting)) if waiting else ''))
    media = [r for r in media_requests.rows(s) if r['task'] in ids and r['actions']]
    for r in media:
        out.append(f"  Media · {r['task']} · {r['state']} · {r['operation']} → {r['path']} · reconcile in Media requests")
    if written and (others or stuck):
        out.append('  Written files stay in place. Options: ask the lead to redo or amend the held-back helpers, '
                   'cancel them by amendment and accept a partial group, or reconcile linked media. '
                   'Nothing is rolled back automatically. Downstream tasks below may assume the whole group.')
    return out
