"""On-demand, bounded symbol lookup for Python, TypeScript and C# (read only).

Pure bounded static index for definitions and *unambiguous* references for one selected file or
feature/symbol name. It reads recorded staged bytes from the content store only: Python is parsed
with stdlib ``ast``; TypeScript/C# use the bounded lexical tokenizers shared with
``source_extended.py``. Source is NEVER executed, imported, compiled, evaluated, type-checked or
sent to a language server, package manager or network. No full call graph, type inference, module
resolution or cross-file binding is attempted: references are claimed only when the symbol has
exactly one definition in the scanned language scope and the occurrence is an unshadowed plain
identifier use. Everything else is reported under ``unresolved`` (ambiguous references/member
accesses) or conservatively suppressed when locally shadowed. Advisory hints only, never authority.

Public API::

    languages() -> ['python', 'typescript', 'csharp']
    lookup(store=None, s=None, symbol=None, *, path=None, language=None, limit=32)
    outline(store=None, s=None, path=None, *, limit=64)
    file_symbols = outline
    supports(path) -> bool
    language_of(path) -> 'python' | 'typescript' | 'csharp' | None

``lookup``: scans recorded staged source of the selected language(s) (or all three when neither
``path`` nor ``language`` is given). ``path`` selects a recorded file (its language is inferred);
its definitions are flagged ``selected=True`` and it contributes the only file in scope when
``language`` is omitted. ``limit`` bounds each returned definitions/references/unresolved list
(1-64); totals are reported separately through ``definitions_count``/``references_count``/
``unresolved_count``/``truncated``. Result keys: ``kind='symbol_lookup'``, ``symbol``, ``path``,
``language``, ``languages``, ``inspected``, ``found``, ``ambiguous``, ``definitions``,
``references``, ``unresolved``, ``counts``, ``errors``, ``missing_source``, ``truncated``,
``limit``, ``note``. Definitions are dicts with ``language``, ``name``, ``kind``, ``path``,
``task``, ``line``, ``col``, ``container``, ``qualified`` and (for lookup with ``path``)
``selected``. References add ``kind`` ('call'/'name') and the same location fields. Unresolved
rows use ``kind`` ('ambiguous-reference'/'ambiguous-member'/'ambiguous-call') and ``why``.

``outline``: definitions in one recorded file (``kind='symbol_outline'``, ``path``,
``language``, ``supported``, ``inspected``, ``recorded``, ``definitions``, ``counts``,
``errors``, ``truncated``, ``note``). Unsupported extensions return ``supported=False``.

Definitions by language (first bounded slices):
  * Python: functions, async functions, methods (inside classes), classes and module/class-level
    simple assignments (constant/variable); imports are not definitions. Python-like unsupported
    extensions (.pyw/.pyi/.pyx/.pxd) are not parsed. Parse errors report only ``SyntaxError`` and
    line/offset, never source text.
  * TypeScript (.ts/.tsx only): function declarations, classes, interfaces, type aliases, enums,
    namespaces, class/interface methods and properties, top-level/namespace ``const``/``let``/
    ``var`` (classified function when initializer is an arrow/function, else variable). Local
    variable declarations inside function bodies are tracked as shadowing, not definitions.
    Deferred: .js/.jsx/.mjs/.cjs, JSX runtime semantics, decorators/overload signatures, ambient
    declaration merging, getters/setters as properties, destructured declarations, mapped/conditional
    types and full scope/closure analysis.
  * C# (.cs only): namespaces, classes, interfaces, structs, enums, records, delegates, methods
    (including async/generic/extension-style signatures by name) and top-level members in classes;
    constructors are excluded from definitions so a class name stays unambiguous. Deferred:
    fields/properties/events/indexers, local functions, top-level statements, generic arity and
    overload/type resolution, partial classes/methods, preprocessor symbols, attributes semantics
    and Razor/generated code.

References are lexical/AST identifier candidates only, never a claim about runtime dispatch:
  * Python: ``ast.Name`` loads (call when callee) not shadowed by a binding in an enclosing
    function/lambda/comprehension; ``ast.Attribute`` member accesses matching the name are
    ``unresolved`` (receiver type unknown). Assignments/imports/decorators are handled as bindings.
  * TypeScript/C#: identifier tokens not declaration names, not property/object keys, not member
    accesses (``.x``/``?.x`` are ``unresolved``), and not suppressed by same-name parameters or
    local declarations in an enclosing function/method body. Member/call dispatch, overloads and
    imported aliases are not bound. More than one definition makes every candidate occurrence
    ambiguous (``unresolved``) instead of claiming a unique binding.
"""
import ast

from . import source_extended as ext
from .workspace import require

MAX_BYTES = ext.MAX_BYTES
MAX_FILES = 64
MAX_LIMIT = 64
MAX_DEFS = 128
MAX_ERRORS = 24
MAX_TOKENS = ext.MAX_TOKENS
EXTENSIONS = {'python': ('py',), 'typescript': ('ts', 'tsx'), 'csharp': ('cs',)}
LANGUAGES = ('python', 'typescript', 'csharp')
NOTE = ('Bounded static symbol hints from recorded staged source only (Python ast; TypeScript/C# '
        'bounded lexical tokens). No execution, import, compilation, type inference, language server '
        'or full call graph. Definitions and unambiguous references are advisory; ambiguous or '
        'member/attribute uses are labelled unresolved and never claimed as bound calls.')
BLOCKED = ('pyw', 'pyi', 'pyx', 'pxd')


def languages():
    return list(LANGUAGES)


def _ext(path):
    name = str(path or '').replace('\\', '/').rsplit('/', 1)[-1]
    return name.rsplit('.', 1)[-1].lower() if '.' in name else ''


def language_of(path):
    if not isinstance(path, str):
        return None
    for lang in LANGUAGES:
        if _ext(path) in EXTENSIONS[lang]:
            return lang
    return None


def supports(path):
    return language_of(path) is not None


def _clean(path):
    return str(path).replace('\\', '/')


def _norm(path):
    return _clean(path).casefold()


def _limit(value):
    require(type(value) is int and 1 <= value <= MAX_LIMIT, 'limit must be an integer from 1 to ' + str(MAX_LIMIT))
    return value


