"""The Book tab of the Design page: everything the user asked for, in short lines. See book.py."""
import time
import tkinter as tk

from . import book, design
from .dpi import font, px
from .review_ui import Rows, button, tabs
from .theme import BG, EMPHASIS, GREY, PANEL, SUBTLE

GROUPS = (('Never do', 'avoid', 'no'), ('Wishes', 'want', 'wish'), ('Decisions', 'decision', 'choice'), ('Fixes to keep', 'fix', 'fix'))
CHOICES = {'Never do': 'avoid', 'Wish': 'want', 'Decision': 'decision'}
OLD = 20


def about(s, e):
    """What a line is about, in names the user knows."""
    if not e['about']:
        return 'Whole project'
    parts = design.view(s)['sections']
    names = [s['tasks'][k]['path'].rsplit('/', 1)[-1] if k in s['tasks'] else parts[k]['versions'][-1]['title'] or k if k in parts else k for k in e['about']]
    return ', '.join(names[:3])+(f' and {len(names)-3} more' if len(names) > 3 else '')


class Book(tk.Frame):
    def __init__(self, parent, panel):
        super().__init__(parent, bg=BG)
        self.panel, self.store = panel, panel.store
        self.s, self.items, self.selected, self.drawn, self.writing, self.words = None, {}, None, None, None, ''
        left = tk.Frame(self, bg=BG, width=px(390))
        left.pack(side='left', fill='y', padx=(0, px(14)))
        left.pack_propagate(False)
        if not panel.readonly:
            button(left, 'Write something down', self.write, True).pack(side='bottom', fill='x', pady=(px(8), 0), padx=(0, px(16)))
        self.list = Rows(left, self.store, self.select)
        self.list.pack(fill='both', expand=True)
        self.side = tk.Frame(self, bg=PANEL, padx=px(18), pady=px(14))
        self.side.pack(side='left', fill='both', expand=True)

    def show(self, s, words=''):
        """Read the book again. Text being written is kept."""
        self.s, self.words = s, words
        rows = []
        for e in book.entries(s):
            where = about(s, e)
            if all(w in (e['text']+' '+where).lower() for w in words.lower().split()):
                rows.append(dict(id=e['id'], title=' '.join(e['text'].split())[:140], detail=where+(' · from you' if e['by'] == 'user' else ' · from the lead'), item=e))
        live = [r for r in rows if r['item']['state'] == 'active'][::-1]
        old = [dict(r, badge='old') for r in rows if r['item']['state'] != 'active'][::-1][:OLD]
        sections = [(h, [dict(r, badge=badge) for r in live if r['item']['kind'] == kind], '') for h, kind, badge in GROUPS]
        sections.append(('No longer counts', old, ''))
        if not rows:
            sections = [('', [], 'Nothing found.' if words else 'Nothing here yet. Tell your lead what you want and what you do not want, and it is written down here.')]
        self.items = {r['id']: r for _, group, _ in sections for r in group}
        if self.selected not in self.items:
            self.selected = next(iter(self.items), None)
        self.list.fill(sections, self.selected)
        if self.writing is None:
            self.draw()

    def select(self, ident):
        self.selected = ident
        self.list.mark(ident)
        if self.writing is not None and self.text.get('1.0', 'end').strip() != self.writing.get('text', ''):
            self.says.configure(text='Save or leave what you are writing first.')
            return
        self.writing = None
        self.draw()

    def line(self, text, fg=SUBTLE, size=14, bold=False, gap=3, side='top'):
        w = tk.Label(self.side, text=text, bg=PANEL, fg=fg, font=font(size, bold), justify='left', anchor='w')
        w.pack(side=side, fill='x', pady=(px(gap), 0))
        w.bind('<Configure>', lambda e: w.configure(wraplength=max(60, e.width-4)))
        return w

    def clear(self):
        for child in self.side.winfo_children():
            child.destroy()
        self.drawn = None
        self.says = self.line('', EMPHASIS, 13, side='bottom')
        self.bar = tk.Frame(self.side, bg=PANEL)
        self.bar.pack(side='bottom', fill='x', pady=(px(9), 0))

    def draw(self):
        row = self.items.get(self.selected)
        if self.drawn == (row and (row['item'], row['detail'])) and self.side.winfo_children():
            return
        self.clear()
        self.drawn = row and (row['item'], row['detail'])
        if not row:
            self.line('The book keeps what you asked for, so nothing gets lost when files are made again or you come back later.', GREY)
            return
        e = row['item']
        self.line(book.KINDS[e['kind']], EMPHASIS, 19, True)
        who = 'You said this' if e['by'] == 'user' else 'Written by the lead'
        self.line(f"{about(self.s, e)}  ·  {who}, {time.strftime('%d %b %H:%M', time.localtime(e['at']))}", GREY, 13)
        from .panels import area
        box = area(self.side, 6)
        box.configure(bg=BG, font=font(15))
        box.insert('1.0', e['text'])
        box.configure(state='disabled')
        every = {x['id']: x for x in book.entries(self.s)}
        for text in [f"Took the place of: {every[k]['text'][:200]}" for k in e['replaces'] if k in every]+[
                f"Now counts instead: {every[e['replaced_by']]['text'][:200]}" if e.get('replaced_by') in every else '',
                'You answered: '+e['said'] if e.get('said') else '', 'Why it went: '+e['why'] if e.get('why') else '']:
            if text:
                self.line(text, GREY, 13, side='bottom', gap=6)
        box.pack(fill='both', expand=True, pady=(px(10), 0))
        if e['state'] == 'active' and not self.panel.readonly:
            button(self.bar, 'Change it', lambda: self.write(e), True).pack(side='left', padx=(0, px(6)))
            button(self.bar, 'Take it out', lambda: self.act(lambda: book.remove(self.store, e['id']), 'Taken out. Tell your lead if finished files should change too.')).pack(side='left')
        if e['about']:
            button(self.bar, 'See it on the Map', lambda: self.panel.app.goto('Map', ('book', e['id']))).pack(side='right')

    def write(self, old=None):
        """An empty page for a new line, or an older line to write again."""
        self.writing = dict(old or {})
        self.kind = self.writing.get('kind', 'want')
        self.clear()
        self.line('Change this line' if old else 'Write something down', EMPHASIS, 19, True)
        self.line('About: '+(about(self.s, old) if old else 'Whole project. Tell your lead if it is only about one part.'), GREY, 13)
        if self.kind != 'fix':
            self.kinds = tk.Frame(self.side, bg=PANEL)
            self.kinds.pack(fill='x', pady=(px(10), 0))
            self.pick(next(n for n, k in CHOICES.items() if k == self.kind))
        button(self.bar, 'Keep it', self.save, True).pack(side='left', padx=(0, px(6)))
        button(self.bar, 'Never mind', self.leave).pack(side='left')
        from .panels import area
        self.text = area(self.side, 6)
        self.text.configure(bg=BG, font=font(15))
        self.text.insert('1.0', self.writing.get('text', ''))
        self.text.pack(fill='both', expand=True, pady=(px(10), 0))
        self.text.focus_set()

    def pick(self, name):
        self.kind = CHOICES[name]
        tabs(self.kinds, tuple(CHOICES), name, self.pick, PANEL, 13)

    def leave(self):
        self.writing = None
        self.draw()

    def save(self):
        old, text = self.writing, self.text.get('1.0', 'end').strip()
        if not text:
            self.says.configure(text='Write a sentence first.')
        elif (text, self.kind) == (old.get('text'), old.get('kind')):
            self.leave()
        else:
            self.act(lambda: book.save(self.store, self.kind, text, old.get('about', ()), old.get('id')), 'Saved. Your lead sees it the next time you talk.')

    def act(self, work, done):
        try:
            made = work()
        except (ValueError, OSError) as exc:
            self.says.configure(text='Not saved. '+str(exc)[:200])
            return
        self.writing = None
        self.selected = made or self.selected
        self.show(self.store.read(), self.words)
        self.says.configure(text=done)
