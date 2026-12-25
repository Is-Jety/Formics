"""Operator-facing run diagnostics. Read only · no probes, providers or effects.

One bounded view for a lead or the operator to inspect what a project's autonomous run is doing and
why: recorded run state and one-file isolation, stage/retry scope, reconciled resume receipts and
follow-up intents, effective limits and provider caps, local amounts (settled vs estimates vs
holds, with billing explicitly unverified), local readiness vs provider compatibility (which is
not probed here), the existing question-routing trace, and a plain statement of the startup-pause
and reservation boundaries. It never starts, stops, resumes, approves, retires, amends, rechecks or
writes anything, never calls a provider or CLI, and never includes prompts, secrets or raw output.
`summary(s, store=None)` reconciles receipts against committed events only when a store is given.
"""
import time

MAX_ROWS = 6
FULL_ROWS = 24

BILLING_NOTE = ('Local ledger only. settled = call costs recorded when a call returned (provider-reported '
                'or bounded estimate where the adapter reports none); estimates = reservation bounds; holds = '
                'dollar reservations for unsettled calls. Actual provider charges/account balance are not '
                'known here and remain unverified; reconcile with provider billing separately.')

STARTUP_BOUNDARY = dict(
    scope='OpenCode Go worker requests only. Subscription/manual clients (codex, claude, added CLI agents) are not paused by this check.',
    detects=[
        'auto.worker progress calls run_scope.observe_startup only for engine opencode-go, non-batch calls while run state is running.',
        'The same matching startup signature repeating on a different call sets run.client_pause: Client launch failed, or Client error with an exit code and no stages or stream requests. A single fault only records startup_fault.',
        'A one-file diagnostic keeps testing_paused_client so release_runner (or pause_expired) restores client_pause if it does not settle; an explicit run start clears client_pause and startup_fault.'],
    enforced=[
        'auto.run loop: reason CLIENT_PAUSE before any new dispatch.',
        'auto._reserve: unapproved requests are refused while paused; an approved request bypasses this check (subscription/manual clients are not paused; batch.preview separately refuses any batch containing OpenCode Go while paused).',
        'auto.launch: a full run is refused while paused; a one-file task diagnostic (hads_run task=...) is allowed and marked testing_paused_client.',
        'auto.resume_after_operator: returns the pause text, so auto-resume stays off.',
        'batch.preview: refuses a batch containing any OpenCode Go task while paused; subscription-only batches are unaffected, and batch requests are marked batch so they do not record the startup pause.',
        'planning.reserve, questions.reserve and assets.reserve do not check client_pause themselves: the auto.run reason stops dispatch first; manager_review.reserve checks client_pause directly.'],
    clear='An explicit run start clears client_pause/startup_fault; a one-file diagnostic that does not settle restores client_pause in release_runner (pause_expired does the same for an interrupted test).')

RESERVATION_BOUNDARY = dict(
    rule='A usage row is state reserved from admission until settled/interrupted. Its estimate/reserved tokens and usd_reserved hold count in spent and provider caps; it is never presented as billed.',
    admission=[
        'auto._reserve (one transaction per request): run running, not stop, auto_requests on, ready task with deps/children verified, active_count below concurrency, request cap, manual approval, pending_only/only scope, unapproved client_pause, prompt/context fit, provider caps summed across usage, project spend cap, department envelopes.',
        'auto.reserve_batch: all approved batch requests are reserved in one transaction or none; a refusal rolls back the whole batch.',
        'batch.preview: per-provider summed needs and cumulative project spend cap for the selected keys; department envelope headroom is also cumulated across every selected request before approval.',
        'planning.reserve and questions.reserve: own transaction per job/question with provider caps, project spend cap and (manager questions) department refusal.',
        'assets.reserve: own transaction per job with run/active/request-cap checks, tool health/terms, project spend cap and linked department envelope.',
        'manager_review.reserve: only while running, not only/stop/client_pause, with slots/requests/spend/provider/department gates.'],
    consequence='A hold is a conservative local reservation, not a charge; an interrupted/error call keeps its hold until recorded otherwise. A reservation refused never dispatches and never appears as spent.')

BOUNDARY_NOTE = ('Read-only explanation mirroring the admission code '
                 '(auto.reserve/_reserve/reserve_batch/start_check/resume_after_operator/run, batch.preview/run, '
                 'planning.reserve, questions.reserve, assets.reserve, manager_review.reserve). Nothing is approved '
                 'or skipped by reading it.')


