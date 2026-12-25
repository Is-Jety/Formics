"""Independent run and verification evidence for one project ledger. Additive and read-mostly.

Each evidence kind is recorded and summarised separately: static verification (legacy profile
report), real static checks, artifact creation, engine launch, portal scenario, real offline test
runs, manual playability and creative acceptance. A launch or scenario result never replaces
another kind. Every record carries the digest of the exact input snapshot it tested, so a record
from an earlier snapshot stays readable but is shown as stale once the project changes. Results
produced by a simulated or process fixture carry simulated=True so the operator can tell them apart
from real engine evidence; legacy records that never stored the flag show it as unknown rather than
claiming either way. Real `static_checks`/`offline_tests` records additionally carry the tool name,
tool version and bounded passed/failed/skipped counts; `skipped`, `failed` and `unconfirmed`
outcomes never satisfy a real gate. `real_current`/`real_gate` expose only passed, current,
simulated=False, non-legacy evidence with a recorded tool/version and counts; synthetic
fake-verifier `.vjson` reports are never evidence and never satisfy those gates.

Nothing here grants authority, starts a process or writes project files:
  * launch and scenario records are appended by godot_smoke.run after its existing per-launch
    operator confirmation and engine pin checks;
  * artifact and launch records are appended by play.run after its existing trusted-input checks;
  * manual playability and creative acceptance are explicit operator records on the current snapshot
    (record()). No worker, lead or model path writes them.
"""
import re
import time
from pathlib import Path

from .store import uid
from .workspace import digest, encode, require

# (kind, operator-facing label), in display order.
KINDS = (
    ('static', 'Static verification'),
    ('static_checks', 'Static checks'),
    ('artifact', 'Artifact creation'),
    ('launch', 'Launch'),
    ('scenario', 'Portal scenario'),
    ('offline_tests', 'Offline tests'),
    ('manual_play', 'Manual playability'),
    ('creative_acceptance', 'Creative acceptance'),
)
LABELS = dict(KINDS)
ORDER = [kind for kind, _ in KINDS]
MANUAL = ('manual_play', 'creative_acceptance')
REAL_KINDS = ('static_checks', 'offline_tests')
STATES = ('passed', 'failed', 'skipped', 'unconfirmed')
MAX_PER_KIND = 24
MAX_RECORDS = 144
# A launch or scenario record stays fresh for this many seconds; afterwards a fresh confirmed
# request is offered without discarding the earlier result.
LINK_SECONDS = 30 * 60
PASSED = {
    'launch': ('Launch completed. Gameplay untested.',),
    'scenario': ('Scenario reported entry, stable arrival and return',),
}
NOTE = ('Each kind is recorded separately and tied to the input snapshot digest. current = recorded '
        'for this exact snapshot; stale = the snapshot changed; expired = older than the link window; '
        'missing = never recorded; failed / skipped / unconfirmed keep their outcome. Simulated or '
        'process-fixture results are marked. Real static_checks/offline_tests records list the tool, '
        'version and passed/failed/skipped counts; only passed, current, simulated=False, non-legacy '
        'records satisfy real_current/real_gate. A launch or scenario result never replaces another kind.')


# ---------------------------------------------------------------- state

def view(s):
    """Read-only view. Ledgers written before this module simply have no records."""
    value = s.get('run_evidence') if isinstance(s, dict) else None
    if not isinstance(value, dict) or not isinstance(value.get('records'), list):
        return dict(version=1, records=[])
    return value


def _snapshot_digest(s):
    return digest(s['snapshot'])


def revision(s):
    """Digest of the exact input snapshot the evidence must match."""
    return _snapshot_digest(s)


def rows(s, kind=None):
    return [row for row in view(s)['records']
            if isinstance(row, dict) and row.get('kind') in LABELS and (kind is None or row.get('kind') == kind)]


