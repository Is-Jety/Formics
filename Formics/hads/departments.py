"""Department envelopes on manager assignments. 3.18.0 · UNTESTED beyond tests/test_departments.py.

The lead may give an assignment that has planned children an optional department:
    {"name":"Audio","budget":1.5,"tools":["sfx-tool"]}
A department is a boundary on its manager's subtree, never a grant:
  budget  USD for every priced call attributed to the subtree: file workers, manager question calls and
          linked media jobs. Checked at dispatch against recorded spend plus the new reservation, for
          each enclosing department. The project spend cap still applies first.
  tools   enrolled tool IDs the subtree's workers may request media from. Narrows the existing offer
          (lead and task role must still allow it); an empty list offers none. Omitted = no narrowing.
The envelope can change only through an operator-approved hads_amend ("departments"). Changes keep
history. Subscription (manual) calls carry no price and do not count.
"""
import re
import time

SCHEMA = dict(type='object', additionalProperties=False, required=['name'],
              description='Makes this assignment the manager of a department. With children in the plan it leads those. Without, it plans its own helper files. '
                          'budget is USD for all priced calls under it; tools narrows which enrolled media tools '
                          'its workers may request. Changes later need an approved hads_amend.',
              properties=dict(name=dict(type='string', minLength=1, maxLength=40),
                              budget=dict(type='number', minimum=0, maximum=100),
                              tools=dict(type='array', maxItems=8, items=dict(type='string', maxLength=80))))
AMEND = dict(type='array', maxItems=16, description='Set or change department envelopes on existing manager tasks.',
             items=dict(type='object', additionalProperties=False, required=['task', 'department'],
                        properties=dict(task=dict(type='string', maxLength=80), department=SCHEMA)))


def clean(value, where, spend_cap):
    """Validate one envelope. Returns the normalised dict or raises PlanError."""
    from .auto import PlanError
    if not isinstance(value, dict) or 'name' not in value or not set(value) <= {'name', 'budget', 'tools'}:
        raise PlanError(where, 'Use {"name":"...","budget":USD,"tools":["tool-id"]}. Only name is required.')
    name = value['name']
    if not isinstance(name, str) or not re.fullmatch(r'[\w][\w .&/-]{0,39}', name.strip()):
        raise PlanError(where + '.name', 'Use 1-40 letters, digits, spaces or .&/-')
    out = dict(name=name.strip())
    if 'budget' in value:
        b = value['budget']
        if type(b) not in (int, float) or not 0 <= b <= spend_cap:
            raise PlanError(where + '.budget', f'Use 0 to the project spend cap ({spend_cap}).')
        out['budget'] = round(float(b), 6)
    if 'tools' in value:
        tools = value['tools']
        if (not isinstance(tools, list) or len(tools) > 8 or len(set(tools)) != len(tools)
                or not all(isinstance(x, str) and re.fullmatch(r'[\w.-]{1,80}', x) for x in tools)):
            raise PlanError(where + '.tools', 'List up to 8 distinct enrolled tool IDs.')
        out['tools'] = list(tools)
    return out


def check_plan(items, spend_cap):
    """A department leads the children planned with it, or plans its own helper files when it is its turn (mission)."""
    for i, x in enumerate(items):
        if isinstance(x, dict) and 'department' in x:
            clean(x['department'], f'assignments[{i}].department', spend_cap)


def mission(t, most, deeper):
    """What a manager is told on its first turn: plan the files of its part instead of writing everything itself."""
    d = t.get('department')
    if not most or t['children'] or not (d or t.get('leads')):
        return ''
    return (f"You are the manager of {'the department '+d['name'] if d else 'this part'}. This counts instead of the first line of this request: do not write the file yet. "
            f"First plan the helper files your part needs, 2 to {most}, and reply with HADS-SPLIT on the first line, then a JSON array:\n"
            '[{"path":"...","brief":"...","contains":["..."],"uses":["path of another helper file in this list"]}]\n'
            'Each helper is written by another worker who sees only its brief, the shared design and the files in uses. So give in each brief: what the file is for, the exact names, '
            'functions with their parameters and results that others call, the numbers that matter, and about how long it may be (under 200 lines). One clear job per file, and one difficult '
            'thing per file. Put what several files need into one file and name it in uses. No loops in uses, and as few as possible, so that they can be written at the same time. '
            'contains is for one to three short pieces of code that must be in the file letter by letter, such as "func build(". Never put a description there. '
            'Use only paths that fit the structure of the project, and none from the list of project files.'
            +(' A helper that is itself a large part can plan its own files: add "leads":true to it.' if deeper else '')
            +' After they are finished you get them back and write '+t['path']+', which brings your part together and is what the rest of the project uses.')


def attach(t, value, spend_cap, source):
    env = clean(value, 'department', spend_cap)
    if t.get('department'):
        t.setdefault('department_history', []).append(t['department'])
    t['department'] = dict(env, set=time.time(), source=source)


# ---------------------------------------------------------------- enforcement

def chain(s, t):
    """Enclosing departments, nearest first (t itself included)."""
    tasks = s['tasks']
    out, seen = [], set()
    while t and t['id'] not in seen:
        seen.add(t['id'])
        if t.get('department'):
            out.append(t)
        t = tasks.get(t.get('parent') or '')
    return out


def subtree(s, root):
    tasks = s['tasks']
    out, stack = set(), [root]
    while stack:
        k = stack.pop()
        if k in out or k not in tasks:
            continue
        out.add(k)
        stack.extend(tasks[k].get('children', []))
    return out


def owner_of(s, u):
    """The task a usage row is charged to, or None."""
    key = u.get('task') or ''
    if key.startswith('ask:'):
        q = (s.get('questions') or {}).get(u.get('question') or key[4:])
        return q and q['holder']
    if key.startswith('asset:'):
        j = (s.get('assets') or {}).get('jobs', {}).get(u.get('asset') or key[6:])
        return j and j.get('assignment')
    return key if key in s['tasks'] else None


def spent(s, root):
    from .auto import usage_usd
    ids = subtree(s, root)
    return round(sum(usage_usd(u) for u in s['usage'].values() if owner_of(s, u) in ids), 6)


def refusal(s, t, usd):
    """Text when charging usd to t would exceed an enclosing department budget."""
    for m in chain(s, t):
        d = m['department']
        if 'budget' in d and round(spent(s, m['id']) + (usd or 0), 6) > d['budget']:
            return f"Department {d['name']} budget reached (${d['budget']:.2f}): ${spent(s, m['id']):.2f} is used and the next request sets aside ${usd or 0:.3f}. Ask the lead to amend it"
    return None


def allowed_tools(s, t):
    """Set of tool IDs allowed by every enclosing department, or None when none restricts."""
    allowed = None
    for m in chain(s, t):
        if 'tools' in m['department']:
            mine = set(m['department']['tools'])
            allowed = mine if allowed is None else allowed & mine
    return allowed


def page(s, offset=0):
    rows = []
    for t in s['tasks'].values():
        d = t.get('department')
        if d:
            rows.append(dict(task=t['id'], name=d['name'], budget=d.get('budget'), spent=spent(s, t['id']),
                             tools=d.get('tools'), manager_status=t['status'], retired=bool(t.get('retired')),
                             assignments=len(subtree(s, t['id']))))
    end = offset + 16
    return dict(records=rows[offset:end], total=len(rows), next_offset=end if end<len(rows) else None)


def summary(s):
    return page(s)['records']
