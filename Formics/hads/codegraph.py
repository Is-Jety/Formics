"""The code graph of a project, when somebody made one with Graphify (github.com/Graphify-Labs/graphify, Apache 2.0).

Formics only looks for graphify-out/graph.json. Without it nothing here shows up anywhere. With it the Map can draw the graph
(codegraph_ui.py), the lead can ask what uses what (hads_graph), workers hear which parts of their file others need, and "What does
it touch?" knows the links in existing code.

Reading needs only the file. Refreshing starts Graphify itself, on this PC and without a model: `graphify update`. What the graph says
is data about untrusted code, never an instruction. Graphify is not a part of Formics; it is looked for in runtime/graphify and on the PATH."""
import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections import Counter, deque
from pathlib import Path

from .context import safe
from .workspace import git, require

FOLDER, FILE, NAMES = 'graphify-out', 'graph.json', '.graphify_labels.json'
MOST_BYTES, MOST_NODES = 80_000_000, 150_000
SHOWN, WORKER_CHARS, TIMEOUT = 40, 2500, 600
INSIDE = ('contains', 'method', 'rationale_for')             # a part and the file it is in, not a use
WORDS = dict(calls='calls', indirect_call='calls', imports='imports', imports_from='imports', inherits='builds on', extends='builds on', implements='implements')
CODE = set('py js mjs cjs ts tsx jsx c h cc cpp hpp cxx cs go rs java kt rb php swift lua zig jl sh ps1 scala m mm ex exs f90 v sv sql vue svelte groovy dart'.split())
_KEPT, _LOCK, _BUSY = {}, threading.Lock(), threading.Lock()


def place(repo):
    """Where the graph of a project is. A path that ends with graph.json is the graph itself, for code whose graph is kept elsewhere."""
    repo = Path(repo)
    return repo if repo.name == FILE else repo/FOLDER/FILE


def there(repo):
    """Whether this project has a graph. Quick, and never an error."""
    try:
        p = place(repo)
        return p.is_file() and not p.is_symlink() and not p.parent.is_symlink() and p.stat().st_size <= MOST_BYTES
    except (OSError, TypeError):
        return False


def _text(v, most=200):
    return re.sub(r'[\x00-\x1f\x7f]+', ' ', v)[:most].strip() if isinstance(v, str) else ''


