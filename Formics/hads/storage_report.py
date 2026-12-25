"""Read-only content-store inventory, integrity analysis and advisory pruning preview.

The store keeps immutable content-addressed objects as ``<store.folder>/objects/<sha256>``.
This module only lists, stats and (bounded) hash-checks those files plus the
``.objects-incoming`` staging directory. It never writes, renames, unlinks, copies, repairs,
restores or prunes anything; no control file, ledger state or project file is changed.
Formics has no automatic pruning policy: the preview lists objects not referenced by the
*current snapshot* for operator review only. Old checkpoints, events in the ledger,
``_backups`` folders, manual copies and concurrent/in-flight transactions may still need
those bytes; see RETENTION and the prune guidance. No retention cap is introduced.

Reference categories follow the actual ``store.put`` call sites in the application. Derived
digests (snapshot/task revisions, constraints digests, expected-content digests, workspace file
pins, external tool sha256 pins, project-test hashes, suite hashes, etc.) are *not* store object
references and are counted separately. Any 64-hex value in a structural field that is not
recognised as either is counted under ``unrecognised`` (never silently dropped) and protects
the matching object from the advisory preview.

additive estate inventory (still strictly read-only and bounded): ``locations`` and
``coverage`` show where the scan looked, what was present/readable/verified and what is
unverified; ``previews``, ``backups`` (``_backups`` snapshots by name/size only), ``ledgers``
(active and older ledgers/checkpoints structurally checked, never replayed destructively),
``caches`` (derived graph/cache locations) and ``deliveries`` (staged/rejected/late pointers
from the supplied snapshot) report recognizable locations where present. Unverified locations
are reported conservatively: they are never opened as evidence, hashed as objects, modified,
deleted or treated as disposable here. ``summary(result)`` remains the compact count dict and
``brief(source, s=None)`` returns the small default summary dict plus a short bounded text;
``report()``/``describe()`` remain available as the bounded detailed view. This module never
deletes, moves, repairs, prunes or rewrites any file, ledger, backup, preview or cache.
"""
import contextlib
import hashlib
import os
import re
import sqlite3
import stat
from collections import Counter, OrderedDict
from pathlib import Path
from .workspace import require

HASH = re.compile(r'[a-f0-9]{64}')
READ_CHUNK = 1024 * 1024
MAX_ENTRIES = 50000
VERIFY_BYTES = 64 * 1024 * 1024
DEFAULT_SAMPLE = 6
DEFAULT_PREVIEW = 12
MAX_PATH = 160

# Ordered: category key -> (description, why it is protected).
CATEGORY_SPECS = (
    ('tasks.stage', 'Recorded candidate/verified task stages (task.stage).'),
    ('tasks.evidence', 'Recorded task evidence pointers (task.evidence).'),
    ('tasks.original', 'Original workspace file bytes captured when a task was assigned (task.original).'),
    ('brought.files', 'Pictures and sounds copied from a linked project (brought[*].hash).'),
    ('tasks.replace', 'Earlier written draft that an approved redo is allowed to replace (task.replace).'),
    ('tasks.prior_stage', 'Earlier draft retained for a revision or redo (task.prior_stage).'),
    ('tasks.test_source', 'Staged candidate source recorded by checks (stage_test/integration_test/replace_test.source).'),
    ('usage.prompt', 'Stored model request prompts (usage[*].prompt: worker, planning, review, question and repair calls).'),
    ('design.section_versions', 'Approved design section versions (design.sections[*].versions[*].hash).'),
    ('design.proposal_changes', 'Design proposal old/new text versions (design.proposals[*].changes[*].old/new).'),
    ('design.planning_results', 'Planning report and draft result text (design.jobs[*].result.report).'),
    ('design.attachments', 'Approved concept attachments (design.attachments[*].hash).'),
    ('design.baseline_attachments', 'Concept hashes frozen into baselines (design.baselines[*].attachments[*]).'),
    ('looks.items', 'Design pictures and their drawings (looks.items[*].png/svg).'),
    ('assets_page', 'Pictures and sounds of assets (assets.sqlite).'),
    ('sounds', 'Recorded sounds (sounds[*].sounds[*].wav).'),
    ('looks.pictures', 'Pictures taken of code (looks.pictures[*].png).'),
    ('knowledge.sources', 'Memory record source text (knowledge[*].source).'),
    ('knowledge.sections', 'Memory record section excerpts (knowledge[*].sections).'),
    ('knowledge.evidence_concepts', 'Attachment hashes pinned as concept evidence (knowledge[*].evidence.sections[*].concepts).'),
    ('reviews.stage', 'Staged review candidates (reviews[*].stage).'),
    ('actions.receipt', 'Written-bytes receipts (actions[*].receipt).'),
    ('actions.previous', 'File bytes replaced by a compiler repair (actions[*].previous).'),
    ('actions.repair_digest', 'Compiler repair candidate digest (actions[*].digest on repair actions).'),
    ('approvals.original', 'Original file bytes recorded on write approvals (approvals[*].original).'),
    ('approvals.digest', 'Staged bytes recorded on write approvals (approvals[*].digest).'),
    ('notices.evidence', 'Evidence pointers carried by notices (notices[*].evidence).'),
    ('decisions.evidence', 'Decision evidence pointers (decisions[*].evidence).'),
    ('assets.items', 'Staged media results and approved media items (assets.items[*].hash).'),
    ('assets.late', 'Late media results kept after interruption (assets.jobs[*].late[*].hash).'),
    ('worktrees.stage', 'Checkout verification candidates (worktrees[*].stage).'),
    ('rust_gate.declined', 'Declined compiler-repair candidate hashes (rust_gate.declined[*]).'),
    ('player.approved', 'Approved native player build manifests (player.approved[*]).'),
    ('player.silent', 'Silent-audio recovery build files (player.silent[*]).'),
    ('play.last_playable', 'Last playable executable artifact (last_playable.exe).'),
    ('run_evidence.detail_object', 'Object hashes recorded in run-evidence details (run_evidence.records[*].detail.object).'),
    ('cli.last_queue_objects', 'Long console lines stored as objects (last.object / queue[*].object).'),
    ('group_apply.backups', 'Group apply approved staged content and original backups kept for reviewed apply/restore (group_apply approvals, journals, restores).'),
)
CATEGORY_ORDER = tuple(k for k, _ in CATEGORY_SPECS)
CATEGORY_DESCRIPTIONS = dict(CATEGORY_SPECS)

# Digests that are never content-store references even when they are 64 lowercase hex:
# snapshot revisions/constraints/contracts, expected-content digests, prompt fingerprints,
# git heads, external pin hashes, arguments digests.
DERIVED_KEYS = frozenset((
    'revision', 'constraints', 'contract', 'sha256', 'archive_sha256', 'prompt_hash',
    'expected', 'ticket', 'head', 'revision_base', 'arguments_digest', 'expected_hash',
    'checksum', 'base', 'event_digest',
))

# Free-form text/input subtrees skipped by the structural unknown-hash walk. They are not hash
# reference fields; known reference fields are read explicitly above. Arbitrary goal/brief/tool
# argument text that happens to look like a digest must not become a false object reference.
FREEFORM_KEYS = frozenset((
    'goal', 'brief', 'summary', 'note', 'reason', 'title', 'why', 'message', 'operator_note',
    'last_rejection', 'feedback', 'question', 'answer', 'text', 'body', 'content', 'args',
    'arguments', 'accept', 'fixture', 'tests', 'checks', 'binding', 'deps', 'children',
    'answers', 'rulings', 'models', 'choices', 'ref_history',
))

