"""Worker questions routed up the hierarchy. 3.17.0 · UNTESTED.

A file worker that cannot proceed without a decision replies with HADS-ASK and one JSON object:
    {"question":"...","options":["...","..."],"scope":"technical|creative"}
Only the asking task blocks. Siblings and other branches keep running.

Routing (route): the nearest ancestor manager that is active (not retired, failed or cancelled), runs on
the Go engine and is authorized. Managers may answer only technical questions and only when the operator
enables the manager_questions limit (default off). Creative questions, and everything when no manager
qualifies, go to the lead, who keeps creative control. The lead answers with hads_answer.

A manager answer is one bounded model call (dispatched by the runner as 'ask:<id>') with the manager's
brief, its helpers and the question. The manager replies HADS-ANSWER or HADS-ESCALATE. Escalation, a
failed call after the attempt limit, or the manager retiring moves the question to the next holder.
Answer calls have no external effect besides model cost, so interrupted calls requeue.

The answer reaches the asking task as an entry in t['answers'] (the last four appear in its prompt).
An answer that arrives after the task moved on (cancelled, redone) is kept as undelivered.

Media scope (3.19.0): a worker media request (assets.validate_need) is also offered to the nearest
active manager whose department tools explicitly list the requested tool, when manager_questions is on.
The manager replies HADS-PROPOSE with tool arguments, stored on the request as a proposal. Nothing runs
until the operator approves it in Media requests (media_requests.act 'approve'), which uses the same
linked assets.request checks as the lead. The task stays blocked on the capability request throughout,
and the lead can still handle the request itself. Escalation ends the media question without a lead
question; the open capability request already waits for the lead.
"""
from . import resume
import json
import re
import time
from .context import safe
from .store import uid
from .workspace import require

ASK = 'HADS-ASK'
ANSWER = 'HADS-ANSWER'
ESCALATE = 'HADS-ESCALATE'
PROPOSE = 'HADS-PROPOSE'      # media scope only: one JSON object of tool arguments (3.19.0)
SCOPES = ('technical', 'creative')
MAX_QUESTIONS = 200
PER_TASK = 3
ACTIVE = ('ready', 'running', 'open')
TRACE_ACTIVE = ('open', 'ready', 'running', 'escalated')
MAX_TRACE = 12


def view(s):
    return s.get('questions') or {}


def state(s):
    return s.setdefault('questions', {})


def ready(s):
    return sorted((k for k, q in view(s).items() if q['status'] == 'ready'), key=lambda k: view(s)[k]['created'])


def running(s):
    return sum(q['status'] == 'running' for q in view(s).values())


def for_lead(s):
    return {k: q for k, q in view(s).items() if q['status'] == 'open'}


# ---------------------------------------------------------------- worker side

def parse(content):
    body = content.strip()[len(ASK):].strip()
    m = re.fullmatch(r'```[A-Za-z0-9_-]*\s*\n(.*?)\n?```', body, re.S)
    if m:
        body = m.group(1)
    try:
        item = json.loads(body)
    except ValueError:
        raise ValueError('Invalid question') from None
    require(isinstance(item, dict) and 'question' in item and set(item) <= {'question', 'options', 'scope'},
            'Invalid question')
    q = item['question']
    require(isinstance(q, str) and q.strip() and len(q) <= 1000, 'Question: 1-1000 characters')
    options = item.get('options', [])
    require(isinstance(options, list) and len(options) <= 4
            and all(isinstance(o, str) and o.strip() and len(o) <= 200 for o in options), 'Up to four short options')
    scope = item.get('scope', 'technical')
    require(scope in SCOPES, 'scope is technical or creative')
    return dict(question=safe(q.strip()), options=[safe(o.strip()) for o in options], scope=scope)


def eligible(s, m, scope, L, tool=None):
    """Whether manager task m may answer a question of this scope. Media needs the tool listed
    explicitly in the manager's department envelope (and any enclosing one)."""
    from . import agent_clients, departments
    if not (m and m.get('role') == 'manager' and not m.get('retired') and m['status'] not in ('failed', 'cancelled')
            and L.get('manager_questions') and not agent_clients.manual(m.get('engine', 'opencode-go'))):
        return False
    if scope == 'media':
        allowed = departments.allowed_tools(s, m)
        return bool(m.get('department') and allowed is not None and tool in allowed)
    return scope == 'technical'


