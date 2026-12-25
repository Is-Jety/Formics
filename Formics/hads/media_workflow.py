"""Local-first media workflow.

Approved local originals are referenced *in place*: nothing is copied into the project, uploaded to
any hosted service, sent to a multimodal model or shared with a live integration. The workflow
records project-scoped references to approved media files and explicitly granted external inputs
(exact path + hash; any change needs a fresh grant), detects moved/changed/missing originals
(read-only ``check_refs``; ``refresh_refs`` records the detected facts), stages locally generated
previews/exports by content hash for operator review, and installs only operator-approved staged
outputs into the project tree (never overwriting an existing file). If a referenced original
changed or moved after staging, review refuses to install and marks the staged item stale.

Additive bounded ledger state: ``media_refs``, ``media_grants``, ``media_staged``. No network,
upload, hosted media, multimodal model, shell, process, transcoding or imaging library is used;
bytes are provided by the local caller and handled as opaque local data.
"""
import hashlib
import json
import re
import time
from pathlib import Path

from . import consent
from .context import safe
from .store import uid
from .workspace import digest, require

MAX_REFS = 80
MAX_GRANTS = 40
MAX_STAGED = 120
MAX_AUDIT = 24
MAX_ORIGINAL_BYTES = 32 << 20
MAX_OUTPUT_BYTES = 8 << 20
MAX_LABEL = 120
MAX_NOTE = 300
ORIGINAL_TYPES = ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.tga', '.svg',
                  '.wav', '.mp3', '.ogg', '.flac', '.m4a', '.opus',
                  '.mp4', '.webm', '.mov', '.mkv', '.avi')
OUTPUT_TYPES = ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg', '.json', '.txt', '.wav', '.mp3', '.ogg', '.flac', '.mp4', '.webm')
PREVIEW_TYPES = ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg', '.json', '.txt', '.mp4', '.webm')
_SEG = re.compile(r'[\w .@+-]{1,120}')


# ---------------------------------------------------------------- helpers

def _tables(s):
    s = s if isinstance(s, dict) else {}
    return ({k: s.get(k) if isinstance(s.get(k), dict) else {} for k in ('media_refs', 'media_grants', 'media_staged')})


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _hash_file(path, limit=MAX_ORIGINAL_BYTES):
    h = hashlib.sha256()
    n = 0
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            n += len(chunk)
            if n > limit:
                raise ValueError('File is larger than the media workflow limit')
            h.update(chunk)
    return h.hexdigest(), n


def _ext(name):
    name = str(name or '')
    base = name.replace('\\', '/').rsplit('/', 1)[-1]
    return ('.' + base.rsplit('.', 1)[-1].lower()) if '.' in base else ''


def _repo(s):
    binding = s.get('binding') if isinstance(s.get('binding'), dict) else {}
    repo = binding.get('repo')
    require(isinstance(repo, str) and repo and Path(repo).is_dir(), 'The project folder is unavailable')
    return Path(repo)


def _repo_or_none(s):
    try:
        return _repo(s)
    except ValueError:
        return None


def _safe_rel(path, field='path', exts=None):
    require(isinstance(path, str) and 0 < len(path.strip()) <= 240, field + ': supply a project-relative path')
    raw = path.strip().replace('\\', '/')
    require(not raw.startswith('/') and not re.match(r'^[A-Za-z]:', raw), field + ' must be relative to the project tree')
    parts = raw.split('/')
    require(all(p and p not in ('.', '..') and _SEG.fullmatch(p) for p in parts), field + ' must be a safe project-relative path')
    out = '/'.join(parts)
    if exts is not None:
        require(_ext(out) in exts, field + ': unsupported media type ' + (_ext(out) or '(none)'))
    return out


def _project_file(repo, rel):
    p = repo / Path(*rel.split('/'))
    try:
        p.resolve().relative_to(repo.resolve())
    except ValueError:
        raise ValueError('Path escapes the project tree: ' + rel) from None
    return p


def _find_ref(s, ref):
    refs = _tables(s)['media_refs']
    require(isinstance(ref, str) and 1 <= len(ref.strip()) <= 80, 'Supply a media reference id')
    ref = ref.strip()
    if ref in refs and isinstance(refs[ref], dict):
        return refs[ref]
    if len(ref) >= 4:
        hits = [k for k in refs if k.startswith(ref)]
        require(len(hits) == 1, 'Unknown or ambiguous media reference id')
        if isinstance(refs[hits[0]], dict):
            return refs[hits[0]]
    raise ValueError('Unknown media reference id')


