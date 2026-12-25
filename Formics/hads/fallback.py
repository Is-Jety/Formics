"""Fallback preview and manual route choice for already configured eligible routes.

What this does:
* ``preview(store, s, failed=..., task=...)`` reads existing configured/eligible routes and the
  project's recorded failures, lists alternative capabilities and estimated retry spend, and
  names unresolved holds (uncertain actions, pending reviews/approvals, reserved usage, pending
  media items, unreconciled recovery review). It is read-only.
* ``choose(store, preview, route_id, ...)`` records the operator's manual choice for the exact
  previewed terms in the ledger (additive ``fallback_choices``, bounded, deduped per request and
  terms digest). It records a choice only: nothing is switched, retried, called or charged.

Deliberately NOT built here: automatic provider/model switching, automatic retry loops,
automatic billing reconciliation, new provider/account bindings, credential changes or paid
calls. Provider billing remains unverified. A recorded choice is advisory intent for the
operator's next manually approved attempt through the existing paths.
"""
import time

from .context import safe
from .store import uid
from .workspace import digest, require

MAX_CHOICES = 32
MAX_ROUTES = 12
SUPPORTED_PROVIDERS = ('codex', 'claude', 'opencode-go')


def _clean(value, limit=160, fallback=''):
    if value is None:
        return fallback
    if not isinstance(value, str):
        value = str(value)
    value = ' '.join(value.split())[:limit]
    if not value:
        return fallback
    try:
        safe(value)
    except ValueError:
        return 'details withheld (possible secret)'
    return value


def _required(task):
    from .model_select import CODE_SUFFIXES
    if not isinstance(task, dict) or not task.get('path'):
        return ['text']
    suffix = ('.' + str(task['path']).rsplit('.', 1)[-1].lower()) if '.' in str(task['path']) else ''
    return ['text', 'code'] if suffix in CODE_SUFFIXES else ['text']


def _holds(s):
    def ids(table, predicate, limit=12):
        out = []
        for key, row in (s.get(table) or {}).items():
            try:
                if isinstance(row, dict) and predicate(row):
                    out.append(str(key))
            except Exception:
                continue
        return sorted(out)[:limit]

    actions = ids('actions', lambda a: a.get('state') in ('uncertain', 'started'))
    reviews = ids('reviews', lambda r: r.get('decision') == 'pending')
    approvals = ids('approvals', lambda a: a.get('decision') == 'pending'
                    or (a.get('decision') == 'approved' and not a.get('consumed')))
    reserved = ids('usage', lambda u: u.get('state') == 'reserved')
    items = ((s.get('assets') or {}).get('items') or {})
    media = sorted(str(k) for k, v in items.items() if isinstance(v, dict) and v.get('decision') == 'pending')[:12]
    total = len(actions) + len(reviews) + len(approvals) + len(reserved) + len(media) + (1 if s.get('recovery_review') else 0)
    return dict(total=total, actions_uncertain=actions, reviews_pending=reviews, approvals_pending=approvals,
                usage_reserved=reserved, media_pending=media, recovery_review=bool(s.get('recovery_review')),
                note=('Unresolved holds remain: reconcile them before starting another attempt. '
                      'This preview never releases, retries or reconciles anything.') if total else 'No unresolved holds recorded.')


def _default_routes(store, s):
    """Already configured, locally usable routes (read-only status; no model calls, keys or new bindings)."""
    from . import connections, agent_clients, provider_limits
    try:
        agents = connections.for_lead(s)['agents']
    except Exception:
        return []
    settings = provider_limits.settings(s)
    routes = []
    for key, row in agents.items():
        if not row.get('usable'):
            continue
        caps = agent_clients.CAPABILITIES.get(key)
        kinds = list(caps.kinds) if caps is not None else ['text', 'code']
        models = list(row.get('models') or [])
        if not models:
            model = row.get('model_setting') or agent_clients.DEFAULTS.get(key) or ''
            if model and model not in ('routing', 'auto'):
                models = [model]
        for model in models[:4]:
            routes.append(dict(id=f'{key}:{model}', provider=key, model=str(model), name=row.get('name', key),
                               capabilities=kinds, configured=True, eligible=True,
                               billing=(caps.billing if caps is not None else 'unknown'), simulated=False))
    return routes[:MAX_ROUTES]