def route(s, origin, scope, tried=(), tool=None):
    """Nearest eligible ancestor manager of origin not yet tried, else 'lead'."""
    from .auto import limits
    L = limits(s)
    tasks = s['tasks']
    seen = set()
    cur = tasks.get(tasks[origin].get('parent') or '') if origin in tasks else None
    while cur and cur['id'] not in seen:
        seen.add(cur['id'])
        if cur['id'] not in tried and eligible(s, cur, scope, L, tool):
            return cur['id']
        cur = tasks.get(cur.get('parent') or '')
    return 'lead'


def record(s, t, item):
    """Inside the worker's result transaction. Blocks t and returns the question ID."""
    qs = state(s)
    require(len(qs) < MAX_QUESTIONS, 'Too many questions in this project')
    require(sum(q['task'] == t['id'] for q in qs.values()) < PER_TASK,
            'Question limit for this assignment reached. Decide using the brief')
    qid = uid()
    holder = route(s, t['id'], item['scope'])
    qs[qid] = dict(id=qid, task=t['id'], attempt_asked=t['attempt'], created=time.time(), holder=holder,
                   route=[holder], status='open' if holder == 'lead' else 'ready', owner='', attempt=0,
                   history=[dict(at=time.time(), event='asked', holder=holder)], **item)
    t.update(status='blocked', reason='Question for ' + ('the lead' if holder == 'lead' else holder), question=qid)
    return qid


def record_media(s, t, rid):
    """Inside the worker's result transaction, after capabilities.record_need. Offers the request to
    an authorized manager; returns the question ID or None (the lead handles it as before)."""
    r = s['capabilities']['requests'][rid]
    holder = route(s, t['id'], 'media', tool=r['name'])
    qs = state(s)
    if holder == 'lead' or len(qs) >= MAX_QUESTIONS:
        return None
    qid = uid()
    qs[qid] = dict(id=qid, task=t['id'], attempt_asked=t['attempt'], created=time.time(), holder=holder,
                   route=[holder], status='ready', owner='', attempt=0, scope='media', request=rid,
                   question=r['why'][:1000], options=[], tool=r['name'], media=dict(r['media']),
                   history=[dict(at=time.time(), event='asked', holder=holder)])
    r['manager_question'] = qid
    return qid


def waiting(s, q):
    """Whether the asking assignment still waits on q."""
    t = s['tasks'].get(q['task'])
    if not t or t['status'] != 'blocked':
        return False
    if q['scope'] == 'media':
        r = s['capabilities']['requests'].get(q['request']) or {}
        return t.get('capability_request') == q['request'] and r.get('status') == 'open'
    return t.get('question') == q['id']


def _escalate(s, q, why):
    """Move q to the next holder, ending with the lead."""
    nxt = route(s, q['task'], q['scope'], tried=set(q['route']), tool=q.get('tool'))
    q['route'].append(nxt)
    q['history'].append(dict(at=time.time(), event='escalated', holder=nxt, why=why[:300]))
    if q['scope'] == 'media' and nxt == 'lead':
        # The open capability request already waits for the lead. No duplicate lead question.
        q.update(holder='lead', status='escalated', owner='', ended=time.time())
        return
    q.update(holder=nxt, status='open' if nxt == 'lead' else 'ready', owner='', attempt=0)
    t = s['tasks'].get(q['task'])
    if t and t['status'] == 'blocked' and t.get('question') == q['id']:
        t['reason'] = 'Question for ' + ('the lead' if nxt == 'lead' else nxt)


def _deliver(s, q, answer, by):
    q.update(status='answered', answer=answer, answered_by=by, ended=time.time(), owner='')
    q['history'].append(dict(at=time.time(), event='answered', holder=by))
    t = s['tasks'].get(q['task'])
    if t and t['status'] == 'blocked' and t.get('question') == q['id']:
        answers = t.setdefault('answers', [])
        answers.append(dict(question=q['question'][:400], answer=answer[:1500], by=by, at=time.time()))
        del answers[:-4]
        t.update(status='ready', reason='Question answered by ' + by)
        t.pop('question', None)
        q['delivered'] = True
    else:
        q['delivered'] = False


def prompt_lines(t):
    return [f"Earlier question: {a['question']}\nAnswer from {a['by']}: {a['answer']}" for a in t.get('answers', [])]


