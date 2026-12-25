"""The Design page: documents to read and approve, the project book, the project's files, lessons, and technical views.

A list on the left, the selected item on the right, no extra windows. Decisions go through
design.decide and amend.decide with the digest of exactly what was shown."""
import tkinter as tk
from pathlib import PurePosixPath
from tkinter import ttk

from . import amend, big_picture, design, looks, planning
from .dpi import font, px
from .map_ui import kind_of
from .review_ui import OUTCOME, Detail, Rows, button, diff_text, entries, fill_text, offers, picture, tabs
from .theme import ACCENT, BG, EMPHASIS, GREY, PANEL, SUBTLE, TEXT
from .workspace import digest

TABS = ('Documents', 'Book', 'Files', 'Lessons', 'More')
FILE_ORDER = ('Pictures', 'Sound', 'Video', '3D models', 'Documents', 'Code', 'Data', 'Other')
SHOWN = 60           # rows per group; Find reaches the rest


def documents(s):
    """(waiting, approved sections, research) as list rows. 'item' is what a decision is bound to."""
    waiting, approved, research = [], [], []
    d = design.view(s)
    for k, p in design.pending(s).items():
        names = ', '.join(c['title'] for c in p['changes'][:3])
        extra = f" and {len(p['changes'])-3} more" if len(p['changes']) > 3 else ''
        waiting.append(dict(id=k, kind='proposal', title=p['summary'][:120], detail='Change to '+names+extra, badge='change', item=p))
    for k, b in design.pending_baselines(s).items():
        waiting.append(dict(id=k, kind='baseline', title='Approve the design for building', detail=b['summary'][:160], badge='go', item=b))
    for k, a in amend.pending(s).items():
        waiting.append(dict(id=k, kind='amendment', title=a['summary'][:120], detail='Change to the plan', badge='plan', item=a))
    live, art = design.current(s), design.attachments(s)
    for k, v in sorted(live.items()):
        last = d['sections'][k]['versions'][-1]
        approved.append(dict(id='section:'+k, kind='section', title=last['title'] or k, detail=k+(f' · version {v}' if v > 1 else ''),
                             badge='text', item=[v, last['hash'], art.get(k)], section=k))
    if len(approved) > 1:
        approved.insert(0, dict(id='current', kind='current', title='Read everything', detail=f'All {len(live)} parts in one page',
                                badge='all', item=[list(x) for x in sorted(live.items())]))
    done = [j for j in planning.jobs(s).values() if j['status'] == 'done' and j['kind'] != 'draft']
    for j in sorted(done, key=lambda j: -j['created'])[:10]:
        research.append(dict(id='report:'+j['id'], kind='report', title=j['brief'][:120], detail='Research by a worker', badge='notes', item=j['id']))
    return waiting, approved, research


