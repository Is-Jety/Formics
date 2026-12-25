"""The assets of a project: every character, object, place, screen and sound, with its own small branch of versions.

They live in assets.sqlite beside the ledger, because a big game has very many of them and the ledger is rewritten with each
event. The ledger keeps what decides about work: who chooses how something looks (state['asset_who']), requests for a whole
style (state['asset_styles']) and an event for each change. Pictures and sounds stay in the object store.

A thing is a row with a name, a folder such as World/Trees, and links to files, design pictures (look), design sections and
sounds. Its log holds what was said and every built version. The branch (history) joins that log with its design pictures."""
import contextlib
import json
import re
import sqlite3
import time
from collections import Counter
from statistics import median

from .context import safe
from .workspace import require

FILE = 'assets.sqlite'
WHO = {'you': 'You choose', 'lead': 'Lead chooses'}
KINDS = ('file', 'look', 'section', 'sound')
BATCH, NOTE = 200, 1000
TABLES = '''create table if not exists things(id integer primary key, name text not null, folder text not null, about text not null default '', png text not null default '',
 wav text not null default '', style text not null default '', asked integer not null default 0, created real, changed real, words text not null);
create index if not exists things_place on things(folder, name, id);
create index if not exists things_style on things(style) where style != '';
create index if not exists things_asked on things(asked) where asked = 1;
create table if not exists links(thing integer not null, kind text not null, ref text not null, primary key(thing, kind, ref)) without rowid;
create index if not exists links_ref on links(kind, ref);
create table if not exists log(id integer primary key, thing integer not null, at real, by text, kind text, text text, png text not null default '', wav text not null default '', extra text not null default '');
create index if not exists log_thing on log(thing, id);
create table if not exists meta(one integer primary key check(one = 1), version integer);
create table if not exists undo(thing integer primary key, folder text not null);
create table if not exists moved(one integer primary key check(one = 1), version integer, info text not null);
insert or ignore into meta values(1, 0);'''


@contextlib.contextmanager
def _open(folder, write=False):
    """The database, or None when a project has no assets yet and nothing is written."""
    path = folder/FILE
    if not write and not path.exists():
        yield None
        return
    db = sqlite3.connect(path, timeout=10)
    try:
        if write:
            db.executescript(TABLES)
            with db:
                db.execute('begin immediate')
                yield db
                db.execute('update meta set version = version+1')
        else:
            db.execute('pragma query_only = on')
            yield db
    finally:
        db.close()


def _words(name, folder, about):
    return ' '.join(f'{name} {folder} {about}'.casefold().split())


def ident(n):
    return f'A{n}'


def number(ident_):
    require(isinstance(ident_, str) and re.fullmatch(r'A[1-9]\d{0,9}', ident_), 'Use an asset ID such as A12')
    return int(ident_[1:])


# ---------------------------------------------------------------- reading

def version(store):
    """Changes with every write, so that a page knows when to read again."""
    with _open(store.folder) as db:
        return db.execute('select version from meta').fetchone()[0] if db else -1


COLUMNS = 'id, name, folder, about, png, wav, style, asked, created, changed'


def _row(r):
    return dict(zip(('n', 'name', 'folder', 'about', 'png', 'wav', 'style', 'asked', 'created', 'changed'), r), id=ident(r[0]))


def busy(s):
    """({asset numbers that need the user}, {being made now}) from the ledger. Files are task IDs that the caller joins."""
    from . import looks, planning
    groups = looks.view(s)['groups']
    link = {g: int(x['asset'][1:]) for g, x in groups.items() if x.get('asset')}
    you = {link[g] for g in looks.yours(s) if g in link}
    go = {link[j['group']] for j in planning.jobs(s).values() if j['kind'] == 'look' and j['status'] in ('ready', 'running') and j.get('group') in link}
    working = (s.get('build') or {}).get('auto', {}).get('run', {}).get('state') in ('starting', 'running')
    files = {k for k, t in s['tasks'].items() if t['status'] in ('running', 'validating') or working and t['status'] == 'ready'}
    return you, go, files


def marks(store, s):
    """({needs the user}, {being made}) as asset numbers."""
    from . import looks, sounds
    you, go, files = busy(s)
    with _open(store.folder) as db:
        if db:
            for f in files:
                go |= {r[0] for r in db.execute("select thing from links where kind='file' and ref=?", (f,))}
            if not looks.with_lead(s):
                for k in sounds.waiting(s):
                    r = sounds.view(s)[k]
                    for x in r['sounds']:
                        you |= {q[0] for q in db.execute("select thing from links where kind='sound' and ref=?", (r['title']+'/'+x['title'],))}
    return you, go


