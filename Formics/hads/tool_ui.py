"""Read-only operator windows for the acquisition/replan preview and the staged-output recovery plan.

`ReplanWindow` presents `tool_replan.lookup` / `tool_replan.describe` (subject index with paging,
selected request/tool detail, blockers, alternatives, costs and advisory next steps).
`RecoveryWindow` presents `delivery.recovery` / `delivery.report` (assignment condition, per-output
states, objects checked in the content store, must-rerun/reconcile/ready-for-review lists,
independent integration order, guidance and contract).

Both windows only read the ledger snapshot (and hash-check stored objects for recovery). They have
no action buttons, never call store.edit/put/delete, never install, enroll, retry, restore, amend,
answer, approve, commit or roll back anything, and catch every data error into a visible
"Unavailable" state instead of raising. Refresh re-reads the ledger where a Store is available.

Openers resolve the store/snapshot from the parent shapes already used by this app:
- Panel (Panel.tools_panel etc.): `.store`, `.state` (snapshot mapping), optional `.app`.
- Monitor: `.project`, `.home` (and `.root` for the Tk parent); the ledger is read on demand.
- Existing windows (Outputs/Inventory-like): `.store`, `.s` snapshot mapping.
- Explicit `store=` / `state=` keyword arguments (used by hidden-root tests).
A Tk widget's `state()`/`store()` methods are never treated as data.
"""
import time
import tkinter as tk
from tkinter import ttk

from . import delivery, tool_replan
from .dpi import px
from .theme import ACCENT as AMBER, BG, EMPHASIS as GREEN, GREY, LINE, PANEL, TEXT
from .theme import Window

MAX_TEXT = 12000
PAGE = 12
PAGE_SIZE = 12
REPLAN_TITLE = 'Formics  /  Replan preview  (read-only)'
RECOVERY_TITLE = 'Formics  /  Recovery preview  (read-only)'
REPLAN_FOOT = ('Read-only preview  ·  nothing is installed, enrolled, retried, amended, answered or granted here.')
RECOVERY_FOOT = ('Read-only recovery plan  ·  nothing is restored, re-applied, retried, approved, committed or rolled back here.')


# ---------------------------------------------------------------- non-Tk helpers

def _top(parent):
    """Tk parent for a Toplevel: the widget's toplevel, a parent's `.root`, or the default root."""
    if isinstance(parent, tk.Misc):
        return parent.winfo_toplevel()
    root = getattr(parent, 'root', None) if parent is not None else None
    if isinstance(root, tk.Misc):
        return root
    return getattr(tk, '_default_root', None)


def resolve_context(parent=None, store=None, state=None):
    """Resolve `(store, state)` read-only from explicit arguments or a Panel/Monitor-like parent.

    Never treats a Tk method as data; only a snapshot mapping, a store object with `read()`/`get()`,
    or a Monitor-like parent's `.project`/`.home` pair counts. Raises ValueError with safe wording
    when no snapshot can be resolved (callers show it, never raise into the UI)."""
    if state is not None and not isinstance(state, dict):
        raise ValueError('Project state is unavailable (expected a snapshot mapping).')
    if store is not None and callable(store):
        store = None
    if store is None and parent is not None:
        candidate = getattr(parent, 'store', None)
        if candidate is not None and not callable(candidate):
            store = candidate
    if state is None and parent is not None:
        for attr in ('state', 's'):
            candidate = getattr(parent, attr, None)
            if isinstance(candidate, dict):
                state = candidate
                break
        if state is None:
            data = getattr(parent, 'data', None)
            if isinstance(data, dict) and isinstance(data.get('state'), dict):
                state = data['state']
    if store is None and parent is not None:
        project = getattr(parent, 'project', None)
        home = getattr(parent, 'home', None)
        if isinstance(project, str) and project and home is not None:
            try:
                from .store import Store
                store = Store(project, home)
            except Exception as exc:
                if state is None:
                    raise ValueError('Project ledger is unavailable (' + type(exc).__name__
                                     + '); open this window from a project page or pass store/state.') from None
                store = None
    if state is None and store is not None and callable(getattr(store, 'read', None)):
        try:
            state = store.read()
        except Exception as exc:
            raise ValueError('Project snapshot is unavailable (' + type(exc).__name__
                             + '); refresh the project and try again.') from None
    if not isinstance(state, dict):
        raise ValueError('Project snapshot is unavailable; open from Monitor/Panel or pass store/state.')
    return store, state


