"""The Lessons tab of the Design page: suggestions from the lead and the operator's own library.

Only text the operator saves here leaves the project, and only its text, title and origin label.
Nothing is shared or added up automatically."""
import tkinter as tk
from tkinter import messagebox, ttk

from . import context, lessons
from .dpi import font, px
from .review_ui import Rows, button
from .theme import BG, EMPHASIS, GREY, PANEL


class Lessons(tk.Frame):
    def __init__(self, parent, store, path=None):
        super().__init__(parent, bg=BG)
        self.store, self.path = store, path or lessons.library_path()
        self.live = callable(getattr(store, 'read', None))       # a project whose folder is missing is read-only
        self.items, self.selected, self.words, self.row, self.said = {}, None, '', None, ''
        self.drafts = {}
        left = tk.Frame(self, bg=BG, width=px(330))
        left.pack(side='left', fill='y', padx=(0, px(14)))
        left.pack_propagate(False)
        self.list = Rows(left, store, self.select)
        self.list.pack(fill='both', expand=True)
        self.side = tk.Frame(self, bg=PANEL, padx=px(18), pady=px(14))
        self.side.pack(side='left', fill='both', expand=True)
        self.draw()

    def show(self, words=None):
        """Read suggestions and the library again. Text being edited is kept."""
        self.words = self.words if words is None else words
        try:
            offers = [r for r in lessons.proposals(self.store) if r['state'] == 'proposed'] if self.live else []
            library = lessons.browse(self.words, path=self.path)
            used = {k for k, r in context.active(self.store.read(), 'global').items() if r.get('kind') == 'lesson'} if self.live else set()
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self.tell('Lessons cannot be read: '+str(exc)[:200])
            return
        offers = [r for r in offers if all(w in (r['title']+' '+r['text']).lower() for w in self.words.lower().split())]
        rows = [dict(id='offer:'+r['id'], title=r['title'], detail='From the lead', badge='new', text=r['text'], ref=r['id'], offer=True)
                for r in offers]
        kept = [dict(id='library:'+r['id'], title=r['title'], detail='From '+(r['origin'] or 'an unknown project'), badge='tip',
                     state='In use here' if 'shared-'+r['id'] in used else '', text=r['text'], ref=r['id'], offer=False) for r in library]
        self.items = {r['id']: r for r in (*rows, *kept)}
        if self.selected not in self.items:
            self.selected = next(iter(self.items), None)
        self.list.fill([('Suggested by the lead', rows, 'No suggestions right now.'),
                        ('Your library', kept, 'Nothing found.' if self.words else 'Empty. Lessons you save here can be used in any project.')],
                       self.selected)
        if self.items.get(self.selected) != self.row or not self.side.winfo_children():
            self.draw()

    def select(self, ident):
        if ident in self.items and ident != self.selected:
            self.selected, self.said = ident, ''
            self.list.mark(ident)
            self.draw()

    def draw(self):
        if self.row and self.row['offer']:
            self.drafts[self.row['id']] = (self.title.get(), self.text.get('1.0', 'end-1c'))
        self.row = r = self.items.get(self.selected)
        for child in self.side.winfo_children():
            child.destroy()
        self.note = self.line(self.said, EMPHASIS, side='bottom')
        if not r:
            self.line('A lesson is a short piece of advice, such as something that went wrong before. '
                      'When the lead suggests one, you can read and edit it here before you keep it.', GREY, 14)
            return
        from .panels import area
        bar = tk.Frame(self.side, bg=PANEL)
        bar.pack(side='bottom', fill='x', pady=(px(9), 0))
        if r['offer']:
            self.line('You can edit this before you save it.', GREY)
            title, body = self.drafts.get(r['id'], (r['title'], r['text']))
            self.title = tk.StringVar(self, title)
            ttk.Entry(self.side, textvariable=self.title, font=font(15, True)).pack(fill='x', pady=(px(8), 0))
            actions = [('Save and use here', lambda: self.save(True), True), ('Save to library', lambda: self.save(False), False),
                       ('Discard', self.discard, False)]
        else:
            self.line(r['title'], EMPHASIS, 19, True)
            self.line(r['detail']+('. This project already uses it.' if r['state'] else '. This project does not use it yet.'), GREY)
            body, actions = r['text'], [] if r['state'] or not self.live else [('Use in this project', self.use, True)]
            actions.append(('Remove from library', self.remove, False))
        for name, act, primary in actions:
            button(bar, name, act, primary).pack(side='left', padx=(0, px(6)))
        self.text = area(self.side, 6)
        self.text.configure(bg=BG, font=font(14))
        self.text.insert('1.0', body)
        self.text.configure(state='normal' if r['offer'] else 'disabled')
        self.text.pack(fill='both', expand=True, pady=(px(10), 0))

    def line(self, text, fg, size=13, bold=False, side='top'):
        w = tk.Label(self.side, text=text, bg=PANEL, fg=fg, font=font(size, bold), justify='left', anchor='w')
        w.pack(side=side, fill='x', pady=(px(3), 0))
        w.bind('<Configure>', lambda e: w.configure(wraplength=max(60, e.width-4)))
        return w

    def tell(self, text):
        self.said = text
        self.note.configure(text=text)

    def act(self, work, done):
        """Run one library action, then say what happened."""
        try:
            work()
        except (ValueError, OSError) as exc:
            self.tell('Not done. '+str(exc)[:200])
            return False
        self.said = done
        self.show()
        self.tell(done)
        return True

    def save(self, use):
        return self.act(lambda: lessons.save_proposal(self.store, self.row['ref'], text=self.text.get('1.0', 'end').strip(),
                                                      title=self.title.get(), path=self.path, also_import=use),
                        'Saved to your library'+(' and used in this project.' if use else '.'))

    def discard(self):
        return self.act(lambda: lessons.discard_proposal(self.store, self.row['ref']), 'Discarded. Nothing was saved.')

    def use(self):
        return self.act(lambda: lessons.import_(self.store, [self.row['ref']], path=self.path), 'This project now uses the lesson as advice.')

    def remove(self):
        if messagebox.askyesno('Remove lesson?', 'Delete "'+self.row['title'][:80]+'" from your library? This cannot be undone. '
                               'Projects that already use it keep their copy.', parent=self):
            return self.act(lambda: lessons.remove([self.row['ref']], path=self.path), 'Removed from your library.')
