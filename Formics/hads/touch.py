"""What a change touches: the files, ideas, assets and pictures that hang on something, from links the project already records.

Direct is what follows the changed thing itself. Further on are files that use a touched file: often a look at them is enough, so
the two are never mixed. Nothing here changes anything or calls a model. The Map draws this (map_ui.py), and the lead reads the
same with hads_design_read touches."""
import re
from collections import Counter
from pathlib import PurePosixPath

from . import amend, assets, book, catalog, codegraph, design, looks
from .workspace import require

KINDS = ('section', 'file', 'asset', 'book', 'amendment', 'proposal')
SHOWN, PAGE = 40, 60


def _name(s, task):
    return PurePosixPath(s['tasks'][task]['path']).name


def _titles(s):
    """{section: title}, also of ideas that are only proposed."""
    out = {c['section']: c['title'] or c['section'] for p in design.view(s)['proposals'].values() for c in p['changes']}
    out.update({k: x['versions'][-1]['title'] or k for k, x in design.view(s)['sections'].items() if x['versions']})
    return out


def _n(count, word):
    return f"{count:,} {word}{'s' if count != 1 else ''}"


def _shelf(store):
    return store is not None and getattr(store, 'folder', None) is not None


def reach(s, start, store=None, shown=SHOWN):
    """dict(title, direct=dict(files, ideas), further=dict(files), assets, pictures, new, notes, whole).

    A file is dict(id, path, why, depth), depth 0 for direct ones. assets holds both counts and the first rows of each, because
    there can be very many. Cancelled files do not count. A finished manager's file
    does: retired only means that its team is done."""
    tasks, titles = s.get('tasks') or {}, _titles(s)
    live = [k for k, t in tasks.items() if t['status'] != 'cancelled']
    files, ideas, follow, made, groups, things = {}, {}, {}, set(), {}, {}
    new, notes, names, whole = [], [], [], False
    alive = there = set(live)
    for kind, key in sorted(start):
        require(kind in KINDS, 'Unknown kind of thing')
        if kind == 'section':
            require(key in titles, 'This idea is not in the design any more')
            names.append(titles[key])
            ideas[key] = follow[key] = 'the idea itself'
        elif kind == 'file':
            require(key in tasks and tasks[key]['status'] != 'cancelled', 'This file is not in the plan any more')
            names.append(_name(s, key))
            files[key] = 'the file itself'
            for r in tasks[key].get('refs') or {}:
                if r in titles:
                    ideas.setdefault(r, 'the file builds it')
        elif kind == 'asset':
            n = catalog.number(key)
            row = catalog.rows(store, [n]).get(n) if _shelf(store) else None
            require(row, 'This asset is gone')
            names.append(row['name'])
            things[n] = 'the asset itself'
            refs = catalog.links(store, n)
            for k in refs['file']:
                if k in alive and k not in files:
                    files[k] = 'makes it'
                    made.add(k)
            ideas.update({k: 'the asset belongs to it' for k in refs['section'] if k in titles and k not in ideas})
            groups.update({g: 'shows it' for g in refs['look']})
        elif kind == 'book':
            row = next((e for e in book.entries(s) if e['id'] == key), None)
            require(row, 'This line is not in the project book any more')
            names.append(' '.join(row['text'].split())[:80])
            whole = whole or not row['about']
            for k in row['about']:
                if k in alive:
                    files[k] = 'the line is about it'
                elif k in titles and k not in tasks:
                    ideas[k] = follow[k] = 'the line is about it'
        elif kind == 'amendment':
            a = amend.view(s).get(key)
            require(a, 'This plan change is gone')
            names.append(a['summary'][:80])
            files.update({r['task']: 'is made again' for r in a['redo'] if r['task'] in there})        
            files.update({k: 'is taken out of the plan' for k in a['cancel'] if k in there})
            files.update({x['id']: 'is new' for x in a['add'] if x['id'] in there})
            new += [x['path'] for x in a['add'] if x['id'] not in tasks]
            ideas.update({r: 'gets another file' for x in a['add'] for r in x.get('refs') or [] if r in titles})
            ideas.update({r: 'gets another file' for x in a['redo'] for r in x.get('add_refs') or [] if r in titles})
            if a.get('shared_add') or a.get('shared_edits'):
                notes.append('It also changes the notes that every worker sees.')
        else:
            p = design.view(s)['proposals'].get(key)
            require(p, 'This design change is gone')
            names.append(p['summary'][:80])
            for c in p['changes']:
                ideas[c['section']] = follow[c['section']] = 'is new' if not c['old'] else 'changes' if c['new'] else 'goes away'
    made -= {k for k, why in files.items() if why != 'makes it'}
    one = len(start) == 1 and next(iter(start))[0] == 'section'
    for k in live:
        mine = [r for r in tasks[k].get('refs') or {} if r in follow]
        if mine and k in made:
            made.discard(k)
        if mine and k not in files:
            files[k] = 'builds this idea' if one else 'builds '+' and '.join(titles[r] for r in mine[:2])+(' and more' if len(mine) > 2 else '')

    users = {}
    for k in live:
        for d in dict.fromkeys((*tasks[k].get('deps', ()), *(tasks[k].get('children') or ()))):
            users.setdefault(d, []).append(k)
    for k, d in codegraph.users(s):             # links in existing code that no plan names
        if k not in users.setdefault(d, []):
            users[d].append(k)
    seen, edge, later, depth = set(files), list(files), [], 0
    while edge:
        depth, before, edge = depth+1, edge, []
        for d in before:
            for k in users.get(d, ()):
                if k not in seen:
                    seen.add(k)
                    edge.append(k)
                    later.append(dict(id=k, path=tasks[k]['path'], why='uses '+_name(s, d), depth=depth))
    order = {k: i for i, k in enumerate((s.get('build') or {}).get('order') or [])}
    place = lambda r: (r['depth'], order.get(r['id'], len(order)), r['id'])
    direct = sorted((dict(id=k, path=tasks[k]['path'], why=why, depth=0) for k, why in files.items()), key=place)
    return dict(title=' and '.join(names[:2])+(' and more' if len(names) > 2 else ''), whole=whole, new=new, notes=notes,
                direct=dict(files=direct, ideas=[dict(id=k, title=titles[k], why=why) for k, why in ideas.items()]),
                further=dict(files=sorted(later, key=place)), pictures=_pictures(s, set(files)-made, follow, groups, titles),
                assets=_assets(s, store, things, [k for k in files if k not in made], [*made, *(r['id'] for r in later)], follow, groups, titles, shown))


