"""Decision and resume receipts: read-only lookup, evidence reconciliation and explicit recheck.

Every operator decision in a project stamped by resume.after gets one `decision_receipts` row. The
decision transaction writes `outcome='Resume not yet confirmed'`; resume.complete later records the
observed auto-resume result (and the run id when a run started). If the process stops between those
two transactions the pending row stays in the ledger. This module makes that row discoverable on
reopen and gives Monitor, the lead and the operator one consistent explanation:

  - lookup()/summary() show each recorded decision's receipt outcome, the related run and the
    remaining blocker under the current gates (read-only; mirrors auto.resume_after_operator and
    auto.start_check without starting anything).
  - reconcile() reads committed events only: a `resume_receipt` event for this receipt, or (when
    exactly one unresolved receipt has that kind) a later unambiguous `auto_resume` launch event
    with a run id. No event means no evidence: the row stays pending rather than guessing.
  - recheck() is the explicit operator fallback: it re-runs the existing run gates
    (auto.resume_after_operator) once, rejects a stale digest or an already confirmed receipt, and
    completes the receipt with the observed result. It never bypasses the opt-in auto_resume
    setting, a stop, one-file isolation holds or any other gate.

Nothing here starts a run on read, and no stored state is migrated: old ledgers without receipts
simply have nothing to look up."""
from .workspace import digest, require

PENDING = 'Resume not yet confirmed'
MAX_EVENTS = 300


def _rows(s):
    return [r for r in (s.get('decision_receipts') or []) if isinstance(r, dict) and r.get('id')]


def status_of(row):
    """Classify a receipt row: started, pending, off, held, or unrecorded (legacy/minimal row)."""
    if not isinstance(row, dict):
        return 'unrecorded'
    outcome = row.get('outcome')
    if outcome == 'started':
        return 'started'
    if not row.get('seq'):
        return 'unrecorded'
    if outcome in (None, '', PENDING):
        return 'pending'
    if outcome == 'off':
        return 'off'
    return 'held'


def _run(s):
    return ((s.get('build') or {}).get('auto') or {}).get('run') or {}


def _related(s):
    run = _run(s)
    return dict(run_id=run.get('run_id'), state=run.get('state') or 'idle', reason=str(run.get('reason') or '')[:200],
                stop=bool(run.get('stop')), requested=run.get('requested'), started=run.get('started'),
                ended=run.get('ended'), only=run.get('only') or run.get('pending_only'),
                hold_resume=bool(run.get('hold_resume')), client_pause=bool(run.get('client_pause')))


# ---------------------------------------------------------------- remaining blocker (read only)


def _block(code, text, raw=None, **extra):
    out = dict(code=code, text=str(text)[:260], raw=str(raw if raw is not None else text)[:260],
               ready=False, complete=False)
    out.update(extra)
    return out


