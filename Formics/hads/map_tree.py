"""The layout of the Map for projects with many parts: the lead on top, a card for each team or idea, its files as a tree below.

Cards stand side by side in as many lanes as fill the window best. Lines show who leads whom. The boxes that belong to
the one the operator clicked light up. Boxes can not be dragged here, because every place
follows from what is open. Small projects keep the left-to-right map of map_ui.py."""
from pathlib import PurePosixPath

from . import dpi
from .dpi import px
from .theme import ACCENT, EMPHASIS, GREY, SUBTLE, TEXT

CARD, LANE, ROW, TOP = 214, 252, 30, 104     # card width, lane distance, height of a file and room for the lead, in 96-DPI units
LONG = 12                                    # an open card with more files than this gets a second column
OWN = 'team:'                                # files that no team made


def heads(tasks):
    """{task: the task at the top of its team}, only for files that belong to a team."""
    out = {}
    for k, t in tasks.items():
        top, seen = t, set()
        while top.get('parent') in tasks and top['id'] not in seen:
            seen.add(top['id'])
            top = tasks[top['parent']]
        if top.get('department') or top.get('children'):
            out[k] = top['id']
    return out


def teams(s, groups):
    """The same items as groups, sorted by who made them: ({group: items}, {group: title}). Helpers follow the one that leads them."""
    tasks = s.get('tasks') or {}
    head = heads(tasks)
    items = [dict(i, kind='Pictures' if g.startswith('idea:') else g) for g, rows in groups.items() for i in rows]
    at, n = {}, 0
    def walk(k, depth):
        nonlocal n
        if k in at or k not in tasks:
            return
        at[k], n = (n, depth), n+1
        for c in tasks[k].get('children') or []:
            walk(c, depth+1)
    for k in dict.fromkeys(head.values()):
        walk(k, 0)
    out, titles = {}, {}
    for i in items:
        top = head.get(i['task'] or i.get('owner'))
        group = OWN+(top or '') if top or i['task'] or i.get('owner') else i['kind']         # a picture that nobody's task made
        out.setdefault(group, []).append(dict(i, depth=at.get(i['task'], (0, 0))[1]))
        titles[group] = group if not group.startswith(OWN) else 'Straight from the lead' if not top else (tasks[top].get('department') or {}).get('name') or PurePosixPath(tasks[top]['path']).stem
    for rows in out.values():
        rows.sort(key=lambda i: at.get(i['task'] or i.get('owner'), (n, 0))[0])
    return {g: out[g] for g in sorted(out, key=lambda g: (g == OWN, not g.startswith(OWN)))}, titles