# ---------------------------------------------------------------- staged source loading

def _load(store, s, langs, only_path=None):
    """Read bounded recorded staged source for selected languages. Returns (files, errors, missing, truncated, skipped)."""
    tasks = s.get('tasks') if isinstance(s.get('tasks'), dict) else {}
    want = _norm(only_path) if only_path else None
    entries = []
    for tid in sorted(tasks):
        t = tasks[tid]
        if not isinstance(t, dict):
            continue
        path = _clean(t.get('path') or '')
        ext_ = _ext(path)
        lang = next((l for l in langs if ext_ in EXTENSIONS[l]), None)
        if lang is None:
            continue
        if want is not None and _norm(path) != want:
            continue
        entries.append(dict(task=tid, path=path, raw_path=t.get('path'), ext=ext_, language=lang, stage=t.get('stage')))
    entries.sort(key=lambda e: (e['path'], e['task']))
    files, errors, missing, truncated = [], [], [], []
    skipped = 0
    for idx, entry in enumerate(entries):
        tid, rawpath = entry['task'], entry['raw_path']
        if idx >= MAX_FILES:
            skipped += 1
            truncated.append(dict(task=tid, path=rawpath, why='Symbol scan file bound reached (' + str(MAX_FILES) + ' files); extra recorded files were not inspected.'))
            continue
        if store is None:
            continue
        if not entry.get('stage'):
            missing.append(dict(task=tid, path=rawpath, why='No recorded staged source for this file.'))
            continue
        try:
            raw = store.get(entry['stage'])
        except Exception as exc:
            errors.append(dict(task=tid, path=rawpath, error='Source unavailable', line=None, offset=None,
                               why='Recorded staged source could not be read from the object store (' + type(exc).__name__ + '); no symbols are claimed for this file.'))
            continue
        if isinstance(raw, str):
            raw = raw.encode('utf8', 'surrogatepass')
        if not isinstance(raw, (bytes, bytearray)):
            errors.append(dict(task=tid, path=rawpath, error='Source unavailable', line=None, offset=None,
                               why='Recorded staged source is not bytes; no symbols are claimed.'))
            continue
        raw = bytes(raw)
        if len(raw) > MAX_BYTES:
            truncated.append(dict(task=tid, path=rawpath, bytes=len(raw), limit=MAX_BYTES,
                                  why='Staged source exceeds the symbol-index byte bound; not parsed.'))
            continue
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError as exc:
            errors.append(dict(task=tid, path=rawpath, error='UnicodeDecodeError', line=None, offset=getattr(exc, 'start', None),
                               why='Staged source is not valid UTF-8; not parsed for symbols.'))
            continue
        files.append(dict(entry, text=text, bytes=len(raw)))
    return files, errors, missing, truncated, skipped


# ---------------------------------------------------------------- Python: AST definitions and references

def _py_defs(tree, task, path):
    out = []

    def add(name, kind, node, container):
        qual = (container + '.' + name) if container else name
        out.append(dict(language='python', name=name, kind=kind, path=path, task=task,
                        line=getattr(node, 'lineno', None), col=(getattr(node, 'col_offset', 0) or 0) + 1,
                        container=container or None, qualified=qual))

    class V(ast.NodeVisitor):
        def __init__(self):
            self.owners = []          # class names for containers
            self.func_depth = 0

        def visit_ClassDef(self, node):
            container = '.'.join(self.owners)
            add(node.name, 'class', node, container)
            self.owners.append(node.name)
            self.generic_visit(node)
            self.owners.pop()

        def _func(self, node, kind):
            container = '.'.join(self.owners)
            add(node.name, 'method' if self.owners else kind, node, container)
            self.func_depth += 1
            self.generic_visit(node)
            self.func_depth -= 1

        def visit_FunctionDef(self, node):
            self._func(node, 'function')

        def visit_AsyncFunctionDef(self, node):
            self._func(node, 'async function')

        def _assign(self, node):
            if self.func_depth == 0:
                targets = []
                if isinstance(node, ast.Assign):
                    targets = [t for t in node.targets if isinstance(t, ast.Name)]
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    targets = [node.target]
                container = '.'.join(self.owners)
                for t in targets:
                    kind = 'constant' if t.id.isupper() else 'variable'
                    add(t.id, kind, t, container)
            self.generic_visit(node)

        visit_Assign = _assign
        visit_AnnAssign = _assign

    V().visit(tree)
    out.sort(key=lambda d: (d['line'] or 0, d['col'] or 0, d['name']))
    return out


def _py_params(args):
    names = set()
    for a in list(getattr(args, 'posonlyargs', [])) + list(args.args) + list(args.kwonlyargs):
        names.add(a.arg)
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    return names


def _py_collect_bindings(stmts):
    """Names bound in a function/comprehension body (excluding nested function/class bodies)."""
    bound, glb, nonloc = set(), set(), set()

    def target(t):
        if isinstance(t, ast.Name):
            bound.add(t.id)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for e in t.elts:
                target(e)
        elif isinstance(t, ast.Starred):
            target(t.value)

    class B(ast.NodeVisitor):
        def visit_Global(self, n):
            glb.update(n.names)

        def visit_Nonlocal(self, n):
            nonloc.update(n.names)

        def visit_Name(self, n):
            if isinstance(n.ctx, (ast.Store, ast.Del)):
                bound.add(n.id)

        def visit_Import(self, n):
            for a in n.names:
                bound.add(a.asname or a.name.split('.')[0])

        def visit_ImportFrom(self, n):
            for a in n.names:
                if a.name != '*':
                    bound.add(a.asname or a.name)

        def visit_ExceptHandler(self, n):
            if n.name:
                bound.add(n.name)
            for stmt in n.body:
                self.visit(stmt)

        def visit_FunctionDef(self, n):
            bound.add(n.name)

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, n):
            bound.add(n.name)

        def visit_Lambda(self, n):
            return

        def visit_ListComp(self, n):
            return

        visit_SetComp = visit_ListComp
        visit_DictComp = visit_ListComp
        visit_GeneratorExp = visit_ListComp

        def visit_arguments(self, n):
            return

    for stmt in stmts:
        B().visit(stmt)
    return bound - glb - nonloc