def remaining(s, repo=None):
    """What still blocks an automatic resume now, with the same order as the existing run gates.

    Read-only. State-only checks always run; the workspace manifest check runs only when repo is
    given. Text mirrors auto.resume_after_operator / auto.start_check for consistency; `code` is a
    stable label for UI and lead tools."""
    b = s.get('build') or {}
    if not b.get('auto'):
        return _block('not_auto', 'This project has no autonomous run; nothing resumes automatically.')
    from . import agent_clients, assets, auto, planning, profiles, questions, reviews, run_limits, run_scope
    L = run_limits.limits(s)
    run = b['auto']['run']
    if not L.get('auto_resume'):
        return _block('off', 'Auto-resume is off. It is opt-in in Settings; ask the lead to run hads_run when work is ready.',
                      raw='off')
    if run.get('client_pause'):
        return _block('client_pause', run_scope.CLIENT_PAUSE, raw=run_scope.CLIENT_PAUSE)
    if run.get('hold_resume') or run.get('only'):
        return _block('scope_hold', 'One-file work paused. Ask the lead to start an explicit run or resume only that file.',
                      raw='one-file work paused. Ask the lead to start an explicit run')
    if run.get('stop') or run.get('state') not in ('stopped', 'done', 'idle'):
        return _block('run_state', 'Run state: ' + str(run.get('state')) + (
            '. Stop is requested; running requests finish first.' if run.get('stop') else '.'),
            raw='run state ' + str(run.get('state')))
    tasks = s.get('tasks') or {}
    work = bool(auto.priority(s)) or bool(planning.ready(s)) or bool(assets.ready(s)) or bool(questions.ready(s))
    if not work:
        complete = (bool(tasks) and all(t.get('status') == 'verified' for t in tasks.values())
                    and not reviews.pending(s))
        if complete:
            return _block('no_ready_work', 'Run complete. Nothing left to run.', raw='no ready work', complete=True)
        return _block('no_ready_work', 'No ready work yet. Check pending reviews, design decisions or blocked assignments.',
                      raw='no ready work')
    pending = reviews.pending(s)
    if not auto.priority(s) and pending and not any(t.get('status') == 'failed' for t in tasks.values()):
        note = ('Review staged files with hads_review before resuming.' if all(r.get('delegated') for r in pending.values())
                else 'Review staged files in Monitor > Reviews before resuming.')
        return _block('review', note, raw=note)
    if (any(agent_clients.manual(t.get('engine', 'opencode-go')) for t in tasks.values())
            and not planning.ready(s) and not assets.ready(s) and not questions.ready(s)
            and not any(t.get('engine') == 'opencode-go' and (t.get('status') == 'ready' or
                        t.get('status') == 'failed' and auto.attempts_left(t, L)) for t in tasks.values())):
        note = 'Use hads_worker for a ready subscription assignment.'
        return _block('manual_only', note, raw=note)
    issues = profiles.preflight(s)
    if issues:
        raw = 'Resolve preflight before starting. ' + '; '.join(issues)
        return _block('preflight', raw, raw=raw)
    if repo is not None:
        from .workspace import manifest
        try:
            changed = manifest(str(repo)) != s.get('snapshot')
        except OSError:
            return _block('workspace', 'Project folder is unavailable. Check the project binding.')
        if changed:
            raw = 'Project files changed outside Formics. Ask the user to look at Home in Formics and accept them.'
            return _block('external_change', raw, raw=raw)
    retryable = [k for k, t in tasks.items() if t.get('status') == 'failed' and auto.attempts_left(t, L)]
    if (not retryable and not planning.ready(s) and not questions.ready(s)
            and not any(t.get('status') in ('ready', 'running', 'waiting') for t in tasks.values())):
        failed = [t['path'] for t in tasks.values() if t.get('status') == 'failed']
        raw = 'Nothing left to run.' + (
            f" {len(failed)} file(s) used all {L['attempts']} attempts. Ask the user to raise Attempts per file "
            'in Monitor Settings, then call hads_run again.' if failed else '')
        return _block('nothing_left', raw, raw=raw)
    return dict(code='ready', raw='ready', text='Work is ready; the existing run gates can start it.',
                ready=True, complete=False)


# ---------------------------------------------------------------- committed-event evidence


def events(store, s, pages=12):
    """Recent committed events, reaching back to the oldest unresolved pending receipt (bounded)."""
    try:
        cursor = int(s.get('cursor') or 0)
        pending = [r['seq'] for r in _rows(s) if status_of(r) == 'pending'
                   and isinstance(r.get('seq'), int) and r['seq'] > 0]
        after = max(0, cursor - 25)
        if pending:
            after = max(0, min([after] + [q - 1 for q in pending]))
        out, seen = [], set()
        for _ in range(max(1, pages)):
            batch = store.events(after)
            if not batch:
                break
            last = after
            for e in batch:
                seq = e.get('seq')
                if not isinstance(seq, int) or seq <= after or seq in seen or seq > cursor:
                    continue
                last = max(last, seq)
                body = e.get('body')
                if not isinstance(body, dict):
                    continue                    # only structured controller events can be receipt evidence
                seen.add(seq)
                out.append(dict(seq=seq, actor=e.get('actor'), body=body))
                if len(out) >= MAX_EVENTS:
                    break
            if last <= after or len(out) >= MAX_EVENTS:
                break
            after = last
            if after >= cursor:
                break
        return out
    except Exception:
        return []


def _apply(row, evidence):
    r = dict(row)
    if not evidence:
        return r
    body = evidence.get('body') or {}
    if evidence.get('kind') == 'resume_event':
        if body.get('outcome') is not None:
            r['outcome'] = body.get('outcome')
        if 'run_id' in body:
            r['run_id'] = body.get('run_id')
    elif evidence.get('kind') == 'auto_resume_event':
        r['outcome'] = 'started'
        r['run_id'] = body.get('run_id')
    return r


