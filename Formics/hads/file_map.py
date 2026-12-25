"""Read-only file relationships. Observed references never grant dispatch authority.

file_links()/detail_lines() add labelled, read-only facts for one project path: owning tasks,
recorded verification fields, scheduler dependencies, design citations and live text mentions,
literal Godot res:// source references, static Python import hints (see source_index.py), missing
source, unresolved links, unsupported formats, memory evidence (non-global records only as opaque
handles) and linked media jobs. Design mentions are text matches only; citations are recorded
references; source links are static hints, never execution dependencies or authority."""
import re
from . import design, source_extended, source_index
from .layout import root

REFERENCE = re.compile(r"""["']res://([^"'\r\n]{1,240})["']""")
SCANNED = ('gd', 'tscn', 'tres', 'godot')
SCAN_BYTES = 1_500_000
DYNAMIC = ('Dynamic targets (constructed paths, load variables or runtime code) are not detected. '
           'Only recorded literal res:// references in staged source are checked.')


def relationships(s,store):
    tasks=s['tasks']
    paths={t['path']:k for k,t in tasks.items()}
    out={k:dict(planned=[],required_by=[],references=[],used_by=[],unknown=[]) for k in tasks}
    projects=[path[:-len('project.godot')] for path in paths if path.split('/')[-1]=='project.godot']
    prefix=root(s)
    for k,t in tasks.items():
        for dep in dict.fromkeys(t.get('deps',[])+t.get('children',[])):
            if dep in tasks:
                out[k]['planned'].append(tasks[dep]['path'])
                out[dep]['required_by'].append(t['path'])
        if not t['path'].endswith(('.gd','.tscn','.tres','.godot')) or not t.get('stage'):
            continue
        try:
            text=store.get(t['stage'])[:SCAN_BYTES].decode('utf8')
        except (ValueError,OSError,UnicodeError):
            out[k]['unknown'].append('Source unavailable')
            continue
        base=max((p for p in projects if t['path'].startswith(p)),key=len,default=prefix+'/' if prefix else '')
        for ref in sorted(set(REFERENCE.findall(text)))[:128]:
            path=base+ref
            if path in paths:
                out[k]['references'].append(path)
                out[paths[path]]['used_by'].append(t['path'])
            else:
                out[k]['unknown'].append('res://'+ref)
    return out


def visible(tasks,query,status):
    matches=set()
    for key,t in tasks.items():
        if status!='All' and status!=t['status']:
            continue
        if query.casefold() not in (key+' '+t['path']+' '+(t.get('department') or {}).get('name','')).casefold():
            continue
        while key in tasks and key not in matches:
            matches.add(key)
            key=tasks[key].get('parent')
    return matches


# ---------------------------------------------------------------- file detail facts

def _norm(path):
    return path.replace('\\', '/').casefold()


def _ext(path):
    return path.rsplit('.', 1)[-1].lower() if '.' in path.rsplit('/', 1)[-1] else ''


