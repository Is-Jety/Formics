"""Focused interactive architecture graph inside Design (read-only Tk).

Starts from a selected task, a design feature/section or a recorded project file (or the full
bounded graph) and draws a focused view from ``architecture_export.build()``. Every edge family
stays separate and labelled: scheduler dispatch dependencies/helpers, design citations/mentions
and observed static source-reference hints (the latter explicitly advisory, never scheduling
authority). Recorded bounded output keeps architecture_export's 96-node / 256-edge caps and
Mermaid/DOT/Markdown exports untouched.

Interactive behavior: click a node to inspect its recorded facts and incident links; double-click
a node (or use the link buttons / ``refocus``) to follow a link and recenter the bounded graph on
the other endpoint; ``back`` returns through the focus history. Source-edge links are labelled
``advisory``; truncated node/edge totals and omitted counts are shown; dynamic/unreadable source
hints appear under the recorded unknown/dynamic note. No briefs, goals, prompts, review notes or
design text are drawn or copied; source text is never read into the UI, only module/link labels.
No canvas file, cache, ledger edit, process, engine or network is used.

Public API for lead wiring::

    from hads.design_graph_ui import DesignGraphWindow, open_graph
    win = open_graph(parent, store=store, state=s, task='core')      # or feature=, path=, focus=
    # callbacks: none required; optional on_focus(node_id_or_None) is called after a refocus.

Testable attributes: ``graph`` (architecture_export.build dict or None on initial error),
``nodes``, ``edges``, ``focus``, ``selected``, ``history``, ``error``, ``status``,
``node_items`` {node_id: {rect,text,node,x,y,w,h,kind,base_outline}}, ``edge_items``
[{edge,index,line,arrow,kind,group,advisory,color,dash,label,source,target}], ``links`` and
``link_buttons`` ([{link,label,button}]) for the selected node (panel bounded to 12 links,
``omitted_links`` labelled), ``edge_groups`` counts, ``legend_labels``/``legend_text``,
``status_label``, ``detail_text``, ``notes_text``, ``notes``, ``unknown``, ``back_button``,
``focus_var``/``focus_entry``. Methods: ``select_node(node_id)``, ``refocus(target)``,
``follow_link(link_or_index)``, ``back()``, ``do_refocus()``.

Deferred: free pan/zoom/drag physics, layout aesthetics beyond deterministic bounded grid and
link curves, exporting from the canvas, editing approvals/refocusing tasks, arbitrary non-recorded
resource/asset graph kinds beyond architecture_export's families, and rendering briefs/goals/text.
"""
import math
import tkinter as tk

from . import architecture_export, design
from .workspace import require
from .theme import BG, EMPHASIS as ACCENT, GREY as MUTED, PANEL, TEXT, Window

MAX_DETAIL_LINKS = 12
MAX_LINK_TEXT = 96

GROUP_ORDER = ('scheduler', 'design', 'source')
GROUP_STYLE = {
    'scheduler': dict(color='#8bbf8b', name='Scheduler dependency', dash=None, width=2),
    'design': dict(color='#b9a0e6', name='Design citation/mention', dash=(5, 3), width=2),
    'source': dict(color='#d9a860', name='Source reference (advisory hint)', dash=(3, 2), width=1),
}


def _group(kind):
    head = str(kind or '').split(':', 1)[0]
    return head if head in GROUP_STYLE else 'scheduler'


def _clip(value, limit):
    text = ' '.join(str(value or '').split())
    return text if len(text) <= limit else text[:max(0, limit - 1)] + '…'


def _set_text(widget, text):
    widget.configure(state='normal')
    widget.delete('1.0', 'end')
    widget.insert('1.0', str(text))
    widget.configure(state='disabled')


def _source(parent, store, state):
    if store is None and parent is not None:
        candidate = getattr(parent, 'store', None)
        if candidate is not None and (callable(getattr(candidate, 'get', None)) or callable(getattr(candidate, 'read', None))):
            store = candidate
    if state is None and parent is not None:
        for name in ('state', 's', 'snapshot'):
            value = getattr(parent, name, None)
            if isinstance(value, dict):
                state = value
                break
    if state is None and store is not None and callable(getattr(store, 'read', None)):
        try:
            state = store.read()
        except Exception:
            state = None
    require(isinstance(state, dict), 'Open Design graph with a ledger snapshot')
    return store, state