def _py_parents(tree):
    parent = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent[child] = node
    return parent


def _py_shadow_scopes(tree, symbol):
    """Return [(node_id, bound_names)] for function/lambda/comprehension scopes binding symbol."""
    scopes = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names = _py_params(node.args) | _py_collect_bindings(node.body)
            if symbol in names:
                scopes.append(node)
        elif isinstance(node, ast.Lambda):
            if symbol in _py_params(node.args):
                scopes.append(node)
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            names = set()
            for gen in node.generators:
                def add_target(t):
                    if isinstance(t, ast.Name):
                        names.add(t.id)
                    elif isinstance(t, (ast.Tuple, ast.List)):
                        for e in t.elts:
                            add_target(e)
                    elif isinstance(t, ast.Starred):
                        add_target(t.value)
                add_target(gen.target)
            if symbol in names:
                scopes.append(node)
    return scopes


def _py_refs(tree, task, path, symbol, targets):
    """Return (references, ambiguous_member_rows) for one Python file."""
    refs, ambiguous = [], []
    parent = _py_parents(tree)
    shadow = set(id(n) for n in _py_shadow_scopes(tree, symbol))

    def shadowed(node):
        cur = parent.get(node)
        while cur is not None:
            if id(cur) in shadow:
                return True
            cur = parent.get(cur)
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == symbol and isinstance(node.ctx, ast.Load):
            if shadowed(node) or id(node) in targets:
                continue
            p = parent.get(node)
            kind = 'call' if isinstance(p, ast.Call) and p.func is node else 'name'
            refs.append(dict(language='python', path=path, task=task, line=node.lineno,
                             col=node.col_offset + 1, kind=kind, name=symbol))
        elif isinstance(node, ast.Attribute) and node.attr == symbol and isinstance(node.ctx, ast.Load):
            p = parent.get(node)
            kind = 'ambiguous-call' if isinstance(p, ast.Call) and p.func is node else 'ambiguous-member'
            ambiguous.append(dict(language='python', path=path, task=task, line=node.lineno,
                                  col=node.col_offset + 1, kind=kind, name=symbol,
                                  why='Attribute/member access receiver expression is not resolved by this bounded symbol index; not claimed as an unambiguous reference.'))
    return refs, ambiguous


# ---------------------------------------------------------------- TypeScript lexical symbols

TS_RESERVED = frozenset((
    'break', 'case', 'catch', 'class', 'const', 'continue', 'debugger', 'default', 'delete', 'do',
    'else', 'enum', 'export', 'extends', 'false', 'finally', 'for', 'function', 'if', 'import', 'in',
    'instanceof', 'let', 'new', 'null', 'return', 'super', 'switch', 'this', 'throw', 'true', 'try',
    'typeof', 'var', 'void', 'while', 'with', 'yield', 'await', 'async', 'static', 'public', 'private',
    'protected', 'readonly', 'abstract', 'declare', 'override', 'implements', 'interface', 'namespace',
    'module', 'type', 'from', 'as', 'of', 'get', 'set', 'constructor', 'is', 'require', 'keyof',
    'infer', 'satisfies', 'unknown', 'any', 'string', 'number', 'boolean', 'never', 'object', 'symbol',
    'bigint', 'undefined',
))
TS_PARAM_MODIFIERS = frozenset(('public', 'private', 'protected', 'readonly', 'override'))


def _skip_angle(tokens, i):
    if i >= len(tokens) or tokens[i]['value'] != '<':
        return i
    depth, j = 0, i
    while j < len(tokens):
        v = tokens[j]['value']
        if v == '<':
            depth += 1
        elif v == '>':
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return len(tokens)


def _match_brace(tokens, i):
    """tokens[i] == '{'; return matching '}' index or last index."""
    if i >= len(tokens) or tokens[i]['value'] != '{':
        return i
    depth, j = 0, i
    while j < len(tokens):
        v = tokens[j]['value']
        if v == '{':
            depth += 1
        elif v == '}':
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return len(tokens) - 1


def _ts_params(tokens, i):
    """Parse a parenthesized parameter list at tokens[i]=='('; return (names, name_indices, end_index)."""
    names, indices = set(), set()
    n = len(tokens)
    if i >= n or tokens[i]['value'] != '(':
        return names, indices, i
    j, depth, seg_start = i + 1, 0, True
    while j < n:
        tk = tokens[j]
        v = tk['value']
        if tk['type'] == 'punct' and v in ('(', '[', '{', '<'):
            depth += 1
            if v == '(' and depth == 1:
                pass
            j += 1
            continue
        if tk['type'] == 'punct' and v in (')', ']', '}', '>'):
            if depth == 0 and v == ')':
                return names, indices, j + 1
            depth = max(0, depth - 1)
            j += 1
            continue
        if depth == 0:
            if tk['type'] == 'ident' and v not in TS_RESERVED and v not in TS_PARAM_MODIFIERS and seg_start:
                # A parameter name is the first identifier of a top-level segment.
                names.add(v)
                indices.add(j)
                seg_start = False
            elif tk['type'] == 'punct' and v == ',':
                seg_start = True
            elif tk['type'] == 'ident' and v in TS_PARAM_MODIFIERS and seg_start:
                pass
            elif tk['type'] == 'punct' and v == '...' and seg_start:
                pass
        j += 1
    return names, indices, n


def _ts_var_kind(tokens, j):
    """Classify top-level const/let/var as function when initializer is an arrow/function."""
    n = len(tokens)
    k = j
    # skip simple type annotation tokens until '=' at depth 0
    depth = 0
    while k < n and k < j + 60:
        v = tokens[k]['value']
        if tokens[k]['type'] == 'punct':
            if v in ('(', '[', '{', '<'):
                depth += 1
            elif v in (')', ']', '}', '>'):
                depth = max(0, depth - 1)
            elif v == '=' and depth == 0:
                k += 1
                break
            elif v == ';' and depth == 0:
                return 'variable'
        k += 1
    while k < n and k < j + 120:
        tk = tokens[k]
        v = tk['value']
        if tk['type'] == 'punct' and v == ';':
            return 'variable'
        if tk['type'] == 'punct' and v == '=>':
            return 'function'
        if tk['type'] == 'ident' and v == 'function':
            return 'function'
        if tk['type'] == 'punct' and v in ('(', '[', '{'):
            # nested body/expression: arrow may appear after closing paren; continue scanning
            pass
        k += 1
    return 'variable'


