"""Everything waiting for the operator, derived from the ledger. Read only. 3.20.0.

Each row names where the decision is made. The view never acts; the existing pages and windows keep
their own checks.

Also, still read only:
  - items() is the flat operator queue. A pending/interrupted resume receipt (receipts.pending) is
    listed as kind 'resume' so an unconfirmed decision is discoverable on reopen.
  - groups() folds related rows by underlying decision with a count, affected work and a link to
    the existing authority surface. Independent decisions stay in separate groups. Only rows that
    need an operator decision are included; technical questions and delegated reviews go through
    routed() to the responsible lead or manager instead.
"""
from . import amend, assets, capabilities, design, looks, media_requests, questions, reviews, sounds, stages

WHERE = {'step': 'Monitor > Home', 'review': 'Monitor > Reviews', 'look': 'Monitor > Reviews', 'sounds': 'Monitor > Reviews', 'media-result': 'Monitor > Reviews',
         'design': 'Monitor > Design', 'baseline': 'Monitor > Design', 'amendment': 'Monitor > Design',
         'capability': 'Monitor > Tools', 'tool': 'Monitor > Tools', 'media-request': 'Media requests', 'question': 'Questions',
         'run': 'Ask the lead (hads_run)', 'resume': 'Monitor > Home > Run details'}
ORDER = list(WHERE)
WINDOWS = {'media-request': ('media_ui', 'MediaRequests'), 'question': ('questions_ui', 'Questions')}
PAGES = {'step': 'Home', 'review': 'Reviews', 'look': 'Reviews', 'sounds': 'Reviews', 'media-result': 'Reviews', 'design': 'Design', 'baseline': 'Design',
         'amendment': 'Design', 'capability': 'Tools', 'tool': 'Tools', 'run': 'Lead', 'resume': 'Overview'}
WORK_CAP = 12


def items(s, rows=None, events=None):
    out = [dict(kind='step', id=k, text=stages.STEPS[k][0]+' · '+stages.STEPS[k][3]) for k in stages.waiting(s)]
    for k, r in reviews.pending(s).items():
        if r.get('delegated'):
            continue
        out.append(dict(kind='review', id=k, text=f"File {r.get('path') or r.get('task')} · {r.get('reason', '')[:120]}"))
    for k in looks.yours(s):
        out.append(dict(kind='look', id=k, text='Design pictures · '+looks.view(s)['groups'][k]['question'][:160]))
    for k in [] if looks.with_lead(s) else sounds.waiting(s):
        out.append(dict(kind='sounds', id=k, text='Sounds to listen to · '+sounds.view(s)[k]['title']))
    for k, i in assets.pending(s).items():
        out.append(dict(kind='media-result', id=k, text=f"Media result {i['type']} for {i['target']}"))
    for k, p in design.pending(s).items():
        out.append(dict(kind='design', id=k, text='Design proposal · ' + str(p.get('summary', ''))[:160]))
    for k, b in design.pending_baselines(s).items():
        out.append(dict(kind='baseline', id=k, text='Design baseline for approval'))
    for k, a in amend.pending(s).items():
        out.append(dict(kind='amendment', id=k, text='Plan amendment · ' + a['summary'][:160]))
    for k, r in capabilities.view(s)['requests'].items():
        if r['status'] == 'escalated' and not r.get('operator_note'):
            out.append(dict(kind='capability', id=k, text=f"{r['name']} · {r['why'][:140]}"))
    for k, r in (s.get('tool_requests') or {}).items():
        if r.get('state') in ('needs_choice', 'needs_approval'):
            out.append(dict(kind='tool', id=k, text=f"{r.get('name')} · {str(r.get('why') or '')[:140]}"))
    for row in (media_requests.rows(s) if rows is None else rows):
        if row['actions'] and row['state'] != 'open':      # open requests wait for the lead first
            out.append(dict(kind='media-request', id=row['key'],
                            text=f"{row['state']} · {row['tool']} {row['operation']} → {row['path']}"))
    for q in questions.view(s).values():
        # Technical questions are the lead's to answer; creative ones are listed because creative
        # control is the user's, even though the lead relays the answer.
        if q['status'] == 'open' and q['holder'] == 'lead' and q['scope'] == 'creative':
            out.append(dict(kind='question', id=q['id'],
                            text=f"Creative question from {q['task']} (lead holds it) · {q['question'][:140]}"))
    run = (s.get('build') or {}).get('auto', {}).get('run', {})
    if run.get('state') == 'stopped' and run.get('reason') and 'budget' in run['reason'].lower():
        out.append(dict(kind='run', id='run', text='Run stopped · ' + run['reason'][:200]))
    from . import receipts
    for r in receipts.pending(s, events):
        out.append(dict(kind='resume', id=r['id'],
                        text=('Resume after ' + str(r['kind']).removesuffix(' decision') + ' decision not confirmed. '
                              + str(r.get('next') or ''))[:200]))
    out.sort(key=lambda x: ORDER.index(x['kind']))
    for x in out:
        x['where'] = WHERE[x['kind']]
    return out