def replan_text(view, limit=MAX_TEXT):
    """Bounded plain text for a replan index/detail view (never raises; no side effects)."""
    try:
        text = tool_replan.describe(view) if isinstance(view, dict) else str(view or '')
    except Exception as exc:
        text = 'Preview unavailable: ' + str(exc)[:160]
    return str(text)[:max(80, int(limit))]


def _id_list(values, cap=24):
    items = [str(v) for v in (values or [])][:cap]
    return ', '.join(items) if items else '—'


def recovery_brief(plan):
    """Short structured summary text for one recovery plan dict (pure, bounded)."""
    plan = plan if isinstance(plan, dict) else {}
    objects = plan.get('objects') if isinstance(plan.get('objects'), dict) else {}
    guidance = plan.get('guidance') if isinstance(plan.get('guidance'), dict) else {}
    condition = str(plan.get('condition') or 'unknown')
    current = guidance.get(condition) if isinstance(guidance.get(condition), dict) else {}
    lines = [f"condition {condition}  ·  objects {objects.get('available', 0)} of {objects.get('total', 0)} available"
             f"  ·  outputs {len(plan.get('rows') or [])}",
             'applied: ' + _id_list(plan.get('applied')),
             'ready_for_review: ' + _id_list(plan.get('ready_for_review')),
             'ready_now: ' + _id_list(plan.get('ready_now')),
             'must_rerun: ' + _id_list(plan.get('must_rerun')),
             'reconcile: ' + _id_list(plan.get('reconcile')),
             'failed: ' + _id_list(plan.get('failed')),
             'blocked: ' + _id_list(plan.get('blocked')),
             'uncertain: ' + _id_list(plan.get('uncertain')),
             'not_produced: ' + _id_list(plan.get('not_produced')),
             'not_applicable: ' + _id_list(plan.get('not_applicable')),
             'guidance: ' + str(current.get('text') or '')[:400]]
    return '\n'.join(lines)


def recovery_row_text(row):
    """Structured detail text for one recovery row (pure, bounded)."""
    row = row if isinstance(row, dict) else {}
    objects = row.get('objects') if isinstance(row.get('objects'), list) else []
    lines = [f"output {row.get('id')}  ·  {row.get('kind')}  ·  {row.get('path')}",
             f"  state {row.get('state')}  ·  action {row.get('action')}  ·  outcome {row.get('outcome')}"
             f"  ·  type {row.get('type')}  ·  order {row.get('order')}",
             f"  operation {row.get('operation')}  ·  depends_on {_id_list(row.get('depends_on'))}"
             f"  ·  blocked_by_dependencies {_id_list(row.get('blocked_by_dependencies'))}",
             f"  ready_now {row.get('ready_now')}  ·  eligible_independently {row.get('eligible_independently')}"
             f"  ·  independent_of_others {row.get('independent_of_others')}  ·  reapply {row.get('reapply')}",
             f"  objects {sum(1 for o in objects if o.get('available'))} of {len(objects)} available"
             f"  ·  objects_ok {row.get('objects_ok')}  ·  missing required: {_id_list(row.get('missing_required'))}",
             f"  disk {str(row.get('disk') or '')[:200]}  ·  matches recorded {row.get('disk_matches')}"
             f"  ·  disk unavailable {row.get('disk_unavailable')}",
             f"  review pending {row.get('review_pending')}  ·  owner {row.get('review_owner')}"
             f"  ·  rule {str(row.get('review_rule') or '')[:160]}",
             f"  receipt {str((row.get('receipt') or {}).get('kind'))}  ·  late {len(row.get('late') or [])}"]
    for o in objects[:16]:
        lines.append('  object ' + str(o.get('hash') or '')[:12] + '  ·  ' + str(o.get('role') or '')
                     + '  ·  ' + ('available' if o.get('available') else 'MISSING')
                     + ('  ·  ' + str(o.get('bytes')) + ' bytes' if o.get('bytes') is not None else '')
                     + ('  ·  ' + str(o.get('error')) if o.get('error') else '')
                     + ('  ·  required' if o.get('required') else '  ·  optional'))
    lines.append('  text: ' + str(row.get('text') or '')[:600])
    return '\n'.join(lines)