def _clean_route(row):
    require(isinstance(row, dict), 'Routes must be objects')
    provider = _clean(row.get('provider'), 40)
    require(provider, 'Each route needs a provider')
    model = _clean(row.get('model'), 96)
    caps = [str(c)[:24] for c in (row.get('capabilities') or []) if isinstance(c, str)][:8] or ['text']
    estimate = row.get('estimated_usd')
    require(estimate is None or (isinstance(estimate, (int, float)) and not isinstance(estimate, bool)
                                 and 0 <= estimate <= 10000), 'estimated_usd must be a number between 0 and 10000 or unset')
    return dict(id=_clean(row.get('id'), 100, provider + (':' + model if model else '')), provider=provider,
                model=model, name=_clean(row.get('name'), 80, provider), capabilities=sorted(set(caps)),
                configured=bool(row.get('configured', True)), eligible=bool(row.get('eligible', True)),
                estimated_usd=round(float(estimate), 4) if estimate is not None else None,
                billing=_clean(row.get('billing'), 24, 'unknown'), simulated=bool(row.get('simulated', False)))


def _failure(failed, task):
    if isinstance(failed, str):
        failed = dict(message=failed)
    failed = dict(failed) if isinstance(failed, dict) else {}
    provider = _clean(failed.get('provider') or task.get('engine') or task.get('model')
                      or task.get('chosen'), 40)
    model = _clean(failed.get('model') or (task.get('chosen') if task.get('engine') == provider else ''), 96)
    message = _clean(failed.get('message') or failed.get('reason') or task.get('last_rejection')
                     or task.get('reason'), 200)
    category = failed.get('category')
    if category not in ('unavailable', 'auth', 'timeout', 'cancelled', 'limit', 'protocol', 'rejected',
                        'provider', 'unknown'):
        category = 'unknown'
    return dict(provider=provider, model=model, category=category, message=message,
                attempt=failed.get('attempt', task.get('attempt')),
                task=(str(failed.get('task') or task.get('id')) if (failed.get('task') or task.get('id')) else None),
                route=_clean(failed.get('route'), 100))


