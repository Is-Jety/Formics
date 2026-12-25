"""What a lead gets back from the big tools: the parts that matter now, without empty or repeated ones.

auto.status() stays complete for the Monitor, records and tests. Only the reply to the lead is trimmed, in
bridge.respond. hads_status {"detail": true} gives everything."""
# Records and reference material. Useful to look up, not to read on every call.
DETAIL = ('evidence', 'resume_receipts', 'receipts', 'followups', 'reservations', 'context_efficiency', 'outcomes', 'subscription_defaults',
          'subscription_calls', 'hierarchy', 'mode', 'compiler', 'godot_smoke', 'playback', 'verification', 'capabilities')
FILE_DEFAULTS = dict(depth=1, parent=None, role='worker', children=[], depends_on=[], reason='', attempts=0)
AFTER_RUN = ('project', 'run', 'steps', 'working', 'tracks', 'counts', 'total_files', 'cost_usd', 'preflight', 'escalations', 'pending_reviews', 'waiting_for_user', 'recent_failures',
             'user_decisions', 'retrying', 'note')


def _empty(v):
    return v is None or v == '' or isinstance(v, (list, dict)) and not v


def _tidy(v):
    """Drop empty values inside dictionaries, at any depth. Zero and false stay: they say something."""
    if isinstance(v, dict):
        return {k: x for k, y in v.items() if not _empty(x := _tidy(y))}
    return [_tidy(x) for x in v] if isinstance(v, list) else v


def slim(name, args, data):
    """The reply for one tool call. Anything that is not a full status passes unchanged."""
    if not (isinstance(data, dict) and 'files' in data and 'limits' in data) or name == 'hads_status' and (args or {}).get('detail'):
        return data
    if name in ('hads_plan', 'hads_run', 'hads_stop', 'hads_handoff'):
        steps = data.get('steps') or {}
        short = dict(now=[x['step'] for x in steps.get('now', [])], waiting_for_user=steps.get('waiting_for_user'))      # hads_stage {} has the rest
        out = _tidy({k: short if k == 'steps' else data[k] for k in AFTER_RUN if k in data})
        if name == 'hads_plan':
            out.update(saved=True, files=[dict(id=f['id'], path=f['path'], state=f['state']) for f in data['files']],
                       note='Plan saved. Nothing runs yet. Try one file first: hads_run with task and preview=true. hads_status has the rest.')
        return out
    out = {k: v for k, v in data.items() if k not in DETAIL}
    # Shown while they matter: a compiler or game check in progress, and tools that wait or are ready to use.
    out.update({k: data[k] for k in ('compiler', 'godot_smoke', 'playback', 'verification') if data.get(k)})
    tools = data.get('capabilities') or {}
    if tools.get('enrolled') or tools.get('requests'):
        out['capabilities'] = tools
    if (data.get('hierarchy') or {}).get('managers'):
        out['hierarchy'] = data['hierarchy']
    mine = {r['task'] for r in data.get('pending_reviews') or [] if r.get('task')}
    out['files'] = [{k: 'in_review' if k == 'state' and v == 'blocked' and f['id'] in mine else v for k, v in f.items() if k not in FILE_DEFAULTS or v != FILE_DEFAULTS[k]} for f in data['files']]
    held = (data.get('cost_usd') or {}).get('holds')
    if held:
        out['spent_note'] = f'{held:.3f} of this is only set aside for requests that are running now' + (
            '.' if data.get('agents') else ' or ended without saying what they cost. Nothing runs now, so it is the second. The user can stop counting it in Monitor > Work.')
    out['review_history'] = [dict(r, note=str(r.get('note', ''))[:160]) for r in (data.get('review_history') or [])[-4:]]
    for key in ('provider_limits', 'provider_usage'):
        used = {c for c, row in (data.get('provider_usage') or {}).items() if row.get('requests')} | {'opencode-go'}
        out[key] = {c: v for c, v in (data.get(key) or {}).items() if c in used}
    if data.get('handoff'):
        out['handoff'] = dict(summary=data['handoff']['summary'][:300], updated=data['handoff'].get('updated'))
    out = _tidy(out)
    out['left_out'] = 'Empty parts, and records such as evidence, receipts and reservations. hads_status {"detail": true} shows all.'
    return out