def find(store, folder='', words='', only=None, asked=False, style=None):
    """Asset numbers in the order they are shown. only: a set of numbers to stay within."""
    where, args = [], []
    if folder:
        where.append('(folder = ? or (folder >= ? and folder < ?))')
        args += [folder, folder+'/', folder+'0']                       # '0' comes right after '/'
    for w in words.casefold().split()[:8]:
        where.append("words like ? escape '\\'")
        args.append('%'+re.sub(r'([%_\\])', r'\\\1', w)+'%')
    if asked:
        where.append('asked = 1')
    if style is not None:
        where.append('style = ?')
        args.append(style)
    with _open(store.folder) as db:
        if not db:
            return []
        out = [r[0] for r in db.execute('select id from things'+(' where '+' and '.join(where) if where else '')+' order by folder, name, id', args)]
    return [n for n in out if n in only] if only is not None else out


def rows(store, numbers):
    """{number: row} for a few assets, such as the ones on screen."""
    numbers = list(numbers)[:500]
    with _open(store.folder) as db:
        if not db or not numbers:
            return {}
        return {r[0]: _row(r) for r in db.execute(f"select {COLUMNS} from things where id in ({','.join('?'*len(numbers))})", numbers)}


def folders(store):
    """({folder: number of assets in it and below}, {style: number of assets that follow it})"""
    with _open(store.folder) as db:
        if not db:
            return {}, {}
        out = Counter()
        for f, n in db.execute('select folder, count(*) from things group by folder'):
            parts = f.split('/')
            for i in range(1, len(parts)+1):
                out['/'.join(parts[:i])] += n
        return dict(sorted(out.items())), dict(db.execute("select style, count(*) from things where style != '' group by style order by style").fetchall())


def links(store, n):
    out = {k: [] for k in KINDS}
    with _open(store.folder) as db:
        for k, ref in db.execute('select kind, ref from links where thing=? order by kind, ref', (n,)) if db else ():
            out[k].append(ref)
    return out


def linked(store, kind, refs):
    """Numbers of the assets with one of these links. It uses the index, so the size of the shelf does not matter."""
    with _open(store.folder) as db:
        return [n for n, in db.execute('select distinct thing from links where kind=? and ref in (select value from json_each(?))', (kind, json.dumps(refs)))] if db and refs else []


def hashes(folder):
    """Every stored object that assets use, for the storage check and cleaning up."""
    with _open(folder) as db:
        if not db:
            return set()
        turns = {json.loads(x)['spin'] for x, in db.execute("select extra from log where kind='version' and extra like '%spin%'")}
        return turns | {h for q in ('select png from things', 'select wav from things', 'select png from log', 'select wav from log') for h, in db.execute(q) if h}


def turn(store, n, png):
    """dict(spin, turns, across) of a version that was turned around, or None."""
    with _open(store.folder) as db:
        r = db.execute("select extra from log where thing=? and png=? and extra like '%spin%' order by id desc limit 1", (n, png)).fetchone() if db else None
    return json.loads(r[0]) if r else None


def portraits(store):
    """Pictures that show one asset by itself, as hashes. Screens are left out: they show the project."""
    with _open(store.folder) as db:
        return {h for h, in db.execute("select l.png from log l join things t on t.id=l.thing where l.kind='version' and l.png != '' and l.extra not like '%view%' and t.folder not like 'Screens%'")} if db else set()


def who(s, folder, ident_=''):
    """(who chooses how it looks: you or lead, the folder that says so or '' when the asset has its own answer, None for the whole project)"""
    from .run_limits import limits
    table = s.get('asset_who') or {}
    if ident_ in table:
        return table[ident_], ''
    while folder:
        if '/'+folder in table:
            return table['/'+folder], folder
        folder = folder.rpartition('/')[0]
    return 'lead' if (s.get('build') or {}).get('auto') and limits(s).get('lead_looks') else 'you', None


