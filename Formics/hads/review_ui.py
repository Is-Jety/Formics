"""The Reviews page, and the item panel it shares with Home. Pictures first, text second.

Decisions go through reviews.decide and assets.decide, which recheck the exact version shown."""
import base64
import os
import tkinter as tk
from pathlib import PurePosixPath
from tkinter import messagebox, ttk

from . import assets, big_picture, looks, pace, reviews, sounds, tryout
from .dpi import font, px
from .map_ui import kind_of
from .theme import ACCENT, BG, EMPHASIS, GREY, LINE, PANEL, PANEL_ALT, RED, SUBTLE, TEXT, scroll_page, steady

DECIDED = 20
TABS = ('Look and play', 'Code')
SEE = ('.html', '.htm', '.svg', '.md', '.txt')         # files that say something to someone who does not read code


def tab_of(row):
    """Something to look at, play or read goes in the first tab. The rest is for people who read code, and so is code the lead decided."""
    if row.get('by_lead') and not row['media'] and not row['path'].lower().endswith(SEE):
        return TABS[1]
    return TABS[0] if row['media'] or row.get('shots') or row['path'].lower().endswith(SEE) else TABS[1]


def button(parent, text, act, primary=False):
    """A button that stands out on a panel."""
    from .panels import button as plain
    b = plain(parent, text, act, primary)
    if not primary:
        b.configure(bg='#3b3b3b')
    return b


def tabs(bar, names, current, pick, bg=BG, size=14):
    """Redraw a tab strip with the current name lit."""
    for child in bar.winfo_children():
        child.destroy()
    for name in names:
        on = name == current
        tk.Button(bar, text=name, bg=LINE if on else bg, fg=EMPHASIS if on else GREY, font=font(size, on), padx=px(size),
                  pady=px(5 if size > 13 else 4), cursor='hand2', command=lambda n=name: pick(n)).pack(side='left', padx=(0, px(3)))


def offers(parent, intro, rows):
    """Buttons that each come with their explanation from the guide. rows: [(caption, action)]."""
    from .guide import ITEMS
    if intro:
        tk.Label(parent, text=intro, bg=BG, fg=GREY, font=font(14), anchor='w').pack(fill='x', pady=(0, px(10)))
    for name, act in rows:
        row = tk.Frame(parent, bg=PANEL, padx=px(14), pady=px(10))
        row.pack(fill='x', pady=(0, px(7)))
        button(row, name, act).pack(side='right', padx=(px(12), 0))
        what, more, _ = ITEMS[name.lower()]
        for text, fg, size in ((what, TEXT, 14), (more, GREY, 13)):
            if text:
                w = tk.Label(row, text=text, bg=PANEL, fg=fg, font=font(size), anchor='w', justify='left')
                w.pack(fill='x')
                w.bind('<Configure>', lambda e, w=w: w.configure(wraplength=max(60, e.width-4)))


OUTCOME = {'good': 'They sound right', 'replaced': 'Replaced', 'approved': 'Approved', 'chosen': 'Chosen', 'again': 'Others asked for', 'changes': 'Changes asked', 'declined': 'Declined',
           'kept': 'Finished. It passed its checks and needed no review.'}


def diff_text(old, new):
    import difflib
    text = '\n'.join(difflib.unified_diff(old.splitlines(), new.splitlines(), 'before', 'new', lineterm='', n=2)) or 'No lines changed.'
    return text if len(text) <= 200000 else text[:200000]+'\n… (shortened)'


def fill_text(box, body, kind):
    """Put text in a read-only box: 'doc' as a formatted document, 'diff' with coloured lines, else as it is."""
    box.configure(state='normal')
    box.delete('1.0', 'end')
    if kind == 'doc':
        from .reader import render
        box.update_idletasks()
        render(box, body)
    else:
        box.insert('1.0', body)
        if kind == 'diff':
            box.tag_configure('add', foreground='#8bbf8b')
            box.tag_configure('cut', foreground=RED)
            for n, line in enumerate(body.splitlines(), 1):
                if line[:1] in ('+', '-') and line[:3] not in ('+++', '---'):
                    box.tag_add('add' if line[0] == '+' else 'cut', f'{n}.0', f'{n}.end')
    box.configure(state='disabled')