RETENTION = (
    'Formics never deletes content-store objects and this report never prunes, renames, repairs or '
    'rewrites anything. Durable/protected records are approved or in-use evidence: recorded task '
    'stages, originals, prior drafts and test sources; actions receipts/previous bytes; approvals; '
    'review stages; design versions, proposals, attachments, baselines and planning results; memory '
    'knowledge sources/sections and pinned concept evidence; media items and late results; prompts; '
    'player manifests/artifacts and run-evidence objects. Keep those objects together with the ledger '
    'and existing backups; they are evidence, not cache. Other workspace files (compiled binaries, '
    'temporary build folders, logs, caches, checkouts) are outside this content store and remain under '
    'the operator\'s own project backup policy. Current-snapshot-unreferenced objects are not proven '
    'disposable: earlier checkpoints and events retained in ledger.sqlite can still reference them '
    '(recovery.verify_history checks every checkpoint and event object), existing _backups folders and '
    'manual copies are separate snapshots, and an active writer may be staging/in-flight. Before any '
    'future pruning (which would require explicit operator decision and a new, separately reviewed '
    'feature) take a consistent offline backup of the whole project state folder, stop writers and '
    'confirm no worktree/check/action is in flight, re-run this report plus history verification, and '
    'preserve corrupt or unverified objects for investigation rather than deleting them. Backups belong '
    'in separate operator-selected locations and are never edited by Formics. This wave adds no '
    'retention cap, age limit, automatic cleanup or deletion authority.'
)

NO_DELETE_GUIDANCE = (
    'Advisory only. Never delete from this list automatically. Unreferenced by the current snapshot '
    'does not prove disposable: old checkpoints/events in ledger.sqlite, _backups snapshots, manual '
    'copies and in-flight transactions may still need the bytes. Corrupt or unverified objects should '
    'be preserved for diagnosis. A future prune would require an explicit operator decision, an '
    'offline backup and a separate reviewed implementation; referenced evidence, review, design, '
    'prompt, memory and artifact objects stay protected.'
)

NOTE = ('Read-only content-store inventory. No file, ledger, backup or project data is written, '
        'deleted or moved. Unreferenced objects are listed for advisory operator review only.')


def _clean_path(text):
    return str(text)[:MAX_PATH]


def _hash(value):
    return value if isinstance(value, str) and HASH.fullmatch(value) else None


def _iter_sequence(value):
    if isinstance(value, (list, tuple)):
        return value
    return ()


def with_assets(store, found):
    """Add what the assets of this project use. They live beside the ledger."""
    from .catalog import hashes
    from pathlib import Path
    refs, occurrences, malformed, derived = found
    mine = hashes(Path(store.folder))
    refs['assets_page'] |= mine
    occurrences['assets_page'] += len(mine)
    return found


