"""Code that was there before Formics: look at it, and put files under care so that the lead can have them changed.

A taken file is a task that is already verified. Its stage is the stored original, origin says where it came from
('existing' or 'linked', see linked.py), and from then on it is like any file a worker wrote: hads_amend redo, reviews
with a difference, the book, links, Work, Map and Assets. Nothing in the folder changes by taking a file.

Listing asks Git, not the disk, and opens at most READ_FILES files per call, so that a folder with 15,000 files stays quick."""
import re
from collections import Counter
from pathlib import Path, PurePosixPath

from .context import safe, safe_code
from .workspace import digest, git, manifest, require, scoped

MOST = 2000                                      # files under care in one project, of every origin
TAKE, PAGE, FOLDERS, READ_FILES = 100, 60, 40, 400
READ_BYTES, MAX_READ, LISTED = 40_000_000, 4_000_000, 60_000
CHARS = 40000
SHARED = ('This project already had code before this plan. Follow the names, the style and the structure of the existing files. '
          'Change only what the assignment asks for.')
CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


# ---------------------------------------------------------------- which files are whose

def untouched(t):
    """A taken file that no worker has changed yet."""
    return bool(t.get('origin')) and t['status'] == 'verified' and not t['attempt'] and not t.get('previous_redo')


def work(s):
    """The files that are work: new ones, and taken ones that were changed. A project with only untouched files has no plan yet."""
    return {k: t for k, t in (s.get('tasks') or {}).items() if not untouched(t)}


def written(s):
    """How many files count for the limit of the user. Taken files cost nothing, so they do not."""
    return sum(not t.get('origin') for t in s['tasks'].values())


def new_id(path, used):
    """A task ID from the file name, unique in the plan."""
    base = re.sub(r'[^a-z0-9]+', '-', PurePosixPath(path).name.rsplit('.', 1)[0].lower()).strip('-')
    base = (base if base[:1].isalpha() else 'f-'+base).strip('-')[:24].strip('-') or 'file'
    n, out = 1, base
    while out in used:
        n += 1
        out = base[:23-len(str(n))].rstrip('-')+f'-{n}'
    return out


# ---------------------------------------------------------------- looking around

def listing(s):
    """Paths Git knows or would add, without hidden ones, Formics' own and those in the plan. (paths, how many are left out)"""
    from .auto import RESERVED
    repo = s['binding']['repo']
    planned = {t['path'].casefold() for t in s['tasks'].values() if t['status'] != 'cancelled'} | RESERVED
    found = sorted({p for p in git(repo, 'ls-files', '-z', '--cached', '--others', '--exclude-standard').split('\0') if p})
    rows = [p for p in found if p.casefold() not in planned and not p.startswith('graphify-out/') and not any(x.startswith('.') for x in p.split('/'))]
    return rows[:LISTED], max(0, len(rows)-LISTED)


def _kind(path):
    name = PurePosixPath(path).name
    return name.rsplit('.', 1)[1].lower()[:12] if '.' in name else 'no ending'


class _Counter:
    """Line counts within one budget for the whole call."""
    def __init__(self, repo):
        self.repo, self.files, self.room = Path(repo), READ_FILES, READ_BYTES

    def look(self, path):
        """(bytes, lines or None) of one file. Lines are None when the file is not text or the budget is used up."""
        p = self.repo/path
        try:
            if p.is_symlink() or not p.is_file():
                return None, None
            size = p.stat().st_size
            if self.files <= 0 or size > min(self.room, MAX_READ):
                return size, None
            self.files -= 1
            self.room -= size
            raw = p.read_bytes()
        except OSError:
            return None, None
        return size, None if b'\0' in raw[:8000] else raw.count(b'\n')+bool(raw and not raw.endswith(b'\n'))


def _groups(paths, prefix, count):
    """Folders below prefix with how many files of which kind they hold."""
    folders = {}
    for p in paths:
        folders.setdefault(p[len(prefix):].split('/', 1)[0], []).append(p)
    out = []
    for name, rows in sorted(folders.items(), key=lambda f: (-len(f[1]), f[0]))[:FOLDERS]:
        row = dict(folder=prefix+name, files=len(rows), kinds=dict(Counter(map(_kind, rows)).most_common(6)))
        if count:
            row['lines'] = sum(count.look(p)[1] or 0 for p in rows)
        out.append(row)
    return out, max(0, len(folders)-FOLDERS)