def _input(store, s, failed, task, routes):
    tid = task if isinstance(task, str) else None
    task_row = (s.get('tasks') or {}).get(tid) if tid else (task if isinstance(task, dict) else {})
    task_row = task_row if isinstance(task_row, dict) else {}
    failure = _failure(failed, task_row)
    required = _required(task_row)
    raw_routes = _default_routes(store, s) if routes is None else routes
    require(isinstance(raw_routes, (list, tuple)) and len(raw_routes) <= 64, 'routes must be a bounded list')
    cleaned = [_clean_route(r) for r in raw_routes][:MAX_ROUTES]
    failed_route = failure['route'] or (f"{failure['provider']}:{failure['model']}" if failure['provider'] and failure['model'] else '')
    alternatives = []
    for row in cleaned:
        lacks = [c for c in required if c not in row['capabilities']]
        same = bool(failed_route) and (row['id'] == failed_route or
                                       (failure['provider'] and row['provider'] == failure['provider']
                                        and failure['model'] and row['model'] == failure['model']))
        why = ''
        if not row['configured']:
            why = 'not configured'
        elif not row['eligible']:
            why = 'not eligible'
        elif same:
            why = 'the failed route'
        elif lacks:
            why = 'lacks ' + ', '.join(lacks)
        row = dict(row, eligible_for_fallback=not why, why=why or 'eligible alternative',
                   lacks=lacks)
        alternatives.append(row)
    eligible = [r for r in alternatives if r['eligible_for_fallback']]
    base = failed.get('estimated_usd') if isinstance(failed, dict) else None
    if not (isinstance(base, (int, float)) and not isinstance(base, bool) and 0 <= base <= 10000):
        base = None
    for row in alternatives:
        row['retry_estimated_usd'] = row['estimated_usd'] if row['estimated_usd'] is not None else (
            round(float(base), 4) if base is not None else None)
    preferred = eligible[0] if eligible else None
    holds = _holds(s)
    revision = digest(s.get('snapshot') or {})
    request_id = 'fbr-' + digest({'task': failure['task'], 'revision': revision,
                                  'provider': failure['provider'], 'model': failure['model'],
                                  'category': failure['category']})[:12]
    task_view = None
    if task_row:
        task_view = dict(id=task_row.get('id') or tid, path=_clean(task_row.get('path'), 120),
                         state=task_row.get('status'), provider=_clean(task_row.get('engine'), 40),
                         model=_clean(task_row.get('model') or task_row.get('chosen'), 96),
                         attempt=task_row.get('attempt'))
    payload = dict(request_id=request_id, revision=revision,
                   failure=failure, task=task_view, required_capabilities=required,
                   alternatives=alternatives, holds=holds)
    terms_digest = digest(payload)[:32]
    recorded = None
    for row in reversed(s.get('fallback_choices') or []):
        if isinstance(row, dict) and row.get('request_id') == request_id:
            recorded = dict(row)
            recorded['stale'] = row.get('terms_digest') != terms_digest
            break
    estimates = [dict(id=r['id'], provider=r['provider'], model=r['model'], usd=r['retry_estimated_usd'])
                 for r in eligible]
    unknown = [e['id'] for e in estimates if e['usd'] is None]
    return dict(kind='fallback_preview', read_only=True, request_id=request_id, revision=revision,
                failure=failure, task=task_view, required_capabilities=required,
                alternatives=alternatives, eligible=eligible, eligible_count=len(eligible),
                preferred=preferred['id'] if preferred else None, estimates=estimates,
                retry_estimate=dict(currency='USD', preferred=(preferred['retry_estimated_usd'] if preferred else None),
                                    unknown=unknown, billing_reconciled=False,
                                    note=('Estimated retry spend shown; provider billing remains unverified and is never reconciled automatically.' if not unknown
                                          else 'Some estimates are unknown (provider pricing/basis unavailable); shown as unknown, never guessed.')),
                holds=holds, recorded_choice=recorded, terms=payload, terms_digest=terms_digest,
                auto_switch=False, new_bindings=False, credential_changes=False, paid_calls=False,
                note='Manual choice only. Already configured eligible routes are shown; nothing is switched, retried or charged.')


def preview(store, s, *, failed=None, task=None, routes=None):
    """Read-only fallback preview for one failure/task. ``routes`` may be simulated fixtures in tests."""
    return dict(_input(store, s, failed, task, routes))


def save_preview(preview_result):
    """Strip the full terms payload for a compact lead/operator summary (keeps digest + options)."""
    return {k: v for k, v in preview_result.items() if k != 'terms'}


