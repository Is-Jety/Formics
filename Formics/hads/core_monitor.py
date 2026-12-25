"""Read-only desktop view for the standalone controller."""
import sqlite3
import tkinter as tk
from tkinter import ttk

from . import VERSION, dpi, theme
from .telemetry import snapshot


class Monitor:
    def __init__(self, root, home, project):
        self.root, self.home = root, home
        dpi.measure(root)
        root.title(f'Formics {VERSION}   /   Project monitor')
        root.geometry(f'{dpi.px(940)}x{dpi.px(615)}')
        root.minsize(dpi.px(640), dpi.px(420))
        root.configure(bg=theme.BG)
        top = tk.Frame(root, bg=theme.BG)
        top.pack(fill='x', padx=22, pady=18)
        tk.Label(top, text='Formics', font=dpi.font(23, True), bg=theme.BG,
                 fg=theme.EMPHASIS).pack(side='left')
        tk.Label(top, text=VERSION, font=dpi.font(14), bg=theme.BG,
                 fg=theme.GREY).pack(side='left', padx=10)
        self.project = ttk.Combobox(top, state='readonly', postcommand=self.projects)
        self.project.pack(side='right')
        self.project.set(project)
        self.project.bind('<<ComboboxSelected>>', self.refresh)
        tk.Label(top, text='Project', bg=theme.BG, fg=theme.TEXT).pack(side='right', padx=10)
        self.summary = tk.Label(root, anchor='w', bg=theme.PANEL, fg=theme.TEXT,
                                font=dpi.font(15, True), padx=14, pady=14)
        self.summary.pack(fill='x', padx=22)
        self.goal = tk.Label(root, anchor='w', bg=theme.BG, fg=theme.SUBTLE, font=dpi.font(14))
        self.goal.pack(fill='x', padx=22, pady=12)
        tabs = ttk.Notebook(root)
        tabs.pack(fill='both', expand=True, padx=22)
        self.tables = []
        for title, columns in [
            ('Tasks', ('Assignment', 'Role', 'State', 'File')),
            ('Decisions', ('Action', 'Assignment', 'Details')),
            ('Usage', ('Role / model', 'Calls', 'Input', 'Output', 'Reserved')),
            ('Activity', ('Event', 'Time', 'Actor', 'Activity')),
        ]:
            frame = ttk.Frame(tabs)
            tabs.add(frame, text='  '+title+'  ')
            table = ttk.Treeview(frame, columns=columns, show='headings')
            scroll = ttk.Scrollbar(frame, command=table.yview)
            table.configure(yscrollcommand=scroll.set)
            scroll.pack(side='right', fill='y')
            table.pack(fill='both', expand=True)
            for col in columns:
                table.heading(col, text=col, anchor='w')
                table.column(col, width=dpi.px(130 if col != columns[-1] else 230))
            self.tables.append(table)
        tk.Label(root, text='Read only    /    Refreshes every 2.5 seconds    /    Use the controller to approve changes',
                 bg=theme.BG, fg=theme.GREY, anchor='w').pack(fill='x', padx=22, pady=12)
        self.tick()

    def projects(self):
        self.project['values'] = sorted(path.parent.name for path in self.home.glob('*/ledger.sqlite')
                                        if not path.parent.is_symlink() and not path.parent.is_junction())

    def refresh(self, event=None):
        try:
            name = self.project.get()
            if name == 'hads-local' and not (self.home/name/'ledger.sqlite').is_file():
                self.projects()
                if not self.project['values']:
                    self.display('No projects yet', 'Create a project with the init command.')
                    return
                self.project.current(0)
                name = self.project.get()
            data = snapshot(self.home, name)
            s = data['state']
            tasks = [(key, t['role'], t['status'], t['path']) for key, t in s['tasks'].items()]
            decisions = [('Approve file', key, scope) for key, scope in data['pending']]
            decisions += [('Answer', key, '') for key in data['questions']]
            decisions += [('Reconcile', key, '') for key in data['uncertain']]
            usage = [(key, u['calls'], u['input'], u['output'], u['unsettled'])
                     for key, u in data['usage']['by_role_model'].items()]
            summary = (f"{s['mode'].upper()}     /     {data['counts']['verified']} of {len(tasks)} verified"
                       f"     /     {len(decisions)} decisions     /     {s['remaining']:,} units left")
            self.display(summary, s['goal'], [tasks, decisions, usage, data['events']])
        except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
            self.display('Project unavailable', str(exc))

    def display(self, summary, goal, rows=None):
        self.summary.config(text=summary)
        self.goal.config(text=' '.join(goal.split()))
        for table, items in zip(self.tables, rows or [()] * len(self.tables)):
            position = table.yview()[0]
            table.delete(*table.get_children())
            for item in items:
                table.insert('', 'end', values=item)
            table.yview_moveto(position)

    def tick(self):
        self.refresh()
        self.timer = self.root.after(2500, self.tick)


def launch(home, project):
    dpi.enable()
    root = tk.Tk()
    theme.install(root)
    Monitor(root, home, project)
    root.mainloop()
