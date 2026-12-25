"""Projects that belong together: a map generator, an engine, a game. This project uses the ones it is linked to.

state['linked'] = {name: dict(id, folder, steer, since)}. Only the user links, unlinks and says whether the lead may also
steer. The other project keeps its own ledger, limits, settings and lead: steering goes through auto.call on its own store,
as if its own lead had called, and store.via marks every event there with the project it came from.

bring copies finished files of the other project into this one. Text files become tasks with origin 'linked' and
t['linked'] = dict(project, id, path, hash). Pictures and sounds are plain files in state['brought'] = {path: the same}.
They change only in their own project. The other store is always read before a transaction is opened here, and nothing is
written there meanwhile, so two linked projects can not wait for each other."""
import contextlib
import os
import sqlite3
import time
from pathlib import Path

from . import adopt, assets, attention, layout, notices, questions, reviews, stages, succession, tracks
from .store import Store, connect, latest, uid
from .workspace import digest, encode, git, manifest, require, scoped

FILES, MEDIA_BYTES, ALL_BYTES = 200, 8_000_000, 40_000_000
MOST = 12                                        # links of one project
REPLY = 60000                                    # characters of a tool reply passed on
# What the lead may read without steering: tool -> the arguments that only read. None: all of them.
READS = dict(hads_status=None, hads_design_read=None, hads_book=('about', 'find', 'history', 'offset'), hads_assets=('id', 'find', 'folder', 'asked', 'offset'),
             hads_files=('folder', 'find', 'read', 'offset'), hads_stage=(), hads_sounds=(), hads_review=('id', 'offset'), hads_design_preview=None,
             hads_symbol_lookup=None, hads_graph=('find', 'about', 'touches', 'way', 'offset'), hads_capabilities=None, hads_run_diagnostics=None, hads_lead_recovery=None)
NEVER = ('hads_linked', 'hads_lead_claim')       # no chains, and the lead of the other project is not replaced


def view(s):
    return s.get('linked') or {}


def summary(s):
    """For hads_status: names only. Looking into the others costs time and is asked for with hads_linked."""
    return {k: 'you may steer it' if v['steer'] else 'read only' for k, v in view(s).items()}


# ---------------------------------------------------------------- the other project

def _auto(s):
    return bool((s.get('build') or {}).get('auto'))


def _open(home, s, name):
    """(store, state) of a linked project, after the checks of its own ledger."""
    require(isinstance(name, str) and name in view(s), 'Not linked: '+str(name)[:64]+'. Linked: '+(', '.join(view(s)) or 'none. The user links projects in Formics'))
    row = view(s)[name]
    try:
        store = Store(name, home)
        now = store.read()
    except (OSError, ValueError, sqlite3.Error):
        raise ValueError(f'{name} can not be opened. Its folder or its records are missing') from None
    require(now['id'] == row['id'] and _auto(now), f'{name} is not the project that was linked. The user has to link it again')
    return store, now


def _finished(now):
    """{path: (hash, task or None)} of what is finished in a project: files that passed their checks and reviews, and approved media."""
    out = {}
    for i in sorted(assets.view(now)['items'].values(), key=lambda i: i['created']):
        if i['decision'] == 'approved' and 'path' in i['target']:
            out[i['target']['path']] = (i['hash'], None)
    for path, r in (now.get('brought') or {}).items():
        out[path] = (r['hash'], None)
    for t in now['tasks'].values():
        # While a new version is being made, the written one still counts.
        h = t.get('stage') if t['status'] == 'verified' else t.get('replace')
        if h and t['status'] != 'cancelled':
            out[t['path']] = (h, t)
    return out


# ---------------------------------------------------------------- how it is going there

def _look(name, row, now):
    """One line about a linked project, from its state."""
    from .accounting import spent
    from .run_limits import limits
    run = now['build']['auto']['run']
    live = [t for t in adopt.work(now).values() if t['status'] != 'cancelled']
    waits = [x['text'] for x in attention.items(now)]
    if stages.choice_open(now):
        waits.insert(0, 'How involved do you want to be?')
    steps = [stages.STEPS[k][0] for k in stages.open_steps(now)] if stages.used(now) else []
    return dict(name=name, ok=True, why='', steer=row['steer'], folder=now['binding']['repo'], goal=now['build'].get('title') or now['goal'], step=' and '.join(steps),
                done=sum(t['status'] == 'verified' for t in live), planned=len(live), running=run['state'] in ('running', 'starting'), state=run['state'],
                reason=run.get('reason') or '', spent=round(spent(now), 4), limit=limits(now)['spend_cap'], waits=waits[:3], waiting=len(waits))


