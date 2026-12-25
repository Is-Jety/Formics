"""The panel on the right of the Assets page: one asset, one version of it, several, a folder or a style."""
import tkinter as tk
from pathlib import PurePosixPath
from tkinter import ttk

from . import big_picture, catalog, pace, sounds
from .dpi import font, px
from .review_ui import button, picture
from .theme import ACCENT, BG, EMPHASIS, GREY, LINE, PANEL, SUBTLE, TEXT

OK = '#8bbf8b'


def draw(page):
    page.side.clear()
    b = page.side.body
    page.note = None
    if page.mode == 'style':
        style(page, b)
    elif len(page.picked) > 1:
        several(page, b)
    elif page.picked and (r := page.rows(page.picked).get(next(iter(page.picked)))):
        one(page, b, r)
    else:
        folder(page, b)


def line(parent, text, fg=SUBTLE, size=13, bold=False, gap=3):
    w = tk.Label(parent, text=text, bg=parent.cget('bg'), fg=fg, font=font(size, bold), justify='left', anchor='w', wraplength=px(300))
    w.pack(fill='x', pady=(px(gap), 0))
    w.bind('<Configure>', lambda e: w.configure(wraplength=max(60, e.width-4)))
    return w


def bar(parent, gap=8):
    w = tk.Frame(parent, bg=parent.cget('bg'))
    w.pack(fill='x', pady=(px(gap), 0))
    return w


def write(page, parent, key, title, example, height=2):
    """A box for the user's words. What was typed stays while the page refreshes."""
    from .panels import area
    line(parent, title, GREY, gap=12)
    box = page.note = area(parent, height)
    box.configure(bg=BG, font=font(14))
    page.note_key = key
    box.insert('1.0', page.notes.get(key, ''))
    box.bind('<KeyRelease>', lambda _: page.notes.__setitem__(key, box.get('1.0', 'end-1c')))
    box.pack(fill='x', pady=(px(4), 0))
    line(parent, example, '#7d7d7d', 12, gap=2)
    return box


def said(page, parent):
    bad = page.said.startswith(('Not saved', 'Write'))
    line(parent, page.said, ACCENT if bad else OK, gap=7)
    last = None if page.panel.readonly else catalog.last_move(page.store, page.s)
    if last:
        if not page.said:
            line(parent, f"{'Renamed' if last['what'] == 'rename' else count(last['count'])+' moved'} to {shown(last['folder'])}.", GREY, 12, gap=0)
        button(bar(parent, 6), 'Undo the move', lambda: undo(page, last)).pack(side='left')


def count(n):
    return f"{n:,} asset{'s' if n != 1 else ''}"


def shown(folder_):
    return folder_.replace('/', ' › ')


def typed(page, parent, key, value='', choices=None):
    """One line to type in, with a list to pick from when there are choices. What was typed stays while the page refreshes."""
    text = tk.StringVar(parent, page.notes.get(key, value))
    w = ttk.Entry(parent, textvariable=text, font=font(13)) if choices is None else ttk.Combobox(parent, textvariable=text, values=choices, font=font(13), height=14)
    w.text = text
    text.trace_add('write', lambda *_: page.notes.__setitem__(key, text.get()))
    return w


def moving(page, parent, numbers):
    line(parent, 'Move to folder', GREY, gap=14)
    row = bar(parent, 4)
    box = typed(page, row, 'move', choices=[f for f in catalog.folders(page.store)[0]])
    button(row, 'Move', lambda: move(page, numbers, box.text.get())).pack(side='right', padx=(px(6), 0))
    box.pack(side='left', fill='x', expand=True)
    box.bind('<Return>', lambda _: move(page, numbers, box.text.get()))
    line(parent, 'Pick a folder or type a new name. A / makes a folder inside another, such as World/Trees.', '#7d7d7d', 12, gap=2)


def move(page, numbers, folder_):
    folder_ = '/'.join(' '.join(p.split()) for p in folder_.replace('›', '/').split('/'))
    if not folder_:
        page.said = 'Write or pick a folder first.'
        return page.beside()
    page.act(catalog.move, numbers, folder_, said=f'{count(len(numbers))} in {shown(folder_)} now.', keep=True, then=lambda: page.notes.pop('move', None))


