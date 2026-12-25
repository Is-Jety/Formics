"""One follow-up intent for one recorded operator decision. Read/write ledger helper, no effects.

Auto-resume is opt-in and stays in auto.resume_after_operator; this module only records, inside the
ledger, that a committed operator decision may unblock work. One decision produces at most one
current intent. The intent is tied to the decision receipt and to the plan/run identity it was
recorded for:

  - merge() is pure over a state mapping and idempotent: duplicate delivery for the same decision
    and plan returns the existing intent; a restart finds it in the ledger and converges on it; a
    different plan identity supersedes the old intent and records a new one tied to the current
    plan.
  - settle() records the outcome auto.resume_after_operator returned ('started' or the gate text
    that held it) and never downgrades an already started intent.
  - gates() is a read-only snapshot of the current stop state, lead authority, blockers, budget and
    one-file scope plus unconfirmed holds / uncertain outcomes. It never clears a hold, never
    retries work and never starts a run.

No schema migration: ledgers without 'followups' simply have no recorded intent. No new authority:
creating and settling an intent is bookkeeping next to existing operator decisions; the only code
that can start a run is the existing run gate path."""
import time
from .workspace import digest

KEEP = 64
WORK_CAP = 48


# ---------------------------------------------------------------- identities


def plan_id(s):
    """Stable digest of the plan shape (assignments, paths, deps, parents, children, roles)."""
    tasks = s.get('tasks') or {}
    shape = sorted((str(k), str(t.get('path') or ''), tuple(sorted(str(d) for d in (t.get('deps') or []))),
                    str(t.get('parent') or ''), tuple(sorted(str(c) for c in (t.get('children') or []))),
                    str(t.get('role') or 'worker')) for k, t in tasks.items() if isinstance(t, dict))
    b = s.get('build') or {}
    base = b.get('baseline') or {}
    return digest(dict(tasks=shape, title=str(b.get('title') or ''), goal=str(s.get('goal') or '')[:32000],
                       baseline=dict(number=base.get('number'), id=base.get('id'))))[:16]


def run_identity(s):
    run = ((s.get('build') or {}).get('auto') or {}).get('run') or {}
    return dict(run_id=run.get('run_id'), state=run.get('state') or 'idle', generation=s.get('generation', 0))


def key(decision_id, plan, run_id=None):
    return digest([str(decision_id), str(plan), str(run_id or '')])[:20]


# ---------------------------------------------------------------- read-only observations


def pending_work(s):
    """Work that can proceed now without waiting on another operator decision."""
    from . import assets, planning, questions
    tasks = sorted(k for k, t in (s.get('tasks') or {}).items() if isinstance(t, dict) and t.get('status') == 'ready')
    jobs = list(planning.ready(s))
    assets_ready = list(assets.ready(s))
    asks = list(questions.ready(s))
    return dict(tasks=tasks[:WORK_CAP], planning=jobs[:32], assets=assets_ready[:32], questions=asks[:32],
                counts=dict(tasks=len(tasks), planning=len(jobs), assets=len(assets_ready), questions=len(asks)),
                count=len(tasks) + len(jobs) + len(assets_ready) + len(asks))


def budget(s):
    """Read-only budget picture; holds are shown, never released."""
    from . import provider_limits, reservations, run_limits
    from .accounting import spent
    auto_cfg = (s.get('build') or {}).get('auto')
    L = run_limits.limits(s) if auto_cfg else dict(run_limits.DEFAULT_LIMITS)
    used = round(spent(s), 6)
    cap = L.get('spend_cap', 0.0)
    provider = ''
    if auto_cfg:
        try:
            provider = provider_limits.blocked(s, 'opencode-go', reservations.floor('opencode-go')) or ''
        except Exception:
            provider = ''
    return dict(spend_cap=cap, spent=used, call_bound=reservations.CALL_BOUND, headroom=round(cap - used, 6),
                spend_ok=not (used + reservations.CALL_BOUND > cap), provider_blocked=provider or None)


