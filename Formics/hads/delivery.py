"""Read-only coordinated delivery preview, group review checklist and staged-output recovery plan.
Additive; no automatic effects.

Builds on existing records and policies:
  * inventory.outputs - ownership, dependency and media rows for one assignment subtree;
  * output_recovery.disk_state - recorded bytes vs disk, staged candidates and stale originals;
  * output_recovery.object_state - recorded stage/evidence/review/receipt hashes checked in the store;
  * assets and media_requests - media jobs, staged items, receipts and reconciliation states;
  * reviews / review_policy / profiles - pending reviews and who may review each output.

Nothing here writes project files, approves an output, commits a group, retries a call or rolls
anything back or restores an object. Every outcome is guidance from recorded facts. Human visual,
creative and media review rules stay unchanged (media and markup are never delegated code review).
"""
from collections import defaultdict
import re
import time
from pathlib import Path

from . import assets, capabilities, inventory, output_recovery
from .workspace import digest, require, scoped

OUTCOMES = ('integrated', 'awaiting_review', 'pending', 'blocked', 'failed', 'unconfirmed',
            'stale_original', 'collision', 'cancelled', 'declined', 'released')

REVIEW_RULES = (
    'Operator approval stays the default for every output.',
    'Delegated code review (review_policy) never applies to visual, markup or media outputs; those stay with the operator.',
    'A pending review blocks that output, not the whole set. Media installs only after approval in Monitor > Reviews.',
)

CONTRACT = (
    'Each output stays individually staged: file candidates live in the content store by hash until an operator approves that write; media results are staged and install only after operator approval in Monitor > Reviews.',
    'Nothing in this preview commits, writes, approves, rolls back or deletes anything. There is no group commit and no transactional multi-file rollback.',
    'Written outputs stay in place. Held-back outputs can be redone or cancelled through hads_amend; uncertain media calls are reconciled in Media requests before any retry or release.',
    'To accept only part of a group, keep the already written outputs and record a new amendment for the rest. Downstream tasks may already assume the whole group.',
    'A preview is stale when the input snapshot, a stage, a review or a media decision changes: refresh and check the new revision before any decision.',
    'Recovery plan: recorded stage, evidence, review, late-result and receipt hashes are checked against the content store by hash. Missing or corrupt bytes cannot be re-applied; re-run the output through hads_amend redo or a new reviewed request instead of assuming the file exists.',
    'Recovery is per output and independent: a staged candidate or approved item is re-reviewed/re-applied only through its own existing operator decision; nothing here batch-applies, retries, restores, commits or rolls back.',
)

POLICY = ('Read-only delivery preview. Each output is reviewed and applied separately. No group commit, '
          'no automatic edits and no rollback. Preview text is guidance, never an action.')


def _norm(path):
    return (path or '').replace('\\', '/').casefold()


def _path_safe(path):
    return (isinstance(path, str) and 0 < len(path) <= 400 and bool(re.fullmatch(r'[\w./-]+', path))
            and not path.startswith('/') and '..' not in path.split('/') and '//' not in path)


def _disk_state(repo, path, expected, staged, uncertain):
    if not _path_safe(path):
        return 'unavailable · unsafe path'
    try:
        return output_recovery.disk_state(repo, path, expected, staged, uncertain)
    except (OSError, ValueError, RuntimeError):
        return 'unavailable · unreadable path'


def _disk_ok(disk):
    return (disk.startswith('written') or disk.startswith('untouched') or disk.startswith('staged only'))


def _disk_problem(disk):
    return not _disk_ok(disk)


def _check(name, ok, detail=''):
    return dict(name=name, ok=ok, detail=detail[:200])


def _reasons(checks, outcome, state):
    """Human-readable reasons a row is not ready; recorded facts only."""
    out = [c['name'] + ': ' + c['detail'] for c in checks if c['ok'] is False]
    labels = {'failed': 'failed', 'blocked': 'blocked', 'cancelled': 'cancelled', 'unconfirmed': 'unconfirmed',
              'stale_original': 'stale original'}
    if not out and outcome in labels:
        extra = ' · reconcile interrupted or uncertain effects first' if str(state) == 'interrupted' else ''
        out.append(labels[outcome] + ': ' + str(state) + extra)
    return out


