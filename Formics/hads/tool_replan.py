"""Read-only acquisition and replan preview for capability requests, unusable tools and media jobs.

Given a capability request (open, waiting for the operator, denied, answered, stale, or tied to a
failed/stranded/interrupted/declined media job) or an enrolled/catalog tool, this previews:
  * what is affected (tasks, dependants, blockers) and where the request came from;
  * enrolled alternatives that already satisfy kind/roles/health, and local-catalog matches that
    would still need operator enrollment;
  * cost / project-cap / department-budget and scope/access differences;
  * advisory next steps through existing paths only (hads_capability_answer, hads_capability_request,
    hads_asset with replaces=, hads_amend redo/cancel, hads_answer for questions, Monitor > Tools
    enrollment or Media requests reconciliation).

Nothing here installs, enrolls, retries, amends, answers, approves or grants anything. Every value
is derived read-only from the ledger snapshot; local catalog matches are never counted as available.
"""
import time

from . import assets, capabilities, departments, media_requests, tool_view
from .workspace import digest, require

POLICY = ('Read-only acquisition/replan preview. Nothing is installed, enrolled, retried, amended, answered, '
          'approved, granted or started; advisory guidance only.')
NOTE = ('Advisory only. Alternatives that are enrolled still need per-call approval and operator review through '
        'the existing paths; catalog matches need operator enrollment first. No automatic retry or fallback.')
MAX_SUBJECTS = 24


def _origin(r):
    if r.get('role') == 'lead':
        return 'lead'
    prop = r.get('proposal') or {}
    if prop.get('by'):
        return 'manager:' + str(prop['by'])
    if r.get('proposed_by'):
        return str(r['proposed_by'])
    if r.get('acquisition_proposals'):
        return 'manager:' + str((r['acquisition_proposals'][0] or {}).get('by'))
    tasks = r.get('tasks') or []
    return ('worker:' + str(tasks[0])) if tasks else 'worker'


def _job_for_request(s, r):
    jobs = (s.get('assets') or {}).get('jobs', {}) if isinstance(s.get('assets'), dict) else {}
    rid = r.get('id')
    mine = sorted((j for j in jobs.values() if j.get('request') == rid), key=lambda j: j.get('created') or 0)
    j = jobs.get(r.get('job')) or (mine[-1] if mine else None)
    return j, mine


def _rows_maps(s):
    try:
        rows = media_requests.rows(s)
    except (ValueError, KeyError, TypeError):
        rows = []
    return ({row['request']: row for row in rows if row.get('request')},
            {row['job']: row for row in rows if row.get('job')})


def _disposition(s, r, j, out, media_row):
    """(code, label) for a capability request from recorded state only."""
    tasks = s.get('tasks') or {}
    status = r.get('status') if r else None
    row = media_row or {}
    if r and status in ('open', 'escalated'):
        waits = [t for t in (r.get('tasks') or []) if (tasks.get(t) or {}).get('status') == 'blocked'
                 and tasks[t].get('capability_request') == r['id']]
        is_acq = bool(r.get('acquisition_proposals'))
        manager_scoped = (r.get('proposed_by') or '').startswith('manager:')
        if r.get('proposal') or row.get('state') == 'proposed':
            return 'waiting_operator', 'Manager proposal waits for operator approval in Media requests'
        if status == 'escalated' or r.get('role') == 'lead':
            return 'waiting_operator', ('Waiting for the operator in Monitor > Tools'
                                        + (' (manager-scoped acquisition proposal)' if manager_scoped else ''))
        if is_acq and manager_scoped:
            return 'waiting_lead', ('Manager-scoped acquisition proposal · waiting for the lead to answer, '
                                    'decline or escalate')
        if is_acq and waits:
            return 'waiting_lead', 'Open (also proposed by a manager) · waiting for the lead to answer, decline or escalate'
        if not waits:
            return 'stale', 'Request is open but no assignment still waits on it'
        return 'waiting_lead', 'Open · waiting for the lead to answer, decline or escalate'
    if r and status == 'declined':
        return 'denied', 'Declined; the assignment was released without the tool'
    if r and status == 'answered':
        return 'answered', 'Answered without a working enrollment or call; no tool output is recorded'
    if r and status == 'enrolled':
        return 'resolved', 'Enrolled during the request; enrollment alone granted no execution'
    if r and status == 'superseded':
        return 'unusable', 'Superseded before use'
    if r and status == 'closed':
        return 'stale', 'Closed as stale'
    if out:
        code = out.get('outcome')
        if code == 'usable':
            return 'resolved', out.get('label', '')
        if code == 'awaiting_review':
            return 'in_use', out.get('label', '')
        if code == 'declined':
            return 'denied', out.get('label', '')
        if code in ('failed', 'unconfirmed'):
            return 'unusable', out.get('label', '')
        if code in ('running', 'queued'):
            return 'in_use', out.get('label', '')
        return 'stale', out.get('label', '')
    if r and status == 'submitted':
        if j and j.get('status') in ('ready', 'running', 'review'):
            return 'in_use', 'Media request is with the runner or review'
        return 'unusable', 'Submitted media request has no usable job state'
    if r and status == 'done':
        return 'resolved', 'Done'
    return 'stale', 'No active tool use recorded'