def recovery_overview(plan):
    """Aggregate plan text: brief lines, guidance, contract and note (pure, bounded)."""
    plan = plan if isinstance(plan, dict) else {}
    lines = [recovery_brief(plan), '',
             'Contract:']
    for line in (plan.get('contract') or [])[:8]:
        lines.append('  · ' + str(line)[:500])
    lines.append('Note: ' + str(plan.get('note') or '')[:500])
    return '\n'.join(lines)


def recovery_text(plan, row=None, report=None, limit=MAX_TEXT):
    """Bounded window body for a recovery plan, a selected row, or the plain delivery report."""
    try:
        if report is not None:
            text = str(report)
        else:
            plan = plan if isinstance(plan, dict) else {}
            parts = [recovery_overview(plan)]
            if row is not None:
                parts += ['', 'Selected output (read-only detail):', recovery_row_text(row)]
            else:
                parts += ['', 'Select an output row to inspect its objects, disk state and review facts.']
            text = '\n'.join(parts)
    except Exception as exc:
        text = 'Recovery detail unavailable: ' + str(exc)[:160]
    return str(text)[:max(80, int(limit))]


# ---------------------------------------------------------------- Tk widgets

def _label(parent, text='', fg=GREY, **kw):
    return tk.Label(parent, text=text, bg=BG, fg=fg, anchor='w', justify='left', **kw)


def _button(parent, text, command):
    return tk.Button(parent, text=text, command=command, bg=LINE, fg=TEXT, bd=0, relief='flat',
                     activebackground=PANEL, activeforeground=GREEN, padx=px(10), pady=px(3),
                     cursor='hand2', highlightthickness=0, font=('Segoe UI', -px(10)))


def _text_box(parent, height=16):
    widget = tk.Text(parent, height=height, bg=PANEL, fg=TEXT, insertbackground=TEXT, relief='flat',
                     wrap='word', font=('Consolas', -px(10)), padx=px(8), pady=px(6), highlightthickness=0)
    widget.configure(state='disabled')
    return widget


def _set_text(widget, text):
    widget.configure(state='normal')
    widget.delete('1.0', 'end')
    widget.insert('1.0', str(text)[:MAX_TEXT])
    widget.configure(state='disabled')


