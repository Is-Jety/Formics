"""Read-only Design search, decision lens and revision comparison.

Works on one ledger snapshot plus the content-addressed object store. Nothing here writes,
approves, resumes, dispatches or calls a model. Search covers recorded section revisions
(current, retired and historical), proposals, baselines and design-related decision receipts.
The lens reuses inventory.impact for direct citations and potential downstream work and keeps
each kind of recorded link labelled. Mentions are never dependencies or authority.
"""
import difflib
import re
from . import design, inventory
from .workspace import require

MAX_QUERY = 200
MAX_REF = 160
PAGE = 20
MAX_LINKS = 12
MAX_DIFF = 48000
MAX_SCAN = 400000          # characters of section text read while text-searching one query
KINDS = ('revision', 'proposal', 'baseline', 'receipt')
KIND_LABEL = dict(revision='Section revision', proposal='Proposal', baseline='Baseline',
                  receipt='Decision receipt')
NOTE = ('Recorded links only. Downstream work is potential impact, not confirmed drift; '
        'design mentions are text matches, never dependencies or approval.')


# ---------------------------------------------------------------- stable references

def _relation(s, key, version):
    """current / historical / retired for a recorded section version, or unknown."""
    d = design.view(s)
    x = d['sections'].get(key)
    if not x or not x.get('versions'):
        return 'unknown'
    live = design.current(s).get(key)
    latest = x['versions'][-1]['version']
    if live is None:
        if x.get('retired'):
            return 'retired' if version == latest else 'historical'
        return 'not live'
    if version == live:
        return 'current'
    return 'historical' if version < live else 'unknown revision'


def _versions(s, key):
    return [v['version'] for v in design.view(s)['sections'][key]['versions']]


def _unique_match(candidates, value, label):
    exact = [c for c in candidates if c == value]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise ValueError('Ambiguous ' + label + ': ' + value[:40])
    prefix = [c for c in candidates if len(value) >= 4 and c.startswith(value)]
    if len(prefix) == 1:
        return prefix[0]
    if len(prefix) > 1:
        raise ValueError('Ambiguous ' + label + ' prefix: ' + value[:40])
    return None


def resolve(s, ref):
    """Resolve a stable Design reference to {'kind', 'key', ...}.

    Accepted forms: SECTION (current or latest recorded version), SECTION@version,
    revision:SECTION@version, proposal:<id|unique prefix>, baseline:<id|number|unique prefix>,
    receipt:<id|unique prefix>, or a raw unique full/proposal/baseline/receipt ID."""
    require(isinstance(ref, str) and 0 < len(ref.strip()) <= MAX_REF, 'Supply a design reference')
    text = ref.strip()
    low = text.casefold()
    d = design.view(s)
    proposals = sorted(d['proposals'])
    baselines = sorted(d['baselines'])
    receipts = [r for r in (s.get('decision_receipts') or []) if isinstance(r, dict) and isinstance(r.get('id'), str)]
    receipt_ids = [r['id'] for r in receipts]

    if low.startswith('receipt:'):
        value = text.split(':', 1)[1].strip()
        key = _unique_match(receipt_ids, value, 'receipt')
        require(key, 'Unknown decision receipt. Use receipt:<id> or an unambiguous prefix')
        return dict(kind='receipt', key=key)
    if low.startswith('proposal:'):
        value = text.split(':', 1)[1].strip()
        key = _unique_match(proposals, value, 'proposal')
        require(key, 'Unknown design proposal. Use proposal:<id> or an unambiguous prefix')
        return dict(kind='proposal', key=key)
    if low.startswith('baseline:'):
        value = text.split(':', 1)[1].strip()
        if value.isdigit():
            hits = [bid for bid, b in d['baselines'].items() if b.get('number') == int(value)]
            require(len(hits) == 1, 'Unknown baseline number: ' + value[:20])
            return dict(kind='baseline', key=hits[0])
        key = _unique_match(baselines, value, 'baseline')
        require(key, 'Unknown baseline. Use baseline:<id|number> or an unambiguous prefix')
        return dict(kind='baseline', key=key)
    if low.startswith('revision:'):
        text = text.split(':', 1)[1].strip()
    elif low.startswith('section:'):
        text = text.split(':', 1)[1].strip()
    if '@' in text:
        section, _, pin = text.partition('@')
        require(design.SECTION.fullmatch(section) and section in d['sections'],
                'Unknown design section. Use a recorded section ID')
        require(pin.isdigit(), 'Use SECTION@version with a recorded integer version')
        version = int(pin)
        require(version in _versions(s, section), 'Unknown section version')
        return dict(kind='revision', key=f'{section}@{version}', section=section, version=version)
    # Raw IDs: exact match first, then a unique prefix of at least four characters.
    for kind, candidates in (('proposal', proposals), ('baseline', baselines), ('receipt', receipt_ids)):
        if text in candidates:
            return dict(kind=kind, key=text)
    short = []
    for kind, candidates in (('proposal', proposals), ('baseline', baselines), ('receipt', receipt_ids)):
        for key in candidates:
            if len(text) >= 4 and key.startswith(text):
                short.append((kind, key))
    if len(short) == 1:
        return dict(kind=short[0][0], key=short[0][1])
    require(not short, 'Ambiguous design reference prefix: ' + text[:40])
    if text in d['sections']:
        live = design.current(s).get(text)
        version = live if live is not None else d['sections'][text]['versions'][-1]['version']
        return dict(kind='revision', key=f'{text}@{version}', section=text, version=version)
    raise ValueError('Unknown design reference. Use SECTION, SECTION@version, proposal:<id>, '
                     'baseline:<id|number> or receipt:<id>')