def _affected(s, r):
    tasks = s.get('tasks') or {}
    prop_scope = [a for p in (r.get('acquisition_proposals') or []) for a in (p.get('scope') or [])]
    ids = list(dict.fromkeys(list(r.get('tasks') or []) + prop_scope))
    affected, missing = [], []
    for tid in ids:
        t = tasks.get(tid)
        if not isinstance(t, dict):
            missing.append(tid)
            continue
        affected.append(dict(task=tid, path=t.get('path'), status=t.get('status'), role=t.get('role', 'worker'),
                             reason=(t.get('reason') or '')[:160],
                             waiting=bool(t.get('status') == 'blocked' and (t.get('capability_request') == r.get('id')
                                                                            or t.get('question') is not None)),
                             question=bool(t.get('question')),
                             department=(t.get('department') or {}).get('name') if isinstance(t.get('department'), dict) else None))
    dependents = []
    for pid, t in tasks.items():
        if pid in ids or not isinstance(t, dict) or t.get('status') in ('verified', 'cancelled'):
            continue
        via = [a for a in ids if a in (t.get('deps') or []) or a in (t.get('children') or [])]
        if via:
            dependents.append(dict(task=pid, path=t.get('path'), status=t.get('status'), via=via,
                                   reason=(t.get('reason') or '')[:160]))
    return affected, missing, dependents[:16]


def _alt_access(s, tasks, cid, roles, media):
    """Role and department-envelope facts for an alternative against the affected tasks."""
    if not media:
        return dict(roles_ok=None, department_ok=None, per_task=[])
    per = []
    roles_all, dept_all = True, True
    for t in tasks:
        if not isinstance(t, dict):
            continue
        need = {'lead', capabilities.grant_role(t)}
        r_ok = need <= set(roles or [])
        allowed = departments.allowed_tools(s, t)
        d_ok = True if allowed is None else cid in allowed
        per.append(dict(task=t.get('id'), roles_ok=r_ok, department_ok=d_ok, required_roles=sorted(need),
                        department_allowed=None if allowed is None else sorted(allowed)))
        roles_all = roles_all and r_ok
        dept_all = dept_all and d_ok
    return dict(roles_ok=roles_all if per else None, department_ok=dept_all if per else None, per_task=per)


def _cost(e):
    c = e.get('cost') if 'cost' in e else e.get('estimated_cost')
    return float(c) if isinstance(c, (int, float)) and not isinstance(c, bool) else None


def _alternatives(store, s, kind, name, operation, affected_tasks, exclude=()):
    """Enrolled alternatives (kind/roles/health) and catalog matches requiring operator enrollment."""
    caps = capabilities.view(s)
    enrolled = caps.get('enrolled', {}) if isinstance(caps, dict) else {}
    health = capabilities.health(s)
    media = bool(operation)
    out = dict(enrolled=[], catalog=[], catalog_note='')
    for cid, e in enrolled.items():
        if cid in exclude or not isinstance(e, dict):
            continue
        m = capabilities.match({'name': name}, e)
        h = health.get(cid, 'missing')
        ops = list(e.get('operations') or [])
        if media:
            compatible = e.get('kind') in ('mcp-stdio', 'fake-media', 'fake-verification') and operation in ops
        else:
            if kind in ('engine', 'repo', 'asset-tool'):
                same = e.get('kind') == kind
            elif kind == 'software':
                same = e.get('kind') not in ('engine', 'repo', 'mcp-stdio', 'fake-media', 'fake-verification')
            else:
                same = e.get('kind') == kind or e.get('family') == kind
            compatible = m in ('exact', 'related') or same
        if not compatible:
            continue
        access = _alt_access(s, affected_tasks, cid, e.get('roles'), media)
        usable = h == 'ok' and access['roles_ok'] is not False and access['department_ok'] is not False
        if h != 'ok':
            note = 'enrolled but ' + h + '; re-enroll in Monitor > Tools before use'
        elif access['roles_ok'] is False:
            note = "enrolled and healthy, but its roles do not cover the affected worker's role"
        elif access['department_ok'] is False:
            note = "enrolled and healthy, but outside a department tools envelope for an affected task; needs an approved hads_amend"
        else:
            note = 'enrolled and healthy; callable only with per-call approval through the existing asset/review paths'
        out['enrolled'].append(dict(id=cid, name=e.get('name'), kind=e.get('kind'), family=e.get('family'),
                                    version=e.get('version', ''), health=h, available=h == 'ok', usable=usable,
                                    operations=ops, roles=list(e.get('roles') or []), cost=_cost(e),
                                    data_policy=e.get('data_policy', 'local'), approval=e.get('approval', 'per-call'),
                                    match=m, builtin=bool(e.get('builtin')), requires_enrollment=False,
                                    pinned=(e.get('sha256') or '')[:12] or None, access=access, note=note))
    out['enrolled'].sort(key=lambda e: (0 if e['usable'] else 1, {'exact': 0, 'related': 1}.get(e['match'], 2), str(e['name'])))
    out['enrolled'] = out['enrolled'][:8]
    if store is None:
        out['catalog_note'] = 'Local catalog not inspected (no store supplied).'
        return out
    try:
        catalog = capabilities.local_catalog(store)
    except (OSError, ValueError, TypeError, KeyError):
        catalog = []
        out['catalog_note'] = 'Local catalog unavailable or unreadable.'
    taken = set(enrolled) | {e['id'] for e in out['enrolled']} | set(exclude)
    cand = []
    for e in catalog:
        if not isinstance(e, dict) or e.get('id') in taken:
            continue
        m = capabilities.match({'name': name}, e)
        same = (not media) and (e.get('kind') == kind or (kind == 'engine' and e.get('kind') == 'engine'))
        if m not in ('exact', 'related') and not same:
            continue
        source = e.get('source') if isinstance(e.get('source'), dict) else {}
        cand.append(dict(id=e.get('id'), name=e.get('name'), kind=e.get('kind'), family=e.get('family'),
                         version=e.get('version', ''), match=m, sha256=(e.get('sha256') or '')[:12] or None,
                         origin=source.get('origin'), commit=(str(source.get('commit') or '')[:12] or None),
                         requires_enrollment=True, availability='operator enrollment required', cost=None,
                         usable=False,
                         note='Local catalog only: the operator enrolls it in Monitor > Tools (the lead may use '
                              'hads_acquire to scan or fetch and enroll local/fetched items with operator confirmation). '
                              'Not usable until enrolled; nothing is enrolled here.'))
    cand.sort(key=lambda e: ({'exact': 0, 'related': 1}.get(e['match'], 2), str(e['name'])))
    out['catalog'] = cand[:8]
    if media and not out['catalog']:
        out['catalog_note'] = ('Media tools are MCP stdio servers (or the built-in fake checker / fake verifier) enrolled in '
                               'Monitor > Tools; local catalog executables are not media-server matches.')
    return out


