"""Bounded static Python import analysis for recorded staged source (plan 1A.2, second adapter).

Purely static and read-only: recorded task source is parsed with the standard-library ``ast``
module and is never executed or imported. Only static ``import`` and ``from ... import ...``
statements are resolved, and only against recorded task paths using exact repo-relative module
candidates:

  pkg/mod.py       -> module pkg.mod
  pkg/__init__.py  -> module pkg
  mod.py           -> module mod

``from pkg import mod`` may match ``pkg/mod.py``. If that submodule is not recorded but the base
module is recorded, the import is linked to the base recorded file (attribute import hint).
Relative imports use the recorded file's package path and level; levels beyond the repository
top-level are unresolved. Directories are not invented: a content folder or ``sys.path`` root
is not guessed, and namespace packages / dynamic ``sys.path`` changes are not modelled.

Unresolved, dynamic, unparsable and oversized sources are reported separately and never become
links. Static import edges are source-reference hints, not execution dependencies, runtime
coverage or authority. Nothing here reads briefs or goals.
"""
import ast
import json
import posixpath
import re
import sys
import tomllib
from bisect import bisect_right
from .workspace import require

EXTENSIONS = ('py',)
UNSUPPORTED_PYTHON = ('pyw', 'pyi', 'pyx', 'pxd')
JAVASCRIPT_EXTENSIONS = ('js', 'mjs', 'cjs', 'jsx', 'ts', 'tsx')
JAVASCRIPT_TARGET_EXTENSIONS = JAVASCRIPT_EXTENSIONS + ('json',)
RUST_EXTENSIONS = ('rs',)
C_EXTENSIONS = ('c', 'h', 'cc', 'cpp', 'cxx', 'hpp', 'hh', 'hxx')
LANGUAGE_EXTENSIONS = dict(python=EXTENSIONS, javascript=JAVASCRIPT_EXTENSIONS,
                           rust=RUST_EXTENSIONS, c=C_EXTENSIONS)
ALL_EXTENSIONS = EXTENSIONS + JAVASCRIPT_EXTENSIONS + RUST_EXTENSIONS + C_EXTENSIONS
LANGUAGE_LABELS = dict(python='Python', javascript='JavaScript/TypeScript', rust='Rust', c='C/C++')
MAX_BYTES = 1_500_000
MAX_IMPORTS = 128
MAX_DYNAMIC = 32
LITERAL_CHARS = 120
MAX_TOKENS = 20000
MAX_LINES = 20000
NOTE = ('Static Python imports only, from recorded staged source via ast.parse; source is never executed '
        'or imported. Edges are source-reference hints, not execution dependencies, runtime coverage or authority.')


# ---------------------------------------------------------------- path helpers

def _clean(path):
    return str(path).replace('\\', '/')


def _norm(path):
    return _clean(path).casefold()


def _ext(path):
    name = _clean(path).rsplit('/', 1)[-1]
    return name.rsplit('.', 1)[-1].lower() if '.' in name else ''


def supports(path):
    """True when one of the bounded static source adapters analyses this project path."""
    return isinstance(path, str) and _ext(path) in ALL_EXTENSIONS


def language(path):
    """Bounded adapter language for a recorded path ('python'/'javascript'/'rust'/'c') or None."""
    if not isinstance(path, str):
        return None
    ext = _ext(path)
    for name, exts in LANGUAGE_EXTENSIONS.items():
        if ext in exts:
            return name
    return None


def _parts(path):
    return [p for p in _clean(path).strip('/').split('/') if p not in ('', '.')]


def _module_parts(path):
    """Package/module parts for a recorded .py path, or [] when it cannot name a module."""
    if _ext(path) != 'py':
        return []
    parts = _parts(path)
    if not parts:
        return []
    last = parts[-1]
    if last.lower() == '__init__.py':
        return parts[:-1]
    stem = last[:-3]
    if not stem:
        return []
    return parts[:-1] + [stem]


def _module_name(path):
    return '.'.join(_module_parts(path))


def _is_package(path):
    return _clean(path).rsplit('/', 1)[-1].lower() == '__init__.py'


def _stdlib(module):
    """Name-level heuristic only: standard-library/third-party modules stay unresolved."""
    top = str(module or '').split('.')[0]
    names = getattr(sys, 'stdlib_module_names', ())
    return bool(top) and top in names


# ---------------------------------------------------------------- one source text

