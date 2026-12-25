"""A set of sounds in Reviews: a Play button and the shape of each one, and what is not right."""
import tkinter as tk
from tkinter import ttk

from . import sounds
from .dpi import font, px
from .review_ui import button
from .theme import ACCENT, BG, EMPHASIS, GREY, PANEL, SUBTLE, TEXT, scroll_page

WAVE, PLAYED = '#8f8f8f', '#ececec'


def loudness(db):
    return 'very quiet' if db < -42 else 'quiet' if db < -33 else 'clear' if db < -12 else 'loud'


class Player(tk.Frame):
    """The rows. Only one sound plays at a time."""
    def __init__(self, parent, detail, row, open_):
        super().__init__(parent, bg=PANEL)
        self.detail, self.store = detail, detail.panel.store
        self.now, self.timer, self.buttons, self.wrong = None, None, [], {}
        canvas = tk.Canvas(self, bg=PANEL, highlightthickness=0)
        bar = ttk.Scrollbar(self, command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)
        scroll_page(canvas)
        body = tk.Frame(canvas, bg=PANEL)
        inside = canvas.create_window(0, 0, anchor='nw', window=body)
        canvas.bind('<Configure>', lambda e: canvas.itemconfigure(inside, width=e.width))
        body.bind('<Configure>', lambda _: canvas.configure(scrollregion=canvas.bbox('all')))
        marks = detail.__dict__.setdefault('sound_marks', {}).setdefault((row['id'], row['hash']), {})
        for n, x in enumerate(row['sounds']):
            box = tk.Frame(body, bg=BG, padx=px(10), pady=px(7))
            box.pack(fill='x', pady=(0, px(5)), padx=(0, px(6)))
            b = button(box, 'Play', lambda n=n: self.press(n), True)
            b.configure(width=5)
            b.pack(side='left')
            self.buttons.append(b)
            if open_:
                var = self.wrong[x['title']] = tk.BooleanVar(self, marks.get(x['title'], False))
                var.trace_add('write', lambda *_, t=x['title'], v=var: marks.__setitem__(t, v.get()))
                tk.Checkbutton(box, text='Not right', variable=var, bg=BG, fg=SUBTLE, selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
                               font=font(13), cursor='hand2').pack(side='right', padx=(px(8), 0))
            elif x['title'] in row['wrong']:
                tk.Label(box, text='Not right', bg=BG, fg=ACCENT, font=font(13)).pack(side='right', padx=(px(8), 0))
            if not detail.compact:
                wave = tk.Canvas(box, width=px(190), height=px(34), bg=BG, highlightthickness=0)
                wave.pack(side='right', padx=(px(10), 0))
                top = max(x['shape'] or [1]) or 1
                step = px(190)/max(1, len(x['shape']))
                for i, v in enumerate(x['shape']):
                    h = max(1, v/top*px(15))
                    wave.create_line(i*step, px(17)-h, i*step, px(17)+h, fill=WAVE, width=max(1, step*.6))
            words = tk.Frame(box, bg=BG)
            words.pack(side='left', fill='x', expand=True, padx=(px(11), 0))
            for text, fg, f in ((x['title'], TEXT, font(14, True)), (f"{x['seconds']:.1f} s · {loudness(x['loud'])}", GREY, font(12))):
                tk.Label(words, text=text, bg=BG, fg=fg, font=f, anchor='w', width=1).pack(fill='x')

    def press(self, n):
        again = self.now == n
        self.stop()
        if again:
            return
        x = self.detail.row['sounds'][n]
        try:
            sounds.play(self.store, x['wav'])
        except Exception as exc:
            self.detail.says.configure(text='Not played. '+str(exc)[:160])
            return
        self.now = n
        self.buttons[n].configure(text='Stop')
        self.timer = self.after(int(x['seconds']*1000)+250, self.ended)

    def ended(self):
        self.timer = None
        if self.now is not None:
            self.buttons[self.now].configure(text='Play')
        self.now = None

    def stop(self):
        if self.timer:
            self.after_cancel(self.timer)
            try:
                sounds.play(self.store, None)
            except Exception:
                pass
        self.ended()

    def destroy(self):
        if self.timer:
            self.after_cancel(self.timer)
            self.timer = None
            try:
                sounds.play(self.store, None)
            except Exception:
                pass
        super().destroy()


def draw(detail, row):
    """Fill the panel on the right of Reviews or Home."""
    from .panels import area
    open_ = row['decision'] == 'pending' and not detail.panel.readonly
    detail.line(row['title'], EMPHASIS, 19, True)
    detail.line('Listen to each one. Tick those that are not right.' if open_ else 'You can still listen to them.')
    if open_:
        detail.says.pack(side='bottom', fill='x')
        bar = tk.Frame(detail, bg=PANEL)
        bar.pack(side='bottom', fill='x', pady=(px(9), 0))
        button(bar, 'They sound right', lambda: answer(detail, player, True), True).pack(side='left')
        button(bar, 'Ask for changes', lambda: answer(detail, player, False)).pack(side='left', padx=px(6))
        detail.note = area(detail, 2)
        detail.note.configure(bg=BG, font=font(14))
        detail.note.insert('1.0', detail.notes.get((row['id'], row['hash']), ''))
        detail.note.pack(side='bottom', fill='x')
        detail.line('Note for the lead, such as "softer" or "more like rain"', GREY, side='bottom', gap=6)
    elif row['note']:
        detail.line(row['note'][:300], GREY, side='bottom', gap=8)
    player = detail.player = Player(detail, detail, row, open_)
    player.pack(fill='both', expand=True, pady=(px(10), px(6)))


def answer(detail, player, good):
    row, note = detail.row, detail.note.get('1.0', 'end').strip()
    wrong = [t for t, v in player.wrong.items() if v.get()]
    if good and wrong:
        detail.says.configure(text='You ticked sounds that are not right. Take the ticks away, or ask for changes.')
        return
    try:
        sounds.decide(detail.panel.store, row['id'][7:], row['hash'], good, wrong, note)
    except Exception as exc:
        detail.says.configure(text='Not saved. '+str(exc)[:200])
        return
    player.stop()
    detail.panel.said = ('Good. ' if good else 'Your note went to the lead. ')+'Tell your lead to continue.'
    detail.app.fetch()