def _resolve_parts(s, kind, key):
    require(isinstance(kind, str) and isinstance(key, str) and 0 < len(key) <= MAX_REF,
            'Supply a record kind and key')
    key = key.strip()
    d = design.view(s)
    if kind in ('revision', 'section', 'history'):
        return resolve(s, key if '@' in key or key.casefold().startswith(('revision:', 'section:'))
                       else 'revision:' + key)
    if kind in ('proposal', 'baseline', 'receipt'):
        if key.casefold().startswith(kind + ':'):
            return resolve(s, key)
        return resolve(s, kind + ':' + key)
    raise ValueError('Use record kind revision, proposal, baseline or receipt')


# ---------------------------------------------------------------- exact text and comparison

def markdown(store, s, section=None, version=None, *, ref=None):
    """Exact recorded Markdown of one section revision, without line numbers."""
    if ref is not None:
        target = resolve(s, ref)
        require(target['kind'] == 'revision', 'Exact Markdown needs a section revision reference')
        section, version = target['section'], target['version']
    d = design.view(s)
    require(isinstance(section, str) and section in d['sections'], 'Unknown design section')
    if version is None:
        live = design.current(s).get(section)
        version = live if live is not None else d['sections'][section]['versions'][-1]['version']
    require(type(version) is int and version in _versions(s, section), 'Unknown section version')
    row = next(r for r in d['sections'][section]['versions'] if r['version'] == version)
    return dict(kind='revision', id=f'{section}@{version}', ref=f'revision:{section}@{version}',
                section=section, version=version, title=row.get('title', ''),
                state=_relation(s, section, version), selected_by_proposal=row.get('proposal'),
                approved_at=row.get('approved'), markdown=design.text(store, s, section, version))


def compare(store, s, section, left=None, right=None):
    """Unified diff between two recorded versions of one section. Defaults to current."""
    d = design.view(s)
    require(isinstance(section, str) and section in d['sections'], 'Unknown design section')
    available = _versions(s, section)
    live = design.current(s).get(section)

    def pick(value, fallback):
        if value is None:
            value = fallback
        if isinstance(value, str) and value.strip().casefold() in ('current', 'latest'):
            value = live if live is not None else available[-1]
        if isinstance(value, str) and value.strip().isdigit():
            value = int(value.strip())
        require(type(value) is int and value in available, 'Unknown section version to compare')
        return value

    left = pick(left, live if live is not None else available[-1])
    right = pick(right, live if live is not None else available[-1])
    try:
        a = design.text(store, s, section, left).splitlines()
        b = design.text(store, s, section, right).splitlines()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError('Recorded section text unavailable for comparison (' + type(exc).__name__ + ')') from None
    lines = list(difflib.unified_diff(a, b, f'{section}@{left}', f'{section}@{right}', lineterm='', n=2))
    body = '\n'.join(lines)
    added = sum(x.startswith('+') and not x.startswith('+++') for x in lines)
    removed = sum(x.startswith('-') and not x.startswith('---') for x in lines)
    truncated = len(body) > MAX_DIFF
    if truncated:
        body = body[:MAX_DIFF] + '\n... (diff shortened; read the exact revisions with markdown)'
    return dict(kind='comparison', id=f'{section}@{left}:{right}', section=section, left=left, right=right,
                left_ref=f'revision:{section}@{left}', right_ref=f'revision:{section}@{right}',
                left_relation=_relation(s, section, left), right_relation=_relation(s, section, right),
                diff=body, added=added, removed=removed, same=left == right, truncated=truncated,
                note='Comparison of recorded revisions only. Nothing is applied or approved.')