def file_links(store, s, path):
    """Verified, labelled facts about one recorded project path. Read only; never proves absence.

    store may be None for a state-only view; source references and design text mentions are then
    reported as not inspected."""
    from .context import handle
    from .workspace import require
    require(isinstance(path, str) and 0 < len(path) <= 400, 'Supply a project path')
    want = _norm(path)
    stem = want.rsplit('/', 1)[-1]
    tasks = {k: t for k, t in (s.get('tasks') or {}).items() if isinstance(t, dict)}
    owners = [t for t in tasks.values() if _norm(t.get('path', '')) == want]
    owner_ids = {t['id'] for t in owners}
    by_path = {_norm(t.get('path', '')): t for t in tasks.values()}
    live = design.current(s)
    language_links = {}
    for name, function, kind, formats in (
            ('python', source_index.python_links, 'python_links', ['.py']),
            ('javascript', source_index.javascript_links, 'javascript_links',
             ['.' + e for e in source_index.JAVASCRIPT_EXTENSIONS + ('json',)]),
            ('rust', source_index.rust_links, 'rust_links', ['.rs']),
            ('c', source_index.c_links, 'c_links', ['.' + e for e in source_index.C_EXTENSIONS])):
        try:
            language_links[name] = function(store, s, path)
        except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            language_links[name] = dict(
                kind=kind, path=path, language=name, supported=None, inspected=False,
                format=_ext(path), formats=formats, imports=[], imported_by=[], unresolved=[],
                dynamic=[], errors=[], missing_source=[], truncated=[], files=[],
                error=type(exc).__name__,
                note=source_index.LANGUAGE_LABELS[name] + ' source facts unavailable ('
                     + type(exc).__name__ + ').')
    python = language_links['python']
    javascript = language_links['javascript']
    rust = language_links['rust']
    c = language_links['c']
    extended_error = None
    try:
        extended_links = source_extended.extended_links(store, s, path)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        extended_error = type(exc).__name__
        extended_links = {name: dict(
            kind=name + '_links', language=name, link_kind='extended_source_links', path=path,
            format=_ext(path), supported=None, inspected=False, owners=[], imports=[], imported_by=[],
            unresolved=[], dynamic=[], errors=[], missing_source=[], truncated=[], files=[],
            error=extended_error,
            note=source_extended.LANGUAGE_LABELS[name] + ' extended source facts unavailable ('
                 + extended_error + ').') for name in source_extended.LANGUAGES}
        extended_links['extended'] = dict(kind='extended_links', path=path,
                                          languages=list(source_extended.LANGUAGES), inspected=False,
                                          counts={}, error=extended_error,
                                          note='Extended source facts unavailable (' + extended_error + ').')
    go = extended_links['go']
    csharp = extended_links['csharp']
    java = extended_links['java']
    kotlin = extended_links['kotlin']
    shader = extended_links['shader']
    scene = extended_links['scene']
    media_refs = extended_links['media']
    extended_summary = extended_links['extended']
    inspected = store is not None
    links = {}
    source_error = None
    if inspected and any(t.get('stage') and _ext(t.get('path', '')) in SCANNED for t in tasks.values()):
        try:
            links = relationships(s, store)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            source_error = type(exc).__name__

    owning = [dict(task=t['id'], path=t.get('path'), state=t.get('status', ''), role=t.get('role', ''),
                   attempts=t.get('attempt', 0), stage_recorded=bool(t.get('stage')),
                   prior_stage_recorded=bool(t.get('prior_stage')),
                   checks_recorded=len(t.get('checks') or []), checks_failed=bool(t.get('checks_failed')),
                   reason=(t.get('reason') or '')[:160]) for t in owners]
    verification = []
    for t in owners:
        report = t.get('integration_test') if isinstance(t.get('integration_test'), dict) else None
        verification.append(dict(
            task=t['id'], state=t.get('status', ''), accepted=bool(t.get('status') == 'verified'),
            stage_recorded=bool(t.get('stage')), prior_stage_recorded=bool(t.get('prior_stage')),
            checks_recorded=len(t.get('checks') or []), checks_failed=bool(t.get('checks_failed')),
            recorded_tests_passed=(report or {}).get('passed'),
            note='Recorded ledger fields only; not a fresh check, run or playability result.'))

    depends, required_by, helpers, parents = [], [], [], []
    for owner in owners:
        for dep in dict.fromkeys(owner.get('deps') or []):
            target = tasks.get(dep)
            if target:
                depends.append(dict(task=owner['id'], depends_on=dep, path=target.get('path'),
                                    state=target.get('status', '')))
        for child in owner.get('children') or []:
            target = tasks.get(child)
            if target:
                helpers.append(dict(task=owner['id'], helper=child, path=target.get('path'),
                                    state=target.get('status', '')))
        parent = tasks.get(owner.get('parent') or '')
        if parent:
            parents.append(dict(task=owner['id'], parent=parent['id'], path=parent.get('path'),
                                state=parent.get('status', '')))
    for k, t in tasks.items():
        if k in owner_ids:
            continue
        if owner_ids & set(t.get('deps') or []):
            required_by.append(dict(task=k, path=t.get('path'), state=t.get('status', ''),
                                    why='depends on the owning task'))
        elif owner_ids & set(t.get('children') or []):
            required_by.append(dict(task=k, path=t.get('path'), state=t.get('status', ''),
                                    why='helper of the owning task'))
        elif (t.get('parent') or '') in owner_ids:
            required_by.append(dict(task=k, path=t.get('path'), state=t.get('status', ''),
                                    why='parent of the owning task'))

    source = dict(
        inspected=bool(inspected and source_error is None),
        scanner='Godot literal res:// references in the first %d UTF-8 bytes of recorded staged source' % SCAN_BYTES,
        formats=['.' + x for x in SCANNED], format=_ext(path), error=source_error,
        references=[], referenced_by=[], unresolved=[], missing_source=[], unsupported=[],
        dynamic=DYNAMIC)
    if source_error is not None:
        source['note'] = 'Source references could not be inspected (' + source_error + ').'
    elif not inspected:
        source['note'] = ('Object store not supplied: source references, referenced-by links and design text '
                          'mentions were not inspected.')
    for owner in owners:
        ext = _ext(owner.get('path', ''))
        if ext in SCANNED:
            if not owner.get('stage'):
                source['missing_source'].append(dict(task=owner['id'], path=owner.get('path'),
                                                     why='No recorded staged source for this task.'))
        elif ext not in source_index.ALL_EXTENSIONS and ext not in source_extended.ALL_EXTENSIONS:
            source['unsupported'].append(dict(task=owner['id'], path=owner.get('path'),
                                              format=ext or 'no extension',
                                              why='Not parsed by the built-in Godot, Python, JavaScript/TypeScript, '
                                                  'Rust, C/C++, Go, C#/.NET, Java/Kotlin, shader, Godot scene/'
                                                  'resource or local media adapters; no source references are '
                                                  'claimed for this format.'))
    if source['inspected']:
        for owner in owners:
            ext = _ext(owner.get('path', ''))
            info = links.get(owner['id'])
            if ext not in SCANNED or not info or not owner.get('stage'):
                continue
            for target in info.get('references', []):
                hit = by_path.get(_norm(target))
                source['references'].append(dict(task=owner['id'], path=owner.get('path'), target=target,
                                                 target_task=hit['id'] if hit else None,
                                                 target_state=hit.get('status', '') if hit else ''))
            for item in info.get('unknown', []):
                if isinstance(item, str) and item.startswith('res://'):
                    source['unresolved'].append(dict(task=owner['id'], path=owner.get('path'),
                                                     target=item[:260],
                                                     why='Literal res:// target has no recorded task path.'))
                elif item == 'Source unavailable':
                    source['missing_source'].append(dict(task=owner['id'], path=owner.get('path'),
                                                         why='Recorded staged source could not be read from the object store.'))
                elif isinstance(item, str) and item:
                    source['unresolved'].append(dict(task=owner['id'], path=owner.get('path'),
                                                     target=item[:260], why='Unrecorded source reference.'))
        for k, info in sorted(links.items()):
            if k in owner_ids:
                continue
            if any(_norm(p) == want for p in info.get('references', [])):
                task = tasks[k]
                source['referenced_by'].append(dict(task=k, path=task.get('path'), state=task.get('status', ''),
                                                    why='Recorded staged source makes a literal res:// reference '
                                                        'to this file.'))

    # Design citations: recorded refs of owning tasks and of tasks whose source references this file.
    related = {t['id']: 'owner' for t in owners}
    for row in source['referenced_by']:
        related.setdefault(row['task'], 'source reference')
    for data, relation in ((python, 'python import'), (javascript, 'javascript import'),
                           (rust, 'rust import'), (c, 'c include'), (go, 'go import'),
                           (csharp, 'csharp reference'), (java, 'java import'), (kotlin, 'kotlin import'),
                           (shader, 'shader include'), (scene, 'scene ext_resource'),
                           (media_refs, 'media reference')):
        for row in data.get('imported_by') or []:
            tid = row.get('task')
            if tid in tasks and tid not in owner_ids:
                related.setdefault(tid, relation)
    citations = []
    for tid in sorted(related):
        t = tasks[tid]
        refs = t.get('refs') or {}
        if not isinstance(refs, dict) or not refs:
            continue
        citations.append(dict(task=tid, path=t.get('path'), state=t.get('status', ''), relation=related[tid],
                              refs=dict(refs),
                              live={k: live.get(k) for k in refs if k in live},
                              relation_text={k: ('current' if live.get(k) == v else 'changed' if k in live
                                                 else 'not live') for k, v in refs.items()}))

    mentions, unreadable = [], []
    if inspected:
        for sec, version in sorted(live.items()):
            try:
                body = design.text(store, s, sec)
            except (OSError, ValueError, KeyError, TypeError, IndexError, StopIteration):
                unreadable.append(sec)
                continue
            folded = body.replace('\\', '/').casefold()
            hits = []
            if want in folded:
                hits.append('path')
            if len(stem) >= 4 and stem in folded and 'file name' not in hits:
                hits.append('file name')
            if hits:
                mentions.append(dict(section=sec, version=version, match=hits,
                                     title=design.view(s)['sections'][sec]['versions'][-1].get('title', '')))

    memory = []
    for x in s.get('knowledge') or []:
        files = (x.get('evidence') or {}).get('files') or {}
        if any(_norm(f) == want for f in files):
            scope = ('global' if x.get('scope') == 'global' else
                     'department' if str(x.get('scope', '')).startswith('department:') else 'assignment')
            memory.append(dict(ref=x.get('id') if scope == 'global' else handle(x), scope=scope,
                               kind=x.get('kind', ''), state='recorded evidence',
                               why='Cites this file as evidence; removal or replacement makes it need review.'))
    media = []
    for j in (s.get('assets') or {}).get('jobs', {}).values():
        target = (j.get('target') or {}).get('path', '')
        if _norm(target) == want or j.get('assignment') in owner_ids:
            media.append(dict(job=str(j.get('id', ''))[:12], path=target, state=j.get('status', ''),
                              operation=j.get('operation', ''),
                              why='produces this path' if _norm(target) == want else 'linked to its owning assignment'))

    return dict(path=path, owned=bool(owners), owning=owning, verification=verification,
                scheduler=dict(depends_on=depends, required_by=required_by, helpers=helpers, parents=parents),
                citations=citations, mentions=mentions, mentions_inspected=inspected,
                mentions_unreadable=unreadable, source=source, python=python,
                javascript=javascript, rust=rust, c=c, go=go, csharp=csharp, java=java,
                kotlin=kotlin, shader=shader, scene=scene, media_refs=media_refs, extended=extended_summary,
                memory=memory, media=media,
                privacy='Non-global task and department records appear only as opaque handles.',
                note='Labelled recorded facts only. Design mentions are text matches, citations are recorded '
                     'references, scheduler links are dispatch dependencies, Godot source references are literal '
                     'res:// links, and Python/JavaScript/TypeScript/Rust/C/C++, Go, C#/.NET, Java/Kotlin, shader, '
                     'Godot scene/resource and local media references are bounded static hints and verification is '
                     'recorded, not freshly checked. No inferred source link is an execution dependency.')


