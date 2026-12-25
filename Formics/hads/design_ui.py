"""Operator-facing read-only Design search and decision lens window.

Open from Monitor > Design (the lead wires a button in panels.design_panel) or from the
Inventory window. Selecting a result shows its decision lens: recorded state, approved/current
revision links, direct citations, potential downstream work, concepts, media jobs, outputs and
recorded evidence as separate labelled facts. Exact recorded Markdown and revision comparison
are reachable here. Approvals, declines and resume stay in the existing Design and Reviews
controls; this window only reads one snapshot and the content-addressed object store.
"""
import tkinter as tk
from tkinter import ttk
from . import design_search
from .dpi import px
from .theme import BG, EMPHASIS as GREEN, GREY
from .theme import Window


def _source(parent, store, state):
    """Resolve the snapshot/store from a Panel, Inventory window, Monitor or explicit args."""
    if store is None:
        store = getattr(parent, 'store', None)
        if callable(store):
            store = None
    if state is None:
        # Tk Toplevel/Frame objects expose wm methods such as state(); only a snapshot mapping counts.
        candidate = getattr(parent, 'state', None)
        if isinstance(candidate, dict):
            state = candidate
        else:
            candidate = getattr(parent, 's', None)
            if isinstance(candidate, dict):
                state = candidate
            else:
                data = getattr(parent, 'data', None)
                if isinstance(data, dict):
                    state = data.get('state')
    if store is None and parent is not None and hasattr(parent, 'home') and hasattr(parent, 'project'):
        from .store import Store
        store = Store(parent.project, parent.home)
    if store is None or state is None:
        raise ValueError('Open Design search from Monitor > Design or the Inventory window.')
    return store, state


def _receipt_line(receipt):
    if not receipt:
        return 'Decision receipt: none recorded (resume outcome unavailable)'
    return ('Decision receipt ' + str(receipt.get('id', '')) + ' · ' + str(receipt.get('outcome', 'recorded'))
            + (' · run ' + str(receipt.get('run_id')) if receipt.get('run_id') else '')
            + (' · not yet confirmed' if not receipt.get('seq') else ''))


def _related_lines(x):
    counts = x.get('counts') or {}

    def joined(rows, fmt):
        return ', '.join(fmt(r) for r in rows) or 'none recorded'

    lines = ['', '--- related recorded facts (read only) ---']
    if x.get('sections'):
        lines.append('Sections: ' + '; '.join(
            f"{s['section']} ({s['state']}, current @{s['current'] if s['current'] is not None else '—'}, "
            f"baseline @{s['approved_revision'] if s['approved_revision'] is not None else '—'}, "
            f"plan @{s['plan_revision'] if s['plan_revision'] is not None else '—'})" for s in x['sections']))
    else:
        lines.append('Sections: none linked (the receipt may target another decision type)')
    lines.append(f"Direct citations ({counts.get('citations', 0)}): " + joined(
        x.get('direct_citations', []),
        lambda r: f"{r['id']} @{r.get('revision') if r.get('revision') is not None else '—'} ({r.get('state', '')})"))
    lines.append(f"Potential downstream work ({counts.get('downstream', 0)}): " + joined(
        x.get('downstream', []),
        lambda r: f"{r['id']} via {r.get('via')} @{r.get('revision') if r.get('revision') is not None else '—'} "
                  f"({r.get('state', '')})"))
    lines.append(f"Concept art ({counts.get('concepts', 0)}): " + joined(
        x.get('concepts', []), lambda r: f"{r['id']}@{r.get('revision')} ({r.get('relation', '')})"))
    lines.append(f"Media jobs ({counts.get('media', 0)}): " + joined(
        x.get('media_jobs', []), lambda r: f"{r['id']} · {r.get('state', '')} · {r.get('relation', '')}"))
    lines.append('Outputs (recorded ownership): ' + joined(
        x.get('outputs', []),
        lambda r: f"{r['task']}: {r['files']} file(s), {r['media']} media, {r['pending']} pending review"))
    lines.append(f"Recorded evidence ({counts.get('evidence', 0)}): " + joined(
        x.get('evidence', []), lambda r: f"{r['kind']} {r['id']} @{r.get('revision')} ({r.get('relation', '')})"))
    lines.append('Recorded verification: ' + joined(
        x.get('verification', []),
        lambda r: f"{r['task']} {'verified' if r.get('accepted') else r.get('state', '')}"
                  f" · checks {r.get('checks_recorded', 0)}"
                  + (' (failed)' if r.get('checks_failed') else '')
                  + (f" · tests {r['recorded_tests_passed']}" if r.get('recorded_tests_passed') is not None else '')))
    lines.append(f"Related recorded rows: {x.get('total', 0)} total · "
                 f"{len(x.get('records', []))} shown in this lens page"
                 + (' · more with offset=' + str(x['next_offset']) if x.get('next_offset') is not None else ''))
    return lines


