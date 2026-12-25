"""Bounded read-only extended source links: Go, C#/.NET, Java/Kotlin, shaders, scenes, media.

Additive to ``source_index.py`` (Python/JS-TS/Rust/C/C++ stay there and are unchanged). Every adapter
is static and lexical / token based: recorded staged bytes are read from the object store, decoded as
UTF-8 and scanned; source is NEVER executed, imported, compiled, linked, dependency-resolved or
resolved through a language server, package manager, network or toolchain. All edges are advisory
source-reference hints for the lead/operator, never scheduling dependencies, runtime coverage or
authority.

Slices in this module (all bounded by MAX_BYTES / MAX_IMPORTS / MAX_DYNAMIC / MAX_TOKENS):

* ``go_imports`` / ``go_links`` - literal Go ``import`` paths. Local module roots come only from
  recorded staged ``go.mod`` ``module`` directives; an import under a module path links to the first
  deterministic recorded ``.go`` file in that package directory. Standard-library-looking and
  external paths stay unresolved (stdlib heuristic only). Alias / blank / dot imports are labelled.
  Deferred: go.work, replace directives, build tags, generated files, cgo and package symbol/indexing.
* ``csharp_imports`` / ``csharp_links`` - C# ``using`` namespace / ``using static`` / alias / global
  using directives resolved against namespaces and types declared in recorded staged ``.cs`` files;
  external/B@CL-looking namespaces stay unresolved. Recorded ``.csproj`` ``ProjectReference`` and
  literal ``Compile``/``Content``/``EmbeddedResource``/``None``/``AdditionalFiles`` Include paths
  resolve relative to the project file; wildcard/property Includes become dynamic markers.
  Deferred: MSBuild evaluation/imports, PackageReference/restore, source generators, NuGet, partial
  semantic resolution and solution files.
* ``java_imports`` / ``kotlin_imports`` (+ ``*_links``) - package declarations and imports resolved
  against recorded local type/top-level declarations and packages (exact, wildcard, Java static,
  Kotlin object/member prefix). Ambiguous local matches (several recorded files declare the same
  FQN/package) are reported unresolved with candidates; JDK/Kotlin stdlib and external packages stay
  unresolved. Deferred: Gradle/Maven/JVM classpath models, generated sources, nested types beyond a
  prefix hint, annotations/overload resolution and cross-language target indexes (a Java adapter
  indexes Java declarations; Kotlin indexes Kotlin declarations).
* ``shader_imports`` / ``shader_links`` - explicit literal shader ``#include "path"`` (including
  Godot ``res://`` include paths and ``.gdshaderinc``/GLSL/HLSH/WGSL/FX-like extensions) relative to
  the importer or repository/project root; angle-bracket and computed includes stay unresolved /
  dynamic; includes inside ``#if`` blocks are labelled conditional. Deferred: preprocessor
  evaluation, macro expansion, include-path search lists and built-in includes.
* ``scene_imports`` / ``scene_links`` - Godot text scene/resource ``[ext_resource ... path="res://..."]``
  literals linked to recorded task paths (exact project root or recorded ``project.godot`` project
  prefix); unresolved literals reported. Deferred: UIDs, sub_resource internals, binary .res/.scn and
  dynamic loads (existing Godot literal relationships in file_map.py remain unchanged).
* ``media_imports`` / ``media_links`` - explicit audio/video literal paths (with audio/video
  extensions) declared in recorded project text/code/config files, linked only when they match a
  recorded task path (importer-relative, repo-root, or ``res://`` with project prefix). Absolute
  outside-project paths are labelled unresolved; computed/dynamic paths are not detected. Deferred:
  runtime/engine media resource resolution, imports/remaps, streaming manifests and binary metadata.

Public API (all pure/read-only; state-only calls with ``store=None`` inspect nothing and return
empty lists with a 'not scanned' note)::

    go_imports(store=None, s=None) / go_links(store, s, path, scan=None)
    csharp_imports(...) / csharp_links(...)
    java_imports(...) / java_links(...)
    kotlin_imports(...) / kotlin_links(...)
    shader_imports(...) / shader_links(...)
    scene_imports(...) / scene_links(...)
    media_imports(...) / media_links(...)
    source_imports(store=None, s=None)          # aggregate extended edges across all seven adapters
    all_imports(store=None, s=None)             # alias of source_imports
    extended_links(store, s, path)              # {language: per-path links view} for file_map
"""
import posixpath
import re
from bisect import bisect_right

from . import source_index as base
from .workspace import require

MAX_BYTES = base.MAX_BYTES
MAX_IMPORTS = base.MAX_IMPORTS
MAX_DYNAMIC = base.MAX_DYNAMIC
MAX_TOKENS = 60000
MAX_CONFIG_BYTES = 65536
MAX_LITERALS = 512

GO_EXTENSIONS = ('go',)
CSHARP_EXTENSIONS = ('cs', 'csproj')
JAVA_EXTENSIONS = ('java',)
KOTLIN_EXTENSIONS = ('kt', 'kts')
SHADER_EXTENSIONS = ('gdshader', 'gdshaderinc', 'glsl', 'glslinc', 'vert', 'frag', 'geom', 'comp',
                     'tesc', 'tese', 'hlsl', 'fx', 'wgsl')
SCENE_EXTENSIONS = ('tscn', 'tres')
AUDIO_EXTENSIONS = ('mp3', 'wav', 'ogg', 'flac', 'm4a', 'aac', 'opus', 'wma')
VIDEO_EXTENSIONS = ('mp4', 'webm', 'mov', 'mkv', 'avi', 'ogv', 'm4v', 'mpg', 'mpeg')
MEDIA_EXTENSIONS = AUDIO_EXTENSIONS + VIDEO_EXTENSIONS
# Local project files in which explicit audio/video path literals are recognised.
MEDIA_DECLARING_EXTENSIONS = (
    'json', 'tscn', 'tres', 'godot', 'cfg', 'ini', 'toml', 'yaml', 'yml', 'gd', 'cs', 'csproj',
    'ts', 'tsx', 'js', 'jsx', 'go', 'java', 'kt', 'kts', 'gdshader', 'glsl', 'hlsl', 'wgsl', 'xml',
    'gradle', 'properties', 'shader',
)

LANGUAGE_EXTENSIONS = {
    'go': GO_EXTENSIONS, 'csharp': CSHARP_EXTENSIONS, 'java': JAVA_EXTENSIONS,
    'kotlin': KOTLIN_EXTENSIONS, 'shader': SHADER_EXTENSIONS, 'scene': SCENE_EXTENSIONS,
    'media': MEDIA_EXTENSIONS,
}
LANGUAGES = ('go', 'csharp', 'java', 'kotlin', 'shader', 'scene', 'media')
LANGUAGE_LABELS = {
    'go': 'Go', 'csharp': 'C#/.NET', 'java': 'Java', 'kotlin': 'Kotlin',
    'shader': 'Shader', 'scene': 'Godot scene/resource', 'media': 'Local media reference',
}
ALL_EXTENSIONS = tuple(dict.fromkeys(
    GO_EXTENSIONS + CSHARP_EXTENSIONS + JAVA_EXTENSIONS + KOTLIN_EXTENSIONS + SHADER_EXTENSIONS
    + SCENE_EXTENSIONS + MEDIA_EXTENSIONS))


def _clean(path):
    return str(path).replace('\\', '/')


def _ext(path):
    name = _clean(path).rsplit('/', 1)[-1]
    return name.rsplit('.', 1)[-1].lower() if '.' in name else ''


def _norm(path):
    return _clean(path).casefold()


def supports(path):
    """True when a path is an extended adapter input/output format."""
    if not isinstance(path, str):
        return False
    ext = _ext(path)
    return ext in ALL_EXTENSIONS or ext in MEDIA_DECLARING_EXTENSIONS


def language(path):
    """Extended adapter language for a path's extension, or None."""
    if not isinstance(path, str):
        return None
    ext = _ext(path)
    for name in LANGUAGES[:6]:
        if ext in LANGUAGE_EXTENSIONS[name]:
            return name
    return 'media' if ext in MEDIA_DECLARING_EXTENSIONS else None


# ---------------------------------------------------------------- bounded tokenizer (Go/C#/Java/Kotlin)

C_KEYWORDS = frozenset((
    'abstract', 'as', 'async', 'await', 'base', 'bool', 'break', 'byte', 'case', 'catch', 'char',
    'checked', 'class', 'const', 'continue', 'decimal', 'default', 'delegate', 'do', 'double', 'else',
    'enum', 'event', 'explicit', 'extern', 'false', 'finally', 'fixed', 'float', 'for', 'foreach',
    'get', 'global', 'goto', 'if', 'implicit', 'in', 'init', 'int', 'interface', 'internal', 'is',
    'lock', 'long', 'namespace', 'new', 'null', 'object', 'operator', 'out', 'override', 'params',
    'partial', 'private', 'protected', 'public', 'readonly', 'record', 'ref', 'required', 'return',
    'sbyte', 'sealed', 'set', 'short', 'sizeof', 'stackalloc', 'static', 'string', 'struct', 'switch',
    'this', 'throw', 'true', 'try', 'typeof', 'uint', 'ulong', 'unchecked', 'unsafe', 'ushort',
    'using', 'value', 'var', 'virtual', 'void', 'volatile', 'when', 'where', 'while', 'with', 'yield',
))