def append(s, kind, state, result, *, revision=None, source='operator', simulated=None, detail=None, at=None,
           tool=None, tool_version=None, counts=None):
    """Append one evidence record inside an existing ledger transaction. Returns the stored record."""
    require(kind in LABELS, 'Unknown evidence kind')
    require(state in STATES, 'Evidence state must be passed, failed or unconfirmed')
    require(isinstance(result, str) and 0 < len(result.strip()) <= 600, 'Evidence result must be 1-600 characters')
    require(isinstance(source, str) and bool(re.fullmatch(r'[a-z0-9_.:-]{1,48}', source)), 'Invalid evidence source')
    require(simulated is None or type(simulated) is bool, 'simulated must be true, false or unset')
    if detail is not None:
        require(isinstance(detail, dict), 'Evidence detail must be an object')
        try:
            require(len(encode(detail)) <= 4000, 'Evidence detail is too large')
        except (TypeError, ValueError):
            raise ValueError('Evidence detail must be JSON values only') from None
    if tool is not None:
        require(isinstance(tool, str) and bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._+()/-]{0,79}', tool.strip())),
                'Evidence tool: 1-80 safe characters')
        tool = tool.strip()
    if tool_version is not None:
        require(isinstance(tool_version, str)
                and bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._+()/-]{0,39}', tool_version.strip())),
                'Evidence tool_version: 1-40 safe characters')
        tool_version = tool_version.strip()
    normalized_counts = None
    if counts is not None:
        require(isinstance(counts, dict) and set(counts) <= {'passed', 'failed', 'skipped', 'total'},
                'Evidence counts: passed, failed, skipped and optional total only')
        parts = {k: counts.get(k, 0) for k in ('passed', 'failed', 'skipped')}
        require(all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 1000000 for v in parts.values()),
                'Evidence counts must be non-negative integers (bounded 1,000,000 each)')
        total = counts.get('total', parts['passed'] + parts['failed'] + parts['skipped'])
        require(isinstance(total, int) and not isinstance(total, bool)
                and total == parts['passed'] + parts['failed'] + parts['skipped'],
                'Evidence total must equal passed+failed+skipped')
        normalized_counts = dict(parts, total=total)
    now = time.time() if at is None else float(at)
    snapshot = s.get('snapshot') if isinstance(s.get('snapshot'), dict) else {}
    record = dict(id=uid()[:12], kind=kind, state=state, result=result.strip(),
                  revision=revision or _snapshot_digest(s), head=snapshot.get('head'),
                  at=now, source=source, simulated=simulated, cursor=s.get('cursor'), detail=detail or {})
    if tool is not None:
        record['tool'] = tool
    if tool_version is not None:
        record['tool_version'] = tool_version
    if normalized_counts is not None:
        record['counts'] = normalized_counts
    if kind in PASSED:
        record['expires'] = now + LINK_SECONDS
    store = s.get('run_evidence')
    if not isinstance(store, dict) or not isinstance(store.get('records'), list):
        store = s['run_evidence'] = dict(version=1, records=[])
    store['version'] = 1
    store['records'] = list(store['records']) + [record]
    # Bound growth: newest MAX_PER_KIND per kind and at most MAX_RECORDS overall.
    kept, seen = [], {}
    for row in reversed(store['records']):
        if not isinstance(row, dict):
            continue
        kind_seen = seen.get(row.get('kind'), 0) + 1
        seen[row.get('kind')] = kind_seen
        if kind_seen <= MAX_PER_KIND and len(kept) < MAX_RECORDS:
            kept.append(row)
    kept.reverse()
    store['records'] = kept
    return record


def legacy_manifest(s):
    """Map a legacy engine engine state when no new record of a kind exists. Never invents results."""
    out = {}
    report = s.get('profile_report')
    if isinstance(report, dict) and 'passed' in report and 'revision' in report:
        lines = report.get('rows') or []
        out['static'] = dict(kind='static', state='passed' if report['passed'] else 'failed',
                             result=(f"{sum(bool(x.get('passed')) for x in lines)} of {len(lines)} files passed checks"
                                     if lines else ('Checks passed' if report['passed'] else 'Checks failed')),
                             revision=report['revision'], at=None, source='profiles.verify (legacy field)',
                             simulated=None, legacy=True, detail=dict(
                                 failed=[x.get('path') for x in lines if not x.get('passed')][:8], files=len(lines)))
    last = s.get('last_playable')
    has_last = isinstance(last, dict) and bool(last.get('exe')) and bool(last.get('revision'))
    if has_last and 'artifact' not in out:
        out['artifact'] = dict(kind='artifact', state='passed', result='Release binary built',
                               revision=last['revision'], at=None, source='play (legacy field)', simulated=None,
                               legacy=True, detail=dict(object=last['exe'], warnings=last.get('warnings')))
    engine = s.get('godot_smoke')
    if isinstance(engine, dict) and engine.get('result') and engine.get('revision') is not None:
        kind = 'scenario' if engine.get('scenario') else 'launch'
        result = engine['result']
        state = ('passed' if result in PASSED[kind] else 'unconfirmed' if result == 'Stopped' else 'failed')
        out.setdefault(kind, dict(kind=kind, state=state, result=result, revision=engine['revision'],
                                  at=engine.get('at'), source='godot_smoke (legacy field)', simulated=None, legacy=True,
                                  detail=dict(runtime='godot')))
    # last_playable only supplies launch evidence when no explicit godot_smoke launch record exists.
    if has_last:
        out.setdefault('launch', dict(kind='launch', state='passed', result='Launch passed and the game closed normally',
                                      revision=last['revision'], at=None, source='play (legacy field)', simulated=None,
                                      legacy=True, detail=dict(object=last['exe'], runtime='native-rust')))
    return out