class ReplanWindow(Window):
    """Read-only acquisition/replan preview: paged subject index + selected request/tool detail."""

    def __init__(self, parent=None, *, store=None, state=None, initial=None, ref=None, error=None, **kw):
        top = _top(parent)
        super().__init__(top, **kw)
        self.title(REPLAN_TITLE)
        self.configure(bg=BG, padx=px(8), pady=px(8))
        self.parent_ref = parent
        self.store = store
        self.s = state if isinstance(state, dict) else None
        ready_ref = ref if ref is not None else initial
        self.ref = str(ready_ref or '').strip()
        self.error = str(error)[:240] if error else (
            None if self.s is not None else 'Project snapshot is unavailable. Open from Monitor > Tools or pass store/state.')
        self.view = None
        self.index_view = None
        self.subjects = []
        self.offset = 0
        self.last = None
        self._filling = False
        self._build()
        self.load()

    def _build(self):
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x')
        self.refresh_button = _button(bar, 'Refresh', self.refresh)
        self.refresh_button.pack(side='left')
        self.index_button = _button(bar, 'Replan index', self.show_index)
        self.index_button.pack(side='left', padx=(px(5), 0))
        self.prev_button = _button(bar, 'Prev page', lambda: self.page(-1))
        self.prev_button.pack(side='left', padx=(px(12), 0))
        self.next_button = _button(bar, 'Next page', lambda: self.page(1))
        self.next_button.pack(side='left', padx=(px(5), 0))
        self.page_label = _label(bar, '', GREY)
        self.page_label.pack(side='left', padx=(px(8), 0))
        self.info = _label(self, '', GREEN, wraplength=px(900))
        self.info.pack(fill='x', pady=(px(6), px(2)))
        self.list = tk.Listbox(self, height=10, bg=PANEL, fg=TEXT, font=('Consolas', -px(10)),
                               exportselection=False, activestyle='none', highlightthickness=0)
        self.list.pack(fill='x')
        self.list.bind('<<ListboxSelect>>', self._on_select)
        self.list.bind('<Double-Button-1>', self._on_select)
        self.body = _text_box(self, 18)
        self.body.pack(fill='both', expand=True, pady=(px(6), px(4)))
        _label(self, REPLAN_FOOT, GREY, wraplength=px(900)).pack(fill='x')

    def _fill_list(self):
        self._filling = True
        try:
            self.list.delete(0, 'end')
            for x in self.subjects:
                self.list.insert('end', f"{str(x.get('type', ''))[:8]:<8}  {str(x.get('ref', ''))[:12]:<12}"
                                        f"  {str(x.get('state', ''))[:16]:<16}  {str(x.get('name') or '')[:36]}")
        finally:
            self._filling = False

    def _set_pager(self, view):
        has_prev = self.offset > 0
        next_offset = view.get('next_offset') if isinstance(view, dict) else None
        try:
            self.prev_button.configure(state='normal' if has_prev else 'disabled')
            self.next_button.configure(state='normal' if next_offset is not None else 'disabled')
            shown = len(self.subjects)
            total = int(view.get('total') or 0) if isinstance(view, dict) else 0
            self.page_label.configure(text=(f"Showing {self.offset + 1}-{self.offset + shown} of {total}" if shown else 'No subjects'))
        except tk.TclError:
            pass

    def _fail(self, message):
        self.error = str(message or 'Preview unavailable.')[:240]
        self.view = None
        self.subjects = []
        self._fill_list()
        try:
            self.prev_button.configure(state='disabled')
            self.next_button.configure(state='disabled')
            self.page_label.configure(text='')
            self.info.configure(text='Replan unavailable  ·  ' + self.error, fg=AMBER)
        except tk.TclError:
            pass
        _set_text(self.body, 'Replan preview is unavailable.\n' + self.error
                  + '\n\nRead-only: nothing was installed, enrolled, retried, amended, answered or granted.\n'
                  + 'Refresh to try again, or open this window from Monitor > Tools / a project panel.')
        self.last = None
        return None

    def refresh(self):
        """Re-read the ledger state (when a store is readable) and reload the current subject/page."""
        try:
            if self.s is None and self.parent_ref is not None and self.error:
                try:
                    store, state = resolve_context(self.parent_ref, self.store, None)
                except Exception:
                    store, state = self.store, None
                if isinstance(state, dict):
                    self.store, self.s, self.error = store, state, None
            elif self.s is not None and self.store is not None and callable(getattr(self.store, 'read', None)):
                try:
                    self.s = self.store.read()
                except Exception as exc:
                    return self._fail('Project snapshot is unavailable (' + type(exc).__name__ + ').')
            return self.load()
        except Exception as exc:
            return self._fail(str(exc) or 'Preview unavailable.')

    def reload(self):
        return self.refresh()

    def load(self, ref=None, offset=None):
        """Load the index (empty/`*`/`all` ref or task-filtered index) or one subject's detail."""
        if ref is not None:
            self.ref = str(ref).strip()
        if offset is not None:
            try:
                self.offset = max(0, int(offset))
            except (TypeError, ValueError):
                self.offset = 0
        if self.s is None:
            return self._fail(self.error or 'Project snapshot is unavailable.')
        try:
            view = tool_replan.lookup(self.store, self.s, self.ref, offset=self.offset)
            if isinstance(view, dict) and view.get('kind') == 'index':
                index_view, detail = view, None
            else:
                detail = view
                index_view = tool_replan.index(self.store, self.s, offset=self.offset)
        except Exception as exc:
            return self._fail(str(exc) or 'Preview unavailable.')
        if not isinstance(view, dict):
            return self._fail('Preview unavailable.')
        self.error = None
        self.last = view
        self.view = view
        self.index_view = index_view
        self.subjects = list((index_view or {}).get('subjects') or [])
        self._fill_list()
        self._set_pager(view if view.get('kind') == 'index' else index_view)
        try:
            if detail is None:
                self.info.configure(text=(f"Replan index  ·  {view.get('total', 0)} subject(s)"
                                          + (f"  ·  task {view.get('task')}" if view.get('task') else '')
                                          + '  ·  read-only'), fg=GREEN)
                _set_text(self.body, replan_text(view))
                self.list.selection_clear(0, 'end')
            else:
                disposition = view.get('disposition')
                if disposition is None and isinstance(view.get('request'), dict):
                    disposition = view['request'].get('disposition')      # request detail keeps it on the request
                self.info.configure(text=(f"Replan preview  ·  {view.get('subject')} {view.get('ref')}"
                                          f"  ·  disposition {disposition}  ·  read-only"), fg=GREEN)
                _set_text(self.body, replan_text(view))
                self._highlight(view.get('ref'))
        except tk.TclError:
            pass
        return view

    def _highlight(self, ref):
        self._filling = True
        try:
            self.list.selection_clear(0, 'end')
            for i, x in enumerate(self.subjects):
                if ref and (x.get('ref') == ref or str(ref).startswith(str(x.get('ref') or ''))):
                    self.list.selection_set(i)
                    self.list.see(i)
                    break
        except tk.TclError:
            pass
        finally:
            self._filling = False

    def _on_select(self, event=None):
        if self._filling:
            return None
        cur = self.list.curselection()
        if not cur:
            return None
        idx = cur[0]
        if 0 <= idx < len(self.subjects):
            return self.open(self.subjects[idx].get('ref'))
        return None

    def open(self, ref):
        """Show one subject (request id/prefix, tool id/name or task filter)."""
        return self.load(ref=ref)

    def show_index(self):
        self.ref = ''
        self.offset = 0
        return self.load(ref='', offset=0)

    def page(self, delta):
        """Move the bounded index page (Prev/Next)."""
        if self.s is None:
            return None
        try:
            delta = int(delta)
            if delta > 0:
                current = self.view if isinstance(self.view, dict) and self.view.get('kind') == 'index' else self.index_view
                nxt = (current or {}).get('next_offset')
                if nxt is None:
                    return None
                return self.load(offset=nxt)
            if self.offset <= 0:
                return None
            return self.load(offset=max(0, self.offset - PAGE))
        except Exception as exc:
            return self._fail(str(exc) or 'Preview unavailable.')