def _collect(s):
    """Collect recognised content references, non-object digests and malformed ref counts."""
    refs = OrderedDict((key, set()) for key in CATEGORY_ORDER)
    occurrences = Counter()
    malformed = Counter()
    derived = set()

    def add(cat, value):
        if value is None or value == '':
            return
        h = _hash(value)
        if h is None:
            malformed[cat] += 1
            return
        refs[cat].add(h)
        occurrences[cat] += 1

    def add_all(cat, values):
        for value in values:
            add(cat, value)

    def dval(value):
        h = _hash(value)
        if h is not None:
            derived.add(h)

    def test_report(value, add_source=False):
        """Mark derived fields of a verification report; optionally collect candidate source."""
        if not isinstance(value, dict):
            return
        dval(value.get('hash'))
        dval(value.get('revision'))
        dval(value.get('contract'))
        if add_source:
            add('tasks.test_source', value.get('source'))
        for row in _iter_sequence(value.get('checks')):
            if isinstance(row, dict):
                dval(row.get('source'))       # workspace/overlay source fingerprint, not a store ref
                dval(row.get('contract'))

    tasks = s.get('tasks') if isinstance(s.get('tasks'), dict) else {}
    for t in tasks.values():
        if not isinstance(t, dict):
            continue
        for cat, field in (('tasks.stage', 'stage'), ('tasks.evidence', 'evidence'),
                           ('tasks.original', 'original'), ('tasks.replace', 'replace'),
                           ('tasks.prior_stage', 'prior_stage')):
            add(cat, t.get(field))
        for field in ('stage_test', 'integration_test', 'replace_test'):
            value = t.get(field)
            if isinstance(value, dict):
                add('tasks.test_source', value.get('source'))
                dval(value.get('contract'))
                dval(value.get('revision'))
            elif value not in (None, '', False):
                add('tasks.test_source', value)
        dval(t.get('revision'))
        dval(t.get('prompt_hash'))
        dval(t.get('expected'))
        dval(t.get('revision_base'))
        test_report(t.get('project_test'))

    for r in (s.get('brought') or {}).values() if isinstance(s.get('brought'), dict) else ():
        add('brought.files', r.get('hash') if isinstance(r, dict) else None)

    usage = s.get('usage') if isinstance(s.get('usage'), dict) else {}
    for row in usage.values():
        if isinstance(row, dict):
            add('usage.prompt', row.get('prompt'))
            dval(row.get('revision'))
            dval(row.get('constraints'))

    for x in _iter_sequence(s.get('knowledge')):
        if not isinstance(x, dict):
            continue
        add('knowledge.sources', x.get('source'))
        for pair in _iter_sequence(x.get('sections')):
            if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                add('knowledge.sections', pair[1])
        dval(x.get('revision'))
        ev = x.get('evidence')
        if isinstance(ev, dict):
            dval(ev.get('index'))
            dval(ev.get('revision'))
            for value in (ev.get('files') or {}).values() if isinstance(ev.get('files'), dict) else ():
                dval(value)
            secs = ev.get('sections')
            if isinstance(secs, dict):
                for pin in secs.values():
                    if isinstance(pin, dict):
                        add_all('knowledge.evidence_concepts',
                                _iter_sequence(pin.get('concepts')))

    reviews = s.get('reviews') if isinstance(s.get('reviews'), dict) else {}
    for r in reviews.values():
        if not isinstance(r, dict):
            continue
        add('reviews.stage', r.get('stage'))
        fix = r.get('fix')
        if isinstance(fix, dict):
            dval(fix.get('base'))
            for value in fix.values():
                if isinstance(value, dict):
                    dval(value.get('hash'))
                    dval(value.get('revision'))

    actions = s.get('actions') if isinstance(s.get('actions'), dict) else {}
    for a in actions.values():
        if isinstance(a, dict):
            _collect_action(a, add, dval)

    approvals = s.get('approvals') if isinstance(s.get('approvals'), dict) else {}
    for a in approvals.values():
        if not isinstance(a, dict):
            continue
        add('approvals.original', a.get('original'))
        add('approvals.digest', a.get('digest'))
        dval(a.get('revision'))
        dval(a.get('constraints'))

    notices = s.get('notices') if isinstance(s.get('notices'), dict) else {}
    for n in notices.values():
        if isinstance(n, dict):
            add('notices.evidence', n.get('evidence'))
            dval(n.get('revision'))

    for d in _iter_sequence(s.get('decisions')):
        if not isinstance(d, dict):
            continue
        add('decisions.evidence', d.get('evidence'))
        if isinstance(d.get('prior'), dict):
            _collect_action(d['prior'], add, dval)
        dval(d.get('revision'))

    assets = s.get('assets') if isinstance(s.get('assets'), dict) else {}
    for item in (assets.get('items') or {}).values() if isinstance(assets.get('items'), dict) else ():
        if isinstance(item, dict):
            add('assets.items', item.get('hash'))
    for job in (assets.get('jobs') or {}).values() if isinstance(assets.get('jobs'), dict) else ():
        if isinstance(job, dict):
            for late in _iter_sequence(job.get('late')):
                if isinstance(late, dict):
                    add('assets.late', late.get('hash'))
            dval(job.get('arguments_digest'))

    design = s.get('design') if isinstance(s.get('design'), dict) else {}
    for sec in (design.get('sections') or {}).values() if isinstance(design.get('sections'), dict) else ():
        if isinstance(sec, dict):
            for version in _iter_sequence(sec.get('versions')):
                if isinstance(version, dict):
                    add('design.section_versions', version.get('hash'))
    for proposal in (design.get('proposals') or {}).values() if isinstance(design.get('proposals'), dict) else ():
        if isinstance(proposal, dict):
            for change in _iter_sequence(proposal.get('changes')):
                if isinstance(change, dict):
                    add('design.proposal_changes', change.get('old'))
                    add('design.proposal_changes', change.get('new'))
    for job in (design.get('jobs') or {}).values() if isinstance(design.get('jobs'), dict) else ():
        if isinstance(job, dict):
            result = job.get('result')
            if isinstance(result, dict):
                add('design.planning_results', result.get('report'))
    for sec, items in (design.get('attachments') or {}).items() if isinstance(design.get('attachments'), dict) else ():
        for item in _iter_sequence(items):
            if isinstance(item, dict):
                add('design.attachments', item.get('hash'))
            elif isinstance(item, str):
                add('design.attachments', item)
    for base in (design.get('baselines') or {}).values() if isinstance(design.get('baselines'), dict) else ():
        if isinstance(base, dict):
            dval(base.get('digest'))
            arts = base.get('attachments')
            if isinstance(arts, dict):
                for hashes in arts.values():
                    if isinstance(hashes, (list, tuple)):
                        add_all('design.baseline_attachments', hashes)
                    else:
                        add('design.baseline_attachments', hashes)

    looks = s.get('looks')
    if isinstance(looks, dict):
        for part in ('items', 'pictures'):
            for row in (looks.get(part) or {}).values() if isinstance(looks.get(part), dict) else ():
                if isinstance(row, dict):
                    for field in ('png', 'svg'):
                        if row.get(field):
                            add('looks.'+part, row[field])

    for row in (s.get('sounds') or {}).values() if isinstance(s.get('sounds'), dict) else ():
        for one in row.get('sounds') or () if isinstance(row, dict) else ():
            if isinstance(one, dict) and one.get('wav'):
                add('sounds', one['wav'])

    player = s.get('player')
    if isinstance(player, dict):
        for group in ('approved', 'silent'):
            values = player.get(group)
            cat = 'player.' + group
            if isinstance(values, dict):
                add_all(cat, values.values())
            elif isinstance(values, (list, tuple)):
                add_all(cat, values)
            elif values is not None:
                add(cat, values)

    last = s.get('last_playable')
    if isinstance(last, dict):
        add('play.last_playable', last.get('exe'))
        dval(last.get('revision'))
    playback = s.get('playback')
    if isinstance(playback, dict):
        dval(playback.get('revision'))

    for slot in (s.get('worktrees') or {}).values() if isinstance(s.get('worktrees'), dict) else ():
        if isinstance(slot, dict):
            add('worktrees.stage', slot.get('stage'))
            dval(slot.get('head'))
            proof = slot.get('proof')
            if isinstance(proof, dict):
                test_report(proof.get('task_test'))
                test_report(proof.get('project'))

    gate = s.get('rust_gate')
    if isinstance(gate, dict):
        dval(gate.get('revision'))
        declined = gate.get('declined')
        if isinstance(declined, dict):
            add_all('rust_gate.declined', declined.values())
        report = gate.get('report')
        if isinstance(report, dict):
            test_report(report)

    evidence = s.get('run_evidence')
    records = evidence.get('records') if isinstance(evidence, dict) else None
    for rec in _iter_sequence(records):
        if not isinstance(rec, dict):
            continue
        dval(rec.get('revision'))
        dval(rec.get('head'))
        detail = rec.get('detail')
        if isinstance(detail, dict):
            add('run_evidence.detail_object', detail.get('object'))
            dval(detail.get('revision'))
            dval(detail.get('sha256'))
            dval(detail.get('archive_sha256'))

    last_line = s.get('last')
    if isinstance(last_line, dict):
        add('cli.last_queue_objects', last_line.get('object'))
    for item in _iter_sequence(s.get('queue')):
        if isinstance(item, dict):
            add('cli.last_queue_objects', item.get('object'))

    snap = s.get('snapshot')
    if isinstance(snap, dict):
        dval(snap.get('head'))
        dirty = snap.get('dirty')
        if isinstance(dirty, dict):
            for value in dirty.values():
                dval(value)
        index = snap.get('index')
        if isinstance(index, dict):
            for value in index.values():
                dval(value)
        else:
            dval(index)

    suite = s.get('suite')
    if isinstance(suite, dict):
        dval(suite.get('hash'))
        dval(suite.get('revision'))
    pilot = s.get('pilot')
    if isinstance(pilot, dict):
        dval(pilot.get('prompt'))
        dval(pilot.get('revision'))
        dval(pilot.get('ticket'))
    build = s.get('build')
    if isinstance(build, dict):
        auto_part = build.get('auto')
        run = auto_part.get('run') if isinstance(auto_part, dict) else None
        if isinstance(run, dict):
            dval(run.get('ticket'))
    suite_run = s.get('suite_run')
    if isinstance(suite_run, dict):
        test_report(suite_run)
    profile_report = s.get('profile_report')
    if isinstance(profile_report, dict):
        test_report(profile_report)
    for name in ('godot_smoke', 'godot_preflight'):
        sub = s.get(name)
        if isinstance(sub, dict):
            dval(sub.get('revision'))
            dval(sub.get('sha256'))
            dval(sub.get('hash'))
    # Group apply approvals/journals/restores keep staged hashes and backed-up originals; all are
    # verified content-store objects needed for a reviewed restore or retry, never disposal candidates.
    group_apply = s.get('group_apply')
    if isinstance(group_apply, dict):
        for approval in (group_apply.get('approvals') or {}).values():
            if isinstance(approval, dict):
                for row in approval.get('files') or []:
                    if isinstance(row, dict):
                        add('group_apply.backups', row.get('staged_hash'))
                        add('group_apply.backups', row.get('original_hash'))
        for journal in (group_apply.get('journals') or {}).values():
            if isinstance(journal, dict):
                for entry in journal.get('entries') or []:
                    if isinstance(entry, dict):
                        add('group_apply.backups', entry.get('staged_hash'))
                        add('group_apply.backups', entry.get('original_hash'))
        for restore in (group_apply.get('restores') or {}).values():
            if isinstance(restore, dict):
                for row in restore.get('rows') or []:
                    if isinstance(row, dict):
                        add('group_apply.backups', row.get('before_hash'))
                        add('group_apply.backups', row.get('after_hash'))
    return refs, occurrences, malformed, derived


def _collect_action(a, add, dval):
    """One action entry: receipt/previous bytes and repair digest; normal action digest is derived."""
    add('actions.receipt', a.get('receipt'))
    add('actions.previous', a.get('previous'))
    if a.get('repair') or a.get('previous') is not None:
        add('actions.repair_digest', a.get('digest'))
    else:
        dval(a.get('digest'))