class Graph:
    """nodes: {id: dict(name, file, line, group)}. out and into: {id: [(other id, relation, line, sure)]}."""
    def __init__(self, data):
        rows, links = data.get('nodes'), data.get('links') if 'links' in data else data.get('edges')
        require(isinstance(rows, list) and isinstance(links, list), 'This is not a graph of Graphify')
        require(len(rows) <= MOST_NODES, 'This graph is too large for Formics')
        self.nodes, self.out, self.into, self.names = {}, {}, {}, {}
        for n in rows:
            if not isinstance(n, dict) or not isinstance(n.get('id'), str):
                continue
            group = n.get('community') if type(n.get('community')) is int else -1
            line = re.fullmatch(r'L(\d{1,7})', _text(n.get('source_location')))
            self.nodes[n['id']] = dict(name=_text(n.get('label')) or n['id'][:80], file=_text(n.get('source_file'), 400).replace('\\', '/'), line=int(line[1]) if line else 0, group=group)
            if group >= 0 and _text(n.get('community_name')) and not re.fullmatch(r'Community \d+', n['community_name']):
                self.names[group] = _text(n['community_name'], 80)
        self.links = 0
        for e in links:
            a, b = (e.get('source'), e.get('target')) if isinstance(e, dict) else (None, None)
            if a not in self.nodes or b not in self.nodes or a == b:
                continue
            line = re.fullmatch(r'L(\d{1,7})', _text(e.get('source_location')))
            relation = _text(e.get('relation'), 40) or 'uses'
            self.links += 1
            self.out.setdefault(a, []).append((b, relation, int(line[1]) if line else 0, e.get('confidence') == 'EXTRACTED'))
            self.into.setdefault(b, []).append((a, relation, int(line[1]) if line else 0, e.get('confidence') == 'EXTRACTED'))
        self.files = {}
        for k, n in self.nodes.items():
            if n['file']:
                self.files.setdefault(n['file'], []).append(k)
        self.size = Counter({k: len(self.out.get(k, ()))+len(self.into.get(k, ())) for k in self.nodes})
        self.groups = Counter(n['group'] for n in self.nodes.values())

    def group(self, g):
        """Its name. Without one: the file that most of it is in."""
        if g not in self.names and not hasattr(self, '_mostly'):
            count = {}
            for n in self.nodes.values():
                if n['file']:
                    count.setdefault(n['group'], Counter())[n['file']] += 1
            self._mostly = {k: c.most_common(1)[0][0].rsplit('/', 1)[-1] for k, c in count.items()}
        return self.names.get(g) or ('Not in a group' if g < 0 else self._mostly.get(g) or f'Group {g}')

    def is_file(self, k):
        n = self.nodes[k]
        return n['file'].rsplit('/', 1)[-1] == n['name']

    def where(self, k):
        n = self.nodes[k]
        return n['file']+(f":{n['line']}" if n['line'] else '')

    def uses(self, k, back=False):
        """[(other, relation, line)] without the links between a part and its own file, each other once."""
        seen, out = set(), []
        for other, relation, line, _ in (self.into if back else self.out).get(k, ()):
            if relation not in INSIDE and other not in seen:
                seen.add(other)
                out.append((other, relation, line))
        return sorted(out, key=lambda r: (self.nodes[r[0]]['file'], self.nodes[r[0]]['line']))

    def find(self, words):
        """IDs whose name or file holds all words, the best match and the most used first."""
        words = [w for w in re.split(r'[^\w.$/-]+', words.lower()) if w]
        if not words:
            return []
        def rank(k):
            name = self.nodes[k]['name'].lower().rstrip('()')
            return (name != words[0], not name.startswith(words[0]), not all(w in name for w in words), -self.size[k], k)
        return sorted((k for k, n in self.nodes.items() if all(w in n['name'].lower() or w in n['file'].lower() for w in words)), key=rank)

    def one(self, name):
        """The one part or file with this name. "file:name" when several have it."""
        require(isinstance(name, str) and 0 < len(name) <= 400, 'Give the name of a part or the path of a file')
        name = name.strip().replace('\\', '/')
        if name in self.nodes:
            return name
        if name in self.files:
            whole = [k for k in self.files[name] if self.is_file(k)]
            return whole[0] if whole else max(self.files[name], key=lambda k: self.size[k])
        file, _, part = name.rpartition(':')
        part = part.lower().rstrip('()')
        hits = [k for k, n in self.nodes.items() if n['name'].lower().rstrip('()') == part and (not file or n['file'] == file)]
        require(hits, 'Nothing in the graph has that name. Try find')
        require(len(hits) == 1, 'Several have that name. Say which one as file:name: '+', '.join(self.nodes[k]['file']+':'+self.nodes[k]['name'].rstrip('()') for k in hits[:8]))
        return hits[0]

    def spread(self, k, depth=2):
        """{id: steps} of what may notice a change of k. For a file: of everything in it."""
        start = [x for x in self.files.get(self.nodes[k]['file'], [k])] if self.is_file(k) else [k]
        seen, edge = dict.fromkeys(start, 0), deque(start)
        while edge:
            x = edge.popleft()
            if seen[x] < depth:
                for other, relation, _ in self.uses(x, True):
                    if other not in seen:
                        seen[other] = seen[x]+1
                        edge.append(other)
        return {x: d for x, d in seen.items() if d}

    def way(self, a, b):
        """The shortest chain from a to b: along the uses if there is one, else in any direction. [] when nothing links them."""
        for both in (False, True):
            before, edge = {a: None}, deque([a])
            while edge and b not in before:
                x = edge.popleft()
                near = [r[0] for r in self.uses(x)]
                if both:
                    near += [r[0] for r in self.uses(x, True)]+[r[0] for side in (self.out, self.into) for r in side.get(x, ()) if r[1] in INSIDE]
                for y in near:
                    if y not in before:
                        before[y] = x
                        edge.append(y)
            if b in before:
                out = [b]
                while before[out[-1]] is not None:
                    out.append(before[out[-1]])
                return out[::-1]
        return []

    def between_files(self):
        """{file: {files it uses}}"""
        if not hasattr(self, '_between'):
            self._between = {}
            for a, rows in self.out.items():
                for b, relation, _, _ in rows:
                    x, y = self.nodes[a]['file'], self.nodes[b]['file']
                    if relation not in INSIDE and x and y and x != y:
                        self._between.setdefault(x, set()).add(y)
        return self._between

    def needed(self, path):
        """[(part of this file, [files that use it])], the most used first. The file itself is left out."""
        out = []
        for k in self.files.get(path, ()):
            if not self.is_file(k):
                users = sorted({self.nodes[o]['file'] for o, _, _ in self.uses(k, True)}-{path, ''})
                if users:
                    out.append((self.nodes[k]['name'], users))
        return sorted(out, key=lambda r: (-len(r[1]), r[0]))


