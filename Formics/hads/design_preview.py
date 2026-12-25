"""Read-only Design file preview resolution for recorded project content.

Resolves a natural operator/lead request (e.g. "show me the sprite sheet", "bring up the design
document", "show me the intro movie") or an explicit project-relative path / opaque preview ref to
one recorded candidate from the snapshot: task stages, pending/decided reviews, approved/earlier
design section versions, concept attachments, staged/approved asset items and design sections.
It never lists the filesystem, never accepts absolute paths or parent-directory traversal, never
executes/renders active content, never approves/replaces/installs anything and never writes state.

Slices:
  * ``catalog(store, s)``: bounded public candidate metadata only (opaque refs, project-relative
    paths, kind/state/provenance/revision; no bytes, no absolute local paths, no hashes).
  * ``resolve(store, s, query=None, *, path=None, ref=None, kind=None, repo=None, revision=None,
    limit=12)``: one clear exact/named match wins; close/multiple matches return ``ambiguous`` with
    ranked candidates; unknown matches return ``missing``; an old opaque ref, mismatched snapshot
    revision or unavailable/corrupt content object returns ``stale``; absolute/traversal/path
    outside the project, or a binding mismatch, returns ``outside_project``. Every call revalidates
    the snapshot revision, project binding and (when a store is supplied) the selected content
    object's availability/digest before claiming a resolved preview.
  * ``preview(store, s, ref=None, *, query=None, path=None, kind=None, repo=None, revision=None,
    offset=0, limit=80, max_text_bytes=MAX_TEXT_BYTES, max_media_bytes=MAX_MEDIA_BYTES)``: resolves
    then returns the public candidate plus bounded content/metadata. Text/Markdown/code is paged by
    line (UTF-8 text, byte-bounded prefix; truncated/large sources labelled). Images return format,
    byte size and parsed dimensions where local metadata allows (PNG/GIF/JPEG/BMP headers), never
    raw binary. Audio/video return metadata plus a playback descriptor for a deliberate operator
    Open/Play action; inline playback is not offered. Unknown binary formats return metadata only
    (status ``unsupported``). Raw bytes are never part of this MCP-facing result.
  * ``load_media(store, s, ref, *, revision=None, repo=None, max_bytes=MAX_MEDIA_BYTES)``: UI-only
    bounded byte loader for the deliberate local viewer/Play action (and Tk PNG/GIF display).
    Never expose its ``bytes`` through MCP; over-bound media returns ``too_large`` metadata only.
  * ``describe(result, limit=...)``: bounded plain-text description for operator/console use.

Provenance/state: every descriptor labels ``candidate`` (staged/pending review, unverified task or
unapproved asset) vs ``accepted`` (verified/accepted revision, current or earlier), and carries
``sources``/``provenance``, task/review/section/version identifiers. Preview browsing is separate
from approving, replacing, installing or playing; audio/video playback and local viewer opening
are deliberate UI actions only (see design_preview_ui.py), never automatic and never through a
model/lead call.

Explicitly deferred: cloud/remote URLs and deployment tooling, HTML/web rendering engines, Markdown
layout rendering, video/audio transcoding or waveform decoding, EXIF/ICC and SVG rasterization,
Office/PDF/archive/3D previews, reading live project-folder files outside the content store,
filesystem globbing/wildcards, search ranking beyond bounded token/alias matching, language-model
intent parsing, and any edit/approval/install action. Object stores expose whole-object ``get``;
byte-size bounds apply to returned content and to media loading in ``load_media``/UI.
"""
import copy
import posixpath
import re
import struct

from . import design
from .workspace import digest, require