def detail_lines(facts):
    """Plain labelled lines for one file_links() result (operator file detail)."""
    def names(rows, fmt):
        return ', '.join(fmt(r) for r in rows) or 'none recorded'
    source = facts['source']
    lines = ['', 'FILE LINK FACTS (read only · recorded snapshot)',
             'File: ' + str(facts['path']),
             'Owning tasks: ' + names(facts['owning'], lambda o: f"{o['task']} ({o['state']})"),
             'Recorded verification: ' + names(facts['verification'],
                 lambda v: f"{v['task']} {'verified' if v['accepted'] else v['state']}, "
                           f"checks {v['checks_recorded']}" + (' (failed)' if v['checks_failed'] else '')
                           + (f", recorded tests {v['recorded_tests_passed']}" if v['recorded_tests_passed'] is not None else '')),
             'Scheduler dependencies: ' + names(facts['scheduler']['depends_on'],
                 lambda r: f"{r['task']} → {r['depends_on']} ({r['state']})"),
             'Scheduler dependents: ' + names(facts['scheduler']['required_by'],
                 lambda r: f"{r['task']} ({r['state']}; {r['why']})"),
             'Scheduler helpers: ' + names(facts['scheduler']['helpers'],
                 lambda r: f"{r['task']} → {r['helper']} ({r['state']})"),
             'Scheduler parent: ' + names(facts['scheduler']['parents'],
                 lambda r: f"{r['task']} → {r['parent']} ({r['state']})"),
             'Design citations: ' + names(facts['citations'],
                 lambda c: f"{c['task']} [{c['relation']}] " + ', '.join(
                     f"{k}@{v} ({c['relation_text'].get(k, 'not live')})" for k, v in c['refs'].items())),
             'Design mentions (live text): ' + (
                 'not inspected' if not facts['mentions_inspected'] else
                 names(facts['mentions'], lambda m: f"{m['section']}@{m['version']} ({'/'.join(m['match'])})")),
             'Source references: ' + names(source['references'],
                 lambda r: f"{r['task']} → {r['target']}" + (f" [{r['target_task']}]" if r['target_task'] else '')),
             'Referenced by source: ' + names(source['referenced_by'], lambda r: f"{r['task']} ({r['state']})"),
             'Unresolved literal links: ' + names(source['unresolved'], lambda r: f"{r['task']} → {r['target']} ({r['why']})"),
             'Missing source: ' + names(source['missing_source'], lambda r: f"{r['task']} ({r['why']})"),
             'Unsupported formats: ' + names(source['unsupported'],
                 lambda r: f"{r['task']} " + ('.' + r['format'] if r['format'] != 'no extension' else r['format'])),
             'Dynamic links: ' + DYNAMIC]
    py = facts.get('python')
    if isinstance(py, dict):
        fmt = py.get('format') or 'no extension'
        shown = '.' + fmt if fmt != 'no extension' else fmt
        if not py.get('supported'):
            lines.append('Python static imports: not applicable (' + shown +
                         '; this adapter supports .py staged source only)')
        elif not py.get('inspected'):
            lines.append('Python static imports: not inspected (object store not supplied)')
        elif py.get('error'):
            lines.append('Python static imports: unavailable (' + str(py.get('error')) + ')')
        else:
            lines.append('Python static imports (AST hints, not execution dependencies): ' + names(
                py.get('imports', []),
                lambda e: f"{e.get('module')} → {e.get('target')} (line {e.get('lineno')})"))
            lines.append('Python imported by (static hints): ' + names(
                py.get('imported_by', []),
                lambda e: f"{e.get('task')} ({e.get('path')}) imports {e.get('module')} (line {e.get('lineno')})"))
            lines.append('Python unresolved imports: ' + names(
                py.get('unresolved', []),
                lambda u: f"{u.get('task')}: {u.get('module')} (line {u.get('lineno')}"
                          + ('; likely stdlib' if u.get('stdlib') else '') + ')'))
            lines.append('Python dynamic imports (markers only, not resolved): ' + names(
                py.get('dynamic', []),
                lambda d: f"{d.get('task')}: {d.get('marker')} (line {d.get('lineno')}) → "
                          + (str(d.get('literal')) if d.get('literal') is not None else 'unknown target')))
            issues = list(py.get('errors', [])) + [dict(x, error='missing staged source')
                                                   for x in py.get('missing_source', [])]
            lines.append('Python parse/source issues: ' + names(
                issues, lambda e: f"{e.get('task')} {e.get('error')}"
                                  + (f" (line {e.get('line')})" if e.get('line') is not None else '')))
            lines.append('Python truncated: ' + names(
                py.get('truncated', []), lambda t: f"{t.get('task')} ({t.get('why')})"))

    def add_language(data, label, support_text, edges_label, imported_label, unresolved_label,
                     dynamic_label, issues_label, trunc_label):
        if not isinstance(data, dict):
            return
        fmt = data.get('format') or 'no extension'
        shown = '.' + fmt if fmt != 'no extension' else fmt
        if not data.get('supported'):
            if data.get('supported') is None:
                lines.append(label + ' static imports: unavailable (' + str(data.get('error')) + ')')
            else:
                lines.append(label + ' static imports: not applicable (' + shown + '; ' + support_text + ')')
        elif not data.get('inspected'):
            lines.append(label + ' static imports: not inspected (object store not supplied)')
        elif data.get('error'):
            lines.append(label + ' static imports: unavailable (' + str(data.get('error')) + ')')
        else:
            lines.append(edges_label + ': ' + names(
                data.get('imports', []),
                lambda e: f"{e.get('module')} → {e.get('target')} (line {e.get('lineno')})"
                          + (' (conditional)' if e.get('conditional') else '')))
            lines.append(imported_label + ': ' + names(
                data.get('imported_by', []),
                lambda e: f"{e.get('task')} ({e.get('path')}) imports {e.get('module')} (line {e.get('lineno')})"))
            lines.append(unresolved_label + ': ' + names(
                data.get('unresolved', []),
                lambda u: f"{u.get('task')}: {u.get('module')} (line {u.get('lineno')}"
                          + ('; likely stdlib' if u.get('stdlib') else '')
                          + ('; glob' if u.get('glob') else '')
                          + ('; conditional' if u.get('conditional') else '')
                          + ('; alias ' + str(u.get('alias')) if u.get('alias') else '')
                          + ('; angle' if u.get('angle') else '') + ')'))
            lines.append(dynamic_label + ': ' + names(
                data.get('dynamic', []),
                lambda d: f"{d.get('task')}: {d.get('marker')} (line {d.get('lineno')}) → "
                          + (str(d.get('literal')) if d.get('literal') is not None else 'unknown target')
                          + (' (conditional)' if d.get('conditional') else '')))
            issues = list(data.get('errors', [])) + [
                dict(x, error='missing staged source') for x in data.get('missing_source', [])]
            lines.append(issues_label + ': ' + names(
                issues, lambda e: f"{e.get('task')} {e.get('error')}"
                                  + (f" (line {e.get('line')})" if e.get('line') is not None else '')))
            lines.append(trunc_label + ': ' + names(
                data.get('truncated', []), lambda t: f"{t.get('task')} ({t.get('why')})"))

    js = facts.get('javascript')
    if isinstance(js, dict) and _ext(str(facts.get('path', ''))) == 'json' and js.get('supported'):
        if not js.get('inspected'):
            lines.append('JavaScript/TypeScript static imports: not inspected (object store not supplied)')
        elif js.get('error'):
            lines.append('JavaScript/TypeScript static imports: unavailable (' + str(js.get('error')) + ')')
        else:
            lines.append('JavaScript/TypeScript static imports: .json is a recorded resolution target only '
                         '(not parsed); incoming static hints: ' + names(
                             js.get('imported_by', []),
                             lambda e: f"{e.get('task')} imports {e.get('module')} (line {e.get('lineno')})"))
    else:
        add_language(js, 'JavaScript/TypeScript',
                     'this adapter supports .js/.mjs/.cjs/.jsx/.ts/.tsx staged source only; .json is an '
                     'incoming-hint target only',
                     'JavaScript/TypeScript static imports (lexical hints, not execution dependencies)',
                     'JavaScript/TypeScript imported by (static hints)',
                     'JavaScript/TypeScript unresolved imports',
                     'JavaScript/TypeScript dynamic imports (markers only, not resolved)',
                     'JavaScript/TypeScript parse/source issues',
                     'JavaScript/TypeScript truncated')
    add_language(facts.get('rust'), 'Rust', 'this adapter supports .rs staged source only',
                 'Rust static mod/use hints (lexical hints, not compiler resolution)',
                 'Rust modules used by (static hints)', 'Rust unresolved mod/use paths',
                 'Rust dynamic/macro markers (not resolved)', 'Rust parse/source issues',
                 'Rust truncated')
    add_language(facts.get('c'), 'C/C++',
                 'this adapter supports .c/.h/.cc/.cpp/.cxx/.hpp/.hh/.hxx staged source only',
                 'C/C++ quoted include hints (lexical hints, not compiler resolution)',
                 'C/C++ included by (static hints)', 'C/C++ unresolved includes',
                 'C/C++ dynamic/include markers (not resolved)', 'C/C++ parse/source issues',
                 'C/C++ truncated')
    # Extended adapters: only shown for their native formats or when this path has activity,
    # so existing Python/JS/Rust/C/Godot detail output stays unchanged.
    path_ext = _ext(str(facts.get('path', '')))
    for key, lang, label, supports_text, edges_label, imported_label, unresolved_label, dynamic_label, issues_label, trunc_label in (
            ('go', 'go', 'Go', 'this adapter supports .go staged source only',
             'Go import hints (lexical hints, not execution dependencies)',
             'Go imported by (static hints)', 'Go unresolved imports',
             'Go dynamic markers (not resolved)', 'Go parse/source issues', 'Go truncated'),
            ('csharp', 'csharp', 'C#/.NET', 'this adapter supports .cs/.csproj staged source only',
             'C#/.NET using/project hints (lexical hints, not compiler/MSBuild resolution)',
             'C#/.NET referenced by (static hints)', 'C#/.NET unresolved references',
             'C#/.NET dynamic markers (not resolved)', 'C#/.NET parse/source issues', 'C#/.NET truncated'),
            ('java', 'java', 'Java', 'this adapter supports .java staged source only',
             'Java import hints (lexical hints, not execution dependencies)',
             'Java imported by (static hints)', 'Java unresolved imports',
             'Java dynamic markers (not resolved)', 'Java parse/source issues', 'Java truncated'),
            ('kotlin', 'kotlin', 'Kotlin', 'this adapter supports .kt/.kts staged source only',
             'Kotlin import hints (lexical hints, not execution dependencies)',
             'Kotlin imported by (static hints)', 'Kotlin unresolved imports',
             'Kotlin dynamic markers (not resolved)', 'Kotlin parse/source issues', 'Kotlin truncated'),
            ('shader', 'shader', 'Shader', 'this adapter supports .gdshader/.gdshaderinc/GLSL/HLSL/WGSL-like staged source only',
             'Shader include hints (lexical hints, not compiler resolution)',
             'Shader included by (static hints)', 'Shader unresolved includes',
             'Shader computed-include markers (not resolved)', 'Shader parse/source issues', 'Shader truncated'),
            ('scene', 'scene', 'Godot scene/resource', 'this adapter supports .tscn/.tres staged source only',
             'Godot scene/resource ext_resource hints (literal hints, not engine resolution)',
             'Godot scene/resource referenced by (static hints)', 'Godot scene/resource unresolved ext_resource paths',
             'Godot scene/resource dynamic markers (not resolved)', 'Godot scene/resource parse/source issues',
             'Godot scene/resource truncated'),
            ('media_refs', 'media', 'Local media reference', 'this adapter reads literal audio/video declarations in recorded project files',
             'Local media reference hints (literal hints, not runtime resolution)',
             'Local media referenced by (static hints)', 'Local media unresolved literals',
             'Local media dynamic markers (not resolved)', 'Local media parse/source issues',
             'Local media truncated')):
        data = facts.get(key)
        if not isinstance(data, dict):
            continue
        native = ((lang == 'media' and path_ext in source_extended.MEDIA_EXTENSIONS + source_extended.MEDIA_DECLARING_EXTENSIONS)
                  or (lang != 'media' and path_ext in source_extended.LANGUAGE_EXTENSIONS[lang]))
        active = any(data.get(k) for k in ('imports', 'imported_by', 'unresolved', 'dynamic', 'errors',
                                           'missing_source', 'truncated'))
        if native or active or data.get('error'):
            add_language(data, label, supports_text, edges_label, imported_label, unresolved_label,
                         dynamic_label, issues_label, trunc_label)
    lines += [
             'Memory evidence: ' + names(facts['memory'], lambda m: f"{m['ref']} ({m['scope']}, {m['kind']})"),
             'Media jobs: ' + names(facts['media'], lambda m: f"{m['job']} {m['operation']} ({m['state']}; {m['why']})")]
    if source.get('note'):
        lines.append('Source note: ' + source['note'])
    if facts.get('mentions_unreadable'):
        lines.append('Design text unavailable for: ' + ', '.join(facts['mentions_unreadable']))
    return lines