def _left(t, L):
    """Remaining attempts as a count (same truth as auto.attempts_left) without assuming legacy keys."""
    try:
        return max(0, int(L.get('attempts', 0)) - (int(t.get('attempt', 0)) - int(t.get('revision_base', 0) or 0)))
    except Exception:
        return 0


def _provider_snapshot(s, cap=8):
    from . import provider_limits, reservations
    out = {}
    try:
        settings = provider_limits.settings(s)
        for client in provider_limits.all_clients()[:cap]:
            cfg = settings.get(client) or {}
            try:
                used = provider_limits.usage(s, client)
            except Exception:
                used = {}
            configured = any(cfg.get(k) is not None for k in ('requests', 'slots', 'tokens', 'usd'))
            if not configured and not used.get('requests') and client != 'opencode-go':
                continue
            try:
                blocked = provider_limits.blocked(s, client, reservations.floor(client)) or None
            except Exception:
                blocked = None
            out[client] = dict(model=cfg.get('model'),
                               caps=dict(requests=cfg.get('requests'), slots=cfg.get('slots'),
                                         tokens=cfg.get('tokens'), usd=cfg.get('usd')),
                               used=dict(requests=used.get('requests', 0), slots=used.get('slots', 0),
                                         tokens=used.get('tokens', 0), usd=used.get('usd')),
                               blocked=blocked)
    except Exception:
        pass
    return out


def _task_focus(s, task, L):
    t = s['tasks'][task]
    usage = s.get('usage') or {}
    u = usage.get(t.get('owner')) if isinstance(t.get('owner'), str) else None
    u = u if isinstance(u, dict) else {}
    return dict(task=task, path=t.get('path'), role=t.get('role', 'worker'), status=t.get('status'),
                attempt=t.get('attempt'), attempts_left=_left(t, L), engine=u.get('engine') or t.get('engine', 'opencode-go'),
                model=u.get('model') or t.get('chosen'), phase=str(u.get('phase') or '')[:80], timeout=u.get('timeout'),
                reason=str(t.get('reason') or '')[:160], replace=bool(t.get('replace')), review=bool(t.get('review')),
                prior_stage=bool(t.get('prior_stage')), human_only=bool(t.get('human_only')),
                last_rejection=str(t.get('last_rejection') or '')[:120],
                deps=list(t.get('deps') or [])[:16], children=list(t.get('children') or [])[:16],
                retired=bool(t.get('retired')),
                closeout=(t.get('closeout') if isinstance(t.get('closeout'), dict) else None))


def _resumed(s, store, cap):
    from . import followup, questions, receipts
    events = receipts.events(store, s) if store is not None else None
    rrows = receipts.reconcile(s, events)
    rc = {}
    for r in rrows:
        rc[r['status']] = rc.get(r['status'], 0) + 1
    pending_rows = [dict(id=str(r['id'])[:12], kind=r['kind'], seq=r.get('seq'), run_id=r.get('run_id'),
                         target=str(r.get('target') or '')[:80], next=str(r.get('next') or '')[:240],
                         headline=str(r.get('headline') or '')[:200])
                    for r in rrows if r['status'] == 'pending' and not r.get('evidence')]
    held_rows = [dict(id=str(r['id'])[:12], kind=r['kind'], seq=r.get('seq'), status=r['status'],
                      outcome=str(r.get('outcome') or '')[:160],
                      blocker=str((r.get('blocker') or {}).get('text') or '')[:200])
                 for r in rrows[-3:] if r['status'] == 'held']
    recent = [dict(id=str(r['id'])[:12], kind=r['kind'], seq=r.get('seq'), status=r['status'],
                   outcome=str(r.get('outcome') or '')[:140], run_id=r.get('run_id'),
                   run_state=(r.get('run') or {}).get('state'), run_matches=r.get('run_matches'),
                   evidence_kind=(r.get('evidence') or {}).get('kind'), evidence_seq=(r.get('evidence') or {}).get('seq'),
                   can_recheck=bool(r.get('can_recheck')))
              for r in rrows[-4:]]
    try:
        fcounts = followup.counts(s)
    except Exception:
        fcounts = {}
    open_rows = []
    try:
        for v in followup.pending(s)[:cap]:
            g = v.get('gates') or {}
            open_rows.append(dict(id=v.get('id'), decision=str(v.get('decision') or '')[:12], kind=v.get('kind'),
                                  plan=v.get('plan'), run_id=v.get('run_id'),
                                  work=(v.get('work') or {}).get('count', 0),
                                  auto_resume=bool(g.get('auto_resume')),
                                  blockers=[str(x.get('text') or '')[:160] for x in (g.get('blockers') or [])[:2]],
                                  uncertain=[str(x.get('text') or '')[:160] for x in (g.get('uncertain') or [])[:2]]))
        unc_all = followup.uncertain(s)
    except Exception:
        open_rows, unc_all = [], []
    uncertain_rows = [dict(kind=x.get('kind'), id=str(x.get('id') or '')[:24], status=x.get('status') or x.get('state'),
                           text=str(x.get('text') or '')[:180]) for x in unc_all[:cap]]
    rem = receipts.remaining(s)
    try:
        trace = questions.trace_brief(questions.route_trace(s), limit=4)
    except Exception:
        trace = dict(read_only=True, total=0, shown=0, truncated=False, mode='active', questions=[],
                     rules='nearest eligible ancestor manager by eligible()/route(); creative reaches the operator (lead)',
                     note='Route trace unavailable for this legacy or malformed state.')
    return dict(receipts=dict(events=bool(store is not None), counts=rc, pending=pending_rows[:cap],
                              pending_total=len(pending_rows), recent=recent, held=held_rows),
                followups=dict(counts=fcounts, open=open_rows, open_total=len(open_rows)),
                uncertain=uncertain_rows, uncertain_total=len(unc_all),
                remaining=dict(code=rem.get('code'), text=str(rem.get('text') or '')[:260], ready=bool(rem.get('ready')),
                               complete=bool(rem.get('complete'))),
                question_routes=trace,
                note=('Receipt events are reconciled only when a store is supplied; no run is started, no hold is '
                      'cleared and no follow-up is settled by reading this.'))


