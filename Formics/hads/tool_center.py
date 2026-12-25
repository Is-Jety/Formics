"""Unified Tools request center and bounded acquisition authority.

One recorded request across chat/lead actions and the Tools page. Additive ledger state:
  * ``tool_requests``: bounded, deduplicated unified acquisition requests with inline matches
    (enrolled/catalog local tools), pinned source facts (public GitHub commit, license, size, scan
    findings), exact approval terms (terms digest/version/actor/time), bounded history and copies.
  * ``tool_blockers``: deduplicated refusals recorded as tool blockers (never as a failed work
    attempt and never by editing tasks/attempts).

Nothing here installs a binary, runs an installer, starts an MCP server or executes anything. The
only effects are explicit, operator-confirmed (consent.review or an injected confirm callable in
tests) and recorded: enrolling a verified/pinned local tool or MCP server through the existing
``capabilities.enroll``/``add_mcp`` paths, downloading a pinned public GitHub commit through
``fetch`` into Formics' read-only vendor folder, and -- after a *separate* approval showing the
destination -- copying pinned repository files into the project tree. Enrollment remains distinct
from execution: enrolled tools are still used only through the existing per-call approval paths.

Approval rules: only the operator can approve. The approval records the exact action terms digest,
version/commit, actor and time. Completion re-checks the terms against live facts (catalog entry and
file hash, resolved GitHub commit, MCP/installer file hash, scan report) and refuses to act when the
approval is missing or any term (source/version/destination/access/cost/operations) changed; a fresh
approval is then required. Lead-originated actions require the existing lead_tools permission; the
operator can always act. No auto-install, auto-download, auto-execution, private repositories or
other hosts are supported here (see fetch.py for the GitHub-only boundary).
"""
import json
import re
import shutil
import time
from pathlib import Path

from . import capabilities, consent, departments, fetch, profiles, succession, tool_view
from .context import safe
from .store import uid
from .workspace import digest, file_hash, manifest as project_files, require

MAX_REQUESTS = 120
MAX_BLOCKERS = 60
MAX_MATCHES = 8
MAX_HISTORY = 24
MAX_COPIES = 24
MAX_ITEMS = 240
REQUEST_FIELDS = ('kind', 'name', 'why', 'source', 'version', 'access', 'cost', 'tasks', 'department')
PREPARE_EXTRA = ('request', 'match', 'ref', 'command', 'arguments', 'operations', 'data_policy', 'timeout')
NO_STORE = None

TERMINAL_STATES = ('completed', 'refused', 'cancelled')
DECISION_STATES = ('needs_choice', 'needs_approval', 'approved', 'manual')
STATES = ('proposed', 'needs_choice', 'needs_approval', 'approved', 'manual', 'completed', 'refused',
          'cancelled', 'unavailable')
_RANK = {'needs_choice': 0, 'needs_approval': 1, 'approved': 2, 'manual': 3, 'needs_operator': 3,
         'proposed': 4, 'waiting_lead': 5, 'unavailable': 6, 'completed': 7, 'answered': 8,
         'submitted': 9, 'refused': 10, 'cancelled': 11}
_STATE_LABEL = {
    'proposed': 'Recorded · waiting for the lead to prepare a source or match',
    'needs_choice': 'Choose a matching tool',
    'needs_approval': 'Waiting for your approval',
    'approved': 'Approved · ready to complete',
    'manual': 'Installer approved · run it yourself, then scan; Formics never launches installers',
    'completed': 'Completed',
    'refused': 'Refused · recorded as a tool blocker',
    'cancelled': 'Cancelled',
    'unavailable': 'Source unavailable · prepare again',
}


# ---------------------------------------------------------------- small helpers

def _now():
    return time.time()


def _cost(e):
    c = e.get('cost') if isinstance(e, dict) and 'cost' in e else (e or {}).get('estimated_cost') if isinstance(e, dict) else None
    return float(c) if isinstance(c, (int, float)) and not isinstance(c, bool) else None


def _text(value, n, field, required=False):
    v = '' if value is None else value
    require(isinstance(v, str) and len(v) <= n, field + ': at most ' + str(n) + ' characters')
    v = v.strip()
    if required:
        require(bool(v), field + ' is required')
    return safe(v) if v else ''


def _lead_on(s):
    try:
        return bool(profiles.current(s).get('lead_tools'))
    except Exception:
        return False


def _require_authority(s, actor):
    require(actor in ('operator', 'lead'), 'Unknown actor')
    if actor == 'lead':
        require(_lead_on(s), 'Enable lead tools in Settings first')


def _tables(s):
    """Read-only accessors; never mutates the snapshot."""
    s = s if isinstance(s, dict) else {}
    reqs = s.get('tool_requests')
    reqs = reqs if isinstance(reqs, dict) else {}
    blockers = s.get('tool_blockers')
    blockers = blockers if isinstance(blockers, list) else []
    return reqs, blockers


def _find(s, ref):
    require(isinstance(ref, str) and 1 <= len(ref.strip()) <= 80, 'Supply a tool request id')
    ref = ref.strip()
    reqs, _ = _tables(s)
    if ref in reqs:
        return reqs[ref]
    if len(ref) >= 4:
        hits = [k for k in reqs if k.startswith(ref)]
        require(len(hits) == 1, 'Unknown or ambiguous tool request id')
        return reqs[hits[0]]
    raise ValueError('Unknown tool request id')


def _find_cap(s, ref):
    require(isinstance(ref, str) and len(ref.strip()) >= 6, 'Unknown request id')
    ref = ref.strip()
    reqs = capabilities.view(s).get('requests', {})
    if ref in reqs:
        return ref, reqs[ref]
    hits = [k for k in reqs if k.startswith(ref)]
    require(len(hits) == 1, 'Unknown or ambiguous capability request id')
    return hits[0], reqs[hits[0]]


def _hist(rec, actor, text, at=None):
    h = rec.setdefault('history', [])
    h.append(dict(at=at if at is not None else _now(), actor=str(actor)[:20], note=str(text)[:240]))
    if len(h) > MAX_HISTORY:
        del h[:len(h) - MAX_HISTORY]


def _entry_summary(e):
    """Bounded match descriptor for inline matches / selected evidence."""
    src = e.get('source') if isinstance(e.get('source'), dict) else {}
    return dict(id=e.get('id'), name=e.get('name'), kind=e.get('kind'), family=e.get('family'),
                version=str(e.get('version') or ''), match=None,
                pinned=(e.get('sha256') or '')[:12] or None,
                sha256=e.get('sha256'), path=str(e.get('path') or '')[-160:],
                source=dict(origin=src.get('origin'), commit=src.get('commit'), license=src.get('license')),
                operations=list(e.get('operations') or [])[:12], cost=_cost(e),
                data_policy=e.get('data_policy', 'local'))


def _match_row(e, m, state):
    row = _entry_summary(e)
    row.update(match=m, state=state)
    return row


def _kind_compatible(kind, e):
    if kind in (None, '', 'software'):
        return True
    if kind in ('repo', 'github-repo', 'installer', 'mcp-server'):
        return False
    return e.get('kind') == kind or e.get('family') == kind or capabilities.match({'name': e.get('name') or ''}, e) == 'exact'


def _local_matches(store, s, query, kind=None, limit=MAX_MATCHES):
    """Inline matches from enrolled capabilities and the local catalog (never executes anything)."""
    if not isinstance(query, str) or not query.strip():
        return []
    enrolled = capabilities.view(s).get('enrolled', {})
    health = capabilities.health(s)
    catalog = {}
    if store is not None:
        try:
            catalog = {e['id']: e for e in capabilities.local_catalog(store)}
        except (OSError, ValueError, TypeError, KeyError):
            catalog = {}
    rows = []
    for cid, e in enrolled.items():
        if not isinstance(e, dict) or e.get('kind') in ('repo', 'mcp-stdio', 'fake-media', 'fake-verification'):
            continue
        if not _kind_compatible(kind, e):
            continue
        m = capabilities.match({'name': query}, e)
        if m == 'other':
            continue
        rows.append(_match_row(e, m, 'enrolled' if health.get(cid) == 'ok' else 'changed'))
    for cid, e in catalog.items():
        if cid in enrolled or not isinstance(e, dict) or not _kind_compatible(kind, e):
            continue
        m = capabilities.match({'name': query}, e)
        if m == 'other':
            continue
        rows.append(_match_row(e, m, 'available'))
    rows.sort(key=lambda r: ({'exact': 0, 'related': 1}.get(r['match'], 2),
                             {'enrolled': 0, 'available': 1, 'changed': 2}.get(r['state'], 3), r['name'] or ''))
    return rows[:max(1, int(limit))]


def _choose(matches):
    """(recommended or None, ambiguous, note). One exact match is favored; anything else asks."""
    exact = [m for m in matches if m['match'] == 'exact']
    if len(exact) == 1:
        return exact[0], False, 'One exact match: ' + str(exact[0]['name'])
    if len(exact) > 1:
        return None, True, str(len(exact)) + ' exact matches: the operator must choose'
    related = [m for m in matches if m['match'] == 'related']
    if related:
        return None, True, 'No exact match; ' + str(len(related)) + ' related match(es) need an explicit choice'
    return None, True, 'No local match; prepare an explicit source instead'


# ---------------------------------------------------------------- read-only find / summary

def find_local(store, s, query, *, kind=None, scan=False, limit=MAX_MATCHES):
    """Read-only local tool search over enrolled capabilities and the local catalog.

    ``scan=True`` additionally runs the existing read-only catalog scan (no execution) first.
    Returns inline matches with version/pin/source, one favored exact match or an ambiguity notice.
    """
    require(isinstance(query, str) and 0 < len(query.strip()) <= 120, 'Supply a tool name or query')
    require(kind is None or kind in capabilities.KINDS, 'Invalid tool kind')
    if scan and store is not None:
        try:
            capabilities.scan(store.folder.parent)
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError('Local read-only scan failed: ' + type(exc).__name__) from None
    matches = _local_matches(store, s, query.strip(), kind, limit)
    rec, ambiguous, note = _choose(matches)
    return dict(query=query.strip(), kind=kind, matches=matches, exact_count=sum(m['match'] == 'exact' for m in matches),
                related_count=sum(m['match'] == 'related' for m in matches), recommended=rec, ambiguous=ambiguous,
                note=note, read_only=True)


def lead_find_local(store, s, query, *, kind=None, scan=False, limit=MAX_MATCHES):
    """Lead-scoped find (requires the existing lead_tools permission)."""
    _require_authority(s, 'lead')
    return find_local(store, s, query, kind=kind, scan=scan, limit=limit)