_UNESCAPE = {'n': '\n', 'r': '\r', 't': '\t', '0': '\0', '\\': '\\', '"': '"', "'": "'", '`': '`'}


def _lex(text, lang):
    """Bounded tokenizer for Go / C# / Java / Kotlin / TypeScript-like source. Skips comments;
    returns (tokens, errors, cut). Strings carry their decoded literal text; templates are opaque."""
    tokens, errors = [], []
    n = len(text)
    line_starts = [0]
    for idx, ch in enumerate(text):
        if ch == '\n':
            line_starts.append(idx + 1)

    def pos(off):
        line = bisect_right(line_starts, off)
        return line, off - line_starts[line - 1] + 1

    cut = False

    def emit(kind, value, start):
        nonlocal cut
        if len(tokens) >= MAX_TOKENS:
            cut = True
            return False
        line, col = pos(start)
        tokens.append(dict(type=kind, value=value, lineno=line, col=col))
        return True

    i = 0
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if text.startswith('//', i):
            j = text.find('\n', i + 2)
            i = n if j < 0 else j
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
                line, col = pos(start)
                errors.append(dict(error='UnterminatedComment', line=line, col=col))
                break
            i = j
            continue
        if lang == 'csharp':
            m = re.match(r'(?:\$@|@\$|@|\$)"', text[i:i + 4])
            if m:
                prefix = m.group(0)
                qstart = i + len(prefix) - 1
                if '@' in prefix:
                    j, buf = qstart + 1, []
                    while j < n:
                        if text[j] == '"':
                            if j + 1 < n and text[j + 1] == '"':
                                buf.append('"')
                                j += 2
                                continue
                            break
                        buf.append(text[j])
                        j += 1
                    if j >= n:
                        line, col = pos(i)
                        errors.append(dict(error='UnterminatedString', line=line, col=col))
                        break
                    if not emit('string', ''.join(buf), i):
                        break
                    i = j + 1
                    continue
                i = qstart
                c = '"'
        if lang == 'go' and c == '`':
            j = text.find('`', i + 1)
            if j < 0:
                line, col = pos(i)
                errors.append(dict(error='UnterminatedRawString', line=line, col=col))
                break
            if not emit('string', text[i + 1:j], i):
                break
            i = j + 1
            continue
        if lang == 'typescript' and c == '`':
            j, buf = i + 1, []
            while j < n:
                if text[j] == '\\' and j + 1 < n:
                    buf.append(_UNESCAPE.get(text[j + 1], text[j + 1]))
                    j += 2
                    continue
                if text[j] == '`':
                    break
                buf.append(text[j])
                j += 1
            if j >= n:
                line, col = pos(i)
                errors.append(dict(error='UnterminatedTemplate', line=line, col=col))
                break
            if not emit('template', ''.join(buf), i):
                break
            i = j + 1
            continue
        if c == '"':
            if text.startswith('"""', i) and lang in ('csharp', 'java', 'kotlin'):
                j = text.find('"""', i + 3)
                if j < 0:
                    line, col = pos(i)
                    errors.append(dict(error='UnterminatedString', line=line, col=col))
                    break
                if not emit('string', text[i + 3:j], i):
                    break
                i = j + 3
                continue
            j, buf = i + 1, []
            while j < n:
                ch = text[j]
                if ch == '\\' and j + 1 < n:
                    buf.append(_UNESCAPE.get(text[j + 1], text[j + 1]))
                    j += 2
                    continue
                if ch == '"' or ch == '\n':
                    break
                buf.append(ch)
                j += 1
            if j >= n or text[j] != '"':
                line, col = pos(i)
                errors.append(dict(error='UnterminatedString', line=line, col=col))
                break
            if not emit('string', ''.join(buf), i):
                break
            i = j + 1
            continue
        if c == "'":
            j, buf, closed = i + 1, [], False
            while j < n and text[j] != '\n':
                if text[j] == '\\' and j + 1 < n:
                    buf.append(_UNESCAPE.get(text[j + 1], text[j + 1]))
                    j += 2
                    continue
                if text[j] == "'":
                    closed = True
                    break
                buf.append(text[j])
                j += 1
            if not closed:
                line, col = pos(i)
                errors.append(dict(error='UnterminatedString', line=line, col=col))
                break
            if not emit('string' if lang in ('typescript', 'javascript') else 'char', ''.join(buf), i):
                break
            i = j + 1
            continue
        if lang == 'csharp' and c == '@' and i + 1 < n and (text[i + 1].isalpha() or text[i + 1] == '_'):
            j = i + 2
            while j < n and (text[j].isalnum() or text[j] == '_'):
                j += 1
            if not emit('ident', text[i + 1:j], i):
                break
            i = j
            continue
        if c.isalpha() or c == '_' or (lang == 'typescript' and c == '$') or ord(c) > 127:
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in '_$' or ord(text[j]) > 127):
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
        for multi in ('...', '::', '=>', '->', '?.', '??', '..', '==', '!=', '<=', '>=', '&&', '||',
                      '++', '--', '+=', '-=', '*=', '/=', '%=', '&=', '|=', '^='):
            if text.startswith(multi, i):
                piece = multi
                break
        piece = piece or c
        if not emit('punct', piece, i):
            break
        i += len(piece)
    return tokens, errors, cut


def _read_dotted(tokens, i, *, allow_star=False):
    """Read ident(.ident)* from token index i; return (dotted_string_or_None, next_index, glob)."""
    j, parts, glob = i, [], False
    if j >= len(tokens) or tokens[j]['type'] != 'ident':
        return None, i, False
    parts.append(tokens[j]['value'])
    j += 1
    while j < len(tokens) and tokens[j]['type'] == 'punct' and tokens[j]['value'] == '.':
        if j + 1 < len(tokens) and tokens[j + 1]['type'] == 'ident':
            parts.append(tokens[j + 1]['value'])
            j += 2
            continue
        if allow_star and j + 1 < len(tokens) and tokens[j + 1]['type'] == 'punct' and tokens[j + 1]['value'] == '*':
            glob = True
            j += 2
        break
    return '.'.join(parts), j, glob


def _first_error(errors):
    e = errors[0] if errors else {}
    return e.get('error') or 'ScanError', e.get('line'), e.get('col')


# ---------------------------------------------------------------- parsers

def _parse_go(entry, text):
    tokens, errors, cut = _lex(text, 'go')
    if errors:
        error, line, col = _first_error(errors)
        return dict(parsed=False, error=error, line=line, offset=col, imports=[], dynamic=[], truncated=cut)
    reqs = []
    i = 0
    while i < len(tokens):
        tk = tokens[i]
        if tk['type'] == 'ident' and tk['value'] == 'import':
            j = i + 1
            if j < len(tokens) and tokens[j]['type'] == 'string':
                reqs.append(dict(module=tokens[j]['value'].strip(), alias=None, lineno=tokens[j]['lineno'],
                                 col=tokens[j]['col']))
                i = j + 1
                continue
            if j < len(tokens) and tokens[j]['type'] == 'punct' and tokens[j]['value'] == '(':
                j += 1
                alias = None
                while j < len(tokens) and not (tokens[j]['type'] == 'punct' and tokens[j]['value'] == ')'):
                    t = tokens[j]
                    if t['type'] == 'string':
                        reqs.append(dict(module=t['value'].strip(), alias=alias, lineno=t['lineno'], col=t['col']))
                        alias = None
                        j += 1
                        if len(reqs) > MAX_IMPORTS:
                            cut = True
                            break
                        continue
                    if t['type'] == 'ident':
                        alias = t['value']
                    elif t['type'] == 'punct' and t['value'] in ('.', '_'):
                        alias = t['value']
                    j += 1
                reqs = reqs[:MAX_IMPORTS]
                if len(reqs) >= MAX_IMPORTS:
                    cut = True
                i = j + 1
                continue
        i += 1
    return dict(parsed=True, error=None, line=None, offset=None, imports=reqs[:MAX_IMPORTS], dynamic=[],
                truncated=bool(cut or len(reqs) > MAX_IMPORTS))


def _parse_csproj(entry, text):
    reqs, dynamic = [], []
    cut = False
    for m in re.finditer(r'<(ProjectReference|Compile|Content|EmbeddedResource|None|AdditionalFiles)\b([^>]*)>',
                         text, re.I):
        if len(reqs) + len(dynamic) >= MAX_IMPORTS + MAX_DYNAMIC:
            cut = True
            break
        tag, attrs = m.group(1), m.group(2)
        inc = re.search(r'\bInclude\s*=\s*"([^"]{0,400})"', attrs, re.I)
        if not inc:
            continue
        raw = inc.group(1).strip()
        line = text.count('\n', 0, m.start()) + 1
        col = m.start() - (text.rfind('\n', 0, m.start()) + 1) + 1
        if not raw:
            continue
        if '$(' in raw or '@(' in raw or '*' in raw or '?' in raw:
            if len(dynamic) < MAX_DYNAMIC:
                dynamic.append(dict(marker='msbuild-glob' if ('*' in raw or '?' in raw) else 'msbuild-property',
                                    literal=raw[:120], target_known=False, lineno=line, col=col,
                                    why='MSBuild wildcard/property Include is a marker only; never expanded or resolved.'))
            continue
        kind = 'project-reference' if tag.lower() == 'projectreference' else 'config-include'
        reqs.append(dict(kind=kind, module=raw, tag=tag, lineno=line, col=col))
    return dict(parsed=True, error=None, line=None, offset=None, imports=reqs, dynamic=dynamic, truncated=cut)