class RecoveryWindow(Window):
    """Read-only staged-output recovery plan: assignment selector, output list and selected detail."""

    def __init__(self, parent=None, *, store=None, state=None, root=None, initial=None, error=None, **kw):
        top = _top(parent)
        super().__init__(top, **kw)
        self.title(RECOVERY_TITLE)
        self.configure(bg=BG, padx=px(8), pady=px(8))
        self.parent_ref = parent
        self.store = store
        self.s = state if isinstance(state, dict) else None
        chosen = root if root is not None else initial
        self.root = str(chosen or '').strip()
        self.error = str(error)[:240] if error else (
            None if self.s is not None else 'Project snapshot is unavailable. Open from a task detail in Monitor or pass store/state.')
        self.plan = None
        self.rows_data = []
        self.report_cache = None
        self.tasks = []
        self.mode = 'summary'
        self.last = None
        self._build()
        self.load()

    def _build(self):
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x')
        self.refresh_button = _button(bar, 'Refresh', self.refresh)
        self.refresh_button.pack(side='left')
        self.summary_button = _button(bar, 'Recovery summary', self.show_summary)
        self.summary_button.pack(side='left', padx=(px(5), 0))
        self.report_button = _button(bar, 'Delivery report text', self.show_report)
        self.report_button.pack(side='left', padx=(px(5), 0))
        _label(bar, '   Assignment', GREY).pack(side='left', padx=(px(12), px(4)))
        self.root_var = tk.StringVar(master=self, value=self.root)
        self.root_box = ttk.Combobox(bar, state='readonly', textvariable=self.root_var, values=[], width=22)
        self.root_box.pack(side='left')
        self.root_box.bind('<<ComboboxSelected>>', lambda _e: self.choose_root())
        self.info = _label(self, '', GREEN, wraplength=px(900))
        self.info.pack(fill='x', pady=(px(6), px(2)))
        self.summary = _label(self, '', GREY, wraplength=px(900), font=('Consolas', -px(9)))
        self.summary.pack(fill='x', pady=(0, px(4)))
        self.rows = tk.Listbox(self, height=10, bg=PANEL, fg=TEXT, font=('Consolas', -px(10)),
                               exportselection=False, activestyle='none', highlightthickness=0)
        self.rows.pack(fill='x')
        self.rows.bind('<<ListboxSelect>>', self.show_row)
        self.rows.bind('<Double-Button-1>', self.show_row)
        self.body = _text_box(self, 18)
        self.body.pack(fill='both', expand=True, pady=(px(6), px(4)))
        _label(self, RECOVERY_FOOT, GREY, wraplength=px(900)).pack(fill='x')

    def _fill_rows(self, plan):
        self.rows.delete(0, 'end')
        plan = plan if isinstance(plan, dict) else {}
        rows = [r for r in (plan.get('rows') or []) if isinstance(r, dict)]
        # Present outputs in the plan's independent integration order (`order`), not discovery order:
        # prerequisites (deps and helper children) first, then the parent output that depends on them.
        seq = [x.get('id') for x in (plan.get('order') or []) if isinstance(x, dict)]
        rank = {tid: n for n, tid in enumerate(seq)}

        def _key(indexed):
            i, row = indexed
            order = row.get('order') if isinstance(row, dict) else None
            if isinstance(order, (int, float)) and not isinstance(order, bool):
                return (0, order, i)
            rid = row.get('id') if isinstance(row, dict) else None
            if rid in rank:
                return (0, rank[rid], i)
            return (1, 0, i)

        rows = [row for _, row in sorted(enumerate(rows), key=_key)]
        self.rows_data = rows
        for row in self.rows_data:
            self.rows.insert('end', f"{str(row.get('state', ''))[:16]:<16} {str(row.get('id', ''))[:14]}"
                                    f" {str(row.get('kind', ''))[:6]} {str(row.get('path') or '')[:44]}"
                                    f" order {row.get('order')}")

    def _fail(self, message):
        self.error = str(message or 'Recovery plan unavailable.')[:240]
        self.plan = None
        self.rows_data = []
        self.report_cache = None
        try:
            self.rows.delete(0, 'end')
            self.summary.configure(text='')
            self.info.configure(text='Recovery unavailable  ·  ' + self.error, fg=AMBER)
            self.report_button.configure(state='disabled')
            self.summary_button.configure(state='disabled')
            self.root_box.configure(values=self.tasks)
        except tk.TclError:
            pass
        _set_text(self.body, 'Recovery preview is unavailable.\n' + self.error
                  + '\n\nRead-only: nothing was restored, re-applied, retried, approved, committed or rolled back.\n'
                  + 'Refresh to try again, or open from a task detail in Monitor > Tasks.')
        self.last = None
        return None

    def _reset(self, message):
        """Graceful empty state: no assignments recorded yet (nothing to recover, nothing raised)."""
        self.error = None
        self.plan = None
        self.rows_data = []
        self.report_cache = None
        self.root = ''
        try:
            self.root_var.set('')
            self.root_box.configure(values=self.tasks)
            self.rows.delete(0, 'end')
            self.info.configure(text='Recovery plan  ·  no assignments recorded yet  ·  read-only', fg=GREEN)
            self.summary.configure(text='No assignment exists in this snapshot; there is nothing to recover yet.')
            self.report_button.configure(state='disabled')
            self.summary_button.configure(state='disabled')
        except tk.TclError:
            pass
        _set_text(self.body, message + '\n\nRead-only recovery plan: nothing is restored, re-applied, retried, approved, '
                                       'committed or rolled back. No output or assignment exists yet.')
        self.last = None
        return None

    def refresh(self):
        """Re-read the ledger state (when readable) and recompute the recovery plan."""
        try:
            if self.s is None and self.parent_ref is not None and self.error:
                try:
                    store, state = resolve_context(self.parent_ref, self.store, None)
                except Exception:
                    store, state = self.store, None
                if isinstance(state, dict):
                    self.store, self.s, self.error = store, state, None
            elif self.s is not None and self.store is not None and callable(getattr(self.store, 'read', None)):
                try:
                    self.s = self.store.read()
                except Exception as exc:
                    return self._fail('Project snapshot is unavailable (' + type(exc).__name__ + ').')
            return self.load()
        except Exception as exc:
            return self._fail(str(exc) or 'Recovery plan unavailable.')

    def reload(self):
        return self.refresh()

    def choose_root(self):
        """Assignment chosen in the combobox."""
        try:
            value = self.root_var.get()
        except tk.TclError:
            value = self.root
        return self.load(root=value)

    def load(self, root=None):
        """Compute the read-only recovery plan for one assignment subtree root."""
        if root is not None:
            self.root = str(root).strip()
        if self.s is None:
            return self._fail(self.error or 'Project snapshot is unavailable.')
        tasks = self.s.get('tasks') if isinstance(self.s.get('tasks'), dict) else {}
        self.tasks = sorted(str(k) for k in tasks)
        try:
            self.root_box.configure(values=self.tasks)
        except tk.TclError:
            pass
        if not self.tasks:
            return self._reset('No assignments recorded yet.')
        if not self.root:
            tops = [tid for tid in self.tasks if not (tasks.get(tid, {}).get('parent') in tasks)]
            self.root = (tops or self.tasks)[0]
        if self.root not in tasks:
            return self._fail('Unknown assignment "' + self.root[:60] + '". Available: ' + ', '.join(self.tasks[:10]))
        if self.store is None or not callable(getattr(self.store, 'get', None)):
            return self._fail('Project content store is unavailable; stored objects cannot be checked.')
        try:
            self.root_var.set(self.root)
        except tk.TclError:
            pass
        try:
            plan = delivery.recovery(self.store, self.s, self.root, now=time.time())
        except Exception as exc:
            return self._fail(str(exc) or 'Recovery plan unavailable.')
        if not isinstance(plan, dict):
            return self._fail('Recovery plan unavailable.')
        self.error = None
        self.last = plan
        self.plan = plan
        self.report_cache = None
        self.mode = 'summary'
        self._fill_rows(plan)
        try:
            self.summary.configure(text=recovery_brief(plan))
            self.info.configure(text=(f"Recovery plan  ·  assignment {self.root}  ·  condition {plan.get('condition')}"
                                      f"  ·  objects {plan.get('objects', {}).get('available', 0)} of "
                                      f"{plan.get('objects', {}).get('total', 0)} available  ·  read-only"), fg=GREEN)
            self.report_button.configure(state='normal')
            self.summary_button.configure(state='normal')
        except tk.TclError:
            pass
        _set_text(self.body, recovery_text(plan))
        return plan

    def show_summary(self):
        """Show the aggregate recovery plan without a selected row (not the raw report)."""
        if self.plan is None:
            return None
        self.mode = 'summary'
        try:
            self.rows.selection_clear(0, 'end')
            self.info.configure(text=(f"Recovery plan  ·  assignment {self.root}  ·  condition {self.plan.get('condition')}"
                                      f"  ·  objects {self.plan.get('objects', {}).get('available', 0)} of "
                                      f"{self.plan.get('objects', {}).get('total', 0)} available  ·  read-only"), fg=GREEN)
            _set_text(self.body, recovery_text(self.plan))
        except tk.TclError:
            return None
        return self.plan

    def show_row(self, event=None):
        """Show the aggregate plan plus the selected output's structured recovery detail."""
        if not isinstance(self.plan, dict) or not self.rows_data:
            return None
        cur = self.rows.curselection()
        if not cur:
            return None
        idx = cur[0]
        if not (0 <= idx < len(self.rows_data)):
            return None
        row = self.rows_data[idx]
        self.mode = 'row'
        try:
            self.info.configure(text=(f"Recovery plan  ·  assignment {self.root}  ·  output {row.get('id')}"
                                      f"  ·  {row.get('state')}  ·  read-only"), fg=GREEN)
            _set_text(self.body, recovery_text(self.plan, row=row))
        except tk.TclError:
            return None
        return row

    def select_row(self, index):
        """Programmatic row selection (tests/accessibility): index into the output list."""
        try:
            self.rows.selection_clear(0, 'end')
            self.rows.selection_set(int(index))
            self.rows.see(int(index))
        except (tk.TclError, ValueError, TypeError):
            return None
        return self.show_row()

    def show_report(self):
        """Show `delivery.report` plain text for the current assignment (read-only, bounded)."""
        if self.plan is None:
            return self._fail(self.error or 'Recovery plan unavailable.')
        try:
            if self.report_cache is None:
                self.report_cache = delivery.report(self.store, self.s, self.root, now=time.time())
            self.mode = 'report'
            self.info.configure(text=f"Delivery report text  ·  assignment {self.root}  ·  read-only", fg=GREEN)
            _set_text(self.body, recovery_text(self.plan, report=self.report_cache))
        except Exception as exc:
            return self._fail(str(exc) or 'Delivery report unavailable.')
        return self.report_cache