def _cap_row(r, s, store):
    rid = r.get('id')
    status = r.get('status')
    state = {'open': 'waiting_lead', 'escalated': 'needs_approval', 'declined': 'refused', 'answered': 'answered',
             'enrolled': 'completed', 'submitted': 'submitted', 'closed': 'stale'}.get(status, str(status or 'unknown'))
    proposed_by = r.get('proposed_by') or ((r.get('proposal') or {}).get('by') if isinstance(r.get('proposal'), dict) else None)
    if proposed_by and not str(proposed_by).startswith(('manager:', 'lead', 'worker')) and status is not None:
        proposed_by = 'manager:' + str(proposed_by) if not str(proposed_by).startswith('manager:') else proposed_by
    terms = r.get('proposal_terms') if isinstance(r.get('proposal_terms'), dict) else {}
    name, kind = r.get('name'), r.get('kind')
    matches = _local_matches(store, s, name, kind if kind in ('software', 'engine', 'toolchain', 'library') else None, 4) \
        if status in ('open', 'escalated') else []
    decision = 'operator' if status == 'escalated' else ('lead' if status == 'open' else None)
    if status == 'escalated':
        nxt = {'kind': 'decide', 'label': 'Review inline matches; approve/enroll, decline or reply for the lead'}
    elif status == 'open':
        nxt = {'kind': 'lead', 'label': 'Waiting for the lead to answer, decline or escalate'}
    elif status == 'declined':
        nxt = {'kind': 'blocked', 'label': 'Refused; recorded as a tool blocker and deduplicated'}
    elif status == 'enrolled':
        nxt = {'kind': 'done', 'label': 'Enrolled (or resolved during the request)'}
    else:
        nxt = {'kind': 'none', 'label': _STATE_LABEL.get(state, str(status or ''))}
    return dict(
        id='cap:' + str(rid), source='capability', capability_request=rid, short=str(rid)[:8], ref=str(rid)[:8],
        name=name, kind=kind, origin=str(proposed_by or r.get('role') or 'worker'), requested_by=str(proposed_by or r.get('role') or 'worker'),
        requested_by_kind='manager' if str(proposed_by or '').startswith('manager:') else ('lead' if (proposed_by == 'lead' or r.get('role') == 'lead') else 'worker'),
        tasks=list(r.get('tasks') or []), department=((r.get('proposal_scope') or {}).get('department') if isinstance(r.get('proposal_scope'), dict) else None),
        purpose=str(r.get('why') or '')[:240], why=str(r.get('why') or '')[:240], source_text=str(r.get('source') or '')[:240],
        version=str(terms.get('version') or ''), access=str(terms.get('access') or ''),
        cost=terms.get('cost'), state=state, capability_status=status, decision=decision,
        status_label=('Waiting for your decision' if decision == 'operator' else 'With the lead' if decision == 'lead' else _STATE_LABEL.get(state, str(status))),
        next_action=nxt, matches=matches, selected=None, ambiguous=False, findings=None, terms=None,
        terms_digest=None, approval=None, approval_valid=None, destination=((r.get('media') or {}).get('path') if isinstance(r.get('media'), dict) else None),
        blocker=(str(r.get('note') or '')[:200] if status == 'declined' else None), acquisition=len(r.get('acquisition_proposals') or []),
        manager_note=str(r.get('manager_note') or '')[:160], lead_note=str(r.get('lead_note') or '')[:160],
        operator_note=str(r.get('operator_note') or '')[:160], note=str(r.get('note') or '')[:200],
        replan_ref=str(rid)[:8], created=r.get('created'), updated=r.get('ended') or r.get('escalated') or r.get('created'))


def _view(rec):
    """Bounded uniform row for one unified tool request."""
    approval = rec.get('approval') if isinstance(rec.get('approval'), dict) else None
    terms = rec.get('terms') if isinstance(rec.get('terms'), dict) else {}
    state = rec.get('state')
    valid = None
    if approval is not None:
        valid = approval.get('terms_digest') == rec.get('terms_digest') == digest(terms)
    nxt = rec.get('next_action') if isinstance(rec.get('next_action'), dict) else {}
    decision = 'operator' if state in ('needs_choice', 'needs_approval', 'approved', 'manual') else (
        'lead' if state == 'proposed' else None)
    tasks = list(rec.get('tasks') or [])
    return dict(
        id=rec.get('id'), source='tool', capability_request=rec.get('capability_request'), short=str(rec.get('id') or '')[:12],
        ref=str(rec.get('id') or ''), name=rec.get('name'), kind=rec.get('kind') or 'software', origin=rec.get('origin', 'tools'),
        requested_by=rec.get('requested_by') or rec.get('origin') or 'operator', requested_by_kind=(
            'manager' if str(rec.get('requested_by') or '').startswith('manager:') else str(rec.get('requested_by') or rec.get('origin') or 'operator')),
        tasks=tasks, department=rec.get('department'),
        purpose=str(rec.get('why') or '')[:400], why=str(rec.get('why') or '')[:400],
        source_text=str(rec.get('source_text') or rec.get('source') or '')[:300],
        version=str(rec.get('version') or ''), access=str(rec.get('access') or ''), cost=rec.get('cost'),
        state=state, decision=decision, status_label=_STATE_LABEL.get(state, str(state)),
        next_action=dict(nxt), matches=list(rec.get('matches') or [])[:MAX_MATCHES], selected=rec.get('selected'),
        ambiguous=bool(rec.get('ambiguous')), findings=rec.get('findings'), terms=terms, terms_digest=rec.get('terms_digest'),
        approval=approval, approval_valid=valid, destination=rec.get('destination'),
        blocker=(str(rec.get('blocker') or '')[:240] or None) if state == 'refused' else None,
        acquisition=None, manager_note='', lead_note='', operator_note=str(rec.get('operator_note') or '')[:400], note=str(rec.get('note') or '')[:200],
        replan_ref=(tasks[0] if tasks else None), created=rec.get('created'), updated=rec.get('updated'),
        entry_id=rec.get('entry_id'), copies=len(rec.get('copies') or []))


def _derived_declined_blockers(s):
    reqs = capabilities.view(s).get('requests', {})
    rows = []
    for rid, r in reqs.items():
        if r.get('status') != 'declined':
            continue
        terms = r.get('proposal_terms') if isinstance(r.get('proposal_terms'), dict) else {}
        proposed_by = r.get('proposed_by') or ((r.get('proposal') or {}).get('by') if isinstance(r.get('proposal'), dict) else None)
        origin = 'manager:' + str(proposed_by) if proposed_by and not str(proposed_by).startswith(('manager:', 'lead', 'worker')) else str(proposed_by or r.get('role') or 'worker')
        rows.append(dict(
            id='tb-cap:' + str(rid)[:8], created=r.get('ended') or r.get('created'), last_at=r.get('ended') or r.get('created'),
            state='refused', capability_request=rid, origin=origin,
            manager=(str(proposed_by)[8:] if str(proposed_by or '').startswith('manager:') else None),
            department=((r.get('proposal_scope') or {}).get('department') if isinstance(r.get('proposal_scope'), dict) else None),
            kind=r.get('kind'), name=r.get('name'), source=str(r.get('source') or '')[:240],
            version=str(terms.get('version') or ''), reason=str(r.get('note') or 'Refused')[:300], count=1,
            dedupe_key=_blocker_key(origin, r.get('kind'), r.get('name'), r.get('source'), terms.get('version')),
            suggestions=_suggestions(None, s, None, r), tasks=list(r.get('tasks') or [])))
    return rows


def blockers(s):
    """Read-only list of refused tool blockers (recorded plus derived declines), deduplicated."""
    reqs, recorded = _tables(s)
    out, keys = [], set()
    for b in recorded:
        if not isinstance(b, dict) or b.get('state') != 'refused':
            continue
        key = b.get('dedupe_key') or b.get('id')
        if key in keys:
            continue
        keys.add(key)
        out.append(dict(b))
    for b in _derived_declined_blockers(s):
        key = b.get('dedupe_key')
        if key in keys:
            continue
        keys.add(key)
        out.append(b)
    out.sort(key=lambda b: (-(b.get('last_at') or 0), str(b.get('id'))))
    return out[:MAX_BLOCKERS]


def summary(store, s, *, limit=12):
    """Bounded read-only request-center view for the Tools page / lead chat."""
    require(type(limit) is int and 1 <= limit <= 50, 'limit must be 1-50')
    reqs, _ = _tables(s)
    linked = {rec.get('capability_request') for rec in reqs.values() if isinstance(rec, dict) and rec.get('capability_request')}
    rows = [_view(rec) for rec in reqs.values() if isinstance(rec, dict)]
    for rid, r in capabilities.view(s).get('requests', {}).items():
        if rid in linked or not isinstance(r, dict):
            continue
        rows.append(_cap_row(r, s, store))
    rows.sort(key=lambda r: (_RANK.get(r['state'], 12), -(r.get('updated') or r.get('created') or 0), str(r.get('name') or '')))
    try:
        tv = tool_view.summary(store, s, limit=24) if store is not None else tool_view.summary(None, s, limit=24)
        tools = [dict(id=t['id'], name=t['name'], kind=t['kind'], version=t['version'], state=t['state'],
                      enrolled=not t['discovered'], discovered=bool(t['discovered']), origin=t.get('origin'),
                      commit=t.get('commit'), license=t.get('license'), pinned=t.get('pinned'),
                      operations=list(t.get('operations') or [])[:12], roles=list(t.get('roles') or []),
                      cost=t.get('cost'), data_policy=t.get('data_policy'), destinations=list(t.get('destinations') or [])[:8],
                      tasks=list(t.get('tasks') or [])[:8], uses=t.get('uses', 0), returned_usable=bool(t.get('returned_usable')),
                      restrictions=list(t.get('restrictions') or [])[:4])
                 for t in tv.get('tools', [])][:32]
    except (ValueError, KeyError, TypeError):
        tools = []
    bl = blockers(s)
    shown = rows[:limit]
    return dict(
        revision=digest(s['snapshot']), generated=_now(), requests=shown, tools=tools, blockers=bl[:MAX_BLOCKERS],
        totals=dict(requests=len(rows), needs_decision=sum(1 for r in rows if r.get('decision') == 'operator' and r['state'] in DECISION_STATES),
                    waiting_lead=sum(1 for r in rows if r.get('decision') == 'lead'), blockers=len(bl),
                    tools=sum(1 for t in tools if t['enrolled']), usable=sum(1 for t in tools if t['enrolled'] and t['state'] == 'ok'),
                    available=sum(1 for t in tools if t['discovered'])),
        truncated=len(rows) > limit,
        note=('Read-only request center. Requests come from one recorded source: chat/lead actions and the Tools page '
              '(tool_requests) plus existing capability requests. Approvals are explicit and recorded for exact terms; '
              'nothing here installs, runs or executes a tool, and enrollment is separate from per-call execution approval.'))


def describe(view):
    """Bounded plain text for a request-center view; data only, no side effects."""
    require(isinstance(view, dict) and isinstance(view.get('totals'), dict) and 'requests' in view, 'Supply a request-center view')
    t = view['totals']
    lines = ['Tools request center · input snapshot ' + str(view.get('revision', ''))[:12],
             f"{t.get('requests', 0)} request(s) · {t.get('needs_decision', 0)} need a decision · {t.get('waiting_lead', 0)} with the lead · "
             f"{t.get('blockers', 0)} refused blocker(s) · {t.get('usable', 0)} tool(s) ready to use"]
    for r in view.get('requests', []):
        lines.append(f"Request {r.get('short')} · {r.get('name')} · {r.get('kind')} · {r.get('state')} · {r.get('status_label')}"
                     + (' · from ' + str(r.get('requested_by')) if r.get('requested_by') else ''))
        if r.get('purpose'):
            lines.append('  purpose: ' + str(r['purpose'])[:240])
        if r.get('version') or r.get('source_text'):
            lines.append('  source/version: ' + (str(r.get('version') or '—')) + ' · ' + str(r.get('source_text') or '—')[:200])
        if r.get('access') or r.get('cost') is not None:
            lines.append('  access: ' + str(r.get('access') or '—')[:160] + (' · cost $' + ('%.4f' % r['cost']) if isinstance(r.get('cost'), (int, float)) else ''))
        for m in (r.get('matches') or [])[:6]:
            lines.append(f"  match: {m.get('name')} {m.get('version') or ''} · {m.get('kind')} · {m.get('match')} · {m.get('state')}"
                         + (' · pinned ' + str(m['pinned']) if m.get('pinned') else ''))
        f = r.get('findings')
        if isinstance(f, dict):
            lines.append(f"  scan findings: {f.get('files', 0)} file(s), {f.get('bytes', 0)} bytes, {f.get('binary_count', 0)} binary(ies), "
                         f"{len(f.get('possible_secrets') or [])} possible secret file(s), licenses {', '.join(f.get('licenses') or []) or 'none'}")
        if r.get('approval'):
            a = r['approval']
            lines.append(f"  approval: {a.get('actor')} at {a.get('at')} · terms {str(a.get('terms_digest') or '')[:12]} · version {a.get('version') or '—'}")
        nxt = r.get('next_action') or {}
        if nxt.get('label'):
            lines.append('  next: ' + str(nxt['label'])[:240])
    for b in view.get('blockers', [])[:8]:
        lines.append(f"Blocker {b.get('id')} · {b.get('name')} ({b.get('kind')}) · refused: {b.get('reason')}"
                     + (f" · seen {b.get('count')}x" if b.get('count', 1) > 1 else ''))
    lines.append(str(view.get('note') or ''))
    return '\n'.join(lines)