def _gone(name, row, why):
    return dict(name=name, ok=False, why=why, steer=row['steer'], folder=row['folder'], waits=[], waiting=0, running=False)


_SEEN = {}


def glances(home, s):
    """Every linked project in a line, for the Monitor. Runs no Git and reads a ledger again only when it changed."""
    out = []
    for name, row in view(s).items():
        try:
            path = Path(home)/name/'ledger.sqlite'
            require(path.is_file(), 'Its records are missing')
            with contextlib.closing(connect(path)) as db:
                db.execute('pragma busy_timeout=200')
                db.execute('begin')
                seq = db.execute('select max(seq) from events').fetchone()[0]
                key = (str(path), seq, encode(row))
                if _SEEN.get(name, (None,))[0] != key:
                    now = latest(db, name, check_binding=False)
                    require(now['id'] == row['id'] and _auto(now), 'It is not the project that was linked')
                    _SEEN[name] = (key, _look(name, row, now))
            found = _SEEN[name][1]
            out.append(found if Path(found['folder']).is_dir() else _gone(name, row, 'Its folder is missing'))
        except Exception as exc:                 # one broken project must not stop the page of this one
            out.append(_gone(name, row, str(exc) if getattr(exc, 'refusal', False) else 'It can not be read right now'))
    return out


def overview(home, s):
    """hads_linked {}: for the lead."""
    out = {}
    for name, row in view(s).items():
        try:
            _, now = _open(home, s, name)
        except ValueError as exc:
            out[name] = dict(problem=str(exc))
            continue
        r = _look(name, row, now)
        mine = [q for q in questions.view(now).values() if q['status'] == 'open' and q['holder'] == 'lead']
        handoff = now['build'].get('handoff') or {}
        out[name] = {k: v for k, v in dict(
            you_may='read and steer' if row['steer'] else 'only read', goal=r['goal'][:400], step=r['step'], files=f"{r['done']} of {r['planned']} done",
            kinds_of_work=tracks.summary(now), waits_for_user=r['waits'], waits_for_user_total=r['waiting'],
            waits_for_its_lead=dict(reviews=sum(bool(x.get('delegated')) for x in reviews.pending(now).values()), questions=len(mine)),
            running=r['running'], stopped_because='' if r['running'] else r['reason'][:200], spent_usd=r['spent'], limit_usd=r['limit'],
            handoff={k: str(v)[:1200] for k, v in handoff.items() if k in ('summary', 'run')}).items() if v not in ('', {}, [])}
    return dict(linked=out, brought=len(_brought(s)), note='Use project with tool and arguments to look closer or to steer, bring to use finished files here, and check to see whether they are still the newest.'
                if out else 'No linked projects. The user links them in Formics: Lead page, Linked projects.')


# ---------------------------------------------------------------- calling a tool there

def _only_reads(tool, args):
    return tool in READS and (READS[tool] is None or set(args) <= set(READS[tool]))


def steer(store, s, args):
    """One tool of the other project, as if its own lead had called it."""
    from . import auto
    from .lead_view import slim
    require({'project', 'tool'} <= set(args) <= {'project', 'tool', 'arguments'}, 'Use project, tool and arguments')
    tool, given = args['tool'], args.get('arguments', {})
    require(isinstance(given, dict), 'arguments must be an object')
    require(isinstance(tool, str) and tool not in NEVER and any(t['name'] == tool for t in (*auto.TOOLS, auto.GRAPH_TOOL)), 'That tool can not be used in a linked project')
    other, now = _open(store.folder.parent, s, args['project'])
    require(view(s)[args['project']]['steer'] or _only_reads(tool, given),
            f"You may only read {args['project']}. The user can let you steer it on the page Linked projects")
    other.via = s['name']
    ident, before = now['id'], succession.SESSION.get(now['id'])
    # The link of the user is what allows this, so there is no older lead here that could have been replaced.
    succession.SESSION[ident] = succession.epoch(now)
    try:
        data = slim(tool, given, auto.call(other, ident, now['binding']['repo'], tool, given))
    except auto.PlanError as exc:
        exc.detail['project'] = args['project']
        raise
    finally:
        if before is None:
            succession.SESSION.pop(ident, None)
        else:
            succession.SESSION[ident] = before
    pictures = data.pop('_images', []) if isinstance(data, dict) else []
    require(len(encode(data)) <= REPLY, 'That answer is too long. Ask for a part of it')
    return dict(project=args['project'], result=data, **({'_images': pictures} if pictures else {}))