def _parse_csharp(entry, text):
    if entry['ext'] == 'csproj':
        return _parse_csproj(entry, text)
    tokens, errors, cut = _lex(text, 'csharp')
    if errors:
        error, line, col = _first_error(errors)
        return dict(parsed=False, error=error, line=line, offset=col, imports=[], dynamic=[], truncated=cut)
    reqs, namespaces, types = [], [], []
    file_ns = ''
    brace_stack = []

    def current_ns():
        bits = ([file_ns] if file_ns else []) + [x for x in brace_stack if isinstance(x, str)]
        return '.'.join(x for x in bits if x)

    i = 0
    while i < len(tokens):
        tk = tokens[i]
        typ, val = tk['type'], tk['value']
        if typ == 'ident' and val == 'namespace' and not (i > 0 and tokens[i - 1]['type'] == 'punct'
                                                          and tokens[i - 1]['value'] in ('.', '::')):
            name, j, _ = _read_dotted(tokens, i + 1)
            if name and j < len(tokens) and tokens[j]['type'] == 'punct' and tokens[j]['value'] in ('{', ';'):
                namespaces.append(dict(name=name, lineno=tk['lineno'], col=tk['col']))
                if tokens[j]['value'] == ';':
                    file_ns = name
                else:
                    brace_stack.append(name)
                i = j + 1
                continue
            i += 1
            continue
        if typ == 'punct' and val == '{':
            brace_stack.append(None)
            i += 1
            continue
        if typ == 'punct' and val == '}':
            if brace_stack:
                brace_stack.pop()
            i += 1
            continue
        if typ == 'ident' and val == 'using' and not (i > 0 and tokens[i - 1]['type'] == 'punct'
                                                      and tokens[i - 1]['value'] in ('.', '::')):
            is_global = i > 0 and tokens[i - 1]['type'] == 'ident' and tokens[i - 1]['value'] == 'global'
            j = i + 1
            is_static = False
            if j < len(tokens) and tokens[j]['type'] == 'ident' and tokens[j]['value'] == 'static':
                is_static = True
                j += 1
            first, j2, _ = _read_dotted(tokens, j)
            if first:
                if not is_static and j2 < len(tokens) and tokens[j2]['type'] == 'punct' and tokens[j2]['value'] == '=':
                    target, j3, _ = _read_dotted(tokens, j2 + 1)
                    if target and j3 < len(tokens) and tokens[j3]['type'] == 'punct' and tokens[j3]['value'] == ';':
                        reqs.append(dict(kind='using', module=target, alias=first, static=False, global_=is_global,
                                         lineno=tk['lineno'], col=tk['col'],
                                         provenance=('global ' if is_global else '') + 'using alias directive'))
                        i = j3 + 1
                        continue
                elif j2 < len(tokens) and tokens[j2]['type'] == 'punct' and tokens[j2]['value'] == ';':
                    reqs.append(dict(kind='using', module=first, alias=None, static=is_static, global_=is_global,
                                     lineno=tk['lineno'], col=tk['col'],
                                     provenance=('global ' if is_global else '') + ('using static directive' if is_static
                                                                                    else 'using namespace directive')))
                    i = j2 + 1
                    continue
            i += 1
            continue
        if typ == 'ident' and val in ('class', 'interface', 'struct', 'enum', 'record', 'delegate'):
            j = i + 1
            if val == 'record' and j < len(tokens) and tokens[j]['type'] == 'ident' and tokens[j]['value'] in ('class', 'struct'):
                j += 1
            if val == 'delegate':
                k, name = j, None
                while k < len(tokens) and not (tokens[k]['type'] == 'punct' and tokens[k]['value'] in ('(', ';', '{')):
                    if tokens[k]['type'] == 'ident' and tokens[k]['value'] not in C_KEYWORDS:
                        name = tokens[k]['value']
                    k += 1
                if name:
                    types.append(dict(name=name, namespace=current_ns(), kind='delegate', lineno=tk['lineno'], col=tk['col']))
                i += 1
                continue
            if j < len(tokens) and tokens[j]['type'] == 'ident' and tokens[j]['value'] not in C_KEYWORDS:
                types.append(dict(name=tokens[j]['value'], namespace=current_ns(), kind=val,
                                  lineno=tk['lineno'], col=tk['col']))
                i = j + 1
                continue
        i += 1
    return dict(parsed=True, error=None, line=None, offset=None, imports=reqs[:MAX_IMPORTS], dynamic=[],
                namespaces=list({x['name']: x for x in namespaces}.values()), types=types[:MAX_IMPORTS],
                truncated=bool(cut or len(reqs) > MAX_IMPORTS))


def _parse_jvm(entry, text, lang):
    tokens, errors, cut = _lex(text, lang)
    if errors:
        error, line, col = _first_error(errors)
        return dict(parsed=False, error=error, line=line, offset=col, imports=[], dynamic=[], truncated=cut)
    reqs, decls, package = [], [], ''
    depth = 0
    i = 0
    while i < len(tokens):
        tk = tokens[i]
        typ, val = tk['type'], tk['value']
        if typ == 'punct' and val == '{':
            depth += 1
            i += 1
            continue
        if typ == 'punct' and val == '}':
            depth = max(0, depth - 1)
            i += 1
            continue
        if typ == 'ident' and val == 'package' and not (i > 0 and tokens[i - 1]['type'] == 'punct'
                                                        and tokens[i - 1]['value'] in ('.', '::')):
            name, j, _ = _read_dotted(tokens, i + 1)
            if name:
                package = name
                i = j
                continue
        if typ == 'ident' and val == 'import' and not (i > 0 and tokens[i - 1]['type'] == 'punct'
                                                       and tokens[i - 1]['value'] in ('.', '::')):
            j = i + 1
            static = False
            if lang == 'java' and j < len(tokens) and tokens[j]['type'] == 'ident' and tokens[j]['value'] == 'static':
                static = True
                j += 1
            parts, glob = [], False
            while j < len(tokens) and tokens[j]['type'] == 'ident':
                parts.append(tokens[j]['value'])
                j += 1
                if j + 1 < len(tokens) and tokens[j]['type'] == 'punct' and tokens[j]['value'] == '.':
                    if tokens[j + 1]['type'] == 'ident':
                        j += 1
                        continue
                    if tokens[j + 1]['type'] == 'punct' and tokens[j + 1]['value'] == '*':
                        glob = True
                        j += 2
                        break
                break
            if not parts:
                i += 1
                continue
            module = '.'.join(parts)
            alias = None
            if j + 1 < len(tokens) and tokens[j]['type'] == 'ident' and tokens[j]['value'] == 'as' \
                    and tokens[j + 1]['type'] == 'ident':
                alias = tokens[j + 1]['value']
                j += 2
            if j < len(tokens) and tokens[j]['type'] == 'punct' and tokens[j]['value'] == ';':
                j += 1
            reqs.append(dict(kind='static-import' if static else 'import', module=module, glob=glob, alias=alias,
                             static=static, lineno=tk['lineno'], col=tk['col'],
                             provenance=('Java static import' if static else
                                         ('Java import' if lang == 'java' else 'Kotlin import'))))
            i = j
            if len(reqs) > MAX_IMPORTS:
                cut = True
                break
            continue
        if depth == 0:
            if lang == 'java' and typ == 'ident' and val in ('class', 'interface', 'enum', 'record'):
                if i + 1 < len(tokens) and tokens[i + 1]['type'] == 'ident' and tokens[i + 1]['value'] not in C_KEYWORDS:
                    decls.append(dict(name=tokens[i + 1]['value'], kind=val, lineno=tk['lineno'], col=tk['col']))
                    i += 2
                    continue
            if lang == 'kotlin' and typ == 'ident' and val in ('class', 'interface', 'object', 'typealias', 'fun', 'val', 'var'):
                if val == 'fun':
                    j = i + 1
                    while j < len(tokens) and tokens[j]['type'] == 'punct' and tokens[j]['value'] in ('<', '>'):
                        if tokens[j]['value'] == '<':
                            level = 1
                            j += 1
                            while j < len(tokens) and level:
                                if tokens[j]['type'] == 'punct' and tokens[j]['value'] == '<':
                                    level += 1
                                elif tokens[j]['type'] == 'punct' and tokens[j]['value'] == '>':
                                    level -= 1
                                j += 1
                            continue
                        j += 1
                        break
                    last = None
                    while j < len(tokens):
                        t = tokens[j]
                        if t['type'] == 'punct' and t['value'] in ('(', '{', '=', ';'):
                            break
                        if t['type'] == 'punct' and t['value'] in ('<', '>'):
                            j += 1
                            continue
                        if t['type'] == 'ident':
                            last = t['value']
                        j += 1
                    if last and j < len(tokens) and tokens[j]['type'] == 'punct' and tokens[j]['value'] == '(':
                        decls.append(dict(name=last, kind='function', lineno=tk['lineno'], col=tk['col']))
                        i = j
                        continue
                elif i + 1 < len(tokens) and tokens[i + 1]['type'] == 'ident' and tokens[i + 1]['value'] not in C_KEYWORDS:
                    decls.append(dict(name=tokens[i + 1]['value'], kind=val if val != 'fun' else 'function',
                                      lineno=tk['lineno'], col=tk['col']))
                    i += 2
                    continue
        i += 1
    return dict(parsed=True, error=None, line=None, offset=None, imports=reqs[:MAX_IMPORTS], dynamic=[],
                package=package, declarations=decls[:MAX_IMPORTS], truncated=bool(cut or len(reqs) > MAX_IMPORTS))


