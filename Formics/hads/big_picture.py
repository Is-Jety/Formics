"""One picture over the whole Formics window: turn the wheel to zoom, drag to move, arrows for the next one.

It looks at stored pictures only and changes nothing."""
import base64
import tkinter as tk

from . import pixels
from .dpi import font, px
from .theme import EMPHASIS, GREY, LINE, PANEL, TEXT, steady

BACK = '#111111'
MOST = 12                   # screen pixels per picture pixel
STEP = 1.2


def bitmap(store, ident, kept={}):
    """The unpacked picture. The last few stay ready, because a page asks for the same ones at several sizes."""
    key = (str(getattr(store, 'dir', id(store))), ident)
    if key not in kept:
        made = pixels.Bitmap(store.get(ident))
        while len(kept) >= 8:
            kept.pop(next(iter(kept)))
        kept[key] = made
    return kept[key]


def clickable(widget, store, pictures, at=0):
    """Clicking this widget opens the picture large. pictures: [(stored id, title)] to leaf through."""
    widget.configure(cursor='hand2')
    widget.help_card = 'Picture'
    widget.bind('<Button-1>', lambda _: Viewer(widget, store, pictures, at))


class Viewer(tk.Frame):
    def __init__(self, near, store, pictures, at=0):
        top = near.winfo_toplevel()
        for old in top.winfo_children():
            if isinstance(old, Viewer):
                old.destroy()
        super().__init__(top, bg=BACK)
        self.store, self.pictures, self.at = store, list(pictures), at
        self.image = self.photo = self.job = self.grab = None
        self.scale, self.middle, self.whole = 1.0, (0, 0), True      # middle: the picture point in the centre of the view
        self.before = top.focus_get()
        head = tk.Frame(self, bg=BACK, padx=px(18), pady=px(9))
        head.pack(fill='x')
        def tool(text, act, side='right'):
            b = tk.Button(head, text=text, bg=PANEL, fg=TEXT, bd=0, relief='flat', font=font(14), padx=px(13), pady=px(5), activebackground=LINE,
                          activeforeground=EMPHASIS, cursor='hand2', takefocus=0, command=act)
            b.pack(side=side, padx=(px(6), 0) if side == 'right' else (0, px(6)))
            return b
        tool('Close', self.close)
        tool('Whole picture', self.fit)
        tool('Zoom in', lambda: self.zoom(STEP))
        self.size = tk.Label(head, bg=BACK, fg=GREY, font=font(13), width=6)
        self.size.pack(side='right', padx=(px(6), 0))
        tool('Zoom out', lambda: self.zoom(1/STEP))
        if len(self.pictures) > 1:
            tool('‹ Previous', lambda: self.turn(-1), 'left')
            tool('Next ›', lambda: self.turn(1), 'left')
        self.name = tk.Label(head, bg=BACK, fg=EMPHASIS, font=font(16, True), anchor='w')
        self.name.pack(side='left', fill='x', expand=True, padx=px(8))
        tk.Label(self, text='Turn the mouse wheel to zoom. Drag to move. Esc or a click beside the picture closes it.', bg=BACK, fg=GREY,
                 font=font(13), pady=px(7)).pack(side='bottom', fill='x')
        self.c = tk.Canvas(self, bg=BACK, highlightthickness=0)
        self.c.pack(fill='both', expand=True)
        self.c.scroll_page = lambda delta: None              # the page under this must not scroll
        self.c.bind('<MouseWheel>', self.wheel)
        self.c.bind('<ButtonPress-1>', self.press)
        self.c.bind('<B1-Motion>', self.drag)
        self.c.bind('<ButtonRelease-1>', self.release)
        self.c.bind('<Double-Button-1>', lambda e: 'break')
        self.c.bind('<Configure>', steady(self.c, self.resized))
        for key, act in (('<Escape>', self.close), ('<Left>', lambda: self.turn(-1)), ('<Right>', lambda: self.turn(1)), ('<plus>', lambda: self.zoom(STEP)),
                         ('<equal>', lambda: self.zoom(STEP)), ('<minus>', lambda: self.zoom(1/STEP)), ('<Key-0>', self.fit)):
            self.bind(key, lambda _, act=act: act() or 'break')
        self.bind('<Key>', lambda _: 'break')                # page keys must not work behind it
        self.place(relwidth=1, relheight=1)
        self.tkraise()
        self.focus_set()
        self.load()

    # ---- which picture
    def load(self):
        ident, title = self.pictures[self.at]
        self.name.configure(text=title+(f'   {self.at+1} of {len(self.pictures)}' if len(self.pictures) > 1 else ''))
        self.image, self.plain = None, None
        try:
            self.image = bitmap(self.store, ident)
            self.w, self.h = self.image.width, self.image.height
        except (ValueError, OSError, KeyError):
            try:                                             # no scaler here: Tk in whole steps
                self.plain = tk.PhotoImage(master=self, data=base64.b64encode(self.store.get(ident)))
                self.w, self.h = self.plain.width(), self.plain.height()
            except (tk.TclError, OSError, ValueError, KeyError):
                self.w = self.h = 0
        self.fit()

    def turn(self, by):
        if len(self.pictures) > 1:
            self.at = (self.at+by) % len(self.pictures)
            self.load()

    # ---- where it is
    def least(self):
        """The scale at which all of it is visible. Small art grows, but not into a blur of blocks."""
        width, height = self.c.winfo_width()-px(30), self.c.winfo_height()-px(10)
        return max(.01, min(width/self.w, height/self.h, 4)) if self.w and self.h else 1

    def fit(self):
        self.whole, self.scale, self.middle = True, self.least(), (self.w/2, self.h/2)
        self.later()

    def resized(self):
        self.fit() if self.whole else self.move(0, 0)

    def zoom(self, by, x=None, y=None):
        """Bigger or smaller, keeping the point under the mouse in place. Never smaller than the whole picture."""
        if not self.w:
            return
        new = min(max(MOST, self.least()), self.scale*by)
        if new <= self.least()*1.001:
            return self.fit()
        dx = 0 if x is None else x-self.c.winfo_width()/2
        dy = 0 if y is None else y-self.c.winfo_height()/2
        change = 1/self.scale-1/new
        self.middle = (self.middle[0]+dx*change, self.middle[1]+dy*change)
        self.whole, self.scale = False, new
        self.move(0, 0)

    def move(self, dx, dy):
        """Slide by screen pixels. A side that fits stays centred, the other stops at the edge of the picture."""
        def held(at, size, room):
            half = room/2/self.scale
            return size/2 if 2*half >= size else min(max(at, half), size-half)
        self.middle = (held(self.middle[0]-dx/self.scale, self.w, self.c.winfo_width()),
                       held(self.middle[1]-dy/self.scale, self.h, self.c.winfo_height()))
        self.later()

    def spot(self):
        """(left, top, right, bottom) of the whole picture on the canvas."""
        x = self.c.winfo_width()/2-self.middle[0]*self.scale
        y = self.c.winfo_height()/2-self.middle[1]*self.scale
        return x, y, x+self.w*self.scale, y+self.h*self.scale

    # ---- drawing: only the visible part, once per idle moment
    def later(self):
        if not self.job:
            self.job = self.after_idle(self.draw)

    def draw(self):
        self.job = None
        c, width, height = self.c, self.c.winfo_width(), self.c.winfo_height()
        c.delete('all')
        if width < 10:
            return
        self.size.configure(text=f'{round(self.scale*100)} %' if self.w else '')
        if not self.w:
            c.create_text(width/2, height/2, text='This picture cannot be shown here.', fill=GREY, font=font(15))
            return
        left, top, right, bottom = self.spot()
        x1, y1, x2, y2 = max(0, round(left)), max(0, round(top)), min(width, round(right)), min(height, round(bottom))
        if x2 <= x1 or y2 <= y1:
            return
        box = ((x1-left)/self.scale, (y1-top)/self.scale, (x2-x1)/self.scale, (y2-y1)/self.scale)
        if self.image:
            try:
                self.photo = tk.PhotoImage(master=self, data=self.image.cut(box, (x2-x1, y2-y1)), format='ppm')
            except ValueError:
                self.image, self.w, self.h = None, 0, 0
                return self.draw()
        else:
            up, down = max(1, round(self.scale)), max(1, round(1/self.scale))
            self.photo = self.plain.zoom(up) if up > 1 else self.plain.subsample(down) if down > 1 else self.plain
            x1, y1 = left, top
        c.create_image(x1, y1, image=self.photo, anchor='nw')
        c.configure(cursor='' if self.whole else 'fleur')

    # ---- mouse
    def wheel(self, event):
        self.zoom(STEP**(event.delta/120), event.x, event.y)
        return 'break'

    def press(self, event):
        self.grab = (event.x, event.y, False)

    def drag(self, event):
        if self.grab:
            x, y, moved = self.grab
            if moved or abs(event.x-x)+abs(event.y-y) > px(4):
                self.move(event.x-x, event.y-y)
                self.grab = (event.x, event.y, True)

    def release(self, event):
        if not self.grab:                                    # the end of the click that opened this
            return
        moved, self.grab = self.grab[2], None
        left, top, right, bottom = self.spot()
        if not moved and not (left <= event.x <= right and top <= event.y <= bottom):
            self.close()

    def close(self):
        self.destroy()
        try:
            if self.before and self.before.winfo_exists():
                self.before.focus_set()
        except tk.TclError:
            pass
