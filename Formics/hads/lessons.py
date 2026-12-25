"""Operator-selected lesson sharing between projects. Text only.

Lessons are advisory records (kind 'lesson', scope global). Nothing is shared automatically:
the operator exports chosen lessons from one project to a user-level library and imports
chosen entries into another. A lead may propose a short reusable lesson into the project's
state as a pending proposal; the operator previews or edits the exact text and chooses what to
save to the local library and/or import into the receiving project. Only approved lesson text
and chosen metadata (title, origin label, time) enter the library; evidence, file pins,
dependencies, task notes, department conventions, private records and requirements are never
exported. An imported lesson is a new advisory record in the receiving project, marked with
its origin, and stays on the lessons path scoped to that project's ledger. Automatic
aggregation, background uploading or sharing without the operator is deferred (not built).
"""
import json
import os
import time
from pathlib import Path
from .context import _append, active, safe
from .store import uid
from .workspace import digest, require

MAX_ENTRIES = 500
MAX_TEXT = 4000
MAX_PROPOSALS = 20
PRIVATE_FIELDS = ('evidence', 'deps', 'skills', 'requirements', 'notes', 'prompt', 'path')


def _clean_text(value, limit, label):
    require(isinstance(value, str) and value.strip(), label + ' must be non-empty text')
    text = value.strip()
    require(len(text.encode('utf8')) <= limit, label + ' is too long (max ' + str(limit) + ' bytes)')
    safe(text)
    return text


def _clean_label(value, fallback=''):
    if value is None:
        value = ''
    require(isinstance(value, str), 'Lesson metadata must be text')
    value = value.strip()
    require(len(value.encode('utf8')) <= 120, 'Lesson metadata is too long (max 120 bytes)')
    if value:
        safe(value)
    return value or fallback


def _entry(item):
    """Approved library metadata only; unknown/private fields are dropped on load/save."""
    if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not isinstance(item.get('text'), str):
        return None
    exported = item.get('exported', 0)
    return dict(id=item['id'][:32], text=item['text'][:MAX_TEXT],
                title=str(item.get('title') or '')[:120], origin=str(item.get('origin') or '')[:120],
                exported=exported if isinstance(exported, (int, float)) and not isinstance(exported, bool) else 0)


def library_path():
    base = os.environ.get('LOCALAPPDATA') or str(Path.home()/'.local'/'share')
    return Path(base)/'Formics'/'lessons.json'