def rename(page, old, name):
    new = (old.rpartition('/')[0]+'/' if '/' in old else '')+' '.join(name.split())
    def done():
        page.folder = new
        page.notes.pop('rename:'+old, None)
    page.act(catalog.rename, old, name, said='The folder has its new name.', keep=True, then=done)


def undo(page, last):
    def done():
        if last['what'] == 'rename' and (page.folder+'/').startswith(last['folder']+'/'):
            page.folder = last['old']+page.folder[len(last['folder']):]
    page.act(catalog.undo_move, said='Everything is back where it was.', keep=True, then=done)


def text_of(page):
    return page.note.get('1.0', 'end').strip()


def need(page):
    """The typed words, or '' after saying that some are needed."""
    words = text_of(page)
    if not words:
        page.said = 'Write what should be different first.'
        page.beside()
        page.note.focus_set()
    return words


def who(page, parent, key, folder_, ident=''):
    now, source = catalog.who(page.s, folder_, ident)
    own = source == '' if ident else key in (page.s.get('asset_who') or {})
    line(parent, 'Who chooses how it looks', GREY, gap=14)
    row = tk.Frame(parent, bg=BG, padx=px(3), pady=px(3))
    row.pack(fill='x', pady=(px(4), 0))
    for value, caption in (('you', 'You choose'), ('lead', 'Lead chooses'), ('', 'Same as above' if not ident else 'Same as folder')):
        on = own and value == now or not own and value == ''
        tk.Button(row, text=caption, bg='#4a4a4a' if on else BG, fg=EMPHASIS if on else GREY, bd=0, relief='flat', font=font(12, on), pady=px(4), cursor='hand2',
                  activebackground=LINE, activeforeground=TEXT, state='disabled' if page.panel.readonly else 'normal', disabledforeground=GREY,
                  command=lambda v=value: page.act(catalog.decide_who, key, v, said='Saved. It counts from the next question on.')).pack(side='left', fill='x', expand=True)
    if not own:
        above = 'the whole project' if not source or ident == '' and source == folder_ else 'the folder '+source.rsplit('/', 1)[-1]
        line(parent, f"{catalog.WHO[now]}, because of {above}.", GREY, 12)