def _economics(s, alternatives, affected_tasks, current_cost):
    try:
        from . import accounting, auto
        L = auto.limits(s) if isinstance(s.get('build'), dict) else {}
    except (ValueError, KeyError, TypeError, ImportError, AttributeError):
        L = {}
    cap = L.get('spend_cap')
    spent = None
    try:
        from . import accounting as acct
        spent = acct.spent(s) if isinstance(s, dict) and isinstance(s.get('usage'), dict) else 0.0
    except (ValueError, KeyError, TypeError, ImportError, AttributeError):
        spent = None
    remaining = round(cap - spent, 6) if isinstance(cap, (int, float)) and isinstance(spent, (int, float)) else None
    for group in ('enrolled', 'catalog'):
        for e in alternatives[group]:
            c = e.get('cost')
            e['cost_delta_vs_current'] = (round(c - current_cost, 6) if isinstance(c, (int, float))
                                          and isinstance(current_cost, (int, float)) else None)
            e['within_project_cap'] = (None if c is None or remaining is None or spent is None
                                       else bool(round(spent + c, 6) <= cap))
            dept = []
            for t in affected_tasks:
                if not isinstance(t, dict):
                    continue
                try:
                    chain = departments.chain(s, t)
                    if not any('budget' in (m.get('department') or {}) for m in chain):
                        d_ok = None                          # no enclosing department budget applies
                    else:
                        d_ok = departments.refusal(s, t, c or 0) is None
                except (ValueError, KeyError, TypeError):
                    d_ok = None
                dept.append(dict(task=t.get('id'), affordable=d_ok))
            e['department_budget_ok'] = (None if not dept or all(x['affordable'] is None for x in dept)
                                         else all(x['affordable'] is not False for x in dept))
            e['budget_note'] = ('within remaining project cap' if e['within_project_cap'] else
                                'would exceed remaining project cap' if e['within_project_cap'] is False else
                                'cost or cap not recorded')
    depts = []
    try:
        chains = [(t, departments.chain(s, t)) for t in affected_tasks if isinstance(t, dict)]
        for t, chain in chains:
            for m in chain:
                if any(x['task'] == m.get('id') for x in depts):
                    continue
                d = m.get('department') or {}
                b = d.get('budget')
                sp = departments.spent(s, m.get('id'))
                depts.append(dict(task=m.get('id'), name=d.get('name'), budget=b, spent=round(sp, 6),
                                  remaining=None if not isinstance(b, (int, float)) else round(b - sp, 6),
                                  tools=d.get('tools')))
    except (ValueError, KeyError, TypeError):
        depts = []
    return dict(spend_cap=cap, spent=spent, remaining=remaining, current_cost=current_cost,
                current_within_cap=(None if not isinstance(current_cost, (int, float)) or remaining is None or spent is None
                                    else bool(round(spent + current_cost, 6) <= cap)),
                departments=depts[:6])


def _step(steps, action, via, actor, note):
    steps.append(dict(action=action, via=via, actor=actor, note=note))


