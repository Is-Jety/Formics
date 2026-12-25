"""Pure read-only tasks hierarchy view for the operator Tasks tree.

`build(s, filter_name='All', focus=None, search=None)` reads only recorded project state and returns
a nested, bounded view. It never writes, never calls a model and never exposes briefs, goals, prompts
or private record text. Row fields are controller metadata only: id, path, role, state/status,
attempts, bounded recorded reason, parent, children count, department envelope budget/spent, helper
outstanding counts, subtree progress `verified/total`, blockers, and pending review / active
question / operator-attention hints.

Structure of the returned view:
  mode 'grouped': `departments` (one bucket per manager with a `department` envelope; each bucket
      has `managers` (active manager row, nested helpers/managers in its `children`) and
      `retired_managers` (retired managers separated, never active workers)); `ungrouped` (roots
      without a department); `ungrouped_retired`; `orphans` (tasks whose parent id is missing or
      self); `cycles` (parent cycles, if a malformed ledger has them). `flat` is None.
  mode 'flat': no manager exists in the plan; `flat` lists the task roots (nested children) and
      the grouped buckets are empty. Orphan and cycle roots are included in `flat` (walked once)
      and also mirrored in `orphans` / `cycles` so reporting/counts match grouped views.
Every task appears exactly once in the displayed tree (ancestors retained for filter/search/focus
are marked `context_only`). Filtering never silently drops cancelled tasks: all counts, hidden
counts and cancelled totals are reported; the full unfiltered `All` view contains every task.

`walk(view)` yields each displayed node once, `ids(view)` lists them and `find(view, id)` locates
one. `detail(s, task_id)` adds selection detail (recorded parent/children in plan order, including
retired managers and managers that root their own department bucket, each flagged with its recorded
state/`retired` value; helper outcomes, pending reviews, active question metadata and the read-only
close-out / retirement record from hierarchy.closeout; no review, question, brief or answer text)
and `render_detail(detail)` renders it for the window.
"""
from collections import OrderedDict

TERMINAL = ('verified', 'failed', 'cancelled')
STATUSES = ('waiting', 'ready', 'running', 'validating', 'verified', 'failed', 'blocked', 'cancelled')
MAX_LIST = 8
MAX_REASON = 160
ACTIVE_QUESTIONS = ('open', 'ready', 'running')


def _sorted_ids(tasks, order):
    pos = {k: i for i, k in enumerate(order or [])}
    return sorted(tasks, key=lambda k: (pos.get(k, len(order or [])), str(k)))


def _child_map(tasks, order):
    """task id -> recorded child ids (parent pointers, self/unknown parents ignored), plan order."""
    children = {k: [] for k in tasks}
    for k in _sorted_ids(tasks, order):
        p = tasks[k].get('parent')
        if isinstance(p, str) and p and p in tasks and p != k:
            children[p].append(k)
    return children


def _is_manager(t):
    return bool(isinstance(t, dict) and (t.get('role') == 'manager' or t.get('children')))


def _own_dept(t):
    d = t.get('department') if isinstance(t, dict) else None
    return d if isinstance(d, dict) else None


def _spent(s, manager_id):
    try:
        from . import departments
        return departments.spent(s, manager_id)
    except Exception:
        return 0.0 if not s.get('usage') else None


def _attention_map(s, tasks):
    """task id -> [(group id, kind)] from the existing operator-attention grouping, or None if
    the state is too minimal/legacy for attention.groups(). Read only; failures never break a tree."""
    try:
        from . import attention
        out = {}
        for g in attention.groups(s) or []:
            if not isinstance(g, dict):
                continue
            gid, kind = str(g.get('id') or ''), str(g.get('kind') or '')
            ids = set()
            for w in g.get('affected') or []:
                if isinstance(w, dict) and w.get('id') in tasks:
                    ids.add(w['id'])
            for it in g.get('items') or []:
                if isinstance(it, dict) and it.get('task') in tasks:
                    ids.add(it['task'])
            for k in ids:
                out.setdefault(k, []).append((gid, kind))
        return out
    except Exception:
        return None