def plan_words(s, a):
    """A plan change as readable text. amend.describe keeps the exact technical form for the lead."""
    tasks = s['tasks']
    out = [('You asked for this: ' if a.get('operator_request') else '')+a['summary']]
    if design.gate(s) and not design.baseline_ready(s):
        out.append('Wait: the design changed since it was last approved for building. Approve the design first.')

    added = {x['id']: x['path'] for x in a['add']}
    file_name = lambda k: added.get(k) or tasks.get(k, {}).get('path', k)

    def part(title, rows):
        if rows:
            out.append('## '+title+'\n'+'\n'.join('- '+r for r in rows))
    part('New files', [f"**{x['path']}**"+(f" (after {', '.join(x['deps'])})" if x['deps'] else '')
                       +(' · you will review it' if x.get('review') else '')+': '+' '.join(x['brief'].split())[:400] for x in a['add']])
    part('Files to make again', [f"**{tasks[r['task']]['path']}**: {r['note']}"
                                 +(' The current file stays until you approve the new one.' if tasks[r['task']]['status'] in amend.DONE else '')
                                 +(f" It will also use {', '.join(file_name(d) for d in r['add_deps'])}." if r.get('add_deps') else '')
                                 +(f" It will also build: {', '.join(r['add_refs'])}." if r.get('add_refs') else '')
                                 +(f" Includes {len(r['memory'])} rule(s) that were left out before." if r.get('memory') else '')
                                 for r in a['redo']])
    part('Files to drop from the plan', [f"**{tasks[k]['path']}** (now {tasks[k]['status']})" for k in a['cancel']])
    rows = []
    for e in a.get('departments', []):
        new, old = e['department'], e.get('before') or {}
        text = f"**{new['name']}**, led by {e['task']}"
        for key, name in (('budget', 'budget'), ('tools', 'tools')):
            if new.get(key) != old.get(key):
                text += f", {name}: {old.get(key, 'not set')} → {new.get(key, 'not set')}"
        rows.append(text)
    part('Departments', rows)
    if a.get('shared_add'):
        out.append('## Added to the notes every worker sees\n'+a['shared_add'])
    if a.get('shared_edits'):
        out.append('## Changed in the notes every worker sees\n'+'\n'.join(f"- {e['find']} → {e['replace'] or '(removed)'}" for e in a['shared_edits']))
    if a.get('run'):
        out.append('## New steps to run and test it\n'+a['run'])
    if a.get('isolated'):
        out.append('Only this one file runs after you approve.')
    return '\n\n'.join(out)


def files(s):
    """{kind: [row]} of every finished or waiting file and media result, one row per path."""
    waiting, lead, decided = ([r for r in rows if not r.get('look') and not r.get('sounds')] for rows in entries(s, None))
    latest = {}
    for r in reversed(decided):                       # oldest first, so the newest approval of a path wins
        if r['decision'] == 'approved':
            latest[r['path']] = r
    for k, t in (s.get('tasks') or {}).items():       # files written without a review
        kept = t.get('stage')
        if t['status'] == 'verified' and kept and (latest.get(t['path']) or {}).get('hash') != kept:
            latest[t['path']] = dict(id='file:'+k, path=t['path'], kind=kind_of(t['path']), hash=kept, task=k, media=False, why='',
                                     checks=t.get('checks') or [], decision='kept', note='', by=t.get('chosen') or '',
                                     attempt=t.get('attempt') or 0, cost=None, before=None, asked='', at=0,
                                     shots=[dict(png=p['png'], title=p['title']) for p in looks.shots(s, k, kept)][:4])
    for r in (*lead, *waiting):
        latest[r['path']] = r
    out = {}
    for r in sorted(latest.values(), key=lambda r: r['path'].casefold()):
        out.setdefault(r['kind'], []).append(r)
    return {k: out[k] for k in FILE_ORDER if k in out}