def _mask_c_comments(text):
    """Replace // and /* */ comments with spaces, keeping strings and newlines; (masked, errors)."""
    out = list(text)
    errors = []
    n = len(text)
    i = 0
    while i < n:
        c = text[i]
        if c in ('"', "'"):
            q = c
            i += 1
            while i < n:
                if text[i] == '\\' and i + 1 < n:
                    i += 2
                    continue
                if text[i] == q:
                    i += 1
                    break
                if text[i] == '\n' and q == "'":
                    break
                i += 1
            continue
        if text.startswith('//', i):
            j = text.find('\n', i + 2)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = ' '
            i = j
            continue
        if text.startswith('/*', i):
            j = text.find('*/', i + 2)
            if j < 0:
                line = text.count('\n', 0, i) + 1
                errors.append(dict(error='UnterminatedComment', line=line, col=0))
                j = n
            else:
                j += 2
            for k in range(i, j):
                if out[k] != '\n':
                    out[k] = ' '
            i = j
            continue
        i += 1
    return ''.join(out), errors


def _parse_shader(entry, text):
    masked, errors = _mask_c_comments(text)
    if errors:
        e = errors[0]
        return dict(parsed=False, error=e['error'], line=e['line'], offset=e.get('col'), imports=[], dynamic=[],
                    truncated=False)
    reqs, dynamic = [], []
    depth, cut = 0, False
    for lineno, line in enumerate(masked.splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        m = re.match(r'#\s*(if|ifdef|ifndef|elif|else|endif)\b', s)
        if m:
            word = m.group(1)
            if word in ('if', 'ifdef', 'ifndef'):
                depth += 1
            elif word == 'endif':
                depth = max(0, depth - 1)
            continue
        m = re.match(r'#\s*include\s*(?:"([^"\n]{1,240})"|<([^>\n]{1,240})>|([A-Za-z_][\w.]{0,120}))', s)
        if not m:
            continue
        if len(reqs) >= MAX_IMPORTS:
            cut = True
            break
        col = line.find('#') + 1
        if m.group(1) is not None:
            reqs.append(dict(kind='include', module=m.group(1), quoted=True, angle=False, conditional=depth > 0,
                             lineno=lineno, col=col))
        elif m.group(2) is not None:
            reqs.append(dict(kind='include', module=m.group(2), quoted=False, angle=True, conditional=depth > 0,
                             lineno=lineno, col=col))
        else:
            if len(dynamic) < MAX_DYNAMIC:
                dynamic.append(dict(marker='include', literal=None, target_known=False, lineno=lineno, col=col,
                                    why='Macro/computed shader include is reported as a marker only; never resolved.'))
    return dict(parsed=True, error=None, line=None, offset=None, imports=reqs, dynamic=dynamic, truncated=cut)


def _parse_scene(entry, text):
    reqs, dynamic = [], []
    cut = False
    for m in re.finditer(r'\[ext_resource\b([^\]]*)\]', text):
        if len(reqs) >= MAX_IMPORTS:
            cut = True
            break
        attrs = dict((k.lower(), v) for k, v in re.findall(r'(\w+)\s*=\s*"((?:[^"\\]|\\.)*)"', m.group(1)))
        path = attrs.get('path', '')
        line = text.count('\n', 0, m.start()) + 1
        col = m.start() - (text.rfind('\n', 0, m.start()) + 1) + 1
        if not path:
            continue
        reqs.append(dict(kind='ext_resource', module=path, resource_type=attrs.get('type', ''),
                         resource_id=attrs.get('id', ''), lineno=line, col=col))
    return dict(parsed=True, error=None, line=None, offset=None, imports=reqs, dynamic=dynamic, truncated=cut)


def _literals(text, hash_comments=False):
    """Bounded string-literal extractor for local media declarations; tolerant of malformed input."""
    out = []
    n = len(text)
    i = 0
    while i < n and len(out) < MAX_LITERALS * 4:
        c = text[i]
        if c == '/' and i + 1 < n and text[i + 1] == '/':
            j = text.find('\n', i + 2)
            i = n if j < 0 else j
            continue
        if c == '/' and i + 1 < n and text[i + 1] == '*':
            j = text.find('*/', i + 2)
            i = n if j < 0 else j + 2
            continue
        if hash_comments and c == '#':
            j = text.find('\n', i + 1)
            i = n if j < 0 else j
            continue
        if c in ('"', "'", '`'):
            q = c
            triple = text.startswith(q * 3, i) and q != '`'
            start = i
            j = i + (3 if triple else 1)
            buf = []
            closed = False
            while j < n and len(buf) <= 260:
                if not triple and text[j] == '\\' and j + 1 < n:
                    buf.append(_UNESCAPE.get(text[j + 1], text[j + 1]))
                    j += 2
                    continue
                if triple and text.startswith(q * 3, j):
                    j += 3
                    closed = True
                    break
                if not triple and text[j] == q:
                    j += 1
                    closed = True
                    break
                if not triple and text[j] == '\n':
                    break
                buf.append(text[j])
                j += 1
            if closed:
                line = text.count('\n', 0, start) + 1
                col = start - (text.rfind('\n', 0, start) + 1) + 1
                out.append(((''.join(buf)), line, col))
                i = j
                continue
            i = j + 1 if j < n else n
            continue
        i += 1
    return out


_MEDIA_LITERAL = re.compile(r'^([^\s"\'<>|*?]{1,240})\.([A-Za-z0-9]{2,5})(?:[?#].*)?$')


def _parse_media(entry, text):
    ext = entry['ext']
    hash_comments = ext in ('gd', 'cfg', 'ini', 'toml', 'yaml', 'yml', 'properties', 'godot')
    reqs = []
    for raw, line, col in _literals(text, hash_comments=hash_comments):
        if len(reqs) >= MAX_IMPORTS:
            break
        value = raw.strip()
        if not value or len(value) > 260 or '://' in value and not value.startswith('res://'):
            continue
        m = _MEDIA_LITERAL.match(value)
        if not m:
            continue
        mext = m.group(2).lower()
        if mext not in MEDIA_EXTENSIONS:
            continue
        reqs.append(dict(kind='media', module=value, media_ext=mext,
                         media_type='audio' if mext in AUDIO_EXTENSIONS else 'video',
                         lineno=line, col=col))
    return dict(parsed=True, error=None, line=None, offset=None, imports=reqs,
                dynamic=[], truncated=len(reqs) >= MAX_IMPORTS)


# ---------------------------------------------------------------- indexes and resolution

def _lookup(recorded, cand, exts):
    if not cand:
        return None
    hit = recorded.get(_norm(cand))
    if hit and hit.get('ext') in exts:
        return hit
    return None


def _project_prefixes(recorded):
    out = sorted({posixpath.dirname(h['path']) for h in recorded.values()
                  if h['path'].rsplit('/', 1)[-1] == 'project.godot'})
    return [p + '/' if p else '' for p in out]


def _resolve_literal(raw, importer, recorded, exts, *, root_first=False, allow_godot=False):
    """Resolve one explicit literal path; returns (hit, via) or (None, failure_kind)."""
    text = _clean(raw).strip()
    if not text:
        return None, 'empty'
    if text.casefold().startswith('res://'):
        ref = text[6:]
        for cand in [ref] + [p + ref for p in _project_prefixes(recorded)]:
            hit = _lookup(recorded, posixpath.normpath(cand), exts)
            if hit:
                return hit, 'res'
        return None, 'missing'
    if text.startswith('/') or re.match(r'^[A-Za-z]:/', text) or text.startswith('//'):
        return None, 'absolute'
    clean = posixpath.normpath(text)
    cands = []
    if root_first:
        cands.append(('repo-root', clean))
    idir = posixpath.dirname(importer)
    if idir:
        cands.append(('importer-relative', posixpath.normpath(posixpath.join(idir, clean))))
    if not root_first:
        cands.append(('repo-root', clean))
    if allow_godot:
        for p in _project_prefixes(recorded):
            if p:
                cands.append(('project-root', posixpath.normpath(p + clean)))
    for via, cand in cands:
        if not cand or cand == '.' or cand == '..' or cand.startswith('../') or cand.startswith('/'):
            continue
        hit = _lookup(recorded, cand, exts)
        if hit:
            return hit, via
    return None, 'missing'


class _Out:
    """Bounded edge/unresolved collector for one importer file."""

    def __init__(self, lang, entry):
        self.lang, self.entry = lang, entry
        self.edges, self.unres_rows, self.cut = [], [], False

    def full(self):
        return len(self.edges) + len(self.unres_rows) >= MAX_IMPORTS

    def edge(self, kind, module, names, lineno, col, hit, relation, provenance, **extra):
        if self.full():
            self.cut = True
            return None
        row = dict(kind=kind, task=self.entry['task'], path=self.entry['path'], language=self.lang,
                   format=self.entry['ext'], module=module, names=list(names), level=0, lineno=lineno,
                   col=col, target=hit['path'], target_task=hit['task'],
                   target_module=extra.pop('target_module', hit['path']), relation=relation,
                   provenance=provenance, advisory=True, glob=False, alias=None, conditional=False,
                   stdlib=False)
        row.update(extra)
        self.edges.append(row)
        return row

    def unresolved(self, kind, module, names, lineno, col, why, relation, provenance, *,
                   stdlib=False, **extra):
        if self.full():
            self.cut = True
            return None
        row = dict(kind=kind, task=self.entry['task'], path=self.entry['path'], language=self.lang,
                   format=self.entry['ext'], module=module, names=list(names), level=0, lineno=lineno,
                   col=col, target=None, target_task=None, target_module=None, base_module=module,
                   relation=relation, provenance=provenance, advisory=True, glob=False, alias=None,
                   conditional=False, stdlib=bool(stdlib), angle=False, why=why)
        row.update(extra)
        self.unres_rows.append(row)
        return row


def _go_index(store, tasks, parsed):
    modules = []
    for path, tid, t in base._metadata_tasks(tasks, ('go.mod',)):
        if len(modules) >= 8:
            break
        text = base._staged_text(store, t)
        if not text:
            continue
        m = re.search(r'(?m)^\s*module\s+"?([^\s"]+)"?\s*$', text)
        if m:
            modules.append(dict(module=m.group(1).strip('"'), dir=posixpath.dirname(path), path=path))
    modules.sort(key=lambda x: (-len(x['module']), x['module'], x['path']))
    return dict(modules=modules)


def _resolve_go(entry, parsed, index, recorded, text):
    out = _Out('go', entry)
    modules = index.get('modules', []) if isinstance(index, dict) else []
    for req in parsed.get('imports', []):
        module, alias, lineno, col = req['module'], req.get('alias'), req.get('lineno'), req.get('col')
        hit, matched = None, None
        if module != 'C':
            for mod in modules:
                if module == mod['module'] or module.startswith(mod['module'] + '/'):
                    rel = module[len(mod['module']):].lstrip('/')
                    canddir = posixpath.normpath(posixpath.join(mod['dir'], rel)) if rel else (mod['dir'] or '.')
                    prefix = '' if canddir in ('', '.') else canddir + '/'
                    cands = sorted((h for h in recorded.values() if h['ext'] == 'go'
                                    and (h['path'].startswith(prefix) if prefix else True)),
                                   key=lambda h: (h['path'], h['task']))
                    if cands:
                        hit, matched = cands[0], mod
                        break
        if hit is not None:
            out.edge('import', module, [], lineno, col, hit, 'static import',
                     'Go import path resolved under recorded local go.mod module ' + matched['module'],
                     alias=alias, target_module=module)
            continue
        first = module.split('/', 1)[0]
        stdlib = bool(first) and '.' not in first and module != 'C'
        if module == 'C':
            why = 'Go cgo pseudo-package "C" is not linked; cgo is outside this bounded adapter.'
        elif stdlib:
            why = ('Go standard-library-looking import stays unresolved (name heuristic only; no Go '
                   'toolchain, module cache or network is used).')
        elif not modules:
            why = 'No recorded staged go.mod module metadata is available; this Go import cannot be resolved locally.'
        else:
            why = 'Go import does not match a recorded local go.mod module path and package directory.'
        out.unresolved('import', module, [], lineno, col, why, 'static import',
                       'Go import declaration', stdlib=stdlib, alias=alias)
    return out.edges, out.unres_rows, out.cut


def _csharp_index(store, tasks, parsed):
    namespaces, types = {}, {}
    for entry, p, info, text in parsed:
        for nsrow in p.get('namespaces', []):
            ns = nsrow['name'] if isinstance(nsrow, dict) else str(nsrow)
            lineno = nsrow.get('lineno') if isinstance(nsrow, dict) else None
            rows = namespaces.setdefault(ns, {})
            rows.setdefault(entry['task'], dict(task=entry['task'], path=entry['path'], lineno=lineno))
        for typ in p.get('types', []):
            ns = typ.get('namespace') or ''
            fqn = (ns + '.' + typ['name']) if ns else typ['name']
            rows = types.setdefault(fqn, {})
            rows.setdefault(entry['task'], dict(task=entry['task'], path=entry['path'], name=typ['name'],
                                                kind=typ.get('kind', 'type'), lineno=typ.get('lineno')))
    return dict(namespaces={k: sorted(v.values(), key=lambda r: (r['path'], r['task'])) for k, v in namespaces.items()},
                types={k: sorted(v.values(), key=lambda r: (r['path'], r['task'])) for k, v in types.items()})


def _csharp_stdlib(module):
    top = module.split('.', 1)[0]
    return module == 'System' or module.startswith('System.') or top in ('Microsoft', 'Windows', 'mscorlib', 'netstandard')


def _resolve_csharp(entry, parsed, index, recorded, text):
    out = _Out('csharp', entry)
    ext = entry['ext']
    if ext == 'csproj':
        for req in parsed.get('imports', []):
            raw, tag, kind, lineno, col = req['module'], req.get('tag', ''), req['kind'], req.get('lineno'), req.get('col')
            if raw.startswith('/') or re.match(r'^[A-Za-z]:[\\/]', raw) or raw.startswith('\\\\'):
                out.unresolved(kind, raw, [], lineno, col,
                               'Absolute Include path is outside the project and is not linked.',
                               'project/config reference', '.csproj <' + tag + ' Include>')
                continue
            clean = _clean(raw)
            cand = posixpath.normpath(posixpath.join(posixpath.dirname(entry['path']), clean)) \
                if posixpath.dirname(entry['path']) else posixpath.normpath(clean)
            exts = ('csproj',) if kind == 'project-reference' else None
            hit = _lookup(recorded, cand, exts) if exts else recorded.get(_norm(cand))
            if hit and (exts or hit.get('ext') in (CSHARP_EXTENSIONS + JAVA_EXTENSIONS + KOTLIN_EXTENSIONS
                                                   + GO_EXTENSIONS + SHADER_EXTENSIONS + SCENE_EXTENSIONS
                                                   + MEDIA_DECLARING_EXTENSIONS + MEDIA_EXTENSIONS + ('h', 'hpp', 'c', 'cpp', 'py', 'js', 'ts', 'json', 'md', 'txt', 'godot', 'gd'))):
                out.edge(kind, raw, [], lineno, col, hit,
                         'project reference' if kind == 'project-reference' else 'declared config include',
                         '.csproj <' + tag + ' Include> literal path', target_module=hit['path'])
            else:
                out.unresolved(kind, raw, [], lineno, col,
                               'No recorded task path matches this .csproj Include path relative to the project file.',
                               'project reference' if kind == 'project-reference' else 'declared config include',
                               '.csproj <' + tag + ' Include> literal path')
        return out.edges, out.unres_rows, out.cut
    namespaces = index.get('namespaces', {}) if isinstance(index, dict) else {}
    types = index.get('types', {}) if isinstance(index, dict) else {}
    for req in parsed.get('imports', []):
        module, alias, lineno, col = req['module'], req.get('alias'), req.get('lineno'), req.get('col')
        static, is_global, prov = bool(req.get('static')), bool(req.get('global_')), req.get('provenance', 'using directive')
        kind = 'using'
        if static:
            rows = types.get(module, [])
            if len(rows) == 1:
                hit = rows[0]
                out.edge(kind, module, ['*'], lineno, col,
                         dict(path=hit['path'], task=hit['task']), 'static using reference', prov,
                         glob=True, alias=alias, target_module=module, target_type=hit.get('name'))
                continue
            if len(rows) > 1:
                out.unresolved(kind, module, ['*'], lineno, col,
                               'Ambiguous: multiple recorded files declare this type (' + str(len(rows)) + '); not linked.',
                               'static using reference', prov, glob=True, alias=alias, candidates=[r['path'] for r in rows[:4]])
                continue
            stdlib = _csharp_stdlib(module)
            why = ('Local namespace/type was not found as a recorded type for using static; ambiguous or missing.'
                   if not stdlib else '.NET standard-library-looking namespace stays unresolved (heuristic only; no compiler/BCL index).')
            out.unresolved(kind, module, ['*'], lineno, col, why, 'static using reference', prov,
                           stdlib=stdlib, glob=True, alias=alias)
            continue
        # plain using namespace or alias target
        rows = namespaces.get(module, [])
        if rows:
            if len(rows) == 1:
                hit = rows[0]
                out.edge(kind, module, [], lineno, col, dict(path=hit['path'], task=hit['task']),
                         'using namespace reference', prov, alias=alias, target_module=module,
                         global_=is_global)
            else:
                out.unresolved(kind, module, [], lineno, col,
                               'Ambiguous: multiple recorded files declare namespace ' + module + ' (' + str(len(rows)) + '); not linked.',
                               'using namespace reference', prov, alias=alias, candidates=[r['path'] for r in rows[:4]])
            continue
        trows = types.get(module, [])
        if not static and trows:
            if len(trows) == 1:
                hit = trows[0]
                out.edge(kind, module, [], lineno, col, dict(path=hit['path'], task=hit['task']),
                         'using type reference', prov, alias=alias, target_module=module, global_=is_global)
            else:
                out.unresolved(kind, module, [], lineno, col,
                               'Ambiguous: multiple recorded files declare type ' + module + ' (' + str(len(trows)) + '); not linked.',
                               'using type reference', prov, alias=alias, candidates=[r['path'] for r in trows[:4]])
            continue
        stdlib = _csharp_stdlib(module)
        why = ('.NET standard-library-looking namespace stays unresolved (name heuristic only; no BCL/compiler index).'
               if stdlib else 'No recorded local C# namespace/type declaration matches this using directive; external or generated namespaces are not resolved.')
        out.unresolved(kind, module, [], lineno, col, why, 'using reference', prov, stdlib=stdlib, alias=alias)
    return out.edges, out.unres_rows, out.cut


def _jvm_index(store, tasks, parsed):
    symbols, packages = {}, {}
    for entry, p, info, text in parsed:
        pkg = p.get('package') or ''
        for d in p.get('declarations', []):
            fqn = (pkg + '.' + d['name']) if pkg else d['name']
            row = dict(task=entry['task'], path=entry['path'], name=d['name'], kind=d.get('kind', 'type'),
                       lineno=d.get('lineno'), package=pkg, fqn=fqn)
            rows = symbols.setdefault(fqn, {})
            rows.setdefault((entry['task'], d['name']), row)
        if pkg:
            packages.setdefault(pkg, {})[entry['task']] = dict(task=entry['task'], path=entry['path'], package=pkg)
    return dict(symbols={k: sorted(v.values(), key=lambda r: (r['path'], r['task'], r['lineno'] or 0))
                         for k, v in symbols.items()},
                packages={k: sorted(v.values(), key=lambda r: (r['path'], r['task'])) for k, v in packages.items()})


def _jvm_stdlib(module, lang):
    prefixes = ('java.', 'javax.', 'jdk.', 'sun.', 'com.sun.')
    if lang == 'kotlin':
        prefixes = prefixes + ('kotlin.', 'kotlinx.')
    return any(module == p[:-1] or module.startswith(p) for p in prefixes)


def _resolve_jvm(entry, parsed, index, recorded, text):
    lang = entry['lang']
    out = _Out(lang, entry)
    symbols = index.get('symbols', {}) if isinstance(index, dict) else {}
    packages = index.get('packages', {}) if isinstance(index, dict) else {}

    def symbol_rows(fqn):
        return symbols.get(fqn, [])

    for req in parsed.get('imports', []):
        module, glob, alias = req['module'], bool(req.get('glob')), req.get('alias')
        lineno, col = req.get('lineno'), req.get('col')
        kind = req.get('kind', 'import')
        static = bool(req.get('static'))
        prov = req.get('provenance', 'JVM import')
        relation = 'static import' if kind == 'static-import' else 'static import'
        if glob:
            rows = packages.get(module, [])
            if len(rows) == 1:
                hit = rows[0]
                out.edge(kind, module, ['*'], lineno, col, hit, relation, prov, glob=True, alias=alias,
                         target_module=module, static=static)
            elif len(rows) > 1:
                out.unresolved(kind, module, ['*'], lineno, col,
                               'Ambiguous: package ' + module + ' has ' + str(len(rows)) + ' recorded files; wildcard import is not linked.',
                               relation, prov, glob=True, alias=alias, candidates=[r['path'] for r in rows[:4]])
            else:
                stdlib = _jvm_stdlib(module, lang)
                why = ('Standard-library-looking wildcard import stays unresolved (name heuristic only; no JDK/classpath index).'
                       if stdlib else 'No recorded local package declaration matches this wildcard import.')
                out.unresolved(kind, module, ['*'], lineno, col, why, relation, prov, glob=True, alias=alias,
                               stdlib=stdlib)
            continue
        rows = symbol_rows(module)
        if rows:
            if len(rows) == 1:
                hit = rows[0]
                out.edge(kind, module, [], lineno, col, hit, relation, prov, glob=False, alias=alias,
                         target_module=module, static=static)
            else:
                out.unresolved(kind, module, [], lineno, col,
                               'Ambiguous: multiple recorded declarations match ' + module + ' (' + str(len(rows)) + '); not linked.',
                               relation, prov, glob=False, alias=alias, candidates=[r['path'] for r in rows[:4]])
            continue
        # member/nested prefix hint: longest declared type prefix, trailing segments become names
        parts = module.split('.')
        hit, hit_len = None, 0
        for k in range(len(parts) - 1, 0, -1):
            prefix = '.'.join(parts[:k])
            cand = symbol_rows(prefix)
            if len(cand) == 1:
                hit, hit_len = cand[0], k
                break
            if len(cand) > 1:
                out.unresolved(kind, module, parts[k:], lineno, col,
                               'Ambiguous: multiple recorded declarations match owner ' + prefix + ' (' + str(len(cand)) + '); not linked.',
                               relation, prov, glob=False, alias=alias, candidates=[r['path'] for r in cand[:4]])
                hit = None
                hit_len = -1
                break
        if hit_len > 0:
            out.edge(kind, module, parts[hit_len:], lineno, col, hit, relation, prov, glob=False, alias=alias,
                     target_module='.'.join(parts[:hit_len]), static=static)
            continue
        if hit_len == -1:
            continue
        stdlib = _jvm_stdlib(module, lang)
        if stdlib:
            why = ('Standard-library-looking import stays unresolved (name heuristic only; no JDK/Kotlin runtime or classpath index).')
        elif any(module == p or module.startswith(p + '.') for p in packages):
            why = 'A recorded local package prefix exists but no recorded declaration matches this explicit import; generated/missing types stay unresolved.'
        else:
            why = 'No recorded local package/type declaration matches this import; external, generated or missing types are not resolved.'
        out.unresolved(kind, module, [], lineno, col, why, relation, prov, stdlib=stdlib, alias=alias,
                       static=static)
    return out.edges, out.unres_rows, out.cut


def _resolve_shader(entry, parsed, index, recorded, text):
    out = _Out('shader', entry)
    for req in parsed.get('imports', []):
        module, cond, lineno, col = req['module'], bool(req.get('conditional')), req.get('lineno'), req.get('col')
        if req.get('angle'):
            out.unresolved('include', module, [], lineno, col,
                           'Angle-bracket shader include stays unresolved (no compiler/engine include path or built-in header index).',
                           'shader include', '#include <' + module + '>', angle=True, conditional=cond)
            continue
        hit, via = _resolve_literal(module, entry['path'], recorded, SHADER_EXTENSIONS)
        if hit:
            out.edge('include', module, [], lineno, col, hit, 'shader include',
                     'explicit shader #include quoted literal (' + via + ')', conditional=cond,
                     target_module=hit['path'], via=via)
        else:
            out.unresolved('include', module, [], lineno, col,
                           'No recorded shader task path matches this quoted #include literal (' + via + ').',
                           'shader include', 'explicit shader #include quoted literal', conditional=cond)
    return out.edges, out.unres_rows, out.cut


def _resolve_scene(entry, parsed, index, recorded, text):
    out = _Out('scene', entry)
    for req in parsed.get('imports', []):
        raw, lineno, col = req['module'], req.get('lineno'), req.get('col')
        rtype, rid = req.get('resource_type', ''), req.get('resource_id', '')
        if not raw.casefold().startswith('res://'):
            out.unresolved('ext_resource', raw, [], lineno, col,
                           'ext_resource path is not a literal res:// project reference; not linked.',
                           'scene/resource ext_resource reference', '[ext_resource] non-res path')
            continue
        hit, via = _resolve_literal(raw, entry['path'], recorded,
                                    tuple(dict.fromkeys(SHADER_EXTENSIONS + SCENE_EXTENSIONS + ('gd', 'cs', 'png', 'jpg', 'jpeg', 'webp', 'svg', 'wav', 'ogg', 'mp3', 'mp4', 'webm', 'json', 'tres', 'tscn', 'res', 'tres', 'ttf', 'otf', 'woff', 'woff2', 'glb', 'import', 'gdshader', 'gdshaderinc'))),
                                    allow_godot=True)
        if not hit:
            # recorded extension set is broad but bounded to whatever is actually recorded
            ref = raw[6:]
            for cand in [ref] + [p + ref for p in _project_prefixes(recorded)]:
                hit = recorded.get(_norm(posixpath.normpath(cand)))
                if hit:
                    via = 'res'
                    break
        if hit:
            out.edge('ext_resource', raw, [], lineno, col, hit, 'scene/resource ext_resource reference',
                     '[ext_resource' + (' type=' + rtype if rtype else '') + (' id=' + rid if rid else '') + '] literal path (' + str(via) + ')',
                     target_module=hit['path'], resource_type=rtype, resource_id=rid, via=via)
        else:
            out.unresolved('ext_resource', raw, [], lineno, col,
                           'No recorded task path matches this literal ext_resource res:// target.', 
                           'scene/resource ext_resource reference', '[ext_resource] literal path')
    return out.edges, out.unres_rows, out.cut


def _resolve_media(entry, parsed, index, recorded, text):
    out = _Out('media', entry)
    targets = tuple(dict.fromkeys(MEDIA_EXTENSIONS + MEDIA_DECLARING_EXTENSIONS + SHADER_EXTENSIONS
                                  + SCENE_EXTENSIONS + ('gd', 'cs', 'ts', 'tsx', 'js', 'jsx', 'go', 'java', 'kt',
                                                        'kts', 'h', 'hpp', 'c', 'cpp', 'png', 'jpg', 'jpeg',
                                                        'webp', 'svg', 'ttf', 'otf', 'json', 'txt', 'md')))
    for req in parsed.get('imports', []):
        raw, lineno, col = req['module'], req.get('lineno'), req.get('col')
        mext, mtype = req.get('media_ext', ''), req.get('media_type', 'media')
        prov = 'literal audio/video path declared in .' + entry['ext']
        hit, via = _resolve_literal(raw, entry['path'], recorded, targets, allow_godot=True,
                                   root_first=raw.casefold().startswith('res://'))
        if hit:
            out.edge('media', raw, [], lineno, col, hit, 'media reference', prov,
                     target_module=hit['path'], media_type=mtype, media_ext=mext, via=via)
        else:
            why = ('Absolute local media path is outside the project and is not linked.' if via == 'absolute'
                   else 'No recorded task path matches this literal audio/video path declaration.')
            out.unresolved('media', raw, [], lineno, col, why, 'media reference', prov,
                           media_type=mtype, media_ext=mext, via=via)
    return out.edges, out.unres_rows, out.cut


# ---------------------------------------------------------------- driver and public API

_CONFIG = {
    'go': dict(exts=GO_EXTENSIONS, formats=GO_EXTENSIONS, label='Go', parse=_parse_go, index=_go_index,
               resolve=_resolve_go, parser='bounded lexical Go scanner (no Go toolchain, go.work, replace, build tags, package cache or execution)',
               note='Static Go literal import paths and recorded go.mod module roots only; advisory hints, never execution dependencies.'),
    'csharp': dict(exts=CSHARP_EXTENSIONS, formats=CSHARP_EXTENSIONS, label='C#/.NET', parse=_parse_csharp,
                   index=_csharp_index, resolve=_resolve_csharp,
                   parser='bounded lexical C# scanner plus literal .csproj Include regex (no Roslyn, MSBuild evaluation, NuGet or compiler)',
                   note='Static C# using directives and literal .csproj references only; advisory hints, never execution dependencies.'),
    'java': dict(exts=JAVA_EXTENSIONS, formats=JAVA_EXTENSIONS, label='Java', parse=lambda e, t: _parse_jvm(e, t, 'java'),
                 index=_jvm_index, resolve=_resolve_jvm,
                 parser='bounded lexical Java scanner (no javac, JDK/classpath, Gradle/Maven or bytecode index)',
                 note='Static Java package/import declarations only; advisory hints, never execution dependencies.'),
    'kotlin': dict(exts=KOTLIN_EXTENSIONS, formats=KOTLIN_EXTENSIONS, label='Kotlin', parse=lambda e, t: _parse_jvm(e, t, 'kotlin'),
                   index=_jvm_index, resolve=_resolve_jvm,
                   parser='bounded lexical Kotlin scanner (no kotlinc, Gradle/Maven, classpath or bytecode index)',
                   note='Static Kotlin package/import declarations only; advisory hints, never execution dependencies.'),
    'shader': dict(exts=SHADER_EXTENSIONS, formats=SHADER_EXTENSIONS, label='Shader', parse=_parse_shader,
                   index=lambda store, tasks, parsed: None, resolve=_resolve_shader,
                   parser='bounded lexical shader #include scanner (no compiler, preprocessor, include-path or built-in header lookup)',
                   note='Static explicit shader #include literals only; advisory hints, never execution dependencies.'),
    'scene': dict(exts=SCENE_EXTENSIONS, formats=SCENE_EXTENSIONS, label='Godot scene/resource', parse=_parse_scene,
                  index=lambda store, tasks, parsed: None, resolve=_resolve_scene,
                  parser='bounded literal [ext_resource] text-resource scanner (no Godot engine, UID or binary resource reader)',
                  note='Static Godot .tscn/.tres ext_resource res:// literals only; advisory hints, never execution dependencies.'),
    'media': dict(exts=tuple(dict.fromkeys(MEDIA_EXTENSIONS + MEDIA_DECLARING_EXTENSIONS)),
                  formats=MEDIA_EXTENSIONS, label='Media reference', parse=_parse_media,
                  index=lambda store, tasks, parsed: None, resolve=_resolve_media,
                  parser='bounded literal audio/video path extractor from recorded project text/config/source (no media engine, codec, runtime resolver or file read outside the object store)',
                  note='Static explicit audio/video path literals only; advisory hints, never execution dependencies or playback.'),
}


def _run(store, s, lang):
    if s is None and isinstance(store, dict):
        store, s = None, store
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    cfg = _CONFIG[lang]
    tasks = s.get('tasks') if isinstance(s.get('tasks'), dict) else {}
    entries = []
    for tid in sorted(tasks):
        t = tasks[tid]
        if not isinstance(t, dict):
            continue
        path = _clean(t.get('path') or '')
        ext = _ext(path)
        if ext in cfg['exts']:
            entries.append(dict(task=tid, path=path, raw_path=t.get('path'), ext=ext, stage=t.get('stage'), lang=lang))
    recorded = base._recorded_paths(tasks, casefold=True)
    inspected = store is not None
    result = dict(kind=lang + '_imports', language=lang, inspected=inspected, parser=cfg['parser'],
                  formats=['.' + e for e in cfg['formats']], max_bytes=MAX_BYTES, imports=[], imported_by=[],
                  unresolved=[], dynamic=[], errors=[], missing_source=[], truncated=[], unsupported=[],
                  files={}, note=cfg['note'] if inspected else
                  'Object store not supplied: staged ' + cfg['label'] + ' source was not scanned. ' + cfg['note'])
    parsed_entries = []
    for entry in entries:
        tid, rawpath, path = entry['task'], entry['raw_path'], entry['path']
        info = dict(task=tid, path=rawpath, format=entry['ext'], language=lang, inspected=inspected,
                    parsed=False, error=None, line=None, bytes=None, truncated=False, missing_source=False,
                    imports=[], unresolved=[], dynamic=[])
        result['files'][tid] = info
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
                                         why='Recorded staged ' + cfg['label'] + ' source could not be read from the object store ('
                                             + type(exc).__name__ + '); no imports are claimed.'))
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
                                            why='Staged ' + cfg['label'] + ' source exceeds the static scan bound; not parsed.'))
            continue
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError as exc:
            info['error'] = 'UnicodeDecodeError'
            result['errors'].append(dict(task=tid, path=rawpath, error='UnicodeDecodeError', line=None,
                                         why='Staged ' + cfg['label'] + ' source is not valid UTF-8; not parsed (offset '
                                             + str(getattr(exc, 'start', '?')) + ').'))
            continue
        parsed = cfg['parse'](entry, text)
        info.update(parsed=parsed.get('parsed', False), error=parsed.get('error'), line=parsed.get('line'))
        if parsed.get('truncated'):
            info['truncated'] = True
            result['truncated'].append(dict(task=tid, path=rawpath,
                                            why='Import, literal, token or line count exceeds the static scan bound; extra entries are not listed.'))
        if not parsed.get('parsed'):
            result['errors'].append(dict(task=tid, path=rawpath, error=parsed.get('error') or 'ScanError',
                                         line=parsed.get('line'), offset=parsed.get('offset'),
                                         why='Static ' + cfg['label'] + ' scan failed; no imports are claimed for this source.'))
            continue
        parsed_entries.append((entry, parsed, info, text))
    index = cfg['index'](store, tasks, parsed_entries) if inspected and parsed_entries else None
    total_literals = 0
    for entry, parsed, info, text in parsed_entries:
        edges, unresolved, cut = cfg['resolve'](entry, parsed, index, recorded, text)
        if cut and not parsed.get('truncated'):
            info['truncated'] = True
            result['truncated'].append(dict(task=entry['task'], path=entry['raw_path'],
                                            why='Resolved/unresolved reference count exceeds the static scan bound; extra entries are not listed.'))
        dyn = []
        for d in parsed.get('dynamic', []):
            total_literals += 1
            dyn.append(dict(d, task=entry['task'], path=entry['raw_path'], language=lang, format=entry['ext']))
        info['imports'], info['unresolved'], info['dynamic'] = edges, unresolved, dyn
        result['imports'].extend(edges)
        result['unresolved'].extend(unresolved)
        result['dynamic'].extend(dyn)
        info['imports'] = edges
    result['imports'] = sorted(result['imports'], key=lambda e: (e['task'], e.get('lineno') or 0, e.get('module') or '', e.get('target') or ''))
    result['imported_by'] = sorted((dict(e) for e in result['imports']), key=lambda e: (e.get('target') or '', e['task'], e.get('lineno') or 0, e.get('module') or ''))
    result['unresolved'] = sorted(result['unresolved'], key=lambda e: (e['task'], e.get('lineno') or 0, e.get('module') or '', e.get('why') or ''))
    result['dynamic'] = sorted(result['dynamic'], key=lambda e: (e['task'], e.get('lineno') or 0, e.get('marker') or ''))
    result['errors'] = sorted(result['errors'], key=lambda e: (e['task'], e.get('line') or 0))
    result['missing_source'] = sorted(result['missing_source'], key=lambda e: (e['task'], e.get('path') or ''))
    result['truncated'] = sorted(result['truncated'], key=lambda e: (e['task'], e.get('path') or ''))
    return result