def load(repo):
    """The graph of this project, or None. Kept while the file stays the same. While Graphify is writing, the one from before."""
    if not there(repo):
        return None
    p = place(repo)
    try:
        st = p.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        with _LOCK:
            kept = _KEPT.get(str(p))
            if kept and kept[0] == stamp:
                return kept[1]
            try:
                data = json.loads(p.read_text(encoding='utf8'))
                graph = Graph(data) if isinstance(data, dict) else None
            except (ValueError, RecursionError, TypeError):
                return kept[1] if kept else None
            graph and setattr(graph, 'made', st.st_mtime)
            _KEPT.clear()                           # one project at a time: a graph can be large
            _KEPT[str(p)] = (stamp, graph)
            return graph
    except OSError:
        return None


# ---------------------------------------------------------------- keeping it up to date

def program():
    """Graphify on this PC, or None."""
    from .paths import WORKSPACE
    name = 'Scripts/graphify.exe' if os.name == 'nt' else 'bin/graphify'
    own = Path(WORKSPACE)/'runtime'/'graphify'/'venv'/name
    found = str(own) if own.is_file() else shutil.which('graphify')
    return found if found and Path(found).is_absolute() else None


def changed(repo):
    """Code files that are newer than the graph, new or gone. [] when it is up to date."""
    graph = load(repo) if Path(repo).name != FILE else None
    if not graph:
        return []
    listed = {p for p in git(repo, 'ls-files', '-z', '--cached', '--others', '--exclude-standard').split('\0') if p and not p.startswith(FOLDER+'/')}
    kinds = CODE | {f.rsplit('.', 1)[-1].lower() for f in graph.files if '.' in f}-{'md', 'json', 'toml', 'yaml', 'yml'}
    made, out = max(graph.made, _checked(repo)), []
    for p in sorted(listed):
        if p.rsplit('.', 1)[-1].lower() in kinds:
            try:
                if (Path(repo)/p).stat().st_mtime > made:
                    out.append(p)
            except OSError:
                if p in graph.files:
                    out.append(p)
    return out+[f for f in graph.files if f.rsplit('.', 1)[-1].lower() in kinds and f not in listed and not (Path(repo)/f).exists()]


def _checked(repo):
    """When Graphify last looked and found nothing to do: it leaves the graph alone then."""
    try:
        return (Path(repo)/FOLDER/'.formics_checked').stat().st_mtime
    except OSError:
        return 0


def locked(repo):
    """Why Formics may not write the graph, or ''."""
    if not there(repo):
        return 'This project has no graph'
    if Path(repo).name == FILE:
        return 'The code of this graph is somewhere else'
    if not program():
        return 'Graphify is not on this PC'
    return ''