def _load(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf8'))
    except FileNotFoundError:
        return []
    require(isinstance(data, list), 'Lesson library is not a list')
    out = []
    for item in data:
        entry = _entry(item)
        if entry is not None:
            out.append(entry)
    return out


def _save(path, entries):
    import tempfile
    path = Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent,prefix=path.name+'.',suffix='.tmp')
    try:
        with os.fdopen(fd,'w',encoding='utf8') as f:
            f.write(json.dumps(entries,ensure_ascii=False,indent=1))
        os.replace(tmp,path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def export(store, keys, path=None):
    """Operator: copy the current text of chosen active project lessons to the library."""
    require(isinstance(keys,list) and 0<len(keys)<=20,'Choose 1-20 lesson keys')
    path = path or library_path()
    s = store.read()
    current = active(s,'global')
    entries = _load(path)
    known = {e['id'] for e in entries}
    added = []
    for key in keys:
        x = current.get(key)
        require(x is not None and x['kind']=='lesson','Not an active project lesson: '+str(key)[:80])
        text = safe(store.get(x['source']).decode('utf8'))
        require(len(text.encode('utf8'))<=MAX_TEXT,'Lesson too long to share: '+str(key)[:80])
        ident = digest(text.encode())[:16]
        if ident not in known:
            entries.append(_entry(dict(id=ident, text=text, title=key[:120],
                                       origin=(s.get('build') or {}).get('title', '')[:120],
                                       exported=time.time())))
            known.add(ident)
            added.append(ident)
    require(len(entries)<=MAX_ENTRIES,'Lesson library is full')
    _save(path,entries)
    return dict(added=added,total=len(entries))


def browse(query='', path=None):
    """Library entries matching query, newest first."""
    q = (query or '').casefold()
    rows = [e for e in _load(path or library_path())
            if not q or q in e['text'].casefold() or q in e['title'].casefold()]
    return sorted(rows,key=lambda e:-e.get('exported',0))


def import_(store, ids, path=None):
    """Operator: add chosen library entries to this project as advisory lessons."""
    require(isinstance(ids,list) and 0<len(ids)<=20,'Choose 1-20 library entries')
    entries = {e['id']:e for e in _load(path or library_path())}
    chosen = []
    for ident in dict.fromkeys(ids):
        e = entries.get(ident)
        require(e is not None,'Unknown library entry: '+str(ident)[:40])
        text = f"(Shared lesson from {e['origin'] or 'another project'}: {e['title']}) {e['text']}"
        require(len(text.encode('utf8'))<=MAX_TEXT+400,'Shared lesson too long: '+str(ident)[:40])
        chosen.append(('shared-'+ident,safe(text)))
    added = []
    # One operator transaction, like Memory history saves: refuse while work is running.
    with store.edit({'lessons_import':[k for k,_ in chosen]},'operator',acquire=True) as s:
        require(not any(u.get('state')=='reserved' for u in s.get('usage',{}).values())
                and not any(t['status'] in ('running','validating') for t in s.get('tasks',{}).values()),
                'Finish active work first')
        current = active(s,'global')
        for key,text in chosen:
            if key in current or any(x['key']==key for x in s.get('knowledge',[])):
                continue
            added.append(_append(store,s,key,text,'global',[],'lesson',None))
    return dict(added=added)


# ---------------------------------------------------------------- lead proposals and operator decisions

def project_title(s):
    return ((s.get('build') or {}).get('title') or '')[:120]


def proposals(store):
    """Read-only pending/resolved lead lesson proposals recorded in this project's state."""
    s = store.read()
    rows = []
    for row in (s.get('lesson_proposals') or [])[:2 * MAX_PROPOSALS]:
        if isinstance(row, dict) and isinstance(row.get('id'), str):
            rows.append(dict(id=row['id'], text=str(row.get('text', ''))[:MAX_TEXT],
                             title=str(row.get('title', ''))[:120], state=row.get('state', 'proposed'),
                             at=row.get('at'), entry=row.get('entry')))
    return rows


def propose(store, text, title=''):
    """Lead: record a short reusable lesson suggestion for the operator to decide on.

    Nothing enters the shared library or another project automatically. The proposal stays in
    this project's state until the operator previews/edits the exact text and saves/imports it.
    """
    body = _clean_text(text, MAX_TEXT, 'Lesson text')
    ttl = _clean_label(title, 'Lesson from lead')[:120]
    with store.edit({'lesson_proposal': ttl[:80]}, 'lead', acquire=True) as s:
        rows = [r for r in (s.get('lesson_proposals') or []) if isinstance(r, dict)]
        require(sum(1 for r in rows if r.get('state') == 'proposed') < MAX_PROPOSALS,
                'Too many unsaved lesson proposals. Decide on them in Design > Lessons first.')
        row = dict(id=uid()[:12], text=body, title=ttl, state='proposed', at=time.time())
        rows.append(row)
        s['lesson_proposals'] = rows[-2 * MAX_PROPOSALS:]
    return dict(proposal=row['id'], title=ttl, text=body, state='proposed',
                note='Operator decides in Design > Lessons. Nothing was saved to the library, shared or imported yet.')


def save_proposal(store, key, *, text=None, title=None, origin=None, also_import=False, path=None):
    """Operator: save the (possibly edited) exact text of one proposal to the local library.

    Only the approved text and chosen metadata (title, origin label, time) are stored. With
    also_import=True the saved entry is immediately imported into this receiving project as an
    advisory shared lesson. Library file is written before the ledger records the decision.
    """
    require(isinstance(key, str) and key, 'Choose a lesson proposal')
    s = store.read()
    row = next((r for r in (s.get('lesson_proposals') or []) if isinstance(r, dict) and r.get('id') == key), None)
    require(row is not None, 'Unknown lesson proposal')
    require(row.get('state') == 'proposed', 'Lesson proposal already resolved')
    body = _clean_text(row.get('text') if text is None else text, MAX_TEXT, 'Lesson text')
    ttl = _clean_label(row.get('title') if title is None else title, 'Shared lesson')
    org = _clean_label(project_title(s) if origin is None else origin, '')
    library = path or library_path()
    entries = _load(library)
    known = {e['id'] for e in entries}
    ident = digest(body.encode())[:16]
    now = time.time()
    if ident in known:
        entry = next(e for e in entries if e['id'] == ident)
        entry.update(text=body, title=ttl, origin=org)
    else:
        require(len(entries) < MAX_ENTRIES, 'Lesson library is full')
        entries.append(_entry(dict(id=ident, text=body, title=ttl, origin=org, exported=now)))
    _save(library, entries)
    with store.edit({'lesson_saved': ident}, 'operator', acquire=True) as current:
        rows = [r for r in (current.get('lesson_proposals') or []) if isinstance(r, dict)]
        match = next((r for r in rows if r.get('id') == key), None)
        require(match is not None and match.get('state') == 'proposed', 'Lesson proposal changed. Refresh.')
        match.update(text=body, title=ttl, state='saved', entry=ident, saved_at=now)
        current['lesson_proposals'] = rows[-2 * MAX_PROPOSALS:]
    imported = import_(store, [ident], path=library)['added'] if also_import else []
    return dict(entry=ident, saved=True, title=ttl, origin=org, imported=imported,
                note=('Saved to the local lesson library' + (' and imported into this project.' if also_import else '.')))


def discard_proposal(store, key):
    """Operator: dismiss a pending lesson proposal without saving or sharing its text."""
    require(isinstance(key, str) and key, 'Choose a lesson proposal')
    with store.edit({'lesson_discarded': key[:32]}, 'operator', acquire=True) as s:
        rows = [r for r in (s.get('lesson_proposals') or []) if isinstance(r, dict)]
        match = next((r for r in rows if r.get('id') == key), None)
        require(match is not None, 'Unknown lesson proposal')
        require(match.get('state') == 'proposed', 'Lesson proposal already resolved')
        match.update(state='discarded', resolved_at=time.time())
        s['lesson_proposals'] = rows[-2 * MAX_PROPOSALS:]
    return dict(discarded=key, state='discarded')


def remove(ids, path=None):
    """Operator: remove chosen entries from the local lesson library.

    Already-imported project lessons are unaffected (they were copied into that project's
    advisory records on import). Only the library file in this user area changes.
    """
    require(isinstance(ids, list) and 0 < len(ids) <= 20 and all(isinstance(x, str) for x in ids),
            'Choose 1-20 library entries to remove')
    library = path or library_path()
    entries = _load(library)
    wanted = list(dict.fromkeys(ids))
    present = {e['id'] for e in entries}
    for ident in wanted:
        require(ident in present, 'Unknown library entry: ' + ident[:40])
    kept = [e for e in entries if e['id'] not in set(wanted)]
    _save(library, kept)
    return dict(removed=wanted, total=len(kept))


def library(path=None):
    """All approved local library entries, newest first (read-only)."""
    return sorted(_load(path or library_path()), key=lambda e: -e.get('exported', 0))