def go_imports(store=None, s=None):
    """Bounded static Go imports for one snapshot (read only)."""
    return _run(store, s, 'go')


def csharp_imports(store=None, s=None):
    """Bounded static C# using directives and .csproj literal references (read only)."""
    return _run(store, s, 'csharp')


def java_imports(store=None, s=None):
    """Bounded static Java package/import declarations for one snapshot (read only)."""
    return _run(store, s, 'java')


def kotlin_imports(store=None, s=None):
    """Bounded static Kotlin package/import declarations for one snapshot (read only)."""
    return _run(store, s, 'kotlin')


def shader_imports(store=None, s=None):
    """Bounded static literal shader #includes for one snapshot (read only)."""
    return _run(store, s, 'shader')


def scene_imports(store=None, s=None):
    """Bounded static Godot text scene/resource ext_resource literals (read only)."""
    return _run(store, s, 'scene')


def media_imports(store=None, s=None):
    """Bounded static literal audio/video path declarations (read only)."""
    return _run(store, s, 'media')


def _lang_kind(lang):
    return {'go': go_imports, 'csharp': csharp_imports, 'java': java_imports, 'kotlin': kotlin_imports,
            'shader': shader_imports, 'scene': scene_imports, 'media': media_imports}[lang]


def _family_links(store, s, path, lang, scan=None):
    cfg = _CONFIG[lang]
    require(isinstance(path, str) and 0 < len(path) <= 400, 'Supply a project path')
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    clean = _clean(path)
    want, ext = _norm(clean), _ext(clean)
    if lang == 'media':
        supported = ext in MEDIA_EXTENSIONS or ext in MEDIA_DECLARING_EXTENSIONS
    else:
        supported = ext in cfg['exts']
    base_note = cfg['note']
    base = dict(kind=lang + '_links', language=lang, link_kind='extended_source_links', path=path,
                format=ext or 'no extension', supported=supported, formats=['.' + e for e in cfg['formats']],
                inspected=False, parsed=False, owners=[], imports=[], imported_by=[], unresolved=[],
                dynamic=[], errors=[], missing_source=[], truncated=[], files=[], note=base_note)
    if not supported:
        base['note'] = (cfg['label'] + ' static links support ' + ', '.join('.' + e for e in cfg['formats'])
                        + ' here; ' + ('.' + ext if ext else 'no extension') + ' is unsupported by this bounded adapter. ' + base_note)
        return base
    if store is None:
        base['note'] = 'Object store not supplied: staged ' + cfg['label'] + ' source was not scanned. ' + base_note
        return base
    scan = scan if isinstance(scan, dict) else _lang_kind(lang)(store, s)
    tasks = s.get('tasks') if isinstance(s.get('tasks'), dict) else {}
    if lang == 'media':
        owner_exts = MEDIA_DECLARING_EXTENSIONS
    else:
        owner_exts = cfg['exts']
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
    return base


