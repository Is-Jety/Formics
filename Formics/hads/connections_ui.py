"""Monitor > Connections: connect the worker agents this installation can use. Keys are typed here only and go
straight to Windows Credential Manager; nothing here sends a model request except the explicit, confirmed key test."""
import threading
from queue import SimpleQueue, Empty
import webbrowser
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from . import connections, theme
from .dpi import px
from .panels import label, button

HELP = {'claude': 'https://docs.anthropic.com/en/docs/claude-code/overview', 'codex': 'https://github.com/openai/codex',
        'opencode-go': 'https://opencode.ai'}


class ConnectionsView(tk.Frame):
    """The Connections page of the monitor."""
    def __init__(self, master):
        super().__init__(master, bg=theme.BG, padx=px(20), pady=px(16))
        self.columnconfigure(0, weight=1)
        top = tk.Frame(self, bg=theme.BG)
        top.grid(row=0, sticky='ew')
        label(top, 'Connections', theme.EMPHASIS, 18).pack(side='left')
        button(top, 'Recheck', lambda: self.load(True)).pack(side='right')
        label(self, 'Worker agents this Formics installation can use. The lead sees only which are ready, never keys.',
              theme.GREY).grid(row=1, sticky='w', pady=(4, 0))
        self.note = label(self, 'Checking…', theme.GREY, 12)
        self.note.grid(row=2, sticky='w', pady=(2, 8))
        # Scrollable body: the page grows with each added agent.
        self.rowconfigure(3, weight=1)
        holder = tk.Frame(self, bg=theme.BG)
        holder.grid(row=3, sticky='nsew')
        holder.rowconfigure(0, weight=1)
        holder.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(holder, bg=theme.BG, highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky='nsew')
        bar = ttk.Scrollbar(holder, orient='vertical', command=self.canvas.yview)
        bar.grid(row=0, column=1, sticky='ns')
        self.canvas.configure(yscrollcommand=bar.set)
        self.body = tk.Frame(self.canvas, bg=theme.BG)
        self.body.columnconfigure(1, weight=1)
        win = self.canvas.create_window(0, 0, anchor='nw', window=self.body)
        self.body.bind('<Configure>', lambda e: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<Configure>', lambda e: self.canvas.itemconfigure(win, width=e.width))
        theme.scroll_page(self.canvas)
        self.load(False)

    # ------------------------------------------------------------------ data
    def background(self, work, display):
        # Only the event loop touches Tk, even if the user switches pages during a check.
        result = SimpleQueue()
        def poll():
            try:
                value = result.get_nowait()
            except Empty:
                self._poll = self.after(80, poll)
                return
            self._poll = None
            display(value)
        if getattr(self, '_poll', None):
            self.after_cancel(self._poll)
        threading.Thread(target=lambda: result.put(work()), daemon=True).start()
        self._poll = self.after(80, poll)

    def destroy(self):
        if getattr(self, '_poll', None):
            self.after_cancel(self._poll)
            self._poll = None
        super().destroy()

    def load(self, refresh):
        self.note.config(text='Checking… (signed-in checks start each client briefly)', fg=theme.GREY)
        def work():
            try:
                rows = connections.status(refresh)
            except Exception as exc:  # shown, never raised into Tk
                rows = exc
            return rows
        self.background(work, self.show)

    def show(self, rows):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        for w in self.body.winfo_children():
            w.destroy()
        if isinstance(rows, Exception):
            self.note.config(text='Could not check connections: '+type(rows).__name__, fg=theme.ACCENT)
            return
        r = 0
        for key in ('claude', 'codex', 'opencode-go'):
            row = rows[key]
            ok = row['connected']
            label(self.body, row['name'], theme.EMPHASIS, 15).grid(row=r, column=0, sticky='w', pady=(6, 0))
            state = tk.Frame(self.body, bg=theme.BG)
            state.grid(row=r, column=1, sticky='w', padx=12, pady=(6, 0))
            label(state, ('●  ' if ok else '○  ')+row['detail'], theme.TEXT if ok else theme.ACCENT, 13).pack(side='left')
            label(state, '     '+row['kind'], theme.GREY, 12).pack(side='left')
            actions = tk.Frame(self.body, bg=theme.BG)
            actions.grid(row=r, column=2, sticky='e', pady=(6, 0))
            if key in ('claude', 'codex'):
                if not row['installed']:
                    button(actions, 'How to install', lambda k=key: webbrowser.open(HELP[k])).pack(side='left', padx=4)
                elif not ok:
                    button(actions, 'Sign in', lambda k=key: self.login(k), True).pack(side='left', padx=4)
            r += 1
            if key == 'opencode-go':
                r = self.opencode(row, r)
        for key, row in rows.items():
            if row.get('added'):
                r = self.agent_row(key, row, r)
        r = self.add_form(r)
        self.note.config(text='Up to date. Sign-in windows are the clients\' own; come back and press Recheck.', fg=theme.GREY)

    def opencode(self, row, r):
        box = tk.Frame(self.body, bg=theme.PANEL, padx=px(12), pady=px(8))
        box.grid(row=r, column=0, columnspan=3, sticky='ew', pady=(6, 0))
        box.columnconfigure(1, weight=1)
        label_ = lambda text, rr, c=theme.GREY: tk.Label(box, text=text, bg=theme.PANEL, fg=c, anchor='w').grid(
            row=rr, column=0, sticky='w', padx=(0, 10), pady=3)
        label_('Program', 0)
        self.program = ttk.Combobox(box, values=row['found'], width=60)
        self.program.set(row['found'][0] if row['found'] else '')
        self.program.grid(row=0, column=1, sticky='ew')
        prog = tk.Frame(box, bg=theme.PANEL)
        prog.grid(row=0, column=2, padx=(8, 0))
        button(prog, 'Browse…', self.browse).pack(side='left', padx=2)
        button(prog, 'Use this OpenCode', self.approve, True).pack(side='left', padx=2)
        label_('In use', 1)
        tk.Label(box, text=row.get('effective_path') or row['program'] or 'none',wraplength=px(460), bg=theme.PANEL, fg=theme.TEXT, anchor='w').grid(row=1, column=1, sticky='w')
        if row['program'] and row['program'] != 'Formics copy':
            button(box, 'Forget', self.forget).grid(row=1, column=2, sticky='e')
        label_('Go key', 2)
        self.key = ttk.Entry(box, show='*', width=60)
        self.key.grid(row=2, column=1, sticky='ew')
        keys = tk.Frame(box, bg=theme.PANEL)
        keys.grid(row=2, column=2, padx=(8, 0))
        button(keys, 'Save key', self.save_key, True).pack(side='left', padx=2)
        button(keys, 'Remove', self.remove_key).pack(side='left', padx=2)
        button(keys, 'Test', self.test_key).pack(side='left', padx=2)
        tk.Label(box, text=('Key saved in '+row['key_store'] if row['key_saved'] else 'No key saved')+
                 '. Saving replaces the shared key for this Windows user. Test contacts the provider.',
                 bg=theme.PANEL, fg=theme.GREY, anchor='w', wraplength=px(640), justify='left').grid(
                     row=3, column=0, columnspan=3, sticky='w', pady=(6, 0))
        return r+1

    # ------------------------------------------------------------------ actions
    def login(self, key):
        try:
            connections.open_login(key)
            self.note.config(text='Finish signing in in the new window, then press Recheck.', fg=theme.TEXT)
        except Exception as exc:
            self.note.config(text='Could not start sign-in: '+str(exc)[:120], fg=theme.ACCENT)

    def browse(self):
        path = filedialog.askopenfilename(parent=self, title='Choose your OpenCode program',
                                          filetypes=[('OpenCode', 'opencode*'), ('All files', '*')])
        if path:
            self.program.set(path)

    def approve(self):
        path = self.program.get().strip()
        if not path:
            self.note.config(text='Choose your OpenCode program first (Browse…).', fg=theme.ACCENT)
            return
        try:
            row = connections.approve_opencode(path)
        except Exception as exc:
            self.note.config(text=str(exc)[:160], fg=theme.ACCENT)
            return
        warn = '' if connections.TESTED_OPENCODE in row['version'] else (
            f"  Formics is tested with OpenCode {connections.TESTED_OPENCODE}; this is {row['version']}.")
        self.note.config(text='Approved '+row['version']+'.'+warn, fg=theme.TEXT)
        self.load(True)

    def forget(self):
        connections.forget_opencode()
        self.load(True)

    def save_key(self):
        from . import go_vault
        try:
            go_vault.save(self.key.get())
            self.note.config(text='Key saved. It is never shown again.', fg=theme.TEXT)
        except ValueError:
            self.note.config(text='Check the key and remove spaces.', fg=theme.ACCENT)
        except OSError:
            self.note.config(text='Windows Credential Manager could not save it.', fg=theme.ACCENT)
        finally:
            self.key.delete(0, 'end')
        self.load(True)

    def remove_key(self):
        from . import go_vault
        if messagebox.askyesno('Remove key?', 'Remove the saved OpenCode Go key from this PC? The key itself is not revoked.', parent=self):
            try:
                go_vault.remove()
            except OSError:
                pass
            self.load(True)

    def test_key(self):
        if not messagebox.askyesno('Test saved key?', 'Send ONE tiny request (at most 16 output tokens) to OpenCode Go '
                                   'with the saved key? This uses a negligible amount of Go quota.', parent=self):
            return
        def work():
            from . import go_check, go_vault
            try:
                key = go_vault.load()
                result = go_check.check(key) if key else 'No saved key.'
            except (OSError, ValueError):
                result = 'The saved key could not be read.'
            return result
        self.note.config(text='Testing…', fg=theme.GREY)
        self.background(work, lambda result: self.note.config(text=result, fg=theme.TEXT))


    # ------------------------------------------------------------------ added agents
    def agent_row(self, agent, row, r):
        ok = row['connected']
        label(self.body, row['name'], theme.EMPHASIS, 15).grid(row=r, column=0, sticky='w', pady=(10, 0))
        state = tk.Frame(self.body, bg=theme.BG)
        state.grid(row=r, column=1, sticky='w', padx=12, pady=(10, 0))
        label(state, ('●  ' if ok else '○  ')+row['detail'], theme.TEXT if ok else theme.ACCENT, 13).pack(side='left')
        label(state, '     '+row['kind'], theme.GREY, 12).pack(side='left')
        actions = tk.Frame(self.body, bg=theme.BG)
        actions.grid(row=r, column=2, sticky='e', pady=(10, 0))
        button(actions, 'Test', lambda: self.agent_test(agent, row['models'][0])).pack(side='left', padx=2)
        button(actions, 'Remove', lambda: self.agent_remove(agent)).pack(side='left', padx=2)
        if row['type'] != 'cli':
            keybox = tk.Frame(self.body, bg=theme.BG)
            keybox.grid(row=r+1, column=1, columnspan=2, sticky='ew', padx=12)
            entry = ttk.Entry(keybox, show='*', width=48)
            entry.pack(side='left', fill='x', expand=True)
            button(keybox, 'Save key', lambda e=entry: self.agent_key(agent, e)).pack(side='left', padx=4)
        label(self.body, 'Models: '+', '.join(row['models']), theme.GREY, 12).grid(row=r+2, column=0, columnspan=3, sticky='w')
        return r+3

    def add_form(self, r):
        from .agents import TYPES
        box = tk.Frame(self.body, bg=theme.PANEL, padx=px(12), pady=px(10))
        box.grid(row=r, column=0, columnspan=3, sticky='ew', pady=(16, 0))
        box.columnconfigure(1, weight=1)
        tk.Label(box, text='Add an agent', bg=theme.PANEL, fg=theme.EMPHASIS, font=('Segoe UI', 13, 'bold'),
                 anchor='w').grid(row=0, column=0, columnspan=3, sticky='w')
        tk.Label(box, text='API agents use Base URL and Key (blank URL for Anthropic). Command-line agents use Program and '
                 'Arguments; the prompt arrives on stdin and {model} in arguments is replaced. Keys are stored in '
                 'Windows Credential Manager. Every request still needs your approval.', bg=theme.PANEL, fg=theme.GREY,
                 anchor='w', justify='left', wraplength=px(720)).grid(row=1, column=0, columnspan=3, sticky='w', pady=(2, 8))
        self.form = {}
        fields = [('type', 'Type'), ('id', 'Name (id)'), ('base_url', 'Base URL'), ('models', 'Models (comma-separated)'),
                  ('key', 'Key'), ('price_in', 'Price in, USD per M tokens'), ('price_out', 'Price out, USD per M tokens'),
                  ('context', 'Context window (tokens)'), ('program', 'Program'), ('args', 'Arguments')]
        for n, (field, text) in enumerate(fields, 2):
            tk.Label(box, text=text, bg=theme.PANEL, fg=theme.GREY, anchor='w').grid(row=n, column=0, sticky='w', padx=(0, 10), pady=2)
            if field == 'type':
                w = ttk.Combobox(box, values=list(TYPES.values()), state='readonly', width=40)
                w.set(TYPES['openai'])
            else:
                w = ttk.Entry(box, show='*' if field == 'key' else '', width=60)
            w.grid(row=n, column=1, sticky='ew', pady=2)
            self.form[field] = w
        self.form['base_url'].insert(0, 'https://api.openai.com/v1')
        button(box, 'Browse…', self.agent_browse).grid(row=2+[f for f, _ in fields].index('program'), column=2, padx=(8, 0))
        button(box, 'Add agent', self.agent_add, True).grid(row=len(fields)+2, column=1, sticky='e', pady=(8, 0))
        return r+1

    def agent_browse(self):
        path = filedialog.askopenfilename(parent=self, title='Choose the agent program')
        if path:
            self.form['program'].delete(0, 'end')
            self.form['program'].insert(0, path)

    def agent_add(self):
        import shlex
        from . import agents
        f = {k: w.get().strip() for k, w in self.form.items()}
        kind = next(k for k, v in agents.TYPES.items() if v == f['type'])
        def number(v, cast=float):
            return cast(v) if v else None
        try:
            cfg = dict(id=f['id'], type=kind, models=[m.strip() for m in f['models'].split(',') if m.strip()],
                       price_in=number(f['price_in']), price_out=number(f['price_out']), context=number(f['context'], int))
            if kind == 'cli':
                cfg.update(program=f['program'], args=shlex.split(f['args'], posix=False))
            else:
                cfg.update(base_url=f['base_url'] if kind == 'openai' or f['base_url'] else '',
                           needs_key=not (kind == 'openai' and '://127.0.0.1' in f['base_url'] or '://localhost' in f['base_url']))
                if kind == 'anthropic' and 'openai.com' in cfg['base_url']:
                    cfg['base_url'] = ''
            agents.add(cfg, f['key'] or None)
        except (ValueError, OSError) as exc:
            self.note.config(text='Not added: '+str(exc)[:200], fg=theme.ACCENT)
            return
        finally:
            self.form['key'].delete(0, 'end')
        self.note.config(text=f"Added {cfg['id']}. Set its limits and model in Settings > Models; the lead can "
                              "now plan with it.", fg=theme.TEXT)
        self.load(True)

    def agent_key(self, agent, entry):
        from . import agents
        try:
            agents.save_key(agent, entry.get().strip())
            self.note.config(text='Key saved for '+agent+'.', fg=theme.TEXT)
        except (ValueError, OSError) as exc:
            self.note.config(text=str(exc)[:160], fg=theme.ACCENT)
        finally:
            entry.delete(0, 'end')
        self.load(True)

    def agent_remove(self, agent):
        from . import agents
        if messagebox.askyesno('Remove agent?', f'Remove {agent} and its saved key from this PC? Projects that planned '
                               'work for it will need another agent.', parent=self):
            agents.remove(agent)
            self.load(True)

    def agent_test(self, agent, model):
        if not messagebox.askyesno('Test agent?', f'Send ONE tiny request ("Reply with OK", at most 16 output tokens) to '
                                   f'{agent} / {model}? It may cost a fraction of a cent.', parent=self):
            return
        def work():
            from . import agent_clients
            try:
                reply = agent_clients.worker(agent, 16).generate(agent_clients.Request(model, 'Reply with OK.', 'test.txt', agent))
                result = f'{agent} answered ({reply.input_tokens} in / {reply.output_tokens} out tokens).'
            except Exception as exc:
                result = f'{agent} test failed: {agent_clients.category(exc)} ({str(exc)[:80]})'
            return result
        self.note.config(text='Testing '+agent+'…', fg=theme.GREY)
        self.background(work, lambda result: self.note.config(text=result, fg=theme.TEXT))