# ---------------------------------------------------------------- terms / approvals

def _local_terms(entry, access=''):
    src = entry.get('source') if isinstance(entry.get('source'), dict) else {}
    ops = list(entry.get('operations') or [])
    return dict(
        action='enroll_local', kind='local-tool', entry_kind=entry.get('kind'), name=str(entry.get('name') or ''),
        version=str(entry.get('version') or ''), entry_id=entry.get('id'), sha256=entry.get('sha256'),
        path=str(entry.get('path') or ''), source=dict(origin=src.get('origin'), commit=src.get('commit'), license=src.get('license')),
        operations=ops, data_policy=str(entry.get('data_policy') or 'local'), cost=_cost(entry),
        access=access or ('local executable on this computer; enrolled for this project only; per-call approval before any use'))


def _github_download_terms(fields, info, access=''):
    return dict(
        action='download', kind='github-repo', name=f"{info['owner']}/{info['repo']}", url=str(info.get('url') or ''),
        owner=info['owner'], repo=info['repo'], ref=str(info.get('ref') or ''), sha=str(info.get('sha') or ''),
        license=info.get('license'), size_kb=info.get('size_kb'), archived=bool(info.get('archived')),
        access=access or 'downloads the pinned public commit read-only into Formics state for scanning; does not enroll, install or run anything',
        cost=float(fields.get('cost') or 0.0))


def _enroll_repo_terms(rec, entry):
    report = entry.get('report') if isinstance(entry.get('report'), dict) else {}
    src = entry.get('source') if isinstance(entry.get('source'), dict) else {}
    findings = _bounded_findings(report)
    return dict(
        action='enroll_repo', kind='github-repo', name=str(entry.get('name') or ''), entry_id=entry.get('id'),
        entry_kind='repo', url=str(src.get('origin') or ''), commit=str(src.get('commit') or ''), ref=str(src.get('ref') or ''),
        license=src.get('license'), version=str(entry.get('version') or ''), manifest_sha256=entry.get('sha256'),
        findings_digest=digest(findings), files=findings.get('files', 0), bytes=findings.get('bytes', 0),
        access=str(rec.get('access') or 'read-only repository reference in Formics state for hads_repo_read; no execution, build or install; no files copied into the project tree'),
        cost=float(rec.get('cost') or 0.0))


def _mcp_terms(rec):
    spec = rec.get('mcp') if isinstance(rec.get('mcp'), dict) else {}
    name = str(rec.get('name') or '')
    return dict(
        action='enroll_mcp', kind='mcp-server', name=name, path=str(spec.get('command') or ''),
        sha256=spec.get('sha256'), arguments=list(spec.get('arguments') or []), operations=list(spec.get('operations') or []),
        data_policy=str(spec.get('data_policy') or 'local'), cost=float(spec.get('cost') or 0.0), timeout=spec.get('timeout', 120),
        access=str(rec.get('access') or ('local stdio tool server on this computer; allowlisted operations: '
                                         + ', '.join(spec.get('operations') or []) + '; per-call approval before any call')))


def _installer_terms(rec, path, sha, size):
    return dict(action='manual_install', kind='installer', name=str(rec.get('name') or ''), path=str(path), sha256=sha,
                size=size, cost=float(rec.get('cost') or 0.0),
                access=str(rec.get('access') or 'operator runs the installer manually; Formics never launches installers; scan and enrollment are separate decisions'))


def _bounded_findings(report):
    report = report if isinstance(report, dict) else {}
    return dict(files=int(report.get('files') or 0), bytes=int(report.get('bytes') or 0),
                languages={str(k)[:24]: int(v) for k, v in list((report.get('languages') or {}).items())[:8]},
                licenses=[str(x)[:120] for x in (report.get('licenses') or [])[:10]],
                binaries=[str(x)[:120] for x in (report.get('binaries') or [])[:12]],
                binary_count=int(report.get('binary_count') or 0),
                build_scripts=[str(x)[:120] for x in (report.get('build_scripts') or [])[:12]],
                possible_secrets=[str(x)[:120] for x in (report.get('possible_secrets') or [])[:12]],
                submodules=bool(report.get('submodules')))


def _approval_content(rec):
    terms = rec.get('terms') if isinstance(rec.get('terms'), dict) else {}
    lines = [f"Request: {rec.get('name')}  ({rec.get('kind')})", f"Action: {terms.get('action')}",
             f"Purpose: {str(rec.get('why') or '')[:400]}"]
    if terms.get('action') == 'enroll_local':
        lines += [f"Tool: {terms.get('name')} {terms.get('version') or '(version unknown)'}",
                  f"Executable: {terms.get('path')}", f"Pinned SHA-256: {terms.get('sha256')}",
                  f"Operations allowlisted: {', '.join(terms.get('operations') or []) or 'none'}",
                  f"Data policy: {terms.get('data_policy')}",
                  f"Cost per call: {('$%.4f' % terms['cost']) if isinstance(terms.get('cost'), (int, float)) else 'not recorded'}",
                  "Nothing is executed or charged by enrolling; every use still needs per-call approval."]
    elif terms.get('action') == 'download':
        lines += [f"Public repository: {terms.get('name')}  ({terms.get('url')})",
                  f"Pinned revision: {terms.get('ref')} -> commit {terms.get('sha')}",
                  f"License: {terms.get('license') or 'unknown'}   Size: {terms.get('size_kb') if terms.get('size_kb') is not None else '?'} KB"
                  + ('   ARCHIVED' if terms.get('archived') else ''),
                  "Downloads that exact commit into Formics' read-only vendor state and scans it. Nothing is executed, installed, enrolled or copied into the project tree; scan findings are shown before a separate approval to use the source."]
    elif terms.get('action') == 'enroll_repo':
        f = rec.get('findings') if isinstance(rec.get('findings'), dict) else {}
        lines += [f"Repository: {terms.get('name')} @ commit {terms.get('commit')}  (license: {terms.get('license') or 'unknown'})",
                  f"Scan: {f.get('files', 0)} file(s), {f.get('bytes', 0)} bytes, {f.get('binary_count', 0)} binary file(s), "
                  f"build scripts: {', '.join(f.get('build_scripts') or []) or 'none'}, "
                  f"possible secret-named files: {', '.join(f.get('possible_secrets') or []) or 'none'}",
                  "Approve this scanned source for project use as a READ-ONLY repository reference (hads_repo_read). "
                  "No build/install runs and nothing is copied into the project tree."]
    elif terms.get('action') == 'enroll_mcp':
        lines += [f"Server: {terms.get('name')}  ({terms.get('path')})", f"Pinned SHA-256: {terms.get('sha256')}",
                  f"Fixed arguments: {terms.get('arguments')}", f"Allowlisted operations: {', '.join(terms.get('operations') or [])}",
                  f"Data policy: {terms.get('data_policy')}   Cost per call: ${float(terms.get('cost') or 0):.4f}   Timeout: {terms.get('timeout')}s",
                  "Enrollment registers the server; it is started only by existing per-call approval paths, never here."]
    elif terms.get('action') == 'manual_install':
        lines += [f"Installer: {terms.get('path')}  ({terms.get('size')} bytes)", f"SHA-256: {terms.get('sha256')}",
                  "Formics never launches installers. Approval only acknowledges this source; you run it yourself, then use Look on this PC."]
    lines.append('')
    lines.append('Nothing is installed, launched, executed or charged by this approval. Decline to record a refused tool blocker.')
    return '\n'.join(lines), terms


def _approval_heading(rec):
    terms = rec.get('terms') if isinstance(rec.get('terms'), dict) else {}
    return {'enroll_local': ('Approval needed: enroll local tool', 'Enroll tool'),
            'download': ('Approval needed: download pinned public source', 'Download'),
            'enroll_repo': ('Approval needed: use scanned source in project', 'Approve source'),
            'enroll_mcp': ('Approval needed: enroll MCP tool server', 'Enroll server'),
            'manual_install': ('Approval needed: installer source', 'Acknowledge')}.get(
                terms.get('action'), ('Approval needed: tool request', 'Approve'))


def _changed_fields(old, new):
    out = []
    for key in sorted(set(old) | set(new)):
        if old.get(key) != new.get(key):
            out.append(key)
    return out


# ---------------------------------------------------------------- request preparation

def _base_fields(args):
    """Validate request fields from args; returns clean dict (only provided fields)."""
    require(isinstance(args, dict), 'Supply a tool request')
    extra = {'request', 'match', 'ref', 'command', 'arguments', 'operations', 'data_policy', 'timeout'} if args else set()
    require(set(args) <= set(REQUEST_FIELDS) | extra, 'Unknown tool request field')
    out = {}
    if 'kind' in args:
        kind = args['kind']
        require(isinstance(kind, str) and kind in capabilities.KINDS, 'Invalid tool kind')
        out['kind'] = kind
    if 'name' in args:
        v = args['name']
        require(isinstance(v, str) and 0 < len(v.strip()) <= 120, 'Supply a tool name (1-120 characters)')
        out['name'] = safe(v.strip())
    if 'why' in args:
        out['why'] = _text(args['why'], 2000, 'why', True)
    if 'source' in args:
        out['source'] = _text(args['source'], 400, 'source')
    if 'version' in args:
        out['version'] = _text(args['version'], 60, 'version')
    if 'access' in args:
        out['access'] = _text(args['access'], 200, 'access')
    if 'cost' in args:
        c = args['cost']
        require(c is None or (isinstance(c, (int, float)) and not isinstance(c, bool) and 0 <= c <= 5), 'cost must be 0-5 USD')
        out['cost'] = None if c is None else float(c)
    if 'tasks' in args:
        v = args['tasks']
        require(isinstance(v, list) and len(v) <= 20 and all(isinstance(x, str) and 0 < len(x) <= 60 for x in v), 'tasks: up to 20 task ids')
        out['tasks'] = list(dict.fromkeys(v))
    if 'department' in args:
        out['department'] = _text(args['department'], 80, 'department')
    return out


def _clean_extra(args):
    """Validate optional prepare-only fields (MCP command/arguments/operations, installer path)."""
    out = {}
    if args.get('match') is not None:
        require(isinstance(args['match'], str) and 0 < len(args['match']) <= 100, 'match: supply a catalog entry id')
        out['match'] = args['match'].strip()
    if args.get('ref') is not None:
        require(isinstance(args['ref'], str) and 0 < len(args['ref']) <= 200, 'ref: branch, tag or commit')
        out['ref'] = args['ref'].strip()
    if args.get('command') is not None:
        out['command'] = _text(args['command'], 400, 'command', True)
    if args.get('arguments') is not None:
        v = args['arguments']
        require(isinstance(v, list) and len(v) <= 16 and all(isinstance(a, str) and len(a) <= 400 for a in v), 'arguments: up to 16 fixed arguments')
        safe(' '.join(v))
        out['arguments'] = list(v)
    if args.get('operations') is not None:
        v = args['operations']
        require(isinstance(v, list) and 1 <= len(v) <= 32 and all(isinstance(o, str) and re.fullmatch(r'[\w.-]{1,64}', o) for o in v), 'operations: 1-32 tool names')
        out['operations'] = list(v)
    if args.get('data_policy') is not None:
        out['data_policy'] = _text(args['data_policy'], 200, 'data_policy', True)
    if args.get('timeout') is not None:
        t = args['timeout']
        require(isinstance(t, int) and not isinstance(t, bool) and 5 <= t <= 900, 'timeout: 5-900 seconds')
        out['timeout'] = t
    return out


def _signature(fields):
    return (str(fields.get('kind') or 'software').casefold(), str(fields.get('name') or '').casefold(),
            str(fields.get('source') or '').strip().casefold(), str(fields.get('version') or '').strip().casefold(),
            str(fields.get('access') or '').strip().casefold(),
            (round(float(fields['cost']), 6) if isinstance(fields.get('cost'), (int, float)) else None))