def go_links(store, s, path, scan=None):
    return _family_links(store, s, path, 'go', scan)


def csharp_links(store, s, path, scan=None):
    return _family_links(store, s, path, 'csharp', scan)


def java_links(store, s, path, scan=None):
    return _family_links(store, s, path, 'java', scan)


def kotlin_links(store, s, path, scan=None):
    return _family_links(store, s, path, 'kotlin', scan)


def shader_links(store, s, path, scan=None):
    return _family_links(store, s, path, 'shader', scan)


def scene_links(store, s, path, scan=None):
    return _family_links(store, s, path, 'scene', scan)


def media_links(store, s, path, scan=None):
    return _family_links(store, s, path, 'media', scan)


def extended_links(store, s, path):
    """Per-language extended link views for one path plus an aggregate summary (read only)."""
    scans = {lang: _lang_kind(lang)(store, s) for lang in LANGUAGES}
    views = {lang: _family_links(store, s, path, lang, scan=scans[lang]) for lang in LANGUAGES}
    views['extended'] = dict(
        kind='extended_links', path=path, languages=list(LANGUAGES), inspected=bool(store is not None),
        counts={lang: dict(imports=len(views[lang]['imports']), imported_by=len(views[lang]['imported_by']),
                          unresolved=len(views[lang]['unresolved']), dynamic=len(views[lang]['dynamic']),
                          errors=len(views[lang]['errors']))
                for lang in LANGUAGES},
        note='Additive extended static links (Go, C#/.NET, Java/Kotlin, shader, Godot scene, media); '
             'all advisory hints only, never scheduling/verification authority.')
    return views