# ---------------------------------------------------------------- using finished files here

def _brought(s):
    """{path here: (record, task or None)}"""
    out = {p: (r, None) for p, r in (s.get('brought') or {}).items()}
    out.update({t['path']: (t['linked'], t) for t in s['tasks'].values() if t.get('linked') and t['status'] != 'cancelled'})
    return out


def locked(s, t):
    """Why this file can not be changed here, or ''."""
    r = t.get('linked')
    return f"{t['path']} comes from the project {r['project']}. Change it in its own project, then use hads_linked bring again." if r and r['project'] in view(s) else ''


def _users(s, paths):
    """Files here that use one of these."""
    ids = {t['id'] for t in s['tasks'].values() if t['path'] in paths}
    return sorted(t['path'] for t in s['tasks'].values() if t['status'] != 'cancelled' and ids & set(t['deps']))


def _wanted(finished, items):
    """The finished files under these names."""
    out = {}
    for name in items:
        clean = name.replace('\\', '/').strip('/')
        hit = [p for p in finished if clean in ('', '.') or p == clean or p.startswith(clean+'/')]
        require(hit, f'Nothing finished under {name[:120]} in that project')
        out.update({p: finished[p] for p in hit})
    return out


def bring(store, s, args):
    b = args['bring']
    require(isinstance(b, dict) and {'project', 'files', 'why'} <= set(b) <= {'project', 'files', 'to', 'why'}, 'bring needs project, files and why')
    require(isinstance(b['files'], list) and 0 < len(b['files']) <= 40 and all(isinstance(x, str) and x for x in b['files']), 'files: 1 to 40 paths or folders of the other project')
    why = adopt._text(b['why'], 400, 'why')
    name = b['project']
    other, now = _open(store.folder.parent, s, name)
    root = layout.root(s)
    to = b.get('to') or (root+'/' if root else '')+'linked/'+name
    require(isinstance(to, str), 'to must be a folder')
    to = to.replace('\\', '/').strip('/')
    chosen = _wanted(_finished(now), b['files'])
    require(len(chosen) <= FILES, f'That is {len(chosen)} files. Bring at most {FILES} at once: name a smaller folder')
    plan, total = [], 0
    for path, (h, t) in sorted(chosen.items()):
        try:
            raw = other.get(h)
        except (OSError, ValueError, sqlite3.Error):
            raise ValueError(f'{path} can not be read in {name}') from None
        total += len(raw)
        problem = adopt.text_problem(path, raw) if t else 'larger than 8 MB' if len(raw) > MEDIA_BYTES else ''
        require(not problem, f'{path}: {problem}')
        plan.append(dict(source=path, path=to+'/'+path, raw=raw, hash=h, task=t))
    require(total <= ALL_BYTES, 'That is more than 40 MB. Bring less at once')
    for p in plan:
        store.put(p['raw'])
    record = dict(project=name, id=now['id'])
    undo = []
    try:
        with store.edit({'brought': len(plan), 'from': name}, 'lead', acquire=True) as here:
            require(succession.epoch(here) == succession.epoch(s) and name in view(here), 'Lead changed, or the project is no longer linked')
            out = _place(here, plan, record, why, undo)
    except BaseException:
        for p, old in reversed(undo):            # the folder and the records stay the same
            p.unlink(missing_ok=True) if old is None else _write(p, old)
        raise
    out['note'] = ('These files are read only here. To change one, change it in its own project and bring it again. Give files that use them their ids in deps.'
                   +(' Look at the files in used_by: they were made for the older version.' if out.get('used_by') else ''))
    return out


