"""Persistent monitor panels. Draft edits survive telemetry refreshes."""
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText
from .dpi import font, px
from .store import Store
from .theme import BG, PANEL, LINE, SUBTLE, TEXT, GREY, RED, EMPHASIS as GREEN, ACCENT as AMBER


def label(parent,text,color=TEXT,size=13):
    return tk.Label(parent,text=text,bg=BG,fg=color,anchor='w',justify='left',font=font(size))


def button(parent,text,callback,primary=False):
    return tk.Button(parent,text=text,bg=GREEN if primary else PANEL,fg=BG if primary else TEXT,
                     activebackground=SUBTLE if primary else LINE,activeforeground=BG if primary else TEXT,
                     disabledforeground=LINE if primary else GREY,relief='flat',
                     font=font(13,True),command=callback,cursor='hand2',bd=0,padx=px(12),pady=px(7))


def area(parent,height):
    box=ScrolledText(parent,height=height,width=36,wrap='word',bg=PANEL,fg=TEXT,insertbackground=TEXT,
                     padx=px(9),pady=px(7),relief='flat',font=font(13,family='Consolas'))
    # The native Windows scrollbar ignores colours; use the themed one so it stays dark.
    box.vbar.destroy()
    box.vbar=ttk.Scrollbar(box.frame,orient='vertical',command=box.yview)
    box.vbar.pack(side='right',fill='y')
    box.configure(yscrollcommand=box.vbar.set)
    box.frame.configure(bg=BG)
    return box


class SnapshotObjects:
    # Access only hash-verified objects. No ledger writes or project operations.
    get=Store.get

    def __init__(self,folder):
        self.folder=folder


class Panel(tk.Frame):
    def __init__(self,app,s):
        super().__init__(app.c,bg=BG,padx=px(22),pady=px(8))
        self.app=app
        self.key=(app.project,app.page)
        self.readonly=False
        self.note=label(self,'',GREEN)
        self.note.pack(side='bottom',fill='x',pady=px(4))
        if app.page=='Connections':
            # Agents belong to the installation, not the project: shown for every project type.
            from .connections_ui import ConnectionsView
            self.view=ConnectionsView(self)
            self.view.pack(fill='both',expand=True)
            return
        if app.page=='Guide':
            from .guide_ui import GuideView
            self.view=GuideView(self,app)
            self.view.pack(fill='both',expand=True)
            return
        if not s.get('build',{}).get('auto'):
            label(self,'This project uses the legacy supervised workflow.',GREY,16).pack(anchor='w')
            return
        try:
            self.store=Store(app.project,app.home)
        except (OSError,ValueError):
            self.readonly=True
            self.store=SnapshotObjects(app.home/app.project)
            label(self,'Read only · Project folder missing or binding unavailable. Select another project above.',AMBER).pack(fill='x')
            label(self,s['binding']['repo'],GREY).pack(fill='x')
        if app.page=='Settings':
            from .settings_page import SettingsPage
            self.state=s
            self.view=SettingsPage(self,s)
            self.view.pack(fill='both',expand=True)
        elif app.page=='Tools':
            from .tools_page import ToolsPage
            self.state=s
            self.view=ToolsPage(self)
            self.view.pack(fill='both',expand=True)
            self.refresh(s)
        elif app.page=='Assets':
            from .assets_page import AssetsPage
            self.state=s
            self.view=AssetsPage(self)
            self.view.pack(fill='both',expand=True)
            self.refresh(s)
        elif app.page=='Map':
            self.state=s
            self.refresh(s)
        elif app.page=='Design':
            from .design_page import DesignPage
            self.state=s
            self.view=DesignPage(self)
            self.view.pack(fill='both',expand=True)
            self.refresh(s)
        else:
            from .home_ui import Home
            from .review_ui import Reviews
            from .work_page import PAGES
            self.state=self.s=s
            self.bound=not self.readonly
            self.view=dict(PAGES,Home=Home,Reviews=Reviews)[app.page](self)
            self.view.pack(fill='both',expand=True)
            self.refresh(s)

    def map_refresh(self,s):
        """Redraw the map when the project changed. It keeps its selection and folded groups."""
        if getattr(self,'map_cursor',None)==s['cursor']:
            return
        self.map_cursor=s['cursor']
        if not hasattr(self,'map'):
            from .map_ui import ProjectMap
            self.view=self.map=ProjectMap(self,self.app,self.store)
            self.map.pack(fill='both',expand=True)
            self.map.update_idletasks()
        self.map.show(s)

    def pick_review(self,key):
        self.view.select(key)

    def pick_waiting(self,kind,key):
        """Select a waiting design or tool item that Home sent the operator to."""
        if kind in ('capability','tool'):
            key=('req:' if kind=='capability' else 'tr:')+key
        self.view.pick(key)

    def refresh(self,s):
        if self.key[1]=='Map' and hasattr(self,'store'):
            return self.map_refresh(s)
        if hasattr(self,'view') and hasattr(self.view,'show') and self.key[1] not in ('Guide','Connections'):
            self.state=self.s=s
            return self.view.show(s,self.app.data) if self.key[1]=='Home' else self.view.show(s)

    def open_preview(self):
        """Open the shown media in the operator's own program, or a page as a static layout."""
        row=self.view.detail.row
        try:
            if row['media']:
                import os
                out=self.store.folder/'previews'
                out.mkdir(exist_ok=True)
                p=out/(row['hash'][:16]+'.'+row['type'])
                if not p.exists():
                    p.write_bytes(self.store.get(row['hash']))
                os.startfile(p)
            else:
                from .preview import preview
                preview(self.store,self.state['reviews'][row['id']])
        except Exception as e:
            self.note.config(text=str(e)[:130],fg=AMBER)