def _candidates(s, kind):
    found = [(row.get('at') or 0, row) for row in rows(s, kind) if row.get('kind') == kind]
    legacy = legacy_manifest(s).get(kind)
    if legacy and (not found or kind in ('launch', 'scenario', 'artifact', 'static')):
        found.append((legacy.get('at') or 0, legacy))
    return found


def latest(s, kind):
    """Newest record of one kind (new additive record, else a legacy mapping), or None."""
    found = _candidates(s, kind)
    return max(found, key=lambda pair: pair[0])[1] if found else None


def _display(s, record, now):
    if record is None:
        return 'missing'
    if record.get('revision') != revision(s):
        return 'stale'
    if record.get('state') == 'failed':
        return 'failed'
    if record.get('state') == 'skipped':
        return 'skipped'
    if record.get('state') == 'unconfirmed':
        return 'unconfirmed'
    if record.get('expires') is not None and now is not None and record['expires'] < now:
        return 'expired'
    return 'current'


# ---------------------------------------------------------------- real-evidence gate view

def _requested_real(kinds):
    if kinds is None:
        return list(REAL_KINDS)
    require(isinstance(kinds, (list, tuple)) and bool(kinds) and all(k in REAL_KINDS for k in kinds),
            'kinds: real evidence kinds only (static_checks, offline_tests)')
    return list(dict.fromkeys(kinds))


def _real_record(s, kind, now):
    """One strictly qualifying real record (newest of its kind) or None."""
    rec = latest(s, kind)
    if not isinstance(rec, dict) or rec.get('kind') != kind or kind not in REAL_KINDS:
        return None
    if rec.get('legacy') or rec.get('simulated') is not False or rec.get('state') != 'passed':
        return None
    if _display(s, rec, now) != 'current':
        return None
    tool, version, counts = rec.get('tool'), rec.get('tool_version'), rec.get('counts')
    if not (isinstance(tool, str) and tool.strip() and isinstance(version, str) and version.strip()):
        return None
    if not isinstance(counts, dict):
        return None
    parts = {k: counts.get(k) for k in ('passed', 'failed', 'skipped')}
    if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in parts.values()):
        return None
    total = counts.get('total')
    if not (isinstance(total, int) and not isinstance(total, bool)
            and total == parts['passed'] + parts['failed'] + parts['skipped'] and total > 0):
        return None
    if parts['failed'] != 0 or parts['passed'] <= 0:
        return None
    return dict(kind=kind, label=LABELS[kind], state='current', revision=rec.get('revision'),
                at=rec.get('at'), source=rec.get('source'), simulated=False, legacy=False,
                tool=tool, tool_version=version, counts=dict(parts, total=total),
                result=(rec.get('result') or '')[:160], id=rec.get('id'))


def real_current(s, kinds=None, now=None):
    """Strict real-evidence gate view: only passed, current (exact snapshot), simulated=False,
    non-legacy records with a bounded tool/version/counts for the requested real kinds.
    Simulated=True/None, skipped/failed/unconfirmed, legacy/unknown-source, stale/old-revision
    records and synthetic fake-verifier `.vjson` reports (never evidence at all) are excluded.
    Read-only; returns a bounded list of compact evidence rows."""
    now = time.time() if now is None else float(now)
    out = []
    for kind in _requested_real(kinds):
        row = _real_record(s, kind, now)
        if row is not None:
            out.append(row)
    return out


