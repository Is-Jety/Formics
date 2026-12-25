"""Bounded lead recovery view: active managers, blockers and pending changes with source pointers.

Read only. A replacement lead or the current lead gets a bounded index of what is active, what
waits on the operator, the lead or a manager, and what changes are pending, each with a pointer
into the ledger and the existing surface that decides it. It never approves, amends, resumes,
retires or changes authority; the existing pages and hads_* tools keep their own checks.

manager_closeout() reuses hierarchy.closeout() (the recorded `retirement` plus current position).
Attention groups supply the operator queue and routed() the technical/delegated items owned by the
responsible role, so a lead sees both without technical questions leaking into Needs you."""
import time
from . import amend, assets, attention, capabilities, design, hierarchy, planning, questions, reviews

MAX_MANAGERS = 12
MAX_BLOCKERS = 16
MAX_PENDING = 20
MAX_QUEUE = 12


def _counts(s):
    c = {}
    for t in (s.get('tasks') or {}).values():
        if isinstance(t, dict):
            c[t.get('status', '?')] = c.get(t.get('status', '?'), 0) + 1
    return c


def _manager_rows(s):
    tasks = s.get('tasks') or {}
    active = []
    for k, t in sorted(tasks.items()):
        if not isinstance(t, dict) or t.get('role') != 'manager' or t.get('retired'):
            continue
        children = [tasks[c] for c in (t.get('children') or []) if c in tasks]
        outstanding = [dict(id=c['id'], path=c.get('path', ''), status=c.get('status', ''),
                            reason=str(c.get('reason') or '')[:160]) for c in children
                       if c.get('status') not in hierarchy.TERMINAL]
        holding = [q['id'] for q in (s.get('questions') or {}).values()
                   if q.get('holder') == k and q.get('status') in ('ready', 'running', 'open')]
        pending = [key for key, r in (s.get('reviews') or {}).items()
                   if r.get('decision') == 'pending' and r.get('task') in (t.get('children') or [])]
        dept = t.get('department') if isinstance(t.get('department'), dict) else None
        active.append(dict(id=k, path=t.get('path'), status=t.get('status'), depth=t.get('depth'),
                           department=(dept or {}).get('name'), budget=(dept or {}).get('budget'),
                           helpers=len(t.get('children') or []), outstanding=outstanding[:8],
                           outstanding_count=len(outstanding), holding_questions=holding[:6],
                           pending_reviews=pending[:6], reason=str(t.get('reason') or '')[:160],
                           closeout=None,
                           historical_closeouts=len(t.get('closeout_history') or [])
                                                 + (1 if t.get('closeout') else 0),
                           source='tasks.' + k))
    closed = []
    for k, t in sorted(tasks.items()):
        if isinstance(t, dict) and t.get('role') == 'manager' and t.get('retired'):
            closed.append(dict(id=k, path=t.get('path'), status=t.get('status'), retired_at=t.get('retired'),
                               retirement=t.get('retirement'),
                               closeout=(t.get('closeout') if isinstance(t.get('closeout'), dict) else None),
                               closeout_history=len(t.get('closeout_history') or []),
                               source='tasks.' + k + '.retirement'))
    return active[:MAX_MANAGERS], len(active), closed[-4:], len(closed)


def _blockers(s):
    out = []
    try:
        groups = attention.groups(s)
    except Exception:
        groups = []
    for g in groups[:MAX_BLOCKERS]:
        out.append(dict(role='operator', kind=g['kind'], id=g['id'], count=g['count'],
                        text=str(g.get('text') or '')[:200], where=g.get('where'), affected_count=g.get('affected_count'),
                        source='attention:' + str(g['id'])))
    try:
        routed = attention.routed(s)
    except Exception:
        routed = []
    for r in routed[:8]:
        out.append(dict(role=r['role'], kind=r['kind'], id=r['id'], text=str(r.get('text') or '')[:200],
                        where=r.get('where'), action=r.get('action'), source='attention.routed:' + str(r['id'])))
    for k, t in sorted((s.get('tasks') or {}).items()):
        if isinstance(t, dict) and t.get('status') == 'failed':
            out.append(dict(role='lead', kind='failed-task', id=k,
                            text=(str(t.get('path') or k) + ' · ' + str(t.get('reason') or 'failed')[:160]),
                            where='Tasks', source='tasks.' + k))
    try:
        from . import followup
        for u in followup.uncertain(s)[:6]:
            kind = u.get('kind')
            out.append(dict(role=('operator' if kind in ('hold', 'asset-job') else 'lead'), kind='hold',
                            id=u.get('id'), text=str(u.get('text') or '')[:160], where='Overview',
                            source='hold:' + str(kind) + ':' + str(u.get('id'))))
    except Exception:
        pass
    return out[:MAX_BLOCKERS], len(out)


