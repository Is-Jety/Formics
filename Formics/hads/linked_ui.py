"""Linked projects: how each is doing, and whether the lead may steer it. Opened from Home and from the Lead page."""
import tkinter as tk
from tkinter import ttk

from . import linked
from .dpi import font, px
from .panels import button as plain
from .review_ui import button, scroll_page
from .store import Store
from .theme import ACCENT, BG, EMPHASIS, GREY, PANEL, RED, SUBTLE, TEXT, Window

INTRO = ('This project can use the finished work of other projects, such as a map generator or an engine. Each keeps its own plan, spending limit and settings. '
         'Your lead can always look into a linked project. It changes something there only when you allow it.')


def words(r):
    """(how far it is, what it does now, whether it needs the user) of one linked project."""
    if not r['ok']:
        return r['why'], '', False
    far = f"{r['done']} of {r['planned']} done" if r['planned'] else 'Nothing planned yet'
    now = f"{r['waiting']} for you" if r['waiting'] else 'Working now' if r['running'] else 'Paused' if r['done'] < r['planned'] else ''
    return f"{far}, ${r['spent']:.2f} of ${r['limit']:.2f}", now, bool(r['waiting'])


def needs(rows):
    """Rows for Home: linked projects where something waits for the user."""
    return [dict(id='linked:'+r['name'], key=r['name'], title=r['name']+' needs you', kind='linked', badge='link', link=r['name'],
                 detail='. '.join(r['waits'])+(f". And {r['waiting']-len(r['waits'])} more" if r['waiting'] > len(r['waits']) else '')) for r in rows or () if r['waiting']]


def open_project(app, name):
    """Go to a linked project. It is registered in the same place as this one."""
    app.open_project(dict(name=name, home=str(app.home)))