def overview(s, args):
    """{} or {folder, find, offset}: the files that are not in the plan."""
    folder, find, at = args.get('folder', ''), args.get('find', ''), args.get('offset', 0)
    require(isinstance(folder, str) and isinstance(find, str) and len(folder) <= 240 and len(find) <= 200 and type(at) is int and at >= 0, 'Use folder, find and offset')
    every, cut = listing(s)
    prefix = folder.replace('\\', '/').strip('/')
    prefix = prefix+'/' if prefix not in ('', '.') else ''
    rows = [p for p in every if p.startswith(prefix)]
    require(rows or not prefix, 'No files in that folder that are not in the plan')
    words = find.lower().split()
    if words:
        here, below = [p for p in rows if all(w in p.lower() for w in words)], []
    else:
        here, below = [p for p in rows if '/' not in p[len(prefix):]], [p for p in rows if '/' in p[len(prefix):]]
    count = _Counter(s['binding']['repo'])
    page = []
    for p in here[at:at+PAGE]:
        size, lines = count.look(p)
        page.append(dict(path=p, bytes=size, lines=lines))
    groups, more = _groups(below, prefix, count if len(below) <= count.files else None) if not at else ([], 0)
    out = dict(not_in_the_plan=len(every), in_the_plan=sum(t['status'] != 'cancelled' for t in s['tasks'].values()), folder=prefix.rstrip('/') or '(top)', folders=groups,
               files=page, total=len(here), next_offset=at+PAGE if at+PAGE < len(here) else None,
               note='Use folder to look into one, find for words in the path, read for one file. take puts files under your care, so that hads_amend redo can change them. '
                    'lines is empty for pictures, sounds, very long files, and folders with too many files to count.')
    if more:
        out['more_folders'] = more
    if cut:
        out['left_out'] = f'{cut} more files are not listed. Use a .gitignore for folders that are not yours.'
    return out


def _known(s, path):
    """The path when it is a file of this project that Git lists and Formics may touch."""
    require(isinstance(path, str) and 0 < len(path) <= 240, 'Use a path from the list')
    from .auto import RESERVED
    require(path.casefold() not in RESERVED, 'That file belongs to Formics')
    p = scoped(s['binding']['repo'], path)
    require(p.is_file(), 'No such file')
    return p


def read(s, args):
    """{read, offset}: one text file, a page at a time."""
    path, at = args['read'], args.get('offset', 0)
    p = _known(s, path)
    require(not git(s['binding']['repo'], 'check-ignore', '--', path, optional=True), 'Git ignores that file')
    require(p.stat().st_size <= MAX_READ, 'Too long to read here')
    raw = p.read_bytes()
    require(b'\0' not in raw, 'Not a text file')
    text = safe_code(raw.decode('utf8', errors='replace'))
    require(type(at) is int and 0 <= at <= len(text), 'Invalid offset')
    mine = next((k for k, t in s['tasks'].items() if t['path'].casefold() == path.casefold() and t['status'] != 'cancelled'), None)
    return dict(path=path, **({'task': mine} if mine else {}), lines=len(text.splitlines()), characters=len(text), untrusted_source=text[at:at+CHARS],
                next_offset=at+CHARS if at+CHARS < len(text) else None)


# ---------------------------------------------------------------- taking files

def text_problem(path, raw):
    """Why a file can not be changed by workers, in plain words, or ''."""
    from .auto import MAX_FILE, SOURCE
    if len(raw) > MAX_FILE:
        return f'longer than {MAX_FILE:,} bytes, too long for one worker'
    try:
        text = raw.decode('utf8')
    except UnicodeDecodeError:
        return 'not a text file'
    if CONTROL.search(text):
        return 'not a plain text file'
    try:
        (safe_code if _kind(path) in SOURCE else safe)(text)
    except ValueError:
        return 'it may hold a password or key'
    return ''


def path_problem(s, path):
    """Why this path can not be taken, or ''."""
    from . import assets, layout
    try:
        _known(s, path)
    except (ValueError, OSError) as exc:
        return str(exc) if isinstance(exc, ValueError) else 'not readable'
    if not layout.allowed(s, path):
        return 'outside the content folder '+layout.root(s)
    mine = next((k for k, t in s['tasks'].items() if t['path'].casefold() == path.casefold() and t['status'] != 'cancelled'), None)
    if mine:
        return 'already in the plan as '+mine
    return 'a media request owns this path' if assets.conflict(path, assets.owned_paths(s)) else ''