class DesignGraphWindow(Window):
    """Focused, read-only interactive graph. Refocus/follow only changes the local view."""

    def __init__(self, parent=None, store=None, state=None, focus=None, task=None, feature=None,
                 path=None, on_focus=None):
        if parent is None:
            parent = getattr(tk, '_default_root', None)
        require(parent is not None, 'Open Design graph from a Tk parent window')
        super().__init__(parent)
        store, state = _source(parent, store, state)
        self.parent_ref = parent
        self.store, self.state, self.on_focus = store, state, on_focus
        self.graph = None
        self.nodes, self.edges = [], []
        self.focus = None
        self.selected = None
        self.history = []
        self.error = None
        self.status = ''
        self.truncated = False
        self.unknown, self.notes, self.totals = [], [], {}
        self.node_items = {}
        self.edge_items = []
        self.links = []
        self.link_buttons = []
        self.omitted_links = 0
        self.edge_groups = {g: 0 for g in GROUP_ORDER}
        self._pair_lanes = {}
        self.title('Formics · Design graph · focused read-only')
        self.configure(bg=BG, padx=8, pady=6)
        try:
            self.geometry('1160x700')
            self.minsize(760, 480)
        except tk.TclError:
            pass
        self.header_label = tk.Label(self, text='Design graph · focused read-only · scheduler, design and advisory source links stay separate',
                                     bg=BG, fg=ACCENT, anchor='w', justify='left', font=('Segoe UI', 11, 'bold'))
        self.header_label.pack(fill='x')
        self.status_label = tk.Label(self, text='', bg=BG, fg=TEXT, anchor='w', justify='left',
                                     wraplength=1100, font=('Segoe UI', 9, 'bold'))
        self.status_label.pack(fill='x', pady=(2, 2))
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x', pady=(1, 2))
        tk.Label(bar, text='Focus (task, path or design section)', bg=BG, fg=MUTED).pack(side='left')
        self.focus_var = tk.StringVar(self, value='')
        self.focus_entry = tk.Entry(bar, textvariable=self.focus_var, width=38)
        self.focus_entry.pack(side='left', padx=(4, 4))
        self.focus_entry.bind('<Return>', lambda _e: self.do_refocus())
        tk.Button(bar, text='Refocus', command=self.do_refocus).pack(side='left', padx=(0, 4))
        self.back_button = tk.Button(bar, text='Back', command=self.back, state='disabled')
        self.back_button.pack(side='left')
        legend = tk.Frame(self, bg=BG)
        legend.pack(fill='x', pady=(1, 3))
        self.legend_labels = []
        for group in GROUP_ORDER:
            style = GROUP_STYLE[group]
            label = tk.Label(legend, text=style['name'] + ' (0)', bg=BG, fg=style['color'],
                             font=('Segoe UI', 8, 'bold'))
            label.pack(side='left', padx=(0, 12))
            self.legend_labels.append(dict(group=group, label=label))
        self.legend_text = ''
        main = tk.Frame(self, bg=BG)
        main.pack(fill='both', expand=True)
        self.canvas = tk.Canvas(main, width=900, height=450, bg=PANEL, highlightthickness=1,
                                highlightbackground='#3a3a3a')
        self.canvas.pack(side='left', fill='both', expand=True)
        side = tk.Frame(main, bg=BG, width=330)
        side.pack(side='left', fill='y', padx=(8, 0))
        tk.Label(side, text='Selected node & links', bg=BG, fg=ACCENT, anchor='w', font=('Segoe UI', 9, 'bold')).pack(fill='x')
        self.detail_text = tk.Text(side, height=15, width=42, wrap='word', bg=PANEL, fg=TEXT,
                                   relief='flat', font=('Segoe UI', 9), state='disabled')
        self.detail_text.pack(fill='x', pady=(2, 5))
        self.link_frame = tk.Frame(side, bg=BG)
        self.link_frame.pack(fill='x')
        tk.Label(side, text='Read-only notes · advisory / omitted / dynamic', bg=BG, fg=ACCENT,
                 anchor='w', font=('Segoe UI', 9, 'bold')).pack(fill='x', pady=(6, 0))
        self.notes_text = tk.Text(side, height=8, width=42, wrap='word', bg=PANEL, fg=MUTED,
                                  relief='flat', font=('Segoe UI', 8), state='disabled')
        self.notes_text.pack(fill='x', pady=(2, 0))
        # Canvas click/double-click are wired to node items; buttons/methods work headless too.
        self.canvas.tag_bind('node', '<Button-1>', self._on_node_click)
        self.canvas.tag_bind('node', '<Double-Button-1>', self._on_node_activate)
        focus_arg = self._initial_focus(focus=focus, task=task, feature=feature, path=path)
        self._go(focus_arg, initial=True, record_history=False)

    # ------------------------------------------------------------ focus resolution
    def _initial_focus(self, *, focus=None, task=None, feature=None, path=None):
        if focus is not None:
            return focus
        if task is not None:
            return task
        if path is not None:
            return path
        if feature is not None:
            require(isinstance(feature, str) and 0 < len(feature.strip()) <= 160, 'feature must be 1-160 characters')
            text = feature.strip()
            try:
                sections = design.view(self.state).get('sections') or {}
            except (TypeError, AttributeError):
                sections = {}
            if text in sections:
                return text
            hits = []
            for key, row in sections.items():
                if not isinstance(row, dict):
                    continue
                versions = [v for v in (row.get('versions') or []) if isinstance(v, dict)]
                title = str((versions[-1] if versions else {}).get('title') or '')
                hay = (str(key) + ' ' + title).casefold()
                if text.casefold() in (str(key).casefold(), title.casefold()) or text.casefold() in hay:
                    hits.append(key)
            return hits[0] if len(hits) == 1 else text
        return None

    @staticmethod
    def _focus_node_id(focus):
        if not isinstance(focus, dict) or not focus.get('key'):
            return None
        return ('task:' if focus.get('kind') == 'task' else 'design:') + str(focus['key'])

    def _focus_target(self):
        return self._focus_node_id(self.focus)

    def _focus_value(self):
        if isinstance(self.focus, dict) and self.focus.get('key') is not None:
            return str(self.focus['key'])
        return None

    # ------------------------------------------------------------ graph build / refocus
    def _go(self, focus_value, *, initial=False, record_history=False):
        previous = self._focus_value() if not initial else None
        try:
            graph = architecture_export.build(self.store, self.state, focus=focus_value)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            self.error = str(exc)[:300]
            self.status = 'error'
            self.status_label.configure(text='Graph focus unavailable · ' + _clip(self.error, 220) +
                                             ' · supply a recorded task ID, project path or design section')
            if initial:
                self.graph = None
                self.nodes, self.edges = [], []
                self.focus, self.selected = None, None
                self.history = []
                self._draw()
                _set_text(self.detail_text, 'Graph focus unavailable: ' + self.error)
                _set_text(self.notes_text, 'No graph is shown. Nothing was changed; adjust the focus and try again.')
                self._update_controls()
            return False
        self.graph = graph
        self.error = None
        self.nodes = list(graph.get('nodes') or [])
        self.edges = list(graph.get('edges') or [])
        self.focus = graph.get('focus')
        self.truncated = bool(graph.get('truncated'))
        self.unknown = list(graph.get('unknown') or [])
        self.notes = list(graph.get('notes') or [])
        self.totals = dict(graph.get('totals') or {})
        fs = self._focus_target()
        ids = [n['id'] for n in self.nodes if isinstance(n, dict) and n.get('id')]
        self.selected = fs if fs in ids else (ids[0] if ids else None)
        if record_history:
            self.history.append(previous)
        self.focus_var.set('' if not self.focus else str(self.focus.get('key')))
        self._draw()
        self._render_detail()
        self._render_notes()
        self._update_controls()
        cb = self.on_focus
        if callable(cb):
            try:
                cb(fs)
            except Exception:
                pass
        return True

    def refocus(self, target):
        """Follow a node/link and recenter the bounded graph on a task, path or design section."""
        require(isinstance(target, str) and 0 < len(target.strip()) <= 400, 'Supply a task, path, design section or node id')
        target = target.strip()
        if target.startswith(('task:', 'design:')):
            target = target.split(':', 1)[1]
        before = self._focus_value()
        ok = self._go(target, initial=False, record_history=False)
        if ok:
            self.history.append(before)
            self._update_controls()
        return ok

    def do_refocus(self):
        return self.refocus(self.focus_var.get())

    def back(self):
        """Return to the previous focus in this window's local history (no state is changed)."""
        if not self.history or self.graph is None and not self.history:
            return False
        target = self.history.pop()
        if target is None:
            return self._go(None, initial=False, record_history=False)
        ok = self._go(target, initial=False, record_history=False)
        if not ok:
            self.history.append(target)
        return ok

    def _update_controls(self):
        try:
            self.back_button.configure(state='normal' if self.history else 'disabled')
        except tk.TclError:
            pass

    # ------------------------------------------------------------ drawing
    def _draw(self):
        self.canvas.delete('all')
        self.node_items = {}
        self.edge_items = []
        self._pair_lanes = {}
        counts = {g: 0 for g in GROUP_ORDER}
        for e in self.edges:
            g = _group(e.get('kind'))
            counts[g] = counts.get(g, 0) + 1
        self.edge_groups = counts
        for item in self.legend_labels:
            g = item['group']
            item['label'].configure(text=GROUP_STYLE[g]['name'] + ' (' + str(counts[g]) + ')')
        self.legend_text = ' | '.join(GROUP_STYLE[g]['name'] + ' (' + str(counts[g]) + ')' for g in GROUP_ORDER)
        if not self.nodes:
            self.canvas.configure(scrollregion=(0, 0, 900, 300), height=300)
            self.canvas.create_text(24, 24, anchor='nw', text='No recorded nodes in this focused view.',
                                    fill=MUTED, font=('Segoe UI', 10), tags=('empty',))
            return
        n = len(self.nodes)
        cols = max(1, min(6, int(math.ceil(math.sqrt(n * 1.5)))))
        rows = int(math.ceil(n / cols))
        width = 900
        gap_x, gap_y = 12, 16
        box_w = (width - gap_x * (cols + 1)) / cols
        box_h = 44
        top = 10
        full_h = max(300, top + rows * (box_h + gap_y) + 8)
        self.canvas.configure(scrollregion=(0, 0, width, full_h), height=min(450, full_h))
        pos = {}
        for idx, node in enumerate(self.nodes):
            mid = node.get('id')
            col, row = idx % cols, idx // cols
            x = gap_x + col * (box_w + gap_x)
            y = top + row * (box_h + gap_y)
            pos[mid] = (x, y, box_w, box_h)
        # Edges first (behind nodes), with separate colour/dash per family and small lanes so
        # overlapping link kinds between the same pair remain distinguishable.
        for eidx, e in enumerate(self.edges):
            sp, tp = pos.get(e.get('source')), pos.get(e.get('target'))
            if not sp or not tp:
                continue
            group = _group(e.get('kind'))
            style = GROUP_STYLE[group]
            sx, sy = sp[0] + sp[2] / 2, sp[1] + sp[3] / 2
            tx, ty = tp[0] + tp[2] / 2, tp[1] + tp[3] / 2
            pair = (e.get('source'), e.get('target'))
            lane = self._pair_lanes.get(pair, 0)
            self._pair_lanes[pair] = lane + 1
            dx, dy = tx - sx, ty - sy
            length = math.hypot(dx, dy) or 1.0
            shift = ((lane % 5) - 2) * 3.0
            px, py = -dy / length * shift, dx / length * shift
            x1, y1, x2, y2 = sx + px, sy + py, tx + px, ty + py
            dash = style['dash']
            line = self.canvas.create_line(x1, y1, x2, y2, fill=style['color'], width=style['width'],
                                           dash=dash, tags=('edge', 'edge:' + str(eidx)))
            # Arrowhead just outside the target box.
            stop = max(0.35, 1.0 - (box_h * 0.55) / length)
            ax, ay = x1 + dx * stop, y1 + dy * stop
            ux, uy = dx / length, dy / length
            size = 7
            tri = self.canvas.create_polygon(
                ax + ux * size, ay + uy * size,
                ax - uy * size * 0.55 - ux * 2, ay + ux * size * 0.55 - uy * 2,
                ax + uy * size * 0.55 - ux * 2, ay - ux * size * 0.55 - uy * 2,
                fill=style['color'], outline=style['color'], tags=('edge', 'edge:' + str(eidx)))
            self.edge_items.append(dict(edge=e, index=eidx, line=line, arrow=tri, kind=e.get('kind'),
                                        group=group, advisory=bool(e.get('advisory')),
                                        color=style['color'], dash=dash, label=e.get('label') or '',
                                        source=e.get('source'), target=e.get('target')))
        # Nodes on top.
        for idx, node in enumerate(self.nodes):
            mid = node.get('id')
            x, y, w, h = pos[mid]
            is_design = node.get('kind') == 'design'
            fill, outline = ('#332c42', '#b9a0e6') if is_design else ('#2a333d', '#7fa6cc')
            rect = self.canvas.create_rectangle(x, y, x + w, y + h, fill=fill, outline=outline,
                                                width=2, tags=('node', 'node:' + str(mid)))
            text = self.canvas.create_text(x + w / 2, y + h / 2, text=_clip(node.get('label'), 34),
                                           fill=TEXT, font=('Segoe UI', 8), width=max(40, w - 10),
                                           justify='center', tags=('node', 'node:' + str(mid)))
            self.node_items[mid] = dict(rect=rect, text=text, node=node, x=x, y=y, w=w, h=h,
                                        kind=node.get('kind'), base_outline=outline)
        self._mark_selection()

    def _mark_selection(self):
        for mid, item in self.node_items.items():
            selected = mid == self.selected
            try:
                self.canvas.itemconfigure(item['rect'], outline=('#ffffff' if selected else item['base_outline']),
                                          width=(3 if selected else 2))
            except tk.TclError:
                pass

    # ------------------------------------------------------------ selection / links
    def select_node(self, node_id):
        """Select one node in the current focused graph and show its facts and links."""
        if node_id not in self.node_items:
            return False
        self.selected = node_id
        self._mark_selection()
        self._render_detail()
        return True

    def _on_node_click(self, event):
        try:
            for item in self.canvas.find_withtag('current'):
                for tag in self.canvas.gettags(item):
                    if tag.startswith('node:') and tag[5:] in self.node_items:
                        self.select_node(tag[5:])
                        return 'break'
        except tk.TclError:
            pass
        return None

    def _on_node_activate(self, event):
        target = None
        try:
            for item in self.canvas.find_withtag('current'):
                for tag in self.canvas.gettags(item):
                    if tag.startswith('node:') and tag[5:] in self.node_items:
                        target = tag[5:]
                        break
        except tk.TclError:
            target = None
        if target:
            self.select_node(target)
            self.refocus(target)
            return 'break'
        return None

    def _render_detail(self):
        for child in list(self.link_frame.winfo_children()):
            try:
                child.destroy()
            except tk.TclError:
                pass
        self.links = []
        self.link_buttons = []
        self.omitted_links = 0
        node = next((n for n in self.nodes if n.get('id') == self.selected), None)
        if node is None:
            _set_text(self.detail_text, 'Select a node to inspect its recorded facts and links.\n'
                                        'Source-reference hints are advisory and never dispatch dependencies.')
            return
        lines = ['Node: ' + str(node.get('id')), 'Label: ' + str(node.get('label') or ''),
                 'Kind: ' + str(node.get('kind'))]
        if node.get('kind') == 'task':
            lines += ['Task: ' + str(node.get('key')), 'Path: ' + str(node.get('path') or '—'),
                      'Status: ' + str(node.get('status') or '—'), 'Role: ' + str(node.get('role') or '—'),
                      'Attempts: ' + str(node.get('attempts')), 'Checks: ' + str(node.get('checks'))
                      + (' (failed)' if node.get('checks_failed') else ''),
                      'Verified: ' + ('yes' if node.get('verified') else 'no')]
        else:
            lines += ['Design section: ' + str(node.get('key')), 'Title: ' + str(node.get('title') or '—'),
                      'Version: ' + str(node.get('version')), 'Retired: ' + ('yes' if node.get('retired') else 'no'),
                      'Recorded versions: ' + str(node.get('versions'))]
        if isinstance(self.focus, dict):
            lines.append('Focused graph: ' + str(self.focus.get('kind')) + ' ' + str(self.focus.get('key')))
        incident = [e for e in self.edges if e.get('source') == self.selected or e.get('target') == self.selected]
        lines.append('')
        lines.append('Incident links: ' + str(len(incident)) + ' (source-reference hints are advisory)')
        if not incident:
            lines.append('No recorded links touch this node in the focused view.')
        for e in incident[:MAX_DETAIL_LINKS]:
            out = e.get('source') == self.selected
            other = e.get('target') if out else e.get('source')
            group = _group(e.get('kind'))
            advisory = bool(e.get('advisory'))
            link = dict(edge=e, direction='out' if out else 'in', other=other, other_key=str(other).split(':', 1)[-1],
                        kind=e.get('kind'), group=group, label=e.get('label') or '', advisory=advisory,
                        source=e.get('source'), target=e.get('target'))
            self.links.append(link)
            arrow = '→' if out else '←'
            tag = ' [advisory hint]' if advisory else ''
            full = f"{arrow} {other} · {e.get('kind')} · {e.get('label') or ''}{tag}"
            lines.append('  ' + full)
            button = tk.Button(self.link_frame, text='Follow ' + _clip(full, MAX_LINK_TEXT), anchor='w',
                               justify='left', command=lambda l=link: self.follow_link(l))
            button.pack(fill='x', pady=1)
            self.link_buttons.append(dict(link=link, label=full, button=button))
        self.omitted_links = max(0, len(incident) - len(self.links))
        if self.omitted_links:
            lines.append('  … ' + str(self.omitted_links) + ' more links omitted from this panel (still present in the bounded graph).')
        _set_text(self.detail_text, '\n'.join(lines))

    def _render_notes(self):
        totals = self.totals
        lines = []
        lines.append('Shown ' + str(len(self.nodes)) + ' of ' + str(totals.get('nodes_available', len(self.nodes)))
                     + ' nodes and ' + str(len(self.edges)) + ' of ' + str(totals.get('edges_available', len(self.edges)))
                     + ' edges (bounds ' + str(architecture_export.MAX_NODES) + '/' + str(architecture_export.MAX_EDGES) + ').')
        for field in ('omitted_nodes', 'omitted_edges'):
            n = int(totals.get(field) or 0)
            if n:
                lines.append(str(n) + ' ' + field.replace('_', ' ') + ' by the bounded export; narrow with focus to inspect more.')
        if self.truncated:
            lines.append('Bounded output is truncated; omitted links/nodes are not guessed.')
        for note in self.notes:
            lines.append('- ' + str(note))
        if self.unknown:
            lines.append('Unknown / dynamic source hints (' + str(len(self.unknown)) + ', not guessed):')
            for row in self.unknown[:architecture_export.MAX_UNKNOWN]:
                if isinstance(row, dict):
                    lines.append('  · [' + str(row.get('kind') or 'unknown') + '] ' + _clip(row.get('text') or '', 180))
                else:
                    lines.append('  · ' + _clip(row, 180))
        else:
            lines.append('No unresolved/dynamic source hints were reported for this focused view.')
        _set_text(self.notes_text, '\n'.join(lines))
        self.status = self._status_text()
        self.status_label.configure(text=self.status)

    def _status_text(self):
        t = self.totals
        bits = ['Design graph']
        if isinstance(self.focus, dict):
            bits.append('focus ' + str(self.focus.get('kind')) + ' ' + str(self.focus.get('key')))
        else:
            bits.append('full recorded graph')
        bits.append(str(len(self.nodes)) + ' of ' + str(t.get('nodes_available', len(self.nodes))) + ' nodes')
        bits.append(str(len(self.edges)) + ' of ' + str(t.get('edges_available', len(self.edges))) + ' edges')
        if self.truncated or t.get('omitted_nodes') or t.get('omitted_edges'):
            bits.append('truncated/bounded · omitted ' + str(t.get('omitted_nodes', 0)) + ' node(s), '
                        + str(t.get('omitted_edges', 0)) + ' edge(s)')
        bits.append('source hints advisory')
        return ' · '.join(bits)

    # ------------------------------------------------------------ following links
    def follow_link(self, link_or_index):
        """Follow one link from the selected node and recenter the bounded graph on the other endpoint."""
        if type(link_or_index) is int:
            require(0 <= link_or_index < len(self.links), 'Link index is out of range')
            link = self.links[link_or_index]
        else:
            link = link_or_index
        require(isinstance(link, dict) and isinstance(link.get('other'), str), 'Supply a link from the selected node')
        return self.refocus(link['other'])


GraphWindow = DesignGraphWindow


def open_graph(parent=None, store=None, state=None, focus=None, task=None, feature=None, path=None,
               on_focus=None):
    """Open the focused read-only Design graph from a task, feature (design section), file or focus."""
    return DesignGraphWindow(parent, store=store, state=state, focus=focus, task=task, feature=feature,
                             path=path, on_focus=on_focus)


open_design_graph = open_graph
