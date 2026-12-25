"""The Assets page: folders on the left, everything in pictures, and one asset with its branch.

The grid draws only what is on screen and pictures are made in the background, so it does not matter how many assets there
are. All reading and writing goes through catalog.py."""
import collections
import queue
import threading
import time
import tkinter as tk
from pathlib import PurePosixPath
from tkinter import font as tkfont
from tkinter import ttk

from . import big_picture, catalog, looks, pace, pixels, sounds
from .dpi import font, px
from .review_ui import button, picture, tabs
from .theme import ACCENT, BG, EMPHASIS, GREY, LINE, PANEL, PANEL_ALT, SUBTLE, TEXT, scroll_page, steady

CHIPS = ('All', 'Needs you', 'Being made', 'You asked')
STILL, DONE, FAINT = '#151515', '#8bbf8b', '#7d7d7d'
STYLES = 'Styles that others follow'


class Thumbs:
    """Small pictures made by one background thread, the newest wish first. ready() tells the owner to draw them."""
    KEEP, WAITING = 400, 160

    def __init__(self, widget, store, ready):
        self.widget, self.store, self.ready = widget, store, ready
        self.made, self.want, self.out = collections.OrderedDict(), collections.OrderedDict(), queue.SimpleQueue()
        self.lock, self.ended, self.timer = threading.Condition(), False, None
        self.thread, self.open = None, set()
        self.doing = set()                               # taken by the thread, not collected yet

    def get(self, ident, width, height):
        """The picture filling width x height, or None while it is being made."""
        key = (ident, int(width), int(height))
        if key in self.made:
            self.made.move_to_end(key)
            return self.made[key]
        self.open.add(key)
        with self.lock:
            if key not in self.want and key in self.doing:
                return None
            self.want[key] = True
            self.want.move_to_end(key)
            while len(self.want) > self.WAITING:
                self.open.discard(self.want.popitem(last=False)[0])
            self.lock.notify()
        if not self.thread:
            self.thread = threading.Thread(target=self.work, daemon=True)
            self.thread.start()
        if not self.timer:
            self.timer = self.widget.after(25, self.collect)
        return None

    def work(self):
        while True:
            with self.lock:
                while not self.want and not self.ended:
                    self.lock.wait()
                if self.ended:
                    return
                key, _ = self.want.popitem()
                self.doing.add(key)
            try:
                image = pixels.Bitmap(self.store.get(key[0]))
                w, h = key[1:]
                scale = max(w/image.width, h/image.height)
                cut = (w/scale, h/scale)
                self.out.put((key, image.cut(((image.width-cut[0])/2, (image.height-cut[1])/2, *cut), (w, h))))
            except Exception:
                self.out.put((key, None))

    def collect(self):
        self.timer, fresh = None, False
        while not self.out.empty():
            key, data = self.out.get()
            # Without a scaler Tk makes it, in whole steps. False: there is no picture.
            self.made[key] = tk.PhotoImage(master=self.widget, data=data, format='ppm') if data else picture(self.widget, self.store, *key) or False
            self.open.discard(key)
            with self.lock:
                self.doing.discard(key)
            fresh = True
        while len(self.made) > self.KEEP:
            self.made.popitem(last=False)
        if fresh:
            self.ready()
        if self.open and not self.timer:
            self.timer = self.widget.after(25, self.collect)

    def end(self):
        with self.lock:
            self.ended = True
            self.lock.notify()
        if self.timer:
            self.widget.after_cancel(self.timer)
            self.timer = None


class Words:
    """Text cut to a width, measured once."""
    def __init__(self, widget):
        self.widget, self.fonts, self.kept = widget, {}, {}

    def fit(self, text, spec, room):
        key = (text, spec, int(room))
        if key not in self.kept:
            f = self.fonts.setdefault(spec, tkfont.Font(root=self.widget, font=spec))
            out = text
            if f.measure(out) > room:
                n = len(text)
                while n > 1 and f.measure(text[:n].rstrip()+'…') > room:
                    n = min(n-1, int(n*max(.5, room/max(1, f.measure(text[:n])))))
                out = text[:max(1, n)].rstrip()+'…'
            if len(self.kept) > 4000:
                self.kept.clear()
            self.kept[key] = out
        return self.kept[key]