def _literal(node):
    """(string literal up to LITERAL_CHARS, truncated) or (None, False)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        value = node.value
        return value[:LITERAL_CHARS], len(value) > LITERAL_CHARS
    return None, False


def _parse_source(text, path):
    """Parse one Python source text. Never executes it. Returns raw import requests and markers."""
    try:
        tree = ast.parse(text, filename=_clean(path), mode='exec')
    except SyntaxError as exc:
        return dict(parsed=False, error='SyntaxError', line=getattr(exc, 'lineno', None),
                    offset=getattr(exc, 'offset', None), imports=[], dynamic=[], truncated=False)
    except (ValueError, RecursionError, MemoryError) as exc:
        # ValueError includes null bytes; the message is deliberately not copied.
        return dict(parsed=False, error=type(exc).__name__, line=None, offset=None,
                    imports=[], dynamic=[], truncated=False)
    except Exception as exc:  # parser surprises are reported by type only, never as source text
        return dict(parsed=False, error=type(exc).__name__, line=None, offset=None,
                    imports=[], dynamic=[], truncated=False)

    nodes = [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom, ast.Call))]
    nodes.sort(key=lambda n: (getattr(n, 'lineno', 0), getattr(n, 'col_offset', 0), type(n).__name__))

    # Collect importlib aliases across the whole module first, so a call is recognised even if the
    # import appears later in the same file (such code would fail at runtime, but static order varies).
    importlib_names, import_module_names = {'importlib'}, set()
    for n in nodes:
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.name == 'importlib':
                    importlib_names.add(a.asname or 'importlib')
                elif a.name.startswith('importlib.') and not a.asname:
                    importlib_names.add('importlib')
        elif isinstance(n, ast.ImportFrom) and not (n.level or 0) and n.module == 'importlib':
            for a in n.names:
                if a.name == 'import_module':
                    import_module_names.add(a.asname or 'import_module')

    requests, dynamic, cut = [], [], False
    for n in nodes:
        if isinstance(n, ast.Import):
            for a in n.names:
                if len(requests) >= MAX_IMPORTS:
                    cut = True
                    continue
                requests.append(dict(kind='import', module=a.name, names=[], level=0,
                                     lineno=n.lineno, col=n.col_offset))
        elif isinstance(n, ast.ImportFrom):
            if not (n.level or 0) and n.module == '__future__':
                continue                     # compiler directive, not a project import
            if len(requests) >= MAX_IMPORTS:
                cut = True
                continue
            requests.append(dict(kind='from', module=n.module or '', level=n.level or 0,
                                 names=[a.name for a in n.names], lineno=n.lineno, col=n.col_offset))
        else:
            func, marker = n.func, None
            if isinstance(func, ast.Name) and func.id == '__import__':
                marker = '__import__'
            elif (isinstance(func, ast.Attribute) and func.attr == '__import__'
                  and isinstance(func.value, ast.Name) and func.value.id in ('builtins', '__builtins__')):
                marker = '__import__'
            elif (isinstance(func, ast.Attribute) and func.attr == 'import_module'
                  and isinstance(func.value, ast.Name) and func.value.id in importlib_names):
                marker = 'importlib.import_module'
            elif isinstance(func, ast.Name) and func.id in import_module_names:
                marker = 'importlib.import_module'
            if marker:
                if len(dynamic) >= MAX_DYNAMIC:
                    cut = True
                    continue
                arg = n.args[0] if n.args else next(
                    (kw.value for kw in n.keywords if kw.arg == 'name'), None)
                literal, literal_cut = _literal(arg) if arg is not None else (None, False)
                dynamic.append(dict(marker=marker, literal=literal, literal_truncated=literal_cut,
                                    target_known=literal is not None, lineno=n.lineno,
                                    col=n.col_offset, why='Dynamic import call reported as a marker only; '
                                                         'never resolved to recorded files.'))
    return dict(parsed=True, error=None, line=None, offset=None, imports=requests,
                dynamic=dynamic, truncated=cut)


# ---------------------------------------------------------------- resolution against recorded tasks

def _resolve(task, path, requests, module_map):
    """Resolve raw import requests for one file. Returns (edges, unresolved, truncated)."""
    edges, unresolved, cut = [], [], False
    is_pkg = _is_package(path)
    module_parts = _module_parts(path)
    package_parts = module_parts if is_pkg else module_parts[:-1]

    def full():
        return len(edges) + len(unresolved) >= MAX_IMPORTS

    def add_edge(kind, module, names, level, lineno, col, hit):
        nonlocal cut
        if full():
            cut = True
            return
        edges.append(dict(kind=kind, task=task, path=_clean(path), module=module, names=list(names),
                          level=level, lineno=lineno, col=col, target=hit['path'],
                          target_task=hit['task'], target_module=hit['module'], relation='static import'))

    def add_unresolved(kind, module, names, level, lineno, col, base_module, why):
        nonlocal cut
        if full():
            cut = True
            return
        unresolved.append(dict(kind=kind, task=task, path=_clean(path), module=module,
                               names=list(names), level=level, lineno=lineno, col=col,
                               base_module=base_module, stdlib=_stdlib(base_module or module), why=why))

    for req in requests:
        kind, level = req['kind'], req['level']
        lineno, col = req['lineno'], req['col']
        if kind == 'import':
            module = req['module']
            hit = module_map.get(module)
            if hit is not None:
                add_edge('import', module, [], 0, lineno, col, hit)
            else:
                add_unresolved('import', module, [], 0, lineno, col, module,
                               'No recorded project module matches this static import.')
            continue

        names = req['names'] or ['*']
        module = req['module'] or ''
        if level == 0:
            base_parts = [p for p in module.split('.') if p]
            base_module = '.'.join(base_parts)
            if not base_parts:
                add_unresolved('from', module, names, 0, lineno, col, '', 'From-import has no target module.')
                continue
        else:
            relative = '.' * level + module
            drop = level - 1
            if drop >= len(package_parts):
                add_unresolved('from', relative, names, level, lineno, col, relative,
                               'Relative import goes beyond the recorded repository top-level.')
                continue
            base_parts = package_parts[:len(package_parts) - drop] + [p for p in module.split('.') if p]
            base_module = '.'.join(base_parts)

        pending, order = {}, []
        for name in names:
            if name == '*':
                hit = module_map.get(base_module)
                if hit is not None:
                    key = (base_module, hit['task'])
                    if key not in pending:
                        pending[key] = dict(module=base_module, names=[], hit=hit)
                        order.append(key)
                    pending[key]['names'].append('*')
                else:
                    add_unresolved('from', base_module, ['*'], level, lineno, col, base_module,
                                   'No recorded project module matches this static import.')
                continue
            candidate = base_module + '.' + name if base_module else name
            hit = module_map.get(candidate)
            if hit is None:
                # Attribute import (`from pkg import name`): the recorded base module is the
                # package/module that would define or expose the name. Bounded static hint only.
                hit = module_map.get(base_module)
            if hit is not None:
                chosen = candidate if hit['module'] == candidate else base_module
                key = (chosen, hit['task'])
                if key not in pending:
                    pending[key] = dict(module=chosen, names=[], hit=hit)
                    order.append(key)
                pending[key]['names'].append(name)
            else:
                add_unresolved('from', candidate, [name], level, lineno, col, base_module,
                               'No recorded project module matches this static import.')
        for key in order:
            item = pending[key]
            add_edge('from', item['module'], item['names'], level, lineno, col, item['hit'])
    return edges, unresolved, cut


# ---------------------------------------------------------------- aggregate scan

def _entries(tasks):
    out, unsupported = [], []
    for tid, t in tasks.items():
        if not isinstance(t, dict):
            continue
        path = _clean(t.get('path') or '')
        ext = _ext(path)
        if ext in UNSUPPORTED_PYTHON:
            unsupported.append(dict(task=tid, path=t.get('path'), format=ext,
                                    why='Python-like extension outside the bounded .py static import adapter.'))
        if ext not in EXTENSIONS:
            continue
        parts = _module_parts(path)
        if not parts:
            continue
        out.append(dict(task=tid, path=path, raw_path=t.get('path'), module='.'.join(parts),
                        package=_is_package(path), stage=t.get('stage')))
    return out, unsupported


def python_imports(store=None, s=None):
    """Static Python import links for one recorded snapshot.

    Call as ``python_imports(store, s)`` with the object store, or ``python_imports(s)`` /
    ``python_imports(None, s)`` for a state-only view (nothing is inspected then). Returns
    bounded outgoing ``imports`` edges, incoming ``imported_by`` edges, ``unresolved`` targets,
    ``dynamic`` markers, ``errors`` (parse/encoding/unreadable source), ``missing_source``,
    ``truncated`` (size or count bounds), ``unsupported`` Python-like extensions, per-file
    ``files`` details, parser/limits notes. Never executes or imports recorded source."""
    if s is None and isinstance(store, dict):
        store, s = None, store
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    tasks = s.get('tasks') if isinstance(s.get('tasks'), dict) else {}
    entries, unsupported = _entries(tasks)
    inspected = store is not None
    result = dict(kind='python_imports', inspected=inspected,
                  parser='stdlib ast.parse (static only; recorded source is never executed or imported)',
                  formats=['.' + e for e in EXTENSIONS], max_bytes=MAX_BYTES,
                  imports=[], imported_by=[], unresolved=[], dynamic=[], errors=[],
                  missing_source=[], truncated=[], unsupported=unsupported, files={},
                  note=NOTE if inspected else 'Object store not supplied: staged Python source was not scanned. ' + NOTE)

    # Deterministic module index: package (__init__.py) wins over a same-named module; then path/task order.
    ranked = sorted(entries, key=lambda e: (e['module'], 0 if e['package'] else 1, e['path'], e['task']))
    module_map = {}
    for entry in ranked:
        module_map.setdefault(entry['module'], entry)
    # Local workspace source roots (pyproject.toml/setup.cfg metadata only) let a package under
    # e.g. src/mypkg be imported as ``mypkg`` from recorded project files. Canonical full-path
    # module names keep precedence; alias entries carry the short module name.
    if inspected:
        for root in _python_workspace_roots(store, tasks):
            prefix = root + '/'
            for entry in ranked:
                if not entry['path'].startswith(prefix):
                    continue
                parts = _module_parts(entry['path'][len(prefix):])
                if parts:
                    module_map.setdefault('.'.join(parts), dict(entry, module='.'.join(parts)))

    files = {}
    for entry in sorted(entries, key=lambda e: e['task']):
        tid, path = entry['task'], entry['path']
        info = dict(task=tid, path=entry['raw_path'], module=entry['module'], inspected=inspected,
                    parsed=False, error=None, line=None, bytes=None, truncated=False,
                    missing_source=False, imports=[], unresolved=[], dynamic=[])
        files[tid] = info
        if not inspected:
            continue
        stage = entry.get('stage')
        if not stage:
            info['missing_source'] = True
            result['missing_source'].append(dict(task=tid, path=entry['raw_path'],
                                                 why='No recorded staged Python source for this task.'))
            continue
        try:
            raw = store.get(stage)
        except Exception as exc:
            info['error'] = 'Source unavailable'
            result['errors'].append(dict(task=tid, path=entry['raw_path'], error='Source unavailable',
                                         line=None,
                                         why='Recorded staged Python source could not be read from the object '
                                             'store (' + type(exc).__name__ + '); no imports are claimed.'))
            continue
        if isinstance(raw, str):
            raw = raw.encode('utf8', 'surrogatepass')
        if not isinstance(raw, (bytes, bytearray)):
            info['error'] = 'Source unavailable'
            result['errors'].append(dict(task=tid, path=entry['raw_path'], error='Source unavailable',
                                         line=None, why='Recorded staged source is not bytes.'))
            continue
        raw = bytes(raw)
        info['bytes'] = len(raw)
        if len(raw) > MAX_BYTES:
            info['truncated'] = True
            result['truncated'].append(dict(task=tid, path=entry['raw_path'], bytes=len(raw),
                                            limit=MAX_BYTES,
                                            why='Staged Python source exceeds the static scan bound; not parsed.'))
            continue
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError as exc:
            info['error'] = 'UnicodeDecodeError'
            result['errors'].append(dict(task=tid, path=entry['raw_path'], error='UnicodeDecodeError',
                                         line=None, why='Staged Python source is not valid UTF-8; not parsed '
                                                        '(offset ' + str(getattr(exc, 'start', '?')) + ').'))
            continue
        parsed = _parse_source(text, path)
        info.update(parsed=parsed['parsed'], error=parsed['error'], line=parsed['line'])
        if parsed['truncated']:
            info['truncated'] = True
            result['truncated'].append(dict(task=tid, path=entry['raw_path'],
                                            why='Import or dynamic-call count exceeds the static scan bound; '
                                                'extra entries are not listed.'))
        if not parsed['parsed']:
            result['errors'].append(dict(task=tid, path=entry['raw_path'],
                                         error=parsed['error'] or 'ParseError', line=parsed['line'],
                                         offset=parsed['offset'],
                                         why='Static Python parse failed; no imports are claimed for this source.'))
            continue
        edges, unresolved, cut = _resolve(tid, entry['raw_path'], parsed['imports'], module_map)
        if cut and not parsed['truncated']:
            info['truncated'] = True
            result['truncated'].append(dict(task=tid, path=entry['raw_path'],
                                            why='Resolved import count exceeds the static scan bound; extra '
                                                'entries are not listed.'))
        dyn = [dict(d, task=tid, path=_clean(entry['raw_path'] or '')) for d in parsed['dynamic']]
        info['imports'], info['unresolved'], info['dynamic'] = edges, unresolved, dyn
        result['imports'].extend(edges)
        result['unresolved'].extend(unresolved)
        result['dynamic'].extend(dyn)

    result['files'] = files
    result['imports'] = sorted(result['imports'],
                               key=lambda e: (e['task'], e.get('lineno') or 0, e['module'], e['target']))
    result['imported_by'] = sorted((dict(e) for e in result['imports']),
                                   key=lambda e: (e['target'], e['task'], e.get('lineno') or 0, e['module']))
    result['unresolved'] = sorted(result['unresolved'],
                                  key=lambda e: (e['task'], e.get('lineno') or 0, e['module']))
    result['dynamic'] = sorted(result['dynamic'],
                               key=lambda e: (e['task'], e.get('lineno') or 0, e.get('marker') or ''))
    result['errors'] = sorted(result['errors'], key=lambda e: (e['task'], e.get('line') or 0))
    result['missing_source'] = sorted(result['missing_source'], key=lambda e: e['task'])
    result['truncated'] = sorted(result['truncated'], key=lambda e: e['task'])
    result['unsupported'] = sorted(result['unsupported'], key=lambda e: e['task'])
    return result


# ---------------------------------------------------------------- one path

def python_links(store, s, path, scan=None):
    """Static Python import facts for one recorded project path (for file detail/removal facts).

    ``scan`` may be a precomputed python_imports() result. Non-.py paths return supported=False
    with the detected format; .py paths lacking a recorded owner return empty links. Never
    executes source and never returns brief/goal text."""
    require(isinstance(path, str) and 0 < len(path) <= 400, 'Supply a project path')
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    clean = _clean(path)
    want, ext = _norm(clean), _ext(clean)
    supported = ext in EXTENSIONS
    base = dict(kind='python_links', path=path, format=ext or 'no extension', supported=supported,
                formats=['.' + e for e in EXTENSIONS], inspected=False, parsed=False,
                owners=[], imports=[], imported_by=[], unresolved=[], dynamic=[], errors=[],
                missing_source=[], truncated=[], files=[], note=NOTE)
    if not supported:
        shown = '.' + ext if ext else 'no extension'
        base['note'] = ('Python static import analysis supports .py staged source only; ' + shown +
                        ' is unsupported by this bounded adapter. ' + NOTE)
        return base
    if store is None:
        base['note'] = 'Object store not supplied: staged Python source was not scanned. ' + NOTE
        return base
    scan = scan if isinstance(scan, dict) else python_imports(store, s)
    tasks = s.get('tasks') if isinstance(s.get('tasks'), dict) else {}
    owners = sorted(tid for tid, t in tasks.items()
                    if isinstance(t, dict) and _ext(_clean(t.get('path') or '')) in EXTENSIONS
                    and _norm(_clean(t.get('path') or '')) == want)
    owner_set = set(owners)
    base['owners'] = owners
    base['inspected'] = bool(scan.get('inspected'))
    files = scan.get('files') if isinstance(scan.get('files'), dict) else {}
    base['files'] = [files[tid] for tid in owners if tid in files]
    base['parsed'] = bool(base['files']) and all(f.get('parsed') for f in base['files'])
    base['imports'] = [e for e in scan.get('imports', []) if e.get('task') in owner_set]
    base['imported_by'] = [dict(e) for e in scan.get('imported_by', [])
                           if e.get('target') and _norm(e.get('target')) == want]
    for key in ('unresolved', 'dynamic', 'errors', 'missing_source', 'truncated'):
        base[key] = [x for x in scan.get(key, []) if x.get('task') in owner_set]
    base['note'] = NOTE
    return base


# ================================================================ JS/TS, Rust and C/C++
#
# Each extra adapter is lexical/structural only: recorded staged source bytes are read from the
# bounded object store, decoded as UTF-8 and scanned for literal import-like constructs. No
# JavaScript/TypeScript engine, Cargo/rustc, compiler, linker, package manager, network or project
# executable is used. Comments and string/template/regex/char literals are skipped so they cannot
# create links. Unresolved, dynamic, conditional and macro-driven constructs are labelled and never
# become edges.

JS_KEYWORDS_BEFORE_REGEX = frozenset((
    'return', 'throw', 'case', 'delete', 'void', 'typeof', 'instanceof', 'in', 'of', 'new',
    'else', 'do', 'yield', 'await', 'default'))
NODE_BUILTINS = frozenset((
    'assert', 'async_hooks', 'buffer', 'child_process', 'cluster', 'console', 'constants', 'crypto',
    'dgram', 'diagnostics_channel', 'dns', 'domain', 'events', 'fs', 'http', 'http2', 'https',
    'inspector', 'module', 'net', 'os', 'path', 'perf_hooks', 'process', 'punycode', 'querystring',
    'readline', 'repl', 'stream', 'string_decoder', 'sys', 'timers', 'tls', 'trace_events', 'tty',
    'url', 'util', 'v8', 'vm', 'wasi', 'worker_threads', 'zlib'))


def _js_regex_allowed(prev):
    if prev is None:
        return True
    if prev['type'] == 'punct':
        return prev['value'] not in (')', ']', '}', '++', '--')
    if prev['type'] == 'ident':
        return prev['value'] in JS_KEYWORDS_BEFORE_REGEX
    return False


def _lex_javascript(text):
    """Bounded JS/TS tokenizer. Skips comments/regex/template bodies; returns tokens/errors/cut."""
    tokens, errors = [], []
    n = len(text)
    line_starts = [0]
    for idx, ch in enumerate(text):
        if ch == '\n':
            line_starts.append(idx + 1)

    def at(off):
        line = bisect_right(line_starts, off)
        return line, off - line_starts[line - 1]

    cut = False
    i = 0
    while i < n:
        c = text[i]
        if i == 0 and text.startswith('#!'):
            end = text.find('\n', i)
            i = n if end < 0 else end
            continue
        if c.isspace():
            i += 1
            continue
        if text.startswith('//', i):
            end = text.find('\n', i + 2)
            i = n if end < 0 else end
            continue
        if text.startswith('/*', i):
            end = text.find('*/', i + 2)
            if end < 0:
                line, col = at(i)
                errors.append(dict(error='UnterminatedComment', line=line, col=col))
                break
            i = end + 2
            continue
        if c in ('"', "'"):
            quote, j = c, i + 1
            closed = False
            while j < n:
                ch = text[j]
                if ch == '\\':
                    j += 2
                    continue
                if ch == quote:
                    closed = True
                    j += 1
                    break
                if ch == '\n':
                    break
                j += 1
            if not closed:
                line, col = at(i)
                errors.append(dict(error='UnterminatedString', line=line, col=col))
                break
            if len(tokens) >= MAX_TOKENS:
                cut = True
                break
            line, col = at(i)
            tokens.append(dict(type='string', value=text[i + 1:j - 1][:400], lineno=line, col=col))
            i = j
            continue
        if c == '`':
            j = i + 1
            closed = False
            while j < n:
                ch = text[j]
                if ch == '\\':
                    j += 2
                    continue
                if ch == '`':
                    closed = True
                    j += 1
                    break
                j += 1
            if not closed:
                line, col = at(i)
                errors.append(dict(error='UnterminatedTemplate', line=line, col=col))
                break
            if len(tokens) >= MAX_TOKENS:
                cut = True
                break
            line, col = at(i)
            tokens.append(dict(type='template', value=None, lineno=line, col=col))
            i = j
            continue
        if c == '/' and not text.startswith(('//', '/*'), i) and _js_regex_allowed(tokens[-1] if tokens else None):
            j, in_class, closed = i + 1, False, False
            while j < n:
                ch = text[j]
                if ch == '\\':
                    j += 2
                    continue
                if ch == '\n':
                    break
                if ch == '[':
                    in_class = True
                elif ch == ']':
                    in_class = False
                elif ch == '/' and not in_class:
                    closed = True
                    j += 1
                    break
                j += 1
            if not closed:
                line, col = at(i)
                errors.append(dict(error='UnterminatedRegex', line=line, col=col))
                break
            while j < n and (text[j].isalnum() or text[j] in '_$'):
                j += 1
            i = j
            continue
        if c.isalpha() or c in '_$' or ord(c) > 127:
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in '_$' or ord(text[j]) > 127):
                j += 1
            if len(tokens) >= MAX_TOKENS:
                cut = True
                break
            line, col = at(i)
            tokens.append(dict(type='ident', value=text[i:j], lineno=line, col=col))
            i = j
            continue
        if c.isdigit():
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in '_.'):
                j += 1
            if len(tokens) >= MAX_TOKENS:
                cut = True
                break
            line, col = at(i)
            tokens.append(dict(type='number', value=text[i:j], lineno=line, col=col))
            i = j
            continue
        multi = None
        for width in (3, 2):
            piece = text[i:i + width]
            if piece in ('...', '===', '!==', '>>>', '**=', '<<=', '>>=', '&&=', '||=', '??=',
                         '=>', '==', '!=', '<=', '>=', '&&', '||', '??', '++', '--', '+=', '-=',
                         '*=', '/=', '%=', '&=', '|=', '^=', '<<', '>>', '**', '?.'):
                multi = piece
                break
        piece = multi or c
        if len(tokens) >= MAX_TOKENS:
            cut = True
            break
        line, col = at(i)
        tokens.append(dict(type='punct', value=piece, lineno=line, col=col))
        i += len(piece)
    return tokens, errors, cut


def _js_names(tokens, start, end):
    names, brace, alias = [], 0, False
    for k in range(start, min(end, start + 120)):
        tk = tokens[k]
        value = tk['value']
        if tk['type'] == 'punct':
            if value == '{':
                brace += 1
            elif value == '}':
                brace = max(0, brace - 1)
            elif value == ',':
                alias = False
            continue
        if tk['type'] != 'ident':
            continue
        if value == 'as':
            alias = True
            continue
        if value == 'type' and not brace:
            continue
        if alias:
            alias = False
            continue
        if value not in ('import', 'export', 'from'):
            names.append(value)
        if len(names) >= 24:
            break
    return names


def _parse_javascript(text, path):
    """Static JS/TS import/export/require requests and dynamic markers. Never executes source."""
    tokens, errors, cut = _lex_javascript(text)
    if errors:
        first = errors[0]
        return dict(parsed=False, error=first['error'], line=first['line'], offset=first.get('col'),
                    imports=[], dynamic=[], truncated=cut)
    if tokens and tokens[-1]['lineno'] > MAX_LINES:
        cut = True
    requests, dynamic = [], []
    n = len(tokens)
    cut_entries = False

    def punct(k, value):
        return k < n and tokens[k]['type'] == 'punct' and tokens[k]['value'] == value

    def after_dot(k):
        return k > 0 and tokens[k - 1]['type'] == 'punct' and tokens[k - 1]['value'] in ('.', '?.')

    def add_request(kind, module, names, token):
        nonlocal cut_entries
        if len(requests) >= MAX_IMPORTS:
            cut_entries = True
            return
        requests.append(dict(kind=kind, module=module, names=list(names), level=0,
                             lineno=token['lineno'], col=token['col']))

    def add_dynamic(marker, literal, token, why):
        nonlocal cut_entries
        if len(dynamic) >= MAX_DYNAMIC:
            cut_entries = True
            return
        value = literal[:LITERAL_CHARS] if isinstance(literal, str) else None
        dynamic.append(dict(marker=marker, literal=value,
                            literal_truncated=isinstance(literal, str) and len(literal) > LITERAL_CHARS,
                            target_known=value is not None, lineno=token['lineno'], col=token['col'], why=why))

    i = 0
    while i < n:
        tk = tokens[i]
        value = tk['value'] if tk['type'] == 'ident' else None
        if value == 'import' and not after_dot(i):
            k = i + 1
            if punct(k, '('):
                depth, j = 0, k
                while j < n:
                    if punct(j, '('):
                        depth += 1
                    elif punct(j, ')'):
                        depth -= 1
                        if depth == 0:
                            break
                    j += 1
                arg = tokens[k + 1:j]
                literal = arg[0]['value'] if len(arg) == 1 and arg[0]['type'] == 'string' else None
                add_dynamic('dynamic import', literal, tk,
                            'Dynamic import() call reported as a marker only; never resolved to recorded files.')
                i = k + 1
                continue
            if k < n and tokens[k]['type'] == 'string':
                add_request('import', tokens[k]['value'], [], tk)
                i = k + 1
                continue
            depth, j, found = 0, k, None
            while j < min(n, k + 240):
                tj = tokens[j]
                if tj['type'] == 'punct':
                    pv = tj['value']
                    if pv == '{':
                        depth += 1
                    elif pv == '}':
                        depth = max(0, depth - 1)
                    elif pv == ';' and depth == 0:
                        break
                elif tj['type'] == 'ident' and j > k and depth == 0 and tj['value'] in ('import', 'export'):
                    break
                if (tj['type'] == 'ident' and tj['value'] == 'from' and depth == 0
                        and j + 1 < min(n, k + 241) and tokens[j + 1]['type'] == 'string'):
                    found = j
                    break
                j += 1
            if found is not None:
                add_request('import', tokens[found + 1]['value'], _js_names(tokens, k, found), tk)
                i = found + 2
                continue
            i += 1
            continue
        if value == 'export' and not after_dot(i):
            depth, j, found = 0, i + 1, None
            while j < min(n, i + 260):
                tj = tokens[j]
                if tj['type'] == 'punct':
                    pv = tj['value']
                    if pv == '{':
                        depth += 1
                    elif pv == '}':
                        depth = max(0, depth - 1)
                    elif pv == ';' and depth == 0:
                        break
                elif tj['type'] == 'ident' and j > i + 1 and depth == 0 and tj['value'] in ('import', 'export'):
                    break
                if (tj['type'] == 'ident' and tj['value'] == 'from' and depth == 0
                        and j + 1 < min(n, i + 261) and tokens[j + 1]['type'] == 'string'):
                    between = [tokens[q] for q in range(i + 1, j)]
                    if (between and between[0]['type'] == 'ident' and between[0]['value'] == 'type'
                            and len(between) > 1):
                        between = between[1:]
                    first = between[0] if between else None
                    if first is not None and ((first['type'] == 'punct' and first['value'] == '*')
                                              or (first['type'] == 'punct' and first['value'] == '{')):
                        found = j
                    elif first is not None and first['type'] == 'ident' and first['value'] == 'default':
                        break
                    break
                j += 1
            if found is not None:
                names = []
                for q in range(i + 1, found):
                    if tokens[q]['type'] == 'punct' and tokens[q]['value'] == '{':
                        names = _js_names(tokens, q, found)
                        break
                add_request('export', tokens[found + 1]['value'], names, tk)
                i = found + 2
                continue
            i += 1
            continue
        if value == 'require' and not after_dot(i):
            if punct(i + 1, '('):
                literal = None
                if i + 2 < n and tokens[i + 2]['type'] == 'string':
                    literal = tokens[i + 2]['value']
                if (i + 2 < n and tokens[i + 2]['type'] == 'string'
                        and punct(i + 3, ')')):
                    add_request('require', tokens[i + 2]['value'], [], tk)
                    i += 4
                    continue
                add_dynamic('require', literal, tk,
                            'Non-literal/computed require() call reported as a marker only; never resolved.')
                i += 1
                continue
        i += 1
    return dict(parsed=True, error=None, line=None, offset=None, imports=requests, dynamic=dynamic,
                truncated=bool(cut or cut_entries))


# ---------------------------------------------------------------- recorded paths and JS resolution

def _recorded_paths(tasks, casefold=True):
    """{normalized recorded path: {task,path,ext}} first deterministic task wins.

    JavaScript/TypeScript and C/C++ lookups fold case so recorded paths compare
    cross-platform. Rust module/use identifiers are case-sensitive: ``Point`` is an item,
    not the module file ``point.rs``, so Rust passes ``casefold=False``.
    """
    out = {}
    for tid in sorted(tasks):
        t = tasks[tid]
        if not isinstance(t, dict):
            continue
        path = _clean(t.get('path') or '')
        if path:
            key = _norm(path) if casefold else path
            out.setdefault(key, dict(task=tid, path=path, ext=_ext(path)))
    return out


# ---------------------------------------------------------------- local workspace metadata (bounded)

def _staged_text(store, task, limit=65536):
    """Small recorded staged metadata text, or None. Never reads outside the object store."""
    if store is None or not isinstance(task, dict) or not task.get('stage'):
        return None
    try:
        raw = store.get(task['stage'])
    except Exception:
        return None
    if isinstance(raw, str):
        raw = raw.encode('utf8', 'surrogatepass')
    if not isinstance(raw, (bytes, bytearray)):
        return None
    try:
        return bytes(raw)[:limit].decode('utf-8-sig')
    except UnicodeDecodeError:
        return None


def _jsonc(text):
    """Parse small JSON-with-comments config (tsconfig/jsconfig); None when malformed."""
    out, i, n, quoted, escaped = [], 0, len(text), False, False
    while i < n:
        c = text[i]
        if quoted:
            out.append(c)
            if escaped:
                escaped = False
            elif c == '\\':
                escaped = True
            elif c == '"':
                quoted = False
            i += 1
            continue
        if c == '"':
            quoted = True
            out.append(c)
            i += 1
            continue
        if text.startswith('//', i):
            j = text.find('\n', i + 2)
            i = n if j < 0 else j
            continue
        if text.startswith('/*', i):
            j = text.find('*/', i + 2)
            i = n if j < 0 else j + 2
            out.append(' ')
            continue
        out.append(c)
        i += 1
    cleaned = ''.join(out)
    for _ in range(4):
        fixed = re.sub(r',(\s*[}\]])', r'\1', cleaned)
        if fixed == cleaned:
            break
        cleaned = fixed
    try:
        return json.loads(cleaned)
    except (ValueError, TypeError):
        return None


def _metadata_tasks(tasks, names):
    rows = []
    for tid in sorted(tasks):
        t = tasks[tid]
        if not isinstance(t, dict):
            continue
        path = _clean(t.get('path') or '')
        if path.rsplit('/', 1)[-1] in names:
            rows.append((path, tid, t))
    rows.sort(key=lambda x: (x[0], x[1]))
    return rows


def _python_workspace_roots(store, tasks):
    """Declared local Python source roots from recorded pyproject.toml/setup.cfg metadata only."""
    roots = set()
    if store is None:
        return []
    seen = 0

    def add(directory, value):
        if not isinstance(value, str):
            return
        value = value.strip().replace('\\', '/')
        if not value or re.match(r'^(?:[A-Za-z]:/|/|//)', value):
            return
        r = posixpath.normpath(posixpath.join(directory, value) if directory else value)
        if r not in ('', '.', '..') and not r.startswith('../') and not r.startswith('/'):
            roots.add(r)

    for path, tid, t in _metadata_tasks(tasks, ('pyproject.toml', 'setup.cfg')):
        if seen >= 12:
            break
        text = _staged_text(store, t)
        if text is None:
            continue
        seen += 1
        directory = posixpath.dirname(path)
        if path.rsplit('/', 1)[-1] == 'pyproject.toml':
            try:
                data = tomllib.loads(text)
            except (tomllib.TOMLDecodeError, ValueError):
                continue
            tool = data.get('tool') if isinstance(data.get('tool'), dict) else {}
            st = tool.get('setuptools') if isinstance(tool.get('setuptools'), dict) else {}
            pd = st.get('package-dir')
            if isinstance(pd, dict):
                for value in pd.values():
                    add(directory, value)
            find = st.get('packages')
            if isinstance(find, dict):
                where = find.get('find') if isinstance(find.get('find'), dict) else find
                wh = where.get('where') if isinstance(where, dict) else None
                if isinstance(wh, list):
                    for value in wh:
                        add(directory, value)
            hatch = tool.get('hatch') if isinstance(tool.get('hatch'), dict) else {}
            build = hatch.get('build') if isinstance(hatch.get('build'), dict) else {}
            targets = build.get('targets') if isinstance(build.get('targets'), dict) else {}
            wheel = targets.get('wheel') if isinstance(targets.get('wheel'), dict) else {}
            pkgs = wheel.get('packages')
            if isinstance(pkgs, list):
                for value in pkgs:
                    if isinstance(value, str) and value.strip():
                        parent = posixpath.dirname(value.strip().replace('\\', '/'))
                        add(directory, parent if parent else '.')
            poetry = tool.get('poetry') if isinstance(tool.get('poetry'), dict) else {}
            for item in (poetry.get('packages') if isinstance(poetry.get('packages'), list) else []):
                if isinstance(item, dict):
                    add(directory, item.get('from') if isinstance(item.get('from'), str) and item.get('from') else '.')
            pytest_cfg = tool.get('pytest') if isinstance(tool.get('pytest'), dict) else {}
            ini = pytest_cfg.get('ini_options') if isinstance(pytest_cfg.get('ini_options'), dict) else {}
            for value in (ini.get('pythonpath') if isinstance(ini.get('pythonpath'), list) else []):
                add(directory, value)
        else:
            section = ''
            for line in text.splitlines()[:4000]:
                s = line.strip()
                if s.startswith('[') and s.endswith(']'):
                    section = s[1:-1].strip().lower()
                    continue
                if '=' not in s or s.startswith(('#', ';')):
                    continue
                key, value = (x.strip() for x in s.split('=', 1))
                if section == 'options' and key == 'package_dir':
                    for part in value.split():
                        if part.startswith('=') and len(part) > 1:
                            add(directory, part[1:])
                elif section == 'options.packages.find' and key == 'where':
                    for part in value.replace(',', ' ').split():
                        add(directory, part)
    return sorted(roots)


def _typescript_aliases(store, tasks):
    """Local tsconfig/jsconfig paths+baseUrl and recorded package.json workspace package roots."""
    result = dict(configs=[], packages=[])
    if store is None:
        return result
    configs = packages = 0
    for path, tid, t in _metadata_tasks(tasks, ('tsconfig.json', 'jsconfig.json', 'package.json')):
        base = path.rsplit('/', 1)[-1]
        text = _staged_text(store, t)
        if text is None:
            continue
        data = _jsonc(text)
        if not isinstance(data, dict):
            continue
        directory = posixpath.dirname(path)
        if base == 'package.json':
            if packages >= 24:
                continue
            name = data.get('name')
            if isinstance(name, str) and re.fullmatch(r'[@A-Za-z0-9_.\-/]{1,80}', name):
                result['packages'].append(dict(name=name, dir=directory, path=path))
                packages += 1
            continue
        if configs >= 8:
            continue
        configs += 1
        co = data.get('compilerOptions') if isinstance(data.get('compilerOptions'), dict) else {}
        base_url = co.get('baseUrl') if isinstance(co.get('baseUrl'), str) else None
        if base_url is not None:
            raw = base_url.strip().replace('\\', '/')
            if re.match(r'^(?:[A-Za-z]:/|/|//)', raw):
                base = ''
            else:
                base = posixpath.normpath(posixpath.join(directory, raw) if directory else raw)
        else:
            base = directory or '.'
        if not base or base == '.':
            base = ''
        elif base == '..' or base.startswith('../') or base.startswith('/'):
            base = ''
        paths = {}
        raw_paths = co.get('paths') if isinstance(co.get('paths'), dict) else {}
        for pat, targets in raw_paths.items():
            if isinstance(pat, str) and 0 < len(pat) <= 160 and isinstance(targets, list):
                good = [x.strip().replace('\\', '/') for x in targets
                        if isinstance(x, str) and 0 < len(x.strip()) <= 200]
                if good:
                    paths[pat] = good[:16]
        result['configs'].append(dict(path=path, base=base, paths=paths, base_url=base_url))
    return result


JS_TS_EXTENSIONS = ('.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs', '.json')
JS_JS_EXTENSIONS = ('.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.json')
JS_EXT_REWRITE = {'js': ('.ts', '.tsx'), 'jsx': ('.tsx', '.ts'), 'mjs': ('.mts',),
                  'cjs': ('.cts',)}


def _ts_alias_hit(spec, aliases, pick):
    """Resolve one bare TS/JS specifier via local tsconfig paths/baseUrl or workspace package roots."""
    def clean(*bits):
        cand = posixpath.normpath(posixpath.join(*[b for b in bits if b not in (None, '')]) if any(
            b not in (None, '') for b in bits) else '')
        if not cand or cand in ('.', '..') or cand.startswith('../') or cand.startswith('/'):
            return None
        return cand

    for cfg in aliases.get('configs', []):
        base, paths = cfg.get('base') or '', cfg.get('paths') or {}
        groups = []
        if spec in paths:
            groups.append(paths[spec])
        wild = sorted(((pat, targets) for pat, targets in paths.items() if '*' in pat),
                      key=lambda x: (-len(x[0].split('*', 1)[0]), x[0]))
        for pat, targets in wild:
            if pat.count('*') != 1:
                continue
            pre, post = pat.split('*', 1)
            if spec.startswith(pre) and spec.endswith(post) and len(spec) >= len(pre) + len(post):
                star = spec[len(pre):len(spec) - len(post) if post else None]
                group = [target.replace('*', star) for target in targets if target.count('*') <= 1]
                if group:
                    groups.append(group)
                    break
        for group in groups:
            for target in group:
                cand = clean(base, target)
                if cand:
                    hit, _ = pick(cand)
                    if hit:
                        return hit, 'tsconfig-path'
        if cfg.get('base_url'):
            cand = clean(base, spec)
            if cand:
                hit, _ = pick(cand)
                if hit:
                    return hit, 'tsconfig-baseUrl'
    for pkg in aliases.get('packages', []):
        name, root = pkg['name'], pkg.get('dir') or ''
        if spec == name:
            rem = ''
        elif spec.startswith(name + '/'):
            rem = spec[len(name) + 1:]
        else:
            continue
        cand = clean(root, rem) if rem else root
        if cand:
            hit, _ = pick(cand)
            if hit:
                return hit, 'workspace-package'
    return None


def _resolve_javascript(task, path, requests, recorded, aliases=None):
    """Resolve literal JS/TS module specifiers against recorded task paths only."""
    edges, unresolved, cut = [], [], False
    ext = _ext(path)
    ts_like = ext in ('ts', 'tsx')
    exts = JS_TS_EXTENSIONS if ts_like else JS_JS_EXTENSIONS
    importer_dir = posixpath.dirname(_clean(path))

    def full():
        return len(edges) + len(unresolved) >= MAX_IMPORTS

    def hit_for(target):
        hit = recorded.get(_norm(target))
        if hit and hit['ext'] in JAVASCRIPT_TARGET_EXTENSIONS:
            return hit, 'exact'
        return None, None

    def pick(target):
        hit, via = hit_for(target)
        if hit:
            return hit, via
        spec_ext = _ext(target)
        mapped = JS_EXT_REWRITE.get(spec_ext)
        if mapped:
            stem_base = target[:-(len(spec_ext) + 1)] if spec_ext else target
            for suffix in mapped:
                hit, via = hit_for(stem_base + suffix)
                if hit:
                    return hit, 'typescript-extension'
        if spec_ext not in JAVASCRIPT_TARGET_EXTENSIONS:
            for suffix in exts:
                hit, via = hit_for(target + suffix)
                if hit:
                    return hit, 'extension'
        for suffix in exts:
            hit, via = hit_for(target + '/index' + suffix)
            if hit:
                return hit, 'index'
        return None, None

    def emit(kind, raw, names, token, hit=None, why=None, stdlib=False):
        nonlocal cut
        if full():
            cut = True
            return
        base = dict(kind=kind, task=task, path=_clean(path), language='javascript', format=ext,
                    module=raw, names=list(names), level=0, lineno=token.get('lineno'),
                    col=token.get('col'))
        if hit is not None:
            edges.append(dict(base, target=hit['path'], target_task=hit['task'],
                              target_module=hit['path'], relation='static import',
                              resolved_via=token.get('via', 'direct')))
        else:
            unresolved.append(dict(base, base_module=raw, stdlib=bool(stdlib), why=why))

    for req in requests:
        raw = req.get('module') or ''
        spec = raw.strip()
        token = dict(lineno=req.get('lineno'), col=req.get('col'))
        kind, names = req.get('kind') or 'import', req.get('names') or []
        if not spec:
            emit(kind, raw, names, token, why='Empty module specifier.')
            continue
        if spec.startswith('./') or spec.startswith('../') or spec in ('.', '..'):
            target = posixpath.normpath(posixpath.join(importer_dir, spec) if importer_dir else spec)
            if target == '..' or target.startswith('../') or target.startswith('/'):
                emit(kind, raw, names, token, why='Relative specifier escapes the repository root.')
                continue
            hit, via = pick(target)
        elif spec.startswith('/'):
            target = posixpath.normpath(spec.lstrip('/'))
            if target in ('', '.', '..') or target.startswith('../') or target.startswith('/'):
                emit(kind, raw, names, token, why='Root-relative specifier is outside the repository.')
                continue
            hit, via = pick(target)
        else:
            top = spec.split('/', 1)[0]
            stdlib = spec.startswith('node:') or top in NODE_BUILTINS
            if not stdlib and aliases:
                alias = _ts_alias_hit(spec, aliases, pick)
                if alias is not None:
                    hit, via = alias
                    token['via'] = via
                    emit(kind, raw, names, token, hit=hit)
                    continue
            emit(kind, raw, names, token, stdlib=stdlib,
                 why='Bare/package specifier is not resolved; only relative, root-relative or node: '
                     'literal static imports are linked to recorded task paths (no dependency resolution).')
            continue
        if hit is not None:
            token['via'] = via
            emit(kind, raw, names, token, hit=hit)
        else:
            emit(kind, raw, names, token,
                 why='No recorded task path matches this JS/TS specifier using the bounded candidate '
                     'extensions and index rules.')
    return edges, unresolved, cut


# ---------------------------------------------------------------- Rust (bounded lexical scanner)

RUST_STDLIB = frozenset(('std', 'core', 'alloc', 'proc_macro', 'test'))


def _lex_rust(text):
    """Bounded Rust tokenizer. Skips comments/strings/raw strings/char/lifetime text."""
    tokens, errors = [], []
    n = len(text)
    line_starts = [0]
    for idx, ch in enumerate(text):
        if ch == '\n':
            line_starts.append(idx + 1)

    def at(off):
        line = bisect_right(line_starts, off)
        return line, off - line_starts[line - 1]

    cut = False

    def emit(kind, value, start):
        nonlocal cut
        if len(tokens) >= MAX_TOKENS:
            cut = True
            return False
        line, col = at(start)
        tokens.append(dict(type=kind, value=value, lineno=line, col=col))
        return True

    i = 0
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if text.startswith('//', i):
            end = text.find('\n', i + 2)
            i = n if end < 0 else end
            continue
        if text.startswith('/*', i):
            start, depth, j = i, 1, i + 2
            while j < n and depth:
                if text.startswith('/*', j):
                    depth += 1
                    j += 2
                elif text.startswith('*/', j):
                    depth -= 1
                    j += 2
                else:
                    j += 1
            if depth:
                line, col = at(start)
                errors.append(dict(error='UnterminatedComment', line=line, col=col))
                break
            i = j
            continue
        raw = re.match(r'(?:br|rb|r)(#*)"', text[i:i + 56])
        if raw:
            hashes = raw.group(1)
            start, j = i, i + len(raw.group(0))
            close = '"' + hashes
            end = text.find(close, j)
            if end < 0:
                line, col = at(start)
                errors.append(dict(error='UnterminatedRawString', line=line, col=col))
                break
            if not emit('string', text[j:end][:400], start):
                break
            i = end + len(close)
            continue
        quote_at = None
        if c in 'bc' and i + 1 < n and text[i + 1] in ('"', "'"):
            quote_at = i + 1
        elif c in ('"',):
            quote_at = i
        if quote_at is None and c == "'":
            j = i + 1
            if j < n and text[j] == '\\':
                end = text.find("'", j + 2, min(n, j + 15))
                if end != -1:
                    if not emit('char', None, i):
                        break
                    i = end + 1
                    continue
            elif j + 1 < n and text[j + 1] == "'":
                if not emit('char', None, i):
                    break
                i = j + 2
                continue
            if j < n and (text[j].isalpha() or text[j] == '_'):
                while j < n and (text[j].isalnum() or text[j] == '_'):
                    j += 1
                if not emit('lifetime', text[i:j], i):
                    break
                i = j
                continue
            if not emit('punct', "'", i):
                break
            i += 1
            continue
        if quote_at is not None:
            quote, start, j, closed = text[quote_at], i, quote_at + 1, False
            while j < n:
                ch = text[j]
                if ch == '\\':
                    j += 2
                    continue
                if ch == quote:
                    closed, j = True, j + 1
                    break
                j += 1
            if not closed:
                line, col = at(start)
                errors.append(dict(error='UnterminatedString', line=line, col=col))
                break
            if not emit('char' if quote == "'" else 'string', text[quote_at + 1:j - 1][:400], start):
                break
            i = j
            continue
        if c.isalpha() or c == '_' or ord(c) > 127:
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] == '_' or ord(text[j]) > 127):
                j += 1
            if not emit('ident', text[i:j], i):
                break
            i = j
            continue
        if c.isdigit():
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in '._'):
                j += 1
            if not emit('number', text[i:j], i):
                break
            i = j
            continue
        piece = None
        for multi in ('<<=', '>>=', '...', '..=', '::', '->', '=>', '..', '<=', '>=', '==',
                      '!=', '&&', '||', '+=', '-=', '*=', '/=', '%=', '&=', '|=', '^=', '<<', '>>'):
            if text.startswith(multi, i):
                piece = multi
                break
        piece = piece or c
        if not emit('punct', piece, i):
            break
        i += len(piece)
    return tokens, errors, cut


def _skip_delimited(tokens, k):
    opens = {'(': ')', '[': ']', '{': '}'}
    if k >= len(tokens) or tokens[k]['type'] != 'punct' or tokens[k]['value'] not in opens:
        return k
    stack, j = [opens[tokens[k]['value']]], k + 1
    while j < len(tokens) and stack:
        tk = tokens[j]
        if tk['type'] == 'punct':
            if tk['value'] in opens:
                stack.append(opens[tk['value']])
            elif tk['value'] == stack[-1]:
                stack.pop()
        j += 1
    return j


def _rust_use_entries(tokens, i, base, out, depth=0):
    """Parse comma-separated Rust use-tree entries / groups until } or ; (bounded depth)."""
    n = len(tokens)
    if depth > 8:
        return i + 1
    while i < n:
        segs, alias, glob, used = list(base), None, False, False
        progressed = False
        while i < n:
            tk = tokens[i]
            typ, val = tk['type'], tk['value']
            if typ == 'punct' and val in (';', '}'):
                break
            if typ == 'punct' and val == ',':
                i += 1
                progressed = True
                break
            if typ == 'punct' and val == '*':
                glob, used, i, progressed = True, True, i + 1, True
                continue
            if typ == 'ident' and val == 'as':
                i += 1
                if i < n and tokens[i]['type'] == 'ident':
                    alias, i, used, progressed = tokens[i]['value'], i + 1, True, True
                continue
            if typ == 'ident':
                segs.append(val)
                used, i, progressed = True, i + 1, True
                if i < n and tokens[i]['type'] == 'punct' and tokens[i]['value'] == '::':
                    i += 1
                    if i < n and tokens[i]['type'] == 'punct' and tokens[i]['value'] == '{':
                        i += 1
                        while i < n and not (tokens[i]['type'] == 'punct' and tokens[i]['value'] == '}'):
                            if tokens[i]['type'] == 'punct' and tokens[i]['value'] == ',':
                                i += 1
                                continue
                            before = i
                            i = _rust_use_entries(tokens, i, segs, out, depth + 1)
                            if i == before:
                                i += 1
                        if i < n and tokens[i]['type'] == 'punct' and tokens[i]['value'] == '}':
                            i += 1
                        # group entries were appended; parent entry has no path of its own
                        while i < n and tokens[i]['type'] == 'punct' and tokens[i]['value'] == ',':
                            i += 1
                        return i
                    continue
                continue
            # Rust 2015 leading :: or unexpected token
            i += 1
            progressed = True
        if used:
            out.append(dict(segments=segs, glob=glob, alias=alias))
        if not progressed:
            if i < n and tokens[i]['type'] == 'punct' and tokens[i]['value'] in (';', '}'):
                break
            i += 1
    return i


def _parse_rust(text, path):
    """Static Rust module/use declarations and macro/include markers; never compiles source."""
    tokens, errors, cut = _lex_rust(text)
    if errors:
        first = errors[0]
        return dict(parsed=False, error=first['error'], line=first['line'], offset=first.get('col'),
                    imports=[], dynamic=[], truncated=cut)
    if tokens and tokens[-1]['lineno'] > MAX_LINES:
        cut = True
    n = len(tokens)
    requests, dynamic = [], []
    cut_entries = False
    pending_cfg, pending_path = False, False

    def punct(k, value):
        return k < n and tokens[k]['type'] == 'punct' and tokens[k]['value'] == value

    def add_dynamic(marker, literal, tk, why):
        nonlocal cut_entries
        if len(dynamic) >= MAX_DYNAMIC:
            cut_entries = True
            return
        value = literal[:LITERAL_CHARS] if isinstance(literal, str) else None
        dynamic.append(dict(marker=marker, literal=value,
                            literal_truncated=isinstance(literal, str) and len(literal) > LITERAL_CHARS,
                            target_known=value is not None, lineno=tk['lineno'], col=tk['col'], why=why))

    i = 0
    while i < n:
        tk = tokens[i]
        typ, val = tk['type'], tk['value']
        if typ == 'punct' and val == '#':
            j = i + 1
            if j < n and tokens[j]['type'] == 'punct' and tokens[j]['value'] == '!':
                j += 1
            if j < n and tokens[j]['type'] == 'punct' and tokens[j]['value'] == '[':
                end = _skip_delimited(tokens, j)
                inner = tokens[j + 1:max(j + 1, end - 1)]
                first = inner[0]['value'] if inner and inner[0]['type'] == 'ident' else ''
                pending_cfg |= first in ('cfg', 'cfg_attr')
                pending_path |= first == 'path'
                i = end
                continue
            i = j
            continue
        if typ == 'ident' and val == 'macro_rules' and punct(i + 1, '!'):
            j = i + 2
            if j < n and tokens[j]['type'] == 'ident':
                j += 1
            if j < n and tokens[j]['type'] == 'punct' and tokens[j]['value'] in ('(', '[', '{'):
                end = _skip_delimited(tokens, j)
                inner = tokens[j + 1:max(j + 1, end - 1)]
                if any(x['type'] == 'ident' and x['value'] in ('use', 'mod', 'include', 'include_str',
                                                               'include_bytes')
                       for x in inner):
                    add_dynamic('macro_rules', None, tk,
                                'Items generated inside macro_rules! are reported as a marker only; never resolved.')
                i = end
                pending_cfg, pending_path = False, False
                continue
        if typ == 'ident' and i + 1 < n and punct(i + 1, '!'):
            j = i + 2
            if j < n and tokens[j]['type'] == 'punct' and tokens[j]['value'] in ('(', '[', '{'):
                end = _skip_delimited(tokens, j)
                inner = tokens[j + 1:max(j + 1, end - 1)]
                if val in ('include', 'include_str', 'include_bytes'):
                    lit = inner[0]['value'] if inner and inner[0]['type'] == 'string' else None
                    add_dynamic(val + '!', lit, tk,
                                'Rust ' + val + '! literal is reported as a marker only; never resolved to recorded files.')
                elif any(x['type'] == 'ident' and x['value'] in ('use', 'mod', 'include', 'include_str',
                                                                 'include_bytes') for x in inner):
                    add_dynamic('macro:' + val[:80], None, tk,
                                'Macro invocation token tree skipped; macro-generated modules/imports are not resolved.')
                i = end
                pending_cfg, pending_path = False, False
                continue
        if typ == 'ident' and val == 'mod':
            j = i + 1
            if j < n and tokens[j]['type'] == 'ident':
                name = tokens[j]['value']
                k = j + 1
                if punct(k, ';'):
                    if len(requests) >= MAX_IMPORTS:
                        cut_entries = True
                    else:
                        requests.append(dict(kind='mod', name=name, lineno=tk['lineno'], col=tk['col'],
                                             conditional=pending_cfg, path_attr=pending_path))
                    i = k + 1
                    pending_cfg, pending_path = False, False
                    continue
                if punct(k, '{'):
                    end = _skip_delimited(tokens, k)
                    inner = tokens[k + 1:max(k + 1, end - 1)]
                    if any(x['type'] == 'ident' and x['value'] in ('use', 'mod') for x in inner):
                        add_dynamic('inline-module', None, tk,
                                    'Inline module `mod ' + name + ' { ... }` body skipped; its relative paths use '
                                    'a different module scope and are not resolved.')
                    i = end
                    pending_cfg, pending_path = False, False
                    continue
            i += 1
            continue
        if (typ == 'ident' and val == 'use'
                and not (i > 0 and tokens[i - 1]['type'] == 'punct' and tokens[i - 1]['value'] in ('.', '::'))):
            out, j, guard = [], i + 1, 0
            while j < n and not punct(j, ';') and guard < 300:
                before = j
                j = _rust_use_entries(tokens, j, [], out)
                guard += 1
                if j == before:
                    j += 1
            if j < n and punct(j, ';'):
                j += 1
            for item in out:
                if len(requests) >= MAX_IMPORTS:
                    cut_entries = True
                    break
                requests.append(dict(kind='use', segments=item['segments'], glob=item['glob'],
                                     alias=item['alias'], lineno=tk['lineno'], col=tk['col'],
                                     conditional=pending_cfg))
            pending_cfg, pending_path = False, False
            i = j
            continue
        if typ == 'ident' and val in ('fn', 'struct', 'enum', 'trait', 'impl', 'type', 'static', 'const',
                                      'let', 'extern', 'union'):
            pending_cfg, pending_path = False, False
        i += 1
    return dict(parsed=True, error=None, line=None, offset=None, imports=requests, dynamic=dynamic,
                truncated=bool(cut or cut_entries))


def _rust_module_info(path):
    """(crate_root_dir, module_segments, stem, root_file) for one recorded .rs path, or None."""
    parts = _parts(path)
    if not parts or _ext(path) != 'rs':
        return None
    dirs = parts[:-1]
    stem = parts[-1][:-3]
    if not stem:
        return None
    if 'src' in dirs:
        idx = len(dirs) - 1 - dirs[::-1].index('src')
        root = '/'.join(dirs[:idx + 1])
        rel = dirs[idx + 1:]
    else:
        root = '/'.join(dirs)
        rel = dirs
    bin_root = (len(parts) >= 3 and parts[-3] == 'src' and parts[-2] == 'bin' and stem != 'mod')
    root_file = stem in ('lib', 'main') or bin_root
    segs = list(rel) if (stem in ('lib', 'main', 'mod') or bin_root) else list(rel) + [stem]
    if bin_root:
        root = '/'.join(dirs)
        segs = []
    return dict(root=root, segs=segs, stem=stem, root_file=root_file)


def _resolve_rust(task, path, requests, recorded):
    """Resolve literal Rust mod/use declarations against recorded repo-relative .rs task paths."""
    edges, unresolved, cut = [], [], False
    info = _rust_module_info(path)
    if info is None:
        return edges, unresolved, cut
    root, me = info['root'], info['segs']

    def join(base, *names):
        bits = [b for b in [base] + list(names) if b not in (None, '')]
        return '/'.join(bits)

    def candidates(segs):
        if not segs:
            return [join(root, x) for x in ('lib.rs', 'main.rs', 'mod.rs')]
        base = join(root, *segs)
        return [base + '.rs', base + '/mod.rs']

    def lookup(cands):
        for cand in cands:
            hit = recorded.get(_clean(cand))
            if hit and hit['ext'] == 'rs':
                return hit
        return None

    def full():
        return len(edges) + len(unresolved) >= MAX_IMPORTS

    def add_edge(req, module, names, hit, target_module, glob=False, alias=None, why=None):
        nonlocal cut
        if full():
            cut = True
            return
        edges.append(dict(kind=req['kind'], task=task, path=_clean(path), language='rust', format='rs',
                          module=module, names=list(names), level=0, lineno=req.get('lineno'),
                          col=req.get('col'), target=hit['path'], target_task=hit['task'],
                          target_module=target_module, relation='static import', glob=bool(glob),
                          alias=alias, conditional=bool(req.get('conditional'))))

    def add_unresolved(req, module, names, base_module, why, stdlib=False, glob=False, alias=None):
        nonlocal cut
        if full():
            cut = True
            return
        unresolved.append(dict(kind=req['kind'], task=task, path=_clean(path), language='rust',
                               format='rs', module=module, names=list(names), level=0,
                               lineno=req.get('lineno'), col=req.get('col'), base_module=base_module,
                               stdlib=bool(stdlib), why=why, glob=bool(glob), alias=alias,
                               conditional=bool(req.get('conditional'))))

    for req in requests:
        cond = bool(req.get('conditional'))
        if req['kind'] == 'mod':
            name = req.get('name') or ''
            module = '::'.join(me + [name]) if name else '::'.join(me)
            if req.get('path_attr'):
                add_unresolved(req, module, [], module,
                               'Rust #[path] attribute override is not resolved by this bounded adapter.')
                continue
            if info['root_file'] or info['stem'] in ('lib', 'main', 'mod'):
                base = posixpath.dirname(_clean(path))
            else:
                parent_dir = posixpath.dirname(_clean(path))
                base = (parent_dir + '/' + info['stem']) if parent_dir else info['stem']
            cands = [base + '/' + name + '.rs' if base else name + '.rs',
                     (base + '/' + name + '/mod.rs') if base else name + '/mod.rs']
            hit = lookup(cands)
            if hit:
                add_edge(req, module, [], hit, '::'.join(me + [name]))
            else:
                add_unresolved(req, module, [], module,
                               'No recorded Rust module file matches candidate ' + ' / '.join(cands)
                               + ' for this literal mod declaration.')
            continue
        segs = list(req.get('segments') or [])
        if not segs:
            add_unresolved(req, '', [], '', 'Empty Rust use path.')
            continue
        glob, alias = bool(req.get('glob')), req.get('alias')
        original = '::'.join(segs)
        first = segs[0]
        cur, rest = [], []
        if first == 'crate':
            rest = segs[1:]
            if any(x in ('crate', 'super') for x in rest):
                add_unresolved(req, original, [], original, 'Unsupported use-path keyword placement.',
                               glob=glob, alias=alias)
                continue
        elif first in ('self', 'super'):
            cur = list(me)
            rest = segs[:]
            beyond = False
            while rest and rest[0] == 'super':
                if not cur:
                    beyond = True
                    break
                cur = cur[:-1]
                rest = rest[1:]
            if beyond:
                add_unresolved(req, original, [], original,
                               'Rust super:: path goes above the recorded crate root.', glob=glob, alias=alias)
                continue
            if rest and rest[0] == 'self':
                rest = rest[1:]
            if any(x in ('crate', 'super') for x in rest):
                add_unresolved(req, original, [], original, 'Unsupported use-path keyword placement.',
                               glob=glob, alias=alias)
                continue
        else:
            stdlib = first in RUST_STDLIB
            add_unresolved(req, original, [], original,
                           'Bare/external Rust crate path is not resolved (no Cargo registry, extern-crate or '
                           'build-script resolution; only crate::, self:: and super:: paths are linked).',
                           stdlib=stdlib, glob=glob, alias=alias)
            continue
        full_segs = list(cur) + list(rest)
        if full_segs and full_segs[-1] == 'self':
            full_segs = full_segs[:-1]
        if glob:
            hit = lookup(candidates(full_segs))
            if hit:
                add_edge(req, original, ['*'], hit, '::'.join(full_segs), glob=True, alias=alias)
            else:
                add_unresolved(req, original, ['*'], original,
                               'Rust glob use has no recorded module file matching its exact bounded candidates.',
                               glob=True, alias=alias)
            continue
        hit, hit_len = None, 0
        if not full_segs:
            hit = lookup(candidates([]))
            hit_len = 0
        else:
            for k in range(len(full_segs), 0, -1):
                hit = lookup(candidates(full_segs[:k]))
                if hit:
                    hit_len = k
                    break
        if hit:
            add_edge(req, original, full_segs[hit_len:], hit, '::'.join(full_segs[:hit_len]),
                     glob=False, alias=alias)
        else:
            add_unresolved(req, original, full_segs, original,
                           'No recorded .rs module file matches this bounded Rust use-path candidate '
                           '(module files are tried from the longest prefix down as an attribute hint).',
                           glob=False, alias=alias)
    return edges, unresolved, cut


# ---------------------------------------------------------------- C/C++ (bounded lexical scanner)

C_STDLIB_HEADERS = frozenset((
    'assert.h', 'complex.h', 'ctype.h', 'errno.h', 'fenv.h', 'float.h', 'inttypes.h', 'iso646.h',
    'limits.h', 'locale.h', 'math.h', 'setjmp.h', 'signal.h', 'stdalign.h', 'stdarg.h',
    'stdatomic.h', 'stdbool.h', 'stddef.h', 'stdint.h', 'stdio.h', 'stdlib.h', 'stdnoreturn.h',
    'string.h', 'tgmath.h', 'threads.h', 'time.h', 'uchar.h', 'wchar.h', 'wctype.h',
    'algorithm', 'any', 'array', 'atomic', 'barrier', 'bit', 'bitset', 'cassert', 'cctype',
    'cerrno', 'cfenv', 'cfloat', 'charconv', 'chrono', 'cinttypes', 'ciso646', 'climits',
    'clocale', 'cmath', 'codecvt', 'compare', 'complex', 'concepts', 'condition_variable',
    'coroutine', 'csetjmp', 'csignal', 'cstdarg', 'cstddef', 'cstdint', 'cstdio', 'cstdlib',
    'cstring', 'ctime', 'cuchar', 'cwchar', 'cwctype', 'deque', 'exception', 'execution',
    'filesystem', 'format', 'forward_list', 'fstream', 'functional', 'future', 'initializer_list',
    'iomanip', 'ios', 'iosfwd', 'iostream', 'istream', 'iterator', 'latch', 'limits', 'list',
    'locale', 'map', 'memory', 'memory_resource', 'mutex', 'new', 'numbers', 'numeric',
    'optional', 'ostream', 'queue', 'random', 'ranges', 'ratio', 'regex', 'scoped_allocator',
    'semaphore', 'set', 'shared_mutex', 'source_location', 'span', 'sstream', 'stack',
    'stdexcept', 'stop_token', 'streambuf', 'string', 'string_view', 'strstream', 'syncstream',
    'system_error', 'thread', 'tuple', 'type_traits', 'typeindex', 'typeinfo', 'unordered_map',
    'unordered_set', 'utility', 'valarray', 'variant', 'vector', 'version', 'bits/stdc++.h'))


def _c_stdlib(header):
    name = _clean(header).rsplit('/', 1)[-1].lower()
    return name in C_STDLIB_HEADERS


def _parse_c(text, path):
    """Bounded C/C++ preprocessor include scanner. Never runs the preprocessor or compiler."""
    n = len(text)
    line_starts = [0]
    for idx, ch in enumerate(text):
        if ch == '\n':
            line_starts.append(idx + 1)

    def at(off):
        line = bisect_right(line_starts, off)
        return line, off - line_starts[line - 1]

    requests, dynamic, errors = [], [], []
    cut = False
    conditional = 0
    at_line_start = True
    i = 0
    while i < n:
        c = text[i]
        if c == '\n':
            at_line_start = True
            i += 1
            continue
        if c in ' \t\r\f\v':
            i += 1
            continue
        if c == '\\':
            # Normal code line splice: continue the logical line without starting a directive.
            if i + 1 < n and text[i + 1] == '\n':
                i += 2
                continue
            if i + 2 < n and text[i + 1] == '\r' and text[i + 2] == '\n':
                i += 3
                continue
        if text.startswith('//', i):
            end = text.find('\n', i + 2)
            i = n if end < 0 else end
            continue
        if text.startswith('/*', i):
            start, end = i, text.find('*/', i + 2)
            if end < 0:
                line, col = at(start)
                errors.append(dict(error='UnterminatedComment', line=line, col=col))
                break
            if '\n' in text[start:end]:
                at_line_start = True
            i = end + 2
            continue
        if c == '#' and at_line_start:
            start, j, buf, joins = i, i + 1, [], 0
            too_long = False
            while j < n:
                ch = text[j]
                if ch == '\\':
                    k = j + 1
                    if k < n and text[k] == '\r' and k + 1 < n and text[k + 1] == '\n':
                        k += 2
                    elif k < n and text[k] == '\n':
                        k += 1
                    else:
                        buf.append(ch)
                        j += 1
                        continue
                    joins += 1
                    if joins > 16:
                        line, col = at(start)
                        errors.append(dict(error='PreprocessorLineTooLong', line=line, col=col))
                        too_long = True
                        break
                    j = k
                    continue
                if ch == '\n' or (ch == '\r' and j + 1 < n and text[j + 1] == '\n'):
                    break
                buf.append(ch)
                j += 1
            if too_long:
                break
            raw = ''.join(buf)
            raw = re.sub(r'/\*.*?\*/', ' ', raw)
            raw = re.sub(r'//.*$', ' ', raw)
            directive = raw.strip()
            line, col = at(start)
            if directive:
                if re.match(r'if(?:def|ndef)?(?:\s|\()', directive) or directive in ('if', 'ifdef', 'ifndef'):
                    conditional += 1
                elif re.match(r'endif\b', directive):
                    conditional = max(0, conditional - 1)
                inc = re.match(r'include\b(.*)$', directive)
                if inc:
                    rest = inc.group(1).strip()
                    if rest.startswith('"'):
                        endq = rest.find('"', 1)
                        if endq > 0:
                            if len(requests) >= MAX_IMPORTS:
                                cut = True
                            else:
                                requests.append(dict(kind='include', header=rest[1:endq],
                                                     quoted=True, angle=False, lineno=line, col=col,
                                                     conditional=conditional > 0))
                        else:
                            errors.append(dict(error='UnterminatedInclude', line=line, col=col))
                            break
                    elif rest.startswith('<'):
                        enda = rest.find('>', 1)
                        if enda > 0:
                            if len(requests) >= MAX_IMPORTS:
                                cut = True
                            else:
                                requests.append(dict(kind='include', header=rest[1:enda],
                                                     quoted=False, angle=True, lineno=line, col=col,
                                                     conditional=conditional > 0))
                        else:
                            errors.append(dict(error='UnterminatedInclude', line=line, col=col))
                            break
                    else:
                        if len(dynamic) >= MAX_DYNAMIC:
                            cut = True
                        else:
                            dynamic.append(dict(marker='include', literal=None, literal_truncated=False,
                                                target_known=False, lineno=line, col=col,
                                                conditional=conditional > 0,
                                                why='Computed or macro #include is reported as a marker only; '
                                                    'never resolved to recorded files.'))
            i = j
            at_line_start = True
            continue
        raw = re.match(r'(?:u8|u|U|L)?R"([^ ()\\\t\r\n]{0,16})\(', text[i:i + 96])
        if raw:
            start = i
            delim = raw.group(1)
            j = i + len(raw.group(0))
            end = text.find(')' + delim + '"', j)
            if end < 0:
                line, col = at(start)
                errors.append(dict(error='UnterminatedRawString', line=line, col=col))
                break
            i = end + len(delim) + 2
            at_line_start = False
            continue
        if c == '"':
            start, j, closed = i, i + 1, False
            while j < n:
                ch = text[j]
                if ch == '\\':
                    if j + 1 < n and text[j + 1] == '\n':
                        j += 2
                        continue
                    if j + 2 < n and text[j + 1] == '\r' and text[j + 2] == '\n':
                        j += 3
                        continue
                    j += 2
                    continue
                if ch == '"':
                    closed, j = True, j + 1
                    break
                if ch == '\n':
                    break
                j += 1
            if not closed:
                line, col = at(start)
                errors.append(dict(error='UnterminatedString', line=line, col=col))
                break
            i = j
            at_line_start = False
            continue
        if c == "'":
            start, j, closed = i, i + 1, False
            while j < n:
                ch = text[j]
                if ch == '\\':
                    j += 2
                    continue
                if ch == "'":
                    closed, j = True, j + 1
                    break
                if ch == '\n':
                    break
                j += 1
            if not closed:
                line, col = at(start)
                errors.append(dict(error='UnterminatedChar', line=line, col=col))
                break
            i = j
            at_line_start = False
            continue
        at_line_start = False
        i += 1
    if errors:
        first = errors[0]
        return dict(parsed=False, error=first['error'], line=first['line'], offset=first.get('col'),
                    imports=[], dynamic=[], truncated=cut)
    if line_starts and n and (bisect_right(line_starts, n - 1)) > MAX_LINES:
        cut = True
    return dict(parsed=True, error=None, line=None, offset=None, imports=requests, dynamic=dynamic,
                truncated=cut)


def _resolve_c(task, path, requests, recorded):
    """Resolve literal quoted #include paths against recorded task paths in bounded roots."""
    edges, unresolved, cut = [], [], False
    clean = _clean(path)
    ext = _ext(path)
    importer_dir = posixpath.dirname(clean)
    dirs = set()
    for hit in recorded.values():
        bits = _parts(hit['path'])[:-1]
        for k, bit in enumerate(bits):
            if bit.lower() in ('include', 'includes', 'inc'):
                dirs.add('/'.join(bits[:k + 1]))
    include_roots = sorted(dirs, key=lambda d: (d.count('/'), len(d), d))[:8]

    def full():
        return len(edges) + len(unresolved) >= MAX_IMPORTS

    def add_edge(req, header, hit, norm):
        nonlocal cut
        if full():
            cut = True
            return
        edges.append(dict(kind='include', task=task, path=clean, language='c', format=ext,
                          module=header, names=[], level=0, lineno=req.get('lineno'),
                          col=req.get('col'), target=hit['path'], target_task=hit['task'],
                          target_module=hit['path'], relation='static include', header=header,
                          quoted=True, angle=False, conditional=bool(req.get('conditional'))))

    def add_unresolved(req, header, base, why, stdlib=False, angle=False):
        nonlocal cut
        if full():
            cut = True
            return
        unresolved.append(dict(kind='include', task=task, path=clean, language='c', format=ext,
                               module=header, names=[], level=0, lineno=req.get('lineno'),
                               col=req.get('col'), base_module=base, stdlib=bool(stdlib), why=why,
                               header=header, quoted=not angle, angle=bool(angle),
                               conditional=bool(req.get('conditional'))))

    for req in requests:
        header = req.get('header') or ''
        if req.get('angle'):
            add_unresolved(req, header, header,
                           'Angle-bracket include is unresolved: no system header lookup or compiler '
                           'include-path resolution is performed by this bounded adapter.',
                           stdlib=_c_stdlib(header), angle=True)
            continue
        if not header:
            add_unresolved(req, header, header, 'Empty quoted include.')
            continue
        if (header.startswith(('/', '\\')) or re.match(r'^[A-Za-z]:', header)):
            add_unresolved(req, header, header, 'Absolute include path is outside the recorded repository.')
            continue
        ordered = [posixpath.join(importer_dir, header) if importer_dir else header,
                   header, *[posixpath.join(r, header) for r in include_roots]]
        seen, hit, norm_hit = set(), None, None
        for raw_cand in ordered:
            norm = posixpath.normpath(raw_cand.replace('\\', '/'))
            if norm in ('', '.', '..') or norm.startswith('../') or norm.startswith('/'):
                continue
            if norm in seen:
                continue
            seen.add(norm)
            cand = recorded.get(_norm(norm))
            if cand and cand['ext'] in C_EXTENSIONS:
                hit, norm_hit = cand, norm
                break
        if hit:
            add_edge(req, header, hit, norm_hit)
        else:
            add_unresolved(req, header, header,
                           'No recorded C/C++ task path matches this quoted include in the importer '
                           'directory, repository root or recorded include roots.',
                           stdlib=_c_stdlib(header))
    return edges, unresolved, cut


