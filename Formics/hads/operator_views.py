"""Operator-facing Tk views: Tasks tree + close-out note, Memory gaps,
and read-only Run diagnostics.

Nothing here is wired into Monitor or panels by this lane; `open_tasks_tree`, `open_memory_gaps`
and `open_run_diagnostics` are the lead hooks. The windows never write the project or ledger
except the single explicit, confirmation-guarded operator close-out note on a *closed finished
manager*, which calls the existing `hierarchy.record_closeout(..., actor='operator')` (same
validation and additive write only; no role, retirement, status or authority change). The Run
diagnostics window adds manual-only developer actions: Preview/Copy/Save diagnostic report
(clipboard/save path injectable; Save writes only the bounded report text to the explicitly
chosen local path via diagnostic_report.save) and read-only Check storage / Storage details
(storage_report.brief/report + read-only storage_maintenance policy/admission state). No
provider imports, probes, model calls, upload/telemetry, deletion/GC/prune, repair or work
start/stop/retry exist in this module; errors are shown inside the window and never crash the
monitor. Hidden-root tests live in tests/test_operator_views.py (written, not run here).
"""
import tkinter as tk
from tkinter import ttk, messagebox

from . import context, diagnostic_report, hierarchy, run_diagnostics, storage_maintenance, storage_report, tasks_tree
from .dpi import px
from .theme import ACCENT as AMBER, BG, EMPHASIS as GREEN, GREY, RED
from .theme import Window

GAP_STATES = ('All', 'open', 'finished')
CLOSEOUT_NOTE_MAX = hierarchy.MAX_CLOSEOUT
REPORT_SECTIONS = ('Run & flags', 'Stage & retry', 'Resumed work', 'Question routing', 'Effective limits',
                   'Amounts (billing unverified)', 'Readiness & gates', 'Boundaries')
WINDOW_SECTIONS = ('Full report', 'Diagnostic report', 'Storage check', 'Storage details', *REPORT_SECTIONS)


# ---------------------------------------------------------------- source resolution (Panel/Monitor/Inventory)

def _dict_attr(obj, name):
    try:
        val = getattr(obj, name, None)
    except Exception:
        return None
    return val if isinstance(val, dict) else None


def _parent_state(parent):
    """Snapshot from Panel (.state), Inventory (.s), Monitor (.data['state']) or a generic parent.

    Tk widgets expose methods such as state(); only real dict snapshots count. A Toplevel's
    inherited `state`/`title` methods are never treated as data and no Toplevel method names are
    assigned as instance attributes by these windows."""
    if parent is None:
        return None
    for name in ('state', 's', 'snapshot'):
        val = _dict_attr(parent, name)
        if val is not None:
            return val
    try:
        data = getattr(parent, 'data', None)
    except Exception:
        data = None
    if isinstance(data, dict):
        if isinstance(data.get('state'), dict):
            return data['state']
        if 'tasks' in data or 'build' in data:
            return data
    try:
        panel = getattr(parent, 'panel', None)
    except Exception:
        panel = None
    if panel is not None and panel is not parent:
        val = _dict_attr(panel, 'state')
        if val is not None:
            return val
    return None


def _parent_store(parent):
    if parent is None:
        return None
    try:
        val = getattr(parent, 'store', None)
    except Exception:
        val = None
    if val is not None and not callable(val) and (hasattr(val, 'get') or hasattr(val, 'read')):
        return val
    try:
        panel = getattr(parent, 'panel', None)
    except Exception:
        panel = None
    if panel is not None and panel is not parent:
        val = getattr(panel, 'store', None)
        if val is not None and not callable(val) and (hasattr(val, 'get') or hasattr(val, 'read')):
            return val
    project = getattr(parent, 'project', None)
    home = getattr(parent, 'home', None)
    if isinstance(project, str) and project and home is not None and not callable(home):
        try:
            from .store import Store
            return Store(project, home)
        except Exception:
            return None
    return None


def _source(parent=None, store=None, state=None, kind='this view'):
    """(store, snapshot) from explicit args or a Panel / Inventory / Monitor-like parent.

    Raises ValueError when no usable project state can be resolved; the windows catch it and show
    an unavailable/read-only message instead of crashing."""
    if store is None:
        store = _parent_store(parent)
    if state is None:
        state = _parent_state(parent)
    error = None
    if state is None and store is not None and callable(getattr(store, 'read', None)):
        try:
            state = store.read()
        except Exception as exc:
            error = 'Could not read the project ledger (' + type(exc).__name__ + '): ' + str(exc)[:160]
    if not isinstance(state, dict):
        raise ValueError(error or ('Open ' + kind + ' from Monitor or a project panel, or supply store/state.'))
    return store, state


def _writable(store):
    return bool(store is not None and callable(getattr(store, 'edit', None)) and callable(getattr(store, 'read', None)))


def _latest_state(store, parent, current):
    """(state, error) for Refresh: the latest ledger when readable, else the parent's snapshot."""
    if store is not None and callable(getattr(store, 'read', None)):
        try:
            return store.read(), None
        except Exception as exc:
            return None, 'Could not read the latest ledger (' + type(exc).__name__ + '): ' + str(exc)[:180]
    st = _parent_state(parent)
    if isinstance(st, dict):
        return st, None
    if isinstance(current, dict):
        return current, None
    return None, 'Project state is unavailable.'


def _set_text(widget, text):
    widget.configure(state='normal')
    widget.delete('1.0', 'end')
    widget.insert('1.0', text)
    widget.configure(state='disabled')


def _at(value):
    return 'not recorded' if value in (None, '') else str(value)


# ---------------------------------------------------------------- pure text helpers (testable without Tk)

def gap_detail_text(row, page=None):
    """Plain text for one memory-gap row. Never resolves or prints private/assignment/department
    record text: only the recorded ref handle, scope and non-leaking kind/readable hint appear.
    A readable global requirement's text is fetched separately via context.record_page in the
    read-only record pane (opened explicitly by the operator)."""
    row = row if isinstance(row, dict) else {}
    latest = row.get('latest') if isinstance(row.get('latest'), dict) else {}
    lines = [f"TASK {row.get('task')} · {row.get('path') or '(no path)'}",
             f"Status: {row.get('status')} · " + ('finished (verified)' if row.get('finished') else 'open'),
             f"Counts: omitted {row.get('omitted_total', 0)} · partial {row.get('partial_total', 0)}"
             f" · complete {row.get('complete', 0)} · unavailable pins {row.get('unavailable_pins', 0)}",
             f"Latest prompt memory report: at {_at(latest.get('at'))} · call {_at(latest.get('call'))}"]
    if 'memory_requests' in row:
        lines.append(f"Memory requests: {row.get('memory_requests', 0)} (count only)")
    if 'memory_pins' in row:
        lines.append(f"Memory pins: {row.get('memory_pins', 0)} (count only; pin IDs are never shown)")
    history = [h for h in (row.get('history') or []) if isinstance(h, dict)]
    if history:
        lines.append('History:')
        for i, h in enumerate(history):
            lines.append(f"  {i}: at {_at(h.get('at'))} · call {_at(h.get('call'))}"
                         f" · complete {_at(h.get('complete'))} · omitted {_at(h.get('omitted'))}"
                         f" · partial {_at(h.get('partial'))}")
    else:
        lines.append('History: none recorded')
    for key, label in (('omitted', 'Omitted'), ('partial', 'Partial')):
        refs = [r for r in (row.get(key) or []) if isinstance(r, dict)]
        lines.append(f"{label} references ({len(refs)}):")
        for r in refs:
            scope, kind, readable = r.get('scope'), r.get('kind') or 'unknown', r.get('readable') is True
            if scope == 'global':
                if readable and kind == 'requirement':
                    hint = 'readable global requirement — select it to view the recorded text below'
                elif kind == 'lesson':
                    hint = 'advisory lesson — read with lessons (text is not shown here)'
                else:
                    hint = 'not readable here (stale/superseded/unknown global record or legacy hint)'
            else:
                hint = 'opaque handle — text is never shown here; deliver it for its assignment scope'
            lines.append(f"  {r.get('ref')} · scope {scope or 'unknown'} · kind {kind} · {hint}")
        if not refs:
            lines.append('  none')
    if isinstance(page, dict) and isinstance(page.get('unreported'), dict):
        u = page['unreported']
        lines.append(f"Unreported coverage: {u.get('assignments', 0)} assignment(s) with no recorded report"
                     f" (attempted {u.get('attempted', 0)}, not attempted {u.get('not_attempted', 0)})"
                     f" · reported {u.get('reported', 0)} of {u.get('scoped', 0)} scoped")
        if u.get('note'):
            lines.append('Coverage note: ' + str(u['note']))
    if isinstance(page, dict) and page.get('hint'):
        lines.append('Hint: ' + str(page['hint']))
    lines.append('Read only: this window never writes, approves, delivers or resolves memory. '
                 'Opaque handles stay opaque; only readable global requirements can open a record page.')
    return '\n'.join(lines)