def _request_steps(s, r, j, disposition, mrow, affected, alts, economics):
    steps = []
    healthy = [e for e in alts['enrolled'] if e.get('usable')]
    impossible = [e for e in alts['enrolled'] if not e.get('usable')]
    cat = alts['catalog']
    if disposition == 'waiting_lead':
        _step(steps, 'answer_or_decline', 'hads_capability_answer', 'lead',
              'Lead answers the request (for example to use an enrolled alternative) or declines it for the requester; '
              'declined assignments resume without the capability. Escalate to the operator when acquisition is needed.')
    if disposition == 'waiting_operator':
        _step(steps, 'operator_decision', 'Monitor > Tools (capabilities.operator_decide) or Media requests (approve)',
              'operator', 'Operator declines or defers with a note, or enrolls an alternative in Tools; a manager media '
                          'proposal is approved in Media requests. No automatic decision or fallback.')
    if healthy and disposition in ('waiting_lead', 'waiting_operator', 'unusable', 'denied', 'answered', 'stale'):
        _step(steps, 'use_enrolled_alternative', 'hads_capability_answer or hads_asset / normal request', 'lead or operator',
              'Already enrolled and healthy: ' + ', '.join(str(e['name']) for e in healthy[:3])
              + '. Point the requester at one through the existing answer/asset/replacement path; per-call approval and review still apply.')
    if impossible:
        _step(steps, 'fix_enrollment_or_envelope', 'Monitor > Tools (re-enroll / enroll) or hads_amend (department tools)',
              'operator or lead', 'Enrolled but not usable as is: '
              + '; '.join(str(e['name']) + ' (' + str(e.get('note', ''))[:90] + ')' for e in impossible[:2])
              + '. Re-enrollment and department envelope changes stay operator/amendment decisions.')
    if cat:
        _step(steps, 'enroll_catalog_match', 'Monitor > Tools enrollment (hads_acquire scan/enroll where lead_tools is enabled)',
              'operator', 'Catalog matches need operator enrollment before use: '
              + ', '.join(str(e['name']) + ' ' + str(e.get('version') or '') for e in cat[:3])
              + '. Nothing is enrolled, installed or fetched by this preview.')
    if disposition in ('denied', 'answered', 'stale', 'unusable', 'waiting_lead'):
        _step(steps, 'lead_acquisition_request', 'hads_capability_request (lead asks the operator)', 'lead',
              'If a new capability is genuinely needed, the lead asks the operator with hads_capability_request; the '
              'operator decides on enrollment in Monitor > Tools. hads_acquire only scans/fetches/enrolls local or '
              'fetched items with operator confirmation.')
    if disposition in ('denied', 'answered', 'stale'):
        _step(steps, 'amend_or_wait_for_new_need', 'hads_amend (redo or cancel) or a fresh worker HADS-NEED', 'lead',
              'A declined, answered or stale request does not retry itself. The lead may amend the affected assignment '
              '(redo or cancel) or wait for a fresh request that names a usable tool or enrolled alternative.')
    if any(t.get('question') for t in affected):
        _step(steps, 'answer_worker_question', 'hads_answer', 'lead',
              'An affected assignment is blocked on a worker question; answer it with hads_answer.')
    if j is not None:
        if j.get('status') in ('failed', 'declined', 'released'):
            _step(steps, 'replace_media_job', 'hads_asset with replaces=<job id> (same target path and assignment)', 'lead',
                  'A failed, declined or released media job can be replaced only by a fresh lead-approved call to the same '
                  'path after reviewing the failure; the result is reviewed separately. No automatic retry.')
        if mrow and mrow.get('state') in ('uncertain', 'late', 'stranded'):
            _step(steps, 'reconcile_media', 'Monitor > Design > Inventory > Outputs > Media requests (release/reopen/stage)',
                  'operator', 'The media job is ' + str(mrow['state']) + ': reconcile it in Media requests (release, '
                  'reopen or stage a late result) before any retry or release. No automatic retry or rollback.')
    if affected and all(not t.get('waiting') for t in affected) and disposition in ('denied', 'answered', 'stale'):
        _step(steps, 'resume_or_review_affected', 'normal hads_run / review controls', 'lead',
              'No affected assignment is still waiting on this request; they resume through normal run/review controls '
              'or stay cancelled until amended.')
    if not steps:
        _step(steps, 'inspect_only', 'Monitor > Tools / Media requests / hads_amend', 'lead or operator',
              'No alternative or automatic step is recorded; inspect the affected assignments and tool evidence, then '
              'decide through the existing answer, amendment, enrollment or asset-request paths.')
    _step(steps, 'no_automatic_effect', 'none', 'n/a',
          'Read-only preview: no installation, enrollment, retry, amendment, answer, approval or access change was made.')
    return steps


def _request_preview(store, s, rid, r, now):
    tasks = s.get('tasks') or {}
    j, mine = _job_for_request(s, r)
    jid = j.get('id') if j else None
    items = tool_view._items_for(s).get(jid, []) if jid else []
    out = tool_view._job_outcome(j, items, tool_view._calls(s, jid)) if j else None
    by_req, by_job = _rows_maps(s)
    mrow = by_req.get(rid) or (by_job.get(jid) if jid else None)
    disposition, label = _disposition(s, r, j, out, mrow)
    origin = _origin(r)
    affected, missing, dependents = _affected(s, r)
    atasks = [tasks[t['task']] for t in affected if t['task'] in tasks]
    media = r.get('media') if isinstance(r.get('media'), dict) else None
    operation = media.get('operation') if media else None
    kind, name = r.get('kind', 'software'), r.get('name', '')
    caps = capabilities.view(s)
    enrolled = caps.get('enrolled', {}) if isinstance(caps, dict) else {}
    health = capabilities.health(s)
    cur = enrolled.get(name) or next((e for e in enrolled.values() if e.get('name') == name), None)
    if not isinstance(cur, dict):
        cur = None
    current = dict(name=name, kind=kind, enrolled=bool(cur), id=cur.get('id') if cur else None,
                   health=health.get(cur.get('id')) if cur else None,
                   roles=list(cur.get('roles') or []) if cur else None,
                   operations=list(cur.get('operations') or []) if cur else None,
                   operation=operation,
                   operation_offered=(operation in (cur.get('operations') or [])) if cur and operation else None,
                   cost=_cost(cur) if cur else None,
                   data_policy=cur.get('data_policy') if cur else None,
                   job=jid, job_status=j.get('status') if j else None,
                   job_cost=j.get('estimated_cost') if j else None,
                   job_reason=(j.get('reason') or '')[:160] if j else None,
                   destination=media.get('path') if media else None)
    current_cost = current['job_cost'] if isinstance(current['job_cost'], (int, float)) else current['cost']
    alts = _alternatives(store, s, kind, name, operation, atasks)
    econ = _economics(s, alts, atasks, current_cost)
    blockers = []
    if j and j.get('reason'):
        blockers.append('Media job ' + str(jid) + ' · ' + str(j.get('status')) + ' · ' + str(j['reason'])[:160])
    if r.get('note') and r.get('status') not in ('open', 'escalated'):
        blockers.append('Latest note · ' + str(r['note'])[:160])
    if mrow and mrow.get('reason') and mrow['reason'] not in ' | '.join(blockers):
        blockers.append('Media reconciliation · ' + str(mrow['state']) + ' · ' + str(mrow['reason'])[:140])
    if cur and current['health'] != 'ok':
        blockers.append('Requested tool ' + str(cur.get('name')) + ' is ' + str(current['health']) + ' since enrollment; re-enroll in Monitor > Tools')
    if cur and operation and not current['operation_offered']:
        blockers.append('Operation ' + str(operation) + ' is not in the tool allowlist (' + ', '.join(current['operations'] or []) + ')')
    for t in affected:
        if t.get('waiting'):
            blockers.append('Affected task ' + str(t['task']) + ' is blocked waiting on this request'
                            + (' (' + str(t.get('reason')) + ').' if t.get('reason') else '.'))
    props = r.get('acquisition_proposals') or []
    steps = _request_steps(s, r, j, disposition, mrow, affected, alts, econ)
    request = dict(id=rid, id_short=rid[:8], name=name, kind=kind, status=r.get('status'), disposition=disposition,
                   disposition_label=label, origin=origin, role=r.get('role'),
                   why=(r.get('why') or '')[:500], source=(r.get('source') or '')[:200],
                   alternatives_text=(r.get('alternatives') or '')[:300], blocking=bool(r.get('blocking', False)),
                   created=r.get('created'), ended=r.get('ended'), note=(r.get('note') or '')[:300],
                   lead_note=(r.get('lead_note') or '')[:300], media=media, job=jid,
                   job_status=j.get('status') if j else None, job_outcome=out,
                   proposal=r.get('proposal'), proposed_by=r.get('proposed_by'), manager_note=r.get('manager_note'),
                   proposal_scope=r.get('proposal_scope'), proposal_route=r.get('proposal_route'),
                   acquisition_proposals=[dict(by=p.get('by'), department=p.get('department'), scope=p.get('scope'),
                                               at=p.get('at'), allowed_tools=p.get('allowed_tools'),
                                               re_enroll=p.get('re_enroll')) for p in props[:4]],
                   managed=any((p.get('by') or '').startswith(('manager',)) for p in props) or origin.startswith('manager:'),
                   media_state=mrow.get('state') if mrow else None,
                   media_actions=list(mrow.get('actions') or []) if mrow else [])
    return dict(kind='replan', subject='request', ref=rid[:12], request=request,
                disposition=disposition, disposition_label=label, revision=digest(s['snapshot']),
                generated=now, affected=affected, missing_tasks=missing, dependents=dependents, blockers=blockers[:8],
                current=current, alternatives=alts, economics=econ,
                scope=dict(kind=kind, name=name, operation=operation, affected=[t['task'] for t in affected],
                           dependents=[t['task'] for t in dependents], media_destination=media.get('path') if media else None,
                           origin=origin, manager_scope=(props[0].get('scope') if props else None)),
                next_steps=steps, next_step=(steps[0]['note'] if steps else ''),
                advice_note=NOTE, policy=POLICY, read_only=True,
                note='Read-only replan preview. Nothing was installed, enrolled, retried, amended, answered, approved or granted.')