def _write(p, raw):
    tmp = p.with_name('.hads-'+uid())
    with tmp.open('xb') as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def _place(s, plan, record, why, undo):
    """Write the files and record them, inside one transaction. undo gets (path, old content) of everything touched."""
    repo, have = s['binding']['repo'], _brought(s)
    owned, media = {t['path'].casefold(): t for t in s['tasks'].values() if t['status'] != 'cancelled'}, assets.owned_paths(s)
    fresh, changed, same = [], [], []
    for p in plan:
        path = p['path']
        require(len(path) <= 240 and layout.allowed(s, path), 'Not a place for files: '+path[:160])
        file, mine = scoped(repo, path), have.get(path)
        now = file.read_bytes() if file.is_file() else None
        if mine:
            r, t = mine
            require(r['id'] == record['id'] and r['path'] == p['source'] and not (t and t.get('previous_redo')), path+' was changed here or comes from somewhere else. Bring it to another folder')
            require(now is not None and digest(now) in (r['hash'], p['hash']), path+' was changed outside Formics. Ask the user to review it')
            (same if r['hash'] == p['hash'] and digest(now) == p['hash'] else changed).append(p)
        else:
            require(not assets.conflict(path, {k for k in owned if k != path.casefold()} | media) and path.casefold() not in owned, path+' is already in the plan')
            # A copy that was cut off by a crash left exactly this content behind.
            require(now is None or digest(now) == p['hash'], path+' already exists here. Bring it to another folder')
            require(not git(repo, 'check-ignore', '--no-index', '--', path, optional=True), 'Git ignores '+path)
            fresh.append(p)
    _unchanged(repo, s['snapshot'], {p['path']: p['hash'] for p in plan})
    for p in fresh+changed:
        file = scoped(repo, p['path'])
        before = file.read_bytes() if file.is_file() else None
        if before == p['raw']:
            continue
        file.parent.mkdir(parents=True, exist_ok=True)
        undo.append((file, before))
        _write(scoped(repo, p['path']), p['raw'])
    ids = {}
    for p in fresh+changed:
        r = dict(record, path=p['source'], hash=p['hash'], at=time.time())
        if not p['task']:
            s.setdefault('brought', {})[p['path']] = r
        elif p in changed and have[p['path']][1]:
            have[p['path']][1].update(stage=p['hash'], evidence=p['hash'], original=p['hash'], linked=r, integration_test=dict(passed=1, source=p['hash']))
        else:
            about = 'From the project '+record['project']+': '+' '.join(p['task']['goal'].split())[:500]
            adopt.add(s, p['path'], about, 'Linked file. '+why, p['hash'], 'linked', linked=r)
    s['snapshot'] = manifest(repo)
    s.pop('profile_report', None)
    paths = {p['path'] for p in plan}
    for t in s['tasks'].values():
        if t['path'] in paths and t.get('linked'):
            ids[t['path']] = t['id']
    show = lambda rows: [dict(path=p['path'], **({'id': ids[p['path']]} if p['path'] in ids else {})) for p in rows]
    used = _users(s, {p['path'] for p in changed})
    return {k: v for k, v in dict(new=show(fresh), updated=show(changed), already_newest=len(same), used_by=used).items() if v}


def _unchanged(repo, snapshot, wanted):
    """Nothing changed outside Formics, apart from files of this very copy that an earlier try left behind."""
    now = manifest(repo)
    if now == snapshot:
        return
    differ = {k for k in {*now['dirty'], *snapshot['dirty']} if now['dirty'].get(k) != snapshot['dirty'].get(k)}
    require((now['head'], now['index']) == (snapshot['head'], snapshot['index']) and all(now['dirty'].get(k) == wanted.get(k, '') for k in differ),
            'Project files changed outside Formics. Ask the user to look at Home in Formics and accept them.')