def compare_ref(store, s, value):
    """Parse SECTION@LEFT:RIGHT (RIGHT defaults to current) and compare."""
    require(isinstance(value, str) and 0 < len(value.strip()) <= MAX_REF,
            'Supply SECTION@LEFT:RIGHT, e.g. MECH-JUMP@1:current')
    text = value.strip()
    section, sep, rest = text.partition('@')
    require(sep, 'Supply SECTION@LEFT:RIGHT, e.g. MECH-JUMP@1:current')
    left, colon, right = rest.partition(':')
    require(left, 'Supply the left version to compare')
    return compare(store, s, section, left, right if colon else 'current')


# ---------------------------------------------------------------- search

def _matched(haystack, tokens):
    folded = haystack.casefold()
    return all(token in folded for token in tokens)


def search(store, s, query='', kind=None, state=None, offset=0, size=PAGE):
    """Search recorded Design material by metadata and, for revision text, recorded Markdown.

    kind filters revision/proposal/baseline/receipt; state filters the recorded state
    (current, historical, retired, pending, approved, changes, declined, recorded).
    Unreadable stored text is reported, never treated as a match or silently ignored as a mismatch."""
    require(isinstance(query, str) and len(query) <= MAX_QUERY, 'Supply a search query up to 200 characters')
    require(kind in (None, '', 'all', *KINDS), 'Use kind revision, proposal, baseline or receipt')
    require(state is None or (isinstance(state, str) and len(state) <= 40), 'Invalid state filter')
    require(type(offset) is int and offset >= 0, 'Invalid offset')
    require(type(size) is int and 1 <= size <= 50, 'Invalid page size')
    kinds = KINDS if not kind or kind == 'all' else (kind,)
    tokens = [t for t in query.casefold().split() if t]
    want_state = (state or '').strip().casefold()
    d = design.view(s)
    live = design.current(s)
    entries = []
    budget = [MAX_SCAN]
    unreadable = 0
    truncated = False

    if 'revision' in kinds:
        for sec, x in sorted(d['sections'].items()):
            for row in x['versions']:
                v = row['version']
                rel = _relation(s, sec, v)
                body, missing = '', False
                if tokens:
                    if budget[0] <= 0:
                        truncated = True
                    else:
                        try:
                            body = store.get(row['hash']).decode('utf8')
                            budget[0] -= len(body)
                        except (OSError, ValueError, KeyError, TypeError, AttributeError, UnicodeError):
                            missing = True
                            unreadable += 1
                if missing and tokens:
                    # Metadata can still match; body matching was unavailable.
                    hay = ' '.join([sec, f'{sec}@{v}', row.get('title', ''), rel, 'unreadable source'])
                else:
                    hay = ' '.join([sec, f'{sec}@{v}', row.get('title', ''), rel, body])
                if _matched(hay, tokens):
                    entries.append(dict(kind='revision', id=f'{sec}@{v}', ref=f'revision:{sec}@{v}',
                                        state=rel, section=sec, version=v, title=row.get('title', ''),
                                        summary=(row.get('title', '') + f' · version {v}')[:200],
                                        source_unreadable=missing,
                                        selected_by_proposal=(row.get('proposal') or '')[:8] or None))

    if 'proposal' in kinds:
        for pid, p in sorted(d['proposals'].items(), key=lambda kv: (kv[1].get('created', 0), kv[0])):
            changes = p.get('changes') or []
            secs = [c.get('section', '') for c in changes]
            titles = [c.get('title', '') for c in changes]
            parts, missing = [], False
            if tokens:
                # Pending and historical proposal text is not a section version yet: search the
                # recorded new/old objects as well as the summary. Same bounded scan as revisions.
                for c in changes:
                    for field in ('new', 'old'):
                        h = c.get(field)
                        if not h:
                            continue
                        if budget[0] <= 0:
                            truncated = True
                            continue
                        try:
                            body = store.get(h).decode('utf8')
                            budget[0] -= len(body)
                            parts.append(body)
                        except (OSError, ValueError, KeyError, TypeError, AttributeError, UnicodeError):
                            missing = True
                            unreadable += 1
            hay = ' '.join([pid, pid[:8], p.get('summary', ''), p.get('note', ''), p.get('decision', ''),
                            p.get('approved_by', '') or '', p.get('job') or '', *secs, *titles, *parts])
            if _matched(hay, tokens):
                entries.append(dict(kind='proposal', id=pid, ref='proposal:' + pid, state=p.get('decision', ''),
                                    summary=(p.get('summary') or '')[:200], sections=secs,
                                    title=(' · '.join(t for t in titles if t))[:200] or 'Section changes',
                                    created=p.get('created'), ended=p.get('ended'),
                                    source_unreadable=missing))

    if 'baseline' in kinds:
        for bid, b in sorted(d['baselines'].items(), key=lambda kv: (kv[1].get('number', 0), kv[0])):
            secs = sorted(b.get('sections', {}))
            hay = ' '.join([bid, bid[:8], str(b.get('number', '')), b.get('number', '') and f'baseline {b.get("number")}' or '',
                            b.get('summary', ''), b.get('note', ''), b.get('decision', ''),
                            *secs, *sorted((b.get('attachments') or {}))])
            if _matched(hay, tokens):
                entries.append(dict(kind='baseline', id=bid, ref='baseline:' + bid, state=b.get('decision', ''),
                                    summary=(b.get('summary') or '')[:200], number=b.get('number'),
                                    title=f"Baseline {b.get('number', '?')}", sections=secs,
                                    created=b.get('created'), ended=b.get('ended')))

    other_receipts = 0
    if 'receipt' in kinds:
        for r in s.get('decision_receipts') or []:
            if not isinstance(r, dict) or not isinstance(r.get('id'), str):
                continue
            target = str(r.get('target') or '')
            design_related = ('design' in str(r.get('kind', '')).casefold()
                              or target in d['proposals'] or target in d['baselines'])
            if not design_related:
                other_receipts += 1
                continue
            hay = ' '.join([r['id'], r.get('kind', ''), r.get('outcome', ''), r.get('decision', ''),
                            target, target[:8], r.get('run_id') or '', str(r.get('seq') or '')])
            if _matched(hay, tokens):
                entries.append(dict(kind='receipt', id=r['id'], ref='receipt:' + r['id'], state='recorded',
                                    outcome=r.get('outcome', ''), decision=r.get('decision', ''),
                                    target=target[:40], target_short=target[:8],
                                    unconfirmed=not r.get('seq'),
                                    summary=(r.get('outcome') or 'Receipt recorded')[:200]))

    filtered = [e for e in entries
                if (not want_state or str(e.get('state', '')).casefold() == want_state)
                and (not kind or kind == 'all' or e['kind'] == kind)]
    counts = {k: sum(e['kind'] == k for e in filtered) for k in KINDS}
    page = filtered[offset:offset + size]
    end = offset + len(page)
    return dict(kind='search', query=query, kinds=list(kinds), state=state, total=len(filtered),
                counts=counts, records=page, next_offset=end if end < len(filtered) else None,
                source_unreadable=unreadable, scan_truncated=truncated,
                receipts_other_skipped=other_receipts,
                fields='Revisions: section ID, title, state and recorded Markdown. Proposals: summary, note, '
                       'decision, approver, changed section IDs/titles and recorded old/new change text. '
                       'Baselines: number, summary, note, decision and pinned section IDs (pinned revisions are '
                       'indexed individually). Receipts: ID, target, decision, outcome and run ID.',
                note=NOTE)


