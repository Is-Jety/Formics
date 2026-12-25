"""The Home page: what needs the operator, how the project is going, and what happened last."""
import tkinter as tk
from pathlib import PurePosixPath

from . import attention, godot, linked_ui, outside, reviews, stages, stages_ui, tracks, tryout
from .adopt import work
from .dpi import font, px
from .review_ui import Detail, Rows, entries
from .theme import ACCENT, BG, EMPHASIS, GREY, PANEL, RED, SUBTLE, TEXT, steady

# What each kind of waiting decision is called, and where its button leads.
KINDS = {'design': ('Change to the design', 'Design'), 'baseline': ('Approve the design for building', 'Design'),
         'amendment': ('Change to the plan', 'Design'), 'capability': ('Tool request', 'Tools'), 'tool': ('Tool request', 'Tools'),
         'media-request': ('Media request', 'Media requests'), 'question': ('Question from a worker', 'Questions'),
         'step': ('A step to look at', 'Home'), 'involved': ('Your first choice', 'Home'),
         'linked': ('A linked project needs you', 'Home'), 'outside': ('Files changed outside Formics', 'Home'), 'run': ('Work stopped', 'Lead'), 'resume': ('Work may not have continued', 'Overview')}
SHOWN = 5            # kinds of work on Home
BADGES = {'design': 'design', 'baseline': 'design', 'amendment': 'plan', 'capability': 'tool', 'tool': 'tool',
          'media-request': 'media', 'question': '?', 'step': 'try', 'involved': '?', 'run': '!', 'resume': '!'}


def waiting(s, events=None, linked=(), found=None):
    """Rows for every decision the operator owns: files and media first, then the rest."""
    files = entries(s)[0]
    asks = stages.waiting(s)
    first = [dict(id='involved', key='', title='How involved do you want to be?', detail='One choice, before you start', kind='involved', badge=BADGES['involved'])] if stages.choice_open(s) else []
    first += [dict(id='step:'+k, key=k, step=k, ask=a, title=stages.STEPS[k][0], detail=stages.STEPS[k][3], kind='step', badge='try' if stages.playable(k) else 'idea') for k, a in asks.items()]
    if found:
        title, text = outside.words(found)
        text = ', '.join(r['path'] for r in found['files']) or text
        first.append(dict(id='outside', key=found['state'], title=title, detail=text, kind='outside', badge='!', found=found))
    rows = first+[dict(r, title=r.get('title') or PurePosixPath(r['path']).name, detail=r['kind']+(' · '+r['by'] if r['by'] else ''), decide=True) for r in files]
    for x in attention.items(s, events=events):
        if x['kind'] in KINDS and x['kind'] != 'step':
            what, _ = KINDS[x['kind']]
            text = x['text'].partition(' · ')[2] if x['kind'] in ('design', 'amendment', 'run') else x['text']
            rows.append(dict(id=x['kind']+':'+str(x['id']), key=x['id'], title=what, detail=text, kind=x['kind'], badge=BADGES[x['kind']]))
    return rows+linked_ui.needs(linked)


def progress(s):
    """(done, planned, being made, [paths with a problem]) for files still in the plan."""
    tasks = [t for t in work(s).values() if t['status'] != 'cancelled']        # taken files nobody changed are not work
    held = {r['task'] for r in reviews.pending(s).values()}
    return (sum(t['status'] == 'verified' for t in tasks), len(tasks), sum(t['status'] in ('running', 'validating') for t in tasks),
            [t['path'] for t in tasks if t['status'] == 'failed' or t['status'] == 'blocked' and t['id'] not in held])


def run_words(s):
    """One plain sentence about the current run."""
    run = s['build']['auto']['run']
    done, planned, active, _ = progress(s)
    if run['state'] in ('running', 'starting'):
        return 'Stopping after the current requests.' if run.get('stop') else f"Working now. {active} worker{'s' if active != 1 else ''} busy."
    if not planned:
        return 'Nothing is planned yet. Tell your lead what you want to build.'
    if done == planned:
        from .review_policy import look_again
        again = [PurePosixPath(t['path']).name for t in look_again(s)]
        return 'All planned files are done.'+(f" Worth a look, they took several tries: {', '.join(again[:3])}{' and more' if len(again) > 3 else ''}." if again else '')
    if run['state'] == 'failed':
        return 'The run could not start. '+str(run.get('reason') or '')[:160]
    return 'Work is paused.'