def history(store, s, n):
    """The branch of one asset, oldest first. Nodes: dict(kind='said'|'picture'|'choice', title, text, png, wav, alt=[node], now, at, ...)"""
    from . import looks
    row = rows(store, [n]).get(n)
    if not row:
        return []
    out = []
    with _open(store.folder) as db:
        for i, at, by, kind, text, png, wav, extra in db.execute('select id, at, by, kind, text, png, wav, extra from log where thing=? order by id', (n,)):
            if kind == 'version':
                out.append(dict(kind='picture', title=text or 'In the game', text='', png=png, wav=wav, at=at, log=i, alt=[]))
            else:
                out.append(dict(kind='said', by=by, text=text, at=at, title='', png='', alt=[]))
    v = looks.view(s)
    for g in links(store, n)['look']:
        x = v['groups'].get(g)
        if not x:
            continue
        items = [i for i in looks.rows(s, g) if i['png'] and not i.get('withdrawn')]
        node = lambda i, text: dict(kind='picture', title=i['title'], text=text, png=i['png'], at=i['created'], look=i['id'], group=g, alt=[])
        chosen = [i for i in items if i['id'] in x['chosen']]
        rest = [node(i, 'Not chosen') for i in items if i['id'] not in x['chosen']]
        if chosen:
            first = dict(node(chosen[0], ('You' if x['by'] != 'lead' else 'The lead')+' chose this one'), at=x.get('ended') or x['created'], alt=[node(i, 'Also chosen') for i in chosen[1:]]+rest)
            out.append(first)
            for k, text in enumerate([x['note']]*bool(x['note'])+looks.changed(s, g)):
                out.append(dict(kind='said', by='user' if x['by'] != 'lead' or k else 'lead', text=text, at=first['at']+.001*(k+1), title='', png='', alt=[]))
        elif items:
            out.append(dict(kind='choice', title='Which one?' if looks.ready(s, g) else 'Being drawn', text=x['question'], png='', at=x['created'], group=g, alt=[dict(r, text='An option') for r in rest]))
    out.sort(key=lambda r: r['at'] or 0)
    now = next((r for r in reversed(out) if r['kind'] == 'picture' and (r['png'] and r['png'] == row['png'] or not r['png'] and r.get('wav') and r['wav'] == row['wav'])), None)
    if now:
        now['now'] = True
    return out


# ---------------------------------------------------------------- writing

def _folder(text):
    parts = [' '.join(p.split()) for p in str(text).replace('\\', '/').split('/')]
    require(1 <= len(parts) <= 6 and all(0 < len(p) <= 40 and p not in ('.', '..') and p.isprintable() for p in parts), 'folder: 1 to 6 names of up to 40 characters, such as World/Trees')
    return '/'.join(parts)


def _text(value, limit, name, empty=True):
    require(isinstance(value, str) and len(value.strip()) <= limit and (empty or value.strip()), f'{name}: up to {limit} characters')
    return safe(' '.join(value.split()) if limit <= 200 else value.strip())


def _say(db, n, by, text, kind='said', png='', wav='', extra=''):
    db.execute('insert into log(thing, at, by, kind, text, png, wav, extra) values(?,?,?,?,?,?,?,?)', (n, time.time(), by, kind, text, png, wav, extra))


def _group(s, ident_, folder, group):
    """The choice of pictures follows the answer of this asset or its folder."""
    from . import looks
    g = looks.view(s)['groups'].get(group)
    if g is not None:
        g.update(asset=ident_, folder=folder)


def save(store, items, actor='lead', epoch=None):
    """Add assets or change them. Returns their IDs in the same order."""
    from . import design, looks, sounds, succession
    require(isinstance(items, list) and 0 < len(items) <= BATCH, f'Send 1 to {BATCH} assets')
    with store.edit({'assets': len(items)}, actor, acquire=True) as s:
        require(epoch is None or succession.epoch(s) == epoch, 'Lead changed')
        paths, out = {t['path']: k for k, t in s['tasks'].items()}, []
        sections, v = design.view(s)['sections'], looks.view(s)
        heard = {r['title']+'/'+x['title']: x['wav'] for r in sounds.view(s).values() for x in r['sounds']}
        with _open(store.folder, True) as db:
            for at, a in enumerate(items):
                where = f'assets[{at}]'
                require(isinstance(a, dict) and set(a) <= {'id', 'name', 'folder', 'about', 'style', 'files', 'looks', 'sections', 'sound'}, where+': unknown field')
                old = db.execute(f'select {COLUMNS} from things where id=?', (number(a['id']),)).fetchone() if 'id' in a else None
                require('id' not in a or old, f"{where}: no asset {a.get('id')}")
                require(old or {'name', 'folder'} <= set(a), where+': a new asset needs name and folder')
                row = _row(old) if old else dict(name='', folder='', about='', style='')
                name = _text(a['name'], 80, where+'.name', False) if 'name' in a else row['name']
                folder = _folder(a['folder']) if 'folder' in a else row['folder']
                about = _text(a['about'], 400, where+'.about') if 'about' in a else row['about']
                style = _text(a['style'], 60, where+'.style') if 'style' in a else row['style']
                now, words = time.time(), _words(name, folder, about)
                if old:
                    n = old[0]
                    db.execute('update things set name=?, folder=?, about=?, style=?, words=?, changed=? where id=?', (name, folder, about, style, words, now, n))
                else:
                    n = db.execute('insert into things(name, folder, about, style, words, created, changed) values(?,?,?,?,?,?,?)', (name, folder, about, style, words, now, now)).lastrowid
                for field, kind in (('files', 'file'), ('looks', 'look'), ('sections', 'section'), ('sound', 'sound')):
                    if field not in a:
                        continue
                    refs = ['/'.join(x.strip() for x in a[field].split('/', 1))] if field == 'sound' and isinstance(a[field], str) else a[field]
                    require(isinstance(refs, list) and len(refs) <= 32 and all(isinstance(r, str) for r in refs), f'{where}.{field}: a list of names')
                    refs = [paths.get(r, r) for r in refs] if kind == 'file' else refs
                    known = s['tasks'] if kind == 'file' else v['groups'] if kind == 'look' else sections if kind == 'section' else heard
                    wrong = [r for r in refs if r not in known]
                    require(not wrong, f"{where}.{field}: not known: {', '.join(wrong)[:160]}"+('. Use the title of the recorded set, / and the title of the sound' if field == 'sound' else ''))
                    db.execute('delete from links where thing=? and kind=?', (n, kind))
                    db.executemany('insert or ignore into links values(?,?,?)', [(n, kind, r) for r in refs])
                    if kind == 'sound' and refs:
                        db.execute('update things set wav=? where id=?', (heard[refs[0]], n))
                    if kind == 'look':
                        for g in refs:
                            chosen = [i for i in looks.latest(s, g) if i['id'] in v['groups'][g]['chosen']]
                            if chosen:
                                db.execute("update things set png=? where id=? and png=''", (chosen[0]['png'], n))
                for g, in db.execute("select ref from links where thing=? and kind='look'", (n,)).fetchall():
                    _group(s, ident(n), folder, g)
                out.append(ident(n))
    return out