# ---------------------------------------------------------------- decision lens

def _receipt(s, key):
    if not key:
        return None
    for r in reversed([x for x in (s.get('decision_receipts') or []) if isinstance(x, dict)]):
        target = str(r.get('target') or '')
        if target and (target == key or key.startswith(target)):
            return dict(r)
    return None


def _related(store, s, sections, links, offset, size):
    """Aggregate recorded impacts for one or more sections, reusing inventory.impact."""
    tasks = s.get('tasks') or {}
    summaries, rows = [], []
    for sec in sections:
        x = inventory.impact(s, sec, links)
        summaries.append(dict(section=sec, state=x['state'], current=x['current'], baseline=x['baseline'],
                              approved_revision=x['approved_revision'], plan_baseline=x['plan_baseline'],
                              plan_revision=x['plan_revision'],
                              concepts_match_baseline=x['concepts_match_baseline'],
                              citations=x['citations'], downstream=x['downstream'],
                              records=len(x['records'])))
        rows.extend(dict(r, section=sec) for r in x['records'])
    assignments = [r for r in rows if r['kind'] == 'assignment']
    direct = [r for r in assignments if not r.get('via')]
    downstream = [r for r in assignments if r.get('via')]
    concepts = [r for r in rows if r['kind'] == 'concept']
    media = [r for r in rows if r['kind'] == 'asset request']
    evidence = [r for r in rows if r['kind'] in ('requirement', 'lesson')]
    cited_ids = list(dict.fromkeys(r['id'] for r in assignments))
    outputs = []
    for tid in cited_ids[:MAX_LINKS]:
        try:
            o = inventory.outputs(s, tid, size=0)
        except (ValueError, KeyError, TypeError):
            continue
        outputs.append(dict(task=tid, files=o['files'], media=o['media'], pending=o['pending'],
                            records=o['total'],
                            note='Recorded output ownership only; does not claim files are on disk.'))
    verification = []
    for tid in cited_ids[:MAX_LINKS]:
        t = tasks.get(tid)
        if not isinstance(t, dict):
            continue
        report = t.get('integration_test') if isinstance(t.get('integration_test'), dict) else None
        verification.append(dict(task=tid, path=t.get('path'), state=t.get('status', ''),
                                 attempts=t.get('attempt', 0), stage_recorded=bool(t.get('stage')),
                                 prior_draft_recorded=bool(t.get('prior_stage')),
                                 checks_recorded=len(t.get('checks') or []),
                                 checks_failed=bool(t.get('checks_failed')),
                                 recorded_tests_passed=(report or {}).get('passed'),
                                 accepted=bool(t.get('status') == 'verified'),
                                 note='Recorded ledger fields; not a fresh check or run.'))
    page = rows[offset:offset + size]
    end = offset + len(page)
    return dict(sections=summaries, records=page, total=len(rows),
                next_offset=end if end < len(rows) else None,
                direct_citations=direct[:MAX_LINKS], downstream=downstream[:MAX_LINKS],
                concepts=concepts[:MAX_LINKS], media_jobs=media[:MAX_LINKS],
                outputs=outputs, evidence=evidence[:MAX_LINKS], verification=verification,
                counts=dict(sections=len(sections), records=len(rows), citations=len(direct),
                            downstream=len(downstream), concepts=len(concepts), media=len(media),
                            evidence=len(evidence), cited_assignments=len(cited_ids)))