def recent(events, keep=4):
    """The newest events, with repeats of the same thing folded into one line."""
    out = []
    for _, when, _, words in events:
        if out and out[-1][1] == words:
            out[-1][2] += 1
        elif len(out) == keep:
            break
        else:
            out.append([when, words, 1])
    return [(when, words+(f'  ({n} times)' if n > 1 else '')) for when, words, n in out]


class Home(tk.Frame):
    def __init__(self, panel):
        super().__init__(panel, bg=BG)
        self.panel, self.app = panel, panel.app
        self.selected, self.rows, self.shown = None, {}, None
        self.side = tk.Frame(self, bg=PANEL, width=px(356))
        self.side.pack(side='right', fill='y', padx=(px(14), 0))
        self.side.pack_propagate(False)
        self.detail = Detail(self.side, panel, compact=True)
        self.other = tk.Frame(self.side, bg=PANEL, padx=px(18), pady=px(14))
        head = tk.Frame(self, bg=BG)
        head.pack(fill='x', pady=(px(2), px(8)))
        self.title = tk.Label(head, bg=BG, fg=EMPHASIS, font=font(21, True), anchor='w')
        self.title.pack(side='left')
        self.steps = stages_ui.Line(self, head, lambda: self.app.goto('Settings', 'involved'))
        self.steps.pack(fill='x', pady=(0, px(6)))
        self.lower = tk.Frame(self, bg=BG)
        self.lower.pack(side='bottom', fill='x')
        self.list = Rows(self, panel.store, self.select)
        self.list.pack(fill='both', expand=True)
        self.news = None
        self.bind('<Configure>', steady(self, self.room))

    def room(self):
        """In a low window the latest events make room for what needs you."""
        if self.news:
            self.news.pack_forget() if self.winfo_height() < px(500) else self.news.pack(fill='x')

    def show(self, s, d):
        rows = waiting(s, self.app.receipt_events(s) if s.get('decision_receipts') else None, d.get('linked'), self.app.changed_outside())
        self.rows = {r['id']: r for r in rows}
        if self.selected not in self.rows:
            self.selected = rows[0]['id'] if rows else None
        n = len(rows)
        self.title.configure(text='Nothing needs you right now' if not n else '1 thing needs you' if n == 1 else f'{n} things need you')
        self.list.fill([('', rows, 'Decisions show up here when work is ready for you.')], self.selected)
        self.steps.show(s)
        self.status(s, d)
        self.clocks(s, d.get('linked') or [])
        self.beside()
        self.panel.note.configure(text=getattr(self.panel, 'said', ''))

    def select(self, ident):
        self.selected = ident
        self.panel.said = ''
        self.panel.note.configure(text='')
        self.list.mark(ident)
        self.beside()

    # ---- the panel on the right
    def beside(self):
        row = self.rows.get(self.selected)
        use = self.detail if row and row.get('decide') else self.other
        for w in (self.detail, self.other):
            if w is not use:
                w.pack_forget()
        use.pack(fill='both', expand=True)
        if use is self.detail:
            return self.detail.show(row)
        key = row and (row['id'], row['detail'], stages.ticket(row['ask']) if row.get('ask') else None)
        if key == getattr(self, 'beside_key', 0):
            return
        self.beside_key = key
        for child in self.other.winfo_children():
            child.destroy()
        def line(text, fg=SUBTLE, size=14, bold=False, gap=0):
            tk.Label(self.other, text=text, bg=PANEL, fg=fg, font=font(size, bold), wraplength=px(315), justify='left',
                     anchor='w').pack(fill='x', pady=(px(gap), 0))
        if not row:
            line('You are all caught up', EMPHASIS, 18, True)
            line('Formics carries on by itself while a run is active. Your lead can tell you what comes next.', gap=6)
            return
        if row['kind'] == 'step':
            return stages_ui.step(self, self.other, row)
        if row['kind'] == 'involved':
            return stages_ui.choice(self, self.other)
        what, place = KINDS[row['kind']]
        line(row['title'] if row['kind'] == 'outside' else what, EMPHASIS, 18, True)
        line(outside.words(row['found'])[1] if row['kind'] == 'outside' else row['detail'], gap=6)
        from .panels import button
        if row['kind'] == 'outside':
            line('Work waits until you say that this is right. If it is not, put the files back in the program that changed them.', gap=12)
            button(self.other, 'Go on with these files', lambda: self.accept(row['key']), True).pack(anchor='w', pady=(px(16), 0))
            return
        if row['kind'] == 'linked':
            button(self.other, 'Open this project', lambda: linked_ui.open_project(self.app, row['link']), True).pack(anchor='w', pady=(px(16), 0))
            return
        name = {'Overview': 'Open run details', 'Lead': 'Open Lead'}.get(place, 'Open '+place.lower() if ' ' in place or place == 'Questions' else 'Open in '+place)
        button(self.other, name, lambda: self.leave(row, place), True).pack(anchor='w', pady=(px(16), 0))

    def leave(self, row, place):
        """Go where this decision is made, with the item already selected."""
        if place in ('Media requests', 'Questions'):
            import importlib
            module, cls = attention.WINDOWS[row['kind']]
            return getattr(importlib.import_module('hads.'+module), cls)(self.panel)
        app = self.app
        app.goto(place)
        if app.page == place and place in ('Design', 'Tools') and app.panel:
            app.panel.pick_waiting(row['kind'], row['key'])

    def accept(self, state):
        """Files that someone changed outside Formics count from now on."""
        try:
            outside.accept(self.panel.store, state)
            self.panel.said = 'Accepted. Your lead is told which files changed.'
        except (ValueError, OSError) as exc:
            self.panel.said = 'Not accepted. '+str(exc)[:300]
        self.app.outside = dict(self.app.outside, at=0, cursor=-1, found=None)
        self.app.fetch()

    def make_program(self):
        """The finished game in a folder of its own, beside the window: packing takes some seconds."""
        import os
        import threading
        app, store, project = self.app, self.panel.store, self.app.project
        if project in getattr(app, 'packing', set()):
            return
        app.packing = getattr(app, 'packing', set()) | {project}
        out = []
        def work():
            try:
                out.append(godot.program(store, store.read()))
            except Exception as exc:
                out.append(str(exc)[:240] if isinstance(exc, ValueError) else 'Something went wrong while packing: '+type(exc).__name__)
        def look():
            if not app.root.winfo_exists():
                return
            if not out:
                app.root.after(200, look)
                return
            app.packing.discard(project)
            made = not isinstance(out[0], str)
            said = f'Ready: {out[0]}. It starts with a double click and does not need Formics. Keep the files of the folder together.' if made else 'Not made. '+out[0]
            if app.project == project and app.panel:
                app.panel.said = said
                app.panel.note.configure(text=said)
            if made and os.name == 'nt':
                os.startfile(out[0].parent)
        self.panel.said = 'Packing the game. That takes some seconds.'
        self.panel.note.configure(text=self.panel.said)
        threading.Thread(target=work, daemon=True).start()
        app.root.after(200, look)

    def try_it(self):
        try:
            self.panel.said = tryout.open_page(self.panel.store, self.panel.store.read())
        except (ValueError, OSError) as exc:
            self.panel.said = 'Not opened. '+str(exc)[:200]
        self.panel.note.configure(text=self.panel.said)

    def clocks(self, s, others=()):
        """Each kind of work with its progress and what runs right now, then each linked project. One kind that is not running says nothing new."""
        rows = tracks.rows(s)
        if len(rows) < 2 and not any(r['running'] for r in rows):
            rows = []
        shown = rows if len(rows) <= SHOWN else sorted(rows, key=lambda r: not r['running'])[:SHOWN]
        lines = [(r['name'], *tracks.words(r), any(x['slow'] for x in r['running'])) for r in rows if r in shown]
        if len(rows) > len(shown):
            lines.append(('', f'and {len(rows)-len(shown)} more', '', False))
        own = len(lines)
        lines += [(r['name'], *linked_ui.words(r)) for r in others]
        if lines == self.paced:
            return
        self.paced = lines
        for child in self.pace.winfo_children():
            child.destroy()
        grid = tk.Frame(self.pace, bg=BG)
        grid.pack(fill='x', pady=(0, px(6)))
        grid.columnconfigure(2, weight=1)
        for n, (kind, state, now, slow) in enumerate(lines):
            for c, (text, fg, bold) in enumerate(((kind[:24], TEXT, True), (state, GREY, False), (now, ACCENT if slow else SUBTLE, False))):
                w = tk.Label(grid, text=text, bg=BG, fg=fg, font=font(13, bold), anchor='w')
                w.grid(row=n, column=c, sticky='w', padx=(0, px(20)), pady=px(2))
                w.help_card = 'Kinds of work' if n < own else 'Linked project'
                if n >= own:
                    w.configure(cursor='hand2')
                    w.bind('<Button-1>', lambda _: linked_ui.LinkedProjects(self.app))
        if not lines:
            tk.Frame(self.pace, bg=BG, height=1).pack()              # an empty frame would keep its old height

    # ---- how it is going
    def status(self, s, d):
        from .accounting import spent
        from .auto import limits
        done, planned, active, trouble = progress(s)
        action = self.app.run_action(s)
        latest = recent(d['events'])
        asked = any(stages.playable(k) for k in stages.waiting(s))          # the step has its own button
        playable = not asked and done == planned and planned and not self.panel.readonly and tryout.page(s)
        finished = done == planned and planned and not self.panel.readonly and godot.is_godot(s)
        facts = (done, planned, active, trouble, round(spent(s), 4), limits(s)['spend_cap'], run_words(s), action and action[0], latest, playable, finished)
        if facts == self.shown:
            return
        self.shown = facts
        for child in self.lower.winfo_children():
            child.destroy()
        from .panels import button
        bar = tk.Frame(self.lower, bg=BG)
        bar.pack(fill='x', pady=(px(12), px(10)))
        if action:
            button(bar, action[0], action[1]).pack(side='right')
        if playable:
            button(bar, 'Try it', self.try_it, True).pack(side='right', padx=(0, px(8)))
        if finished:
            button(bar, 'Make it a program', self.make_program).pack(side='right', padx=(0, px(8)))
        sentence = tk.Label(bar, text=run_words(s), bg=BG, fg=TEXT, font=font(15, True), anchor='w', justify='left')
        sentence.pack(side='left', fill='x', expand=True)          # last, so that the buttons keep their room
        sentence.bind('<Configure>', lambda e: sentence.configure(wraplength=max(px(150), e.width-px(12))))
        self.pace, self.paced = tk.Frame(self.lower, bg=BG), None
        self.pace.pack(fill='x')
        cards = tk.Frame(self.lower, bg=BG)
        cards.pack(fill='x')
        for n, (name, value, note, colour) in enumerate((
                ('Progress', f'{done} of {planned} done' if planned else 'Not started', f'{active} being made now' if active else 'Files in the plan', EMPHASIS),
                ('Spent', f'${facts[4]:.2f}', f'Limit is ${facts[5]:.2f}', ACCENT if facts[4] > .8*facts[5] else EMPHASIS),
                ('Problems', f"{len(trouble)} file{'s' if len(trouble) != 1 else ''}" if trouble else 'None',
                 PurePosixPath(trouble[0]).name+(f' and {len(trouble)-1} more' if len(trouble) > 1 else '') if trouble else 'Nothing failed or stuck',
                 RED if trouble else EMPHASIS))):
            cards.columnconfigure(n, weight=1, uniform='card')
            card = tk.Frame(cards, bg=PANEL, padx=px(15), pady=px(11))
            card.grid(row=0, column=n, sticky='nsew', padx=(0 if n == 0 else px(10), 0))
            card.help_card = name
            for text, fg, f in ((name, GREY, font(13)), (value, colour, font(19, True)), (note, GREY, font(13))):
                tk.Label(card, text=text, bg=PANEL, fg=fg, font=f, anchor='w').pack(fill='x')
        self.news = tk.Frame(self.lower, bg=BG)
        tk.Label(self.news, text='Latest', bg=BG, fg=TEXT, font=font(15, True), anchor='w').pack(fill='x', pady=(px(14), px(3)))
        for when, words in latest:
            row = tk.Frame(self.news, bg=BG)
            row.pack(fill='x')
            tk.Label(row, text=when, bg=BG, fg=GREY, font=font(13), width=9, anchor='w').pack(side='left')
            tk.Label(row, text=words[:110], bg=BG, fg=SUBTLE, font=font(13), anchor='w').pack(side='left')
        tk.Frame(self.news, bg=BG, height=px(6)).pack()
        self.room()