def uncertain(s):
    """Unconfirmed holds and outcomes whose external effect is unknown. Bounded; never cleared here."""
    out = []
    auto_cfg = (s.get('build') or {}).get('auto') or {}
    run = auto_cfg.get('run') or {}
    if run.get('client_pause'):
        out.append(dict(kind='hold', id='client_pause', text='Dispatch paused after repeated client startup failures.'))
    only = run.get('only') or run.get('pending_only')
    if run.get('hold_resume') or only:
        out.append(dict(kind='hold', id='one_file', text='One-file isolation hold'+(' for '+str(only) if only else '')+'.'))
    for k, u in sorted((s.get('usage') or {}).items(), key=lambda kv: str(kv[0])):
        if not isinstance(u, dict):
            continue
        if u.get('state') in ('reserved', 'interrupted'):
            out.append(dict(kind='usage', id=k, state=u['state'], task=u.get('task'),
                            text='Call '+str(k)[:8]+' is '+u['state']+'.'))
        if len(out) >= 12:
            break
    try:
        from . import assets
        for k, j in sorted((assets.view(s).get('jobs') or {}).items()):
            late = any(x.get('hash') and not x.get('staged') for x in (j.get('late') or []))
            if j.get('status') == 'interrupted' or late:
                out.append(dict(kind='asset-job', id=k, status=j.get('status'),
                                text='Media job '+str(k)+' '+str(j.get('status'))+(' with an unstaged late result' if late else '')+'.'))
    except Exception:
        pass
    for k, t in sorted((s.get('tasks') or {}).items()):
        if isinstance(t, dict) and t.get('status') in ('running', 'validating'):
            out.append(dict(kind='task', id=k, status=t.get('status'), text='Task '+str(k)+' is '+str(t.get('status'))+'.'))
    try:
        from . import questions
        for k, q in sorted((questions.view(s) or {}).items()):
            if q.get('status') == 'running':
                out.append(dict(kind='question', id=k, status='running', text='Question call '+str(k)[:8]+' is running.'))
    except Exception:
        pass
    try:
        from . import planning
        for k, j in sorted((planning.jobs(s) or {}).items()):
            if j.get('status') == 'running':
                out.append(dict(kind='planning-job', id=k, status='running', text='Planning job '+str(k)+' is running.'))
    except Exception:
        pass
    return out[:16]


def blockers(s):
    """State-only blockers mirroring the checks resume_after_operator / start_check apply, without effects."""
    out = []
    tasks = s.get('tasks') or {}
    if not tasks:
        return [dict(code='plan', text='Plan first.')]
    auto_cfg = (s.get('build') or {}).get('auto')
    if not auto_cfg:
        return [dict(code='not_auto', text='This project has no autonomous run.')]
    from . import agent_clients, assets, auto, planning, profiles, questions, reviews, run_limits, reservations
    from .accounting import spent
    L = run_limits.limits(s)
    pending = reviews.pending(s)
    try:
        if not auto.priority(s) and pending and not any(t.get('status') == 'failed' for t in tasks.values()):
            note = ('Review staged files with hads_review before resuming.' if
                    all(r.get('delegated') for r in pending.values()) else
                    'Review staged files in Monitor > Reviews before resuming.')
            out.append(dict(code='review', text=note))
        if (any(agent_clients.manual(t.get('engine', 'opencode-go')) for t in tasks.values() if isinstance(t, dict))
                and not planning.ready(s) and not assets.ready(s) and not questions.ready(s)
                and not any(t.get('engine') == 'opencode-go' and (t.get('status') == 'ready' or
                            t.get('status') == 'failed' and auto.attempts_left(t, L)) for t in tasks.values())):
            out.append(dict(code='manual_only', text='Use hads_worker for a ready subscription assignment.'))
        issues = profiles.preflight(s)
        if issues:
            out.append(dict(code='preflight', text='Resolve preflight before starting. ' + '; '.join(issues)[:300]))
        used = spent(s)
        if used + reservations.CALL_BOUND > L.get('spend_cap', 0.0) and not any(
                b['code'] == 'preflight' and 'Spend cap' in b['text'] for b in out):
            out.append(dict(code='spend_cap', text='Spend cap reached or would be exceeded.'))
        if len(s.get('usage') or {}) >= auto.request_cap(s, L):
            out.append(dict(code='request_cap', text='Request limit reached.'))
        retryable = [k for k, t in tasks.items() if t.get('status') == 'failed' and auto.attempts_left(t, L)]
        if (not retryable and not planning.ready(s) and not questions.ready(s)
                and not any(t.get('status') in ('ready', 'running', 'waiting') for t in tasks.values())):
            failed = [t.get('path') for t in tasks.values() if t.get('status') == 'failed']
            out.append(dict(code='nothing_left', text='Nothing left to run.' + (
                f" {len(failed)} file(s) used all {L['attempts']} attempts. Ask the user to raise Attempts per file."
                if failed else '')))
    except Exception:
        return out
    return out[:12]


