"""The Map page: lead, the ideas in the design, the files that make each one real, and what waits for the operator.

Everything shown is already recorded in the project ledger, and nothing here changes it. Files sit to the
right of what they need, under the idea they build. A finished idea folds its files away by itself. The operator can zoom, move
around and drag boxes; where boxes were put is remembered per project in <state home>/_map.json.

Projects with many parts get the layout of map_tree.py: the lead on top, a card for each team or idea.

With touch_on the same map shows what a change of one thing touches (touch.py): those boxes are lit, the rest is dimmed."""
import base64
import json
import time
from collections import Counter
import tkinter as tk
from pathlib import PurePosixPath
from tkinter import font as tkfont

from . import assets, design, dpi, looks, reviews, touch
from .accounting import usage_usd
from .dpi import font, px
from .graph_view import Viewport, along, levels, snap, spline
from .map_tree import Tree, along_line
from .theme import ACCENT, BG, EMPHASIS, GREY, HEADER, LINE, PANEL, RED, SUBTLE, TEXT

DONE = '#8bbf8b'
STATES = {'you': ('Needs you', ACCENT), 'lead': ('With the lead for review', SUBTLE), 'work': ('Being made', DONE),
          'done': ('Done', DONE), 'bad': ('Failed', RED), 'stuck': ('Blocked', ACCENT), 'idle': ('Not started', '#6c6c6c')}
KIND = {'Pictures': 'png jpg jpeg gif webp svg bmp', 'Sound': 'wav mp3 ogg flac', 'Video': 'mp4 webm mov',
        'Documents': 'md txt pdf', 'Data': 'json csv yaml yml toml', '3D models': 'glb gltf obj fbx blend'}
SHOWN = 30          # files drawn per open group
UNFOLDED = 14       # projects up to this size start with every group open
PLACES = '_map.json'
TIES = 'Ties it together'
WHOLE = ('VISION', 'PILLARS', 'SCOPE', 'TOOLCHAIN', 'OPEN-QUESTIONS', 'GLOSSARY')      # sections about the whole project
FAINT, IDEA = '#454545', '#3d3d4a'
LIT = {2: '#7fb2e5', 1: '#4f7299'}          # what a change touches: directly, and further on
DIM = dict(box='#202020', title='#242424', line='#2c2c2c', text='#5a5a5a')
WIDE, STEP, GAP = 172, 222, 16      # box width, column distance and row gap, in 96-DPI units


def kind_of(path):
    ext = PurePosixPath(path or '').suffix.lower().strip('.')
    return next((name for name, exts in KIND.items() if ext in exts.split()), 'Code' if ext else 'Other')


def group_of(tasks, t):
    """The team a file belongs to: its department or manager, else the kind of file."""
    top, seen = t, set()
    while top.get('parent') in tasks and top['id'] not in seen:
        seen.add(top['id'])
        top = tasks[top['parent']]
    if top.get('department') or top.get('children'):
        return (top.get('department') or {}).get('name') or PurePosixPath(top['path']).stem
    return kind_of(t['path'])


def ideas(s):
    """{group: idea} for each design section: what the project is, its ideas, notes for the whole project, new ones that wait."""
    out, live, art = {}, design.current(s), design.attachments(s)
    rank = lambda k: 0 if k in WHOLE[:2] else 2 if k in WHOLE else 1
    for k, x in sorted(design.view(s)['sections'].items(), key=lambda kv: (rank(kv[0]), kv[0])):
        if k in live:
            last = x['versions'][-1]
            out['idea:'+k] = dict(section=k, title=last['title'] or k, text=last['hash'], image=(art.get(k) or [None])[-1], proposal=None)
    for pid, p in design.pending(s).items():
        for c in p['changes']:
            idea = out.setdefault('idea:'+c['section'], dict(section=c['section'], title=c['title'] or c['section'], text=c['new'] or c['old'], image=None))
            idea['proposal'] = pid
    for g in looks.waiting(s):              # drawn options to choose from
        idea = out.get('idea:'+looks.view(s)['groups'][g]['section'])
        if idea:
            idea['look'] = g
            idea['image'] = idea['image'] or looks.latest(s, g)[0]['png']
    return out


