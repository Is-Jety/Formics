"""Windows telemetry and explicit native Build & Play for enrolled projects."""
import math
import os
import re
from pathlib import Path
import time
import tkinter as tk
from tkinter import ttk,messagebox
from . import VERSION, dpi, play, window_place
from .dpi import font, px
from .telemetry import Host, snapshot
from ._integration import worker_rows
from .workspace import digest

from . import theme
from .theme import BG, PANEL, LINE, WHITE, GREY, RED
# Names kept for the existing drawing code: GREEN is now the white emphasis, AMBER the single accent.
GREEN, AMBER, BLUE, LILAC = theme.EMPHASIS, theme.ACCENT, theme.MUTED_A, theme.MUTED_B
PAGES=['Home','Overview','Design','Assets','Map','Tasks','Reviews','Resources','Verification','Activity','Console','Tools','Lead','Connections','Settings','Guide']
# Pages drawn as widgets. The others are drawn on the canvas.
PANELS=('Home','Settings','Reviews','Design','Tools','Connections','Map','Guide','Assets')
# Widgets too, except for supervised projects, which keep the drawn version.
WORK=('Tasks','Verification','Resources','Console')
# Sidebar entry and the pages it holds, shown as tabs above the page. None starts the bottom part.
SIDEBAR=[('Home',['Home','Overview','Activity']),('Design',['Design']),('Assets',['Assets']),('Map',['Map']),
         ('Work',['Tasks','Verification','Resources','Console']),('Reviews',['Reviews']),('Tools',['Tools']),
         ('Lead',['Lead']),None,('Guide',['Guide']),('Settings',['Settings','Connections'])]
GROUP={page:name for entry in SIDEBAR if entry for name,pages in [entry] for page in pages}
TAB_NAMES={'Overview':'Run details','Tasks':'Files','Verification':'Checks','Resources':'Costs','Console':'Messages'}
PAGE_ROWS=10


def view_title(text):
    """'Formics  /  Projects' and 'Memory gaps · read-only' become 'Projects' and 'Memory gaps'."""
    parts=[p.strip() for p in re.split(r'\s+[·/]\s+',str(text or '')) if p.strip()!='Formics']
    return parts[0] if parts else ''


GOING='#8bbf8b'      # the Map's colour for work that is going


def run_words(s, waiting):
    """(words, colour) for the status in the top bar: what this project is doing now."""
    from .run_scope import expired
    if not s.get('build',{}).get('auto'):
        return ('Running',GOING) if s.get('mode')=='running' and s.get('owner') else ('Paused',AMBER)
    run=s['build']['auto']['run']
    if expired(s,time.time()):
        return 'Interrupted',AMBER
    if run['state'] in ('starting','running'):
        return ('Pausing',AMBER) if run.get('stop') else ('Starting',GOING) if run['state']=='starting' else ('Running',GOING)
    if s.get('owner'):
        return 'Running',GOING              # one approved request outside a run
    if any(waiting.values()):
        return 'Needs you',AMBER
    if run['state']=='done':
        return 'Finished',GREY
    return ('Paused',AMBER) if s['tasks'] else ('Not started',GREY)


def progress_line(s, needs):
    tasks = s.get("tasks", {}) or {}
    total = verified = managers = helpers = blocked = 0
    departments = 0
    for t in tasks.values():
        if not isinstance(t, dict) or t.get("retired") or t.get("status") == "cancelled":
            continue
        status, role = t.get("status"), t.get("role")
        total += 1
        verified += status == "verified"
        managers += role == "manager"
        helpers += role == "helper"
        blocked += status in ("failed", "blocked")
        departments += bool(t.get("department"))
    return (f"Active team {verified}/{total} verified     Managers {managers}     Helpers {helpers}     "
            f"Departments {departments}     Blocked or failed {blocked}     Needs you {needs}")


def memory_line(s):
    """Read-only Overview line: assignments whose last prompt lacked requirements. None when clear."""
    from .context import gap_summary
    g = gap_summary(s)
    if not (g['assignments'] or g['finished']):
        return None
    return (f"Memory gaps  {g['assignments']} open assignments missing {g['omitted']} requirements, "
            f"{g['partial']} shortened     {g['finished']} finished with omissions     "
            "Lead: hads_design_read memory_gaps")


PROMPT_LINES=60
EXAMPLE='Use Formics to create clamp.py with a function that limits an integer to 0 through 100. Have one free OpenCode worker propose it, verify boundary cases, then stop.'