def _ts_scan(text, task, path):
    tokens, lex_errors, cut = ext._lex(text, 'typescript')
    if lex_errors:
        e = lex_errors[0]
        return dict(error=dict(error=e.get('error') or 'ScanError', line=e.get('line'), offset=e.get('col'),
                               why='Static TypeScript scan failed; no symbols are claimed for this source.'),
                    tokens=[], defs=[], scopes=[], param_indices=set(), shadow_ranges=[], truncated=cut)
    defs, scopes, param_indices, skip_ranges = [], [], set(), []
    brace_stack = []
    pending = None
    n = len(tokens)

    def owner():
        names = [e['name'] for e in brace_stack if e.get('name') and e.get('kind') in ('class', 'interface', 'namespace')]
        return '.'.join(names) if names else None

    def adddef(name, kind, line, col, idx, container):
        qual = (container + '.' + name) if container else name
        defs.append(dict(language='typescript', name=name, kind=kind, path=path, task=task,
                         line=line, col=col, container=container, qualified=qual, _idx=idx))

    i = 0
    while i < n:
        tk = tokens[i]
        typ, val = tk['type'], tk['value']
        if typ == 'punct' and val == '{':
            entry = pending or dict(kind='block', name=None)
            if entry.get('kind') == 'enum':
                entry = dict(entry, start=i)
            brace_stack.append(entry)
            pending = None
            i += 1
            continue
        if typ == 'punct' and val == '}':
            if brace_stack:
                entry = brace_stack.pop()
                if entry.get('kind') == 'enum':
                    skip_ranges.append((entry.get('start', i), i + 1))
            i += 1
            continue
        if typ == 'punct' and val == ';':
            pending = None
            i += 1
            continue
        if typ == 'ident' and val in ('function', 'class', 'interface', 'enum', 'namespace', 'type'):
            j = i + 1
            if val == 'function' and j < n and tokens[j]['type'] == 'punct' and tokens[j]['value'] == '*':
                j += 1
            if j < n and tokens[j]['type'] == 'ident' and tokens[j]['value'] not in TS_RESERVED:
                name = tokens[j]['value']
                k = j + 1
                if k < n and tokens[k]['type'] == 'punct' and tokens[k]['value'] == '<':
                    k = _skip_angle(tokens, k)
                if val == 'type':
                    # Only a type alias declaration (`type Name<...> = ...`), not a property named type.
                    if not (k < n and tokens[k]['type'] == 'punct' and tokens[k]['value'] == '='):
                        i += 1
                        continue
                    kind = 'type'
                else:
                    kind = {'function': 'function', 'class': 'class', 'interface': 'interface',
                            'enum': 'enum', 'namespace': 'namespace'}[val]
                container = owner()
                adddef(name, kind, tk['lineno'], tk['col'], j, container)
                if val in ('class', 'interface', 'namespace', 'enum'):
                    pending = dict(kind='class' if val == 'class' else val, name=name)
                if val == 'function':
                    p = j + 1
                    if p < n and tokens[p]['type'] == 'punct' and tokens[p]['value'] == '<':
                        p = _skip_angle(tokens, p)
                    if p < n and tokens[p]['type'] == 'punct' and tokens[p]['value'] == '(':
                        params, pidx, pend = _ts_params(tokens, p)
                        param_indices |= pidx
                        b = pend
                        while b < n and not (tokens[b]['type'] == 'punct' and tokens[b]['value'] in ('{', ';')):
                            b += 1
                        if b < n and tokens[b]['value'] == '{':
                            scopes.append(dict(kind='function', name=name, params=params, start=b,
                                               end=_match_brace(tokens, b)))
                i = j + 1
                continue
            i += 1
            continue
        if typ == 'ident' and val in ('const', 'let', 'var'):
            j = i + 1
            # Only top-level/namespace declarations are definitions; local declarations shadow.
            at_top = (not brace_stack or brace_stack[-1].get('kind') == 'namespace')
            if at_top and j < n and tokens[j]['type'] == 'ident' and tokens[j]['value'] not in TS_RESERVED:
                name = tokens[j]['value']
                adddef(name, _ts_var_kind(tokens, j + 1), tokens[j]['lineno'], tokens[j]['col'], j, owner())
                i = j + 1
                continue
            i += 1
            continue
        # Class/interface members (method/property definitions).
        if (typ == 'ident' and brace_stack and brace_stack[-1].get('kind') in ('class', 'interface')
                and val not in TS_RESERVED):
            j = i + 1
            if j < n and tokens[j]['type'] == 'punct' and tokens[j]['value'] == '?':
                j += 1
            k = j
            if k < n and tokens[k]['type'] == 'punct' and tokens[k]['value'] == '<':
                k = _skip_angle(tokens, k)
            if k < n and tokens[k]['type'] == 'punct' and tokens[k]['value'] == '(':
                container = owner()
                adddef(val, 'method', tk['lineno'], tk['col'], i, container)
                params, pidx, pend = _ts_params(tokens, k)
                param_indices |= pidx
                b = pend
                while b < n and not (tokens[b]['type'] == 'punct' and tokens[b]['value'] in ('{', ';')):
                    b += 1
                if b < n and tokens[b]['value'] == '{':
                    scopes.append(dict(kind='method', name=val, params=params, start=b,
                                       end=_match_brace(tokens, b)))
                i = b if b < n else n
                continue
            # Property declaration: identifier followed by ':', '=', ';' or optional '?' then ':'/'='.
            nxt = tokens[j] if j < n else None
            prop = (nxt is not None and
                    ((nxt['type'] == 'punct' and nxt['value'] in (':', '=', ';')) or
                     (nxt['type'] == 'punct' and nxt['value'] == '?' and j + 1 < n and
                      tokens[j + 1]['type'] == 'punct' and tokens[j + 1]['value'] in (':', '=', ';'))))
            if prop and not (i > 0 and tokens[i - 1]['type'] == 'punct' and tokens[i - 1]['value'] in ('.', '?.')):
                adddef(val, 'property', tk['lineno'], tk['col'], i, owner())
                i += 1
                continue
        i += 1
    # Local variable declarations inside function/method bodies are shadow ranges, not definitions.
    shadow_ranges = []
    for sc in scopes:
        found = set()
        for k in range(sc['start'] + 1, sc['end']):
            tk = tokens[k]
            if tk['type'] == 'ident' and tk['value'] in ('const', 'let', 'var'):
                if k + 1 < n and tokens[k + 1]['type'] == 'ident':
                    found.add(tokens[k + 1]['value'])
        for name in found:
            shadow_ranges.append(dict(name=name, params=set(), start=sc['start'], end=sc['end']))
    return dict(error=None, tokens=tokens, defs=defs, scopes=scopes, param_indices=param_indices,
                shadow_ranges=shadow_ranges, skip_ranges=skip_ranges,
                all_def_indices={d['_idx'] for d in defs}, truncated=cut)


