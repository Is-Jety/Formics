"""Read-only architecture / dependency export for one ledger snapshot.

Builds a bounded node/edge view from relationships already recorded by Formics and renders it as
Mermaid, Graphviz DOT or Markdown. It never creates a canvas, file, cache or ledger state and never
executes project code. Recorded scheduler dependencies (``depends on`` / ``helper``), design
citations/mentions and static source-reference hints (literal Godot ``res://``, bounded Python/JS/Rust/C
static scanners) stay separate edge kinds; source hints are advisory and are never claimed as execution
or ordering dependencies. Dynamic/unreadable targets are not guessed. Node/edge output is capped so the
lead can read a bounded export; totals report what was omitted. No briefs, goals, prompts, review notes
or design text are included.
"""
from collections import deque, defaultdict

from . import design, file_map, inventory, source_extended, source_index
from .workspace import require

FORMATS = ('mermaid', 'dot', 'markdown')
MAX_NODES = 96
MAX_EDGES = 256
MAX_UNKNOWN = 16
MAX_LABEL = 160
MAX_FOCUS = 160

KIND_ORDER = {
    'scheduler:helper': 0, 'scheduler:depends': 1,
    'design:cites': 2, 'design:mentions': 3,
    'source:literal': 4, 'source:python': 5, 'source:javascript': 6,
    'source:rust': 7, 'source:c': 8, 'source:reference': 9,
    'source:go': 10, 'source:csharp': 11, 'source:java': 12, 'source:kotlin': 13,
    'source:shader': 14, 'source:scene': 15, 'source:media': 16,
}
NOTES = (
    'Recorded relationships only. Scheduler dependencies, design citations/mentions and static source '
    'references are separate edge kinds; source references are advisory and never become scheduling '
    'dependencies.',
    'Dynamic targets, runtime use, code imports outside the bounded static scanners and unreadable source '
    'are not guessed. Unresolved and dynamic details stay in file details/removal facts.',
    'No briefs, goals, prompts, review notes or design text are exported. Read-only view of one snapshot.',
)


def _clip(value, limit=MAX_LABEL):
    text = ' '.join(str(value or '').split())
    return text if len(text) <= limit else text[:max(0, limit - 1)] + '…'


def _norm(path):
    return str(path or '').replace('\\', '/').casefold()


def _task_order(s):
    tasks = {k: t for k, t in (s.get('tasks') or {}).items() if isinstance(t, dict)}
    order = []
    seen = set()
    for key in ((s.get('build') or {}).get('order') or []):
        if key in tasks and key not in seen:
            order.append(key)
            seen.add(key)
    for key in sorted(tasks, key=lambda k: (str(tasks[k].get('path') or ''), k)):
        if key not in seen:
            order.append(key)
            seen.add(key)
    return tasks, order


def _section_rows(s):
    rows = {}
    d = design.view(s)
    live = design.current(s)
    for key, x in (d.get('sections') or {}).items():
        vs = [v for v in (x.get('versions') or []) if isinstance(v, dict)]
        if not vs:
            continue
        last = vs[-1]
        rows[key] = dict(key=key, title=_clip(last.get('title') or key, 100),
                         version=live.get(key, last.get('version')),
                         latest=last.get('version'), retired=key not in live,
                         versions=len(vs))
    return rows


def _task_node(s, key, t):
    dept = t.get('department') if isinstance(t.get('department'), dict) else None
    return dict(id='task:' + key, kind='task', key=key, path=_clip(t.get('path') or '', 120),
                label=_clip('task: ' + key + ' · ' + str(t.get('path') or '') + ' · ' + str(t.get('status') or '') + ' · ' + str(t.get('role') or 'worker')),
                status=str(t.get('status') or ''), role=str(t.get('role') or 'worker'),
                depth=t.get('depth'), parent=t.get('parent') or None,
                department=_clip(dept.get('name') or '', 60) if dept else None,
                attempts=t.get('attempt', 0), verified=t.get('status') == 'verified',
                checks=len(t.get('checks') or []), checks_failed=bool(t.get('checks_failed')),
                stage_recorded=bool(t.get('stage')), review_recorded=bool(t.get('review')))