def _make_walker(s, known, derived):
    """Return (unknown dict, derived counters) from a structural full-hash walk of the snapshot."""
    unknown = OrderedDict()
    derived_occ = Counter()
    derived_unique = set()

    def visit(value, path, key):
        if isinstance(value, dict):
            for k, v in value.items():
                ks = str(k)
                if ks in FREEFORM_KEYS or ks == 'storage_maintenance':
                    continue
                child = path + ('.' + ks if path else ks)
                visit(v, child, ks)
        elif isinstance(value, (list, tuple)):
            for i, v in enumerate(value):
                if isinstance(v, (dict, list, tuple)):
                    visit(v, path + '[' + str(i) + ']', key)
                elif isinstance(v, str):
                    visit(v, path + '[' + str(i) + ']', key)
        elif isinstance(value, str) and len(value) == 64 and HASH.fullmatch(value):
            if value in known:
                return
            if value in derived or key in DERIVED_KEYS:
                derived_unique.add(value)
                derived_occ[value] += 1
                return
            entry = unknown.setdefault(value, [])
            if len(entry) < 3:
                entry.append(_clean_path(path))

    visit(s, '', '')
    return unknown, derived_unique, derived_occ


def _scan_objects(store, *, verify=True, verify_limit=VERIFY_BYTES, max_entries=MAX_ENTRIES):
    """Scan only <folder>/objects and <folder>/.objects-incoming read-only; never follow links."""
    folder = Path(store.folder)
    objects_dir = folder / 'objects'
    result = dict(present=False, entries=0, scanned=0, object_count=0, object_bytes=0,
                  sizes={}, corrupt={}, verified_bytes=0, unverified=0, scan_truncated=False,
                  unverified_names=set(),
                  skipped=0, non_hash=0, unsafe=0, other_samples=[], error=None,
                  incoming=dict(present=False, count=0, bytes=0, sample=[], truncated=False))
    try:
        st = os.lstat(objects_dir)
    except OSError as exc:
        result['error'] = type(exc).__name__
        st = None
    if st is not None and stat.S_ISLNK(st.st_mode):
        result['error'] = 'ObjectsDirectoryIsLink'
    elif st is not None and stat.S_ISDIR(st.st_mode):
        result['present'] = True
        try:
            with os.scandir(objects_dir) as scan:
                names = []
                for entry in scan:
                    result['entries'] += 1
                    name = entry.name
                    try:
                        est = entry.stat(follow_symlinks=False)
                    except OSError:
                        result['unsafe'] += 1
                        continue
                    if stat.S_ISLNK(est.st_mode):
                        result['unsafe'] += 1
                        continue
                    if not stat.S_ISREG(est.st_mode):
                        result['unsafe'] += 1
                        if len(result['other_samples']) < 8:
                            result['other_samples'].append(_clean_path(name))
                        continue
                    if not HASH.fullmatch(name):
                        result['non_hash'] += 1
                        if len(result['other_samples']) < 8:
                            result['other_samples'].append(_clean_path(name))
                        continue
                    if result['object_count'] >= max_entries:
                        result['scan_truncated'] = True
                        result['skipped'] += 1
                        continue
                    result['object_count'] += 1
                    result['scanned'] += 1
                    result['sizes'][name] = est.st_size
                    result['object_bytes'] += est.st_size
                    names.append(name)
        except OSError as exc:
            result['error'] = type(exc).__name__
            names = []
        if verify:
            flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
            for name in names:
                size = result['sizes'][name]
                if verify_limit is not None and result['verified_bytes'] + size > verify_limit:
                    result['unverified'] += 1
                    result['unverified_names'].add(name)
                    continue
                path = objects_dir / name
                digest = hashlib.sha256()
                actual = 0
                try:
                    fd = os.open(str(path), flags)
                    with os.fdopen(fd, 'rb') as handle:
                        while True:
                            chunk = handle.read(READ_CHUNK)
                            if not chunk:
                                break
                            actual += len(chunk)
                            digest.update(chunk)
                    result['verified_bytes'] += actual
                except OSError as exc:
                    result['corrupt'][name] = dict(error=type(exc).__name__, bytes=size)
                    continue
                if actual != size:
                    result['sizes'][name] = actual
                    result['object_bytes'] += actual - size
                if digest.hexdigest() != name:
                    result['corrupt'][name] = dict(error='hash mismatch', bytes=result['sizes'][name])
        else:
            result['unverified'] = len(names)
    incoming = folder / '.objects-incoming'
    try:
        ist = os.lstat(incoming)
    except OSError:
        ist = None
    if ist is not None and stat.S_ISDIR(ist.st_mode) and not stat.S_ISLNK(ist.st_mode):
        inc = result['incoming']
        inc['present'] = True
        try:
            with os.scandir(incoming) as scan:
                for entry in scan:
                    try:
                        est = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if not stat.S_ISREG(est.st_mode) or stat.S_ISLNK(est.st_mode):
                        continue
                    inc['count'] += 1
                    inc['bytes'] += est.st_size
                    if len(inc['sample']) < 8:
                        inc['sample'].append(_clean_path(entry.name))
                    else:
                        inc['truncated'] = True
        except OSError:
            inc['truncated'] = True
    return result


# ---------------------------------------------------------------- estate inventory (additive, read-only)

ESTATE_LIMIT = 24
ESTATE_ENTRIES = 500
PREVIEW_NAMES = ('previews', '_previews', '.previews', 'preview', 'thumbs', 'thumbnails')
CACHE_NAMES = ('_cache', '.cache', 'cache', 'caches', '_rust_cache')


def _dir_summary(path, max_entries=ESTATE_ENTRIES):
    """Shallow, bounded listing of one directory: names/bytes only, never following links."""
    out = dict(present=False, readable=False, entries=0, files=0, dirs=0, bytes=0, other=0,
               sample=[], truncated=False, error=None)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return out
    except OSError as exc:
        out['error'] = type(exc).__name__
        return out
    out['present'] = True
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        out['error'] = 'UnsafeDirectory'
        return out
    out['readable'] = True
    try:
        with os.scandir(path) as scan:
            for i, entry in enumerate(scan):
                if i >= max_entries:
                    out['truncated'] = True
                    break
                out['entries'] += 1
                try:
                    est = entry.stat(follow_symlinks=False)
                except OSError:
                    out['other'] += 1
                    continue
                if stat.S_ISLNK(est.st_mode):
                    out['other'] += 1
                elif stat.S_ISDIR(est.st_mode):
                    out['dirs'] += 1
                elif stat.S_ISREG(est.st_mode):
                    out['files'] += 1
                    out['bytes'] += est.st_size
                    if len(out['sample']) < 6:
                        out['sample'].append(_clean_path(entry.name))
                else:
                    out['other'] += 1
    except OSError as exc:
        out['readable'] = False
        out['error'] = type(exc).__name__
    return out


def _ledger_finding(path):
    """Bounded structural read of one SQLite ledger (never writes); no payload text is returned."""
    path = Path(path)
    out = dict(present=False, bytes=0, readable=False, schema=None, events=0, checkpoints=0,
               latest_cursor=None, integrity=None, error=None)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return out
    except OSError as exc:
        out['error'] = type(exc).__name__
        return out
    out['present'] = True
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        out['error'] = 'NotARegularFile'
        return out
    out['bytes'] = st.st_size
    try:
        with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
            out['schema'] = db.execute('pragma user_version').fetchone()[0]
            out['integrity'] = db.execute('pragma integrity_check').fetchone()[0] == 'ok'
            out['events'] = db.execute('select count(*) from events').fetchone()[0]
            out['checkpoints'] = db.execute('select count(*) from checkpoints').fetchone()[0]
            out['latest_cursor'] = db.execute('select max(seq) from events').fetchone()[0]
            out['readable'] = True
    except (sqlite3.Error, OSError, ValueError) as exc:
        out['error'] = type(exc).__name__
    return out