def gates(s):
    """Read-only gate snapshot: opt-in state, stop, authority, blockers, budget, scope and holds."""
    auto_cfg = (s.get('build') or {}).get('auto')
    run = (auto_cfg or {}).get('run') or {}
    try:
        from . import run_limits, succession
        L = run_limits.limits(s) if auto_cfg else dict(run_limits.DEFAULT_LIMITS)
        lead = succession.epoch(s)
    except Exception:
        L = {}
        lead = 0
    try:
        work = pending_work(s) if auto_cfg else dict(count=0)
        bl = blockers(s) if auto_cfg else []
        unc = uncertain(s)
        bud = budget(s)
    except Exception:
        work, bl, unc, bud = dict(count=0), [], [], {}
    return dict(auto_resume=bool(L.get('auto_resume')), stop=bool(run.get('stop')),
                run_state=run.get('state') or 'idle', run_id=run.get('run_id'),
                scope=dict(only=run.get('only'), pending_only=run.get('pending_only'),
                           hold_resume=bool(run.get('hold_resume')), client_pause=bool(run.get('client_pause'))),
                authority=dict(lead=lead, owner=bool(s.get('owner')), generation=s.get('generation', 0),
                               lease_active=bool(s.get('owner') and (s.get('lease') or 0) > time.time())),
                budget=bud, ready=bool(work.get('count')), work=work, blockers=bl, uncertain=unc)


# ---------------------------------------------------------------- pure ledger mutations


def _intents(s):
    return [v for v in (s.get('followups') or {}).values() if isinstance(v, dict)]


def merge(s, receipt, now=None):
    """Pure, idempotent over state s. Returns (intent, created). Never raises on old ledgers."""
    if not isinstance(receipt, dict) or not receipt.get('id') or not receipt.get('seq'):
        return None, False
    if not (s.get('build') or {}).get('auto') or not isinstance(s.get('tasks'), dict):
        return None, False
    now = time.time() if now is None else now
    decision = str(receipt['id'])
    try:
        plan = plan_id(s)
        ident = run_identity(s)
    except Exception:
        return None, False
    bucket = s.setdefault('followups', {})
    same = [v for v in bucket.values() if isinstance(v, dict) and v.get('decision') == decision
            and v.get('plan') == plan and v.get('status') != 'superseded']
    if same:
        return max(same, key=lambda v: v.get('updated') or v.get('created') or 0), False
    for v in bucket.values():
        if (isinstance(v, dict) and v.get('decision') == decision and v.get('plan') != plan
                and v.get('status') in ('open', 'held')):
            v.update(status='superseded', reason='Plan changed since this follow-up was recorded', updated=now)
    iid = key(decision, plan, ident['run_id'])
    n = 1
    while iid in bucket and bucket[iid].get('decision') != decision:
        n += 1
        iid = key(decision, plan, f"{ident['run_id'] or ''}#{n}")
    snapshot = gates(s)
    try:
        work = pending_work(s) if (s.get('build') or {}).get('auto') else dict(count=0)
    except Exception:
        work = dict(count=0)
    intent = dict(id=iid, decision=decision, kind=str(receipt.get('kind') or 'decision'),
                  choice=receipt.get('decision'), seq=receipt['seq'], target=str(receipt.get('target') or '')[:80],
                  plan=plan, run_id=ident['run_id'], generation=ident['generation'],
                  lead=snapshot['authority']['lead'], created=now, updated=now, status='open', outcome=None,
                  started_run=None, work=work, gates=snapshot)
    bucket[iid] = intent
    if len(bucket) > KEEP:
        for old in sorted((v for v in bucket.values() if isinstance(v, dict)),
                          key=lambda v: v.get('created') or 0)[:-KEEP]:
            bucket.pop(old.get('id'), None)
    return intent, True