def remove(store, ids, why, epoch=None):
    """Take assets off the shelf. Their files and pictures stay where they are."""
    from . import looks, succession
    why = _text(why, 300, 'why', False)
    require(isinstance(ids, list) and 0 < len(ids) <= BATCH, f'Name 1 to {BATCH} assets')
    with store.edit({'assets_removed': ids[:20], 'why': why}, 'lead', acquire=True) as s:
        require(epoch is None or succession.epoch(s) == epoch, 'Lead changed')
        numbers = [number(i) for i in ids]
        with _open(store.folder, True) as db:
            for n in numbers:
                require(db.execute('delete from things where id=?', (n,)).rowcount, 'No asset '+ident(n))
                db.execute('delete from links where thing=?', (n,))
                db.execute('delete from log where thing=?', (n,))
        for g in looks.view(s)['groups'].values():
            if g.get('asset') in ids:
                g.pop('asset'), g.pop('folder', None)
        for i in ids:
            (s.get('asset_who') or {}).pop(i, None)


def built(store, ident_, png, title, turn=None):
    """A picture of how it looks now. It becomes the picture of the asset and closes what the user asked for."""
    n = number(ident_)
    with _open(store.folder, True) as db:
        require(db.execute('update things set png=?, asked=0, changed=? where id=?', (png, time.time(), n)).rowcount, 'No asset '+ident_)
        _say(db, n, 'lead', title, 'version', png, extra=json.dumps(turn) if turn else '')


def chosen(store, s, group):
    """A design picture was chosen: show it until something is built."""
    from . import looks
    g = looks.view(s)['groups'].get(group) or {}
    first = next((i for i in looks.latest(s, group) if i['id'] in g.get('chosen', [])), None)
    if g.get('asset') and first and (store.folder/FILE).exists():
        n = number(g['asset'])
        with _open(store.folder, True) as db:
            if not db.execute("select 1 from log where thing=? and kind='version'", (n,)).fetchone():
                db.execute('update things set png=?, changed=? where id=?', (first['png'], time.time(), n))


def heard(store, title, sounds_):
    """New recordings of a set: assets that stand for one of its sounds get the new one."""
    if not (store.folder/FILE).exists():
        return
    with _open(store.folder, True) as db:
        for x in sounds_:
            for n, old in db.execute("select t.id, t.wav from things t join links l on l.thing=t.id where l.kind='sound' and l.ref=?", (title+'/'+x['title'],)).fetchall():
                if old != x['wav']:
                    db.execute('update things set wav=?, asked=0, changed=? where id=?', (x['wav'], time.time(), n))
                    _say(db, n, 'lead', 'Recorded', 'version', wav=x['wav'])


def link_look(store, s, ident_, group):
    """A new question with pictures about this asset. Called inside the ledger edit that creates the group."""
    n = number(ident_)
    with _open(store.folder, True) as db:
        row = db.execute('select folder from things where id=?', (n,)).fetchone()
        require(row, 'No asset '+ident_)
        db.execute('insert or ignore into links values(?,?,?)', (n, 'look', group))
    _group(s, ident_, row[0], group)


# ---------------------------------------------------------------- the operator

