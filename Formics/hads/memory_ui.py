"""Operator-only requirement review, separate from read-only lead tools. Untested."""
import json
import tkinter as tk
from tkinter import ttk, messagebox
from subprocess import SubprocessError
from . import context
from .panels import area, label, button, BG, GREY, px
from .theme import Window


def recheck(parent, old):
    """Keep the existing text and evidence set. Never silently adopt changed inputs."""
    try:
        state = parent.store.read()
        review = context.revalidation(parent.store, state, old['key'])
        if review['previous'] != old['id']:
            raise ValueError('A newer version exists. Refresh memory history first.')
        summary = [old['id']+' · '+old['scope'], review['draft']['text'],
                   f"Revision {review['previous_head']} → {review['current_head']}",
                   *review['comparison'],
                   'Dependent versions still require review · '+(', '.join(review['dependent_versions']) or 'none'),
                   'Confirm this record still applies and save a new version?']
        if messagebox.askyesno('Evidence unchanged', '\n\n'.join(summary), parent=parent):
            context.approve_requirement(parent.store, review['draft'], review['confirmation'])
            parent.load(parent.store.read())
    except (ValueError,OSError,SubprocessError) as exc:
        messagebox.showerror('Cannot reconfirm', str(exc), parent=parent)


def share_lesson(parent, old):
    """Operator: copy the selected active project lesson to the user's lesson library."""
    from . import lessons
    try:
        if old['kind'] != 'lesson':
            raise ValueError('Select an active project lesson. Requirements are never shared.')
        if messagebox.askyesno('Share lesson', f"Copy the text of {old['id']} to your lesson library so other "
                               'projects can import it? Evidence and links are not copied.', parent=parent):
            out = lessons.export(parent.store, [old['key']])
            messagebox.showinfo('Share lesson', f"Library now holds {out['total']} lessons.", parent=parent)
    except (ValueError,OSError) as exc:
        messagebox.showerror('Cannot share', str(exc), parent=parent)


def import_lessons(parent):
    """Operator: choose library lessons to add here as advisory records."""
    from . import lessons
    from tkinter import simpledialog
    try:
        rows = lessons.browse()
        if not rows:
            messagebox.showinfo('Import lessons', 'Your lesson library is empty.', parent=parent)
            return
        listing = '\n'.join(f"{e['id']}  {e['title']} ({e['origin'] or 'unknown project'})" for e in rows[:20])
        chosen = simpledialog.askstring('Import lessons', 'Advisory only. Enter IDs separated by spaces:\n\n'+listing,
                                        parent=parent)
        if chosen and chosen.split():
            out = lessons.import_(parent.store, chosen.split())
            parent.load(parent.store.read())
            messagebox.showinfo('Import lessons', f"Added {len(out['added'])} advisory lessons.", parent=parent)
    except (ValueError,OSError) as exc:
        messagebox.showerror('Cannot import', str(exc), parent=parent)


class Editor(Window):
    def __init__(self, parent, old=None):
        super().__init__(parent)
        self.title('Review '+old['kind'] if old else 'New memory record')
        self.configure(bg=BG,padx=px(10),pady=px(8))
        self.store = parent.store
        self.old = old or {}
        self.previous = self.old.get('id')
        pins = self.old.get('evidence',{})
        self.fields = {}
        label(self,'Scope · '+self.old.get('scope','choose below')+' · May be included in model prompts',GREY).pack(fill='x')
        if not old:
            self.lesson = tk.BooleanVar(self)
            ttk.Checkbutton(self,text='Project lesson · advisory only, choose Global',variable=self.lesson).pack(anchor='w')
            roots = [t for t in parent.snapshot.get('tasks',{}).values() if t.get('department')
                     and not t.get('retired') and t['status']!='cancelled']
            self.departments = [None]+[t['id'] for t in roots]
            names = ['Global']+[f"{t['department']['name']} · {t['id']} and its helpers" for t in roots]
            self.scope = ttk.Combobox(self, state='readonly', values=names)
            self.scope.current(0)
            self.scope.pack(fill='x')
        for name,caption,value in (
                ('key','Requirement key',self.old.get('key','')),
                ('files','Repository files',', '.join(pins.get('files',{}))),
                ('refs','Live section IDs',', '.join(pins.get('sections',{}))),
                ('deps','Required knowledge keys',', '.join(self.old.get('deps',[])))):
            row = tk.Frame(self,bg=BG)
            row.pack(fill='x',pady=px(3))
            label(row,caption).pack(side='left')
            entry = ttk.Entry(row,width=55)
            entry.insert(0,value)
            entry.pack(side='right')
            if old and name=='key':
                entry.configure(state='readonly')
            self.fields[name] = entry
        label(self,'Separate entries with commas. Cite at least one file or section.',GREY).pack(fill='x')
        button(self,'Compare evidence',self.compare,True).pack(side='bottom',pady=px(5))
        self.body = area(self,12)
        self.body.pack(fill='both',expand=True)
        if old:
            self.body.insert('1.0',self.store.get(old['source']).decode())

    def unsaved(self):
        old = self.store.get(self.old['source']).decode() if self.old else ''
        return self.body.get('1.0', 'end-1c').strip() != old.strip()

    def compare(self):
        draft = dict(key=self.fields['key'].get().strip(),previous=self.previous,
                     text=self.body.get('1.0','end-1c'))
        if not self.old:
            draft['kind'] = 'lesson' if self.lesson.get() else 'requirement'
            draft['department'] = self.departments[self.scope.current()]
        for name in ('files','refs','deps'):
            draft[name] = [v.strip() for v in self.fields[name].get().split(',') if v.strip()]
        try:
            s = self.store.read()
            review = context.proposal(s,**draft)
        except (ValueError,OSError,SubprocessError) as exc:
            messagebox.showerror('Cannot compare',str(exc),parent=self)
            return
        window = Window(self, dialog=True)
        window.title('Confirm a new '+review['kind']+' version')
        window.configure(bg=BG,padx=px(10),pady=px(8))
        window.transient(self)
        window.grab_set()
        label(window,'Saving creates an active version. Dependent notes will need review.',GREY).pack(fill='x')
        summary = area(window,20)
        summary.configure(width=76)
        summary.pack(fill='both',expand=True)
        summary.insert('end','\n'.join(review['comparison'])+'\n')
        summary.insert('end','Dependent versions · '+(', '.join(review['dependent_versions']) or '—')+'\n\n')
        summary.insert('end',draft['text']+'\n\n')
        if self.old and self.old['source']!=review['source']:
            summary.insert('end','Record text changed.\n')
        summary.insert('end',json.dumps(review,ensure_ascii=False,indent=2))
        summary.configure(state='disabled')

        def save():
            try:
                ident = context.approve_requirement(self.store,draft,review['confirmation'])
            except (ValueError,OSError,SubprocessError) as exc:
                messagebox.showerror('Cannot save',str(exc),parent=window)
                window.destroy()
                return
            parent = self.master
            window.destroy()
            self.destroy()
            parent.load(parent.store.read())
            messagebox.showinfo('Version saved',ident+' saved. Memory history refreshed.',parent=parent)

        button(window,'Save new version',save,True).pack(side='right')
        button(window,'Cancel',window.destroy).pack(side='left')