def instruction():
    # Kept short: it is added to every file worker prompt.
    return (f'If a decision outside your brief blocks you, reply {ASK} then '
            '{"question":"...","options":["..."],"scope":"technical|creative"}.')


def maintain(s):
    """Called from hierarchy.update: re-route questions whose holder can no longer answer, and
    withdraw questions whose task moved on before dispatch."""
    if not any(q['status'] in ('ready', 'open') for q in view(s).values()):
        return
    from .auto import limits
    L = limits(s)
    for q in view(s).values():
        if q['status'] not in ('ready', 'open'):
            continue
        if not waiting(s, q):
            q.update(status='withdrawn', ended=time.time())
            q['history'].append(dict(at=time.time(), event='withdrawn', holder=q['holder'],
                                     why='Assignment or request moved on (cancelled, redone, answered elsewhere)'))
            continue
        if q['holder'] != 'lead' and not eligible(s, s['tasks'].get(q['holder']), q['scope'], L, q.get('tool')):
            _escalate(s, q, 'Holder retired, failed or no longer authorized')


# ---------------------------------------------------------------- manager answer call

def media_prompt(s, q):
    tasks = s['tasks']
    m, t = tasks[q['holder']], tasks[q['task']]
    cap = s['capabilities']['enrolled'].get(q['tool'], {})
    lines = [f'You manage {m["path"]} (department {m["department"]["name"]}) in project {s["build"]["title"]}. '
             f'Your brief: {m["goal"][:1500]}',
             f"The agent writing {t['path']} asked for one media file: {q['media']['path']} from tool {q['tool']}, "
             f"operation {q['media']['operation']}.",
             'Its reason: ' + q['question']]
    if cap.get('notes'):
        lines.append('Operator notes on this tool: ' + str(cap['notes'])[:600])
    from . import tool_schema
    lines.append('Operation inputs: ' + tool_schema.summary(cap, q['media']['operation']))
    if m.get('refs'):
        lines.append('Design references you work under: ' + ', '.join(f'{k}@{v}' for k, v in m['refs'].items()))
    lines.append(f'Reply with {PROPOSE} on the first line and one JSON object of arguments for that operation '
                 '(at most 8000 characters, no local file paths), consistent with your design references. '
                 'The user reviews your proposal and its cost before any call, and the result separately. '
                 f'If you cannot specify it well, reply {ESCALATE} and one sentence saying why.')
    return '\n'.join(lines)


def manager_prompt(s, q):
    if q['scope'] == 'media':
        return media_prompt(s, q)
    tasks = s['tasks']
    m = tasks[q['holder']]
    t = tasks[q['task']]
    lines = [f'You manage {m["path"]} in project {s["build"]["title"]}. Your brief: {m["goal"][:1500]}',
             'Your helpers (path · status · brief):']
    for c in m.get('children', [])[:16]:
        x = tasks.get(c)
        if x:
            lines.append(f"- {x['path']} · {x['status']} · {' '.join(x['goal'].split())[:240]}")
    if m.get('refs'):
        lines.append('Design references you work under: ' + ', '.join(f'{k}@{v}' for k, v in m['refs'].items()))
    lines += [f"Question from the agent writing {t['path']} (brief: {' '.join(t['goal'].split())[:600]}):",
              q['question']]
    if q['options']:
        lines.append('Options it proposed: ' + ' | '.join(q['options']))
    lines.append(f'Reply with {ANSWER} on the first line and a short, specific decision (at most 1500 characters) '
                 f'that keeps your helpers consistent. If this needs a creative or design decision, information '
                 f'you do not have, or a change to other assignments, reply {ESCALATE} on the first line and one '
                 f'sentence saying why. Do not write code.')
    return '\n'.join(lines)