def _find_staged(s, sid):
    staged = _tables(s)['media_staged']
    require(isinstance(sid, str) and 1 <= len(sid.strip()) <= 80, 'Supply a staged media id')
    sid = sid.strip()
    if sid in staged and isinstance(staged[sid], dict):
        return staged[sid]
    if len(sid) >= 4:
        hits = [k for k in staged if k.startswith(sid)]
        require(len(hits) == 1, 'Unknown or ambiguous staged media id')
        if isinstance(staged[hits[0]], dict):
            return staged[hits[0]]
    raise ValueError('Unknown staged media id')


def _audit(item, actor, action, detail='', at=None):
    a = item.setdefault('audit', [])
    a.append(dict(at=at if at is not None else time.time(), actor=str(actor)[:20], action=str(action)[:40], detail=str(detail)[:240]))
    if len(a) > MAX_AUDIT:
        del a[:len(a) - MAX_AUDIT]


def _approval_content(scope, path, sha, nbytes, typ, label):
    if scope == 'external':
        return ('Approval is for the exact external media input below, referenced in place.\n\n'
                f"External path: {path}\nType: {typ}   Size: {nbytes} bytes\nSHA-256: {sha}\nLabel: {label or '—'}\n\n"
                'This file is outside the project tree. Approving grants read-only reference to this exact file at this exact '
                'hash only. It is never copied into the project, never uploaded to any hosted service or sent to any model, '
                'and any change to the file needs a fresh grant. Previews/exports generated from it are staged locally for '
                'your separate review before installing anything into the project.')
    return ('Approval references this project-scoped local original in place.\n\n'
            f"Project path: {path}\nType: {typ}   Size: {nbytes} bytes\nSHA-256: {sha}\nLabel: {label or '—'}\n\n"
            'Nothing is copied, moved, converted, uploaded to any hosted service or sent to any model. Only this exact '
            'local file at this hash is referenced; previews/exports generated from it are staged locally for your separate '
            'review before installing anything into the project.')


def _ref_state(ref, repo):
    """(state, moved_to, current_hash) for one reference; read-only, bounded moved-file search."""
    path = ref.get('path')
    scope = ref.get('scope')
    if scope == 'external':
        p = Path(str(path))
        root = p.parent
    else:
        root = repo
        if repo is None:
            return 'missing', [], None
        p = repo / Path(*str(path).split('/'))
    try:
        if p.is_file():
            try:
                h, n = _hash_file(p, limit=MAX_ORIGINAL_BYTES + 1)
            except ValueError:
                return 'changed', [], None
            if n == ref.get('bytes') and h == ref.get('sha256'):
                return 'current', [], h
            return 'changed', [], h
    except OSError:
        pass
    # missing: look (bounded) for a file with the same bytes in the project or the external parent folder
    moved = []
    try:
        if root is not None and root.is_dir():
            count = 0
            for cand in sorted(root.rglob('*')):
                if count >= 1500:
                    break
                if not cand.is_file():
                    continue
                count += 1
                try:
                    if cand.stat().st_size != ref.get('bytes'):
                        continue
                    h, n = _hash_file(cand, limit=MAX_ORIGINAL_BYTES + 1)
                except (OSError, ValueError):
                    continue
                if n == ref.get('bytes') and h == ref.get('sha256'):
                    try:
                        moved.append(cand.relative_to(root).as_posix() if scope != 'external' else str(cand))
                    except ValueError:
                        moved.append(str(cand))
                    if len(moved) >= 4:
                        break
    except OSError:
        moved = []
    return 'missing', moved, None


def _row(ref, state=None, moved=None, cur=None):
    st = state if state is not None else ref.get('state', 'current')
    a = ref.get('approved') if isinstance(ref.get('approved'), dict) else None
    return dict(id=ref.get('id'), short=str(ref.get('id') or '')[:12], label=ref.get('label') or '', scope=ref.get('scope'),
                path=ref.get('path'), type=ref.get('type'), sha256=ref.get('sha256'), bytes=ref.get('bytes'),
                recorded_state=ref.get('state'), state=st, moved_to=list(moved if moved is not None else (ref.get('moved_to') or [])),
                current_hash=cur, approved=a, created=ref.get('created'), updated=ref.get('updated'),
                used_by=len(ref.get('used_by') or []), note=ref.get('note') or '')