def _review_file(store, s, t, pending_rows, done_rows):
    """Review owner and rule for a file output, reusing existing policies read-only."""
    text = ''
    try:
        if t.get('stage') is not None:
            text = store.get(t['stage']).decode('utf8')
    except (ValueError, OSError, UnicodeDecodeError):
        text = ''
    human, delegated_ok, manager = '', False, None
    try:
        from . import profiles
        human = profiles.review_reason(s, dict(t, review=False), text)
    except (ValueError, KeyError, TypeError):
        human = ''
    try:
        from . import review_policy
        if text:
            delegated_ok = review_policy.eligible(s, t, text)
        owner = review_policy.manager(s, t)
        manager = owner and owner.get('id')
    except (ValueError, KeyError, TypeError):
        delegated_ok = False
    pending = [dict(id=r['id'], stage=r.get('stage'), delegated=bool(r.get('delegated')),
                    reason=r.get('reason', ''), created=r.get('created')) for r in pending_rows]
    decisions = [dict(id=r['id'], decision=r.get('decision'), delegated=bool(r.get('delegated')),
                      reviewer=r.get('reviewer', 'operator'), note=(r.get('note') or '')[:160],
                      ended=r.get('ended')) for r in done_rows]
    if pending:
        first = pending[0]
        if not first['delegated']:
            owner, rule = 'operator', 'Pending human review: ' + (first['reason'] or 'review')
        elif manager:
            owner, rule = 'manager:' + manager, 'Pending delegated review by the assignment manager'
        else:
            owner, rule = 'delegated lead (hads_review)', 'Pending delegated code review'
    elif human:
        owner, rule = 'operator', 'Human review: ' + human
    elif delegated_ok:
        owner = 'manager:' + manager if manager else 'delegated lead (hads_review)'
        rule = 'Eligible for delegated code review; the operator may still decide'
    else:
        owner, rule = 'operator', 'Operator approval'
    return dict(owner=owner, rule=rule, delegated_eligible=bool(delegated_ok), human_rule=human,
                manager=manager, pending=pending, decisions=decisions)


def _review_media(job, items):
    pending = [dict(id=i['id'], hash=i['hash'], type=i.get('type'), created=i.get('created'))
               for i in items if i.get('decision') == 'pending']
    decisions = [dict(id=i['id'], decision=i.get('decision'), note=(i.get('note') or '')[:160],
                      ended=i.get('ended'), type=i.get('type'), bytes=i.get('bytes')) for i in items
                 if i.get('decision') != 'pending']
    return dict(owner='operator', rule='Media and visual review stay with the operator (Monitor > Reviews)',
                delegated_eligible=False, human_rule='visual or interaction review', manager=None,
                pending=pending, decisions=decisions)


def _file_row(store, s, root, row, repo, current, reviewed, now):
    tid = row['id']
    t = s['tasks'][tid]
    path = t['path']
    deps, children = list(t.get('deps') or []), list(t.get('children') or [])
    tasks = s['tasks']
    pending_rows, done_rows = reviewed
    pending = bool(pending_rows)
    actions = [a for a in (s.get('actions') or {}).values() if a.get('task') == tid]
    uncertain = any(a.get('state') != 'done' for a in actions)
    expected = t.get('replace') or t.get('evidence') or (t.get('stage') if t['status'] == 'verified' else None)
    disk = _disk_state(repo, path, expected, pending, uncertain)
    deps_ok = all(tasks.get(d, {}).get('status') == 'verified' for d in deps)
    # A task's recorded `revision` is the snapshot it was planned against, not a validity claim:
    # writing its own file moves the snapshot on. It is shown as a fact in `stage`, never a blocker.
    recorded = t.get('revision')
    review = _review_file(store, s, t, pending_rows, done_rows)
    checks = [
        _check('path_safe', _path_safe(path), path),
        _check('dependencies', deps_ok, ', '.join(f"{d}:{tasks.get(d, {}).get('status', 'missing')}" for d in deps) or 'none'),
        _check('originals', _disk_ok(disk), disk),
    ]
    if t['status'] == 'verified':
        if disk.startswith('written'):
            outcome = 'integrated'
        elif disk.startswith('unavailable'):
            outcome = 'unconfirmed'
        else:
            outcome = 'stale_original'
    elif t['status'] == 'failed':
        outcome = 'failed'
    elif t['status'] == 'cancelled':
        outcome = 'cancelled'
    elif pending:
        outcome = 'awaiting_review'
    elif t['status'] == 'blocked':
        outcome = 'blocked'
    elif disk.startswith(('externally changed', 'missing since recorded write', 'occupied')):
        outcome = 'stale_original'
    elif t['status'] in ('waiting', 'ready', 'running', 'validating'):
        outcome = 'pending'
    else:
        outcome = 'pending'
    # Receipt: what recorded this output, if anything, and through which path.
    receipt = dict(kind='none', hash=None, via=None, at=None)
    if t['status'] == 'verified' and (t.get('evidence') or t.get('stage')):
        latest = done_rows[-1] if done_rows else None
        receipt = dict(kind='written', hash=t.get('evidence') or t.get('stage'),
                       via=(latest.get('reviewer', 'operator') + ' review') if latest else 'recorded checks',
                       at=(latest.get('ended') if latest else None))
    elif pending_rows:
        receipt = dict(kind='staged for review', hash=pending_rows[0].get('stage'), via=review['owner'], at=None)
    elif t.get('stage') and t['status'] != 'verified':
        receipt = dict(kind='stored candidate', hash=t['stage'], via='pipeline', at=None)
    return dict(
        id=tid, kind='file', path=path, operation='replace' if t.get('replace') else
        ('revise' if t.get('prior_stage') else 'create'), type=(Path(path).suffix.lower().lstrip('.') or 'file'),
        parent=t.get('parent'), owned_by='assignment ' + tid + (' (helper)' if t.get('parent') else ''),
        inputs=dict(deps=[dict(id=d, path=tasks.get(d, {}).get('path'), state=tasks.get(d, {}).get('status', 'missing'))
                          for d in deps],
                    children=[dict(id=c, path=tasks.get(c, {}).get('path'), state=tasks.get(c, {}).get('status', 'missing'))
                              for c in children],
                    refs=dict(t.get('refs') or {}), prior_version=bool(t.get('prior_stage'))),
        stage=dict(task=t['status'], verified=t['status'] == 'verified',
                   staged=bool(pending_rows or (t.get('stage') and t['status'] != 'verified')),
                   attempts=t.get('attempt', 0), review_rounds=t.get('review_rounds', 0),
                   replacement=bool(t.get('replace')), review_requested=bool(t.get('review')),
                   planned_revision=recorded, planned_revision_matches=None if recorded is None else recorded == current,
                   reason=(t.get('reason') or '')[:160]),
        review=review, receipt=receipt, disk=disk,
        actions=[dict(state=a.get('state'), receipt=a.get('receipt'), kind=a.get('kind') or a.get('type'))
                 for a in actions if a.get('state') != 'done' or a.get('receipt')][:4],
        checks=checks, outcome=outcome, can_accept=outcome in ('integrated', 'awaiting_review'),
        blocked_by=_reasons(checks, outcome, t['status']),
        _sort=(0, path.casefold()))