def _row_base(tasks, k):
    t = tasks[k]
    return dict(id=k, path=str(t.get('path') or '')[:240], role=str(t.get('role') or ('manager' if _is_manager(t) else 'worker')),
                state=str(t.get('status') or ''), status=str(t.get('status') or ''),
                attempts=t.get('attempt') if isinstance(t.get('attempt'), int) else 0,
                attempt=t.get('attempt') if isinstance(t.get('attempt'), int) else 0,
                reason=str(t.get('reason') or '')[:MAX_REASON],
                parent=(t.get('parent') if isinstance(t.get('parent'), str) else ''))


def build(s, filter_name='All', focus=None, search=None):
    """Build the nested, read-only tasks hierarchy view described in the module docstring."""
    from .workspace import require
    s = s if isinstance(s, dict) else {}
    tasks = {str(k): v for k, v in (s.get('tasks') or {}).items() if isinstance(v, dict)}
    order = list((s.get('build') or {}).get('order') or [])
    if focus in ('', None):
        focus = None
    if focus is not None:
        require(isinstance(focus, str) and focus in tasks, 'Unknown focus assignment')
    raw_filter = 'All' if filter_name in (None, '', 'All', 'all') else str(filter_name)
    desired = None if raw_filter in ('All', 'all') else raw_filter.casefold()
    search_text = str(search).strip().casefold() if search not in (None, '') else ''

    def matches(k, t):
        if desired is not None and str(t.get('status') or '').casefold() != desired:
            return False
        if search_text and search_text not in (k + ' ' + str(t.get('path') or '')).casefold():
            return False
        return True

    matched = {k for k, t in tasks.items() if matches(k, t)}

    # ---- raw parent/child graph (order from plan, then id)
    parent, raw_children = {}, {k: [] for k in tasks}
    for k in _sorted_ids(tasks, order):
        p = tasks[k].get('parent')
        p = p if isinstance(p, str) and p else ''
        parent[k] = p
        if p in tasks and p != k:
            raw_children[p].append(k)
    normal_roots = [k for k in _sorted_ids(tasks, order) if not parent[k]]
    bad_parent = [k for k in _sorted_ids(tasks, order) if parent[k] and (parent[k] not in tasks or parent[k] == k)]
    reach = set()

    def mark(root):
        stack = [root]
        while stack:
            x = stack.pop()
            if x in reach or x not in tasks:
                continue
            reach.add(x)
            stack.extend(raw_children.get(x) or [])

    for r in normal_roots + bad_parent:
        mark(r)
    cycles = []
    for k in _sorted_ids(tasks, order):
        if k not in reach:
            cycles.append(k)
            mark(k)
    bad_roots = set(bad_parent) | set(cycles)

    # ---- filter/focus selection with ancestor (and focus reporting-chain) retention
    show = set(matched)
    for k in list(matched):
        cur, guard = k, set()
        while True:
            p = parent.get(cur) or ''
            if p not in tasks or p == cur or p in guard:
                break
            guard.add(cur)
            show.add(p)
            cur = p
    if focus is not None:
        cur, guard = focus, set()
        while True:
            show.add(cur)
            p = parent.get(cur) or ''
            if p not in tasks or p == cur or p in guard:
                break
            guard.add(cur)
            cur = p
        stack, guard = [focus], set()
        while stack:
            x = stack.pop()
            if x in guard or x not in tasks:
                continue
            guard.add(x)
            show.add(x)
            stack.extend(raw_children.get(x) or [])

    # ---- buckets: manager with a department envelope roots one department view
    def bucket_of(k):
        cur, seen = k, set()
        while cur in tasks and cur not in seen:
            if cur in bad_roots:
                return None
            if _own_dept(tasks[cur]):
                return cur
            seen.add(cur)
            p = parent.get(cur) or ''
            if not p or p not in tasks or p == cur:
                break
            cur = p
        return None

    own_buckets = {k for k in tasks if _own_dept(tasks[k]) and bucket_of(k) == k}
    retired_mgr = {k for k, t in tasks.items() if _is_manager(t) and t.get('retired')}

    # ---- direct hint sources (metadata only, never text bodies)
    reviews_pending, active_q = {}, {}
    for rk, r in (s.get('reviews') or {}).items():
        if isinstance(r, dict) and r.get('decision') == 'pending' and r.get('task') in tasks:
            reviews_pending.setdefault(r['task'], []).append(str(rk))
    for qk, q in (s.get('questions') or {}).items():
        if isinstance(q, dict) and q.get('status') in ACTIVE_QUESTIONS and q.get('task') in tasks:
            active_q.setdefault(q['task'], []).append(str(qk))
    att_map = _attention_map(s, tasks)

    def empty_info():
        return dict(ids=set(), total=0, verified=0, blockers=[], blocker_count=0, review_ids=set(),
                    question_ids=set(), attention_ids=set(), attention_kinds=set(), nonterminal=0)

    memo = {}

    def info(k, stack=()):
        if k in memo:
            return memo[k]
        if k in stack or k not in tasks:
            return empty_info()
        t = tasks[k]
        st = str(t.get('status') or '')
        nonterminal = 0 if st in TERMINAL else 1
        out = dict(ids={k}, total=1, verified=1 if st == 'verified' else 0, blockers=[], blocker_count=0,
                   review_ids=set(reviews_pending.get(k, [])), question_ids=set(active_q.get(k, [])),
                   attention_ids=set(), attention_kinds=set(), nonterminal=nonterminal)
        if st in ('failed', 'blocked'):
            out['blockers'].append(dict(task=k, state=st, reason=str(t.get('reason') or '')[:140]))
            out['blocker_count'] = 1
        if att_map is not None:
            for gid, kind in att_map.get(k, []):
                out['attention_ids'].add(gid)
                out['attention_kinds'].add(kind)
        else:
            for rid in reviews_pending.get(k, []):
                out['attention_ids'].add('review:' + rid)
                out['attention_kinds'].add('review')
            for qid in active_q.get(k, []):
                out['attention_ids'].add('question:' + qid)
                out['attention_kinds'].add('question')
        for c in raw_children.get(k, []):
            if c == k or c in stack:
                continue
            ci = info(c, stack + (k,))
            out['ids'] |= ci['ids']
            out['total'] += ci['total']
            out['verified'] += ci['verified']
            out['blockers'].extend(ci['blockers'])
            out['blocker_count'] += ci['blocker_count']
            out['review_ids'] |= ci['review_ids']
            out['question_ids'] |= ci['question_ids']
            out['attention_ids'] |= ci['attention_ids']
            out['attention_kinds'] |= ci['attention_kinds']
            out['nonterminal'] += ci['nonterminal']
        memo[k] = out
        return out

    def row(k, bucket_id, depth, path):
        t = tasks[k]
        inf = info(k)
        st = str(t.get('status') or '')
        mgr = _is_manager(t)
        ret = bool(t.get('retired'))
        own = _own_dept(t)
        bd = _own_dept(tasks[bucket_id]) if bucket_id in tasks else None
        dept_meta = bd if bd is not None else own
        dept_name = dept_meta.get('name') if isinstance(dept_meta, dict) else None
        dept_budget = dept_meta.get('budget') if isinstance(dept_meta, dict) else None
        dept_spent = _spent(s, bucket_id) if isinstance(dept_meta, dict) and bucket_id in tasks else None
        children = []
        for c in raw_children.get(k, []):
            if c not in show or c == k or c in path:
                continue
            if c in own_buckets and c != bucket_id:
                continue                         # its own department bucket renders it
            if c in retired_mgr:
                continue                         # retired managers are listed separately
            children.append(row(c, bucket_id, depth + 1, path | {k}))
        out = _row_base(tasks, k)
        out.update(dict(
            depth=depth, parent=parent.get(k, ''), children=children,
            children_count=len(raw_children.get(k, [])), children_shown=len(children),
            is_manager=mgr, active=bool(mgr and not ret), retired=ret,
            retired_at=(t.get('retired') if isinstance(t.get('retired'), (int, float)) and not isinstance(t.get('retired'), bool) else None),
            matched=k in matched, context_only=k not in matched, is_focus=(k == focus),
            progress=dict(verified=inf['verified'], total=inf['total'], remaining=max(0, inf['total'] - inf['verified'])),
            verified=inf['verified'], subtree_total=inf['total'],
            helpers=max(0, inf['total'] - 1),
            outstanding=max(0, inf['nonterminal'] - (0 if st in TERMINAL else 1)),
            blockers=inf['blockers'][:MAX_LIST], blocker_count=inf['blocker_count'],
            pending_reviews=len(inf['review_ids']), pending_review_ids=sorted(inf['review_ids'])[:MAX_LIST],
            questions=len(inf['question_ids']), question_ids=sorted(inf['question_ids'])[:MAX_LIST],
            attention=len(inf['attention_ids']), attention_ids=sorted(inf['attention_ids'])[:MAX_LIST],
            attention_kinds=sorted(inf['attention_kinds']),
            department=dept_name, department_budget=dept_budget, department_spent=dept_spent,
            orphan=(k in bad_parent), cycle=(k in cycles), unknown_parent=bool(parent.get(k) and parent[k] not in tasks),
            self_parent=bool(parent.get(k) == k), cancelled=(st == 'cancelled')))
        return out

    has_managers = any(_is_manager(t) for t in tasks.values())
    mode = 'grouped' if has_managers else 'flat'
    departments, ungrouped, ungrouped_retired, orphans, cycles_rows, flat = [], [], [], [], [], None
    if mode == 'flat':
        roots = normal_roots + [k for k in bad_parent + cycles if k not in normal_roots]
        flat = [row(k, None, 0, {k}) for k in roots if k in show]
        # Orphans and cycle roots already appear under `flat` (walk() yields them once there); mirror
        # them in the reporting lists so flat views expose the same flags/counts as grouped views.
        orphans = [row(k, None, 0, {k}) for k in bad_parent if k in show]
        cycles_rows = [row(k, None, 0, {k}) for k in cycles if k in show]
    else:
        for b in _sorted_ids(own_buckets, order):
            if b not in show:
                continue
            bd = _own_dept(tasks[b]) or {}
            node = row(b, b, 0, {b})
            managers = [] if node['retired'] else [node]
            retired = [node] if node['retired'] else []
            for k in _sorted_ids(retired_mgr, order):
                if k == b or k not in show or bucket_of(k) != b:
                    continue
                retired.append(row(k, b, 1, {k}))
            departments.append(dict(key=b, name=bd.get('name'), manager=b, budget=bd.get('budget'),
                                    spent=_spent(s, b), managers=managers, retired_managers=retired))
        for k in _sorted_ids(retired_mgr, order):
            if k in show and bucket_of(k) is None:
                ungrouped_retired.append(row(k, None, 0, {k}))
        for k in normal_roots:
            if k in show and k not in own_buckets and k not in retired_mgr:
                ungrouped.append(row(k, None, 0, {k}))
        orphans = [row(k, None, 0, {k}) for k in bad_parent if k in show]
        cycles_rows = [row(k, None, 0, {k}) for k in cycles if k in show]

    all_counts, shown_counts = OrderedDict(), OrderedDict()
    for k in _sorted_ids(tasks, order):
        st = str(tasks[k].get('status') or '')
        all_counts[st] = all_counts.get(st, 0) + 1
        if k in show:
            shown_counts[st] = shown_counts.get(st, 0) + 1
    statuses = sorted(set(STATUSES) | set(all_counts))
    return dict(read_only=True, mode=mode, has_managers=has_managers, departments=departments, ungrouped=ungrouped,
                ungrouped_retired=ungrouped_retired, orphans=orphans, cycles=cycles_rows, flat=flat,
                filter_name=raw_filter, filter_options=['All', *statuses], focus=focus, search=(search if search not in (None, '') else None),
                counts=dict(all_counts), shown_counts=dict(shown_counts), total=len(tasks), shown=len(show),
                hidden=len(tasks) - len(show), statuses=statuses,
                cancelled_total=all_counts.get('cancelled', 0), cancelled_shown=shown_counts.get('cancelled', 0),
                orphan_ids=[k for k in bad_parent if k in show], cycle_ids=[k for k in cycles if k in show],
                orphan_count=len([k for k in bad_parent if k in show]), cycle_count=len([k for k in cycles if k in show]),
                unparented_total=len(bad_parent) + len(cycles),
                note=('Read-only tasks view. Retired managers are listed separately and never as active workers; '
                      'reopening a manager moves its close-out note into historical history. '
                      'Ancestors/focus chain are retained as context_only; cancelled tasks are counted, never silently dropped.'))


