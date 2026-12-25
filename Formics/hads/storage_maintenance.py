"""Local storage-maintenance prototypes for disposable Formics content stores.

This module is operator-driven and deliberately conservative. It NEVER deletes or discards
evidence records, prunes/GCs the ledger, edits backups, previews or caches, repairs objects
automatically, adopts a compacted ledger automatically, or runs a background schedule. Every
mutation requires an explicit call with ``approved=True`` (operator decision) and is recorded
under the additive ledger field ``storage_maintenance`` (audit, batches, policy, disk cap,
compactions, repairs), which existing readers ignore.

Slices
  1. ``preview_archive`` / ``archive`` / ``resume_archive`` / ``restore_archive`` — age-cutoff
     batches of *unreferenced* old objects. Protected: anything referenced anywhere in the
     current snapshot, historical events/checkpoints, backups, staging (``.objects-incoming``)
     or active work, plus anything newer than the cutoff or failing hash verification. Bytes
     are copied to the operator-chosen archive first and verified by SHA-256/read-back before
     the active copy is unlinked (a move, never a permanent deletion). Archive manifests are
     journals so interrupted batches can be resumed. Restore only reads archive copies that
     verify against the object hash; damaged active originals are preserved aside within the
     store, and archive copies are never removed.
  2. ``set_archive_policy`` / ``run_scheduled_archive`` — opt-in scheduled archiving policy
     approved explicitly by the operator, reusing the same verified-archive checks and
     recording each outcome. No scheduler thread is started here; the lead/caller invokes
     ``run_scheduled_archive`` when its own schedule fires.
  3. Disk caps: ``set_disk_cap`` / ``disk_admission`` / ``enforce_disk_cap`` /
     ``pause_disk_admission`` / ``resume_disk_admission`` — warn and can pause admission for
     new work via an additive state flag/config without discarding records or in-flight
     results (nothing is deleted or rewritten to reclaim space). Lead/auto.py calls
     ``disk_admission(store)`` before admitting new work. Ledger compaction:
     ``compaction_preview`` / ``build_compacted_ledger`` / ``adopt_compacted_ledger`` writes a
     separate VACUUM-compacted copy, verifies retained events/checkpoints/identity/state and
     ``recovery.verify_history``, and only swaps it in on an explicit operator decision; the
     original ledger is preserved in the compaction folder.
  4. Manual repair: ``repair_preview`` / ``apply_repair`` restores corrupt or missing objects
     only from an operator-known backup copy verified against the expected object hash.
     Damaged bytes are preserved aside; without a verified copy the problem is reported and
     the object is left untouched. Nothing is repaired automatically.

All tests use disposable temp stores only. Callers must refuse real project state unless the
operator explicitly authorizes the action on a verified backup; archived bytes are moved only
after their destination copy verifies, and nothing here is a permanent-deletion feature.
"""
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import stat
import time
import types
from pathlib import Path

from . import recovery, storage_report
from .context import safe
from .store import connect, decode, latest, uid
from .workspace import digest, encode, require

HASH = storage_report.HASH
DEFAULT_BATCH = 16
MAX_ARCHIVE_ITEMS = 64
MAX_OBJECT_SCAN = 20000
MAX_BACKUP_DIRS = 32
MAX_STAGING_ENTRIES = 1024
MAX_LEDGER_EVENTS = 2048
MAX_LEDGER_CHECKPOINTS = 512
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_PREVIEW_VERIFY_BYTES = 64 * 1024 * 1024
MAX_USAGE_ENTRIES = 20000
AUDIT_LIMIT = 200
BATCH_LIMIT = 32
REPAIR_LIMIT = 64
REPAIR_LIST_LIMIT = 24
COMPACT_LIMIT = 16
MAX_REPAIR_VERIFY_BYTES = 64 * 1024 * 1024


# ---------------------------------------------------------------- shared validation and read helpers

def _snapshot(store, s=None):
    if s is None:
        require(store is not None and callable(getattr(store, 'read', None)),
                'Supply a store with read() or a ledger snapshot')
        s = store.read()
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    return s


def _maint(s):
    m = s.get('storage_maintenance') if isinstance(s, dict) else None
    return m if isinstance(m, dict) else {}


def _ensure(s):
    m = s.get('storage_maintenance')
    if not isinstance(m, dict):
        m = {}
        s['storage_maintenance'] = m
    m.setdefault('version', 1)
    for key, empty in (('audit', list), ('batches', dict), ('repairs', list), ('compactions', dict)):
        if not isinstance(m.get(key), empty):
            m[key] = empty()
    return m


def _actor(actor):
    require(isinstance(actor, str) and actor.strip() and len(actor) <= 60
            and not any(ord(ch) < 32 for ch in actor), 'actor: 1-60 printable characters')
    actor = actor.strip()
    safe(actor)
    return actor


def _note(note):
    require(note is None or isinstance(note, str), 'note must be text')
    return safe((note or '').strip())[:500]


def _approved(approved, what):
    require(approved is True, what + ' requires explicit operator approval (approved=True)')


def _time(now):
    if now is None:
        return time.time()
    require(isinstance(now, (int, float)) and not isinstance(now, bool) and now == now and now > 0,
            'now: a positive epoch timestamp')
    return float(now)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _file_sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(storage_report.READ_CHUNK), b''):
            h.update(chunk)
    return h.hexdigest()


def _read_regular(path):
    st = os.lstat(path)
    require(stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode), 'Not a regular file')
    with open(path, 'rb') as handle:
        return handle.read()


def _write_bytes_atomic(path, raw):
    path = Path(path)
    tmp = path.with_name('.' + path.name + '.tmp-' + uid()[:8])
    try:
        with open(tmp, 'xb') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    return path


def _write_json_atomic(path, data):
    blob = json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=True,
                      allow_nan=False).encode('ascii')
    return _write_bytes_atomic(path, blob)


def _audit(s, actor, action, **details):
    m = _ensure(s)
    entry = dict(id=uid()[:12], at=time.time(), actor=actor, action=action)
    entry.update({k: v for k, v in details.items() if v is not None})
    m['audit'].append(entry)
    del m['audit'][:-AUDIT_LIMIT]
    return entry


def _resolve_cutoff(cutoff, older_than_seconds, now):
    now = _time(now)
    require(cutoff is not None or older_than_seconds is not None,
            'Choose an object age cutoff: cutoff or older_than_seconds')
    require(not (cutoff is not None and older_than_seconds is not None),
            'Supply either cutoff or older_than_seconds, not both')
    if cutoff is not None:
        require(isinstance(cutoff, (int, float)) and not isinstance(cutoff, bool)
                and cutoff == cutoff and cutoff > 0, 'cutoff: a positive epoch timestamp')
        cutoff = float(cutoff)
    else:
        require(isinstance(older_than_seconds, (int, float)) and not isinstance(older_than_seconds, bool)
                and older_than_seconds == older_than_seconds and older_than_seconds >= 0,
                'older_than_seconds: a non-negative number')
        cutoff = now - float(older_than_seconds)
    return cutoff, now


def _limit(limit):
    require(isinstance(limit, int) and not isinstance(limit, bool) and 1 <= limit <= MAX_ARCHIVE_ITEMS,
            'limit: 1-' + str(MAX_ARCHIVE_ITEMS))
    return limit


def _archive_root(store, archive_root):
    require(archive_root is not None and str(archive_root).strip(), 'Supply an archive_root folder')
    folder = Path(store.folder).resolve()
    root = Path(archive_root).expanduser().resolve()
    require(not (root == folder or root.is_relative_to(folder)),
            'Choose an archive_root outside the active store folder')
    require(not root.exists() or root.is_dir(), 'archive_root must be a folder')
    return root


# ---------------------------------------------------------------- reference protection (conservative)

def _ledger_hashes(path, *, max_events=MAX_LEDGER_EVENTS, max_checkpoints=MAX_LEDGER_CHECKPOINTS):
    """All 64-hex references in every decoded checkpoint and event body, bounded/conservative."""
    refs, complete = set(), True
    info = dict(present=False, readable=False, checkpoints=0, events=0, error=None, truncated=False)
    path = Path(path)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return refs, True, info
    except OSError as exc:
        info['error'] = type(exc).__name__
        return refs, False, info
    info['present'] = True
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        info['error'] = 'NotARegularFile'
        return refs, False, info
    try:
        db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    except sqlite3.Error as exc:
        info['error'] = type(exc).__name__
        return refs, False, info
    try:
        rows = db.execute('select payload from checkpoints order by seq').fetchall()
        info['checkpoints'] = len(rows)
        if len(rows) > max_checkpoints:
            complete = False
            info['truncated'] = True
            rows = rows[:max_checkpoints]
        cache = {}
        for (payload,) in rows:
            try:
                state = decode(payload, db, cache)
            except Exception:
                complete = False
                info['error'] = info['error'] or 'UnreadableCheckpoint'
                continue
            refs.update(HASH.findall(_state_text(state)))
        bodies = db.execute('select body from events order by seq').fetchall()
        info['events'] = len(bodies)
        if len(bodies) > max_events:
            complete = False
            info['truncated'] = True
            bodies = bodies[:max_events]
        for (body,) in bodies:
            text = (body if isinstance(body, str) else
                    bytes(body).decode('utf8', 'replace') if isinstance(body, (bytes, bytearray)) else str(body))
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict) and 'storage_maintenance' in parsed:
                # Maintenance audit metadata never makes an object a real live reference.
                continue
            refs.update(HASH.findall(text))
        info['readable'] = True
    except Exception as exc:
        info['error'] = type(exc).__name__
        complete = False
    finally:
        db.close()
    return refs, complete, info


