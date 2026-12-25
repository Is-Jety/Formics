"""Unified read-only tool request view: discovery -> enrollment -> use. Additive; no side effects.

One bounded operator view across the local catalog (discovered, not enrolled), enrolled capabilities,
worker/lead capability requests, approved media jobs, staged review items, calls and reconciliation
states. For each tool it keeps the exact version or commit, allowlisted operations, scope (roles and
linked tasks), destination paths, cost, data policy/restrictions and whether an approved operation
returned usable output. It starts nothing, enrolls nothing, approves nothing and retries nothing.
"""
import time

from . import assets, capabilities, media_requests
from .workspace import digest, require


def _items_for(s):
    out = {}
    for item in ((s.get('assets') or {}).get('items') or {}).values():
        out.setdefault(item.get('job'), []).append(item)
    return out


def _calls(s, jid):
    out = []
    for cid, u in (s.get('usage') or {}).items():
        if u.get('asset') != jid:
            continue
        out.append(dict(call=str(u.get('call') or cid)[:8], state=u.get('state'), attempt=u.get('attempt'),
                        phase=(u.get('phase') or '')[:80], failure=u.get('failure'), cost=u.get('cost'),
                        late=bool(u.get('late'))))
    return out[-4:]


def _job_outcome(j, items, calls):
    """Whether an approved call returned output and whether that output is usable (operator-approved)."""
    late = [x for x in (j.get('late') or []) if x.get('hash')]
    unstaged = [x for x in late if not x.get('staged')]
    pending = any(i.get('decision') == 'pending' for i in items)
    approved = any(i.get('decision') == 'approved' for i in items)
    declined = any(i.get('decision') == 'declined' for i in items)
    st = j.get('status')
    if st == 'done' and approved:
        return dict(outcome='usable', usable=True, returned=True,
                    label='Approved call returned a usable output; the operator approved it and it was installed')
    if pending or st == 'review':
        return dict(outcome='awaiting_review', usable=False, returned=True,
                    label='Returned output is staged for operator review; not usable until approved')
    if declined:
        return dict(outcome='declined', usable=False, returned=True,
                    label='Output was returned but declined in operator review')
    if unstaged:
        return dict(outcome='unconfirmed', usable=False, returned=True,
                    label='Late result stored after interruption but not staged; the operator decides in Media requests')
    if st == 'interrupted':
        return dict(outcome='unconfirmed', usable=False, returned=False,
                    label='Interrupted: the call may have run and charged. Reconcile in Media requests')
    if st == 'failed':
        return dict(outcome='failed', usable=False, returned=False,
                    label='The call failed or returned an unusable file; nothing usable was returned')
    if st == 'running':
        return dict(outcome='running', usable=False, returned=False, label='Call in flight; no output recorded yet')
    if st == 'ready':
        return dict(outcome='queued', usable=False, returned=False,
                    label='Approved and waiting for the runner; no call is recorded yet')
    if st == 'done' and not approved:
        return dict(outcome='unconfirmed', usable=False, returned=False,
                    label='Recorded as done without an approved review item; inspect Media evidence')
    if st == 'declined':
        return dict(outcome='declined', usable=False, returned=False, label='Declined')
    return dict(outcome='not_used', usable=False, returned=False,
                label='Not used: ' + str(st or 'no call') + '; no usable output returned')


def _request_label(r, job_out, media_row):
    status = r.get('status')
    if media_row and media_row.get('state') in ('proposed', 'open', 'queued', 'stranded', 'stale', 'uncertain', 'late', 'failed'):
        state = media_row['state']
        text = {'proposed': 'Department manager proposed arguments; waiting for operator approval in Media requests',
                'open': 'Open · waiting for the lead or a department manager',
                'queued': 'Approved and waiting for the runner; no output yet',
                'stranded': 'Refused at dispatch; it will not run as is. The operator can withdraw it',
                'stale': 'Stale · the assignment no longer waits on this; close or withdraw it',
                'uncertain': 'Interrupted: the call may have run and charged. Reconcile in Media requests',
                'late': 'A late result is stored but not staged; the operator decides in Media requests',
                'failed': 'The call failed or returned an unusable file'}[state]
        return dict(outcome=state, usable=False, returned=bool(media_row.get('items') or media_row.get('late')), label=text)
    if job_out:
        return job_out
    text = {'open': 'Open · waiting for the lead or a department manager',
            'escalated': 'Escalated · waiting for the operator in Monitor > Tools',
            'enrolled': 'Enrolled · enrollment alone grants no execution',
            'answered': 'Answered · no tool call recorded',
            'declined': 'Declined', 'closed': 'Closed without a call', 'superseded': 'Superseded without a call'}.get(
                status, str(status or 'unknown'))
    return dict(outcome=str(status), usable=False, returned=False, label=text)


