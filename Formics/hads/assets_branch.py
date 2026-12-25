"""One asset with its branch: what was said, drawn and built, from left to right. And one style with all that follow it."""
import tkinter as tk
from pathlib import PurePosixPath
from tkinter import ttk

from . import big_picture, catalog, looks, sounds
from .dpi import font, px
from .review_ui import button, tabs
from .theme import BG, EMPHASIS, GREY, LINE, PANEL, PANEL_ALT, SUBTLE, TEXT, steady

TABS = ('Its branch', 'In the game', 'Sounds', 'Files')
WHO = dict(user='You said', operator='You said', lead='The lead')
WIDE, STEP, SMALL = 158, 190, 122


def head(page, box, title):
    for child in box.winfo_children():
        child.destroy()
    page.paint = None
    back = tk.Button(box, text='‹  All assets', command=page.close, bg=BG, fg=SUBTLE, bd=0, relief='flat', font=font(14, True), cursor='hand2', activebackground=BG,
                     activeforeground=EMPHASIS, anchor='w', padx=0)
    back.pack(anchor='w')
    tk.Label(box, text=title, bg=BG, fg=EMPHASIS, font=font(20, True), anchor='w').pack(fill='x', pady=(px(5), px(6)))


def draw_asset(page, box):
    r = page.rows([page.current]).get(page.current)
    if not r:                                     # taken away meanwhile
        page.mode, page.picked = 'grid', set()
        return page.after_idle(page.redraw)
    refs = catalog.links(page.store, r['n'])
    own = catalog.portraits(page.store)                 # pictures of single assets belong to their branches
    shots = [p for p in dict((p['id'], p) for t in refs['file'] for p in looks.shots(page.s, t)).values() if p['png'] not in own][:9]
    counts = dict(zip(TABS, (0, len(shots), len(refs['sound']), len(refs['file']))))
    head(page, box, r['name'])
    bar = tk.Frame(box, bg=BG)
    bar.pack(fill='x', pady=(0, px(10)))
    names = {t+(f' ({counts[t]})' if counts[t] else ''): t for t in TABS if t == 'Its branch' or counts[t]}
    if page.tab not in names.values():
        page.tab = 'Its branch'

    def go(name):
        page.tab, page.node = names[name], None
        page.redraw()
    tabs(bar, tuple(names), next(n for n, t in names.items() if t == page.tab), go, size=13)
    if page.tab == 'Its branch':
        Branch(box, page, r).pack(fill='both', expand=True)
    elif page.tab == 'In the game':
        Pictures(box, page, [(p['png'], p['title']) for p in shots]).pack(fill='both', expand=True)
    elif page.tab == 'Sounds':
        from .assets_side import player
        heard = {q['title']+'/'+x['title']: x for q in sounds.view(page.s).values() for x in q['sounds']}
        for ref in refs['sound']:
            if ref in heard:
                tk.Label(box, text=heard[ref]['title'], bg=BG, fg=TEXT, font=font(14, True), anchor='w').pack(fill='x', pady=(px(8), 0))
                player(page, box, heard[ref]['wav'])
    else:
        tk.Label(box, text='For people who read code. You never have to.', bg=BG, fg=GREY, font=font(13), anchor='w').pack(fill='x', pady=(0, px(8)))
        for k in refs['file']:
            t = page.s['tasks'].get(k)
            if t:
                row = tk.Label(box, text=PurePosixPath(t['path']).name+'  ›', bg=PANEL_ALT, fg=TEXT, font=font(14, True), anchor='w', padx=px(12), pady=px(8), cursor='hand2')
                row.pack(fill='x', pady=(0, px(5)))
                row.bind('<Button-1>', lambda _, k=k: page.after_idle(page.app.goto, 'Tasks', k))


