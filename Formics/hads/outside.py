"""Changes to project files that Formics did not make: by hand, by another program, or by saving with Git.

Formics stops for them, because a worker must never write over something it does not know. Here the user sees what is
different and can go on with it. Nothing in the folder is changed by this. Files of the plan count from then on in the
version that is there, as if they had just been taken, and the lead is told which ones."""
from pathlib import Path

from . import assets, notices, run_scope
from .workspace import digest, manifest, require, scoped

SHOWN = 12


def _held(t):
    """The hash of the version that Formics wrote, or '' for a file it has not written yet."""
    return (t.get('stage') if t['status'] == 'verified' else t.get('replace')) or ''


def _hash(repo, path):
    p = Path(repo)/path
    return digest(p.read_bytes()) if p.is_file() else ''


def look(s):
    """None when nothing changed, else dict(files=[dict(path, what, task, hash)], state). Changes nothing."""
    repo = s['binding']['repo']
    now = manifest(repo)
    if now == s['snapshot']:
        return None
    rows, known = [], set()
    for k, t in s['tasks'].items():
        h = _held(t)
        if h and t['status'] != 'cancelled':
            known.add(t['path'])
            there = _hash(repo, t['path'])
            if there != h:
                rows.append(dict(path=t['path'], what='changed' if there else 'deleted', task=k, hash=there))
    was = s['snapshot']['dirty']
    for path in sorted({*now['dirty'], *was}-known):
        h = now['dirty'].get(path)
        # A path that left the list was saved with Git, or put back. Its content did not change by that.
        if h and h != was.get(path):
            rows.append(dict(path=path, what='deleted' if h == 'deleted' else 'changed' if path in was else 'new or changed', task='', hash=h))
    return dict(files=rows, state=digest(now))


def words(found):
    """(title, text) for the user."""
    rows = found['files']
    if not rows:
        return 'The project was saved with Git', 'No file of the plan is different. Formics only has to know that this was you.'
    names = '\n'.join(f"{r['path']}: {r['what']}" for r in rows[:SHOWN])+(f'\nand {len(rows)-SHOWN} more' if len(rows) > SHOWN else '')
    return 'Files changed outside Formics' if len(rows) > 1 else 'A file changed outside Formics', names


def accept(store, state):
    """The user says these changes are right. state is the one that was shown."""
    s = store.read()
    require(not run_scope.active(s), 'Work is running. Wait until it has ended')
    require(not s.get('rust_gate'), 'This project has its own check for changed files')
    found = look(s)
    require(found is not None, 'Nothing is different any more')
    require(found['state'] == state, 'The files changed again. Look at the list once more')
    from .adopt import text_problem
    repo, mine = s['binding']['repo'], [r for r in found['files'] if r['task']]
    for r in mine:
        if r['what'] == 'deleted':
            users = [t['path'] for t in s['tasks'].values() if t['status'] != 'cancelled' and r['task'] in t['deps'] and not any(x['task'] == t['id'] and x['what'] == 'deleted' for x in mine)]
            require(not users, f"{r['path']} was deleted, but {', '.join(users[:3])} uses it. Put it back, or ask your lead to take it out of the plan first")
        else:
            raw = scoped(repo, r['path']).read_bytes()
            problem = '' if assets.conflict(r['path'], assets.owned_paths(s)) else text_problem(r['path'], raw)
            require(not problem, f"{r['path']}: {problem}")
            require(store.put(raw) == r['hash'], 'The files changed again. Look at the list once more')
    with store.edit({'outside_changes': len(found['files'])}, 'operator', acquire=True) as now:
        require(not run_scope.active(now) and digest(manifest(repo)) == state, 'The project changed in the meantime. Look at the list once more')
        for r in mine:
            t, h = now['tasks'][r['task']], r['hash']
            old = _held(t)
            if r['what'] == 'deleted':
                t.update(status='cancelled', reason='The user deleted this file')
                t.pop('replace', None)
            elif t['status'] == 'verified':
                t.update(stage=h, evidence=h, integration_test=dict(passed=1, source=h))
            else:                               # a new version is on its way: it has to start from this one
                t['replace'] = h
                t.pop('replace_test', None)
                if t.get('prior_stage') == old:
                    t['prior_stage'] = h
        now['snapshot'] = manifest(repo)
        now.pop('profile_report', None)
        rows = found['files']
        notices.add(now, 'outside', 'The user accepted changes made outside Formics. '+(
            '. '.join(f"{r['path']} {r['what']}" for r in rows[:SHOWN])+(f'. And {len(rows)-SHOWN} more' if len(rows) > SHOWN else '')+'. Read the changed files of the plan before you change them, and check the files that use them'
            if rows else 'They were saved with Git, no file is different'))
    return len(found['files'])
