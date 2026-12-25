"""The details panel shared by Tools and Work: a scrolling top with tabs, and a note and buttons that stay put."""
import tkinter as tk
from tkinter import ttk

from .dpi import font, px
from .review_ui import button, fill_text, tabs
from .theme import ACCENT, BG, GREY, PANEL, SUBTLE, TEXT, scroll_page


class Sheet(tk.Frame):
    def __init__(self, parent, page):
        super().__init__(parent, bg=PANEL, padx=px(18), pady=px(14))
        self.page, self.panel, self.app = page, page.panel, page.panel.app
        self.key = self.item = self.note = self.view = None
        self.notes, self.buttons, self.top = {}, {}, self
        self.job, self.refit = None, lambda _=None: None

    def begin(self, key, item):
        """Clear for a new drawing, or return False when nothing changed. A typed note is kept per item."""
        if key == self.key and self.winfo_children():
            return False
        if self.note:
            self.notes[self.item] = self.note.get('1.0', 'end-1c')
        if item != self.item:
            self.view = None
        self.key, self.item = key, item
        for child in self.winfo_children():
            child.destroy()
        self.note, self.buttons, self.top = None, {}, self
        self.says = self.line('', ACCENT, side='bottom')
        return True

    def tell(self, text):
        self.says.configure(text=text)

    def line(self, text, fg=SUBTLE, size=13, bold=False, side='top', gap=2):
        w = tk.Label(self.top, text=text, bg=PANEL, fg=fg, font=font(size, bold), justify='left', anchor='w')
        w.pack(side=side, fill='x', pady=(px(gap), 0))
        w.bind('<Configure>', lambda e: self.wrap(w, e.width))
        return w

    def wrap(self, w, width):
        """Fit text to its width, then measure again: before this the text counts as one very tall column."""
        if int(str(w.cget('wraplength'))) != max(60, width-4):
            w.configure(wraplength=max(60, width-4))
            self.settle()

    def settle(self):
        if self.job is None:
            self.job = self.after(20, self.settled)

    def settled(self):
        self.job = None
        self.refit()

    def controls(self, actions, title=None, send=None):
        """Buttons at the bottom: [(caption, action, primary)]. title adds a note box, send its own button."""
        from .panels import area
        bar = tk.Frame(self, bg=PANEL)
        bar.pack(side='bottom', fill='x', pady=(px(9), 0))
        for name, act, primary in actions:
            self.buttons[name] = button(bar, name, act, primary)
            self.buttons[name].pack(side='left', padx=(0, px(6)))
        if title:
            self.note = area(self, 2)
            self.note.configure(bg=BG)
            self.note.insert('1.0', self.notes.get(self.item, ''))
            self.note.pack(side='bottom', fill='x')
            head = tk.Frame(self, bg=PANEL)
            head.pack(side='bottom', fill='x', pady=(px(8), px(4)))
            if send:
                self.buttons['Send note'] = tk.Button(head, text='Send note', bg='#3b3b3b', fg=TEXT, font=font(13), padx=px(9), pady=px(2),
                                                      cursor='hand2', command=send)
                self.buttons['Send note'].pack(side='right')
            tk.Label(head, text=title, bg=PANEL, fg=GREY, font=font(13), anchor='w').pack(side='left')

    def scrolled(self):
        """Everything above the buttons scrolls, so a small window never hides what a decision is about."""
        canvas = tk.Canvas(self, bg=PANEL, highlightthickness=0, height=1)
        bar = ttk.Scrollbar(self, command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side='left', fill='both', expand=True)
        self.top = tk.Frame(canvas, bg=PANEL)
        inside = canvas.create_window(0, 0, anchor='nw', window=self.top)
        scroll_page(canvas)

        def fit(_=None):
            if not canvas.winfo_exists():
                return
            need, room = self.top.winfo_reqheight(), canvas.winfo_height()
            canvas.itemconfigure(inside, width=canvas.winfo_width(), height=max(need, room))
            canvas.configure(scrollregion=(0, 0, canvas.winfo_width(), max(need, room)))
            if need > room and not bar.winfo_manager():
                bar.pack(side='right', fill='y', before=canvas)
            elif need <= room and bar.winfo_manager():
                bar.pack_forget()
        canvas.bind('<Configure>', fit)
        self.refit = fit

    def sections(self, views):
        """Tabs inside the panel. views: {name: function that draws into self.stage}."""
        self.views, self.tabs = views, tk.Frame(self.top, bg=PANEL)
        self.tabs.pack(fill='x', pady=(px(10), 0))
        self.stage = tk.Frame(self.top, bg=PANEL)
        self.stage.pack(fill='both', expand=True, pady=(px(8), 0))
        self.look_at(self.view if self.view in views else next(iter(views)))
        self.top.bind('<Configure>', self.refit)

    def look_at(self, name):
        self.view = name
        if len(self.views) > 1:
            tabs(self.tabs, tuple(self.views), name, self.look_at, PANEL, 13)
        for child in self.stage.winfo_children():
            child.destroy()
        self.views[name]()
        self.settle()

    def facts(self, rows):
        """Name and value pairs. Empty values are left out; a function as third entry makes the value a link."""
        grid = tk.Frame(self.stage, bg=PANEL)
        grid.pack(fill='x')
        grid.columnconfigure(1, weight=1)
        for n, (name, value, *go) in enumerate(r for r in rows if r[1]):
            tk.Label(grid, text=name, bg=PANEL, fg=GREY, font=font(13), anchor='nw').grid(row=n, column=0, sticky='nw', padx=(0, px(16)), pady=px(1))
            w = tk.Label(grid, text=value+('  ›' if go else ''), bg=PANEL, fg=TEXT if go else SUBTLE, font=font(13, bool(go)), anchor='w', justify='left')
            w.grid(row=n, column=1, sticky='ew', pady=px(1))
            w.bind('<Configure>', lambda e, w=w: self.wrap(w, e.width))
            if go:
                w.configure(cursor='hand2')
                w.bind('<Button-1>', lambda _, act=go[0]: self.after_idle(act))

    def body(self, text, kind=''):
        """A read-only text box that fills the rest of the panel."""
        from .panels import area
        self.text = area(self.stage, 8)
        self.text.configure(bg=BG)
        self.text.pack(fill='both', expand=True)
        fill_text(self.text, text, kind)