def _pending(s):
    out = []
    for k, a in amend.pending(s).items():
        out.append(dict(kind='amendment', id=k, text=str(a.get('summary') or '')[:180], role='operator',
                        counts=dict(add=len(a.get('add') or []), cancel=len(a.get('cancel') or []),
                                    redo=len(a.get('redo') or [])),
                        where='Monitor > Design', source='build.amendments.' + k, created=a.get('created')))
    for k, p in design.pending(s).items():
        out.append(dict(kind='design', id=k, text=str(p.get('summary') or '')[:180], role='operator',
                        sections=[c.get('section') for c in (p.get('changes') or []) if isinstance(c, dict)],
                        where='Monitor > Design', source='design.proposals.' + k, created=p.get('created')))
    for k, b in design.pending_baselines(s).items():
        out.append(dict(kind='baseline', id=k, text=('Baseline ' + str(b.get('number')) + ' · '
                                                    + str(b.get('summary') or '')[:140]), role='operator',
                        where='Monitor > Design', source='design.baselines.' + k, created=b.get('created')))
    for k, r in reviews.pending(s).items():
        delegated = bool(r.get('delegated'))
        role, where = ('lead' if delegated else 'operator'), 'Monitor > Reviews'
        if delegated:
            try:
                from . import review_policy
                mgr = review_policy.manager(s, (s.get('tasks') or {}).get(r.get('task')) or {})
                if mgr:
                    role = 'manager:' + mgr['id']
            except Exception:
                pass
        out.append(dict(kind='review', id=k, text=('Review ' + str(r.get('path')) + ' · '
                                                   + str(r.get('reason') or '')[:140]), role=role, where=where,
                        task=r.get('task'), delegated=delegated, source='reviews.' + k, created=r.get('created')))
    for k, i in assets.pending(s).items():
        out.append(dict(kind='media-result', id=k, text=('Media ' + str(i.get('type')) + ' for '
                                                         + str(i.get('target'))[:140]), role='operator',
                        where='Monitor > Reviews', source='assets.items.' + k, created=i.get('created')))
    for k, q in questions.view(s).items():
        if q.get('status') in ('open', 'ready', 'running'):
            holder = q.get('holder') or 'lead'
            if q.get('scope') == 'creative' and holder == 'lead' and q.get('status') == 'open':
                role = 'operator'
            else:
                role = 'lead' if holder == 'lead' else 'manager:' + str(holder)
            out.append(dict(kind='question', id=k, text=(str(q.get('scope')) + ' question from '
                                                         + str(q.get('task')) + ' · ' + str(q.get('question') or '')[:140]),
                            role=role, where='Media requests' if q.get('scope') == 'media' else 'Questions',
                            task=q.get('task'), source='questions.' + k, created=q.get('created')))
    for k, r in capabilities.view(s)['requests'].items():
        if r.get('status') in ('open', 'escalated'):
            role = 'lead' if r.get('status') == 'open' else 'operator'
            out.append(dict(kind='capability', id=k, text=(str(r.get('name')) + ' · '
                                                           + str(r.get('why') or '')[:140]), role=role,
                            status=r.get('status'), media=bool(r.get('media')),
                            where='Media requests' if r.get('media') else 'Monitor > Tools',
                            source='capabilities.requests.' + k, created=r.get('created')))
    for k, j in planning.jobs(s).items():
        if j.get('status') in ('ready', 'running', 'blocked', 'done') and j.get('status') != 'done':
            out.append(dict(kind='planning', id=k, text=(str(j.get('kind')) + ' ' + str(j.get('status')) + ' · '
                                                         + str(j.get('brief') or '')[:140]),
                            role=('lead' if j.get('status') != 'blocked' else 'operator'),
                            where='Monitor > Design', source='design.jobs.' + k, created=j.get('created')))
    out.sort(key=lambda x: x.get('created') or 0)
    return out[:MAX_PENDING], len(out)


def view(s):
    """Bounded read-only recovery index for the current or a replacement lead."""
    active, active_total, closed, closed_total = _manager_rows(s)
    blockers, blocker_total = _blockers(s)
    pending, pending_total = _pending(s)
    run = ((s.get('build') or {}).get('auto') or {}).get('run') or {}
    try:
        from . import followup, succession
        work = followup.pending_work(s)
        epoch = succession.epoch(s)
    except Exception:
        work, epoch = dict(count=0), 0
    lead = s.get('lead') or {}
    n_op = sum(1 for b in blockers if b['role'] == 'operator')
    n_lead = sum(1 for b in blockers if b['role'] == 'lead' or str(b['role']).startswith('manager:'))
    hint = []
    if n_op:
        hint.append(f'{n_op} operator decision(s) wait in Needs you; relay them or recheck a pending receipt.')
    if n_lead:
        hint.append(f'{n_lead} blocker(s) belong to the lead or a manager; handle them in the named surface.')
    if work.get('count'):
        hint.append(f"{work['count']} ready item(s) can proceed; use hads_run (auto-resume stays opt-in) or preview one task.")
    if not hint:
        hint.append('No ready work or blockers recorded; continue the conversation or plan changes.')
    try:
        routes = questions.trace_brief(questions.route_trace(s), limit=4)
    except Exception:
        routes = dict(read_only=True, total=0, shown=0, truncated=False, mode='active', questions=[],
                      rules='nearest eligible ancestor manager by eligible()/route(); creative reaches the operator (lead)',
                      note='Route trace unavailable for this legacy or malformed state.')
    return dict(project=s.get('name'), title=(s.get('build') or {}).get('title'), goal=str(s.get('goal') or '')[:300],
                lead=dict(epoch=epoch, host=lead.get('host'), claimed=lead.get('claimed')),
                run=dict(state=run.get('state'), reason=str(run.get('reason') or '')[:200], run_id=run.get('run_id'),
                         only=run.get('only') or run.get('pending_only'),
                         auto_resume_held=bool(run.get('hold_resume') or run.get('client_pause'))),
                counts=_counts(s),
                managers=dict(active=active, active_total=active_total, closed=closed, closed_total=closed_total),
                blockers=dict(rows=blockers, shown=len(blockers), total=blocker_total),
                pending=dict(rows=pending, shown=len(pending), total=pending_total),
                question_routes=routes, ready=work, next=hint, read_only=True,
                note=('Bounded read-only recovery index. Each row names its ledger source and the existing surface '
                      'that decides it; nothing is approved, amended, resumed or retired by reading this view.'))