def counts(s, rows=None, events=None):
    c = {}
    for x in items(s, rows, events):
        c[x['kind']] = c.get(x['kind'], 0) + 1
    return c


def routed(s):
    """Items owned by a responsible lead or manager rather than the operator. Read only.

    Technical (and media) worker questions wait on the nearest eligible manager or the lead;
    delegated reviews wait on the lead or the helper's manager; open capability requests wait on
    the lead. Creative operator decisions stay in items() and never appear here."""
    from . import review_policy
    out = []
    for q in questions.view(s).values():
        if q.get('status') not in ('open', 'ready', 'running'):
            continue
        if q.get('status') == 'open' and q.get('holder') == 'lead' and q.get('scope') == 'creative':
            continue
        holder = q.get('holder') or 'lead'
        out.append(dict(kind='question', id=q.get('id'), task=q.get('task'), scope=q.get('scope'),
                        role='lead' if holder == 'lead' else 'manager:' + str(holder),
                        where='Media requests' if q.get('scope') == 'media' else 'Questions',
                        text=('Technical' if q.get('scope') != 'creative' else 'Creative') + ' question from '
                             + str(q.get('task')) + ' → ' + ('the lead' if holder == 'lead' else 'manager ' + str(holder))
                             + ' · ' + str(q.get('question', ''))[:140],
                        action='hads_answer' if holder == 'lead' else 'manager answer'))
    for k, r in reviews.pending(s).items():
        if not r.get('delegated'):
            continue
        t = (s.get('tasks') or {}).get(r['task']) or {}
        try:
            mgr = review_policy.manager(s, t)
        except Exception:
            mgr = None
        out.append(dict(kind='review', id=k, task=r.get('task'), path=r.get('path'),
                        role='manager:' + mgr['id'] if mgr else 'lead', where='Monitor > Reviews',
                        text='Delegated review of ' + str(r.get('path')) + ' → '
                             + ('manager ' + mgr['id'] if mgr else 'the lead') + ' · ' + str(r.get('reason', ''))[:120],
                        action='manager review' if mgr else 'hads_review'))
    for k, r in capabilities.view(s)['requests'].items():
        if r.get('status') == 'open':
            out.append(dict(kind='capability', id=k, role='lead', where='Monitor > Tools',
                            text=str(r.get('name')) + ' · ' + str(r.get('why', ''))[:140] + ' → lead',
                            action='hads_capability_answer'))
    order = ['question', 'review', 'capability']
    out.sort(key=lambda x: (order.index(x['kind']) if x['kind'] in order else len(order), str(x.get('id'))))
    return out[:24]


# ---------------------------------------------------------------- affected work (read only)


def _task_work(s, key, why, path=None, state=None, work=None, total=None):
    t = (s.get('tasks') or {}).get(key)
    work.append(dict(id=key, path=path if path is not None else str((t or {}).get('path') or ''),
                     state=state if state is not None else str((t or {}).get('status') or 'missing'), why=why))
    return total + 1 if total is not None else 1


def _dependents(s, key, why, work, total):
    for j, u in (s.get('tasks') or {}).items():
        if j != key and key in (u.get('deps') or []) and u.get('status') not in ('verified', 'cancelled'):
            _task_work(s, j, why, work=work, total=total)
            total += 1
    return total