def _item_row(item, include_audit=False):
    row = dict(id=item.get('id'), short=str(item.get('id') or '')[:12], created=item.get('created'), updated=item.get('updated'),
               ref_id=item.get('ref_id'), ref_hash=item.get('ref_hash'), kind=item.get('kind'), name=item.get('name'),
               destination=item.get('destination'), type=item.get('type'), hash=item.get('hash'), bytes=item.get('bytes'),
               note=item.get('note') or '', state=item.get('state'), review=item.get('review'), installed=item.get('installed'),
               reason=item.get('reason'))
    if include_audit:
        row['audit'] = [dict(a) for a in (item.get('audit') or [])[-12:]]
    return row


# ---------------------------------------------------------------- references and external grants

def reference_original(store, s, path, *, label='', external=False, confirm=None, actor='operator'):
    """Reference one approved local media original in place (project-scoped or explicit external grant).

    Only the operator can approve. Project-scoped paths must be relative to the project tree and
    have a supported media extension. External paths (absolute, outside the project) require
    ``external=True`` and are accepted only under an explicit per-file grant showing the exact path,
    hash and size; an existing grant for the same path+hash is reused, a changed file needs a fresh
    grant. Nothing is copied, moved, converted, uploaded or sent anywhere.
    """
    require(actor == 'operator', 'Only the operator can approve referencing a media original')
    require(isinstance(path, str) and 0 < len(path.strip()) <= 500, 'Supply a media file path')
    raw_path = path.strip()
    scope = 'external' if external else 'project'
    repo = None
    label = safe(str(label or '').strip())[:MAX_LABEL]
    if scope == 'external':
        p = Path(raw_path).expanduser()
        require(p.is_absolute(), 'An external media input needs an absolute local path')
        require(p.is_file(), 'External media input not found')
        require(_ext(str(p)) in ORIGINAL_TYPES, 'Unsupported media type: ' + (_ext(str(p)) or '(none)'))
        try:
            sha, nbytes = _hash_file(p)
        except ValueError as exc:
            raise ValueError(str(exc)) from None
        require(nbytes > 0, 'The media file is empty')
        typ = _ext(str(p))
        display = str(p)
        ref_path = str(p)
    else:
        repo = _repo(s)
        if Path(raw_path).is_absolute() or raw_path.startswith(('/', '\\')) or re.match(r'^[A-Za-z]:', raw_path):
            raise ValueError('External media inputs need an explicit external=True grant; project-scoped references must be project-relative')
        rel = _safe_rel(raw_path, 'media path', ORIGINAL_TYPES)
        p = _project_file(repo, rel)
        require(p.is_file(), 'Media original not found in the project: ' + rel)
        try:
            sha, nbytes = _hash_file(p)
        except ValueError as exc:
            raise ValueError(str(exc)) from None
        require(nbytes > 0, 'The media file is empty')
        typ = _ext(rel)
        display = rel
        ref_path = rel
    tabs = _tables(s)
    # existing current reference for the same path+hash is reused (already approved; nothing new to decide)
    for r in tabs['media_refs'].values():
        if isinstance(r, dict) and r.get('scope') == scope and r.get('path') == ref_path and r.get('sha256') == sha and r.get('state', 'current') == 'current':
            return dict(status='referenced', id=r['id'], already_referenced=True, ref=_row(r, 'current', []))
    # external grant reuse (exact path + hash + size)
    grant = None
    if scope == 'external':
        for g in tabs['media_grants'].values():
            if isinstance(g, dict) and g.get('path') == ref_path and g.get('sha256') == sha and g.get('bytes') == nbytes and not g.get('revoked'):
                grant = g
                break
    if scope == 'external' and grant is None:
        title = 'Approve external media input?'
        explanation = ('Grant read-only reference to this external local media file in place. Nothing is copied, uploaded or sent to any model or service; a changed file needs a fresh grant.')
        action = 'Grant & reference'
    elif scope == 'external':
        title = 'Reference granted external media input'
        explanation = 'An existing operator grant matches this exact path and hash.'
        action = 'Reference'
    else:
        title = 'Approve local media original?'
        explanation = ('Reference this approved local original in place. Nothing is copied, moved, uploaded or sent to any model or service.')
        action = 'Reference original'
    content = _approval_content(scope, display, sha, nbytes, typ, label)
    confirm = consent.review if confirm is None else confirm
    if scope == 'external' and grant is not None:
        accepted = True                                # grant for this exact path+hash already recorded
    else:
        accepted = bool(confirm(title, explanation, content, action))
    if not accepted:
        return dict(status='declined', scope=scope, path=display, note='Nothing was referenced or granted.')
    at = time.time()
    ref_id = 'mref-' + uid()[:10]
    terms = dict(action='grant_and_reference' if scope == 'external' else 'reference_original', scope=scope, path=ref_path,
                 type=typ, sha256=sha, bytes=nbytes, label=label)
    terms_digest = digest(terms)
    with store.edit({'media_ref': ref_path[-80:]}, 'operator', acquire=True) as now:
        refs = now.setdefault('media_refs', {})
        grants = now.setdefault('media_grants', {})
        if not isinstance(refs, dict) or not isinstance(grants, dict):
            raise ValueError('media_refs/media_grants state is not a mapping')
        # re-check dedupe inside the transaction
        for r in refs.values():
            if isinstance(r, dict) and r.get('scope') == scope and r.get('path') == ref_path and r.get('sha256') == sha and r.get('state', 'current') == 'current':
                return dict(status='referenced', id=r['id'], already_referenced=True, ref=_row(r, 'current', []))
        if len(refs) >= MAX_REFS:
            for k in sorted((k for k, r in refs.items() if isinstance(r, dict) and r.get('state') in ('missing', 'changed', 'revoked')),
                            key=lambda k: refs[k].get('updated') or refs[k].get('created') or 0):
                refs.pop(k, None)
                if len(refs) < MAX_REFS:
                    break
        require(len(refs) < MAX_REFS, 'Too many media references; resolve removed originals first')
        if scope == 'external':
            used = next((g for g in grants.values() if isinstance(g, dict) and g.get('path') == ref_path and g.get('sha256') == sha
                         and g.get('bytes') == nbytes and not g.get('revoked')), None)
            if used is None:
                if len(grants) >= MAX_GRANTS:
                    for k in sorted((k for k, g in grants.items() if isinstance(g, dict) and g.get('revoked')),
                                    key=lambda k: grants[k].get('granted_at') or 0):
                        grants.pop(k, None)
                        if len(grants) < MAX_GRANTS:
                            break
                require(len(grants) < MAX_GRANTS, 'Too many external media grants; revoke unused ones first')
                gid = 'mgrant-' + uid()[:10]
                grants[gid] = dict(id=gid, created=at, path=ref_path, type=typ, sha256=sha, bytes=nbytes, label=label,
                                   granted_by='operator', actor='operator', granted_at=at, terms_digest=terms_digest, revoked=False)
        ref = dict(id=ref_id, created=at, updated=at, label=label, scope=scope, path=ref_path, type=typ, sha256=sha, bytes=nbytes,
                   state='current', moved_to=[], approved=dict(by='operator', actor='operator', at=at, terms_digest=terms_digest,
                                                               version=sha[:12], terms=terms), used_by=[], note='')
        refs[ref_id] = ref
        row = _row(ref, 'current', [])
    return dict(status='referenced', id=ref_id, already_referenced=False, ref=row)