def _backup_entries(folder):
    out = dict(present=False, count=0, entries=[], truncated=False, error=None, verified=False,
               note='Backup directories are separate snapshots: listed by name/size only, not '
                    'hash-verified or modified here, and never treated as disposable.')
    seen = set()
    for root in (folder.parent / '_backups', folder / '_backups'):
        try:
            st = os.lstat(root)
        except FileNotFoundError:
            continue
        except OSError as exc:
            out['error'] = type(exc).__name__
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            out['error'] = 'UnsafeBackupsDirectory'
            continue
        out['present'] = True
        try:
            with os.scandir(root) as scan:
                for i, entry in enumerate(scan):
                    if i >= ESTATE_LIMIT:
                        out['truncated'] = True
                        break
                    try:
                        est = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if not stat.S_ISDIR(est.st_mode) or stat.S_ISLNK(est.st_mode):
                        continue
                    ident = str(root) + '/' + entry.name
                    if ident in seen:
                        continue
                    seen.add(ident)
                    out['count'] += 1
                    bdir = root / entry.name
                    ledger = _ledger_finding(bdir / 'ledger.sqlite')
                    objects = _dir_summary(bdir / 'objects')
                    manifest = (bdir / 'manifest.json').is_file()
                    out['entries'].append(dict(
                        name=_clean_path(entry.name), ledger=ledger, objects_files=objects['files'],
                        objects_bytes=objects['bytes'], manifest=manifest, has_ledger=ledger['present']))
        except OSError as exc:
            out['error'] = type(exc).__name__
            out['truncated'] = True
    return out


def _older_ledgers(folder, backups):
    rows = []
    for entry in backups['entries']:
        if entry['ledger']['present']:
            rows.append(dict(name='_backups/' + entry['name'], source='backup', **entry['ledger']))
    try:
        names = sorted(p.name for p in folder.iterdir() if p.name.startswith('ledger') and '.sqlite' in p.name)
    except OSError:
        names = []
    skip = {'ledger.sqlite', 'ledger.sqlite-wal', 'ledger.sqlite-shm', 'ledger.sqlite-journal'}
    for name in names:
        if name in skip or name in ('ledger.sqlite-wal', 'ledger.sqlite-shm'):
            continue
        if name.startswith('ledger.') and name not in ('ledger.sqlite',):
            # e.g. ledger.sqlite.bak / ledger.sqlite.old
            pass
        elif not name.endswith('.sqlite') and '.sqlite.' not in name:
            continue
        if len(rows) >= ESTATE_LIMIT:
            break
        rows.append(dict(name=_clean_path(name), source='local', **_ledger_finding(folder / name)))
    return rows


def _deliveries(s, present, sizes, corrupt, sample):
    staged, rejected, late = [], [], []
    assets = s.get('assets') if isinstance(s.get('assets'), dict) else {}
    items = assets.get('items') if isinstance(assets.get('items'), dict) else {}
    for key, item in items.items():
        if not isinstance(item, dict) or _hash(item.get('hash')) is None:
            continue
        h = item['hash']
        row = dict(id=_clean_path(key)[:24], hash=h, decision=item.get('decision'), type=item.get('type'),
                   job=item.get('job'), present=h in present, bytes=sizes.get(h),
                   corrupt=h in corrupt)
        if item.get('decision') == 'pending':
            staged.append(row)
        elif item.get('decision') in ('declined', 'rejected'):
            rejected.append(row)
    reviews = s.get('reviews') if isinstance(s.get('reviews'), dict) else {}
    for key, review in reviews.items():
        if not isinstance(review, dict) or _hash(review.get('stage')) is None:
            continue
        h = review['stage']
        row = dict(id=_clean_path(key)[:24], hash=h, decision=review.get('decision'), type='review',
                   job=None, present=h in present, bytes=sizes.get(h), corrupt=h in corrupt)
        if review.get('decision') == 'pending':
            staged.append(row)
        elif review.get('decision') in ('declined', 'rejected'):
            rejected.append(row)
    jobs = assets.get('jobs') if isinstance(assets.get('jobs'), dict) else {}
    for job in jobs.values():
        if not isinstance(job, dict):
            continue
        for item in _iter_sequence(job.get('late')):
            if not isinstance(item, dict) or _hash(item.get('hash')) is None:
                continue
            h = item['hash']
            late.append(dict(id=_clean_path(job.get('id') or '?')[:24], hash=h,
                             decision='staged' if item.get('staged') else 'late', type=item.get('type'),
                             job=job.get('id'), present=h in present, bytes=sizes.get(h),
                             corrupt=h in corrupt))

    def pack(rows):
        shown = rows[:sample]
        return dict(count=len(rows), present=sum(1 for r in rows if r['present']),
                    missing=sum(1 for r in rows if not r['present']),
                    corrupt=sum(1 for r in rows if r['corrupt']),
                    bytes=sum(r['bytes'] for r in rows if r['present'] and r['bytes'] is not None),
                    sample=shown, truncated=len(rows) > len(shown))

    return dict(staged=pack(staged), rejected=pack(rejected), late=pack(late),
                verified=None,
                note='Staged/rejected delivery pointers from the snapshot only (media items, review '
                     'stages, late results); objects are not changed, and present copies remain '
                     'protected until the operator decides them.')