def reconcile(s, events=None, rem=None):
    """Read-only reconciliation of receipt rows against committed events.

    Evidence is used only when it is sufficient: a committed resume_receipt event naming this
    receipt, or a later auto_resume launch event when exactly one unresolved receipt of that kind
    exists. Otherwise the receipt stays pending and exposes can_recheck."""
    rows = _rows(s)
    if not rows:
        return []
    rem = remaining(s) if rem is None else rem
    evs = sorted((e for e in (events or []) if isinstance(e, dict) and isinstance(e.get('seq'), int)),
                 key=lambda e: e['seq'])
    pending = {r['id'] for r in rows if status_of(r) == 'pending' and r.get('seq')}
    direct = {}
    for e in evs:
        b = e.get('body') if isinstance(e.get('body'), dict) else {}
        mid = b.get('resume_receipt')
        if mid in pending and b.get('outcome') is not None:
            direct[mid] = e
    out = []
    for r in rows:
        if status_of(r) != 'pending' or not r.get('seq'):
            out.append(_view(s, r, None, rem))
            continue
        ev = direct.get(r['id'])
        if ev:
            out.append(_view(s, r, dict(kind='resume_event', seq=ev['seq'], actor=ev.get('actor'),
                                        body=ev.get('body') or {}), rem))
            continue
        same_kind = [x for x in rows if status_of(x) == 'pending' and x.get('seq')
                     and x.get('kind') == r.get('kind') and x['id'] not in direct]
        hit = None
        if len(same_kind) == 1:
            for e in evs:
                b = e.get('body') if isinstance(e.get('body'), dict) else {}
                if e['seq'] > r['seq'] and b.get('auto_resume') == r.get('kind') and b.get('run_id'):
                    hit = e
        out.append(_view(s, r, dict(kind='auto_resume_event', seq=hit['seq'], actor=hit.get('actor'),
                                    body=hit.get('body') or {}) if hit else None, rem))
    return out


def _blocker(st, recorded, matches, run, rem):
    if rem.get('ready') or rem.get('complete') or rem.get('code') == 'not_auto':
        return None
    if st == 'started':
        if run.get('state') in ('starting', 'running'):
            return None
        if matches is not False and run.get('state') in ('done', 'idle') and \
                (run.get('reason') or 'Complete') in ('Complete', ''):
            return None
        if rem.get('code') == 'off':
            return None
        return rem
    return rem


def _next(st, recorded, matches, run, rem, evidence):
    if st == 'pending':
        if evidence:
            return 'Outcome reconciled from a committed event; refresh to see the recorded result.'
        if rem.get('ready'):
            return ('Recheck through the existing run gates; ready work can start only if auto-resume is on '
                    'and every gate passes.')
        return 'Recheck through the existing run gates, or resolve the blocker first. ' + rem['text']
    if st == 'started':
        if recorded and matches is False:
            return f"Recorded run {str(recorded)[:12]} is no longer current. Current run: {run.get('state')}."
        if run.get('state') in ('starting', 'running'):
            return 'Run in progress.'
        if rem.get('complete') or (matches is not False and run.get('state') in ('done', 'idle')
                                   and (run.get('reason') or 'Complete') in ('Complete', '')):
            return 'Run complete.'
        if rem.get('ready'):
            return ('Run ended (' + str(run.get('reason') or 'no reason recorded')[:120]
                    + '); work is ready again; ask the lead to run hads_run.')
        return 'Run ended (' + str(run.get('reason') or 'no reason recorded')[:120] + '). ' + rem['text']
    if st == 'unrecorded':
        return 'Ask the lead to check status and resume with hads_run.'
    if rem.get('ready'):
        return 'Work is ready; ask the lead to run hads_run.'
    return rem['text']


def _view(s, row, evidence, rem):
    effective = _apply(row, evidence)
    st = status_of(effective)
    outcome = str(effective.get('outcome') or '')
    run = _related(s)
    recorded = effective.get('run_id')
    matches = (recorded == run.get('run_id')) if recorded else None
    blocker = _blocker(st, recorded, matches, run, rem)
    nxt = _next(st, recorded, matches, run, rem, evidence)
    if st == 'started':
        headline = 'Resumed' + (' in run ' + str(recorded) if recorded else '') + '.'
    elif st == 'pending':
        headline = 'Resume outcome not confirmed yet. Reconcile from committed events or recheck through the run gates.'
    elif st == 'off':
        headline = 'Not resumed: auto-resume is off (opt-in).'
    elif st == 'held':
        headline = 'Not resumed: ' + outcome[:160]
    else:
        headline = 'Decision recorded; no resume outcome was recorded.'
    ev = None
    if evidence:
        body = evidence.get('body') or {}
        ev = dict(kind=evidence['kind'], seq=evidence['seq'], actor=evidence.get('actor'),
                  outcome=body.get('outcome'), run_id=body.get('run_id'))
    return dict(id=effective['id'], kind=str(effective.get('kind') or 'decision'), seq=effective.get('seq'),
                target=str(effective.get('target') or '')[:80], decision=str(effective.get('decision') or '')[:40],
                outcome=outcome[:200], status=st, at=effective.get('at'), headline=headline,
                run_id=recorded, run=run, run_matches=matches, remaining=rem, blocker=blocker,
                next=nxt[:300], can_recheck=bool(st == 'pending' and evidence is None and row.get('seq')),
                evidence=ev, expected=digest(row) if row.get('seq') else None)


