"""Dynamic hierarchy bookkeeping. Controller code only, no model calls.

A worker becomes a manager only when it splits its file into helpers (or the lead plans children). Each
helper's outcome is delivered once to its parent as an event. A manager retires when its own file is
verified and every helper is closed; its slot was already released after each call, so retirement only
records the end of its subtree. Independent branches never wait on another branch's manager.

3.17.0 (UNTESTED): a manager is a temporary role. While active and authorized (manager_questions limit) it
answers technical questions from its subtree (hads/questions.py). Retirement records what the subtree
produced and how many questions the manager settled; questions it still held move to the next ancestor
manager or the lead. Reopening (amendment, redo) moves the retirement record into retirement_history.
"""
import re
import time

TERMINAL = ('verified', 'failed', 'cancelled')
MAX_EVENTS = 32
MAX_CLOSEOUT = 500          # characters in one recorded manager close-out note
MAX_CLOSEOUT_HISTORY = 8    # earlier notes kept per manager (bounded)


def update(s):
    tasks = s['tasks']
    for t in tasks.values():
        parent = tasks.get(t.get('parent') or '')
        if not parent or t['status'] not in TERMINAL:
            continue
        seen = parent.setdefault('events', [])
        if any(e['child'] == t['id'] and e['state'] == t['status'] and e.get('attempt') == t['attempt'] for e in seen):
            continue
        seen.append(dict(child=t['id'], path=t['path'], state=t['status'], attempt=t['attempt'],
                         reason=(t.get('reason') or '')[:200], at=time.time()))
        del seen[:-MAX_EVENTS]
    for t in tasks.values():
        if t.get('role')=='manager' and t.get('retired') and (t['status']!='verified'
                or any(tasks[c]['status'] not in TERMINAL for c in t['children'])):
            t.setdefault('retirement_history',[]).append(t.pop('retirement', None) or t['retired'])
            t.pop('retired')
            # A recorded close-out note is historical once the manager reopens.
            if t.get('closeout'):
                history=t.setdefault('closeout_history',[])
                history.append(t.pop('closeout'))
                del history[:-MAX_CLOSEOUT_HISTORY]
        if (t.get('role') == 'manager' and not t.get('retired') and t['status'] == 'verified'
                and all(tasks[c]['status'] in TERMINAL for c in t['children'])):
            t['retired'] = time.time()
            outcome = {}
            for c in t['children']:
                outcome[tasks[c]['status']] = outcome.get(tasks[c]['status'], 0) + 1
            qs = s.get('questions') or {}
            t['retirement'] = dict(at=t['retired'], helpers=outcome,
                                   answered=sum(q.get('answered_by') == t['id'] for q in qs.values()),
                                   escalated=sum(t['id'] in q['route'][:-1] for q in qs.values()))
    from . import questions
    questions.maintain(s)


def summary(s):
    tasks = s['tasks'].values()
    managers = [t for t in tasks if t.get('role') == 'manager']
    return dict(managers_active=sum(not t.get('retired') for t in managers),
                managers_retired=sum(bool(t.get('retired')) for t in managers),
                max_depth=max((t['depth'] for t in tasks), default=0),
                helpers=sum(t.get('role') == 'helper' for t in tasks),
                managers=[dict(id=t['id'], path=t['path'], status=t['status'], retired=bool(t.get('retired')),
                               open_helpers=sum(s['tasks'][c]['status'] not in TERMINAL for c in t['children']),
                               holding=sum(q['holder'] == t['id'] and q['status'] in ('ready', 'running')
                                           for q in (s.get('questions') or {}).values()),
                               retirement=t.get('retirement'))
                          for t in managers][-16:])


def events_for_prompt(t):
    """Helper outcomes for the parent's own request, newest per child."""
    latest = {}
    for e in t.get('events', []):
        latest[e['child']] = e
    return [f"- {e['path']}: {e['state']}" + (f" ({e['reason']})" if e['reason'] and e['state'] != 'verified' else '')
            for e in sorted(latest.values(), key=lambda e: e['path'])]