def summary(s, store=None, *, task=None, full=False, now=None):
    """Bounded read-only run diagnostics for one project state. Does not mutate s, store or any surface."""
    from .workspace import require
    tasks = s.get('tasks') or {}
    require(task is None or (isinstance(task, str) and task in tasks), 'Unknown assignment: ' + str(task)[:80])
    b = s.get('build') or {}
    auto_cfg = b.get('auto') if isinstance(b.get('auto'), dict) else None
    if not auto_cfg:
        return dict(read_only=True, available=False, project=s.get('name'), title=b.get('title'), mode=s.get('mode'),
                    billing='unverified', task_focus=(None if task is None else dict(task=task, path=(tasks.get(task) or {}).get('path'))),
                    note='This project has no autonomous run; run diagnostics apply only to autonomous build projects.')
    from . import accounting, agent_clients, auto, followup, profiles, reservations, run_limits, run_scope, succession
    now = time.time() if now is None else now
    cap = FULL_ROWS if full else MAX_ROWS
    usage = s.get('usage') or {}
    run = auto_cfg.get('run') or {}
    L = run_limits.limits(s)

    # --- run state, isolation and recorded authority/lease facts
    owner = s.get('owner') or ''
    lease = s.get('lease') or 0
    only = run.get('only')
    pending_only = run.get('pending_only')
    try:
        selected = run_scope.selected(s)
        stop_reason = run_scope.stop_reason(s)
        expired = bool(run_scope.expired(s, now))
    except Exception:
        selected, stop_reason, expired = (pending_only or only), None, False
    try:
        epoch = succession.epoch(s)
    except Exception:
        epoch = (s.get('lead') or {}).get('epoch', 0)
    fault = run.get('startup_fault') if isinstance(run.get('startup_fault'), dict) else None
    run_view = dict(state=run.get('state') or 'idle', run_id=run.get('run_id'), reason=str(run.get('reason') or '')[:200],
                    stop=bool(run.get('stop')), hold_resume=bool(run.get('hold_resume')),
                    client_pause=bool(run.get('client_pause')),
                    one_file=dict(only=only, pending_only=pending_only, single_call=bool(run.get('single_call')),
                                  testing_paused_client=bool(run.get('testing_paused_client')), selected=selected,
                                  stop_reason=(str(stop_reason) if stop_reason else None)),
                    requested=run.get('requested'), started=run.get('started'), ended=run.get('ended'),
                    owner=bool(owner), lease_active=bool(owner and lease > now),
                    lease_remaining_s=(round(max(0.0, lease - now), 1) if owner else None), expired=expired,
                    mode=s.get('mode'), generation=s.get('generation', 0), lead_epoch=epoch,
                    recovery_review=bool(s.get('recovery_review')),
                    auto_resume=bool(L.get('auto_resume')), startup_fault=fault,
                    lease_checked_at=round(now, 3))

    # --- stage and retry scope
    counts = {}
    for t in tasks.values():
        if isinstance(t, dict):
            st = str(t.get('status', '?'))
            counts[st] = counts.get(st, 0) + 1
    active = []
    for k, t in sorted(tasks.items()):
        if not isinstance(t, dict) or t.get('status') not in ('running', 'validating'):
            continue
        u = usage.get(t.get('owner')) if isinstance(t.get('owner'), str) else None
        u = u if isinstance(u, dict) else {}
        active.append(dict(task=k, path=t.get('path'), status=t.get('status'), attempt=t.get('attempt'),
                           attempts_left=_left(t, L), engine=u.get('engine') or t.get('engine', 'opencode-go'),
                           model=u.get('model') or t.get('chosen'), phase=str(u.get('phase') or '')[:80],
                           timeout=u.get('timeout'), reserved_tokens=u.get('reserved'),
                           usd_reserved=u.get('usd_reserved')))
    reserved_rows = []
    for k, u in sorted(usage.items(), key=lambda kv: str(kv[0])):
        if not isinstance(u, dict) or u.get('state') != 'reserved':
            continue
        reserved_rows.append(dict(call=str(k)[:8], task=u.get('task'), role=u.get('role'), engine=u.get('engine'),
                                  model=u.get('model'), phase=str(u.get('phase') or '')[:80],
                                  attempt=u.get('attempt'), timeout=u.get('timeout'),
                                  kind=('job' if str(u.get('task') or '').startswith('design:') else
                                        'ask' if str(u.get('task') or '').startswith('ask:') else
                                        'asset' if str(u.get('task') or '').startswith('asset:') else
                                        'review' if u.get('review_id') else
                                        'repair' if u.get('repair') else 'dispatch')))
    failed = [dict(task=k, path=t.get('path'), attempt=t.get('attempt'), attempts_left=_left(t, L),
                   reason=str(t.get('reason') or '')[:160])
              for k, t in sorted(tasks.items())
              if isinstance(t, dict) and t.get('status') == 'failed']
    retryable = [x for x in failed if x['attempts_left'] > 0]
    exhausted = [x for x in failed if x['attempts_left'] <= 0]
    redo = [dict(task=k, path=t.get('path'), status=t.get('status'), replace=bool(t.get('replace')),
                 review=bool(t.get('review')), prior_stage=bool(t.get('prior_stage')),
                 human_only=bool(t.get('human_only')), attempts_left=_left(t, L))
            for k, t in sorted(tasks.items()) if isinstance(t, dict) and (
                t.get('replace') or t.get('prior_stage') or t.get('human_only')
                or (t.get('status') == 'ready' and t.get('review')))]
    stage = dict(counts=counts, total_tasks=len(tasks), active=active[:cap], active_total=len(active),
                 reserved_calls=reserved_rows[:cap], reserved_calls_total=len(reserved_rows),
                 failed=failed[:cap], failed_total=len(failed), retryable=retryable[:cap], retryable_total=len(retryable),
                 exhausted=exhausted[:cap], exhausted_total=len(exhausted), redo_replace=redo[:cap],
                 redo_replace_total=len(redo), selected=selected, stop_reason=(str(stop_reason) if stop_reason else None),
                 note='Stage/mode rows come from the ledger only. No worker stream, prompt or raw output is included.')

    # --- resumed work/receipts/follow-ups/routing
    resumed = _resumed(s, store, cap)

    # --- effective limits and provider caps
    cap_count = auto.request_cap(s, L)
    try:
        act = auto.active_count(s)
    except Exception:
        act = 0
    try:
        pc = profiles.current(s) if s.get('profile') else {}
        prof = {k: pc[k] for k in ('name', 'routing', 'visual') if k in pc}
    except Exception:
        prof = {}
    limits_view = dict(effective={k: L.get(k) for k in sorted(L)}, timers=run_limits.timers(s),
                       source=('run_limits.limits(s): project build.auto.limits over defaults; settings_version='
                               + str(s.get('settings_version'))),
                       settings_version=s.get('settings_version'), profile=prof, auto_resume=bool(L.get('auto_resume')),
                       request_cap=cap_count, requests_used=len(usage), requests_left=max(0, cap_count - len(usage)),
                       active_agents=act, concurrency=L.get('concurrency'),
                       slots_free=max(0, int(L.get('concurrency') or 0) - int(act or 0)), tasks=len(tasks),
                       max_files=L.get('max_files'), attempts=L.get('attempts'),
                       provider_caps=_provider_snapshot(s),
                       note='Effective limits are read from the project ledger (defaults for keys absent from old projects); provider caps are local operator bounds, not account balances.')

    # --- local amounts: settled vs estimates vs holds; billing unknown
    bd = accounting.breakdown(s)
    settled_rows, holds_rows = [], []
    for k, u in sorted(usage.items(), key=lambda kv: str(kv[0])):
        if not isinstance(u, dict):
            continue
        est = u.get('estimate') if isinstance(u.get('estimate'), dict) else {}
        diag = u.get('diagnostic') if isinstance(u.get('diagnostic'), dict) else {}
        reported = diag.get('reported') if isinstance(diag.get('reported'), dict) else {}
        if u.get('state') == 'settled':
            settled_rows.append(dict(call=str(k)[:8], task=u.get('task'), role=u.get('role'), engine=u.get('engine'),
                                     model=u.get('model'), cost=u.get('cost'), estimated_usd=est.get('usd'),
                                     reserved_tokens=u.get('reserved'), input_tokens=u.get('input'),
                                     output_tokens=u.get('output'), overrun=bool(u.get('overrun'))))
        else:
            holds_rows.append(dict(call=str(k)[:8], task=u.get('task'), role=u.get('role'), engine=u.get('engine'),
                                   model=u.get('model'), state=u.get('state'), phase=str(u.get('phase') or '')[:80],
                                   attempt=u.get('attempt'), usd=round(accounting.usage_usd(u), 6),
                                   reserved_tokens=u.get('reserved'), usd_reserved=u.get('usd_reserved'),
                                   estimated_usd=est.get('usd'), reported_cost=reported.get('cost')))
    spend = round(auto.spent(s), 6)
    sub_calls = sum(1 for u in usage.values() if isinstance(u, dict) and u.get('engine') in agent_clients.DEFAULTS)
    amounts = dict(basis=BILLING_NOTE, billing='unverified',
                   settled=bd.get('settled', 0.0), tool_estimates=bd.get('tool_estimates', 0.0),
                   holds=bd.get('holds', 0.0), cap_used=bd.get('cap_used', 0.0),
                   spend_cap=L.get('spend_cap'), headroom=round((L.get('spend_cap') or 0.0) - spend, 6),
                   unsettled_calls=bd.get('unsettled_calls', 0), settled_calls=len(settled_rows),
                   held_calls=len(holds_rows), spent_matches_cap_used=(spend == bd.get('cap_used', 0.0)),
                   settled_rows=settled_rows[-cap:], settled_rows_total=len(settled_rows),
                   holds_rows=holds_rows[:cap], holds_rows_total=len(holds_rows),
                   subscription_calls=sub_calls,
                   subscription_note='Subscription (codex/claude) usage is metered separately; no dollar amount or invoice is inferred here.',
                   reservations=reservations.describe())

    # --- local readiness and ledger-recorded provider compatibility
    try:
        preflight = list(profiles.preflight(s))
    except Exception as exc:
        preflight = ['preflight unavailable: ' + type(exc).__name__]
    try:
        blockers = followup.blockers(s)
    except Exception:
        blockers = []
    failures = []
    for k, u in sorted(usage.items(), key=lambda kv: (kv[1].get('ended') or kv[1].get('started') or 0, str(kv[0])), reverse=True):
        if not isinstance(u, dict) or u.get('state') != 'error':
            continue
        diag = u.get('diagnostic') if isinstance(u.get('diagnostic'), dict) else {}
        failures.append(dict(call=str(k)[:8], task=u.get('task'), engine=u.get('engine'), model=u.get('model'),
                             phase=str(u.get('phase') or '')[:80], failure=str(u.get('failure') or '')[:60],
                             reason=str(diag.get('reason') or '')[:100],
                             category=str(u.get('failure_category') or '')[:60]))
        if len(failures) >= cap:
            break
    readiness = dict(local_only=True, preflight=preflight,
                     blockers=[dict(code=x.get('code'), text=str(x.get('text') or '')[:220]) for x in blockers[:cap]],
                     blockers_total=len(blockers),
                     provider=dict(compatibility='not probed here; local readiness only',
                                   incompatible_reason=(str(run.get('reason') or '')[:160] if run.get('state') == 'incompatible' else None),
                                   client_pause=bool(run.get('client_pause')), startup_fault=fault,
                                   recent_failures=failures,
                                   recent_failures_total=sum(1 for u in usage.values() if isinstance(u, dict) and u.get('state') == 'error')),
                     note='Local checks only: required files, recovery review, spend headroom for a fixed call, local Node/Cargo availability. Provider compatibility and account/billing state are not probed; live provider runs are never made by diagnostics.')

    # --- startup-pause and reservation boundary explanation
    boundary = dict(startup_pause=dict(STARTUP_BOUNDARY, active=bool(run.get('client_pause')),
                                       active_text=(run_scope.CLIENT_PAUSE if run.get('client_pause') else None),
                                       startup_fault=fault),
                    reservations=dict(RESERVATION_BOUNDARY, active_holds_usd=bd.get('holds', 0.0),
                                      unsettled_calls=bd.get('unsettled_calls', 0)),
                    note=BOUNDARY_NOTE)

    out = dict(read_only=True, available=True, project=s.get('name'), title=b.get('title'), billing='unverified',
               run=run_view, stage=stage, resumed=resumed, limits=limits_view, amounts=amounts,
               readiness=readiness, boundary=boundary,
               task_focus=(None if task is None else _task_focus(s, task, L)),
               note=('Read-only operator diagnostics. No prompt, secret, raw worker output, provider probe or ledger mutation is included. See boundary for startup-pause and reservation rules.'))
    return out