def affected(s, row):
    """Work an attention row would unblock or affect, plus scope identifiers. Read only, bounded."""
    kind, ident = row['kind'], row.get('id')
    tasks = s.get('tasks') or {}
    work, scope, total = [], [], 0

    def add(k, why, path=None, state=None):
        nonlocal total
        if k:
            _task_work(s, k, why, path, state, work)
            total += 1

    if kind == 'review':
        r = reviews.pending(s).get(ident) or {}
        k = r.get('task')
        if k:
            add(k, 'under review')
            total = _dependents(s, k, 'waiting on ' + str(k), work, total)
            scope.append(str(r.get('path') or ''))
    elif kind == 'media-result':
        i = assets.view(s).get('items', {}).get(ident) or {}
        j = assets.view(s).get('jobs', {}).get(i.get('job')) or {}
        target = i.get('target') or {}
        if 'path' in target:
            scope.append(str(target['path']))
            k = j.get('assignment')
            if k:
                add(k, 'media result for ' + str(target['path']))
            else:
                work.append(dict(id=str(j.get('id') or i.get('job') or ''), path=str(target['path']),
                                 state=str(i.get('decision') or 'pending'), why='awaiting media review'))
                total += 1
        elif 'section' in target:
            scope.append(str(target['section']))
            k = j.get('assignment')
            if k:
                add(k, 'media result for ' + str(target['section']))
            for jid, u in tasks.items():
                if target['section'] in (u.get('refs') or {}):
                    add(jid, 'cites ' + str(target['section']))
    elif kind == 'design':
        p = design.view(s).get('proposals', {}).get(ident) or {}
        secs = [c.get('section') for c in p.get('changes', []) if c.get('section')]
        scope.extend(secs)
        for jid, u in tasks.items():
            hit = [x for x in (u.get('refs') or {}) if x in secs]
            if hit:
                add(jid, 'cites ' + ', '.join(hit[:3]))
    elif kind == 'baseline':
        b = design.view(s).get('baselines', {}).get(ident) or {}
        scope.extend(list((b.get('sections') or {}).keys()))
        for jid, u in tasks.items():
            refs = sorted((u.get('refs') or {}).keys())
            if refs:
                add(jid, 'cites ' + ', '.join(refs[:3]))
    elif kind == 'amendment':
        a = amend.view(s).get(ident) or {}
        for x in a.get('add', []):
            if isinstance(x, dict):
                add(x.get('id'), 'added', path=str(x.get('path') or ''), state='ready')
        for r in a.get('redo', []):
            add(r.get('task'), 'redo')
        for k in a.get('cancel', []):
            add(k, 'cancel')
        for e in a.get('departments', []):
            add(e.get('task'), 'department ' + str((e.get('department') or {}).get('name', '')))
    elif kind == 'capability':
        r = capabilities.view(s).get('requests', {}).get(ident) or {}
        for origin in r.get('tasks', []):
            if isinstance(origin, str) and origin.startswith('design:'):
                from . import planning
                j = planning.jobs(s).get(origin[7:]) or {}
                work.append(dict(id=origin, path='design/' + str(j.get('section') or origin[7:]) + '.md',
                                 state=str(j.get('status') or 'unknown'), why='requested ' + str(r.get('name', ''))))
                total += 1
            else:
                add(origin, 'requested ' + str(r.get('name', '')))
        scope.append(str(r.get('name', '')))
    elif kind == 'media-request':
        try:
            rows = media_requests.rows(s)
        except Exception:
            rows = []
        rr = next((x for x in rows if x.get('key') == ident), None)
        if rr:
            scope.append(str(rr.get('path') or ''))
            k = rr.get('task')
            if k:
                add(k, 'media request ' + str(rr.get('state') or ''))
        elif str(ident).startswith('request:'):
            r = capabilities.view(s).get('requests', {}).get(str(ident)[8:]) or {}
            for origin in r.get('tasks', []):
                add(origin, 'media request')
    elif kind == 'question':
        q = questions.view(s).get(ident) or {}
        k = q.get('task')
        if k:
            add(k, 'asked question')
            total = _dependents(s, k, 'waiting on ' + str(k), work, total)
        scope.append(str(q.get('scope') or ''))
    elif kind == 'run':
        for jid, u in tasks.items():
            if u.get('status') == 'ready':
                add(jid, 'ready')
    elif kind == 'resume':
        for jid, u in tasks.items():
            if u.get('status') == 'ready':
                add(jid, 'ready to resume')
    seen, out = set(), []
    for w in work:
        k = w.get('id') or (w.get('path'), w.get('why'))
        if k in seen:
            continue
        seen.add(k)
        out.append(w)
    return dict(work=out[:WORK_CAP], count=len(out), scope=[x for x in scope if x][:8])


# ---------------------------------------------------------------- groups


def _group_key(r):
    kind, ident = r['kind'], str(r.get('id') or '')
    if kind == 'capability':
        return ('request', ident)
    if kind == 'media-request':
        if ident.startswith('request:'):
            return ('request', ident[8:])
        return ('media-job', ident[5:] if ident.startswith('job:') else ident)
    return (kind, ident)


def _link(its):
    for r in its:
        if r['kind'] in WINDOWS:
            module, cls = WINDOWS[r['kind']]
            return dict(kind='window', module=module, cls=cls, page=None, id=r.get('id'),
                        label=WHERE[r['kind']])
    page = PAGES.get(its[0]['kind'])
    if page:
        return dict(kind='page', module=None, cls=None, page=page, id=its[0].get('id'),
                    label=WHERE[its[0]['kind']])
    return None


def groups(s, rows=None, events=None):
    """Operator items folded by underlying decision: count, affected work and a link.

    Only related rows for one underlying decision share a group (for example an escalated
    capability request and the manager's media proposal for the same request). Different reviews,
    questions, design proposals or amendments stay independent even on the same task."""
    flat = items(s, rows, events)
    buckets, order = {}, []
    for r in flat:
        key = _group_key(r)
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(r)
    out = []
    for key in order:
        its = buckets[key]
        primary = its[0]
        work, scope, seen = [], [], set()
        for r in its:
            a = affected(s, r)
            for w in a['work']:
                wk = w.get('id') or (w.get('path'), w.get('why'))
                if wk not in seen:
                    seen.add(wk)
                    work.append(w)
            for x in a['scope']:
                if x not in scope:
                    scope.append(x)
        link = _link(its)
        text = primary['text'] if len(its) == 1 else primary['text'] + f" (+{len(its) - 1} related)"
        where = WHERE[primary['kind']]
        if link and link['kind'] == 'window':
            where = link['label']
        out.append(dict(id=(('request:' + key[1]) if key[0] == 'request' else primary['id']), kind=primary['kind'],
                        where=where, count=len(its), items=its, text=text[:200], affected=work[:WORK_CAP],
                        affected_count=len(work), scope=scope[:8], link=link, responsible='operator'))
    return out