def choose(store, preview_result, route_id, *, confirm=False, note='', actor='operator', now=None):
    """Record the operator's manual route choice for the exact previewed terms.

    Requires confirm=True (explicit operator decision), rechecks the preview's terms digest and
    current snapshot/holds, and writes only an additive bounded choice record. Never changes
    providers/settings/credentials/bindings, never calls a model and never spends.
    """
    require(confirm is True, 'Explicit operator confirmation is required to record a fallback choice.')
    require(isinstance(preview_result, dict) and preview_result.get('kind') == 'fallback_preview',
            'Pass the exact preview object returned by fallback.preview')
    require(digest(preview_result.get('terms') or {})[:32] == preview_result.get('terms_digest'),
            'Preview terms changed or malformed. Preview again.')
    signed = {k: preview_result.get(k) for k in ('request_id', 'revision', 'failure', 'task',
                                                  'required_capabilities', 'alternatives', 'holds')}
    require(digest(signed)[:32] == preview_result.get('terms_digest'),
            'Preview summary was changed after it was produced. Preview again.')
    require(isinstance(route_id, str) and route_id, 'Choose an eligible route id from the preview')
    terms = preview_result['terms']
    eligible = [r for r in terms.get('alternatives', []) if isinstance(r, dict) and r.get('eligible_for_fallback')]
    require(preview_result.get('estimates') == [dict(id=r['id'], provider=r['provider'], model=r['model'],
                                                     usd=r.get('retry_estimated_usd')) for r in eligible]
            and (preview_result.get('retry_estimate') or {}).get('preferred')
            == (eligible[0].get('retry_estimated_usd') if eligible else None)
            and preview_result.get('eligible_count') == len(eligible)
            and preview_result.get('preferred') == (eligible[0]['id'] if eligible else None),
            'Preview estimates changed after it was produced. Preview again.')
    require(isinstance(terms, dict) and terms.get('request_id') == preview_result.get('request_id')
            and terms.get('revision') == preview_result.get('revision')
            and terms.get('alternatives') == preview_result.get('alternatives')
            and terms.get('holds') == preview_result.get('holds'),
            'Preview summary does not match its signed terms. Preview again.')
    s = store.read()
    # Recheck the current snapshot and unresolved holds; route facts come from the validated preview terms.
    require(digest(s.get('snapshot') or {}) == terms['revision'], 'Project snapshot changed. Preview fallback again.')
    require(_holds(s) == terms['holds'], 'Unresolved holds changed. Preview fallback again.')
    route = next((r for r in terms.get('alternatives', [])
                  if isinstance(r, dict) and r.get('id') == route_id), None)
    require(route is not None, 'Unknown route id in preview')
    require(route.get('eligible_for_fallback') and route.get('configured') and route.get('eligible'),
            'Route is not an eligible configured alternative: ' + str(route.get('why', 'ineligible'))[:120])
    require(route.get('provider') in SUPPORTED_PROVIDERS or route.get('simulated') is True,
            'Only already configured known or simulated routes can be chosen in this prototype.')
    rid = preview_result['request_id']
    at = time.time() if now is None else float(now)
    clean_note = _clean(note, 240)
    with store.edit({'fallback_choice': rid}, actor, acquire=True) as current:
        rows = [dict(r) for r in (current.get('fallback_choices') or []) if isinstance(r, dict)]
        existing = next((r for r in rows if r.get('request_id') == rid), None)
        if existing is not None:
            if existing.get('terms_digest') == preview_result['terms_digest']:
                return dict(status='already_recorded', choice=dict(existing), note='The same manual choice was already recorded; nothing changed or ran.')
            require(existing.get('terms_digest') != preview_result['terms_digest'],
                    'A manual choice already covers these terms')
            # Changed terms are a new decision: supersede the earlier record.
            rows = [r for r in rows if r.get('request_id') != rid]
        choice = dict(id='fbc-' + uid()[:8], request_id=rid, terms_digest=preview_result['terms_digest'],
                      revision=preview_result['revision'], actor=actor, at=at, note=clean_note,
                      route=dict(id=route['id'], provider=route['provider'], model=route.get('model', ''),
                                 name=route.get('name', ''), billing=route.get('billing', 'unknown'),
                                 simulated=bool(route.get('simulated'))),
                      estimated_retry_usd=route.get('retry_estimated_usd'),
                      holds={k: v for k, v in preview_result['holds'].items() if k != 'note'},
                      failure=dict(preview_result['failure']), auto_switch=False, executed=False)
        rows.append(choice)
        current['fallback_choices'] = rows[-MAX_CHOICES:]
    return dict(status='recorded', choice=choice,
                note='Manual choice recorded. Nothing was switched, bound, executed, retried or charged; '
                     'unresolved holds and provider billing remain for the operator to reconcile before any separately approved attempt.')
