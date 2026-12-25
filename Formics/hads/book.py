"""The project book: what the user wants, what must never happen, what was decided, and fixes to keep.

state['book'] = dict(entries=[row], next=n). A row is one short text with what it is about: nothing for the whole
project, else assignment IDs and design sections. A row is never edited. A new one replaces it, so it always shows
what counted before and why it changed.

Notes that led to an accepted file are kept by themselves (keep, called when a file is written). Workers get the rows
about their file after their assignment (message_lines), because a brief can still hold an older number: in a test an
accepted repair was lost that way. A project without a book shows what its earlier reviews say (earlier)."""
import re
import time

from .context import safe
from .workspace import require

KINDS = dict(avoid='Never do', want='Wish', decision='Decision', fix='Kept fix')
MAX_TEXT, MAX_ACTIVE, PAGE = 2000, 2000, 60
FILE_CHARS, SHARED_CHARS = 8000, 4000            # room in one worker request
COMMON = set('with that this from have should must when then than they them their there into only also more each every keep make makes '
             'like want wants never always dont does will would could which what your file files game user same still just very'.split())


def _text(maximum):
    return dict(type='string', minLength=1, maxLength=maximum)


def schema():
    ids = dict(type='array', maxItems=16, items=dict(type='string'))
    return dict(
        about=dict(_text(160), description='Read only what counts for this assignment ID, path or design section'),
        find=dict(_text(200), description='Read only entries with these words'),
        history=dict(type='boolean', description='Also show entries that were replaced or dropped'),
        offset=dict(type='integer', minimum=0),
        add=dict(type='array', minItems=1, maxItems=20, items=dict(type='object', additionalProperties=False, required=['kind', 'text', 'by'], properties=dict(
            kind=dict(type='string', enum=list(KINDS), description='want: what it should be. avoid: must not happen. decision: a choice between options. fix: a correction to keep in a file'),
            text=dict(_text(MAX_TEXT), description='One thing, short and complete, with its numbers'),
            by=dict(type='string', enum=['user', 'lead'], description='Whose wish or decision it is'),
            about=dict(ids, description='Assignment IDs, paths or design sections. Leave out for the whole project'),
            replaces=dict(ids, description='IDs of entries that no longer count because of this one'),
            said=dict(_text(400), description='What the user answered. Needed to replace or drop an entry of the user')))),
        drop=dict(type='array', minItems=1, maxItems=20, items=dict(type='object', additionalProperties=False, required=['id', 'why'], properties=dict(
            id=_text(12), why=_text(400), said=_text(400)))))


# ---------------------------------------------------------------- reading

def earlier(s):
    """Rows from the reviews and plan changes of a project that has no book yet: notes whose next decision was an approval."""
    from . import amend
    reviews = sorted((r for r in s.get('reviews', {}).values() if not r.get('repair')), key=lambda r: r.get('created', 0))
    notes = [(r.get('ended') or r.get('created', 0), r['task'], r.get('note'), 'user' if r.get('reviewer', 'operator') == 'operator' else 'lead')
             for r in reviews if r['decision'] == 'changes' and not str(r.get('reviewer', '')).startswith('manager:')]
    notes += [(a.get('ended') or a.get('created', 0), r['task'], r['note'], 'user' if a.get('operator_request') else 'lead')
              for a in amend.view(s).values() if a['decision'] == 'approved' for r in a['redo']]
    rows = []
    for at, k, text, by in sorted(notes, key=lambda n: n[0]):
        t = s['tasks'].get(k)
        after = next((r['decision'] for r in reviews if r['task'] == k and r['decision'] in ('approved', 'declined') and (r.get('ended') or 0) > at), None)
        if t and text and (after == 'approved' or after is None and t['status'] == 'verified'):
            rows.append(_row(len(rows)+1, 'fix', text, by, [k], at))
    return rows


def orders(s, t, room=4000):
    """What the lead and the user asked to have changed in this file since its brief, oldest first. A brief is never edited, so
    without these lines a manager compares with old numbers and has them put back. The newest that fit."""
    from . import amend
    rows = [(r.get('ended') or 0, r.get('note')) for r in s.get('reviews', {}).values()
            if r['task'] == t['id'] and r['decision'] == 'changes' and not r.get('repair') and not str(r.get('reviewer', 'operator')).startswith('manager:')]
    rows += [(a.get('ended') or a.get('created', 0), r['note']) for a in amend.view(s).values() if a['decision'] == 'approved' for r in a['redo'] if r['task'] == t['id']]
    out = []
    for _, text in sorted(((at, text) for at, text in rows if text), key=lambda r: r[0], reverse=True):
        if len(text) > room:
            break
        room -= len(text)
        if text not in out:
            out.insert(0, text)
    return out