# ---------------------------------------------------------------- openers (lead wiring)

def open_replan(parent=None, *, store=None, state=None, ref=None, initial=None, **kw):
    """Open a read-only ReplanWindow for a Panel/Monitor-like parent or explicit store/state.

    Returns the window, or None only when no Tk root is available (headless). Data/context errors
    open the window in its visible "Unavailable" state; they are never raised into the UI."""
    target = ref if ref is not None else initial
    try:
        top = _top(parent)
        if top is None:
            return None
    except Exception:
        return None
    try:
        ctx_store, ctx_state = resolve_context(parent, store, state)
        error = None
    except Exception as exc:
        ctx_store, ctx_state, error = store, (state if isinstance(state, dict) else None), str(exc)
    try:
        return ReplanWindow(top, store=ctx_store, state=ctx_state, initial=target, error=error, **kw)
    except tk.TclError:
        return None
    except Exception:
        return None


def open_recovery(parent=None, *, root=None, initial=None, store=None, state=None, **kw):
    """Open a read-only RecoveryWindow for a Panel/Monitor-like parent or explicit store/state.

    `root` (or `initial`) is the assignment/task id to show first; an unknown id is shown as an
    error state (other assignments stay selectable). Errors never propagate into the UI."""
    chosen = root if root is not None else initial
    try:
        top = _top(parent)
        if top is None:
            return None
    except Exception:
        return None
    try:
        ctx_store, ctx_state = resolve_context(parent, store, state)
        error = None
    except Exception as exc:
        ctx_store, ctx_state, error = store, (state if isinstance(state, dict) else None), str(exc)
    try:
        return RecoveryWindow(top, store=ctx_store, state=ctx_state, root=chosen, error=error, **kw)
    except tk.TclError:
        return None
    except Exception:
        return None