class Monitor:
    SIDEBAR,GROUP=SIDEBAR,GROUP
    guide_at=('article','start')      # what the Guide page shows
    tour=None

    def __init__(self,root,home,project):
        self.root,self.home,self.project=root,home,project
        self.home_at_start=Path(home)
        root.title(f'Formics {VERSION}   /   Project monitor')
        root.configure(bg=BG)
        # Layout numbers are 96-DPI units. S converts them to screen pixels (1.5 at 150 % scaling).
        self.S=dpi.measure(root)
        root.geometry(f'{min(px(1180),root.winfo_screenwidth()-px(48))}x{min(px(820),root.winfo_screenheight()-px(90))}')
        # Small enough for a quarter of a 4K screen at 200 % (960 x 540) so Windows snap layouts fit.
        root.minsize(px(780),px(400))
        root.formics_app=self      # theme.Window opens inside this window
        self.views=[]              # views opened over the current page, newest last
        self.pages={}
        self.host=Host()
        self.machine=self.problem=self.stamp=''
        self.data=None
        self.hold=False
        self.panel=None
        self.drawing=self.draw_again=False
        self.launchers={}
        self.page='Home'
        self.focus=None
        self.filter='All'
        self.offset=self.bottom=0
        bar=tk.Frame(root,bg=BG,height=px(64))
        bar.pack(fill='x')
        bar.pack_propagate(False)
        logo=tk.Canvas(bar,width=px(34),height=px(34),bg=BG,highlightthickness=0)
        logo.pack(side='left',padx=(px(28),px(8)))
        for x,y,h in [(2,5,24),(12,12,10),(22,5,24)]:
            logo.create_rectangle(px(x),px(y),px(x+7),px(y+h),fill=GREEN,width=0)
        name=tk.Frame(bar,bg=BG)
        name.pack(side='left')
        tk.Label(name,text='Formics',bg=BG,fg=WHITE,font=font(22,True)).pack(side='left')
        tk.Label(name,text=' '+VERSION,bg=BG,fg=GREY,font=font(13)).pack(side='left',anchor='s',pady=(0,px(3)))
        from .guide_ui import Explain
        self.explain=Explain(self,bar)
        self.button=tk.Button(bar,text='Hold view',bg=LINE,fg=WHITE,bd=0,relief='flat',font=font(13),
            activebackground=PANEL,activeforeground=GREEN,padx=px(14),pady=px(6),cursor='hand2',command=self.toggle)
        self.button.pack(side='right',padx=(px(12),px(28)))
        self.folder_button=tk.Button(bar,text='Open project folder',bg=LINE,fg=WHITE,bd=0,relief='flat',font=font(13),
            activebackground=PANEL,activeforeground=GREEN,padx=px(14),pady=px(6),cursor='hand2',command=self.open_folder)
        self.folder_button.pack(side='right',padx=(px(12),0))
        self.play_button=tk.Button(bar,text='Build & Play',bg=GREEN,fg=BG,bd=0,relief='flat',
            font=font(14,True),activebackground=WHITE,padx=px(14),pady=px(6),cursor='hand2',command=self.play)
        style=ttk.Style(root)
        style.configure('TCombobox',padding=px(6))
        self.box=ttk.Combobox(bar,state='readonly',width=22,postcommand=self.projects,font=font(14))
        self.box.pack(side='left',padx=(px(18),px(8)))
        self.box.set(project)
        self.box.bind('<<ComboboxSelected>>',self.select)
        tk.Button(bar,text='Projects…',bg=LINE,fg=WHITE,bd=0,relief='flat',font=font(13),activebackground=PANEL,
                  activeforeground=GREEN,padx=px(14),pady=px(6),cursor='hand2',command=self.choose_project).pack(side='left')
        self.run_label=tk.Label(bar,bg=BG,font=font(14,True),cursor='hand2',anchor='w')   # what the project is doing, on every page
        self.run_label.help_card='RUN STATUS'
        self.run_label.pack(side='left',padx=(px(16),0))
        self.run_label.bind('<Button-1>',lambda _:self.goto('Home'))
        def fit(event):
            """A small window gives up the name, so the run status always fits."""
            small=event.width<px(1080)
            if small==bool(name.winfo_manager()):
                name.pack_forget() if small else name.pack(side='left',after=logo)
                self.box.config(width=9 if small else 22)
                self.folder_button.config(text='Open folder' if small else 'Open project folder')
        bar.bind('<Configure>',fit)
        self.footer=tk.Label(root,bg=PANEL,fg=GREY,anchor='w',padx=px(26),pady=px(8),font=font(12))
        self.footer.pack(side='bottom',fill='x')
        tk.Frame(root,bg=LINE,height=1).pack(fill='x')
        self.side=tk.Frame(root,bg=BG,width=px(172))
        self.side.pack(side='left',fill='y')
        self.side.pack_propagate(False)
        tk.Frame(root,bg=LINE,width=1).pack(side='left',fill='y')
        self.sidebar()
        self.nav=tk.Canvas(root,height=px(46),bg=BG,highlightthickness=0)
        self.nav.pack(fill='x')
        self.c=tk.Canvas(root,bg=BG,highlightthickness=0)
        self.c.pack(fill='both',expand=True)
        self.c.bind('<Configure>',theme.steady(self.c,self.draw))
        self.c.bind('<MouseWheel>',lambda e:self.scroll(-e.delta*96/120))
        root.bind('<MouseWheel>',theme.wheel)   # Settings and Connections scroll inside their own canvas
        # Page keys, only while the page itself has the keyboard: views and fields share this window.
        free=lambda fn:lambda _:fn() if self.panel is None and not self.views else None
        root.bind('<Next>',free(lambda:self.scroll(400)))
        root.bind('<Prior>',free(lambda:self.scroll(-400)))
        root.bind('<Home>',free(lambda:self.scroll(-1000000)))
        root.bind('<F5>',lambda _:self.fetch())
        root.bind('<Escape>',lambda _:self.escape())
        for i,entry in enumerate([e for e in SIDEBAR if e]):
            root.bind(str(i+1),free(lambda p=entry[1][0]:self.goto(p)))
        self.read_seq=0
        self.verified={}
        self.outside=dict(project='',at=0,cursor=-1,found=None)        # files changed by someone else, see outside.py
        self.events_read=(None,[])
        self.fetch()
        self.timer=self.root.after(2500,self.tick)
        if self.starting():
            self.goto(self.first_page())

    def sidebar(self):
        """The main pages, always on the left. Counts show what waits for a decision."""
        self.side_rows={}
        tk.Frame(self.side,bg=BG,height=px(10)).pack()
        for entry in SIDEBAR:
            if entry is None:
                tk.Frame(self.side,bg=BG).pack(fill='both',expand=True)
                continue
            name,pages=entry
            row=tk.Frame(self.side,bg=BG)
            row.pack(fill='x',padx=px(9),pady=px(1))
            button=tk.Button(row,text=name,anchor='w',bg=BG,fg=theme.SUBTLE,bd=0,relief='flat',font=font(14),padx=px(11),
                pady=px(7),activebackground=PANEL,activeforeground=WHITE,cursor='hand2',command=lambda p=pages[0]:self.goto(p))
            button.pack(side='left',fill='x',expand=True)
            count=tk.Label(row,bg=BG,fg=AMBER,font=font(13,True),padx=px(9))
            count.pack(side='right',fill='y')
            self.side_rows[name]=(row,button,count)
        tk.Frame(self.side,bg=BG,height=px(8)).pack()

    def waiting(self):
        """Decisions waiting for the operator, per sidebar entry."""
        if not self.data:
            return {}
        s=self.data['state']
        from . import looks,sounds
        from .amend import pending as amendments
        from .assets import pending as asset_reviews
        from .capabilities import view as tools_view
        from .design import pending, pending_baselines
        from . import stages
        return {'Home':len(stages.waiting(s))+bool(self.changed_outside())+sum(bool(r['waiting']) for r in self.data.get('linked',())),
                'Reviews':sum(r['decision']=='pending' and not r.get('delegated') for r in s.get('reviews',{}).values())+len(asset_reviews(s))
                    +len(looks.yours(s))+(0 if looks.with_lead(s) else len(sounds.waiting(s))),
                'Design':len(pending(s))+len(pending_baselines(s))+len(amendments(s)),
                'Tools':sum(r['status']=='escalated' for r in tools_view(s)['requests'].values())+
                    sum(r.get('state') in ('needs_choice','needs_approval') for r in (s.get('tool_requests') or {}).values())}

    def draw_side(self):
        counts=self.waiting()
        for name,(row,button,count) in self.side_rows.items():
            on=name==GROUP[self.page]
            shade=LINE if on else BG
            text=str(counts.get(name) or '')
            if (button['bg'],count['text'])!=(shade,text):
                for w in (row,button,count):
                    w.configure(bg=shade)
                button.configure(fg=WHITE if on else theme.SUBTLE)
                count.configure(text=text)

    def draw_nav(self):
        """The strip above the page: its tabs, or Back and the title of the view that is open."""
        nav=self.nav
        nav.delete('all')
        width=nav.winfo_width()/self.S
        if self.views:
            view=self.views[-1]
            back=nav.create_text(28,23,text='‹  Back',anchor='w',fill=WHITE,font=font(14,True))
            self.link(back,lambda:view.leave(),nav)
            nav.create_text(self.right(back,nav)+20,23,text=view_title(view.title()),anchor='w',fill=GREY,font=font(14))
            self.link(nav.create_text(width-24,23,text='Open in its own window',anchor='e',fill=GREY,font=font(13)),view.pop_out,nav)
        else:
            name=GROUP[self.page]
            pages=next(p for entry in SIDEBAR if entry for n,p in [entry] if n==name)
            x=28
            if len(pages)==1:
                from .guide import PAGE_HELP
                title=nav.create_text(x,23,text=name,anchor='w',fill=WHITE,font=font(16,True))
                nav.create_text(self.right(title,nav)+16,24,text=PAGE_HELP[self.page][0],anchor='w',fill=GREY,font=font(13))
            for tab in pages if len(pages)>1 else ():
                on=tab==self.page
                item=nav.create_text(x,23,text=TAB_NAMES.get(tab,tab),anchor='w',fill=WHITE if on else GREY,font=font(14,on))
                self.link(item,lambda p=tab:self.goto(p),nav)
                right=self.right(item,nav)
                if on:
                    nav.create_line(x,41,right,41,width=3*self.S,fill=GREEN)
                x=right+26
        nav.create_line(0,45,width,45,fill=LINE)
        if self.S!=1:
            nav.scale('all',0,0,self.S,self.S)

    # Views (theme.Window) opened over the current page
    def opened(self,view):
        self.views.append(view)
        self.draw_nav()

    def closed(self,view):
        if view in self.views:
            self.views.remove(view)
            if self.nav.winfo_exists():
                self.draw_nav()

    def page_unsaved(self):
        return getattr(getattr(self.panel,'view',None),'unsaved',lambda:False)()

    def close_views(self,page=False):
        """Leave every open view, and with page also the page under them. False when the operator stays."""
        if any(getattr(v,'unsaved',lambda:False)() for v in self.views) and not messagebox.askyesno(
                'Leave without saving?','What you changed here has not been saved. Leave this page?',parent=self.root):
            return False
        if page:
            answer=messagebox.askyesnocancel('Save your changes?','Save the settings you changed before you leave?\n\n'
                'Yes saves them. No throws them away. Cancel stays on this page.',parent=self.root)
            if answer is None or answer and not self.panel.view.save():
                return False
        views,self.views=self.views[::-1],[]
        for view in views:
            view.tk.call('place','forget',view._w)
            # The click that leads here may come from inside the view, so let it finish first.
            self.root.after_idle(lambda v=view:v.destroy() if v.winfo_exists() else None)
        return True

    def quit(self):
        """Close the whole window. Asks about unsaved settings and remembers where the window was."""
        if (self.views or self.page_unsaved()) and not self.close_views(self.page_unsaved()):
            return
        window_place.save(self.home_at_start,self.root)
        self.root.destroy()

    @staticmethod
    def tab_name(page):
        return TAB_NAMES.get(page,page)

    def open_guide(self,article='start'):
        self.guide_at=('article',article)
        if self.page=='Guide' and self.panel:
            self.panel.view.open(*self.guide_at)
        else:
            self.goto('Guide')

    def choose_project(self):
        """Open, create or link a project without leaving the Monitor."""
        if self.views and not self.close_views():
            return
        from .project_hub_ui import ProjectPicker
        ProjectPicker(self.root,on_open=self.open_project)

    def open_project(self,rec):
        self.home=Path(rec['home'])
        self.box.set(rec['name'])
        self.select()

    def open_folder(self):
        """Open the project folder in Explorer so the operator can run what the lead describes."""
        try:
            folder=self.data['state']['binding']['repo']
            if not os.path.isdir(folder):
                raise OSError('Folder not found')
            os.startfile(folder)
        except Exception as exc:
            self.footer.config(text='Cannot open the project folder  ·  '+type(exc).__name__,fg=AMBER)

    def play(self):
        project=self.project
        if not messagebox.askyesno('Build & Play',f'Build {project} offline and open its game window?\n\n'
            'This runs a native Windows app with your user permissions, outside the compiler sandbox. '
            'Formics monitors startup and crashes and may try one recovery launch using a temporary fix, '
            'silent build or previous tested binary. No model calls or source writes.',parent=self.root):
            return
        try:
            self.launchers[project]=play.start(self.home,project)
            self.goto('Overview')
        except OSError as exc:
            messagebox.showerror('Launch failed',str(exc),parent=self.root)

    def projects(self):
        self.home.mkdir(parents=True,exist_ok=True)
        self.box['values']=sorted(p.name for p in self.home.iterdir() if (p/'ledger.sqlite').is_file()
                                  and not p.is_symlink() and not p.is_junction())

    def select(self,_=None):
        if self.box.get()!=self.project and self.page_unsaved() and not self.close_views(True):
            self.box.set(self.project)
            return
        if self.panel:
            self.panel.destroy()
            self.panel=None
        self.project=self.box.get()
        self.data=None
        self.goto('Home')
        self.fetch()
        if self.starting():
            self.goto(self.first_page())

    def starting(self):
        """True for a project with nothing in it yet: the first step is connecting a lead."""
        s=self.data and self.data['state']
        return bool(s and not s.get('player') and (self.home/self.project/'claude.json').is_file() and not s['owner']
                    and not s['tasks'] and not (s.get('design') or {}).get('sections') and not (s.get('design') or {}).get('proposals'))

    def first_page(self):
        """Where a new project opens: the one choice at the start, then connecting a lead."""
        from . import stages
        return 'Home' if stages.choice_open(self.data['state']) else 'Lead'

    def toggle(self):
        self.hold=not self.hold
        self.button.config(text='Resume view' if self.hold else 'Hold view')
        self.draw() if self.hold else self.fetch()

    def tick(self):
        if self.hold or not self.data:
            if not self.hold:
                self.fetch()
            self.timer=self.root.after(2500,self.tick)
            return
        import queue,threading
        home,name,seq=self.home,self.project,self.read_seq
        cache=dict(self.verified)
        results=queue.SimpleQueue()
        def read():
            try:
                value=snapshot(home,name,cache)
                self.look_outside(name,value['state'])
                results.put(value)
            except Exception:
                results.put(None)
        def poll():
            if results.empty():
                self.timer=self.root.after(50,poll)
                return
            value=results.get()
            if name==self.project and seq==self.read_seq and not self.hold:
                if value is not None:
                    self.verified=cache
                    self.fetch(value)
                else:
                    self.problem='History unavailable. Showing last verified snapshot.'
                    self.draw()
            self.timer=self.root.after(2500,self.tick)
        threading.Thread(target=read,daemon=True).start()
        self.timer=self.root.after(50,poll)

    def fetch(self,value=None):
        self.read_seq+=1
        try:
            if self.project=='hads-local' and self.data is None and not (self.home/self.project/'ledger.sqlite').exists():
                self.projects()
                self.problem=('Choose a project from the list above.' if self.box['values'] else
                              'No projects yet. Click Projects above to create one or link a folder.')
                self.draw()
                return
            self.data=value if isinstance(value,dict) else snapshot(self.home,self.project,self.verified)
            state=self.data['state']
            if state.get('player') and play.interrupted(state['playback']):
                state['playback']=dict(state='interrupted',message='Player stopped unexpectedly. Build & Play is available again.')
            if state.get('settings_waiting') and not state['owner']:
                self.data['state']=self.settle_settings(state)
            self.machine=self.host.sample()
            self.stamp=time.strftime('%H:%M:%S')
            self.problem=''
            for project,proc in list(self.launchers.items()):
                if proc.poll() is not None:
                    del self.launchers[project]
                    if proc.returncode and project==self.project:
                        self.problem='Player process stopped unexpectedly. Check project status before retrying.'
        except Exception as exc:
            self.problem='Read failed  ·  '+type(exc).__name__+'  ·  showing last available snapshot'
        self.draw()

    def look_outside(self,name,s,every=10):
        """Asks Git now and then whether someone else changed project files. Runs beside the window, never in it."""
        from . import outside,run_scope
        import time as clock
        seen=self.outside
        if (seen['project'],seen['cursor'])==(name,s['cursor']) and clock.time()-seen['at']<every:
            return
        found=None
        try:
            if s.get('build',{}).get('auto') and not s.get('rust_gate') and not run_scope.active(s):
                found=outside.look(s)
        except Exception:                    # a missing folder has its own message
            pass
        self.outside=dict(project=name,at=clock.time(),cursor=s['cursor'],found=found)

    def changed_outside(self):
        """What outside.look found for the state on screen, or None."""
        seen=self.outside
        return seen['found'] if self.data and (seen['project'],seen['cursor'])==(self.project,self.data['state']['cursor']) else None

    def settle_settings(self,s):
        """Settings saved during a run normally start when it ends. Catch the ones an abnormal end left behind."""
        from . import settings_queue
        from .store import Store
        if settings_queue.busy(s) or not Path(s['binding']['repo']).is_dir():
            return s
        store=Store(self.project,self.home)
        with store.edit({'settings':'applied after the run'},'operator',acquire=True) as now:
            settings_queue.settle(now)
        return store.read()

    def goto(self,page,focus=None,filter_name='All'):
        lost=page!=self.page and self.page_unsaved()
        if (self.views or lost) and not self.close_views(lost):
            return
        self.explain.hide()
        if page!=self.page or filter_name!=self.filter:
            self.pages={}
        self.pages.pop('prompt',None)
        self.page,self.focus,self.filter=page,focus,filter_name
        self.root.title(f'Formics {VERSION}   /   '+self.project+'   /   '+page)
        self.offset=0
        self.draw()
        view=getattr(self.panel,'view',None)
        if focus and hasattr(view,'pick'):
            view.pick(focus)

    def escape(self):
        """Esc closes the front view, then what the page itself has open, then goes back to the plain page."""
        if self.views:
            self.views[-1].leave()
        elif not getattr(getattr(self.panel,'view',None),'escape',lambda:False)():
            self.goto(self.page)

    def scroll(self,amount):
        """Move what is already drawn. Rebuilding the page per wheel notch took up to 190 ms."""
        offset=max(0,min(self.offset+amount,self.bottom))
        if offset==self.offset:
            return
        self.c.move('page',0,(self.offset-offset)*self.S)
        self.offset=offset
        self.scrollbar()

    def scrollbar(self):
        self.c.delete('scrollbar')
        if self.bottom:
            height=self.c.winfo_height()/self.S
            bar=max(25,height*height/(height+self.bottom))
            x,y=(self.w+44)*self.S,self.offset*(height-bar)/self.bottom*self.S
            self.c.create_rectangle(x,y,x+5*self.S,y+bar*self.S,fill=LINE,outline='',tags='scrollbar')

    def receipt_events(self,s):
        """Committed events for the decision line. Reading them runs Git, so read once per ledger change."""
        from . import receipts
        from .store import Store
        key=(self.project,s['id'],s['cursor'])
        if self.events_read[0]!=key:
            self.events_read=(key,receipts.events(Store(self.project,self.home),s))
        return self.events_read[1]

    def text(self,x,y,value,size=14,fg=WHITE,bold=False,anchor='nw',width=None):
        value=' '.join(str(value).split())
        obj=self.c.create_text(x,y,text=value[:240],font=font(size,bold),anchor=anchor,fill=fg)
        if width and self.c.bbox(obj):
            n=min(240,len(value))
            # Fonts are drawn at screen size before the canvas is scaled, so compare in pixels.
            while n>2 and self.c.bbox(obj)[2]-self.c.bbox(obj)[0]>width*self.S:
                n=max(2,int(n*.88))
                self.c.itemconfigure(obj,text=value[:n]+'…')
        return obj

    def right(self,item,canvas=None):
        """Right edge of a text item in layout units (its font is already screen sized)."""
        c=canvas or self.c
        box=c.bbox(item)
        return box[0]+(box[2]-box[0])/self.S

    def pager(self,y,key,count,size=PAGE_ROWS,label='rows'):
        """Page controls under a list. Returns (first index, last index, next y)."""
        pages=max(1,math.ceil(count/size))
        n=min(self.pages.get(key,0),pages-1)
        if pages<=1:
            return 0,count,y
        def go(k):
            self.pages[key]=k
            self.draw()
        x=28
        for title,target in [('‹ Previous',n-1)]+[(str(k+1),k) for k in range(max(0,min(n-3,pages-7)),min(pages,max(n-3,0)+7))]+[('Next ›',n+1)]:
            ok=0<=target<pages and target!=n
            item=self.text(x,y,title,13,GREEN if target==n else (WHITE if ok else LINE),target==n)
            if ok:
                self.link(item,lambda k=target:go(k))
            x=self.right(item)+18
        first=n*size
        last=min(count,first+size)
        self.text(x+10,y,f'Page {n+1} of {pages}   ·   {first+1}–{last} of {count} {label}',12,GREY)
        return first,last,y+30

    def rect(self,x,y,w,h,fill=PANEL,line=LINE):
        return self.c.create_rectangle(x,y,x+w,y+h,fill=fill,outline=line)

    def link(self,item,fn,canvas=None):
        c=canvas or self.c
        c.tag_bind(item,'<Button-1>',lambda _:fn())
        c.tag_bind(item,'<Enter>',lambda _:c.configure(cursor='hand2'))
        c.tag_bind(item,'<Leave>',lambda _:c.configure(cursor=''))

    def card(self,x,y,w,label,value,desc,color,ratio=None):
        self.c.addtag_withtag('card:'+label,self.rect(x,y,w,106))
        self.text(x+17,y+12,label,12,GREY,True)
        self.text(x+17,y+30,value,27,color,True)
        self.text(x+17,y+68,desc,13,GREY,width=w-26)
        if ratio is not None:
            self.rect(x+17,y+92,w-34,4,LINE,'')
            self.rect(x+17,y+92,(w-34)*min(1,max(0,ratio)),4,color,'')

    def table(self,y,title,headers,weights,rows,click=False,page='Tasks',size=PAGE_ROWS):
        w=self.w
        key=title.split('·')[0].strip()
        area=self.rect(28,y,w,30,'','')          # whole table, for the hover help
        self.c.addtag_withtag('table:'+key,area)
        top=y
        pages=max(1,math.ceil(len(rows)/size))
        n=min(self.pages.get(key,0),pages-1)
        total=len(rows)
        rows=rows[n*size:(n+1)*size]
        self.text(28,y,title,17,WHITE,True)
        self.rect(28,y+34,w,34,theme.HEADER)
        def cells(values,yy,head=False):
            x=43
            for i,(value,weight) in enumerate(zip(values,weights)):
                color=GREY if head else (WHITE if i==0 else theme.SUBTLE)
                if isinstance(value,tuple):
                    value,color=value
                obj=self.text(x,yy,value,12 if head else 14,color,head or i==0,width=w*weight-22)
                if click and not head:
                    self.link(obj,lambda k=values[0]:self.goto(page,k))
                x+=w*weight
        cells(headers,y+43,True)
        y+=68
        if not rows:
            rows=[['No records yet']]
            click=False
        # Paging bounds every table to `size` rows, so all of them are drawn.
        for n,values in enumerate(rows):
            row=self.rect(28,y,w,39,PANEL if n%2==0 else theme.PANEL_ALT,BG)
            if click:
                self.link(row,lambda key=values[0]:self.goto(page,key))
            cells(values,y+9)
            y+=39
        self.c.coords(area,28,top,28+w,y)
        if total>size:
            y=self.pager(y+10,key,total,size)[2]-8
        return y+22

    def overview(self,s,d,y):
        w=self.w
        counts=d['counts']
        total=len(s['tasks'])
        done=counts['verified']
        if 'build' in s:
            total=len(s['build']['order'])
            done=sum(s['tasks'][i]['status']=='verified' for i in s['build']['order'])
        used=d['usage']['charged']
        available=s['remaining']
        delegated=sum(x['decision']=='pending' and x.get('delegated',False) for x in s.get('reviews',{}).values())
        pending=sum(x['decision']=='pending' for x in s.get('reviews',{}).values())-delegated
        if s.get('build',{}).get('auto'):
            from . import assets
            pending+=len(assets.pending(s))
        n=len(d['pending'])+len(d['questions'])+len(d['uncertain'])+pending
        cw=(w-42)/4
        self.card(28,y,cw,'VERIFIED TASKS',f'{done} / {total}',f'{counts["running"]} running   ·   {counts["ready"]} ready',GREEN,done/max(total,1))
        self.card(28+cw+14,y,cw,'NEEDS REVIEW',n,f'{pending} human · {delegated} delegated',AMBER if n else WHITE)
        pilot=s.get('pilot') or s.get('build',{}).get('auto')
        note=(f'{sum(u.get("invocations",0) for u in s["usage"].values())} worker launches' if pilot else
              f'{sum(len(u.get("requests",[])) for u in s["usage"].values())} loopback requests')
        self.card(28+2*(cw+14),y,cw,'WORKER ATTEMPTS' if pilot else 'SCRIPTED CALLS',len(s['usage']),note,BLUE)
        if s.get('build',{}).get('auto'):
            # Autonomous projects have no token allowance. Show the request cap that bounds them.
            from .auto import limits
            L=limits(s)
            from .auto import request_cap
            from .planning import jobs
            cap=request_cap(s,L)
            self.card(28+3*(cw+14),y,cw,'REQUEST CAP',f"{len(s['usage'])} / {cap}",
                      'Files, helpers, planning, media and questions',
                      LILAC,len(s['usage'])/max(1,cap))
        elif 'build' in s and not s['build']['order']:
            self.card(28+3*(cw+14),y,cw,'PROJECT BUDGET','Pending','Allocated on plan approval',LILAC)
        else:
            self.card(28+3*(cw+14),y,cw,'TOKEN ALLOWANCE LEFT',f'{available:,}',f'{used:,} tokens used or reserved',LILAC,available/max(1,available+used))
        y+=122
        if s.get('build',{}).get('auto'):
            from .attention import counts as attention_counts
            needs = sum(attention_counts(s).values())
            self.rect(28,y,w,42)
            self.text(44,y+11,progress_line(s,needs),13,AMBER if needs else WHITE,True,width=w-32)
            y+=54
            gaps = memory_line(s)
            if gaps:
                self.rect(28,y,w,42)
                self.text(44,y+11,gaps,13,AMBER,True,width=w-32)
                y+=54
            from . import outcomes as outcome_view
            outcome_line = outcome_view.brief(s)
            if outcome_line:
                self.rect(28,y,w,42)
                self.text(44,y+11,outcome_line,13,GREY,True,width=w-32)
                y+=54
            from .operator_views import open_memory_gaps, open_run_diagnostics
            item=self.text(28,y,'Memory gaps · read-only  ›',15,GREEN,True)
            self.link(item,lambda:open_memory_gaps(self))
            y+=28
            item=self.text(28,y,'Run diagnostics · read-only  ›',15,GREEN,True)
            self.link(item,lambda:open_run_diagnostics(self))
            y+=32
        left=int(w*.58)
        self.rect(28,y,left,190)
        self.text(46,y+14,'Verified work',16,WHITE,True)
        hist=d['history']
        self.text(left+8,y+17,f'Last {len(hist)} events',12,GREY,anchor='ne')
        x0,x1=74,left+5
        high=max(1,max(hist,default=0))
        for i in range(min(high,3)+1):
            val=round(high*i/min(high,3))
            yy=y+149-val/high*92
            self.c.create_line(x0,yy,x1,yy,fill=LINE)
            self.text(60,yy,val,11,GREY,anchor='e')
        points=[]
        for i,v in enumerate(hist):
            x=x0+(x1-x0)*i/max(1,len(hist)-1)
            yy=y+149-v/high*92
            if points:
                points.extend([x,points[-1]])
            points.extend([x,yy])
        if len(points)>=4:
            self.c.create_polygon(*points,x1,y+149,x0,y+149,fill=theme.FILL,outline='')
            self.c.create_line(*points,fill=GREEN,width=2*self.S)
        if points:
            self.c.create_oval(x-4,yy-4,x+4,yy+4,fill=GREEN,width=0)
        self.text(x0,y+159,'#'+str(d['events'][-1][0]),11,GREY)
        self.text(x1,y+159,'#'+str(s['cursor']),11,GREY,anchor='ne')
        rx=left+43
        self.rect(rx,y,w-left-15,190)
        self.text(rx+18,y+14,'Controller',16,WHITE,True)
        checks=(s.get('suite_run') or {}).get('checks',[])
        if s.get('profile_report',{}).get('revision')==digest(s['snapshot']):
            checks=[{'ok':x['passed']} for x in s['profile_report']['rows']]
        passed=sum(r['ok'] for r in checks)
        active=sum(a['status'] not in ('released','missing') for a in s.get('worktrees',{}).values())
        for i,(key,value) in enumerate([
                ('Controller generation',str(s["generation"])),
                ('Active owner','None' if not s['owner'] else 'Lease valid' if s['lease']>time.time() else 'Expired'),
                ('Linked worktrees',str(active)),('Project checks',f'{passed} / {len(checks)} passed' if checks else 'No run'),
                ('Uncertain effects',len(d['uncertain']))]):
            self.text(rx+18,y+49+26*i,key,13,GREY)
            self.text(w+8,y+49+26*i,value,13,WHITE,True,anchor='ne')
        y+=209
        if counts['blocked'] or counts['failed'] or counts['running']:
            y=self.tasks(s,y,'In progress and blocked',True)
        return self.activity(d,y,6)

    def activity(self,d,y,count=80):
        from .history_ui import open_history
        item=self.text(28,y,'Search controller history  ›',15,GREEN,True)
        self.link(item,lambda:open_history(self.root,self.home,self.project))
        y+=32
        from .diagnostics import recent
        return self.table(y,'Recent activity',['EVENT','LOCAL TIME','ACTOR','ACTION'],[.11,.16,.19,.54],
                          [[f'#{i}',tm,actor,label] for i,tm,actor,label in recent(d['events'])[:count]])

    def tasks(self,s,y,title='Assignments',attention=False):
        rows=[]
        colors={'verified':GREEN,'running':BLUE,'failed':RED,'blocked':AMBER,'validating':LILAC}
        order={k:i for i,k in enumerate(s.get('build',{}).get('order') or [])}
        # Plan order, not the ledger's alphabetical key order (f10 would follow f1).
        for k,t in sorted(s['tasks'].items(),key=lambda kv:(order.get(kv[0],len(order)),kv[0])):
            status=t['status']
            if attention and status not in ('blocked','failed','running','validating'):
                continue
            if not attention and self.filter!='All' and status!=self.filter:
                continue
            rows.append([k,t['role'],t.get('parent') or '—',(status,colors.get(status,GREY)),
                         t['attempt'],t.get('reason') or t.get('path') or '—'])
        return self.table(y,title,['TASK','ROLE','PARENT','STATE','TRY','FILE OR REASON'],
                          [.20,.15,.15,.14,.08,.28],rows,True)

    def details(self,s,y):
        if self.focus in s['tasks']:
            t=s['tasks'][self.focus]
            from .history_ui import open_history
            item=self.text(28,y,'View file history  ›',15,GREEN,True)
            self.link(item,lambda:open_history(self.root,self.home,self.project,t['path']))
            y+=32
            calls=[(u.get('attempt',0),k) for k,u in s['usage'].items() if u.get('task')==self.focus]
            if calls:
                item=self.text(28,y,'Inspect latest worker request  ›',15,GREEN,True)
                self.link(item,lambda:self.goto('Console',max(calls)[1]))
                y+=30
            from .tool_ui import open_recovery
            item=self.text(28,y,'Recovery preview  ›',15,GREEN,True)
            self.link(item,lambda key=self.focus:open_recovery(self,root=key))
            y+=30
            fields=[('File',t.get('path','—')),('Assignment',t['goal']),('Dependencies',', '.join(t['deps']) or 'None'),
                    ('Worker',t.get('chosen',t.get('engine'))),('Routing reason',t.get('why','—')),
                    ('Budget left',t['budget']),('Tests',', '.join(t['tests']) or '—'),
                    ('Evidence',t.get('evidence','—')),('Worktree',t.get('slot','—'))]
            return self.table(y,self.focus+'    ·    Esc to close',['FIELD','VALUE'],[.22,.78],fields)
        return y

    def resources(self,s,d,y):
        if 'build' in s:
            from ._integration import reliability
            rows=[[m,v['calls'],v['verified'],v['failed'],v['timeouts'],v['held'],f"${v['estimated_cost']:.6f}" if v['settled'] else 'Unknown']
                  for m,v in reliability(s).items()]
            y=self.table(y,'Project reliability',['MODEL','CALLS','VERIFIED','FAILED','TIMEOUTS','HELD','CLI ESTIMATE'],
                         [.25,.1,.13,.1,.13,.1,.19],rows)
        totals=d['usage']['by_role_model']
        rows=[[k]+[v[x] for x in ('calls','input','cached','output','unsettled','retries','verified')] for k,v in totals.items()]
        y=self.table(y,'Usage by role and model tier',['ROLE / TIER','CALLS','INPUT','CACHED','OUTPUT','HELD','RETRIES','VERIFIED'],
                     [.26,.09,.09,.12,.11,.09,.11,.13],rows)
        self.text(28,y,'Worker CLI usage only. Lead conversation usage is separate. Held units are reservations.' if s.get('pilot') or 'build' in s else
                  'Estimates use UTF-8 bytes. Cached units are included in input. Held units cover unsettled calls.',13,GREY)
        y+=36
        from .reservations import charged_tokens
        rows=[[u['task'],u.get('engine','script'),u['model'],u['state'],
               f"{charged_tokens(u):,} held" if u['state']!='settled' and 'reserved' in u else f"{u['input']+u['output']:,}",u['reason']]
              for u in sorted(s['usage'].values(),key=lambda u:u.get('deadline',0),reverse=True)]
        y=self.table(y,'Call ledger',['TASK','ENGINE','TIER','STATE','UNITS','ROUTING REASON'],[.16,.16,.13,.13,.09,.33],rows)
        return self.table(y,'Local resources',['ITEM','VALUE'],[.3,.7],[
            ['Computer',self.machine],['SQLite files',f'{d["db_size"]/1024:,.1f} KB'],
            ['Recorded cost',('Unconfirmed' if any(u['state']!='settled' for u in s['usage'].values()) else
                              '$'+format(sum(u['cost'] for u in s["usage"].values()),'.4f'))+
                              ('   ·   excludes subscriptions' if s.get('pilot') or 'build' in s else '   ·   scripted only')],
            ['Subscription workers',str(sum(u.get('engine') in ('codex','claude') for u in s['usage'].values()))+' requests   ·   outside the Go cap'],
            ['Worker model',s.get('pilot',{}).get('model','Per assignment' if 'build' in s else 'No hosted model selected')],
            ['Go estimate (settled calls)',f"${sum(u['cost'] for u in s['usage'].values() if u.get('engine')=='opencode-go' and u['state']=='settled'):.6f}"
             '   ·   per call in the ledger and Worker requests'],
            *([] if s.get('build',{}).get('auto') else
              [['Token allowance left','Allocated on plan approval' if 'build' in s and not s['build']['order']
                else f'{s["remaining"]:,} tokens']]),['Knowledge',f'{len(s["knowledge"])} versions']])

    def checks(self,s,d,y):
        if s.get('pilot') or 'build' in s:
            rows=[[stage,t['path'],t[k]['passed']] for t in s['tasks'].values() for stage,k in
                  [('Proposal','stage_test'),('Saved file','integration_test')] if t.get(k)]
            y=self.table(y,'Assignment checks',['STAGE','FILE','PASSED'],[.3,.45,.25],rows)
        report=s.get('suite_run') or {}
        current=report.get('revision')==digest(s['snapshot'])
        rows=[[r['name'],r['path'],('Pass',GREEN) if r['ok'] else ('Fail',RED),r.get('passed',0)]
              for r in report.get('checks',[])]
        y=self.table(y,'Project checks'+('   ·   older revision' if report and not current else ''),
                     ['CHECK','FILE','RESULT','ASSERTIONS'],[.36,.32,.15,.17],rows)
        rows=[[slot['task'],slot['id'],slot['head'][:10],slot['status'],slot.get('error') or '—']
              for slot in s.get('worktrees',{}).values()]
        y=self.table(y,'Detached worktrees',['TASK','SLOT','COMMIT','STATE','ERROR'],[.21,.26,.17,.16,.2],rows)
        rows=[[a['task'],a['scope'],a['decision'],'Yes' if a['consumed'] else 'No',k[:12]]
              for k,a in s['approvals'].items()]
        return self.table(y,'Approval history',['TASK','SCOPE','DECISION','USED','OPERATION'],[.2,.27,.18,.13,.22],rows)

    def copy_text(self,text):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.footer.config(text='Copied to clipboard',fg=GREEN)

    def guide(self,s,y):
        valid=(self.home/self.project/'claude.json').is_file()
        if not valid:
            self.text(28,y,'Select first-claude or use New Claude Project.cmd for a new empty folder.',15,AMBER)
            return y+50
        folder=s['binding']['repo']
        from .bridge import retryable,go_available
        multi='build' in s
        if multi and s['build'].get('auto'):
            return self.lead_guide(s,folder,y)
        retry=not multi and retryable(s)
        go=not multi and go_available(s)
        if multi and s['build']['order']:
            rows=[[s['tasks'][k]['path'],s['tasks'][k].get('chosen','Local assembly'),
                   s['tasks'][k]['status'],s['tasks'][k].get('retry_reason') or s['tasks'][k].get('why','No model call')] for k in s['build']['order']]
            y=self.table(y,'Assignment plan',['FILE','MODEL','STATUS','REASON'],[.18,.26,.16,.40],rows)
            done=all(r[2]=='verified' for r in rows)
            note='All files verified. Open index.html to play.' if done and s['build']['kind']=='game' else (
                'All files verified.' if done else 'Follow progress in Claude. Each send and write requires local approval.')
            from .build import recovery
            route=recovery(s)
            if route:
                note=f"Ask Opus to retry {route['path']} with {route['recommended']}. Local approval required."
            self.text(28,y,note,15,GREEN if done else GREY)
            return y+48
        if s.get('pilot') and not multi and not (retry or go):
            self.text(28,y,'No new request available. Check Resources and Verification for the latest result.',15,AMBER)
            return y+50
        self.text(28,y,'OpenCode Go Plus   /   Opus selects a model for each assignment' if multi else
                  'OpenCode Go Plus   /   DeepSeek V4.1 Flash' if go else
                  'Retry the saved assignment' if retry else 'Start in the Claude Windows app',18,WHITE,True)
        y+=42
        for title,desc,button,value in [
            ('01    Open a local Code session','Choose the existing folder below. Use the main checkout, without a new worktree.','Copy folder',folder),
            ('02    Select Opus and review the Formics connection','Trust only the prepared folder. Review the project MCP server named hads. Keep normal permissions.',None,None),
            ('03    Describe your game','Tell Opus the goal in your own words. Here is an optional example.','Copy prompt',
             'Build a night-sky arcade game. Move a glider with the arrow keys, catch stars and dodge meteors. Show my score and give me three lives.') if multi else
            ('03    Request a paid attempt','Use a fresh local Code session. Never paste the key into Claude.','Copy prompt',
             'Check hads_status. If go_available is true, call hads_go once with no arguments for the saved clamp.py assignment. Then stop.') if go else
            ('03    Ask for one retry','Start a fresh local Code session in the same folder to load the updated tools.','Copy prompt',
             'Check hads_status. If retry_available is true, call hads_retry once with no arguments for the saved assignment. Then stop.') if retry else
            ('03    Describe your goal in Claude','Choose one small Python function, JSON object or text file. Here is a first test.','Copy prompt',EXAMPLE),
            ('04    Review the plan and each assignment','Approve each Go request and file separately. Formics builds index.html locally. Open it to play.',None,None) if multi else
            ('04    Enter the key only in Formics','Review the paid request, then enter your key in the masked Go Plus window. Saving the file needs separate approval.',None,None) if go else
            ('04    Review before sending and saving','Formics asks separately before the hosted request and the file write. You can decline either one.',None,None)]:
            h=124 if value else 86
            self.rect(28,y,self.w,h)
            self.text(46,y+12,title,16,GREEN,True)
            self.text(46,y+42,desc,14,GREY,width=self.w-38)
            if value:
                self.c.create_text(46,y+72,anchor='nw',text=value,width=(self.w-205)*self.S,fill=WHITE,font=font(13))
                x=28+self.w-154
                box=self.rect(x,y+71,135,34,LINE,'')
                label=self.text(x+67,y+88,button,13,WHITE,True,'center')
                for item in (box,label):
                    self.link(item,lambda v=value:self.copy_text(v))
            y+=h+10
        return y+14

    def copy_row(self,y,title,desc,value,button='Copy'):
        """A card with a value and a copy button. Returns the next y."""
        body=self.c.create_text(46,y+72,anchor='nw',text=value,width=(self.w-205)*self.S,fill=WHITE,font=font(13))
        box=self.c.bbox(body)
        h=max(124,int(72+(box[3]-box[1])/self.S+18))
        back=self.rect(28,y,self.w,h)
        self.c.tag_lower(back)
        self.text(46,y+12,title,16,GREEN,True)
        self.text(46,y+42,desc,14,GREY,width=self.w-38)
        x=28+self.w-154
        box=self.rect(x,y+71,135,34,LINE,'')
        label=self.text(x+67,y+88,button,13,WHITE,True,'center')
        for item in (box,label):
            self.link(item,lambda v=value:self.copy_text(v))
        return y+h+10

    def lead_guide(self,s,folder,y):
        """Model-agnostic start page. Any MCP-capable coding host can act as the lead."""
        import json
        from .reviews import pending
        self.text(28,y,'One lead model   /   Formics runs the workers',18,WHITE,True)
        from .linked_ui import LinkedProjects
        self.link(self.text(self.w+26,y+4,'Linked projects  ›',15,GREEN,True,'ne'),lambda:LinkedProjects(self))
        y+=40
        handoff=s['build'].get('handoff') or {}
        run=handoff.get('run') or s['build'].get('run')
        if handoff or run:
            rows=[['Summary',handoff.get('summary') or '—'],['How to run or test',run or 'Not provided yet'],
                  ['Updated',time.strftime('%Y-%m-%d %H:%M',time.localtime(handoff['updated'])) if handoff.get('updated') else 'With the plan']]
            y=self.table(y,'From the lead',['ITEM','DETAIL'],[.22,.78],rows)
            self.text(28,y-10,'Formics does not execute these steps. Use Open project folder and run them yourself if you agree.',13,GREY)
            y+=26
        try:
            server=json.loads((Path(folder)/'.mcp.json').read_text(encoding='utf8'))['mcpServers']['hads']
            command=' '.join([f'"{server["command"]}"']+[f'"{a}"' if ' ' in a else a for a in server['args']])
        except (OSError,ValueError,KeyError,TypeError):
            command='(.mcp.json missing or changed)'
        y=self.copy_row(y,'01    Open the project folder in your coding host',
                        'Open the folder in Codex or Claude Code. Review the project MCP configuration before trusting it.',folder,'Copy folder')
        y=self.copy_row(y,'02    Connect the lead to Formics over MCP',
                        'New projects include both configs. For older folders or other hosts, add this stdio command as hads.',command,'Copy command')
        y=self.table(y,'Project workflow',['STEP','ACTION'],[.22,.78],[
            ['Before planning','Set the spending limit and what needs your OK in Settings.'],
            ['Design','Talk the project through with your lead. It records agreed sections with hads_design_propose. Approve or comment in Design.'],
            ['Baseline','When the design is ready the lead asks for a baseline. Approving it in Design unlocks building.'],
            ['Lead','Plan assignments with design references. Use hads_run for OpenCode Go workers.'],
            ['Subscription','Plan with codex or claude, then use hads_worker for one ready task. Review the request and file.'],
            ['Checks','The lead sets required text and optional per-file checks. Formics also checks syntax and links by file type.'],
            ['Human decisions',f'{len(pending(s))} pending. Use Reviews, then ask the lead to resume paused work.'],
            ['Finish','Ask the lead to call hads_handoff with a summary and how to run the result. It appears here.']])
        return y

    def draw(self):
        """Draw the page. A page measures itself while it is built, and that can ask for another drawing: it has to wait, or the
        page is built twice and the first copy stays on top for good."""
        if self.drawing:
            self.draw_again=True
            return
        self.drawing,self.draw_again=True,False
        try:
            self.draw_now()
        finally:
            self.drawing=False
        if self.draw_again:
            self.draw_again=False
            self.root.after(20,lambda:self.root.winfo_exists() and self.draw())

    def draw_now(self):
        self.w=max(530,self.c.winfo_width()/self.S-56)
        self.bottom=0
        if self.page=='Home' and self.data and not self.data['state'].get('build',{}).get('auto'):
            self.page='Overview'          # supervised projects have no Home page of their own
        self.c.delete('all')
        self.draw_side()
        self.draw_nav()
        words,shade=run_words(self.data['state'],self.waiting()) if self.data else ('',GREY)
        if words=='Running':
            from . import pace
            began=self.data['state'].get('build',{}).get('auto',{}).get('run',{}).get('started')
            words+=' · '+pace.words(max(0,time.time()-began)) if began else ''
        self.run_label.config(text='\u25cf  View held' if self.hold else words and '\u25cf  '+words,fg=GREY if self.hold else shade)
        state=self.data['state'] if self.data else {}
        enabled=bool(state.get('player'))
        if enabled:
            if not self.play_button.winfo_manager():
                self.play_button.pack(side='left',padx=14)
            busy=state['playback']['state'] in play.BUSY
            starting=self.project in self.launchers and not busy
            self.play_button.config(text='Game active' if busy else 'Starting…' if starting else 'Build & Play',
                state='disabled' if busy or starting or self.hold or self.problem or state['owner'] else 'normal')
        else:
            self.play_button.pack_forget()
        if self.panel and (self.panel.key!=(self.project,self.page) or not state):
            self.panel.destroy()
            self.panel=None
        foot=self.problem or ('View held' if self.hold else 'Updated '+self.stamp+'   ·   Refresh every 2.5 s')
        if state and not Path(state['binding']['repo']).is_dir():
            foot='Project folder missing · Saved snapshot only · Select another project above'
        self.footer.config(text=foot+'       |       '+self.machine+'       |       Formics '+VERSION,fg=AMBER if self.problem or self.hold else GREY)
        if not self.data:
            self.text(28,36,self.problem or 'Reading project…',16,AMBER)
            self.c.scale('all',0,0,self.S,self.S)
            return
        d=self.data
        s=d['state']
        if self.page in PANELS or self.page in WORK and s.get('build',{}).get('auto'):
            from .panels import Panel
            try:
                if not self.panel:
                    self.panel=Panel(self,s)
                    self.panel.place(relwidth=1,relheight=1)
                self.panel.refresh(s)
            except Exception as exc:
                # A partially built Frame must never cover subsequent canvas pages.
                for child in self.c.winfo_children():
                    if isinstance(child,Panel):
                        child.destroy()
                self.panel=None
                self.text(28,36,f'{self.page} unavailable ({type(exc).__name__}). Select another project or press F5.',16,AMBER)
                self.c.scale('all',0,0,self.S,self.S)
            return
        self.text(28,17,s['name'],24,WHITE,True,width=self.w-210)
        self.text(28,53,s['goal'],14,GREY,width=self.w-170)
        self.text(self.w+26,25,'●  '+s['mode'].upper(),14,AMBER if s['mode']=='paused' else GREEN,True,'ne')
        y=91
        if enabled:
            runtime=s['playback']
            phase=runtime['state']
            self.rect(28,y,self.w,62)
            self.text(44,y+9,'PLAY   /   '+phase.upper()+'     '+runtime.get('recovery',''),13,
                      RED if phase=='failed' else GREEN,True)
            self.text(44,y+33,runtime['message'],14,WHITE,width=self.w-36)
            y+=76
        auto=s.get('build',{}).get('auto')
        if auto and self.page=='Overview':
            y=self.autonomy(s,y)
        if s.get('pilot') and self.page in ('Overview','Resources','Tasks','Lead') and not auto:
            y=self.table(y,'Worker attempts' if auto else 'Supervised worker',['FILE' if 'build' in s else 'TRY','STAGE','ELAPSED / LIMIT','CLIENT DETAILS'],
                         [.15,.25,.18,.42],worker_rows(s,time.time()))
        if self.page=='Lead':
            y=self.guide(s,y)
        elif self.page=='Overview':
            y=self.overview(s,d,y)
        elif self.page=='Tasks':
            x=28
            for label in ['All','running','ready','waiting','blocked','verified','failed','cancelled']:
                item=self.text(x,y,label.title(),13,GREEN if label==self.filter else GREY,True)
                self.link(item,lambda v=label:self.goto('Tasks',filter_name=v))
                x=self.right(item)+23
            from .file_map import open_map
            link=self.text(28,y+32,'Browse hierarchy and file relationships  ›',15,GREEN,True)
            self.link(link,lambda:open_map(self,self.focus))
            from .operator_views import open_tasks_tree
            link=self.text(28,y+60,'Open tasks tree · hierarchy, filters · operator close-out note  ›',15,GREEN,True)
            self.link(link,lambda:open_tasks_tree(self,focus=self.focus))
            y=self.details(s,y+95)
            y=self.tasks(s,y,'Assignments    ·    Select a row for details')
        elif self.page=='Resources':
            y=self.resources(s,d,y)
        elif self.page=='Console':
            y=self.console(s,y)
        elif self.page=='Verification':
            y=self.checks(s,d,y)
        else:
            y=self.activity(d,y)
        height=self.c.winfo_height()/self.S
        self.bottom=max(0,y-height+8)
        self.offset=min(self.bottom,self.offset)
        self.c.move('all',0,-self.offset)
        if self.S!=1:
            self.c.scale('all',0,0,self.S,self.S)
        self.c.addtag_all('page')
        self.scrollbar()


    def autonomy(self,s,y):
        from .auto import limits,spent,active_count
        from .adopt import written
        L=limits(s)
        run=s['build']['auto']['run']
        money=spent(s)
        cards=[('CAP USED + HOLDS',f'${money:.4f}',f"of ${L['spend_cap']:.2f} cap",AMBER if money>.8*L['spend_cap'] else GREEN,
                money/L['spend_cap'] if L['spend_cap'] else 1),
               ('ACTIVE AGENTS',f"{active_count(s)} / {L['concurrency']}",f"{max(0,L['concurrency']-active_count(s))} slots free",BLUE,min(1,active_count(s)/L['concurrency'])),
               ('PLANNED FILES',f"{written(s)} / {L['max_files']}",f"budget incl. helpers   ·   depth {L['depth']}",LILAC,
                written(s)/max(1,L['max_files'])),
               ('RUN',run['state'].upper(),run.get('reason') or ('auto-write on' if L['auto_writes'] else 'files need review'),
                GREEN if run['state'] in ('running','done') else AMBER,None)]
        w=(self.w-36)/4
        for i,(label,value,desc,color,ratio) in enumerate(cards):
            self.card(28+i*(w+12),y,w,label,value,desc,color,ratio)
        from .profiles import current
        cfg=current(s)
        hint=('' if cfg['name']=='General' else cfg['name']+'   ·   ')+'Routing: '+cfg['routing']+'   ·   Review staged work in Reviews. Configure limits in Settings.'
        if s.get('rust_gate'):
            gate=s['rust_gate']
            hint=(f"Rust object check   {gate['errors']} errors   {gate['warnings']} warnings   "
                  f"{len(gate['assignments'])} files   {gate.get('current','')}   "
                  +('Native launch tracked separately' if s.get('player') else 'No link or play test'))
        self.text(28,y+116,hint,13,GREY,width=self.w)
        y+=146
        from . import receipts
        if s.get('decision_receipts'):
            ev=self.receipt_events(s)
            pending=receipts.pending(s,ev)
            rows=receipts.reconcile(s,ev)
            if rows:
                r=rows[-1]
                self.text(28,y,f"Decision #{r['seq']} · {r['kind']} · {r['decision']} · Resume: {r['outcome'] or 'not confirmed'}"
                               +(' · '+r['headline'] if r['status'] in ('pending','held') else ''),
                         14,AMBER if r['status']=='pending' else WHITE,width=self.w)
                y+=28
            for r in pending[-2:]:
                self.text(28,y,'Resume not confirmed after '+str(r['kind']).removesuffix(' decision')+' decision #'+str(r['seq'])+' · '+str(r.get('next') or ''),
                          13,AMBER,width=self.w)
                y+=24
                self.link(self.text(28,y,'Recheck resume through the run gates  ›',15,GREEN,True),
                          lambda rid=r['id'],exp=r['expected']: self.recheck_resume(s,rid,exp))
                y+=32
        action=self.run_action(s)
        run=s['build']['auto']['run']
        if run.get('client_pause') and not (run.get('pending_only') or run.get('only')):
            self.text(28,y,'Work is paused. Under Work, pick one file and use Try this file now to test the connection.',14,AMBER)
            y+=33
        elif action:
            self.link(self.text(28,y,action[0]+'  ›',15,GREEN,True),action[1])
            y+=33
        return y

    def run_action(self,s):
        """(caption, callback) for the one thing the operator can do about the run now, or None."""
        from .run_scope import expired
        run=s['build']['auto']['run']
        if s.get('rust_gate'):
            return None
        if expired(s,time.time()):
            return 'Recover interrupted run without retrying',lambda:self.recover_run(s)
        only=run.get('pending_only') or run.get('only')
        if s['owner'] or not s['tasks'] or run['state'] not in ('stopped','idle','failed') or run.get('client_pause') and not only:
            return None
        return ('Preview one attempt · '+only if only else 'Review and resume ready work'),lambda:self.resume_run(s,only)

    def recover_run(self,s):
        from .store import Store
        from .run_scope import pause_expired
        if messagebox.askyesno('Recover expired run?', 'Release expired ownership and mark unfinished attempts as interrupted? Holds remain. No calls start.',parent=self.root):
            try:
                pause_expired(Store(self.project,self.home),s)
                self.fetch()
            except (ValueError,OSError) as exc:
                messagebox.showerror('Cannot recover',str(exc)[:240],parent=self.root)

    def recheck_resume(self,s,rid,expected):
        from . import receipts
        from .store import Store
        from .claude_project import check_project
        try:
            store=Store(self.project,self.home)
            now=check_project(store,s['id'],Path(s['binding']['repo']))
            if now['cursor']!=s['cursor']:
                raise ValueError('Project changed. Refresh before rechecking.')
            if not messagebox.askyesno('Recheck resume outcome?','Re-run the existing resume gates once and record the observed outcome for this decision? No other work is retried.',parent=self.root):
                return
            out=receipts.recheck(store,rid,expected)
            self.fetch()
            messagebox.showinfo('Resume recheck','Recorded: '+str(out.get('outcome') or '')[:200]+' · '+str(out.get('next') or '')[:200],parent=self.root)
        except (ValueError,OSError) as exc:
            messagebox.showerror('Resume recheck unavailable',str(exc)[:250],parent=self.root)

    def resume_run(self,s,only=None):
        from . import auto
        from .store import Store
        from .claude_project import check_project
        from .run_scope import inspect_task
        try:
            store=Store(self.project,self.home)
            repo=Path(s['binding']['repo'])
            now=check_project(store,s['id'],repo)
            if now['cursor']!=s['cursor']:
                raise ValueError('Project changed. Refresh before starting.')
            note,retries=auto.start_check(now,repo)
            if note:
                messagebox.showinfo('Paused',note,parent=self.root)
                return
            run=now['build']['auto']['run']
            target=run.get('pending_only') or run.get('only')
            if target and target!=only:
                raise ValueError('Pending isolated work: '+target)
            if not only and run.get('client_pause'):
                raise ValueError('Select one diagnostic task first.')
            if only:
                info=inspect_task(now,only,auto.limits(now))
                draft=auto.draft(store,now,now['tasks'][only],repo,0)
                retries=[only] if only in retries else []
                text=(f"One attempt for {info['path']} with {draft['model']}. "
                      f"Reservation USD {draft['estimate']['usd']:.6f}. No other tasks will start.")
            else:
                text=f"Resume all ready work including {len(retries)} retries, planning, questions and assets."
            if messagebox.askyesno('Start worker requests?',text+' Requests can incur costs under project limits.',parent=self.root):
                auto.launch(store,s['id'],repo,now,retries,only=only)
                self.fetch()
        except (ValueError,OSError) as exc:
            messagebox.showerror('Run unavailable',str(exc)[:250],parent=self.root)

    def console(self,s,y):
        """Exact prompts Formics sent to workers. Stored privately in the project state folder."""
        rows=[]
        calls=sorted(s['usage'].items(),key=lambda kv:kv[1].get('started') or kv[1].get('deadline',0),reverse=True)
        for k,u in calls:
            t=s['tasks'].get(u['task'],{})
            when=time.strftime('%H:%M:%S',time.localtime(u['started'])) if u.get('started') else '—'
            rows.append([k[:8],when,t.get('path','—'),u['model'],u.get('phase') or u['state'],
                         f"{u.get('prompt_bytes',0):,} B" if u.get('prompt') else 'not recorded'])
        focus=next((k for k,_ in calls if self.focus and k.startswith(self.focus)),None)
        if focus:
            u=s['usage'][focus]
            self.text(28,y,'Call '+focus[:8]+'    ·    Esc or another tab to close',17,WHITE,True)
            y+=34
            program=u['engine'] if u.get('engine') in ('codex','claude') else 'opencode'
            lines=['$ '+program+' '+' '.join(u.get('argv') or ['(arguments not recorded)']),
                   'SYSTEM: '+(u.get('system') or '(not recorded)'),'USER PROMPT:']
            body=self.prompt_text(s,u)
            lines+=body.splitlines() or ['']
            wrapped=[line[n:n+150] for line in lines for n in range(0,max(1,len(line)),150)]
            first,last,y=self.pager(y,'prompt',len(wrapped),PROMPT_LINES,'lines')
            for line in wrapped[first:last]:
                self.c.create_text(36,y,text=line,anchor='nw',fill=theme.SUBTLE,font=font(12,family='Consolas'))
                y+=17
            y+=20
        return self.table(y,'Worker requests    ·    Select a row to see the exact prompt',
                          ['CALL','STARTED','FILE','MODEL','STAGE','PROMPT'],[.11,.1,.27,.18,.2,.14],rows,True,'Console')

    def prompt_text(self,s,u):
        from .store import path_for
        if u.get('prompt'):
            p=path_for(s['name'],self.home)/'objects'/u['prompt']
            try:
                raw=p.read_bytes()
                if digest(raw)==u['prompt']:
                    return raw.decode('utf8','replace')
                return '(prompt object failed its integrity check)'
            except OSError:
                return '(prompt object missing)'
        t=s['tasks'].get(u['task'],{})
        if 'build' in s and t.get('prompt_hash'):
            from .build import message
            text=message(t)
            if digest(text)==t['prompt_hash']:
                return '(Reconstructed. Matches the stored prompt hash for the latest attempt.)\n'+text
        return 'The message was not kept for this request.'


def launch(home,project,page=None):
    dpi.enable()
    root=tk.Tk()
    root.withdraw()              # shown once it is in its place, so it never flashes on another screen
    theme.install(root)
    place=window_place.load(Path(home))
    if place:
        root.geometry('+'+place[0].split('+',1)[1])
        root.update_idletasks()  # text is sized for the screen the window is on
    app=Monitor(root,home,project)
    if place:
        root.geometry(place[0])
    root.protocol('WM_DELETE_WINDOW',app.quit)
    root.deiconify()
    if place and place[1]:
        root.state('zoomed')
    if page in PAGES:
        app.goto(page)
    root.mainloop()