def report_sections(full_text):
    """Split run_diagnostics.describe() text into ordered (title, block) sections for the window.

    Formatting-only; markers are the exact top-level headings emitted by run_diagnostics.describe.
    Unknown/legacy text simply yields fewer blocks; the Full report view is always the untouched text."""
    lines = str(full_text or '').splitlines()
    markers = [('Run & flags', 'Run diagnostics'), ('Stage & retry', 'Stage:'), ('Resumed work', 'Resumed work:'),
               ('Question routing', 'Question routing'), ('Effective limits', 'Effective limits:'),
               ('Amounts (billing unverified)', 'Amounts ('), ('Readiness & gates', 'Local readiness (preflight):'),
               ('Boundaries', 'Startup pause boundary:'), ('__task__', 'Task focus:'),
               ('__footer__', 'Read-only operator diagnostics.')]
    found = []
    for title, prefix in markers:
        idx = next((i for i, line in enumerate(lines) if line.startswith(prefix)), None)
        if idx is not None:
            found.append((idx, title))
    found.sort()
    blocks = []
    for pos, (idx, title) in enumerate(found):
        end = found[pos + 1][0] if pos + 1 < len(found) else len(lines)
        text = '\n'.join(lines[idx:end]).rstrip()
        if title == '__task__':
            if blocks:
                blocks[0] = (blocks[0][0], blocks[0][1] + '\n' + text)
        elif title == '__footer__':
            continue
        else:
            blocks.append((title, text))
    return blocks


def section_text(full_text, title='Full report'):
    """Text for the chosen diagnostics section; 'Full report' is the full bounded describe() text."""
    if title in (None, '', 'Full report'):
        return str(full_text or '')
    for name, block in report_sections(full_text):
        if name == title:
            return block
    return '(No recorded rows for this section in the current run state.)'


# ---------------------------------------------------------------- Tasks tree + operator close-out