def _pictures(s, files, follow, groups, titles):
    """Design pictures of the ideas, pictures of code and media made for the files. Each: dict(png, title, why)."""
    out, v = {}, looks.view(s)
    def add(png, title, why, **more):
        if png:
            out.setdefault(png, dict(png=png, title=title, why=why, **more))
    for k, rows in design.view(s).get('attachments', {}).items():
        for a in rows:
            if k in follow or a.get('group') in groups:
                add(a['hash'], a.get('title') or titles.get(k, k), groups.get(a.get('group')) or 'shows '+titles.get(k, k))
    for g, x in v['groups'].items():
        if x['status'] == 'open' and (g in groups or x['section'] in follow):
            first = next(iter(looks.latest(s, g)), None)
            if first:
                add(first['png'], x['question'], 'waits for a choice')
    for p in sorted(v['pictures'].values(), key=lambda p: -p['created']):
        mine = [k for k in p['stages'] if k in files and p['stages'][k] == s['tasks'][k].get('stage')]
        if mine and not p.get('private') and len(p['stages']) <= 3:
            add(p['png'], p['title'], 'shows '+_name(s, mine[0]))
    media = assets.view(s)
    for k, i in media.get('items', {}).items():
        owner = (media.get('jobs', {}).get(i['job']) or {}).get('assignment')
        if owner in files and i['decision'] in ('approved', 'pending') and i['type'] in ('png', 'gif'):
            add(i['hash'], PurePosixPath(i['target'].get('path') or 'Picture').name, 'made for '+_name(s, owner), item=k)
    return list(out.values())


def _assets(s, store, things, near, far, follow, groups, titles, shown):
    out = dict(direct=0, further=0, rows=[])
    if not _shelf(store):
        return out
    about = [g for g, x in looks.view(s)['groups'].items() if x['section'] in follow]
    first = dict.fromkeys(things)
    for kind, refs in (('section', list(follow)), ('look', about), ('file', near)):
        first.update(dict.fromkeys(catalog.linked(store, kind, refs)))
    second = [n for n in dict.fromkeys((*catalog.linked(store, 'look', list(groups)), *catalog.linked(store, 'file', far))) if n not in first]
    out.update(direct=len(first), further=len(second))
    near, far, about = set(near), set(far), {*about, *groups}
    for numbers, later in ((list(first)[:shown], False), (second[:shown], True)):
        rows = catalog.rows(store, numbers)
        for n in numbers:
            if n in rows:
                refs = catalog.links(store, n)
                k = next((k for k in refs['file'] if k in (far if later else near)), None)
                part = next((r for r in refs['section'] if r in follow), None)
                why = things.get(n) or (f'belongs to {titles[part]}' if part and not later else f'made by {_name(s, k)}' if k else 'shares a design picture')
                out['rows'].append(dict(n=n, id=catalog.ident(n), name=rows[n]['name'], folder=rows[n]['folder'], why=why, later=later))
    return out