def _media_row(store, s, row, repo, current, review_cap, now):
    jid = row['id']
    jobs = (s.get('assets') or {}).get('jobs', {})
    j = jobs[jid]
    target = j.get('target') or {}
    path = target.get('path') or ''
    section = target.get('section')
    items = [i for i in (s.get('assets') or {}).get('items', {}).values() if i.get('job') == jid]
    pending = [i for i in items if i.get('decision') == 'pending']
    approved = [i for i in items if i.get('decision') == 'approved']
    late = [x for x in (j.get('late') or []) if x.get('hash') and not x.get('staged')]
    expected = approved[-1]['hash'] if approved else None
    disk = _disk_state(repo, path, expected, bool(pending), j.get('status') in ('running', 'interrupted')) if path else 'untouched · no recorded write'
    cap = (capabilities.view(s)['enrolled'].get(j.get('capability')) or {}) if j.get('capability') else {}
    health = capabilities.health(s).get(j.get('capability')) if cap else None
    terms_ok = bool(cap) and health == 'ok' and j.get('operation') in cap.get('operations', []) and (
        not j.get('terms') or not cap or assets.terms(cap) == j.get('terms'))
    assignment = j.get('assignment')
    linked = s['tasks'].get(assignment) if assignment else None
    assignment_ok = (not assignment) or (linked is not None and linked.get('status') != 'cancelled')
    revision_ok = None
    if section:
        try:
            from . import design
            live = design.current(s).get(section)
        except (ValueError, KeyError, TypeError):
            live = None
        recorded = j.get('requested_revision')
        revision_ok = None if recorded is None else (live is not None and recorded == live)
    review = _review_media(j, items)
    checks = [
        _check('assignment', assignment_ok, 'linked ' + assignment if assignment else 'standalone job'),
        _check('tool_terms', terms_ok, (cap.get('name') or 'tool') + (' · health ' + str(health) if cap else ' · not enrolled')),
        _check('revision', revision_ok, 'design section ' + str(section) if section else 'no design revision recorded'),
    ]
    if path:
        checks.append(_check('originals', _disk_ok(disk), disk))
    st = j.get('status')
    if st == 'done':
        if not path or disk.startswith('written'):
            outcome = 'integrated'
        elif disk.startswith('unavailable'):
            outcome = 'unconfirmed'
        else:
            outcome = 'stale_original'
    elif st == 'review' or pending:
        outcome = 'awaiting_review'
    elif st == 'failed':
        outcome = 'failed'
    elif st == 'interrupted':
        outcome = 'unconfirmed'
    elif st == 'declined':
        outcome = 'declined'
    elif st in ('released', 'superseded'):
        outcome = 'released'
    elif not terms_ok or revision_ok is False or not assignment_ok:
        outcome = 'stale_original' if (revision_ok is False or not terms_ok) else 'blocked'
    elif disk.startswith(('externally changed', 'missing since recorded write', 'occupied')):
        outcome = 'stale_original'
    else:
        outcome = 'pending'
    # Receipt: staged item, installed item or nothing yet.
    receipt = dict(kind='none', hash=None, via=None, at=None)
    if approved and st == 'done':
        receipt = dict(kind='media installed', hash=approved[-1]['hash'], via='operator review', at=approved[-1].get('ended'))
    elif pending:
        receipt = dict(kind='staged for review', hash=pending[-1]['hash'], via='operator', at=None)
    elif late:
        receipt = dict(kind='late result not staged', hash=late[-1].get('hash'), via='media evidence', at=late[-1].get('at'))
    return dict(
        id=jid, kind='media', path=path or ('section ' + str(section)), operation=j.get('operation') or 'media',
        type=(pending[-1].get('type') if pending else approved[-1].get('type') if approved else
              (Path(path).suffix.lower().lstrip('.') if path else 'section asset')),
        parent=row.get('parent'), owned_by=('assignment ' + assignment) if assignment else 'standalone media job',
        inputs=dict(assignment=assignment, assignment_state=linked.get('status') if linked else None,
                    requested_revision=j.get('requested_revision'), refs=dict(j.get('refs') or {}),
                    arguments_digest=digest(j.get('arguments') or {}), tool=cap.get('name'), cost=j.get('estimated_cost'),
                    data_policy=j.get('data_policy')),
        stage=dict(job=st, attempts=j.get('attempt', 0), items=len(items), approved=len(approved), pending=len(pending),
                   late=len(late), reason=(j.get('reason') or '')[:160]),
        review=review, receipt=receipt, disk=disk,
        checks=checks, outcome=outcome, can_accept=outcome in ('integrated', 'awaiting_review'),
        late=[dict(type=x.get('type'), bytes=x.get('bytes'), hash=(x.get('hash') or '')[:12], staged=bool(x.get('staged')))
              for x in (j.get('late') or [])][:6],
        blocked_by=_reasons(checks, outcome, 'media job ' + str(st)),
        _sort=(1, (path or '').casefold()))