def closeout(s, task_id):
    """Read-only close-out summary for one manager assignment.

    The recorded close-out is update()'s `retired` + `retirement` record (written once when the
    manager's own file is verified and every helper is terminal). This returns that record plus
    the current position: helpers by outcome, outstanding work, questions held/routed/answered,
    pending subtree reviews and the department envelope. It never retires, reopens or edits
    anything; a manager that is not finished yet says why."""
    from .workspace import require
    tasks = s.get('tasks') or {}
    t = tasks.get(task_id)
    require(t is not None, 'Unknown manager assignment')
    require(t.get('role') == 'manager' or t.get('children'), 'Only a manager assignment has a close-out')
    children = t.get('children') or []
    helpers = []
    for c in children:
        h = tasks.get(c)
        if h is not None:
            helpers.append(dict(id=c, path=h.get('path', ''), status=h.get('status', ''),
                                reason=str(h.get('reason') or '')[:160], retired=bool(h.get('retired'))))
    outcome = {}
    for h in helpers:
        outcome[h['status']] = outcome.get(h['status'], 0) + 1
    outstanding = [h for h in helpers if h['status'] not in TERMINAL]
    qs = s.get('questions') or {}
    holding = [q['id'] for q in qs.values() if q.get('holder') == task_id and q.get('status') in ('ready', 'running', 'open')]
    routed = [q['id'] for q in qs.values() if task_id in (q.get('route') or [])[:-1]]
    subs, stack = {task_id}, list(children)
    while stack:
        c = stack.pop()
        if c in subs or c not in tasks:
            continue
        subs.add(c)
        stack.extend(tasks[c].get('children') or [])
    pending_reviews = [k for k, r in (s.get('reviews') or {}).items()
                       if r.get('decision') == 'pending' and r.get('task') in subs]
    dept = t.get('department')
    dept_row, spent = None, None
    if isinstance(dept, dict):
        try:
            from . import departments
            spent = departments.spent(s, task_id)
        except Exception:
            spent = None
        dept_row = dict(name=dept.get('name'), budget=dept.get('budget'), spent=spent)
    retired_at = t.get('retired')
    retirement = t.get('retirement') or {}
    closed = bool(retired_at) and t.get('status') == 'verified' and not outstanding
    current = t.get('closeout') if isinstance(t.get('closeout'), dict) else None
    history = [dict(x) for x in (t.get('closeout_history') or []) if isinstance(x, dict)][-MAX_CLOSEOUT_HISTORY:]
    if not closed and current:
        # An un-retired manager's note is historical even if a caller reopened it without update().
        history = (history + [dict(current)])[-MAX_CLOSEOUT_HISTORY:]
        current = None
    lines = []
    if closed:
        lines.append(f"Manager {task_id} ({t.get('path')}) closed out after retiring. {len(helpers)} helper(s): "
                     + (', '.join(f"{k} {v}" for k, v in sorted(outcome.items())) or 'none') + '.')
        lines.append(f"Questions answered {retirement.get('answered', 0)}; escalated {retirement.get('escalated', 0)}.")
    else:
        lines.append(f"Manager {task_id} ({t.get('path')}) is not closed out yet: file {t.get('status')}; "
                     f"{len(outstanding)} helper(s) outstanding"
                     + (f" ({', '.join(h['id'] + ' ' + h['status'] for h in outstanding[:6])})" if outstanding else '') + '.')
    if closed and current:
        lines.append('Recorded close-out by ' + str(current.get('by') or '?') + ': '
                     + str(current.get('note') or '')[:MAX_CLOSEOUT])
    if history:
        if closed:
            lines.append(f"{len(history)} earlier recorded close-out(s) kept in closeout_history.")
        else:
            lines.append(f"{len(history)} earlier recorded close-out(s) are historical; the manager is not closed out now.")
            lines.append('Last historical close-out: ' + str(history[-1].get('note') or '')[:200])
    if holding:
        lines.append('Questions still held: ' + ', '.join(holding[:6]) + '.')
    if pending_reviews:
        lines.append(f"{len(pending_reviews)} pending review(s) in the subtree.")
    if dept_row:
        lines.append(f"Department {dept_row['name']}: spent ${(spent or 0):.4f}"
                     + (f" of ${dept_row['budget']:.2f}" if dept_row.get('budget') is not None else ' (no budget cap)') + '.')
    if t.get('retirement_history'):
        lines.append(f"{len(t['retirement_history'])} earlier close-out(s) kept in retirement_history.")
    return dict(task=task_id, path=t.get('path'), status=t.get('status'), closed=closed, retired=bool(retired_at),
                retired_at=retired_at, retirement=retirement,
                retirement_history=len(t.get('retirement_history') or []),
                helpers=helpers, outcomes=outcome, outstanding=outstanding,
                questions=dict(holding=holding, routed=routed, answered=retirement.get('answered'),
                               escalated=retirement.get('escalated')),
                pending_reviews=pending_reviews, department=dept_row,
                closeout=current, closeout_history=history, historical_closeouts=len(history),
                summary='\n'.join(lines),
                source=dict(task='tasks.' + task_id,
                            retirement=('tasks.' + task_id + '.retirement') if retirement else None))