def entries(s):
    return s['book']['entries'] if 'book' in s else earlier(s)


def active(s):
    return [e for e in entries(s) if e['state'] == 'active']


def scope(t):
    """What an entry can be about to count for this file."""
    return {t['id'], *(t.get('refs') or {})}


def for_file(s, t):
    mine = scope(t)
    return [e for e in active(s) if mine & set(e['about'])]


def _fit(rows, room):
    """The rows that fit whole: what must not happen first, then the newest. Returned in their own order, with the number left out."""
    chosen = set()
    for e in sorted(rows, key=lambda e: (e['kind'] != 'avoid', -e['at'], -e['n'])):
        if len(e['text']) <= room:
            chosen.add(e['id'])
            room -= len(e['text'])
    return [e for e in rows if e['id'] in chosen], len(rows)-len(chosen)


def _line(e):
    return f"- {'Never: ' if e['kind'] == 'avoid' else ''}{e['text']}"


def shared_lines(s):
    """The same lines for every worker of the project."""
    rows, left = _fit([e for e in active(s) if not e['about']], SHARED_CHARS)
    if not rows:
        return []
    return ['What counts for the whole project. A later line wins over an earlier one:', *map(_line, rows)]


def message_lines(s, t):
    """What counts for one file, placed after its assignment."""
    rows, left = _fit(for_file(s, t), FILE_CHARS)
    now = t.get('last_rejection') if t.get('attempt') else ''        # auto.message shows this one by itself
    waiting = [n['text'] for n in t.get('open_notes', []) if n['text'] != now]
    known = {*waiting, now, *(e['text'] for e in rows)}
    waiting = [x for x in orders(s, t) if x not in known]+waiting
    if not rows and not waiting:
        return []
    out = ['Agreed earlier for this file, oldest first. The results still count, also where the assignment above says something else. '
           'Words like "change only" or "keep the rest" were about that moment and do not limit you now. '
           'A later line wins over an earlier one'+(', and the correction asked for now wins over all of them.' if now else '.'), *map(_line, rows)]
    return out+[f'- {x}' for x in waiting]


def planning_lines(s, refs):
    """For design work and drawings: the whole project, and the sections they are for."""
    rows, _ = _fit([e for e in active(s) if e['kind'] != 'fix' and (not e['about'] or set(refs) & set(e['about']))], SHARED_CHARS)
    return ['What the user and the lead agreed on. A later line wins over an earlier one:', *map(_line, rows)] if rows else []


def crowded(s):
    """Files whose agreed notes no longer fit in one request. The lead should replace several notes by one."""
    return [t['path'] for t in s['tasks'].values() if t['status'] != 'cancelled' and _fit(for_file(s, t), FILE_CHARS)[1]]


def summary(s):
    rows = active(s)
    out = dict(entries=len(rows), of_the_user=sum(e['by'] == 'user' for e in rows), never=[f"{e['id']}: {e['text'][:160]}" for e in rows if e['kind'] == 'avoid'][-6:],
               read='hads_book {} before you plan, change a wish or continue after a break') if rows else {}
    if rows and _fit([e for e in rows if not e['about']], SHARED_CHARS)[1]:
        out['too_long'] = ['the whole project']
    if rows and (files := crowded(s)):
        out['too_long'] = out.get('too_long', [])+files[:8]
    if 'too_long' in out:
        out['too_long_note'] = 'Workers no longer get every line for these. Replace several entries by one short entry.'
    return out


def view(e):
    return {k: v for k, v in dict(id=e['id'], kind=e['kind'], text=e['text'], by=e['by'], about=e['about'] or 'whole project',
            state=None if e['state'] == 'active' else e['state'], replaces=e['replaces'], replaced_by=e.get('replaced_by'), why=e.get('why'),
            said=e.get('said')).items() if v}


# ---------------------------------------------------------------- writing

def _row(n, kind, text, by, about, at=None, **more):
    return dict(id=f'B{n}', n=n, kind=kind, text=text, by=by, about=list(about), at=at or time.time(), state='active', replaces=[], **more)


def _open(s):
    if 'book' not in s:
        rows = earlier(s)
        s['book'] = dict(entries=rows, next=len(rows)+1)
    return s['book']


def _append(s, kind, text, by, about, replaces=(), said=''):
    book = _open(s)
    row = _row(book['next'], kind, text, by, about, **({'said': said} if said else {}))
    row['replaces'] = list(replaces)
    for e in book['entries']:
        if e['id'] in replaces:
            e.update(state='replaced', replaced_by=row['id'])
    book['entries'].append(row)
    book['next'] += 1
    return row