class Reader(tk.Frame):
    """One design document with its versions, links and decision."""
    def __init__(self, parent, page):
        super().__init__(parent, bg=PANEL, padx=px(18), pady=px(14))
        self.page, self.panel, self.app = page, page.panel, page.panel.app
        self.key, self.item, self.note = '', None, None
        self.notes, self.photos = vars(self.app).setdefault('design_notes', {}), []       # typed notes survive a look at another page

    def show(self, s, row):
        """Draw this document. Typed notes survive refreshes and looking at something else."""
        self.s, self.row = s, row
        item = row and (row['id'], digest(row['item']))
        key = row and (item, self.words(), [t['id'] for t in self.used()])
        if key == self.key:
            return
        if self.note:
            self.notes[self.item] = self.note.get('1.0', 'end-1c')
        view = self.view if item == self.item and self.key else 'New'
        self.key, self.item = key, item
        for child in self.winfo_children():
            child.destroy()
        self.note, self.photos, self.buttons = None, [], {}
        if row is None:
            self.line('Pick something on the left to read it here.', GREY, 14)
            return
        self.says = self.line('', ACCENT, side='bottom')
        if row['kind'] in ('proposal', 'baseline', 'amendment'):
            self.decision()
            if row['kind'] != 'baseline':
                self.map_button(tk.Frame(self, bg=PANEL) if self.panel.readonly else self.bar)
        self.line(row['title'], EMPHASIS, 19, True)
        self.line(self.words(), GREY)
        self.names = self.views()
        if len(self.names) > 1:
            self.tabs = tk.Frame(self, bg=PANEL)
            self.tabs.pack(fill='x', pady=(px(8), 0))
        self.links()
        self.stage = tk.Frame(self, bg=PANEL)
        self.stage.pack(fill='both', expand=True, pady=(px(10), px(6)))
        self.look(view)

    def line(self, text, fg=SUBTLE, size=13, bold=False, side='top', gap=2):
        w = tk.Label(self, text=text, bg=PANEL, fg=fg, font=font(size, bold), justify='left', anchor='w')
        w.pack(side=side, fill='x', pady=(px(gap), 0))
        w.bind('<Configure>', lambda e: w.configure(wraplength=max(60, e.width-4)))
        return w

    def words(self):
        """What this is and what approving it does, in a sentence."""
        r, s = self.row, self.s
        if r['kind'] == 'proposal':
            return 'The lead wants to change the design. Approving makes this the agreed version.'
        if r['kind'] == 'baseline':
            if design.matches(s, r['item']) and not design.pending(s):
                return 'Approving lets the lead plan and build from exactly these versions.'
            if design.matches(s, r['item']):
                return 'Decide the design changes above first. If you approve one, this goes out of date.'
            return 'Out of date: the design changed after this was prepared. Decline it and the lead can make a new one.'
        if r['kind'] == 'amendment':
            return 'This changes which files get made. If work is running, it picks up the change by itself.'
        if r['kind'] == 'report':
            return 'Something to read before you decide. It changes nothing by itself.'
        b = design.approved_baseline(s)
        if not b:
            return 'Agreed, but not approved for building yet.'
        if r['kind'] == 'section':
            same = b['sections'].get(r['section']) == r['item'][0]
        else:
            same = design.matches(s, b)
        return 'Approved for building.' if same else 'Agreed, but changed since the design was last approved for building.'

    def used(self):
        """Tasks that follow this part of the design."""
        if self.row['kind'] != 'section':
            return []
        return [t for t in self.s['tasks'].values() if self.row['section'] in (t.get('refs') or {}) and t['status'] != 'cancelled']

    def versions(self):
        return design.view(self.s)['sections'][self.row['section']]['versions'] if self.row['kind'] == 'section' else []

    def views(self):
        r = self.row
        if (r['kind'] == 'proposal' and any(c['old'] for c in r['item']['changes'])) or len(self.versions()) > 1:
            return ('New', 'Before', 'Changes')
        return ('New',)

    def text_of(self, ref):
        return self.panel.store.get(ref).decode('utf8', 'replace') if ref else ''

    def body_text(self, name):
        r, s = self.row, self.s
        if r['kind'] == 'proposal':
            if name == 'Changes':
                return design.diff(self.panel.store, r['item'])
            out = []
            for c in r['item']['changes']:
                state = 'new part' if not c['old'] else 'changed' if c['new'] else 'to be removed'
                text = self.text_of(c['old'] if name == 'Before' else c['new'] or c['old'])
                if name == 'Before' and not c['old']:
                    text = 'This part is new, so there is no earlier version.'
                many = len(r['item']['changes']) > 1 or not c['new']
                out.append((f"# {c['title']} ({state})\n\n" if many else '')+text)
            return '\n\n'.join(out)
        if r['kind'] == 'baseline':
            parts = design.view(s)['sections']
            return '\n\n'.join(self.text_of(next(v['hash'] for v in parts[k]['versions'] if v['version'] == n))
                               for k, n in sorted(r['item']['sections'].items()))
        if r['kind'] == 'amendment':
            return plan_words(s, r['item'])
        if r['kind'] == 'report':
            return planning.report(self.panel.store, s, r['item'])['text']
        if r['kind'] == 'current':
            return '\n\n'.join(design.text(self.panel.store, s, k) for k, _ in r['item'])
        rows = self.versions()
        new, before = self.text_of(rows[-1]['hash']), self.text_of(rows[-2]['hash']) if len(rows) > 1 else ''
        return new if name == 'New' else before if name == 'Before' else diff_text(before, new)

    def look(self, name):
        self.view = name
        if len(self.names) > 1:
            tabs(self.tabs, self.names, name, self.look, PANEL, 13)
        for child in self.stage.winfo_children():
            child.destroy()
        self.photos = []
        self.art()
        from .panels import area
        self.text = area(self.stage, 6)
        self.text.configure(bg=BG)
        self.text.pack(fill='both', expand=True)
        try:
            self.shown = self.body_text(name)
        except (OSError, ValueError, KeyError, StopIteration):
            self.shown = 'This text is no longer stored, so it cannot be shown.'
        fill_text(self.text, self.shown, 'diff' if name == 'Changes' else 'doc')
        self.width = None
        self.text.bind('<Configure>', self.reflow)

    def reflow(self, event):
        """Tables are laid out for the width, so draw the text again after a resize."""
        if self.width not in (None, event.width) and self.view != 'Changes' and self.text.tag_ranges('thead'):
            top = self.text.yview()[0]
            fill_text(self.text, self.shown, 'doc')
            self.text.yview_moveto(top)
        self.width = event.width

    def art(self):
        """Approved concept art for this part, above its text."""
        images = design.attachments(self.s).get(self.row.get('section')) or []
        if images and self.view == 'New':
            strip = tk.Frame(self.stage, bg='#151515')
            strip.pack(fill='x', pady=(0, px(8)))
            for n, ref in enumerate(images[:4]):
                photo = picture(self, self.panel.store, ref, px(240), px(170))
                if photo:
                    self.photos.append(photo)
                    shown = tk.Label(strip, image=photo, bg='#151515')
                    shown.pack(side='left', padx=px(6), pady=px(6))
                    big_picture.clickable(shown, self.panel.store, [(i, self.row['title']) for i in images], n)

    def map_button(self, bar):
        if not bar.winfo_manager():
            bar.pack(side='bottom', fill='x', pady=(px(9), 0))
        button(bar, 'See it on the Map', self.on_map).pack(side='right')

    def on_map(self):
        if self.note:
            self.notes[self.item] = self.note.get('1.0', 'end-1c')
        self.app.goto('Map', (self.row['kind'], self.row.get('section') or self.row['id']))

    def links(self):
        if self.row['kind'] != 'section':
            return
        used = self.used()
        box = tk.Frame(self, bg=PANEL)
        box.pack(side='bottom', fill='x', pady=(px(4), 0))
        self.map_button(box)
        tk.Label(box, text='Used by' if used else 'No files use this part yet.', bg=PANEL, fg=GREY, font=font(13)).pack(side='left')
        for t in used[:4]:
            link = tk.Label(box, text=PurePosixPath(t['path']).name+'  ›', bg=PANEL, fg=TEXT, font=font(13, True), cursor='hand2')
            link.pack(side='left', padx=(px(12), 0))
            link.bind('<Button-1>', lambda _, k=t['id']: self.app.goto('Tasks', k))
        if len(used) > 4:
            tk.Label(box, text=f'and {len(used)-4} more', bg=PANEL, fg=GREY, font=font(13)).pack(side='left', padx=(px(12), 0))

    def decision(self):
        if self.panel.readonly:
            self.says.configure(text='The project folder is missing, so nothing can be decided here.')
            return
        from .panels import area
        bar = self.bar = tk.Frame(self, bg=PANEL)
        bar.pack(side='bottom', fill='x', pady=(px(9), 0))
        for name, choice in (('Approve', 'approved'), ('Ask for changes', 'changes'), ('Decline', 'declined')):
            self.buttons[choice] = button(bar, name, lambda c=choice: self.decide(c), choice == 'approved')
            self.buttons[choice].pack(side='left', padx=(0, px(6)))
        self.note = area(self, 3)
        self.note.configure(bg=BG)
        self.note.insert('1.0', self.notes.get(self.item, ''))
        self.note.pack(side='bottom', fill='x')
        self.line('Note for the lead · needed when you ask for changes', GREY, side='bottom', gap=8)

    def decide(self, choice):
        note = self.note.get('1.0', 'end').strip()
        if choice == 'changes' and not note:
            self.says.configure(text='Write what should change in the note first.')
            self.note.focus_set()
            return
        try:
            act = amend.decide if self.row['kind'] == 'amendment' else design.decide
            act(self.panel.store, self.row['id'], digest(self.row['item']), choice, note)
        except Exception as exc:
            self.says.configure(text='Not saved. '+str(exc)[:200])
            return
        from . import resume
        self.panel.said = OUTCOME[choice]+': '+self.row['title'][:80]+'.'+(
            resume.outcome(self.panel.store) or ' Tell your lead so it can continue.')
        self.app.fetch()


