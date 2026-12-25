"""Worker model choice inside one provider. Operator pins win. Never switches provider.

Settings model values per provider:
- a model name: an operator pin, used as is;
- 'auto': automatic selection among this provider's catalog models with availability evidence;
- '' (OpenCode Go only): the project routing profile (Lead choice, Economy, Reliability).

Automatic selection filters by availability evidence, capability, failures on this file, context,
provider limits and, for Go, the cost tier of the lead's assignment choice (no silent upgrade). It ranks by
cost tier divided by the observed success rate in this project, then by tier, the lead's choice and name.
When nothing qualifies it raises with every candidate's reason. Cached discovery lists are suggestions
only and are never treated as evidence.
"""
from pathlib import PurePosixPath
from . import reservations as R
from .workspace import require

AUTO = 'auto'
GO = R.GO
# Authorized one-word probes returned OK for these. The Codex CLI rejected gpt-6-luna.
PROBED = {'codex': {'gpt-5.6-luna'}, 'claude': {'haiku'}}
REJECTED = {'codex': {'gpt-6-luna'}}
CODE_SUFFIXES = {'.py', '.rs', '.js', '.cjs', '.mjs', '.ts', '.tsx', '.jsx', '.c', '.h', '.cpp', '.hpp', '.cc',
                 '.java', '.go', '.cs', '.html', '.htm', '.css', '.toml', '.json', '.sh', '.lua', '.gd', '.kt', '.swift'}


def setting(s, client):
    from .provider_limits import settings
    return settings(s)[client]['model']


def needs(t):
    suffix = PurePosixPath(str(t.get('path', ''))).suffix.lower()
    return {'text', 'code'} if suffix in CODE_SUFFIXES else {'text'}


def available(s, client):
    if client == GO:
        return set(R.CATALOG[GO])
    seen = {u['model'] for u in s.get('usage', {}).values() if u.get('engine') == client and u['state'] == 'settled'}
    return (PROBED.get(client, set()) | seen)-REJECTED.get(client, set())


def outcomes(s, client):
    if client == GO:
        from ._integration import reliability
        from .free_provider import GO_PROFILE
        return {m: dict(verified=r['verified'], failed=r['failed']) for m, r in reliability(s, GO_PROFILE).items()}
    out = {}
    for u in s.get('usage', {}).values():
        if u.get('engine') != client or not u.get('invocations'):
            continue
        row = out.setdefault(u['model'], dict(verified=0, failed=0))
        row['verified'] += int(bool(u.get('verified')))
        row['failed'] += int(u['state'] == 'error' or bool(u.get('checks_failed')))
    return out


def route(s, t):
    """The project routing profile for Go (the behaviour before automatic selection)."""
    from . import profiles
    from ._integration import reliability
    from .free_provider import GO_MODELS, GO_MODEL, GO_PROFILE
    name = profiles.current(s)['routing']
    if not t['chosen']:
        t = dict(t, chosen=GO_MODEL)            # a file that was there before Formics: no model was ever chosen for it
    if t['attempt'] == 0:
        if name == 'Lead choice':
            return t['chosen'], name
        if name == 'Economy' and not t['children']:
            return 'glm-5.3-flash', name
        if name == 'Economy':
            return t['chosen'], name
    stats = reliability(s, GO_PROFILE)
    options = [m for m in GO_MODELS if m not in t['failed_models']] or list(GO_MODELS)
    return max(options, key=lambda m: ((1+stats.get(m, {}).get('verified', 0)) /
                                       (2+stats.get(m, {}).get('verified', 0)+stats.get(m, {}).get('failed', 0)),
                                       m == t['chosen'] if name == 'Reliability' else m == GO_MODEL)), name