KINDS = ('text', 'markdown', 'code', 'image', 'audio', 'video')
FORMATS = {
    'markdown': ('md', 'markdown', 'mdown', 'mkd'),
    'code': ('py', 'pyw', 'js', 'mjs', 'cjs', 'jsx', 'ts', 'tsx', 'cs', 'csproj', 'go', 'java', 'kt', 'kts',
             'c', 'h', 'cc', 'cpp', 'cxx', 'hpp', 'hh', 'hxx', 'rs', 'gd', 'gdshader', 'gdshaderinc', 'glsl',
             'vert', 'frag', 'geom', 'comp', 'hlsl', 'fx', 'wgsl', 'xml', 'html', 'htm', 'css', 'scss',
             'json', 'yaml', 'yml', 'toml', 'ini', 'cfg', 'gradle', 'sh', 'bat', 'ps1', 'sql', 'proto',
             'graphql', 'gql', 'sln', 'csproj', 'gdshaderinc'),
    'text': ('txt', 'log', 'csv', 'tsv', 'rst', 'adoc', 'license', 'readme', 'nfo'),
    'image': ('png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg', 'tga', 'ico', 'tif', 'tiff', 'exr', 'hdr'),
    'audio': ('mp3', 'wav', 'ogg', 'flac', 'm4a', 'aac', 'opus', 'wma', 'aiff', 'aif', 'mid', 'midi'),
    'video': ('mp4', 'webm', 'mov', 'mkv', 'avi', 'ogv', 'm4v', 'mpg', 'mpeg', 'wmv', 'flv'),
}
EXT_KIND = {ext: kind for kind, exts in FORMATS.items() for ext in exts}
KIND_ALIASES = {
    'text': {'text', 'note', 'notes', 'txt', 'plain'},
    'markdown': {'markdown', 'md', 'document', 'doc', 'docs', 'design', 'spec', 'readme', 'notes'},
    'code': {'code', 'source', 'script', 'program', 'file'},
    'image': {'image', 'img', 'picture', 'pic', 'photo', 'sprite', 'sprites', 'spritesheet', 'sheet',
              'art', 'artwork', 'texture', 'concept', 'png', 'gif', 'bitmap'},
    'audio': {'audio', 'sound', 'music', 'track', 'song', 'sfx', 'voice', 'wav', 'ogg', 'mp3'},
    'video': {'video', 'movie', 'film', 'clip', 'animation', 'cutscene', 'cinematic', 'mp4', 'webm'},
}
STOPWORDS = frozenset((
    'show', 'me', 'the', 'a', 'an', 'bring', 'up', 'please', 'open', 'preview', 'view', 'display',
    'of', 'for', 'to', 'my', 'this', 'that', 'can', 'you', 'i', 'want', 'see', 'look', 'at', 'pull',
    'file', 'files', 'get', 'find', 'let', 'us', 'we', 'need', 'would', 'like', 'could', 'with',
    'from', 'in', 'on', 'it', 'its', 'some', 'one', 'into', 'as', 'is', 'are', 'be', 'have', 'has',
    'do', 'does', 'now', 'again', 'here', 'there', 'what', 'where', 'which', 'about', 'print',
))
MAX_CANDIDATES = 240
MAX_QUERY = 400
MAX_TEXT_BYTES = 65536
MAX_TEXT_LINES = 400
MAX_TEXT_PAGE = 400
MAX_MEDIA_BYTES = 16 * 1024 * 1024
MAX_DESCRIBE = 4000
NOTE = ('Read-only Design preview resolution over recorded snapshot data only. Preview browsing is '
        'separate from approving, replacing, installing or playing; content is rendered inert and '
        'raw binary/unrestricted local paths never leave this module.')


# ---------------------------------------------------------------- paths / text helpers

def _clean(path):
    return str(path or '').replace('\\', '/')


def _safe_rel(path):
    """Project-relative normalized path, or None for absolute/traversal/unsafe paths."""
    p = _clean(path).strip().strip('"\'')
    if not p or p.startswith('/') or p.startswith('//') or re.match(r'^[A-Za-z]:/', p) or p.startswith('~'):
        return None
    while p.startswith('./'):
        p = p[2:]
    parts = [x for x in p.split('/') if x not in ('', '.')]
    if not parts or any(x == '..' for x in parts):
        return None
    return '/'.join(parts)


def _outside(raw):
    """True for absolute, drive/UNC, home or parent-traversal-looking references."""
    text = str(raw or '').strip().strip('"\'')
    if not text:
        return False
    parts = [text] + re.split(r'\s+', text)
    for part in parts:
        p = _clean(part)
        if not p:
            continue
        if p.startswith('/') or p.startswith('//') or p.startswith('~') or re.match(r'^[A-Za-z]:/', p):
            return True
        if any(seg == '..' for seg in p.split('/')):
            return True
    return False


def _ext(path):
    name = _clean(path).rsplit('/', 1)[-1]
    return name.rsplit('.', 1)[-1].lower() if '.' in name else ''


def _stem(path):
    name = _clean(path).rsplit('/', 1)[-1]
    return name.rsplit('.', 1)[0] if '.' in name else name


def _basename(path):
    return _clean(path).rsplit('/', 1)[-1]


def _classify(path):
    ext = _ext(path) or 'bin'
    return EXT_KIND.get(ext, 'binary'), ext


def _text_key(text):
    return ' '.join(str(text or '').strip().strip('"\'').split()).casefold()


def _tokens(text):
    spaced = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', str(text or ''))
    return {t.lower() for t in re.findall(r'[A-Za-z0-9]+', spaced) if t}


def _tmatch(token, tokens):
    t = token.lower()
    if t in tokens:
        return True
    for cand in (t[:-1] if len(t) > 3 and t.endswith('s') else None,
                 t[:-2] if len(t) > 4 and t.endswith('es') else None,
                 t + 's', t + 'es'):
        if cand and cand in tokens:
            return True
    return False


def _revision(s):
    snap = s.get('snapshot') if isinstance(s, dict) else None
    return digest(snap if isinstance(snap, dict) else {})