def describe(view):
    """Bounded plain text for a lead tool or Monitor page. Never raises for a missing section."""
    v = view or {}
    if not v.get('available'):
        return str(v.get('note') or 'Run diagnostics unavailable.')
    r = v.get('run') or {}
    st = v.get('stage') or {}
    rs = v.get('resumed') or {}
    lim = v.get('limits') or {}
    am = v.get('amounts') or {}
    rd = v.get('readiness') or {}
    bd = v.get('boundary') or {}
    lf = r.get('one_file') or {}
    lines = [f"Run diagnostics · {v.get('project')} · {v.get('title')} · billing {v.get('billing')} (local ledger only)",
             f"Run: {r.get('state')}" + (f" · {r.get('reason')}" if r.get('reason') else '')
             + f" · run_id {r.get('run_id') or 'none'} · mode {r.get('mode')} · generation {r.get('generation')} · lead epoch {r.get('lead_epoch')}",
             'Flags: stop={} · hold_resume={} · client_pause={} · auto_resume={} · recovery_review={} · lease_active={}{}'.format(
                 bool(r.get('stop')), bool(r.get('hold_resume')), bool(r.get('client_pause')), bool(r.get('auto_resume')),
                 bool(r.get('recovery_review')), bool(r.get('lease_active')),
                 (f" (remaining {r.get('lease_remaining_s')}s)" if r.get('lease_active') else '')),
             'One-file isolation: only={} · pending_only={} · single_call={} · testing_paused_client={} · selected={} · stop_reason={}'.format(
                 lf.get('only'), lf.get('pending_only'), lf.get('single_call'), lf.get('testing_paused_client'),
                 lf.get('selected'), lf.get('stop_reason'))]
    if r.get('startup_fault'):
        lines.append('Recorded startup fault: signature {} on call {}'.format(r['startup_fault'].get('signature'), r['startup_fault'].get('call')))
    if st.get('counts'):
        lines.append('Stage: ' + ', '.join(f"{k} {n}" for k, n in sorted(st['counts'].items()))
                     + f" · active total {st.get('active_total', 0)} · reserved calls {st.get('reserved_calls_total', 0)}")
    for a in st.get('active') or []:
        lines.append(f"  active {a['task']} ({a.get('path')}) · {a.get('engine')} {a.get('model')} · phase {a.get('phase')} · attempt {a.get('attempt')} · attempts left {a.get('attempts_left')} · timeout {a.get('timeout')}")
    for a in st.get('reserved_calls') or []:
        lines.append(f"  reserved call {a['call']} ({a.get('kind')}) task {a.get('task')} · {a.get('engine')} {a.get('model')} · phase {a.get('phase')}")
    lines.append(f"Retry scope: failed {st.get('failed_total', 0)} (retryable {st.get('retryable_total', 0)}, exhausted {st.get('exhausted_total', 0)}) · redo/replace/review {st.get('redo_replace_total', 0)}")
    for x in st.get('retryable') or []:
        lines.append(f"  retryable {x['task']} ({x.get('path')}) · attempt {x.get('attempt')} · attempts left {x.get('attempts_left')} · {x.get('reason')}")
    for x in st.get('exhausted') or []:
        lines.append(f"  exhausted {x['task']} ({x.get('path')}) · attempt {x.get('attempt')} · {x.get('reason')}")
    for x in st.get('redo_replace') or []:
        lines.append(f"  redo/replace {x['task']} ({x.get('path')}) · {x.get('status')} · replace={x.get('replace')} review={x.get('review')} prior_stage={x.get('prior_stage')} human_only={x.get('human_only')}")
    rr = rs.get('receipts') or {}
    fu = rs.get('followups') or {}
    lines.append('Resumed work: receipts {} · pending {} · follow-ups {}'.format(
        ', '.join(f"{k} {n}" for k, n in sorted((rr.get('counts') or {}).items())) or 'none',
        rr.get('pending_total', 0), ', '.join(f"{k} {n}" for k, n in sorted((fu.get('counts') or {}).items())) or 'none'))
    for x in rr.get('pending') or []:
        lines.append(f"  pending receipt {x['id']} ({x.get('kind')} seq {x.get('seq')} run {x.get('run_id') or 'none'}) · {x.get('next')}")
    for x in rr.get('held') or []:
        lines.append(f"  held receipt {x['id']} ({x.get('kind')} seq {x.get('seq')}) · {x.get('outcome')}" + (f" · blocker {x.get('blocker')}" if x.get('blocker') else ''))
    for x in fu.get('open') or []:
        lines.append(f"  open follow-up {x.get('id')} · {x.get('kind')} decision {x.get('decision')} · plan {x.get('plan')} · run {x.get('run_id') or 'not started'} · work {x.get('work')} · auto_resume={x.get('auto_resume')}"
                     + (f" · then-blockers: {'; '.join(x.get('blockers') or [])}" if x.get('blockers') else '')
                     + (f" · holds: {'; '.join(x.get('uncertain') or [])}" if x.get('uncertain') else ''))
    for x in rs.get('uncertain') or []:
        lines.append(f"  hold/uncertain {x.get('kind')} {x.get('id')} · {x.get('text')}")
    rem = rs.get('remaining') or {}
    lines.append(f"Next gate: {rem.get('code')} · {rem.get('text')} (ready={rem.get('ready')}, complete={rem.get('complete')})")
    qr = rs.get('question_routes') or {}
    if qr.get('total'):
        lines.append(f"Question routing ({qr.get('total')} active/routed, showing {qr.get('shown')}):")
        for q in qr.get('questions') or []:
            lines.append(f"  {q.get('id')} {q.get('kind')}/{q.get('scope')} from {q.get('task')} · {q.get('status')} → holder {q.get('holder')}"
                         + (' (eligible)' if q.get('holder_eligible') else ' (' + str(q.get('holder_reason') or '') + ')')
                         + f" · nearest eligible {q.get('nearest_eligible')} · next if ineligible {q.get('next_if_ineligible')}")
            for x in q.get('skipped') or []:
                lines.append(f"      skipped {x.get('id')}: {x.get('reason')}" + (' [tried]' if x.get('tried') else ''))
    lines.append(f"Effective limits: spend_cap ${lim.get('effective', {}).get('spend_cap')} · concurrency {lim.get('concurrency')} · active {lim.get('active_agents')} (free slots {lim.get('slots_free')}) · attempts {lim.get('attempts')} · max_files {lim.get('max_files')} · tasks {lim.get('tasks')}")
    lines.append(f"Requests: {lim.get('requests_used')} used of cap {lim.get('request_cap')} (left {lim.get('requests_left')}) · timers {lim.get('timers')} · settings_version {lim.get('settings_version')} · profile {lim.get('profile')}")
    eff = lim.get('effective') or {}
    lines.append('Limit toggles: ' + ', '.join(f"{k}={eff.get(k)}" for k in ('auto_requests', 'auto_writes', 'auto_resume', 'manager_questions', 'memory_requests') if k in eff))
    for name, row in (lim.get('provider_caps') or {}).items():
        lines.append(f"  provider {name}: model {row.get('model')} · caps {row.get('caps')} · used {row.get('used')} · blocked {row.get('blocked')}")
    def money(value):
        return str(float(value)) if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)
    lines.append(f"Amounts ({am.get('billing')}): cap used ${money(am.get('cap_used'))} of ${money(am.get('spend_cap'))} (headroom ${money(am.get('headroom'))}) · settled ${money(am.get('settled'))} · tool estimates ${money(am.get('tool_estimates'))} · holds ${money(am.get('holds'))} · unsettled calls {am.get('unsettled_calls')}")
    lines.append('  ' + str(am.get('basis') or ''))
    lines.append(f"  reservations: {am.get('reservations')} · settlement rows {am.get('settled_rows_total')} · held rows {am.get('holds_rows_total')} · subscription calls {am.get('subscription_calls')} (separate; {am.get('subscription_note')})")
    for x in am.get('settled_rows') or []:
        lines.append(f"  settled {x['call']} {x.get('task')} · {x.get('engine')} {x.get('model')} · cost ${x.get('cost')} · estimate ${x.get('estimated_usd')} · reserved {x.get('reserved_tokens')} · tokens in/out {x.get('input_tokens')}/{x.get('output_tokens')}" + (' · overrun' if x.get('overrun') else ''))
    for x in am.get('holds_rows') or []:
        lines.append(f"  hold {x['call']} {x.get('task')} · {x.get('engine')} {x.get('model')} · {x.get('state')} phase {x.get('phase')} · hold ${x.get('usd')} · reserved {x.get('reserved_tokens')} · estimate ${x.get('estimated_usd')}")
    lines.append('Local readiness (preflight): ' + ('; '.join(rd.get('preflight') or []) or 'none'))
    lines.append('Gate blockers: ' + ('; '.join(f"[{x.get('code')}] {x.get('text')}" for x in rd.get('blockers') or []) or 'none'))
    pr = rd.get('provider') or {}
    lines.append(f"Provider compatibility: {pr.get('compatibility')} · client_pause {pr.get('client_pause')} · incompatible {pr.get('incompatible_reason')} · recorded error calls {pr.get('recent_failures_total')}")
    for x in pr.get('recent_failures') or []:
        lines.append(f"  error call {x['call']} {x.get('task')} · {x.get('engine')} {x.get('model')} · phase {x.get('phase')} · {x.get('failure')} {x.get('reason')}")
    sp = bd.get('startup_pause') or {}
    lines.append(f"Startup pause boundary: {sp.get('scope')} Active: {sp.get('active')}" + (f" · {sp.get('active_text')}" if sp.get('active') else ''))
    for x in sp.get('detects') or []:
        lines.append('  detect: ' + x)
    for x in sp.get('enforced') or []:
        lines.append('  enforced: ' + x)
    rv = bd.get('reservations') or {}
    lines.append(f"Reservation boundary: {rv.get('rule')} Active holds ${rv.get('active_holds_usd')} · unsettled {rv.get('unsettled_calls')}")
    for x in rv.get('admission') or []:
        lines.append('  admission: ' + x)
    lines.append('  consequence: ' + str(rv.get('consequence') or ''))
    if v.get('task_focus'):
        lines.append('Task focus: ' + str(v['task_focus']))
    lines.append(str(v.get('note') or ''))
    return '\n'.join(lines)[:24000]