def _collisions(s, rows):
    """Same-path and directory-prefix collisions across tasks, media jobs and open worker requests."""
    tasks = s.get('tasks', {})
    jobs = (s.get('assets') or {}).get('jobs', {})
    ids = {r['id'] for r in rows}
    by = defaultdict(list)
    for r in rows:
        by[_norm(r['path'])].append(r['id'])
    hits = []
    for path, owners in sorted(by.items()):
        if len(owners) > 1:
            hits.append(dict(outputs=sorted(owners), others=[], path=path,
                             reason='two outputs in this set own the same path'))
    external = [(_norm(t.get('path')), 'task ' + tid) for tid, t in tasks.items() if tid not in ids]
    external += [(_norm((j.get('target') or {}).get('path')), 'media job ' + jid) for jid, j in jobs.items()
                 if jid not in ids and (j.get('target') or {}).get('path')]
    try:
        reserved = assets.requested_paths(s)
    except (ValueError, KeyError, TypeError):
        reserved = set()
    for r in rows:
        path = _norm(r['path'])
        if path in reserved:
            hits.append(dict(outputs=[r['id']], others=['open worker media request'], path=r['path'],
                             reason='path is reserved by an open worker media request'))
        for other, label in external:
            if not path or not other:
                continue
            if other == path:
                hits.append(dict(outputs=[r['id']], others=[label], path=r['path'],
                                 reason='path is also owned by ' + label))
            elif path.startswith(other + '/') or other.startswith(path + '/'):
                hits.append(dict(outputs=[r['id']], others=[label], path=r['path'],
                                 reason='directory overlap with ' + label))
    for a in range(len(rows)):
        for b in range(a + 1, len(rows)):
            p, q = _norm(rows[a]['path']), _norm(rows[b]['path'])
            if p and q and p != q and (p.startswith(q + '/') or q.startswith(p + '/')):
                hits.append(dict(outputs=[rows[a]['id'], rows[b]['id']], others=[], path=rows[a]['path'],
                                 reason='directory overlap between outputs'))
    # Deduplicate identical records while keeping order.
    seen, unique = set(), []
    for hit in hits:
        key = (tuple(hit['outputs']), tuple(hit['others']), hit['reason'])
        if key not in seen:
            seen.add(key)
            unique.append(hit)
    return unique


def _build(store, s, root, now=None):
    require(isinstance(root, str) and root in (s.get('tasks') or {}), 'Supply an existing assignment ID')
    now = time.time() if now is None else float(now)
    tasks = s['tasks']
    media = (s.get('assets') or {}).get('jobs', {})
    group = inventory.outputs(s, root, offset=0, size=len(tasks) + len(media) + 1)
    current = digest(s['snapshot'])
    try:
        ts = Path(s['binding']['repo'])
        repo = str(ts) if ts.is_dir() else None
    except (KeyError, TypeError):
        repo = None
    all_reviews = s.get('reviews') or {}
    review_caps = capabilities.view(s)['enrolled']
    rows = []
    for row in group['records']:
        if row['kind'] == 'file':
            tid = row['id']
            mine = [dict(r, id=k) for k, r in all_reviews.items() if r.get('task') == tid]
            pending = sorted((r for r in mine if r.get('decision') == 'pending'), key=lambda r: r.get('created') or 0)
            done = sorted((r for r in mine if r.get('decision') != 'pending'), key=lambda r: r.get('ended') or 0)
            rows.append(_file_row(store, s, root, row, repo, current, (pending, done), now))
        elif row['kind'] == 'media':
            rows.append(_media_row(store, s, row, repo, current, review_caps, now))
    hits = _collisions(s, rows)
    for r in rows:
        mine = [h for h in hits if r['id'] in h['outputs']]
        r['collisions'] = mine
        if mine:
            r['outcome'] = 'collision'
            r['can_accept'] = False
            r['blocked_by'].append('collision: ' + '; '.join(h['reason'] for h in mine[:3]))
    for r in rows:
        r.pop('_sort', None)
    return rows, hits, current, now, group


def _counts(rows):
    counts = dict.fromkeys(OUTCOMES, 0)
    for r in rows:
        counts[r['outcome']] = counts.get(r['outcome'], 0) + 1
    return counts