def words(r):
    """The size of it in one line, such as: 5 files, 2 of them only to check, and 3 assets"""
    later, total = len(r['further']['files']), len(r['further']['files'])+len(r['direct']['files'])
    parts = [_n(total, 'file')] if total else []
    parts += [_n(len(r['new']), 'new file')] if r['new'] else []
    count = r['assets']['direct']+r['assets']['further']
    parts += [_n(count, 'asset')] if count else []
    parts += [_n(len(r['pictures']), 'picture')] if r['pictures'] else []
    if later:
        parts[0] += f", {later:,} of them only to check"
    if len(parts) < 2:
        return ''.join(parts)
    return ', '.join(parts[:-1])+(', and ' if later and len(parts) == 2 else ' and ')+parts[-1]


def strength(r):
    """({task: 2 direct or 1 further on}, {section: 2}) for drawing."""
    return {**{f['id']: 1 for f in r['further']['files']}, **{f['id']: 2 for f in r['direct']['files']}}, {i['id']: 2 for i in r['direct']['ideas']}


# ---------------------------------------------------------------- the lead

def find(s, name):
    """What the lead means by a name: ('file', id), ('section', id), ('book', id), ('asset', id) or a pending change."""
    require(isinstance(name, str) and name.strip(), 'touches: name a section, a path or assignment ID, a book entry or an asset ID')
    name, tasks = name.strip(), s.get('tasks') or {}
    if name in tasks:
        return 'file', name
    paths = [k for k, t in tasks.items() if t['path'] == name]
    if paths:
        return 'file', next((k for k in paths if tasks[k]['status'] != 'cancelled'), paths[0])
    if name in _titles(s):
        return 'section', name
    if any(e['id'] == name for e in book.entries(s)):
        return 'book', name
    if re.fullmatch(r'A[1-9]\d{0,9}', name):
        return 'asset', name
    waiting = [(kind, k) for kind, rows in (('amendment', amend.pending(s)), ('proposal', design.pending(s))) for k in rows if len(name) >= 6 and k.startswith(name)]
    require(len(waiting) == 1, 'touches: nothing is called '+name[:80]+'. Use a section, a path or assignment ID, a book entry or an asset ID')
    return waiting[0]


def lead(store, s, name, offset=0):
    """hads_design_read {"touches": name}. Files come in pages, everything else as counts with the first ones."""
    kind, key = find(s, name)
    r = reach(s, {(kind, key)}, store, 20)
    rows = [dict(f, do='change') for f in r['direct']['files']]+[dict(f, do='check') for f in r['further']['files']]
    page = [{k: v for k, v in dict(id=f['id'], path=f['path'], do=f['do'], why=f['why'], steps=f['depth'], state=s['tasks'][f['id']]['status']).items() if v} for f in rows[offset:offset+PAGE]]
    a = r['assets']
    out = dict(about=f'{kind} {key}', title=r['title'], size=words(r) or ('the whole project' if r['whole'] else 'nothing yet'),
               states=dict(Counter(s['tasks'][f['id']]['status'] for f in rows)), ideas=[dict(section=i['id'], why=i['why']) for i in r['direct']['ideas']], files=page,
               next_offset=offset+PAGE if offset+PAGE < len(rows) else None, new_files=r['new'],
               assets=dict(change=a['direct'], check=a['further'], first=[f"{x['id']} {x['name']}: {x['why']}" for x in a['rows']]) if a['rows'] else None,
               pictures=[f"{p['title']}: {p['why']}" for p in r['pictures'][:20]], pictures_total=len(r['pictures']), also=r['notes'])
    return dict({k: v for k, v in out.items() if v}, note='change follows it directly. check uses a changed file: read it, and leave it alone when it still fits. '
                'Plan one complete change: the design text first, then one hads_amend with every file that has to follow.')