def _prepare_github(store, s, fields, args):
    url = str(fields.get('source') or '').strip()
    require(url, 'A repository request needs its public GitHub source address')
    owner, repo, in_url = fetch.parse(url)
    ref = args.get('ref') or (fields.get('version') or None) or in_url
    try:
        info = fetch.resolve(url, ref)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError('Repository could not be resolved from GitHub (' + type(exc).__name__ + ')') from None
    terms = _github_download_terms(fields, info, fields.get('access') or '')
    matches = []
    src_line = f"{info['url']}  ·  {info['ref']} → {info['sha'][:12]}  ·  license {info.get('license') or 'unknown'}  ·  size {info.get('size_kb') if info.get('size_kb') is not None else '?'} KB"
    selected = dict(id=str(info['url']), name=f"{info['owner']}/{info['repo']}", kind='repo', family='repo',
                    version=str(info['sha']), match='exact', state='public-github', pinned=str(info['sha'])[:12],
                    sha256=None, path=str(info['url']), source=dict(origin=info['url'], commit=info['sha'], license=info.get('license')),
                    operations=[], cost=None, data_policy='local', ref=info.get('ref'), size_kb=info.get('size_kb'))
    return dict(status='needs_approval', matches=matches, selected=selected, ambiguous=False, source_info=dict(
        owner=info['owner'], repo=info['repo'], ref=info['ref'], sha=info['sha'], url=info['url'], size_kb=info.get('size_kb'),
        license=info.get('license'), archived=bool(info.get('archived')), description=str(info.get('description') or '')[:300]),
        source_text=src_line, version=str(info['sha']), findings=None, terms=terms,
        next_action={'kind': 'approve_download', 'label': 'Review pinned commit/license/size, then approve download'})


def _lookup_entry(store, s, entry_id):
    enrolled = capabilities.view(s).get('enrolled', {})
    e = enrolled.get(entry_id)
    if isinstance(e, dict):
        return dict(e), ('enrolled' if capabilities.health(s).get(entry_id) == 'ok' else 'changed')
    if store is not None:
        try:
            for e in capabilities.local_catalog(store):
                if e.get('id') == entry_id:
                    return dict(e), 'available'
        except (OSError, ValueError, TypeError, KeyError):
            pass
    return None, None


def _prepare_local(store, s, fields, args):
    name, kind = fields['name'], fields.get('kind', 'software')
    match_id = args.get('match')
    matches = _local_matches(store, s, name, kind)
    entry, state = _lookup_entry(store, s, match_id) if match_id else (None, None)
    selected = None
    if match_id:
        if entry is None:
            return dict(status='needs_choice', matches=matches, selected=None, ambiguous=True, terms=None,
                        next_action={'kind': 'choose_match', 'label': 'That match is no longer in the catalog; choose again or scan'})
        selected = next((m for m in matches if m['id'] == match_id), None) or _match_row(entry, capabilities.match({'name': name}, entry), state)
    else:
        chosen, ambiguous, note = _choose(matches)
        if chosen is None:
            return dict(status='needs_choice', matches=matches, selected=None, ambiguous=True, terms=None,
                        next_action={'kind': 'choose_match', 'label': note + ' — choose which tool this request means'})
        entry, state = _lookup_entry(store, s, chosen['id'])
        selected = chosen
        if entry is None:
            return dict(status='needs_choice', matches=matches, selected=None, ambiguous=True, terms=None,
                        next_action={'kind': 'choose_match', 'label': 'The matched tool disappeared from the catalog; scan again'})
    if state == 'enrolled':
        return dict(status='already_enrolled', matches=matches, selected=selected, ambiguous=False, terms=None,
                    result=dict(entry_id=entry.get('id'), name=entry.get('name'), version=str(entry.get('version') or ''), already_enrolled=True),
                    next_action={'kind': 'done', 'label': 'Already enrolled and healthy; it is available to agents (execution still needs per-call approval)'})
    if state == 'changed':
        return dict(status='changed', matches=matches, selected=selected, ambiguous=False, terms=None,
                    next_action={'kind': 'rescan', 'label': 'The enrolled tool changed; remove or re-scan and re-enroll it before approving'})
    path = Path(str(entry.get('path') or ''))
    try:
        ok = path.is_file() and entry.get('sha256') and file_hash(path) == entry.get('sha256')
    except OSError:
        ok = False
    if not ok:
        return dict(status='changed', matches=matches, selected=selected, ambiguous=False, terms=None,
                    next_action={'kind': 'rescan', 'label': 'The catalog entry changed since it was scanned; use Look on this PC again'})
    terms = _local_terms(entry, fields.get('access') or '')
    return dict(status='needs_approval', matches=matches, selected=selected, ambiguous=False, terms=terms,
                findings=None, source_text=f"{entry.get('name')} {entry.get('version') or ''} · {entry.get('path')} · pinned {str(entry.get('sha256') or '')[:12]}",
                version=str(entry.get('version') or ''), entry_id=entry.get('id'),
                next_action={'kind': 'approve_enroll', 'label': 'Review pinned source, version, operations, access and cost; approve enrollment'})


def _prepare_mcp(store, s, fields, args):
    name = fields['name']
    require(re.fullmatch(r'[A-Za-z0-9 ._()+-]{1,60}', name or ''), 'Name: 1-60 letters, digits and simple punctuation')
    command = args.get('command') or (fields.get('source') if str(fields.get('source') or '').strip() else '')
    require(isinstance(command, str) and command.strip(), 'An MCP server request needs the local server executable path')
    p = Path(command).expanduser()
    require(p.is_absolute() and p.is_file(), 'Choose the server executable (absolute local path)')
    args_list = list(args.get('arguments') or [])
    operations = list(args.get('operations') or [])
    require(operations, 'Specify the allowlisted operations for this MCP server')
    data_policy = args.get('data_policy') or 'local'
    cost = fields.get('cost')
    cost = float(cost) if isinstance(cost, (int, float)) else 0.0
    timeout = args.get('timeout', 120)
    sha = file_hash(p)
    rec_view = dict(name=name, kind='mcp-server', why=fields.get('why', ''), access=fields.get('access') or '', cost=cost,
                    mcp=dict(command=str(p), sha256=sha, arguments=args_list, operations=operations,
                             data_policy=data_policy, cost=cost, timeout=timeout))
    terms = _mcp_terms(rec_view)
    src_line = f"{name} · {p} · pinned {sha[:12]} · operations {', '.join(operations)} · data {data_policy} · cost ${cost:.4f}/call"
    selected = dict(id='mcp:' + sha[:10], name=name, kind='mcp-stdio', family='mcp', version='', match='exact', state='local-server',
                    pinned=sha[:12], sha256=sha, path=str(p), source={}, operations=operations, cost=cost, data_policy=data_policy)
    return dict(status='needs_approval', matches=[], selected=selected, ambiguous=False, terms=terms, findings=None,
                source_text=src_line, version='', mcp=rec_view['mcp'],
                next_action={'kind': 'approve_enroll_mcp', 'label': 'Review the local server executable, pinned hash, allowlisted operations and data policy; approve enrollment'})


def _prepare_installer(store, s, fields, args):
    source = str(fields.get('source') or '').strip()
    require(source, 'An installer request needs the local installer path as its source')
    p = Path(source).expanduser()
    require(p.is_absolute() and p.is_file(), 'Installer source must be an existing local installer file on this computer')
    require(p.suffix.lower() in ('.exe', '.msi', '.msix', '.appx'), 'Installer must be a local .exe, .msi, .msix or .appx file')
    sha = file_hash(p)
    size = p.stat().st_size
    rec_view = dict(name=fields['name'], why=fields.get('why', ''), access=fields.get('access') or '', cost=fields.get('cost') or 0.0)
    terms = _installer_terms(rec_view, p, sha, size)
    selected = dict(id='installer:' + sha[:10], name=fields['name'], kind='installer', family='installer', version='', match='exact',
                    state='local-installer', pinned=sha[:12], sha256=sha, path=str(p), source={}, operations=[], cost=float(fields.get('cost') or 0.0),
                    data_policy='local')
    return dict(status='needs_approval', matches=[], selected=selected, ambiguous=False, terms=terms, findings=None,
                source_text=f"{p.name} · {size} bytes · SHA-256 {sha[:12]} · operator-run installer only",
                version='', next_action={'kind': 'approve_manual_install', 'label': 'Review the installer source; approval never launches it — you run it yourself'})


def _prepare(store, s, fields, args):
    kind = fields.get('kind') or 'software'
    source = str(fields.get('source') or '').strip()
    if kind in ('repo', 'github-repo') or (source.lower().startswith('http://') or source.lower().startswith('https://')):
        return _prepare_github(store, s, fields, args)
    if kind == 'mcp-server':
        return _prepare_mcp(store, s, fields, args)
    if kind == 'installer':
        return _prepare_installer(store, s, fields, args)
    return _prepare_local(store, s, fields, args)


def prepare_acquisition(store, s, args, *, actor='operator'):
    """Prepare the exact acquisition terms for one recorded request (no install/download yet).

    For a new request pass request fields (kind/name/why/source/version/access/cost/tasks) and
    optionally match/ref/command/arguments/operations/data_policy/timeout. Existing unified or
    capability requests are addressed with ``request=<id/prefix>``. A GitHub source is resolved
    (pinned commit/license/size) but not downloaded; a local tool is matched against the catalog
    (one exact match favored, ambiguous matches require an explicit choice). Returns a bounded
    status dict; the recorded request is then ``needs_approval``, ``needs_choice``, ``completed``
    (already enrolled) or ``proposed``/``unavailable``.
    """
    require(isinstance(args, dict), 'Supply a tool request')
    _require_authority(s, actor)
    fields = _base_fields({k: v for k, v in args.items() if k in REQUEST_FIELDS})
    extra = _clean_extra({k: v for k, v in args.items() if k in ('match', 'ref', 'command', 'arguments', 'operations', 'data_policy', 'timeout')})
    edit_actor = actor
    existing = None
    if args.get('request'):
        existing = _find(s, args['request'])
        rid = existing['id']
        merged = {k: existing.get(k) for k in ('kind', 'name', 'why', 'source', 'version', 'access', 'cost', 'tasks', 'department')}
        merged.update(fields)
        # an existing capability request can be materialized as a unified request
        cap_link = None
    else:
        rid = None
        merged = dict(fields)
        cap_link = None
    require(merged.get('name'), 'Supply a tool name')
    require(merged.get('why'), 'Supply why the tool is needed')
    merged.setdefault('kind', 'software')
    prep = _prepare(store, s, merged, extra)
    now_ts = _now()
    with store.edit({'tool_request': str(merged['name'])[:60]}, edit_actor, acquire=True) as now:
        if actor == 'lead':
            require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
            require(_lead_on(now), 'Enable lead tools in Settings first')
        reqs = now.setdefault('tool_requests', {})
        if not isinstance(reqs, dict):
            raise ValueError('tool_requests state is not a mapping')
        rec = reqs.get(rid) if rid else None
        if rec is None and rid is None:
            # dedupe against open unified requests with the same signature and requester
            for k, r in reqs.items():
                if (isinstance(r, dict) and r.get('state') not in TERMINAL_STATES and r.get('origin') == ('lead' if actor == 'lead' else 'tools')
                        and _signature(r) == _signature(merged)):
                    rec = r
                    rid = k
                    break
        if rec is None:
            if len(reqs) >= MAX_REQUESTS:
                for k in sorted((k for k, r in reqs.items() if isinstance(r, dict) and r.get('state') in TERMINAL_STATES),
                                key=lambda k: reqs[k].get('updated') or reqs[k].get('created') or 0):
                    reqs.pop(k, None)
                    if len(reqs) < MAX_REQUESTS:
                        break
            require(len(reqs) < MAX_REQUESTS, 'Too many tool requests; resolve or cancel older ones first')
            rid = 'tr-' + uid()[:10]
            rec = dict(id=rid, created=now_ts, updated=now_ts, origin=('lead' if actor == 'lead' else 'tools'),
                       requested_by=('lead' if actor == 'lead' else 'operator'), requested_by_kind=('lead' if actor == 'lead' else 'operator'),
                       capability_request=cap_link, history=[], searches=0)
            reqs[rid] = rec
        for k in ('kind', 'name', 'why', 'source', 'version', 'access', 'cost', 'tasks', 'department'):
            if k in merged:
                rec[k] = merged[k]
        rec['updated'] = now_ts
        rec['matches'] = prep.get('matches') or []
        rec['selected'] = prep.get('selected')
        rec['ambiguous'] = bool(prep.get('ambiguous'))
        rec['approval'] = None
        rec['terms_digest'] = None
        rec['terms'] = prep.get('terms')
        if prep.get('terms') is not None:
            rec['terms_digest'] = digest(prep['terms'])
        if prep.get('source_info') is not None:
            rec['source_info'] = prep['source_info']
        if prep.get('findings') is not None:
            rec['findings'] = prep['findings']
        if prep.get('mcp') is not None:
            rec['mcp'] = prep['mcp']
        if prep.get('source_text'):
            rec['source_text'] = prep['source_text']
        if prep.get('version'):
            rec['version'] = prep['version']
        if prep.get('entry_id'):
            rec['entry_id'] = prep['entry_id']
        state = {'needs_approval': 'needs_approval', 'needs_choice': 'needs_choice', 'already_enrolled': 'completed',
                 'changed': 'needs_choice'}.get(prep.get('status'), 'proposed')
        rec['state'] = state
        rec['next_action'] = prep.get('next_action') or {}
        rec['blocker'] = None
        if prep.get('result'):
            rec['result'] = prep['result']
        _hist(rec, actor, 'prepared: ' + str(prep.get('status')) + ' · ' + str((prep.get('next_action') or {}).get('label', ''))[:160], now_ts)
    return dict(status=prep.get('status'), id=rid, request_id=rid, terms_digest=digest(prep['terms']) if prep.get('terms') is not None else None,
                next_action=prep.get('next_action'), matches=prep.get('matches') or [], selected=prep.get('selected'),
                ambiguous=bool(prep.get('ambiguous')), findings=prep.get('findings'), entry_id=prep.get('entry_id'),
                request=_view(rec))