def reserve(store, qid, refusals=None):
    from . import auto, model_select, reservations
    from .auto import provider

    def refuse(why):
        if refusals is not None:
            refusals['ask:' + qid] = why
    with store.edit({'dispatch': 'ask:' + qid}, dispatch=True) as s:
        L = auto.limits(s)
        run = s['build']['auto']['run']
        q = view(s).get(qid)
        if (not q or run['state'] != 'running' or run.get('stop') or not L['auto_requests'] or q['status'] != 'ready'
                or auto.active_count(s) >= L['concurrency'] or len(s['usage']) >= auto.request_cap(s, L)):
            return None
        m = s['tasks'].get(q['holder'])
        if not waiting(s, q):
            q.update(status='withdrawn', ended=time.time())
            return None        # state changed; the next loop sees it
        if not eligible(s, m, q['scope'], L, q.get('tool')):
            _escalate(s, q, 'Holder cannot answer')
            return None
        text = manager_prompt(s, q)
        try:
            choice = model_select.choose(s, dict(m, path=m['path']), auto.budgets.GO, text, provider.WORKER_SYSTEM)
        except ValueError as exc:
            return refuse(str(exc)[:300])
        model, est = choice['model'], choice['estimate']
        problem = auto.budgets.blocked(s, auto.budgets.GO, reservations.need(est))
        if problem or round(auto.spent(s) + (est['usd'] or 0), 6) > L['spend_cap']:
            return refuse(problem or 'Spend cap reached')
        from . import departments
        problem = departments.refusal(s, m, est['usd'] or 0)
        if problem:
            return refuse(problem)
        h = store.put(text.encode())
        call = uid()
        q.update(status='running', owner=call, attempt=q['attempt'] + 1, model=model)
        s['usage'][call] = dict(task='ask:' + qid, question=qid, role='manager', model=model,
            reason='Question for manager ' + m['id'] + ' / ' + choice['reason'],
            reserved=est['total'], usd_reserved=est['usd'], estimate=est, input_limit=est['input'], output_limit=est['output'],
            generation=s['generation'], deadline=time.time() + auto.run_limits.timers(s)['timeout'] + 40, attempt=q['attempt'],
            revision='', engine='opencode-go', input=est['total'], cached=0, output=0, retries=q['attempt'] - 1, cost=0,
            verified=False, state='reserved', profile=provider.GO_PROFILE, prompt=h, prompt_bytes=len(text.encode()),
            system=provider.WORKER_SYSTEM, argv=provider.argv(model)[1:], split_allowed=0, depth=m['depth'],
            phase='Queued', timers=auto.run_limits.timers(s),timeout=auto.run_limits.timers(s)['timeout'])
        return dict(id=call, task='ask:' + qid, question=qid, media=q['scope'] == 'media', model=model, prompt=text,
                    scope=f"questions/{qid[:8]}.md", split=0, output_limit=est['output'])


def finish(store, req, result):
    from . import auto
    reply = None
    usage = None
    if not isinstance(result, Exception):
        try:
            obj, i, o, cached, cost = result
            usage = (i, o, cached, cost)
            body = obj['content'].strip()
            head, _, rest = body.partition('\n')
            head = head.strip()
            media = req.get('media')
            allowed = (PROPOSE, ESCALATE) if media else (ANSWER, ESCALATE)
            require(head in allowed, 'Reply did not start with ' + ' or '.join(allowed))
            rest = safe(rest.strip())
            if head == PROPOSE:
                rest = proposal(rest)
            else:
                require(rest and len(rest) <= 1500 if head == ANSWER else len(rest) <= 600, 'Answer empty or too long')
            reply = (head, rest)
        except (ValueError, TypeError, KeyError) as exc:
            result = exc
    with store.edit({'question_result': req['id']}, key=req['id']) as s:
        q = view(s)[req['question']]
        u = s['usage'][req['id']]
        require(q['owner'] == req['id'] and q['status'] == 'running', 'Stale result')
        u['ended'] = time.time()
        q['owner'] = ''
        if usage:
            from .reservations import settle
            settle(u, *usage)
        if reply and reply[0] == PROPOSE:
            from . import tool_schema
            cap = s['capabilities']['enrolled'].get(q.get('tool'))
            mismatch = tool_schema.validate(cap, q['media']['operation'], reply[1])
            if mismatch:
                result = ValueError("Proposal does not fit the tool's input schema: " + mismatch[:300])
                result.refusal = True
                reply = None
        if reply and reply[0] == PROPOSE:
            r = s['capabilities']['requests'].get(q['request'])
            if waiting(s, q):
                r['proposal'] = dict(arguments=reply[1], by=q['holder'], at=time.time(), question=q['id'],
                                     call=req['id'], tool_terms=r.get('tool_terms'))
                q.update(status='answered', answer='Proposed tool arguments for operator review',
                         answered_by=q['holder'], ended=time.time(), delivered=True)
                q['history'].append(dict(at=time.time(), event='proposed', holder=q['holder']))
            else:
                q.update(status='withdrawn', ended=time.time(), delivered=False)
            u.update(verified=True, phase='Media proposal recorded')
        elif reply and reply[0] == ANSWER:
            _deliver(s, q, reply[1], q['holder'])
            u.update(verified=True, phase='Question answered')
        elif reply:
            _escalate(s, q, 'Manager escalated: ' + (reply[1] or 'no reason'))
            u.update(verified=True, phase='Question escalated')
        else:
            if u['state'] != 'settled':
                u['state'] = 'error'
            u['failure'] = type(result).__name__
            reason = str(result)[:200] if getattr(result, 'refusal', False) else type(result).__name__
            q['history'].append(dict(at=time.time(), event='call failed', holder=q['holder'], why=reason))
            if q['attempt'] < auto.limits(s)['attempts']:
                q['status'] = 'ready'
            else:
                _escalate(s, q, 'Manager call failed: ' + reason)


