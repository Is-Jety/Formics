"""Search the local controller history without adding a second log or exposing worker prompts."""
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText
from .diagnostics import history
from .theme import BG, PANEL, WHITE, GREY
from .dpi import font
from .theme import Window


def open_history(parent, home, project, initial=''):
    win = Window(parent)
    win.title('Formics · Controller history · '+project)
    win.configure(bg=BG)
    win.geometry('940x560')
    bar = tk.Frame(win, bg=BG)
    bar.pack(fill='x', padx=14, pady=12)
    query = ttk.Entry(bar)
    query.insert(0, initial)
    query.pack(side='left', expand=True, fill='x')
    status = tk.Label(win, bg=BG, fg=GREY, anchor='w')
    status.pack(fill='x', padx=14)
    output = ScrolledText(win, bg=PANEL, fg=WHITE, font=font(14), padx=12, pady=10,
                          wrap='word', relief='flat', state='disabled')
    output.pack(fill='both', expand=True, padx=14, pady=12)
    cursor = None
    pending = None
    term = ''
    matches = 0

    def scan():
        nonlocal cursor, pending, matches
        pending = None
        try:
            rows, cursor = history(home, project, term, cursor, 160)
        except Exception:
            status.config(text='History unavailable. Check project access and ledger integrity.')
            return
        output.config(state='normal')
        for seq, stamp, actor, text in rows:
            output.insert('end', f'#{seq}   {stamp}   {actor}\n{text}\n\n')
        output.config(state='disabled')
        matches += len(rows)
        if cursor and matches < 80:
            status.config(text=f'Searching older events before #{cursor}…')
            pending = win.after(20, scan)
        else:
            older.config(state='normal' if cursor else 'disabled')
            status.config(text=f'{matches} matching events on this page · local time · '+
                          ('More history available' if cursor else 'Beginning of project'))

    def show(reset=True):
        nonlocal term, cursor, matches, pending
        if pending is not None:
            win.after_cancel(pending)
            pending = None
        if reset:
            cursor = None
            term = query.get().strip()
        matches = 0
        older.config(state='disabled')
        output.config(state='normal')
        output.delete('1.0', 'end')
        output.config(state='disabled')
        scan()

    ttk.Button(bar, text='Search / refresh', command=show).pack(side='left', padx=8)
    older = ttk.Button(bar, text='Older matches', command=lambda: show(False))
    older.pack(side='left')
    query.bind('<Return>', lambda event: show())
    query.focus_set()
    show()
    return win