def prepare_capability_request(store, s, cap_ref, args=None, *, actor='operator'):
    """Prepare a source/match for an existing capability request (recorded by chat/worker/manager)."""
    require(isinstance(args or {}, dict), 'Supply options')
    rid, r = _find_cap(s, cap_ref)
    fields = dict(name=r.get('name'), kind=r.get('kind', 'software'), why=r.get('why', ''), source=r.get('source', ''),
                  tasks=list(r.get('tasks') or []))
    terms = r.get('proposal_terms') if isinstance(r.get('proposal_terms'), dict) else {}
    for k in ('version', 'access', 'cost'):
        if terms.get(k) not in (None, ''):
            fields[k] = terms[k]
    if r.get('manager_note') and not fields.get('why'):
        fields['why'] = r.get('manager_note')
    merged = dict(fields)
    merged.update(_base_fields({k: v for k, v in (args or {}).items() if k in REQUEST_FIELDS}))
    extra = _clean_extra({k: v for k, v in (args or {}).items() if k in ('match', 'ref', 'command', 'arguments', 'operations', 'data_policy', 'timeout')})
    _require_authority(s, actor)
    prep = _prepare(store, s, merged, extra)
    now_ts = _now()
    with store.edit({'tool_request': str(merged['name'])[:60]}, actor, acquire=True) as now:
        if actor == 'lead':
            require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
            require(_lead_on(now), 'Enable lead tools in Settings first')
        cr = capabilities.view(now).get('requests', {}).get(rid)
        require(cr is not None and cr.get('status') in ('open', 'escalated'), 'Capability request is no longer open')
        reqs = now.setdefault('tool_requests', {})
        existing = next((x for x in reqs.values() if isinstance(x, dict) and x.get('capability_request') == rid
                         and x.get('state') not in TERMINAL_STATES), None)
        if existing is not None:
            rec = existing
        else:
            if len(reqs) >= MAX_REQUESTS:
                for k in sorted((k for k, x in reqs.items() if isinstance(x, dict) and x.get('state') in TERMINAL_STATES),
                                key=lambda k: reqs[k].get('updated') or reqs[k].get('created') or 0):
                    reqs.pop(k, None)
                    if len(reqs) < MAX_REQUESTS:
                        break
            require(len(reqs) < MAX_REQUESTS, 'Too many tool requests; resolve or cancel older ones first')
            rec = dict(id='tr-' + uid()[:10], created=now_ts, updated=now_ts, origin=(
                'manager' if str(cr.get('proposed_by') or '').startswith('manager:') else ('lead' if cr.get('role') == 'lead' or cr.get('proposed_by') == 'lead' else 'worker')),
                requested_by=str(cr.get('proposed_by') or cr.get('role') or 'worker'), capability_request=rid, history=[])
            reqs[rec['id']] = rec
        for k in ('kind', 'name', 'why', 'source', 'version', 'access', 'cost', 'tasks', 'department'):
            if k in merged:
                rec[k] = merged[k]
        rec.update(updated=now_ts, matches=prep.get('matches') or [], selected=prep.get('selected'),
                   ambiguous=bool(prep.get('ambiguous')), approval=None, terms=prep.get('terms'),
                   terms_digest=digest(prep['terms']) if prep.get('terms') is not None else None,
                   next_action=prep.get('next_action') or {}, blocker=None)
        if prep.get('source_info') is not None:
            rec['source_info'] = prep['source_info']
        if prep.get('findings') is not None:
            rec['findings'] = prep['findings']
        if prep.get('mcp') is not None:
            rec['mcp'] = prep['mcp']
        if prep.get('source_text'):
            rec['source_text'] = prep['source_text']
        if prep.get('version'):
            rec['version'] = prep['version']
        if prep.get('entry_id'):
            rec['entry_id'] = prep['entry_id']
        rec['state'] = {'needs_approval': 'needs_approval', 'needs_choice': 'needs_choice',
                        'already_enrolled': 'completed', 'changed': 'needs_choice'}.get(prep.get('status'), 'proposed')
        if prep.get('result'):
            rec['result'] = prep['result']
        _hist(rec, actor, 'prepared for capability request ' + rid[:8] + ': ' + str(prep.get('status')), now_ts)
    return dict(status=prep.get('status'), id=rec['id'], request_id=rec['id'], capability_request=rid,
                terms_digest=rec.get('terms_digest'), next_action=prep.get('next_action'),
                matches=prep.get('matches') or [], selected=prep.get('selected'), ambiguous=bool(prep.get('ambiguous')),
                findings=prep.get('findings'), entry_id=prep.get('entry_id'), request=_view(rec))


# ---------------------------------------------------------------- blockers

def _blocker_key(origin, kind, name, source, version, access=None, cost=None):
    return '|'.join(str(x or '').strip().casefold() for x in (origin or 'unknown', kind, name, source, version))


def _suggestions(store, s, manager_id, item, errors=None):
    """Permitted alternative / scoped replan advice for a refusal (read-only)."""
    out = dict(alternatives=[], permitted_tools=[], scoped_replan='', next_action='')
    dep = None
    allowed = None
    if manager_id:
        t = (s.get('tasks') or {}).get(manager_id) or {}
        dep = t.get('department') if isinstance(t.get('department'), dict) else None
        try:
            allowed = departments.allowed_tools(s, t) if dep else None
        except (ValueError, KeyError, TypeError):
            allowed = None
    if allowed is not None:
        out['permitted_tools'] = sorted(allowed)
    name = str((item or {}).get('name') or '')
    kind = (item or {}).get('kind')
    enrolled = capabilities.view(s).get('enrolled', {})
    health = capabilities.health(s)
    for cid, e in enrolled.items():
        if not isinstance(e, dict) or health.get(cid) != 'ok':
            continue
        if allowed is not None and cid not in allowed:
            continue
        if name and capabilities.match({'name': name}, e) in ('exact', 'related'):
            out['alternatives'].append(dict(id=cid, name=e.get('name'), version=str(e.get('version') or ''), kind=e.get('kind'), match=capabilities.match({'name': name}, e)))
    for m in (_local_matches(store, s, name, kind if kind in ('software', 'engine', 'toolchain', 'library') else None, 4) if name else []):
        if allowed is not None and m.get('id') not in allowed and m.get('state') == 'enrolled':
            continue
        out['alternatives'].append(dict(id=m['id'], name=m['name'], version=m['version'], kind=m['kind'], match=m['match'], state=m['state']))
    out['alternatives'] = out['alternatives'][:6]
    if allowed is not None:
        out['scoped_replan'] = ('Keep the affected assignments on the department\'s permitted tools ('
                               + (', '.join(out['permitted_tools']) or 'none currently listed')
                               + ') or ask the lead to amend the department tools envelope; a refused request is not a failed work attempt.')
    else:
        out['scoped_replan'] = 'Re-plan affected work with the tools the project can already use, or ask the lead to amend scope/budget; the refusal is a tool blocker, not a failed work attempt.'
    if errors and 'budget' in str(errors).lower():
        out['scoped_replan'] = ('Ask the lead to amend the department budget, or stay on the department\'s permitted tools ('
                                + (', '.join(out['permitted_tools']) or 'none currently listed')
                                + ') with an already enrolled/cheaper alternative; a refused request is a tool blocker, not a failed work attempt.')
    out['next_action'] = ('Use a permitted alternative and note the choice in the task plan, or request a scoped replan/amendment.'
                          if out['alternatives'] or allowed is not None else 'Ask the lead for a scoped replan with an already-enrolled or cheaper alternative.')
    return out


def _record_blocker(now, key, reason, suggestions, *, manager=None, department=None, kind=None, name=None, source='',
                    version='', origin='unknown', capability_request=None, tasks=None):
    blockers = now.get('tool_blockers')
    if not isinstance(blockers, list):
        blockers = []
        now['tool_blockers'] = blockers
    at = _now()
    for b in blockers:
        if isinstance(b, dict) and b.get('dedupe_key') == key and b.get('state') == 'refused':
            b['count'] = int(b.get('count') or 1) + 1
            b['last_at'] = at
            b['reason'] = str(reason)[:300]
            b['suggestions'] = suggestions
            return b, True
    entry = dict(id='tb-' + uid()[:8], created=at, last_at=at, state='refused', dedupe_key=key, count=1,
                 origin=origin, manager=manager, department=department, kind=kind, name=name, source=str(source or '')[:240],
                 version=str(version or ''), reason=str(reason)[:300], capability_request=capability_request,
                 tasks=list(tasks or [])[:12], suggestions=suggestions)
    blockers.append(entry)
    if len(blockers) > MAX_BLOCKERS:
        del blockers[:len(blockers) - MAX_BLOCKERS]
    return entry, False


def propose_manager_tool(store, manager_id, args):
    """Department-scoped manager proposal for any supported kind (tools, repos, installers, MCP servers).

    Delegates validation/envelope/budget checks to ``capabilities.manager_propose`` and accepts the
    extended proposal fields (source, version, access, cost). A refusal is recorded as a deduplicated
    tool blocker with permitted alternatives/scoped-replan advice and never touches task status,
    attempts or failed-work state. Returns a bounded status dict instead of raising for refusals.
    """
    require(isinstance(args, dict), 'Supply proposal fields: kind, name, why and optionally source, version, access, cost')
    clean = dict(args)
    try:
        rid = capabilities.manager_propose(store, manager_id, clean)
    except ValueError as exc:
        with store.edit({'manager_acquisition': manager_id}, 'controller', acquire=True) as now:
            return _manager_refusal(store, now, manager_id, clean, str(exc))
    return _manager_requested(rid)


def record_manager_tool(store, now, manager_id, args):
    """propose_manager_tool for a caller that already holds the ledger transaction (auto.finish).

    Opening another store.edit there raises "Nested ledger transaction" and strands the call.
    """
    clean = dict(args)
    try:
        return _manager_requested(capabilities.manager_proposal(now, manager_id, clean))
    except ValueError as exc:
        return _manager_refusal(store, now, manager_id, clean, str(exc))