def proposal(text):
    """Parse a manager's tool arguments with the same limits as hads_asset."""
    from . import design
    m = re.fullmatch(r'```[A-Za-z0-9_-]*\s*\n(.*?)\n?```', text, re.S)
    if m:
        text = m.group(1)
    try:
        args = json.loads(text)
    except ValueError:
        raise ValueError('Proposal is not one JSON object') from None
    require(isinstance(args, dict) and len(json.dumps(args)) <= 8000, 'Proposal is not one JSON object')
    require(not design.LOCAL.search(json.dumps(args)), 'Omit local file system paths from arguments')
    return args


def reconcile(s):
    for q in view(s).values():
        if q['status'] == 'running':
            if q['owner'] in s['usage']:
                s['usage'][q['owner']]['state'] = 'interrupted'
            q.update(status='ready', owner='')
            q['history'].append(dict(at=time.time(), event='interrupted', holder=q['holder']))


# ---------------------------------------------------------------- lead

def lead_answer(store, s, args):
    """hads_answer: the lead answers a question it holds."""
    require(isinstance(args, dict) and 'question' in args and set(args) <= {'question', 'answer', 'forward', 'memory'}
            and len({'answer', 'forward'} & set(args)) == 1 and not {'forward', 'memory'} <= set(args),
            'Supply question and either answer or forward')
    ref = args['question']
    if 'forward' in args:
        require(isinstance(ref, str) and len(ref) >= 6, 'Unknown question')
        hits = [k for k in view(s) if k.startswith(ref)]
        require(len(hits) == 1 and isinstance(args['forward'], str), 'Unknown question')
        return forward(store, s, hits[0], args['forward'])
    answer = args['answer']
    require(isinstance(answer, str) and answer.strip() and len(answer) <= 1500, 'answer: 1-1500 characters')
    answer = safe(answer.strip())
    require(isinstance(ref, str) and len(ref) >= 6, 'Unknown question')
    from . import succession
    with store.edit({'question_answer': ref}, 'lead', acquire=True) as now:
        require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
        hits = [k for k in view(now) if k.startswith(ref)]
        require(len(hits) == 1, 'Unknown question')
        q = view(now)[hits[0]]
        require(q['status'] == 'open' and q['holder'] == 'lead', 'Question is not waiting for you')
        pins = None
        if 'memory' in args:
            from .context import resolve_pins
            # Resolved in the asker's own scope: the lead names records, never reads private text.
            pins = resolve_pins(now, q['task'], args['memory'])
        _deliver(now, q, answer, 'lead')
        if pins and q['delivered']:
            now['tasks'][q['task']]['memory_pins'] = pins
        out = dict(question=q['id'][:8], delivered=q['delivered'])
        if pins:
            out['memory_pins'] = len(pins) if q['delivered'] else 0
        return out


# ---------------------------------------------------------------- operator (Outputs > Questions) and forwarding

def fingerprint(s, qid):
    from .workspace import digest
    q = view(s).get(qid)
    t = s['tasks'].get(q['task']) if q else None
    return digest(dict(q=q, t=t and {k: t.get(k) for k in ('status', 'question', 'capability_request', 'owner')}))


def actions(s, q):
    """Operator actions for q. Running calls and resolved questions have none."""
    if q['status'] not in ('open', 'ready') or not waiting(s, q):
        return []
    if q['scope'] == 'media':
        return ['withdraw']
    return ['answer', 'redirect', 'withdraw']