def render(x):
    """Plain text for one lens() result. Pure formatting; no I/O."""
    kind = x.get('kind')
    lines = []
    if kind == 'revision':
        links = x.get('revision_links') or {}
        lines += [f"REVISION {x['id']} · {x['state']}" + (' · retired section' if x.get('retired') else ''),
                  f"Title: {x.get('title') or '(untitled)'} · created by proposal "
                  f"{str(x.get('selected_by_proposal') or '—')[:8]}",
                  f"Approved baseline {x.get('approved_baseline') if x.get('approved_baseline') is not None else '—'}"
                  f" pins @{links.get('approved_revision') if links.get('approved_revision') is not None else '—'}"
                  f"   |   Plan baseline {x.get('plan_baseline') if x.get('plan_baseline') is not None else '—'}"
                  f" pins @{links.get('plan_revision') if links.get('plan_revision') is not None else '—'}",
                  f"Live/current revision: {links.get('current') if links.get('current') is not None else 'none (retired or not live)'}",
                  _receipt_line(x.get('receipt')), '',
                  '--- exact recorded Markdown (unchanged) ---',
                  x['markdown'] if x.get('markdown') is not None else
                  f"(recorded Markdown unavailable: {x.get('markdown_error')})"]
    elif kind == 'proposal':
        lines += [f"PROPOSAL {x['short']} · {x['state']} · {x['id']}",
                  'Summary: ' + str(x.get('summary') or ''),
                  'Note: ' + str(x.get('note') or '—')
                  + (' · approved by lead' if x.get('approved_by') == 'lead' else ''),
                  _receipt_line(x.get('receipt')), '',
                  'Recorded changes:']
        for c in x.get('changes', []):
            lines.append(f"  {c['section']} · base @{c['base']} → "
                         + (f"@{c['proposed_revision']}" if c.get('proposed_revision') is not None else 'retired')
                         + f" · {c['relation']} · {c.get('title', '')} (+{c.get('added', 0)}/-{c.get('removed', 0)})"
                         + (f" · applied @{c['applied_version']}" if c.get('applied_version') is not None else ''))
        lines += ['', '--- unified diff of the recorded proposal (read only) ---',
                  x.get('diff') if x.get('diff') is not None
                  else f"(diff unavailable: {x.get('diff_error')})"]
    elif kind == 'baseline':
        lines += [f"BASELINE {x.get('number', '?')} · {x['state']} · {x['id']}",
                  'Summary: ' + str(x.get('summary') or ''),
                  'Note: ' + str(x.get('note') or '—'),
                  'Recorded design matches this baseline: ' + ('yes' if x.get('matches_current') else 'no'),
                  _receipt_line(x.get('receipt')), '',
                  'Pinned recorded revisions: ' + (', '.join(
                      f"{k}@{v}" for k, v in sorted((x.get('pinned') or {}).items())) or 'none'),
                  'Frozen concept attachments: ' + (', '.join(
                      f"{a['section']}:{a['hash'][:12]}" for a in x.get('attachments', [])) or 'none'), '',
                  '--- excerpt of the recorded baseline description ---',
                  x.get('description_excerpt') if x.get('description_excerpt') is not None
                  else f"(description unavailable: {x.get('description_error')})"]
    elif kind == 'receipt':
        record = x.get('decision_record')
        lines += [f"DECISION RECEIPT {x['id']} · recorded",
                  'Outcome: ' + str(x.get('outcome') or '(not yet confirmed)'),
                  'Decision: ' + str(x.get('decision') or '—') + ' · kind: ' + str(x.get('receipt_kind') or '—'),
                  'Auto-resume run: ' + str(x.get('run_id') or 'none recorded')
                  + ' · decision cursor ' + str(x.get('seq') if x.get('seq') is not None else 'not yet confirmed'),
                  'Target: ' + str(x.get('target') or '—') + ' (' + str(x.get('target_kind')) + ')']
        if record:
            lines.append(f"Recorded target state: {record.get('state')} · {record.get('summary', '')}")
        lines.append('A receipt records whether the decision committed and whether auto-resume started; '
                     'it grants no authority.')
    else:
        lines += [f"{kind} {x.get('id')}"]
    lines += _related_lines(x)
    lines += ['', x.get('note') or 'Read only. Recorded links only; nothing was approved or changed.']
    return '\n'.join(lines)