def turning(page, parent, turn, title):
    """A 3D thing the user can turn around by dragging. The pictures of all sides come from one sheet."""
    try:
        sheet = big_picture.bitmap(page.store, turn['spin'])
    except (ValueError, OSError, KeyError):
        return False
    across, down = turn['across'], -(-turn['turns']//turn['across'])
    w, h = sheet.width/across, sheet.height/down
    width = page.side.winfo_width()-px(46) if page.side.winfo_width() > 50 else px(300)
    size, kept = (width, int(width*h/w)), {}
    label = tk.Label(parent, bg='#151515', cursor='sb_h_double_arrow')
    label.pack(fill='x', pady=(px(9), 0))
    label.help_card = 'Turn it around'

    def show(i):
        i %= turn['turns']
        if i not in kept:
            kept[i] = tk.PhotoImage(master=label, data=sheet.cut((i % across*w, i//across*h, w, h), size), format='ppm')
        label.at = i
        label.configure(image=kept[i])

    def drag(event):
        steps = int((event.x_root-label.start)/px(9))
        if steps:
            label.start += steps*px(9)
            show(label.at-steps)
    label.bind('<ButtonPress-1>', lambda e: setattr(label, 'start', e.x_root))
    label.bind('<B1-Motion>', drag)
    show(0)
    page.side.photo = kept
    line(parent, 'Drag it to turn it around.', '#7d7d7d', 12, gap=2)
    return True


def show_picture(page, parent, ident, title, height=250):
    turn = catalog.turn(page.store, page.current if page.mode == 'asset' else next(iter(page.picked)), ident) if page.picked else None
    if turn and turning(page, parent, turn, title):
        return
    photo = picture(page, page.store, ident, page.side.winfo_width()-px(46) if page.side.winfo_width() > 50 else px(300), px(height))
    if not photo:
        return line(parent, 'This picture cannot be shown here.', GREY)
    page.side.photo = photo
    w = tk.Label(parent, image=photo, bg='#151515')
    w.pack(fill='x', pady=(px(9), 0))
    big_picture.clickable(w, page.store, [(ident, title)])


def player(page, parent, wav):
    """A Play button for one stored sound."""
    row = bar(parent)
    row.configure(bg=BG, padx=px(10), pady=px(8))
    b = button(row, 'Play', lambda: press(page, b, wav), True)
    b.configure(width=5)
    b.pack(side='left')
    c = tk.Canvas(row, width=px(170), height=px(34), bg=BG, highlightthickness=0)
    c.pack(side='left', padx=px(12))
    from .assets_page import wave
    wave(c, page.shape(wav), 0, 0, px(170), px(34))


def press(page, b, wav):
    old = getattr(page, 'playing', None)
    if old:
        page.after_cancel(old[1])
        if old[0].winfo_exists():
            old[0].configure(text='Play')
        page.playing = None
        try:
            sounds.play(page.store, None)
        except Exception:
            pass
        if old[0] is b:
            return
    try:
        sounds.play(page.store, wav)
    except Exception as exc:
        page.said = 'Not played. '+str(exc)[:160]
        return page.beside()
    b.configure(text='Stop')
    seconds = next((x['seconds'] for r in sounds.view(page.s).values() for x in r['sounds'] if x['wav'] == wav), 3)

    def ended():
        page.playing = None
        if b.winfo_exists():
            b.configure(text='Play')
    page.playing = (b, page.after(int(seconds*1000)+250, ended))


# ---------------------------------------------------------------- the kinds of panel

def one(page, b, r):
    node, n, live = page.node, r['n'], not page.panel.readonly
    if node:
        line(b, node['title'], EMPHASIS, 18, True, 0)
        line(b, 'This one counts now.' if node.get('now') else node['text'] or 'An earlier version.')
        if node['png']:
            show_picture(page, b, node['png'], node['title'])
        if node.get('wav'):
            player(page, b, node['wav'])
        if live and not node.get('now') and node['png']:
            row = bar(b)
            button(row, 'Go back to this one', lambda: page.act(catalog.back, n, node, said='It counts again. Nothing was thrown away. Tell your lead to continue.'), True).pack(side='left')
            button(row, 'Use a part of it', lambda: part(page, node)).pack(side='left', padx=px(6))
    else:
        line(b, r['name'], EMPHASIS, 18, True, 0)
        if r['about']:
            line(b, r['about'])
        if r['png']:
            show_picture(page, b, r['png'], r['name'])
        if r['wav']:
            player(page, b, r['wav'])
        row = bar(b)
        if page.mode == 'grid':
            button(row, 'Open', lambda: page.open_asset(n), True).pack(side='left', padx=(0, px(6)))
        if n in page.you:
            button(row, 'Decide in Reviews', lambda: decide(page, n)).pack(side='left')
    if live:
        write(page, b, r['id'], 'Change something', 'For example: softer, or more like rain' if r['wav'] else 'For example: the same, but blue')
        row = bar(b, 6)
        button(row, 'Tell the lead', lambda: change(page, [n])).pack(side='left')
        if not r['wav']:
            button(row, 'Show me other ideas', lambda: page.act(catalog.ask, [n], 'Show me other ideas for how it looks.'+(' '+text_of(page) if text_of(page) else ''),
                                                                said='The lead has it. New pictures will show up in its branch. Tell your lead to continue.')).pack(side='left', padx=px(6))
        moving(page, b, [n])
    said(page, b)
    if r['png'] or not r['wav']:
        who(page, b, r['id'], r['folder'], r['id'])
    refs = catalog.links(page.store, n)
    grid = tk.Frame(b, bg=PANEL)
    grid.pack(fill='x', pady=(px(14), 0))
    grid.columnconfigure(1, weight=1)
    paths = [page.s['tasks'][k]['path'] for k in refs['file'] if k in page.s['tasks']]
    facts = [('Folder', r['folder'].replace('/', ' › '), None), ('Follows', r['style'], lambda: page.open_style(r['style'])),
             ('Files', ', '.join(PurePosixPath(p).name for p in paths[:4])+(f' and {len(paths)-4} more' if len(paths) > 4 else ''), None), ('Number', r['id'], None)]
    for i, (name, value, act) in enumerate(f for f in facts if f[1]):
        tk.Label(grid, text=name, bg=PANEL, fg=GREY, font=font(13), anchor='nw').grid(row=i, column=0, sticky='nw', padx=(0, px(14)), pady=px(1))
        w = tk.Label(grid, text=value+('  ›' if act else ''), bg=PANEL, fg=TEXT if act else SUBTLE, font=font(13, bool(act)), anchor='w', justify='left', wraplength=px(215))
        w.grid(row=i, column=1, sticky='w', pady=px(1))
        if act:
            w.configure(cursor='hand2')
            w.bind('<Button-1>', lambda _, act=act: page.after_idle(act))
    button(bar(b, 12), 'See it on the Map', lambda: page.app.goto('Map', ('asset', r['id']))).pack(side='left')


def decide(page, n):
    """Open what waits for the operator about this asset."""
    from . import looks
    refs = catalog.links(page.store, n)
    look = next((g for g in refs['look'] if g in looks.yours(page.s)), None)
    title = (refs['sound'] or [''])[0].split('/')[0]
    key = 'look:'+look if look else next(('sounds:'+k for k in sounds.waiting(page.s) if sounds.view(page.s)[k]['title'] == title), None)
    page.app.goto('Reviews', key)


def part(page, node):
    page.note.delete('1.0', 'end')
    page.note.insert('1.0', f"From {node['title']}: ")
    page.notes[page.note_key] = page.note.get('1.0', 'end-1c')
    page.note.focus_set()
    page.note.mark_set('insert', 'end-1c')


def change(page, numbers):
    words = need(page)
    if words:
        page.act(catalog.ask, numbers, words, said=('The lead has it. Your words stay with this asset.' if len(numbers) == 1 else f'The lead has it for all {len(numbers):,}. Each one keeps your words.')+' Tell your lead to continue.')


def several(page, b):
    numbers = [n for n in page.grid_.ids if n in page.picked] or sorted(page.picked)
    line(b, f'{len(numbers):,} picked', EMPHASIS, 18, True, 0)
    line(b, 'What you do here counts for all of them.')
    box = tk.Canvas(b, bg=PANEL, height=px(234), highlightthickness=0)
    box.pack(fill='x', pady=(px(9), 0))
    size, gap = px(92), px(6)
    rows = page.rows(numbers[:9])
    page.side.photos = []
    for i, n in enumerate(numbers[:9]):
        x, y, r = i % 3*(size+gap), i//3*(px(74)+gap), rows.get(n)
        box.create_rectangle(x, y, x+size, y+px(74), fill='#151515', width=0)
        photo = r and r['png'] and picture(page, page.store, r['png'], size, px(74))
        if photo:
            page.side.photos.append(photo)
            box.create_image(x+size/2, y+px(37), image=photo)
    box.configure(height=((min(9, len(numbers))+2)//3)*(px(74)+gap))
    if not page.panel.readonly:
        write(page, b, 'many', 'Change something about all of them', 'For example: softer edges, a bit darker', 3)
        row = bar(b, 6)
        button(row, 'Tell the lead', lambda: change(page, numbers), True).pack(side='left')
        button(row, 'Pick none', lambda: page.pick_numbers(set())).pack(side='left', padx=px(6))
        moving(page, b, numbers)
    said(page, b)


def folder(page, b):
    line(b, page.folder.rsplit('/', 1)[-1] or 'Everything', EMPHASIS, 18, True, 0)
    n = len(page.grid_.ids)
    line(b, f"{n:,} asset{'s' if n != 1 else ''}. Click one to see it here. Ctrl and click picks one more, Shift and click picks a whole row." if n else page.nothing())
    if page.folder:
        who(page, b, '/'+page.folder, page.folder)
        line(b, 'This counts for everything in this folder, unless an asset or a folder in it has its own answer.', GREY, 12, gap=7)
        if not page.panel.readonly and page.tree.exists('/'+page.folder):
            old = page.folder
            line(b, 'Name of this folder', GREY, gap=14)
            row = bar(b, 4)
            box = typed(page, row, 'rename:'+old, old.rsplit('/', 1)[-1])
            button(row, 'Rename', lambda: rename(page, old, box.text.get())).pack(side='right', padx=(px(6), 0))
            box.pack(side='left', fill='x', expand=True)
            box.bind('<Return>', lambda _: rename(page, old, box.text.get()))
    elif not n and not page.query and page.chip == 'All' and not page.panel.readonly:
        row = bar(b, 12)
        button(row, 'Fill it from this project', lambda: gather(page), True).pack(side='left')
        line(b, 'Adds the pictures you chose and the sounds that were recorded.', GREY, 12)
    said(page, b)


def gather(page):
    try:
        n = catalog.gather(page.store)
    except Exception as exc:
        page.said = 'Not saved. '+str(exc)[:220]
        return page.beside()
    page.said = f'{n} added. Your lead can add the rest.' if n else 'There are no chosen pictures or recorded sounds yet.'
    page.seen = None
    page.app.fetch() if n else page.beside()


def style(page, b):
    name = page.current
    now = catalog.style_state(page.store, page.s, name)
    line(b, 'Change the style', EMPHASIS, 18, True, 0)
    line(b, 'Everything that follows it changes too.')
    live, asked = not page.panel.readonly, now['step']
    if not asked and live:
        write(page, b, 'style:'+name, 'What should be different', 'For example: brighter thread, like for spring', 3)
        reach = catalog.reach(page.store, page.s, name)
        box = tk.Frame(b, bg=BG, padx=px(12), pady=px(9))
        box.pack(fill='x', pady=(px(10), 0))
        line(box, f"{reach['assets']:,} asset{'s' if reach['assets'] != 1 else ''} would change", TEXT, 14, True, 0)
        line(box, f"About {reach['drawings']} new drawing{'s' if reach['drawings'] != 1 else ''} and {reach['files']} file{'s' if reach['files'] != 1 else ''} made again.")
        line(box, f"Going by earlier work here: ${reach['cost']:.2f} and {pace.words(reach['seconds'])}." if reach['cost'] is not None else 'There is not enough earlier work here to say what that costs.', GREY)
        row = bar(b)
        if reach['assets'] > 3:
            button(row, 'Try it on 3 first', lambda: start(page, name, True), True).pack(side='left', padx=(0, px(6)))
        button(row, 'Change all', lambda: start(page, name, False), reach['assets'] <= 3).pack(side='left')
        line(b, 'What you changed about one asset yourself is told to the lead too, so it can stay.', GREY, 12, gap=8)
    elif asked:
        line(b, now['note'], TEXT, 14, gap=10)
        box = tk.Frame(b, bg=BG, padx=px(12), pady=px(10))
        box.pack(fill='x', pady=(px(10), 0))
        line(box, f"{now['done']:,} of {now['total']:,} done", TEXT, 14, True, 0)
        track = tk.Frame(box, bg='#444444', height=px(7))
        track.pack(fill='x', pady=px(8))
        tk.Frame(track, bg=OK).place(relwidth=now['done']/max(1, now['total']), relheight=1)
        ready = now['done'] >= now['total']
        line(box, 'The lead works on it. Tell your lead to continue if nothing happens.' if not ready else 'Have a look at these three.' if asked == 'trial' else 'All of them follow the new style.')
        if ready and live:
            row = bar(b)
            if asked == 'trial':
                button(row, 'Good, change the rest', lambda: page.act(catalog.style_ask, name, now['note'], False, said='The lead has it. Tell your lead to continue.'), True).pack(anchor='w')
                button(row, 'Not what I meant', lambda: page.act(catalog.style_end, name, said='Say it in other words, or tell your lead what was wrong.')).pack(anchor='w', pady=(px(6), 0))
            else:
                button(row, 'Fine', lambda: page.act(catalog.style_end, name), True).pack(side='left')
    said(page, b)


def start(page, name, trial):
    words = need(page)
    if words:
        page.act(catalog.style_ask, name, words, trial, said='The lead has it. Tell your lead to continue.')