def ask(store, numbers, note, actor='operator'):
    """The user wants something different about these assets. The lead gets the words; each asset keeps them."""
    from . import notices
    note = _text(note, NOTE, 'What should be different', False)
    numbers = list(dict.fromkeys(numbers))
    require(0 < len(numbers) <= 100_000, 'Pick at least one asset')
    with store.edit({'assets_asked': len(numbers), 'first': [ident(n) for n in numbers[:20]]}, actor, acquire=True) as s:
        with _open(store.folder, True) as db:
            now, names = time.time(), []
            for n in numbers:
                r = db.execute('select name from things where id=?', (n,)).fetchone()
                require(r, 'An asset is gone. Look again')
                names.append(f'{ident(n)} {r[0]}')
            db.executemany('update things set asked=1, changed=? where id=?', [(now, n) for n in numbers])
            db.executemany("insert into log(thing, at, by, kind, text) values(?,?,'user','said',?)", [(n, now, note) for n in numbers])
        notices.add(s, 'assets', f"Assets: the user wants a change to {', '.join(names[:3])}{f' and {len(names)-3} more' if len(names) > 3 else ''}: {note[:300]} (hads_assets with asked=true lists them)")


def decide_who(store, key, value):
    """key: /Folder or an asset ID. value: you, lead, or '' to follow what is above it."""
    from . import notices
    require(isinstance(key, str) and (key.startswith('/') and _folder(key[1:]) == key[1:] or re.fullmatch(r'A\d+', key)), 'Unknown asset or folder')
    require(value in WHO or value == '', 'Unknown answer')
    with store.edit({'asset_who': key, 'value': value}, 'operator', acquire=True) as s:
        table = s.setdefault('asset_who', {})
        table.pop(key, None)
        if value:
            table[key] = value
        what = 'folder '+key[1:] if key[0] == '/' else 'asset '+key
        notices.add(s, 'assets', f"Who chooses how things look, {what}: {dict(you='the user', lead='you, the lead').get(value, 'as the folder above it or the whole project')}")


def _place(db, s, where, args, new, more=()):
    """Give the assets that where selects a new folder, an SQL expression, and remember the old ones for undo. Returns how many."""
    db.execute('delete from undo')
    n = db.execute('insert into undo select id, folder from things where '+where, args).rowcount
    _settle(db, s, new, more)
    return n


def _settle(db, s, new, more=()):
    """The folder, the search words and the design pictures of every asset in the undo table."""
    from . import looks
    db.create_function('fold', 3, _words, deterministic=True)
    db.execute(f'update things set folder={new}, changed=? where id in (select thing from undo)', (*more, time.time()))
    db.execute('update things set words=fold(name, folder, about) where id in (select thing from undo)')
    for g, x in looks.view(s)['groups'].items():
        row = x.get('asset') and db.execute('select t.folder from things t join undo u on u.thing=t.id where t.id=?', (number(x['asset']),)).fetchone()
        if row:
            _group(s, x['asset'], row[0], g)


def _keep_undo(db, **info):
    # _open counts one version up when this write ends. Any later write makes the number differ, and then undo is over.
    db.execute('insert or replace into moved select 1, version+1, ? from meta', (json.dumps(info),))


def move(store, numbers, folder):
    """Put these assets in one folder, a new one or one that exists."""
    from . import notices
    folder, numbers = _folder(folder), list(dict.fromkeys(numbers))
    require(numbers, 'Pick at least one asset')
    with store.edit({'assets_moved': len(numbers), 'folder': folder, 'first': [ident(n) for n in numbers[:20]]}, 'operator', acquire=True) as s:
        with _open(store.folder, True) as db:
            picks = json.dumps(numbers)
            require(db.execute('select count(*) from things where id in (select value from json_each(?))', (picks,)).fetchone()[0] == len(numbers), 'An asset is gone. Look again')
            n = _place(db, s, 'id in (select value from json_each(?)) and folder != ?', (picks, folder), '?', (folder,))
            require(n, 'Already in that folder')
            _keep_undo(db, what='move', count=n, folder=folder)
            first = [f'{ident(i)} {name}' for i, name in db.execute('select t.id, t.name from things t join undo u on u.thing=t.id order by t.id limit 3')]
        notices.add(s, 'assets', f"Assets: the user moved {', '.join(first)}{f' and {n-3:,} more' if n > 3 else ''} to the folder {folder}. Leave them there")