class TasksTree(Window):
    """Collapsible department → manager → worker tree (retired managers separate) with selection
    detail and a confirmation-guarded operator close-out note for closed finished managers."""

    def __init__(self, parent=None, store=None, state=None, filter_name='All', focus=None, search=None):
        super().__init__(parent)
        from . import panels
        self._panels = panels
        self.parent_ref = parent
        self.store = None
        self.snapshot = None
        self.view = None
        self.error = None
        self.focus_task = focus
        self.current_id = None
        self.detail_data = None
        self._items = {}
        self.title('Tasks tree · read-only · operator close-out')
        self.configure(bg=BG, padx=px(10), pady=px(8))
        try:
            self.geometry(f'{min(px(1180), self.winfo_screenwidth() - 60)}x{min(px(820), self.winfo_screenheight() - 110)}')
        except tk.TclError:
            pass
        panels.label(self, 'Tasks hierarchy · read-only', GREEN, 14).pack(fill='x')
        panels.label(self, 'Departments → managers → helpers. Retired managers are kept separate and never shown as active workers. '
                          'Read only except a confirmation-guarded close-out note on a closed finished manager.', GREY).pack(fill='x', pady=px(3))
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x')
        panels.label(bar, 'Filter', GREY).pack(side='left')
        self.filter = tk.StringVar(self, value=filter_name if filter_name not in (None, '') else 'All')
        self.filter_box = ttk.Combobox(bar, textvariable=self.filter, values=['All', *tasks_tree.STATUSES],
                                       state='readonly', width=11)
        self.filter_box.pack(side='left', padx=px(4))
        self.filter_box.bind('<<ComboboxSelected>>', lambda _e: self.apply_filters(reset=True))
        self.search_var = tk.StringVar(self, value=search or '')
        entry = ttk.Entry(bar, textvariable=self.search_var, width=32)
        entry.pack(side='left', fill='x', expand=True, padx=px(4))
        entry.bind('<Return>', lambda _e: self.apply_filters(reset=True))
        panels.button(bar, 'Search', lambda: self.apply_filters(reset=True), True).pack(side='left', padx=px(3))
        panels.button(bar, 'Clear', self.clear_filters).pack(side='left', padx=px(3))
        panels.button(bar, 'Refresh', self.refresh).pack(side='right', padx=px(3))

        box = tk.Frame(self, bg=BG)
        box.pack(fill='both', expand=True, pady=px(4))
        self.tree = ttk.Treeview(box, columns=('role', 'state', 'progress', 'hints'), show='tree headings',
                                 height=15, selectmode='browse')
        self.tree.heading('#0', text='Department / manager / task (retired marked)')
        self.tree.column('#0', width=px(360), minwidth=px(160), stretch=True)
        for col, heading, width in zip(self.tree['columns'], ('Role', 'State', 'Progress', 'Hints'),
                                       (105, 100, 85, 190)):
            self.tree.heading(col, text=heading)
            self.tree.column(col, width=px(width), minwidth=px(45), stretch=False)
        scroll = ttk.Scrollbar(box, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.tree.pack(fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', self.show_detail)

        self.summary = panels.label(self, '', GREEN)
        self.summary.pack(fill='x', pady=px(2))
        panels.label(self, 'Selection detail (read-only) · recorded metadata and close-out/retirement only; no brief, prompt or review text', GREY).pack(fill='x')
        self.detail = panels.area(self, 10)
        self.detail.pack(fill='both', expand=True, pady=px(3))

        self.close_frame = tk.Frame(self, bg=BG)
        self.close_frame.pack(fill='x')
        panels.label(self.close_frame, 'Close-out note (closed finished manager only):', GREEN).pack(side='left')
        self.close_input = tk.StringVar(self)
        self.close_entry = ttk.Entry(self.close_frame, textvariable=self.close_input, width=60)
        self.close_entry.pack(side='left', fill='x', expand=True, padx=px(6))
        self.close_button = panels.button(self.close_frame, 'Record close-out note…', self.record_note, True)
        self.close_button.pack(side='right')
        self.close_hint = panels.label(self, '', GREY)
        self.close_hint.pack(fill='x', pady=px(1))
        self.action_note = panels.label(self, '', GREEN)
        self.action_note.pack(fill='x', pady=px(1))

        try:
            self.store, self.snapshot = _source(parent, store, state, 'Tasks tree')
            self.error = None
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self.store, self.snapshot, self.error = None, None, str(exc)[:240]
        self._sync_closeout()
        if self.snapshot is None:
            self._show_unavailable()
        else:
            self.apply_filters(reset=True)

    # ---- errors / state
    def _action_note(self, text, error=False):
        self.action_note.configure(text=str(text)[:420], fg=RED if error else GREEN)

    def _show_unavailable(self):
        message = 'Tasks tree unavailable: ' + (self.error or 'project state is unavailable') + '. Nothing was changed.'
        self.summary.configure(text=message[:300], fg=AMBER)
        self.tree.delete(*self.tree.get_children())
        self._items = {}
        self.detail_data = None
        self.current_id = None
        _set_text(self.detail, message)
        self._sync_closeout()

    def _fail(self, message):
        self.error = str(message)[:300]
        self.view = None
        self.tree.delete(*self.tree.get_children())
        self._items = {}
        self.detail_data = None
        self.current_id = None
        self.summary.configure(text=self.error, fg=RED)
        _set_text(self.detail, self.error)
        self._sync_closeout()

    # ---- filters / refresh
    def clear_filters(self):
        self.filter.set('All')
        self.search_var.set('')
        self.focus_task = None
        return self.apply_filters(reset=True)

    def apply_filters(self, reset=False, select=None):
        if not isinstance(self.snapshot, dict):
            self._show_unavailable()
            return None
        name = self.filter.get() or 'All'
        search = self.search_var.get().strip() or None
        try:
            view = tasks_tree.build(self.snapshot, filter_name=name, focus=self.focus_task, search=search)
        except ValueError as exc:
            if self.focus_task and str(exc).startswith('Unknown focus'):
                self.focus_task = None
                try:
                    view = tasks_tree.build(self.snapshot, filter_name=name, focus=None, search=search)
                except Exception as exc2:
                    self._fail('Tasks view unavailable (' + type(exc2).__name__ + '): ' + str(exc2)[:200])
                    return None
            else:
                self._fail('Tasks view unavailable: ' + str(exc)[:220])
                return None
        except Exception as exc:
            self._fail('Tasks view unavailable (' + type(exc).__name__ + '): ' + str(exc)[:200])
            return None
        self.view = view
        self.error = None
        try:
            self.filter_box.configure(values=view.get('filter_options') or ['All', *tasks_tree.STATUSES])
        except tk.TclError:
            pass
        self._populate(select if select is not None else self.current_id)
        return view

    def refresh(self, select=None):
        """Re-read the latest ledger snapshot, then rebuild the view and detail (errors stay in-window)."""
        state, err = _latest_state(self.store, self.parent_ref, self.snapshot)
        if err or not isinstance(state, dict):
            self._fail('Tasks tree unavailable: ' + (err or 'project state is unavailable'))
            return None
        self.snapshot = state
        if self.focus_task and self.focus_task not in (state.get('tasks') or {}):
            self.focus_task = None
        self.error = None
        return self.apply_filters(reset=False, select=select if select is not None else self.current_id)

    # ---- tree population
    def _populate(self, select_id=None):
        self.tree.delete(*self.tree.get_children())
        self._items = {}
        view = self.view
        if not isinstance(view, dict):
            self._show_unavailable()
            return

        def insert_node(node, parent_item):
            iid = 'task:' + str(node['id'])
            p = node.get('progress') or {}
            prefix = '[retired] ' if node.get('retired') else ('[manager] ' if node.get('is_manager') else '')
            label = prefix + str(node['id']) + ' · ' + str(node.get('path') or '')
            if node.get('orphan'):
                label += ' · orphan'
            elif node.get('cycle'):
                label += ' · cycle'
            if node.get('context_only'):
                label += ' · context'
            self.tree.insert(parent_item, 'end', iid=iid, text=label, open=True,
                             values=(node.get('role'), node.get('state'), f"{p.get('verified', 0)}/{p.get('total', 0)}",
                                     tasks_tree.hint_text(node)))
            self._items[iid] = ('task', node['id'])
            for c in node.get('children') or []:
                insert_node(c, iid)

        def group(iid, text, parent_item=''):
            self.tree.insert(parent_item, 'end', iid=iid, text=text, values=('', '', '', ''), open=True)
            self._items[iid] = ('group', None)

        def dept_label(d):
            b, z = d.get('budget'), d.get('spent')
            return (f"Department · {d.get('name')} · budget " + (f'${b:.2f}' if isinstance(b, (int, float)) else 'none')
                    + ' · spent ' + (f'${z:.4f}' if isinstance(z, (int, float)) else 'unavailable'))

        if view.get('mode') == 'flat':
            for n in view.get('flat') or []:
                insert_node(n, '')
        else:
            for d in view.get('departments') or []:
                gi = 'group:dept:' + str(d.get('key'))
                group(gi, dept_label(d))
                for n in d.get('managers') or []:
                    insert_node(n, gi)
                retired = d.get('retired_managers') or []
                if retired:
                    ri = 'group:retired:' + str(d.get('key'))
                    group(ri, f"Retired managers ({len(retired)}) · not active workers", gi)
                    for n in retired:
                        insert_node(n, ri)
            if view.get('ungrouped'):
                group('group:ungrouped', 'Ungrouped / root tasks (no department)')
                for n in view['ungrouped']:
                    insert_node(n, 'group:ungrouped')
            if view.get('ungrouped_retired'):
                group('group:ungrouped_retired', f"Ungrouped retired managers ({len(view['ungrouped_retired'])}) · not active workers")
                for n in view['ungrouped_retired']:
                    insert_node(n, 'group:ungrouped_retired')
            if view.get('orphans'):
                group('group:orphans', f"Orphans / unknown or missing parent ({len(view['orphans'])})")
                for n in view['orphans']:
                    insert_node(n, 'group:orphans')
            if view.get('cycles'):
                group('group:cycles', f"Unattached / parent cycle ({len(view['cycles'])})")
                for n in view['cycles']:
                    insert_node(n, 'group:cycles')

        self.summary.configure(
            text=(f"Showing {view.get('shown', 0)} of {view.get('total', 0)} task(s) · hidden {view.get('hidden', 0)}"
                  f" · cancelled {view.get('cancelled_shown', 0)}/{view.get('cancelled_total', 0)} shown"
                  f" · filter {view.get('filter_name', 'All')}"
                  + (f" · focus {view.get('focus')}" if view.get('focus') else '')
                  + (f" · search “{view.get('search')}”" if view.get('search') else '')
                  + (f" · orphans {view.get('orphan_count', 0)} · cycles {view.get('cycle_count', 0)}"
                     if view.get('orphan_count') or view.get('cycle_count') else '')), fg=GREEN)
        target = ('task:' + select_id) if select_id else None
        if target and target in self._items:
            self.tree.selection_set(target)
            self.tree.focus(target)
            self.show_detail()
            return
        first = next((iid for iid, info in self._items.items() if info[0] == 'task'), None)
        if first is not None:
            self.tree.selection_set(first)
            self.tree.focus(first)
            self.show_detail()
        else:
            self.current_id = None
            self.detail_data = None
            _set_text(self.detail, 'No tasks match this filter. Clear the search/filter to see all recorded tasks.')
            self._sync_closeout()

    # ---- selection detail / close-out
    def show_detail(self, event=None):
        selected = self.tree.selection()
        item = None
        if selected:
            info = self._items.get(selected[0])
            if info and info[0] == 'task':
                item = info[1]
        if item is None:
            self.current_id = None
            self.detail_data = None
            _set_text(self.detail, 'Group row selected. Select a task row for its detail; only closed finished managers offer a close-out note.')
            self._sync_closeout()
            return None
        try:
            d = tasks_tree.detail(self.snapshot, item)
        except Exception as exc:
            self.current_id = item
            self.detail_data = None
            _set_text(self.detail, 'Task detail unavailable (' + type(exc).__name__ + '): ' + str(exc)[:220])
            self._sync_closeout()
            return None
        self.current_id = item
        self.detail_data = d
        _set_text(self.detail, tasks_tree.render_detail(d))
        self._sync_closeout()
        return d

    def _sync_closeout(self):
        d = self.detail_data
        close = (d or {}).get('closeout') or {}
        writable = _writable(self.store)
        eligible = bool(d and d.get('can_record_closeout') and close.get('closed') and writable)
        state = 'normal' if eligible else 'disabled'
        try:
            self.close_entry.configure(state=state)
            self.close_button.configure(state=state)
        except tk.TclError:
            pass
        if eligible:
            hint = ('Close-out note is available for this closed finished manager. Confirmation is required; only the note and '
                    'bounded history are written — role, retirement, status and authority stay unchanged.')
        elif d and d.get('can_record_closeout') and not writable:
            hint = 'Read-only snapshot: this manager is closed, but no writable ledger is available to record a close-out note.'
        elif d and close.get('closed') is False and close.get('historical_closeouts'):
            hint = 'This manager is not closed now; earlier close-out notes are historical. A new note is available only after it finishes again.'
        elif d and d.get('is_manager'):
            hint = 'Close-out note recording is available only for a closed finished manager (retired, verified, all helpers terminal).'
        elif d:
            hint = 'This row is read-only; close-out notes apply only to a closed finished manager.'
        else:
            hint = 'Select a closed finished manager to record a close-out note. Every other row is read-only.'
        try:
            self.close_hint.configure(text=hint)
        except tk.TclError:
            pass

    def record_note(self):
        """Confirmation-guarded operator close-out note for the selected closed finished manager."""
        d = self.detail_data
        close = (d or {}).get('closeout') or {}
        if not (d and d.get('can_record_closeout') and close.get('closed')):
            self._action_note('Close-out not recorded: select a closed finished manager first.', error=True)
            return None
        if not _writable(self.store):
            self._action_note('Close-out not recorded: no writable ledger is available (read-only snapshot).', error=True)
            return None
        task, note = d['id'], self.close_input.get()
        try:
            clean = note.strip()
            preview = clean if len(clean) <= 160 else clean[:160] + '…'
            if not messagebox.askyesno('Record manager close-out?',
                                       'Record this close-out note for finished manager ' + task + '?\n\n' + preview
                                       + '\n\nOnly the note and bounded history are written; role, retirement, status and '
                                         'authority are unchanged. Reopening the manager makes this note historical.',
                                       parent=self):
                return False
            row = hierarchy.record_closeout(self.store, task, note, actor='operator')
        except (ValueError, OSError, TypeError) as exc:
            self._action_note('Close-out not recorded: ' + str(exc)[:240], error=True)
            return None
        except Exception as exc:
            self._action_note('Close-out not recorded (' + type(exc).__name__ + '): ' + str(exc)[:200], error=True)
            return None
        self.close_input.set('')
        self._action_note('Close-out note recorded for ' + task + ' by operator; role, retirement and authority unchanged.', error=False)
        self.refresh(select=task)
        return row


# ---------------------------------------------------------------- Memory gaps (read-only)

class MemoryGapsWindow(Window):
    """Read-only operator view over context.gap_page(..., hints=True) with filters, paging, latest
    report/history, non-leaking ref hints, readable global requirement paging via record_page and
    opaque handles that are never resolved or shown as text."""

    PAGE = 12

    def __init__(self, parent=None, store=None, state=None):
        super().__init__(parent)
        from . import panels
        self._panels = panels
        self.parent_ref = parent
        self.store = None
        self.snapshot = None
        self.error = None
        self.page_data = None
        self.records = []
        self.offset = 0
        self.current = None
        self.ref_entries = []
        self.record_ref = None
        self.record_offset = 0
        self.record_result = None
        self.record_text = ''
        self.title('Memory gaps · read-only')
        self.configure(bg=BG, padx=px(10), pady=px(8))
        try:
            self.geometry(f'{min(px(1180), self.winfo_screenwidth() - 60)}x{min(px(840), self.winfo_screenheight() - 100)}')
        except tk.TclError:
            pass
        panels.label(self, 'Memory gaps · assignment prompt memory coverage', GREEN, 14).pack(fill='x')
        panels.label(self, 'Read only · open work first · no briefs or prompt text · private/department refs stay opaque handles.',
                     GREY).pack(fill='x', pady=px(3))
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x')
        panels.label(bar, 'State', GREY).pack(side='left')
        self.state_filter = tk.StringVar(self, value='All')
        sb = ttk.Combobox(bar, textvariable=self.state_filter, values=GAP_STATES, state='readonly', width=8)
        sb.pack(side='left', padx=px(3))
        sb.bind('<<ComboboxSelected>>', lambda _e: self.apply_filters(reset=True))
        panels.label(bar, 'Task', GREY).pack(side='left', padx=(px(6), 0))
        self.task_var = tk.StringVar(self)
        te = ttk.Entry(bar, textvariable=self.task_var, width=16)
        te.pack(side='left', padx=px(3))
        te.bind('<Return>', lambda _e: self.apply_filters(reset=True))
        panels.label(bar, 'Query', GREY).pack(side='left', padx=(px(6), 0))
        self.query_var = tk.StringVar(self)
        qe = ttk.Entry(bar, textvariable=self.query_var, width=22)
        qe.pack(side='left', fill='x', expand=True, padx=px(3))
        qe.bind('<Return>', lambda _e: self.apply_filters(reset=True))
        panels.button(bar, 'Apply', lambda: self.apply_filters(reset=True), True).pack(side='left', padx=px(3))
        panels.button(bar, 'Clear', self.clear_filters).pack(side='left', padx=px(3))
        panels.button(bar, 'Refresh', self.refresh).pack(side='right', padx=px(3))

        self.summary = panels.label(self, '', GREEN)
        self.summary.pack(fill='x', pady=px(2))
        box = tk.Frame(self, bg=BG)
        box.pack(fill='x', pady=px(2))
        cols = ('task', 'state', 'omitted', 'partial', 'complete', 'unavail', 'requests', 'pins', 'latest', 'history')
        self.rows = ttk.Treeview(box, columns=cols, show='headings', height=6, selectmode='browse')
        for col, heading, width in zip(cols, ('Task', 'State', 'Omitted', 'Partial', 'Complete', 'Unavail. pins',
                                               'Mem. requests', 'Mem. pins', 'Latest at / call', 'History'), 
                                       (115, 105, 62, 60, 68, 82, 92, 72, 190, 55)):
            self.rows.heading(col, text=heading)
            self.rows.column(col, width=px(width), minwidth=px(38), stretch=False)
        scroll = ttk.Scrollbar(box, command=self.rows.yview)
        self.rows.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.rows.pack(fill='x')
        self.rows.bind('<<TreeviewSelect>>', self.show_detail)
        nav = tk.Frame(self, bg=BG)
        nav.pack(fill='x')
        self.prev_button = panels.button(nav, 'Previous', lambda: self.page(-1))
        self.prev_button.pack(side='left')
        self.next_button = panels.button(nav, 'Next', lambda: self.page(1))
        self.next_button.pack(side='left', padx=px(4))
        panels.label(nav, 'Paging applies after state/task/query filters. Counters are counts only; pin IDs are never shown.',
                     GREY).pack(side='left', padx=px(8))

        self.detail = panels.area(self, 9)
        self.detail.pack(fill='both', expand=True, pady=px(3))
        ref_frame = tk.Frame(self, bg=BG)
        ref_frame.pack(fill='x')
        panels.label(ref_frame, 'References for the selected task (readable global requirements only can open text; opaque handles stay opaque)',
                     GREY).pack(side='left')
        rbox = tk.Frame(self, bg=BG)
        rbox.pack(fill='x')
        self.ref_list = ttk.Treeview(rbox, columns=('where', 'ref', 'scope', 'kind', 'access'), show='headings',
                                     height=3, selectmode='browse')
        for col, heading, width in zip(('where', 'ref', 'scope', 'kind', 'access'),
                                       ('Where', 'Reference', 'Scope', 'Kind', 'Readable hint'),
                                       (75, 250, 105, 85, 470)):
            self.ref_list.heading(col, text=heading)
            self.ref_list.column(col, width=px(width), minwidth=px(45), stretch=(col == 'access'))
        self.ref_list.pack(fill='x')
        self.ref_list.bind('<<TreeviewSelect>>', lambda _e: self.show_selected_ref())

        rec_bar = tk.Frame(self, bg=BG)
        rec_bar.pack(fill='x', pady=(px(3), 0))
        self.record_note = panels.label(rec_bar, 'Select a readable global requirement reference to view its recorded text.', GREY)
        self.record_note.pack(side='left', fill='x', expand=True)
        self.record_prev = panels.button(rec_bar, 'Previous bytes', lambda: self.page_record(-1))
        self.record_prev.pack(side='right')
        self.record_next = panels.button(rec_bar, 'Next bytes', lambda: self.page_record(1))
        self.record_next.pack(side='right', padx=px(4))
        self.record_pane = panels.area(self, 6)
        self.record_pane.pack(fill='x', pady=px(2))

        try:
            self.store, self.snapshot = _source(parent, store, state, 'Memory gaps')
            self.error = None
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self.store, self.snapshot, self.error = None, None, str(exc)[:240]
        self._sync_record_buttons()
        if self.snapshot is None:
            self._show_unavailable()
        else:
            self.apply_filters(reset=True)

    # ---- errors / refresh
    def _show_unavailable(self):
        message = 'Memory gaps unavailable: ' + (self.error or 'project state is unavailable') + '. Nothing was changed.'
        self.summary.configure(text=message[:300], fg=AMBER)
        self.rows.delete(*self.rows.get_children())
        self.records, self.page_data, self.current = [], None, None
        _set_text(self.detail, message)
        self._reset_record_pane(message)
        self._sync_buttons()

    def _fail(self, message):
        self.error = str(message)[:300]
        self.page_data, self.records, self.current = None, [], None
        self.rows.delete(*self.rows.get_children())
        self.summary.configure(text=self.error, fg=RED)
        _set_text(self.detail, self.error)
        self._clear_refs()
        self._reset_record_pane(self.error)
        self._sync_buttons()

    def _state_arg(self):
        raw = self.state_filter.get() or 'All'
        return {'All': 'all', 'all': 'all', 'open': 'open', 'finished': 'finished'}.get(raw, raw)

    def clear_filters(self):
        self.state_filter.set('All')
        self.task_var.set('')
        self.query_var.set('')
        return self.apply_filters(reset=True)

    def refresh(self):
        """Read the latest snapshot (ledger when readable) and reapply the current filters from page 0."""
        state, err = _latest_state(self.store, self.parent_ref, self.snapshot)
        if err or not isinstance(state, dict):
            self._fail('Memory gaps unavailable: ' + (err or 'project state is unavailable'))
            return None
        self.snapshot = state
        self.error = None
        return self.apply_filters(reset=True)

    def apply_filters(self, reset=False):
        if reset:
            self.offset = 0
        if not isinstance(self.snapshot, dict):
            self._show_unavailable()
            return None
        task = self.task_var.get().strip() or None
        query = self.query_var.get().strip() or None
        try:
            page = context.gap_page(self.snapshot, self.offset, state=self._state_arg(), task=task, query=query, hints=True)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self._fail('Memory gaps unavailable: ' + str(exc)[:240])
            return None
        except Exception as exc:
            self._fail('Memory gaps unavailable (' + type(exc).__name__ + '): ' + str(exc)[:200])
            return None
        self.error = None
        self.page_data = page
        self.records = [r for r in (page.get('assignments') or []) if isinstance(r, dict)]
        self.rows.delete(*self.rows.get_children())
        for i, r in enumerate(self.records):
            latest = r.get('latest') if isinstance(r.get('latest'), dict) else {}
            hist = r.get('history') if isinstance(r.get('history'), list) else []
            self.rows.insert('', 'end', iid=str(i), values=(
                r.get('task'), r.get('status'), r.get('omitted_total', 0), r.get('partial_total', 0),
                r.get('complete', 0), r.get('unavailable_pins', 0),
                r['memory_requests'] if 'memory_requests' in r else '—',
                r['memory_pins'] if 'memory_pins' in r else '—',
                f"{_at(latest.get('at'))} / {_at(latest.get('call'))}", len(hist)))
        u = page.get('unreported') if isinstance(page.get('unreported'), dict) else {}
        note = (f"{page.get('total', 0)} assignment gap(s) match · showing {len(self.records)} from offset {self.offset}"
                + (f" · next offset {page.get('next_offset')}" if page.get('next_offset') is not None else ' · end')
                + f" · unreported {u.get('assignments', 0)} (attempted {u.get('attempted', 0)}, not attempted {u.get('not_attempted', 0)})"
                + f" · reported {u.get('reported', 0)} of {u.get('scoped', 0)} scoped")
        self.summary.configure(text=note, fg=GREEN)
        self._sync_buttons()
        if self.records:
            self.rows.selection_set('0')
            self.rows.focus('0')
            self.show_detail()
        else:
            self.current = None
            _set_text(self.detail, 'No assignment memory gaps match these filters. Clear the search/filter to see all recorded rows.')
            self._clear_refs()
            self._reset_record_pane('No record selected.')
        return page

    def page(self, direction):
        if direction < 0:
            if self.offset <= 0:
                return None
            self.offset = max(0, self.offset - self.PAGE)
        else:
            if not isinstance(self.page_data, dict) or self.page_data.get('next_offset') is None:
                return None
            self.offset = self.page_data['next_offset']
        return self.apply_filters(reset=False)

    def _sync_buttons(self):
        try:
            self.prev_button.configure(state='normal' if self.offset > 0 else 'disabled')
            self.next_button.configure(state='normal' if isinstance(self.page_data, dict) and self.page_data.get('next_offset') is not None else 'disabled')
        except tk.TclError:
            pass

    # ---- detail / refs / record paging
    def show_detail(self, event=None):
        selected = self.rows.selection()
        if not selected or not self.records:
            self.current = None
            _set_text(self.detail, 'No assignment selected.')
            self._clear_refs()
            self._reset_record_pane('No record selected.')
            return None
        try:
            row = self.records[int(selected[0])]
        except (ValueError, IndexError):
            return None
        self.current = row
        _set_text(self.detail, gap_detail_text(row, self.page_data))
        self._populate_refs(row)
        if self.ref_entries:
            self._reset_record_pane('Select a readable global requirement reference to view its recorded text; opaque handles and lessons are never resolved here.')
        else:
            self._reset_record_pane('This task has no recorded omitted/partial references.')
        return row

    def _clear_refs(self):
        self.ref_entries = []
        self.ref_list.delete(*self.ref_list.get_children())

    def _populate_refs(self, row):
        self._clear_refs()
        for where in ('omitted', 'partial'):
            for r in row.get(where) or []:
                if not isinstance(r, dict):
                    r = {'ref': str(r), 'scope': 'unknown'}
                entry = dict(where=where, ref=str(r.get('ref') or ''), scope=r.get('scope'),
                             kind=r.get('kind') or 'unknown', readable=r.get('readable') is True, raw=r)
                iid = str(len(self.ref_entries))
                self.ref_entries.append(entry)
                self.ref_list.insert('', 'end', iid=iid, values=(where, entry['ref'], entry['scope'] or '',
                                                                 entry['kind'], 'readable global requirement'
                                                                 if entry['readable'] and entry['scope'] == 'global' and entry['kind'] == 'requirement'
                                                                 else ('lesson — read with lessons' if entry['kind'] == 'lesson'
                                                                       else 'opaque handle / not readable here')))

    def show_selected_ref(self, event=None):
        selected = self.ref_list.selection()
        if not selected:
            return None
        try:
            entry = self.ref_entries[int(selected[0])]
        except (ValueError, IndexError):
            return None
        return self.view_ref(entry)

    def view_ref(self, ref_or_entry):
        """View one reference: only a readable global requirement opens a record page; lessons and
        opaque/private handles never call record_page and never show record text."""
        if isinstance(ref_or_entry, dict):
            entry = ref_or_entry
        else:
            entry = next((e for e in self.ref_entries if e.get('ref') == ref_or_entry), None)
        if entry is None:
            return None
        if not (entry.get('scope') == 'global' and entry.get('readable') is True and entry.get('kind') == 'requirement'):
            self.record_ref, self.record_offset, self.record_result, self.record_text = None, 0, None, ''
            if entry.get('kind') == 'lesson':
                message = 'Advisory lesson — read it with the lessons view/tool. This window never shows lesson text here.'
            elif entry.get('scope') == 'global':
                message = 'Not readable here: only an active global requirement has recorded text available. Stale/superseded/unknown global records stay hidden.'
            else:
                message = ('Opaque handle — its text is never shown here. Deliver the handle with hads_answer memory=[ref] '
                           'or hads_amend redo memory=[ref]; it resolves only in its assignment scope.')
            self.record_note.configure(text=message[:300], fg=AMBER)
            _set_text(self.record_pane, message)
            self._sync_record_buttons()
            return None
        return self.show_record(entry['ref'], 0)

    def show_record(self, ref, offset=0):
        entry = next((e for e in self.ref_entries if e.get('ref') == ref and e.get('scope') == 'global'
                      and e.get('readable') is True and e.get('kind') == 'requirement'), None)
        if entry is None:
            self.record_ref, self.record_offset, self.record_result, self.record_text = None, 0, None, ''
            message = ('Opaque handle or non-readable reference — text is never shown here. '
                       'Deliver the handle in its assignment scope; lessons are read with lessons.')
            self.record_note.configure(text=message[:300], fg=AMBER)
            _set_text(self.record_pane, message)
            self._sync_record_buttons()
            return None
        if self.store is None or not callable(getattr(self.store, 'get', None)):
            self.record_ref, self.record_offset, self.record_result, self.record_text = None, 0, None, ''
            message = 'Record text unavailable: no readable object store is attached to this window (open from Monitor or a project panel).'
            self.record_note.configure(text=message[:300], fg=AMBER)
            _set_text(self.record_pane, message)
            self._sync_record_buttons()
            return None
        try:
            info = context.record_page(self.store, self.snapshot, ref, offset)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self.record_ref, self.record_offset, self.record_result, self.record_text = None, 0, None, ''
            message = 'Record unavailable (' + type(exc).__name__ + '): ' + str(exc)[:200]
            self.record_note.configure(text=message[:300], fg=AMBER)
            _set_text(self.record_pane, message)
            self._sync_record_buttons()
            return None
        except Exception as exc:
            self.record_ref, self.record_offset, self.record_result, self.record_text = None, 0, None, ''
            message = 'Record unavailable (' + type(exc).__name__ + '): ' + str(exc)[:200]
            self.record_note.configure(text=message[:300], fg=AMBER)
            _set_text(self.record_pane, message)
            self._sync_record_buttons()
            return None
        if not info.get('readable'):
            self.record_ref, self.record_offset, self.record_result, self.record_text = None, 0, info, ''
            message = str(info.get('note') or 'Not an active global requirement; its text is not shown here.')
            self.record_note.configure(text=message[:300], fg=AMBER)
            _set_text(self.record_pane, message)
            self._sync_record_buttons()
            return info
        self.record_ref, self.record_offset, self.record_result = ref, int(offset), info
        self.record_text = info.get('text') or ''
        start = int(offset)
        end = start + len(self.record_text.encode('utf-8'))
        total = info.get('total_bytes')
        note = f"Record {ref} · active global requirement · bytes {start}–{end} of {total}" + (
            ' · more with Next bytes' if info.get('next_offset') is not None else ' · end')
        self.record_note.configure(text=note[:300], fg=GREEN)
        _set_text(self.record_pane, note + '\n\n' + self.record_text)
        self._sync_record_buttons()
        return info

    def page_record(self, direction):
        if self.record_ref is None or not isinstance(self.record_result, dict) or not self.record_result.get('readable'):
            return None
        if direction > 0:
            nxt = self.record_result.get('next_offset')
            if nxt is None:
                return None
            return self.show_record(self.record_ref, nxt)
        if self.record_offset <= 0:
            return None
        return self.show_record(self.record_ref, max(0, self.record_offset - context.RECORD_PAGE))

    def _reset_record_pane(self, message):
        self.record_ref, self.record_offset, self.record_result, self.record_text = None, 0, None, ''
        try:
            self.record_note.configure(text=str(message)[:300], fg=GREY)
            _set_text(self.record_pane, str(message))
            self._sync_record_buttons()
        except tk.TclError:
            pass

    def _sync_record_buttons(self):
        try:
            readable = isinstance(self.record_result, dict) and self.record_result.get('readable') is True
            self.record_prev.configure(state='normal' if readable and self.record_offset > 0 else 'disabled')
            self.record_next.configure(state='normal' if readable and self.record_result.get('next_offset') is not None else 'disabled')
        except tk.TclError:
            pass


# ---------------------------------------------------------------- Run diagnostics (read-only)

class RunDiagnosticsWindow(Window):
    """Read-only window over run_diagnostics.summary(store.read(), store) / describe(view).

    Adds manual-only developer actions: Preview/Copy/Save diagnostic report (clipboard and save
    path are injectable for tests; save uses filedialog only after the explicit button) and
    on-demand read-only Check storage / Storage details over storage_report.brief()/report().
    No provider, network, upload/telemetry or ledger-write path exists here; no deletion, GC,
    prune or automatic repair action is offered."""

    def __init__(self, parent=None, store=None, state=None, task=None, *, clipboard=None, save_chooser=None,
                 report_clock=None):
        super().__init__(parent)
        from . import panels
        self._panels = panels
        self.parent_ref = parent
        self.store = None
        self.snapshot = None
        self.task = task
        self.error = None
        self.view = None
        self.full_text = ''
        self.displayed_text = ''
        self.clipboard = clipboard
        self.save_chooser = save_chooser
        self.report_clock = report_clock
        self.diagnostic_report = None
        self.diagnostic_text = ''
        self.storage_brief = None
        self.storage_brief_text = ''
        self.storage_details_report = None
        self.storage_details_text = ''
        self.action_error = None
        self.action_status = ''
        self.copy_count = 0
        self.last_copied_chars = 0
        self.saved_paths = []
        self.title('Run diagnostics · read-only')
        self.configure(bg=BG, padx=px(10), pady=px(8))
        try:
            self.geometry(f'{min(px(1180), self.winfo_screenwidth() - 60)}x{min(px(820), self.winfo_screenheight() - 110)}')
        except tk.TclError:
            pass
        panels.label(self, 'Run diagnostics · read-only', GREEN, 14).pack(fill='x')
        panels.label(self, 'Local ledger only · provider compatibility and billing are explicitly unverified · nothing is started, stopped, retried or probed.',
                     GREY).pack(fill='x', pady=px(3))
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x')
        panels.label(bar, 'Section', GREY).pack(side='left')
        self.section = tk.StringVar(self, value='Full report')
        box = ttk.Combobox(bar, textvariable=self.section, values=list(WINDOW_SECTIONS), state='readonly', width=28)
        box.pack(side='left', padx=px(4))
        box.bind('<<ComboboxSelected>>', self.render)
        panels.button(bar, 'Refresh', self.refresh).pack(side='right')
        panels.label(bar, 'Errors are shown here only; no provider, network or work action is attempted.', GREY).pack(side='left', padx=px(10))
        tools = tk.Frame(self, bg=BG)
        tools.pack(fill='x', pady=px(3))
        self.preview_button = panels.button(tools, 'Preview diagnostic report', self.preview_diagnostic)
        self.preview_button.pack(side='left', padx=px(2))
        self.copy_button = panels.button(tools, 'Copy diagnostic report', self.copy_diagnostic)
        self.copy_button.pack(side='left', padx=px(2))
        self.save_button = panels.button(tools, 'Save diagnostic report', self.save_diagnostic)
        self.save_button.pack(side='left', padx=px(2))
        self.storage_button = panels.button(tools, 'Check storage', self.check_storage)
        self.storage_button.pack(side='left', padx=px(2))
        self.storage_details_button = panels.button(tools, 'Storage details', self.storage_details)
        self.storage_details_button.pack(side='left', padx=px(2))
        panels.label(tools, 'Manual preview/copy/save only · read-only storage check · nothing is deleted, quarantined, repaired or uploaded.', GREY).pack(side='left', padx=px(8))
        self.summary = panels.label(self, '', GREEN)
        self.summary.pack(fill='x', pady=px(2))
        self.body = panels.area(self, 26)
        self.body.pack(fill='both', expand=True, pady=px(4))
        try:
            self.store, self.snapshot = _source(parent, store, state, 'Run diagnostics')
            self.error = None
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self.store, self.snapshot, self.error = store if store is not None else None, None, str(exc)[:240]
        self.refresh()

    def refresh(self):
        """Read the latest state and rebuild summary/describe; any error is shown in the window."""
        self.diagnostic_report = None
        self.diagnostic_text = ''
        self.storage_brief = None
        self.storage_brief_text = ''
        self.storage_details_report = None
        self.storage_details_text = ''
        self.action_error = None
        self.action_status = ''
        state, err = _latest_state(self.store, self.parent_ref, self.snapshot)
        if err or not isinstance(state, dict):
            self.error = err or 'Project state is unavailable.'
            self.view = None
            self.full_text = self.displayed_text = ''
            message = 'Run diagnostics unavailable: ' + self.error + '\n\nNothing was started, stopped, retried or probed by this window.'
            self.summary.configure(text=('Run diagnostics unavailable: ' + self.error)[:300], fg=AMBER)
            _set_text(self.body, message)
            return None
        try:
            view = run_diagnostics.summary(state, self.store, task=self.task)
            text = run_diagnostics.describe(view)
        except Exception as exc:
            self.error = type(exc).__name__ + ': ' + str(exc)[:200]
            self.view = None
            self.full_text = self.displayed_text = ''
            message = 'Run diagnostics unavailable: ' + self.error + '\n\nNothing was started, stopped, retried or probed by this window.'
            self.summary.configure(text=('Run diagnostics unavailable: ' + self.error)[:300], fg=AMBER)
            _set_text(self.body, message)
            return None
        self.snapshot = state
        self.error = None
        self.view = view
        self.full_text = text
        self.render()
        return view

    def render(self, event=None):
        if self.view is None:
            return None
        title = self.section.get() or 'Full report'
        if title == 'Diagnostic report':
            shown = self.diagnostic_text or ('(No diagnostic report preview yet. Choose Preview diagnostic report; '
                                             'nothing is copied, saved or sent until you do.)')
        elif title == 'Storage check':
            shown = self.storage_brief_text or ('(No storage check yet. Choose Check storage for the compact read-only '
                                                'brief; nothing is deleted, moved or repaired.)')
        elif title == 'Storage details':
            shown = self.storage_details_text or ('(No storage details yet. Choose Storage details for the bounded '
                                                  'read-only storage report.)')
        else:
            shown = section_text(self.full_text, title)
        self.displayed_text = shown
        _set_text(self.body, shown)
        v = self.view
        if v.get('available') is False:
            note = 'No autonomous run in this project · read-only'
        elif title == 'Diagnostic report':
            note = 'Diagnostic report preview · read-only · manual copy/save only · no upload/telemetry'
        elif title == 'Storage check':
            note = 'Storage check · read-only compact brief · nothing deleted, moved, repaired or uploaded'
        elif title == 'Storage details':
            note = 'Storage details · read-only bounded report · nothing deleted, moved, repaired or uploaded'
        else:
            r = v.get('run') or {}
            note = (f"Run {r.get('state')} · billing {v.get('billing')} (local ledger only) · section {title}"
                    f" · read-only · provider compatibility not probed")
        try:
            self.summary.configure(text=note[:300], fg=GREEN)
        except tk.TclError:
            pass
        return shown

    # ------------------------------------------------------------ manual developer actions

    def _report_now(self):
        clock = self.report_clock
        if clock is None:
            return None
        value = clock() if callable(clock) else clock
        return float(value)

    def _current_state(self):
        state, err = _latest_state(self.store, self.parent_ref, self.snapshot)
        if err or not isinstance(state, dict):
            raise ValueError(err or 'Project state is unavailable.')
        return state

    def _action_error(self, action, exc):
        self.action_error = f'{action} unavailable: {type(exc).__name__}: {str(exc)[:200]}'
        self.action_status = self.action_error
        _set_text(self.body, self.action_error + '\n\nNo clipboard, file, ledger, provider, network or upload action was completed by this error.')
        try:
            self.summary.configure(text=self.action_error[:300], fg=AMBER)
        except tk.TclError:
            pass
        return None

    def _set_action_status(self, text):
        self.action_error = None
        self.action_status = str(text)[:260]
        try:
            self.summary.configure(text=self.action_status, fg=GREEN)
        except tk.TclError:
            pass

    def preview_diagnostic(self):
        """Manual button/method: build and display the bounded developer report in-window."""
        try:
            state = self._current_state()
            report = diagnostic_report.build(self.store, state, task=self.task, now=self._report_now())
            self.snapshot = state
            self.diagnostic_report = report
            self.diagnostic_text = report['text']
            self.action_error = None
            self.section.set('Diagnostic report')
            self.render()
            self._set_action_status(f"Diagnostic report preview · {len(self.diagnostic_text)} chars · read-only · copy/save only on explicit action")
            return self.diagnostic_text
        except Exception as exc:
            return self._action_error('Diagnostic report', exc)

    def _ensure_diagnostic(self):
        if self.diagnostic_text:
            return self.diagnostic_text
        return self.preview_diagnostic()

    def copy_diagnostic(self):
        """Manual button/method: copy the report to the injectable/Tk clipboard (no file write)."""
        try:
            text = self._ensure_diagnostic()
            if text is None:
                return None
            if callable(self.clipboard):
                result = self.clipboard(text)
                if result is False:
                    raise RuntimeError('clipboard refused the report')
            else:
                self.clipboard_clear()
                self.clipboard_append(text)
                self.update_idletasks()
            self.copy_count += 1
            self.last_copied_chars = len(text)
            self._set_action_status(f"Copied diagnostic report to clipboard · {len(text)} chars · nothing saved, uploaded or sent")
            return text
        except Exception as exc:
            return self._action_error('Copy diagnostic report', exc)

    def _choose_save_path(self):
        if self.save_chooser is not None:
            return self.save_chooser() if callable(self.save_chooser) else self.save_chooser
        from tkinter import filedialog
        return filedialog.asksaveasfilename(parent=self, title='Save diagnostic report',
                                            initialfile='formics-diagnostic-report.txt', defaultextension='.txt',
                                            filetypes=[('Text report', '*.txt'), ('All files', '*.*')])

    def save_diagnostic(self):
        """Manual button/method: choose a path and write the report only after the explicit choice."""
        try:
            text = self._ensure_diagnostic()
            if text is None:
                return None
            chosen = self._choose_save_path()
        except Exception as exc:
            return self._action_error('Save diagnostic report', exc)
        if not chosen:
            self.action_status = 'Diagnostic report save cancelled; nothing was written.'
            try:
                self.summary.configure(text=self.action_status[:300], fg=AMBER)
            except tk.TclError:
                pass
            return None
        try:
            state = self._current_state()
            saved = diagnostic_report.save(chosen, self.store, state, task=self.task, now=self._report_now(), text=text)
            self.saved_paths.append(saved['path'])
            name = str(saved['path']).replace('\\', '/').rsplit('/', 1)[-1]
            self._set_action_status(f"Saved diagnostic report · {saved['bytes']} bytes · {name} · manual save only")
            return saved
        except Exception as exc:
            return self._action_error('Save diagnostic report', exc)

    def _maintenance_line(self, state):
        try:
            policy = storage_maintenance.archive_policy(self.store, state) if self.store is not None else dict(enabled=False)
            admission = storage_maintenance.disk_admission(self.store, state) if self.store is not None else dict(state='disabled', admit=True)
            maintenance = state.get('storage_maintenance') if isinstance(state.get('storage_maintenance'), dict) else {}
            batches = maintenance.get('batches') if isinstance(maintenance.get('batches'), dict) else {}
            return (f"Storage maintenance state: archive policy {'enabled' if policy.get('enabled') else 'disabled'}"
                    f" · disk cap/admission {admission.get('state')} (new-work admit={admission.get('admit')})"
                    f" · recorded archive batches {len(batches)} · no automatic action taken")
        except Exception:
            return 'Storage maintenance state unavailable in this read-only check.'

    def check_storage(self):
        """Manual button/method: compact read-only brief from storage_report.brief + coverage line."""
        try:
            state = self._current_state()
            report = storage_report.report(self.store, state, sample=2, preview=2)
            brief = storage_report.brief(report, text_limit=650)
            coverage = report['coverage']
            lines = [
                'Storage check · compact read-only brief · nothing deleted, moved, repaired, scheduled or uploaded.',
                brief['text'],
                'Searched: ' + (', '.join(coverage.get('searched') or []) or 'none'),
                'Verified: ' + (', '.join(coverage.get('verified') or []) or 'none')
                + ' · Unverified (conservative): ' + (', '.join(coverage.get('unverified') or []) or 'none'),
                self._maintenance_line(state),
                'Findings: ' + ', '.join(f'{k}={v}' for k, v in sorted(brief['findings'].items())),
                'Unverified locations (previews/caches/backups/staging) are reported conservatively; no deletion, GC, prune or auto-repair action exists in this window.',
            ]
            text = '\n'.join(lines)[:2000]
            self.snapshot = state
            self.storage_brief = brief
            self.storage_brief_text = text
            self.action_error = None
            self.section.set('Storage check')
            self.render()
            self._set_action_status(f"Storage check complete · read-only compact brief · {len(text)} chars")
            return text
        except Exception as exc:
            return self._action_error('Storage check', exc)

    def storage_details(self):
        """Manual button/method: bounded detailed read-only storage report + coverage/locations."""
        try:
            state = self._current_state()
            report = storage_report.report(self.store, state, sample=4, preview=8)
            coverage = report['coverage']
            text = storage_report.describe(report, limit=5200)
            extra = ['', 'Coverage (where this read-only scan looked):']
            for loc in report['locations']:
                extra.append(f"  {loc['name']} · present={loc['present']} · readable={loc.get('readable')} · "
                             f"entries={loc.get('entries')} · bytes={loc.get('bytes')} · verified={loc.get('verified')} · "
                             f"truncated={loc.get('truncated')}")
            extra.append('Unverified locations (reported conservatively, never treated as disposable): '
                         + (', '.join(coverage.get('unverified') or []) or 'none'))
            extra.append('Staged/rejected deliveries: staged=' + str(report['deliveries']['staged']['count'])
                         + ' · rejected=' + str(report['deliveries']['rejected']['count'])
                         + ' · late=' + str(report['deliveries']['late']['count']))
            extra.append(self._maintenance_line(state))
            extra.append('Read-only details: no delete/GC/prune/repair action is offered or run; snapshot, ledger, previews, backups and caches are not changed.')
            text = ('\n'.join([text] + extra))[:6500]
            self.snapshot = state
            self.storage_details_report = report
            self.storage_details_text = text
            self.action_error = None
            self.section.set('Storage details')
            self.render()
            self._set_action_status(f"Storage details loaded · read-only bounded report · {len(text)} chars")
            return text
        except Exception as exc:
            return self._action_error('Storage details', exc)


# ---------------------------------------------------------------- lead opener hooks

def open_tasks_tree(parent=None, store=None, state=None, filter_name='All', focus=None, search=None):
    """Open the Tasks tree for a Panel (store+state), Inventory window (store+s), Monitor
    (project+home+data['state']) or a Tk parent with explicit store/state. Returns the window."""
    return TasksTree(parent, store=store, state=state, filter_name=filter_name, focus=focus, search=search)


def open_memory_gaps(parent=None, store=None, state=None):
    """Open the read-only Memory gaps window for a Panel/Inventory/Monitor-like parent or explicit source."""
    return MemoryGapsWindow(parent, store=store, state=state)


def open_run_diagnostics(parent=None, store=None, state=None, task=None, *, clipboard=None, save_chooser=None,
                         report_clock=None):
    """Open the read-only Run diagnostics window for a Panel/Inventory/Monitor-like parent or explicit source.

    Optional clipboard/save_chooser/report_clock injections are for deterministic tests and local
    custom operator host integration; defaults use Tk clipboard and Save-As dialog only on action."""
    return RunDiagnosticsWindow(parent, store=store, state=state, task=task, clipboard=clipboard,
                                save_chooser=save_chooser, report_clock=report_clock)


open_tasks = open_tasks_tree
open_gaps = open_memory_gaps
open_diagnostics = open_run_diagnostics