def real_gate(s, kinds=None, now=None):
    """Gate summary: ok only when every requested real kind has strict current real evidence."""
    now = time.time() if now is None else float(now)
    wanted = _requested_real(kinds)
    evidence = {kind: _real_record(s, kind, now) for kind in wanted}
    return dict(kind='real_evidence_gate', required=wanted,
                ok=all(evidence[kind] is not None for kind in wanted),
                satisfied=[kind for kind in wanted if evidence[kind] is not None],
                unsatisfied=[kind for kind in wanted if evidence[kind] is None],
                evidence=evidence, revision=revision(s),
                note='Only passed, current (exact input snapshot), simulated=False, non-legacy records '
                     'with recorded tool/version and zero-failed bounded counts satisfy. Synthetic '
                     'fake-verifier .vjson reports, skipped/failed/unconfirmed, simulated=True/unknown '
                     'and stale records never satisfy a real gate.')


# ---------------------------------------------------------------- operator record

def record(store, kind, state, result, *, detail=None, simulated=False, source='operator'):
    """Operator-only record of manual playability or creative acceptance on the current snapshot.

    Reuses the trusted-input checks: setup files, repository binding and exact manifest must match
    the ledger snapshot. No worker, lead or model path calls this. Nothing in the project changes.
    """
    from .claude_project import check_project
    from .context import safe
    from .workspace import manifest
    require(kind in MANUAL, 'Record manual playability or creative acceptance only')
    require(state in STATES, 'State must be passed, failed or unconfirmed')
    require(isinstance(result, str) and result.strip(), 'Supply a short operator note')
    note = safe(result.strip())[:600]
    before = store.read()
    repo = Path(before['binding']['repo'])
    check_project(store, before['id'], repo)
    require(manifest(repo) == before['snapshot'], 'Project changed outside Formics. Refresh before recording.')
    with store.edit({'run_evidence': kind}, 'operator', acquire=True) as now:
        require(now['cursor'] == before['cursor'], 'Project changed. Refresh before recording.')
        return append(now, kind, state, note, source=source, simulated=bool(simulated), detail=detail)


# ---------------------------------------------------------------- fresh confirmed launch offer

def _launchable(s):
    """(ok, reason). Compatibility wrapper over the read-only godot_smoke.preflight."""
    from . import godot_smoke
    pf = godot_smoke.preflight(s)
    return pf['ok'], next((b['text'] for b in pf['blockers'] if b['scope'] == 'launch'), '')


def _has_scenario(s):
    return any(t.get('path', '') == 'tests/formics_smoke.gd' or t.get('path', '').endswith('/tests/formics_smoke.gd')
               for t in (s.get('tasks') or {}).values())


def launch_offer(s, now=None, store=None):
    """Read-only: offer a fresh confirmed launch/scenario when earlier terminal evidence is missing,
    stale, expired, failed or unconfirmed. Blockers come from godot_smoke.preflight so a blocked
    action reports accurate reasons (e.g. no launch permission, never a missing engine on top).
    `needed` says whether the recorded evidence is not current; nothing starts here and the
    existing operator confirmation dialog stays in godot_smoke.launch."""
    from . import godot_smoke
    now = time.time() if now is None else float(now)
    pf = godot_smoke.preflight(s, store=store)
    launch_blockers = [b for b in pf['blockers'] if b['scope'] == 'launch']
    scenario_blockers = [b for b in pf['blockers'] if b['scope'] in ('launch', 'scenario')]

    def one(kind, label, ok, blockers):
        rec = latest(s, kind)
        state = _display(s, rec, now)
        row = dict(kind=kind, label=label, state=state, recorded=rec is not None,
                   source=(rec or {}).get('source'), simulated=(rec or {}).get('simulated'),
                   at=(rec or {}).get('at'), expires=(rec or {}).get('expires'),
                   result=((rec or {}).get('result') or '')[:200], offer=False, needed=state != 'current',
                   blockers=[dict(code=b.get('code'), scope=b.get('scope'), text=b.get('text', '')) for b in blockers[:6]],
                   text='')
        word = {'stale': 'stale (the input snapshot changed)',
                'expired': 'expired (older than the link window)',
                'failed': 'failed', 'unconfirmed': 'unconfirmed (stopped or closed before the outcome was known)'}
        if not ok:
            tail = (f" Earlier {label.lower()} evidence is {word[state]}; recorded evidence is still shown."
                    if state not in ('missing', 'current') else '. Recorded evidence is still shown.')
            row['text'] = (f"{label} unavailable: "
                           + '; '.join((b.get('text') or '').rstrip('.') for b in blockers[:4]) + tail)
        elif state == 'missing':
            row.update(offer=True, needed=True,
                       text=f"No {label.lower()} evidence for this revision. Request a fresh confirmed "
                            f"{'launch' if kind == 'launch' else 'portal scenario'}; the operator confirms it first.")
        elif state != 'current':
            row.update(offer=True, needed=True,
                       text=f"Earlier {label.lower()} evidence is {word[state]}. Request a fresh confirmed "
                            f"{'launch' if kind == 'launch' else 'portal scenario'} instead.")
        else:
            row.update(offer=True, needed=False,
                       text=f"Current {label.lower()} evidence is recorded for this revision. A fresh confirmed "
                            f"{'launch' if kind == 'launch' else 'portal scenario'} would replace only this kind.")
        return row

    launch = one('launch', 'Godot launch', pf['ok'], launch_blockers)
    scenario = one('scenario', 'Portal scenario', pf['scenario_ok'], scenario_blockers)
    preflight = dict(ok=pf['ok'], scenario_ok=pf['scenario_ok'], content_prefix=pf['content_prefix'],
                     permission=pf['permission'], project=pf['project'], scenario=pf['scenario'],
                     tasks=pf['tasks'], manifest=pf['manifest'],
                     engines=[dict(id=e.get('id'), name=e.get('name'), version=e.get('version'), health=e.get('health'))
                              for e in pf['engines']])
    return dict(available=pf['ok'], reason=(launch_blockers[0]['text'] if launch_blockers else ''),
                revision=revision(s), fresh_needed=bool(launch['needed'] or scenario['needed']),
                needs=dict(launch=launch['needed'], scenario=scenario['needed']), launch=launch, scenario=scenario,
                blockers=[dict(code=b['code'], scope=b['scope'], text=b['text']) for b in pf['blockers'][:8]],
                notes=list(pf['notes'][:6]), preflight=preflight,
                consent='A launch or scenario always asks the operator in the local launch dialog first and runs '
                        'verified files only, in a temporary copy. No worker or model can request it.')