# ---------------------------------------------------------------- read-only API


def lookup(s, decision_id, events=None, *, repo=None):
    """One receipt's consistent view, or None when the id is unknown/expired."""
    rows = _rows(s)
    if not rows:
        return None
    rem = remaining(s, repo)
    return next((r for r in reconcile(s, events, rem) if r['id'] == decision_id), None)


def pending(s, events=None, *, repo=None):
    """Receipts whose resume outcome is still unconfirmed after committed-event reconciliation."""
    if not _rows(s):
        return []
    rem = remaining(s, repo)
    return [r for r in reconcile(s, events, rem) if r['status'] == 'pending' and r['evidence'] is None]


def summary(s, events=None, *, repo=None, limit=6):
    """Bounded status/lead view: recent receipts, pending ones, reconciliation count, remaining blocker."""
    rem = remaining(s, repo)
    rows = reconcile(s, events, rem)
    slim = [dict(id=r['id'], kind=r['kind'], seq=r['seq'], status=r['status'], outcome=r['outcome'][:160],
                 target=r['target'][:60], run_id=r['run_id'], run_state=r['run']['state'],
                 run_matches=r['run_matches'], evidence_seq=(r['evidence'] or {}).get('seq'),
                 can_recheck=r['can_recheck'], blocker=(r['blocker'] or {}).get('text')) for r in rows]
    pend = [x for x in slim if x['status'] == 'pending']
    return dict(receipts=slim[-limit:], pending=pend[-limit:], pending_count=len(pend),
                reconciled=sum(1 for r in rows if r['evidence']), total=len(rows), remaining=rem)


def describe(row):
    """Plain text for Monitor/lead tool output from a lookup()/summary-style view."""
    if not row:
        return 'No decision receipt recorded for that id.'
    lines = [f"Decision {row['kind']} #{row.get('seq')} · {row.get('headline')}"]
    if row.get('target'):
        lines.append('Target: ' + row['target'])
    r = row.get('run') or {}
    lines.append(f"Related run: {r.get('state')} ({r.get('run_id') or 'no run id'})"
                 + (f" · {r['reason']}" if r.get('reason') else '')
                 + (' · recorded run matches' if row.get('run_matches') else
                    ' · recorded run differs' if row.get('run_matches') is False else ''))
    if row.get('evidence'):
        lines.append(f"Reconciled from committed event #{row['evidence']['seq']} ({row['evidence']['kind']}).")
    if row.get('blocker'):
        lines.append('Remaining blocker: ' + row['blocker']['text'])
    elif (row.get('remaining') or {}).get('ready'):
        lines.append('Remaining blocker: none; work is ready under the current gates.')
    elif (row.get('remaining') or {}).get('complete'):
        lines.append('Remaining blocker: none; run complete.')
    lines.append('Next: ' + row.get('next', ''))
    return '\n'.join(lines)


# ---------------------------------------------------------------- explicit operator action


def recheck(store, decision_id, expected):
    """Explicit recheck of one unconfirmed receipt through the existing run gates.

    expected is the digest shown with the receipt (view['expected']); any change rejects. Already
    confirmed receipts, and receipts whose outcome is already recorded in committed events, reject
    without running the gates. The gates themselves decide the outcome; this only records it."""
    require(isinstance(decision_id, str) and bool(decision_id), 'Unknown decision receipt')
    require(isinstance(expected, str) and bool(expected), 'Refresh the receipt before rechecking')
    s = store.read()
    row = next((r for r in _rows(s) if r.get('id') == decision_id), None)
    require(row is not None, 'Unknown or expired decision receipt. Refresh.')
    require(digest(row) == expected, 'Changed or already decided. Reload and review again')
    require(status_of(row) == 'pending', 'This decision already has a recorded resume outcome: '
            + str(row.get('outcome'))[:120])
    require(bool(row.get('seq')), 'This receipt has no commit sequence to recheck')
    view = lookup(s, decision_id, events=events(store, s))
    require(not (view and view.get('evidence')),
            'The outcome is already recorded in committed events. Refresh instead of rechecking.')
    from . import auto
    outcome = auto.resume_after_operator(store, 'recheck of ' + str(row.get('kind') or 'decision'))
    from .resume import complete
    complete(store, row, outcome, only_if=(PENDING, None, ''))
    fresh = lookup(store.read(), decision_id)
    return dict(rechecked=True, outcome=str(outcome)[:200], receipt=fresh,
                remaining=(fresh or {}).get('remaining'), run=(fresh or {}).get('run'),
                next=(fresh or {}).get('next'))