def _incoming_hashes(store, *, max_entries=MAX_STAGING_ENTRIES):
    refs, complete = set(), True
    info = dict(present=False, count=0, error=None, truncated=False)
    path = Path(store.folder) / '.objects-incoming'
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return refs, True, info
    except OSError as exc:
        info['error'] = type(exc).__name__
        return refs, False, info
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        info['error'] = 'UnsafeIncomingDirectory'
        return refs, False, info
    info['present'] = True
    try:
        with os.scandir(path) as scan:
            for i, entry in enumerate(scan):
                if i >= max_entries:
                    complete = False
                    info['truncated'] = True
                    break
                info['count'] += 1
                refs.update(HASH.findall(entry.name))
    except OSError as exc:
        info['error'] = type(exc).__name__
        complete = False
    return refs, complete, info


def _hash_named_objects(path, *, limit=MAX_OBJECT_SCAN):
    refs, complete = set(), True
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return refs, True
    except OSError:
        return refs, False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return refs, False
    try:
        with os.scandir(path) as scan:
            for i, entry in enumerate(scan):
                if i >= limit:
                    complete = False
                    break
                try:
                    est = entry.stat(follow_symlinks=False)
                except OSError:
                    complete = False
                    continue
                if stat.S_ISREG(est.st_mode) and not stat.S_ISLNK(est.st_mode) and HASH.fullmatch(entry.name):
                    refs.add(entry.name)
    except OSError:
        complete = False
    return refs, complete


def _backup_dir_hashes(bdir):
    refs, complete = set(), True
    names, ok = _hash_named_objects(bdir / 'objects')
    refs |= names
    complete = complete and ok
    manifest = bdir / 'manifest.json'
    try:
        st = os.lstat(manifest)
    except FileNotFoundError:
        pass
    except OSError:
        complete = False
    else:
        if stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode) and st.st_size <= MAX_MANIFEST_BYTES:
            try:
                refs.update(HASH.findall(Path(manifest).read_text(encoding='utf8', errors='replace')))
            except OSError:
                complete = False
        else:
            complete = False
    ledger = bdir / 'ledger.sqlite'
    try:
        exists = os.path.lexists(ledger)
    except OSError:
        exists = False
    if exists:
        hashes, ok, _ = _ledger_hashes(ledger)
        refs |= hashes
        complete = complete and ok
    return refs, complete


def _backup_hashes(store, *, max_backups=MAX_BACKUP_DIRS):
    refs, complete = set(), True
    info = dict(roots=[], count=0, error=None, truncated=False)
    folder = Path(store.folder)
    for label, root in (('_backups', folder.parent / '_backups'), ('local:_backups', folder / '_backups')):
        try:
            st = os.lstat(root)
        except FileNotFoundError:
            continue
        except OSError as exc:
            complete = False
            info['error'] = info['error'] or type(exc).__name__
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            complete = False
            info['error'] = info['error'] or 'UnsafeBackupsDirectory'
            continue
        info['roots'].append(label)
        try:
            with os.scandir(root) as scan:
                for i, entry in enumerate(scan):
                    if i >= max_backups:
                        complete = False
                        info['truncated'] = True
                        break
                    try:
                        est = entry.stat(follow_symlinks=False)
                    except OSError:
                        complete = False
                        continue
                    if not stat.S_ISDIR(est.st_mode) or stat.S_ISLNK(est.st_mode):
                        continue
                    info['count'] += 1
                    hashes, ok = _backup_dir_hashes(Path(root) / entry.name)
                    refs |= hashes
                    complete = complete and ok
        except OSError as exc:
            complete = False
            info['error'] = info['error'] or type(exc).__name__
    return refs, complete, info


def _active_work(s):
    out = dict(tasks=0, usage=0, actions=0, asset_jobs=0)
    for t in (s.get('tasks') or {}).values() if isinstance(s.get('tasks'), dict) else ():
        if isinstance(t, dict) and t.get('status') in ('running', 'validating'):
            out['tasks'] += 1
    for u in (s.get('usage') or {}).values() if isinstance(s.get('usage'), dict) else ():
        if isinstance(u, dict) and u.get('state') in ('reserved', 'running', 'started', 'uncertain'):
            out['usage'] += 1
    for a in (s.get('actions') or {}).values() if isinstance(s.get('actions'), dict) else ():
        if isinstance(a, dict) and a.get('state') in ('started', 'uncertain'):
            out['actions'] += 1
    for j in ((s.get('assets') or {}).get('jobs') or {}).values() if isinstance(s.get('assets'), dict) else ():
        if isinstance(j, dict) and j.get('status') == 'running':
            out['asset_jobs'] += 1
    out['active'] = any(out[k] for k in ('tasks', 'usage', 'actions', 'asset_jobs'))
    return out


def _state_text(state):
    """Canonical state text for reference scanning, excluding additive maintenance metadata."""
    if isinstance(state, dict) and 'storage_maintenance' in state:
        state = {k: v for k, v in state.items() if k != 'storage_maintenance'}
    return encode(state)


def _protected_refs(store, s):
    """Everything that must not be archived: current snapshot, history, backups, staging, work."""
    refs = set(HASH.findall(_state_text(s)))
    complete = True
    details = {}
    ledger = Path(store.path) if hasattr(store, 'path') else None
    if ledger is None:
        complete = False
        details['ledger'] = dict(present=False, error='NoLedgerPath')
    elif not ledger.is_file():
        complete = False
        details['ledger'] = dict(present=False, error='MissingLedger')
    else:
        hashes, ok, info = _ledger_hashes(ledger)
        refs |= hashes
        complete = complete and ok
        details['ledger'] = info
    inc, ok, info = _incoming_hashes(store)
    refs |= inc
    complete = complete and ok
    details['incoming'] = info
    hashes, ok, info = _backup_hashes(store)
    refs |= hashes
    complete = complete and ok
    details['backups'] = info
    details['active_work'] = _active_work(s)
    details['protected_refs'] = len(refs)
    return refs, complete, details


def _scan_objects(store):
    """Regular 64-hex object files under objects/ only; never follows links."""
    objects, complete, error, unsafe = {}, True, None, 0
    root = Path(store.folder) / 'objects'
    try:
        st = os.lstat(root)
    except FileNotFoundError:
        return objects, True, None, 0
    except OSError as exc:
        return objects, False, type(exc).__name__, 0
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return objects, False, 'UnsafeObjectsDirectory', 0
    try:
        with os.scandir(root) as scan:
            for entry in scan:
                if not HASH.fullmatch(entry.name):
                    continue
                try:
                    est = entry.stat(follow_symlinks=False)
                except OSError:
                    complete = False
                    continue
                if not stat.S_ISREG(est.st_mode) or stat.S_ISLNK(est.st_mode):
                    complete = False
                    unsafe += 1
                    continue
                if len(objects) >= MAX_OBJECT_SCAN:
                    complete = False
                    break
                objects[entry.name] = dict(bytes=est.st_size, mtime=est.st_mtime)
    except OSError as exc:
        complete, error = False, type(exc).__name__
    return objects, complete, error, unsafe


# ---------------------------------------------------------------- 1. preview -> archive -> resume / restore

def preview_archive(store, s=None, *, cutoff=None, older_than_seconds=None, now=None, limit=DEFAULT_BATCH):
    """Read-only preview of the batch that ``archive`` could move under the chosen age cutoff.

    An object is offered only when it is older than the cutoff, is referenced nowhere in the
    current snapshot, historical checkpoints/events, backups, staging or active-work records,
    and verifies against its own hash. Protected, too-new, corrupt or unreadable objects are
    counted and skipped; every uncertain/incomplete scan conservatively offers nothing.
    """
    s = _snapshot(store, s)
    now = _time(now)
    cutoff, _ = _resolve_cutoff(cutoff, older_than_seconds, now)
    limit = _limit(limit)
    refs, refs_complete, details = _protected_refs(store, s)
    objects, objects_complete, scan_error, unsafe = _scan_objects(store)
    complete = bool(refs_complete and objects_complete)
    protected_old = too_new = 0
    age_ok = []
    for h, meta in objects.items():
        if meta['mtime'] >= cutoff:
            too_new += 1
            continue
        if h in refs:
            protected_old += 1
            continue
        age_ok.append((h, meta))
    age_ok.sort(key=lambda item: (item[1]['mtime'], item[0]))
    batch, corrupt, unreadable, over_limit = [], 0, 0, 0
    if complete:
        budget = MAX_PREVIEW_VERIFY_BYTES
        for h, meta in age_ok:
            if len(batch) >= limit:
                over_limit += 1
                continue
            if meta['bytes'] > budget:
                unreadable += 1
                continue
            try:
                raw = _read_regular(Path(store.folder) / 'objects' / h)
            except (OSError, ValueError):
                unreadable += 1
                continue
            budget -= len(raw)
            if _sha(raw) != h:
                corrupt += 1
                continue
            batch.append(dict(hash=h, bytes=len(raw), mtime=meta['mtime'],
                              age=round(max(0.0, now - meta['mtime']), 3), verified=True))
    else:
        over_limit = len(age_ok)
    note = ('Conservative archive preview only; nothing was moved or removed. Protected references '
            'include historical checkpoints/events, backups, staging and active work; incomplete '
            'scans offer no batch.')
    return dict(kind='storage_archive_preview', read_only=True, project=s.get('id'), cursor=s.get('cursor'),
                generated=now, cutoff=cutoff, limit=limit, complete=complete, candidates=batch,
                candidate_count=len(batch), skipped=dict(protected=protected_old, too_new=too_new,
                corrupt=corrupt, unreadable=unreadable, over_limit=over_limit),
                totals=dict(objects=len(objects), eligible_old=len(age_ok), protected_old=protected_old,
                            too_new=too_new, protected_refs=len(refs), unsafe_entries=unsafe),
                scan_error=scan_error, sources=details, active_work=details.get('active_work'), note=note)


