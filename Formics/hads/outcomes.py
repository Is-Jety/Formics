"""Read-only project outcome summary from recorded ledger state.

Accepted work, attempts and retries, cancelled/failed work, unresolved holds, measured blocked
time and recurring outcomes are reported as separate buckets. Values come only from recorded
fields. Where a denominator, cost, token count or duration was never recorded, or usage rows are
incomplete, the value is reported as unavailable (None) or counted as unknown instead of being
estimated. Operating lessons are advisory and excluded from every count, rate and denominator.

Nothing here writes, approves, retries, resumes, dispatches, calls a provider or reads project
files. `rows` is the optional media_requests.rows(s) snapshot the caller already built; `now`
is optional and only closes still-open measurable intervals (review wait, a running run)."""
from collections import Counter
from .workspace import require

MAX_IDS = 12
MAX_RECURRING = 12


def _num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _label(value, limit=120):
    text = ' '.join(str(value or '').split())
    return text[:limit] or 'unrecorded'


def _bucket(u, tasks):
    task = str(u.get('task') or '')
    if u.get('job') or task.startswith('design:'):
        return 'planning'
    if u.get('question') or task.startswith('ask:'):
        return 'questions'
    if u.get('asset') or u.get('review_id') or task.startswith('asset:'):
        return 'media'
    if task in tasks:
        return 'build'
    return 'other'