def _ts_refs(scan, task, path, symbol, targets):
    tokens = scan['tokens']
    refs, ambiguous = [], []
    def_indices = scan['all_def_indices']
    param_indices = scan['param_indices']
    skip = set()
    for lo, hi in scan.get('skip_ranges', []):
        skip.update(range(lo, hi))
    scopes = scan['scopes']
    shadow_scopes = [sc for sc in scopes if symbol in sc.get('params', set()) or
                     any(r['name'] == symbol and r['start'] == sc['start'] and r['end'] == sc['end']
                         for r in scan.get('shadow_ranges', []))]
    n = len(tokens)
    for i, tk in enumerate(tokens):
        if tk['type'] != 'ident' or tk['value'] != symbol or i in def_indices or i in param_indices or i in skip:
            continue
        prev = tokens[i - 1] if i > 0 else None
        nxt = tokens[i + 1] if i + 1 < n else None
        pv = prev['value'] if prev else None
        if pv in ('.', '?.'):
            is_call = nxt is not None and nxt['type'] == 'punct' and nxt['value'] == '('
            ambiguous.append(dict(language='typescript', path=path, task=task, line=tk['lineno'], col=tk['col'],
                                  kind='ambiguous-call' if is_call else 'ambiguous-member', name=symbol,
                                  why='Member access receiver type is not resolved by this bounded symbol index; not claimed as an unambiguous reference.'))
            continue
        if any(sc['start'] < i < sc['end'] for sc in shadow_scopes):
            continue       # locally shadowed by a parameter/local declaration
        # Object/type property key (not shorthand): skip.
        if nxt is not None and nxt['type'] == 'punct' and nxt['value'] == ':' and pv in ('{', ','):
            continue
        is_call = nxt is not None and nxt['type'] == 'punct' and nxt['value'] == '('
        refs.append(dict(language='typescript', path=path, task=task, line=tk['lineno'], col=tk['col'],
                         kind='call' if is_call else 'name', name=symbol))
    return refs, ambiguous


# ---------------------------------------------------------------- C# lexical symbols

CS_TYPE_WORDS = frozenset(('bool', 'byte', 'sbyte', 'char', 'decimal', 'double', 'float', 'int', 'uint', 'long', 'ulong',
                           'short', 'ushort', 'object', 'string', 'void', 'var', 'dynamic', 'nint', 'nuint'))
CS_METHOD_MODIFIERS = frozenset(('public', 'private', 'protected', 'internal', 'static', 'virtual', 'override', 'async',
                                 'sealed', 'abstract', 'extern', 'unsafe', 'partial'))


def _cs_params(tokens, i):
    names, indices = set(), set()
    n = len(tokens)
    if i >= n or tokens[i]['value'] != '(':
        return names, indices, i
    j, depth = i + 1, 0
    seg_start = True
    while j < n:
        tk = tokens[j]
        v = tk['value']
        if tk['type'] == 'punct' and v in ('(', '[', '{', '<'):
            depth += 1
            j += 1
            continue
        if tk['type'] == 'punct' and v in (')', ']', '}', '>'):
            if depth == 0 and v == ')':
                return names, indices, j + 1
            depth = max(0, depth - 1)
            j += 1
            continue
        if depth == 0:
            if tk['type'] == 'ident' and seg_start:
                low = v.lower()
                if v in ('ref', 'out', 'in', 'params', 'this', 'scoped') or v in CS_METHOD_MODIFIERS:
                    j += 1
                    continue
                # Parameter name is the last identifier before ',', ')', '=', defaults.
                k = j + 1
                # Skip optional type/attribute tokens? Parameter grammar: Type name [= default].
                if k < n and tokens[k]['type'] == 'ident' and tokens[k]['value'] not in ('where',):
                    names.add(tokens[k]['value'])
                    indices.add(k)
                    seg_start = False
                    j = k + 1
                    continue
                # `Type? name` or `Type[] name`: scan for name token following type.
                m = j
                while m < n and tokens[m]['value'] not in (',', ')'):
                    if tokens[m]['type'] == 'ident' and m > j and tokens[m - 1]['value'] in ('?', ']', '>', '*'):
                        names.add(tokens[m]['value'])
                        indices.add(m)
                        seg_start = False
                        j = m + 1
                        break
                    m += 1
                else:
                    j += 1
                    continue
                continue
            elif tk['type'] == 'punct' and v == ',':
                seg_start = True
        j += 1
    return names, indices, n


def _cs_local_decl(tokens, k, lo, hi):
    """True when tokens[k] is a simple local variable declaration name inside a method body."""
    if k <= lo or k + 1 >= hi:
        return False
    prev, nxt = tokens[k - 1], tokens[k + 1]
    if nxt['type'] == 'punct' and nxt['value'] not in ('=', ';', ',', ')'):
        return False
    if prev['type'] != 'ident':
        return False
    pv = prev['value']
    if pv in ('return', 'new', 'await', 'throw', 'case', 'in', 'is', 'as', 'out', 'ref', 'yield', 'goto',
              'else', 'when', 'and', 'or', 'not', 'nameof', 'typeof', 'sizeof', 'default', 'checked',
              'unchecked', 'using', 'lock', 'if', 'while', 'for', 'foreach', 'switch', 'catch', 'fixed'):
        return False
    if nxt['value'] == '=':
        return True
    # Type name then name then ';' / ',' / ')' e.g. `int x;`, `Helper h;`
    return nxt['value'] in (';', ',', ')') and (pv in CS_TYPE_WORDS or tokens[k - 2]['type'] == 'punct' and
                                                 tokens[k - 2]['value'] in (';', '{', '}') or
                                                 tokens[k - 2]['type'] == 'ident' and tokens[k - 2]['value'] in CS_METHOD_MODIFIERS)


