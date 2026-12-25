"""Cap consumption and settlement share one per-call valuation."""
from . import agent_clients, reservations

def usage_usd(u):
    """One usage row's dollars: reported cost where known, else its dollar reservation."""
    if u.get('engine','').startswith('tool:'):
        return u['cost']    # the operator's per-call estimate for the enrolled tool
    if u.get('engine') in agent_clients.DEFAULTS:
        return 0.0
    if u.get('engine')!='opencode-go':
        # An added agent: counts when the operator gave prices (settled cost or its dollar hold).
        if u['state']=='settled':
            return u.get('cost') or 0
        if u.get('released'):
            return 0.0
        return u['usd_reserved'] if u.get('usd_reserved') is not None else 0.0
    return reservations.charged_usd(u)

def spent(s):
    """Reported cost where known, else the call's dollar reservation (CALL_BOUND for legacy rows)."""
    return round(sum(usage_usd(u) for u in s['usage'].values()),6)

def breakdown(s):
    amounts = dict(settled=0.0, tool_estimates=0.0, failed=0.0, holds=0.0)
    unknown = 0
    for u in s['usage'].values():
        engine = u.get('engine','')
        if engine in agent_clients.DEFAULTS:
            continue
        if engine.startswith('tool:'):
            bucket = 'tool_estimates'
        elif u['state'] == 'settled':
            bucket = 'settled'
        elif reservations.reported_usd(u) is not None:
            bucket = 'failed'           # paid, but the answer could not be used
        elif u.get('released'):
            continue
        else:
            bucket = 'holds'
            unknown += 1
        amounts[bucket] += usage_usd(u)
    return dict({k:round(v,6) for k,v in amounts.items()}, cap_used=spent(s), unsettled_calls=unknown)


def unpriced(s):
    """Requests that ended without anyone saying what they cost. Their estimate counts until the operator clears it."""
    from . import agent_clients
    return [k for k, u in s['usage'].items() if u['state'] in ('error', 'interrupted') and not u.get('released') and u.get('engine') not in agent_clients.DEFAULTS
            and not u.get('engine', '').startswith('tool:') and reservations.reported_usd(u) is None and usage_usd(u) > 0]


def release(store, expected):
    """Operator only: stop counting the estimates of exactly these ended requests."""
    import time
    from . import notices
    from .workspace import require
    with store.edit({'release_estimates': len(expected)}, 'operator', acquire=True) as s:
        require(expected and sorted(expected) == sorted(unpriced(s)), 'This changed. Look again')
        amount = sum(usage_usd(s['usage'][k]) for k in expected)
        for k in expected:
            s['usage'][k]['released'] = time.time()
        notices.add(s, 'settings', f'The user stopped counting ${amount:.4f} set aside for {len(expected)} ended request(s)')
    return amount