def _estate(store, s, *, sample, scan):
    folder = Path(store.folder)
    previews = dict(present=False, dirs=[], count=0, files=0, bytes=0, truncated=False, verified=False,
                    note='Preview/thumbnail folders were listed only; contents were not opened, hashed '
                         'or modified and are treated as unverified locations.')
    for name in PREVIEW_NAMES:
        summ = _dir_summary(folder / name)
        if summ['present']:
            previews['dirs'].append(dict(name=name, **summ))
            previews['files'] += summ['files']
            previews['bytes'] += summ['bytes']
            previews['truncated'] = previews['truncated'] or summ['truncated'] or not summ['readable']
    previews['present'] = bool(previews['dirs'])
    previews['count'] = len(previews['dirs'])
    previews['dirs'] = previews['dirs'][:sample]
    previews['truncated'] = previews['truncated'] or previews['count'] > len(previews['dirs'])

    backups = _backup_entries(folder)
    older = _older_ledgers(folder, backups)
    active = _ledger_finding(folder / 'ledger.sqlite')
    ledgers = dict(active=dict(active, path='ledger.sqlite'), events=active['events'],
                   checkpoints=active['checkpoints'],
                   older=dict(count=len(older), sample=older[:sample], truncated=len(older) > sample),
                   verified=bool(active['readable'] and active['integrity']),
                   note='Structural SQLite checks only (integrity, event/checkpoint counts); full '
                        'replay verification remains recovery.verify_history. Older ledgers are '
                        'reported and protected, never rewritten or removed.')
    backups_report = dict(backups)
    backups_report['entries'] = backups['entries'][:sample]
    backups_report['truncated'] = backups['truncated'] or backups['count'] > len(backups_report['entries'])

    caches = dict(present=False, items=[], count=0, files=0, bytes=0, truncated=False, verified=False,
                  note='Derived graph/cache locations are reported as unverified; they are never '
                       'opened as objects, hashed as evidence or reclaimed by maintenance previews.')
    for name in CACHE_NAMES:
        summ = _dir_summary(folder / name)
        if summ['present']:
            caches['items'].append(dict(name=name, kind='directory', **summ))
            caches['files'] += summ['files']
            caches['bytes'] += summ['bytes']
            caches['truncated'] = caches['truncated'] or summ['truncated'] or not summ['readable']
            caches['present'] = True
    for name in ('graph.sqlite', 'graph.sqlite-wal', 'graph.sqlite-shm'):
        try:
            st = os.lstat(folder / name)
        except FileNotFoundError:
            continue
        except OSError:
            caches['items'].append(dict(name=name, kind='file', present=True, readable=False, entries=0,
                                        files=0, dirs=0, bytes=0, other=0, sample=[], truncated=False,
                                        error='StatError'))
            caches['present'] = True
            continue
        if stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode):
            caches['items'].append(dict(name=name, kind='file', present=True, readable=True, entries=1,
                                        files=1, dirs=0, bytes=st.st_size, other=0, sample=[],
                                        truncated=False, error=None))
            caches['files'] += 1
            caches['bytes'] += st.st_size
        else:
            caches['items'].append(dict(name=name, kind='file', present=True, readable=False, entries=0,
                                        files=0, dirs=0, bytes=0, other=0, sample=[], truncated=False,
                                        error='UnsafeFile'))
            caches['truncated'] = True
        caches['present'] = True
    caches['count'] = len(caches['items'])
    caches['items'] = caches['items'][:sample + 4]

    deliveries = _deliveries(s, set(scan['sizes']), scan['sizes'], scan['corrupt'], sample)

    incoming = scan['incoming']
    locations = [
        dict(name='objects', path='objects/', present=scan['present'], readable=scan['error'] is None,
             entries=scan['scanned'], bytes=sum(scan['sizes'].values()), verified=None,
             truncated=scan['scan_truncated'],
             note='Active content-addressed objects; per-object hash verification is under verification.'),
        dict(name='objects-incoming', path='.objects-incoming', present=incoming['present'],
             readable=incoming.get('error') is None, entries=incoming['count'], bytes=incoming['bytes'],
             verified=False, truncated=incoming['truncated'],
             note='Partial staging files; never treated as verified objects or deleted here.'),
        dict(name='previews', path=','.join(PREVIEW_NAMES[:3]) + '/...', present=previews['present'],
             readable=not any(not d['readable'] for d in previews['dirs']), entries=previews['files'],
             bytes=previews['bytes'], verified=False, truncated=previews['truncated'], note=previews['note']),
        dict(name='backups', path='_backups/', present=backups['present'],
             readable=backups['error'] is None, entries=backups['count'],
             bytes=sum(e['ledger']['bytes'] + e['objects_bytes'] for e in backups['entries']),
             verified=False, truncated=backups['truncated'], note=backups['note']),
        dict(name='ledgers', path='ledger.sqlite', present=active['present'],
             readable=active['readable'], entries=active['checkpoints'], bytes=active['bytes'],
             verified=ledgers['verified'], truncated=len(older) > len(ledgers['older']['sample']),
             note=ledgers['note']),
        dict(name='caches', path='graph.sqlite,' + CACHE_NAMES[0] + '/...', present=caches['present'],
             readable=not any(not i.get('readable') for i in caches['items']), entries=caches['files'],
             bytes=caches['bytes'], verified=False, truncated=caches['truncated'], note=caches['note']),
        dict(name='deliveries', path='snapshot delivery pointers',
             present=bool(deliveries['staged']['count'] or deliveries['rejected']['count'] or deliveries['late']['count']),
             readable=True, entries=deliveries['staged']['count'] + deliveries['rejected']['count'] + deliveries['late']['count'],
             bytes=deliveries['staged']['bytes'] + deliveries['rejected']['bytes'] + deliveries['late']['bytes'],
             verified=None,
             truncated=deliveries['staged']['truncated'] or deliveries['rejected']['truncated'] or deliveries['late']['truncated'],
             note=deliveries['note']),
    ]
    truncated = bool(previews['truncated'] or backups['truncated'] or caches['truncated']
                     or len(older) > len(ledgers['older']['sample'])
                     or any(loc['truncated'] for loc in locations))
    coverage = dict(searched=[loc['name'] for loc in locations],
                    present=[loc['name'] for loc in locations if loc['present']],
                    verified=[loc['name'] for loc in locations if loc['verified'] is True],
                    unverified=[loc['name'] for loc in locations if loc['verified'] is False],
                    truncated=[loc['name'] for loc in locations if loc['truncated']],
                    complete=not truncated,
                    bounds=dict(entries=ESTATE_ENTRIES, backups=ESTATE_LIMIT, sample=sample),
                    note='Where this read-only scan looked and what could be verified. Unverified or '
                         'unreadable locations (previews, caches, backups, staging) are reported '
                         'conservatively and never treated as disposable.')
    return dict(previews=previews, backups=backups_report, ledgers=ledgers, caches=caches,
                deliveries=deliveries, locations=locations, coverage=coverage, truncated=truncated)