def _cs_scan(text, task, path):
    tokens, lex_errors, cut = ext._lex(text, 'csharp')
    if lex_errors:
        e = lex_errors[0]
        return dict(error=dict(error=e.get('error') or 'ScanError', line=e.get('line'), offset=e.get('col'),
                               why='Static C# scan failed; no symbols are claimed for this source.'),
                    tokens=[], defs=[], scopes=[], param_indices=set(), skip_spans=[], truncated=cut)
    defs, scopes, param_indices, skip_spans = [], [], set(), []
    n = len(tokens)
    brace_stack = []
    pending = None
    file_ns = ''
    i = 0

    def ns_parts():
        return [e['name'] for e in brace_stack if e.get('kind') == 'namespace' and e.get('name')]

    def type_parts():
        return [e['name'] for e in brace_stack if e.get('kind') == 'type' and e.get('name')]

    def full_ns():
        parts = ([file_ns] if file_ns else []) + ns_parts()
        return '.'.join(p for p in parts if p)

    def current_owner():
        ns = full_ns()
        types = type_parts()
        parts = ([ns] if ns else []) + types
        return '.'.join(parts) if parts else None

    def adddef(name, kind, tk, idx, container):
        qual = (container + '.' + name) if container else name
        defs.append(dict(language='csharp', name=name, kind=kind, path=path, task=task,
                         line=tk['lineno'], col=tk['col'], container=container, qualified=qual, _idx=idx))

    while i < n:
        tk = tokens[i]
        typ, val = tk['type'], tk['value']
        if typ == 'punct' and val == '{':
            entry = pending or dict(kind='block', name=None)
            if entry.get('subtype') == 'enum':
                entry = dict(entry, start=i)
            brace_stack.append(entry)
            pending = None
            i += 1
            continue
        if typ == 'punct' and val == '}':
            if brace_stack:
                entry = brace_stack.pop()
                if entry.get('subtype') == 'enum':
                    skip_spans.append((entry.get('start', i), i + 1))
            i += 1
            continue
        if typ == 'punct' and val == ';':
            pending = None
            i += 1
            continue
        if typ == 'ident' and val == 'namespace' and not (i > 0 and tokens[i - 1]['type'] == 'punct'
                                                          and tokens[i - 1]['value'] in ('.', '::')):
            name, j, _ = ext._read_dotted(tokens, i + 1)
            if name:
                adddef(name.split('.')[-1], 'namespace', tk, i, full_ns() or None)
                for k in range(i, j):
                    skip_spans.append((k, k + 1))
                if j < n and tokens[j]['type'] == 'punct' and tokens[j]['value'] == '{':
                    pending = dict(kind='namespace', name=name)
                    i = j
                    continue
                if j < n and tokens[j]['type'] == 'punct' and tokens[j]['value'] == ';':
                    file_ns = name
                    skip_spans.append((j, j + 1))
                    i = j + 1
                    continue
                i = j
                continue
            i += 1
            continue
        if typ == 'ident' and val == 'using' and not (i > 0 and tokens[i - 1]['type'] == 'punct'
                                                      and tokens[i - 1]['value'] in ('.', '::')):
            # Directives may be `global using ...;`, `using static ...;`, `using X = Y;`, or `using (...)`.
            if not (i + 1 < n and tokens[i + 1]['type'] == 'punct' and tokens[i + 1]['value'] == '('):
                j = i + 1
                while j < n and not (tokens[j]['type'] == 'punct' and tokens[j]['value'] in (';', '{', '}')):
                    j += 1
                if j < n and tokens[j]['value'] == ';':
                    skip_spans.append((i, j + 1))
                    i = j + 1
                    continue
            i += 1
            continue
        if typ == 'ident' and val in ('class', 'interface', 'struct', 'enum', 'record', 'delegate'):
            j = i + 1
            if val == 'record' and j < n and tokens[j]['type'] == 'ident' and tokens[j]['value'] in ('class', 'struct'):
                j += 1
            if val == 'delegate':
                k, name = j, None
                while k < n and not (tokens[k]['type'] == 'punct' and tokens[k]['value'] in ('(', ';', '{')):
                    if tokens[k]['type'] == 'ident' and tokens[k]['value'] not in ext.C_KEYWORDS:
                        name = tokens[k]['value']
                    k += 1
                if name:
                    adddef(name, 'delegate', tk, k, current_owner())
                i += 1
                continue
            if j < n and tokens[j]['type'] == 'ident' and tokens[j]['value'] not in ext.C_KEYWORDS:
                name = tokens[j]['value']
                adddef(name, val, tk, j, current_owner())
                pending = dict(kind='type', name=name, subtype=('enum' if val == 'enum' else None))
                i = j + 1
                continue
            i += 1
            continue
        # Methods/member functions at class body top (not constructors named like the class).
        if (typ == 'ident' and val not in ext.C_KEYWORDS and brace_stack
                and brace_stack[-1].get('kind') == 'type'):
            j = i + 1
            if j < n and tokens[j]['type'] == 'punct' and tokens[j]['value'] == '<':
                j = _skip_angle(tokens, j)
            if j < n and tokens[j]['type'] == 'punct' and tokens[j]['value'] == '(':
                prev = tokens[i - 1] if i > 0 else None
                is_new = prev is not None and prev['value'] in ('new', '.', '?.', '::')
                class_name = type_parts()[-1] if type_parts() else None
                if not is_new and val != class_name:
                    container = current_owner()
                    adddef(val, 'method', tk, i, container)
                    pending = None
                    params, pidx, pend = _cs_params(tokens, j)
                    param_indices |= pidx
                    b = pend
                    # Skip generic constraints / constructor initializer to the body '{'.
                    while b < n and not (tokens[b]['type'] == 'punct' and tokens[b]['value'] in ('{', ';')):
                        b += 1
                    if b < n and tokens[b]['value'] == '{':
                        end = _match_brace(tokens, b)
                        scopes.append(dict(params=params, start=b, end=end, name=val, container=container))
                    i = j
                    continue
        i += 1
    return dict(error=None, tokens=tokens, defs=defs, scopes=scopes, param_indices=param_indices,
                skip_spans=skip_spans, all_def_indices={d['_idx'] for d in defs}, truncated=cut)