def _design_node(row):
    return dict(id='design:' + row['key'], kind='design', key=row['key'], title=row['title'],
                label=_clip('design: ' + row['key'] + '@' + str(row['version']) + ' · ' + row['title']),
                version=row['version'], retired=row['retired'], versions=row['versions'])


def _merge_unknown(unknown, kind, text):
    text = _clip(text, 240)
    row = dict(kind=kind, text=text)
    if row not in unknown and len(unknown) < MAX_UNKNOWN:
        unknown.append(row)


def _source_edges(store, s, unknown, tasks, order, path_map):
    """Resolved outgoing static source references as task-key pairs, labelled separately by scanner."""
    edges = []

    def add(source_task, target_task, kind, label, language):
        if not source_task or not target_task or source_task == target_task:
            return
        if source_task not in tasks or target_task not in tasks:
            return
        edges.append(dict(source=source_task, target=target_task, kind=kind,
                          label=_clip(label), language=language, advisory=True))

    if store is None:
        _merge_unknown(unknown, 'source', 'Object store not supplied: static source references were not inspected.')
        return edges
    # Godot literal res:// references (existing file_map relationship authority).
    try:
        rels = file_map.relationships(s, store)
        for tid, row in rels.items():
            for target_path in row.get('references', []):
                hits = path_map.get(_norm(target_path), [])
                if len(hits) == 1:
                    add(tid, hits[0], 'source:literal', 'references literal res:// target', 'godot')
                elif len(hits) > 1:
                    _merge_unknown(unknown, 'source', 'Ambiguous recorded task path for a Godot reference: ' + str(target_path))
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        _merge_unknown(unknown, 'source', 'Godot source relationships unavailable (' + type(exc).__name__ + ').')
    # Python static imports (bounded ast scanner via source_index).
    try:
        py = source_index.python_imports(store, s)
        for row in py.get('imports', []):
            target = row.get('target_task')
            if not target:
                hits = path_map.get(_norm(row.get('target') or ''), [])
                target = hits[0] if len(hits) == 1 else None
            add(row.get('task'), target, 'source:python', 'static import' +
                (' (' + str(row.get('module') or row.get('target_module') or '')[:80] + ')' if (row.get('module') or row.get('target_module')) else ''),
                'python')
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        _merge_unknown(unknown, 'source', 'Python static imports unavailable (' + type(exc).__name__ + ').')
    # Aggregate accessor for the additional bounded adapters (JavaScript/TypeScript, Rust, C/C++).
    # Python edges above are kept on the legacy python_imports path so existing labels stay stable.
    fn = getattr(source_index, 'source_imports', None) or getattr(source_index, 'all_imports', None)
    if callable(fn):
        try:
            agg = fn(store, s)
            rows = agg.get('imports', []) if isinstance(agg, dict) else (agg or [])
            for row in rows:
                if not isinstance(row, dict):
                    continue
                lang = str(row.get('language') or '').lower()
                if lang == 'python':
                    continue                      # already reported above
                kind = 'source:' + (lang if lang in ('javascript', 'rust', 'c') else 'reference')
                target = row.get('target_task')
                if not target:
                    hits = path_map.get(_norm(row.get('target') or row.get('target_path') or ''), [])
                    target = hits[0] if len(hits) == 1 else None
                label = (str(row.get('kind') or 'reference') + ' (' +
                         str(row.get('module') or row.get('target_module') or '')[:80] + ')')
                if row.get('glob'):
                    label += ' [glob]'
                if row.get('conditional'):
                    label += ' [conditional]'
                add(row.get('task'), target, kind, label, lang)
        except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
            _merge_unknown(unknown, 'source', 'Additional static source links unavailable (' + type(exc).__name__ + ').')
    # extended adapters (Go, C#/.NET, Java/Kotlin, shader, Godot scene/resource, local media).
    # Each language keeps its own advisory edge kind; state-only calls inspect nothing.
    if store is None:
        _merge_unknown(unknown, 'source', 'Object store not supplied: extended static source references were not inspected.')
    else:
        try:
            ext = source_extended.source_imports(store, s)
            for row in ext.get('imports', []):
                if not isinstance(row, dict):
                    continue
                lang = str(row.get('language') or '').lower()
                if lang not in ('go', 'csharp', 'java', 'kotlin', 'shader', 'scene', 'media'):
                    continue
                target = row.get('target_task')
                if not target:
                    hits = path_map.get(_norm(row.get('target') or row.get('target_path') or ''), [])
                    target = hits[0] if len(hits) == 1 else None
                label = (str(row.get('kind') or 'reference') + ' (' +
                         str(row.get('module') or row.get('target_module') or '')[:80] + ')')
                if row.get('conditional'):
                    label += ' [conditional]'
                if row.get('stdlib'):
                    label += ' [stdlib heuristic]'
                add(row.get('task'), target, 'source:' + lang, label, lang)
        except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            _merge_unknown(unknown, 'source', 'Extended static source links unavailable (' + type(exc).__name__ + ').')
    return edges