def manager_closeout(s, task_id):
    """Read-only close-out summary for one manager assignment (hierarchy.closeout)."""
    return hierarchy.closeout(s, task_id)


def explain(v):
    """Bounded plain text for a lead tool or Monitor page."""
    lines = [f"Recovery view · {v.get('project')} · {v.get('title')} · lead epoch {(v.get('lead') or {}).get('epoch')}"
             + (f" ({v['lead']['host']})" if (v.get('lead') or {}).get('host') else '')]
    r = v.get('run') or {}
    lines.append(f"Run: {r.get('state')}" + (f" · {r['reason']}" if r.get('reason') else '')
                 + (f" · one-file {r['only']}" if r.get('only') else '')
                 + (' · auto-resume held' if r.get('auto_resume_held') else ''))
    lines.append('Assignments: ' + ', '.join(f"{k} {n}" for k, n in sorted((v.get('counts') or {}).items())))
    ms = v.get('managers') or {}
    lines.append(f"Active managers ({ms.get('active_total', 0)}, showing {len(ms.get('active') or [])}):")
    for m in ms.get('active') or []:
        lines.append(f"  {m['id']} ({m['path']}) · {m['status']} · {m['helpers']} helper(s): "
                     f"{m['outstanding_count']} outstanding"
                     + (f" · dept {m['department']}" if m.get('department') else '')
                     + (f" · holding {len(m['holding_questions'])} question(s)" if m.get('holding_questions') else '')
                     + (f" · {m['historical_closeouts']} historical close-out note(s)" if m.get('historical_closeouts') else '')
                     + f" · source {m['source']}")
    if not ms.get('active'):
        lines.append('  none')
    if ms.get('closed'):
        lines.append(f"Closed out ({ms.get('closed_total', 0)}): ")
        for c in ms['closed']:
            co = c.get('closeout') if isinstance(c.get('closeout'), dict) else None
            lines.append(f"  {c['id']} ({c.get('path')}) · source {c.get('source')}"
                         + (f" · recorded close-out by {co.get('by')}: {co.get('note')}" if co else
                            (' · no recorded close-out note' + (f" ({c.get('closeout_history')} earlier kept)" if c.get('closeout_history') else '')))
                         + (f" · {c.get('closeout_history')} earlier note(s) in closeout_history" if co and c.get('closeout_history') else ''))
    qr = v.get('question_routes') or {}
    if qr.get('total'):
        lines.append(f"Question routing ({qr.get('total')} active/routed, showing {qr.get('shown')}):")
        for q in qr.get('questions') or []:
            lines.append(f"  {str(q.get('id'))[:12]} {q.get('kind')}/{q.get('scope')} from {q.get('task')} · {q.get('status')} → holder {q.get('holder')}"
                         + (' (eligible)' if q.get('holder_eligible') else ' (' + str(q.get('holder_reason') or '') + ')')
                         + f" · nearest eligible {q.get('nearest_eligible')} · next if ineligible {q.get('next_if_ineligible')}"
                         + (' · holder is stale' if q.get('stale_holder') else '')
                         + (' · reaches the operator' if q.get('human_required') else ''))
            for x in q.get('skipped') or []:
                lines.append(f"      skipped {x.get('id')}: {x.get('reason')}"
                             + (' [tried]' if x.get('tried') else '') + (' [current]' if x.get('current') else ''))
    lines.append(f"Blockers ({v['blockers']['total']}, showing {v['blockers']['shown']}):")
    for b in (v.get('blockers') or {}).get('rows') or []:
        lines.append(f"  [{b['role']}] {b['kind']} {str(b.get('id'))[:24]} · {b['text']} · {b.get('where')} · {b['source']}")
    lines.append(f"Pending changes ({v['pending']['total']}, showing {v['pending']['shown']}):")
    for c in (v.get('pending') or {}).get('rows') or []:
        lines.append(f"  [{c['role']}] {c['kind']} {str(c.get('id'))[:24]} · {c['text']} · {c.get('where')} · {c['source']}")
    for n in v.get('next') or []:
        lines.append('Next: ' + n)
    lines.append(v.get('note', ''))
    return '\n'.join(lines)