# ================================================================ shared family driver and public APIs

_FAMILY = {
    'javascript': dict(
        exts=JAVASCRIPT_EXTENSIONS, parse=_parse_javascript, resolve=_resolve_javascript,
        target_only=('json',),
        kind='javascript_imports', links_kind='javascript_links', label='JavaScript/TypeScript',
        parser='bounded lexical scanner (no JS/TS engine, bundler, package or dependency resolution)',
        note='Static JavaScript/TypeScript import/export declarations and literal CommonJS requires '
             'from recorded staged source via a bounded lexical scanner; source is never executed. '
             'Relative/root-relative specifiers are resolved only against recorded task paths and '
             'bounded candidate extensions; bare/package specifiers stay unresolved. Edges are '
             'source-reference hints, not execution dependencies, runtime coverage or authority.'),
    'rust': dict(
        exts=RUST_EXTENSIONS, parse=_parse_rust, resolve=_resolve_rust,
        kind='rust_imports', links_kind='rust_links', label='Rust',
        parser='bounded lexical scanner (no rustc, Cargo, registry or build-script resolution)',
        note='Static Rust literal mod/use declarations from recorded staged source via a bounded '
             'lexical scanner; source is never compiled. Only crate::/self::/super:: paths are '
             'resolved to recorded repo-relative module candidates (.rs or /mod.rs); bare/external '
             'crates stay unresolved. Macros, attributes, inline modules, comments and strings are '
             'not resolved. Edges are source-reference hints, not execution dependencies.'),
    'c': dict(
        exts=C_EXTENSIONS, parse=_parse_c, resolve=_resolve_c,
        kind='c_imports', links_kind='c_links', label='C/C++',
        parser='bounded lexical scanner (no compiler, preprocessor execution or system header lookup)',
        note='Static literal quoted C/C++ #include lines from recorded staged source via a bounded '
             'lexical scanner; source is never compiled. Quoted includes resolve only against '
             'recorded task paths in the importer directory, repository root or recorded include-named '
             'roots; angle includes stay unresolved. Conditional includes are labelled. Edges are '
             'source-reference hints, not execution dependencies.'),
}


