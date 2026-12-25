"""Developer-oriented bounded diagnostic report for the local Formics ledger.

Read-only builder over ledger-backed run diagnostics/history for one project run or task focus.
It is a manual operator tool: preview text, copy to clipboard and save to an explicitly chosen
local path only happen when the operator invokes them in the Run diagnostics window or calls
these functions. Nothing is uploaded, sent to telemetry, shared automatically or written on
open/refresh.

Included: app version (hads.VERSION), generated timestamps, opaque project/run/task identifiers,
run/one-file/exit flags, stage and retry scope, sanitized failure category/reason from existing
diagnostics rows, a recorded trace through run request -> dispatch -> failure stage -> retry or
stop, whitelisted recorded event/decision fields, and compact verification-evidence metadata
(never gate authority; synthetic/simulated records are shown as such).

EXCLUDED by construction (never read into the report): credentials, provider keys or environment
secrets, prompt text, raw worker/model output, briefs/goals/design/project file content, provider
probes, network calls, upload/telemetry, and arbitrary event/decision/note text. Event and
decision fields are reduced to a small safe whitelist and every retained string is bounded;
failure reasons/results pass a credential/prompt-pattern redactor and length bound. The builder
imports only local ledger modules (no provider, network, socket, subprocess or worker imports).

``build(store, s, ...)`` returns the bounded structured report (including its rendered text);
``preview(...)`` returns plain bounded text; ``save(path, ...)`` is the only writer and writes
only after an explicit operator call to that chosen path (bounded size). No automatic save.
"""
import hashlib
import re
import time
from pathlib import Path

from . import VERSION, run_diagnostics, run_evidence
from .workspace import require

SCHEMA = 'formics.diagnostic-report.v1'
MAX_CHARS = 8000
MAX_SAVE_CHARS = 16000
MAX_EVENTS = 12
MAX_DECISIONS = 6
MAX_REASON = 140

_SECRET = re.compile(r'(?i)(?:private key-----|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk-[A-Za-z0-9_-]{16,}'
                     r'|ghp_[A-Za-z0-9]{20,}|(?:password|token|secret|api[_-]?key|authorization)\s*[:=]\s*\S+'
                     r'|Bearer\s+\S+)')
_PROMPT_LIKE = re.compile(r'(?i)\b(?:prompt|raw[ _-]?output|raw[ _-]?worker[ _-]?output|private[ _-]?content'
                          r'|brief|goal)\s*[:=]\s*\S+')
_TOKEN = re.compile(r'[A-Za-z0-9_.:+/@#-]{1,48}')
_EVENT_FIELDS = ('run', 'run_id', 'task', 'dispatch', 'planning', 'asset', 'retry', 'only', 'auto_resume',
                 'stop', 'action', 'state', 'attempt', 'call', 'job', 'request', 'kind', 'capability',
                 'decision', 'choice', 'paused', 'answer', 'worker_stage', 'result', 'result_phase',
                 'resume', 'approve', 'review', 'plan')
_DECISION_FIELDS = ('task', 'choice', 'operation', 'action', 'kind', 'decision', 'id', 'stage', 'section',
                    'by', 'actor', 'at', 'attempt', 'seat')
_EXCLUDED = ['credentials / API keys / environment secrets', 'prompts', 'briefs, goals and private project content',
             'raw worker or model output', 'provider/account probes', 'network, telemetry or upload',
             'unrestricted local paths']


def _now(now):
    if now is None:
        return time.time()
    require(isinstance(now, (int, float)) and not isinstance(now, bool) and now == now and now > 0,
            'now: a positive epoch timestamp')
    return float(now)


def _limit_chars(max_chars):
    require(isinstance(max_chars, int) and not isinstance(max_chars, bool) and 300 <= max_chars <= MAX_SAVE_CHARS,
            'max_chars: 300-' + str(MAX_SAVE_CHARS))
    return max_chars


def _u(value, limit=140):
    """Sanitized bounded one-line text (control chars removed; credential/prompt-like patterns redacted)."""
    if not isinstance(value, str):
        return ''
    text = ''.join(ch if ch == '\t' or ord(ch) >= 32 else ' ' for ch in value)
    text = re.sub(r'\s+', ' ', text).strip()
    text = _SECRET.sub('[redacted]', text)
    text = _PROMPT_LIKE.sub('[redacted]', text)
    if len(text) > limit:
        text = text[:max(0, limit - 3)] + '...'
    return text