def _valid_hash(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[a-f0-9]{64}', value))


# ---------------------------------------------------------------- catalog

def _collect(store, s):
    """Build merged internal candidates from tasks, reviews, design, assets and attachments."""
    tasks = s.get('tasks') if isinstance(s.get('tasks'), dict) else {}
    tasks = {k: v for k, v in tasks.items() if isinstance(v, dict)}
    rev = _revision(s)
    merged = {}
    recorded_files = set()

    def add(group, key, *, source, provenance, path=None, object_hash=None, kind=None, format=None,
            name=None, title=None, state='candidate', current=False, task=None, review=None,
            section=None, version=None, job=None, bytes_=None):
        if not isinstance(object_hash, str) or not object_hash:
            return
        rel = None
        if path is not None:
            rel = _safe_rel(path)
            if rel is None:
                return
            recorded_files.add(rel.casefold())
            kind, ext = _classify(rel)
            format = ext
            name = name or _stem(rel)
            title = title or _basename(rel)
        kind = kind or 'markdown'
        format = format or ('md' if kind == 'markdown' else 'bin')
        name = name or title or (section or 'preview')
        title = title or name
        if not isinstance(object_hash, str) or not object_hash:
            return
        gkey = (group, key) if rel is None else ('file', rel.casefold(), object_hash)
        cur = merged.get(gkey)
        row = dict(source=source, provenance=provenance, path=rel, object_hash=object_hash,
                   kind=kind, format=format, name=str(name)[:120], title=str(title)[:200],
                   state=state, current=bool(current), task=task, review=review, section=section,
                   version=version, job=job, bytes=bytes_)
        if cur is None:
            row['sources'] = [source]
            row['provenance'] = [provenance]
            merged[gkey] = row
            return
        if source not in cur['sources']:
            cur['sources'].append(source)
        if provenance not in cur['provenance']:
            cur['provenance'].append(provenance)
        # Accepted bytes win over a staged/pending label for the same content object.
        if row['state'] == 'accepted' and cur['state'] != 'accepted':
            cur['state'] = 'accepted'
            cur['current'] = row['current']
        elif row['state'] == 'accepted' and cur['state'] == 'accepted':
            cur['current'] = cur['current'] or row['current']
        for field in ('task', 'review', 'section', 'version', 'job'):
            if cur.get(field) is None and row.get(field) is not None:
                cur[field] = row[field]
        if cur.get('title') == cur.get('name') and row.get('title') and row['title'] != row['name']:
            cur['title'] = row['title']
        if cur.get('bytes') is None and row.get('bytes') is not None:
            cur['bytes'] = row['bytes']

    # Tasks: recorded staged candidate content; verified tasks are accepted/current.
    for tid in sorted(tasks):
        t = tasks[tid]
        path = t.get('path')
        stage = t.get('stage')
        if not isinstance(path, str) or not path:
            continue
        rel = _safe_rel(path)
        if rel is not None:
            recorded_files.add(rel.casefold())
        if rel is None or not isinstance(stage, str) or not stage:
            continue
        accepted = t.get('status') == 'verified'
        add('file', rel, source='task', provenance='task ' + tid + ' staged content (' + str(t.get('status') or 'unknown') + ')',
            path=rel, object_hash=stage, state='accepted' if accepted else 'candidate', current=accepted,
            task=tid, title=_basename(rel), name=_stem(rel))

    # Reviews: pending/approved staged candidate or accepted review item.
    reviews = s.get('reviews') if isinstance(s.get('reviews'), dict) else {}
    for rid in sorted(reviews):
        r = reviews[rid]
        if not isinstance(r, dict) or not r.get('stage'):
            continue
        decision = str(r.get('decision') or 'pending').lower()
        if decision in ('declined', 'rejected', 'withdrawn', 'cancelled'):
            continue
        path = r.get('path') or (tasks.get(r.get('task'), {}).get('path') if isinstance(tasks.get(r.get('task')), dict) else None)
        if not isinstance(path, str) or _safe_rel(path) is None:
            continue
        accepted = decision in ('approved', 'accepted')
        add('file', _safe_rel(path), source='review', provenance='review ' + rid + ' (' + decision + ')',
            path=path, object_hash=r['stage'], state='accepted' if accepted else 'candidate',
            current=accepted, task=r.get('task'), review=rid, title=_basename(path), name=_stem(path))

    # Design section versions: all recorded approved versions; current live ones are accepted/current.
    d = design.view(s)
    live = design.current(s)
    sections = d.get('sections') if isinstance(d.get('sections'), dict) else {}
    for sec in sorted(sections):
        x = sections[sec]
        if not isinstance(x, dict):
            continue
        versions = [v for v in (x.get('versions') or []) if isinstance(v, dict) and _valid_hash(v.get('hash'))]
        for v in versions[-16:]:
            ver = v.get('version')
            is_live = sec in live and live.get(sec) == ver
            add('design', sec + ':' + str(ver), source='design',
                provenance='design section ' + sec + '@v' + str(ver) + (' (current)' if is_live else ''),
                object_hash=v['hash'], kind='markdown', format='md', section=sec, version=ver,
                name=sec, title=str(v.get('title') or sec)[:200], state='accepted', current=is_live)
    # Concept attachments on design sections (approved concept art; not pending proposals).
    attachments = d.get('attachments') if isinstance(d.get('attachments'), dict) else {}
    for sec in sorted(attachments):
        items = attachments[sec] if isinstance(attachments[sec], (list, tuple)) else []
        for idx, att in enumerate(items[:16]):
            if isinstance(att, dict):
                h = att.get('hash')
                atype = str(att.get('type') or '').lower()
                jid = str(att.get('job') or '') or None
            elif isinstance(att, str):
                h, atype, jid = att, '', None
            else:
                continue
            if not _valid_hash(h):
                continue
            kind = EXT_KIND.get(atype, 'image')
            fmt = atype or ('png' if kind == 'image' else 'bin')
            is_live = sec in live
            sec_row = sections.get(sec) if isinstance(sections.get(sec), dict) else {}
            sec_versions = [v for v in (sec_row.get('versions') or []) if isinstance(v, dict)]
            sec_version = live.get(sec) if is_live else (sec_versions[-1].get('version') if sec_versions else None)
            add('attachment', sec + ':' + h, source='design-attachment',
                provenance='design attachment ' + sec + ' #' + str(idx + 1) + (' (live section)' if is_live else ' (earlier/retired section)'),
                object_hash=h, kind=kind if kind in KINDS else 'image', format=fmt, section=sec,
                version=sec_version, name=sec + ' concept art', title=sec + ' concept art', state='accepted',
                current=is_live, job=jid)

    # Asset items: approved outputs accepted; pending items candidate; declined/rejected skipped.
    assets = s.get('assets') if isinstance(s.get('assets'), dict) else {}
    items = assets.get('items') if isinstance(assets.get('items'), dict) else {}
    jobs = assets.get('jobs') if isinstance(assets.get('jobs'), dict) else {}
    for iid in sorted(items):
        item = items[iid]
        if not isinstance(item, dict):
            continue
        decision = str(item.get('decision') or 'pending').lower()
        if decision in ('declined', 'rejected', 'superseded', 'cancelled'):
            continue
        job = jobs.get(item.get('job')) if isinstance(jobs.get(item.get('job')), dict) else {}
        target = item.get('target') if isinstance(item.get('target'), dict) else {}
        jtarget = job.get('target') if isinstance(job.get('target'), dict) else {}
        path = item.get('path') or target.get('path') or jtarget.get('path')
        h = item.get('hash')
        if not _valid_hash(h):
            continue
        accepted = decision in ('approved', 'accepted')
        if isinstance(path, str) and _safe_rel(path) is not None:
            rel = _safe_rel(path)
            add('file', rel, source='asset', provenance='asset item ' + iid + ' (' + decision + ', job ' + str(item.get('job') or '') + ')',
                path=rel, object_hash=h, state='accepted' if accepted else 'candidate', current=accepted,
                job=item.get('job'), task=job.get('assignment'), title=_basename(rel), name=_stem(rel))
        else:
            # No recorded project path: descriptor only (no invented relative path), kind from target ext if any.
            kind = 'image'
            fmt = 'png'
            p = jtarget.get('path') if isinstance(jtarget.get('path'), str) else ''
            if p:
                kind, fmt = _classify(p)
                if kind == 'binary':
                    kind = 'image'
            add('asset', iid, source='asset', provenance='asset item ' + iid + ' (' + decision + ', job ' + str(item.get('job') or '') + ')',
                object_hash=h, kind=kind, format=fmt, name='asset ' + iid,
                title='asset ' + iid + (' result' if not accepted else ' approved output'), state='accepted' if accepted else 'candidate',
                current=accepted, job=item.get('job'), task=job.get('assignment'))
    return list(merged.values()), recorded_files


def _decorate(candidates, s, rev):
    out = []
    for idx, c in enumerate(sorted(candidates, key=lambda x: (
            x.get('path') or '~' + str(x.get('section') or '') + ':' + str(x.get('version') or ''),
            x['kind'], x['name'], x['state'], x['object_hash']))):
        c = dict(c)
        c['revision'] = rev
        ident = '|'.join([str(s.get('id') or ''), str(c.get('path') or ''), str(c.get('section') or ''),
                          str(c.get('version') or ''), str(c.get('review') or ''), c['object_hash'],
                          c['state'], str(c.get('task') or ''), str(idx)])
        c['ref'] = 'pv:' + rev[:12] + ':' + digest(ident)[:16]
        c['accepted'] = c['state'] == 'accepted'
        c['current'] = bool(c.get('current')) and c['accepted']
        if c['accepted']:
            label = 'Accepted · current' if c['current'] else 'Accepted · earlier revision'
        else:
            label = 'Candidate (staged)'
        c['state_label'] = label
        where = c.get('path') or (('design ' + str(c['section']) + '@v' + str(c['version'])) if c.get('section') else 'staged output')
        c['label'] = (label + ' · ' + str(c['title']))[:240]
        c['where'] = where
        out.append(c)
    return out


def _public(c):
    return dict(
        ref=c['ref'], kind=c['kind'], format=c['format'], name=c['name'], title=c['title'],
        path=c.get('path'), state=c['state'], state_label=c['state_label'], accepted=c['accepted'],
        staged=not c['accepted'], current=c['current'], source=c['source'], sources=list(c.get('sources') or [c['source']]),
        provenance=list(c.get('provenance') or []), task=c.get('task'), review=c.get('review'),
        section=c.get('section'), version=c.get('version'), job=c.get('job'), revision=c['revision'],
        label=c['label'], where=c['where'], object_id='obj:' + c['object_hash'][:12],
        bytes=c.get('bytes'))


def catalog(store=None, s=None):
    """Bounded public list of previewable candidates (opaque refs + metadata only; no bytes)."""
    if s is None and isinstance(store, dict):
        store, s = None, store
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    rev = _revision(s)
    raw, recorded = _collect(store, s)
    decorated = _decorate(raw, s, rev)
    rows = [_public(c) for c in decorated[:MAX_CANDIDATES]]
    return dict(kind='design_preview_catalog', status='ok', revision=rev, project=s.get('id'),
                candidates=rows, count=len(rows), total=len(decorated), truncated=len(decorated) > len(rows),
                read_only=True, note=NOTE)


# ---------------------------------------------------------------- resolution

def _binding(s, repo):
    state_repo = ((s.get('binding') or {}).get('repo') if isinstance(s.get('binding'), dict) else None)
    if not isinstance(state_repo, str) or not state_repo.strip():
        return False, 'Ledger snapshot has no recorded project binding; previews are project-scoped only.'
    if repo is not None:
        if not isinstance(repo, str) or not repo.strip():
            raise ValueError('repo must be a non-empty project folder when supplied')
        a = _clean(repo).rstrip('/').casefold()
        b = _clean(state_repo).rstrip('/').casefold()
        if a != b:
            return False, 'Supplied repository does not match the ledger project binding; previews are scoped to the bound project.'
    return True, ''


def _probe(store, h):
    """True/False object availability+digest, None when no store supplied."""
    if store is None:
        return None
    try:
        raw = store.get(h)
    except Exception:
        return False
    if isinstance(raw, str):
        raw = raw.encode('utf8', 'surrogatepass')
    if not isinstance(raw, (bytes, bytearray)):
        return False
    try:
        return digest(bytes(raw)) == h
    except Exception:
        return False


def resolve(store=None, s=None, query=None, *, path=None, ref=None, kind=None, repo=None,
            revision=None, limit=12):
    """Resolve a natural query / explicit project-relative path / opaque ref to one preview candidate."""
    if s is None and isinstance(store, dict):
        store, s = None, store
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    require(type(limit) is int and 1 <= limit <= 24, 'limit must be an integer from 1 to 24')
    if kind is not None:
        require(kind in KINDS, 'kind must be one of: ' + ', '.join(KINDS))
    if query is not None:
        require(isinstance(query, str) and 0 < len(query) <= MAX_QUERY, 'query must be 1-400 characters')
        query = query.strip()
    if path is not None:
        require(isinstance(path, str) and 0 < len(path) <= MAX_QUERY, 'path must be 1-400 characters')
        path = path.strip()
    if ref is not None:
        require(isinstance(ref, str) and 0 < len(ref) <= 120, 'ref must be 1-120 characters')
        ref = ref.strip()
    require(ref is not None or path is not None or query, 'Supply a query, a project-relative path or a preview ref')
    if revision is not None:
        require(isinstance(revision, str) and 0 < len(revision) <= 80, 'revision must be 1-80 characters')
    rev = _revision(s)
    base = dict(kind='design_preview_resolve', revision=rev, expected_revision=revision, project=s.get('id'),
                query=query, path=path, ref=ref, kind_filter=kind, candidates=[], candidate=None,
                reason='', read_only=True, note=NOTE)

    def fail(status, reason, candidates=None, candidate=None):
        out = dict(base, status=status, reason=reason, candidates=candidates or [], candidate=candidate)
        return out

    ok, why = _binding(s, repo)
    if not ok:
        return fail('outside_project', why)
    if revision is not None and revision != rev:
        return fail('stale', 'Snapshot revision changed since the preview request; resolve again against the current ledger revision.')
    raw, recorded = _collect(store, s)
    decorated = _decorate(raw, s, rev)
    if ref is not None:
        m = re.fullmatch(r'pv:([a-f0-9]{12}):([a-f0-9]{16})', ref)
        if not m:
            return fail('missing', 'Unknown or malformed preview reference.')
        if m.group(1) != rev[:12]:
            return fail('stale', 'Snapshot revision changed since this preview reference was issued; resolve again.')
        c = next((x for x in decorated if x['ref'] == ref), None)
        if c is None:
            return fail('stale', 'Preview reference no longer matches any recorded candidate at this revision; resolve again.')
        pub = _public(c)
        if kind is not None and c['kind'] != kind:
            return fail('missing', 'Preview reference has kind ' + c['kind'] + ', not the requested kind ' + kind + '.')
        available = _probe(store, c['object_hash'])
        if available is False:
            return fail('stale', 'Recorded content object is unavailable or corrupt in the content store; refresh or re-review.', candidates=[pub], candidate=pub)
        return dict(base, status='resolved', candidate=pub, candidates=[pub])

    if path is not None:
        if _outside(path):
            return fail('outside_project', 'Reference is absolute or escapes the project; only recorded project-relative content can be previewed.')
        rel = _safe_rel(path)
        if rel is None:
            return fail('outside_project', 'Reference is outside the project scope; only recorded project-relative content can be previewed.')
        want = rel.casefold()
        matches = [c for c in decorated if (c.get('path') or '').casefold() == want]
        if kind is not None:
            matches = [c for c in matches if c['kind'] == kind]
        if not matches:
            reason = ('No recorded staged or accepted previewable content exists for this project path.'
                      if want in recorded else 'No recorded file or candidate matches this project-relative path.')
            return fail('missing', reason)
        pubs = [_public(c) for c in matches[:limit]]
        if len(matches) == 1:
            c = matches[0]
            pub = pubs[0]
            if _probe(store, c['object_hash']) is False:
                return fail('stale', 'Recorded content object is unavailable or corrupt in the content store; refresh or re-review.', candidates=[pub], candidate=pub)
            return dict(base, status='resolved', candidate=pub, candidates=[pub])
        reason = 'Multiple recorded revisions/states match this path (' + str(len(matches)) + '); choose a candidate or review the accepted revision.'
        return fail('ambiguous', reason, candidates=pubs)

    # Natural query.
    if _outside(query):
        return fail('outside_project', 'Reference is absolute or escapes the project; only recorded project-relative content can be previewed.')
    pool = [c for c in decorated if kind is None or c['kind'] == kind]
    if not pool:
        return fail('missing', 'No recorded previewable candidates match the requested kind.')
    qkey = _text_key(query)
    qpath_key = _text_key(_safe_rel(query) or query)
    exact = []
    for c in pool:
        names = {_text_key(c['name']), _text_key(c['title']), _text_key(c.get('path') or ''),
                 _text_key((c.get('path') or '').rsplit('/', 1)[-1]), _text_key(c.get('section') or '')}
        if c.get('version') is not None:
            names.add(_text_key(str(c['section']) + '@' + str(c['version'])))
        if (qkey and qkey in names) or (qpath_key and qpath_key in names):
            exact.append(c)
    if exact:
        pubs = [_public(c) for c in exact[:limit]]
        if len(exact) == 1:
            c = exact[0]
            pub = pubs[0]
            if _probe(store, c['object_hash']) is False:
                return fail('stale', 'Recorded content object is unavailable or corrupt in the content store; refresh or re-review.', candidates=[pub], candidate=pub)
            return dict(base, status='resolved', candidate=pub, candidates=[pub])
        return fail('ambiguous', 'Multiple recorded candidates exactly match this name (' + str(len(exact)) + '); choose one.', candidates=pubs)

    q_tokens = sorted({t for t in _tokens(query) if t not in STOPWORDS and len(t) > 1 or t.isdigit()})
    if not q_tokens:
        return fail('missing', 'Query has no distinctive words to match a recorded preview candidate.')
    scored = []
    for c in pool:
        title_tokens = _tokens(c['title'] + ' ' + c['name'] + ' ' + str(c.get('section') or ''))
        path_tokens = _tokens(c.get('path') or '')
        alias_tokens = set(KIND_ALIASES.get(c['kind'], set())) | {c['format']}
        score, matched = 0, 0
        for q in q_tokens:
            if _tmatch(q, title_tokens):
                score += 12
                matched += 1
            elif _tmatch(q, path_tokens):
                score += 8
                matched += 1
            elif _tmatch(q, alias_tokens):
                score += 6
                matched += 1
        if matched:
            if c['accepted']:
                score += 1          # tiny preference only between otherwise equal lexical matches
            scored.append((score, matched, c))
    if not scored:
        return fail('missing', 'No recorded design section, task stage, review, asset or attachment matches the requested words.')
    scored.sort(key=lambda x: (-x[0], -x[1], 0 if x[2]['accepted'] else 1, x[2].get('path') or '', x[2]['name'], x[2]['ref']))
    top = scored[0][0]
    second = scored[1][0] if len(scored) > 1 else 0
    if top >= 12 and (len(scored) == 1 or top - second >= 5):
        c = scored[0][2]
        pub = _public(c)
        if _probe(store, c['object_hash']) is False:
            return fail('stale', 'Recorded content object is unavailable or corrupt in the content store; refresh or re-review.', candidates=[pub], candidate=pub)
        # Keep other close alternatives visible only when genuinely close; unique match returns itself.
        return dict(base, status='resolved', candidate=pub, candidates=[pub])
    pubs = [_public(c) for _, _, c in scored[:limit]]
    return fail('ambiguous', 'Several recorded candidates could match the request; choose one (' + str(len(scored)) + ' candidate(s)).', candidates=pubs)


# ---------------------------------------------------------------- bounded content preview

def _int_arg(value, name, lo, hi):
    require(type(value) is int and lo <= value <= hi, name + ' must be an integer from ' + str(lo) + ' to ' + str(hi))
    return value


def _digest_bytes(raw):
    return digest(bytes(raw))


def _read_object(store, c):
    if store is None:
        return None, 'Object store not supplied: preview content cannot be read (metadata only is available).'
    try:
        raw = store.get(c['object_hash'])
    except Exception as exc:
        return None, 'Recorded content object is unavailable (' + type(exc).__name__ + '); refresh or re-review.'
    if isinstance(raw, str):
        raw = raw.encode('utf8', 'surrogatepass')
    if not isinstance(raw, (bytes, bytearray)):
        return None, 'Recorded content object is not bytes; preview is unavailable.'
    raw = bytes(raw)
    if _digest_bytes(raw) != c['object_hash']:
        return None, 'Recorded content object does not match its recorded digest; preserve it and re-review.'
    return raw, ''


def _image_dims(raw, fmt):
    try:
        if fmt == 'png' and len(raw) >= 24 and raw[:8] == b'\x89PNG\r\n\x1a\n':
            return struct.unpack('>II', raw[16:24])
        if fmt == 'gif' and len(raw) >= 10 and raw[:6] in (b'GIF87a', b'GIF89a'):
            return struct.unpack('<HH', raw[6:10])
        if fmt == 'bmp' and len(raw) >= 26 and raw[:2] == b'BM':
            w, h = struct.unpack('<ii', raw[18:26])
            return abs(w), abs(h)
        if fmt in ('jpg', 'jpeg') and raw[:2] == b'\xff\xd8':
            i = 2
            while i + 9 < len(raw):
                if raw[i] != 0xFF:
                    i += 1
                    continue
                marker = raw[i + 1]
                if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                if marker == 0xFF:
                    i += 1
                    continue
                seglen = struct.unpack('>H', raw[i + 2:i + 4])[0]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack('>HH', raw[i + 5:i + 9])
                    return w, h
                i += 2 + seglen
    except (struct.error, IndexError, ValueError):
        pass
    return None


def preview(store=None, s=None, ref=None, *, query=None, path=None, kind=None, repo=None,
            revision=None, offset=0, limit=80, max_text_bytes=MAX_TEXT_BYTES,
            max_media_bytes=MAX_MEDIA_BYTES):
    """Resolve a candidate and return a bounded public preview (text page or media metadata only)."""
    _int_arg(offset, 'offset', 0, 1000000)
    _int_arg(limit, 'limit', 1, MAX_TEXT_PAGE)
    _int_arg(max_text_bytes, 'max_text_bytes', 64, MAX_TEXT_BYTES)
    _int_arg(max_media_bytes, 'max_media_bytes', 1, MAX_MEDIA_BYTES)
    res = resolve(store, s, query, path=path, ref=ref, kind=kind, repo=repo, revision=revision)
    base = dict(kind='design_preview', read_only=True, revision=res['revision'], candidate=res.get('candidate'),
                candidates=res.get('candidates', []), preview=False, content=None, metadata=None,
                reason=res.get('reason', ''), note=NOTE)
    if res['status'] != 'resolved':
        return dict(base, status=res['status'])
    raw_catalog, _ = _collect(store, s)
    decorated = _decorate(raw_catalog, s, res['revision'])
    cand = next(c for c in decorated if c['ref'] == res['candidate']['ref'])
    pub = _public(cand)
    raw, why = _read_object(store, cand)
    if raw is None:
        return dict(base, status='unavailable' if store is None else 'stale', candidate=pub,
                    candidates=[pub], reason=why)
    meta = dict(pub)
    meta.update(bytes=len(raw), format=cand['format'])
    content_type = cand['kind'] if cand['kind'] in ('image', 'audio', 'video') else 'text'
    if cand['kind'] in ('text', 'markdown', 'code'):
        truncated = len(raw) > max_text_bytes
        text = raw[:max_text_bytes].decode('utf-8-sig', 'replace')
        lines = text.splitlines()
        total = len(lines)
        page = lines[offset:offset + limit]
        next_offset = offset + len(page) if offset + len(page) < total else None
        meta.update(total_lines=total, truncated=truncated, encoding='utf-8', byte_limit=max_text_bytes)
        content = dict(type='text', text='\n'.join(page), format=cand['format'], encoding='utf-8',
                       offset=offset, limit=limit, line_start=(offset + 1 if page else None),
                       lines_returned=len(page), total_lines=total, has_more=next_offset is not None,
                       next_offset=next_offset, truncated=truncated, byte_limit=max_text_bytes,
                       complete=(not truncated and next_offset is None),
                       note=('Text is decoded UTF-8 from recorded bytes and rendered inert; markdown is shown as text, not HTML.'
                             + (' Output is a byte-bounded prefix; later bytes were not read.' if truncated else '')))
        return dict(base, status='ok', preview=True, candidate=pub, candidates=[pub], metadata=meta, content=content)
    if cand['kind'] == 'image':
        over = len(raw) > max_media_bytes
        dims = None if over else _image_dims(raw, cand['format'])
        width, height = (dims if dims else (None, None))
        tinline = cand['format'] in ('png', 'gif')
        meta.update(width=width, height=height, truncated=over, inline_format=tinline)
        content = dict(type='image', format=cand['format'], width=width, height=height, bytes=len(raw),
                       truncated=over, inline_tk=('PhotoImage' if tinline else None),
                       viewer_note=('Open in local viewer is a deliberate operator action.' if over or not tinline
                                    else 'Tk PhotoImage can display this image inertly; a deliberate Open action can also use a local viewer.'))
        return dict(base, status='ok', preview=True, candidate=pub, candidates=[pub], metadata=meta, content=content)
    if cand['kind'] in ('audio', 'video'):
        over = len(raw) > max_media_bytes
        meta.update(truncated=over, duration_seconds=None)
        content = dict(type=cand['kind'], format=cand['format'], bytes=len(raw), truncated=over,
                       playback=dict(available=not over, inline=False, automatic=False,
                                     action=('Play with local media player' if not over else 'Too large for bounded local playback'),
                                     note=('Deliberate operator action only: a temporary local copy is opened in the system viewer/player; nothing plays automatically. '
                                           'Duration/waveform metadata is not decoded by this bounded preview.'
                                           + (' Object exceeds the ' + str(max_media_bytes) + '-byte media bound; not loaded.' if over else ''))))
        return dict(base, status='ok', preview=True, candidate=pub, candidates=[pub], metadata=meta, content=content)
    meta.update(truncated=False, inline_format=None)
    return dict(base, status='unsupported', preview=False, candidate=pub, candidates=[pub], metadata=meta,
                reason='No inline preview is available for .' + cand['format'] + ' files; metadata only.')


def load_media(store=None, s=None, ref=None, *, revision=None, repo=None, max_bytes=MAX_MEDIA_BYTES):
    """UI-only bounded raw byte loader for deliberate local viewer/play or Tk image display.

    Never expose the returned ``bytes`` through MCP/model output: use ``preview()`` for lead tools.
    Returns ``{status, candidate, format, kind, bytes?, bytes_len?, reason?}``; over-bound media
    returns ``status='too_large'`` without bytes.
    """
    _int_arg(max_bytes, 'max_bytes', 1, MAX_MEDIA_BYTES)
    res = resolve(store, s, ref=ref, revision=revision, repo=repo)
    if res['status'] != 'resolved':
        return dict(status=res['status'], candidate=res.get('candidate'), reason=res.get('reason', ''))
    raw_catalog, _ = _collect(store, s)
    decorated = _decorate(raw_catalog, s, _revision(s))
    c = next((x for x in decorated if x['ref'] == ref), None)
    if c is None:
        return dict(status='stale', candidate=res.get('candidate'), reason='Preview reference is no longer current.')
    pub = _public(c)
    raw, why = _read_object(store, c)
    if raw is None:
        return dict(status='stale', candidate=pub, reason=why)
    if len(raw) > max_bytes:
        return dict(status='too_large', candidate=pub, format=c['format'], kind=c['kind'], bytes_len=len(raw),
                    reason='Object is ' + str(len(raw)) + ' bytes, above the ' + str(max_bytes) + '-byte media read bound; not loaded.')
    return dict(status='ok', candidate=pub, format=c['format'], kind=c['kind'], bytes=raw, bytes_len=len(raw))


def describe(result, limit=MAX_DESCRIBE):
    """Bounded plain-text rendering of a preview/resolve result (metadata only; no binary)."""
    require(isinstance(result, dict) and result.get('kind') in ('design_preview', 'design_preview_resolve', 'design_preview_catalog'),
            'Supply a design preview result')
    limit = _int_arg(limit, 'limit', 200, MAX_DESCRIBE)
    lines = ['DESIGN PREVIEW · ' + str(result.get('status'))]
    cand = result.get('candidate')
    if cand:
        lines += ['State: ' + str(cand.get('state_label')), 'Title: ' + str(cand.get('title')),
                  'Kind: ' + str(cand.get('kind')) + ' (.' + str(cand.get('format')) + ')',
                  'Project path: ' + str(cand.get('path') or '(design section, no file path)'),
                  'Label: ' + str(cand.get('label'))]
        if cand.get('task'):
            lines.append('Task: ' + str(cand['task']))
        if cand.get('review'):
            lines.append('Review: ' + str(cand['review']))
        if cand.get('section'):
            lines.append('Design: ' + str(cand['section']) + '@v' + str(cand.get('version')))
    content = result.get('content')
    if result.get('status') == 'ok' and isinstance(content, dict):
        if content.get('type') == 'text':
            lines += ['Lines ' + str(content.get('line_start')) + '–' + str((content.get('line_start') or 0) + content.get('lines_returned', 0) - 1)
                      + ' of ' + str(content.get('total_lines')) + (' (truncated)' if content.get('truncated') else ''),
                      content.get('text') or '(empty)']
        elif content.get('type') == 'image':
            lines += ['Image: ' + str(content.get('format')) + ' ' + str(content.get('width')) + '×' + str(content.get('height'))
                      + ' · ' + str(content.get('bytes')) + ' bytes', str(content.get('viewer_note'))]
        elif content.get('type') in ('audio', 'video'):
            pb = content.get('playback') or {}
            lines += ['Media: ' + str(content.get('type')) + ' .' + str(content.get('format')) + ' · '
                      + str(content.get('bytes')) + ' bytes', 'Playback: ' + str(pb.get('action')) + ' · ' + str(pb.get('note'))]
    if result.get('reason'):
        lines.append('Reason: ' + str(result.get('reason')))
    for row in (result.get('candidates') or [])[:4]:
        if cand and row.get('ref') == cand.get('ref'):
            continue
        lines.append('Alternative: ' + str(row.get('label')) + ' [' + str(row.get('state_label')) + ']')
    lines.append('Note: ' + str(result.get('note') or NOTE))
    text = '\n'.join(lines)
    if len(text) > limit:
        text = text[:max(0, limit - 14)] + '\n… (shortened)'
    return text