def entries(s, limit=DECIDED):
    """(waiting for the operator, with the lead, decided newest first). Files and media together."""
    waiting, lead, decided = [], [], []
    tasks, usage = s.get('tasks') or {}, s.get('usage') or {}
    for k, r in (s.get('reviews') or {}).items():
        t = tasks.get(r.get('task')) or {}
        call = usage.get(r.get('call')) or {}
        row = dict(id=k, path=r['path'], kind=kind_of(r['path']), hash=r['stage'], task=r.get('task'), media=False,
                   why=r.get('reason') or '', checks=r.get('checks') or [], decision=r['decision'], note=r.get('note') or '',
                   by=call.get('model') or t.get('chosen') or '', attempt=t.get('attempt') or 0,
                   cost=call.get('cost') if call.get('state') == 'settled' else None, took=pace.took(call), advice=r.get('advice'),
                   before=None if r.get('repair') else t.get('prior_stage') or t.get('replace'),
                   asked=t.get('operator_note') if t.get('prior_stage') else '', by_lead=r['decision'] != 'pending' and r.get('reviewer', 'operator') != 'operator', at=r.get('ended') or r.get('created') or 0)
        (decided if r['decision'] != 'pending' else lead if r.get('delegated') else waiting).append(row)
    for row in (*waiting, *lead, *decided):
        if row['task'] in tasks:
            row['shots'] = [dict(png=p['png'], title=p['title']) for p in looks.shots(s, row['task'], row['hash'])][:4]
    for g, x in looks.view(s)['groups'].items():
        open_ = x['status'] == 'open'
        if open_ and not looks.ready(s, g):
            continue
        priced = {u.get('job'): u for u in usage.values() if u.get('job') and u.get('state') == 'settled'}
        items = [dict(i, facts=' · '.join(x for x in (f"${priced[i['id']]['cost']:.3f}", pace.words(pace.took(priced[i['id']]) or 0)) if x) if i['id'] in priced else '')
                 for i in looks.latest(s, g)]
        first = next((i for i in items if i['id'] in x['chosen']), items[0] if items else None)
        row = dict(id='look:'+g, look=g, path=x['question'], title=x['question'], kind='Design pictures', hash=first['png'] if first else '', type='png', task=None, media=True,
                   options=items, version=looks.version(s, g), changed=looks.changed(s, g), why='', checks=[], decision='pending' if open_ else x['status'], note=x['note'], chosen=x['chosen'],
                   by=f"{len(items)} option{'s'*(len(items) != 1)}", attempt=0, cost=None, before=None, asked='', at=x.get('ended') or x['created'])
        (decided if not open_ else lead if looks.with_lead(s, g) else waiting).append(row)
    for k, r in sounds.view(s).items():
        open_ = r['status'] == 'open'
        n = len(r['sounds'])
        row = dict(id='sounds:'+k, sounds=r['sounds'], wrong=r['wrong'], path=r['title'], title=r['title'], kind='Sound', hash=sounds.version(r), type='wav', task=None, media=True,
                   why='', checks=[], decision='pending' if open_ else r['status'], note=r['note'], by=f"{n} sound{'s'*(n != 1)}", attempt=0, cost=None, before=None, asked='',
                   at=r.get('ended') or r['created'])
        (decided if not open_ else lead if looks.with_lead(s) else waiting).append(row)
    jobs = assets.view(s).get('jobs', {})
    tools = (s.get('capabilities') or {}).get('enrolled', {})
    for k, i in assets.view(s).get('items', {}).items():
        job = jobs.get(i.get('job')) or {}
        path = i['target'].get('path') or 'Concept art for '+str(i['target'].get('section'))
        size = f"{i['width']} × {i['height']}" if i.get('width') else ''
        row = dict(id='asset:'+k, path=path, kind=kind_of('x.'+i['type']), hash=i['hash'], task=job.get('assignment'), media=True,
                   type=i['type'], size=size, why=job.get('why') or '', checks=[], decision=i['decision'], note=i.get('note') or '',
                   by=(tools.get(job.get('capability')) or {}).get('name') or job.get('operation') or '', attempt=0, cost=None,
                   before=None, asked='', at=i.get('ended') or i.get('created') or 0)
        (waiting if i['decision'] == 'pending' else decided).append(row)
    waiting.sort(key=lambda r: (not r.get('look'), not r['media'], r['at']))
    decided.sort(key=lambda r: -r['at'])
    if limit:                                  # per tab, or many code files would push out the pictures
        shown = [r for t in TABS for r in [r for r in decided if tab_of(r) == t][:limit]]
        decided = sorted(shown, key=lambda r: -r['at'])
    return waiting, lead, decided