def sorter(known, tasks):
    """A function that gives the one idea a file is shown under: the most particular of those it follows, or None.
    A file that follows far more ideas than the others is what ties the project together."""
    mine = lambda t: [k for k in t.get('refs') or {} if 'idea:'+k in known]
    each = [mine(t) for t in tasks.values() if t['status'] != 'cancelled']
    users = Counter(k for ks in each for k in ks)
    sizes = sorted(len(ks) for ks in each if ks)
    many = max(4, 2*sizes[(len(sizes)-1)//2]) if sizes else 0
    def idea_of(t):
        ks = mine(t)
        return None if not ks else TIES if len(ks) >= many else 'idea:'+min(ks, key=lambda k: (k in WHOLE, k.startswith('ART'), users[k]))
    return idea_of


def build(s):
    """{group: [item]} in plan order. A group is an idea (also when nothing is built for it yet), else a team or a
    kind of file. An item is a planned file or a media result."""
    tasks, known = s.get('tasks') or {}, ideas(s)
    idea_of = sorter(known, tasks)
    team = lambda t: idea_of(t) or group_of(tasks, t)
    waiting = {r['task']: (k, r) for k, r in reviews.pending(s).items()}
    def state(t):
        if t['id'] in waiting:
            return 'lead' if waiting[t['id']][1].get('delegated') else 'you'
        return {'verified': 'done', 'running': 'work', 'validating': 'work', 'failed': 'bad',
                'blocked': 'stuck'}.get(t['status'], 'idle')
    order = {k: i for i, k in enumerate((s.get('build') or {}).get('order') or [])}
    out = {k: [] for k in known}
    for k, t in sorted(tasks.items(), key=lambda kv: (order.get(kv[0], len(order)), kv[0])):
        if t['status'] == 'cancelled':
            continue
        out.setdefault(team(t), []).append(dict(id=k, task=k, path=t['path'], state=state(t),
                                                 review=waiting[k][0] if k in waiting else None, why=t.get('reason') or '',
                                                 image=next((p['png'] for p in looks.shots(s, k) if len(p['stages']) <= 3), None)))
    jobs = assets.view(s).get('jobs', {})
    for k, i in assets.pending(s).items():
        job = jobs.get(i['job']) or {}
        owner = tasks.get(job.get('assignment'))
        path = i['target'].get('path') or 'Concept art for '+str(i['target'].get('section'))
        about = 'idea:'+str(i['target'].get('section'))
        out.setdefault(about if about in known else team(owner) if owner else kind_of(path), []).append(
            dict(id='asset:'+k, task=None, path=path, state='you', review='asset:'+k, why=job.get('why') or '',
                 image=i['hash'] if i['type'] in ('png', 'gif') else None, owner=job.get('assignment')))
    for k, i in assets.view(s).get('items', {}).items():
        if i['decision'] == 'approved' and i['type'] in ('png', 'gif'):
            if not i['target'].get('path'):
                continue                # approved concept art shows on the box of its idea
            path, owner = i['target']['path'], tasks.get((jobs.get(i['job']) or {}).get('assignment'))
            out.setdefault(team(owner) if owner else kind_of(path), []).append(
                dict(id='asset:'+k, task=None, path=path, state='done', review=None, why='', image=i['hash'], owner=owner and owner['id']))
    return out


def work(s):
    """{task: (model, dollars so far, start of the request that is running now)} from the call records."""
    out = {}
    for u in sorted((s.get('usage') or {}).values(), key=lambda u: u.get('started') or 0):
        if u.get('task') not in (s.get('tasks') or {}):
            continue
        _, cost, _ = out.get(u['task'], ('', 0, None))
        live = u.get('state') == 'reserved'
        out[u['task']] = (u.get('model') or u.get('engine') or '', cost+(0 if live else usage_usd(u) or 0), u.get('started') if live else None)
    return out


def money(usd):
    return f'${usd:.2f}' if usd >= .1 else f'${usd:.3f}' if usd >= .0005 else ''


def since(start):
    """How long something has been running, in a word or two."""
    s = max(0, int(time.time()-start))
    return f'{s} s' if s < 60 else f'{s//60} min'


def links(s, item):
    """(design sections it follows, files it needs, files that need it)."""
    tasks = s.get('tasks') or {}
    t = tasks.get(item['task'])
    if not t:
        return [], [], []
    return list(t.get('refs') or {}), [d for d in t['deps'] if d in tasks], [k for k, u in tasks.items() if item['task'] in u['deps']]


class ProjectMap(Tree, tk.Frame):
    def __init__(self, parent, app, store):
        super().__init__(parent, bg=BG)
        self.app, self.store = app, store
        self.selected, self.folded, self.s = None, set(), None
        self.boxes, self.wires, self.acts, self.help, self.clocks = {}, [], {}, {}, []
        self.photos, self.fonts, self.trimmed = {}, {}, {}
        self.view, self.fitted, self.grab, self.late = Viewport(dpi.factor), False, None, False
        self.own_view = False           # the operator zoomed or moved, so a resize leaves the view alone
        self.timer = self.resizing = None
        self.by, self.tree, self.lanes, self.titles, self.frames, self.rails, self.near = 'idea', False, None, {}, {}, {}, {}      # map_tree.py
        self.places = self.wrapped = None
        self.touching, self.reach, self.lit, self.trouble = None, None, ({}, {}), ''      # what a change touches, while that view is on
        self.room, self.listed, self.list = touch.SHOWN, None, None
        self.side = tk.Frame(self, bg=PANEL, width=px(320), padx=px(17), pady=px(14))
        self.side.pack(side='right', fill='y', padx=(px(12), 0))
        self.side.pack_propagate(False)
        self.bind('<Configure>', self.widened)
        self.bar = bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x', pady=(0, px(6)))
        from .panels import button
        self.folds = tk.Frame(bar, bg=BG)
        button(self.folds, 'Fold all', lambda: self.fold(True)).pack(side='right')
        button(self.folds, 'Open all', lambda: self.fold(False)).pack(side='right', padx=px(6))
        self.folds.pack(side='right')
        self.switch, self.sorts = tk.Frame(bar, bg=LINE, padx=1, pady=1), {}
        for by, text in (('team', 'By team'), ('idea', 'By idea'), ('code', 'Code graph')):
            self.sorts[by] = tk.Button(self.switch, text=text, bd=0, relief='flat', font=font(13), padx=px(10), pady=px(4), activebackground=LINE,
                                       activeforeground=EMPHASIS, cursor='hand2', command=lambda by=by: self.sort_by(by))
        self.legend = legend = tk.Frame(bar, bg=BG)
        legend.pack(side='left')
        self.code = None                # the code graph, in projects that have one (codegraph_ui.py)
        for text, colour in (('Working or done', DONE), ('Needs you', ACCENT), ('Failed', RED), ('Not started', '#6c6c6c')):
            tk.Label(legend, text='●', bg=BG, fg=colour, font=font(12)).pack(side='left')
            tk.Label(legend, text=text, bg=BG, fg=GREY, font=font(13)).pack(side='left', padx=(px(3), px(13)))
        self.c = c = tk.Canvas(self, bg='#1a1a1a', highlightthickness=0)
        c.pack(fill='both', expand=True)
        c.scroll_page = lambda delta: self.zoom(1.12**(delta/120))
        c.help_at = self.help_at
        c.bind('<ButtonPress-1>', self.press)
        c.bind('<B1-Motion>', self.drag)
        c.bind('<ButtonRelease-1>', self.release)
        c.bind('<Motion>', lambda e: c.configure(cursor='hand2' if self.hit(e.x, e.y) else ''))
        c.bind('<Configure>', self.resized)
        tools = tk.Frame(c, bg=LINE, padx=1, pady=1)
        tools.place(relx=1, rely=1, x=-px(10), y=-px(10), anchor='se')
        def tool(text, act):
            b = tk.Button(tools, text=text, bg=PANEL, fg=TEXT, bd=0, relief='flat', font=font(13), padx=px(10), pady=px(4), activebackground=LINE,
                          activeforeground=EMPHASIS, cursor='hand2', command=act)
            b.pack(side='left', padx=(0, 1))
            return b
        tool('−', lambda: self.zoom(1/1.25, True))
        self.size = tk.Label(tools, bg=PANEL, fg=GREY, font=font(12), width=5)
        self.size.pack(side='left', fill='y', padx=(0, 1))
        tool('+', lambda: self.zoom(1.25, True))
        tool('Fit all', self.whole)
        self.tidy_button = tool('Tidy up', self.tidy)

    # ---- what is shown
    def show(self, s):
        self.s = s
        self.work, self.ideas = work(s), ideas(s)
        if self.places is None:
            self.places = self.load()
        self.regroup()
        if self.by == 'code':
            return
        self.measure_touch()
        self.refold()
        shown = [i for g, rows in self.groups.items() if g not in self.folded for i in rows]
        waiting = ['g:'+g for g, x in self.ideas.items() if g in self.groups and self.idea_review(x)]
        if self.selected not in {i['id'] for i in shown}|{'g:'+g for g in (self.groups if self.tree else self.ideas)}:
            others = [] if self.tree else [i['id'] for i in shown] or ['g:'+g for g in self.ideas]        # with many cards nothing is picked for the operator
            self.selected = next((i['id'] for i in shown if i['state'] == 'you'), (waiting or others or [None])[0])
        self.arrange()
        self.details()

    def resized(self, event):
        if self.s and not self.resizing:
            self.resizing = self.after(60, self.settle)

    def widened(self, _):
        width = self.side_width()
        self.side.configure(width=width)
        if self.s and width != self.wrapped:
            self.details()               # its lines wrap to the width

    def side_width(self):
        return max(px(210), min(px(320), self.winfo_width()*2//5))

    def settle(self):
        self.resizing = None
        if self.tree:
            self.arrange() if self.own_view else self.refit()
        elif self.own_view:
            self.draw()
        else:
            self.fitted = False
            self.fit()

    def refit(self):
        self.fitted = False
        self.arrange()

    def destroy(self):
        for timer in (self.resizing, self.timer):
            if timer:
                self.after_cancel(timer)
        super().destroy()

    # ---- what a change touches
    def pick(self, key):
        """Sent here from another page: a (kind, id) of touch.py, or a box."""
        self.plan_view()
        if isinstance(key, tuple):
            self.touch_on({key})
        elif key in {i['id'] for rows in self.groups.values() for i in rows} or str(key)[2:] in {*self.ideas, *self.groups}:
            self.select(key)

    def touch_on(self, start):
        self.touching, self.room, self.trouble = set(start), touch.SHOWN, ''
        if self.by == 'team' and any(kind == 'section' for kind, _ in self.touching):
            self.sort_by('idea')            # an idea has no box among the teams
        self.measure_touch()
        self.arrange()                  # first, because it brings touched files out from under "more"
        first = next((k for k in self.touched_boxes() if k in self.boxes), None)
        if first:
            self.selected = first
            self.draw()
        self.details()
        self.reveal(first)

    def touch_off(self):
        self.touching, self.trouble = None, ''
        self.measure_touch()
        self.arrange()
        self.details()

    def escape(self):
        """Esc ends this view first. False when there was nothing to end."""
        if self.by == 'code':
            return bool(self.code) and self.code.escape()
        on = bool(self.touching)
        if on:
            self.touch_off()
        return on

    def measure_touch(self):
        self.reach = None
        if self.touching:
            try:
                self.reach = touch.reach(self.s, self.touching, self.store, self.room)
            except (ValueError, KeyError, OSError) as exc:
                self.touching, self.trouble = None, str(exc)[:200] if isinstance(exc, ValueError) else 'This can not be shown right now'
        self.lit = touch.strength(self.reach) if self.reach else ({}, {})

    def touched_boxes(self):
        """The boxes to look at first: the changed idea or file, then what follows it."""
        ideas_, files_ = (self.reach['direct'][k] for k in ('ideas', 'files')) if self.reach else ((), ())
        for f in files_:
            if ('file', f['id']) in self.touching:
                yield f['id']
        yield from ('g:idea:'+i['id'] for i in ideas_)
        for f in files_:
            yield f['id']
            yield from ('g:'+g for g in self.folded if f['id'] in {i['id'] for i in self.groups[g]})

    def touched_in(self, rows):
        return [n for i in rows if (n := self.strong(i))]

    def strong(self, item):
        """2: changes with it, 1: only to check, 0: not touched."""
        if item['task']:
            return self.lit[0].get(item['task'], 0)
        return 2 if self.reach and any('asset:'+p.get('item', '') == item['id'] for p in self.reach['pictures']) else 0

    def light(self, key):
        """How strongly a box is lit. A folded group and the box that ties ideas together are as strong as the files in them."""
        if key not in self.lights:
            self.lights[key] = self.light_of(key)
        return self.lights[key]

    def light_of(self, key):
        if not key.startswith(('g:', 'more:')):
            i = self.items.get(key)
            return self.strong(i) if i else 0
        group = key.partition(':')[2]
        rows = self.groups.get(group, [])
        if key.startswith('more:'):
            rows = [i for i in rows if i['id'] not in self.nodes]
        own = self.lit[1].get(group[5:], 0) if group.startswith('idea:') else 0
        return max([own, *(self.touched_in(rows) if key.startswith('more:') or group in self.folded or group == TIES else ())])

    def reveal(self, key):
        """Move the view so that a box can be seen, without changing the zoom."""
        if key not in self.boxes or self.c.winfo_width() < 10:
            return
        x, y, w, h = self.boxes[key]
        (x1, y1), (x2, y2) = self.view.screen(x, y), self.view.screen(x+w, y+h)
        if x1 < 0 or y1 < 0 or x2 > self.c.winfo_width() or y2 > self.c.winfo_height()-px(46):
            self.own_view = True
            self.view.centre(self.boxes[key], self.c.winfo_width(), self.c.winfo_height()-px(46))
            self.draw()

    def look_at(self, key):
        """A row of the list was clicked."""
        self.select(key)
        self.reveal(key)

    # ---- folding
    def choices(self):
        """{group: (folded, finished then)} the operator chose. Lives as long as the window does."""
        if not hasattr(self.app, 'map_folds'):
            self.app.map_folds = {}
        return self.app.map_folds.setdefault(self.s.get('id'), {})

    def finished(self, group):
        rows = self.groups.get(group)
        return bool(rows) and all(i['state'] == 'done' for i in rows)

    def refold(self):
        """Finished groups fold by themselves, and in a big project also those where nothing is happening.
        What the operator opened or folded stays that way until the group gets finished or unfinished."""
        big, mine = sum(map(len, self.groups.values())) > UNFOLDED, self.choices()
        self.folded = set()
        for g, rows in self.groups.items():
            done = self.finished(g)
            chosen = mine.get(g)
            quiet = done or big and all(i['state'] in ('done', 'idle') for i in rows)
            if rows and (chosen[0] if chosen and chosen[1] == done else quiet):
                self.folded.add(g)

    def choose(self, group, fold):
        self.choices()[group] = (fold, self.finished(group))
        self.refold()

    def fold(self, on):
        for g in self.groups:
            self.choose(g, on)
        self.arrange()

    def toggle(self, group):
        self.choose(group, group not in self.folded)
        if group in self.ideas or self.tree:
            self.selected = 'g:'+group
        self.arrange()
        self.details()

    def select(self, ident):
        if str(ident).startswith('g:idea:') and self.by == 'team':
            self.sort_by('idea')
        self.selected, self.trouble = ident, ''
        for group, rows in self.groups.items():
            if group in self.folded and ident in {i['id'] for i in rows}:
                self.choose(group, False)
        self.arrange()
        self.details()

    # ---- where boxes are
    def file(self):
        home = getattr(self.app, 'home', None)
        return home/PLACES if home else None

    def load(self):
        """{box: [x, y]} the operator chose for this project."""
        try:
            rows = json.loads(self.file().read_text(encoding='utf8'))[self.s['id']]
            return {k: (float(x), float(y)) for k, (x, y) in rows.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def keep(self):
        """Best effort: a box position is never worth an error."""
        path = self.file()
        if not path or not self.s.get('id'):
            return
        try:
            data = json.loads(path.read_text(encoding='utf8')) if path.is_file() else {}
            data = data if isinstance(data, dict) else {}
            data.pop(self.s['id'], None)
            if self.places:
                data[self.s['id']] = {k: list(v) for k, v in list(self.places.items())[-400:]}
            path.write_text(json.dumps(data), encoding='utf8')
        except (OSError, ValueError):
            pass

    def tidy(self):
        self.places = {}
        self.keep()
        self.arrange()
        self.whole()

    def idea_review(self, idea):
        """Where the operator decides something about this idea, or None."""
        if idea and idea['proposal']:
            return 'design', idea['proposal']
        return ('look', idea['look']) if idea and idea.get('look') and not looks.with_lead(self.s, idea['look']) else None

    def built(self, group):
        """A picture of what was really made for this idea, when there is one."""
        return next((i['image'] for i in self.groups[group] if i.get('image') and i['state'] == 'done'), None)

    def summary(self, group):
        """(words, colour) for a group: how much of it is done, and whether it waits for the operator."""
        rows, idea = self.groups[group], self.ideas.get(group)
        n, done, you = len(rows), sum(i['state'] == 'done' for i in rows), sum(i['state'] == 'you' for i in rows)
        if idea and (idea['proposal'] or idea.get('look')):
            return ('Lead is choosing', SUBTLE) if not idea['proposal'] and looks.with_lead(self.s, idea.get('look')) else ('Needs you', ACCENT)
        if not rows:
            also = [t['status'] == 'verified' for t in (self.s.get('tasks') or {}).values() if idea['section'] in (t.get('refs') or {}) and t['status'] != 'cancelled']
            if idea['section'] in WHOLE:
                return 'For the whole project', STATES['idle'][1]
            return (f"Used in {len(also)} file{'s'*(len(also) != 1)}", DONE if all(also) else STATES['idle'][1]) if also else ('Nothing built yet', STATES['idle'][1])
        words = f'{n} done' if done == n else f'{done} of {n} done' if done else f"{n} file{'s'*(n != 1)}"
        colour = ACCENT if you else RED if any(i['state'] == 'bad' for i in rows) else DONE if done or any(i['state'] == 'work' for i in rows) else STATES['idle'][1]
        return words+(f', {you} for you' if you else ''), colour

    def arrange(self):
        """Give every box a place and list the wires. Columns follow what each file needs.
        Task IDs never start with @ or hold a colon, so the fixed boxes and groups can not clash with one."""
        if self.tree:
            return self.arrange_tree()
        self.frames, self.rails = {}, {}
        before_boxes, self.nodes, self.boxes, self.links = self.boxes, {}, {}, []
        self.lights, self.items = {}, {i['id']: i for rows in self.groups.values() for i in rows}
        tasks = self.s.get('tasks') or {}
        needs = {k: [d for d in (*t['deps'], *(t.get('children') or [])) if d in tasks] for k, t in tasks.items()}
        column = levels([i['task'] for rows in self.groups.values() for i in rows if i['task']], needs)
        single = len(self.groups) == 1 and not self.folded and not self.ideas and sum(map(len, self.groups.values())) <= UNFOLDED
        first = STEP*(1 if single else 2)
        def node(key, x, y, title, note, colour, act, help_, **kw):
            tall = 58+(18 if kw.get('extra') else 0)+(98 if kw.get('photo') else 0)
            self.nodes[key] = dict(title=title, note=note, colour=colour, **kw)
            self.boxes[key] = (*self.places.get(key, (x, y)), WIDE, tall)
            self.acts[key], self.help['n:'+key] = act, help_
            return tall
        self.acts, self.help = {}, {}
        place, y, last = {}, 0, first
        order = sorted(self.groups, key=lambda g: g == TIES)            # last, below what it brings together
        for group, rows in ((g, self.groups[g]) for g in order):
            shut, home, base = group in self.folded, STEP, first
            top, own = y, column
            if group == TIES:
                # A column of its own, after the ideas and their files, halfway down.
                home = last+STEP if any(not k.startswith('g:') for k in self.nodes) else first
                base = home+STEP
                own = levels([i['task'] for i in rows if i['task']], needs)
                last, before_ties = max(last, home), set(self.nodes)
            shown = [] if shut else rows[:SHOWN]
            if self.reach and len(shown) < len(rows) and not shut:          # what is touched must not hide behind "more"
                shown = sorted(rows, key=lambda i: -self.strong(i))[:SHOWN]
                chosen = next((i for i in rows if i['id'] == self.selected), None)
                shown = shown if not chosen or chosen in shown else [*shown[:-1], chosen]
            extra = 0 if shut else len(rows)-len(shown)
            place.update({i['task']: i['id'] if i in shown else 'g:'+group for i in rows if i['task']})
            down = {}
            for i in shown:
                x = base+STEP*(own.get(i['task'], 1)-1)
                last = max(last, x)
                model, cost, start = self.work.get(i['task'], ('', 0, None))
                name, tint = STATES[i['state']]
                down[x] = down.get(x, y)+GAP+node(
                    i['id'], x, down.get(x, y), PurePosixPath(i['path']).name, name, tint, lambda k=i['id']: self.select(k),
                    (PurePosixPath(i['path']).name, (name+'.', 'Click to see it and what it is linked to. Drag to move it.', 'map'), True),
                    extra=' · '.join(x for x in (model, money(cost)) if x), photo=self.readable(i.get('image')), started=start if i['state'] == 'work' else None,
                    review=i['review'] if i['state'] == 'you' else None, live=i['state'] == 'work')
            if extra:
                down[base] = down.get(base, y)+GAP+node(
                    'more:'+group, base, down.get(base, y), f'{extra} more', f'{hidden} touched' if (hidden := len(self.touched_in([i for i in rows if i not in shown]))) else 'Open the full list', '#6c6c6c', lambda: self.app.goto('Tasks'),
                    (f'{extra} more', ('More files than fit on the map.', 'Opens the list on the Work page.', 'work'), True))
            bottom = max([y+58+GAP, *down.values()])
            if not single:
                idea = self.ideas.get(group)
                note, colour = self.summary(group)
                touched = len(self.touched_in(rows)) if shut else 0
                if touched:
                    note = f"{touched} file{'s'*(touched != 1)} touched"
                photo = self.readable(self.built(group) or idea['image']) if idea else None
                bottom = max(bottom, y+58+(98 if photo else 0)+GAP)
                name = idea['title'] if idea else group
                node('g:'+group, home, (y+bottom-GAP-58-(98 if photo else 0))/2, name, ('▸ ' if shut else '▾ ' if rows else '')+note,
                     colour, lambda g=group: self.toggle(g), (name, ('An idea from the design.', 'Click to read it, and to show or hide its files.', 'map') if idea else
                                                              ('Files that bring many ideas together.', 'Click to open or fold it. Drag to move it.', 'map') if group == TIES else
                                                              ('A group of related work.', 'Click to open or fold it. Drag to move it.', 'map'), True),
                     photo=photo, idea=bool(idea), review=self.idea_review(idea),
                     live=any(i['state'] == 'work' for i in rows))
            if group == TIES:
                middle = max(0, (top-14-GAP-58)/2)
                mine = [k for k in self.nodes if k not in before_ties and k not in self.places]
                shift = middle-self.boxes['g:'+group][1] if 'g:'+group in mine else 0
                shift = max(shift, -min([self.boxes[k][1] for k in mine], default=0))
                for k in mine:
                    bx, by, *size = self.boxes[k]
                    self.boxes[k] = (bx, by+shift, *size)
                y = top
                continue
            y = bottom+14
        middle = max(0, (y-14-GAP-58)/2)
        waiting = sum(self.app.waiting().values())
        node('@lead', 0, middle, 'Lead', 'Plans with you', DONE, lambda: self.app.goto('Lead'),
             ('Lead', ('The AI you talk to.', 'It plans the work and hands it out. Click for its page.', 'lead'), True))
        node('@you', last+STEP, middle-40, 'You', f'{waiting} waiting' if waiting else 'Nothing waiting', ACCENT if waiting else STATES['idle'][1],
             lambda: self.app.goto('Home'), ('You', ('Decisions that wait for you.', 'Click to see them on Home.', 'approvals'), True))
        node('@project', last+STEP, middle+40, 'Project', f"{sum(i['state'] == 'done' for r in self.groups.values() for i in r)} files in place",
             DONE, lambda: self.app.goto('Home'), ('Project', ('Files that are finished and in your project folder.', '', 'work'), True))
        # Wires: out from the lead, on through what each file needs, and into the operator or the project.
        wires = {}
        def wire(a, b, colour='#6b6b6b'):
            if a != b:
                wires.setdefault((a, b), colour)
        tied = {k for i in self.groups.get(TIES, []) for k in (tasks.get(i['task']) or {}).get('refs') or {}}
        joined = {'idea:'+k for k in tied}          # folded ideas that already lead into the box that brings them together
        used = {place[d] for k, ds in needs.items() if k in place for d in ds if d in place}
        for group, rows in self.groups.items():
            shut, start = group in self.folded, '@lead' if single else 'g:'+group
            if group == TIES:
                for k in {k for i in rows for k in (tasks.get(i['task']) or {}).get('refs') or {} if 'idea:'+k in self.ideas}:
                    wire('g:idea:'+k, start)
            elif not single:
                wire('@lead', start)
            if 'more:'+group in self.nodes:
                wire(start, 'more:'+group)
            for i in rows:
                here = i['id'] if i['id'] in self.nodes else 'g:'+group
                before = [place[d] for d in needs.get(i['task'], ()) if d in place]
                for b in before:
                    if not here.startswith('g:') or self.strong(i) and self.light(b):
                        wire(b, here)
                if not before:
                    wire(start, here)
                if i['state'] == 'you':
                    wire(here, '@you', ACCENT)
                elif i['state'] == 'done' and (shut and group not in joined or not shut and here not in used):
                    wire(here, '@project')
                for k in (tasks.get(i['task']) or {}).get('refs') or {}:       # other ideas this file also follows
                    if 'idea:'+k in self.ideas and 'idea:'+k != group and group != TIES and (not shut or k in self.lit[1] and self.strong(i)):
                        wire('g:idea:'+k, here, FAINT)
            if self.idea_review(self.ideas.get(group)):
                wire('g:'+group, '@you', ACCENT)
        self.links = [(a, b, colour, self.nodes[b].get('live', False) and colour != FAINT) for (a, b), colour in wires.items()]
        self.links.sort(key=lambda w: w[2] != FAINT)          # faint lines go underneath
        if self.c.winfo_width() > 10 and (not self.fitted or not self.own_view and self.boxes != before_boxes and self.whole_scale() >= .55*dpi.factor):
            self.fit()                  # boxes came, went, opened or folded: keep all of them in view
        else:
            self.draw()

    # ---- drawing
    def readable(self, ident):
        """The picture at full size, or None when Tk can not show it. Kept, so zooming does not read it again."""
        if ident and ident not in self.photos:
            try:
                photo = tk.PhotoImage(master=self, data=base64.b64encode(self.store.get(ident)))
                self.photos[ident] = photo if photo.width() and photo.height() else None
            except (tk.TclError, OSError, ValueError, KeyError):
                self.photos[ident] = None
        return ident if ident and self.photos[ident] else None

    def small(self, ident, width, height):
        full = self.photos[ident]
        n = max(1, -int(-full.width()//max(1, width)), -int(-full.height()//max(1, height)))
        if (ident, n) not in self.photos:
            grow = 1 if n > 1 else max(1, min(4, int(width//full.width()), int(height//full.height())))
            if grow > 1:
                n = -grow
            self.photos[ident, n] = full.subsample(n) if n > 1 else full.zoom(grow) if grow > 1 else full
        return self.photos[ident, n]

    def trim(self, text, size, bold, room):
        """(text cut to fit, font)."""
        pixels = max(1, round(size*self.view.scale))
        if (pixels, bold) not in self.fonts:
            self.fonts[pixels, bold] = tkfont.Font(self, family='Segoe UI', size=-pixels, weight='bold' if bold else 'normal')
        f, key = self.fonts[pixels, bold], (text, pixels, bold, round(room))
        if key not in self.trimmed:
            out = text
            while len(out) > 1 and f.measure(out if out == text else out+'…') > room:
                out = out[:-1]
            self.trimmed[key] = out if out == text else out+'…'
        return self.trimmed[key], f

    def draw(self):
        if self.grab and self.grab['moved']:
            self.late = True            # a refresh must not pull a box out of the operator's hand
            return
        c, self.wires, self.clocks = self.c, [], []
        c.delete('all')
        k = self.view.scale
        for a, b, colour, live in self.links:
            chosen, rail = self.selected in (a, b), (a, b) in self.rails
            if self.reach:
                both = min(self.light(a), self.light(b))
                chosen, colour, live_ = both == 2, LIT.get(both, DIM['line']), both and live
            else:
                live_ = live
            line = c.create_line(0, 0, 0, 0, 0, 0, 0, 0, smooth='' if rail else 'raw', splinesteps=24, fill=DONE if live_ else colour if colour == ACCENT or self.reach else EMPHASIS if chosen else colour,
                                 width=max(1, (2.2 if chosen else 1.5)*k))
            dots = [c.create_oval(0, 0, 0, 0, fill=DONE if live_ else DIM['text'], outline='') for _ in range(3)] if live else []
            w = dict(ends=(a, b), line=line, dots=dots)
            if self.reach and not both:
                c.tag_lower(line)           # dim lines go underneath
            if rail and a == '@lead':
                c.addtag_withtag('under', line)
            self.route(w)
            self.wires.append(w)
        for key, (x, y, w, h) in self.frames.items():
            c.create_rectangle(*self.view.screen(x, y), *self.view.screen(x+w, y+h), fill='#202020', outline=LINE, tags='frame')
        if self.frames:
            c.tag_lower('frame')
            c.tag_lower('under')            # the lead's lines pass behind open cards
        for key, n in self.nodes.items():
            self.box(key, n)
        if not self.groups:
            c.create_text(*self.view.screen(STEP, 100), text='Nothing planned yet. The map fills in once the lead has a plan.', anchor='nw', fill=GREY, font=font(14))
        self.size.configure(text=f'{round(100*k/dpi.factor)}%')
        if not self.timer and any(w['dots'] for w in self.wires):
            self.flow()

    def box(self, key, n):
        c, k, tag, bold = self.c, self.view.scale, 'n:'+key, key == self.selected
        x, y, w, h = self.boxes[key]
        (x1, y1), (x2, y2) = self.view.screen(x, y), self.view.screen(x+w, y+h)
        lit = self.light(key) if self.reach else None
        dim = lit == 0
        edge = n['colour'] if n['colour'] in (ACCENT, RED) else '#4a4a4a'
        thick = max(1, 2*k) if bold else 1
        if self.tree and not str(self.selected).startswith('g:team:') and key in self.near.get(self.selected, ()):
            edge, thick = '#c4c4c4', max(1, 2*k)
        if self.reach:
            edge, thick = LIT.get(lit, DIM['line']), {2: max(2, 3*k), 1: max(1, 1.5*k)}.get(lit, 1)
        c.create_rectangle(x1, y1, x2, y2, fill=DIM['box'] if dim else PANEL, outline=EMPHASIS if bold and not dim else edge, width=thick, tags=tag)
        c.create_rectangle(x1+1, y1+1, x2, y1+28*k, fill=DIM['title'] if dim else IDEA if n.get('idea') else HEADER, outline='', tags=tag)
        c.create_oval(x2-17*k, y1+10*k, x2-9*k, y1+18*k, fill=DIM['text'] if dim else LIT.get(lit, n['colour']), outline='', tags=tag)
        def text(value, yy, fg, size, strong=False, room=16, **kw):
            value, f = self.trim(value, size, strong, (w-room)*k)
            fg = DIM['text'] if dim else fg
            return c.create_text(x1+10*k, y1+yy*k, text=value, anchor='w', fill=fg, font=f, tags=(tag, *kw.get('tags', ())))
        text(n['title'], 14, TEXT, 15 if self.tree else 13, True, 32)
        if k < .5*dpi.factor:
            return                      # too small to read: the name and the colour are enough
        if n.get('slim'):
            return
        note = text(n['note']+(' · '+since(n['started']) if n.get('started') else ''), 43, GREY, 12)
        if n.get('started'):
            self.clocks.append((note, n['note'], n['started']))
        if n.get('review'):
            f = self.trim('Review ›', 12, True, w*k)[1]
            c.create_text(x2-10*k, y1+43*k, text='Review ›', anchor='e', fill=DIM['text'] if dim else ACCENT, font=f, tags=(tag, 'review:'+key))
        if n.get('extra'):
            text(n['extra'], 61, '#7d7d7d', 11)
        if n.get('photo') and not dim:
            c.create_image((x1+x2)/2, y2-52*k, image=self.small(n['photo'], (w-16)*k, 90*k), tags=tag)

    def route(self, w):
        if w['ends'] in self.rails:
            w['path'] = tuple(self.view.screen(x, y) for x, y in self.rail(*w['ends']))
            self.c.coords(w['line'], *[v for p in w['path'] for v in p])
            return
        (ax, ay, aw, ah), (bx, by, _, bh) = (self.boxes[k] for k in w['ends'])
        # Wires join at the height of the state line, so a tall box with a picture still reads well.
        w['path'] = spline(self.view.screen(ax+aw, ay+min(ah, 58)/2), self.view.screen(bx, by+min(bh, 58)/2))
        self.c.coords(w['line'], *[v for p in w['path'] for v in p])

    def flow(self):
        """Dots move along the wires into files that are being made. Stops by itself when none are."""
        self.timer = None
        live = [w for w in self.wires if w['dots']]
        if not live:
            return
        if self.winfo_viewable() and not getattr(self.app, 'hold', False):
            now, r = time.time(), 3*self.view.scale
            for w in live:
                for i, dot in enumerate(w['dots']):
                    x, y = (along_line if w['ends'] in self.rails else along)(w['path'], (now*.35+i/len(w['dots'])) % 1)
                    self.c.coords(dot, x-r, y-r, x+r, y+r)
            for ident, note, start in self.clocks:
                self.c.itemconfigure(ident, text=note+' · '+since(start))
        self.timer = self.after(50 if self.winfo_viewable() else 500, self.flow)

    # ---- zooming and moving
    def zoom(self, by, middle=False):
        c = self.c
        x, y = (c.winfo_width()/2, c.winfo_height()/2) if middle else (c.winfo_pointerx()-c.winfo_rootx(), c.winfo_pointery()-c.winfo_rooty())
        self.view.low, self.view.high = .3*dpi.factor, 2*dpi.factor
        if self.view.zoom(self.view.scale*by, x, y):
            self.own_view = True
            self.draw()

    def whole(self):
        self.own_view = False
        self.fit()

    def extent(self):
        left, top = min(b[0] for b in self.boxes.values())-(26 if self.tree else 0), min(b[1] for b in self.boxes.values())
        return left, top, max(b[0]+b[2] for b in self.boxes.values())-left, max(b[1]+b[3] for b in self.boxes.values())-top

    def whole_scale(self):
        """The scale at which everything fits above the zoom buttons, never larger than normal size."""
        _, _, w, h = self.extent()
        return min(dpi.factor, (self.c.winfo_width()-px(24))/w, (self.c.winfo_height()-px(70))/h)

    def fit(self):
        """Show the whole map. A map too big to read at that size starts at the selected box instead."""
        width, height = self.c.winfo_width(), self.c.winfo_height()
        if width < 10 or not self.boxes:
            return
        left, top, w, h = self.extent()
        room, scale = height-px(46), self.whole_scale()       # the zoom buttons keep their own strip
        first, self.fitted = not self.fitted, True
        if first and scale < (.3 if self.tree else .55)*dpi.factor:
            self.view.scale = .8*dpi.factor
            self.view.centre(self.boxes.get(self.selected) or self.boxes['@lead'], width, room)
        else:
            self.view.scale = max(.3*dpi.factor, scale)
            self.view.centre((left, top, w, h), width, room)
        self.draw()

    def hit(self, x, y):
        """(box, on its Review link) under a point of the canvas, or None."""
        for i in self.c.find_overlapping(x, y, x, y)[::-1]:
            tags = self.c.gettags(i)
            key = next((t[2:] for t in tags if t.startswith('n:')), None)
            if key is not None:
                return key, any(t.startswith('review:') for t in tags)
        return None

    def press(self, event):
        found = self.hit(event.x, event.y)
        self.grab = dict(key=found and found[0], review=bool(found and found[1]), start=(event.x, event.y), at=(event.x, event.y), moved=False)
        if found:
            self.c.tag_raise('n:'+found[0])

    def drag(self, event):
        g = self.grab
        if not g or not g['moved'] and abs(event.x-g['start'][0])+abs(event.y-g['start'][1]) < px(5):
            return
        dx, dy = event.x-g['at'][0], event.y-g['at'][1]
        g.update(at=(event.x, event.y), moved=True)
        if g['key'] is None or self.tree:
            self.own_view = True
            self.view.pan(dx, dy)
            self.c.move('all', dx, dy)
            for w in self.wires:
                w['path'] = tuple((x+dx, y+dy) for x, y in w['path'])
        else:
            x, y, w, h = self.boxes[g['key']]
            self.boxes[g['key']] = (x+dx/self.view.scale, y+dy/self.view.scale, w, h)
            self.c.move('n:'+g['key'], dx, dy)
            for wire in self.wires:
                if g['key'] in wire['ends']:
                    self.route(wire)

    def release(self, _=None):
        g, self.grab = self.grab, None
        if not g:
            return
        if not g['moved']:
            if g['key'] is not None and g['key'] in self.nodes:
                review = self.nodes[g['key']].get('review') if g['review'] else None
                self.after_idle((lambda: self.review(review)) if review else self.acts[g['key']])
            return
        if g['key'] in self.boxes and not self.tree:
            x, y, w, h = self.boxes[g['key']]
            self.places.pop(g['key'], None)
            self.places[g['key']] = snap(x, y)
            self.boxes[g['key']] = (*self.places[g['key']], w, h)
            self.keep()
        self.late, late = False, self.late
        self.arrange() if late else self.draw()

    def item(self, ident):
        return next((i for rows in self.groups.values() for i in rows if i['id'] == ident), None)

    def help_at(self, x, y):
        found = self.hit(x, y)
        return self.help.get('n:'+found[0]) if found else None

    def details(self):
        if self.reach:
            return self.touch_details()
        self.listed = self.list = None
        for child in self.side.winfo_children():
            child.destroy()
        self.photo, self.wrapped = None, self.side_width()
        from .panels import button
        def line(text, fg=SUBTLE, size=13, bold=False, gap=2):
            w = tk.Label(self.side, text=text, bg=PANEL, fg=fg, font=font(size, bold), wraplength=self.side_width()-px(36), justify='left', anchor='w')
            w.pack(fill='x', pady=(px(gap), 0))
            return w
        if self.trouble:
            line(self.trouble+'. The Map shows everything again.', ACCENT)
        i = self.item(self.selected)
        if not i and str(self.selected)[2:] in self.ideas:
            self.idea_details(str(self.selected)[2:], line)
            return
        if not i and str(self.selected)[2:] in self.groups:
            self.team_details(str(self.selected)[2:], line)
            return
        if not i:
            line('Click a box to see more about it.', GREY)
            return
        from .review_ui import button as quiet
        name, colour = STATES[i['state']]
        line(PurePosixPath(i['path']).name, EMPHASIS, 17, True)
        line(name, colour)
        if i.get('image'):
            from . import big_picture
            from .review_ui import picture
            self.photo = picture(self, self.store, i['image'], self.side_width()-px(36), px(260))
            if self.photo:
                shown = tk.Label(self.side, image=self.photo, bg='#141414')
                shown.pack(fill='x', pady=(px(10), 0))
                big_picture.clickable(shown, self.store, [(i['image'], PurePosixPath(i['path']).name)])
            else:
                line('The picture cannot be shown here.', GREY, gap=8)
        if i['why']:
            line(i['why'][:220], gap=10)
        line(i['path'], GREY, 12, gap=8)
        model, cost, _ = self.work.get(i['task'], ('', 0, None))
        if model:
            line('Made by '+model+(', '+money(cost)+' so far' if money(cost) else ''), GREY, 12)
        follows, needs, used = links(self.s, i)
        if i['state'] == 'you':
            button(self.side, 'Review this', lambda: self.review(i['review']), True).pack(fill='x', pady=(px(14), 0))
        if i['task']:
            quiet(self.side, 'Open in Work', lambda: self.app.goto('Tasks', i['task'])).pack(fill='x', pady=(px(6), 0))
            quiet(self.side, 'What does it touch?', lambda: self.touch_on({('file', i['task'])})).pack(fill='x', pady=(px(6), 0))
        for title, keys in (('Needs', needs), ('Needed by', used)):
            if keys:
                line(title, GREY, 12, gap=14)
                for k in keys[:6]:
                    row = line(PurePosixPath(self.s['tasks'][k]['path']).name+'  ›', TEXT, bold=True)
                    row.configure(cursor='hand2')
                    row.bind('<Button-1>', lambda _, k=k: self.after_idle(self.select, k))
        if follows:
            line('Design it follows', GREY, 12, gap=14)
            for k in follows[:8]:
                idea = self.ideas.get('idea:'+k)
                row = line((idea['title'] if idea else k)+('  ›' if idea else ''), TEXT if idea else SUBTLE, bold=bool(idea))
                if idea:
                    row.configure(cursor='hand2')
                    row.bind('<Button-1>', lambda _, k=k: self.after_idle(self.select, 'g:idea:'+k))

    def idea_details(self, group, line):
        """The side panel for an idea: what it says, how far it is and the files that make it real."""
        from .panels import button
        from . import big_picture
        from .review_ui import button as quiet, picture
        idea, (words, colour) = self.ideas[group], self.summary(group)
        line(idea['title'], EMPHASIS, 17, True)
        line(words, colour)
        built = self.built(group)
        pictures = [(name, ident) for name, ident in (('Chosen picture', idea['image']), ('How it was built', built)) if ident and self.readable(ident)]
        self.photo = []
        for n, (name, ident) in enumerate(pictures):
            photo = picture(self, self.store, ident, self.side_width()-px(36), px(150 if len(pictures) > 1 else 200))
            if photo:
                self.photo.append(photo)
                if built and idea['image']:
                    line(name, GREY, 12, gap=8)
                shown = tk.Label(self.side, image=photo, bg='#141414')
                shown.pack(fill='x', pady=(px(4), 0))
                big_picture.clickable(shown, self.store, [(i, f"{idea['title']} · {what}") for what, i in pictures], n)
        try:
            text = self.store.get(idea['text']).decode('utf8', 'replace') if idea['text'] else 'This part would be removed.'
        except (OSError, ValueError, KeyError):
            text = 'This text is no longer stored, so it cannot be shown.'
        text = '\n'.join(x.lstrip('#').strip() for x in text.strip().splitlines() if x.strip())
        line(text[:420]+('…' if len(text) > 420 else ''), gap=10)
        if self.idea_review(idea):
            button(self.side, 'Review this', lambda: self.review(self.idea_review(idea)), True).pack(fill='x', pady=(px(14), 0))
        quiet(self.side, 'Open in Design', lambda: self.app.goto('Design', idea['proposal'] or idea['section'])).pack(fill='x', pady=(px(8), 0))
        quiet(self.side, 'What does it touch?', lambda: self.touch_on({('section', idea['section'])})).pack(fill='x', pady=(px(6), 0))
        rows = self.groups[group]
        if rows:
            line('Files that build it', GREY, 12, gap=14)
            for i in rows[:8]:
                row = line(PurePosixPath(i['path']).name+'  ›', TEXT, bold=True)
                row.configure(cursor='hand2')
                row.bind('<Button-1>', lambda _, k=i['id']: self.after_idle(self.select, k))
            if len(rows) > 8:
                line(f'and {len(rows)-8} more', GREY, 12)

    def touch_details(self):
        """The side panel of this view: two lists, what changes with it and what only needs a look. Drawn again only when it differs."""
        r, width = self.reach, self.side_width()
        content = (r, self.selected, width, self.room)
        if self.listed == content and self.list and self.list.winfo_exists():
            return
        from . import big_picture
        from .assets_page import Scroll
        from .panels import button
        at = self.list.body.master.yview()[0] if self.list and self.list.winfo_exists() else 0
        for child in self.side.winfo_children():
            child.destroy()
        self.photo, self.wrapped, self.listed = None, width, content
        wrap = width-px(56)
        def line(parent, text, fg=SUBTLE, size=13, bold=False, gap=2):
            w = tk.Label(parent, text=text, bg=PANEL, fg=fg, font=font(size, bold), wraplength=wrap, justify='left', anchor='w')
            w.pack(fill='x', pady=(px(gap), 0))
            return w
        def row(name, why, act, on=False):
            w = line(self.list.body, name+'  ›', EMPHASIS if on else TEXT, bold=True, gap=5)
            w.configure(cursor='hand2')
            w.bind('<Button-1>', lambda _: self.after_idle(act))
            line(self.list.body, why, GREY, 12, gap=0)
        line(self.side, 'What this touches', GREY, 12, gap=0)
        line(self.side, r['title'], EMPHASIS, 17, True)
        size = touch.words(r)
        line(self.side, 'It counts for the whole project, so any file can be touched.' if r['whole'] else size+'.' if size else 'Nothing uses it yet, as far as the project knows.')
        for note in r['notes']:
            line(self.side, note, GREY, 12)
        button(self.side, 'Show everything', self.touch_off, True).pack(fill='x', pady=(px(10), px(4)))
        self.list = Scroll(self.side)
        self.list.pack(fill='both', expand=True)
        body, count = self.list.body, r['assets']
        for later, title, colour in ((False, 'Changes with it', LIT[2]), (True, 'Only to check', LIT[1])):
            files = r['further' if later else 'direct']['files']
            things = [a for a in count['rows'] if a['later'] == later]
            if not files and not things and (later or not (r['direct']['ideas'] or r['new'] or r['pictures'])):
                continue
            head = tk.Frame(body, bg=PANEL)
            head.pack(fill='x', pady=(px(14), 0))
            tk.Label(head, text='●', bg=PANEL, fg=colour, font=font(12)).pack(side='left')
            tk.Label(head, text=title, bg=PANEL, fg=TEXT, font=font(14, True)).pack(side='left', padx=px(5))
            if later:
                line(body, 'These use something above. Often they can stay as they are.', GREY, 12)
            for i in [] if later else r['direct']['ideas']:
                key = 'g:idea:'+i['id']
                row(i['title'], i['why'], lambda k=key: self.look_at(k), key == self.selected)
            for f in files[:self.room]:
                row(PurePosixPath(f['path']).name, f['why'], lambda k=f['id']: self.look_at(k), f['id'] == self.selected)
            for path in [] if later else r['new']:
                line(body, PurePosixPath(path).name, TEXT, bold=True, gap=5)
                line(body, 'would be a new file', GREY, 12, gap=0)
            for a in things:
                row(a['name'], a['why'], lambda a=a: self.app.goto('Assets', a['id']))
            pictures = [] if later else r['pictures']
            views = [(p['png'], p['title']) for p in pictures]
            for n, p in enumerate(pictures[:self.room]):
                row(p['title'], p['why'], lambda n=n: big_picture.Viewer(self, self.store, views, n))
            total = count['further' if later else 'direct']
            rest = [(max(0, n-self.room), word) for n, word in ((len(files), 'files'), (total, 'assets'), (len(pictures), 'pictures'))]
            if any(n for n, _ in rest):
                more = line(body, 'Show more: '+', '.join(f'{n:,} {word}' for n, word in rest if n)+'  ›', TEXT, bold=True, gap=8)
                more.configure(cursor='hand2')
                more.bind('<Button-1>', lambda _: self.after_idle(self.longer))
        body.update_idletasks()
        body.master.yview_moveto(at)

    def longer(self):
        self.room += touch.SHOWN
        self.measure_touch()
        self.details()

    def review(self, key):
        if isinstance(key, tuple) and key[0] == 'design':
            self.app.goto('Design', key[1])
            return
        if isinstance(key, tuple):
            key = 'look:'+key[1]
        self.app.goto('Reviews')
        if self.app.page == 'Reviews' and self.app.panel:
            self.app.panel.pick_review(key)