def report(view):
    """Alias for describe() for callers that ask for a text report."""
    return describe(view)


def line(s):
    """Compact one-line summary for Monitor/status; never raises and never includes secrets/prompts."""
    try:
        v = summary(s)
        if not v.get('available'):
            return 'Run diagnostics: no autonomous run in this project.'
        r = v['run']
        st = v['stage']
        am = v['amounts']
        rs = v['resumed']
        rd = v['readiness']
        rr = rs['receipts']
        fu = rs['followups']
        counts = ' '.join(f"{k} {n}" for k, n in sorted((st.get('counts') or {}).items()))
        return (f"Run {r['state']}" + (f" ({str(r['reason'])[:60]})" if r.get('reason') else '')
                + (f" · {counts}" if counts else '')
                + f" · cap ${am['cap_used']:.4f}/${am['spend_cap']} (settled ${am['settled']:.4f}, holds ${am['holds']:.4f}; billing unverified)"
                + f" · {rr['pending_total']} pending receipt(s) · {(fu.get('counts') or {}).get('open', 0)} open follow-up(s)"
                + f" · {len(rd['preflight'])} preflight issue(s)"
                + (' · CLIENT PAUSE' if r.get('client_pause') else '')
                + (' · HOLD' if r.get('hold_resume') else '')
                + (' · one-file only ' + str(r['one_file'].get('only')) if r.get('one_file', {}).get('only') else ''))[:400]
    except Exception as exc:
        return 'Run diagnostics unavailable: ' + type(exc).__name__