def check(store, s):
    """Which brought files are out of date, and who uses them."""
    old, gone, problems, cache = [], [], {}, {}
    rows = _brought(s)
    for path, (r, t) in sorted(rows.items()):
        name = r['project']
        if name not in cache:
            try:
                cache[name] = _finished(_open(store.folder.parent, s, name)[1])
            except ValueError as exc:
                cache[name], problems[name] = None, str(exc)
        if cache[name] is None:
            continue
        now = cache[name].get(r['path'])
        row = dict(path=path, project=name, source=r['path'], **({'id': t['id'], 'used_by': _users(s, {path})} if t else {}))
        if not now:
            gone.append(row)
        elif now[0] != r['hash']:
            old.append(row)
    return dict(brought=len(rows), out_of_date=old, **({'no_longer_there': gone} if gone else {}), **({'problems': problems} if problems else {}),
                note='Bring the files in out_of_date again, then look at the files in used_by.' if old else 'Every file that could be checked is the newest.')


# ---------------------------------------------------------------- the tool

def schema():
    text = lambda n, about: dict(type='string', minLength=1, maxLength=n, description=about)
    return dict(
        project=text(64, 'Name of a linked project'),
        tool=text(64, 'A tool of that project, for example hads_status or hads_amend'),
        arguments=dict(type='object', description='The arguments of that tool'),
        bring=dict(type='object', additionalProperties=False, required=['project', 'files', 'why'], properties=dict(
            project=text(64, 'Name of a linked project'),
            files=dict(type='array', minItems=1, maxItems=40, items=text(240, 'Path or folder in the other project')),
            to=text(120, 'Folder here. Without it: linked/ and the name of the project'), why=text(400, 'What they are for'))),
        check=dict(type='boolean', description='true: which brought files are out of date, and which files here use them'))


def lead(store, s, args):
    """The hads_linked tool."""
    require(isinstance(args, dict) and set(args) <= set(schema()), 'Use {}, project with tool, bring or check')
    if not args:
        return overview(store.folder.parent, s)
    if 'bring' in args:
        require(set(args) == {'bring'}, 'Use bring alone')
        return bring(store, s, args)
    if 'check' in args:
        require(args == {'check': True}, 'Use check=true alone')
        return check(store, s)
    return steer(store, s, args)


# ---------------------------------------------------------------- the user

def candidates(home, s):
    """[(name, folder)] of projects that could be linked. Reads no ledger."""
    import json
    out = []
    for p in sorted(Path(home).iterdir(), key=lambda p: p.name.lower()) if Path(home).is_dir() else ():
        if p.name.startswith('_') or p.name == s['name'] or p.name in view(s) or not (p/'ledger.sqlite').is_file():
            continue
        try:
            row = json.loads((p/'claude.json').read_text(encoding='utf8'))
            if '.codex/config.toml' in row['files'] or 'AGENTS.md' in row['files']:       # not a supervised project
                out.append((p.name, row['repo']))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def link(store, name, steer=False):
    s = store.read()
    require(type(steer) is bool, 'Use true or false')
    require(name != s['name'], 'A project can not be linked to itself')
    require(name not in view(s), 'Already linked')
    require(len(view(s)) < MOST, f'A project can use {MOST} others')
    require(_auto(s), 'Only a project with a lead can use others')
    try:
        now = Store(name, store.folder.parent).read()
    except (OSError, ValueError, sqlite3.Error):
        raise ValueError('That project can not be opened. Its folder or its records are missing') from None
    require(_auto(now), 'That project has no lead that plans, so it can not be linked')
    require(now['id'] != s['id'], 'A project can not be linked to itself')
    with store.edit({'linked': name}, 'operator', acquire=True) as here:
        here.setdefault('linked', {})[name] = dict(id=now['id'], folder=now['binding']['repo'], steer=steer, since=time.time())
        notices.add(here, 'linked', f"The user linked the project {name}. You may {'read and steer it' if steer else 'read it'}, with hads_linked")


def unlink(store, name):
    with store.edit({'unlinked': name}, 'operator', acquire=True) as s:
        require(name in view(s), 'Not linked')
        del s['linked'][name]
        notices.add(s, 'linked', f'The user removed the link to the project {name}. Files that came from it stay, and may be changed here now')


def set_steer(store, name, on):
    with store.edit({'linked': name, 'steer': bool(on)}, 'operator', acquire=True) as s:
        require(name in view(s), 'Not linked')
        s['linked'][name]['steer'] = bool(on)
        notices.add(s, 'linked', f"The user {'lets you steer' if on else 'no longer lets you steer'} the linked project {name}")