def _group(rows, hits, root, current, now):
    ready = [r['id'] for r in rows if r['outcome'] == 'integrated']
    awaiting = [r['id'] for r in rows if r['outcome'] == 'awaiting_review']
    held = [r['id'] for r in rows if r['outcome'] not in ('integrated', 'awaiting_review')]
    unconfirmed = [r['id'] for r in rows if r['outcome'] == 'unconfirmed' or r.get('late')]
    blocking = [r['id'] for r in rows if r['outcome'] in ('failed', 'blocked', 'stale_original', 'collision', 'unconfirmed')]
    if not rows:
        outcome = 'empty'
    elif not held:
        outcome = 'complete' if all(r['outcome'] == 'integrated' for r in rows) else 'awaiting_review'
    elif ready or awaiting:
        outcome = 'partial'
    elif blocking:
        outcome = 'blocked'
    else:
        outcome = 'not_started'
    partial = dict(
        available=bool(ready or awaiting), integrated=ready, awaiting_review=awaiting, held_back=held,
        text=('Nothing is accepted or written by the preview. To accept only what is ready, apply each ready '
              'output through its own existing decision (operator review approve, or the recorded write) and '
              'leave the held-back outputs to hads_amend or Media requests. Never assume the held-back outputs exist.'
              if (ready or awaiting) and held else
              'Nothing is accepted or written by the preview. Every output needs its own decision; the whole set is '
              'not committed together.'))
    interruption = dict(outputs=unconfirmed, applicable=bool(unconfirmed) or any(r['outcome'] == 'unconfirmed' for r in rows),
                        text=('An interrupted or unconfirmed call may have run and charged. Stop here: reconcile it in Media '
                              'requests (release, reopen or stage a late result) and refresh this preview. Written outputs stay '
                              'in place; nothing is rolled back or retried automatically.' if unconfirmed else
                              'No interrupted or unconfirmed outputs recorded. Stop/recovery still comes from the existing stop '
                              'and media reconciliation controls; this preview never starts, retries or cancels anything.'))
    return dict(outcome=outcome, counts=_counts(rows), ready=ready, awaiting_review=awaiting, held_back=held,
                blocking=blocking, unconfirmed=unconfirmed, collisions=list(hits), partial=partial,
                interruption=interruption, review_rules=list(REVIEW_RULES), recovery_contract=list(CONTRACT))


RECOVERY_STATES = ('applied', 'ready_for_review', 'needs_rerun', 'failed', 'uncertain', 'blocked',
                   'not_produced', 'not_applicable')


def _objects_for(s, r, store, items, jobs):
    """Recorded hashes for one output, checked for availability in the content store (never restored)."""
    refs, seen = [], set()

    def add(h, role, *, required=False):
        if not (isinstance(h, str) and re.fullmatch(r'[a-f0-9]{64}', h)):
            return
        key = (h, role)
        if key in seen:
            return
        seen.add(key)
        refs.append(dict(hash=h, role=role, required=bool(required)))

    if r['kind'] == 'file':
        tid = r['id']
        t = (s.get('tasks') or {}).get(tid, {})
        add(t.get('stage'), 'stage candidate')
        add(t.get('evidence'), 'written content', required=r['outcome'] in ('integrated', 'stale_original'))
        add(t.get('replace'), 'expected original before replacement')
        add(t.get('prior_stage'), 'prior draft')
        add(t.get('original'), 'original source')
        add((t.get('integration_test') or {}).get('source'), 'integration test source')
        for rev in (s.get('reviews') or {}).values():
            if rev.get('task') != tid:
                continue
            add(rev.get('stage'), 'review candidate (' + str(rev.get('decision')) + ')')
        for action in (s.get('actions') or {}).values():
            if action.get('task') != tid:
                continue
            add(action.get('receipt'), 'write receipt')
            add(action.get('previous'), 'before repair')
        if r['outcome'] == 'awaiting_review':
            add(t.get('stage'), 'pending review candidate', required=True)
    else:
        j = jobs.get(r['id'], {})
        for item in items.get(r['id'], []):
            add(item.get('hash'), 'media ' + str(item.get('decision')) + ' item',
                required=item.get('decision') in ('pending', 'approved'))
        for x in (j.get('late') or []):
            add(x.get('hash'), 'late result' + (' (staged)' if x.get('staged') else ' (unstaged)'))
    states = output_recovery.object_state(store, [x['hash'] for x in refs])
    for x in refs:
        st = states.get(x['hash']) or dict(available=False, bytes=None, error='missing')
        x.update(available=bool(st['available']), bytes=st.get('bytes'), error=st.get('error'))
    return refs