def picture(widget, store, ident, width, height):
    """A PhotoImage scaled to fit, or None when it cannot be shown. Without the Windows scaler Tk scales in whole steps."""
    try:
        image = big_picture.bitmap(store, ident)
        scale = min(max(1, width)/image.width, max(1, height)/image.height, 4)
        size = max(1, int(image.width*scale)), max(1, int(image.height*scale))
        return tk.PhotoImage(master=widget, data=image.cut((0, 0, image.width, image.height), size), format='ppm')
    except (tk.TclError, OSError, ValueError, KeyError):
        pass
    try:
        photo = tk.PhotoImage(master=widget, data=base64.b64encode(store.get(ident)))
    except (tk.TclError, OSError, ValueError, KeyError):
        return None
    shrink = max(-(-photo.width()//max(1, width)), -(-photo.height()//max(1, height)))
    if shrink > 1:
        fit = min(width/photo.width(), height/photo.height())
        up, down = max(((a, b) for a in ((1, 2, 3) if photo.width()*photo.height() < 2_500_000 else (1,)) for b in range(a, a*shrink+1) if a/b <= fit),
                       key=lambda r: r[0]/r[1], default=(1, shrink))
        return (photo.zoom(up) if up > 1 else photo).subsample(down)
    grow = min(4, width//photo.width(), height//photo.height())
    return photo.zoom(grow) if grow > 1 else photo


class Rows(tk.Frame):
    """A scrolling list: thumbnail, name, one line of detail and a state. One row can be selected."""
    def __init__(self, parent, store, pick):
        super().__init__(parent, bg=BG)
        self.store, self.pick = store, pick
        self.photos, self.rows, self.shown = {}, {}, None
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0)
        bar = ttk.Scrollbar(self, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)
        scroll_page(self.canvas)
        self.body = tk.Frame(self.canvas, bg=BG)
        inside = self.canvas.create_window(0, 0, anchor='nw', window=self.body)
        self.canvas.bind('<Configure>', lambda e: self.canvas.itemconfigure(inside, width=e.width))
        self.body.bind('<Configure>', lambda _: self.canvas.configure(scrollregion=self.canvas.bbox('all')))

    def thumb(self, row):
        """A small picture for images, otherwise the kind of file in a word."""
        ident = row['shots'][0]['png'] if row.get('shots') else row['hash'] if row.get('media') and row.get('type') in ('png', 'gif') else None
        if ident:
            if ident not in self.photos:
                self.photos[ident] = picture(self, self.store, ident, px(46), px(46))
            if self.photos[ident]:
                return dict(image=self.photos[ident])
        return dict(text=row.get('badge') or {'Pictures': 'image', 'Sound': '▶', 'Video': '▶', 'Documents': 'text',
                                              'Data': 'data', '3D models': '3D'}.get(row.get('kind'), 'code'))

    def fill(self, sections, selected):
        """sections: [(heading, [row], text when empty)]. Row: id, title, detail, state, urgent."""
        if sections != self.shown:
            self.shown = sections
            for child in self.body.winfo_children():
                child.destroy()
            self.rows = {}
            for heading, rows, empty in sections:
                if not rows and not empty:
                    continue
                if heading:
                    tk.Label(self.body, text=heading, bg=BG, fg=TEXT, font=font(15, True), anchor='w').pack(fill='x', pady=(px(8), px(6)))
                for row in rows:
                    self.add(row)
                if not rows:
                    tk.Label(self.body, text=empty, bg=BG, fg=GREY, font=font(14), anchor='w', justify='left',
                             wraplength=px(290)).pack(fill='x', pady=(0, px(8)))
        self.mark(selected)

    def add(self, row):
        box = tk.Frame(self.body, bg=PANEL_ALT, padx=px(9), pady=px(7), cursor='hand2')
        box.pack(fill='x', pady=(0, px(5)), padx=(0, px(6)))
        box.help_row = True
        holder = tk.Frame(box, bg='#151515', width=px(46), height=px(46))
        holder.pack(side='left')
        holder.pack_propagate(False)
        tk.Label(holder, bg='#151515', fg=GREY, font=font(12), **self.thumb(row)).pack(expand=True)
        tk.Label(box, text=row.get('state', ''), fg=ACCENT if row.get('urgent') else GREY, font=font(12)).pack(side='right', padx=(px(8), 0))
        words = tk.Frame(box)
        words.pack(side='left', fill='x', expand=True, padx=(px(11), 0))
        for text, fg, f in ((row['title'], TEXT, font(14, True)), (row['detail'], GREY, font(12))):
            tk.Label(words, text=text, fg=fg, font=f, anchor='w', width=1).pack(fill='x')
        def bind(w):
            w.bind('<Button-1>', lambda _: self.pick(row['id']))
            for child in w.winfo_children():
                bind(child)
        bind(box)
        self.rows[row['id']] = box

    def mark(self, selected):
        def tint(w, colour):
            if str(w.cget('bg')) != '#151515':
                w.configure(bg=colour)
                for child in w.winfo_children():
                    tint(child, colour)
        for ident, box in self.rows.items():
            tint(box, LINE if ident == selected else PANEL_ALT)


class Detail(tk.Frame):
    """One file or media result: what it looks like, where it came from, and the decision."""
    def __init__(self, parent, panel, compact=False):
        super().__init__(parent, bg=PANEL, padx=px(18), pady=px(14))
        self.panel, self.app, self.compact = panel, panel.app, compact
        self.row = self.photo = self.note = None
        self.view, self.notes = 'New', {}      # typed notes per version, kept while looking at something else

    def show(self, row):
        """Draw this item. A background refresh of the same version keeps typed notes and position."""
        if row and self.row and all(row.get(k) == self.row.get(k) for k in ('id', 'hash', 'decision', 'version', 'shots', 'advice', 'changed')):
            return
        if self.note:
            self.notes[self.row['id'], self.row['hash']] = self.note.get('1.0', 'end-1c')
        self.row, self.view = row, 'Picture' if row and row.get('shots') else 'New'
        for child in self.winfo_children():
            child.destroy()
        self.photo = self.note = self.text = self.holder = None
        self.says = self.line('', ACCENT)
        self.says.pack_forget()
        if row is None:
            self.line('Pick something on the left to see it here.', GREY, 14)
            return
        if row.get('look'):
            self.choice()
            return
        if row.get('sounds'):
            from .sounds_ui import draw
            draw(self, row)
            return
        self.decision()
        self.line(PurePosixPath(row['path']).name, EMPHASIS, 19, True)
        if row['why']:
            self.line(row['why'][:260])
        if row['asked']:
            self.line('You asked: '+row['asked'][:300], TEXT, gap=6)
        if row.get('advice'):
            from .review_policy import SUGGEST
            box = tk.Frame(self, bg=BG, padx=px(12), pady=px(9))
            box.pack(fill='x', pady=(px(8), 0))
            for text, fg, bold in (('Your lead says: '+SUGGEST[row['advice']['suggest']], EMPHASIS, True), (row['advice']['text'], SUBTLE, False)):
                w = tk.Label(box, text=text, bg=BG, fg=fg, font=font(14, bold), justify='left', anchor='w')
                w.pack(fill='x')
                w.bind('<Configure>', lambda e, w=w: w.configure(wraplength=max(60, e.width-4)))
        if row['before'] or row.get('shots'):
            self.tabs = tk.Frame(self, bg=PANEL)
            self.tabs.pack(fill='x', pady=(px(8), 0))
        self.facts()
        self.stage = tk.Frame(self, bg=PANEL)
        self.stage.pack(fill='both', expand=True, pady=(px(10), px(8)))
        self.content()

    def line(self, text, fg=SUBTLE, size=13, bold=False, gap=2, side='top'):
        w = tk.Label(self, text=text, bg=PANEL, fg=fg, font=font(size, bold), justify='left', anchor='w')
        w.pack(side=side, fill='x', pady=(px(gap), 0))
        w.bind('<Configure>', lambda e: w.configure(wraplength=max(60, e.width-4)))
        return w

    def facts(self):
        """Where it came from, kept at the bottom above the decision."""
        r = self.row
        rows = [('Made by', (r['by'] or 'Not recorded')+(f", try {r['attempt']}" if r['attempt'] > 1 else '')),
                ('Checks', ', '.join(r['checks'])[:160] or ('Size and file type' if r['media'] else 'None recorded')),
                ('Size', r.get('size')), ('Cost', f"${r['cost']:.4f}"+(f", took {pace.words(r['took'])}" if r.get('took') else '') if r['cost'] is not None else None), ('File', r['path'])]
        grid = tk.Frame(self, bg=PANEL)
        grid.pack(side='bottom', fill='x', pady=(px(4), px(2)))
        grid.columnconfigure(1, weight=1)
        for n, (name, value) in enumerate((a, b) for a, b in rows if b):
            tk.Label(grid, text=name, bg=PANEL, fg=GREY, font=font(13), anchor='nw').grid(row=n, column=0, sticky='nw', padx=(0, px(16)), pady=px(1))
            w = tk.Label(grid, text=value, bg=PANEL, fg=SUBTLE, font=font(13), anchor='w', justify='left', wraplength=px(230 if self.compact else 520))
            w.grid(row=n, column=1, sticky='w', pady=px(1))

    # ---- what it looks like
    def content(self):
        r, stage = self.row, self.stage
        for child in stage.winfo_children():
            child.destroy()
        self.text = self.photo = None
        if r['before'] or r.get('shots'):
            names = ('Picture',)*bool(r.get('shots'))+(('New', 'Before', 'Changes') if r['before'] else ('Code',))
            tabs(self.tabs, names, 'Code' if self.view == 'New' and not r['before'] else self.view, self.look, PANEL, 13)
        extra = tk.Frame(stage, bg=PANEL)
        extra.pack(side='bottom', fill='x')
        if r['decision'] in ('pending', 'approved', 'kept') and not r['media'] and not self.panel.readonly and tryout.page(self.app.data['state'], r['path']):
            button(extra, 'Try it', self.try_it).pack(side='left', pady=(px(8), 0), padx=(0, px(6)))
        if self.view == 'Picture':
            self.gallery(stage, [(p['png'], p['title']) for p in r['shots']])
            return
        if r['media']:
            self.media(stage)
            name = 'Play' if r['kind'] in ('Sound', 'Video') else 'Open in viewer'
            here = r['type'] == 'wav' and os.name == 'nt'                  # plays without another program
            button(extra, name, (lambda: sounds.play(self.panel.store, r['hash'])) if here else self.panel.open_preview).pack(side='left', pady=(px(8), 0))
            return
        if r['path'].lower().endswith(('.htm', '.html', '.css')) and r['decision'] == 'pending':
            button(extra, 'Static preview', self.panel.open_preview).pack(side='left', pady=(px(8), 0))
        try:
            body = self.changes() if self.view == 'Changes' else self.panel.store.get(
                r['before'] if self.view == 'Before' else r['hash']).decode('utf8', 'replace')
        except (OSError, ValueError, KeyError):
            body = 'This version is no longer stored, so it cannot be shown.'
        from .panels import area
        self.text = area(stage, 6)
        self.text.configure(bg=BG)
        self.text.pack(fill='both', expand=True)
        fill_text(self.text, body, 'diff' if self.view == 'Changes' else 'doc' if r['kind'] == 'Documents' else '')

    def try_it(self):
        try:
            said = tryout.open_page(self.panel.store, self.panel.store.read(), self.row['path'])
        except (ValueError, OSError) as exc:
            said = 'Not opened. '+str(exc)[:200]
        self.panel.said = said
        self.panel.note.configure(text=said)

    def look(self, name):
        self.view = 'New' if name == 'Code' else name
        self.content()

    def changes(self):
        return diff_text(*(self.panel.store.get(self.row[k]).decode('utf8', 'replace') for k in ('before', 'hash')))

    # ---- pictures side by side
    def gallery(self, parent, pictures, under=None):
        """Pictures in a grid that fills the space, each with its name and optionally more below it."""
        n = len(pictures)
        across = 1 if self.compact or n == 1 else 2 if n in (2, 4) else 3
        grid = tk.Frame(parent, bg=PANEL)
        grid.pack(fill='both', expand=True)
        for c in range(across):
            grid.columnconfigure(c, weight=1, uniform='p')
        for k, (ident, title) in enumerate(pictures):
            grid.rowconfigure(k//across, weight=1, uniform='r')
            cell = tk.Frame(grid, bg='#1b1b1b', highlightthickness=1, highlightbackground=LINE)
            cell.grid(row=k//across, column=k % across, sticky='nsew', padx=px(4), pady=px(4))
            tk.Label(cell, text=title, bg='#1b1b1b', fg=TEXT, font=font(14, True), anchor='w', width=1).pack(fill='x', padx=px(10), pady=px(5))
            if under:                                                 # one low line, so that the picture gets the room
                foot = tk.Frame(cell, bg='#1b1b1b')
                foot.pack(side='bottom', fill='x', padx=px(10), pady=px(6))
                under(cell, foot, k)
            holder = tk.Label(cell, bg='#151515', fg=GREY, font=font(13))
            holder.pack(fill='both', expand=True)
            def fit(holder=holder, ident=ident):
                photo = holder.photo = picture(self, self.panel.store, ident, holder.winfo_width()-px(8), holder.winfo_height()-px(8))
                holder.configure(image=photo or '', text='' if photo else 'This picture cannot be shown here.')
            holder.bind('<Configure>', steady(holder, fit))
            big_picture.clickable(holder, self.panel.store, pictures, k)
        if under or n == 1:
            return
        cells = grid.winfo_children()
        def arrange():
            """As many beside each other as gives the largest pictures: a low space holds them better in one row."""
            w, h = grid.winfo_width(), grid.winfo_height()
            best = max(range(1, n+1), key=lambda a: (min(w/a-px(16), (h/-(-n//a)-px(46))*1.5), -a))
            if best == grid.across or w < 50 or h < 50:
                return
            for c in range(n):
                grid.columnconfigure(c, weight=int(c < best), uniform='p' if c < best else '')
                grid.rowconfigure(c, weight=int(c < -(-n//best)), uniform='r' if c < -(-n//best) else '')
            for k, cell in enumerate(cells):
                cell.grid(row=k//best, column=k % best)
            grid.across = best
        grid.across = across
        grid.bind('<Configure>', steady(grid, arrange))

    def choice(self):
        """A question with drawn options. The operator uses one, or says what should be different."""
        from .panels import area
        r, open_ = self.row, self.row['decision'] == 'pending' and not self.panel.readonly
        self.line(r['title'], EMPHASIS, 19, True)
        if open_:
            self.line('Pick the one you want to build from, or ask for others. These are drawings, not the finished thing.')
            self.says.pack(side='bottom', fill='x')
            bar = tk.Frame(self, bg=PANEL)
            bar.pack(side='bottom', fill='x', pady=(px(4), 0))
            button(bar, 'None of these', lambda: self.choose([])).pack(side='right', padx=(px(8), 0), anchor='s')
            self.note = area(bar, 2)
            self.note.configure(bg=BG, font=font(14))
            self.note.insert('1.0', self.notes.get((r['id'], r['hash']), ''))
            self.note.pack(side='left', fill='x', expand=True)
            self.line('Note for the lead, such as "this one, but with a bigger moon". Needed when none of them is right', GREY, side='bottom', gap=6)
        else:
            chosen = [i['title'] for i in r['options'] if i['id'] in r['chosen']]
            if chosen and not self.panel.readonly:
                self.says.pack(side='bottom', fill='x')
                bar = tk.Frame(self, bg=PANEL)
                bar.pack(side='bottom', fill='x', pady=(px(4), 0))
                button(bar, 'Change something', self.change).pack(side='right', padx=(px(8), 0), anchor='s')
                self.note = area(bar, 2)
                self.note.configure(bg=BG, font=font(14))
                self.note.insert('1.0', self.notes.get((r['id'], r['hash']), ''))
                self.note.pack(side='left', fill='x', expand=True)
                self.line('Changed your mind about a part of it? Say what, such as "the same, but blue"', GREY, side='bottom', gap=6)
            for text in r['changed'][-3:]:
                self.line('Changed since: '+text[:300], ACCENT, side='bottom', gap=4)
            self.line(('Chosen: '+', '.join(chosen) if chosen else 'Other pictures were asked for')+(' · '+r['note'][:300] if r['note'] else ''), GREY, side='bottom', gap=8)
        stage = tk.Frame(self, bg=PANEL)
        stage.pack(fill='both', expand=True, pady=(px(10), px(6)))
        def under(cell, foot, k):
            i = r['options'][k]
            if open_:
                button(foot, 'Use this one', lambda: self.choose([i['id']]), True).pack(side='right', padx=(px(8), 0))
                if i.get('facts') and not self.compact:
                    tk.Label(foot, text=i['facts'], bg='#1b1b1b', fg=GREY, font=font(12)).pack(side='left')
            elif i['id'] in r['chosen']:
                cell.configure(highlightbackground=EMPHASIS, highlightthickness=px(2))
        self.gallery(stage, [(i['png'], i['title']) for i in r['options']], under)

    def choose(self, ids):
        r, note = self.row, self.note.get('1.0', 'end').strip()
        if not ids and not note:
            self.says.configure(text='Write what should be different in the note first.')
            self.note.focus_set()
            return
        try:
            looks.decide(self.panel.store, r['look'], r['version'], ids, note)
        except Exception as exc:
            self.says.configure(text='Not saved. '+str(exc)[:200])
            return
        self.panel.said = ('Chosen. It is now the reference for this idea.' if ids else 'Your note went to the lead.')+' Tell your lead to continue.'
        self.app.fetch()

    def change(self):
        """The operator changes a part of a picture that was already chosen."""
        note = self.note.get('1.0', 'end').strip()
        if not note:
            self.says.configure(text='Write what should be different first.')
            self.note.focus_set()
            return
        try:
            looks.change(self.panel.store, self.row['look'], note)
        except Exception as exc:
            self.says.configure(text='Not saved. '+str(exc)[:200])
            return
        self.note.delete('1.0', 'end')
        self.panel.said = 'Saved with the picture. Workers get it from now on. Tell your lead to continue.'
        self.app.fetch()

    def media(self, stage):
        r = self.row
        self.holder = tk.Label(stage, bg='#151515', fg=GREY, font=font(15))
        self.holder.pack(fill='both', expand=True)
        if r['type'] not in ('png', 'gif'):
            self.holder.configure(text='▶  Sound' if r['kind'] == 'Sound' else '▶  Video' if r['kind'] == 'Video'
                                  else 'This kind of file opens in your viewer.')
            return
        holder = self.holder
        def fit():
            self.photo = picture(self, self.panel.store, r['hash'], holder.winfo_width()-px(20), holder.winfo_height()-px(20))
            holder.configure(image=self.photo or '', text='' if self.photo else 'This picture cannot be shown here.')
        holder.bind('<Configure>', steady(holder, fit))
        big_picture.clickable(holder, self.panel.store, [(r['hash'], PurePosixPath(r['path']).name)])

    # ---- the decision
    def decision(self):
        from .panels import area
        r = self.row
        if r['decision'] != 'pending':
            words = OUTCOME.get(r['decision'], r['decision'])+(' · '+r['note'][:300] if r['note'] else '')
            self.line(words, GREY, side='bottom', gap=8)
            return
        if self.panel.readonly:
            self.line('The project folder is missing, so nothing can be decided here.', ACCENT, side='bottom', gap=8)
            return
        self.says.pack(side='bottom', fill='x')
        bar = tk.Frame(self, bg=PANEL)
        bar.pack(side='bottom', fill='x', pady=(px(9), 0))
        self.buttons = {}
        for name, choice in (('Approve this version', 'approved'), ('Ask for changes', 'changes'), ('Decline', 'declined')):
            if choice == 'changes' and r['media']:
                continue                   # a tool result has no worker to send it back to
            self.buttons[choice] = button(bar, 'Approve' if self.compact and choice == 'approved' else name,
                                          lambda c=choice: self.decide(c), choice == 'approved')
            self.buttons[choice].pack(side='left', padx=(0, px(6)))
        self.note = area(self, 2 if self.compact else 3)
        self.note.configure(bg=BG)
        self.note.insert('1.0', self.notes.get((r['id'], r['hash']), ''))
        self.note.pack(side='bottom', fill='x')
        self.line('Note for the lead'+(' · to get another version, decline and say what to change' if r['media'] else
                                       ' · needed when you ask for changes'), GREY, side='bottom', gap=8)

    def decide(self, choice):
        r = self.row
        note = self.note.get('1.0', 'end').strip()
        if choice == 'changes' and not note:
            self.says.configure(text='Write what should change in the note first.')
            self.note.focus_set()
            return
        try:
            if r['media']:
                assets.decide(self.panel.store, r['id'][6:], r['hash'], choice, note)
            else:
                reviews.decide(self.panel.store, r['id'], r['hash'], choice, note)
        except Exception as exc:
            self.says.configure(text='Not saved. '+str(exc)[:200])
            return
        from . import resume
        self.panel.said = OUTCOME[choice]+': '+PurePosixPath(r['path']).name+'.'+(
            resume.outcome(self.panel.store) or ' If work is paused, tell your lead to continue.')
        self.app.fetch()


class Reviews(tk.Frame):
    """Two tabs: what you can look at or play, and code. Waiting work on the left, the selected item large on the right."""
    def __init__(self, panel):
        super().__init__(panel, bg=BG)
        self.panel, self.selected = panel, None
        self.items, self.all, self.tab, self.chosen = {}, {}, None, {}
        self.bar = tk.Frame(self, bg=BG)
        self.bar.pack(fill='x', pady=(0, px(10)))
        left = tk.Frame(self, bg=BG, width=px(330))
        left.pack(side='left', fill='y', padx=(0, px(14)))
        left.pack_propagate(False)
        self.list = Rows(left, panel.store, self.select)
        self.list.pack(fill='both', expand=True)
        self.detail = Detail(self, panel)
        self.detail.pack(side='left', fill='both', expand=True)

    def show(self, s):
        self.s = s
        groups = entries(s)
        self.all = {r['id']: r for rows in groups for r in rows}
        count = {t: sum(tab_of(r) == t for r in groups[0]) for t in TABS}
        if self.tab is None:
            self.tab = next((t for t in TABS if count[t]), next((t for t in TABS if any(tab_of(r) == t for r in self.all.values())), TABS[0]))
        names = {t+(f' ({count[t]})' if count[t] else ''): t for t in TABS}
        files = self.files = [r for r in groups[0] if tab_of(r) == self.tab and not r['media']]
        if getattr(self, 'drawn', None) != (self.tab, count, len(files)):
            self.drawn = (self.tab, count, len(files))
            tabs(self.bar, tuple(names), next(n for n, t in names.items() if t == self.tab), lambda n: self.open(names[n]))
            if self.tab == TABS[1] and count[TABS[1]] and not self.panel.readonly:
                button(self.bar, 'Let the lead check code', lambda: self.panel.app.goto('Settings', 'lead_reviews')).pack(side='right')
            if len(files) > 1 and not self.panel.readonly:
                button(self.bar, f'Approve all {len(files)}', self.approve_all).pack(side='right', padx=(0, px(8)))
        waiting, lead, decided = ([r for r in rows if tab_of(r) == self.tab] for rows in groups)
        self.items = {r['id']: r for r in (*waiting, *lead, *decided)}
        other = next(t for t in TABS if t != self.tab)
        if self.selected not in self.items or (self.items[self.selected]['decision'] != 'pending' and self.moved_on(waiting)):
            self.selected = (waiting or lead or decided or [dict(id=None)])[0]['id']
        def row(r, state, urgent=False):
            return dict(r, title=r.get('title') or PurePosixPath(r['path']).name, detail=r['kind']+(' · '+r['by'] if r['by'] else ''), state=state, urgent=urgent)
        none = f'Nothing is waiting here. {count[other]} under {other}.' if count[other] else 'Nothing is waiting. New work shows up here when it is ready.'
        self.list.fill([('Waiting for you', [row(r, '') for r in waiting], none),
                        ('With the lead', [row(r, '') for r in lead], ''),
                        ('Decided', [row(r, OUTCOME.get(r['decision'], r['decision'])) for r in decided], '')], self.selected)
        self.detail.show(self.items.get(self.selected))
        self.panel.note.configure(text=getattr(self.panel, 'said', ''))

    def approve_all(self):
        """Approve every file that waits in this tab, in exactly the versions listed here, after asking once."""
        from .review_policy import SUGGEST
        files = list(self.files)
        def name(r):
            says = (r.get('advice') or {}).get('suggest', 'approved')
            return r['path']+('' if says == 'approved' else f' (your lead suggests: {SUGGEST[says]})')
        if not files or not messagebox.askyesno(f'Approve all {len(files)}?', f'Put these {len(files)} files into your project, in the versions that wait here?\n\n'
                                                +'\n'.join(name(r) for r in files[:25])+(f'\nand {len(files)-25} more' if len(files) > 25 else '')
                                                +'\n\nEach file is checked once more. Pictures and sounds are not part of this.', parent=self):
            return
        done, refused = 0, []
        for r in files:
            try:
                reviews.decide(self.panel.store, r['id'], r['hash'], 'approved')
                done += 1
            except Exception as exc:
                refused.append(f"{PurePosixPath(r['path']).name}: {str(exc)[:160].rstrip('.')}")
        from . import resume
        self.panel.said = f'Approved {done} of {len(files)}.'+(' Not approved: '+' · '.join(refused[:6])+(f' · and {len(refused)-6} more' if len(refused) > 6 else '')+'.' if refused else '')+(
            (resume.outcome(self.panel.store) or ' If work is paused, tell your lead to continue.') if done else '')
        self.panel.app.fetch()

    def moved_on(self, waiting):
        """True right after a decision, so the next waiting item comes up by itself."""
        return bool(waiting) and self.detail.row is not None and self.detail.row['decision'] == 'pending'

    def open(self, tab):
        self.chosen[self.tab] = self.selected
        self.tab, self.selected = tab, self.chosen.get(tab)
        self.panel.said = ''
        self.show(self.s)

    def select(self, ident):
        if ident not in self.items and ident in self.all:
            self.open(tab_of(self.all[ident]))            # sent here from another page
        if ident in self.items:
            self.selected = ident
            self.panel.said = ''
            self.panel.note.configure(text='')
            self.list.mark(ident)
            self.detail.show(self.items[ident])