def _run_family(store, s, lang):
    cfg = _FAMILY[lang]
    if s is None and isinstance(store, dict):
        store, s = None, store
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    tasks = s.get('tasks') if isinstance(s.get('tasks'), dict) else {}
    entries = []
    for tid in sorted(tasks):
        t = tasks.get(tid)
        if not isinstance(t, dict):
            continue
        path = _clean(t.get('path') or '')
        ext = _ext(path)
        if ext in cfg['exts']:
            entries.append(dict(task=tid, path=path, raw_path=t.get('path'), ext=ext,
                                stage=t.get('stage')))
    # Rust module identifiers and file stems are case-sensitive; JS/TS and C/C++ keep
    # casefolded recorded-path matching.
    recorded = _recorded_paths(tasks, casefold=(lang != 'rust'))
    inspected = store is not None
    aliases = _typescript_aliases(store, tasks) if lang == 'javascript' and inspected else None
    result = dict(kind=cfg['kind'], language=lang, inspected=inspected, parser=cfg['parser'],
                  formats=['.' + e for e in cfg['exts']], max_bytes=MAX_BYTES,
                  imports=[], imported_by=[], unresolved=[], dynamic=[], errors=[],
                  missing_source=[], truncated=[], unsupported=[], files={},
                  note=cfg['note'] if inspected else
                  'Object store not supplied: staged ' + cfg['label'] + ' source was not scanned. ' + cfg['note'])
    files = {}
    for entry in entries:
        tid, rawpath, path = entry['task'], entry['raw_path'], entry['path']
        info = dict(task=tid, path=rawpath, format=entry['ext'], language=lang,
                    inspected=inspected, parsed=False, error=None, line=None, bytes=None,
                    truncated=False, missing_source=False, imports=[], unresolved=[], dynamic=[])
        files[tid] = info
        if not inspected:
            continue
        stage = entry.get('stage')
        if not stage:
            info['missing_source'] = True
            result['missing_source'].append(dict(task=tid, path=rawpath,
                                                 why='No recorded staged ' + cfg['label'] + ' source for this task.'))
            continue
        try:
            raw = store.get(stage)
        except Exception as exc:
            info['error'] = 'Source unavailable'
            result['errors'].append(dict(task=tid, path=rawpath, error='Source unavailable', line=None,
                                         why='Recorded staged ' + cfg['label'] + ' source could not be read '
                                             'from the object store (' + type(exc).__name__ + '); no imports '
                                             'are claimed.'))
            continue
        if isinstance(raw, str):
            raw = raw.encode('utf8', 'surrogatepass')
        if not isinstance(raw, (bytes, bytearray)):
            info['error'] = 'Source unavailable'
            result['errors'].append(dict(task=tid, path=rawpath, error='Source unavailable', line=None,
                                         why='Recorded staged ' + cfg['label'] + ' source is not bytes.'))
            continue
        raw = bytes(raw)
        info['bytes'] = len(raw)
        if len(raw) > MAX_BYTES:
            info['truncated'] = True
            result['truncated'].append(dict(task=tid, path=rawpath, bytes=len(raw), limit=MAX_BYTES,
                                            why='Staged ' + cfg['label'] + ' source exceeds the static scan '
                                                'bound; not parsed.'))
            continue
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError as exc:
            info['error'] = 'UnicodeDecodeError'
            result['errors'].append(dict(task=tid, path=rawpath, error='UnicodeDecodeError', line=None,
                                         why='Staged ' + cfg['label'] + ' source is not valid UTF-8; not parsed '
                                             '(offset ' + str(getattr(exc, 'start', '?')) + ').'))
            continue
        parsed = cfg['parse'](text, path)
        info.update(parsed=parsed['parsed'], error=parsed['error'], line=parsed['line'])
        if parsed['truncated']:
            info['truncated'] = True
            result['truncated'].append(dict(task=tid, path=rawpath,
                                            why='Import, dynamic-call, token, line or preprocessor continuation '
                                                'count exceeds the static scan bound; extra entries are not listed.'))
        if not parsed['parsed']:
            result['errors'].append(dict(task=tid, path=rawpath, error=parsed['error'] or 'ScanError',
                                         line=parsed['line'], offset=parsed.get('offset'),
                                         why='Static ' + cfg['label'] + ' scan failed; no imports are claimed '
                                             'for this source.'))
            continue
        if lang == 'javascript':
            edges, unresolved, cut = cfg['resolve'](tid, rawpath, parsed['imports'], recorded, aliases)
        else:
            edges, unresolved, cut = cfg['resolve'](tid, rawpath, parsed['imports'], recorded)
        if cut and not parsed['truncated']:
            info['truncated'] = True
            result['truncated'].append(dict(task=tid, path=rawpath,
                                            why='Resolved/unresolved reference count exceeds the static scan '
                                                'bound; extra entries are not listed.'))
        dyn = [dict(d, task=tid, path=_clean(rawpath or '')) for d in parsed['dynamic']]
        info['imports'], info['unresolved'], info['dynamic'] = edges, unresolved, dyn
        result['imports'].extend(edges)
        result['unresolved'].extend(unresolved)
        result['dynamic'].extend(dyn)
    result['files'] = files
    result['imports'] = sorted(result['imports'],
                               key=lambda e: (e['task'], e.get('lineno') or 0, e['module'], e['target']))
    result['imported_by'] = sorted((dict(e) for e in result['imports']),
                                   key=lambda e: (e['target'], e['task'], e.get('lineno') or 0, e['module']))
    result['unresolved'] = sorted(result['unresolved'],
                                  key=lambda e: (e['task'], e.get('lineno') or 0, e['module']))
    result['dynamic'] = sorted(result['dynamic'],
                               key=lambda e: (e['task'], e.get('lineno') or 0, e.get('marker') or ''))
    result['errors'] = sorted(result['errors'], key=lambda e: (e['task'], e.get('line') or 0))
    result['missing_source'] = sorted(result['missing_source'], key=lambda e: e['task'])
    result['truncated'] = sorted(result['truncated'], key=lambda e: e['task'])
    return result