def automatic(s, t, client, prompt=None, system=''):
    from .provider_limits import blocked
    pool = R.CATALOG.get(client, {})
    require(pool, 'No catalog for '+client+'. Pin a model in Settings.')
    evidence, stats, want = available(s, client), outcomes(s, client), needs(t)
    lead = t.get('lead_model', t.get('chosen'))
    ceiling = pool[lead]['cost'] if client == GO and lead in pool else None
    rows = []
    for model, info in sorted(pool.items()):
        st = stats.get(model, dict(verified=0, failed=0))
        success = (1+st['verified'])/(2+st['verified']+st['failed'])
        row = dict(model=model, cost=info['cost'], success=round(success, 3), score=round(info['cost']/success, 4),
                   eligible=False, why='', estimate=None)
        if model not in evidence:
            row['why'] = 'no availability evidence'
        elif want-info['caps']:
            row['why'] = 'lacks '+', '.join(sorted(want-info['caps']))
        elif model in t.get('failed_models', []):
            row['why'] = 'failed on this file'
        elif ceiling is not None and info['cost'] > ceiling:
            row['why'] = f'above the lead choice tier {ceiling}'
        elif prompt is not None:
            try:
                row['estimate'] = R.estimate(s, client, model, prompt, system, t.get('output', R.OUT_TOKENS))
            except ValueError:
                row['why'] = 'context too small'
            else:
                row['why'] = blocked(s, client, R.need(row['estimate']))
        row['eligible'] = not row['why']
        if row['eligible']:
            row['why'] = f"tier {info['cost']}, {st['verified']} verified / {st['failed']} failed here"
        rows.append(row)
    ok = [r for r in rows if r['eligible']]
    if not ok:
        raise ValueError('No eligible '+client+' model: '+'; '.join(r['model']+' '+r['why'] for r in rows))
    best = min(ok, key=lambda r: (r['score'], r['cost'], r['model'] != lead, r['model']))
    skipped = [r['model']+' ('+r['why']+')' for r in rows if not r['eligible']]
    reason = (f"Automatic: {best['model']} has the lowest cost tier per expected success among {len(ok)} eligible"
              + ('. Skipped '+', '.join(skipped) if skipped else ''))
    return best['model'], reason[:400], best['estimate'], [{k: r[k] for k in ('model', 'eligible', 'why')} for r in rows]


def choose(s, t, client, prompt=None, system=''):
    """dict(model, reason, estimate, candidates). Estimate is None without a prompt."""
    value = setting(s, client)
    if value == AUTO:
        model, reason, est, candidates = automatic(s, t, client, prompt, system)
    else:
        if client == GO and not value:
            model, name = route(s, t)
            reason = 'Routing: '+name
        else:
            model, reason = value, 'Operator pin'
        candidates = [dict(model=model, eligible=True, why=reason)]
        est = None
    if prompt is not None and est is None:
        est = R.estimate(s, client, model, prompt, system, t.get('output', R.OUT_TOKENS))
    return dict(model=model, reason=reason, estimate=est, candidates=candidates)


# ---------------------------------------------------------------- read-only suggestions


def _subject(s, client, task=None):
    """Task-like mapping for read-only analysis. Never changes the task or settings."""
    from .free_provider import GO_MODEL
    from . import agent_clients
    default = GO_MODEL if client == GO else (agent_clients.DEFAULTS.get(client) or '')
    t = task if isinstance(task, dict) else (s.get('tasks', {}).get(task) if isinstance(task, str) else {}) or {}
    chosen = t.get('chosen') or default
    return dict(path=str(t.get('path') or ''), chosen=chosen, lead_model=t.get('lead_model') or chosen,
                attempt=t.get('attempt', 0), children=list(t.get('children') or []),
                failed_models=list(t.get('failed_models') or []), output=t.get('output') or R.OUT_TOKENS,
                review=bool(t.get('review')), human_only=bool(t.get('human_only')),
                review_rounds=t.get('review_rounds', 0), replace=t.get('replace'),
                goal=str(t.get('goal') or t.get('brief') or ''))