def rename(store, folder, name):
    """Another name for a folder. Everything in it and below it comes along, and so do the answers to who chooses."""
    from . import notices
    name = ' '.join(str(name).split())
    require(name and '/' not in name and '\\' not in name, 'Write one name, without a slash')
    new = _folder((folder.rpartition('/')[0]+'/' if '/' in folder else '')+name)
    require(new != folder, 'It already has that name')
    below, inside = '(folder = ? or (folder >= ? and folder < ?))', lambda f: (f, f+'/', f+'0')
    with store.edit({'asset_folder': folder, 'renamed': new}, 'operator', acquire=True) as s:
        before = dict(s.get('asset_who') or {})
        with _open(store.folder, True) as db:
            require(not db.execute('select 1 from things where '+below+' limit 1', inside(new)).fetchone(), 'There is already a folder with that name. Pick the assets and move them there instead')
            n = _place(db, s, below, inside(folder), '? || substr(folder, ?)', (new, len(folder)+1))
            require(n, 'This folder is gone')
            under = lambda key, f: key == '/'+f or key.startswith('/'+f+'/')
            who_ = {k: v for k, v in before.items() if not under(k, new)}           # an answer left by an older folder of that name
            who_ = {'/'+new+k[len(folder)+1:] if under(k, folder) else k: v for k, v in who_.items()}
            if who_ != before:
                s['asset_who'] = who_
            _keep_undo(db, what='rename', count=n, folder=new, old=folder, before=before, after=who_)
        notices.add(s, 'assets', f'Assets: the user renamed the folder {folder} to {new}, with everything in it. Use the new name from now on')


def _last_move(db, s):
    row = db.execute('select info from moved join meta on moved.version=meta.version').fetchone()
    info = json.loads(row[0]) if row else None
    return info if info and ('after' not in info or info['after'] == (s.get('asset_who') or {})) else None


def last_move(store, s):
    """dict(what='move' | 'rename', count, folder, ...) while it can be taken back, else None."""
    with _open(store.folder) as db:
        return _last_move(db, s) if db and db.execute("select 1 from sqlite_master where name='moved'").fetchone() else None


def undo_move(store):
    """Put everything back where it was before the last move or new folder name."""
    from . import notices
    with store.edit({'assets_move_undone': True}, 'operator', acquire=True) as s:
        with _open(store.folder, True) as db:
            r = _last_move(db, s)
            require(r, 'Something changed after that, so it can not be taken back. Move them again instead')
            _settle(db, s, '(select u.folder from undo u where u.thing=things.id)')
            if 'before' in r and r['before'] != r['after']:
                s['asset_who'] = r['before']
            db.execute('delete from undo')
            db.execute('delete from moved')
        what = f"the new name {r['folder']} of a folder. It is {r['old']} again" if r['what'] == 'rename' else f"moving {r['count']:,} asset{'s' if r['count'] != 1 else ''} to {r['folder']}. They are back where they were"
        notices.add(s, 'assets', 'Assets: the user took back '+what)


def back(store, n, node):
    """An earlier picture counts again. The lead brings the files back in line; nothing is thrown away."""
    from . import design, looks, notices
    require(node.get('png'), 'There is no picture to go back to')
    title = node['title']
    with store.edit({'asset_back': ident(n), 'png': node['png']}, 'operator', acquire=True) as s:
        if node.get('look'):
            g = looks.state(s)['groups'].get(node['group'])
            item = looks.state(s)['items'].get(node['look'])
            require(g and item and g['status'] == 'chosen' and g['section'] in design.current(s), 'This picture can not be chosen again. Ask for other ideas instead')
            g.update(chosen=[item['id']], note='', by='operator', ended=time.time())
            looks.attach(s, g, [item])
        with _open(store.folder, True) as db:
            require(db.execute('update things set png=?, asked=1, changed=? where id=?', (node['png'], time.time(), n)).rowcount, 'This asset is gone')
            _say(db, n, 'user', f'Go back to {title}.')
            if not node.get('look'):
                _say(db, n, 'user', title, 'version', node['png'])
        notices.add(s, 'assets', f"Asset {ident(n)}: the user goes back to {title}. "+('That design picture is the reference again. ' if node.get('look') else 'That was an earlier built version. ')
                    +'Repair the files that show it, then take a new picture with asset')


def gather(store):
    """Fill the shelf from what a project already has: chosen design pictures and recorded sounds. Returns how many."""
    from . import looks, sounds
    s = store.read()
    with _open(store.folder) as db:
        taken = {(k, r) for k, r in db.execute('select kind, ref from links')} if db else set()
    items = []
    for g, x in looks.view(s)['groups'].items():
        first = next((i for i in looks.rows(s, g) if i['id'] in x['chosen'] and i['png']), None)
        if first and ('look', g) not in taken:
            items.append(dict(name=first['title'][:80], folder='Chosen pictures', about=x['question'][:400], looks=[g], sections=[x['section']] if x['section'] in s['design']['sections'] else []))
    for r in sounds.view(s).values():
        items += [dict(name=x['title'], folder='Sounds', sound=r['title']+'/'+x['title']) for x in r['sounds'] if ('sound', r['title']+'/'+x['title']) not in taken]
    for i in range(0, len(items), BATCH):
        save(store, items[i:i+BATCH], 'operator')
    return len(items)