def revoke_grant(store, ref, *, actor='operator'):
    """Operator revokes an external grant (or the grant behind an external reference); nothing is deleted."""
    require(actor == 'operator', 'Only the operator can revoke an external media grant')
    s = store.read()
    tabs = _tables(s)
    grant = None
    try:
        r = _find_ref(s, ref)
        if r.get('scope') == 'external':
            grant = next((g for g in tabs['media_grants'].values() if isinstance(g, dict) and g.get('path') == r.get('path')
                          and g.get('sha256') == r.get('sha256') and not g.get('revoked')), None)
            rid = r['id']
        else:
            rid = None
    except ValueError:
        grant = tabs['media_grants'].get(ref)
        rid = None
    require(isinstance(grant, dict), 'No external media grant matches')
    at = time.time()
    with store.edit({'media_grant_revoke': str(grant.get('id'))}, 'operator', acquire=True) as now:
        grants = now.setdefault('media_grants', {})
        g = grants.get(grant['id'])
        require(isinstance(g, dict) and not g.get('revoked'), 'Grant already revoked')
        g.update(revoked=True, revoked_at=at, revoked_by='operator')
        if rid:
            rr = (now.get('media_refs') or {}).get(rid)
            if isinstance(rr, dict):
                rr.update(state='revoked', updated=at)
    return dict(status='revoked', grant=grant['id'], ref=rid)


