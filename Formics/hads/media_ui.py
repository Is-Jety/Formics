"""Monitor > Design > Inventory > Outputs > Media requests. 3.16.0 · UNTESTED.

Lists worker media requests and standalone jobs with their evidence. Every action is explicit,
needs a note and is rejected if the record changed since the operator looked at it. Read-only when
the project checkout is unavailable."""
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from . import media_requests
from .panels import area, label, button, BG, GREEN, PANEL, TEXT, px
from .theme import Window

LABELS={'decline':'Decline for worker','withdraw':'Withdraw before dispatch','close':'Close as stale',
        'release':'Release path','reopen':'Reopen for the lead','stage':'Stage late result','retry':'Allow one retry',
        'approve':'Allow one call'}
WARN={'approve':'This allows one paid call with the manager\'s arguments at the estimated cost and data policy shown. '
                 'The returned file still waits for your review.',
      'release':'The earlier call may have run and charged. Releasing frees the path for another request.',
      'reopen':'The lead can propose a new call, which needs your consent again. An earlier uncertain call may '
               'already have charged.',
      'retry':'This queues one more call. If the earlier call ran, you may pay twice.',
      'stage':'The stored late file goes to Monitor > Reviews. Nothing is installed without your approval.'}
FILTERS=('Needs attention','All')


class MediaRequests(Window):
    def __init__(self, parent):
        super().__init__(parent)
        self.title('Media requests · reconciliation')
        self.store=parent.store
        self.bound=parent.bound
        self.configure(bg=BG,padx=px(8),pady=px(8))
        bar=tk.Frame(self,bg=BG)
        bar.pack(fill='x')
        self.mode=ttk.Combobox(bar,state='readonly',values=FILTERS,width=18)
        self.mode.current(0)
        self.mode.bind('<<ComboboxSelected>>',lambda e:self.fill())
        self.mode.pack(side='left')
        button(bar,'Refresh',self.reload).pack(side='left',padx=px(5))
        self.info=label(self,'',GREEN)
        self.info.pack(fill='x')
        self.list=tk.Listbox(self,height=10,bg=PANEL,fg=TEXT,font=('Consolas',11),exportselection=False)
        self.list.pack(fill='x')
        self.list.bind('<<ListboxSelect>>',self.show)
        self.actions=tk.Frame(self,bg=BG)
        self.actions.pack(fill='x',pady=px(4))
        self.body=area(self,18)
        self.body.pack(fill='both',expand=True)
        self.body.configure(state='disabled')
        self.s=parent.s
        self.reload()

    def reload(self):
        if self.bound:
            self.s=self.store.read()
        self.all=media_requests.rows(self.s)
        self.fill()

    def fill(self):
        attention=self.mode.get()==FILTERS[0]
        self.shown=[r for r in self.all if not attention or r['actions'] or r['state'] in ('running','review')]
        self.list.delete(0,'end')
        for r in self.shown:
            self.list.insert('end',f"{r['state']:<10} {r['task'] or 'lead':<14} {r['tool']} · {r['operation']} → {r['path']}")
        self.info.configure(text=f"{len(self.shown)} of {len(self.all)} · ledger event {self.s.get('cursor')}"
                                 +('' if self.bound else ' · read only, checkout unavailable'))
        self.render(None)

    def show(self,event=None):
        sel=self.list.curselection()
        self.render(self.shown[sel[0]] if sel else None)

    def render(self,row):
        for w in self.actions.winfo_children():
            w.destroy()
        self.body.configure(state='normal')
        self.body.delete('1.0','end')
        if row:
            self.body.insert('1.0',media_requests.describe(row))
            if self.bound:
                seen=media_requests.fingerprint(self.s,row['request'],row['job'])
                for a in row['actions']:
                    button(self.actions,LABELS[a],lambda a=a:self.apply(row,a,seen)).pack(side='left',padx=px(3))
        self.body.configure(state='disabled')

    def apply(self,row,action,expected):
        prompt=(WARN.get(action,'')+'\n\nNote for the record (kept with the request):').strip()
        note=simpledialog.askstring(LABELS[action],prompt,parent=self)
        if not note:
            return
        if action in WARN and not messagebox.askyesno(LABELS[action],
                f"{LABELS[action]} for {row['path']}?\n\n{WARN[action]}",parent=self,default='no'):
            return
        try:
            media_requests.act(self.store,row['key'],expected,action,note)
        except (ValueError,OSError) as exc:
            messagebox.showerror('Not applied',str(exc)[:400],parent=self)
        self.reload()
        from . import resume
        text=resume.outcome(self.store).strip()
        if text:
            self.info.configure(text=self.info.cget('text')+' · '+text)