def targets(s, q):
    """Where a question can be redirected: the lead and eligible ancestor managers."""
    from .auto import limits
    L = limits(s)
    out, cur, seen = ['lead'], s['tasks'].get(s['tasks'][q['task']].get('parent') or ''), set()
    while cur and cur['id'] not in seen:
        seen.add(cur['id'])
        if eligible(s, cur, q['scope'], L):
            out.append(cur['id'])
        cur = s['tasks'].get(cur.get('parent') or '')
    return [x for x in out if x != q['holder']]


def _move(s, q, target, why, who):
    q['route'].append(target)
    q['history'].append(dict(at=time.time(), event='redirected by ' + who, holder=target, why=why[:300]))
    q.update(holder=target, status='open' if target == 'lead' else 'ready', owner='', attempt=0)
    t = s['tasks'][q['task']]
    t['reason'] = 'Question for ' + ('the lead' if target == 'lead' else target)


@resume.after('question decision')
def operator_act(store, qid, expected, action, text, target=None):
    """answer (text is the answer), redirect (to target), withdraw (text is the note for the worker)."""
    text = safe((text or '').strip())
    require(text and len(text) <= 1500, 'Supply 1-1500 characters')
    with store.edit({'question_operator': qid, 'action': action}, 'operator', acquire=True) as s:
        q = view(s).get(qid)
        require(q and fingerprint(s, qid) == expected, 'Changed since you looked. Refresh and review again')
        require(action in actions(s, q), 'Not available now')
        from . import notices
        notices.add(s, 'question', f"Question {qid[:8]} from {q['task']}: operator {action}"
                    + (f' to {target}' if target else ''))
        if action == 'answer':
            _deliver(s, q, text, 'operator')
        elif action == 'redirect':
            require(target in targets(s, q), 'Choose the lead or an authorized manager above this assignment')
            _move(s, q, target, text, 'operator')
        else:
            q.update(status='withdrawn', ended=time.time(), owner='')
            q['history'].append(dict(at=time.time(), event='withdrawn by operator', holder=q['holder'], why=text[:300]))
            t = s['tasks'][q['task']]
            if q['scope'] != 'media':
                answers = t.setdefault('answers', [])
                answers.append(dict(question=q['question'][:400], answer='No answer. Decide using your brief. ' + text,
                                    by='operator', at=time.time()))
                del answers[:-4]
                t.update(status='ready', reason='Question withdrawn by the operator')
                t.pop('question', None)
        return dict(question=qid[:8], status=q['status'], holder=q['holder'])


def forward(store, s, qid, target):
    """hads_answer with forward: the lead hands a technical question to an authorized manager."""
    from . import succession
    with store.edit({'question_forward': qid}, 'lead', acquire=True) as now:
        require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
        q = view(now)[qid]
        require(q['status'] == 'open' and q['holder'] == 'lead' and waiting(now, q), 'Question is not waiting for you')
        require(target in targets(now, q) and target != 'lead',
                'Forward only to an authorized manager above the asking assignment (manager_questions must be on)')
        _move(now, q, target, 'Forwarded by the lead', 'lead')
        return dict(question=qid[:8], forwarded=target)


def eligibility_reason(s, m, scope, L=None, tool=None):
    """Read-only reason for one potential holder; bool always agrees with eligible().

    Controller wording only: no prompt, answer or question text. Never changes routing."""
    if L is None:
        from .auto import limits
        L = limits(s)
    if m is None:
        return dict(eligible=False, reason='missing assignment')
    ok = eligible(s, m, scope, L, tool)
    if ok:
        return dict(eligible=True, reason='')
    from . import agent_clients, departments
    if m.get('role') != 'manager':
        reason = 'not a manager'
    elif m.get('retired'):
        reason = 'manager retired'
    elif m.get('status') in ('failed', 'cancelled'):
        reason = 'manager ' + str(m.get('status'))
    elif not L.get('manager_questions'):
        reason = 'manager_questions is off (operator limit)'
    elif agent_clients.manual(m.get('engine', 'opencode-go')):
        reason = 'manager runs on a manual/subscription engine'
    elif scope == 'media':
        if not m.get('department'):
            reason = 'no department envelope on this manager'
        else:
            allowed = departments.allowed_tools(s, m)
            if allowed is None:
                reason = 'department envelopes do not list specific tools; media needs an explicit tool allowance'
            else:
                reason = 'department tools do not list ' + str(tool)
    elif scope == 'creative':
        reason = 'creative direction is reserved for the operator; managers answer only technical or media questions'
    else:
        reason = 'scope ' + str(scope) + ' is not routed to managers'
    return dict(eligible=False, reason=reason)