def _cs_refs(scan, task, path, symbol, targets):
    tokens = scan['tokens']
    refs, ambiguous = [], []
    n = len(tokens)
    def_indices = scan['all_def_indices']
    param_indices = scan['param_indices']
    skip = set()
    for lo, hi in scan.get('skip_spans', []):
        skip.update(range(lo, hi))
    scopes = scan['scopes']
    shadow_scopes = []
    for sc in scopes:
        shadow = symbol in sc.get('params', set())
        if not shadow:
            for k in range(sc['start'] + 1, min(sc['end'], n)):
                tk = tokens[k]
                if tk['type'] == 'ident' and tk['value'] == symbol and _cs_local_decl(tokens, k, sc['start'], sc['end']):
                    shadow = True
                    break
        if shadow:
            shadow_scopes.append(sc)
    for i, tk in enumerate(tokens):
        if tk['type'] != 'ident' or tk['value'] != symbol or i in def_indices or i in param_indices or i in skip:
            continue
        prev = tokens[i - 1] if i > 0 else None
        nxt = tokens[i + 1] if i + 1 < n else None
        pv = prev['value'] if prev else None
        if pv in ('.', '?.'):
            is_call = nxt is not None and nxt['type'] == 'punct' and nxt['value'] == '('
            ambiguous.append(dict(language='csharp', path=path, task=task, line=tk['lineno'], col=tk['col'],
                                  kind='ambiguous-call' if is_call else 'ambiguous-member', name=symbol,
                                  why='Member access receiver type is not resolved by this bounded symbol index; not claimed as an unambiguous reference.'))
            continue
        if any(sc['start'] < i < sc['end'] for sc in shadow_scopes):
            continue
        # Object initializer / named-argument-like property key `Symbol = ...` inside an object initializer
        # is still ambiguous without type resolution; skip only obvious named labels `name:` in switch/attributes.
        if pv in ('[', ',') and nxt is not None and nxt['type'] == 'punct' and nxt['value'] in (']', ','):
            # attribute/argument list identifier can still be a type reference (e.g. [Serializable]) -> keep
            pass
        is_call = nxt is not None and nxt['type'] == 'punct' and nxt['value'] == '('
        refs.append(dict(language='csharp', path=path, task=task, line=tk['lineno'], col=tk['col'],
                         kind='call' if is_call else 'name', name=symbol))
    return refs, ambiguous


# ---------------------------------------------------------------- public lookup / outline

def _scan_file(file, lang):
    if lang == 'python':
        try:
            tree = ast.parse(file['text'])
        except (SyntaxError, ValueError, MemoryError, RecursionError) as exc:
            line = getattr(exc, 'lineno', None)
            offset = getattr(exc, 'offset', None)
            return dict(lang=lang, error=dict(error='SyntaxError', line=line, offset=offset,
                                              why='Static Python parse failed; no symbols are claimed for this source.'),
                        defs=[], tree=None, tokens=[], scopes=[], targets=set(), truncated=False)
        return dict(lang=lang, error=None, tree=tree, defs=_py_defs(tree, file['task'], file['path']),
                    tokens=[], scopes=[], targets=set(), truncated=False)
    if lang == 'typescript':
        scan = _ts_scan(file['text'], file['task'], file['path'])
    else:
        scan = _cs_scan(file['text'], file['task'], file['path'])
    targets = set(d['_idx'] for d in scan.get('defs', []))
    return dict(lang=lang, error=scan.get('error'), defs=scan.get('defs', []), tree=None,
                tokens=scan.get('tokens', []), scopes=scan.get('scopes', []), targets=targets,
                scan=scan, truncated=bool(scan.get('truncated')))


def _public_def(d, selected_path):
    row = {k: d.get(k) for k in ('language', 'name', 'kind', 'path', 'task', 'line', 'col', 'container', 'qualified')}
    if selected_path is not None:
        row['selected'] = _norm(d.get('path')) == _norm(selected_path)
    return row


def _scope_languages(language, path):
    if language is not None:
        require(language in LANGUAGES, 'language must be one of: ' + ', '.join(LANGUAGES))
    if path is not None:
        require(isinstance(path, str) and 0 < len(path) <= 400, 'path must be 1-400 characters')
        inferred = language_of(path)
        if language is not None:
            return [language]
        if inferred is None:
            return []
        return [inferred]
    if language is not None:
        return [language]
    return list(LANGUAGES)