def report(store, s=None, *, sample=DEFAULT_SAMPLE, preview=DEFAULT_PREVIEW, verify=True,
           verify_limit=VERIFY_BYTES, max_entries=MAX_ENTRIES):
    """Read-only bounded inventory of one project's content store.

    store: real Store (or store-like object with ``folder``; ``read()`` is used when s is None).
    s: current ledger snapshot; optional for a real Store, required for a store-like fixture.
    sample/preview cap list sizes (totals remain exact unless ``truncated``/``scan_truncated``).
    """
    if s is None:
        if store is None or isinstance(store, dict):
            raise ValueError('Supply a store with a folder to scan')
        reader = getattr(store, 'read', None)
        if not callable(reader):
            raise ValueError('Supply a ledger snapshot')
        s = reader()
    if not isinstance(s, dict):
        raise ValueError('Supply a ledger snapshot')
    if store is None or not hasattr(store, 'folder'):
        raise ValueError('Storage report needs a store folder')
    sample = max(0, min(int(sample), 24))
    preview = max(0, min(int(preview), 64))
    if verify_limit is not None:
        verify_limit = max(0, int(verify_limit))
    max_entries = max(1, int(max_entries))

    refs, occurrences, malformed, derived = with_assets(store, _collect(s))
    known = set().union(*refs.values()) if refs else set()
    unknown, derived_unique, derived_occ = _make_walker(s, known, derived)
    scan = _scan_objects(store, verify=verify, verify_limit=verify_limit, max_entries=max_entries)
    present = set(scan['sizes'])
    sizes = scan['sizes']
    corrupt = scan['corrupt']
    unknown_values = set(unknown)
    protected = known | unknown_values

    categories = OrderedDict()
    for cat in CATEGORY_ORDER:
        values = refs[cat]
        in_present = values & present
        ordered = sorted(in_present)
        shown = ordered[:sample]
        categories[cat] = dict(
            description=CATEGORY_DESCRIPTIONS[cat], refs=len(values), occurrences=occurrences[cat],
            present=len(in_present), missing=len(values - present),
            corrupt=len(values & set(corrupt)), bytes=sum(sizes.get(h, 0) for h in in_present),
            sample=shown, sample_truncated=len(ordered) > len(shown))

    def cats_of(h):
        return [cat for cat in CATEGORY_ORDER if h in refs[cat]]

    missing_hashes = sorted(known - present)
    corrupt_refs = sorted(set(corrupt) & known)
    shared = sorted(h for h in known if len(cats_of(h)) > 1)
    missing = [dict(hash=h, categories=cats_of(h)) for h in missing_hashes[:sample]]
    corrupt_list = [dict(hash=h, bytes=sizes.get(h), categories=cats_of(h),
                         error=corrupt[h].get('error')) for h in sorted(corrupt)[:sample]]
    shared_rows = [dict(hash=h, bytes=sizes.get(h), categories=cats_of(h)) for h in shared[:sample]]
    unknown_rows = []
    for h in sorted(unknown)[:sample]:
        unknown_rows.append(dict(hash=h, present=h in present, bytes=sizes.get(h),
                                 paths=unknown[h]))
    unreferenced = present - protected
    unreferenced_hashes = sorted(unreferenced, key=lambda h: (-sizes.get(h, 0), h))

    def item(h):
        reasons = ['not referenced by the current snapshot']
        if not sizes.get(h):
            reasons.append('zero-byte object')
        if h in corrupt:
            reasons.append('corrupt: ' + str(corrupt[h].get('error', 'hash check failed'))
                           + ' - preserve for investigation, do not delete blindly')
        if verify and h in scan['unverified_names']:
            reasons.append('unverified: hash check bound reached; preserve until checked')
        verified = None
        if verify:
            verified = h not in corrupt and h not in scan['unverified_names']
        return dict(hash=h, bytes=sizes.get(h, 0), corrupt=h in corrupt,
                    verified=verified,
                    reasons=reasons)

    # Verification completeness: every object was read and hash-checked under the byte bound.
    verification_complete = bool(verify and scan['unverified'] == 0 and not scan['scan_truncated'])
    if scan['unverified'] and verify:
        reason = 'Hash verification bound reached; remaining objects are unverified.'
    elif not verify:
        reason = 'Hash verification was not requested.'
    elif scan['scan_truncated']:
        reason = 'Object scan entry bound reached; additional entries were not inspected.'
    else:
        reason = 'All scanned objects were hash-checked.'
    candidates = [item(h) for h in unreferenced_hashes[:preview]]
    protected_categories = [
        dict(category=cat, refs=len(refs[cat]), present=len(refs[cat] & present),
             bytes=sum(sizes.get(h, 0) for h in refs[cat] & present),
             missing=len(refs[cat] - present), corrupt=len(refs[cat] & set(corrupt)))
        for cat in CATEGORY_ORDER if refs[cat]]
    prune = dict(
        advisory=True, destructive=False, policy=NO_DELETE_GUIDANCE,
        basis='Objects present under objects/ whose names are not referenced by the supplied snapshot '
              'and not recognised as unknown structural hashes.',
        unreferenced_count=len(unreferenced_hashes),
        unreferenced_bytes=sum(sizes.get(h, 0) for h in unreferenced_hashes),
        limit=preview, truncated=len(unreferenced_hashes) > len(candidates),
        candidates=candidates,
        protected_refs=len(known), protected_present=len(known & present),
        protected_unknown=len(unknown_values), protected_unknown_present=len(unknown_values & present),
        protected_categories=protected_categories)
    verification = dict(complete=verification_complete, bytes_verified=scan['verified_bytes'],
                        limit_bytes=verify_limit, unverified=scan['unverified'],
                        corrupt=len(corrupt), reason=reason)
    estate = _estate(store, s, sample=sample, scan=scan)
    totals = dict(
        objects=len(present), object_bytes=sum(sizes.values()), recorded_ref_occurrences=sum(occurrences.values()),
        unique_recorded_refs=len(known), present_referenced=len(known & present),
        referenced_bytes=sum(sizes.get(h, 0) for h in known & present),
        missing_referenced=len(missing_hashes), corrupt_referenced=len(corrupt_refs),
        shared_refs=len(shared), malformed_ref_fields=sum(malformed.values()),
        unrecognised_hashes=len(unknown_values),
        protected_refs=len(protected), protected_present=len(protected & present),
        unreferenced_objects=len(unreferenced_hashes),
        unreferenced_bytes=sum(sizes.get(h, 0) for h in unreferenced_hashes))
    truncated = bool(scan['scan_truncated'] or scan['incoming']['truncated']
                     or len(corrupt) > sample or len(missing_hashes) > sample
                     or len(shared) > sample or len(unknown_values) > sample
                     or len(unreferenced_hashes) > preview
                     or any(v['sample_truncated'] for v in categories.values())
                     or estate['truncated'])
    return dict(
        kind='storage_report', read_only=True, project=s.get('id'), cursor=s.get('cursor'),
        note=NOTE,
        objects=dict(present=scan['present'], folder='objects', count=len(present),
                     bytes=sum(sizes.values()), directory_entries=scan['entries'],
                     non_hash_entries=scan['non_hash'], unsafe_entries=scan['unsafe'],
                     other_samples=scan['other_samples'], scan_truncated=scan['scan_truncated'],
                     skipped=scan['skipped'], error=scan['error']),
        verification=verification,
        categories=categories,
        totals=totals,
        missing=dict(count=len(missing_hashes), sample=missing, truncated=len(missing_hashes) > len(missing)),
        corrupt=dict(count=len(corrupt), referenced=len(corrupt_refs), sample=corrupt_list,
                     truncated=len(corrupt) > len(corrupt_list)),
        shared=dict(count=len(shared), sample=shared_rows, truncated=len(shared) > len(shared_rows)),
        unrecognised=dict(count=len(unknown_values), occurrences=sum(len(v) for v in unknown.values()),
                          present=len(unknown_values & present), sample=unknown_rows,
                          truncated=len(unknown_values) > len(unknown_rows),
                          note='64-hex structural values outside recognised reference and derived-digest '
                               'fields. They are counted (never dropped), protect matching objects, and '
                               'may be references from a newer/legacy field; inspect before any prune.'),
        derived=dict(unique=len(derived_unique), occurrences=sum(derived_occ.values()),
                     note='Non-object digests recorded in the snapshot (revisions, constraints, contracts, '
                          'expected-content digests, workspace file pins, external sha256 pins, suite/test '
                          'hashes, fingerprints). Not content-store references; never counted as missing.'),
        malformed=dict(total=sum(malformed.values()),
                       by_category={k: v for k, v in sorted(malformed.items()) if v},
                       note='Non-hash values recorded in reference fields are counted only; raw values '
                            'are not repeated in this report.'),
        incoming=scan['incoming'],
        locations=estate['locations'],
        previews=estate['previews'],
        backups=estate['backups'],
        ledgers=estate['ledgers'],
        caches=estate['caches'],
        deliveries=estate['deliveries'],
        coverage=estate['coverage'],
        prune=dict(prune, retention=RETENTION),
        retention=RETENTION,
        truncated=truncated)


def prune_preview(store, s=None, *, sample=24, verify=True, verify_limit=VERIFY_BYTES,
                  max_entries=MAX_ENTRIES):
    """Advisory prune preview only (see report()['prune']). Never deletes or mutates anything."""
    limit = max(0, min(int(sample), 64))
    return report(store, s, sample=2, preview=limit, verify=verify, verify_limit=verify_limit,
                  max_entries=max_entries)['prune']


def summary(result):
    """Compact bounded counts from a report() result (or pass a store: summary(report(store,s)))."""
    if not isinstance(result, dict) or result.get('kind') != 'storage_report':
        raise ValueError('Supply a storage report result')
    t = result['totals']
    return dict(kind='storage_summary', project=result.get('project'), cursor=result.get('cursor'),
                objects=t['objects'], object_bytes=t['object_bytes'],
                referenced=t['present_referenced'], referenced_bytes=t['referenced_bytes'],
                missing=t['missing_referenced'], corrupt=result['corrupt']['count'],
                corrupt_referenced=t['corrupt_referenced'], unrecognised=t['unrecognised_hashes'],
                unreferenced=t['unreferenced_objects'], unreferenced_bytes=t['unreferenced_bytes'],
                incoming=result['incoming']['count'],
                verification_complete=result['verification']['complete'],
                truncated=bool(result.get('truncated')))