# ---------------------------------------------------------------- styles

def reach(store, s, style):
    """What a change of this style touches, with what such work cost and took in this project so far."""
    from . import pace
    from .run_limits import limits
    with _open(store.folder) as db:
        if not db:
            return dict(assets=0, drawings=0, files=0, cost=None, seconds=None)
        count = db.execute('select count(*) from things where style=?', (style,)).fetchone()[0]
        drawn = db.execute("select count(distinct l.ref) from links l join things t on t.id=l.thing where t.style=? and l.kind='look'", (style,)).fetchone()[0]
        files = db.execute("select count(distinct l.ref) from links l join things t on t.id=l.thing where t.style=? and l.kind='file'", (style,)).fetchone()[0]
    done = {'Design pictures': [], 'Files': []}
    for u in s['usage'].values():
        if u['state'] == 'settled' and pace.took(u) and pace.kind(s, u) in done:
            done[pace.kind(s, u)].append((u.get('cost') or 0, pace.took(u)))
    cost = seconds = 0
    for kind, n in (('Design pictures', drawn), ('Files', files)):
        if n and len(done[kind]) < 3:
            return dict(assets=count, drawings=drawn, files=files, cost=None, seconds=None)
        if n:
            cost += n*median(c for c, _ in done[kind])
            seconds += n*median(t for _, t in done[kind])
    return dict(assets=count, drawings=drawn, files=files, cost=cost, seconds=seconds/max(1, limits(s)['concurrency']))


def style_ask(store, style, note, trial):
    """Change a style everywhere, or first on three assets."""
    note = _text(note, NOTE, 'What should be different', False)
    all_ = find(store, style=style)
    require(all_, 'Nothing follows this style')
    known = (store.read().get('asset_styles') or {}).get(style) or {}
    before = {number(i) for i in known.get('trial', [])}
    few = trial and len(all_) > 3
    numbers = all_[:3] if few else [n for n in all_ if n not in before] or all_
    ask(store, numbers, ('Style '+style+': ' if few or not before else 'Style '+style+', like the ones you tried: ')+note)
    with store.edit({'asset_style': style}, 'operator', acquire=True) as s:
        row = s.setdefault('asset_styles', {}).setdefault(style, {})
        row.update(note=note, asked=len(numbers), at=time.time(), step='trial' if few else 'all', trial=[ident(n) for n in all_[:3]] if few else [])
    return len(numbers)


def style_end(store, style):
    with store.edit({'asset_style_done': style}, 'operator', acquire=True) as s:
        (s.get('asset_styles') or {}).get(style, {}).update(step='', trial=[])


def style_state(store, s, style):
    """dict(step='' | 'trial' | 'all', note, done, total) of the last change of this style."""
    r = (s.get('asset_styles') or {}).get(style) or {}
    if not r.get('step'):
        return dict(step='', note='', done=0, total=0)
    if r['step'] == 'trial':
        left = sum(x['asked'] for x in rows(store, [number(i) for i in r['trial']]).values())
    else:
        left = len(find(store, style=style, asked=True))
    return dict(step=r['step'], note=r['note'], done=max(0, r['asked']-left), total=r['asked'])


# ---------------------------------------------------------------- the lead

def schema():
    text = lambda n, about='': dict(type='string', minLength=1, maxLength=n, **({'description': about} if about else {}))
    names = lambda about: dict(type='array', maxItems=32, items=dict(type='string'), description=about)
    return dict(
        id=text(12, 'Read one asset with its branch'), find=text(200, 'Read assets with these words'), folder=text(250, 'Read assets in this folder'),
        asked=dict(type='boolean', description='true: only those the user wants changed'), offset=dict(type='integer', minimum=0),
        save=dict(type='array', minItems=1, maxItems=BATCH, description='Add assets, or change one by its id. Several hundred go in several calls', items=dict(type='object', additionalProperties=False, properties=dict(
            id=text(12), name=text(80, 'What the user calls it'), folder=text(250, 'For example Characters or World/Trees'), about=dict(type='string', maxLength=400), style=dict(type='string', maxLength=60, description='Name of the look it follows together with others'),
            files=names('Assignment IDs or paths that make or draw it'), looks=names('Groups of hads_look about it'), sections=names('Design sections about it'),
            sound=text(170, 'For a sound: title of the set / title of the sound, as recorded with hads_sounds')))),
        done=dict(type='array', minItems=1, maxItems=BATCH, description='What the user asked for is done and no new picture shows it', items=dict(type='object', additionalProperties=False, required=['id', 'note'], properties=dict(id=text(12), note=text(300)))),
        remove=dict(type='object', additionalProperties=False, required=['ids', 'why'], properties=dict(ids=dict(type='array', minItems=1, maxItems=BATCH, items=dict(type='string')), why=text(300))))