def suggestions(s, client=GO, *, task=None):
    """Read-only model suggestions and rationale from capability, approved route and measured outcomes.

    Lists every catalog candidate with cost tier, capabilities, measured outcomes in this project,
    eligibility and why; selected is what the current setting routes to. suggestion is advisory and
    requires an operator decision when it differs. Never changes a setting or calls a provider;
    routing never grants review or role authority."""
    cfg = setting(s, client)
    pool = R.CATALOG.get(client, {})
    t = _subject(s, client, task)
    evidence, stats, want = available(s, client), outcomes(s, client), needs(t)
    lead = t.get('lead_model', t.get('chosen'))
    ceiling = pool[lead]['cost'] if client == GO and lead in pool else None
    routing = None
    if client == GO:
        try:
            from . import profiles
            routing = profiles.current(s)['routing']
        except Exception:
            routing = None
    rows = []
    for model, info in sorted(pool.items()):
        st = stats.get(model, dict(verified=0, failed=0))
        success = (1 + st['verified']) / (2 + st['verified'] + st['failed'])
        row = dict(model=model, cost_tier=info['cost'], capability=sorted(info['caps']), covers=want <= info['caps'],
                   evidence='observed' if model in evidence else 'none',
                   outcomes=dict(verified=st['verified'], failed=st['failed'], success=round(success, 3)),
                   score=round(info['cost'] / success, 4), eligible=False, selected=False, why='')
        if model not in evidence:
            row['why'] = 'no availability evidence'
        elif not (want <= info['caps']):
            row['why'] = 'lacks ' + ', '.join(sorted(want - info['caps']))
        elif model in t['failed_models']:
            row['why'] = 'failed on this file'
        elif ceiling is not None and info['cost'] > ceiling:
            row['why'] = f'above the lead choice tier {ceiling}'
        else:
            row['eligible'] = True
            row['why'] = f"tier {info['cost']}, {st['verified']} verified / {st['failed']} failed here"
        rows.append(row)
    selected, rationale = None, ''
    try:
        if cfg == AUTO:
            choice = choose(s, t, client, None)
            selected, rationale = choice['model'], choice['reason']
        elif client == GO and not cfg:
            selected, name = route(s, t)
            rationale = 'Routing profile: ' + name
        else:
            selected, rationale = cfg, ('Operator pin' if cfg else 'No model pinned')
    except ValueError as exc:
        rationale = str(exc)[:240]
    for row in rows:
        row['selected'] = row['model'] == selected
    ok = [r for r in rows if r['eligible']]
    if ok:
        best = min(ok, key=lambda r: (r['score'], r['cost_tier'], r['model']))
        if best['model'] != selected:
            suggestion = dict(model=best['model'], why=('Lowest cost tier per expected success among eligible candidates; '
                            + best['why'])[:240], requires_operator_decision=True,
                            change='Operator adjusts model routing or pin in Settings; suggestions never switch a model automatically.')
        else:
            suggestion = dict(model=selected, why='The current route already selects the best eligible candidate.',
                              requires_operator_decision=False, change=None)
    else:
        suggestion = dict(model=None, why=('No eligible model: ' + '; '.join(
            r['model'] + ' ' + r['why'] for r in rows))[:240], requires_operator_decision=True,
            change='Operator reviews route, limits or provider availability.')
    return dict(client=client, setting=cfg or 'auto', routing=(('profile: ' + str(routing)) if routing else None),
                selected=selected, needs=sorted(want), failed_on_file=t['failed_models'], rows=rows,
                suggestion=suggestion, rationale=rationale[:300],
                authority=dict(grants_review_or_role_authority=False,
                               note='Routing and model choice never grant review, approval or lead authority.'))