class LinkedProjects(Window):
    def __init__(self, app):
        super().__init__(app.root)
        self.app, self.home, self.shown, self.said = app, app.home, None, ''
        self.title('Linked projects')
        self.configure(bg=BG, padx=px(22), pady=px(12))
        self.geometry(f'{px(900)}x{px(640)}')
        self.line(self, INTRO, SUBTLE, 14).pack(fill='x')
        self.note = self.line(self, '', EMPHASIS)
        self.note.pack(side='bottom', fill='x', pady=(px(6), 0))
        self.adding = tk.Frame(self, bg=BG)
        self.adding.pack(side='bottom', fill='x', pady=(px(8), 0))
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0)
        bar = ttk.Scrollbar(self, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        self.canvas.pack(fill='both', expand=True, pady=(px(12), 0))
        scroll_page(self.canvas)
        self.body = tk.Frame(self.canvas, bg=BG)
        inside = self.canvas.create_window(0, 0, anchor='nw', window=self.body)
        self.canvas.bind('<Configure>', lambda e: self.canvas.itemconfigure(inside, width=e.width))
        self.body.bind('<Configure>', lambda _: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        try:
            self.store = Store(app.project, app.home)
        except (OSError, ValueError):
            self.store = None
        self.offer()
        self.show(self.read())
        self.timer = self.after(2500, self.tick)

    def line(self, parent, text, fg, size=13, bold=False):
        w = tk.Label(parent, text=text, bg=parent['bg'], fg=fg, font=font(size, bold), justify='left', anchor='w')
        w.bind('<Configure>', lambda e: w.configure(wraplength=max(60, e.width-4)))
        return w

    def read(self):
        return linked.glances(self.home, self.store.read()) if self.store else (self.app.data or {}).get('linked') or []

    def tick(self):
        """The Monitor reads the linked projects beside its own data, so this only draws them."""
        data = self.app.data or {}
        if self.app.project == (self.store.name if self.store else self.app.project) and 'linked' in data:
            self.show(data['linked'])
        self.timer = self.after(2500, self.tick)

    def destroy(self):
        self.after_cancel(self.timer)
        super().destroy()

    def show(self, rows):
        if rows == self.shown:
            return
        self.shown = rows
        for child in self.body.winfo_children():
            child.destroy()
        if not rows:
            self.line(self.body, 'No linked projects yet.', GREY, 15).pack(fill='x', pady=px(8))
        for r in rows:
            self.card(r)

    def card(self, r):
        box = tk.Frame(self.body, bg=PANEL, padx=px(16), pady=px(12))
        box.pack(fill='x', pady=(0, px(9)), padx=(0, px(6)))
        box.help_card = 'Linked project'
        head = tk.Frame(box, bg=PANEL)
        head.pack(fill='x')
        far, now, urgent = words(r)
        tk.Label(head, text=r['name'], bg=PANEL, fg=EMPHASIS, font=font(17, True), anchor='w').pack(side='left')
        tk.Label(head, text=now, bg=PANEL, fg=ACCENT if urgent else SUBTLE, font=font(13, True)).pack(side='right')
        self.line(box, far+(', now at '+r['step'] if r.get('step') else ''), TEXT if r['ok'] else RED, 14).pack(fill='x', pady=(px(4), 0))
        if r['ok']:
            self.line(box, r['goal'][:200], GREY).pack(fill='x')
        for text in r['waits']:
            self.line(box, 'Waits for you: '+text, ACCENT).pack(fill='x')
        self.line(box, r['folder'], GREY, 12).pack(fill='x')
        bar = tk.Frame(box, bg=PANEL)
        bar.pack(fill='x', pady=(px(9), 0))
        if r['ok']:
            button(bar, 'Open this project', lambda: open_project(self.app, r['name']), True).pack(side='left', padx=(0, px(8)))
        if self.store:
            button(bar, 'Unlink', lambda: self.act(lambda: linked.unlink(self.store, r['name']), f"{r['name']} is no longer linked. Nothing in it changed.")).pack(side='left')
            on = tk.BooleanVar(self, r['steer'])
            tick = tk.Checkbutton(bar, text='The lead may steer it', variable=on, bg=PANEL, fg=TEXT, selectcolor=BG, activebackground=PANEL, activeforeground=EMPHASIS,
                                  font=font(14), cursor='hand2', bd=0, highlightthickness=0, command=lambda: self.act(
                                      lambda: linked.set_steer(self.store, r['name'], on.get()),
                                      f"The lead may {'now work in' if on.get() else 'only look at'} {r['name']}."))
            tick.on = on                                    # the variable lives as long as its box
            tick.pack(side='right')

    # ---- adding one
    def offer(self, open_=False):
        """The button, or the list of projects to choose from."""
        for child in self.adding.winfo_children():
            child.destroy()
        if not self.store:
            return
        if not open_:
            plain(self.adding, 'Link a project', lambda: self.offer(True)).pack(anchor='w')
            return
        rows = linked.candidates(self.home, self.store.read())
        if not rows:
            self.say('There is no other project to link. Create one with Projects at the top.')
            return self.offer()
        names = {f'{name}   ·   {folder}': name for name, folder in rows}
        self.box = ttk.Combobox(self.adding, state='readonly', values=list(names), font=font(14))
        self.box.current(0)
        self.box.pack(side='left', fill='x', expand=True, padx=(0, px(8)))
        def add():
            name = names[self.box.get()]
            if self.act(lambda: linked.link(self.store, name), f'{name} is linked. The lead can look at it now, and use its finished files.'):
                self.offer()
        plain(self.adding, 'Link it', add, True).pack(side='left', padx=(0, px(6)))
        plain(self.adding, 'Cancel', self.offer).pack(side='left')

    def say(self, text):
        self.note.configure(text=text)

    def act(self, work, done):
        try:
            work()
        except (ValueError, OSError) as exc:
            self.say('Not done. '+str(exc)[:200])
            self.shown = None                               # a tick that was refused goes back
            self.show(self.read())
            return False
        self.say(done)
        self.show(self.read())
        self.app.fetch()
        return True