def _manager_requested(rid):
    return dict(status='requested', refused=False, request_id=rid, capability_request=rid,
                note='Recorded as a manager-scoped request routed manager -> lead -> operator. Nothing is acquired, installed or executed.')


def _manager_refusal(store, now, manager_id, clean, reason):
    t = (now.get('tasks') or {}).get(manager_id) or {}
    dep = t.get('department') if isinstance(t.get('department'), dict) else {}
    origin = 'manager:' + str(manager_id)
    key = _blocker_key(origin, clean.get('kind'), clean.get('name'), clean.get('source'), clean.get('version'))
    sugg = _suggestions(store, now, manager_id, clean, errors=reason)
    blocker, deduped = _record_blocker(now, key, reason, sugg, manager=manager_id, department=dep.get('name'),
                                       kind=clean.get('kind') or 'software', name=clean.get('name'),
                                       source=clean.get('source') or '', version=clean.get('version') or '',
                                       origin=origin, tasks=[])
    return dict(status='refused', refused=True, blocker=dict(blocker), deduped=deduped, suggestions=sugg,
                request_id=None, reason=reason[:300], note='Refused proposals are recorded as a tool blocker, not a failed work attempt.')


def note_request(store, ref, note):
    """Operator: leave a note for the lead on an open request without deciding it."""
    note = safe(str(note or '').strip())
    require(note and len(note) <= 2000, 'Write a note of up to 2000 characters')
    with store.edit({'tool_request_note': str(ref)[:80]}, 'operator', acquire=True) as now:
        from . import notices
        r = _find(now, ref)
        require(r.get('state') not in TERMINAL_STATES, 'This request is already closed')
        r.update(operator_note=note, updated=_now())
        _hist(r, 'operator', 'operator note: ' + note[:160])
        notices.add(now, 'capability', f"Tool request {r['id']} ({r.get('name')}): {note[:160]}")


def refuse_request(store, ref, note='', *, actor='operator'):
    """Explicit refusal of a unified or capability request; records a deduplicated tool blocker.

    Capability requests are resolved through the existing authority paths: the lead may decline an
    open request (``capabilities.lead_answer``); the operator may decline an escalated one
    (``capabilities.operator_decide``). Unified tool requests are marked refused in place.
    """
    _require_authority(store.read(), actor)
    s = store.read()
    reqs, _ = _tables(s)
    note = safe(str(note or '').strip())
    rec = None
    if isinstance(ref, str) and ref.strip():
        full = [k for k in reqs if k == ref or (len(ref) >= 4 and k.startswith(ref))]
        if len(full) == 1:
            rec = reqs[full[0]]
    if rec is not None:
        require(rec.get('state') not in ('completed', 'refused', 'cancelled'), 'Request cannot be refused in its current state')
        note = note or 'Refused by ' + actor
        require(len(note) <= 2000, 'note is too long')
        origin = rec.get('origin', 'tools')
        key = _blocker_key(origin, rec.get('kind'), rec.get('name'), rec.get('source'), rec.get('version'), rec.get('access'), rec.get('cost'))
        sugg = _suggestions(store, s, None, rec)
        with store.edit({'tool_request_refuse': rec['id']}, actor, acquire=True) as now:
            r = now['tool_requests'][rec['id']]
            require(r.get('state') not in ('completed', 'cancelled'), 'Request cannot be refused in its current state')
            r.update(state='refused', blocker=note[:240], approval=None, updated=_now(),
                     next_action={'kind': 'blocked', 'label': 'Refused; recorded as a tool blocker'})
            blocker, deduped = _record_blocker(now, key, note, sugg, kind=r.get('kind'), name=r.get('name'), source=r.get('source') or '',
                                               version=r.get('version') or '', origin=origin, tasks=r.get('tasks'))
            _hist(r, actor, 'refused: ' + note[:160])
        return dict(status='refused', id=rec['id'], blocker=dict(blocker), deduped=deduped, suggestions=sugg)
    # capability request path
    rid, r = _find_cap(s, ref)
    note = note or ('Declined by ' + actor + ' in the Tools request center')
    require(len(note) <= 2000, 'note is too long')
    proposed_by = r.get('proposed_by') or ((r.get('proposal') or {}).get('by') if isinstance(r.get('proposal'), dict) else None)
    origin = ('manager:' + str(proposed_by) if proposed_by and not str(proposed_by).startswith(('manager:', 'lead', 'worker'))
              else str(proposed_by or r.get('role') or 'worker'))
    terms = r.get('proposal_terms') if isinstance(r.get('proposal_terms'), dict) else {}
    key = _blocker_key(origin, r.get('kind'), r.get('name'), r.get('source'), terms.get('version'))
    sugg = _suggestions(store, s, (str(proposed_by)[8:] if str(proposed_by or '').startswith('manager:') else None), r)
    if actor == 'lead':
        require(r.get('status') == 'open', 'Only an open request can be declined by the lead')
        capabilities.lead_answer(store, s, dict(request=rid, action='decline', note=note))
    else:
        require(r.get('status') == 'escalated', 'Only a request waiting for the operator can be declined here')
        capabilities.operator_decide(store, rid, 'declined', note)
    with store.edit({'tool_blocker': str(r.get('name'))[:60]}, actor, acquire=True) as now:
        blocker, deduped = _record_blocker(now, key, note, sugg, manager=(str(proposed_by)[8:] if str(proposed_by or '').startswith('manager:') else None),
                                           department=((r.get('proposal_scope') or {}).get('department') if isinstance(r.get('proposal_scope'), dict) else None),
                                           kind=r.get('kind'), name=r.get('name'), source=r.get('source') or '',
                                           version=terms.get('version') or '', origin=origin, capability_request=rid, tasks=r.get('tasks'))
    return dict(status='refused', id=rid, capability_request=rid, blocker=dict(blocker), deduped=deduped, suggestions=sugg)


# ---------------------------------------------------------------- approval / completion

def approve(store, s, rid, *, confirm=None, actor='operator'):
    """Record the operator's explicit approval for the exact prepared terms (one consent prompt).

    ``confirm`` defaults to the trusted local ``consent.review`` window; tests may inject/mock it.
    Only the operator can approve. A declined prompt records a refused tool blocker.
    Returns dict(status='approved'|'declined'|'already_approved'|'needs_choice'|'not_ready', ...).
    """
    require(actor == 'operator', 'Only the operator can approve a tool acquisition')
    rec = _find(s, rid)
    state = rec.get('state')
    if state == 'approved':
        return dict(status='already_approved', id=rec['id'], terms_digest=rec.get('terms_digest'), request=_view(rec))
    if state == 'needs_choice':
        return dict(status='needs_choice', id=rec['id'], matches=rec.get('matches') or [],
                    note='Choose a match first; approval is only for exact prepared terms.', request=_view(rec))
    require(state == 'needs_approval' and isinstance(rec.get('terms'), dict), 'No prepared acquisition is waiting for approval')
    digest_now = digest(rec['terms'])
    require(rec.get('terms_digest') == digest_now, 'Prepared terms are stale; prepare the acquisition again')
    title, label = _approval_heading(rec)
    content, terms = _approval_content(rec)
    confirm = consent.review if confirm is None else confirm
    accepted = bool(confirm(title, 'Review the exact source, version, access and cost. Nothing is installed, launched or executed by approving.', content, label))
    if not accepted:
        s2 = store.read()
        cur = _find(s2, rec['id'])
        if cur.get('state') == 'needs_approval' and cur.get('terms_digest') == digest_now:
            key = _blocker_key(cur.get('origin'), cur.get('kind'), cur.get('name'), cur.get('source'), cur.get('version'))
            sugg = _suggestions(store, s2, None, cur)
            with store.edit({'tool_request_refuse': cur['id']}, 'operator', acquire=True) as now:
                r = now['tool_requests'][cur['id']]
                r.update(state='refused', blocker='Operator declined the approval prompt', approval=None, updated=_now(),
                         next_action={'kind': 'blocked', 'label': 'Refused; recorded as a tool blocker'})
                blocker, deduped = _record_blocker(now, key, 'Operator declined the approval prompt', sugg, kind=r.get('kind'),
                                                   name=r.get('name'), source=r.get('source') or '', version=r.get('version') or '',
                                                   origin=r.get('origin', 'tools'), tasks=r.get('tasks'))
                _hist(r, 'operator', 'approval declined in the consent prompt')
            return dict(status='declined', id=rec['id'], blocker=dict(blocker), deduped=deduped, suggestions=sugg, request=_view(r))
        return dict(status='declined', id=rec['id'], note='Nothing was approved.')
    at = _now()
    with store.edit({'tool_request_approve': rec['id']}, 'operator', acquire=True) as now:
        r = now['tool_requests'][rec['id']]
        require(r.get('terms_digest') == digest_now and r.get('state') in ('needs_approval', 'approved'),
                'Prepared terms changed during approval; nothing was recorded')
        if r.get('state') == 'approved' and (r.get('approval') or {}).get('terms_digest') == digest_now:
            approval = dict(r['approval'])
        else:
            approval = dict(by='operator', actor='operator', at=at, terms_digest=digest_now,
                            version=str(terms.get('version') or terms.get('sha') or terms.get('commit') or ''),
                            action=str(terms.get('action') or ''), terms=json.loads(json.dumps(terms)))
            r.update(approval=approval, state='approved', updated=at,
                     next_action={'kind': 'complete', 'label': 'Approval recorded for these exact terms; complete to apply'})
            _hist(r, 'operator', 'approved ' + str(terms.get('action')) + ' · terms ' + digest_now[:12]
                  + ' · version ' + str(approval['version'])[:40], at)
    return dict(status='approved', id=rec['id'], terms_digest=digest_now, approval=approval,
                next_action={'kind': 'complete', 'label': 'Approval recorded; complete to apply'})


def _current_terms(store, s, rec):
    """Recompute the live terms for a prepared request from recorded sources. Returns (terms, ctx)."""
    terms = rec.get('terms') if isinstance(rec.get('terms'), dict) else {}
    action = terms.get('action')
    if action == 'enroll_local':
        entry, state = _lookup_entry(store, s, rec.get('entry_id') or (rec.get('selected') or {}).get('id'))
        if entry is None:
            return None, dict(error='The catalog entry is no longer available')
        path = Path(str(entry.get('path') or ''))
        try:
            ok = path.is_file() and entry.get('sha256') and file_hash(path) == entry.get('sha256')
        except OSError:
            ok = False
        if not ok:
            return None, dict(error='The tool file changed since it was scanned')
        return _local_terms(entry, rec.get('access') or ''), dict(entry=entry)
    if action == 'download':
        info0 = rec.get('source_info') if isinstance(rec.get('source_info'), dict) else {}
        try:
            info = fetch.resolve(str(terms.get('url') or ''), info0.get('ref'))
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError('Repository could not be resolved from GitHub (' + type(exc).__name__ + ')') from None
        fields = dict(cost=rec.get('cost'), access=rec.get('access') or '')
        return _github_download_terms(fields, info, rec.get('access') or ''), dict(info=info)
    if action == 'enroll_repo':
        entry_id = rec.get('entry_id')
        entry = None
        try:
            entry = capabilities.load_catalog(store.folder.parent).get('items', {}).get(entry_id)
        except (OSError, ValueError, TypeError, KeyError):
            entry = None
        if not isinstance(entry, dict):
            return None, dict(error='The downloaded source is no longer recorded in the catalog')
        try:
            if entry.get('sha256') != file_hash(Path(entry['path'])):
                return None, dict(error='The downloaded source manifest changed since scanning')
        except (OSError, KeyError, TypeError):
            return None, dict(error='The downloaded source manifest is unreadable')
        return _enroll_repo_terms(rec, entry), dict(entry=entry)
    if action == 'enroll_mcp':
        spec = rec.get('mcp') if isinstance(rec.get('mcp'), dict) else {}
        p = Path(str(spec.get('command') or ''))
        try:
            sha = file_hash(p) if p.is_file() else None
        except OSError:
            sha = None
        if not sha or sha != spec.get('sha256'):
            return None, dict(error='The MCP server executable changed or is missing')
        return _mcp_terms(rec), dict(mcp=spec)
    if action == 'manual_install':
        info0 = rec.get('selected') if isinstance(rec.get('selected'), dict) else {}
        p = Path(str(info0.get('path') or ''))
        try:
            sha = file_hash(p) if p.is_file() else None
            size = p.stat().st_size if sha else None
        except OSError:
            sha, size = None, None
        if not sha:
            return None, dict(error='The installer file is no longer available')
        return _installer_terms(rec, p, sha, size), dict(installer=str(p))
    return None, dict(error='Unknown prepared action')


