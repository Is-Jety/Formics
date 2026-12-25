"""Steps on Home: the line that shows where the project is, a step to agree to or try, and the choice at the start."""
import tkinter as tk

from . import stages, tryout
from .dpi import font, px
from .review_ui import button
from .theme import ACCENT, BG, EMPHASIS, GREY, PANEL, SUBTLE, TEXT

DONE = '#8bbf8b'


class Line(tk.Frame):
    """Idea › Rough version › Look › Put together › Finishing touches, with the open ones lit."""
    def __init__(self, parent, head, change):
        super().__init__(parent, bg=BG)
        self.shown = None
        self.level = tk.Label(head, bg=BG, fg=GREY, font=font(13))        # beside the title: how involved the user is
        self.level.pack(side='right', padx=(px(12), 0))
        self.level.help_card = 'How involved'
        self.level.bind('<Button-1>', lambda _: self.level['text'] and self.after_idle(change))

    def show(self, s):
        rows, level = stages.rows(s), stages.level(s)
        if (rows, level) == self.shown:
            return
        self.shown = rows, level
        for child in self.winfo_children():
            child.destroy()
        self.level.configure(text=stages.LEVELS[level][0]+'  ›' if level else '', cursor='hand2' if level else '')
        if not rows:
            tk.Frame(self, bg=BG, height=1).pack()                     # an empty frame would keep its old height
        for n, (step, name, state) in enumerate(rows):
            if n:
                tk.Label(self, text='›', bg=BG, fg='#6c6c6c', font=font(13)).pack(side='left', padx=px(7))
            text, fg = {'done': ('✓ '+name, DONE), 'you': (name+' · for you', ACCENT), 'now': (name, EMPHASIS), 'later': (name, '#7d7d7d')}[state]
            w = tk.Label(self, text=text, bg=BG, fg=fg, font=font(13, state in ('now', 'you')))
            w.pack(side='left')
            w.help_card = 'Steps'


def _words(parent, text, fg=SUBTLE, size=14, bold=False, gap=0, bg=PANEL):
    w = tk.Label(parent, text=text, bg=bg, fg=fg, font=font(size, bold), justify='left', anchor='w', wraplength=px(300))
    w.pack(fill='x', pady=(px(gap), 0))
    w.bind('<Configure>', lambda e: w.configure(wraplength=max(60, e.width-4)))
    return w


def step(home, box, row):
    """What the lead says about a step, a button to try it, and the answer."""
    from .panels import area
    key, ask = row['step'], row['ask']
    name, _, _, question = stages.STEPS[key]
    seen, notes = stages.ticket(ask), home.__dict__.setdefault('step_notes', {})
    _words(box, name, EMPHASIS, 18, True)
    foot = tk.Frame(box, bg=PANEL)
    foot.pack(side='bottom', fill='x')
    says = _words(foot, '', ACCENT, 13)
    bar = tk.Frame(foot, bg=PANEL)
    note = area(foot, 2)
    note.configure(bg=BG, font=font(14))
    note.insert('1.0', notes.get(seen, ''))
    note.bind('<KeyRelease>', lambda _: notes.__setitem__(seen, note.get('1.0', 'end-1c')))
    _words(foot, 'Tell the lead · needed when it is not right yet', GREY, 13)
    note.pack(fill='x', pady=(px(4), px(9)))
    bar.pack(fill='x')

    def answer(go_on):
        try:
            stages.decide(home.panel.store, key, seen, go_on, note.get('1.0', 'end'))
        except Exception as exc:
            says.configure(text='Not saved. '+str(exc)[:200])
            note.focus_set()
            return
        notes.pop(seen, None)
        home.panel.said = ('Your lead can go on.' if go_on else 'Your note went to the lead.')+' Tell your lead to continue.'
        home.app.fetch()
    if not home.panel.readonly:
        button(bar, 'Yes, go on', lambda: answer(True), True).pack(side='left')
        button(bar, 'Not yet', lambda: answer(False)).pack(side='left', padx=px(6))
    else:
        for w in (note, bar):
            w.pack_forget()
        says.configure(text='The project folder is missing, so nothing can be decided here.')
    _words(box, question, TEXT, 15, True, gap=6)
    if stages.playable(key) and tryout.page(home.app.data['state']) and not home.panel.readonly:
        button(box, 'Try it', home.try_it, True).pack(anchor='w', pady=(px(10), 0))
    elif stages.playable(key) and not home.panel.readonly:
        _words(box, 'Your lead tells you how to start it.', GREY, 13, gap=6)
    text = area(box, 5)
    text.configure(bg=PANEL, font=font(14), padx=0)
    text.insert('1.0', ask['text'])
    text.configure(state='disabled')
    text.pack(fill='both', expand=True, pady=(px(10), px(8)))


def choice(home, box):
    """How involved do you want to be? Three buttons, each with what it means."""
    _words(box, 'How involved do you want to be?', EMPHASIS, 18, True)
    _words(box, 'You can change it at any time, here on Home.', GREY, 13, gap=3)
    says = _words(box, '', ACCENT, 13)
    says.pack_forget()

    def pick(name):
        try:
            stages.choose(home.panel.store, name)
        except Exception as exc:
            says.configure(text='Not saved. '+str(exc)[:200])
            says.pack(fill='x', pady=(px(6), 0))
            return
        home.app.fetch()
        home.app.goto('Lead')                                          # the next thing to do in a new project
    for name, (title, meaning, _) in stages.LEVELS.items():
        card = tk.Frame(box, bg=BG, padx=px(11), pady=px(6))
        card.pack(fill='x', pady=(px(5), 0))
        button(card, title, lambda n=name: pick(n), name == 'design').pack(anchor='w')
        _words(card, meaning, SUBTLE, 12, gap=3, bg=BG)
    _words(box, 'Your spending limit stays the same. The lead may take pictures of its work, in a locked window on this PC.', GREY, 12, gap=8)