def record_closeout(store, task_id, summary, actor='lead'):
    """Record one bounded close-out note on a finished manager. Additive ledger write only.

    A finished manager is one whose recorded close-out is complete: role manager, retired,
    its own file verified and every helper terminal (`closeout(s, task_id)['closed']`).
    The note is trimmed and validated to 1-MAX_CLOSEOUT characters on one line with no control
    characters and no possible credential (context.safe). Writes only `tasks.<id>.closeout`
    (note, at, by, actor) and bounded `tasks.<id>.closeout_history`; never changes role,
    retired, retirement, status, children, checks, holders or authority. Recording again on the
    same closed manager moves the previous note into closeout_history; reopening the manager
    (hierarchy.update) moves the current note into closeout_history. The caller owns authority:
    hads_manager_closeout is write/current-lead-checked in auto.call/succession, not in READ_ONLY.
    Returns a copy of the recorded note dict for the caller's response."""
    from .context import safe
    from .workspace import require
    require(isinstance(task_id, str) and bool(task_id) and isinstance(summary, str), 'Supply a manager task and a summary')
    require(actor in ('lead', 'operator'), 'Close-out actor must be lead or operator')
    note = summary.strip()
    require(1 <= len(note) <= MAX_CLOSEOUT, f'Close-out summary must be 1-{MAX_CLOSEOUT} characters')
    require(not re.search(r'[\x00-\x1f\x7f]', note), 'Close-out summary must be one plain line without control characters')
    try:
        safe(note)
    except ValueError:
        raise ValueError('Close-out summary contains possible credentials. Remove sensitive text.') from None
    with store.edit({'manager_closeout': task_id}, actor, acquire=True) as s:
        require(isinstance(s.get('tasks'), dict) and task_id in s['tasks'], 'Unknown manager assignment')
        t = s['tasks'][task_id]
        state = closeout(s, task_id)
        require(state['closed'], 'Only a finished manager can record a close-out: ' + str(state.get('summary') or '')[:240])
        lead = s.get('lead') or {}
        by = ('lead epoch ' + str(lead.get('epoch', 0)) + (' (' + str(lead.get('host')) + ')' if lead.get('host') else '')
              if actor == 'lead' else 'operator')
        row = dict(note=note, at=time.time(), by=by, actor=actor)
        old = t.get('closeout')
        if isinstance(old, dict):
            history = t.setdefault('closeout_history', [])
            history.append(dict(old))
            del history[:-MAX_CLOSEOUT_HISTORY]
        t['closeout'] = row
        return dict(row)
