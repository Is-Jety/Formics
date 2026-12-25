"""Local window for per-project autonomous limits. Changes apply before the next worker request.
Sends nothing and starts nothing."""
import sys
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox

sys.path.insert(0,str(Path(__file__).resolve().parent))
from hads import auto
from hads.claude_project import STATE
from hads.store import Store


def projects(home=STATE):
    names=[]
    for folder in sorted(Path(home).iterdir()):
        if not (folder/'ledger.sqlite').is_file() or folder.name.startswith('_'):
            continue
        try:
            if Store(folder.name,home).read().get('build',{}).get('auto') is not None:
                names.append(folder.name)
        except Exception:
            continue
    return names


def main():
    root=tk.Tk()
    from hads import theme
    theme.install(root)
    root.title('Formics  /  Project settings')
    root.resizable(False,False)
    frame=ttk.Frame(root,padding=22)
    frame.pack()
    ttk.Label(frame,text='Autonomous project limits',font=('Segoe UI',16,'bold')).grid(row=0,column=0,columnspan=2,sticky='w')
    ttk.Label(frame,text='Each project keeps its own limits. Formics re-reads them before every request,\n'
              'so a lower limit applies immediately. Running requests finish.').grid(row=1,column=0,columnspan=2,sticky='w',pady=(6,14))
    names=projects()
    choice=tk.StringVar(value=names[0] if names else '')
    ttk.Label(frame,text='Project').grid(row=2,column=0,sticky='w')
    box=ttk.Combobox(frame,textvariable=choice,values=names,state='readonly',width=30)
    box.grid(row=2,column=1,sticky='w',pady=4)
    fields={}
    row=3
    for key,default in auto.DEFAULT_LIMITS.items():
        ttk.Label(frame,text=auto.LABELS[key]).grid(row=row,column=0,sticky='w',pady=3)
        if isinstance(default,bool):
            var=tk.BooleanVar()
            ttk.Checkbutton(frame,variable=var).grid(row=row,column=1,sticky='w')
        else:
            var=tk.StringVar()
            lo,hi=auto.RANGES[key]
            ttk.Entry(frame,textvariable=var,width=10).grid(row=row,column=1,sticky='w')
            ttk.Label(frame,text=f'{lo} - {hi}',foreground='#777').grid(row=row,column=2,sticky='w',padx=6)
        fields[key]=var
        row+=1
    note=ttk.Label(frame,text='')
    note.grid(row=row,column=0,columnspan=3,sticky='w',pady=10)

    def load(_=None):
        if not choice.get():
            note.config(text='No autonomous projects yet. Create one with New Claude Project.cmd.')
            return
        s=Store(choice.get(),STATE).read()
        for k,v in auto.limits(s).items():
            fields[k].set(v if isinstance(v,bool) else str(v))
        run=s['build']['auto']['run']
        note.config(text=f"Run: {run['state']}  ·  spent ${auto.spent(s):.4f}  ·  {len(s['tasks'])} agents  ·  {len(s['usage'])} requests")

    def save():
        if not choice.get():
            return
        values={}
        try:
            for k,default in auto.DEFAULT_LIMITS.items():
                raw=fields[k].get()
                values[k]=bool(raw) if isinstance(default,bool) else (float(raw) if isinstance(default,float) else int(raw))
            auto.set_limits(Store(choice.get(),STATE),values)
        except ValueError as exc:
            messagebox.showerror('Not saved',str(exc))
            return
        load()
        note.config(text='Saved. '+note.cget('text'))

    box.bind('<<ComboboxSelected>>',load)
    ttk.Button(frame,text='Reload',command=load).grid(row=row+1,column=0,sticky='w')
    ttk.Button(frame,text='Save limits',command=save).grid(row=row+1,column=1,sticky='e')
    load()
    root.mainloop()


if __name__=='__main__':
    main()