def _restrictions(e):
    out = ['operator enrollment is per project; only the operator enrolls',
           'per-call approval before any call' if e.get('approval', 'per-call') == 'per-call' else str(e.get('approval')),
           'operations allowlisted: ' + (', '.join(e.get('operations') or []) or 'none'),
           'data policy: ' + str(e.get('data_policy') or 'unspecified')]
    if e.get('kind') == 'repo':
        out.append('read-only repository reference (hads_repo_read); no execution, build or install')
    elif e.get('kind') == 'mcp-stdio':
        out.append('local stdio tool server; schema read is manual; no automatic installation')
    elif e.get('kind') == 'fake-media':
        out.append('built-in synthetic fixture capability; deterministic PNG in-process; no external process, network, install or outbound data')
    elif e.get('kind') == 'fake-verification':
        out.append('built-in synthetic verification-report fixture only (.vjson, verification-report type); deterministic labelled JSON in-process; not real test, compile or execution; no external process, network, install or outbound data')
    source = e.get('source') or {}
    if source.get('commit'):
        out.append('source commit ' + str(source['commit'])[:40] + (' from ' + str(source['origin']) if source.get('origin') else ''))
    if e.get('sha256'):
        out.append('pinned file hash ' + str(e['sha256'])[:12] + '; a changed file suspends use')
    if e.get('args'):
        out.append(str(len(e['args'])) + ' fixed server argument(s)')
    return out