def _enroll_local(store, entry, rec, actor):
    require(file_hash(Path(entry['path'])) == entry.get('sha256'), 'Tool changed. Scan again')
    capabilities.enroll(store, entry, notes='Approved in Tools request center' + (' for ' + str(rec.get('why'))[:160] if rec.get('why') else ''),
                        request=rec.get('capability_request') or None)


def complete(store, s, rid, *, actor='operator'):
    """Complete an approved acquisition after re-checking approval, live terms, source pin and authority.

    No second consent prompt is shown when the recorded operator approval matches the exact live
    terms. Missing/changed approval, source, version, access, cost or (for repos) findings refuse to
    act and reset the request to ``needs_approval`` for a fresh explicit approval. GitHub downloads
    are two-stage: the first completion downloads/scans the pinned commit and returns
    ``needs_source_approval`` with findings; a fresh approval then enrolls the scanned source.
    Installers are never launched (``manual_action_required``). Returns a bounded status dict.
    """
    _require_authority(s, actor)
    rec = _find(s, rid)
    state = rec.get('state')
    terms_rec = rec.get('terms') if isinstance(rec.get('terms'), dict) else {}
    action = terms_rec.get('action')
    if state == 'completed':
        return dict(status='already_completed', id=rec['id'], request=_view(rec))
    if state != 'approved' or not isinstance(rec.get('approval'), dict):
        return dict(status='approval_required', id=rec['id'], reason='No recorded operator approval is waiting to be completed',
                    next_action=rec.get('next_action') or {}, request=_view(rec))
    approval = rec['approval']
    if approval.get('actor') != 'operator' or approval.get('by') != 'operator':
        return dict(status='approval_required', id=rec['id'], reason='Only an operator approval can be completed', request=_view(rec))
    try:
        live, ctx = _current_terms(store, s, rec)
    except ValueError as exc:
        return dict(status='unavailable', id=rec['id'], reason=str(exc)[:200], request=_view(rec))
    if live is None:
        return dict(status='unavailable', id=rec['id'], reason=str(ctx.get('error') or 'The source is no longer available')[:200], request=_view(rec))
    rec_terms = rec.get('terms') if isinstance(rec.get('terms'), dict) else {}
    if (approval.get('terms_digest') != rec.get('terms_digest') or approval.get('terms_digest') != digest(live)
            or approval.get('terms_digest') != digest(rec_terms)):
        changed = _changed_fields(approval.get('terms') or {}, live)
        if not changed:
            changed = _changed_fields(approval.get('terms') or {}, rec_terms)
        if not changed:
            changed = ['terms']
        at = _now()

        def _mark(now):
            r = now['tool_requests'][rec['id']]
            if r.get('state') == 'approved' and (r.get('approval') or {}).get('terms_digest') == approval.get('terms_digest'):
                r.update(terms=live, terms_digest=digest(live), approval=None, state='needs_approval', updated=at,
                         next_action={'kind': 'approve', 'label': 'Terms changed (' + (', '.join(changed) or 'source') + '); fresh explicit approval required'})
                _hist(r, actor, 'completion refused: terms changed (' + (', '.join(changed) or 'source') + '); fresh approval required', at)
        with store.edit({'tool_request_stale': rec['id']}, actor, acquire=True) as now:
            _mark(now)
        return dict(status='approval_required', id=rec['id'], changed=changed,
                    reason='Approval terms no longer match the live source/terms: ' + (', '.join(changed) or 'source changed'),
                    request=_view(store.read()['tool_requests'][rec['id']]))
    if action == 'manual_install':
        at = _now()
        with store.edit({'tool_request_manual': rec['id']}, actor, acquire=True) as now:
            r = now['tool_requests'][rec['id']]
            r.update(state='manual', updated=at, approval=dict(approval, completed_at=at),
                     next_action={'kind': 'manual', 'label': 'Run the installer yourself, then use Look on this PC; Formics never launches installers'})
            _hist(r, actor, 'installer source acknowledged; no installer was launched', at)
        return dict(status='manual_action_required', id=rec['id'], request=_view(store.read()['tool_requests'][rec['id']]),
                    note='Installers are never launched by Formics. Run it yourself, then Scan and enroll.')
    if action == 'download':
        info = ctx['info']
        entry = fetch.download(store.folder.parent, info)
        entry = capabilities.add_to_catalog(store.folder.parent, entry)
        findings = _bounded_findings(entry.get('report'))
        new_terms = _enroll_repo_terms(rec, entry)
        at = _now()
        with store.edit({'tool_request_download': rec['id']}, actor, acquire=True) as now:
            r = now['tool_requests'][rec['id']]
            require((r.get('approval') or {}).get('terms_digest') == approval.get('terms_digest'), 'Approval changed during completion')
            r.update(terms=new_terms, terms_digest=digest(new_terms), approval=None, state='needs_approval', entry_id=entry['id'],
                     findings=findings, selected=dict(id=entry['id'], name=entry['name'], kind='repo', family='repo',
                                                      version=str(entry.get('version') or ''), match='exact', state='downloaded',
                                                      pinned=str(entry.get('version') or '')[:12], sha256=entry.get('sha256'),
                                                      path=str(entry.get('path') or '')[-160:], source=dict(entry.get('source') or {}),
                                                      operations=[], cost=None, data_policy='local'),
                     source_info=dict(r.get('source_info') or {}, archive_sha256=str(((entry.get('report') or {}).get('source') or {}).get('archive_sha256') or '')),
                     updated=at, next_action={'kind': 'approve_enroll_repo', 'label': 'Review the scan findings, then approve this pinned source for project use (read-only reference)'})
            _hist(r, actor, 'downloaded pinned commit ' + str(info.get('sha'))[:12] + '; scan findings recorded; separate source approval required', at)
        return dict(status='needs_source_approval', id=rec['id'], findings=findings, next_action={'kind': 'approve_enroll_repo', 'label': 'Review scan findings, then approve the source for project use'},
                    request=_view(store.read()['tool_requests'][rec['id']]))
    at = _now()
    if action == 'enroll_local':
        entry = ctx['entry']
        _enroll_local(store, entry, rec, actor)
        result = dict(entry_id=entry.get('id'), name=entry.get('name'), version=str(entry.get('version') or ''), kind=entry.get('kind'))
        label = 'Enrolled ' + str(entry.get('name')) + '; execution still needs per-call approval'
    elif action == 'enroll_repo':
        entry = ctx['entry']
        capabilities.enroll(store, entry, notes='Scanned public source approved in Tools request center',
                            request=rec.get('capability_request') or None)
        result = dict(entry_id=entry.get('id'), name=entry.get('name'), version=str(entry.get('version') or ''), kind='repo',
                      commit=((entry.get('source') or {}).get('commit')))
        label = 'Approved scanned source for read-only project use (hads_repo_read); nothing was copied into the project tree'
    elif action == 'enroll_mcp':
        mcp = ctx['mcp']
        entry = capabilities.add_mcp(store, rec['name'], mcp['command'], list(mcp.get('arguments') or []),
                                     list(mcp.get('operations') or []), str(mcp.get('data_policy') or 'local'), float(mcp.get('cost') or 0.0),
                                     timeout=int(mcp.get('timeout', 120)), notes='Approved in Tools request center',
                                     request=rec.get('capability_request') or None, expected_hash=mcp.get('sha256'))
        result = dict(entry_id=entry.get('id'), name=entry.get('name'), version=str(entry.get('version') or ''), kind='mcp-stdio')
        label = 'Enrolled MCP server; it starts only through existing per-call approval paths'
    else:
        return dict(status='unavailable', id=rec['id'], reason='Unknown prepared action', request=_view(rec))
    with store.edit({'tool_request_complete': rec['id']}, actor, acquire=True) as now:
        r = now['tool_requests'][rec['id']]
        require((r.get('approval') or {}).get('terms_digest') == approval.get('terms_digest'), 'Approval changed during completion')
        r.update(state='completed', updated=at, result=result, approval=dict(approval, used_at=at),
                 next_action={'kind': 'done', 'label': label})
        _hist(r, actor, 'completed: ' + label[:160], at)
    return dict(status='completed', id=rec['id'], result=result, entry_id=result.get('entry_id'),
                request=_view(store.read()['tool_requests'][rec['id']]))


# ---------------------------------------------------------------- copying pinned repo files into the project tree

def _copy_dest_ok(destination):
    require(isinstance(destination, str) and 0 < len(destination) <= 200, 'destination: a project-relative folder (1-200 characters)')
    raw = destination.strip()
    require(not raw.startswith(('/', '\\')) and not re.match(r'^[A-Za-z]:', raw), 'destination must be relative to the project tree')
    d = raw.replace('\\', '/').rstrip('/')
    require(bool(d), 'destination: a project-relative folder')
    parts = d.split('/')
    require(all(p and p not in ('.', '..') and re.fullmatch(r'[\w .@+-]{1,80}', p) for p in parts), 'destination must be a safe project-relative folder')
    return '/'.join(parts)


def _repo_root(entry):
    return Path(entry['path']).parent


def _load_manifest(entry):
    manifest = json.loads(Path(entry['path']).read_text(encoding='utf8'))
    require(isinstance(manifest, dict) and manifest, 'The downloaded source has no file manifest')
    return manifest


def _project_root(s):
    binding = s.get('binding') if isinstance(s.get('binding'), dict) else {}
    repo = binding.get('repo')
    require(isinstance(repo, str) and repo and Path(repo).is_dir(), 'The project folder is unavailable; cannot copy into the project tree')
    return Path(repo)


def _copy_terms_full(rec, entry, destination):
    dest = _copy_dest_ok(destination)
    manifest = _load_manifest(entry)
    return dict(action='copy_into_project', request=rec['id'], repo=str(entry.get('name') or ''),
                commit=str(((entry.get('source') or {}).get('commit')) or ''), manifest_sha256=entry.get('sha256'),
                destination=dest, files=len(manifest),
                bytes=sum(Path(_repo_root(entry), 'files', *Path(*n.split('/')).parts).stat().st_size for n in manifest))


def _find_repo_entry(store, s, rid, rec=None):
    require(isinstance(rid, str), 'Supply the completed repository request id')
    rec = rec or _find(s, rid)
    if rec.get('kind') not in ('repo', 'github-repo'):
        raise ValueError('Only a completed repository acquisition can be copied into the project tree')
    entry_id = rec.get('entry_id') or ((rec.get('result') or {}).get('entry_id') if isinstance(rec.get('result'), dict) else None)
    require(entry_id, 'No approved repository source is recorded for this request')
    enrolled = capabilities.view(s).get('enrolled', {})
    entry = enrolled.get(entry_id)
    require(isinstance(entry, dict) and entry.get('kind') == 'repo', 'The repository source is not enrolled for this project yet')
    require(capabilities.health(s).get(entry_id) == 'ok', 'The repository source changed since enrollment; scan/enroll again')
    return rec, entry, Path(entry['path']).parent