def check_refs(store, s):
    """Read-only detection: current / changed / missing (with bounded moved-file candidates) per reference."""
    tabs = _tables(s)
    repo = _repo_or_none(s)
    rows = []
    counts = {'current': 0, 'changed': 0, 'missing': 0}
    for ref in tabs['media_refs'].values():
        if not isinstance(ref, dict):
            continue
        st, moved, cur = _ref_state(ref, repo)
        if ref.get('state') == 'revoked':
            st, moved, cur = 'revoked', [], cur
        counts[st] = counts.get(st, 0) + 1
        rows.append(_row(ref, st, moved, cur))
    rows.sort(key=lambda r: (r.get('scope') or '', r.get('path') or ''))
    return dict(refs=rows, counts=counts, note=('Read-only check of approved local originals in place. Nothing is copied, moved, uploaded or sent anywhere; '
                                               'moved candidates are suggestions only and are never auto-relinked.'))


def refresh_refs(store, *, actor='operator'):
    """Record the detected state/moved candidates for every reference (bounded; no file is changed)."""
    require(actor == 'operator', 'Only the operator can refresh recorded media reference state')
    s = store.read()
    view = check_refs(store, s)
    at = time.time()
    changed = 0
    with store.edit({'media_refs_refresh': True}, 'operator', acquire=True) as now:
        refs = now.setdefault('media_refs', {})
        for row in view['refs']:
            ref = refs.get(row['id'])
            if not isinstance(ref, dict):
                continue
            if ref.get('state') != row['state'] or list(ref.get('moved_to') or []) != list(row.get('moved_to') or []):
                changed += 1
            ref.update(state=row['state'], moved_to=list(row.get('moved_to') or []), updated=at,
                       last_hash=row.get('current_hash'), last_checked=at)
    view['updated'] = changed
    view['checked_at'] = at
    return view


def grant_external(store, path, *, label='', confirm=None):
    """Explicit standalone grant for an external media input (recorded with exact path/hash/size)."""
    require(isinstance(path, str) and 0 < len(path.strip()) <= 500, 'Supply an external media path')
    p = Path(path.strip()).expanduser()
    require(p.is_absolute() and p.is_file(), 'External media input not found (absolute path)')
    require(_ext(str(p)) in ORIGINAL_TYPES, 'Unsupported media type')
    try:
        sha, nbytes = _hash_file(p)
    except ValueError as exc:
        raise ValueError(str(exc)) from None
    label = safe(str(label or '').strip())[:MAX_LABEL]
    s = store.read()
    tabs = _tables(s)
    for g in tabs['media_grants'].values():
        if isinstance(g, dict) and g.get('path') == str(p) and g.get('sha256') == sha and g.get('bytes') == nbytes and not g.get('revoked'):
            return dict(status='granted', id=g['id'], reused=True, grant=dict(g))
    confirm = consent.review if confirm is None else confirm
    if not bool(confirm('Approve external media input?', 'Grant read-only reference to this external local media file in place. Nothing is copied, uploaded or sent to any model or service.',
                        _approval_content('external', str(p), sha, nbytes, _ext(str(p)), label), 'Grant access')):
        return dict(status='declined', note='No external grant was recorded.')
    at = time.time()
    with store.edit({'media_grant': str(p)[-80:]}, 'operator', acquire=True) as now:
        grants = now.setdefault('media_grants', {})
        if len(grants) >= MAX_GRANTS:
            for k in sorted((k for k, g in grants.items() if isinstance(g, dict) and g.get('revoked')),
                            key=lambda k: grants[k].get('granted_at') or 0):
                grants.pop(k, None)
                if len(grants) < MAX_GRANTS:
                    break
        require(len(grants) < MAX_GRANTS, 'Too many external media grants; revoke unused ones first')
        gid = 'mgrant-' + uid()[:10]
        g = dict(id=gid, created=at, path=str(p), type=_ext(str(p)), sha256=sha, bytes=nbytes, label=label,
                 granted_by='operator', actor='operator', granted_at=at, terms_digest=digest(dict(scope='external', path=str(p), sha256=sha, bytes=nbytes)),
                 revoked=False)
        grants[gid] = g
    return dict(status='granted', id=gid, reused=False, grant=dict(g))