def _family_links(store, s, path, lang, scan=None):
    cfg = _FAMILY[lang]
    require(isinstance(path, str) and 0 < len(path) <= 400, 'Supply a project path')
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    clean = _clean(path)
    want, ext = _norm(clean), _ext(clean)
    targets = tuple(cfg.get('target_only', ()))
    supported = ext in cfg['exts'] or (lang == 'javascript' and ext in targets)
    shown = '.' + ext if ext else 'no extension'
    base = dict(kind=cfg['links_kind'], link_kind='source_links', path=path, language=lang,
                format=ext or 'no extension', supported=supported,
                formats=['.' + e for e in cfg['exts'] + (targets if lang == 'javascript' else ())],
                inspected=False, parsed=False, owners=[], imports=[], imported_by=[],
                unresolved=[], dynamic=[], errors=[], missing_source=[], truncated=[], files=[],
                note=cfg['note'])
    if not supported:
        base['note'] = (cfg['label'] + ' static source analysis supports '
                        + ', '.join('.' + e for e in cfg['exts']) + ' staged source only; ' + shown
                        + ' is unsupported by this bounded adapter. ' + cfg['note'])
        return base
    if store is None:
        base['note'] = ('Object store not supplied: staged ' + cfg['label'] + ' source was not scanned. '
                        + cfg['note'])
        return base
    scan = scan if isinstance(scan, dict) else _run_family(store, s, lang)
    tasks = s.get('tasks') if isinstance(s.get('tasks'), dict) else {}
    owner_exts = cfg['exts'] + ((targets if lang == 'javascript' else ()))
    owners = sorted(tid for tid, t in tasks.items()
                    if isinstance(t, dict) and _ext(_clean(t.get('path') or '')) in owner_exts
                    and _norm(_clean(t.get('path') or '')) == want)
    owner_set = set(owners)
    base['owners'] = owners
    base['inspected'] = bool(scan.get('inspected'))
    files = scan.get('files') if isinstance(scan.get('files'), dict) else {}
    base['files'] = [files[tid] for tid in owners if tid in files]
    base['parsed'] = bool(base['files']) and all(f.get('parsed') for f in base['files'])
    base['imports'] = [e for e in scan.get('imports', []) if e.get('task') in owner_set]
    base['imported_by'] = [dict(e) for e in scan.get('imported_by', [])
                           if e.get('target') and _norm(e.get('target')) == want]
    for key in ('unresolved', 'dynamic', 'errors', 'missing_source', 'truncated'):
        base[key] = [x for x in scan.get(key, []) if x.get('task') in owner_set]
    if lang == 'javascript' and ext in targets:
        base['note'] = ('Recorded .json paths are resolution targets for JavaScript/TypeScript imports; '
                        'incoming static hints are listed, JSON itself is not parsed. ' + cfg['note'])
    return base


