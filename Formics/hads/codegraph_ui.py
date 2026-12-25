"""The code graph on the Map: every part of the code as a dot, in the groups that Graphify found.

A group is a disc with its most used parts in the middle, and groups that belong together lie close. Nothing is calculated by
trial, so a graph always looks the same and is there at once. Lines are faint until a dot is clicked. codegraph.py reads the file."""
import math
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import ttk

from . import codegraph, dpi
from .dpi import font, px
from .graph_view import Viewport
from .theme import ACCENT, BG, EMPHASIS, GREY, LINE, PANEL, SUBTLE, TEXT

COLOURS = ('#7fb2e5', '#e0a86b', '#8bbf8b', '#c790d1', '#e08a8a', '#6fc3bd', '#d3c06a', '#9a9be8', '#d98fb4', '#a5b86c', '#c79a7a', '#84a9b8')
LIT, DIM, FAINT = {1: '#7fb2e5', 2: '#4f7299'}, '#2f2f2f', '#2b2b2b'
STEP, DOTS, DRAWN, LINES, ROWS = 17, 12000, 700, 6000, 12         # distance of dots, and how much is drawn or listed at most


def discs(graph, most=DOTS):
    """({id: (x, y, radius)}, {group: (x, y, radius)}). Deterministic."""
    shown = [k for k, _ in graph.size.most_common(most)]
    members = {}
    for k in sorted(shown, key=lambda k: (-graph.size[k], k)):
        members.setdefault(graph.nodes[k]['group'], []).append(k)
    ties = {}
    for a, rows in graph.out.items():
        for b, *_ in rows:
            g, h = graph.nodes[a]['group'], graph.nodes[b]['group']
            if g != h and g in members and h in members:
                ties.setdefault(g, {}).setdefault(h, 0)
                ties.setdefault(h, {}).setdefault(g, 0)
                ties[g][h] += 1
                ties[h][g] += 1
    placed = {}
    for g in sorted(members, key=lambda g: (-len(members[g]), g)):
        r = STEP*math.sqrt(len(members[g]))+26
        near = [(placed[h], n) for h, n in ties.get(g, {}).items() if h in placed]
        weight = sum(n for _, n in near) or 1
        cx, cy = (sum(p[0]*n for p, n in near)/weight, sum(p[1]*n for p, n in near)/weight) if near else (0, 0)
        for i in range(20000):                      # outward from where it belongs until there is room. Wider than high, like the window
            far, turn = max(14, .15*r)*math.sqrt(i), i*2.39996
            x, y = cx+1.35*far*math.cos(turn), cy+far*math.sin(turn)
            if all((x-p[0])**2+(y-p[1])**2 >= (r+p[2])**2 for p in placed.values()):
                break
        placed[g] = (x, y, r)
    dots = {}
    for g, ks in members.items():
        x, y, _ = placed[g]
        for i, k in enumerate(ks):
            far, turn = STEP*math.sqrt(i+.3), i*2.39996
            dots[k] = (x+far*math.cos(turn), y+far*math.sin(turn), 3+min(5, .7*math.sqrt(graph.size[k])))
    return dots, placed


def shade(colour):
    """A dark tint of a colour, for a disc."""
    return '#'+''.join(f'{round(.17*int(colour[i:i+2], 16)+.83*26):02x}' for i in (1, 3, 5))


def bundles(graph, discs):
    """For a very large graph: only which groups are linked, in the same form."""
    left = {}
    for a, rows in graph.out.items():
        for b, *_ in rows:
            g, h = graph.nodes[a]['group'], graph.nodes[b]['group']
            if g < h and g in discs and h in discs:
                left.setdefault(g, set()).add(h)
    return [(g, sorted(others)) for g, others in sorted(left.items())]


def stars(graph, dots):
    """All links as few long lines: [(hub, [the others])]. Each is drawn as one line that goes out and back, because a canvas
    with a thousand short lines can not follow the mouse."""
    left = {}
    for a, rows in graph.out.items():
        for b, relation, *_ in rows:
            if relation not in codegraph.INSIDE and a in dots and b in dots:
                left.setdefault(a, set()).add(b)
                left.setdefault(b, set()).add(a)
    out = []
    for hub in sorted(left, key=lambda k: (-len(left[k]), k)):
        others = left[hub]
        if others:
            out.append((hub, sorted(others)))
            for o in out[-1][1]:
                left[o].discard(hub)
            left[hub] = set()
    return out