# ---------------------------------------------------------------- summary

def context(s):
    """Project root, content folder, current artifact or run command, and input snapshot for display."""
    from . import godot_smoke, layout
    repo = (s.get('binding') or {}).get('repo') if isinstance(s.get('binding'), dict) else None
    last = s.get('last_playable') if isinstance(s.get('last_playable'), dict) else {}
    playback = s.get('playback') if isinstance(s.get('playback'), dict) else {}
    rev = revision(s)
    try:
        folder = layout.root(s)
    except (ValueError, TypeError, KeyError):
        folder = ''
    godot = bool(godot_smoke.POLICY in (s.get('constraints') or []))
    if last.get('exe'):
        artifact = str(last['exe'])[:12]
        command = 'Build & Play (native release). Last playable artifact ' + artifact + '…'
    elif godot:
        artifact = None
        command = ('Monitor > Work > Checks: confirmed Godot launch or portal scenario of verified '
                   'files in a temporary copy.')
    else:
        artifact = None
        command = 'No reviewed artifact or run command recorded yet.'
    return dict(project_root=repo, content_folder=folder, artifact=artifact,
                artifact_revision=(str(last.get('revision'))[:12] or None) if last.get('revision') else None,
                command=command, revision=rev, revision_short=rev[:12],
                playback=dict(state=playback.get('state'), message=(playback.get('message') or '')[:160]),
                godot_permitted=godot)


def _row(s, kind, now):
    rec = latest(s, kind)
    state = _display(s, rec, now)
    row = dict(kind=kind, label=LABELS[kind], state=state, recorded=rec is not None,
               record_state=(rec or {}).get('state'), current=state == 'current',
               matches_revision=bool(rec) and rec.get('revision') == revision(s),
               revision=(rec or {}).get('revision'), at=(rec or {}).get('at'),
               source=(rec or {}).get('source'), simulated=(rec or {}).get('simulated'),
               legacy=bool((rec or {}).get('legacy')), expires=(rec or {}).get('expires'),
               result=((rec or {}).get('result') or '')[:240], detail=dict((rec or {}).get('detail') or {}),
               tool=(rec or {}).get('tool'), version=(rec or {}).get('tool_version'),
               counts=(dict(rec['counts']) if isinstance((rec or {}).get('counts'), dict) else None),
               id=(rec or {}).get('id'))
    return row


def recent(s, limit=12):
    """Newest records of all kinds, newest first, bounded."""
    found = rows(s)
    return list(reversed(found[-max(1, min(int(limit), 40)):]))


