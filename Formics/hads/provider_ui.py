"""Settings > Models: a model and separate limits for each provider, and one confirmed batch of ready files."""
import tkinter as tk
from tkinter import ttk, simpledialog
from concurrent.futures import ThreadPoolExecutor

from . import agent_clients, auto, batch, provider_limits as limits
from .dpi import font, px
from .panels import AMBER, BG, GREEN, GREY, area, label
from .review_ui import button
from .theme import PANEL, TEXT, Window

AUTO_LABEL = 'Automatic'
ROUTING_LABEL = 'Follow the choice above'
NAMES = {'claude': 'Claude (subscription)', 'codex': 'Codex (subscription)', limits.GO: 'OpenCode Go (paid by use)'}
COLUMNS = (('requests', 'Requests'), ('slots', 'At once'), ('tokens', 'Tokens'), ('usd', 'Dollars'))


class Models(tk.Frame):
    """One card per provider. The Settings page saves it together with everything else."""
    def __init__(self, parent, page):
        super().__init__(parent, bg=BG)
        from . import agents
        self.page, self.fields, self.used = page, {}, {}
        readonly = page.panel.readonly
        found, added = limits.discover(), agents.load()
        page.heading(self, 'Each provider')
        page.words(self, 'Empty means no separate limit. 0 means it may not be used. The project limits always apply too.').pack(fill='x', pady=(0, px(6)))
        for c in limits.all_clients():
            box = tk.Frame(self, bg=PANEL, padx=px(14), pady=px(10))
            box.pack(fill='x', pady=(0, px(6)), padx=(0, px(6)))
            page.words(box, NAMES.get(c, c), TEXT, 14, True).pack(fill='x')
            self.used[c] = page.words(box, '')
            self.used[c].pack(fill='x', pady=(0, px(6)))
            line = tk.Frame(box, bg=PANEL)
            line.pack(fill='x')
            options = ([ROUTING_LABEL, AUTO_LABEL, *auto.provider.GO_MODELS] if c == limits.GO else list(added[c]['models']) if c in added else
                       list(dict.fromkeys([AUTO_LABEL, agent_clients.DEFAULTS[c], *found.get(c, [])])))
            for field, title in (('model', 'Model'), *COLUMNS):
                if field == 'usd' and c in agent_clients.DEFAULTS:
                    continue
                cell = tk.Frame(line, bg=PANEL)
                cell.pack(side='left', padx=(0, px(14)))
                tk.Label(cell, text=title, bg=PANEL, fg=GREY, font=font(12), anchor='w').pack(fill='x')
                var = tk.StringVar(self)
                w = (ttk.Combobox(cell, textvariable=var, values=options, width=28, font=font(13),
                                  state='disabled' if readonly else 'readonly' if c == limits.GO or c in added else 'normal')
                     if field == 'model' else ttk.Entry(cell, textvariable=var, width=10, font=font(13), state='disabled' if readonly else 'normal'))
                w.pack()
                self.fields[c, field] = var
        self.fill(page.s)
        for var in self.fields.values():
            var.trace_add('write', lambda *_: page.changed())
        page.heading(self, 'Send files yourself')
        page.words(self, 'Normally the lead starts work. Here you can send a few ready files once. You see the exact messages and the price first.').pack(
            fill='x', pady=(0, px(6)))
        b = button(self, 'Choose files to send', lambda: Batch(page.panel))
        b.configure(state='disabled' if readonly else 'normal')
        b.pack(anchor='w', pady=(0, px(12)))

    @staticmethod
    def shown(client, field, value):
        if field == 'model':
            return AUTO_LABEL if value == 'auto' else value or ROUTING_LABEL
        return '' if value is None else f'{value:g}' if type(value) is float else str(value)

    def fill(self, s):
        self.config_ = self.page.providers
        for (c, field), var in self.fields.items():
            var.set(self.shown(c, field, self.config_[c][field]))
        for c, w in self.used.items():
            u = limits.usage(s, c)
            w.configure(text=f"Used so far: {u['requests']} requests, {u['tokens']:,} tokens"+(f", ${u['usd']:.4f}" if u['usd'] is not None else '')
                        +(f". {u['slots']} running now." if u['slots'] else '.'))

    def edits(self):
        return [key for key, var in self.fields.items() if var.get().strip() != self.shown(*key, self.config_[key[0]][key[1]])]

    def values(self):
        out = {c: dict(r) for c, r in self.config_.items()}
        for (c, field), var in self.fields.items():
            raw = var.get().strip()
            if field == 'model':
                out[c][field] = '' if raw == ROUTING_LABEL else 'auto' if raw == AUTO_LABEL else raw
                continue
            try:
                out[c][field] = (float(raw) if field == 'usd' else int(raw)) if raw else None
            except ValueError:
                raise ValueError(f'{dict(COLUMNS)[field]} for {NAMES.get(c, c)} must be a number or empty.') from None
        return out