def add(s, path, about, why, stage, origin, model='', **more):
    """One verified task for a file that is there. Called inside a transaction, after the checks."""
    from . import auto
    require(len(s['tasks']) < MOST, f'A project can hold {MOST} files')
    b = s['build']
    b.setdefault('title', s['name'])
    b.setdefault('shared', SHARED)
    b['kind'] = 'auto'
    key = new_id(path, s['tasks'])
    t = auto.new_task(key, path, about, model, why, [], dict(contains=[], excludes=[]), 1)
    t.update(status='verified', stage=stage, evidence=stage, origin=origin, original=stage, checks=['secret scan'], revision=digest(s['snapshot']),
             integration_test=dict(passed=1, source=stage), **more)
    s['tasks'][key] = t
    b['order'].append(key)
    return key


def _text(value, n, name):
    require(isinstance(value, str) and 0 < len(value.strip()) <= n, f'{name}: 1 to {n} characters')
    return safe(value.strip())


def take(store, s, args):
    from . import succession
    items = args['take']
    require(isinstance(items, list) and 0 < len(items) <= TAKE and all(isinstance(x, dict) and set(x) == {'path', 'about'} and isinstance(x['path'], str) for x in items),
            f'Give 1 to {TAKE} files, each with path and about')
    from .auto import worker_choices
    why = 'Existing file. '+_text(args.get('why'), 400, 'why')
    model = args.get('model', '')
    require(model == '' or model in worker_choices(), 'Unknown model. See hads_connections, or leave model out')
    about = [_text(x['about'], 600, 'about') for x in items]
    paths = [x['path'] for x in items]
    require(len({p.casefold() for p in paths}) == len(paths), 'Name each file once')
    repo, listed = s['binding']['repo'], None
    good, refused = [], []
    for path, text in zip(paths, about):
        problem = path_problem(s, path)
        if not problem:
            listed = set(listing(s)[0]) if listed is None else listed
            # Windows opens a file by any spelling. The plan needs the one Git uses.
            problem = '' if path in listed else 'not in the list of hads_files. Spell it exactly as it is there'
        raw = b'' if problem else scoped(repo, path).read_bytes()
        problem = problem or text_problem(path, raw)
        if problem:
            refused.append(dict(path=path, why=problem))
        else:
            good.append((path, text, store.put(raw)))
    require(good, 'Nothing was taken. '+'. '.join(f"{r['path']}: {r['why']}" for r in refused)[:240])
    with store.edit({'files_taken': len(good)}, 'lead', acquire=True) as now:
        require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
        require(manifest(repo) == now['snapshot'], 'Project files changed outside Formics. Ask the user to look at Home in Formics and accept them.')
        done = []
        for path, text, stage in good:
            problem = path_problem(now, path)
            require(not problem, f'{path}: {problem}')
            require(digest(scoped(repo, path).read_bytes()) == stage, path+' just changed. Try again')
            done.append(dict(id=add(now, path, text, why, stage, 'existing', model), path=path))
    return dict(taken=done, **({'refused': refused} if refused else {}),
                note='Nothing in the folder changed and nothing runs. Change these files with hads_amend redo, by id. Give new files these ids in deps when they use them.')


# ---------------------------------------------------------------- the tool

def schema():
    return dict(
        folder=dict(type='string', maxLength=240, description='Look into this folder'),
        find=dict(type='string', minLength=1, maxLength=200, description='Only paths with these words'),
        read=dict(type='string', minLength=1, maxLength=240, description='Show this text file'),
        offset=dict(type='integer', minimum=0),
        take=dict(type='array', minItems=1, maxItems=TAKE, items=dict(type='object', additionalProperties=False, required=['path', 'about'], properties=dict(
            path=dict(type='string', minLength=1, maxLength=240),
            about=dict(type='string', minLength=1, maxLength=600, description='What this file does, in one or two sentences. Workers and the Map show it')))),
        why=dict(type='string', minLength=1, maxLength=400, description='Why you need these files'),
        model=dict(type='string', description='Who changes these files later. Leave it out to let Formics choose a Go model'))


def lead(store, s, args):
    """The hads_files tool."""
    require(isinstance(args, dict) and set(args) <= set(schema()), 'Use {} to look, folder or find, read, or take with why')
    if 'take' in args:
        require({'take', 'why'} <= set(args) <= {'take', 'why', 'model'}, 'take goes with why, and model if you like')
        return take(store, s, args)
    if 'read' in args:
        require(set(args) <= {'read', 'offset'}, 'read goes with offset only')
        return read(s, args)
    require(not {'why', 'model'} & set(args), 'why and model go with take')
    return overview(s, args)