def summary(s, rows=None, now=None):
    """One read-only outcome summary from a ledger snapshot. See module docstring."""
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    tasks = {k: t for k, t in (s.get('tasks') or {}).items() if isinstance(t, dict)}
    usage = {k: u for k, u in (s.get('usage') or {}).items() if isinstance(u, dict)}
    build = (s.get('build') or {}) if isinstance(s.get('build'), dict) else {}
    run = ((build.get('auto') or {}).get('run') or {}) if isinstance(build.get('auto'), dict) else {}
    if not isinstance(run, dict):
        run = {}
    reviews = [r for r in (s.get('reviews') or {}).values() if isinstance(r, dict)]
    assets = s.get('assets') if isinstance(s.get('assets'), dict) else {}
    asset_items = [i for i in (assets.get('items') or {}).values() if isinstance(i, dict)]
    amendments = [a for a in (build.get('amendments') or {}).values() if isinstance(a, dict)]
    planning_jobs = [j for j in ((s.get('design') or {}).get('jobs') or {}).values() if isinstance(j, dict)]
    requests = [r for r in (((s.get('capabilities') or {}).get('requests')) or {}).values() if isinstance(r, dict)]
    questions = [q for q in (s.get('questions') or {}).values() if isinstance(q, dict)]

    # Media rows come from the caller's snapshot when supplied; never stat files here as a side effect.
    media_rows = rows
    if media_rows is None:
        try:
            from . import media_requests
            media_rows = media_requests.rows(s)
        except Exception:
            media_rows = None
    if media_rows is not None:
        media_rows = [r for r in media_rows if isinstance(r, dict)]

    verified = sorted(k for k, t in tasks.items() if t.get('status') == 'verified')
    attempted = sorted(k for k, t in tasks.items() if (t.get('attempt') or 0) > 0)
    cancelled = sorted(k for k, t in tasks.items() if t.get('status') == 'cancelled')
    failed = sorted(k for k, t in tasks.items() if t.get('status') == 'failed')
    blocked = sorted(k for k, t in tasks.items() if t.get('status') == 'blocked')

    approved_reviews = sum(r.get('decision') == 'approved' for r in reviews)
    approved_media = sum(i.get('decision') == 'approved' for i in asset_items)
    pending_reviews = sum(r.get('decision') == 'pending' for r in reviews)
    pending_media = sum(i.get('decision') == 'pending' for i in asset_items)
    proposal_rows = ((s.get('design') or {}).get('proposals') or {})
    baseline_rows = ((s.get('design') or {}).get('baselines') or {})
    approved_proposals = sum(isinstance(p, dict) and p.get('decision') == 'approved' for p in proposal_rows.values())
    pending_proposals = sum(isinstance(p, dict) and p.get('decision') == 'pending' for p in proposal_rows.values())
    approved_baselines = sum(isinstance(b, dict) and b.get('decision') == 'approved' for b in baseline_rows.values())
    pending_baselines = sum(isinstance(b, dict) and b.get('decision') == 'pending' for b in baseline_rows.values())

    accepted = dict(
        verified_tasks=len(verified), total_tasks=len(tasks), verified_ids=verified[:MAX_IDS],
        verified_share=round(len(verified) / len(tasks), 4) if tasks else None,
        approved_reviews=approved_reviews, approved_media_results=approved_media,
        approved_design_proposals=approved_proposals, approved_baselines=approved_baselines,
        approved_amendments=sum(a.get('decision') == 'approved' for a in amendments),
        note='Accepted means recorded as verified or approved in this snapshot; nothing was re-checked.')

    groups = Counter(_bucket(u, tasks) for u in usage.values())
    attempts = dict(total=len(usage), build=groups['build'], planning=groups['planning'],
                    questions=groups['questions'], media=groups['media'], other=groups['other'])

    # An attempt after one that succeeded is a remake that someone asked for, not a retry.
    good = {(u.get('task'), u.get('attempt')) for u in usage.values()
            if u.get('state') == 'settled' and not u.get('checks_failed') and not u.get('failure')}
    beyond = {k: sum((k, n) not in good for n in range(1, int(t.get('attempt') or 0))) for k, t in tasks.items()}
    extra_attempts = sum(beyond.values())
    build_retry_rows = sum(1 for u in usage.values()
                           if u.get('task') in tasks and type(u.get('attempt')) is int and u['attempt'] > 1)
    retried = sorted(k for k, n in beyond.items() if n)
    redo = sorted(k for k, t in tasks.items() if t.get('revision_base') or t.get('previous_redo'))
    retries = dict(
        attempts_beyond_first=extra_attempts, tasks_attempted=len(attempted),
        tasks_retried=retried[:MAX_IDS], tasks_retried_total=len(retried),
        tasks_redo_revised=redo[:MAX_IDS], retried_requests=build_retry_rows,
        operator_changes_requested=sum(r.get('decision') == 'changes' for r in reviews),
        planned_redos=sum(len(a.get('redo') or []) for a in amendments),
        note='Retries count attempts that followed one without a good result. A remake of a finished file is not a retry. '
             'Attempt counts are counts, not timestamps.')

    failed_calls = [u for u in usage.values()
                    if u.get('state') == 'error' or u.get('failure') or u.get('checks_failed')]
    failure_categories = Counter(
        _label(u.get('failure_category') or u.get('failure') or
               ('checks failed' if u.get('checks_failed') else 'unknown'), 80)
        for u in failed_calls)
    cancelled_reasons = Counter(_label(t.get('reason'), 100) for t in tasks.values()
                                if t.get('status') == 'cancelled')
    failed_reasons = Counter(_label(t.get('last_rejection') or t.get('reason'), 100)
                             for t in tasks.values() if t.get('status') == 'failed')
    blocked_reasons = Counter(_label(t.get('reason'), 100) for t in tasks.values()
                              if t.get('status') == 'blocked')
    attention_states = ('stranded', 'uncertain', 'late', 'failed', 'stale')
    media_attention = (Counter(r.get('state') for r in media_rows)
                       if media_rows is not None else None)
    media_attention = ({k: v for k, v in (media_attention or {}).items() if k in attention_states}
                       if media_attention is not None else None)
    canceled_failed = dict(
        cancelled_tasks=len(cancelled), cancelled_ids=cancelled[:MAX_IDS],
        cancelled_reasons=dict(cancelled_reasons.most_common(8)),
        failed_tasks=len(failed), failed_task_ids=failed[:MAX_IDS],
        failed_task_reasons=dict(failed_reasons.most_common(8)),
        blocked_tasks=len(blocked), blocked_task_ids=blocked[:MAX_IDS],
        blocked_reasons=dict(blocked_reasons.most_common(8)),
        failed_attempts=len(failed_calls),
        failure_categories=dict(failure_categories.most_common(8)),
        interrupted_attempts=sum(u.get('state') == 'interrupted' for u in usage.values()),
        failed_planning_jobs=sum(j.get('status') == 'failed' for j in planning_jobs),
        media_attention=media_attention,
        note='Cancelled assignments may be prerequisite cancellations. Failed attempts include rejected '
             'outputs (checks failed) and calls that ended in error; interrupted attempts are separate.')

    unsettled = [u for u in usage.values() if u.get('state') != 'settled']
    states = Counter(u.get('state') or 'unrecorded' for u in unsettled)
    try:
        from . import accounting
        money = accounting.breakdown(s)
    except Exception:
        money = None
    money = money if isinstance(money, dict) else {}
    uncertain = sorted(k for k, a in (s.get('actions') or {}).items()
                       if isinstance(a, dict) and a.get('state') in ('uncertain', 'started'))
    holds = dict(
        unsettled_calls=len(unsettled), reserved=states['reserved'],
        interrupted=states['interrupted'], error=states['error'],
        other=sum(v for k, v in states.items() if k not in ('reserved', 'interrupted', 'error')),
        settled_usd=money.get('settled'), tool_estimates_usd=money.get('tool_estimates'),
        held_usd=money.get('holds'), cap_used_usd=money.get('cap_used'),
        cost_unreported_calls=sum(1 for u in unsettled if not u.get('cost')),
        uncertain_effects=uncertain[:MAX_IDS], uncertain_effect_count=len(uncertain),
        recovery_review=bool(s.get('recovery_review')),
        pending_reviews=pending_reviews, pending_media_results=pending_media,
        note='Unsettled usage rows are recorded reservations or failed calls without measured '
             'settlement; they are holds, not final charges. Subscription calls and tool estimates are '
             'valued separately by accounting.breakdown. Pending reviews and media results wait for the operator.')

    try:
        escalated = sum(r.get('status') == 'escalated' for r in requests)
        open_requests = sum(r.get('status') == 'open' for r in requests)
    except Exception:
        escalated = open_requests = None
    open_media = (sum(r.get('state') in ('open', 'proposed', 'review', 'uncertain', 'late')
                      for r in media_rows) if media_rows is not None else None)
    waiting = dict(
        design_proposals=pending_proposals, design_baselines=pending_baselines,
        amendments=sum(a.get('decision') == 'pending' for a in amendments),
        escalated_capabilities=escalated, open_capability_requests=open_requests,
        open_questions=sum(q.get('status') == 'open' for q in questions),
        open_questions_for_lead=sum(q.get('status') == 'open' and q.get('holder') == 'lead' for q in questions),
        pending_reviews=pending_reviews, pending_media_results=pending_media,
        media_requests_open=open_media,
        note='Recorded decisions or requests waiting on a lead or the operator. Nothing here acts on them.')

    # Measured durations only. Assignments do not record when they became blocked, so that time is unavailable.
    run_open = run.get('state') in ('running', 'starting') and not _num(run.get('ended'))
    run_seconds = None
    if _num(run.get('started')):
        if _num(run.get('ended')) and run['ended'] >= run['started']:
            run_seconds = round(run['ended'] - run['started'], 3)
        elif run_open and _num(now) and now >= run['started']:
            run_seconds = round(now - run['started'], 3)
    wait_seconds, measured, open_waits, unmeasured = 0.0, 0, 0, 0
    for r in reviews:
        created = r.get('created')
        if not _num(created):
            unmeasured += 1
            continue
        if r.get('decision') != 'pending' and _num(r.get('ended')):
            if r['ended'] >= created:
                wait_seconds += r['ended'] - created
                measured += 1
            else:
                unmeasured += 1
        elif r.get('decision') == 'pending':
            if _num(now) and now >= created:
                wait_seconds += now - created
                measured += 1
                open_waits += 1
            else:
                open_waits += 1
        else:
            unmeasured += 1
    blocked_time = dict(
        run_seconds=run_seconds, run_open=bool(run_open),
        review_wait_seconds=round(wait_seconds, 3), reviews_measured=measured,
        reviews_open=open_waits, reviews_unmeasured=unmeasured,
        tasks_recorded_blocked=len(blocked), task_block_seconds=None,
        complete=not (open_waits or unmeasured or run_open),
        unavailable='Assignments record status but no block/start timestamps, so task blocked time is '
                    'unavailable. Measured: run start → stop and review creation → decision (pending '
                    'reviews only when now is supplied).',
        note='Missing or open intervals make complete False; they are not estimated.')

    counts = Counter()
    for t in tasks.values():
        if t.get('status') == 'failed':
            counts[('failed task', _label(t.get('last_rejection') or t.get('reason')))] += 1
        elif t.get('status') == 'blocked':
            counts[('blocked task', _label(t.get('reason')))] += 1
    for u in failed_calls:
        counts[('failed attempt', _label(u.get('failure_category') or u.get('failure') or
                                         ('checks failed' if u.get('checks_failed') else 'unknown'), 80))] += 1
    feedback = Counter(r.get('task') or 'unrecorded' for r in reviews if r.get('decision') == 'changes')
    for task, n in feedback.items():
        counts[('review feedback', str(task))] += n
    for a in amendments:
        for r in a.get('redo') or []:
            if isinstance(r, dict):
                counts[('amendment redo', str(r.get('task') or 'unrecorded'))] += 1
    for k, t in tasks.items():
        extra = int(t.get('attempt') or 0) - 1
        if extra >= 2:
            counts[('assignment retried', k)] += extra
        rounds = t.get('review_rounds')
        if isinstance(rounds, int) and rounds >= 2:
            counts[('review rounds', k)] += rounds
    if media_rows is not None:
        for r in media_rows:
            if r.get('state') in attention_states:
                counts[('media attention', str(r.get('state')))] += 1
    recurring = [dict(kind=k, outcome=v, count=n)
                 for (k, v), n in counts.most_common() if n >= 2][:MAX_RECURRING]
    recurring_total = sum(1 for n in counts.values() if n >= 2)

    rows_by_task = Counter(u.get('task') for u in usage.values() if u.get('task') in tasks)
    missing_rows = {k: max(0, int(t.get('attempt') or 0) - rows_by_task.get(k, 0)) for k, t in tasks.items()}
    missing_attempts = sum(missing_rows.values())
    settled_rows = [u for u in usage.values() if u.get('state') == 'settled']
    memory_recorded = sum(isinstance(t.get('memory'), dict) for t in tasks.values())
    incomplete_usage = dict(
        usage_rows=len(usage), settled=len(settled_rows), reserved=states['reserved'],
        interrupted=states['interrupted'], error=states['error'], unsettled=len(unsettled),
        missing_cost_settled=sum(not _num(u.get('cost')) for u in settled_rows),
        missing_tokens_settled=sum(not (type(u.get('input')) is int and type(u.get('output')) is int)
                                   for u in settled_rows),
        missing_started=sum(not _num(u.get('started')) for u in usage.values()),
        missing_ended=sum(not _num(u.get('ended')) for u in usage.values()),
        missing_engine=sum(not u.get('engine') for u in usage.values()),
        unattributed_rows=groups['other'],
        attempts_without_usage_rows=missing_attempts,
        tasks_without_complete_usage=sum(1 for v in missing_rows.values() if v > 0),
        memory=dict(recorded=memory_recorded, unknown=len(tasks) - memory_recorded,
                    with_omissions=sum(isinstance(t.get('memory'), dict)
                                       and bool((t.get('memory') or {}).get('omitted_total'))
                                       for t in tasks.values()),
                    with_partial=sum(isinstance(t.get('memory'), dict)
                                     and bool((t.get('memory') or {}).get('partial_total'))
                                     for t in tasks.values()),
                    note='Coverage is recorded only where a prompt report exists; unknown is not zero coverage.'),
        note='Counts of fields absent from recorded rows. Missing usage or coverage is unknown, not zero.')

    settled_usd = money.get('settled') if _num(money.get('settled')) else None
    cost_per_verified = (round(settled_usd / len(verified), 6)
                         if settled_usd is not None and verified and not unsettled else None)
    denominators = dict(
        tasks=len(tasks), verified_tasks=len(verified),
        verified_share=round(len(verified) / len(tasks), 4) if tasks else None,
        tasks_attempted=len(attempted), build_usage_rows=groups['build'],
        attempts_without_usage_rows=missing_attempts,
        settled_cost_usd_per_verified_task=cost_per_verified,
        blocked_task_seconds=None,
        note='None means the recorded fields cannot support that denominator (no tasks/attempts, missing '
             'usage rows, unsettled calls or unrecorded durations). Zero is a measured zero.')

    try:
        from .context import active
        current = active(s, 'global')
        lessons = [x for x in current.values() if isinstance(x, dict) and x.get('kind') == 'lesson']
        lesson_count = len(lessons)
        lesson_keys = [str(x.get('key', ''))[:120] for x in lessons[:MAX_IDS]]
    except Exception:
        lesson_count, lesson_keys = None, None
    recorded_lessons = sum(isinstance(x, dict) and x.get('kind') == 'lesson'
                           for x in (s.get('knowledge') or []))
    advisory_lessons = dict(
        is_advisory=True, separate=True, active_global=lesson_count, recorded_lessons=recorded_lessons,
        keys=lesson_keys,
        note='Lessons are advisory guidance; they are excluded from accepted, retries, failures, holds, '
             'recurring outcomes and every denominator.')

    return dict(read_only=True,
                scope='Recorded ledger snapshot only; not a fresh check, invoice or wall-clock measure.',
                accepted=accepted, attempts=attempts, retries=retries,
                canceled_failed=canceled_failed, holds=holds, waiting=waiting,
                blocked_time=blocked_time, recurring=recurring, recurring_total=recurring_total,
                incomplete_usage=incomplete_usage, denominators=denominators,
                advisory_lessons=advisory_lessons,
                notes=['All buckets are derived from existing records/events in this snapshot.',
                       'Unsettled holds and incomplete usage are reported, never settled or estimated.',
                       'Operating lessons remain advisory and are counted separately only.'])


def brief(s, rows=None, now=None):
    """One bounded operator line from summary(); None when no work or attempts are recorded."""
    x = summary(s, rows, now)
    a, h, t = x['accepted'], x['holds'], x['blocked_time']
    if not a['total_tasks'] and not x['attempts']['total']:
        return None
    rec = x['recurring_total']
    incomplete = (' · incomplete usage' if (x['incomplete_usage']['unsettled']
                                            or x['incomplete_usage']['attempts_without_usage_rows'])
                  else '')
    return (f"Outcomes  verified {a['verified_tasks']}/{a['total_tasks']} · retries {x['retries']['attempts_beyond_first']}"
            f" · failed/cancelled tasks {x['canceled_failed']['failed_tasks']}/{x['canceled_failed']['cancelled_tasks']}"
            f" · failed attempts {x['canceled_failed']['failed_attempts']}"
            f" · unsettled holds {h['unsettled_calls']}"
            f" · blocked time {'recorded' if t['complete'] else 'incomplete'}"
            f" · recurring {rec} · lessons advisory {x['advisory_lessons']['active_global'] if x['advisory_lessons']['active_global'] is not None else 'unknown'}"
            f"{incomplete}")


line = brief