def _tool_preview(store, s, ref, now):
    require(isinstance(ref, str) and 0 < len(ref.strip()) <= 120, 'Supply a tool id or name')
    ref = ref.strip()
    view = tool_view.summary(store, s, limit=24)
    rows = [t for t in view['tools'] if not t.get('discovered')]
    hit = [t for t in rows if t['id'] == ref or str(t['name']).casefold() == ref.casefold()]
    discovered = False
    if not hit:
        hit = [t for t in view['tools'] if t.get('discovered') and (t['id'] == ref or str(t['name']).casefold() == ref.casefold())]
        discovered = bool(hit)
    if not hit and store is not None:
        # Catalog entries whose name equals an enrolled tool are not listed as separate discoveries
        # by tool_view; resolve a catalog-only reference directly (still never available or enrolled).
        try:
            catalog = capabilities.local_catalog(store)
        except (OSError, ValueError, TypeError):
            catalog = []
        found = [e for e in catalog if isinstance(e, dict)
                 and (e.get('id') == ref or str(e.get('name', '')).casefold() == ref.casefold())]
        if len(found) > 1:
            raise ValueError('Ambiguous catalog tool reference')
        if found:
            e = found[0]
            source = e.get('source') if isinstance(e.get('source'), dict) else {}
            hit = [dict(name=e.get('name'), id=e.get('id'), kind=e.get('kind'), family=e.get('family'), state='not enrolled',
                        discovered=True, version=e.get('version', ''), commit=source.get('commit'), origin=source.get('origin'),
                        license=source.get('license'), pinned=(e.get('sha256') or '')[:12] or None, enrolled_at=None,
                        enrolled_by=None, operations=list(e.get('operations') or []), roles=[], approval='not enrolled',
                        data_policy=e.get('data_policy', 'local'), cost=None,
                        restrictions=['discovered in the local catalog only; not enrolled for this project; no execution or call possible'],
                        notes='', schemas=[], destinations=[], tasks=[], uses=0, requests=0, calls=0, returned=0, usable=0,
                        returned_usable=False, outcomes={})]
            discovered = True
    require(len(hit) == 1, 'Unknown or ambiguous tool reference')
    row = hit[0]
    discovered = bool(row.get('discovered')) or discovered
    caps = capabilities.view(s)
    enrolled = caps.get('enrolled', {}) if isinstance(caps, dict) else {}
    entry = enrolled.get(row['id']) or {}
    media_tool = entry.get('kind') in ('mcp-stdio', 'fake-media', 'fake-verification') or row.get('kind') in ('mcp-stdio', 'fake-media', 'fake-verification')
    ops = list(row.get('operations') or [])
    operation = ops[0] if media_tool and ops else None
    tasks = s.get('tasks') or {}
    mine_reqs = [r for r in view['requests'] if r.get('name') in (row['id'], row['name'])]
    mine_uses = [u for u in view['uses'] if u.get('capability') in (row['id'], row['name'])]
    tids = list(dict.fromkeys([t for r in mine_reqs for t in (r.get('tasks') or [])]
                              + [u.get('assignment') for u in mine_uses if u.get('assignment')]))
    affected = []
    for tid in tids:
        t = tasks.get(tid)
        if isinstance(t, dict):
            affected.append(dict(task=tid, path=t.get('path'), status=t.get('status'), role=t.get('role', 'worker'),
                                 reason=(t.get('reason') or '')[:160],
                                 waiting=bool(t.get('status') == 'blocked' and (t.get('capability_request') or t.get('question'))),
                                 question=bool(t.get('question'))))
    dependents = []
    for pid, t in tasks.items():
        if pid in tids or not isinstance(t, dict) or t.get('status') in ('verified', 'cancelled'):
            continue
        via = [a for a in tids if a in (t.get('deps') or []) or a in (t.get('children') or [])]
        if via:
            dependents.append(dict(task=pid, path=t.get('path'), status=t.get('status'), via=via))
    unhealthy = (not discovered) and row.get('state') != 'ok'
    bad_uses = [u for u in mine_uses if u.get('outcome') in ('failed', 'unconfirmed', 'declined')]
    if discovered:
        disposition, label = 'not_enrolled', 'Discovered in the local catalog only; not enrolled for this project'
    elif unhealthy:
        disposition, label = 'unusable', 'Tool is ' + str(row.get('state')) + ' since enrollment; re-enroll in Monitor > Tools'
    elif bad_uses and not row.get('returned_usable'):
        disposition, label = 'unusable', 'Enrolled and healthy, but recorded uses failed/unconfirmed/declined and no usable output was returned'
    elif row.get('returned_usable'):
        disposition, label = 'resolved', 'Enrolled, healthy and has returned usable approved output'
    elif mine_uses:
        disposition, label = 'in_use', 'Enrolled and healthy; uses exist but no usable output yet'
    else:
        disposition, label = 'available', 'Enrolled and healthy; no use recorded yet'
    # `affected` rows are bounded summaries for display; access/economics checks need the real task
    # dicts (departments.chain resolves `id`/`parent` from the ledger), exactly like _request_preview.
    atasks = [tasks[t['task']] for t in affected if t['task'] in tasks]
    alts = _alternatives(store, s, row.get('kind') or entry.get('kind') or 'software', row.get('name') or row['id'],
                         None if discovered else operation, atasks, exclude={row['id']})
    current_cost = row.get('cost')
    econ = _economics(s, alts, atasks, current_cost)
    blockers = []
    if unhealthy:
        blockers.append('Tool is ' + str(row.get('state')) + ' since enrollment; calls cannot be reserved until the operator re-enrolls it in Monitor > Tools.')
    for u in bad_uses[:4]:
        blockers.append('Use ' + str(u['id']) + ' · ' + str(u.get('outcome')) + ' · ' + str(u.get('reason') or u.get('label', ''))[:140])
    if discovered:
        blockers.append('Not enrolled for this project; only the operator can enroll it (Monitor > Tools) after reviewing source/pins.')
    healthy_alts = [e for e in alts['enrolled'] if e.get('usable')]
    steps = []
    if unhealthy:
        _step(steps, 're_enroll_tool', 'Monitor > Tools (Look on this PC, then allow it)', 'operator',
              'The pinned tool changed or is missing. The operator re-scans and enrolls it again; pending requests wait for the lead/operator and nothing retries itself.')
        _step(steps, 'handle_waiting_requests', 'hads_capability_answer / Media requests', 'lead or operator',
              'Requests waiting on this tool can be answered or declined while it is unusable; after re-enrollment the lead may use hads_capability_request/hads_asset or wait for a fresh worker request.')
    if discovered:
        _step(steps, 'enroll_or_alternative', 'Monitor > Tools enrollment (hads_acquire where lead_tools is enabled)', 'operator',
              'Enroll this catalog tool for the project (operator decision), or use an enrolled alternative if one exists. Nothing is enrolled here.')
    for u in bad_uses[:3]:
        if u.get('outcome') == 'failed' or u.get('outcome') == 'declined':
            _step(steps, 'replace_or_amend', 'hads_asset replaces=<job id> (same target/assignment) or hads_amend redo/cancel', 'lead',
                  'Failed/declined output for ' + str(u.get('destination')) + ' (use ' + str(u['id']) + '): replace only through a fresh lead-approved call after review, or amend the affected assignment.')
        if u.get('outcome') == 'unconfirmed':
            _step(steps, 'reconcile_media', 'Media requests (release/reopen/stage late result)', 'operator',
                  'Use ' + str(u['id']) + ' is unconfirmed/interrupted; reconcile it in Media requests before any retry or release.')
    if healthy_alts:
        _step(steps, 'enrolled_alternative', 'hads_capability_answer / hads_asset', 'lead',
              'Enrolled healthy alternative(s): ' + ', '.join(str(e['name']) for e in healthy_alts[:3])
              + '; existing per-call approval and review still apply.')
    if alts['catalog']:
        _step(steps, 'catalog_matches', 'Monitor > Tools enrollment', 'operator',
              'Catalog match(es) require operator enrollment: ' + ', '.join(str(e['name']) for e in alts['catalog'][:3]) + '.')
    if not steps:
        _step(steps, 'no_action_needed', 'existing per-call approval and review paths', 'lead or operator',
              'Enrolled and healthy with no unusable use recorded; no replan needed.')
    _step(steps, 'no_automatic_effect', 'none', 'n/a', 'Read-only preview: no installation, enrollment, retry, amendment, answer, approval or access change was made.')
    tool = {k: row.get(k) for k in ('name', 'id', 'kind', 'family', 'state', 'discovered', 'version', 'commit', 'origin',
                                    'license', 'pinned', 'enrolled_at', 'enrolled_by', 'operations', 'roles', 'approval',
                                    'data_policy', 'cost', 'restrictions', 'notes', 'schemas', 'destinations', 'tasks',
                                    'uses', 'requests', 'calls', 'returned', 'usable', 'returned_usable', 'outcomes')}
    tool['media'] = bool(media_tool)
    return dict(kind='replan', subject='tool', ref=row['id'] if not discovered else row['id'], tool=tool,
                disposition=disposition, disposition_label=label, revision=digest(s['snapshot']), generated=now,
                affected=affected, dependents=dependents, blockers=blockers[:8],
                current=dict(name=row.get('name'), id=row['id'], kind=row.get('kind'), enrolled=not discovered,
                             health=row.get('state'), operations=ops, roles=list(row.get('roles') or []),
                             cost=current_cost, data_policy=row.get('data_policy'),
                             destinations=list(row.get('destinations') or []), uses=row.get('uses', 0),
                             returned=row.get('returned', 0), usable=row.get('usable', 0),
                             outcomes=dict(row.get('outcomes') or {})),
                alternatives=alts, economics=econ,
                scope=dict(kind=row.get('kind'), name=row.get('name'), operation=operation,
                           affected=[t['task'] for t in affected], dependents=[t['task'] for t in dependents],
                           origin='enrolled:' + str(row.get('enrolled_by', 'operator')) if not discovered else 'catalog',
                           destinations=list(row.get('destinations') or [])),
                next_steps=steps, next_step=(steps[0]['note'] if steps else ''),
                advice_note=NOTE, policy=POLICY, read_only=True,
                note='Read-only replan preview. Nothing was installed, enrolled, retried, amended, answered, approved or granted.')