def settle(s, decision, outcome, run_id=None, now=None):
    """Pure. Record the observed auto-resume outcome on the decision's current intent."""
    if not isinstance(outcome, str):
        outcome = str(outcome)
    now = time.time() if now is None else now
    rows = [v for v in _intents(s) if v.get('decision') == decision and v.get('status') != 'superseded']
    if not rows:
        return None
    intent = max(rows, key=lambda v: v.get('created') or 0)
    if intent.get('status') == 'started' and outcome != 'started':
        return intent
    if outcome == 'started':
        started = run_id or run_identity(s)['run_id']
        intent.update(status='started', outcome='started', started_run=started, updated=now)
    elif outcome == 'off':
        intent.update(status='held', outcome='off', reason='Auto-resume is off (opt-in).', updated=now)
    else:
        intent.update(status='held', outcome=outcome[:200], reason=outcome[:200], updated=now)
    return intent


def reconcile(s, events=None, now=None):
    """Pure restart convergence. Open intents settle from the same committed-event evidence
    receipts.reconcile uses (a resume_receipt event, or a unique auto_resume launch event with a
    run id); open/held intents tied to a plan that has since changed become stale. No effects of
    its own: callers run it inside their own ledger transaction on load/reconcile."""
    now = time.time() if now is None else now
    if not (s.get('build') or {}).get('auto'):
        return []
    try:
        plan = plan_id(s)
    except Exception:
        return []
    evidence = {}
    try:
        from . import receipts
        for r in receipts.reconcile(s, events):
            if r.get('evidence'):
                evidence[r['id']] = r
    except Exception:
        evidence = {}
    changed = []
    for v in _intents(s):
        hit = evidence.get(v.get('decision')) if v.get('status') == 'open' else None
        if hit:
            st, outcome, rid = hit['status'], hit.get('outcome') or '', hit.get('run_id')
            if st == 'started':
                v.update(status='started', outcome='started', started_run=rid, updated=now,
                         evidence_seq=(hit.get('evidence') or {}).get('seq'))
            elif st == 'off':
                v.update(status='held', outcome='off', reason='Auto-resume is off (opt-in).', updated=now,
                         evidence_seq=(hit.get('evidence') or {}).get('seq'))
            else:
                v.update(status='held', outcome=outcome[:200], reason=outcome[:200], updated=now,
                         evidence_seq=(hit.get('evidence') or {}).get('seq'))
            changed.append(v.get('id'))
            continue
        if v.get('status') in ('open', 'held') and v.get('plan') != plan:
            v.update(status='superseded', reason='Plan changed since this follow-up was recorded', updated=now)
            changed.append(v.get('id'))
    return changed


# ---------------------------------------------------------------- store wrappers


def record(store, receipt, now=None):
    """Idempotent wrapper. Returns the intent (existing or new) or None for a non-committed receipt."""
    if not isinstance(receipt, dict) or not receipt.get('id') or not receipt.get('seq'):
        return None
    probe = store.read()
    try:
        intent, created = merge(probe, receipt, now)
    except Exception:
        return None
    if intent is None or not created:
        return intent
    with store.edit({'followup': receipt['id']}, 'operator', acquire=True) as s:
        intent, created = merge(s, receipt, now)
    return intent