# ---------------------------------------------------------------- staging and review

def stage_output(store, s, ref_id, raw, *, destination, kind='preview', name=None, note='', actor='operator'):
    """Stage locally generated preview/export bytes for operator review (nothing is installed yet).

    The referenced original must be current (present, same hash as referenced). The output bytes are
    stored by content hash and the staged item records the destination that a later operator review
    would install. No project file is written and nothing is uploaded/hosted.
    """
    require(actor in ('operator', 'lead'), 'Unknown actor')
    require(kind in ('preview', 'export'), "kind must be 'preview' or 'export'")
    exts = PREVIEW_TYPES if kind == 'preview' else OUTPUT_TYPES
    dest = _safe_rel(destination, 'destination', exts)
    require(isinstance(raw, (bytes, bytearray)), 'Supply the generated preview/export bytes')
    raw = bytes(raw)
    require(0 < len(raw) <= MAX_OUTPUT_BYTES, 'Generated output must be 1 byte to 8 MiB')
    require(isinstance(name, str) and 0 < len(name.strip()) <= 120, 'Supply a short output name')
    name = safe(name.strip())[:120]
    note = safe(str(note or '').strip())[:MAX_NOTE]
    ref = _find_ref(s, ref_id)
    require(ref.get('state') != 'revoked', 'The external media grant for this reference was revoked')
    repo = _repo(s)
    st, moved, cur = _ref_state(ref, repo)
    require(st == 'current', 'The referenced original is ' + st + (' (candidate moved to ' + moved[0] + ')' if moved else '') + '; reconcile it before staging new outputs')
    h = _sha(raw)
    tabs = _tables(s)
    for it in tabs['media_staged'].values():
        if (isinstance(it, dict) and it.get('state') == 'awaiting_review' and it.get('ref_id') == ref['id']
                and it.get('hash') == h and it.get('destination') == dest and it.get('kind') == kind):
            return dict(status='awaiting_review', id=it['id'], already_staged=True, item=_item_row(it))
    obj = store.put(raw)
    at = time.time()
    sid = 'mst-' + uid()[:10]
    with store.edit({'media_stage': dest[-80:]}, 'controller', acquire=True) as now:
        staged = now.setdefault('media_staged', {})
        if not isinstance(staged, dict):
            raise ValueError('media_staged state is not a mapping')
        if len(staged) >= MAX_STAGED:
            for k in sorted((k for k, it in staged.items() if isinstance(it, dict) and it.get('state') in ('installed', 'declined', 'stale')),
                            key=lambda k: staged[k].get('updated') or staged[k].get('created') or 0):
                staged.pop(k, None)
                if len(staged) < MAX_STAGED:
                    break
        require(len(staged) < MAX_STAGED, 'Too many staged media items; review or clear older ones first')
        item = dict(id=sid, created=at, updated=at, ref_id=ref['id'], ref_hash=ref['sha256'], kind=kind, name=name,
                    destination=dest, type=_ext(dest), hash=h, bytes=len(raw), note=note, state='awaiting_review',
                    review=None, installed=None, reason=None, audit=[])
        _audit(item, actor, 'staged', f"{kind} {name} · {len(raw)} bytes · sha256 {h[:12]}… → {dest} (awaiting operator review)", at)
        staged[sid] = item
        r = (now.get('media_refs') or {}).get(ref['id'])
        if isinstance(r, dict):
            used = list(r.get('used_by') or [])
            if sid not in used:
                used.append(sid)
            r['used_by'] = used[-24:]
        row = _item_row(item)
    return dict(status='awaiting_review', id=sid, already_staged=False, item=row,
                note='Staged by content hash for operator review; nothing was written into the project tree or uploaded.')


def stage_preview(store, s, ref_id, raw, *, destination, name=None, note='', actor='operator'):
    return stage_output(store, s, ref_id, raw, destination=destination, kind='preview', name=name, note=note, actor=actor)


def stage_export(store, s, ref_id, raw, *, destination, name=None, note='', actor='operator'):
    return stage_output(store, s, ref_id, raw, destination=destination, kind='export', name=name, note=note, actor=actor)