def _t(value, limit=48):
    """Safe token/identifier (bounded, whitelisted characters) or None; free text is never kept."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if abs(value) <= 10 ** 12 else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > limit or not _TOKEN.fullmatch(text):
        return None
    if _SECRET.search(text):
        return '[redacted]'
    return text


def _s(value, limit=48):
    """Safe identifier; fall back to sanitized bounded text for ids with spaces/odd chars."""
    token = _t(value, limit)
    if token is not None:
        return token
    text = _u(value, limit)
    return text or None


def _num(value, low=0, high=10 ** 9):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float('inf'), float('-inf')):
        return None
    if value < low or value > high:
        return None
    return value if isinstance(value, int) else round(float(value), 3)


def _count(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 10 ** 9:
        return None
    return value


def _bool(value):
    return bool(value)


def _token_list(value, limit=8, length=48):
    if not isinstance(value, (list, tuple)):
        return []
    out = []
    for item in value:
        token = _t(item, length)
        if token is not None:
            out.append(token)
        if len(out) >= limit:
            break
    return out


def _import_evidence():
    return run_evidence


def _safe_event(event):
    """Whitelisted, bounded projection of one ledger event; arbitrary text/prompt fields are dropped."""
    if not isinstance(event, dict):
        return None
    body = event.get('body')
    if not isinstance(body, dict) or 'storage_maintenance' in body:
        return None
    fields = {}
    kind = None
    for key in _EVENT_FIELDS:
        if key not in body:
            continue
        value = body[key]
        if isinstance(value, bool):
            fields[key] = value
        elif isinstance(value, int):
            item = _count(value) if value >= 0 else _num(value, -10 ** 9, 10 ** 9)
            if item is not None:
                fields[key] = item
        elif isinstance(value, (list, tuple)):
            tokens = _token_list(value)
            if tokens:
                fields[key] = tokens
        elif isinstance(value, str):
            token = _t(value, 48)
            if token is not None:
                fields[key] = token
        if kind is None and key in ('run', 'dispatch', 'asset', 'planning', 'review', 'approve', 'enroll',
                                    'action', 'resume', 'worker_stage', 'stop', 'answer', 'retry'):
            value = fields.get(key)
            if isinstance(value, str):
                kind = key if key != 'run' else 'run:' + value
            elif key in fields:
                kind = key
    if not fields:
        return None
    actor = _t(event.get('actor'), 32) or 'unknown'
    seq = _count(event.get('seq'))
    return dict(seq=seq, actor=actor, kind=(kind or 'event')[:64], fields=fields)


def _events(store, limit=MAX_EVENTS):
    if store is None or not callable(getattr(store, 'events', None)):
        return [], 0, False
    try:
        raw = store.events(0)
    except Exception:
        return [], 0, False
    if not isinstance(raw, (list, tuple)):
        return [], 0, False
    safe_rows = []
    for event in raw:
        row = _safe_event(event)
        if row is not None:
            safe_rows.append(row)
    total = len(safe_rows)
    shown = safe_rows[-limit:]
    return shown, total, total > len(shown)


def _decisions(s, limit=MAX_DECISIONS):
    raw = s.get('decisions') if isinstance(s, dict) else None
    rows = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if not isinstance(item, dict):
                continue
            row = {}
            for key in _DECISION_FIELDS:
                if key not in item:
                    continue
                value = item[key]
                if isinstance(value, bool):
                    row[key] = value
                elif isinstance(value, int):
                    if key == 'at':
                        numeric = _num(value, 0, 10 ** 12)
                    else:
                        numeric = _count(value) if value >= 0 else _num(value, -10 ** 9, 10 ** 9)
                    if numeric is not None:
                        row[key] = numeric
                elif isinstance(value, str):
                    token = _t(value, 48)
                    if token is not None:
                        row[key] = token
            if row:
                rows.append(row)
    total = len(rows)
    return rows[-limit:], total, total > min(total, limit)


def _evidence(s, now):
    try:
        compact = run_evidence.compact(s, now=now)
    except Exception:
        compact = {}
    ev = compact.get('evidence') if isinstance(compact, dict) and isinstance(compact.get('evidence'), dict) else {}
    rows = []
    for kind in run_evidence.ORDER:
        row = ev.get(kind)
        if not isinstance(row, dict):
            continue
        counts = row.get('counts') if isinstance(row.get('counts'), dict) else None
        rows.append(dict(kind=kind, label=run_evidence.LABELS.get(kind, kind),
                         state=_t(row.get('state'), 20) or 'unknown', recorded=_bool(row.get('recorded')),
                         simulated=row.get('simulated') if isinstance(row.get('simulated'), bool) else None,
                         source=_t(row.get('source'), 48),
                         tool=_t(row.get('tool'), 40) if row.get('tool') else None,
                         version=_t(row.get('version'), 24) if row.get('version') else None,
                         counts={k: _count(counts.get(k)) for k in ('passed', 'failed', 'skipped', 'total')
                                 if counts.get(k) is not None} if counts else None))
    try:
        gate = run_evidence.real_gate(s, now=now)
        real = dict(ok=bool(gate.get('ok')), required=list(gate.get('required') or []),
                    satisfied=list(gate.get('satisfied') or []), unsatisfied=list(gate.get('unsatisfied') or []))
    except Exception:
        real = dict(ok=False, required=list(run_evidence.REAL_KINDS), satisfied=[], unsatisfied=list(run_evidence.REAL_KINDS))
    return rows, real


def _active_rows(rows, limit=6):
    out = []
    for item in rows[:limit] if isinstance(rows, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        out.append(dict(task=_s(item.get('task'), 48), status=_t(item.get('status'), 24),
                        role=_t(item.get('role'), 24), attempt=_count(item.get('attempt')),
                        attempts_left=_count(item.get('attempts_left')), timeout=_num(item.get('timeout'), 0, 10 ** 7),
                        engine=_t(item.get('engine'), 40), model=_t(item.get('model'), 48),
                        phase=_u(item.get('phase'), 60) or None))
    return out


def _reserved_rows(rows, limit=6):
    out = []
    for item in rows[:limit] if isinstance(rows, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        out.append(dict(call=_t(item.get('call'), 16), task=_s(item.get('task'), 48), kind=_t(item.get('kind'), 16),
                        role=_t(item.get('role'), 24), attempt=_count(item.get('attempt')),
                        engine=_t(item.get('engine'), 40), model=_t(item.get('model'), 48),
                        phase=_u(item.get('phase'), 60) or None))
    return out


def _failed_rows(rows, limit=8):
    out = []
    for item in rows[:limit] if isinstance(rows, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        left = _count(item.get('attempts_left'))
        out.append(dict(task=_s(item.get('task'), 48), attempt=_count(item.get('attempt')),
                        attempts_left=left, retry_state=('retryable' if left else 'exhausted'),
                        reason=_u(item.get('reason'), 140) or None))
    return out


def _redo_rows(rows, limit=6):
    out = []
    for item in rows[:limit] if isinstance(rows, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        out.append(dict(task=_s(item.get('task'), 48), status=_t(item.get('status'), 24),
                        replace=_bool(item.get('replace')), review=_bool(item.get('review')),
                        prior_stage=_bool(item.get('prior_stage')), human_only=_bool(item.get('human_only')),
                        attempts_left=_count(item.get('attempts_left'))))
    return out


def _recent_errors(rows, limit=4):
    out = []
    for item in rows[:limit] if isinstance(rows, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        out.append(dict(call=_t(item.get('call'), 16), task=_s(item.get('task'), 48),
                        failure=_t(item.get('failure'), 40), category=_t(item.get('category'), 32),
                        reason=_u(item.get('reason'), 120) or None, phase=_u(item.get('phase'), 60) or None))
    return out


def _context(store, s, task, now, run_id):
    """Build the bounded structured report from existing read-only diagnostics + evidence."""
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    if task is not None:
        require(isinstance(task, str) and task in (s.get('tasks') or {}),
                'Unknown assignment: ' + str(task)[:80])
    now = _now(now)
    if run_id is not None:
        require(_t(run_id, 48) is not None, 'run_id: a safe identifier, or omit')
    summary = run_diagnostics.summary(s, store, task=task, now=now, full=True)
    available = bool(summary.get('available'))
    r = summary.get('run') if isinstance(summary.get('run'), dict) else {}
    recorded_run = _t(r.get('run_id'), 48)
    if run_id is not None and recorded_run is not None and str(run_id) != str(recorded_run):
        raise ValueError('Run id does not match the current recorded run')
    selected_run = recorded_run or (_t(run_id, 48) if run_id is not None else None)
    one = r.get('one_file') if isinstance(r.get('one_file'), dict) else {}
    run_view = dict(state=_t(r.get('state'), 24) or ('unavailable' if not available else 'unknown'),
                    run_id=selected_run, available=available, mode=_t(r.get('mode'), 24),
                    generation=_count(r.get('generation')), lead_epoch=_count(r.get('lead_epoch')),
                    requested=_num(r.get('requested'), 0, 10 ** 12), started=_num(r.get('started'), 0, 10 ** 12),
                    ended=_num(r.get('ended'), 0, 10 ** 12),
                    flags=dict(stop=_bool(r.get('stop')), hold_resume=_bool(r.get('hold_resume')),
                               client_pause=_bool(r.get('client_pause')), auto_resume=_bool(r.get('auto_resume')),
                               recovery_review=_bool(r.get('recovery_review')), lease_active=_bool(r.get('lease_active')),
                               startup_fault=bool(r.get('startup_fault'))),
                    one_file=dict(only=_s(one.get('only'), 48), pending_only=_s(one.get('pending_only'), 48),
                                  single_call=_bool(one.get('single_call')),
                                  testing_paused_client=_bool(one.get('testing_paused_client')),
                                  selected=_s(one.get('selected'), 48),
                                  stop_reason=_u(one.get('stop_reason'), 80) or None))

    st = summary.get('stage') if isinstance(summary.get('stage'), dict) else {}
    counts = {}
    if isinstance(st.get('counts'), dict):
        for key, value in list(st['counts'].items())[:16]:
            name = _t(key, 24)
            number = _count(value)
            if name is not None and number is not None:
                counts[name] = number
    stage = dict(counts=counts, total_tasks=_count(st.get('total_tasks')),
                 active_total=_count(st.get('active_total')), reserved_calls_total=_count(st.get('reserved_calls_total')),
                 failed_total=_count(st.get('failed_total')), retryable_total=_count(st.get('retryable_total')),
                 exhausted_total=_count(st.get('exhausted_total')), redo_replace_total=_count(st.get('redo_replace_total')),
                 active=_active_rows(st.get('active')), reserved_calls=_reserved_rows(st.get('reserved_calls')),
                 failed=_failed_rows(st.get('failed')), retryable=_failed_rows(st.get('retryable')),
                 exhausted=_failed_rows(st.get('exhausted')), redo_replace=_redo_rows(st.get('redo_replace')))

    readiness = summary.get('readiness') if isinstance(summary.get('readiness'), dict) else {}
    provider = readiness.get('provider') if isinstance(readiness.get('provider'), dict) else {}
    recent = provider.get('recent_failures') if isinstance(provider.get('recent_failures'), list) else []
    recent_errors = _recent_errors(recent)
    failed_rows = stage['failed']
    focus = summary.get('task_focus') if isinstance(summary.get('task_focus'), dict) else None
    focus_task = _s(focus.get('task'), 48) if focus else None

    primary = None
    by_task = {}
    for row in failed_rows:
        if row.get('task') is not None and row['task'] not in by_task:
            by_task[row['task']] = row
    if focus_task in by_task:
        primary = by_task[focus_task]
    if primary is None:
        for item in recent_errors:
            if item.get('task') in by_task:
                primary = by_task[item['task']]
                break
    if primary is None and failed_rows:
        primary = failed_rows[0]
    matching = next((x for x in recent_errors if primary and x.get('task') == primary.get('task')), None)
    recent_error = matching or (recent_errors[0] if (primary is None and recent_errors) else None)
    if recent_error is not None:
        category = recent_error.get('category') or recent_error.get('failure') or 'provider_error'
    elif primary is not None or stage['failed_total']:
        category = 'task_failure'
    else:
        category = 'none_recorded'
    recent_errors_out = _recent_errors(recent, limit=4)
    failure = dict(recorded=bool(primary or recent_error), category=category[:40],
                   task=primary.get('task') if primary else None,
                   attempt=primary.get('attempt') if primary else None,
                   attempts_left=primary.get('attempts_left') if primary else None,
                   retry_state=('retryable' if primary and primary.get('attempts_left') else
                                'exhausted' if primary else 'none'),
                   reason=(primary.get('reason') if primary else (recent_error or {}).get('reason')),
                   call=(recent_error or {}).get('call'), failure_type=(recent_error or {}).get('failure'),
                   phase=(recent_error or {}).get('phase'), recent_errors=recent_errors_out)

    limits = summary.get('limits') if isinstance(summary.get('limits'), dict) else {}
    eff = limits.get('effective') if isinstance(limits.get('effective'), dict) else {}
    resumed = summary.get('resumed') if isinstance(summary.get('resumed'), dict) else {}
    remaining = resumed.get('remaining') if isinstance(resumed.get('remaining'), dict) else {}
    if run_view['flags']['stop']:
        retry_state = 'stop'
    elif run_view['flags']['client_pause']:
        retry_state = 'client_pause'
    elif primary is not None:
        retry_state = 'retryable' if primary.get('attempts_left') else 'exhausted'
    else:
        retry_state = 'none_recorded'
    retry = dict(state=retry_state, attempts_limit=_count(eff.get('attempts')) if isinstance(eff.get('attempts'), int) else None,
                 retryable_total=stage['retryable_total'], exhausted_total=stage['exhausted_total'],
                 redo_replace_total=stage['redo_replace_total'], next_gate=_t(remaining.get('code'), 24),
                 retryable=stage['retryable'][:6], exhausted=stage['exhausted'][:6])

    def step_text_run():
        if not available:
            return 'No autonomous run recorded for this project; diagnostics are unavailable.'
        flags = run_view['flags']
        return (f"state {run_view['state']}" + (f" run_id {run_view['run_id']}" if run_view['run_id'] else '')
                + (f" mode {run_view['mode']}" if run_view['mode'] else '')
                + (' stop' if flags['stop'] else '') + (' client_pause' if flags['client_pause'] else '')
                + (' hold_resume' if flags['hold_resume'] else '') + (' auto_resume' if flags['auto_resume'] else ''))

    def step_text_dispatch():
        if not available:
            return 'No dispatch recorded (no autonomous run).'
        parts = [f"active tasks {len(stage['active'])}/{stage['active_total'] or 0}",
                 f"reserved calls {len(stage['reserved_calls'])}/{stage['reserved_calls_total'] or 0}"]
        if stage['active']:
            a = stage['active'][0]
            parts.append('first ' + ' '.join(str(x) for x in (a.get('task'), a.get('engine'), a.get('model'), a.get('phase')) if x))
        if stage['reserved_calls']:
            c = stage['reserved_calls'][0]
            parts.append('reserved ' + ' '.join(str(x) for x in (c.get('call'), c.get('task'), c.get('phase')) if x))
        return '; '.join(parts)

    def step_text_failure():
        if not available:
            return 'No failure stage recorded (no autonomous run).'
        if not failure['recorded']:
            return 'No failure recorded in the current stage/retry or recent-error rows.'
        bits = [f"category {failure['category']}"]
        if failure.get('failure_type'):
            bits.append('failure ' + str(failure['failure_type']))
        if failure.get('task'):
            bits.append(f"task {failure['task']} attempt {failure.get('attempt')}")
        if failure.get('call'):
            bits.append(f"call {failure['call']}")
        if failure.get('retry_state'):
            bits.append(f"retry_state {failure['retry_state']}")
        if failure.get('reason'):
            bits.append('reason ' + str(failure['reason']))
        return '; '.join(str(x) for x in bits if x)

    def step_text_retry():
        if not available:
            return 'No retry or stop recorded (no autonomous run).'
        bits = [f"retry_state {retry['state']}"]
        bits.append(f"failed {stage['failed_total'] or 0} (retryable {retry['retryable_total'] or 0}, exhausted {retry['exhausted_total'] or 0})")
        if retry.get('attempts_limit') is not None:
            bits.append(f"attempts limit {retry['attempts_limit']}")
        if retry.get('next_gate'):
            bits.append('next gate ' + str(retry['next_gate']))
        return '; '.join(bits)

    trace = [
        dict(step='run_request', order=1, recorded=available, detail=step_text_run(), run=run_view),
        dict(step='dispatch', order=2, recorded=bool(stage['active'] or stage['reserved_calls']),
             detail=step_text_dispatch(), active=stage['active'][:4], reserved_calls=stage['reserved_calls'][:4]),
        dict(step='failure_stage', order=3, recorded=failure['recorded'], detail=step_text_failure(),
             failure=failure),
        dict(step='retry_or_stop', order=4, recorded=available, detail=step_text_retry(), retry=retry),
    ]
    events, event_total, events_truncated = _events(store)
    decisions, decision_total, decisions_truncated = _decisions(s)
    evidence, real_evidence = _evidence(s, now)
    project_id = _t(str(s.get('id') or '')[:16], 16)
    generated_iso = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
    report = dict(
        kind='diagnostic_report', schema=SCHEMA, read_only=True, manual_only=True,
        generated_at=now, generated_iso=generated_iso, app_version=VERSION, project_id=project_id,
        task=focus_task, selected_run=selected_run, available=available,
        privacy=dict(local_only=True, manual_only=True, read_only=True,
                     source='Ledger-backed read-only diagnostics; manual preview/copy/save only. No upload, telemetry, provider probe or automatic sharing.',
                     excluded=list(_EXCLUDED),
                     included=['app version', 'timestamp', 'opaque project/run/task identifiers', 'run flags and stage/retry scope',
                               'sanitized failure category/reason', 'safe whitelisted recorded event/decision fields',
                               'compact evidence metadata (synthetic/simulated marked; never gate authority)']),
        run=run_view, stage=stage, failure=failure, retry=retry, trace=trace,
        task_focus=(dict(task=focus_task, status=_t(focus.get('status'), 24), role=_t(focus.get('role'), 24),
                         attempt=_count(focus.get('attempt')), attempts_left=_count(focus.get('attempts_left')),
                         engine=_t(focus.get('engine'), 40), model=_t(focus.get('model'), 48),
                         phase=_u(focus.get('phase'), 60) or None) if focus else None),
        events=events, event_total=event_total, events_truncated=events_truncated,
        decisions=decisions, decision_total=decision_total, decisions_truncated=decisions_truncated,
        evidence=evidence, real_evidence=real_evidence,
        bounds=dict(max_chars=MAX_CHARS, save_max_chars=MAX_SAVE_CHARS, events_limit=MAX_EVENTS,
                    events_returned=len(events), events_total=event_total, events_truncated=events_truncated,
                    decisions_limit=MAX_DECISIONS, decisions_returned=len(decisions),
                    decisions_total=decision_total, decisions_truncated=decisions_truncated,
                    failure_reason_chars=MAX_REASON))
    return report


def render(report, max_chars=MAX_CHARS):
    """Deterministic bounded plain text for a built report."""
    require(isinstance(report, dict) and report.get('kind') == 'diagnostic_report',
            'Supply a diagnostic_report result')
    max_chars = _limit_chars(max_chars)
    run = report.get('run') or {}
    stage = report.get('stage') or {}
    failure = report.get('failure') or {}
    retry = report.get('retry') or {}
    lines = [
        'FORMICS DEVELOPER DIAGNOSTIC REPORT · manual preview · read-only · local ledger only',
        f"App version: {report.get('app_version')} · generated {report.get('generated_iso')} "
        f"(epoch {report.get('generated_at')}) · schema {report.get('schema')}",
        f"Project: {report.get('project_id') or 'unknown'} · task: {report.get('task') or '(project/run scope)'} "
        f"· run: {run.get('state')}" + (f" · run_id {run.get('run_id')}" if run.get('run_id') else '')
        + (f" · mode {run.get('mode')}" if run.get('mode') else ''),
        'Privacy: no credentials/API keys, prompts, briefs, private project content, raw worker output, '
        'provider probes, network, telemetry or upload; bounded safe fields only.',
        f"Flags: stop={run.get('flags', {}).get('stop')} · hold_resume={run.get('flags', {}).get('hold_resume')} "
        f"· client_pause={run.get('flags', {}).get('client_pause')} · auto_resume={run.get('flags', {}).get('auto_resume')} "
        f"· lease_active={run.get('flags', {}).get('lease_active')} · startup_fault={run.get('flags', {}).get('startup_fault')}",
        'TRACE (recorded ledger state: run request -> dispatch -> failure stage -> retry or stop)',
    ]
    for step in report.get('trace') or []:
        lines.append(f"  {step.get('order')}. {step.get('step')} [recorded={step.get('recorded')}] · {step.get('detail')}")
    lines.append('FAILURE / EXIT STATE')
    lines.append(f"  category: {failure.get('category')} · recorded: {failure.get('recorded')} · "
                 f"task: {failure.get('task') or '-'} · attempt: {failure.get('attempt') if failure.get('attempt') is not None else '-'} "
                 f"· attempts_left: {failure.get('attempts_left') if failure.get('attempts_left') is not None else '-'} "
                 f"· retry_state: {failure.get('retry_state')}")
    lines.append(f"  failure_type: {failure.get('failure_type') or '-'} · call: {failure.get('call') or '-'} "
                 f"· phase: {failure.get('phase') or '-'} · reason: {failure.get('reason') or '-'}")
    for row in failure.get('recent_errors') or []:
        lines.append(f"  recent error call {row.get('call') or '-'} · task {row.get('task') or '-'} · "
                     f"failure {row.get('failure') or '-'} · category {row.get('category') or '-'} · "
                     f"reason {row.get('reason') or '-'} · phase {row.get('phase') or '-'}")
    lines.append('STAGE & RETRY SCOPE (ledger rows only)')
    lines.append('  counts: ' + (', '.join(f"{k} {v}" for k, v in sorted((stage.get('counts') or {}).items())) or 'none')
                 + f" · total_tasks {stage.get('total_tasks') or 0} · failed {stage.get('failed_total') or 0}"
                 + f" (retryable {stage.get('retryable_total') or 0}, exhausted {stage.get('exhausted_total') or 0})"
                 + f" · redo/replace {stage.get('redo_replace_total') or 0}"
                 + f" · active {stage.get('active_total') or 0} · reserved calls {stage.get('reserved_calls_total') or 0}")
    for row in stage.get('active') or []:
        lines.append(f"  active {row.get('task')} · role {row.get('role') or '-'} · attempt {row.get('attempt')} · "
                     f"attempts_left {row.get('attempts_left')} · {row.get('engine') or '-'} {row.get('model') or '-'} "
                     f"· phase {row.get('phase') or '-'} · timeout {row.get('timeout')}")
    for row in stage.get('reserved_calls') or []:
        lines.append(f"  reserved call {row.get('call')} · task {row.get('task')} · kind {row.get('kind') or '-'} · "
                     f"attempt {row.get('attempt')} · {row.get('engine') or '-'} {row.get('model') or '-'} · phase {row.get('phase') or '-'}")
    for row in stage.get('failed') or []:
        lines.append(f"  failed {row.get('task')} · attempt {row.get('attempt')} · attempts_left {row.get('attempts_left')} "
                     f"· {row.get('retry_state')} · reason {row.get('reason') or '-'}")
    for row in stage.get('redo_replace') or []:
        lines.append(f"  redo/replace {row.get('task')} · status {row.get('status') or '-'} · replace={row.get('replace')} "
                     f"review={row.get('review')} prior_stage={row.get('prior_stage')} human_only={row.get('human_only')}")
    lines.append(f"RETRY / STOP: state {retry.get('state')} · attempts_limit {retry.get('attempts_limit')} "
                 f"· retryable {retry.get('retryable_total') or 0} · exhausted {retry.get('exhausted_total') or 0} "
                 f"· next_gate {retry.get('next_gate') or '-'}")
    lines.append('DECISIONS & EVENTS (sanitized whitelist; bounded):')
    for row in report.get('decisions') or []:
        lines.append('  decision · ' + ' '.join(f"{k}={v}" for k, v in sorted(row.items())))
    for row in report.get('events') or []:
        fields = ' '.join(f"{k}={v}" for k, v in sorted((row.get('fields') or {}).items()))
        lines.append(f"  event #{row.get('seq')} · actor {row.get('actor')} · {row.get('kind')}"
                     + (' · ' + fields if fields else ''))
    if not report.get('events') and not report.get('decisions'):
        lines.append('  (no whitelisted recorded events/decisions)')
    if report.get('events_truncated') or report.get('decisions_truncated'):
        lines.append(f"  (bounded to {MAX_EVENTS} events and {MAX_DECISIONS} decisions; total events {report.get('event_total')}, decisions {report.get('decision_total')})")
    lines.append('VERIFICATION EVIDENCE (compact metadata; synthetic/simulated never satisfies real gates):')
    for row in report.get('evidence') or []:
        if not row.get('recorded'):
            lines.append(f"  {row.get('label', row.get('kind'))} · missing (no recorded outcome)")
            continue
        bits = [row.get('label', row.get('kind')), str(row.get('state')), 'simulated=' + str(row.get('simulated'))]
        if row.get('tool'):
            bits.append('tool ' + str(row.get('tool')) + (' ' + str(row.get('version')) if row.get('version') else ''))
        if isinstance(row.get('counts'), dict) and row['counts']:
            c = row['counts']
            bits.append('passed {} failed {} skipped {}'.format(c.get('passed', 0), c.get('failed', 0), c.get('skipped', 0)))
        lines.append('  ' + ' · '.join(bits))
    real = report.get('real_evidence') or {}
    lines.append('  real gates: ' + ('satisfied ' + ', '.join(real.get('satisfied') or []) if real.get('ok') else
                                      'not satisfied (' + ', '.join(real.get('unsatisfied') or []) + ')'))
    lines.append('BOUNDS: report text <= ' + str(max_chars) + ' chars; save <= ' + str(MAX_SAVE_CHARS)
                 + ' chars; events <= ' + str(MAX_EVENTS) + '; decisions <= ' + str(MAX_DECISIONS) + '.')
    text = '\n'.join(lines)
    if len(text) > max_chars:
        mark = '\n... (diagnostic report shortened to bound)'
        text = text[:max(0, max_chars - len(mark))] + mark
    return text


def build(store=None, s=None, *, task=None, now=None, run_id=None, max_chars=MAX_CHARS):
    """Read-only builder: returns the bounded structured diagnostic report including its text."""
    max_chars = _limit_chars(max_chars)
    if s is None:
        require(store is not None and callable(getattr(store, 'read', None)),
                'Supply a store with read() or a ledger snapshot')
        s = store.read()
    report = _context(store, s, task, now, run_id)
    text = render(report, max_chars=max_chars)
    report['text'] = text
    report['bounds']['text_chars'] = len(text)
    report['bounds']['text_truncated'] = len(text) >= max_chars and text.endswith('(diagnostic report shortened to bound)')
    return report


def preview(store=None, s=None, *, task=None, now=None, run_id=None, max_chars=MAX_CHARS):
    """Plain bounded diagnostic report text; never writes, saves, copies or sends anything."""
    return build(store, s, task=task, now=now, run_id=run_id, max_chars=max_chars)['text']


def save(path, store=None, s=None, *, task=None, now=None, run_id=None, text=None, max_chars=MAX_CHARS):
    """Write the bounded diagnostic report ONLY to the explicit operator-chosen local path.

    No upload, telemetry, automatic save, provider call or ledger write happens here. If ``text``
    is omitted the report is built read-only from the store/snapshot. Returns bounded save facts.
    """
    require(isinstance(path, (str, Path)) and str(path).strip(),
            'Choose an explicit local save path for the diagnostic report')
    target = Path(path)
    require(not target.exists() or target.is_file(), 'Diagnostic report save path must be a file')
    require(target.parent.is_dir(), 'Diagnostic report save folder does not exist')
    if text is None:
        text = preview(store, s, task=task, now=now, run_id=run_id, max_chars=max_chars)
    require(isinstance(text, str) and 0 < len(text) <= MAX_SAVE_CHARS,
            'Diagnostic report text must be 1-' + str(MAX_SAVE_CHARS) + ' characters')
    data = text.encode('utf8')
    target.write_bytes(data)
    return dict(kind='diagnostic_report_saved', path=str(target), bytes=len(data), chars=len(text),
                sha256=hashlib.sha256(data).hexdigest(),
                note='Saved manually to the explicitly chosen path only; no upload, telemetry or automatic sharing.')