def wave(canvas, shape, x, y, width, height, colour='#bdbdbd', tag=''):
    """The shape of a sound, drawn on a canvas."""
    top = max(shape or [1]) or 1
    step = width/max(1, len(shape or [1]))
    for i, v in enumerate(shape or []):
        h = max(1, v/top*height/2)
        canvas.create_line(x+i*step, y+height/2-h, x+i*step, y+height/2+h, fill=colour, width=max(1, step*.6), tags=tag)


class Grid(tk.Frame):
    """The assets as cards. ids can be very long: positions are computed and only visible cards exist."""
    def __init__(self, parent, page):
        super().__init__(parent, bg=BG)
        self.page, self.ids, self.at, self.size, self.last, self.cards = page, [], 0, px(168), None, {}
        self.c = tk.Canvas(self, bg=BG, highlightthickness=0, takefocus=1)
        self.bar = ttk.Scrollbar(self, command=self.scrolled)
        self.bar.pack(side='right', fill='y')
        self.c.pack(side='left', fill='both', expand=True)
        self.c.scroll_page = lambda delta: self.go(self.at-delta/120*px(110))
        self.c.help_row = True
        self.c.bind('<Configure>', steady(self.c, self.draw))
        self.c.bind('<Button-1>', self.click)
        self.c.bind('<Double-Button-1>', self.open)
        for key, by in (('<Left>', -1), ('<Right>', 1), ('<Up>', 'up'), ('<Down>', 'down')):
            self.c.bind(key, lambda _, by=by: self.step(by) or 'break')
        self.c.bind('<Next>', lambda _: self.go(self.at+self.c.winfo_height()*.9) or 'break')
        self.c.bind('<Prior>', lambda _: self.go(self.at-self.c.winfo_height()*.9) or 'break')
        self.c.bind('<Home>', lambda _: self.go(0) or 'break')
        self.c.bind('<End>', lambda _: self.go(1e12) or 'break')
        self.c.bind('<Return>', self.open)

    def measure(self):
        gap, width = px(9), max(1, self.c.winfo_width()-px(8))
        n = max(1, int((width+gap)//(self.size+gap)))
        w = (width-gap*(n-1))/n
        h = w*.76+px(47)
        return gap, n, w, h, max(0, -(-len(self.ids)//n)*(h+gap)-gap-self.c.winfo_height())

    def show(self, ids, top=False):
        self.ids = ids
        self.at = 0 if top else self.at
        self.draw()

    def go(self, at):
        self.at = at
        self.draw()

    def scrolled(self, what, value, unit=None):
        _, _, _, h, end = self.measure()
        if what == 'moveto':
            self.go(float(value)*(end+self.c.winfo_height()))
        else:
            self.go(self.at+int(value)*(h if unit == 'units' else self.c.winfo_height()*.9))

    def see(self, n):
        gap, across, _, h, _ = self.measure()
        y = n//across*(h+gap)
        if y < self.at or y+h > self.at+self.c.winfo_height():
            self.at = y if y < self.at else y+h-self.c.winfo_height()

    def draw(self):
        c, page = self.c, self.page
        if c.winfo_width() < 20:
            return
        gap, across, w, h, end = self.measure()
        self.at = max(0, min(self.at, end))
        room = c.winfo_height()
        first, last = int(self.at//(h+gap))*across, min(len(self.ids), (int((self.at+room)//(h+gap))+1)*across)
        shown = self.ids[first:last]
        rows = page.rows(shown)
        c.delete('all')
        self.cards = {}
        bold, thin = font(13, True), font(12)
        for k, n in enumerate(shown, first):
            r = rows.get(n)
            if not r:
                continue
            x, y, ih = k % across*(w+gap), k//across*(h+gap)-self.at, h-px(47)
            c.create_rectangle(x, y, x+w, y+h, fill=PANEL_ALT, outline='#333333')
            c.create_rectangle(x+1, y+1, x+w-1, y+ih, fill=STILL, width=0)
            image = r['png'] and page.thumbs.get(r['png'], w-2, ih-1)
            if image:
                c.create_image(x+1, y+1, image=image, anchor='nw')
            elif r['wav']:
                wave(c, page.shape(r['wav']), x+w*.12, y+ih*.25, w*.76, ih*.5)
            elif not r['png']:
                c.create_text(x+w/2, y+ih/2, text='No picture yet', fill=GREY, font=thin)
            state = page.state(r)
            if state:
                text, back, fore = state
                t = c.create_text(x+px(12), y+px(16), text=text, anchor='w', font=font(12, True), fill=fore)
                a, b, d, e = c.bbox(t)
                c.tag_lower(c.create_rectangle(a-px(6), b-px(1), d+px(6), e+px(1), fill=back, width=0), t)
            c.create_text(x+px(9), y+ih+px(15), text=page.words.fit(r['name'], bold, w-px(16)), anchor='w', font=bold, fill=TEXT)
            c.create_text(x+px(9), y+ih+px(33), text=page.words.fit(r['folder'].rsplit('/', 1)[-1], thin, w-px(16)), anchor='w', font=thin, fill=GREY)
            if n in page.picked:
                c.create_rectangle(x+1, y+1, x+w-1, y+h-1, outline=EMPHASIS, width=px(2))
            self.cards[n] = (x, y, x+w, y+h)
        if not self.ids:
            c.create_text(px(4), px(18), text=page.nothing(), anchor='nw', fill=GREY, font=font(14), width=max(100, c.winfo_width()-px(20)))
        total = end+room
        self.bar.set(self.at/total if total else 0, (self.at+room)/total if total else 1)

    def hit(self, event):
        return next((n for n, (a, b, d, e) in self.cards.items() if a <= event.x <= d and b <= event.y <= e), None)

    def click(self, event):
        self.c.focus_set()
        n, picked = self.hit(event), self.page.picked
        if n is None:
            return
        if event.state & 0x4:                                    # Ctrl: one more or one less
            picked ^= {n}
        elif event.state & 0x1 and self.last in self.ids:        # Shift: everything in between
            a, b = sorted((self.ids.index(self.last), self.ids.index(n)))
            picked |= set(self.ids[a:b+1])
        else:
            picked = {n}
        self.last = n
        self.page.pick_numbers(picked)

    def step(self, by):
        if not self.ids:
            return
        across = self.measure()[1]
        at = self.ids.index(self.last) if self.last in self.ids else -1
        at = max(0, min(len(self.ids)-1, at+dict(up=-across, down=across).get(by, by) if at >= 0 else 0))
        self.last = self.ids[at]
        self.see(at)
        self.page.pick_numbers({self.last})

    def open(self, event=None):
        n = self.hit(event) if event is not None and event.type != tk.EventType.KeyPress else self.last
        if n is not None:
            self.page.open_asset(n)


class Scroll(tk.Frame):
    """A column that scrolls when it is longer than its place."""
    def __init__(self, parent, bg=PANEL):
        super().__init__(parent, bg=bg)
        canvas = tk.Canvas(self, bg=bg, highlightthickness=0)
        bar = ttk.Scrollbar(self, command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side='left', fill='both', expand=True)
        scroll_page(canvas)
        self.body = tk.Frame(canvas, bg=bg)
        inside = canvas.create_window(0, 0, anchor='nw', window=self.body)

        def fit(_=None):
            canvas.itemconfigure(inside, width=canvas.winfo_width())
            canvas.configure(scrollregion=(0, 0, 1, self.body.winfo_reqheight()))
            if self.body.winfo_reqheight() > canvas.winfo_height()+2:
                bar.pack(side='right', fill='y', before=canvas)
            else:
                bar.pack_forget()
                canvas.yview_moveto(0)
        canvas.bind('<Configure>', fit)
        self.body.bind('<Configure>', fit)

    def clear(self):
        for child in self.body.winfo_children():
            child.destroy()


class AssetsPage(tk.Frame):
    def __init__(self, panel):
        super().__init__(panel, bg=BG)
        self.panel, self.app, self.store = panel, panel.app, panel.store
        self.s, self.seen, self.cache = {}, None, {}
        self.folder, self.chip, self.query, self.picked, self.mode, self.current, self.tab, self.node = '', 'All', '', set(), 'grid', None, 'Its branch', None
        self.you, self.going, self.said, self.notes, self.shapes, self.drawn = set(), set(), '', {}, {}, None
        self.thumbs, self.words = Thumbs(self, self.store, self.repaint), Words(self)
        self.side = Scroll(self)
        self.side.configure(width=px(338), padx=px(16), pady=px(13))
        self.side.pack(side='right', fill='y', padx=(px(12), 0))
        self.side.pack_propagate(False)
        self.main = tk.Frame(self, bg=BG)
        self.main.pack(side='left', fill='both', expand=True)
        self.grid_view = tk.Frame(self.main, bg=BG)
        left = tk.Frame(self.grid_view, bg=BG, width=px(212))
        left.pack(side='left', fill='y', padx=(0, px(12)))
        left.pack_propagate(False)
        tk.Label(left, text='Find an asset', bg=BG, fg=GREY, font=font(13), anchor='w').pack(fill='x')
        self.search = tk.StringVar(self)
        ttk.Entry(left, textvariable=self.search, font=font(14)).pack(fill='x', pady=(px(3), px(9)))
        self.typing = self.note_key = None
        self.search.trace_add('write', lambda *_: self.typed())
        box = tk.Frame(left, bg=BG)
        box.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(box, show='tree', columns=('n',), selectmode='browse')
        self.tree.column('#0', width=px(140), minwidth=px(80), stretch=True)
        self.tree.column('n', width=px(62), minwidth=px(40), anchor='e', stretch=False)
        bar = ttk.Scrollbar(box, command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        self.tree.pack(side='left', fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', self.place)
        right = tk.Frame(self.grid_view, bg=BG)
        right.pack(side='left', fill='both', expand=True)
        top = tk.Frame(right, bg=BG)
        top.pack(fill='x', pady=(0, px(6)))
        self.title = tk.Label(top, bg=BG, fg=EMPHASIS, font=font(18, True), anchor='w')
        self.title.pack(side='left')
        self.count = tk.Label(top, bg=BG, fg=GREY, font=font(13))
        self.count.pack(side='left', padx=px(10))
        self.scale = tk.Scale(top, from_=100, to=300, orient='horizontal', showvalue=False, length=px(104), width=px(11), sliderlength=px(16), bg='#8f8f8f', activebackground='#cfcfcf',
                              troughcolor=PANEL, highlightthickness=0, bd=0, sliderrelief='flat', command=self.sized)
        self.scale.set(168)
        self.scale.pack(side='right')
        tk.Label(top, text='Size', bg=BG, fg=GREY, font=font(13)).pack(side='right', padx=px(7))
        self.bar = tk.Frame(right, bg=BG)
        self.bar.pack(fill='x', pady=(0, px(8)))
        self.grid_ = Grid(right, self)
        self.grid_.pack(fill='both', expand=True)
        self.one = tk.Frame(self.main, bg=BG)
        self.grid_view.pack(fill='both', expand=True)

    def destroy(self):
        self.thumbs.end()
        if self.typing:
            self.after_cancel(self.typing)
        super().destroy()

    # ---- what the page knows
    def rows(self, numbers):
        missing = [n for n in numbers if n not in self.cache]
        if missing:
            if len(self.cache) > 3000:
                self.cache = {}
                missing = list(numbers)
            for i in range(0, len(missing), 500):
                self.cache.update(catalog.rows(self.store, missing[i:i+500]))
        return self.cache

    def shape(self, wav):
        return self.shapes.get(wav) or []

    def state(self, r):
        if r['n'] in self.you:
            return 'Needs you', ACCENT, '#ffffff'
        if r['n'] in self.going:
            return 'Being made', DONE, '#1b1b1b'
        return ('For the lead', '#d8d8d8', '#1b1b1b') if r['asked'] else None

    def nothing(self):
        if self.query or self.folder or self.chip != 'All':
            return 'Nothing here. Try other words, another folder, or All.'
        return 'No assets yet. Your lead adds them when it plans the project. In an older project, tell your lead: put everything we have on the Assets page.'

    def show(self, s):
        """A background refresh. Draws again only when something changed."""
        now = (catalog.version(self.store), s['cursor'])
        if now == self.seen:
            return
        self.seen, self.s, self.cache = now, s, {}
        self.shapes = {x['wav']: x['shape'] for r in sounds.view(s).values() for x in r['sounds']}
        self.you, self.going = catalog.marks(self.store, s)
        self.fill_tree()
        self.redraw()
        self.panel.note.configure(text=getattr(self.panel, 'said', ''))

    def fill_tree(self):
        folders, styles = catalog.folders(self.store)
        who = self.s.get('asset_who') or {}
        total = sum(n for f, n in folders.items() if '/' not in f)
        want = [('', '/', f'Everything', total)]
        want += [('/'+f.rpartition('/')[0] if '/' in f else '', '/'+f, f.rsplit('/', 1)[-1]+(f" · {who['/'+f]}" if '/'+f in who else ''), n) for f, n in folders.items()]
        if styles:
            want.append(('', 'styles', STYLES, ''))
            want += [('styles', 'style:'+k, k, n) for k, n in styles.items()]
        if want == self.drawn:
            return
        open_ = {i for i in self.every() if self.tree.item(i, 'open')} if self.drawn else {'styles'}
        fresh = self.drawn is None
        self.drawn = want
        self.tree.delete(*self.tree.get_children())
        for parent, ident, text, n in want:
            self.tree.insert(parent, 'end', iid=ident, text=text, values=(f'{n:,}' if n != '' else '',), open=ident in open_ or fresh and parent == '')
        self.point()

    def point(self):
        """Light the current folder. The list reports that later as if it were a click, so place() has to know."""
        here = '/'+self.folder
        if self.tree.exists(here) and self.tree.selection() != (here,):
            self.expect = here
            self.tree.selection_set(here)

    def every(self, parent=''):
        for i in self.tree.get_children(parent):
            yield i
            yield from self.every(i)

    # ---- finding
    def typed(self):
        if self.typing:
            self.after_cancel(self.typing)
        self.typing = self.after(130, self.typed_now)

    def typed_now(self):
        self.typing, self.query = None, self.search.get().strip()
        self.list(True)

    def place(self, _=None):
        chosen = self.tree.selection()
        expected, self.expect = getattr(self, 'expect', None), None
        if not chosen or chosen[0] == expected:
            return
        if chosen[0].startswith('style:'):
            return self.open_style(chosen[0][6:])
        if chosen[0] == 'styles':
            return
        self.folder, self.picked, self.said, self.mode = chosen[0][1:], set(), '', 'grid'
        self.redraw(True)

    def sized(self, value):
        if hasattr(self, 'grid_') and self.grid_.size != px(float(value)):
            self.grid_.size = px(float(value))
            self.grid_.draw()

    def chosen_chip(self, name):
        self.chip = name.split(' (')[0]
        self.list(True)

    def list(self, top=False):
        only = self.you if self.chip == 'Needs you' else self.going if self.chip == 'Being made' else None
        began = time.perf_counter()
        ids = catalog.find(self.store, self.folder, self.query, only, self.chip == 'You asked')
        self.took = time.perf_counter()-began
        self.title.configure(text=self.folder.replace('/', ' › ') or 'Everything')
        self.count.configure(text=f"{len(ids):,} asset{'s' if len(ids) != 1 else ''}")
        names = [c+(f' ({n})' if n else '') for c, n in zip(CHIPS, (0, len(self.you), len(self.going), 0))]
        tabs(self.bar, names, next(n for n in names if n.split(' (')[0] == self.chip), self.chosen_chip, size=13)
        self.grid_.show(ids, top)

    # ---- drawing
    def redraw(self, top=False):
        view = self.grid_view if self.mode == 'grid' else self.one
        for w in (self.grid_view, self.one):
            if w is not view:
                w.pack_forget()
        view.pack(fill='both', expand=True)
        if self.mode == 'grid':
            self.list(top)
        elif self.mode == 'style':
            from .assets_branch import draw_style
            draw_style(self, self.one)
        else:
            from .assets_branch import draw_asset
            draw_asset(self, self.one)
        self.beside()

    def repaint(self):
        """Pictures arrived."""
        if self.mode == 'grid':
            self.grid_.draw()
        elif getattr(self, 'paint', None):
            self.paint()

    def pick_numbers(self, numbers):
        self.picked, self.said = set(numbers), ''
        self.grid_.draw()
        self.beside()

    def pick(self, key):
        """Sent here from another page: an asset ID."""
        self.open_asset(catalog.number(key))

    def open_asset(self, n):
        if n in self.rows([n]):
            self.mode, self.current, self.picked, self.node, self.said = 'asset', n, {n}, None, ''
            self.tab = 'Its branch'
            self.redraw()

    def open_style(self, name):
        self.mode, self.current, self.node, self.said = 'style', name, None, ''
        self.redraw()

    def close(self):
        self.mode, self.node, self.said, self.paint = 'grid', None, '', None
        self.point()
        self.redraw()

    def beside(self):
        from .assets_side import draw
        draw(self)

    # ---- doing
    def act(self, what, *args, said='', keep=False, then=None):
        """Run one change of the operator and show what came of it. keep: the words typed for the lead stay. then: done before the page draws again."""
        try:
            what(self.store, *args)
        except Exception as exc:
            self.said = 'Not saved. '+str(exc)[:220]
            self.beside()
            return False
        self.said = said
        if then:
            then()
        if not keep:
            self.notes.pop(self.note_key, None)
        self.node, self.seen = None, None
        self.app.fetch()
        return True
