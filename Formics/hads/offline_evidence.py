"""Real offline test and static-check evidence recording + strict gate helpers.

This module records the bounded outcome of a local/offline runner that already ran real static
checks or offline tests against an exact project snapshot. It NEVER executes tests, static
checkers, subprocesses, compilers, providers, network calls or model/worker paths itself, and it
never reads prompt, brief, raw worker output or credential fields. Only the caller-supplied
bounded summary (tool, version, passed/failed/skipped counts, short result note) is stored.

Records are appended through ``run_evidence.append`` with source ``offline_runner``,
``simulated=False`` and explicit tool/version/counts metadata. Synthetic data is rejected or
flagged: ``simulated=True``/unknown is refused here; synthetic-sounding tool names/versions are
refused; oversized/unbounded counts, strings or results raise ValueError. Legacy/simulated/
unknown-source records and synthetic fake-verifier `.vjson` reports are never real evidence.

Gate helpers ``real_current(s, kinds=None, now=None)`` and ``real_gate(s, kinds=None, now=None)``
(delegating to run_evidence) return only passed + current (exact snapshot digest) + simulated=False
+ non-legacy evidence with recorded tool/version and zero-failed positive counts. Skipped, failed,
unconfirmed, stale, legacy, simulated=True/None and synthetic records cannot satisfy them.
"""
import re
from pathlib import Path

from . import run_evidence
from .context import safe
from .workspace import digest, manifest, require

KINDS = run_evidence.REAL_KINDS                 # ('static_checks', 'offline_tests')
SOURCE = 'offline_runner'
MAX_COUNT = 1_000_000
MAX_SUMMARY = 280
_TOOL = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ._+()/-]{0,79}')
_VERSION = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ._+()/-]{0,39}')
_HASH = re.compile(r'[a-f0-9]{64}')
_SYNTHETIC = re.compile(r'(?i)(?:fake|simulat|synthetic|fixture|mock|dummy)')
_SENSITIVE_RESULT = re.compile(r'(?i)\b(?:prompt|raw[ _-]?output|raw[ _-]?worker[ _-]?output|private[ _-]?content'
                               r'|brief|worker[ _-]?output)\s*[:=]\s*\S+')


def _clean(value, name, pattern, length):
    require(isinstance(value, str), name + ': supply a short text value')
    value = value.strip()
    require(bool(value) and len(value) <= length and bool(pattern.fullmatch(value)),
            name + ': 1-' + str(length) + ' safe characters (letters, digits, space and ._+()/-)')
    safe(value)
    return value


def record(store, kind, *, tool, version, passed=0, failed=0, skipped=0, state=None, result=None,
           revision=None, actor='operator', simulated=False, now=None):
    """Record one real offline static-check or test run outcome for the exact input snapshot.

    Explicit operator/local-runner call only; does not run anything. Trusted-input checks match
    run_evidence.record (setup files, repository binding and exact manifest must match the
    ledger snapshot). ``revision`` is the snapshot digest the run tested (defaults to the current
    snapshot); a record kept from an older snapshot becomes stale through the normal revision
    comparison. ``state`` defaults from counts and may be passed/failed/skipped/unconfirmed only
    when consistent with bounded counts. Returns the stored evidence record.
    """
    from .claude_project import check_project
    require(kind in KINDS, 'Offline evidence kind must be static_checks or offline_tests')
    require(simulated is False,
            'Offline evidence records real runs only; simulated/unknown-simulated data is not accepted')
    tool = _clean(tool, 'tool', _TOOL, 80)
    version = _clean(version, 'version', _VERSION, 40)
    require(not _SYNTHETIC.search(tool) and not _SYNTHETIC.search(version),
            'Synthetic/simulated/fixture tools cannot be recorded as real offline evidence')
    counts = {}
    for name, value in (('passed', passed), ('failed', failed), ('skipped', skipped)):
        require(isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_COUNT,
                name + ': a non-negative integer count (bounded 1,000,000)')
        counts[name] = value
    total = counts['passed'] + counts['failed'] + counts['skipped']
    require(1 <= total <= MAX_COUNT, 'Supply a bounded positive total count of checks/tests (1-1,000,000)')
    counts['total'] = total
    if state is None:
        if counts['failed']:
            state = 'failed'
        elif counts['passed']:
            state = 'passed'
        elif counts['skipped']:
            state = 'skipped'
        else:
            state = 'unconfirmed'
    require(state in run_evidence.STATES, 'Outcome state must be passed, failed, skipped or unconfirmed')
    if state == 'passed':
        require(counts['failed'] == 0 and counts['passed'] > 0,
                'passed outcome requires failed=0 and passed>0')
    elif state == 'failed':
        require(counts['failed'] > 0, 'failed outcome requires failed>0')
    elif state == 'skipped':
        require(counts['failed'] == 0 and counts['passed'] == 0 and counts['skipped'] > 0,
                'skipped outcome requires passed=0, failed=0 and skipped>0')
    if result is None:
        result = f"{tool} {version}: {counts['passed']} passed, {counts['failed']} failed, {counts['skipped']} skipped"
    require(isinstance(result, str), 'result: supply a bounded outcome summary text')
    result = result.strip()
    require(0 < len(result) <= MAX_SUMMARY and not any(ord(ch) < 32 or ord(ch) == 127 for ch in result),
            'result: 1-' + str(MAX_SUMMARY) + ' printable characters, no control characters')
    safe(result)
    require(not _SENSITIVE_RESULT.search(result),
            'result must be a short outcome summary only; prompts/raw output/briefs are not accepted')
    if revision is None:
        revision = None
    else:
        require(isinstance(revision, str) and bool(_HASH.fullmatch(revision)),
                'revision: a 64-hex snapshot digest, or omit for the current snapshot')
    if now is not None:
        require(isinstance(now, (int, float)) and not isinstance(now, bool) and now == now
                and 0 < now < 10 ** 13, 'now: a positive finite epoch timestamp')
    actor = _clean(actor, 'actor', re.compile(r'[A-Za-z0-9_.:-]{1,48}'), 48)
    before = store.read()
    repo = Path(before['binding']['repo'])
    check_project(store, before['id'], repo)
    require(manifest(repo) == before['snapshot'],
            'Project changed outside Formics. Refresh before recording offline evidence.')
    target = digest(before['snapshot']) if revision is None else revision
    with store.edit({'run_evidence': kind}, actor=actor, acquire=True) as now_state:
        require(now_state['cursor'] == before['cursor'], 'Project changed. Refresh before recording.')
        rec = run_evidence.append(now_state, kind, state, result, revision=target, source=SOURCE,
                                  simulated=False, tool=tool, tool_version=version, counts=dict(counts),
                                  detail=dict(passed=counts['passed'], failed=counts['failed'],
                                              skipped=counts['skipped'], total=total,
                                              runner=SOURCE, kind=kind), at=now)
    return dict(rec)


def real_current(s, kinds=None, now=None):
    """Strict real-evidence rows (see run_evidence.real_current); defaults to both offline kinds."""
    return run_evidence.real_current(s, KINDS if kinds is None else kinds, now=now)


def real_gate(s, kinds=None, now=None):
    """Strict real-evidence gate summary (see run_evidence.real_gate); defaults to both kinds."""
    return run_evidence.real_gate(s, KINDS if kinds is None else kinds, now=now)