def javascript_imports(store=None, s=None):
    """Bounded static JS/TS import/export/require links for one recorded snapshot (read only)."""
    return _run_family(store, s, 'javascript')


def javascript_links(store, s, path, scan=None):
    """Per-path JS/TS static import facts for file detail/removal (scan may be precomputed)."""
    return _family_links(store, s, path, 'javascript', scan)


def rust_imports(store=None, s=None):
    """Bounded static Rust mod/use links for one recorded snapshot (read only; never compiled)."""
    return _run_family(store, s, 'rust')


def rust_links(store, s, path, scan=None):
    """Per-path Rust static module facts for file detail/removal."""
    return _family_links(store, s, path, 'rust', scan)


def c_imports(store=None, s=None):
    """Bounded static C/C++ quoted #include links for one recorded snapshot (read only)."""
    return _run_family(store, s, 'c')


def c_links(store, s, path, scan=None):
    """Per-path C/C++ static include facts for file detail/removal."""
    return _family_links(store, s, path, 'c', scan)


def _uniform(row, lang):
    out = dict(row)
    out['language'] = out.get('language') or lang
    out['format'] = out.get('format') or _ext(out.get('path') or '')
    out.setdefault('alias', None)
    out.setdefault('glob', False)
    out.setdefault('conditional', False)
    return out