def source_imports(store=None, s=None):
    """Aggregate bounded extended edges across all seven extended adapters (uniform rows)."""
    if s is None and isinstance(store, dict):
        store, s = None, store
    require(isinstance(s, dict), 'Supply a ledger snapshot')
    result = dict(kind='source_extended_imports', inspected=store is not None, languages=list(LANGUAGES),
                  formats=['.' + e for e in ALL_EXTENSIONS], max_bytes=MAX_BYTES,
                  parser='bounded static extended scanners: Go/C#/Java/Kotlin lexical tokenizers, shader '
                         '#include literals, Godot ext_resource literals and local media path literals; no '
                         'source is imported, executed, compiled, linked, dependency-resolved or resolved via '
                         'a language server, package manager or network',
                  imports=[], imported_by=[], unresolved=[], dynamic=[], errors=[], missing_source=[],
                  truncated=[], unsupported=[], by_language={}, counts={},
                  note='Extended static source-reference hints only (Go, C#/.NET, Java/Kotlin, shader, Godot '
                       'scene/resource, local media); never execution/runtime dependencies or authority.')
    for lang in LANGUAGES:
        scan = _lang_kind(lang)(store, s)
        for key in ('imports', 'imported_by', 'unresolved', 'dynamic', 'errors', 'missing_source', 'truncated', 'unsupported'):
            result[key].extend(dict(e) for e in scan.get(key, []))
        result['by_language'][lang] = dict(
            inspected=bool(scan.get('inspected')), files=len(scan.get('files', {})),
            imports=len(scan.get('imports', [])), unresolved=len(scan.get('unresolved', [])),
            dynamic=len(scan.get('dynamic', [])), errors=len(scan.get('errors', [])),
            missing_source=len(scan.get('missing_source', [])), truncated=len(scan.get('truncated', [])))
    order = {name: i for i, name in enumerate(LANGUAGES)}
    result['imports'] = sorted(result['imports'], key=lambda e: (order.get(e.get('language'), 99), e['task'],
                                                                 e.get('lineno') or 0, e.get('module') or '',
                                                                 e.get('target') or ''))
    result['imported_by'] = sorted((dict(e) for e in result['imports']),
                                   key=lambda e: (order.get(e.get('language'), 99), e.get('target') or '',
                                                  e['task'], e.get('lineno') or 0, e.get('module') or ''))
    result['unresolved'] = sorted(result['unresolved'], key=lambda e: (order.get(e.get('language'), 99), e['task'],
                                                                        e.get('lineno') or 0, e.get('module') or ''))
    result['dynamic'] = sorted(result['dynamic'], key=lambda e: (order.get(e.get('language'), 99), e['task'],
                                                                  e.get('lineno') or 0, e.get('marker') or ''))
    result['errors'] = sorted(result['errors'], key=lambda e: (order.get(e.get('language'), 99), e['task'], e.get('line') or 0))
    for key in ('missing_source', 'truncated', 'unsupported'):
        result[key] = sorted(result[key], key=lambda e: (order.get(e.get('language'), 99), e['task']))
    keys = ('imports', 'imported_by', 'unresolved', 'dynamic', 'errors', 'missing_source', 'truncated', 'unsupported')
    result['counts'] = {key: len(result[key]) for key in keys}
    return result


def all_imports(store=None, s=None):
    """Alias for source_imports()."""
    return source_imports(store, s)