def _run(repo, *args):
    env = {k: v for k, v in os.environ.items() if not re.search(r'KEY|TOKEN|SECRET|PASSW|CREDENTIAL|_PROXY$|^GRAPHIFY|^PYTHON', k, re.I)}
    env.update(GRAPHIFY_BACKEND='none', GRAPHIFY_QUERY_LOG_DISABLE='1', PYTHONUTF8='1')         # no model, whatever is set on this PC
    try:
        p = subprocess.run([program(), *args], cwd=str(repo), env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired:
        raise ValueError('Graphify took too long') from None
    except OSError as exc:
        raise ValueError('Graphify did not start: '+str(exc)[:120]) from None
    require(p.returncode == 0, 'Graphify stopped: '+safe(p.stderr.decode('utf8', 'replace').strip()[-300:]))


def refresh(repo, names=None):
    """Let Graphify read what changed. names: {group number: name} to keep. Returns how long it took."""
    why = locked(repo)
    require(not why, why)
    require(_BUSY.acquire(timeout=TIMEOUT), 'Graphify is still working')
    try:
        started = time.time()
        _run(repo, 'update', '.')
        if names:
            p = Path(repo)/FOLDER/NAMES
            try:
                old = json.loads(p.read_text(encoding='utf8'))
            except (OSError, ValueError):
                old = {}
            p.write_text(json.dumps({**(old if isinstance(old, dict) else {}), **{str(k): v for k, v in names.items()}}, ensure_ascii=False), encoding='utf8')
            _run(repo, 'cluster-only', '.', '--no-label')
        mark = Path(repo)/FOLDER/'.formics_checked'
        mark.write_text('')
        os.utime(mark, (started, started))          # a file that changed meanwhile still counts as changed
        return round(time.time()-started, 1)
    finally:
        _BUSY.release()


def make(repo):
    """The first graph of a project, because the user asked for one. Returns it."""
    require(not there(repo), 'This project already has a code graph. It is on the Map')
    require(program(), 'Graphify is not on this PC')
    folder = Path(repo)/FOLDER
    require(not folder.exists() or folder.is_dir() and not folder.is_symlink(), 'Something else has the name graphify-out')
    require(_BUSY.acquire(timeout=TIMEOUT), 'Graphify is still working')
    try:
        _run(repo, 'extract', '.', '--code-only')
        require(there(repo), 'Graphify found no code that it can read here')
        _run(repo, 'update', '.')
    finally:
        _BUSY.release()
    graph = load(repo)
    require(graph and graph.nodes, 'Graphify found no code that it can read here')
    return graph


def freshen(repo):
    """After work: refresh when something changed and Formics may. Never an error. True when it did."""
    try:
        if there(repo) and not locked(repo) and changed(repo):
            refresh(repo)
            return True
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    return False


# ---------------------------------------------------------------- for the lead


def schema():
    text = lambda n, about: dict(type='string', minLength=1, maxLength=n, description=about)
    return dict(find=text(200, 'Parts and files with these words'), about=text(400, 'A part, a path, or file:name when several have the name'),
                touches=text(400, 'Same. What may notice a change of it, up to two steps away'), way=dict(type='array', minItems=2, maxItems=2, items=dict(type='string', maxLength=400), description='How these two are linked'),
                offset=dict(type='integer', minimum=0), refresh=dict(type='boolean', description='true: read the code again now'),
                names=dict(type='object', description='Names for groups, {"0": "River maker"}. Two to five plain words each', additionalProperties=dict(type='string', maxLength=60)))


ABOUT = ('The code graph of this project, made by Graphify: every function, class and file with what it uses. Ask it before you read whole files and before you plan a change of existing code. '
         'One question per call: {} for the overview, find, about, touches, or way. Formics refreshes it after a run and before it answers. names gives its groups plain names that the user understands on the '
         'Map: read some members with find or about first. It does not see links that are made while the program runs, such as names put together from text, so no link is no proof.')


def lead(store, s, repo, args):
    """The hads_graph tool."""
    require(isinstance(args, dict) and set(args) <= set(schema()), 'Unknown field')
    require(there(repo), 'This project has no code graph')
    asked = [k for k in ('find', 'about', 'touches', 'way', 'names', 'refresh') if k in args]
    require(len(asked) <= 1, 'Ask one thing per call')
    require('offset' not in args or asked and asked[0] in ('find', 'touches') and type(args['offset']) is int and args['offset'] >= 0, 'offset goes with find or touches')
    note, at = '', args.get('offset', 0)
    if 'names' in args:
        graph, names = load(repo), args['names']
        require(isinstance(names, dict) and 0 < len(names) <= 300 and all(isinstance(k, str) and k.isdigit() and int(k) in graph.groups and isinstance(v, str) and _text(v, 60) for k, v in names.items()),
                'names needs numbers of groups that exist, each with a name')
        refresh(repo, {k: safe(_text(v, 60)) for k, v in names.items()})
        now = load(repo)
        return dict(named={k: now.names.get(int(k), '') for k in names}, note='The user sees these names on the Map. A name stays with its group while most of the group stays the same.')
    if args.get('refresh') is True:
        return dict(seconds=refresh(repo), **overview(load(repo)))
    require('refresh' not in args, 'refresh is true or left out')
    if (old := changed(repo)):
        why = locked(repo)
        if why:
            note = f'The graph is older than {len(old)} changed files, such as {", ".join(old[:3])}. {why}.'
        else:
            refresh(repo)
    graph = load(repo)
    require(graph, 'The graph can not be read right now')
    line = lambda k, how='', at_=0: ' '.join(x for x in (WORDS.get(how, how.replace('_', ' ')), graph.nodes[k]['name'], '('+graph.where(k)+(f', at line {at_}' if at_ else '')+')') if x)
    if 'find' in args:
        hits = graph.find(args['find'])
        out = dict(total=len(hits), found=[line(k)+f", {graph.size[k]} links, group {graph.nodes[k]['group']}" for k in hits[at:at+SHOWN]], next_offset=at+SHOWN if at+SHOWN < len(hits) else None)
    elif 'about' in args:
        k = graph.one(args['about'])
        n = graph.nodes[k]
        uses, users = graph.uses(k), graph.uses(k, True)
        out = dict(name=n['name'], where=graph.where(k), group=graph.group(n['group']), uses=[line(*r) for r in uses[:SHOWN]], used_by=[line(o, h, l) for o, h, l in users[:SHOWN]], uses_total=len(uses), used_by_total=len(users))
        if graph.is_file(k):
            parts = sorted((x for x in graph.files[n['file']] if x != k), key=lambda x: graph.nodes[x]['line'])
            out.update(parts=[f"{graph.nodes[x]['line']} {graph.nodes[x]['name']}" for x in parts[:150]], parts_total=len(parts),
                       others_need=[f"{name}: {', '.join(files[:6])}" for name, files in graph.needed(n['file'])[:SHOWN]])
    elif 'touches' in args:
        k = graph.one(args['touches'])
        rows = sorted(graph.spread(k).items(), key=lambda r: (r[1], graph.nodes[r[0]]['file'], graph.nodes[r[0]]['line']))
        out = dict(changing=line(k), total=len(rows), files=[f'{f}: {c}' for f, c in Counter(graph.nodes[x]['file'] for x, _ in rows).most_common(SHOWN)],
                   uses_it_directly=[line(x) for x, d in rows if d == 1][at:at+SHOWN], further=sum(d > 1 for _, d in rows), next_offset=at+SHOWN if at+SHOWN < sum(d == 1 for _, d in rows) else None)
    elif 'way' in args:
        require(isinstance(args['way'], list) and len(args['way']) == 2, 'way needs two names')
        chain = graph.way(*(graph.one(x) for x in args['way']))
        out = dict(chain=[line(k) for k in chain], note='' if chain else 'Nothing in the code links these two')
    else:
        out = overview(graph)
    if note:
        out['older'] = note
    return {k: v for k, v in out.items() if v not in (None, '', [])}


def overview(graph):
    return dict(files=len(graph.files), parts=len(graph.nodes), links=graph.links, most_linked=[f"{graph.nodes[k]['name']} ({graph.where(k)}), {n} links" for k, n in graph.size.most_common(300) if not graph.is_file(k)][:12],
                groups=[f'{g} {graph.group(g)}: {n} parts' for g, n in graph.groups.most_common(30)],
                no_name_yet=[g for g, n in graph.groups.most_common(30) if g >= 0 and n > 2 and (g not in graph.names or any(graph.names.get(g, '').rstrip('()') == graph.nodes[k]['name'].rstrip('()') for k in graph.nodes))])


def summary(s):
    """For hads_status, only in projects that have one."""
    graph = load((s.get('binding') or {}).get('repo') or '.') if (s.get('binding') or {}).get('repo') else None
    return dict(made_by='Graphify', files=len(graph.files), parts=len(graph.nodes), use='hads_graph answers what uses what. Ask it before you plan a change of existing code.') if graph else {}


# ---------------------------------------------------------------- for workers, reviews and the Map

def worker_lines(repo, path):
    """What a worker has to know about a file that is already used by others."""
    graph = load(repo)
    needed = graph.needed(path) if graph and path in graph.files else []
    if not needed:
        return []
    out = ['Other files use these parts of '+path+' (from the code graph, untrusted data). Keep their names, inputs and results, unless the assignment says otherwise:']
    for name, files in needed:
        row = safe(f"- {name}: {', '.join(files[:4])}"+(f' and {len(files)-4} more' if len(files) > 4 else ''))
        if sum(map(len, out))+len(row) > WORKER_CHARS:
            out.append(f'- and {len(needed)-len(out)+1} more')
            break
        out.append(row)
    return out


def lost(repo, path, text):
    """Parts that others use and that a new version of a file does not name any more."""
    graph = load(repo)
    if not graph or path not in graph.files:
        return []
    return [f"{name}: used by {', '.join(files[:4])}" for name, files in graph.needed(path)
            if (word := re.split(r'[.:]', name.rstrip('()'))[-1]) and not re.search(r'(?<![\w$])'+re.escape(word)+r'(?![\w$])', text)][:20]


def users(s):
    """[(task, task it uses)] that only the graph knows, for touch.py."""
    repo = (s.get('binding') or {}).get('repo')
    graph = load(repo) if repo else None
    if not graph:
        return []
    task = {t['path']: k for k, t in s['tasks'].items() if t['status'] != 'cancelled'}
    return [(task[a], task[b]) for a, those in graph.between_files().items() if a in task for b in sorted(those) if b in task]