def _write_verified_copy(raw, dest, expected):
    """Write raw to dest (temp + fsync + rename) and verify the destination bytes by hash."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name('.' + dest.name + '.part-' + uid()[:8])
    try:
        with open(tmp, 'xb') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        copied = tmp.read_bytes()
        require(_sha(copied) == expected and len(copied) == len(raw), 'Archive copy verification failed')
        os.replace(tmp, dest)
        check = dest.read_bytes()
        require(_sha(check) == expected and len(check) == len(raw), 'Archive destination verification failed')
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _remove_active_object(path):
    st = os.lstat(path)
    require(stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode),
            'Active object changed before reclaiming space')
    os.unlink(path)


def _write_object_atomic(store, h, raw):
    """Place verified object bytes at objects/<h> via a temp file on the same store volume."""
    folder = Path(store.folder)
    objects = folder / 'objects'
    require(objects.is_dir() and not objects.is_symlink(), 'Content-store objects folder unavailable')
    tmpdir = folder / '_maintenance' / 'tmp'
    tmpdir.mkdir(parents=True, exist_ok=True)
    tmp = tmpdir / ('obj-' + h[:12] + '-' + uid()[:8])
    try:
        with open(tmp, 'xb') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        require(_sha(tmp.read_bytes()) == h, 'Staged object failed hash verification')
        os.replace(tmp, objects / h)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    require(_sha(_read_regular(objects / h)) == h, 'Restored object failed hash verification')


def _preserve_bytes(store, h, raw, *, prefix='damaged'):
    """Copy damaged/original bytes aside within the store; verify the preserved copy."""
    pdir = Path(store.folder) / '_maintenance' / 'preserved'
    pdir.mkdir(parents=True, exist_ok=True)
    path = pdir / (h[:16] + '-' + uid()[:12] + '.' + prefix)
    _write_bytes_atomic(path, raw)
    require(_file_sha(path) == _sha(raw), 'Preserved copy verification failed')
    return path, len(raw), _sha(raw)


def archive(store, *, cutoff=None, older_than_seconds=None, archive_root=None, limit=DEFAULT_BATCH,
            now=None, actor='operator', approved=False, note=''):
    """Move an approved batch of old, unreferenced objects into a verified archive.

    Eligibility is rechecked under the store's writer admission (``store.edit`` acquires the
    write queue and SQLite write lock) before any byte moves. Each object is copied to the
    archive, verified by SHA-256/read-back, recorded in the archive manifest, and only then is
    the active copy unlinked. No object is ever deleted without a verified archive copy; any
    interruption is caught, recorded (status ``interrupted``, manifest/journal entries), and
    re-raised after the record commits so ``resume_archive`` can finish safely.
    """
    _approved(approved, 'Archiving objects')
    actor = _actor(actor)
    note = _note(note)
    now = _time(now)
    cutoff, _ = _resolve_cutoff(cutoff, older_than_seconds, now)
    limit = _limit(limit)
    root = _archive_root(store, archive_root)
    root.mkdir(parents=True, exist_ok=True)
    batch_id = 'arc-' + uid()[:12]
    bdir = root / batch_id
    require(not bdir.exists(), 'Archive batch already exists')
    (bdir / 'objects').mkdir(parents=True)
    manifest = dict(version=1, batch_id=batch_id, project=None, name=getattr(store, 'name', None),
                    cutoff=cutoff, now=now, created=time.time(), status='in_progress', entries={}, note='')
    _write_json_atomic(bdir / 'manifest.json', manifest)
    pending, result = None, None
    with store.edit({'storage_maintenance': {'action': 'archive', 'batch': batch_id}}, actor=actor,
                    acquire=True) as s:
        m = _ensure(s)
        manifest['project'] = s.get('id')
        refs, refs_complete, details = _protected_refs(store, s)
        objects, objects_complete, scan_error, unsafe = _scan_objects(store)
        complete = bool(refs_complete and objects_complete)
        blocked_reason = ''
        protected_old = too_new = corrupt = unreadable = over_limit = removal_failed = 0
        if not complete:
            blocked_reason = 'Reference/object scan incomplete; refused conservatively'
        else:
            eligible = []
            for h, meta in sorted(objects.items(), key=lambda kv: (kv[1]['mtime'], kv[0])):
                if meta['mtime'] >= cutoff:
                    too_new += 1
                    continue
                if h in refs:
                    protected_old += 1
                    continue
                eligible.append((h, meta))
            selected = eligible[:limit]
            over_limit = max(0, len(eligible) - len(selected))
            for h, meta in selected:
                entry = dict(hash=h, source_bytes=meta['bytes'], mtime=meta['mtime'], state='planned')
                manifest['entries'][h] = entry
                _write_json_atomic(bdir / 'manifest.json', manifest)
                try:
                    raw = _read_regular(Path(store.folder) / 'objects' / h)
                    if _sha(raw) != h:
                        entry.update(state='skipped', reason='corrupt', at=time.time())
                        corrupt += 1
                        _write_json_atomic(bdir / 'manifest.json', manifest)
                        continue
                    _write_verified_copy(raw, bdir / 'objects' / h, h)
                    entry.update(state='copied', bytes=len(raw), copied_at=time.time())
                    _write_json_atomic(bdir / 'manifest.json', manifest)
                    _remove_active_object(Path(store.folder) / 'objects' / h)
                    entry.update(state='archived', archived_at=time.time())
                    _write_json_atomic(bdir / 'manifest.json', manifest)
                except (OSError, ValueError) as exc:
                    if entry.get('state') == 'copied':
                        entry['error'] = type(exc).__name__
                        removal_failed += 1
                    else:
                        entry.update(state='skipped', reason=type(exc).__name__, at=time.time())
                        unreadable += 1
                    _write_json_atomic(bdir / 'manifest.json', manifest)
                except BaseException as exc:
                    pending = exc
                    break
        archived_hashes = [h for h, e in manifest['entries'].items() if e.get('state') == 'archived']
        copied_left = [h for h, e in manifest['entries'].items() if e.get('state') == 'copied']
        skipped_entries = [h for h, e in manifest['entries'].items() if e.get('state') == 'skipped']
        status = ('blocked' if blocked_reason else
                  'interrupted' if pending is not None else
                  'partial' if (skipped_entries or copied_left) else 'completed')
        manifest['status'] = status
        manifest['updated'] = time.time()
        _write_json_atomic(bdir / 'manifest.json', manifest)
        batch = dict(kind='storage_archive_batch', id=batch_id, created=manifest['created'], cutoff=cutoff,
                     now=now, limit=limit, archive=str(bdir), status=status, entries=manifest['entries'],
                     archived_hashes=archived_hashes, archived_count=len(archived_hashes),
                     archived_bytes=sum(e.get('bytes', 0) for e in manifest['entries'].values()
                                        if e.get('state') == 'archived'),
                     skipped=dict(protected=protected_old, too_new=too_new, corrupt=corrupt,
                                  unreadable=unreadable, over_limit=over_limit,
                                  removal_failed=removal_failed, scan_incomplete=bool(blocked_reason)),
                     reason=blocked_reason, actor=actor, note=note, updated=manifest['updated'],
                     active_work=details.get('active_work'), protected_refs=len(refs))
        m.setdefault('batches', {})[batch_id] = batch
        if len(m['batches']) > BATCH_LIMIT:
            keep = sorted(m['batches'].values(), key=lambda b: b.get('created') or 0)[-BATCH_LIMIT:]
            m['batches'] = {b['id']: b for b in keep}
        _audit(s, actor, 'archive', batch=batch_id, status=status, archived=archived_hashes[:16],
               archived_count=len(archived_hashes), skipped=batch['skipped'], archive=str(bdir))
        result = json.loads(json.dumps(batch))
    if pending is not None:
        raise pending
    return result


def _batch_dir(store, batch_id, archive_root, batch):
    if archive_root is None:
        require(isinstance(batch.get('archive'), str) and batch['archive'],
                'Batch has no archive location; supply archive_root')
        path = Path(batch['archive'])
    else:
        base = Path(archive_root)
        if (base / 'manifest.json').is_file():
            path = base
        elif (base / batch_id).is_dir():
            path = base / batch_id
        else:
            path = base
    require(path.is_dir(), 'Archive batch directory not found')
    return path


def _load_manifest(bdir, batch_id, s):
    path = Path(bdir) / 'manifest.json'
    require(path.is_file(), 'Archive manifest missing')
    try:
        manifest = json.loads(path.read_text(encoding='utf8'))
    except (OSError, ValueError):
        raise ValueError('Archive manifest unreadable') from None
    require(isinstance(manifest, dict) and manifest.get('batch_id') == batch_id
            and manifest.get('project') == s.get('id') and isinstance(manifest.get('entries'), dict),
            'Archive manifest does not match this archive batch')
    return manifest


def _archive_bytes(bdir, h):
    raw = _read_regular(Path(bdir) / 'objects' / h)
    require(_sha(raw) == h, 'Archive copy failed hash verification')
    return raw


def resume_archive(store, batch_id, *, archive_root=None, actor='operator', approved=False, note=''):
    """Resume an interrupted/partial archive batch under writer admission.

    Only entries whose archive copy verifies are finished. An active object is unlinked only
    when it is still older than the recorded cutoff and no longer protected; otherwise the
    active copy is retained and the entry is marked ``retained_active`` (never deleted).
    """
    _approved(approved, 'Resuming an archive batch')
    actor = _actor(actor)
    note = _note(note)
    if archive_root is not None:
        require(isinstance(archive_root, (str, Path)) and str(archive_root).strip(),
                'archive_root must be a folder path')
    require(isinstance(batch_id, str) and re.fullmatch(r'arc-[0-9a-f]{8,16}', batch_id),
            'Unknown archive batch')
    pending, output = None, None
    with store.edit({'storage_maintenance': {'action': 'resume_archive', 'batch': batch_id}},
                    actor=actor, acquire=True) as s:
        m = _ensure(s)
        batch = m.setdefault('batches', {}).get(batch_id)
        require(isinstance(batch, dict), 'Unknown archive batch')
        bdir = _batch_dir(store, batch_id, archive_root, batch)
        manifest = _load_manifest(bdir, batch_id, s)
        cutoff = manifest.get('cutoff')
        require(isinstance(cutoff, (int, float)) and not isinstance(cutoff, bool), 'Archive manifest cutoff missing')
        refs, refs_complete, details = _protected_refs(store, s)
        objects, objects_complete, scan_error, unsafe = _scan_objects(store)
        complete = bool(refs_complete and objects_complete)
        archived = resumed = retained = failed = 0
        entries = manifest['entries']
        for h, entry in entries.items():
            if not isinstance(h, str) or not HASH.fullmatch(h) or not isinstance(entry, dict):
                continue
            state = entry.get('state')
            if state == 'archived':
                archived += 1
                continue
            if state not in ('copied', 'planned'):
                continue
            try:
                _archive_bytes(bdir, h)
            except (OSError, ValueError) as exc:
                entry.update(state='failed', error=type(exc).__name__, at=time.time())
                failed += 1
                continue
            if not complete:
                entry.update(state='retained_active', note='scan incomplete; active object retained', at=time.time())
                retained += 1
                continue
            active = Path(store.folder) / 'objects' / h
            if not os.path.lexists(active):
                entry.update(state='archived', archived_at=time.time(), note='active already absent')
                archived += 1
                continue
            meta = objects.get(h)
            if meta is None or meta['mtime'] >= cutoff or h in refs:
                entry.update(state='retained_active', at=time.time(),
                             note='no longer eligible under writer admission; active retained')
                retained += 1
                continue
            try:
                _remove_active_object(active)
                entry.update(state='archived', archived_at=time.time(), note='resumed after interruption')
                archived += 1
                resumed += 1
            except (OSError, ValueError) as exc:
                entry.update(state='copied', error=type(exc).__name__, at=time.time())
                failed += 1
            except BaseException as exc:
                pending = exc
                break
        states = {e.get('state') for e in entries.values() if isinstance(e, dict)}
        status = ('interrupted' if pending is not None else
                  'completed' if states <= {'archived'} else 'partial')
        manifest['status'] = status
        manifest['updated'] = time.time()
        _write_json_atomic(bdir / 'manifest.json', manifest)
        batch.update(entries=entries, status=status, updated=manifest['updated'], resumed_at=time.time(),
                     resumed_by=actor)
        batch['archived_hashes'] = [h for h, e in entries.items() if isinstance(e, dict) and e.get('state') == 'archived']
        batch['archived_count'] = len(batch['archived_hashes'])
        batch['archived_bytes'] = sum(e.get('bytes', 0) for e in entries.values()
                                      if isinstance(e, dict) and e.get('state') == 'archived')
        _audit(s, actor, 'resume_archive', batch=batch_id, status=status, archived_count=batch['archived_count'],
               resumed=resumed, retained=retained, failed=failed, note=note)
        output = json.loads(json.dumps(batch))
    if pending is not None:
        raise pending
    return dict(output, kind='storage_resume_result', resumed=resumed, retained=retained, failed=failed)


def restore_archive(store, batch_id, *, archive_root=None, hashes=None, actor='operator',
                    approved=False, note=''):
    """Restore archived objects into the active store only from verified archive copies.

    Each archive file is checked against its object hash before any write. Existing verified
    active objects are left alone; differing/damaged active originals are preserved aside
    under ``_maintenance/preserved`` before replacement. Archive copies are never removed.
    """
    _approved(approved, 'Restoring archived objects')
    actor = _actor(actor)
    note = _note(note)
    require(isinstance(batch_id, str) and re.fullmatch(r'arc-[0-9a-f]{8,16}', batch_id),
            'Unknown archive batch')
    if hashes is not None:
        require(isinstance(hashes, (list, tuple, set)) and all(isinstance(h, str) and HASH.fullmatch(h) for h in hashes),
                'hashes: a list of object hashes')
        wanted = sorted(set(hashes))
    else:
        wanted = None
    pending, output = None, None
    with store.edit({'storage_maintenance': {'action': 'restore', 'batch': batch_id}},
                    actor=actor, acquire=True) as s:
        m = _ensure(s)
        batch = m.setdefault('batches', {}).get(batch_id)
        require(isinstance(batch, dict), 'Unknown archive batch')
        bdir = _batch_dir(store, batch_id, archive_root, batch)
        manifest = _load_manifest(bdir, batch_id, s)
        available = sorted(h for h in manifest['entries'] if isinstance(h, str) and HASH.fullmatch(h))
        work = available if wanted is None else wanted
        results = []
        for h in work:
            if h not in manifest['entries']:
                results.append(dict(hash=h, status='not_in_batch'))
                continue
            try:
                raw = _archive_bytes(bdir, h)
            except (OSError, ValueError) as exc:
                results.append(dict(hash=h, status='invalid_archive', error=type(exc).__name__))
                continue
            try:
                active = Path(store.folder) / 'objects' / h
                damaged = None
                if os.path.lexists(active):
                    st = os.lstat(active)
                    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                        results.append(dict(hash=h, status='unsafe_active', error='UnsafeActivePath'))
                        continue
                    current = _read_regular(active)
                    if _sha(current) == h:
                        results.append(dict(hash=h, status='already_present', bytes=len(current)))
                        continue
                    damaged = current
                if damaged is not None:
                    preserved, plen, psha = _preserve_bytes(store, h, damaged, prefix='damaged')
                    preserved_rel = preserved.relative_to(Path(store.folder)).as_posix()
                    _write_object_atomic(store, h, raw)
                    results.append(dict(hash=h, status='restored_replacing_damaged', bytes=len(raw),
                                        preserved=preserved_rel))
                else:
                    _write_object_atomic(store, h, raw)
                    results.append(dict(hash=h, status='restored_missing', bytes=len(raw)))
            except (OSError, ValueError) as exc:
                results.append(dict(hash=h, status='error', error=type(exc).__name__))
            except BaseException as exc:
                pending = exc
                break
        counts = {}
        for row in results:
            counts[row['status']] = counts.get(row['status'], 0) + 1
        restored = counts.get('restored_missing', 0) + counts.get('restored_replacing_damaged', 0)
        now = time.time()
        batch.setdefault('restores', []).append(dict(at=now, actor=actor, restored=restored, counts=counts))
        batch['restores'] = batch['restores'][-8:]
        _audit(s, actor, 'restore', batch=batch_id, restored=restored, counts=counts,
               hashes=[r['hash'] for r in results if r['status'].startswith('restored_')][:16], note=note)
        output = dict(kind='storage_restore_result', batch=batch_id, archive=str(bdir), actor=actor, at=now,
                      results=results[:64], counts=counts, restored=restored, note=note)
    if pending is not None:
        raise pending
    return output


# ---------------------------------------------------------------- 2. opt-in scheduled archiving policy

def archive_policy(store, s=None):
    """Read-only view of the operator-approved scheduled archiving policy (disabled by default)."""
    s = _snapshot(store, s)
    policy = _maint(s).get('policy')
    policy = policy if isinstance(policy, dict) else {}
    return dict(kind='storage_archive_policy', read_only=True, project=s.get('id'), cursor=s.get('cursor'),
                enabled=bool(policy.get('enabled')), policy=json.loads(json.dumps(policy)),
                note='Opt-in only. No schedule runs in this module; the lead calls run_scheduled_archive '
                     'when its own schedule fires. Archive checks are identical to archive().')


def set_archive_policy(store, *, enabled=True, older_than_seconds=None, archive_root=None,
                       limit=DEFAULT_BATCH, actor='operator', approved=False, note=''):
    """Operator explicitly approves, disables or changes the scheduled archiving policy record."""
    _approved(approved, 'Changing the archiving policy')
    actor = _actor(actor)
    note = _note(note)
    require(isinstance(enabled, bool), 'enabled must be true or false')
    with store.edit({'storage_maintenance': {'action': 'set_archive_policy', 'enabled': enabled}},
                    actor=actor, acquire=True) as s:
        m = _ensure(s)
        existing = m.get('policy') if isinstance(m.get('policy'), dict) else {}
        if enabled:
            require(isinstance(older_than_seconds, (int, float)) and not isinstance(older_than_seconds, bool)
                    and older_than_seconds == older_than_seconds and older_than_seconds >= 0,
                    'older_than_seconds: a non-negative number')
            require(archive_root is not None and str(archive_root).strip(),
                    'Supply an archive_root outside the active store')
            root = _archive_root(store, archive_root)
            limit = _limit(limit)
            policy = dict(enabled=True, older_than_seconds=float(older_than_seconds), archive_root=str(root),
                          limit=limit, approved_by=actor, approved_at=time.time(), note=note,
                          runs=list(existing.get('runs') or [])[-20:])
        else:
            policy = dict(existing)
            policy.update(enabled=False, disabled_by=actor, disabled_at=time.time(),
                          note=note or existing.get('note', ''))
        m['policy'] = policy
        _audit(s, actor, 'set_archive_policy', enabled=enabled,
               older_than_seconds=policy.get('older_than_seconds'), limit=policy.get('limit'),
               archive=policy.get('archive_root'))
        output = json.loads(json.dumps(policy))
    return dict(kind='storage_archive_policy', read_only=False, enabled=bool(output.get('enabled')),
                policy=output)


def run_scheduled_archive(store, *, now=None, actor='operator', dry_run=False):
    """Run one archiving pass if the operator-approved policy is enabled; record the outcome.

    The archive uses the same verified-archive checks as ``archive``; uncertain or protected
    objects are skipped. Nothing runs when the policy is disabled. No background thread or
    timer is created here.
    """
    actor = _actor(actor)
    now = _time(now)
    s = _snapshot(store)
    policy = _maint(s).get('policy')
    policy = policy if isinstance(policy, dict) else {}
    if not policy.get('enabled'):
        return dict(kind='storage_archive_run', ran=False, archived=0, reason='Archiving policy is not enabled',
                    batch=None)
    cutoff, _ = _resolve_cutoff(None, policy.get('older_than_seconds'), now)
    if dry_run:
        preview = preview_archive(store, s, cutoff=cutoff, now=now, limit=policy.get('limit', DEFAULT_BATCH))
        return dict(kind='storage_archive_run', ran=False, dry_run=True, archived=0,
                    reason='Policy preview only; nothing moved', batch=None, preview=preview)
    try:
        batch = archive(store, cutoff=cutoff, archive_root=policy.get('archive_root'),
                        limit=policy.get('limit', DEFAULT_BATCH), now=now, actor=actor, approved=True,
                        note='Scheduled archiving under operator-approved policy')
    except Exception as exc:
        with store.edit({'storage_maintenance': {'action': 'scheduled_archive_failed'}}, actor=actor,
                        acquire=True) as st:
            m = _ensure(st)
            pol = dict(m.get('policy') or {})
            runs = list(pol.get('runs') or [])
            runs.append(dict(at=time.time(), now=now, status='error', error=type(exc).__name__))
            pol['runs'] = runs[-20:]
            m['policy'] = pol
            _audit(st, actor, 'scheduled_archive', status='error', error=type(exc).__name__)
        return dict(kind='storage_archive_run', ran=False, archived=0, status='error',
                    error=type(exc).__name__, reason=str(exc)[:200], batch=None)
    outcome = dict(at=time.time(), now=now, status=batch['status'], batch=batch['id'],
                   archived=batch.get('archived_count', 0), bytes=batch.get('archived_bytes', 0),
                   skipped=batch.get('skipped', {}))
    with store.edit({'storage_maintenance': {'action': 'scheduled_archive', 'batch': batch['id']}},
                    actor=actor, acquire=True) as st:
        m = _ensure(st)
        pol = dict(m.get('policy') or {})
        runs = list(pol.get('runs') or [])
        runs.append(outcome)
        pol['runs'] = runs[-20:]
        m['policy'] = pol
        _audit(st, actor, 'scheduled_archive', batch=batch['id'], status=batch['status'],
               archived=outcome['archived'])
    return dict(kind='storage_archive_run', ran=True, status=batch['status'], batch=batch['id'],
                archived=outcome['archived'], bytes=outcome['bytes'], outcome=outcome,
                note='Scheduled pass ran under the operator-approved policy; outcome recorded in ledger.')


# ---------------------------------------------------------------- 3a. disk caps and admission gate

def _usage(store):
    """Bounded size measurement of the store state folder; never follows links; nothing deleted."""
    folder = Path(store.folder)
    out = dict(state_bytes=0, objects_bytes=0, objects=0, other_bytes=0, files=0, complete=True, error=None)
    try:
        st = os.lstat(folder)
    except OSError as exc:
        out['complete'] = False
        out['error'] = type(exc).__name__
        return out
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        out['complete'] = False
        out['error'] = 'UnsafeStoreFolder'
        return out
    stack = [folder]
    entries = 0
    try:
        while stack:
            current = stack.pop()
            with os.scandir(current) as scan:
                for entry in scan:
                    entries += 1
                    if entries > MAX_USAGE_ENTRIES:
                        out['complete'] = False
                        break
                    try:
                        est = entry.stat(follow_symlinks=False)
                    except OSError:
                        out['complete'] = False
                        continue
                    if stat.S_ISLNK(est.st_mode):
                        out['complete'] = False
                        continue
                    if stat.S_ISDIR(est.st_mode):
                        stack.append(Path(entry.path))
                        continue
                    if not stat.S_ISREG(est.st_mode):
                        continue
                    out['files'] += 1
                    out['state_bytes'] += est.st_size
                    rel = Path(entry.path).relative_to(folder).parts
                    if rel and rel[0] == 'objects' and len(rel) == 2 and HASH.fullmatch(rel[1]):
                        out['objects'] += 1
                        out['objects_bytes'] += est.st_size
                    else:
                        out['other_bytes'] += est.st_size
            if not out['complete']:
                break
    except OSError as exc:
        out['complete'] = False
        out['error'] = type(exc).__name__
    return out


def _disk_config(s):
    config = _maint(s).get('disk_cap')
    return config if isinstance(config, dict) and config.get('configured') else None


def _cap_eval(store, config):
    usage = _usage(store)
    over, warning = [], []
    ratio = config.get('warn_ratio', 0.8)
    try:
        ratio = float(ratio)
    except (TypeError, ValueError):
        ratio = 0.8
    for key, limit_key in (('state_bytes', 'max_state_bytes'), ('objects_bytes', 'max_objects_bytes')):
        limit = config.get(limit_key)
        if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0:
            if usage[key] > limit:
                over.append(key)
            elif usage[key] >= limit * ratio:
                warning.append(key)
    return usage, over, warning


def set_disk_cap(store, *, max_state_bytes=None, max_objects_bytes=None, pause_admission=True,
                 warn_ratio=0.8, actor='operator', approved=False, note=''):
    """Operator sets an optional disk cap (state folder and/or objects bytes) and warn ratio.

    Immediately evaluates usage and records the additive state flag/config; when over a cap and
    ``pause_admission`` is true the admission flag is paused for new work. Existing records,
    objects and in-flight results are never discarded or rewritten. Clear/raise the cap or call
    ``resume_disk_admission`` to allow new work again.
    """
    _approved(approved, 'Setting a disk cap')
    actor = _actor(actor)
    note = _note(note)
    for value, name in ((max_state_bytes, 'max_state_bytes'), (max_objects_bytes, 'max_objects_bytes')):
        require(value is None or (isinstance(value, int) and not isinstance(value, bool) and value > 0),
                name + ': a positive integer number of bytes, or omit')
    require(max_state_bytes is not None or max_objects_bytes is not None,
            'Supply max_state_bytes and/or max_objects_bytes')
    require(isinstance(pause_admission, bool), 'pause_admission must be true or false')
    require(isinstance(warn_ratio, (int, float)) and not isinstance(warn_ratio, bool)
            and 0 < warn_ratio <= 1 and warn_ratio == warn_ratio, 'warn_ratio: greater than 0 and at most 1')
    with store.edit({'storage_maintenance': {'action': 'set_disk_cap'}}, actor=actor, acquire=True) as s:
        m = _ensure(s)
        config = dict(configured=True, enabled=True, max_state_bytes=max_state_bytes,
                      max_objects_bytes=max_objects_bytes, pause_admission=bool(pause_admission),
                      warn_ratio=float(warn_ratio), set_by=actor, set_at=time.time(), note=note)
        usage, over, warning = _cap_eval(store, config)
        paused = bool((over and pause_admission) or (not usage['complete'] and pause_admission))
        admission = dict(paused=paused, source='disk_cap' if paused else None,
                         reason=('Disk cap exceeded: ' + ', '.join(over)) if over else
                                ('Usage scan incomplete' if not usage['complete'] and pause_admission else ''),
                         at=time.time(), evaluated_at=time.time(), over=over, warning_keys=warning)
        m['disk_cap'] = config
        m['admission'] = admission
        _audit(s, actor, 'set_disk_cap', max_state_bytes=max_state_bytes, max_objects_bytes=max_objects_bytes,
               pause_admission=bool(pause_admission), warn_ratio=float(warn_ratio), paused=paused,
               over=over, note=note)
    return dict(kind='storage_disk_cap', read_only=False, config=config, admission=admission,
                check=disk_admission(store, store.read()))


def disk_admission(store, s=None, *, now=None):
    """Pure admission check for new work. Returns admit=False when paused or over a cap with
    pause_admission enabled; never changes files, ledger state or in-flight results."""
    s = _snapshot(store, s)
    now = _time(now)
    m = _maint(s)
    config = _disk_config(s)
    admission = m.get('admission') if isinstance(m.get('admission'), dict) else {}
    if config is None or not config.get('enabled', True):
        flag = bool(admission.get('paused'))
        return dict(kind='disk_admission', read_only=True, admit=not flag,
                    state='paused' if flag else 'disabled', warning=False,
                    over=[], warning_keys=[], paused=flag, persisted_pause=flag,
                    pause_source=admission.get('source') if flag else None,
                    reason=(admission.get('reason') or 'Disk admission paused by operator') if flag
                    else 'No disk cap configured', usage=None, limits=None, assessed_at=now,
                    note='Caps warn and may pause admission for new work; nothing is deleted or rewritten.')
    usage, over, warning = _cap_eval(store, config)
    flag = bool(admission.get('paused'))
    over_pause = bool(over) and bool(config.get('pause_admission', True))
    incomplete = (not usage['complete']) and bool(config.get('pause_admission', True))
    paused = bool(flag or over_pause or incomplete)
    if paused:
        state = 'paused'
        if flag:
            reason = admission.get('reason') or 'Disk admission paused'
        elif over:
            reason = 'Disk cap exceeded: ' + ', '.join(over)
        else:
            reason = 'Usage scan incomplete; new work paused conservatively'
    elif over:
        state = 'over'
        reason = 'Disk cap exceeded: ' + ', '.join(over)
    elif warning:
        state = 'warn'
        reason = 'Disk usage near cap: ' + ', '.join(warning)
    else:
        state = 'ok'
        reason = ''
    return dict(kind='disk_admission', read_only=True, admit=not paused, state=state,
                warning=bool(warning or over), over=over, warning_keys=warning, paused=paused,
                persisted_pause=flag, pause_source=admission.get('source'), reason=reason, usage=usage,
                limits=dict(max_state_bytes=config.get('max_state_bytes'),
                            max_objects_bytes=config.get('max_objects_bytes'),
                            warn_ratio=config.get('warn_ratio'), pause_admission=config.get('pause_admission')),
                assessed_at=now,
                note='Caps warn and may pause admission for new work; existing records, objects and '
                     'in-flight results are not discarded or rewritten by this check.')


def enforce_disk_cap(store, *, actor='operator', note=''):
    """Re-evaluate the cap under writer admission and persist the paused flag when over/incomplete."""
    actor = _actor(actor)
    note = _note(note)
    with store.edit({'storage_maintenance': {'action': 'disk_cap_check'}}, actor=actor, acquire=True) as s:
        m = _ensure(s)
        config = _disk_config(s)
        if config is None:
            admission = m.get('admission') if isinstance(m.get('admission'), dict) else {}
            _audit(s, actor, 'disk_cap_check', paused=bool(admission.get('paused')), note=note)
        else:
            usage, over, warning = _cap_eval(store, config)
            admission = m.get('admission') if isinstance(m.get('admission'), dict) else {}
            admission.update(over=over, warning_keys=warning, evaluated_at=time.time())
            should_pause = bool(config.get('pause_admission', True) and (over or not usage['complete']))
            changed = False
            if should_pause and not admission.get('paused'):
                admission.update(paused=True, source='disk_cap',
                                 reason=('Disk cap exceeded: ' + ', '.join(over)) if over
                                        else 'Usage scan incomplete; new work paused conservatively',
                                 at=time.time())
                changed = True
            m['admission'] = admission
            _audit(s, actor, 'disk_cap_check', paused=bool(admission.get('paused')), over=over,
                   warning_keys=warning, changed=changed, note=note)
    return disk_admission(store, store.read())


def pause_disk_admission(store, *, reason='Operator pause for new work', actor='operator', approved=False, note=''):
    """Operator pauses admission for new work without discarding anything."""
    _approved(approved, 'Pausing disk admission')
    actor = _actor(actor)
    note = _note(note)
    reason = safe(str(reason or '').strip())[:250] or 'Operator pause for new work'
    with store.edit({'storage_maintenance': {'action': 'pause_disk_admission'}}, actor=actor, acquire=True) as s:
        m = _ensure(s)
        m['admission'] = dict(m.get('admission') if isinstance(m.get('admission'), dict) else {},
                              paused=True, source='operator', reason=reason, at=time.time())
        _audit(s, actor, 'pause_disk_admission', reason=reason, note=note)
    return disk_admission(store, store.read())


def resume_disk_admission(store, *, actor='operator', approved=False, note=''):
    """Operator resumes admission for new work (clears the persisted pause flag)."""
    _approved(approved, 'Resuming disk admission')
    actor = _actor(actor)
    note = _note(note)
    with store.edit({'storage_maintenance': {'action': 'resume_disk_admission'}}, actor=actor, acquire=True) as s:
        m = _ensure(s)
        m['admission'] = dict(m.get('admission') if isinstance(m.get('admission'), dict) else {},
                              paused=False, source=None, reason='', resumed_at=time.time(), resumed_by=actor)
        _audit(s, actor, 'resume_disk_admission', note=note)
    return disk_admission(store, store.read())


def clear_disk_cap(store, *, actor='operator', approved=False, note=''):
    """Operator removes the disk cap configuration and clears a cap/operator pause flag."""
    _approved(approved, 'Clearing the disk cap')
    actor = _actor(actor)
    note = _note(note)
    with store.edit({'storage_maintenance': {'action': 'clear_disk_cap'}}, actor=actor, acquire=True) as s:
        m = _ensure(s)
        m.pop('disk_cap', None)
        m['admission'] = dict(paused=False, source=None, reason='', cleared_at=time.time())
        _audit(s, actor, 'clear_disk_cap', note=note)
    return disk_admission(store, store.read())


# ---------------------------------------------------------------- 3b. ledger compaction

def _ledger_signature(path):
    """Integrity + retained-history/identity signature of one ledger (read-only, no payloads leaked)."""
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), 'Ledger file unavailable')
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)) as db:
        schema = db.execute('pragma user_version').fetchone()[0]
        integrity = db.execute('pragma integrity_check').fetchone()[0] == 'ok'
        fk_ok = not db.execute('pragma foreign_key_check').fetchall()
        events = db.execute('select seq,body from events order by seq').fetchall()
        checkpoints = db.execute('select seq,hash from checkpoints order by seq').fetchall()
        registry = db.execute('select name,id,metadata from registry order by name').fetchall()

    def text(value):
        return (value if isinstance(value, str) else
                bytes(value).decode('utf8', 'replace') if isinstance(value, (bytes, bytearray)) else str(value))

    event_rows = [[row[0], text(row[1])] for row in events]
    checkpoint_rows = [[row[0], text(row[1])] for row in checkpoints]
    registry_rows = [[text(x) for x in row] for row in registry]
    return dict(schema=schema, integrity=integrity, fk_ok=fk_ok, events=len(event_rows),
                checkpoints=len(checkpoint_rows), cursor=event_rows[-1][0] if event_rows else 0,
                events_sha256=digest(event_rows), checkpoints_sha256=digest(checkpoint_rows),
                registry_sha256=digest(registry_rows))


def _verify_compacted(store, copy_path, expected_digest):
    """Verify a separate compacted ledger copy: history/identity, reopen, and full recovery check."""
    copy_path = Path(copy_path)
    original = _ledger_signature(store.path)
    copy_sig = _ledger_signature(copy_path)
    require(copy_sig['integrity'] and copy_sig['fk_ok'], 'Compacted ledger failed SQLite checks')
    require(original['integrity'] and original['fk_ok'], 'Active ledger failed SQLite checks')
    keys = ('schema', 'events', 'checkpoints', 'events_sha256', 'checkpoints_sha256', 'registry_sha256', 'cursor')
    require({k: copy_sig[k] for k in keys} == {k: original[k] for k in keys},
            'Compacted ledger history or identity differs from the active ledger')
    with contextlib.closing(connect(copy_path)) as db:
        state = latest(db, store.name)
    require(digest(state) == expected_digest, 'Compacted ledger state differs from the recorded snapshot')
    view = types.SimpleNamespace(path=copy_path, name=store.name, folder=Path(store.folder), get=store.get)
    history = recovery.verify_history(view)
    return dict(ok=True, history=history, signature=copy_sig)


def compaction_preview(store, s=None):
    """Read-only preview of ledger compaction potential and the current verification state."""
    s = _snapshot(store, s)
    folder = Path(store.folder)
    ledger = storage_report._ledger_finding(folder / 'ledger.sqlite')
    try:
        history = recovery.verify_history(store)
        verification = dict(ok=True, history=history, error=None)
    except Exception as exc:
        verification = dict(ok=False, history=None, error=type(exc).__name__, message=str(exc)[:200])
    comps = _maint(s).get('compactions')
    comps = comps if isinstance(comps, dict) else {}
    sample = []
    for cid in sorted(comps, key=lambda k: (comps[k].get('created') or 0) if isinstance(comps[k], dict) else 0)[-4:]:
        rec = comps[cid] if isinstance(comps[cid], dict) else {}
        sample.append(dict(id=cid, status=rec.get('status'), source_bytes=rec.get('source_bytes'),
                           copy_bytes=rec.get('bytes_after'), adopted_at=rec.get('adopted_at'),
                           original_preserved=rec.get('original_preserved')))
    return dict(kind='storage_compaction_preview', read_only=True, project=s.get('id'), cursor=s.get('cursor'),
                ledger=dict(ledger, path='ledger.sqlite', events=ledger.get('events'),
                            checkpoints=ledger.get('checkpoints')),
                verification=verification, compactions=dict(count=len(comps), sample=sample),
                note='Compaction writes a separate compacted copy, verifies retained history/identity, '
                     'reopen and recovery, and requires an explicit operator decision before adoption; '
                     'the original ledger is preserved. No automatic compaction or adoption occurs.')


def _load_compaction(cdir, compaction_id):
    path = Path(cdir) / 'compaction.json'
    require(path.is_file(), 'Compaction record missing')
    try:
        rec = json.loads(path.read_text(encoding='utf8'))
    except (OSError, ValueError):
        raise ValueError('Compaction record unreadable') from None
    require(isinstance(rec, dict) and rec.get('id') == compaction_id, 'Compaction record does not match')
    return rec


def _compaction_dir(store, compaction_id, compaction_dir=None):
    require(isinstance(compaction_id, str) and re.fullmatch(r'compact-[0-9a-f]{8,16}', compaction_id),
            'Unknown compaction id')
    if compaction_dir is None:
        cdir = Path(store.folder) / '_maintenance' / 'compaction' / compaction_id
    else:
        base = Path(compaction_dir)
        cdir = base if (base / 'compaction.json').is_file() or base.name == compaction_id else base / compaction_id
    require(cdir.is_dir(), 'Compaction directory not found')
    return cdir


def build_compacted_ledger(store, *, dest_root=None, actor='operator', note=''):
    """Write and verify a separate VACUUM-compacted copy of the ledger; active ledger untouched.

    Verifies SQLite integrity, identical event/checkpoint/registry history and identity, reopen
    of the latest state through the store's normal reader, and full ``recovery.verify_history``
    against the copy. Returns a record and writes a ``compaction.json`` sidecar in the copy
    directory. Nothing is adopted here; ``adopt_compacted_ledger`` requires an explicit decision.
    """
    actor = _actor(actor)
    note = _note(note)
    source = Path(store.path)
    require(source.is_file() and not source.is_symlink(), 'Active ledger missing')
    folder = Path(store.folder)
    root = Path(dest_root).expanduser().resolve() if dest_root is not None else folder / '_maintenance' / 'compaction'
    require(not root.is_relative_to(folder / 'objects') and not root.is_relative_to(folder / '.objects-incoming'),
            'Choose a compaction folder outside objects/ and staging')
    root.mkdir(parents=True, exist_ok=True)
    comp_id = 'compact-' + uid()[:12]
    cdir = root / comp_id
    cdir.mkdir(parents=True, exist_ok=False)
    dest = cdir / 'ledger.sqlite'
    rec = dict(kind='storage_compaction_build', id=comp_id, created=time.time(), status='building', actor=actor,
               note=note, directory=str(cdir), ledger=str(dest), project=None, name=getattr(store, 'name', None))
    try:
        with store.writers.enter():
            before_state = store.read()
            before_digest = digest(before_state)
            before_bytes = source.stat().st_size
            before_sha = _file_sha(source)
            with contextlib.closing(sqlite3.connect(str(source))) as sdb, \
                    contextlib.closing(sqlite3.connect(str(dest))) as ddb:
                sdb.backup(ddb)
            with contextlib.closing(sqlite3.connect(str(dest))) as ddb:
                ddb.execute('vacuum')
                ddb.commit()
            verification = _verify_compacted(store, dest, before_digest)
            after_state = store.read()
            require(digest(after_state) == before_digest and _file_sha(source) == before_sha,
                    'Active ledger changed during compaction build; rebuild')
            after_bytes = dest.stat().st_size
            rec.update(status='built', project=before_state.get('id'), cursor=before_state.get('cursor'),
                       state_digest=before_digest, source_bytes=before_bytes, source_sha256=before_sha,
                       bytes_after=after_bytes, copy_sha256=_file_sha(dest),
                       saved_bytes=before_bytes - after_bytes, verification=verification,
                       built_at=time.time())
    except BaseException as exc:
        rec.update(status='failed', error=type(exc).__name__, failed_at=time.time())
        try:
            _write_json_atomic(cdir / 'compaction.json', rec)
        except OSError:
            pass
        raise
    _write_json_atomic(cdir / 'compaction.json', rec)
    return dict(rec)


def adopt_compacted_ledger(store, compaction_id, *, approved=False, actor='operator', note='',
                           compaction_dir=None):
    """Adopt a verified compacted ledger only on explicit operator decision; preserve original.

    Re-verifies the copy and that the active ledger still matches the compaction snapshot,
    preserves the original ledger bytes in the compaction folder (hash-verified), swaps the
    verified copy into place under writer admission, then records the adoption in the adopted
    ledger and sidecar. Re-running on an already adopted copy is refused.
    """
    _approved(approved, 'Adopting a compacted ledger')
    actor = _actor(actor)
    note = _note(note)
    cdir = _compaction_dir(store, compaction_id, compaction_dir)
    rec = _load_compaction(cdir, compaction_id)
    require(rec.get('status') == 'built', 'Compaction copy is not in a built, adoptable state')
    copy_path = Path(rec.get('ledger') or (cdir / 'ledger.sqlite'))
    require(copy_path.is_file(), 'Compacted ledger copy missing')
    original = Path(store.path)
    require(original.is_file() and not original.is_symlink(), 'Active ledger missing')
    require(_file_sha(original) == rec.get('source_sha256'),
            'Active ledger changed since compaction was built; rebuild first')
    require(_file_sha(copy_path) == rec.get('copy_sha256'), 'Compacted ledger copy changed since build; refuse')
    state_before = store.read()
    require(digest(state_before) == rec.get('state_digest'),
            'Active ledger state differs from the compaction snapshot')
    verification_before = _verify_compacted(store, copy_path, rec['state_digest'])
    original_bytes = _read_regular(original)
    require(_sha(original_bytes) == rec.get('source_sha256'), 'Active ledger changed before preservation')
    preserved = cdir / 'original-ledger.sqlite'
    _write_bytes_atomic(preserved, original_bytes)
    require(_file_sha(preserved) == rec.get('source_sha256'), 'Preserved original ledger verification failed')
    with store.writers.enter():
        require(_file_sha(original) == rec.get('source_sha256'), 'Active ledger changed during adoption')
        copy_bytes = _read_regular(copy_path)
        require(_sha(copy_bytes) == rec.get('copy_sha256'), 'Compacted copy changed during adoption')
        tmp = original.with_name('.ledger-adopt-' + uid()[:8] + '.tmp')
        try:
            with open(tmp, 'xb') as handle:
                handle.write(copy_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, original)
        finally:
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass
        require(_file_sha(original) == rec.get('copy_sha256'), 'Adopted ledger verification failed')
    rec2 = dict(rec, status='adopted', adopted_at=time.time(), adopted_by=actor, adoption_note=note,
                original_preserved=str(preserved))
    try:
        with store.edit({'storage_maintenance': {'action': 'adopt_compaction', 'compaction': compaction_id}},
                        actor=actor, acquire=True) as s:
            m = _ensure(s)
            m.setdefault('compactions', {})[compaction_id] = rec2
            if len(m['compactions']) > COMPACT_LIMIT:
                keep = sorted(m['compactions'].items(), key=lambda kv: (kv[1].get('created') or 0))[-COMPACT_LIMIT:]
                m['compactions'] = dict(keep)
            _audit(s, actor, 'adopt_compaction', compaction=compaction_id,
                   original_preserved=str(preserved), bytes_before=rec.get('source_bytes'),
                   bytes_after=rec.get('bytes_after'), source_sha256=rec.get('source_sha256'),
                   copy_sha256=rec.get('copy_sha256'))
        _write_json_atomic(cdir / 'compaction.json', rec2)
        after_state = store.read()
        verification_after = recovery.verify_history(store)
    except BaseException:
        try:
            _write_json_atomic(cdir / 'compaction.json', dict(rec, status='swap_unrecorded',
                                                              adopted_at=time.time(), adopted_by=actor,
                                                              adoption_note=note, original_preserved=str(preserved)))
        except OSError:
            pass
        raise
    return dict(kind='storage_compaction_adopt', read_only=False, compaction=compaction_id, status='adopted',
                adopted_at=rec2['adopted_at'], adopted_by=actor, original_preserved=str(preserved),
                original_sha256=rec.get('source_sha256'), active_sha256=_file_sha(store.path),
                state_cursor=after_state.get('cursor'), verification_before=verification_before,
                verification_after=verification_after,
                note='Compacted copy adopted after explicit decision; original ledger preserved; '
                     'adoption recorded in the adopted ledger.')


# ---------------------------------------------------------------- 4. manual repair preview/apply

def _repair_roots(store, backup_roots=None):
    folder = Path(store.folder)
    roots = [folder.parent / '_backups', folder / '_backups']
    if backup_roots is not None:
        require(isinstance(backup_roots, (list, tuple)) and len(backup_roots) <= 8,
                'backup_roots: a list of up to 8 backup folders')
        roots.extend(Path(p).expanduser() for p in backup_roots)
    seen, out = set(), []
    for root in roots:
        try:
            key = str(root.resolve())
        except OSError:
            key = str(root)
        if key in seen:
            continue
        seen.add(key)
        out.append(root)
    return out


def _find_backup_copy(store, h, backup_roots=None):
    """First regular backup copy whose bytes hash to h; bounded search, symlinks skipped."""
    checked = 0
    for root in _repair_roots(store, backup_roots):
        candidates = [root / 'objects' / h]
        if root.name.lower() in ('objects', '_objects'):
            candidates.insert(0, root / h)
        try:
            if root.is_dir() and not root.is_symlink():
                with os.scandir(root) as scan:
                    for i, entry in enumerate(scan):
                        if i >= MAX_BACKUP_DIRS:
                            break
                        try:
                            est = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if stat.S_ISDIR(est.st_mode) and not stat.S_ISLNK(est.st_mode):
                            candidates.append(Path(entry.path) / 'objects' / h)
        except OSError:
            continue
        for candidate in candidates:
            checked += 1
            if checked > 64:
                return None, None
            try:
                st = os.lstat(candidate)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
                continue
            try:
                raw = _read_regular(candidate)
            except (OSError, ValueError):
                continue
            if _sha(raw) == h:
                return candidate, root
    return None, None


def _repair_findings(store, s, *, hashes=None, backup_roots=None, verify_limit=MAX_REPAIR_VERIFY_BYTES):
    refs, occurrences, malformed, derived = storage_report.with_assets(store, storage_report._collect(s))
    known = set().union(*refs.values()) if refs else set()
    cats = {h: sorted((c for c in storage_report.CATEGORY_ORDER if h in refs[c]), key=storage_report.CATEGORY_ORDER.index)
            for h in known}
    objects, complete, scan_error, unsafe = _scan_objects(store)
    present = set(objects)
    budget = verify_limit
    corrupt, unverified = set(), 0
    if hashes is not None:
        check_set = set(hashes)
    else:
        check_set = present | (known - present)
    for h in sorted(check_set):
        if h not in present:
            continue
        meta = objects[h]
        if meta['bytes'] > budget:
            unverified += 1
            continue
        try:
            raw = _read_regular(Path(store.folder) / 'objects' / h)
        except (OSError, ValueError):
            corrupt.add(h)
            continue
        budget -= len(raw)
        if _sha(raw) != h:
            corrupt.add(h)
    if hashes is not None:
        requested = set(hashes)
        missing = sorted(h for h in requested if h not in present)
        corrupt &= requested
    else:
        missing = sorted(known - present)
    problems = []
    for h in sorted(set(missing) | corrupt):
        problem = 'corrupt' if h in corrupt else 'missing'
        source, root = _find_backup_copy(store, h, backup_roots)
        problems.append(dict(hash=h, problem=problem, categories=cats.get(h, []), referenced=h in known,
                             bytes=objects.get(h, {}).get('bytes') if h in present else None,
                             repairable=bool(source), source=str(source) if source else None,
                             source_root=str(root) if root is not None else None))
    counts = dict(missing=len(missing), corrupt=len(corrupt),
                  repairable=sum(1 for p in problems if p['repairable']),
                  unrepairable=sum(1 for p in problems if not p['repairable']),
                  unverified=unverified)
    return dict(kind='storage_repair_preview', read_only=True, project=s.get('id'), cursor=s.get('cursor'),
                generated=time.time(), complete=bool(complete and unverified == 0), counts=counts,
                problems=problems[:REPAIR_LIST_LIMIT], problems_truncated=len(problems) > REPAIR_LIST_LIMIT,
                searched_roots=[str(p) for p in _repair_roots(store, backup_roots)],
                scan_error=scan_error, unsafe_entries=unsafe,
                note='Read-only repair preview. Only a backup copy whose bytes verify against the '
                     'expected object hash is offered as a repair source; without one the object '
                     'is left untouched. No automatic repair occurs.')


def repair_preview(store, s=None, *, hashes=None, backup_roots=None, verify_limit=MAX_REPAIR_VERIFY_BYTES):
    """Read-only preview of corrupt/missing objects and verified backup repair sources."""
    s = _snapshot(store, s)
    if hashes is not None:
        require(isinstance(hashes, (list, tuple, set)) and len(hashes) <= 64
                and all(isinstance(h, str) and HASH.fullmatch(h) for h in hashes),
                'hashes: up to 64 object hashes')
        hashes = sorted(set(hashes))
    require(isinstance(verify_limit, int) and not isinstance(verify_limit, bool) and verify_limit >= 0,
            'verify_limit: a non-negative byte bound')
    return _repair_findings(store, s, hashes=hashes, backup_roots=backup_roots, verify_limit=verify_limit)


def apply_repair(store, h, *, backup_roots=None, actor='operator', approved=False, note='',
                 verify_limit=MAX_REPAIR_VERIFY_BYTES):
    """Manual operator repair of one corrupt/missing object from a verified backup copy.

    Without a hash-verified backup copy the problem is reported/recorded and the object (and
    any damaged bytes) is left untouched. With one, a damaged active original is preserved
    aside under ``_maintenance/preserved`` before the verified bytes are written atomically
    and re-verified. Nothing is repaired automatically.
    """
    _approved(approved, 'Applying a manual repair')
    actor = _actor(actor)
    note = _note(note)
    require(isinstance(h, str) and HASH.fullmatch(h), 'Supply one object hash')
    require(isinstance(verify_limit, int) and not isinstance(verify_limit, bool) and verify_limit >= 0,
            'verify_limit: a non-negative byte bound')
    with store.edit({'storage_maintenance': {'action': 'repair', 'hash': h}}, actor=actor, acquire=True) as s:
        m = _ensure(s)
        active = Path(store.folder) / 'objects' / h
        present = os.path.lexists(active)
        damaged = None
        digest_ok = False
        unsafe = False
        if present:
            try:
                st = os.lstat(active)
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                    unsafe = True
                else:
                    damaged = _read_regular(active)
                    digest_ok = _sha(damaged) == h
            except (OSError, ValueError):
                damaged = None
        if digest_ok:
            result = dict(kind='storage_repair_result', hash=h, status='already_ok', repaired=False,
                          problem=None, source=None, preserved=None, bytes=len(damaged), object_untouched=True)
        elif unsafe:
            result = dict(kind='storage_repair_result', hash=h, status='unsafe_active', repaired=False,
                          problem='unsafe', source=None, preserved=None, bytes=None, object_untouched=True,
                          error='UnsafeActivePath')
        elif present and damaged is None:
            result = dict(kind='storage_repair_result', hash=h, status='unreadable_active', repaired=False,
                          problem='corrupt', source=None, preserved=None, bytes=None,
                          object_untouched=True, error='UnreadableActiveObject')
        else:
            problem = 'corrupt' if present else 'missing'
            source, root = _find_backup_copy(store, h, backup_roots)
            if source is None:
                result = dict(kind='storage_repair_result', hash=h, status='no_verified_copy', repaired=False,
                              problem=problem, source=None, preserved=None, bytes=None,
                              object_untouched=True)
            else:
                try:
                    result = _apply_repair_with_source(store, h, problem, damaged, source)
                    result['source_root'] = str(root) if root is not None else None
                except (OSError, ValueError) as exc:
                    result = dict(kind='storage_repair_result', hash=h, status='repair_failed', repaired=False,
                                  problem=problem, source=str(source), preserved=None, bytes=None,
                                  object_untouched=True, error=type(exc).__name__)
        record = dict(id=uid()[:12], at=time.time(), hash=h, outcome=result['status'],
                      repaired=bool(result.get('repaired')), problem=result.get('problem'),
                      source=result.get('source'), preserved=result.get('preserved'),
                      bytes=result.get('bytes'), actor=actor, note=note)
        m.setdefault('repairs', []).append(record)
        del m['repairs'][:-REPAIR_LIMIT]
        _audit(s, actor, 'repair', repair=record['id'], hash=h, outcome=record['outcome'],
               repaired=record['repaired'], source=record['source'], preserved=record['preserved'],
               note=note)
        result.update(repair_id=record['id'], audit=True)
        output = dict(result)
    return output


def _apply_repair_with_source(store, h, problem, damaged, source):
    raw = _read_regular(source)
    require(_sha(raw) == h, 'Backup repair copy failed hash verification')
    if damaged is not None:
        preserved, plen, psha = _preserve_bytes(store, h, damaged, prefix='damaged')
        preserved_rel = preserved.relative_to(Path(store.folder)).as_posix()
        _write_object_atomic(store, h, raw)
        return dict(kind='storage_repair_result', hash=h, status='repaired_corrupt', repaired=True,
                    problem='corrupt', source=str(source), preserved=preserved_rel,
                    preserved_sha256=psha, bytes=len(raw), object_untouched=False)
    _write_object_atomic(store, h, raw)
    return dict(kind='storage_repair_result', hash=h, status='restored_missing', repaired=True,
                problem='missing', source=str(source), preserved=None, bytes=len(raw),
                object_untouched=False)