# ---------------------------------------------------------------- index / lookup

def subjects(s):
    """Pure list of request/tool subjects that may need a replan, most actionable first (bounded)."""
    out = []
    try:
        caps = capabilities.view(s)
        tasks = s.get('tasks') or {}
        jobs = (s.get('assets') or {}).get('jobs', {}) if isinstance(s.get('assets'), dict) else {}
        health = capabilities.health(s)
        enrolled = caps.get('enrolled', {})
        items = tool_view._items_for(s)
        by_req, by_job = _rows_maps(s)
    except (ValueError, KeyError, TypeError):
        return []
    for rid, r in caps.get('requests', {}).items():
        try:
            j, mine = _job_for_request(s, r)
            jid = j.get('id') if j else None
            out_ = tool_view._job_outcome(j, items.get(jid, []), tool_view._calls(s, jid)) if j else None
            mrow = by_req.get(rid) or (by_job.get(jid) if jid else None)
            disp, label = _disposition(s, r, j, out_, mrow)
        except (ValueError, KeyError, TypeError):
            continue
        if r.get('status') in ('open', 'escalated', 'declined', 'answered') or (
                r.get('status') == 'submitted' and disp in ('unusable', 'stale', 'denied')):
            want = list(dict.fromkeys(list(r.get('tasks') or []) + [a for p in (r.get('acquisition_proposals') or [])
                                                                    for a in (p.get('scope') or [])]))
            out.append(dict(ref=rid[:8], type='request', name=r.get('name'), kind=r.get('kind'), state=disp,
                            label=str(label)[:160], tasks=want[:8],
                            priority=0 if disp in ('denied', 'answered', 'unusable', 'stale') else 1))
    for cid, e in enrolled.items():
        if not isinstance(e, dict):
            continue
        h = health.get(cid, 'missing')
        uses = [j for j in jobs.values() if j.get('capability') in (cid, e.get('name'))]
        bad = [j['id'] for j in uses if j.get('status') in ('failed', 'interrupted', 'declined')]
        if h != 'ok' or bad:
            out.append(dict(ref=cid, type='tool', name=e.get('name'), kind=e.get('kind'), state='unusable',
                            label=('Tool is ' + str(h) + ' since enrollment; re-enroll in Tools' if h != 'ok'
                                   else 'Tool has failed/interrupted/declined uses: ' + ', '.join(str(x) for x in bad[:4])),
                            tasks=sorted({str(j.get('assignment')) for j in uses if j.get('assignment')})[:6], priority=0))
    out.sort(key=lambda x: (x['priority'], 0 if x['type'] == 'request' else 1, str(x['name'])))
    return out[:MAX_SUBJECTS]