def _walk_node(node):
    yield node
    for c in node.get('children') or []:
        yield from _walk_node(c)


def walk(view):
    """Yield each displayed node exactly once in display order (read-only)."""
    if not isinstance(view, dict):
        return
    if view.get('mode') == 'flat':
        for n in view.get('flat') or []:
            yield from _walk_node(n)
        return
    for d in view.get('departments') or []:
        for n in d.get('managers') or []:
            yield from _walk_node(n)
        for n in d.get('retired_managers') or []:
            yield from _walk_node(n)
    for key in ('ungrouped', 'ungrouped_retired', 'orphans', 'cycles'):
        for n in view.get(key) or []:
            yield from _walk_node(n)


def ids(view):
    """Displayed task ids in tree order (each exactly once)."""
    return [n['id'] for n in walk(view)]


def find(view, task_id):
    """The displayed node for task_id, or None."""
    for n in walk(view):
        if n.get('id') == task_id:
            return n
    return None


def _subtree(s, task_id):
    tasks = s.get('tasks') or {}
    out, stack = set(), [task_id]
    while stack:
        k = stack.pop()
        if k in out or k not in tasks:
            continue
        out.add(k)
        for c in tasks[k].get('children') or []:
            stack.append(c)
    return out


def detail(s, task_id):
    """Read-only selection detail for one task, including read-only close-out/retirement data.

    `children` lists the task's recorded children from the ledger parent pointers (plan order),
    covering retired managers and managers that root a separate department bucket as well as
    displayed active children. Never includes briefs, goals, prompts, review notes, question text
    or answers. A close-out
    note can be recorded only when `can_record_closeout` is True (closed finished manager) and the
    window has a writable ledger store; the operator action itself is hierarchy.record_closeout."""
    from .workspace import require
    tasks = {str(k): v for k, v in ((s or {}).get('tasks') or {}).items() if isinstance(v, dict)}
    order = list(((s or {}).get('build') or {}).get('order') or [])
    require(isinstance(task_id, str) and task_id in tasks, 'Unknown assignment')
    view = build(s)
    node = find(view, task_id)
    if node is None:                                            # defensive: build(All) always includes it
        node = _row_base(tasks, task_id)
    out = dict(node)
    # Recorded children of this task (controller metadata), not only the ones displayed as active tree
    # children: retired managers and managers that root their own department bucket are included with
    # their recorded state and `retired` flag, so detail matches children_total and the raw ledger.
    out['children'] = [dict(id=c, path=str(tasks[c].get('path') or '')[:240],
                            role=str(tasks[c].get('role') or ('manager' if _is_manager(tasks[c]) else 'worker')),
                            state=str(tasks[c].get('status') or ''), retired=bool(tasks[c].get('retired')))
                       for c in _child_map(tasks, order).get(task_id, [])]
    out['children_total'] = node.get('children_count', 0)
    p = tasks.get(node.get('parent'))
    out['parent_path'] = p.get('path') if isinstance(p, dict) else None
    sub = _subtree(s, task_id)
    pending_reviews = []
    for rk, r in (s.get('reviews') or {}).items():
        if isinstance(r, dict) and r.get('decision') == 'pending' and r.get('task') in sub:
            pending_reviews.append(dict(id=str(rk), task=r.get('task'), path=str(r.get('path') or '')[:200],
                                        delegated=bool(r.get('delegated'))))
    out['pending_review_rows'] = pending_reviews[:12]
    active_questions = []
    for qk, q in (s.get('questions') or {}).items():
        if isinstance(q, dict) and q.get('status') in ACTIVE_QUESTIONS and q.get('task') in sub:
            active_questions.append(dict(id=str(qk), task=q.get('task'), scope=q.get('scope'),
                                         holder=q.get('holder'), status=q.get('status')))
    out['active_questions'] = active_questions[:12]
    close, err = None, None
    if _is_manager(tasks[task_id]):
        try:
            from . import hierarchy
            close = hierarchy.closeout(s, task_id)
        except Exception as exc:                                # read-only detail must not crash the window
            err = type(exc).__name__ + ': ' + str(exc)[:160]
    out['closeout'] = close
    out['closeout_unavailable'] = err
    out['can_record_closeout'] = bool(close and close.get('closed'))
    notes = ['Only a closed finished manager (retired, verified, all helpers terminal) can receive a close-out note.']
    if close is not None:
        if close.get('closed'):
            notes.append('Reopening this manager moves the current close-out note into closeout_history as historical.')
        elif close.get('historical_closeouts'):
            notes.append('This manager is not closed now; earlier close-out notes are historical only.')
    out['notes'] = notes
    out['read_only'] = True
    return out