def escalation_preview(s, client=GO, *, task=None, to_model=None, prompt=None, system=''):
    """Opt-in preview of moving one task to a costlier model within the same client.

    Advisory only: nothing is applied, no model is called and no binding changes. Cost is a
    reservation estimate (when a prompt is given) and actual billing remains unknown until
    reconciled; same-provider escalation adds cost only, a different provider or account needs
    a separate operator-approved binding. Routing stays distinct from review/role authority."""
    pool = R.CATALOG.get(client, {})
    if not pool:
        raise ValueError('No catalog for ' + str(client) + '. Pin a model in Settings.')
    t = _subject(s, client, task)
    current = suggestions(s, client, task=task)
    selected = current['selected']
    stats = outcomes(s, client)
    want = needs(t)
    if to_model is not None:
        if to_model not in pool:
            raise ValueError('Unknown model for ' + client + ': ' + str(to_model)[:80])
        target = to_model
        reason = 'Operator-requested preview'
    else:
        higher = [m for m in pool if m != selected and m not in t['failed_models']
                  and (selected in pool and pool[m]['cost'] > pool[selected]['cost'])]
        target = min(higher, key=lambda m: (pool[m]['cost'], m)) if higher else None
        reason = ('Selected model failed on this file; preview the lowest higher tier' if selected in t['failed_models']
                  else 'Preview the lowest higher cost tier')
    base = dict(client=client, from_model=selected, automatic=False, applied=False, requires_operator_confirmation=True,
                authority=dict(grants_review_or_role_authority=False,
                               note='Model routing is distinct from review, approval and lead authority.'))
    if target is None:
        return dict(base, available=False, to_model=None,
                    reason='No higher-tier model is suggested in this provider catalog. A different provider or '
                           'account requires a separate operator-approved binding.',
                    new_binding_required=True, cost=None, outcomes=None)
    st_from = stats.get(selected, dict(verified=0, failed=0))
    st_to = stats.get(target, dict(verified=0, failed=0))
    cost = dict(estimated_usd_from=None, estimated_usd_to=None, delta_usd=None,
                basis='No prompt supplied; an estimate needs the actual prompt.')
    if prompt is not None:
        try:
            est_from = R.estimate(s, client, selected, prompt, system, t.get('output', R.OUT_TOKENS))
            est_to = R.estimate(s, client, target, prompt, system, t.get('output', R.OUT_TOKENS))
            cost = dict(estimated_usd_from=est_from['usd'], estimated_usd_to=est_to['usd'],
                        delta_usd=round((est_to['usd'] or 0) - (est_from['usd'] or 0), 6),
                        basis='Reservation estimate from prompt/system tokens and bounded output; actual provider billing may differ.')
        except ValueError as exc:
            cost = dict(estimated_usd_from=None, estimated_usd_to=None, delta_usd=None,
                        basis='Estimate unavailable: ' + str(exc)[:160])
    info = pool[target]
    rationale = (f"{target} is cost tier {info['cost']} (current {selected} is tier {pool[selected]['cost'] if selected in pool else '?'}); "
                 f"{st_to['verified']} verified / {st_to['failed']} failed in this project; "
                 f"capability {'covers ' + ', '.join(sorted(want)) if want <= info['caps'] else 'lacks ' + ', '.join(sorted(want - info['caps']))}. "
                 + reason + '.')
    return dict(base, available=True, to_model=target, reason=reason, new_binding_required=False,
                binding=dict(provider=client, note='Same approved client/account; only the model route changes.'),
                cost=cost, outcomes=dict(**{'from': dict(verified=st_from['verified'], failed=st_from['failed'])},
                                         **{'to': dict(verified=st_to['verified'], failed=st_to['failed'])}),
                change=('Operator opts in by changing the provider model setting (pin or auto) for future calls in '
                        'Settings; the lead cannot apply routing changes and nothing changes automatically.'),
                rationale=rationale[:400])


def summary(s, clients=None):
    """Bounded read-only suggestions for status/lead tools; per-client errors are isolated."""
    out = {}
    for c in (clients or (GO, 'codex', 'claude')):
        try:
            r = suggestions(s, c)
            out[c] = dict(selected=r['selected'], setting=r['setting'], needs=r['needs'],
                          suggestion=r['suggestion'], rationale=r['rationale'])
        except Exception as exc:
            out[c] = dict(selected=None, error=type(exc).__name__)
    return out