def _design_mentions(store, s, rows, unknown):
    if not rows:
        return []
    if store is None:
        _merge_unknown(unknown, 'design', 'Object store not supplied: design mentions were not inspected.')
        return []
    try:
        links, missing = inventory.crosslinks(store, s)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        _merge_unknown(unknown, 'design', 'Design mention links unavailable (' + type(exc).__name__ + ').')
        return []
    for key in (missing or [])[:4]:
        _merge_unknown(unknown, 'design', 'Design section text unreadable for mentions: ' + str(key)[:80])
    edges = []
    for source, items in (links or {}).items():
        if source not in rows:
            continue
        for row in items:
            if not isinstance(row, dict) or row.get('kind') != 'mentions':
                continue
            target = row.get('target')
            if target in rows:
                edges.append(dict(source='design:' + source, target='design:' + target,
                                  kind='design:mentions',
                                  label=_clip('mentions ' + str(target) + ' (' + str(row.get('relation') or 'recorded') + ')')))
    return edges


def _citation_edges(s, rows, included_tasks, tasks, included_design):
    live = design.current(s)
    edges = []
    for tid in included_tasks:
        refs = tasks[tid].get('refs') if isinstance(tasks[tid].get('refs'), dict) else {}
        for sec in sorted(refs):
            revision = refs[sec]
            if sec not in rows or ('design:' + sec) not in included_design:
                continue
            if sec not in live:
                relation = 'retired'
            elif live[sec] == revision:
                relation = 'current'
            elif any(v.get('version') == revision for v in (design.view(s).get('sections', {}).get(sec, {}) or {}).get('versions', [])):
                relation = 'changed'
            else:
                relation = 'unknown revision'
            edges.append(dict(source='task:' + tid, target='design:' + sec, kind='design:cites',
                              label=_clip('cites ' + str(sec) + '@' + str(revision) + ' (' + relation + ')')))
    return edges


def _scheduler_edges(tasks, included_tasks):
    edges = []
    for tid in included_tasks:
        t = tasks[tid]
        parent = t.get('parent')
        if parent in included_tasks and parent in tasks:
            edges.append(dict(source='task:' + parent, target='task:' + tid, kind='scheduler:helper', label='helper'))
        for child in (t.get('children') or []):
            if child in included_tasks and child in tasks:
                edges.append(dict(source='task:' + tid, target='task:' + child, kind='scheduler:helper', label='helper'))
        for dep in (t.get('deps') or []):
            if dep in included_tasks and dep in tasks:
                edges.append(dict(source='task:' + tid, target='task:' + dep, kind='scheduler:depends', label='depends on'))
    return edges