def recovery(store, s, root, now=None):
    """Read-only staged-output recovery plan for an assignment subtree.

    Per output: recorded stage/evidence/review/late/receipt hashes and whether each object is
    available and readable in the content store (hash-checked), disk state against the recorded
    expected bytes, pending review/approval status, independent integration eligibility and
    dependency order, and explicit guidance for complete, partial, not-started, interrupted and
    uncertain groups. Nothing is restored, re-applied, retried, approved, committed or rolled back;
    missing or stale bytes must be re-run or reconciled through the existing paths named per row.
    Existing preview/checklist keys and row shapes are unchanged.
    """
    rows, hits, current, now, group = _build(store, s, root, now)
    tasks = s.get('tasks') or {}
    jobs = (s.get('assets') or {}).get('jobs', {})
    items = defaultdict(list)
    for item in ((s.get('assets') or {}).get('items') or {}).values():
        items[item.get('job')].append(item)
    ids = [r['id'] for r in rows]
    idset, byrow = set(ids), {r['id']: r for r in rows}
    preds = {}
    for r in rows:
        if r['kind'] == 'file':
            t = tasks.get(r['id'], {})
            p = list(t.get('deps') or []) + list(t.get('children') or [])
            preds[r['id']] = [x for x in dict.fromkeys(p) if x in idset and x != r['id']]
        else:
            preds[r['id']] = []
    # Independent integration order: prerequisites (deps and helper children) before dependants,
    # files before linked media, then by path. Cycles fall back to stable discovery order.
    remaining, order = set(ids), []
    while remaining:
        ready = sorted((i for i in remaining if not any(p in remaining for p in preds[i])),
                       key=lambda i: (0 if byrow[i]['kind'] == 'file' else 1, byrow[i]['path'].casefold(), i))
        if not ready:
            order.extend(sorted(remaining))
            break
        order.extend(ready)
        remaining -= set(ready)
    rank = {x: n for n, x in enumerate(order)}
    plans = []
    for r in rows:
        refs = _objects_for(s, r, store, items, jobs)
        missing = sorted({x['role'] for x in refs if x['required'] and not x['available']})
        outcome, disk = r['outcome'], r['disk']
        disk_written, disk_unavailable = disk.startswith('written'), disk.startswith('unavailable')
        review_pending = bool(r['review']['pending']) or r['receipt']['kind'] == 'staged for review'
        if outcome == 'integrated':
            state, action = 'applied', 'none'
            text = ('Already applied; disk bytes match the recorded write. Nothing to re-apply.' if not missing else
                    'Already applied on disk, but a recorded evidence object is unavailable or corrupt; history '
                    'cannot be re-verified here. Keep the written file; do not treat the stored evidence as intact.')
        elif outcome == 'awaiting_review':
            if missing:
                state, action = 'needs_rerun', 'rerun'
                text = ('Staged bytes are unavailable or corrupt in the content store, so the pending review cannot '
                        'install them. Re-run via hads_amend redo (or a new reviewed request); nothing is restored.')
            elif disk.startswith(('occupied', 'externally changed')):
                state, action = 'blocked', 'resolve_conflict'
                text = 'A different file occupies the destination (' + disk.split(' · ')[0] + '). Review it; resolve through hads_amend or cancel before approval can install anything.'
            elif disk_unavailable:
                state, action = 'uncertain', 'inspect'
                text = 'Destination disk state is unavailable or being changed; inspect the workspace before reviewing.'
            else:
                state, action = 'ready_for_review', 'review_approve'
                text = ('Staged output bytes are available by hash and no destination conflict is recorded. The operator '
                        'can approve it through its own existing review (Monitor > Reviews or Media requests); approval '
                        'applies only this output. Nothing is auto-approved or re-applied here.')
        elif outcome == 'stale_original':
            if disk.startswith('externally changed'):
                state, action = 'needs_rerun', 'amend'
                text = ('Workspace file changed since Formics recorded it. A replacement or write refuses while it differs '
                        'from the recorded original; the operator reviews the workspace, then uses hads_amend redo or cancel. '
                        'No automatic restore or overwrite.')
            elif disk.startswith('missing since recorded write'):
                state, action = 'needs_rerun', 'amend'
                text = ('Recorded written file is missing from the workspace. Formics does not restore it automatically: '
                        'keep or reconcile backups separately, then use hads_amend redo to produce it again or cancel.')
            elif disk.startswith('occupied'):
                state, action = 'blocked', 'resolve_conflict'
                text = 'A file already exists where this output would be created. Review it; use hads_amend to redo/cancel or choose another path.'
            elif disk_unavailable:
                state, action = 'uncertain', 'inspect'
                text = 'Disk state is unavailable or being changed; inspect the workspace before deciding.'
            else:
                state, action = 'needs_rerun', 'amend'
                text = 'Recorded output no longer matches; after review use hads_amend redo or cancel.'
        elif outcome == 'failed':
            state, action = 'failed', 'amend'
            text = ('No usable output was produced. Use hads_amend to redo or cancel the assignment. A failed media '
                    'call may need operator release/reopen/replace in Media requests or a replacement via hads_asset.')
        elif outcome == 'unconfirmed':
            state, action = 'uncertain', 'reconcile'
            text = ('Interrupted or unconfirmed effect: reconcile in Media requests (release, reopen or stage a late '
                    'result) and refresh this plan before any retry. Nothing is retried or rolled back automatically.')
        elif outcome == 'collision':
            state, action = 'blocked', 'resolve_conflict'
            text = 'Path or directory collision with another owner. Resolve through hads_amend before review; nothing is written automatically.'
        elif outcome == 'blocked':
            state, action = 'blocked', 'unblock'
            text = ('Assignment is blocked on a question, capability or dependency; no staged output to recover. '
                    'Resolve through hads_answer, hads_capability_answer or hads_amend, then run again.')
        elif outcome in ('cancelled', 'declined', 'released'):
            state, action = 'not_applicable', 'none'
            text = ('No active output (' + outcome + '). ' + (
                'A stored late media result, if any, can only be staged by the operator in Media requests.'
                if r['kind'] == 'media' else 'Use hads_amend only if the work should be redone.'))
        elif outcome == 'pending':
            state, action = 'not_produced', 'none'
            text = ('Not produced yet; nothing to recover. Run normal dispatch when ready; if an attempt was '
                    'interrupted, reconcile it first.')
        else:
            state, action = 'uncertain', 'inspect'
            text = 'State not recognised; inspect before acting.'
        plans.append(dict(id=r['id'], kind=r['kind'], path=r['path'], operation=r['operation'], type=r['type'],
                          outcome=outcome, state=state, action=action, text=text, objects=refs,
                          missing_required=missing, objects_ok=not missing, disk=disk,
                          disk_matches=disk_written, disk_unavailable=disk_unavailable,
                          review_pending=review_pending, review_owner=r['review']['owner'],
                          review_rule=r['review']['rule'], receipt=r['receipt'], late=r.get('late', []),
                          order=rank[r['id']], depends_on=preds[r['id']],
                          independent_of_others=not preds[r['id']]))
    byid = {p['id']: p for p in plans}
    for p in plans:
        p['blocked_by_dependencies'] = [d for d in p['depends_on'] if byid[d]['state'] != 'applied']
        p['ready_now'] = p['state'] == 'ready_for_review' and not p['blocked_by_dependencies']
        p['eligible_independently'] = p['state'] == 'applied' or (p['state'] == 'ready_for_review' and not p['depends_on'])
        p['reapply'] = p['state'] == 'ready_for_review'
    counts = {sname: sum(1 for p in plans if p['state'] == sname) for sname in RECOVERY_STATES if any(p['state'] == sname for p in plans)}
    objects = {}
    for p in plans:
        for x in p['objects']:
            o = objects.setdefault(x['hash'], dict(hash=x['hash'], available=bool(x['available']), bytes=x.get('bytes'),
                                                   error=x.get('error'), roles=[]))
            if x['role'] not in o['roles']:
                o['roles'].append(x['role'])
    obj_rows = sorted(objects.values(), key=lambda o: (0 if o['available'] else 1, o['hash']))[:60]
    unconfirmed = [r['id'] for r in rows if r['outcome'] == 'unconfirmed' or r.get('late')]
    all_applied = bool(rows) and all(r['outcome'] == 'integrated' for r in rows)
    any_applied = any(r['outcome'] == 'integrated' for r in rows)
    any_staged = any(p['state'] == 'ready_for_review' for p in plans)
    any_needs_rerun = any(p['state'] == 'needs_rerun' for p in plans)
    any_state_bad = any(p['state'] in ('failed', 'blocked', 'uncertain') for p in plans)
    any_missing = any(p['missing_required'] for p in plans) or any(p['state'] == 'applied' and not p['objects_ok'] for p in plans)
    if all_applied and not any_missing:
        condition = 'complete'
    elif unconfirmed:
        condition = 'interrupted'
    elif any_missing:
        condition = 'uncertain'
    elif any_applied or any_staged:
        condition = 'partial'
    elif any_needs_rerun or any_state_bad:
        condition = 'uncertain'
    else:
        condition = 'not_started'
    guidance = dict(
        complete=dict(applies=bool(all_applied and not any_missing),
                      text='Every output is applied and matches the recorded bytes; recorded objects are available. Nothing to recover.'),
        partial=dict(applies=bool(not all_applied and not any_missing and (any_applied or any_staged)),
                     text='Some outputs are applied or ready for their own review and stay in place; held-back outputs are listed below. Apply or re-run each output individually through its existing review or hads_amend path; no group commit, rollback or automatic re-apply.'),
        not_started=dict(applies=bool(not all_applied and not any_applied and not any_staged and not any_missing
                                      and not any_needs_rerun and not unconfirmed and not any_state_bad),
                         text='No output is applied or waiting for review. Produce work through normal plan/run and review first; nothing to recover yet.'),
        interrupted=dict(applies=bool(unconfirmed),
                         text='An interrupted or unconfirmed call may have run and charged. Reconcile it in Media requests (release, reopen or stage a late result) and refresh this plan before any retry. Written outputs stay in place; no rollback or automatic retry.'),
        uncertain=dict(applies=bool(any_missing or any_needs_rerun or any_state_bad),
                       text='Recorded bytes are unavailable or corrupt, or an output is stale, failed, blocked or uncertain. Those outputs cannot be re-applied from stored evidence: after review re-run them via hads_amend redo (or a new reviewed request) or cancel; written originals are never restored or rolled back automatically.'))
    return dict(assignment=root, revision=current, generated=now, total=len(rows), condition=condition, counts=counts,
                applied=[p['id'] for p in plans if p['state'] == 'applied'],
                ready_for_review=[p['id'] for p in plans if p['state'] == 'ready_for_review'],
                ready_now=[p['id'] for p in plans if p['ready_now']],
                must_rerun=[p['id'] for p in plans if p['state'] == 'needs_rerun'],
                failed=[p['id'] for p in plans if p['state'] == 'failed'],
                blocked=[p['id'] for p in plans if p['state'] == 'blocked'],
                uncertain=[p['id'] for p in plans if p['state'] == 'uncertain'],
                not_produced=[p['id'] for p in plans if p['state'] == 'not_produced'],
                not_applicable=[p['id'] for p in plans if p['state'] == 'not_applicable'],
                reconcile=[r['id'] for r in rows if r['outcome'] == 'unconfirmed' or r.get('late')],
                objects=dict(total=len(objects), available=sum(1 for o in objects.values() if o['available']),
                             missing=sum(1 for o in objects.values() if not o['available']),
                             rows=obj_rows, truncated=len(objects) > 60),
                rows=plans, order=[dict(id=i, order=rank[i], depends_on=preds[i]) for i in order],
                actions=[dict(id=p['id'], state=p['state'], action=p['action'], text=p['text'], ready_now=p['ready_now'])
                         for p in plans if p['state'] not in ('applied', 'not_produced')],
                guidance=guidance, note=('Read-only staged-output recovery plan. Nothing is restored, re-applied, retried, '
                                         'approved, committed or rolled back; missing or stale bytes must be re-run or reconciled '
                                         'through the existing paths named per row.'), policy=POLICY, contract=list(CONTRACT))