class CodeGraph(tk.Frame):
    def __init__(self, parent, app, repo):
        super().__init__(parent, bg=BG)
        self.app, self.repo, self.graph = app, Path(repo), None
        self.view, self.selected, self.reach = Viewport(dpi.factor), None, {}
        self.dots, self.discs, self.stars, self.own_view, self.grab, self.waiting = {}, {}, [], False, None, None
        self.old, self.busy, self.said, self.asked, self.ended = None, False, '', 0, False
        self.side = tk.Frame(self, bg=PANEL, width=px(320), padx=px(17), pady=px(14))
        self.side.pack(side='right', fill='y', padx=(px(12), 0))
        self.side.pack_propagate(False)
        self.words = tk.StringVar(self)
        self.box = ttk.Entry(self.side, textvariable=self.words, font=font(13))
        tk.Label(self.side, text='Find a part or a file', bg=PANEL, fg=GREY, font=font(12), anchor='w').pack(fill='x')
        self.box.pack(fill='x', pady=(px(4), px(8)))
        self.words.trace_add('write', lambda *_: self.details())
        from .assets_page import Scroll
        self.list = Scroll(self.side)
        self.list.pack(fill='both', expand=True)
        self.c = c = tk.Canvas(self, bg='#1a1a1a', highlightthickness=0)
        c.pack(fill='both', expand=True)
        c.scroll_page = lambda delta: self.zoom(1.12**(delta/120))
        c.help_at = self.help_at
        c.bind('<ButtonPress-1>', self.press)
        c.bind('<B1-Motion>', self.drag)
        c.bind('<ButtonRelease-1>', self.release)
        c.bind('<Motion>', lambda e: c.configure(cursor='hand2' if self.hit(e.x, e.y) else ''))
        c.bind('<Configure>', lambda _: self.soon())
        tools = tk.Frame(c, bg=LINE, padx=1, pady=1)
        tools.place(relx=1, rely=1, x=-px(10), y=-px(10), anchor='se')
        for text, act in (('−', lambda: self.zoom(1/1.25, True)), ('+', lambda: self.zoom(1.25, True)), ('Fit all', self.whole)):
            tk.Button(tools, text=text, bg=PANEL, fg=TEXT, bd=0, relief='flat', font=font(13), padx=px(10), pady=px(4), activebackground=LINE,
                      activeforeground=EMPHASIS, cursor='hand2', command=act).pack(side='left', padx=(0, 1))
        self.timer = self.after(10, self.look)

    def destroy(self):
        self.ended = True
        for timer in (self.timer, self.waiting):
            if timer:
                self.after_cancel(timer)
        super().destroy()

    # ---- the file, and whether it is still right
    def look(self):
        """Again and again while it is open: a new graph is drawn, and now and then the code is compared with it."""
        graph = codegraph.load(self.repo) if self.graph is None or self.winfo_viewable() else self.graph
        if graph is not self.graph:
            self.graph = graph
            if graph:
                self.dots, self.discs = discs(graph)
                self.stars = stars(graph, self.dots) if graph.links <= LINES else bundles(graph, self.discs)
                self.ends = self.dots if graph.links <= LINES else self.discs
                self.order = sorted(self.dots, key=lambda k: (-graph.size[k], k))
                self.selected = self.selected if self.selected in self.dots else None
                self.reach = {}
            self.whole() if not self.own_view else self.draw()
            self.details()
        if graph and not self.busy and time.time()-self.asked > 20 and self.winfo_viewable():
            self.asked = time.time()
            self.start(lambda: codegraph.changed(self.repo), 'old')
        self.timer = self.after(1500, self.look)

    def start(self, act, what):
        """Beside the window, because Git and Graphify take a moment. The answer is fetched by the window itself."""
        done = []
        def work():
            try:
                done.append((act(), ''))
            except Exception as exc:
                done.append((None, str(exc)[:220]))
        self.busy = what
        threading.Thread(target=work, daemon=True).start()
        def fetch():
            if self.ended:
                return
            if not done:
                self.after(120, fetch)
                return
            (value, problem), self.busy = done[0], False
            if what == 'old':
                news, self.old = value != self.old, value if not problem else self.old
            else:
                news, self.said, self.asked = True, 'Not refreshed. '+problem if problem else 'Read again just now.', 0
            if news:
                self.details()
        self.after(120, fetch)

    def refresh(self):
        if not self.busy:
            self.said = ''
            self.start(lambda: codegraph.refresh(self.repo), 'refresh')
            self.details()

    def page(self):
        p = codegraph.place(self.repo).with_name('graph.html')
        if p.is_file():
            webbrowser.open(p.resolve().as_uri())
        else:
            self.said = 'Graphify made no page for this project.'
            self.details()

    # ---- drawing
    def soon(self):
        if not self.waiting:
            self.waiting = self.after(40, self.sized)

    def sized(self):
        self.waiting = None
        self.draw() if self.own_view else self.whole()

    def whole(self):
        self.own_view = False
        w, h = self.c.winfo_width(), self.c.winfo_height()
        if self.discs and w > 10:
            left, top = min(x-r for x, y, r in self.discs.values()), min(y-r for x, y, r in self.discs.values())-30
            wide, high = max(x+r for x, y, r in self.discs.values())-left, max(y+r for x, y, r in self.discs.values())-top
            self.view.scale = min(1.6*dpi.factor, (w-px(24))/wide, (h-px(30))/high)
            self.view.centre((left, top, wide, high), w, h)
        self.draw()

    def zoom(self, by, middle=False):
        c = self.c
        x, y = (c.winfo_width()/2, c.winfo_height()/2) if middle else (c.winfo_pointerx()-c.winfo_rootx(), c.winfo_pointery()-c.winfo_rooty())
        self.view.low, self.view.high = .05, 4*dpi.factor
        before = self.view.scale
        if self.view.zoom(before*by, x, y):
            self.own_view = True
            c.scale('all', x, y, self.view.scale/before, self.view.scale/before)        # at once. Names get their right size and place when it stops
            if self.waiting:
                self.after_cancel(self.waiting)
            self.waiting = self.after(140, self.sized)

    def colour(self, group):
        return COLOURS[group % len(COLOURS)] if group >= 0 else '#7a7a7a'

    def near(self):
        """{id: how strongly lit}, or {} when everything counts the same."""
        if self.reach:
            return {self.selected: 0, **self.reach}
        k, g = self.selected, self.graph
        return {k: 0, **{r[0]: 1 for r in g.uses(k)+g.uses(k, True)}} if k else {}

    def draw(self):
        c, g, k = self.c, self.graph, self.view.scale
        c.delete('all')
        if not g:
            c.create_text(px(24), px(24), text='The graph can not be read right now.', anchor='nw', fill=GREY, font=font(14))
            return
        at, near, wide, high = self.view.screen, self.near(), c.winfo_width(), c.winfo_height()
        def line(a, b, fill, width=1):
            c.create_line(*at(*self.dots[a][:2]), *at(*self.dots[b][:2]), fill=fill, width=width, tags='line')
        for hub, others in () if near else self.stars:
            x, y = at(*self.ends[hub][:2])
            c.create_line(*[v for o in others for v in (x, y, *at(*self.ends[o][:2]))], x, y, fill=FAINT, tags='line')
        many = len(self.dots) > DRAWN              # not every dot is drawn, so the discs show how large a group is
        for gr, (x, y, r) in self.discs.items():
            (x1, y1), (x2, y2) = at(x-r+8, y-r+8), at(x+r-8, y+r-8)
            if x2-x1 > px(16):
                c.create_oval(x1, y1, x2, y2, outline='#333333', fill=shade(self.colour(gr)) if many and not near else '', tags='ring')
        if self.selected and not self.reach:
            for other in near:
                if other != self.selected and other in self.dots:
                    line(self.selected, other, '#8a8a8a')
        names = []
        drawn = 0
        for ident in self.order:
            x, y, r = self.dots[ident]
            sx, sy = at(x, y)
            r = max(1.5, r*k)
            on = near.get(ident)
            if len(self.dots) > DRAWN and on is None:       # the most linked ones first, and only around what can be seen
                if drawn >= DRAWN or not (-wide/3 < sx < wide*4/3 and -high/3 < sy < high*4/3):
                    continue
                drawn += 1
            fill = self.colour(g.nodes[ident]['group']) if on is not None and not self.reach or not near else EMPHASIS if ident == self.selected else LIT.get(on, DIM)
            (c.create_rectangle if r < 3 else c.create_oval)(sx-r, sy-r, sx+r, sy+r, fill=fill, outline=EMPHASIS if ident == self.selected else '', width=max(1, 2*k), tags=('dot', 'd:'+ident))
            if ident == self.selected or on == 1 and len(near) <= 30 or not near and k >= 2.2*dpi.factor:
                names.append((sx, sy+r+px(8), g.nodes[ident]['name'], EMPHASIS if ident == self.selected else TEXT))
        taken = []
        def name(x, y, text, fill, size, anchor='center', **more):
            """A name that would cover another one is left out. The side has all of them."""
            i = c.create_text(x, y, text=text, fill=fill, font=font(size, True), anchor=anchor, tags='name', **more)
            x1, y1, x2, y2 = c.bbox(i)
            if any(x1 < b[2] and b[0] < x2 and y1 < b[3] and b[1] < y2 for b in taken):
                c.delete(i)
                return
            taken.append((x1, y1, x2, y2))
        for x, y, text, fill in sorted(names, key=lambda n: n[3] != EMPHASIS):
            name(x, y, text[:40], fill, 12)
        for gr, (x, y, r) in self.discs.items():
            if r*k > px(30 if many else 20):
                name(*at(x, y-r+6), g.group(gr), self.colour(gr) if not near else GREY, 13, 's', width=max(px(90), 2*r*k), justify='center')

    # ---- the mouse
    def hit(self, x, y):
        if not self.graph:
            return None
        wx, wy = self.view.world(x, y)
        best = min(((dx-wx)**2+(dy-wy)**2, k, r) for k, (dx, dy, r) in self.dots.items()) if self.dots else None
        return best[1] if best and best[0] <= (max(best[2], 5*dpi.factor/self.view.scale)+2)**2 else None

    def help_at(self, x, y):
        k = self.hit(x, y)
        if k:
            return self.graph.nodes[k]['name'], (self.graph.where(k), 'Click to see what it uses and what uses it.', 'codegraph'), True

    def press(self, event):
        self.grab = [event.x, event.y, False]

    def drag(self, event):
        g = self.grab
        if g and (g[2] or abs(event.x-g[0])+abs(event.y-g[1]) >= px(5)):
            dx, dy = event.x-g[0], event.y-g[1]
            self.view.pan(dx, dy)
            self.c.move('all', dx, dy)
            self.grab, self.own_view = [event.x, event.y, True], True

    def release(self, event):
        g, self.grab = self.grab, None
        if g and g[2]:
            self.draw()
        elif g:
            self.select(self.hit(event.x, event.y))

    def select(self, k):
        self.selected, self.reach = k, {}
        if k and k not in self.dots:                # too small a part to be drawn in a very large graph
            self.selected = next((o for o, *_ in self.graph.uses(k, True)+self.graph.uses(k) if o in self.dots), None)
        if self.words.get():
            self.words.set('')
        if self.selected:
            x, y = self.view.screen(*self.dots[self.selected][:2])
            if not (0 < x < self.c.winfo_width() and 0 < y < self.c.winfo_height()):
                self.own_view = True
                self.view.centre((*self.dots[self.selected][:2], 0, 0), self.c.winfo_width(), self.c.winfo_height())
        self.draw()
        self.details()

    def escape(self):
        on = bool(self.selected)
        if on:
            self.select(None)
        return on

    def touch(self):
        self.reach = self.graph.spread(self.selected)
        self.draw()
        self.details()

    # ---- the side
    def details(self):
        from .panels import button
        from .review_ui import button as quiet
        g, body = self.graph, self.list.body
        self.list.clear()
        if not g:
            return
        def line(text, fg=SUBTLE, size=13, bold=False, gap=2, act=None):
            w = tk.Label(body, text=text, bg=PANEL, fg=fg, font=font(size, bold), wraplength=px(262), justify='left', anchor='w')
            w.pack(fill='x', pady=(px(gap), 0))
            if act:
                w.configure(cursor='hand2')
                w.bind('<Button-1>', lambda _: self.after_idle(act))
        def rows(title, ids, why=None):
            if ids:
                line(title, GREY, 12, gap=14)
                for k in ids[:ROWS]:
                    line(g.nodes[k]['name']+'  ›', TEXT, bold=True, gap=4, act=lambda k=k: self.select(k))
                    line(why(k) if why else g.where(k), GREY, 12, gap=0)
                if len(ids) > ROWS:
                    line(f'and {len(ids)-ROWS:,} more', GREY, 12, gap=4)
        words, k = self.words.get().strip(), self.selected
        if words:
            found = g.find(words)
            rows(f'{len(found):,} found', found) if found else line('Nothing has that name.', GREY)
            return
        if k:
            n = g.nodes[k]
            line(n['name'], EMPHASIS, 17, True)
            line('A file' if g.is_file(k) else 'In '+g.where(k), GREY, 12)
            line('Group: '+g.group(n['group']), self.colour(n['group']))
            if self.reach:
                button(body, 'Show everything', lambda: self.select(k), True).pack(fill='x', pady=(px(12), 0))
                near, far = ([x for x, d in self.reach.items() if d == step] for step in (1, 2))
                line(f'{len(near):,} use it directly, {len(far):,} more use those.', gap=10)
                rows('Uses it directly', near)
                rows('Often a look is enough', far)
                return
            quiet(body, 'What does it touch?', self.touch).pack(fill='x', pady=(px(12), 0))
            rows('Used by', [r[0] for r in g.uses(k, True)])
            rows('Uses', [r[0] for r in g.uses(k)])
            if g.is_file(k):
                rows('What is in it', [x for x in sorted(g.files[n['file']], key=lambda x: -g.size[x]) if x != k])
            return
        line('The code as a graph', EMPHASIS, 17, True)
        line(f'{len(g.files):,} files, {len(g.nodes):,} parts and {g.links:,} links, found by Graphify. Click a dot to see what it uses.')
        if len(self.dots) > DRAWN:
            line('From far away you see the parts with the most links. Zoom in or click a group to see the rest.', GREY, 12)
        if len(g.nodes) > len(self.dots):
            line(f'Shown are at most the {len(self.dots):,} parts with the most links. Find knows all of them.', GREY, 12)
        old = self.old
        if self.repo.name == codegraph.FILE:
            line('Read on '+time.strftime('%d %B, %H:%M', time.localtime(g.made))+'.', GREY, 12, gap=12)
        elif self.busy == 'refresh':
            line('Graphify is reading the code…', ACCENT, gap=12)
        elif self.said:
            line(self.said, ACCENT if self.said.startswith('Not') else SUBTLE, gap=12)
        elif old:
            line(f"{len(old)} file{'s' if len(old) != 1 else ''} changed since this graph was made.", ACCENT, gap=12)
        elif old is not None:
            line('It is up to date.', gap=12)
        if self.repo.name != codegraph.FILE:
            b = quiet(body, 'Refresh graph', self.refresh)
            b.pack(fill='x', pady=(px(8), 0))
            if self.busy == 'refresh':
                b.configure(state='disabled')
        if codegraph.place(self.repo).with_name('graph.html').is_file():
            quiet(body, 'Open in browser', self.page).pack(fill='x', pady=(px(6), 0))
        line('Groups', GREY, 12, gap=16)
        for gr, count in g.groups.most_common(24):
            line(f'● {g.group(gr)}  {count}', self.colour(gr), gap=4, act=lambda gr=gr: self.show_group(gr))

    def show_group(self, gr):
        if gr in self.discs:
            x, y, r = self.discs[gr]
            w, h = self.c.winfo_width(), self.c.winfo_height()
            self.own_view, self.view.scale = True, min(3*dpi.factor, .85*min(w, h)/(2*r))
            self.view.centre((x-r, y-r, 2*r, 2*r), w, h)
            self.draw()


def window(target, title=''):
    """One graph in a window of its own: a folder with graphify-out, or a graph.json."""
    from . import theme, window_place
    from .store import HOME
    target = Path(target).resolve()
    root = tk.Tk()
    root.withdraw()
    theme.install(root)
    root.title('Code graph   /   '+(title or (target.parent.name if target.name == codegraph.FILE else target.name)))
    root.configure(bg=BG)
    place = window_place.load(HOME)                 # where Formics was last, so it opens on the same screen
    root.geometry(place[0] if place else f'{px(1300)}x{px(800)}')
    view = CodeGraph(root, None, target)
    view.pack(fill='both', expand=True, padx=px(14), pady=px(14))
    root.bind('<MouseWheel>', theme.wheel)
    root.bind('<Escape>', lambda _: view.escape())
    return root, view