def build(store, s, focus=None):
    """Return the bounded read-only architecture graph for one snapshot (no rendering, no writes)."""
    require(isinstance(s, dict) and isinstance(s.get('tasks'), dict), 'Supply a ledger snapshot')
    if focus is not None:
        require(isinstance(focus, str) and 0 < len(focus.strip()) <= MAX_FOCUS, 'focus: 1-160 characters')
        focus = focus.strip()
    tasks, order = _task_order(s)
    rows = _section_rows(s)
    path_map = defaultdict(list)
    for tid in order:
        path_map[_norm(tasks[tid].get('path'))].append(tid)
    unknown = []
    source_edges = _source_edges(store, s, unknown, tasks, order, path_map)
    mentions = _design_mentions(store, s, rows, unknown)

    # Neighbour indexes for focus closure.
    parent = {tid: (tasks[tid].get('parent') if tasks[tid].get('parent') in tasks else None) for tid in tasks}
    children = defaultdict(set)
    for tid, p in parent.items():
        if p:
            children[p].add(tid)
    revdeps = defaultdict(set)
    for tid, t in tasks.items():
        for dep in (t.get('deps') or []):
            if dep in tasks:
                revdeps[dep].add(tid)
    source_out = defaultdict(set)
    source_in = defaultdict(set)
    for e in source_edges:
        source_out[e['source']].add(e['target'])
        source_in[e['target']].add(e['source'])
    section_cited_by = defaultdict(set)
    for tid in tasks:
        refs = tasks[tid].get('refs') if isinstance(tasks[tid].get('refs'), dict) else {}
        for sec in refs:
            if sec in rows:
                section_cited_by[sec].add(tid)
    section_in = defaultdict(set)
    section_out = defaultdict(set)
    for e in mentions:
        a, b = e['source'][7:], e['target'][7:]
        section_out[a].add(b)
        section_in[b].add(a)

    included_tasks = []
    included_design = []
    truncated = False
    resolved_focus = None

    def add_task(tid):
        nonlocal truncated
        if tid in included_tasks or tid not in tasks:
            return False
        if len(included_tasks) + len(included_design) >= MAX_NODES:
            truncated = True
            return False
        included_tasks.append(tid)
        return True

    def add_design(sec):
        nonlocal truncated
        if sec in included_design or sec not in rows:
            return False
        if len(included_tasks) + len(included_design) >= MAX_NODES:
            truncated = True
            return False
        included_design.append(sec)
        return True

    if focus is None:
        for tid in order:
            if not add_task(tid):
                if len(included_tasks) + len(included_design) >= MAX_NODES:
                    truncated = truncated or len(included_tasks) + len(included_design) < len(tasks) + len(rows)
        for sec in sorted(rows):
            add_design(sec)
        if len(included_tasks) < len(tasks) or len(included_design) < len(rows):
            truncated = True
    else:
        start = None
        if focus in tasks:
            start = ('task', focus)
        elif len(path_map.get(_norm(focus), [])) == 1:
            start = ('task', path_map[_norm(focus)][0])
        elif focus in rows:
            start = ('design', focus)
        require(start is not None, 'Unknown architecture focus. Supply a task ID, a recorded project path or a design section ID')
        resolved_focus = dict(kind=start[0], key=start[1])
        queue = deque([start])
        seen = {start}
        while queue:
            kind, key = queue.popleft()
            if kind == 'task':
                if not add_task(key):
                    continue
                neighbours = []
                if parent.get(key):
                    neighbours.append(('task', parent[key]))
                neighbours.extend(('task', c) for c in sorted(children.get(key, ())))
                neighbours.extend(('task', d) for d in sorted(tasks[key].get('deps') or []) if d in tasks)
                neighbours.extend(('task', d) for d in sorted(revdeps.get(key, ())))
                neighbours.extend(('task', d) for d in sorted(source_out.get(key, ())) + sorted(source_in.get(key, ())))
                neighbours.extend(('design', sec) for sec in sorted(tasks[key].get('refs') or {}) if sec in rows)
            else:
                if not add_design(key):
                    continue
                neighbours = [('design', sec) for sec in sorted(section_out.get(key, ())) + sorted(section_in.get(key, ()))]
                neighbours.extend(('task', tid) for tid in sorted(section_cited_by.get(key, ())))
            for nxt in neighbours:
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
            if len(included_tasks) + len(included_design) >= MAX_NODES and queue:
                truncated = True
                break
    nodes = [_task_node(s, tid, tasks[tid]) for tid in included_tasks]
    nodes.extend(_design_node(rows[sec]) for sec in sorted(included_design))
    node_ids = {n['id'] for n in nodes}
    task_node_ids = {'task:' + tid for tid in included_tasks}
    design_node_ids = {'design:' + sec for sec in included_design}

    raw = {}

    def add(edge):
        if edge['source'] not in node_ids or edge['target'] not in node_ids or edge['source'] == edge['target']:
            return
        key = (edge['source'], edge['target'], edge['kind'])
        if key in raw:
            if edge['label'] and edge['label'] not in raw[key]['label'].split(' · '):
                raw[key]['label'] = _clip(raw[key]['label'] + ' · ' + edge['label'])
            return
        raw[key] = dict(edge, label=_clip(edge.get('label') or edge['kind']))

    for edge in _scheduler_edges(tasks, set(included_tasks)):
        add(edge)
    for edge in _citation_edges(s, rows, included_tasks, tasks, design_node_ids):
        add(edge)
    for edge in mentions:
        add(edge)
    for e in source_edges:
        add(dict(source='task:' + e['source'], target='task:' + e['target'], kind=e['kind'],
                 label=e['label'], advisory=True, language=e.get('language')))
    ordered = sorted(raw.values(), key=lambda e: (KIND_ORDER.get(e['kind'], 99), e['source'], e['target'], e['kind'], e['label']))
    edges = ordered[:MAX_EDGES]
    edges_truncated = len(ordered) > len(edges)
    truncated = truncated or edges_truncated
    notes = list(NOTES)
    if truncated:
        notes.append('Output is bounded to ' + str(MAX_NODES) + ' nodes and ' + str(MAX_EDGES) +
                     ' edges; use focus (task ID, path or design section) for a narrower view.')
    return dict(kind='architecture', focus=resolved_focus, nodes=nodes, edges=edges, unknown=unknown,
                truncated=truncated, notes=notes,
                totals=dict(tasks=len(tasks), design_sections=len(rows),
                            nodes_available=len(tasks) + len(rows), nodes_returned=len(nodes),
                            edges_available=len(ordered), edges_returned=len(edges),
                            omitted_nodes=max(0, len(tasks) + len(rows) - len(nodes)),
                            omitted_edges=max(0, len(ordered) - len(edges))))