def summary(s, now=None, store=None):
    """Bounded read-only summary for Monitor > Verification and lead status. No side effects."""
    now = time.time() if now is None else float(now)
    out_rows = [_row(s, kind, now) for kind in ORDER]
    states = {row['kind']: row['state'] for row in out_rows}
    by_state = lambda name: [row['kind'] for row in out_rows if row['state'] == name]
    return dict(revision=revision(s), project=context(s), rows=out_rows, states=states,
                current=by_state('current'), missing=by_state('missing'), stale=by_state('stale'),
                failed=by_state('failed'), skipped=by_state('skipped'),
                unconfirmed=by_state('unconfirmed'), expired=by_state('expired'),
                simulated=[row['kind'] for row in out_rows if row['simulated'] is True],
                legacy=[row['kind'] for row in out_rows if row['legacy']],
                offer=launch_offer(s, now=now, store=store), note=NOTE)


def compact(s, now=None, store=None):
    """Small bounded digest for hads_status. Full rows stay in Monitor > Verification."""
    full = summary(s, now=now, store=store)
    offer = full['offer']
    return dict(revision=full['revision'], project=full['project'],
                evidence={row['kind']: dict(state=row['state'], recorded=row['recorded'],
                                              simulated=row['simulated'], source=row['source'],
                                              result=row['result'][:160], tool=row.get('tool'),
                                              version=row.get('version'), counts=row.get('counts'))
                          for row in full['rows']},
                offer=dict(available=offer['available'], reason=offer['reason'], fresh_needed=offer['fresh_needed'],
                           blockers=[b['text'][:140] for b in offer['blockers'][:4]],
                           launch=dict(offer=offer['launch']['offer'], needed=offer['launch']['needed'],
                                       text=offer['launch']['text'], state=offer['launch']['state']),
                           scenario=dict(offer=offer['scenario']['offer'], needed=offer['scenario']['needed'],
                                         text=offer['scenario']['text'], state=offer['scenario']['state'])),
                note=('Independent evidence kinds tied to the input snapshot. current/stale/missing/failed/'
                      'unconfirmed/expired; simulated marks fixture results. Full view: Monitor > Verification.'))


def report(s, now=None, store=None):
    """Plain-text bounded summary for operator pages."""
    full = summary(s, now=now, store=store)
    project = full['project']
    lines = [f"Verification evidence · input snapshot {full['revision'][:12]}",
             f"Project root: {project['project_root'] or 'not bound'} · content folder: {project['content_folder'] or 'project root'}",
             f"Artifact / command: {project['command']}"]
    offer = full['offer']
    if offer['blockers']:
        lines.append('Launch preflight blockers · ' + ' | '.join(
            f"{b['scope']}:{b['code']}: {b['text']}" for b in offer['blockers'][:6])
            + ('' if offer['preflight']['scenario_ok'] else '; portal scenario blocked'))
    else:
        lines.append('Launch preflight · no launch blockers'
                     + ('' if offer['preflight']['scenario_ok'] else '; portal scenario blocked'))
    for note in offer['notes'][:4]:
        lines.append('  Note · ' + note)
    for row in full['rows']:
        extra = []
        if row['simulated'] is True:
            extra.append('simulated / process fixture')
        elif row['simulated'] is None and row['recorded']:
            extra.append('source class not recorded')
        if row.get('tool'):
            extra.append('tool ' + str(row['tool'])[:40] + (' ' + str(row['version'])[:20] if row.get('version') else ''))
        if isinstance(row.get('counts'), dict):
            c = row['counts']
            extra.append(f"passed {c.get('passed', 0)} · failed {c.get('failed', 0)} · skipped {c.get('skipped', 0)}")
        if row['recorded'] and row['state'] != 'current':
            extra.append('recorded outcome: ' + str(row['record_state']))
        if row['source']:
            extra.append('from ' + row['source'])
        if row['at']:
            extra.append(time.strftime('%Y-%m-%d %H:%M', time.localtime(row['at'])))
        lines.append(f"  {row['label']} · {row['state']}" + (' · ' + row['result'] if row['recorded'] else '')
                     + ('  [' + ' · '.join(extra) + ']' if extra else ''))
    lines.append('  Launch offer · ' + offer['launch']['text'])
    lines.append('  Scenario offer · ' + offer['scenario']['text'])
    return '\n'.join(lines)