def summary(store, s, limit=24):
    """Bounded read-only view. store is optional (only used to list discovered, unenrolled local tools)."""
    now = time.time()
    require(type(limit) is int and 1 <= limit <= 60, 'limit must be 1-60')
    caps = capabilities.view(s)
    enrolled, requests, jobs = caps.get('enrolled', {}), caps.get('requests', {}), assets.view(s)['jobs']
    health = capabilities.health(s)
    items = _items_for(s)
    try:
        reconcile = {(r.get('request'), r.get('job')): r for r in media_requests.rows(s)}
    except (ValueError, KeyError, TypeError):
        reconcile = {}
    by_job = {k[1]: v for k, v in reconcile.items() if k[1] is not None}
    by_request = {k[0]: v for k, v in reconcile.items() if k[0] is not None}

    # Uses: every media job, newest first (bounded).
    ordered_jobs = sorted(jobs.values(), key=lambda j: j.get('created') or 0, reverse=True)
    uses = []
    for j in ordered_jobs[:limit]:
        jid = j['id']
        mine = items.get(jid, [])
        calls = _calls(s, jid)
        out = _job_outcome(j, mine, calls)
        target = j.get('target') or {}
        rec = by_job.get(jid)
        uses.append(dict(
            id=jid, capability=j.get('capability'), operation=j.get('operation'),
            destination=(target.get('path') or ('section ' + str(target.get('section'))) if target else '—'),
            assignment=j.get('assignment'), request=(j.get('request') or '')[:8] or None,
            status=j.get('status'), reason=(j.get('reason') or '')[:160], created=j.get('created'),
            cost=j.get('estimated_cost'), data_policy=j.get('data_policy'), proposer=j.get('proposer', 'lead'),
            replaced_by=j.get('replaced_by'), replaces=j.get('replaces'), reconciliation=bool(j.get('reconciliation')),
            calls=calls, items=[dict(id=i['id'][:8], decision=i.get('decision'), type=i.get('type'), bytes=i.get('bytes')) for i in mine],
            late=len(j.get('late') or []), calls_made=len(calls),
            reconcile=dict(state=rec['state'], actions=list(rec['actions']), late=list(rec.get('late') or [])) if rec else None,
            **out))

    # Requests: capability requests and their latest job outcome.
    ordered_requests = sorted(requests.values(), key=lambda r: r.get('created') or 0, reverse=True)
    request_rows = []
    for r in ordered_requests[:limit]:
        rid = r['id']
        mine = sorted((j for j in jobs.values() if j.get('request') == rid), key=lambda j: j.get('created') or 0)
        j = jobs.get(r.get('job')) or (mine[-1] if mine else None)
        out = _job_outcome(j, items.get(j['id'], []), _calls(s, j['id'])) if j else None
        rec = by_request.get(rid) or (by_job.get(j['id']) if j else None)
        merged = dict(rec, items=[i for i in (rec or {}).get('items', [])]) if rec else None
        label = _request_label(r, out, merged)
        media = r.get('media') or {}
        request_rows.append(dict(
            id=rid[:8], name=r.get('name'), kind=r.get('kind'), role=r.get('role', 'worker'),
            status=r.get('status'), tasks=list(r.get('tasks') or []), why=(r.get('why') or '')[:200],
            note=(r.get('note') or r.get('operator_note') or '')[:200], lead_note=(r.get('lead_note') or '')[:160],
            source=(r.get('source') or '')[:160], alternatives=(r.get('alternatives') or '')[:160],
            blocking=bool(r.get('blocking', False)), created=r.get('created'), ended=r.get('ended'),
            destination=media.get('path'), operation=media.get('operation'), job=r.get('job'), job_status=j and j.get('status'),
            proposed_by=((r.get('proposal') or {}).get('by') or r.get('proposed_by')), approved_by=r.get('approved_by'),
            acquisition=len(r.get('acquisition_proposals') or []),
            proposal_scope=r.get('proposal_scope'), manager_note=(r.get('manager_note') or '')[:160],
            proposed_at=((r.get('acquisition_proposals') or [{}])[-1].get('at') if r.get('acquisition_proposals') else None),
            media_state=merged and merged.get('state'), actions=list((merged or {}).get('actions') or []),
            **label))

    # Tools: enrolled capabilities, plus discovered-only catalog entries and unenrolled requests.
    tools, seen_ids = [], set()
    jobs_for = lambda cid, name: [j for j in jobs.values() if j.get('capability') in (cid, name)]
    reqs_for = lambda cid, name: [r for r in ordered_requests if r.get('name') in (cid, name)]
    for cid, e in sorted(enrolled.items(), key=lambda kv: str(kv[1].get('name', '')).casefold()):
        seen_ids.add(cid)
        mine_jobs = jobs_for(cid, e.get('name'))
        mine_reqs = reqs_for(cid, e.get('name'))
        outs = [_job_outcome(j, items.get(j['id'], []), _calls(s, j['id'])) for j in mine_jobs]
        destinations = sorted({((j.get('target') or {}).get('path') or ('section ' + str((j.get('target') or {}).get('section'))))
                               for j in mine_jobs if j.get('target')})
        destinations += sorted({r['media']['path'] for r in mine_reqs if r.get('media') and r['media'].get('path')})
        scope_tasks = sorted({str(t) for r in mine_reqs for t in (r.get('tasks') or [])} |
                             {str(j.get('assignment')) for j in mine_jobs if j.get('assignment')})
        source = e.get('source') or {}
        tools.append(dict(
            name=e.get('name'), id=cid, kind=e.get('kind'), family=e.get('family'), state=health.get(cid, 'missing'),
            discovered=False, version=e.get('version', ''), commit=source.get('commit'), origin=source.get('origin'),
            license=source.get('license'), pinned=(e.get('sha256') or '')[:12] or None, enrolled_at=e.get('enrolled'),
            enrolled_by=e.get('approved_by', 'operator'), operations=list(e.get('operations') or []),
            roles=list(e.get('roles') or []), approval=e.get('approval', 'per-call'),
            data_policy=e.get('data_policy', 'local'), cost=e.get('cost', e.get('estimated_cost')),
            restrictions=_restrictions(e), notes=(e.get('notes') or '')[:160], schemas=sorted((e.get('schemas') or {}).keys()),
            destinations=sorted(set(destinations)), tasks=scope_tasks,
            uses=len(mine_jobs), requests=len(mine_reqs), calls=sum(len(_calls(s, j['id'])) for j in mine_jobs),
            returned=sum(1 for o in outs if o['returned']), usable=sum(1 for o in outs if o['usable']),
            returned_usable=any(o['usable'] for o in outs),
            outcomes={k: sum(1 for o in outs if o['outcome'] == k) for k in sorted({o['outcome'] for o in outs})}))

    discovered, discovered_total = [], 0
    if store is not None:
        try:
            catalog = capabilities.local_catalog(store)
        except (OSError, ValueError, TypeError, KeyError):
            catalog = []
        names = {str(e.get('name')) for e in enrolled.values()} | {r.get('name') for r in requests.values()}
        for e in catalog:
            if e.get('id') in enrolled or e.get('name') in names:
                continue
            discovered_total += 1
            if len(discovered) >= 12:
                continue
            source = e.get('source') or {}
            discovered.append(dict(
                name=e.get('name'), id=e.get('id'), kind=e.get('kind'), family=e.get('family'), state='not enrolled',
                discovered=True, version=e.get('version', ''), commit=source.get('commit'), origin=source.get('origin'),
                license=source.get('license'), pinned=(e.get('sha256') or '')[:12] or None, operations=list(e.get('operations') or []),
                roles=[], approval='not enrolled', data_policy=e.get('data_policy', 'local'), cost=None,
                restrictions=['discovered in the local catalog only; not enrolled for this project; no execution or call possible'],
                notes='', schemas=[], destinations=[], tasks=[], uses=0, requests=0, calls=0, returned=0, usable=0,
                returned_usable=False, outcomes={}))
    tools += discovered
    unknown = [dict(id=r['id'][:8], name=r.get('name'), kind=r.get('kind'), status=r.get('status'),
                    why=(r.get('why') or '')[:160], tasks=list(r.get('tasks') or []))
               for r in ordered_requests[:limit] if r.get('name') not in enrolled and r.get('name') not in seen_ids
               and not any(t['name'] == r.get('name') for t in tools)]
    counts = {}
    for o in uses:
        counts[o['outcome']] = counts.get(o['outcome'], 0) + 1
    out=dict(
        revision=digest(s['snapshot']), generated=now, tools=tools, requests=request_rows, uses=uses,
        unknown_tools=unknown[:12],
        totals=dict(tools=len([t for t in tools if not t['discovered']]), discovered=discovered_total,
                    requests=len(ordered_requests), open_requests=sum(r.get('status') in ('open', 'escalated') for r in ordered_requests),
                    uses=len(ordered_jobs), outcomes=counts,
                    returned_usable=sum(1 for o in uses if o['usable']),
                    tools_returning_usable=sum(1 for t in tools if t.get('returned_usable'))),
        truncated=dict(tools=len(tools) > 60, requests=len(ordered_requests) > limit, uses=len(ordered_jobs) > limit,
                       discovered=discovered_total > len(discovered)),
        note=('Read-only from the catalog, enrollment, requests, staged review items, calls and reconciliation '
              'states. Discovery or enrollment alone grants no execution or return. An approved operation is '
              'usable only when its output passed operator review and was installed; unconfirmed calls are '
              'reconciled in Media requests. Nothing is started, enrolled, approved or retried here.'))
    # Read-only pointer to the acquisition/replan preview for these subjects (no effects, optional import).
    try:
        from . import tool_replan
        refs=tool_replan.subjects(s)
    except (ValueError, KeyError, TypeError):
        refs=[]
    out['replan']=dict(total=len(refs), refs=[r.get('ref') for r in refs[:16]],
                       note='Use hads_design_read {"replan": <ref>} for affected work, alternatives and advisory next steps.')
    return out