def _trace_row(s, qid, q, L, tasks):
    origin = q.get('task')
    t = tasks.get(origin) if isinstance(tasks, dict) else None
    scope = q.get('scope') or 'technical'
    kind = 'creative' if scope == 'creative' else 'media' if scope == 'media' else 'technical'
    tool = q.get('tool') if scope == 'media' else None
    holders = [str(x) for x in (q.get('route') or []) if x]
    holder = str(q.get('holder') or '') or None
    if holder and holder not in holders:
        holders.append(holder)
    ancestors, skipped, seen = [], [], set()
    missing = None
    parent_id = t.get('parent') if isinstance(t, dict) else None
    if not isinstance(t, dict):
        missing = 'origin assignment ' + str(origin) + ' is missing'
        cur = None
    elif parent_id and parent_id not in tasks:
        missing = 'unknown parent ' + str(parent_id)
        cur = None
    else:
        cur = tasks.get(parent_id) if parent_id else None
    while cur and cur.get('id') not in seen:
        seen.add(cur['id'])
        ev = eligibility_reason(s, cur, scope, L, tool)
        row = dict(id=cur['id'], path=cur.get('path'), role=cur.get('role'), status=cur.get('status'),
                   retired=bool(cur.get('retired')), engine=cur.get('engine', 'opencode-go'),
                   tried=cur['id'] in holders, current=cur['id'] == holder,
                   eligible=bool(ev['eligible']), reason=str(ev['reason'])[:160])
        ancestors.append(row)
        if not ev['eligible']:
            skipped.append(dict(id=cur['id'], reason=row['reason'], tried=row['tried'], current=row['current']))
        cur = tasks.get(cur.get('parent') or '')
    holder_ok, holder_reason = True, ''
    if holder and holder != 'lead':
        ev = eligibility_reason(s, tasks.get(holder), scope, L, tool)
        holder_ok, holder_reason = bool(ev['eligible']), str(ev['reason'])[:160]
    elif not holder:
        holder_ok, holder_reason = False, 'no current holder recorded'
    elif kind == 'creative':
        holder_reason = 'creative direction stays with the operator; the lead relays it'
    else:
        holder_reason = 'held by the lead after routing'
    nearest = route(s, origin, scope, tried=(), tool=tool)
    next_holder = 'lead' if not holder or holder == 'lead' else route(s, origin, scope, tried=set(holders), tool=tool)
    stale = bool(holder and holder != 'lead' and not holder_ok)
    return dict(id=qid, task=origin, task_path=(t.get('path') if isinstance(t, dict) else None),
                kind=kind, scope=scope, status=q.get('status'), active=q.get('status') in ACTIVE,
                holder=holder, tried=holders, holder_eligible=holder_ok, holder_reason=holder_reason,
                holder_matches_nearest=(holder == nearest), stale_holder=stale,
                nearest_eligible=nearest, would_route_now=nearest, next_if_ineligible=next_holder,
                escalation=len(holders) > 1, tool=tool, human_required=(kind == 'creative' or holder == 'lead'),
                ancestors=ancestors[:8], skipped=skipped[:8], missing_chain=missing,
                reason=('holder ' + str(holder) + ' is no longer eligible (' + holder_reason + '); next would be '
                        + str(next_holder) if stale else '' if holder_ok else holder_reason))


