"""Trusted local prompts. No JSON-RPC field or CLI switch can press either button."""
import tkinter as tk
from tkinter import ttk
from . import theme


def review(title, explanation, content, action, seconds=75, cancel='Decline'):
    win=tk.Tk()
    theme.install(win)
    win.title('Formics  /  '+title)
    win.configure(bg=theme.BG)
    win.geometry('760x570')
    win.minsize(630,490)
    win.attributes('-topmost',True)
    accepted=False
    def finish(yes=False):
        nonlocal accepted
        accepted=yes
        win.destroy()
    win.protocol('WM_DELETE_WINDOW',finish)
    win.bind('<Escape>',lambda _:finish())
    win.after(seconds*1000,finish)
    tk.Label(win,text=title,fg=theme.EMPHASIS,bg=theme.BG,font=('Segoe UI',17,'bold')).pack(anchor='w',padx=24,pady=(16,6))
    tk.Label(win,text=explanation,fg=theme.TEXT,bg=theme.BG,justify='left',wraplength=585,
             font=('Segoe UI',10)).pack(anchor='w',padx=24,pady=(0,12))
    bar=tk.Frame(win,bg=theme.BG)
    bar.pack(side='bottom',fill='x',padx=22,pady=16)
    no=ttk.Button(bar,text=cancel,command=finish)
    no.pack(side='left')
    no.focus_set()
    tk.Button(bar,text=action,command=lambda:finish(True),bg=theme.EMPHASIS,fg=theme.BG,relief='flat',
              padx=16,pady=7,font=('Segoe UI',10,'bold')).pack(side='right')
    pane=ttk.Frame(win)
    pane.pack(fill='both',expand=True,padx=22)
    scroll=ttk.Scrollbar(pane,orient='vertical')
    scroll.pack(side='right',fill='y')
    box=tk.Text(pane,wrap='word',font=('Consolas',10),padx=10,pady=10,bg=theme.PANEL,fg=theme.TEXT,insertbackground=theme.TEXT,
                yscrollcommand=scroll.set)
    scroll.config(command=box.yview)
    box.insert('1.0',content)
    box.configure(state='disabled')
    box.pack(fill='both',expand=True)
    win.mainloop()
    return accepted


def go_key(model='deepseek-v4.1-flash'):
    """Called only after the local paid review. Fall back to masked entry."""
    from . import go_vault
    from .free_provider import valid_key
    try:
        saved=go_vault.load()
    except (OSError,ValueError):
        saved=None
    if saved:
        return saved
    win=tk.Tk()
    theme.install(win)
    win.title('Formics  /  OpenCode Go Plus')
    win.attributes('-topmost',True)
    win.resizable(False,False)
    frame=ttk.Frame(win,padding=22)
    frame.pack()
    ttk.Label(frame,text='OpenCode Go Plus API key',font=('Segoe UI',15,'bold')).pack(anchor='w')
    ttk.Label(frame,text=f'For one opencode-go/{model} invocation.\n'
              'Formics passes the key to OpenCode for this run only. Do not paste it into Claude.').pack(anchor='w',pady=10)
    field=ttk.Entry(frame,show='*',width=68,exportselection=False)
    field.pack(fill='x')
    field.focus_set()
    note=ttk.Label(frame,text='Cancel or close to leave the attempt unused.')
    note.pack(anchor='w',pady=10)
    value=None
    def finish(send=False):
        nonlocal value
        if send:
            if not valid_key(field.get()):
                note.config(text='Check the key length and remove spaces or line breaks.')
                return
            value=field.get()
        field.delete(0,'end')
        win.destroy()
    win.protocol('WM_DELETE_WINDOW',finish)
    win.bind('<Escape>',lambda _:finish())
    ttk.Button(frame,text='Cancel',command=finish).pack(side='left')
    ttk.Button(frame,text='Use once and send',command=lambda:finish(True)).pack(side='right')
    win.after(75000,finish)
    win.mainloop()
    return value