def _ref(s, ref):
    require(isinstance(ref, str) and 0 < len(ref.strip()) <= 120, 'Supply a request id, tool or task reference')
    ref = ref.strip()
    reqs = (capabilities.view(s) or {}).get('requests', {}) if isinstance(capabilities.view(s), dict) else {}
    if ref in reqs:
        return 'request', ref
    hits = [rid for rid in reqs if len(ref) >= 4 and rid.startswith(ref)]
    if len(hits) == 1:
        return 'request', hits[0]
    if len(hits) > 1:
        raise ValueError('Ambiguous request reference; supply more characters')
    enrolled = (capabilities.view(s) or {}).get('enrolled', {}) if isinstance(capabilities.view(s), dict) else {}
    names = [cid for cid, e in enrolled.items() if isinstance(e, dict) and (cid == ref or str(e.get('name', '')).casefold() == ref.casefold())]
    if len(names) == 1:
        return 'tool', names[0]
    tasks = s.get('tasks') or {}
    if isinstance(tasks, dict) and ref in tasks:
        return 'task', ref
    return 'tool', ref


def index(store, s, offset=0, now=None, task=None):
    """Bounded index of acquisition/replan subjects. Read-only."""
    require(type(offset) is int and offset >= 0, 'Invalid offset')
    now = time.time() if now is None else float(now)
    subs = subjects(s)
    if task is not None:
        subs = [x for x in subs if task in (x.get('tasks') or [])]
    page = subs[offset:offset + 12]
    return dict(kind='index', ref=None, task=task, total=len(subs), subjects=page,
                next_offset=offset + 12 if offset + 12 < len(subs) else None,
                revision=digest(s['snapshot']), generated=now, read_only=True, policy=POLICY,
                note=('Read-only acquisition/replan index. Use hads_design_read {"replan": "<ref>"} for affected work, '
                      'alternatives, cost/access differences and advisory next steps. Nothing is installed, enrolled, '
                      'retried, amended, answered or granted here.'))