def _mer(text):
    return _clip(text, 180).replace('"', "'").replace('<', '(').replace('>', ')')


def _dot(text):
    return _clip(text, 180).replace('\\', '\\\\').replace('"', '\\"')


def _md(text):
    return _clip(text, 200).replace('|', '\\|')


def render(graph, format='mermaid'):
    """Render a graph from build() as Mermaid, Graphviz DOT or Markdown. Pure."""
    require(format in FORMATS, 'format must be one of: ' + ', '.join(FORMATS))
    nodes, edges = graph.get('nodes') or [], graph.get('edges') or []
    ids = {n['id']: 'n' + str(i) for i, n in enumerate(nodes)}
    focus = graph.get('focus')
    heading = 'Architecture export' + (' · focus ' + str(focus['kind']) + ' ' + str(focus['key']) if focus else '')
    if format == 'mermaid':
        out = ['flowchart LR']
        for n in nodes:
            out.append('  ' + ids[n['id']] + '["' + _mer(n['label']) + '"]')
        for e in edges:
            label = _mer(str(e['kind']) + ' · ' + str(e.get('label') or ''))
            out.append('  ' + ids[e['source']] + ' -->|"' + label + '"| ' + ids[e['target']])
        return '\n'.join(out) + '\n'
    if format == 'dot':
        out = ['digraph formics_architecture {', '  graph [rankdir=LR, label="' + _dot(heading) + '", labelloc=t];',
               '  node [shape=box];']
        for n in nodes:
            attrs = ['label="' + _dot(n['label']) + '"']
            if n.get('kind') == 'design':
                attrs.extend(['shape=ellipse', 'style=dashed'])
            out.append('  ' + ids[n['id']] + ' [' + ', '.join(attrs) + '];')
        for e in edges:
            attrs = ['label="' + _dot(str(e['kind']) + ' · ' + str(e.get('label') or '')) + '"']
            if e.get('advisory') or e['kind'] == 'design:mentions':
                attrs.append('style=dashed')
            out.append('  ' + ids[e['source']] + ' -> ' + ids[e['target']] + ' [' + ', '.join(attrs) + '];')
        out.append('}')
        return '\n'.join(out) + '\n'
    # Markdown
    t = graph.get('totals') or {}
    out = ['# Formics ' + heading, '',
           'Read-only export of one recorded snapshot. Showing ' + str(len(nodes)) + ' of ' +
           str(t.get('nodes_available', len(nodes))) + ' nodes and ' + str(len(edges)) + ' of ' +
           str(t.get('edges_available', len(edges))) + ' relationships.' + (' **Truncated.**' if graph.get('truncated') else ''), '']
    out.extend('> ' + note for note in (graph.get('notes') or []))
    out.extend(['', '## Nodes', '', '| Node | Type | Key | Recorded facts |', '| --- | --- | --- | --- |'])
    for n in nodes:
        if n.get('kind') == 'task':
            facts = ' · '.join(str(x) for x in [n.get('path'), n.get('status'), n.get('role'),
                                                ('department ' + str(n['department'])) if n.get('department') else None,
                                                ('attempts ' + str(n.get('attempts', 0))),
                                                ('checks ' + str(n.get('checks', 0)) + (' failed' if n.get('checks_failed') else '')),
                                                ('verified' if n.get('verified') else None)] if x)
        else:
            facts = ' · '.join(str(x) for x in [('version ' + str(n.get('version'))), ('retired' if n.get('retired') else 'current'),
                                                (str(n.get('versions')) + ' recorded version(s)')] if x)
        out.append('| ' + _md(ids[n['id']]) + ' | ' + str(n.get('kind')) + ' | `' + _md(n.get('key')) + '` | ' + _md(facts) + ' |')
    out.extend(['', '## Relationships', '', '| From | Kind | Relationship | To |', '| --- | --- | --- | --- |'])
    for e in edges:
        out.append('| ' + _md(ids.get(e['source'], e['source'])) + ' | `' + _md(e['kind']) + '` | ' +
                   _md(e.get('label') or '') + (' *(advisory)*' if e.get('advisory') else '') + ' | ' +
                   _md(ids.get(e['target'], e['target'])) + ' |')
    if graph.get('unknown'):
        out.extend(['', '## Unknown or unreadable', ''])
        out.extend('- ' + _md('[' + str(r.get('kind')) + '] ' + str(r.get('text'))) for r in graph['unknown'])
    if graph.get('truncated'):
        out.extend(['', 'Truncated to the bounded node/edge limits; narrow with focus (task ID, project path or design section).'])
    return '\n'.join(out) + '\n'


def export(store, s, format='mermaid', focus=None):
    """Build and render the read-only architecture export for one snapshot."""
    require(format in FORMATS, 'format must be one of: ' + ', '.join(FORMATS))
    graph = build(store, s, focus=focus)
    return dict(graph, format=format, text=render(graph, format))