def record_for(store, kind=None):
    """Idempotent hook: ensure the latest committed receipt (of kind, when given) has an intent."""
    s = store.read()
    rows = [r for r in (s.get('decision_receipts') or [])
            if isinstance(r, dict) and r.get('id') and r.get('seq') and (kind is None or r.get('kind') == kind)]
    if not rows:
        return None
    receipt = rows[-1]
    probe = store.read()
    try:
        intent, created = merge(probe, receipt)
    except Exception:
        return None
    if intent is None or not created:
        return intent
    return record(store, receipt)


def for_decision(s, decision):
    """The current recorded intent for a decision, or None."""
    rows = [v for v in _intents(s) if v.get('decision') == decision and v.get('status') != 'superseded']
    return max(rows, key=lambda v: v.get('created') or 0) if rows else None


def pending(s):
    """Open intents whose auto-resume outcome has not been observed yet."""
    return [v for v in _intents(s) if v.get('status') == 'open']


def counts(s):
    """Read-only intent counts by recorded status (additive for run diagnostics)."""
    out = {}
    for v in _intents(s):
        key = str(v.get('status') or 'unknown')
        out[key] = out.get(key, 0) + 1
    return out


def summary(s, limit=6):
    """Bounded read-only rows for status and the lead."""
    rows = sorted(_intents(s), key=lambda v: v.get('created') or 0)[-limit:]
    return [dict(id=v.get('id'), decision=str(v.get('decision') or '')[:12], kind=v.get('kind'), state=v.get('status'),
                 outcome=str(v.get('outcome') or '')[:160], run_id=v.get('run_id'), started_run=v.get('started_run'),
                 plan=v.get('plan'), work=(v.get('work') or {}).get('count', 0),
                 auto_resume=bool((v.get('gates') or {}).get('auto_resume')),
                 uncertain=len((v.get('gates') or {}).get('uncertain') or [])) for v in rows]


def describe(s, intent):
    """Short operator/lead text for one recorded intent."""
    if not intent:
        return 'No follow-up intent recorded for this decision.'
    g = intent.get('gates') or {}
    lines = [f"Follow-up for {intent.get('kind')} decision {str(intent.get('decision') or '')[:12]} · {intent.get('status')}"
             + (f" · {intent.get('reason')}" if intent.get('reason') else '')]
    lines.append('Plan '+str(intent.get('plan'))+' · run '+str(intent.get('run_id') or 'not started'))
    work = intent.get('work') or {}
    if work.get('count'):
        parts = []
        for k in ('tasks', 'planning', 'assets', 'questions'):
            if work.get(k):
                parts.append(f"{k} {', '.join(str(x) for x in work[k][:6])}{' …' if len(work[k]) > 6 else ''}")
        lines.append('Work that can proceed: '+'; '.join(parts))
    else:
        lines.append('No ready work recorded at the decision.')
    lines.append('Auto-resume was ' + ('on' if g.get('auto_resume') else 'off (opt-in)')
                 + '; scope: '+json_scope(g.get('scope') or {}))
    if g.get('blockers'):
        lines.append('Gates then: '+'; '.join(b.get('text', '') for b in g['blockers'][:3]))
    if g.get('uncertain'):
        lines.append('Holds / uncertain outcomes kept: '+'; '.join(u.get('text', '') for u in g['uncertain'][:3]))
    now = gates(s)
    lines.append('Now: '+('ready' if now.get('ready') else 'no ready work')+', auto-resume '
                 + ('on' if now.get('auto_resume') else 'off')+', run '+str(now.get('run_state'))
                 + (', lead epoch '+str((now.get('authority') or {}).get('lead'))))
    if now.get('uncertain'):
        lines.append('Current holds / uncertain outcomes: '+'; '.join(u.get('text', '') for u in now['uncertain'][:4]))
    return '\n'.join(lines)


def json_scope(scope):
    out = []
    if scope.get('only'):
        out.append('only '+str(scope['only']))
    if scope.get('pending_only'):
        out.append('pending_only '+str(scope['pending_only']))
    if scope.get('hold_resume'):
        out.append('hold_resume')
    if scope.get('client_pause'):
        out.append('client_pause')
    return ', '.join(out) or 'normal'