def checklist(store, s, root, now=None):
    """Group review checklist: per-output explicit outcomes and partial-acceptance/interruption guidance."""
    rows, hits, current, now, group = _build(store, s, root, now)
    summary = _group(rows, hits, root, current, now)
    items = [dict(id=r['id'], kind=r['kind'], path=r['path'], operation=r['operation'], type=r['type'],
                  outcome=r['outcome'], can_accept=r['can_accept'], review_owner=r['review']['owner'],
                  review_rule=r['review']['rule'], receipt=r['receipt'], checks=r['checks'],
                  blocked_by=r['blocked_by'], late=r.get('late', [])) for r in rows[:80]]
    return dict(assignment=root, revision=current, generated=now, total=len(rows), truncated=len(rows) > 80,
                items=items, **summary, policy=POLICY)


def preview(store, s, root, *, offset=0, size=20, now=None):
    """Read-only preview page for the assignment subtree. Nothing is committed, written or rolled back."""
    require(type(offset) is int and offset >= 0 and type(size) is int and 1 <= size <= 50, 'Invalid preview page')
    rows, hits, current, now, group = _build(store, s, root, now)
    summary = _group(rows, hits, root, current, now)
    page = rows[offset:offset + size]
    brief = [dict(id=r['id'], kind=r['kind'], path=r['path'], operation=r['operation'], type=r['type'],
                  outcome=r['outcome'], review_owner=r['review']['owner'], receipt=r['receipt'])
             for r in rows[:80]]
    return dict(assignment=root, revision=current, generated=now, total=len(rows), records=page,
                next_offset=offset + size if offset + size < len(rows) else None,
                checklist=brief, checklist_truncated=len(rows) > 80, **summary, policy=POLICY)