def brief(source, s=None, *, text_limit=800, sample=3, preview=4, verify=True,
          verify_limit=VERIFY_BYTES, max_entries=MAX_ENTRIES):
    """Compact default for `hads_storage`: small dict (summary + estate findings + warnings) and
    one short bounded text line. Detailed `report()` stays available on request."""
    result = source if isinstance(source, dict) and source.get('kind') == 'storage_report' else report(
        source, s, sample=sample, preview=preview, verify=verify, verify_limit=verify_limit,
        max_entries=max_entries)
    summ = summary(result)
    findings = dict(
        previews_dirs=result['previews']['count'], previews_files=result['previews']['files'],
        backups=result['backups']['count'], older_ledgers=result['ledgers']['older']['count'],
        active_ledger_bytes=result['ledgers']['active']['bytes'],
        cache_items=result['caches']['count'], caches_bytes=result['caches']['bytes'],
        staged_deliveries=result['deliveries']['staged']['count'],
        rejected_deliveries=result['deliveries']['rejected']['count'],
        late_deliveries=result['deliveries']['late']['count'],
        unverified_locations=len(result['coverage']['unverified']))
    warnings = []
    if not result['verification']['complete']:
        warnings.append('Hash verification incomplete; unverified objects are protected')
    if result['corrupt']['count']:
        warnings.append(str(result['corrupt']['count']) + ' corrupt object(s); preserve for investigation')
    if result['totals']['missing_referenced']:
        warnings.append(str(result['totals']['missing_referenced']) + ' referenced object(s) missing')
    if result['incoming']['count']:
        warnings.append(str(result['incoming']['count']) + ' staging leftover(s); not verified objects')
    if result['previews']['count']:
        warnings.append(str(result['previews']['count']) + ' unverified preview location(s)')
    if result['caches']['count']:
        warnings.append(str(result['caches']['count']) + ' unverified cache location(s)')
    if result['backups']['count']:
        warnings.append(str(result['backups']['count']) + ' backup snapshot(s) present; protected, never edited')
    if findings['staged_deliveries'] or findings['rejected_deliveries']:
        warnings.append(str(findings['staged_deliveries']) + ' staged / '
                        + str(findings['rejected_deliveries']) + ' rejected delivery pointer(s) in snapshot')
    if not result['coverage']['complete']:
        warnings.append('Estate scan truncated; treat findings conservatively')
    warnings = warnings[:8]
    text = ('Storage brief (read only; nothing deleted, moved or repaired): objects='
            + str(summ['objects']) + ' (' + str(summ['object_bytes']) + ' bytes), referenced='
            + str(summ['referenced']) + ' present, missing=' + str(summ['missing']) + ', corrupt='
            + str(summ['corrupt']) + ', unrecognised=' + str(summ['unrecognised']) + ', unreferenced='
            + str(summ['unreferenced']) + ' advisory; incoming=' + str(summ['incoming'])
            + '; previews=' + str(findings['previews_files']) + ' file(s) in ' + str(findings['previews_dirs'])
            + ' dir(s); backups=' + str(findings['backups']) + '; older ledgers='
            + str(findings['older_ledgers']) + '; caches=' + str(findings['cache_items'])
            + '; staged/rejected deliveries=' + str(findings['staged_deliveries']) + '/'
            + str(findings['rejected_deliveries']) + '. Warnings: ' + ('; '.join(warnings) if warnings else 'none') + '.')
    limit = max(200, min(int(text_limit), 4000))
    if len(text) > limit:
        mark = ' ... (brief shortened)'
        text = text[:max(0, limit - len(mark))] + mark
    return dict(kind='storage_brief', read_only=True, project=result.get('project'),
                cursor=result.get('cursor'), summary=summ, findings=findings, warnings=warnings,
                text=text, note='Compact read-only default. Detailed bounded report remains available '
                                'via report(); nothing is deleted, moved, repaired or reset by either.')


def describe(source, s=None, *, limit=6000, sample=4, preview=8, verify=True,
             verify_limit=VERIFY_BYTES, max_entries=MAX_ENTRIES):
    """Bounded plain-text description of a report result or store (operator/console helper)."""
    result = source if isinstance(source, dict) and source.get('kind') == 'storage_report' else report(
        source, s, sample=sample, preview=preview, verify=verify, verify_limit=verify_limit,
        max_entries=max_entries)
    limit = max(400, min(int(limit), 40000))
    t = result['totals']
    scan = result['objects']
    ver = result['verification']
    lines = ['CONTENT-STORE STORAGE REPORT (read only · advisory only)',
             'Project: ' + str(result.get('project')) + ' · cursor ' + str(result.get('cursor')),
             'Objects: ' + str(t['objects']) + ' · ' + str(t['object_bytes']) + ' bytes · '
             + str(scan['non_hash_entries']) + ' non-hash / ' + str(scan['unsafe_entries']) + ' unsafe entries',
             'Referenced by snapshot: ' + str(t['unique_recorded_refs']) + ' unique hashes ('
             + str(t['present_referenced']) + ' present, ' + str(t['referenced_bytes']) + ' bytes); '
             + str(t['missing_referenced']) + ' missing, ' + str(t['corrupt_referenced']) + ' corrupt-referenced',
             'Shared/duplicate across categories: ' + str(t['shared_refs']) + ' · occurrences: '
             + str(t['recorded_ref_occurrences']),
             'Hash verification: ' + ('complete' if ver['complete'] else 'incomplete')
             + ' · ' + str(ver['bytes_verified']) + ' bytes checked · ' + str(ver['corrupt'])
             + ' corrupt · ' + str(ver['unverified']) + ' unverified',
             'Unrecognised structural hashes: ' + str(t['unrecognised_hashes']) + ' · derived non-object '
             + 'digests: ' + str(result['derived']['occurrences']) + ' occurrences',
             'Unreferenced by current snapshot: ' + str(t['unreferenced_objects']) + ' objects · '
             + str(t['unreferenced_bytes']) + ' bytes (advisory candidates only; not proven disposable)',
             'Staging leftovers (.objects-incoming): ' + str(result['incoming']['count']) + ' files · '
             + str(result['incoming']['bytes']) + ' bytes']
    if result['incoming']['sample']:
        lines.append('  incoming sample: ' + ', '.join(result['incoming']['sample']))
    lines.append('Categories with references:')
    for cat, row in result['categories'].items():
        if row['refs']:
            lines.append('  ' + cat + ': ' + str(row['refs']) + ' refs / ' + str(row['present'])
                         + ' present / ' + str(row['bytes']) + ' bytes / ' + str(row['missing'])
                         + ' missing / ' + str(row['corrupt']) + ' corrupt')
    if result['missing']['count']:
        lines.append('Missing referenced objects:')
        for row in result['missing']['sample']:
            lines.append('  ' + row['hash'] + ' · ' + ', '.join(row['categories']))
    if result['corrupt']['count']:
        lines.append('Corrupt objects:')
        for row in result['corrupt']['sample']:
            lines.append('  ' + row['hash'] + ' · ' + str(row['bytes']) + ' bytes · '
                         + str(row['error']) + ' · ' + (', '.join(row['categories']) or 'unreferenced'))
    if result['unrecognised']['count']:
        lines.append('Unrecognised hashes (counted, protected):')
        for row in result['unrecognised']['sample']:
            lines.append('  ' + row['hash'] + ' · ' + ', '.join(row['paths']))
    prune = result['prune']
    lines.append('Prune preview (ADVISORY ONLY · Formics never deletes): unreferenced '
                 + str(prune['unreferenced_count']) + ' objects / ' + str(prune['unreferenced_bytes'])
                 + ' bytes; showing ' + str(len(prune['candidates']))
                 + (' (truncated)' if prune['truncated'] else ''))
    for row in prune['candidates']:
        lines.append('  ' + row['hash'] + ' · ' + str(row['bytes']) + ' bytes · ' + '; '.join(row['reasons']))
    lines.append('Guidance: ' + NO_DELETE_GUIDANCE)
    lines.append('Retention: ' + RETENTION)
    text = '\n'.join(lines)
    if len(text) > limit:
        note = '\n... (storage report shortened to bound)'
        text = text[:max(0, limit - len(note))] + note
    return text
