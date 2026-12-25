"""Hover help and the Guide page. All wording lives in guide.py."""
import tkinter as tk
from tkinter import ttk

from . import guide, icons, theme
from .dpi import font, px
from .theme import ACCENT, BG, EMPHASIS, GREY, LINE, PANEL, SUBTLE, TEXT

CONTROLS = ('Button', 'TButton', 'Checkbutton', 'TCheckbutton', 'Radiobutton', 'TRadiobutton', 'Label', 'TLabel')
KINDS = (('article', 'How it works'), ('button', 'Buttons and links'), ('setting', 'Settings'),
         ('table', 'Tables'), ('number', 'Numbers on Home'), ('word', 'Words'))


class Explain:
    """Tooltips for the whole Monitor window.

    Off: a short hint after resting on a control. On (the i button): a fuller explanation of
    anything under the pointer, down to the page it is on."""
    def __init__(self, app, bar):
        self.app, self.root = app, app.root
        self.on = False
        self.tip = self.timer = self.shown = None
        self.symbols = {on: icons.info(bar, px(20), EMPHASIS if on else BG, BG if on else TEXT, EMPHASIS if on else LINE) for on in (False, True)}
        self.button = tk.Button(bar, text='Explain', image=self.symbols[False], compound='left', bg=LINE, fg=TEXT, bd=0, relief='flat', font=font(13),
                                activebackground=LINE, activeforeground=EMPHASIS, padx=px(11), pady=px(6),
                                cursor='hand2', command=self.toggle)
        self.caption('Explain')
        self.button.pack(side='right', padx=(px(12), px(28)))
        self.root.bind_all('<Motion>', self.moved, add='+')
        for event in ('<ButtonPress>', '<MouseWheel>', '<KeyPress>'):
            self.root.bind_all(event, lambda _: self.hide(), add='+')
        self.root.bind('<Leave>', lambda e: self.hide() if e.widget is self.root else None, add='+')
        self.root.bind_all('<F1>', self.read_more)

    def toggle(self):
        self.on = not self.on
        self.button.configure(bg=EMPHASIS if self.on else LINE, fg=BG if self.on else TEXT, image=self.symbols[self.on],
                              activebackground=EMPHASIS if self.on else LINE, activeforeground=BG if self.on else EMPHASIS)
        self.caption('Explaining' if self.on else 'Explain')
        self.hide()

    def caption(self, text):
        self.button.configure(text=' '+text)             # air between the symbol and the word

    def target(self, widget, x, y):
        """(title, entry, is a control) for what is at this screen position, or None."""
        if widget is self.button:
            return 'Explain', guide.ITEMS['explain'], True
        if widget is self.app.nav:
            at = (x-widget.winfo_rootx(), y-widget.winfo_rooty())
            for i in widget.find_overlapping(*at, *at)[::-1]:
                text = widget.itemcget(i, 'text') if widget.type(i) == 'text' else ''
                page = next((p for p in guide.PAGE_HELP if self.app.tab_name(p) == text), None)
                if page:
                    return text, guide.PAGE_HELP[page], True
                if guide.item(text):
                    return text.strip('‹ '), guide.item(text), True
        for name, (row, button, count) in self.app.side_rows.items():
            if widget in (row, button, count):
                page = next(p[0] for e in self.app.SIDEBAR if e for n, p in [e] if n == name)
                return name, guide.PAGE_HELP[page], True
        if widget is self.app.c:
            return self.drawn(widget, x, y) or self.page()
        w = widget
        while isinstance(w, tk.Misc):
            if hasattr(w, 'help_at'):
                return w.help_at(x-w.winfo_rootx(), y-w.winfo_rooty()) or self.page()
            if getattr(w, 'help_card', None) in guide.CARDS:
                return w.help_card, guide.CARDS[w.help_card], False
            if hasattr(w, 'help_row'):
                return 'Item in a list', guide.ROW, True
            named = getattr(w, 'help_setting', None)
            if named:
                return self.setting(named)
            if w.winfo_class() in CONTROLS:
                caption = str(w.cget('text'))
                found = guide.item(caption)
                if found:
                    return caption.strip(' …›▸▾'), found, w.winfo_class() not in ('Label', 'TLabel')
            w = w.master
        return self.page()

    def page(self):
        page = self.app.page
        return self.app.tab_name(page), guide.PAGE_HELP[page], False

    def setting(self, name):
        title = next(t for k, i, t, _ in guide.index() if (k, i) == ('setting', name))
        return title, (*guide.SETTINGS[name], 'settings'), True

    def drawn(self, canvas, x, y):
        """Text, table or number card drawn on a canvas page."""
        cx, cy = x-canvas.winfo_rootx(), y-canvas.winfo_rooty()
        hits = canvas.find_overlapping(cx, cy, cx, cy)[::-1]
        for i in hits:
            if canvas.type(i) == 'text' and guide.item(canvas.itemcget(i, 'text')):
                text = canvas.itemcget(i, 'text')
                return text.strip(' …›'), guide.item(text), True
        for i in hits:
            for tag in canvas.gettags(i):
                kind, _, name = tag.partition(':')
                if kind == 'table' and name in guide.TABLES:
                    return name, guide.TABLES[name], False
                if kind == 'card' and name in guide.CARDS:
                    return name.capitalize(), guide.CARDS[name], False
        return None

    def moved(self, event):
        if not isinstance(event.widget, tk.Misc) or event.widget is self.tip:
            return
        try:
            if event.widget.winfo_toplevel() is not self.root:
                return
            found = self.target(event.widget, event.x_root, event.y_root)
        except (tk.TclError, StopIteration):
            return
        if not found or not (self.on or found[2]):
            return self.hide()
        if found == self.shown:
            return
        self.hide()
        self.shown = found
        self.timer = self.root.after(180 if self.on else 700, lambda: self.show(found, event.x_root, event.y_root))

    def show(self, found, x, y):
        self.timer = None
        title, (what, more, article) = found[0], found[1]
        self.tip = tip = tk.Toplevel(self.root, bg='#5a5a5a', padx=1, pady=1)
        tip.wm_overrideredirect(True)
        tip.attributes('-topmost', True)
        box = tk.Frame(tip, bg='#111111', padx=px(13), pady=px(10))
        box.pack()
        def line(text, fg, bold=False, gap=0):
            tk.Label(box, text=text, bg='#111111', fg=fg, font=font(13, bold), wraplength=px(340),
                     justify='left', anchor='w').pack(fill='x', pady=(px(gap), 0))
        line(title, EMPHASIS, True)
        line(what, SUBTLE, gap=2)
        if self.on:
            if more:
                line(more, SUBTLE, gap=7)
            if article:
                line('F1: read more in the Guide', GREY, gap=8)
        tip.update_idletasks()
        w, h = tip.winfo_reqwidth(), tip.winfo_reqheight()
        left, top, right, bottom = theme.work_area(self.root) or (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        x = min(x+px(14), right-w-4)
        y = y+px(20) if y+px(20)+h < bottom else y-h-px(12)
        tip.geometry(f'+{max(left, x)}+{max(top, y)}')

    def hide(self):
        if self.timer:
            self.root.after_cancel(self.timer)
        if self.tip:
            self.tip.destroy()
        self.tip = self.timer = self.shown = None

    def read_more(self, _=None):
        x, y = self.root.winfo_pointerxy()
        found = self.shown
        if not found:
            widget = self.root.winfo_containing(x, y)
            found = self.target(widget, x, y) if widget and widget.winfo_toplevel() is self.root else None
        self.app.open_guide(found[1][2] if found and found[1][2] else 'start')


class GuideView(tk.Frame):
    """The built-in wiki: a searchable index on the left, one entry on the right."""
    def __init__(self, parent, app):
        super().__init__(parent, bg=BG)
        self.app = app
        left = tk.Frame(self, bg=BG, width=px(300))
        left.pack(side='left', fill='y')
        left.pack_propagate(False)
        tk.Label(left, text='Search the guide', bg=BG, fg=GREY, anchor='w', font=font(13)).pack(fill='x')
        self.query = tk.StringVar(self)
        self.entry = ttk.Entry(left, textvariable=self.query, font=font(14))
        self.entry.pack(fill='x', pady=(px(3), px(9)))
        self.query.trace_add('write', lambda *_: self.fill())
        box = tk.Frame(left, bg=BG)
        box.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(box, show='tree', selectmode='browse')
        bar = ttk.Scrollbar(box, command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        self.tree.pack(side='left', fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', self.chosen)
        right = tk.Frame(self, bg=BG)
        right.pack(side='left', fill='both', expand=True, padx=(px(26), 0))
        from .panels import button
        button(right, 'Show me around', lambda: Tour(app), True).pack(anchor='e')
        self.body = tk.Text(right, wrap='word', bg=BG, fg=TEXT, relief='flat', font=font(15), padx=px(4), cursor='arrow',
                            spacing1=px(2), spacing3=px(5), highlightthickness=0)
        self.body.pack(fill='both', expand=True)
        self.body.tag_configure('title', font=font(23, True), spacing3=px(12))
        self.body.tag_configure('head', font=font(14, True), spacing1=px(14))
        self.body.tag_configure('item', lmargin1=px(16), lmargin2=px(31))
        self.body.tag_configure('strong', font=font(15, True))
        self.body.tag_configure('link', foreground=ACCENT, spacing1=px(16))
        self.body.tag_bind('link', '<Enter>', lambda _: self.body.configure(cursor='hand2'))
        self.body.tag_bind('link', '<Leave>', lambda _: self.body.configure(cursor='arrow'))
        self.fill()
        self.open(*app.guide_at)

    def fill(self):
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        found = guide.search(self.query.get())
        if self.query.get().strip():
            for title, kind, ident in found[:60]:
                self.rows[self.tree.insert('', 'end', text=' '+title)] = (kind, ident)
            if not found:
                self.tree.insert('', 'end', text=' Nothing found. Try another word.')
            return
        for kind, heading in KINDS:
            parent = self.tree.insert('', 'end', text=' '+heading, open=kind == 'article')
            rows = [(t, i) for k, i, t, _ in guide.index() if k == kind]
            for title, ident in rows if kind == 'article' else sorted(rows):
                self.rows[self.tree.insert(parent, 'end', text=title)] = (kind, ident)

    def chosen(self, _=None):
        row = self.rows.get((self.tree.selection() or ('',))[0])
        if row:
            self.open(*row)

    def open(self, kind, ident):
        title, text, article = guide.entry(kind, ident)
        self.app.guide_at = (kind, ident)
        body = self.body
        body.configure(state='normal')
        body.delete('1.0', 'end')
        body.insert('end', title+'\n', 'title')
        for line in text.split('\n'):
            word, colon, rest = line.removeprefix('- ').partition(':')
            tag = 'item' if line.startswith('- ') else ''
            if line and line == line.upper() and any(c.isalpha() for c in line):
                body.insert('end', line.capitalize()+'\n', 'head')
                continue
            if tag:
                body.insert('end', '•  ', tag)
            if colon and tag and len(word) < 34:
                body.insert('end', (word.capitalize() if word.isupper() else word)+colon, (tag, 'strong'))
                body.insert('end', rest+'\n', tag)
            else:
                body.insert('end', line.removeprefix('- ')+'\n', tag)
        if article:
            name = next(a[1] for a in guide.ARTICLES if a[0] == article)
            body.insert('end', 'Read more: '+name+'  ›\n', 'link')
            body.tag_bind('link', '<Button-1>', lambda _: self.open('article', article))
        body.configure(state='disabled')


class Tour:
    """A few steps through the sidebar, one short sentence each."""
    STEPS = ('Home', 'Design', 'Assets', 'Map', 'Tasks', 'Reviews', 'Tools', 'Lead', 'Settings')

    def __init__(self, app):
        self.app, self.n = app, -1
        old = getattr(app, 'tour', None)
        if old:
            old.close()
        app.tour = self
        self.box = tk.Frame(app.root, bg=EMPHASIS, padx=px(16), pady=px(13))
        self.title = tk.Label(self.box, bg=EMPHASIS, fg=BG, font=font(16, True), anchor='w')
        self.title.pack(fill='x')
        self.text = tk.Label(self.box, bg=EMPHASIS, fg='#333333', font=font(14), wraplength=px(330), justify='left', anchor='w')
        self.text.pack(fill='x', pady=(px(4), px(11)))
        row = tk.Frame(self.box, bg=EMPHASIS)
        row.pack(fill='x')
        flat = dict(bd=0, relief='flat', font=font(13, True), padx=px(13), pady=px(6), cursor='hand2')
        self.forward = tk.Button(row, text='Next', bg=BG, fg=TEXT, command=self.step, **flat)
        self.forward.pack(side='left')
        tk.Button(row, text='Close', bg=EMPHASIS, fg=BG, command=self.close, **flat).pack(side='left', padx=px(6))
        self.box.place(relx=1, rely=1, x=-px(28), y=-px(58), anchor='se')
        self.step()

    def step(self):
        self.n += 1
        if self.n >= len(self.STEPS):
            return self.close()
        page = self.STEPS[self.n]
        self.app.goto(page)
        if self.app.page != page:
            return self.close()
        what, more, _ = guide.PAGE_HELP[page]
        name = self.app.GROUP[page]
        self.title.configure(text=f'{name}   ·   {self.n+1} of {len(self.STEPS)}')
        self.text.configure(text=what+' '+more)
        self.forward.configure(text='Next' if self.n+1 < len(self.STEPS) else 'Close')
        self.box.lift()

    def close(self):
        self.app.tour = None
        self.box.destroy()