def render_detail(d):
    """Plain-text selection detail for the operator window; controller metadata and recorded
    close-out notes only (no brief, prompt, review note, question or answer text)."""
    if not d:
        return 'No task selected.'
    p = d.get('progress') or {}
    lines = [f"TASK {d.get('id')} · {d.get('path') or '(no path)'}",
             f"Role: {d.get('role')} · State: {d.get('state')} · Attempts: {d.get('attempts', 0)}"
             + (' · retired' if d.get('retired') else ''),
             f"Parent: {d.get('parent') or '—'}" + (f" ({d['parent_path']})" if d.get('parent_path') else '')
             + f" · Children: {d.get('children_count', 0)}",
             f"Progress: {p.get('verified', 0)}/{p.get('total', 0)} verified · helpers {d.get('helpers', 0)}"
             f" · outstanding {d.get('outstanding', 0)} · blockers {d.get('blocker_count', 0)}"]
    if d.get('department') is not None:
        budget = d.get('department_budget')
        spent = d.get('department_spent')
        lines.append(f"Department: {d.get('department')} · budget "
                     + (f"${budget:.2f}" if isinstance(budget, (int, float)) else 'none')
                     + ' · spent ' + (f"${spent:.4f}" if isinstance(spent, (int, float)) else 'unavailable'))
    lines.append(f"Hints: pending reviews {d.get('pending_reviews', 0)} · active questions {d.get('questions', 0)}"
                 f" · operator attention {d.get('attention', 0)}"
                 + (f" ({', '.join(d.get('attention_kinds') or [])})" if d.get('attention_kinds') else ''))
    if d.get('reason'):
        lines.append('Recorded reason: ' + str(d['reason']))
    for b in d.get('blockers') or []:
        lines.append(f"Blocker: {b.get('task')} · {b.get('state')} · {b.get('reason') or 'no reason recorded'}")
    for c in d.get('children') or []:
        lines.append(f"Child: {c.get('id')} · {c.get('role')} · {c.get('state')}"
                     + (' · retired' if c.get('retired') else '') + f" · {c.get('path') or ''}")
    for r in d.get('pending_review_rows') or []:
        lines.append(f"Pending review: {r.get('id')} · task {r.get('task')} · {r.get('path') or ''}"
                     + (' · delegated' if r.get('delegated') else ''))
    for q in d.get('active_questions') or []:
        lines.append(f"Active question: {q.get('id')} · task {q.get('task')} · {q.get('scope')} · holder {q.get('holder')} · {q.get('status')}")
    close = d.get('closeout')
    lines.append('')
    lines.append('--- close-out / retirement (read only) ---')
    if d.get('closeout_unavailable'):
        lines.append('Close-out summary unavailable: ' + str(d['closeout_unavailable']))
    elif close is None:
        lines.append('Not a manager assignment: no close-out record applies.')
    else:
        lines.append(str(close.get('summary') or ''))
        current = close.get('closeout')
        if current:
            lines.append('Current close-out note: ' + str(current.get('note') or '') + ' · by ' + str(current.get('by') or '?'))
        for h in close.get('closeout_history') or []:
            lines.append('Historical close-out note: ' + str(h.get('note') or '') + ' · by ' + str(h.get('by') or '?'))
        if d.get('can_record_closeout'):
            lines.append('Close-out note recording is available to the operator for this closed finished manager '
                         '(confirmation required; only the note and bounded history are written).')
        else:
            lines.append('Close-out note recording is unavailable for this task.')
    for n in d.get('notes') or []:
        lines.append('Note: ' + n)
    lines.append('Read only: opening, filtering or refreshing this tree writes nothing; other rows have no actions.')
    return '\n'.join(lines)


def hint_text(row):
    """Short table cell for a row's review/question/attention hints (controller counts only)."""
    r, q, a = row.get('pending_reviews', 0), row.get('questions', 0), row.get('attention', 0)
    parts = []
    if r:
        parts.append(f"reviews {r}")
    if q:
        parts.append(f"questions {q}")
    if a:
        parts.append(f"attention {a}")
    return ' · '.join(parts) if parts else '—'