class DesignPage(tk.Frame):
    def __init__(self, panel):
        super().__init__(panel, bg=BG)
        self.panel, self.app = panel, panel.app
        self.tab, self.s = 'Documents', None
        self.sides = {}                      # tab: frame, kept so a half-written note survives switching
        self.lists, self.details, self.items, self.chosen, self.finds = {}, {}, {}, {}, {}
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x', pady=(0, px(10)))
        self.bar = tk.Frame(bar, bg=BG)
        self.bar.pack(side='left')
        self.query = tk.StringVar(self)
        self.find = tk.Frame(bar, bg=BG)
        entry = ttk.Entry(self.find, textvariable=self.query, width=24, font=font(14))
        entry.pack(side='right')
        tk.Label(self.find, text='Find', bg=BG, fg=GREY, font=font(13)).pack(side='right', padx=px(8))
        from .guide import ITEMS
        self.find.help_at = entry.help_at = lambda x, y: ('Find', ITEMS['find'], True)
        self.query.trace_add('write', lambda *_: self.s and self.fill())
        self.body = tk.Frame(self, bg=BG)
        self.body.pack(fill='both', expand=True)
        self.open('Documents')

    def open(self, tab):
        """Show one tab. Each keeps its own Find words, selection and typed text."""
        self.finds[self.tab] = self.query.get()
        self.tab = tab
        tabs(self.bar, TABS, tab, self.open)
        for side in self.sides.values():
            side.pack_forget()
        if tab not in self.sides:
            self.sides[tab] = self.build(tab)
        self.sides[tab].pack(fill='both', expand=True)
        if tab == 'More':
            self.find.pack_forget()
        else:
            self.find.pack(side='right')
        self.query.set(self.finds.get(tab, ''))      # also fills the list
        self.panel.note.configure(text='')

    def build(self, tab):
        side = tk.Frame(self.body, bg=BG)
        if tab == 'More':
            self.more(side)
        elif tab == 'Book':
            from .book_ui import Book
            self.book = Book(side, self.panel)
            self.book.pack(fill='both', expand=True)
        elif tab == 'Lessons':
            from .lessons_ui import Lessons
            self.lessons = Lessons(side, self.panel.store)
            self.lessons.pack(fill='both', expand=True)
        else:
            left = tk.Frame(side, bg=BG, width=px(330))
            left.pack(side='left', fill='y', padx=(0, px(14)))
            left.pack_propagate(False)
            self.lists[tab] = Rows(left, self.panel.store, self.select)
            self.lists[tab].pack(fill='both', expand=True)
            self.details[tab] = Reader(side, self) if tab == 'Documents' else Detail(side, self.panel)
            self.details[tab].pack(side='left', fill='both', expand=True)
        return side

    @property
    def detail(self):
        return self.details.get(self.tab)

    def show(self, s):
        self.s = s
        self.panel.note.configure(text=getattr(self.panel, 'said', ''))
        self.fill()

    def match(self, *text):
        hay = ' '.join(text).lower()
        return all(w in hay for w in self.query.get().lower().split())

    def fill(self):
        words = self.query.get().strip()
        if self.tab == 'Lessons':
            self.lessons.show(words)
        if self.tab == 'Book':
            self.book.show(self.s, words)
        if self.tab not in self.lists:
            return
        sections = self.document_rows(words) if self.tab == 'Documents' else self.file_rows()
        self.items[self.tab] = items = {r['id']: r for _, rows, _ in sections for r in rows}
        if words and not items:
            sections = [('', [], 'Nothing found. Search design under More looks through older versions too.'
                         if self.tab == 'Documents' else 'Nothing found.')]
        if self.chosen.get(self.tab) not in items:
            self.chosen[self.tab] = next(iter(items), None)
        self.lists[self.tab].fill(sections, self.chosen[self.tab])
        self.beside()

    def document_rows(self, words):
        def text(r):
            try:
                return design.text(self.panel.store, self.s, r['section']) if words and r['kind'] == 'section' else ''
            except (OSError, ValueError, KeyError):
                return ''
        waiting, approved, research = documents(self.s)
        empty = '' if words or waiting else 'Nothing written yet. Tell your lead what you want to build and the design shows up here.'
        return [(h, [r for r in rows if self.match(r['title'], r['detail'], text(r))], none)
                for h, rows, none in (('Waiting for you', waiting, ''), ('The design', approved, empty), ('Research', research, ''))]

    def file_rows(self):
        out = []
        for kind, rows in files(self.s).items():
            rows = [r for r in rows if self.match(r['path'], r['by'])]
            shown = rows[:SHOWN]
            chosen = next((r for r in rows[SHOWN:] if r['id'] == self.chosen.get('Files')), None)
            shown += [chosen] if chosen else []
            out.append((kind+(f' · {len(shown)} of {len(rows)}, use Find for more' if len(rows) > len(shown) else ''), [
                dict(r, title=PurePosixPath(r['path']).name, detail=str(PurePosixPath(r['path']).parent).replace('.', 'Main folder')
                     if '/' not in r['path'] else str(PurePosixPath(r['path']).parent),
                     state='Waiting' if r['decision'] == 'pending' else '', urgent=r['decision'] == 'pending') for r in shown], ''))
        return out or [('', [], 'No finished files yet. They show up here as they are made.')]

    def beside(self):
        row = self.items[self.tab].get(self.chosen[self.tab])
        self.detail.show(*((self.s, row) if self.tab == 'Documents' else (row,)))

    def select(self, ident):
        if ident in self.items.get(self.tab, {}):
            self.chosen[self.tab] = ident
            self.panel.said = ''
            self.panel.note.configure(text='')
            self.lists[self.tab].mark(ident)
            self.beside()

    def pick(self, ident):
        """Bring up one document from another page: a waiting item or a design section name."""
        self.open('Documents')
        self.query.set('')
        self.select(ident if ident in self.items['Documents'] else 'section:'+str(ident))

    def more(self, side):
        """Views for looking deeper, each with a sentence that says what it is."""
        from .design_graph_ui import DesignGraphWindow
        from .design_ui import DesignSearch
        from .inventory_ui import Inventory
        from .operator_views import MemoryGapsWindow
        offers(side, 'For a closer look. You rarely need these, and opening them changes nothing.', [
            (name, lambda v=view: self.launch(v)) for name, view in (
                ('Search design', DesignSearch), ('Inventory', Inventory), ('Memory gaps', MemoryGapsWindow),
                ('Interactive graph', lambda p: DesignGraphWindow(p, store=p.store, state=p.state)))])

    def launch(self, view):
        try:
            view(self.panel)
        except Exception as exc:
            self.panel.note.configure(text='This cannot be opened right now. '+str(exc)[:160])