def note(t, text, by):
    """A correction was asked for. It is kept when the file is accepted."""
    if text:
        t.setdefault('open_notes', []).append(dict(text=text, by=by, at=time.time()))


def forget(t):
    """The version that was asked for is not wanted after all."""
    t.pop('open_notes', None)


def keep(s, t):
    """The file was accepted, so everything asked for on the way counts from now on."""
    for n in t.pop('open_notes', []):
        if n['text'] not in {e['text'] for e in for_file(s, t)}:
            _append(s, 'fix', n['text'], n['by'], [t['id']])


def _about(s, names):
    """Assignment IDs and sections for the names given. A path becomes its assignment."""
    from . import design
    paths, sections = {t['path']: k for k, t in s['tasks'].items()}, design.view(s)['sections']
    require(isinstance(names, list) and len(names) <= 16 and all(isinstance(n, str) for n in names), 'about must list assignment IDs, paths or design sections')
    out = [paths.get(n, n) for n in names]
    wrong = [n for n in out if n not in s['tasks'] and n not in sections]
    new = [n for n in wrong if design.SECTION.fullmatch(n)]
    require(not new, 'No design section saved yet with this name: '+', '.join(new)[:100]+'. Save it first with hads_design_propose, or leave it out of about')
    require(not wrong, 'Unknown in about: '+', '.join(wrong)[:120]+'. Use assignment IDs, paths or design sections, or leave it out')
    return list(dict.fromkeys(out))


def _words(text):
    return {w for w in re.findall(r'[^\W_]{4,}', text.lower()) if w not in COMMON}


def _near(s, row):
    """Entries about the same thing in similar words: the lead has to look whether both can be true."""
    mine, wide = _words(row['text']), _reach(s, row['about'])
    found = []
    for e in active(s):
        if e['id'] == row['id'] or row['about'] and e['about'] and not wide & _reach(s, e['about']):
            continue
        same = len(mine & _words(e['text']))
        if same >= 2 and same*3 >= min(len(mine), len(_words(e['text']))) or same and len(mine) <= 3:
            found.append((same, e['n'], e))
    return [view(e) for _, _, e in sorted(found, key=lambda f: f[:2], reverse=True)[:4]]


def _reach(s, about):
    """The names in about, with the sections of its files and the files of its sections."""
    out = set(about)
    for t in s['tasks'].values():
        if t['status'] != 'cancelled' and out & scope(t):
            out |= scope(t) if t['id'] in about else {t['id']} if set(about) & scope(t) else set()
    return out


def _update(s, about):
    """Files and sections that may still follow a replaced entry."""
    live = [t for t in s['tasks'].values() if t['status'] != 'cancelled' and scope(t) & set(about)]
    return dict(files=[t['path'] for t in live], sections=sorted({a for a in about if a not in s['tasks']}))


def _check_old(s, ids, said, one='replaces'):
    rows = {e['id']: e for e in active(s)}
    require(isinstance(ids, list) and len(ids) <= 16 and all(isinstance(i, str) for i in ids), one+' must list entry IDs')
    gone = [i for i in ids if i not in rows]
    require(not gone, 'No active entry '+', '.join(gone)[:80]+'. Read hads_book again')
    require(said or not any(rows[i]['by'] == 'user' for i in ids), 'The user asked for that. Ask whether the old one may go, then send their answer in said')
    return [rows[i] for i in ids]