def report(store, s, root, now=None):
    """Bounded plain-text preview for Monitor pages. Guidance only; no side effects."""
    p = preview(store, s, root, size=50, now=now)
    lines = [f"Delivery preview · assignment {root} · input snapshot {p['revision'][:12]}",
             f"Set outcome: {p['outcome']} · " + ', '.join(f"{k} {v}" for k, v in p['counts'].items() if v),
             'Each output is reviewed and applied separately. No group commit and no rollback.']
    for r in p['records']:
        lines.append(f"  {r['outcome']} · {r['kind']} · {r['path']} · {r['operation']}/{r['type']} · review: {r['review']['owner']} · receipt: {r['receipt']['kind']}")
        for c in r['checks']:
            if c['ok'] is not True:
                lines.append(f"    check {c['name']}: {'ok' if c['ok'] else 'unknown' if c['ok'] is None else 'FAILED'} · {c['detail']}")
        for c in r.get('collisions', []):
            lines.append('    collision · ' + c['reason'])
    if p['partial']['available']:
        lines.append('Partial acceptance · ' + p['partial']['text'])
    if p['interruption']['applicable']:
        lines.append('Interruption · ' + p['interruption']['text'])
    for line in p['recovery_contract']:
        lines.append('  Contract · ' + line)
    rec = recovery(store, s, root, now=now)
    lines.extend(['', f"Staged-output recovery plan · condition {rec['condition']} · objects "
                      f"{rec['objects']['available']} of {rec['objects']['total']} available"])
    for row in rec['rows']:
        lines.append(f"  {row['state']} · {row['id']} · {row['path']} · order {row['order']} · {row['text'][:200]}")
        if row['missing_required']:
            lines.append('    missing objects · ' + ', '.join(row['missing_required']))
    lines.append('  Recovery · ' + rec['guidance'][rec['condition']]['text'])
    for line in rec['contract']:
        if line.startswith('Recovery'):
            lines.append('  Recovery contract · ' + line)
    return '\n'.join(lines)