def source_imports(store=None, s=None):
    """Aggregate bounded outgoing static source edges across every supported adapter.

    Call ``source_imports(store, s)`` or state-only ``source_imports(s)`` / ``(None, s)``.
    Returns one uniform ``imports``/``imported_by`` edge list (Python, JS/TS, Rust, C/C++) plus
    unresolved, dynamic, error, missing-source, truncated and unsupported lists and per-language
    counts. Every edge carries task, path, language, format, kind, module, names, level, lineno,
    col, target, target_task, target_module, relation, alias, glob and conditional. Edges are
    static source-reference hints only and never execution dependencies or authority. Existing
    python_imports()/python_links() and the per-language functions are unchanged."""
    if s is None and isinstance(store, dict):
        store, s = None, store
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    order = {name: idx for idx, name in enumerate(('python', 'javascript', 'rust', 'c'))}
    scans = [('python', python_imports(store, s)),
             ('javascript', javascript_imports(store, s)),
             ('rust', rust_imports(store, s)),
             ('c', c_imports(store, s))]
    result = dict(kind='source_imports', inspected=bool(store is not None),
                  languages=list(order), formats=['.' + e for e in ALL_EXTENSIONS],
                  parser='bounded static scanners: Python ast.parse, JS/TS + Rust + C/C++ lexical '
                         'scanners; no source is imported, executed, compiled or dependency-resolved',
                  max_bytes=MAX_BYTES, imports=[], imported_by=[], unresolved=[], dynamic=[],
                  errors=[], missing_source=[], truncated=[], unsupported=[], by_language={},
                  counts={}, note='Aggregate static source-reference hints only; never execution '
                                 'dependencies, runtime coverage or authority. See the per-language '
                                 'APIs for parser/field details and bounded unresolved/dynamic lists.')
    for name, scan in scans:
        for key in ('imports', 'imported_by', 'unresolved', 'dynamic', 'errors', 'missing_source',
                    'truncated', 'unsupported'):
            result[key].extend(_uniform(e, name) for e in scan.get(key, []))
        result['by_language'][name] = dict(
            inspected=bool(scan.get('inspected')), files=len(scan.get('files', {})),
            imports=len(scan.get('imports', [])), imported_by=len(scan.get('imported_by', [])),
            unresolved=len(scan.get('unresolved', [])), dynamic=len(scan.get('dynamic', [])),
            errors=len(scan.get('errors', [])), missing_source=len(scan.get('missing_source', [])),
            truncated=len(scan.get('truncated', [])), unsupported=len(scan.get('unsupported', [])))
    result['imports'] = sorted(result['imports'], key=lambda e: (
        order[e['language']], e['task'], e.get('lineno') or 0, e.get('module') or '', e.get('target') or ''))
    result['imported_by'] = sorted((dict(e) for e in result['imports']), key=lambda e: (
        order[e['language']], e.get('target') or '', e['task'], e.get('lineno') or 0, e.get('module') or ''))
    result['unresolved'] = sorted(result['unresolved'], key=lambda e: (
        order[e['language']], e['task'], e.get('lineno') or 0, e.get('module') or ''))
    result['dynamic'] = sorted(result['dynamic'], key=lambda e: (
        order[e['language']], e['task'], e.get('lineno') or 0, e.get('marker') or ''))
    result['errors'] = sorted(result['errors'], key=lambda e: (
        order[e['language']], e['task'], e.get('line') or 0))
    for key in ('missing_source', 'truncated', 'unsupported'):
        result[key] = sorted(result[key], key=lambda e: (order[e['language']], e['task']))
    keys = ('imports', 'imported_by', 'unresolved', 'dynamic', 'errors', 'missing_source',
            'truncated', 'unsupported')
    result['counts'] = {key: len(result[key]) for key in keys}
    return result


def all_imports(store=None, s=None):
    """Alias for source_imports(): aggregate bounded static source edges for all adapters."""
    return source_imports(store, s)