def describe(view):
    """Bounded plain text for Monitor > Tools. Data only; no links act."""
    lines = [f"Tool request view · input snapshot {view['revision'][:12]}",
             (f"{view['totals']['tools']} enrolled · {view['totals']['discovered']} discovered (not enrolled) · "
              f"{view['totals']['requests']} requests · {view['totals']['uses']} approved uses · "
              f"{view['totals']['returned_usable']} returned usable output")]
    for t in view['tools']:
        if t['discovered']:
            continue
        version = ' '.join(x for x in (str(t.get('version') or ''), ('commit ' + str(t['commit'])[:12]) if t.get('commit') else '') if x)
        lines.append(f"{t['name']} · {t['state']} · {t['kind'] or 'tool'}" + (' · ' + version if version else '')
                     + (' · pinned ' + t['pinned'] if t.get('pinned') else ''))
        lines.append('  operations: ' + (', '.join(t['operations']) or 'none') + ' · scope: ' + (', '.join(t['roles']) or 'none'))
        if t['destinations']:
            lines.append('  destination: ' + ', '.join(t['destinations'][:6]))
        if t['cost'] is not None:
            lines.append(f"  cost: ${float(t['cost']):.4f} per call · " + str(t['data_policy']))
        lines.append('  uses: ' + str(t['uses']) + ' · calls: ' + str(t['calls']) + ' · returned: ' + str(t['returned'])
                     + ' · usable: ' + str(t['usable']) + (' · outcomes ' + ', '.join(f'{k} {v}' for k, v in t['outcomes'].items()) if t['outcomes'] else ''))
        lines.append('  restrictions: ' + '; '.join(t['restrictions']))
    if view['totals']['discovered']:
        lines.append('Discovered, not enrolled: ' + ', '.join(f"{t['name']} {t.get('version') or ''}".strip()
                                                             for t in view['tools'] if t['discovered']))
    for r in view['requests'][:12]:
        lines.append(f"Request {r['id']} · {r['name']} · {r['outcome']} · {r['label']}"
                     + (f" · {r['operation']} → {r['destination']}" if r.get('destination') else '')
                     + (' · tasks ' + ', '.join(r['tasks']) if r['tasks'] else ''))
    for u in view['uses'][:12]:
        lines.append(f"Use {u['id']} · {u['operation']} → {u['destination']} · {u['label']}"
                     + (f" · ${float(u['cost']):.4f}" if u.get('cost') is not None else ''))
        if u.get('reconcile'):
            lines.append('  media state ' + str(u['reconcile']['state']) + ' · actions ' + ', '.join(u['reconcile']['actions']))
        for c in u['calls']:
            lines.append(f"  call {c['call']} · {c['state']} · {c['phase']}" + (f" · {c['failure']}" if c.get('failure') else ''))
    lines.append(view['note'])
    return '\n'.join(lines)