def review_staged(store, sid, decision='approved', *, note='', actor='operator'):
    """Operator-only review of a staged preview/export: approved installs exact bytes; declined discards.

    A changed or missing referenced original makes the item stale: nothing is installed and a fresh
    reference + staging is required. Existing destination files are never overwritten.
    """
    require(actor == 'operator', 'Only the operator can review a staged media output')
    require(decision in ('approved', 'declined'), "decision must be 'approved' or 'declined'")
    note = safe(str(note or '').strip())[:MAX_NOTE]
    s = store.read()
    item = _find_staged(s, sid)
    if item.get('state') != 'awaiting_review':
        return dict(status='not_ready', id=item.get('id'), item=_item_row(item), reason='No staged media output is awaiting review')
    at = time.time()
    if decision == 'declined':
        with store.edit({'media_review': item['id']}, 'operator', acquire=True) as now:
            it = now['media_staged'][item['id']]
            if it.get('state') == 'awaiting_review':
                it.update(state='declined', reason=('Review declined' + (': ' + note if note else '')), updated=at,
                          review=dict(actor='operator', at=at, decision='declined', note=note))
                _audit(it, 'operator', 'review declined', (note or 'staged media output discarded')[:200], at)
            row = _item_row(it)
        return dict(status='declined', id=item['id'], item=row)
    # approved: verify reference original still current, staged object intact and destination free
    try:
        ref = _find_ref(s, item.get('ref_id'))
    except ValueError:
        return _mark_stale(store, item['id'], 'The referenced original record is no longer available', at)
    if ref.get('state') == 'revoked':
        return _mark_stale(store, item['id'], 'The external media grant for this original was revoked', at)
    repo = _repo(s)
    st, moved, cur = _ref_state(ref, repo)
    if st != 'current' or ref.get('sha256') != item.get('ref_hash'):
        return _mark_stale(store, item['id'], 'The referenced original is ' + st + ' since staging'
                           + (' (moved to ' + moved[0] + ')' if moved else '') + '; re-reference and stage again', at)
    try:
        raw = store.get(item['hash'])
    except (KeyError, OSError, ValueError):
        return _mark_stale(store, item['id'], 'The staged object is unavailable or corrupt', at)
    if _sha(raw) != item.get('hash') or len(raw) != item.get('bytes'):
        return _mark_stale(store, item['id'], 'The staged object failed its hash check', at)
    dest_rel = _safe_rel(item['destination'], 'destination', OUTPUT_TYPES)
    dest = _project_file(repo, dest_rel)
    if dest.exists():
        with store.edit({'media_review_block': item['id']}, 'operator', acquire=True) as now:
            it = now['media_staged'][item['id']]
            if it.get('state') == 'awaiting_review':
                _audit(it, 'operator', 'review blocked', 'destination already exists: ' + dest_rel + '; nothing was overwritten', at)
            row = _item_row(it)
        return dict(status='occupied', id=item['id'], destination=dest_rel, item=row,
                    reason='The destination already exists; nothing is overwritten or merged')
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, 'xb') as f:
            f.write(raw)
        if _sha(dest.read_bytes()) != item['hash']:
            raise OSError('Written preview/export failed hash verification')
    except (OSError, ValueError) as exc:
        return dict(status='failed', id=item['id'], reason=('Installing the staged media output failed: ' + type(exc).__name__ + ': ' + str(exc))[:240])
    with store.edit({'media_review': item['id']}, 'operator', acquire=True) as now:
        it = now['media_staged'][item['id']]
        if it.get('state') == 'awaiting_review':
            it.update(state='installed', updated=at, reason=('Review approved' + (': ' + note if note else '')),
                      review=dict(actor='operator', at=at, decision='approved', note=note),
                      installed=dict(destination=dest_rel, hash=item['hash'], bytes=item['bytes'], at=at, actor='operator'))
            _audit(it, 'operator', 'review approved', 'installed ' + dest_rel + ' · ' + str(item['bytes']) + ' bytes · sha256 ' + item['hash'][:12] + '…' + (' · ' + note if note else ''), at)
        row = _item_row(it)
    return dict(status='installed', id=item['id'], destination=dest_rel, installed=row.get('installed'), item=row)


def _mark_stale(store, sid, reason, at):
    with store.edit({'media_review_stale': sid}, 'operator', acquire=True) as now:
        it = now['media_staged'][sid]
        if it.get('state') == 'awaiting_review':
            it.update(state='stale', updated=at, reason=str(reason)[:300], review=dict(actor='operator', at=at, decision='blocked', note=str(reason)[:300]))
            _audit(it, 'operator', 'review blocked', str(reason)[:240], at)
        row = _item_row(it)
    return dict(status='stale', id=sid, item=row, reason=str(reason)[:300])