def approve_copy(store, rid, destination, *, confirm=None, actor='operator'):
    """Ask for the separate explicit approval to copy pinned repo files into the project tree.

    The consent content shows the exact destination, commit and file/byte counts. The recorded
    approval binds those exact copy terms (including the destination and manifest hash); a changed
    destination/manifest/commit needs a fresh approval before ``copy_to_project`` will act.
    """
    require(actor == 'operator', 'Only the operator can approve copying files into the project tree')
    s = store.read()
    rec, entry, root = _find_repo_entry(store, s, rid)
    terms = _copy_terms_full(rec, entry, destination)
    content = ('A separate approval is required to copy pinned files from the scanned repository source into the '
               'project\'s tracked tree.\n\n'
               f"Repository: {terms['repo']} @ commit {terms['commit']}\n"
               f"Destination folder: {terms['destination']}  (inside the project tree)\n"
               f"Files: {terms['files']}  ·  bytes: {terms['bytes']}\n\n"
               'No file is copied until this is approved. Existing files are never overwritten; only the pinned '
               'manifest files are copied and each copied file is hash-verified. Nothing is built, installed or executed.')
    confirm = consent.review if confirm is None else confirm
    if not bool(confirm('Approval needed: copy source files into the project tree', 'Review the shown destination. This is separate from enrollment.', content, 'Copy files')):
        return dict(status='declined', id=rec['id'], destination=terms['destination'], note='Nothing was copied.')
    at = _now()
    with store.edit({'tool_request_copy_approve': rec['id']}, 'operator', acquire=True) as now:
        r = now['tool_requests'][rec['id']]
        require(r.get('state') == 'completed', 'Complete the source approval first')
        approval = dict(by='operator', actor='operator', at=at, terms_digest=digest(terms), terms=json.loads(json.dumps(terms)))
        r['copy_approval'] = approval
        r['updated'] = at
        _hist(r, 'operator', 'approved copying pinned files to ' + terms['destination'] + ' (terms ' + digest(terms)[:12] + ')', at)
    return dict(status='approved', id=rec['id'], destination=terms['destination'], terms_digest=digest(terms), approval=approval)


def copy_to_project(store, rid, *, actor='operator'):
    """Copy pinned repository files into the project tree only under a matching recorded approval."""
    _require_authority(store.read(), actor)
    s = store.read()
    rec, entry, root = _find_repo_entry(store, s, rid)
    approval = rec.get('copy_approval') if isinstance(rec.get('copy_approval'), dict) else None
    if not approval or approval.get('actor') != 'operator':
        return dict(status='approval_required', id=rec['id'], reason='A separate explicit approval showing the destination is required before copying anything into the project tree')
    dest = (approval.get('terms') or {}).get('destination')
    live = _copy_terms_full(rec, entry, dest)
    if approval.get('terms_digest') != digest(live):
        changed = _changed_fields(approval.get('terms') or {}, live)
        with store.edit({'tool_request_copy_stale': rec['id']}, actor, acquire=True) as now:
            r = now['tool_requests'][rec['id']]
            if (r.get('copy_approval') or {}).get('terms_digest') == approval.get('terms_digest'):
                r['copy_approval'] = None
                r['updated'] = _now()
                _hist(r, actor, 'copy approval stale: ' + (', '.join(changed) or 'terms changed') + '; fresh approval required')
        return dict(status='approval_required', id=rec['id'], changed=changed,
                    reason='Copy approval no longer matches the live copy terms: ' + (', '.join(changed) or 'terms changed'))
    project = _project_root(s)
    files_dir = root / 'files'
    manifest = _load_manifest(entry)
    dest_dir = project / Path(*dest.split('/'))
    # resolve and verify the destination stays inside the project and is free
    try:
        dest_dir.resolve().relative_to(project.resolve())
    except ValueError:
        return dict(status='unsafe', id=rec['id'], reason='Destination escapes the project tree')
    if dest_dir.exists():
        return dict(status='occupied', id=rec['id'], destination=dest, reason='The destination already exists; nothing is overwritten or merged')
    # verify every pinned source file before writing anything
    payloads = []
    for rel, sha in sorted(manifest.items()):
        parts = Path(*rel.split('/')).parts
        if not rel or rel.startswith('/') or '..' in parts or ':' in rel:
            return dict(status='unsafe', id=rec['id'], reason='Unsafe manifest path: ' + rel[:80])
        src = files_dir / Path(*parts)
        try:
            raw = src.read_bytes()
        except OSError:
            return dict(status='unavailable', id=rec['id'], reason='Pinned source file missing: ' + rel[:80])
        if not isinstance(sha, str) or file_hash(src) != sha:
            return dict(status='unavailable', id=rec['id'], reason='Pinned source file changed: ' + rel[:80])
        payloads.append((parts, raw))
    at = _now()
    result = dict(destination=dest, files=len(payloads), bytes=sum(len(raw) for _, raw in payloads), commit=live['commit'], manifest_sha256=live['manifest_sha256'])
    made = []
    try:
        # One transaction: no worker file can land between the check, the copy and the new record of the project files.
        _copy_locked(store, rec['id'], actor, approval, project, dest_dir, payloads, made, result, at)
    except BaseException as exc:
        for folder in reversed(made):               # only what this call created
            shutil.rmtree(folder, ignore_errors=True)
        if isinstance(exc, _NotCopied):
            return dict(status=exc.status, id=rec['id'], reason=str(exc))
        if isinstance(exc, OSError):                # its text names a folder on this PC
            return dict(status='failed', id=rec['id'], reason='The files could not be written (' + type(exc).__name__ + '). Nothing was left behind')
        if isinstance(exc, ValueError):
            return dict(status='failed', id=rec['id'], reason=str(exc)[:160])
        raise
    return dict(status='copied', id=rec['id'], **result)


class _NotCopied(ValueError):
    def __init__(self, status, why):
        super().__init__(why)
        self.status = status


def _copy_locked(store, rid, actor, approval, project, dest_dir, payloads, made, result, at):
    with store.edit({'tool_request_copy': rid}, actor, acquire=True) as now:
        _require_authority(now, actor)
        r = now['tool_requests'][rid]
        if (r.get('copy_approval') or {}).get('terms_digest') != approval['terms_digest']:
            raise _NotCopied('approval_required', 'The approval changed in the meantime. Ask for it again')
        if any(t['status'] in ('running', 'validating') for t in now['tasks'].values()):
            raise _NotCopied('busy', 'A file is being written right now. Copy again when it is finished')
        if project_files(project.resolve()) != now['snapshot']:
            raise _NotCopied('project_changed', 'Project files changed outside Formics. The user has to look at that first')
        folder = project
        for name in dest_dir.relative_to(project).parts:
            folder = folder / name
            if folder == dest_dir or not folder.exists():
                folder.mkdir()
                made.append(folder)
        for parts, raw in payloads:
            out = dest_dir / Path(*parts)
            out.parent.mkdir(parents=True, exist_ok=True)
            with open(out, 'xb') as f:
                f.write(raw)
        now['snapshot'] = project_files(project.resolve())
        now.pop('profile_report', None)
        copies = r.setdefault('copies', [])
        if isinstance(copies, list):
            copies.append(dict(result, at=at, actor=actor, terms_digest=approval['terms_digest']))
            if len(copies) > MAX_COPIES:
                del copies[:len(copies) - MAX_COPIES]
        r['updated'] = at
        r['copy_approval'] = None
        r['project_copy'] = dict(result, at=at)
        _hist(r, actor, 'copied ' + str(len(payloads)) + ' pinned file(s) to ' + result['destination'], at)


# ---------------------------------------------------------------- detail

def get(store, s, ref):
    """Bounded detail for one unified request (row + history/copies/findings); read-only."""
    rec = _find(s, ref)
    row = _view(rec)
    row.update(history=[dict(h) for h in (rec.get('history') or [])[-MAX_HISTORY:]],
               copies=[dict(c) for c in (rec.get('copies') or [])[-MAX_COPIES:]],
               copy_approval=rec.get('copy_approval') or None,
               result=rec.get('result'), project_copy=rec.get('project_copy'),
               source_info=rec.get('source_info') if isinstance(rec.get('source_info'), dict) else None,
               mcp=rec.get('mcp') if isinstance(rec.get('mcp'), dict) else None,
               note=str(rec.get('note') or '')[:200])
    return row


def open_request(store, s, args, *, actor='operator', origin=None):
    """Record one unified tool request (deduplicated, bounded) from chat or Tools; no acquisition yet.

    Fields: kind (default software), name, why, optional source, version, access, cost (0-5 USD),
    tasks, department. Returns the view row; identical open requests merge their tasks/history.
    """
    _require_authority(s, actor)
    require(isinstance(args, dict) and set(args) <= set(REQUEST_FIELDS), 'Unknown tool request field')
    fields = _base_fields(args)
    require(fields.get('name'), 'Supply a tool name')
    require(fields.get('why'), 'Supply why the tool is needed')
    require(set(fields) - {'kind', 'name', 'why'}, 'Supply at least a source, version, access or cost with the request')
    origin = origin or ('lead' if actor == 'lead' else 'tools')
    origin = 'lead' if (actor == 'lead' or origin == 'chat') else origin
    fields.setdefault('kind', 'software')
    at = _now()
    deduped = False
    with store.edit({'tool_request_open': str(fields['name'])[:60]}, actor, acquire=True) as now:
        if actor == 'lead':
            require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
            require(_lead_on(now), 'Enable lead tools in Settings first')
        reqs = now.setdefault('tool_requests', {})
        if not isinstance(reqs, dict):
            raise ValueError('tool_requests state is not a mapping')
        existing = None
        for k, r in reqs.items():
            if (isinstance(r, dict) and r.get('state') not in TERMINAL_STATES
                    and _signature(r) == _signature(fields) and r.get('origin') == origin):
                existing = r
                break
        if existing is not None:
            rec = existing
            deduped = True
            rec['tasks'] = list(dict.fromkeys(list(rec.get('tasks') or []) + list(fields.get('tasks') or [])))[:20]
            rec['updated'] = at
            _hist(rec, actor, 'same request recorded again; merged (deduplicated)', at)
        else:
            if len(reqs) >= MAX_REQUESTS:
                for k in sorted((k for k, r in reqs.items() if isinstance(r, dict) and r.get('state') in TERMINAL_STATES),
                                key=lambda k: reqs[k].get('updated') or reqs[k].get('created') or 0):
                    reqs.pop(k, None)
                    if len(reqs) < MAX_REQUESTS:
                        break
            require(len(reqs) < MAX_REQUESTS, 'Too many tool requests; resolve or cancel older ones first')
            rid = 'tr-' + uid()[:10]
            matches = _local_matches(store, now, fields['name'], fields['kind'], MAX_MATCHES) if fields['kind'] not in ('repo', 'github-repo', 'installer', 'mcp-server') else []
            chosen, ambiguous, note = _choose(matches) if matches else (None, False, 'No local match; prepare a source')
            rec = dict(id=rid, created=at, updated=at, origin=origin,
                       requested_by=('lead' if actor == 'lead' else 'operator'), requested_by_kind=('lead' if actor == 'lead' else 'operator'),
                       requested_by_origin=origin, history=[], matches=matches, selected=None, ambiguous=bool(ambiguous),
                       state='proposed', approval=None, terms=None, terms_digest=None, blocker=None,
                       next_action={'kind': 'prepare_source', 'label': note})
            rec.update(fields)
            _hist(rec, actor, 'recorded request', at)
            reqs[rid] = rec
    return _view(rec)


SCHEMA = dict(action=dict(type='string', enum=['find', 'prepare', 'approve', 'complete', 'copy_approve', 'copy', 'refuse', 'summary']),
              query=dict(type='string', maxLength=120), request=dict(type='string', maxLength=80),
              kind=dict(type='string', maxLength=32), name=dict(type='string', maxLength=120),
              why=dict(type='string', maxLength=2000), source=dict(type='string', maxLength=400),
              version=dict(type='string', maxLength=60), access=dict(type='string', maxLength=200),
              cost=dict(type='number', minimum=0, maximum=5), match=dict(type='string', maxLength=100),
              ref=dict(type='string', maxLength=200), command=dict(type='string', maxLength=400),
              arguments=dict(type='array', items=dict(type='string', maxLength=400), maxItems=16),
              operations=dict(type='array', items=dict(type='string', maxLength=64), maxItems=32),
              data_policy=dict(type='string', maxLength=200), timeout=dict(type='integer', minimum=5, maximum=900),
              destination=dict(type='string', maxLength=200))