def render_comparison(x, c):
    """Plain text for a compare() result, with the revision lens kept as context."""
    return '\n'.join([
        f"COMPARE {c['section']} · @{c['left']} ({c['left_relation']}) → @{c['right']} ({c['right_relation']})",
        f"+{c['added']} / -{c['removed']}" + (' · identical revisions' if c.get('same') else '')
        + (' · shortened for display' if c.get('truncated') else ''),
        '', '--- unified diff of recorded revisions (read only) ---',
        c.get('diff') or '(no line differences)', '',
        'Nothing was applied or approved. Select the result again for its decision lens; '
        'the current draft is ' + str(x.get('revision_links', {}).get('current')) + '.'])


class DesignSearch(Window):
    PAGE = design_search.PAGE

    def __init__(self, parent=None, store=None, state=None, title='Design search · read-only'):
        super().__init__(parent)
        from . import panels
        self._panels = panels
        self.store, self.state = _source(parent, store, state)
        self.title(title)
        self.configure(bg=BG, padx=px(10), pady=px(8))
        try:
            self.geometry(f'{min(px(1120), self.winfo_screenwidth() - 60)}x'
                          f'{min(px(760), self.winfo_screenheight() - 110)}')
        except tk.TclError:
            pass
        self.offset = 0
        self.records = []
        self.last = None
        self.lens = None
        self.current_row = None
        self.comparison = None

        panels.label(self, 'Search recorded design: revisions, proposals, baselines and decision receipts',
                     GREEN, 14).pack(fill='x')
        panels.label(self, 'Read only · one snapshot · mentions are text, citations are recorded, downstream work is potential impact.',
                     GREY).pack(fill='x', pady=px(3))
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x')
        self.query = tk.StringVar(self)
        entry = ttk.Entry(bar, textvariable=self.query)
        entry.pack(side='left', fill='x', expand=True, padx=(0, px(6)))
        entry.bind('<Return>', lambda _e: self.do_search(reset=True))
        self.kind = tk.StringVar(self, value='All')
        ttk.Combobox(bar, textvariable=self.kind, values=['All', *design_search.KINDS], state='readonly',
                     width=10).pack(side='left', padx=px(3))
        self.statefilter = tk.StringVar(self, value='All')
        ttk.Combobox(bar, textvariable=self.statefilter, state='readonly', width=11, values=[
            'All', 'current', 'historical', 'retired', 'pending', 'approved', 'changes', 'declined',
            'recorded']).pack(side='left', padx=px(3))
        panels.button(bar, 'Search', lambda: self.do_search(reset=True), True).pack(side='left', padx=(px(4), 0))

        box = tk.Frame(self, bg=BG)
        box.pack(fill='both', expand=True, pady=px(4))
        self.rows = ttk.Treeview(box, columns=('kind', 'state', 'ref', 'summary'), show='headings',
                                 height=9, selectmode='browse')
        for col, heading, width in zip(self.rows['columns'], ('Record', 'State', 'Reference', 'Summary'),
                                       (115, 100, 250, 470)):
            self.rows.heading(col, text=heading)
            self.rows.column(col, width=px(width), minwidth=px(45))
        scroll = ttk.Scrollbar(box, command=self.rows.yview)
        self.rows.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.rows.pack(fill='both', expand=True)
        self.rows.bind('<<TreeviewSelect>>', self.show)

        self.summary = panels.label(self, '', GREEN)
        self.summary.pack(fill='x', pady=px(3))
        nav = tk.Frame(self, bg=BG)
        nav.pack(fill='x')
        self.prev = panels.button(nav, 'Previous', lambda: self.page(-1))
        self.prev.pack(side='left')
        self.next = panels.button(nav, 'Next', lambda: self.page(1))
        self.next.pack(side='left', padx=px(4))
        self.compare_button = panels.button(nav, 'Compare revision with current', self.compare_selected)
        self.compare_button.pack(side='left', padx=px(8))
        self.markdown_button = panels.button(nav, 'Exact Markdown', self.show_markdown)
        self.markdown_button.pack(side='left')
        self.body = panels.area(self, 17)
        self.body.pack(fill='both', expand=True, pady=px(4))
        self._sync()
        self.do_search(reset=True)

    # ------------------------------------------------------------ search and page

    def _filters(self):
        kind = self.kind.get()
        state = self.statefilter.get()
        return (None if kind == 'All' else kind), (None if state == 'All' else state)

    def do_search(self, reset=False, event=None):
        if reset:
            self.offset = 0
        kind, state = self._filters()
        try:
            found = design_search.search(self.store, self.state, self.query.get().strip(), kind=kind,
                                         state=state, offset=self.offset, size=self.PAGE)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self.records = []
            self.last = None
            self.lens = None
            self.rows.delete(*self.rows.get_children())
            self.summary.config(text='Search unavailable: ' + str(exc)[:220])
            self._show_text('')
            self._sync()
            return None
        self.last = found
        self.records = found['records']
        self.rows.delete(*self.rows.get_children())
        for i, r in enumerate(self.records):
            self.rows.insert('', 'end', iid=str(i), values=(
                design_search.KIND_LABEL.get(r['kind'], r['kind']).title(), r.get('state', ''),
                r.get('ref', ''), r.get('summary', '')))
        c = found['counts']
        note = (f"{found['total']} recorded match(es) · revisions {c['revision']} · proposals {c['proposal']} · "
                f"baselines {c['baseline']} · receipts {c['receipt']}")
        if self.offset:
            note += f" · from offset {self.offset}"
        if found['source_unreadable']:
            note += ' · some revision text unreadable'
        if found['scan_truncated']:
            note += ' · text scan shortened (narrow the query)'
        self.summary.config(text=note)
        self.prev.configure(state='normal' if self.offset > 0 else 'disabled')
        self.next.configure(state='normal' if found['next_offset'] is not None else 'disabled')
        if self.records:
            self.rows.selection_set('0')
            self.rows.focus('0')
            self.show()
        else:
            self.lens = None
            self.current_row = None
            self._show_text('No recorded design item matches this search. Clear the query to list all recorded items.')
            self._sync()
        return found

    def page(self, direction):
        if direction < 0:
            if self.offset <= 0:
                return
            self.offset = max(0, self.offset - self.PAGE)
        else:
            if not self.last or self.last.get('next_offset') is None:
                return
            self.offset = self.last['next_offset']
        self.do_search()

    # ------------------------------------------------------------ selection and lens

    def _show_text(self, text):
        self.body.configure(state='normal')
        self.body.delete('1.0', 'end')
        self.body.insert('1.0', text)
        self.body.configure(state='disabled')

    def _sync(self):
        x = self.lens
        can_compare = bool(x and x.get('kind') == 'revision'
                           and (x.get('revision_links') or {}).get('current') is not None
                           and (x.get('revision_links') or {}).get('current') != x.get('version'))
        can_markdown = bool(x and x.get('kind') == 'revision' and x.get('markdown') is not None)
        self.compare_button.configure(state='normal' if can_compare else 'disabled')
        self.markdown_button.configure(state='normal' if can_markdown else 'disabled')

    def show(self, event=None):
        selected = self.rows.selection()
        if not selected or not self.records:
            return
        try:
            row = self.records[int(selected[0])]
        except (ValueError, IndexError):
            return
        try:
            x = design_search.lens(self.store, self.state, row['ref'])
        except (ValueError, OSError, KeyError, TypeError, IndexError) as exc:
            self.lens = None
            self.comparison = None
            self.current_row = row
            self._show_text(f"{row.get('kind')} {row.get('ref')} · decision lens unavailable "
                            f"({type(exc).__name__}): {str(exc)[:240]}")
            self._sync()
            return
        self.current_row = row
        self.comparison = None
        self.lens = x
        self._show_text(render(x))
        self._sync()

    def compare_selected(self):
        x = self.lens
        if not x or x.get('kind') != 'revision':
            return None
        try:
            c = design_search.compare(self.store, self.state, x['section'], x['version'], 'current')
        except ValueError as exc:
            self._show_text('Comparison unavailable: ' + str(exc)[:240])
            return None
        self.comparison = c
        self._show_text(render_comparison(x, c))
        return c

    def show_markdown(self):
        x = self.lens
        if not x or x.get('kind') != 'revision' or x.get('markdown') is None:
            return None
        self.comparison = None
        self._show_text(f"{x.get('title') or x['section']} · {x['id']} · exact recorded Markdown "
                        f"({x['state']})\n\n{x['markdown']}")
        return x['markdown']