class Batch(Window):
    """Pick ready files, look at exactly what would be sent, then send them once."""
    def __init__(self, panel):
        super().__init__(panel.winfo_toplevel())
        self.store = panel.store
        self.title('Formics  /  Send files')
        self.configure(bg=BG, padx=px(18), pady=px(14))
        label(self, 'Files that can start', GREEN, 18).pack(fill='x')
        label(self, 'Click the files you want to send. Each result waits in Reviews. Nothing is tried again by itself.', GREY).pack(fill='x', pady=(px(4), px(10)))
        foot = tk.Frame(self, bg=BG)
        foot.pack(side='bottom', fill='x', pady=(px(10), 0))
        button(foot, 'Preview batch', self.preview, True).pack(side='right')
        self.ready = tk.Listbox(self, selectmode='multiple', exportselection=False, font=font(14))
        self.ready.pack(fill='both', expand=True)
        state = self.store.read()
        self.keys = auto.priority(state)
        for key in self.keys:
            t = state['tasks'][key]
            self.ready.insert('end', f"{t['path']}     {NAMES.get(t['engine'], t['engine'])}")
        self.note = label(foot, '' if self.keys else 'No files can start right now.', GREY)
        self.note.pack(side='left', fill='x', expand=True)
        self.note.bind('<Configure>', lambda e: self.note.configure(wraplength=max(60, e.width-8)))

    def preview(self):
        try:
            chosen = [self.keys[i] for i in self.ready.curselection()]
            if not chosen:
                raise ValueError('Click at least one file first.')
            s = self.store.read()
            saved = limits.settings(s)
            req = batch.preview(self.store, s, chosen)
        except Exception as exc:
            self.note.config(text=str(exc), fg=AMBER)
            return
        win = Window(self, dialog=True, bg=BG, padx=16, pady=16)
        win.title('Formics  /  Review what is sent')
        win.geometry('830x620')
        win.transient(self)
        win.grab_set()
        sums = batch.totals(req)
        label(win, f"{len(req)} request{'' if len(req) == 1 else 's'}, up to {sum(v['tokens'] for v in sums.values()):,} tokens", GREEN, 16).pack(anchor='w')
        for client, v in sums.items():
            cap = saved[client]['tokens']
            label(win, f"{client}:  {v['requests']} requests,  {v['tokens']:,} tokens"+(f",  ${v['usd']:.4f}" if client == limits.GO else '')
                  +(f"   /   limit {cap:,}" if cap is not None else ''), GREY, 12).pack(anchor='w')
        label(win, 'These are estimates. Subscriptions use your account\'s own allowance. A provider\'s program may add its own instructions.', GREY).pack(anchor='w')
        bottom = tk.Frame(win, bg=BG)
        bottom.pack(side='bottom', fill='x')
        box = area(win, 20)
        box.pack(fill='both', expand=True, pady=10)
        for key, r in req.items():
            system = auto.provider.WORKER_SYSTEM if r.client == limits.GO else agent_clients.SYSTEM
            box.insert('end', f'{key}   /   {r.client}   /   {r.model}   /   {r.scope}   /   {r.reserve:,} tokens'
                       +(f'   /   ${r.usd:.4f}' if r.client == limits.GO else '')+f'\nWhy: {r.reason}\n{system}\n{r.prompt}\n\n')
        box.configure(state='disabled')
        button(bottom, 'Cancel', win.destroy).pack(side='left')
        button(bottom, 'Approve and send once', lambda: self.send(win, s, req), True).pack(side='right')

    def send(self, win, s, req):
        win.destroy()
        key = None
        if any(r.client == limits.GO for r in req.values()):
            from . import go_vault
            try:
                key = go_vault.load()
            except (OSError, ValueError):
                pass
            if not key:
                key = simpledialog.askstring('OpenCode Go', 'Your OpenCode Go key, for this batch only', show='*', parent=self)
            if not key:
                self.note.config(text='Nothing was sent.', fg=AMBER)
                return
        pool = ThreadPoolExecutor(1)
        future = pool.submit(batch.run, self.store, s, req, key)
        pool.shutdown(wait=False)
        self.note.config(text='Sent. Follow it under Work. Results wait in Reviews.', fg=GREEN)

        def poll():
            if not future.done():
                self.after(400, poll)
            elif future.exception():
                self.note.config(text='Stopped. '+str(future.exception())[:140], fg=AMBER)
            else:
                self.note.config(text='Finished. Look in Reviews for the results.', fg=GREEN)
        poll()