def columns(rows):
    """Rows of one card in one or more columns. Helpers stay in the column of the one that leads them."""
    units = []
    for r in rows:
        if units and r.get('depth', 0) > 1:
            units[-1].append(r)
        else:
            units.append([r])
    count = -(-len(rows)//LONG)
    each = -(-len(rows)//max(1, count))
    out = [[]]
    for u in units:
        if out[-1] and len(out[-1])+len(u)/2 > each:
            out.append([])
        out[-1] += u
    return out


def pack(blocks, n):
    """Places for (columns, height) blocks in n lanes: ([(lane, y)], height). Each goes where it can sit highest."""
    down, out = [0]*n, []
    for span, tall in blocks:
        lane = min(range(n-span+1), key=lambda i: max(down[i:i+span]))
        y = max(down[lane:lane+span])
        out.append((lane, y))
        down[lane:lane+span] = [y+tall]*span
    return out, max(down)


def lanes(blocks, width, height, now=None):
    """How many lanes show everything the largest. The number in use stays while it is nearly as good, so cards do not jump around."""
    least, most = max(b[0] for b in blocks), min(14, sum(b[0] for b in blocks))
    size = {n: min(1, width/(n*LANE), height/(pack(blocks, n)[1]+TOP)) for n in range(least, max(least, most)+1)}
    best = max(size, key=lambda n: (round(size[n], 3), n))
    return now if now in size and size[now] >= .85*size[best] else best


def along_line(points, t):
    """The position on a line with corners, t from 0 to 1."""
    parts = [abs(b[0]-a[0])+abs(b[1]-a[1]) for a, b in zip(points, points[1:])]
    left = t*sum(parts)
    for a, b, size in zip(points, points[1:], parts):
        if left <= size:
            f = left/size if size else 0
            return a[0]+(b[0]-a[0])*f, a[1]+(b[1]-a[1])*f
        left -= size
    return points[-1]


class Tree:
    """The part of ProjectMap that draws this layout."""
    def arrange_tree(self):
        from .map_ui import DONE, GAP, SHOWN, STATES, STEP, WIDE, money
        before = self.boxes
        self.nodes, self.boxes, self.links, self.acts, self.help = {}, {}, [], {}, {}
        self.frames, self.rails = {}, {}
        self.lights, self.items = {}, {i['id']: i for rows in self.groups.values() for i in rows}
        tasks = self.s.get('tasks') or {}
        def node(key, x, y, title, note, colour, act, help_, wide=CARD, tall=58, **kw):
            self.nodes[key] = dict(title=title, note=note, colour=colour, **kw)
            self.boxes[key] = (x, y, wide, tall)
            self.acts[key], self.help['n:'+key] = act, help_
        # What each card holds, and how much room it takes.
        cards, place = [], {}
        for group, rows in self.groups.items():
            shut = group in self.folded
            shown = [] if shut else rows
            if len(shown) > SHOWN:
                first = sorted(rows, key=lambda i: (-self.strong(i) if self.reach else 0, i['id'] != self.selected))[:SHOWN]
                keep = {i['id'] for i in first}
                shown = [i for i in rows if i['id'] in keep]
            place.update({i['task']: i['id'] if i in shown else 'g:'+group for i in rows if i['task']})
            lines = [dict(i, tall=ROW if i['state'] in ('done', 'idle') else 52) for i in shown]
            if shown and len(shown) < len(rows):
                lines.append(dict(id='more:'+group, tall=52, depth=0, more=[i for i in rows if i not in shown]))
            idea = self.ideas.get(group)
            photo = self.readable(self.built(group) or (idea or {}).get('image'))
            spent = sum(self.work.get(i['task'], ('', 0, None))[1] for i in rows) if group.startswith(OWN) else 0
            head = 58+(18 if money(spent) else 0)+(98 if photo else 0)
            cols = columns(lines) if lines else []
            tall = head+(14+max(sum(r['tall']+6 for r in c) for c in cols)+6 if cols else 0)
            cards.append((group, rows, idea, photo, spent, head, cols, tall))
        blocks = [(max(1, len(c[6])), c[7]+GAP+8) for c in cards]
        width, height = self.c.winfo_width(), self.c.winfo_height()
        width, height = ((width-px(24))/dpi.factor, (height-px(70))/dpi.factor) if width > 10 else (1000, 640)
        if blocks:
            self.lanes = lanes(blocks, width, height, self.lanes)
            spots = pack(blocks, self.lanes)[0]
        else:
            spots = []
        across = max([LANE*(lane+span) for (lane, _), (span, _) in zip(spots, blocks)], default=LANE)-(LANE-CARD)
        middle = max(0, (across-WIDE)/2)
        waiting = sum(self.app.waiting().values())
        node('@lead', middle, 0, 'Lead', 'Plans with you', DONE, lambda: self.app.goto('Lead'),
             ('Lead', ('The AI you talk to.', 'It plans the work and hands it out. Click for its page.', 'lead'), True), WIDE)
        node('@you', middle+STEP, 0, 'You', f'{waiting} waiting' if waiting else 'Nothing waiting', ACCENT if waiting else STATES['idle'][1],
             lambda: self.app.goto('Home'), ('You', ('Decisions that wait for you.', 'Click to see them on Home.', 'approvals'), True), WIDE)
        node('@project', middle+2*STEP, 0, 'Project', f"{sum(i['state'] == 'done' for r in self.groups.values() for i in r)} files in place",
             DONE, lambda: self.app.goto('Home'), ('Project', ('Files that are finished and in your project folder.', '', 'work'), True), WIDE)
        for (group, rows, idea, photo, spent, head, cols, tall), (lane, y) in zip(cards, spots):
            x, y, shut, key = lane*LANE, y+TOP, group in self.folded, 'g:'+group
            note, colour = self.summary(group)
            touched = len(self.touched_in(rows)) if shut else 0
            if touched:
                note = f"{touched} file{'s'*(touched != 1)} touched"
            name = self.title(group)
            about = ('An idea from the design.', 'Click to read it, and to show or hide its files.', 'map') if idea else (
                'A team and its files.', 'Click to show or hide them. Files further to the right were made by helpers of the file above.', 'map') if group.startswith(OWN) else (
                'A group of related work.', 'Click to open or fold it.', 'map')
            node(key, x, y, name, ('▸ ' if shut else '▾ ' if rows else '')+note, colour, lambda g=group: self.toggle(g), (name, about, True), tall=head, photo=photo,
                 extra='Cost '+money(spent) if money(spent) else '', idea=bool(idea), review=self.idea_review(idea), live=any(i['state'] == 'work' for i in rows))
            self.rails['@lead', key] = 'lead'
            if cols:
                self.frames[key] = (x-6, y-6, LANE*len(cols)-(LANE-CARD)+12, tall+12)
            for c, column in enumerate(cols):
                yy, above = y+head+14, {}
                for r in column:
                    depth = max(0, r.get('depth', 0)-1)
                    xx = x+c*LANE+20+18*depth
                    parent = above.get(depth-1, key) if depth else key
                    above[depth] = r['id']
                    if 'more' in r:
                        hidden = len(self.touched_in(r['more']))
                        node(r['id'], xx, yy, f"{len(r['more'])} more", f'{hidden} touched' if hidden else 'Open the full list', '#6c6c6c', lambda: self.app.goto('Tasks'),
                             (f"{len(r['more'])} more", ('More files than fit on the map.', 'Opens the list on the Work page.', 'work'), True), CARD-20, 52)
                    else:
                        words, tint = STATES[r['state']]
                        model, cost, start = self.work.get(r['task'], ('', 0, None))
                        name = PurePosixPath(r['path']).name
                        node(r['id'], xx, yy, name, words, tint, lambda k=r['id']: self.select(k), (name, (words+'.', 'Click to see it and what it is linked to.', 'map'), True),
                             CARD-20-18*depth, r['tall'], slim=r['tall'] == ROW, started=start if r['state'] == 'work' else None,
                             review=r['review'] if r['state'] == 'you' else None, live=r['state'] == 'work')
                    self.rails[parent, r['id']] = c if parent == key else 0
                    yy += r['tall']+6
        # Lines only show who leads whom. What a file or an idea is linked to lights up when it is clicked: as lines it can not be read.
        near = self.near = {}
        for group, rows in self.groups.items():
            for i in rows:
                t = tasks.get(i['task']) or {}
                here = i['id'] if i['id'] in self.nodes else 'g:'+group
                for other in {*(place[d] for d in t.get('deps') or () if d in place), *('g:idea:'+k for k in t.get('refs') or {})}:
                    near.setdefault(other, set()).add(here)
                    near.setdefault(here, set()).add(other)
        self.links = [(a, b, '#4c4c4c', self.nodes[b].get('live', False)) for a, b in self.rails]
        if self.c.winfo_width() > 10 and (not self.fitted or not self.own_view and self.boxes != before):
            self.fit()
        else:
            self.draw()

    def rail(self, a, b):
        """The corners of a tree line, in map units."""
        (ax, ay, aw, ah), (bx, by, _, bh) = self.boxes[a], self.boxes[b]
        kind, mid = self.rails[a, b], by+min(bh, 28)/2
        if kind == 'lead':
            return (ax+aw/2, ay+ah), (ax+aw/2, TOP-24), (bx-18, TOP-24), (bx-18, mid), (bx, mid)
        x = ax+10+kind*LANE
        return ((ax+10, ay+ah), *([(ax+10, ay+ah+6), (x, ay+ah+6)] if kind else []), (x, mid), (bx, mid))

    def title(self, group):
        idea = self.ideas.get(group)
        return self.titles.get(group) or (idea['title'] if idea else group)

    def regroup(self):
        """Sort by team or by idea, as the operator chose. Until then a big project with teams starts with its teams."""
        from .map_ui import UNFOLDED, build
        groups = build(self.s)
        files = sum(map(len, groups.values()))
        some = bool(heads(self.s.get('tasks') or {}))
        from . import codegraph
        repo = (self.s.get('binding') or {}).get('repo')
        graph = bool(repo) and codegraph.there(repo)
        chosen = getattr(self.app, 'map_by', {}).get(self.s.get('id'))
        ways = [by for by, on in (('team', some), ('idea', True), ('code', graph)) if on]
        # A project with a code graph and no plan yet starts with what there is.
        self.by = chosen if chosen in ways else 'code' if graph and not groups else 'team' if some and files > UNFOLDED else 'idea'
        self.code_view(repo if self.by == 'code' else None)
        self.groups, self.titles = teams(self.s, groups) if self.by == 'team' else (groups, {})
        tree = self.by == 'team' or files > UNFOLDED or len(groups) > 10
        if tree != self.tree:
            self.tree, self.fitted, self.own_view = tree, False, False
            self.tidy_button.pack_forget() if tree else self.tidy_button.pack(side='left', padx=(0, 1))
        self.switch.pack_forget()
        if len(ways) > 1:
            self.switch.pack(side='left', padx=(0, px(16)), before=self.legend if self.by != 'code' else None)
            for by, b in self.sorts.items():
                b.pack_forget()
                if by in ways:
                    b.pack(side='left')
                b.configure(fg=EMPHASIS if by == self.by else GREY, bg='#3a3a3a' if by == self.by else '#262626')

    def code_view(self, repo):
        """Put the code graph in the place of the plan, or take it away again (None)."""
        if bool(repo) == bool(self.code):
            return
        if repo:
            from .codegraph_ui import CodeGraph
            for w in (self.side, self.c, self.legend, self.folds):
                w.pack_forget()
            self.code = CodeGraph(self, self.app, repo)
            self.code.pack(fill='both', expand=True)
        else:
            self.code.destroy()
            self.code = None
            self.legend.pack(side='left')
            self.folds.pack(side='right')
            self.side.pack(side='right', fill='y', padx=(px(12), 0), before=self.bar)
            self.c.pack(fill='both', expand=True)
            self.fitted = self.own_view = False

    def plan_view(self):
        """Somebody wants to see something of the plan, so the code graph makes room."""
        if self.by == 'code':
            self.sort_by('idea')

    def sort_by(self, by):
        if not hasattr(self.app, 'map_by'):
            self.app.map_by = {}
        self.app.map_by[self.s.get('id')] = by
        self.fitted = self.own_view = False
        self.lanes = None
        if str(self.selected).startswith('g:'):
            self.selected = None
        self.show(self.s)

    def team_details(self, group, line):
        """The side panel for a team or another group of files."""
        rows, (words, colour) = self.groups[group], self.summary(group)
        line(self.title(group), EMPHASIS, 17, True)
        line(words, colour)
        from .map_ui import STATES, money
        spent = money(sum(self.work.get(i['task'], ('', 0, None))[1] for i in rows))
        if spent:
            line('Cost '+spent+' so far', GREY, 12)
        if group == OWN:
            line('These files belong to no team. The lead gave them straight to a worker.', gap=10)
        first = sorted(rows, key=lambda i: ('you', 'bad', 'stuck', 'lead', 'work', 'idle', 'done').index(i['state']))
        line('Files', GREY, 12, gap=14)
        for i in first[:14]:
            state = '' if i['state'] == 'done' else ' · '+STATES[i['state']][0]
            row = line(PurePosixPath(i['path']).name+state+'  ›', TEXT if not state else SUBTLE, bold=True)
            row.configure(cursor='hand2')
            row.bind('<Button-1>', lambda _, k=i['id']: self.after_idle(self.select, k))
        if len(rows) > 14:
            line(f'and {len(rows)-14} more', GREY, 12)