def open_map(app,focus=None):
    import tkinter as tk
    from tkinter import ttk
    from .panels import SnapshotObjects
    from .theme import BG,WHITE,Window
    from .dpi import px
    s=app.data['state']
    tasks=s['tasks']
    store=SnapshotObjects(app.home/app.project)
    links=relationships(s,store)
    win=Window(app.root)
    win.title('Tasks and file relationships · '+app.project)
    win.geometry('1020x650')
    win.configure(bg=BG)
    bar=tk.Frame(win,bg=BG)
    bar.pack(fill='x',padx=12,pady=10)
    tk.Label(bar,text='Find task or file',bg=BG,fg=WHITE).pack(side='left')
    query=tk.StringVar(win)
    ttk.Entry(bar,textvariable=query).pack(side='left',expand=True,fill='x',padx=10)
    status=tk.StringVar(win,value=app.filter if app.page=='Tasks' else 'All')
    ttk.Combobox(bar,textvariable=status,values=['All']+sorted({t['status'] for t in tasks.values()}),
                 width=14,state='readonly').pack(side='left')
    flat=tk.BooleanVar(win)
    ttk.Checkbutton(bar,text='Flat list',variable=flat).pack(side='left',padx=8)
    table=ttk.Treeview(win,columns=('role','state','progress','path'),selectmode='browse')
    for name,title,width in [('#0','Department / task',205),('role','Role',105),('state','State',115),
                             ('progress','Children',100),('path','Project path',320)]:
        table.heading(name,text=title)
        table.column(name,width=px(width))
    detail=tk.Text(win,wrap='word',height=12,bg=BG,fg=WHITE,relief='flat')
    detail.pack(side='bottom',fill='x',padx=14,pady=8)
    scroll=ttk.Scrollbar(win,command=table.yview)
    scroll.pack(side='right',fill='y')
    table.configure(yscrollcommand=scroll.set)
    table.pack(fill='both',expand=True,padx=10)
    def show(*_):
        key=table.focus()
        if key not in tasks:
            return
        t=tasks[key]
        fields=[('Task',key+' · '+t['path']),('Purpose',t.get('goal','')),('Status',t.get('reason') or t['status']),
                ('Design',list(t.get('refs',{}))),('Checks',t.get('checks') or t.get('tests',[]))]
        fields+=list(links[key].items())
        detail.config(state='normal')
        detail.delete('1.0','end')
        for name,value in fields:
            detail.insert('end',name.replace('_',' ').title()+': '+(str(value) if value else '—')+'\n')
        detail.insert('end','Only recorded literal res:// references and static Python, JavaScript/TypeScript, '
                      'Rust and C/C++ import/include hints are detected. Dynamic targets, dynamic imports/macros/includes '
                      'and runtime coverage are unknown.')
        try:
            for line in detail_lines(file_links(store,s,t['path'])):
                detail.insert('end','\n'+line)
        except Exception as exc:  # a failed detail read must never break the browse window
            detail.insert('end','\nFile link facts unavailable ('+type(exc).__name__+').')
        detail.config(state='disabled')
    def render(*_):
        keys=visible(tasks,query.get(),status.get())
        table.delete(*table.get_children())
        def add(k,seen):
            if k in seen or k not in keys or table.exists(k):
                return
            t=tasks[k]
            parent='' if flat.get() else t.get('parent') or ''
            if parent:
                add(parent,seen|{k})
            children=[tasks[c] for c in t.get('children',[]) if c in tasks]
            progress=(str(sum(c['status']=='verified' for c in children))+'/'+str(len(children))+
                      ' · '+str(sum(c['status'] in ('blocked','failed') for c in children))+' blocked') if children else ''
            dep=(t.get('department') or {}).get('name')
            table.insert(parent if parent and table.exists(parent) else '','end',iid=k,
                text=(dep+' / ' if dep else '')+k,open=True,
                values=('retired' if t.get('retired') else t.get('role',''),t['status'],progress,t['path']))
        for k in tasks:
            add(k,set())
        target=focus if focus in keys else next(iter(table.get_children()),None)
        detail.config(state='normal')
        detail.delete('1.0','end')
        detail.config(state='disabled')
        if target:
            table.selection_set(target)
            table.focus(target)
            table.see(target)
            show()
    for var in (query,status,flat):
        var.trace_add('write',render)
    table.bind('<<TreeviewSelect>>',show)
    render()
    return win