def route_trace(s, qid=None):
    """Read-only trace of question routing using the same eligible()/route() rules as dispatch.

    With qid, traces that question (any status); otherwise traces the active/routed questions
    (open, ready, running, escalated; bounded to the most recent MAX_TRACE). Reports the holder,
    tried chain, ancestors with eligibility and skip reasons, the nearest eligible ancestor, the
    next holder if the current holder became ineligible, and whether the question is
    creative/media/technical. It never changes a holder, route or question."""
    from .auto import limits
    L = limits(s)
    qs = view(s)
    tasks = s.get('tasks') or {}
    if qid is not None:
        q = qs.get(qid)
        require(q is not None, 'Unknown question')
        rows = [_trace_row(s, qid, q, L, tasks)]
        total = 1
    else:
        live = sorted(((k, v) for k, v in qs.items() if v.get('status') in TRACE_ACTIVE),
                      key=lambda kv: (kv[1].get('created') or 0, kv[0]))
        total = len(live)
        rows = [_trace_row(s, k, v, L, tasks) for k, v in live[-MAX_TRACE:]]
    return dict(read_only=True, mode=('question' if qid is not None else 'active'), questions=rows, total=total,
                shown=len(rows), truncated=total > len(rows),
                note='Read-only trace using the same eligible() and route() rules as dispatch; it never changes a holder, route or question.')


def trace_brief(trace, limit=4):
    """Compact projection of route_trace() for lead recovery and run diagnostics."""
    rows = list((trace or {}).get('questions') or [])[-limit:]
    return dict(read_only=True, total=int((trace or {}).get('total', len(rows))), shown=len(rows),
                truncated=bool((trace or {}).get('truncated')) or int((trace or {}).get('shown', len(rows))) > len(rows),
                mode=(trace or {}).get('mode'),
                rules='nearest eligible ancestor manager by eligible()/route(); creative reaches the operator (lead)',
                questions=[dict(id=str(q.get('id') or '')[:12], task=q.get('task'), task_path=q.get('task_path'),
                                kind=q.get('kind'), scope=q.get('scope'), status=q.get('status'), active=q.get('active'),
                                holder=q.get('holder'), tried=list(q.get('tried') or [])[:8],
                                holder_eligible=q.get('holder_eligible'), holder_reason=str(q.get('holder_reason') or '')[:140],
                                holder_matches_nearest=q.get('holder_matches_nearest'), stale_holder=q.get('stale_holder'),
                                nearest_eligible=q.get('nearest_eligible'), would_route_now=q.get('would_route_now'),
                                next_if_ineligible=q.get('next_if_ineligible'), escalation=q.get('escalation'),
                                tool=q.get('tool'), human_required=q.get('human_required'),
                                skipped=[dict(id=x.get('id'), reason=str(x.get('reason') or '')[:120],
                                              tried=x.get('tried'), current=x.get('current'))
                                         for x in (q.get('skipped') or [])[:4]],
                                missing_chain=q.get('missing_chain'), reason=str(q.get('reason') or '')[:160])
                            for q in rows],
                note='Bounded read-only routing trace; routing rules are unchanged.')


def trace_text(trace):
    """Plain-text lines for a lead/diagnostic report (bounded, controller wording only)."""
    lines = []
    for r in (trace or {}).get('questions') or []:
        lines.append(f"Question {str(r.get('id'))[:8]} from {r.get('task')} · {r.get('kind')}/{r.get('scope')} · "
                     f"{r.get('status')} → holder {r.get('holder')}"
                     + ('' if r.get('holder_eligible') else ' (' + str(r.get('holder_reason') or '') + ')')
                     + ' · nearest eligible ' + str(r.get('nearest_eligible'))
                     + (' · next if holder ineligible: ' + str(r.get('next_if_ineligible'))
                        if r.get('next_if_ineligible') != r.get('holder') else ''))
        for x in r.get('skipped') or []:
            lines.append('  skipped ' + str(x.get('id')) + ': ' + str(x.get('reason'))
                         + (' [tried]' if x.get('tried') else '') + (' [current]' if x.get('current') else ''))
    return '\n'.join(lines)[:8000]


def summary(s):
    rows = sorted(view(s).values(), key=lambda q: q['created'])
    return dict(
        for_lead=[dict(id=q['id'][:8], task=q['task'], scope=q['scope'], question=q['question'][:400],
                       options=q['options'], route=q['route']) for q in rows if q['status'] == 'open'][:12],
        for_lead_total=sum(q['status'] == 'open' for q in rows),
        with_managers=[dict(id=q['id'][:8], task=q['task'], manager=q['holder'], state=q['status'])
                       for q in rows if q['status'] in ('ready', 'running')][:12],
        recent=[dict(id=q['id'][:8], task=q['task'], state=q['status'], by=q.get('answered_by'),
                     delivered=q.get('delivered')) for q in rows if q['status'] not in ACTIVE][-8:])