def preview(store, s, request=None, tool=None, now=None):
    """Read-only replan preview for one capability request or tool (or an index when neither is given)."""
    require(isinstance(s, dict), 'Expected project state')
    now = time.time() if now is None else float(now)
    if request is None and tool is None:
        return index(store, s, now=now)
    if request is not None:
        require(isinstance(request, str) and 0 < len(request.strip()) <= 120, 'Supply a request id or prefix')
        ref = request.strip()
        reqs = capabilities.view(s)['requests']
        rid = ref if ref in reqs else None
        if rid is None:
            hits = [x for x in reqs if x.startswith(ref)]
            require(len(hits) == 1, 'Unknown or ambiguous request reference')
            rid = hits[0]
        return _request_preview(store, s, rid, reqs[rid], now)
    return _tool_preview(store, s, tool, now)


def lookup(store, s, ref, offset=0, now=None):
    """Resolve a hads_design_read {"replan": ref} value: ''/'*'/'all' -> index; request id/prefix,
    tool id/name or task id -> its preview (task -> filtered index). Read-only."""
    require(isinstance(ref, str) and len(ref) <= 120, 'Supply a request, tool name or task id')
    require(type(offset) is int and offset >= 0, 'Invalid offset')
    key = ref.strip()
    if not key or key in ('*', 'all'):
        return index(store, s, offset=offset, now=now)
    kind, target = _ref(s, key)
    now = time.time() if now is None else float(now)
    if kind == 'task':
        return index(store, s, offset=offset, now=now, task=target)
    if kind == 'request':
        return _request_preview(store, s, target, capabilities.view(s)['requests'][target], now)
    if target in capabilities.view(s)['requests']:
        return _request_preview(store, s, target, capabilities.view(s)['requests'][target], now)
    try:
        return _tool_preview(store, s, target, now)
    except ValueError:
        raise ValueError('Unknown request, tool or task reference') from None


# ---------------------------------------------------------------- text

def describe(view):
    """Bounded plain text for Monitor/lead inspection. Guidance only; nothing acts on it."""
    if view.get('kind') == 'index':
        lines = [f"Acquisition/replan index · input snapshot {str(view.get('revision', ''))[:12]}"
                 + (f" · task {view['task']}" if view.get('task') else '') + f" · {view.get('total', 0)} subject(s)"]
        for x in view.get('subjects', []):
            lines.append(f"  {x['type']} {x['ref']} · {x.get('name')} · {x.get('state')} · {str(x.get('label', ''))[:140]}")
        lines.append(view.get('note', ''))
        return '\n'.join(lines)
    lines = [f"Replan preview · {view.get('subject')} {view.get('ref')} · input snapshot {str(view.get('revision', ''))[:12]}"]
    if view.get('subject') == 'request':
        r = view['request']
        lines.append(f"Request {r['id_short']} · {r['name']} ({r['kind']}) · status {r['status']} · {r['disposition']} · origin {r['origin']}")
        lines.append('  ' + r['disposition_label'] + (' · why: ' + r['why'][:200] if r.get('why') else ''))
        lines.append(f"  Job {r.get('job') or '—'} · {r.get('job_status') or 'no job'} · proposed by {r.get('proposed_by') or '—'}")
    else:
        t = view['tool']
        lines.append(f"Tool {t['name']} ({t['id']}) · {t['kind']} · {t['state']} · {view['disposition']} · {view['disposition_label']}")
        lines.append('  operations: ' + (', '.join(t.get('operations') or []) or 'none') + ' · destinations: '
                     + (', '.join((t.get('destinations') or [])[:4]) or 'none'))
    for b in view.get('blockers', [])[:5]:
        lines.append('  blocker · ' + str(b)[:180])
    for t in view.get('affected', [])[:6]:
        lines.append(f"  affected · {t.get('task')} · {t.get('path')} · {t.get('status')} ({t.get('role')})" + (' · waiting' if t.get('waiting') else ''))
    if view.get('dependents'):
        lines.append('  dependants · ' + ', '.join(f"{d['task']} ({d['status']})" for d in view['dependents'][:8]))
    for e in view['alternatives']['enrolled'][:5]:
        lines.append(f"  enrolled alternative · {e['name']} · {e['health']} · usable {e['usable']} · match {e['match']}"
                     + (f" · ${e['cost']:.4f}" if isinstance(e.get('cost'), (int, float)) else '')
                     + (f" · delta {e['cost_delta_vs_current']:+.4f}" if isinstance(e.get('cost_delta_vs_current'), (int, float)) else ''))
    for e in view['alternatives']['catalog'][:5]:
        lines.append(f"  catalog match · {e['name']} {e.get('version', '')} · {e['match']} · needs operator enrollment")
    if view['alternatives'].get('catalog_note'):
        lines.append('  ' + str(view['alternatives']['catalog_note'])[:180])
    econ = view.get('economics', {})
    lines.append(f"  budget · cap {econ.get('spend_cap')} · spent {econ.get('spent')} · remaining {econ.get('remaining')}"
                 + (f" · current estimate ${econ['current_cost']:.4f}" if isinstance(econ.get('current_cost'), (int, float)) else ' · no current estimate'))
    for d in (econ.get('departments') or [])[:3]:
        lines.append(f"    department {d.get('name')} · budget {d.get('budget')} · spent {d.get('spent')} · remaining {d.get('remaining')} · tools {d.get('tools')}")
    for n, step in enumerate(view.get('next_steps', [])[:6], 1):
        lines.append(f"  {n}. {step['action']} · via {step['via']} · {step['actor']} · {step['note'][:220]}")
    lines.append(view.get('note', ''))
    return '\n'.join(lines)