def lookup(store=None, s=None, symbol=None, *, path=None, language=None, limit=32):
    """Bounded definitions + unambiguous references for a symbol in recorded staged Python/TS/C# source."""
    if s is None and isinstance(store, dict):
        store, s = None, store
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    require(isinstance(symbol, str) and 0 < len(symbol.strip()) <= 120, 'symbol must be 1-120 characters')
    symbol = symbol.strip()
    limit = _limit(limit)
    if path is not None:
        require(isinstance(path, str) and 0 < len(path) <= 400, 'path must be 1-400 characters')
    langs = _scope_languages(language, path)
    result = dict(kind='symbol_lookup', symbol=symbol, path=path, language=language,
                  languages=list(langs), inspected=bool(store is not None), found=False, ambiguous=False,
                  definitions=[], references=[], unresolved=[], counts=dict(definitions=0, references=0,
                  unresolved=0, files_scanned=0), errors=[], missing_source=[], truncated=[], limit=limit,
                  note=NOTE)
    if not langs:
        result['note'] = 'Unsupported symbol file format for ' + repr(_ext(path)) + '. Supported: .py, .ts, .tsx, .cs. ' + NOTE
        return result
    if store is None:
        result['note'] = 'Object store not supplied: recorded source was not inspected for symbols. ' + NOTE
        return result
    files, errors, missing, truncated, skipped = _load(store, s, langs, only_path=None)
    result['errors'] = errors[:MAX_ERRORS]
    result['missing_source'] = missing
    result['truncated'] = truncated
    result['counts']['files_scanned'] = len(files)
    # Parse each file once; collect all matching definitions and candidate references.
    parsed = []
    for file in files:
        sc = _scan_file(file, file['language'])
        if sc['error']:
            if len(result['errors']) < MAX_ERRORS:
                result['errors'].append(dict(task=file['task'], path=file['raw_path'], **sc['error']))
            continue
        parsed.append((file, sc))
        if sc.get('truncated') and len(result['truncated']) < MAX_FILES:
            result['truncated'].append(dict(task=file['task'], path=file['raw_path'],
                                            why='Symbol token bound reached; extra tokens or definitions are not listed.'))
    all_defs = [d for _, sc in parsed for d in sc['defs'] if d['name'] == symbol]
    all_defs.sort(key=lambda d: (LANGUAGES.index(d['language']) if d['language'] in LANGUAGES else 99,
                                 d['path'], d['line'] or 0, d['col'] or 0))
    result['found'] = bool(all_defs)
    result['ambiguous'] = len(all_defs) > 1
    result['definitions_count'] = len(all_defs)
    result['definitions'] = [_public_def(d, path) for d in all_defs[:limit]]
    if path is not None and path not in {f['path'] for f in files} and not any(
            _norm(f['path']) == _norm(path) for f in files):
        result['note'] = 'No recorded staged source matches path ' + repr(path) + '; searched recorded ' + '/'.join(langs) + ' files only. ' + NOTE
    if not all_defs:
        result['references_count'] = 0
        result['unresolved_count'] = 0
        return result
    # Occurrence references/member ambiguities per file.
    unique = len(all_defs) == 1
    refs, unresolved = [], []
    for file, sc in parsed:
        lang = file['language']
        if lang == 'python':
            r, amb = _py_refs(sc['tree'], file['task'], file['path'], symbol, sc.get('targets', set()))
        elif lang == 'typescript':
            r, amb = _ts_refs(sc['scan'], file['task'], file['path'], symbol, sc.get('targets', set()))
        else:
            r, amb = _cs_refs(sc['scan'], file['task'], file['path'], symbol, sc.get('targets', set()))
        if unique:
            refs.extend(r)
            unresolved.extend(amb)
        else:
            why = ('Ambiguous: symbol ' + repr(symbol) + ' has ' + str(len(all_defs)) +
                   ' recorded definitions; identifier occurrence cannot be tied to one definition without '
                   'import/type resolution (advisory candidate only).')
            for row in r:
                unresolved.append(dict(row, kind='ambiguous-reference', why=why,
                                       definitions=[dict(path=d['path'], line=d['line'], kind=d['kind'])
                                                    for d in all_defs[:8]]))
            unresolved.extend(amb)
    refs.sort(key=lambda r: (LANGUAGES.index(r['language']) if r['language'] in LANGUAGES else 99,
                             r['path'], r['line'] or 0, r['col'] or 0, r['kind']))
    unresolved.sort(key=lambda r: (LANGUAGES.index(r['language']) if r['language'] in LANGUAGES else 99,
                                   r['path'], r['line'] or 0, r['col'] or 0, r['kind']))
    result['references_count'] = len(refs)
    result['unresolved_count'] = len(unresolved)
    result['references'] = refs[:limit]
    result['unresolved'] = unresolved[:limit]
    result['counts'] = dict(definitions=len(all_defs), references=len(refs), unresolved=len(unresolved),
                            files_scanned=len(files))
    result['truncated'] = result['truncated'] + [
        dict(why=w) for w, n, out in (('definitions', len(all_defs), len(result['definitions'])),
                                      ('references', len(refs), len(result['references'])),
                                      ('unresolved', len(unresolved), len(result['unresolved']))) if n > out]
    return result


def outline(store=None, s=None, path=None, *, limit=64):
    """List bounded definitions in one recorded staged file (Python/TypeScript/C#)."""
    if s is None and isinstance(store, dict):
        store, s = None, store
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    require(isinstance(path, str) and 0 < len(path) <= 400, 'path must be 1-400 characters')
    limit = _limit(limit)
    lang = language_of(path)
    result = dict(kind='symbol_outline', path=path, language=lang, supported=lang is not None,
                  inspected=bool(store is not None), recorded=False, definitions=[], counts=dict(definitions=0),
                  errors=[], missing_source=[], truncated=[], limit=limit, note=NOTE)
    if lang is None:
        result['note'] = 'Unsupported symbol file format for ' + repr(_ext(path)) + '. Supported: .py, .ts, .tsx, .cs. ' + NOTE
        return result
    if store is None:
        result['note'] = 'Object store not supplied: recorded source was not inspected for symbols. ' + NOTE
        return result
    files, errors, missing, truncated, skipped = _load(store, s, [lang], only_path=path)
    result['errors'] = errors[:MAX_ERRORS]
    result['truncated'] = truncated
    if not files:
        result['missing_source'] = missing
        if not errors and not missing:
            result['note'] = 'No recorded staged ' + lang + ' source matches ' + repr(path) + '. ' + NOTE
        return result
    file = files[0]
    result['recorded'] = True
    sc = _scan_file(file, lang)
    if sc['error']:
        result['errors'].append(dict(task=file['task'], path=file['raw_path'], **sc['error']))
        return result
    if sc.get('truncated'):
        result['truncated'].append(dict(task=file['task'], path=file['raw_path'],
                                        why='Symbol token bound reached; extra tokens or definitions are not listed.'))
    defs = sorted(sc['defs'], key=lambda d: (d['line'] or 0, d['col'] or 0, d['name']))
    result['definitions'] = [_public_def(d, None) for d in defs[:limit]]
    result['definitions_count'] = len(defs)
    result['counts'] = dict(definitions=len(defs))
    if len(defs) > limit:
        result['truncated'].append(dict(why='Definition list bound (' + str(limit) + ') reached.'))
    return result


file_symbols = outline
symbols = outline
