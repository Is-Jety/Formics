"""Highest Formics version that has written a project, and one-time upgrade notices. 3.23.0.

Store.edit calls record(s) after the edit body, inside the same transaction, so the version is kept
on the first write by a new release (a run, a lead call or an operator decision). This adds two
optional ledger fields; it is not a migration and no existing field changes. A newer recorded
version is never lowered by older code. Notices go to the lead through s['user_decisions'] once per
project (keys kept in s['upgrade_notices'])."""


def parse(version):
    try:
        return tuple(int(x) for x in str(version).split('.')[:3])
    except ValueError:
        return (0, 0, 0)


def _helpers_with_tools(s):
    tools = (s.get('capabilities') or {}).get('enrolled') or {}
    return bool(tools) and any(t.get('role') == 'helper' for t in (s.get('tasks') or {}).values())


NOTICES = [
    ((3, 22, 0), 'helper-grants', _helpers_with_tools,
     'Formics 3.22 change: helper assignments (split helpers and planned children) now use worker grants. '
     'They see enrolled software and can be offered enrolled media tools. Department tool lists still '
     'narrow this. Tell the user if this affects their plan.'),
]


def record(s):
    from . import VERSION, notices
    seen = s.get('formics_version')
    if seen == VERSION:
        return
    before, now = parse(seen) if seen else (0, 0, 0), parse(VERSION)
    if before > now:
        return                        # written by a newer Formics: leave its record alone
    done = s.setdefault('upgrade_notices', [])
    for version, key, applies, text in NOTICES:
        if before < version <= now and key not in done and applies(s):
            notices.add(s, 'upgrade', text)
            done.append(key)
    if not done:
        s.pop('upgrade_notices')
    s['formics_version'] = VERSION
