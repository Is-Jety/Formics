"""Saving settings, also while work is running.

Every request reads the settings when it is prepared and again when its result is judged, so a change counts from the
next step on. Until 3.51.0 review rules and model choices waited for the end of a run in state['settings_waiting'];
settle() still applies what such a project left behind."""
from . import profiles, provider_limits, run_limits
from .workspace import digest, require


def busy(s):
    return bool(s['owner'] or s['build']['auto']['run']['state'] in ('starting', 'running'))


def waiting(s):
    return s.get('settings_waiting') or {}


def effective(s):
    """(profile, limits, providers) as they will be once waiting changes are applied."""
    w = waiting(s)
    providers = {c: dict(row, **w.get('providers', {}).get(c, {})) for c, row in provider_limits.settings(s).items()}
    return dict(profiles.current(s), **w.get('profile', {})), dict(run_limits.limits(s), **w.get('limits', {})), providers


def version(s):
    return digest(list(effective(s)))


def names(s):
    """Plain names of the changes that wait for the run to end."""
    from .guide import NAMES
    w = waiting(s)
    out = [NAMES.get(k, 'Your own file checks' if k == 'checks' else k) for part in ('profile', 'limits') for k in w.get(part, {})]
    return out+(['Models and their limits'] if w.get('providers') else [])


def _tell(s, text, changes):
    """Tell the lead what the operator changed, with the new values."""
    from . import notices
    values = {k: v for part in ('profile', 'limits') for k, v in changes[part].items() if k != 'checks'}
    parts = [run_limits.words(values)] if values else []
    parts += [f"{c} {k}: {'no limit' if v is None else v or 'follows routing'}" for c, row in changes['providers'].items() for k, v in row.items()]
    if parts or 'checks' in changes['profile']:
        notices.add(s, 'settings', text+(', '.join(parts) or 'your own file checks'))


def _all_changes(s, cfg, limits, providers):
    return dict(profile=_changes(cfg, profiles.current(s)), limits=_changes(limits, run_limits.limits(s)),
                providers={c: d for c, row in provider_limits.settings(s).items() if (d := _changes(providers[c], row))})


def _changes(new, old):
    return {k: v for k, v in new.items() if v != old[k]}


def save(store, cfg, limits, providers, expected, involved=None):
    """Save the whole Settings page once. It counts at once, also while work runs. involved: the level the operator picked, see stages.py."""
    limits = run_limits.check_limits(limits)
    provider_limits.check(providers)
    with store.edit({'settings': digest([cfg, limits, providers])}, 'operator', acquire=True) as s:
        require(s.get('build', {}).get('auto'), 'Choose an autonomous project')
        require(not s.get('recovery_review'), 'Review recovery first')
        require(version(s) == expected, 'Settings changed. Reload before saving.')
        profiles.check_change(s, cfg)
        s.pop('settings_waiting', None)
        s.pop('settings_problem', None)
        changes = _all_changes(s, cfg, limits, providers)
        _tell(s, 'Settings changed: ', changes)
        profiles.apply(s, cfg, limits)
        s['provider_limits'] = providers
        if involved:
            from . import notices, stages
            require(involved in stages.LEVELS, 'Unknown choice')
            s['involved'] = involved
            notices.add(s, 'settings', 'The user chose how involved they want to be. '+': '.join(stages.LEVELS[involved][:2]))


def settle(s):
    """Apply waiting changes to an idle project, inside the caller's transaction. Never raises, so it can
    not stop a run from ending. Changes that no longer fit are dropped and reported in Settings."""
    if not waiting(s) or busy(s):
        return False
    from . import notices
    listed = ', '.join(names(s))
    cfg, limits, providers = effective(s)
    changes = {k: waiting(s).get(k, {}) for k in ('profile', 'limits', 'providers')}
    del s['settings_waiting']
    try:
        provider_limits.check(providers)
        profiles.check_change(s, cfg)
        profiles.apply(s, cfg, run_limits.check_limits(limits))
        s['provider_limits'] = providers
        _tell(s, 'Saved settings applied after the run: ', changes)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        s['settings_problem'] = f'Not applied after the run: {listed}. {str(exc)[:160]}'
        notices.add(s, 'settings', s['settings_problem'])
    return True