def lens(store, s, ref=None, offset=0, size=PAGE, *, kind=None, key=None):
    """Decision lens for a revision, proposal, baseline or receipt, keyed by stable reference.

    Shows the recorded state, approved/current revision links, direct citations, potential
    downstream work, concepts, media jobs, outputs and recorded evidence as separate labelled
    facts. Records are paged; derived lists are bounded. Nothing is approved or changed."""
    require(type(offset) is int and offset >= 0, 'Invalid offset')
    require(type(size) is int and 1 <= size <= 50, 'Invalid page size')
    if kind is not None or key is not None:
        require(kind is not None and key is not None and ref is None,
                'Use ref or kind and key, not both')
        target = _resolve_parts(s, kind, key)
    else:
        require(ref is not None, 'Supply a design reference')
        target = resolve(s, ref)
    d = design.view(s)
    what = target['kind']
    what_key = target['key']
    try:
        links, _missing = inventory.crosslinks(store, s)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # One unreadable live section must not hide the recorded state or the remaining links.
        links = {}
    base = design.approved_baseline(s) or {}
    plan = (s.get('build') or {}).get('baseline') or {}
    common = dict(
        receipt_of=_receipt(s, what_key) if what in ('proposal', 'baseline') else None,
        approved_baseline=base.get('number'), plan_baseline=plan.get('number'),
        approved_revision=base.get('sections', {}), plan_revision=d['baselines'].get(plan.get('id'), {}).get('sections', {}),
        links=dict(current=design.current(s), baseline_number=base.get('number'),
                   baseline_id=base.get('id'), plan_baseline=plan.get('number')),
    )

    if what == 'revision':
        sec, version = target['section'], target['version']
        x = d['sections'][sec]
        row = next(r for r in x['versions'] if r['version'] == version)
        live = design.current(s).get(sec)
        agg = _related(store, s, [sec], links, offset, size)
        try:
            body = design.text(store, s, sec, version)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            body = None
            body_error = type(exc).__name__
        else:
            body_error = None
        return dict(common, **agg, kind='revision', id=f'{sec}@{version}', ref=f'revision:{sec}@{version}',
                    section=sec, version=version, title=row.get('title', ''),
                    state=_relation(s, sec, version), retired=bool(x.get('retired')),
                    selected_by_proposal=row.get('proposal'), approved_at=row.get('approved'),
                    receipt=_receipt(s, row.get('proposal')),
                    revision_links=dict(current=live, current_ref=f'{sec}@{live}' if live is not None else None,
                                        approved_baseline=base.get('number'),
                                        approved_revision=base.get('sections', {}).get(sec),
                                        plan_baseline=plan.get('number'),
                                        plan_revision=d['baselines'].get(plan.get('id'), {}).get('sections', {}).get(sec)),
                    markdown=body, markdown_error=body_error,
                    history=[dict(version=r['version'], title=r.get('title', ''), proposal=r.get('proposal'),
                                  approved=r.get('approved'), relation=_relation(s, sec, r['version']))
                             for r in x['versions']],
                    notes=['Exact recorded Markdown is shown unchanged.' if body is not None else
                           'Recorded Markdown is unavailable for this revision; the link and state remain recorded.',
                           NOTE])

    if what == 'proposal':
        p = d['proposals'][what_key]
        changes, secs = [], []
        for c in p.get('changes') or []:
            sec = c['section']
            if sec not in secs:
                secs.append(sec)
            x = d['sections'].get(sec)
            applied = next((r for r in (x or {}).get('versions', []) if r.get('proposal') == what_key), None)
            current = design.current(s).get(sec)
            if p.get('decision') == 'pending':
                relation = 'pending'
            elif p.get('decision') == 'approved' and applied is not None and c.get('new'):
                relation = 'current' if applied['version'] == current else 'changed since approval'
            elif p.get('decision') == 'approved' and applied is None and not c.get('new'):
                relation = 'retired' if x and x.get('retired') else 'not current'
            elif p.get('decision') == 'approved' and applied is not None:
                relation = 'current' if applied['version'] == current else 'changed since approval'
            else:
                relation = 'not applied'
            changes.append(dict(section=sec, base=c.get('base'), title=c.get('title', ''),
                                old=c.get('old'), new=c.get('new'), added=c.get('added', 0),
                                removed=c.get('removed', 0), lines=c.get('lines'),
                                proposed_revision=(c['base'] + 1 if c.get('new') else None),
                                retires=not c.get('new'), applied=applied is not None,
                                applied_version=applied['version'] if applied else None,
                                current_version=current, relation=relation))
        try:
            diff = design.diff(store, p)
            diff_error = None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            diff, diff_error = None, type(exc).__name__
        truncated = bool(diff is not None and len(diff) > MAX_DIFF)
        if truncated:
            diff = diff[:MAX_DIFF] + '\n... (diff shortened; read exact revision Markdown with lens revision refs)'
        agg = _related(store, s, secs, links, offset, size)
        return dict(common, **agg, kind='proposal', id=what_key, ref='proposal:' + what_key,
                    short=what_key[:8], state=p.get('decision', ''), summary=p.get('summary', ''),
                    note=p.get('note', ''), created=p.get('created'), ended=p.get('ended'),
                    approved_by=p.get('approved_by'), lead_epoch=p.get('lead_epoch'), job=p.get('job'),
                    changes=changes, diff=diff, diff_truncated=truncated, diff_error=diff_error,
                    receipt=_receipt(s, what_key),
                    notes=['A proposal records intent. Only an approved change creates or retires a section version.',
                           'Exact Markdown for each affected revision is reachable with its revision reference.',
                           NOTE])

    if what == 'baseline':
        b = d['baselines'][what_key]
        secs = sorted(set((b.get('sections') or {})) | set((b.get('attachments') or {})))
        try:
            description = design.describe_baseline(store, s, b)
            description_error = None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            description, description_error = None, type(exc).__name__
        truncated = bool(description is not None and len(description) > 2000)
        excerpt = (description[:2000] + '\n... (excerpt shortened; pinned revisions are readable with markdown)') if truncated else description
        attachments = [dict(section=sec, hash=h) for sec, hashes in sorted((b.get('attachments') or {}).items())
                       for h in hashes]
        agg = _related(store, s, secs, links, offset, size)
        return dict(common, **agg, kind='baseline', id=what_key, ref='baseline:' + what_key,
                    short=what_key[:8], number=b.get('number'), state=b.get('decision', ''),
                    summary=b.get('summary', ''), note=b.get('note', ''), created=b.get('created'),
                    ended=b.get('ended'), digest=b.get('digest'), matches_current=design.matches(s, b),
                    pinned=dict(b.get('sections') or {}), attachments=attachments,
                    description_excerpt=excerpt, description_truncated=truncated,
                    description_error=description_error, receipt=_receipt(s, what_key),
                    notes=['A baseline freezes recorded section versions and approved concepts.',
                           'description_excerpt is shortened for display; each pinned revision has exact Markdown.',
                           NOTE])

    # Receipt: a recorded resume/decision outcome, not an approval or a new authority.
    receipts = [r for r in (s.get('decision_receipts') or []) if isinstance(r, dict)]
    r = next((x for x in receipts if x.get('id') == what_key), None)
    require(r is not None, 'Unknown decision receipt')
    target_id = str(r.get('target') or '')
    record = None
    secs = []
    if target_id in d['proposals']:
        p = d['proposals'][target_id]
        secs = list(dict.fromkeys(c['section'] for c in (p.get('changes') or [])))
        record = dict(kind='proposal', id=target_id, short=target_id[:8], state=p.get('decision', ''),
                      summary=(p.get('summary') or '')[:200], note=p.get('note', ''),
                      created=p.get('created'), ended=p.get('ended'), approved_by=p.get('approved_by'))
    elif target_id in d['baselines']:
        b = d['baselines'][target_id]
        secs = sorted(set((b.get('sections') or {})) | set((b.get('attachments') or {})))
        record = dict(kind='baseline', id=target_id, short=target_id[:8], number=b.get('number'),
                      state=b.get('decision', ''), summary=(b.get('summary') or '')[:200],
                      note=b.get('note', ''), created=b.get('created'), ended=b.get('ended'))
    agg = _related(store, s, secs, links, offset, size)
    return dict(common, **agg, kind='receipt', id=r['id'], ref='receipt:' + r['id'], state='recorded',
                outcome=r.get('outcome', ''), decision=r.get('decision', ''),
                receipt_kind=r.get('kind', ''), run_id=r.get('run_id'), seq=r.get('seq'),
                confirmed=bool(r.get('seq')), target=target_id[:40] or None, target_id=target_id,
                target_kind=(record or {}).get('kind') or 'outside_design', decision_record=record,
                receipt=dict(r), receipt_of=None,
                notes=['A receipt records the decision and whether auto-resume started or why it did not. '
                       'It grants no authority and changes nothing here.',
                       'Receipts that target a design proposal or baseline are listed; other operator '
                       'decisions (reviews, amendments, questions, capabilities, media) keep their own pages.',
                       NOTE])