class Branch(tk.Frame):
    """The nodes on a canvas that scrolls sideways. The newest is on the right."""
    def __init__(self, parent, page, r):
        super().__init__(parent, bg=BG)
        self.page, self.nodes, self.spots = page, catalog.history(page.store, page.s, r['n']), []
        text = 'The newest is on the right. Dashed ones were not chosen. Click a picture to see it large or go back to it.' if self.nodes else \
            'Nothing has happened yet. Say what you want on the right, or let your lead have pictures drawn.'
        w = tk.Label(self, text=text, bg=BG, fg=GREY, font=font(13), anchor='w', justify='left')
        w.pack(fill='x', pady=(0, px(6)))
        w.bind('<Configure>', lambda e: w.configure(wraplength=max(60, e.width-4)))
        self.c = tk.Canvas(self, bg='#1a1a1a', highlightthickness=0)
        bar = ttk.Scrollbar(self, orient='horizontal', command=self.c.xview)
        self.c.configure(xscrollcommand=bar.set)
        bar.pack(side='bottom', fill='x')
        self.c.pack(fill='both', expand=True)
        self.c.scroll_page = lambda delta: self.c.xview_scroll(int(-delta/120*2), 'units')
        self.c.configure(xscrollincrement=px(40))
        self.c.help_row = True
        self.c.bind('<Button-1>', self.click)
        self.c.bind('<Motion>', lambda e: self.c.configure(cursor='hand2' if self.at(e) else ''))
        page.paint = self.draw
        self.first = True
        self.c.bind('<Configure>', steady(self.c, self.draw))

    def draw(self):
        c, page, words = self.c, self.page, self.page.words
        if not c.winfo_exists() or c.winfo_width() < 20:
            return
        c.delete('all')
        self.spots = []
        bold, thin = font(13, True), font(12)
        x, mid, before, deep, free = px(20), px(104), None, px(260), 0          # free: where the row below has room again
        w, small = px(WIDE), px(SMALL)
        low = max(px(34), min(px(76), c.winfo_height()-px(228+44+8)))         # in a low window the row below gets lower

        def card(node, x, y, w, ih, dim=False):
            h = ih+px(44)
            chosen = page.node is not None and page.node.get('png') == node['png'] and page.node['title'] == node['title'] and page.node['at'] == node['at']
            c.create_rectangle(x, y, x+w, y+h, fill=PANEL_ALT if dim else PANEL, outline=EMPHASIS if chosen else '#8bbf8b' if node.get('now') else '#4a4a4a', width=px(2) if chosen or node.get('now') else 1)
            c.create_rectangle(x+px(2), y+px(2), x+w-px(2), y+ih, fill='#151515', width=0)
            image = node['png'] and page.thumbs.get(node['png'], w-px(4), ih-px(2))
            if image:
                c.create_image(x+px(2), y+px(2), image=image, anchor='nw')
            elif node.get('wav'):
                from .assets_page import wave
                wave(c, page.shape(node['wav']), x+w*.1, y+ih*.25, w*.8, ih*.5)
            c.create_text(x+px(8), y+ih+px(14), text=words.fit(node['title'], bold, w-px(14)), anchor='w', font=bold, fill=GREY if dim else TEXT)
            c.create_text(x+px(8), y+ih+px(31), text=words.fit('Counts now' if node.get('now') else node['text'] or 'Earlier', thin, w-px(14)), anchor='w', font=thin, fill=GREY)
            self.spots.append((x, y, x+w, y+h, node))
            return y+h
        for node in self.nodes:
            if before is not None:
                c.create_line(before, mid, x, mid, fill='#8a8a8a', width=px(2))
            y, at = px(228), max(free, x+px(16))
            for a in node['alt']:
                c.create_line(x-px(10), mid, x-px(10), px(206), at+small/2, px(200), at+small/2, y, smooth=True, fill='#6a6a6a', dash=(4, 4), width=px(1.5))
                deep = max(deep, card(a, at, y, small, low, node['kind'] != 'choice')+px(12))
                at += small+px(10)
                free = at+px(14)
            if node['kind'] == 'picture':
                card(node, x, mid-px(72), w, px(104))
            else:
                said = node['kind'] == 'said'
                t = c.create_text(x+px(10), 0, text=node['text'], anchor='nw', width=w-px(20), font=font(13), fill='#333333' if said else SUBTLE)
                a, b, d, e = c.bbox(t)
                h = min(e-b, px(150))+px(36)
                top = max(px(8), mid-h/2)
                c.tag_lower(c.create_rectangle(x, top, x+w, top+h, fill='#e4e4e4' if said else PANEL, outline='' if said else '#d97757'), t)
                c.create_text(x+px(10), top+px(14), text=WHO.get(node.get('by'), 'The lead') if said else node['title'], anchor='w', font=font(12, True), fill='#1b1b1b' if said else EMPHASIS)
                c.coords(t, x+px(10), top+px(26))
                if not said:
                    self.spots.append((x, top, x+w, top+h, node))
            before, x = x+w, x+px(STEP)
        c.configure(scrollregion=(0, 0, max(x, free, 1), deep))
        if self.first and self.nodes:
            self.first = False
            c.update_idletasks()
            c.xview_moveto(1)

    def at(self, event):
        x, y = self.c.canvasx(event.x), self.c.canvasy(event.y)
        return next((n for a, b, d, e, n in reversed(self.spots) if a <= x <= d and b <= y <= e), None)

    def click(self, event):
        node = self.at(event)
        if not node:
            return
        if node['kind'] == 'choice' or node.get('text') == 'An option':
            return self.page.app.goto('Reviews', 'look:'+node['group'])
        self.page.node, self.page.said = node, ''
        self.draw()
        self.page.beside()


class Pictures(tk.Frame):
    """A few large pictures that fill the width."""
    def __init__(self, parent, page, rows):
        super().__init__(parent, bg=BG)
        across = 1 if len(rows) == 1 else 2 if len(rows) <= 4 else 3
        for c in range(across):
            self.columnconfigure(c, weight=1, uniform='p')
        for n, (png, title) in enumerate(rows):
            self.rowconfigure(n//across, weight=1, uniform='r')
            w = tk.Label(self, bg='#151515')
            w.grid(row=n//across, column=n % across, sticky='nsew', padx=px(4), pady=px(4))

            def fit(w=w, png=png):
                from .review_ui import picture
                w.photo = picture(w, page.store, png, w.winfo_width()-px(4), w.winfo_height()-px(4))
                w.configure(image=w.photo or '')
            w.bind('<Configure>', steady(w, fit))
            big_picture.clickable(w, page.store, rows, n)


def draw_style(page, box):
    from .assets_page import Grid
    name = page.current
    ids = catalog.find(page.store, style=name)
    head(page, box, name)
    tk.Label(box, text=f"{len(ids):,} asset{'s follow' if len(ids) != 1 else ' follows'} this look. Double-click one to open it.", bg=BG, fg=GREY, font=font(13), anchor='w').pack(fill='x', pady=(0, px(10)))
    grid = Grid(box, page)
    grid.pack(fill='both', expand=True)
    page.paint = lambda: grid.winfo_exists() and grid.draw()
    grid.show(ids)