# ---------------------------------------------------------------- read-only summaries

def summary(store, s, limit=12):
    """Bounded read-only media workflow view: originals in place with detected states + staged outputs."""
    require(type(limit) is int and 1 <= limit <= 50, 'limit must be 1-50')
    check = check_refs(store, s)
    tabs = _tables(s)
    items = sorted(tabs['media_staged'].values(), key=lambda it: it.get('created') or 0, reverse=True)
    counts = {}
    for it in items:
        counts[it.get('state')] = counts.get(it.get('state'), 0) + 1
    order = {'awaiting_review': 0, 'stale': 1, 'installed': 2, 'declined': 3}
    items = sorted(items, key=lambda it: (order.get(it.get('state'), 9), -(it.get('updated') or it.get('created') or 0)))
    return dict(revision=digest(s['snapshot']), generated=time.time(), refs=check['refs'], counts=check['counts'],
                staged=[_item_row(it) for it in items[:limit]], staged_total=len(items), staged_counts=counts,
                truncated=len(items) > limit,
                grants=len([g for g in tabs['media_grants'].values() if isinstance(g, dict) and not g.get('revoked')]),
                totals=dict(refs=len(check['refs']), current=check['counts'].get('current', 0), changed=check['counts'].get('changed', 0),
                            missing=check['counts'].get('missing', 0), awaiting_review=counts.get('awaiting_review', 0),
                            installed=counts.get('installed', 0), declined=counts.get('declined', 0), stale=counts.get('stale', 0)),
                note=('Local-first media workflow: approved originals are referenced in place (project-scoped or explicitly granted '
                      'external inputs); nothing is uploaded to any hosted service, sent to a multimodal model or sent through a live '
                      'integration. Previews/exports are staged locally by hash and installed only after operator review; changed or '
                      'moved originals are detected and never auto-relinked or silently installed.'))


def describe(view):
    require(isinstance(view, dict) and isinstance(view.get('totals'), dict) and 'refs' in view, 'Supply a media workflow summary')
    t = view['totals']
    lines = ['Local media workflow · input snapshot ' + str(view.get('revision', ''))[:12],
             f"{t.get('refs', 0)} referenced original(s) · {t.get('current', 0)} current · {t.get('changed', 0)} changed · {t.get('missing', 0)} missing · "
             f"{t.get('awaiting_review', 0)} preview/export(s) awaiting review · {t.get('installed', 0)} installed"]
    for r in view.get('refs', [])[:16]:
        lines.append(f"Original {r['id']} · {r['scope']} · {r['path']} · {r['type']} · {r['bytes']} bytes · {r['state']}"
                     + (' · moved candidate: ' + ', '.join(r['moved_to']) if r.get('moved_to') else ''))
    for it in view.get('staged', [])[:12]:
        lines.append(f"Staged {it['id']} · {it['kind']} {it['name']} · {it['bytes']} bytes · sha256 {str(it.get('hash'))[:12]}… → {it['destination']} · {it['state']}"
                     + (' · original ref ' + str(it.get('ref_id')) if it.get('ref_id') else ''))
        if it.get('reason'):
            lines.append('  ' + str(it['reason'])[:200])
    return '\n'.join(lines + [str(view.get('note') or '')])


def get(store, s, ident):
    """Bounded detail for one media reference or staged item (read-only)."""
    tabs = _tables(s)
    if isinstance(ident, str) and (ident in tabs['media_refs'] or ident.startswith('mref-') or ident.startswith('mst-')):
        if ident.startswith('mst-') or ident in tabs['media_staged'] or any(k.startswith(ident) for k in tabs['media_staged']):
            return dict(kind='staged', item=_item_row(_find_staged(s, ident), include_audit=True))
        ref = _find_ref(s, ident)
        st, moved, cur = _ref_state(ref, _repo_or_none(s))
        row = _row(ref, st, moved, cur)
        row['kind'] = 'reference'
        row['terms_digest'] = (ref.get('approved') or {}).get('terms_digest')
        grants = [dict(g) for g in tabs['media_grants'].values() if isinstance(g, dict) and g.get('path') == ref.get('path') and not g.get('revoked')]
        row['grants'] = grants[:4]
        return row
    raise ValueError('Unknown media reference or staged id')