def summary(store, s):
    """For hads_status. Small, also with very many assets."""
    if not (store.folder/FILE).exists():
        return {}
    tree, styles = folders(store)
    asked = find(store, asked=True)
    first = rows(store, asked[:8])
    changing = {k: dict(note=v['note'][:300], first_on=v['trial'] or 'all of them') for k, v in (s.get('asset_styles') or {}).items() if v.get('step') and style_state(store, s, k)['done'] < v['asked']}
    out = dict(total=sum(n for f, n in tree.items() if '/' not in f), folders={f: n for f, n in list(tree.items())[:30]}, styles=dict(list(styles.items())[:12]), asked=len(asked),
               asked_first=[f"{r['id']} {r['name']}" for n in asked[:8] if (r := first.get(n))], styles_changing=changing,
               who_chooses={k.lstrip('/'): v for k, v in list((s.get('asset_who') or {}).items())[:20]})
    return {k: v for k, v in out.items() if v}


def lead(store, s, args):
    """The hads_assets tool."""
    from . import succession
    require(isinstance(args, dict) and set(args) <= set(schema()), 'Unknown field')
    epoch, writes = succession.epoch(s), {'save', 'done', 'remove'} & set(args)
    require(not writes or len(args) == 1, 'Read and write in separate calls, one kind of change at a time')
    if 'save' in args:
        from . import godot
        ids = save(store, args['save'], epoch=epoch)
        return dict(saved=ids, note='The user sees them on the Assets page. Give each one a picture: '+('hads_godot thing for a 3D thing, or picture for a scene, with asset.' if godot.is_godot(s) else 'hads_look picture with asset.'))
    if 'remove' in args:
        r = args['remove']
        require(isinstance(r, dict) and set(r) == {'ids', 'why'}, 'remove needs ids and why')
        remove(store, r['ids'], r['why'], epoch)
        return dict(removed=len(r['ids']))
    if 'done' in args:
        items = args['done']
        require(isinstance(items, list) and 0 < len(items) <= BATCH and all(isinstance(d, dict) and set(d) == {'id', 'note'} for d in items), 'done needs id and note')
        with store.edit({'assets_done': len(items)}, 'lead', acquire=True) as now:
            require(succession.epoch(now) == epoch, 'Lead changed')
            with _open(store.folder, True) as db:
                for d in items:
                    n = number(d['id'])
                    require(db.execute('update things set asked=0, changed=? where id=?', (time.time(), n)).rowcount, 'No asset '+d['id'])
                    _say(db, n, 'lead', _text(d['note'], 300, 'note', False))
        return dict(done=len(items))
    if not args:
        return summary(store, s) or dict(note='No assets yet. Add each thing the user can see or hear with save: name and folder, and what makes it.')
    if 'id' in args:
        n = number(args['id'])
        row = rows(store, [n]).get(n)
        require(row, 'No asset '+args['id'])
        chooses, place = who(s, row['folder'], row['id'])
        ref = links(store, n)
        return dict({k: row[k] for k in ('id', 'name', 'folder', 'about', 'style') if row[k]}, asked=bool(row['asked']), who_chooses='you' if chooses == 'lead' else 'the user', **{k: v for k, v in ref.items() if v},
                    paths=[s['tasks'][t]['path'] for t in ref['file'] if t in s['tasks']],
                    branch=[{k: v for k, v in dict(what=h['kind'], by=h.get('by'), title=h['title'], text=h['text'], counts_now=h.get('now'), not_chosen=[a['title'] for a in h['alt']]).items() if v} for h in history(store, s, n)][-30:])
    at = args.get('offset', 0)
    require(type(at) is int and at >= 0 and type(args.get('asked', False)) is bool, 'Invalid offset or asked')
    require(all(isinstance(args.get(k, ''), str) for k in ('find', 'folder')), 'find and folder must be text')
    found = find(store, args.get('folder', ''), args.get('find', ''), asked=args.get('asked', False))
    page = rows(store, found[at:at+60])
    last = {}
    if args.get('asked'):
        with _open(store.folder) as db:
            for n in page:
                r = db.execute("select text from log where thing=? and by='user' and kind='said' order by id desc limit 1", (n,)).fetchone()
                last[n] = r[0] if r else ''
    return dict(total=len(found), next_offset=at+60 if at+60 < len(found) else None,
                assets=[{k: v for k, v in dict(id=r['id'], name=r['name'], folder=r['folder'], style=r['style'], wants=last.get(n), asked=bool(r['asked']) or None, no_picture=not r['png'] and not r['wav'] or None).items() if v}
                        for n in found[at:at+60] if (r := page.get(n))])