def lead(store, s, args):
    """The hads_book tool."""
    require(isinstance(args, dict) and set(args) <= set(schema()), 'Use {} to read, or add and drop')
    if not {'add', 'drop'} & set(args):
        return read(s, args)
    require(set(args) <= {'add', 'drop'}, 'Read and write in separate calls')
    from . import succession
    add, drop = args.get('add', []), args.get('drop', [])
    require(isinstance(add, list) and isinstance(drop, list) and 0 < len(add)+len(drop) <= 20, 'Send 1 to 20 entries')
    with store.edit({'book': [len(add), len(drop)]}, 'lead', acquire=True) as now:
        require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
        made, touched = [], []
        for d in drop:
            require(isinstance(d, dict) and {'id', 'why'} <= set(d) <= {'id', 'why', 'said'} and all(isinstance(v, str) and 0 < len(v.strip()) <= 400 for v in d.values()), 'Drop needs id and why')
            for v in d.values():
                safe(v)
            old = _check_old(now, [d['id']], d.get('said'), 'drop')[0]
            touched += old['about']
            _drop(now, d['id'], d['why'], d.get('said', ''))
        for a in add:
            require(isinstance(a, dict) and {'kind', 'text', 'by'} <= set(a) <= {'kind', 'text', 'by', 'about', 'replaces', 'said'} and a['kind'] in KINDS
                    and a['by'] in ('user', 'lead'), 'Each entry needs kind, text and by')
            require(isinstance(a['text'], str) and 0 < len(a['text'].strip()) <= MAX_TEXT and isinstance(a.get('said', ''), str) and len(a.get('said', '')) <= 400,
                    f'Use 1 to {MAX_TEXT} characters of text, and at most 400 in said')
            safe(a['text']+'\n'+a.get('said', ''))
            about = _about(now, a.get('about', []))
            require(about or a['kind'] != 'fix', 'A fix is about a file. Name it in about')
            require(len(active(now)) < MAX_ACTIVE, 'The book is full. Replace several entries by one')
            old = _check_old(now, a.get('replaces', []), a.get('said'))
            moved = [e for e in old if not e['kind'] == a['kind'] == 'fix']           # a fix written shorter changes no file
            touched += [x for e in moved for x in e['about']]+(about if moved else [])
            made.append(_append(now, a['kind'], a['text'].strip(), a['by'], about, [e['id'] for e in old], a.get('said', '').strip()))
        out = dict(saved=[e['id'] for e in made], dropped=[d['id'] for d in drop])
        near = {e['id']: n for e in made if (n := _near(now, e))}
        if near:
            out.update(compare=near, note='Similar entries are listed in compare. If one can not be true together with the new one, ask the user which counts, then add it again with replaces.')
        wishes = [e for e in made if e['by'] == 'user' and e['kind'] != 'fix']
        listed = {e['id'] for e in made}
        rest = [e for e in active(now) if e['kind'] != 'fix' and e['id'] not in listed and not any(e['id'] == x['id'] for n in near.values() for x in n)]
        if wishes and rest:
            # Words do not show every clash: "No timer" and "A round lasts 90 seconds" share none.
            out['also_check'] = [f"{e['id']}: {' '.join(e['text'].split())[:140]}" for e in sorted(rest, key=lambda e: (e['by'] != 'user', -e['n']))[:20]]
            out['also_check_note'] = 'Read these too. Can each one still be true together with what you just added? If not, ask the user once and use replaces.'
        if touched:
            out['update'] = dict(_update(now, touched), note='These followed the old entry. Update the sections with hads_design_propose and the files with hads_amend (redo with new=true), but only where something in them has to change.')
    return out


def read(s, args):
    rows = entries(s) if args.get('history') else active(s)
    if args.get('about'):
        require(isinstance(args['about'], str), 'about must be text')
        name = _about(s, [args['about']])[0]
        wide = scope(s['tasks'][name]) if name in s['tasks'] else {name}
        rows = [e for e in rows if not e['about'] or wide & set(e['about'])]
    if args.get('find'):
        require(isinstance(args['find'], str) and len(args['find']) <= 200, 'find must be short text')
        rows = [e for e in rows if all(w in e['text'].lower() for w in args['find'].lower().split())]
    at = args.get('offset', 0)
    require(type(at) is int and at >= 0 and type(args.get('history', False)) is bool, 'Invalid offset or history')
    page = rows[at:at+PAGE]
    return dict(entries=[view(e) for e in page], total=len(rows), next_offset=at+PAGE if at+PAGE < len(rows) else None,
                note=None if rows else 'Nothing here yet. Write down what the user wants, what must not happen and what was decided.')


def _drop(s, ident, why, said=''):
    for e in _open(s)['entries']:
        if e['id'] == ident:
            e.update(state='dropped', why=why, **({'said': said} if said else {}))


# ---------------------------------------------------------------- the operator, on the Design page

def save(store, kind, text, about=(), old=None):
    """The operator writes a new entry, or a new version of one."""
    from . import notices
    text = safe(text.strip())
    require(kind in KINDS and 0 < len(text) <= MAX_TEXT, f'Write 1 to {MAX_TEXT} characters')
    with store.edit({'book': 'operator'}, 'operator', acquire=True) as s:
        about = _about(s, list(about))
        rows = _check_old(s, [old] if old else [], True)
        row = _append(s, kind, text, 'user', about, [e['id'] for e in rows])
        notices.add(s, 'book', f"The user {'changed '+old+' to' if old else 'added'} {row['id']} in the project book, {KINDS[kind].lower()}: {text[:180]}")
    return row['id']


def remove(store, ident):
    from . import notices
    with store.edit({'book': 'operator', 'drop': ident}, 'operator', acquire=True) as s:
        row = _check_old(s, [ident], True)[0]
        _drop(s, ident, 'Removed by the user')
        notices.add(s, 'book', f"The user removed {ident} from the project book: {row['text'][:180]}")
