"""Tools > By hand: hands-on tool setup for the operator. The lead can prepare almost all of it instead.

Every step that starts a program or goes online asks first. Nothing here takes arguments from a request."""
import os
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import capabilities
from .dpi import font, px
from .review_ui import button, offers
from .theme import BG, GREY, scroll_page


class Setup(tk.Frame):
    def __init__(self, parent, page):
        super().__init__(parent, bg=BG)
        self.page, self.app, self.store = page, page.app, page.panel.store
        canvas = tk.Canvas(self, bg=BG, highlightthickness=0)
        bar = ttk.Scrollbar(self, command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)
        scroll_page(canvas)
        body = tk.Frame(canvas, bg=BG)
        inside = canvas.create_window(0, 0, anchor='nw', window=body)
        canvas.bind('<Configure>', lambda e: canvas.itemconfigure(inside, width=e.width))
        body.bind('<Configure>', lambda _: canvas.configure(scrollregion=canvas.bbox('all')))
        offers(body, 'You rarely need these. Telling the lead what you want is easier, and it prepares the tool for you.', [
            ('Look on this PC', self.scan), ('Add a program', self.add), ('Get code from GitHub', self.fetch),
            ('Connect a tool server', self.connect), ('Ask servers what they can do', self.schemas),
            ('Run an installer', self.install), ('Make a code graph', self.graph), ('Open in VS Code', self.vscode)])
        row = tk.Frame(body, bg=BG)
        row.pack(fill='x', pady=(px(10), px(4)))
        tk.Label(row, text='Extra folders to look in, separated by ;', bg=BG, fg=GREY, font=font(13)).pack(side='left', padx=(0, px(8)))
        self.roots = tk.StringVar(self, '; '.join(capabilities.load_roots(self.app.home)))
        button(row, 'Save folders', self.folders).pack(side='right', padx=(px(8), 0))
        ttk.Entry(row, textvariable=self.roots, font=font(13)).pack(side='left', fill='x', expand=True)
        tk.Label(body, text='For testing Formics itself', bg=BG, fg=GREY, font=font(14, True), anchor='w').pack(fill='x', pady=(px(18), px(4)))
        offers(body, '', [('Add pretend checker', lambda: self.pretend('enroll_fake')), ('Add pretend tester', lambda: self.pretend('enroll_verifier'))])

    def say(self, text):
        self.page.panel.said = text
        self.page.panel.note.configure(text=text)

    def run(self, work):
        """Do one step. Text is shown; an entry is opened on the Tools tab."""
        try:
            said, entry = work() or (None, None)
        except Exception as exc:
            self.say('Not done. '+str(exc)[:220])
            return
        if said is None:
            return
        self.page.follow = entry
        self.page.refresh(said)
        if entry:
            self.page.open('Tools')

    def scan(self):
        def work():
            self.say('Looking…')
            self.update_idletasks()
            n = len(capabilities.scan(self.app.home)['items'])
            return f'Found {n} program{"" if n == 1 else "s"} on this PC. Nothing was run.', None
        self.run(work)

    def folders(self):
        self.run(lambda: capabilities.save_roots(self.app.home, [r.strip() for r in self.roots.get().split(';') if r.strip()])
                 or ('Folders saved. Use Look on this PC to search them.', None))

    def add(self):
        def work():
            path = filedialog.askopenfilename(title='Choose a program', filetypes=[('Programs', '*.exe')], parent=self)
            name = path and simpledialog.askstring('Name', 'What should it be called? For example: Godot editor', parent=self)
            if not name:
                return None
            family = simpledialog.askstring('Type', 'What is it? godot, unity, unreal, blender, cmake, msvc, rust or other', initialvalue='other',
                                            parent=self) or 'other'
            e = capabilities.add_path(self.app.home, path, name, family.strip().lower())
            return 'Added to the list. Allow it for this project when you are ready.', e['id']
        self.run(work)

    def install(self):
        """Only the operator can choose and start an installer."""
        def work():
            if os.name != 'nt':
                raise ValueError('Install it with your system package manager, then use Look on this PC.')
            path = filedialog.askopenfilename(parent=self, title='Choose an installer you trust', filetypes=[('Windows installers', '*.exe *.msi')])
            if not path:
                return None
            installer = Path(path).resolve(strict=True)
            if installer.suffix.lower() not in ('.exe', '.msi') or not installer.is_file() or installer.drive.startswith('\\'):
                raise ValueError('Choose an installer that is on this PC.')
            if not messagebox.askyesno('Run installer?', f'Run this installer on your computer?\n\n{installer}\n\n'
                                       'Only continue if you trust who made it and where it came from.', default='no', parent=self):
                return None
            os.startfile(str(installer))
            return 'When the installer is finished, use Look on this PC.', None
        self.run(work)

    def graph(self):
        """Graphify reads the code of this project. Beside the window, because a large project takes a while."""
        import threading
        from . import codegraph
        repo, done = self.page.s['binding']['repo'], []
        def work():
            try:
                g = codegraph.make(repo)
                done.append(f'The code graph is ready: {len(g.files):,} files and {len(g.nodes):,} parts. Open Map, Code graph.')
            except Exception as exc:
                done.append('Not done. '+str(exc)[:220])
        def fetch():
            if self.winfo_exists():
                self.say(done[0]) if done else self.after(200, fetch)
        self.say('Graphify is reading the code. This can take a minute…')
        threading.Thread(target=work, daemon=True).start()
        self.after(200, fetch)

    def vscode(self):
        def work():
            code = next((e['path'] for e in capabilities.load_catalog(self.app.home)['items'].values() if e['family'] == 'vscode'), None)
            if not code:
                raise ValueError('VS Code was not found yet. Use Look on this PC first.')
            os.startfile(code, arguments='"'+self.page.s['binding']['repo']+'"')
        self.run(work)

    def pretend(self, name):
        def work():
            from . import worker_tools
            entry = getattr(worker_tools, name)(self.store, note='Added by the operator for testing')
            return entry['name']+' added. It is not a real tool.', entry.get('id')
        self.run(work)

    def fetch(self):
        """Two confirmed network steps: find the exact version, then download it to read."""
        from . import fetch

        def work():
            url = simpledialog.askstring('Get code from GitHub', 'GitHub address (https://github.com/owner/repo)', parent=self)
            if not url:
                return None
            ref = simpledialog.askstring('Version', 'Branch, tag or commit. Leave empty for the default.', parent=self) or None
            self.say('Asking GitHub for the exact version…')
            self.update_idletasks()
            info = fetch.resolve(url, ref)
            text = (f"{info['owner']}/{info['repo']}\n{info['ref']}, version {info['sha'][:12]}\nLicense: {info['license'] or 'unknown'}\n"
                    f"Size: {info['size_kb'] or '?'} KB{'   No longer maintained' if info['archived'] else ''}\n{info['description']}\n\n"
                    'Download this exact version? Nothing in it is run.')
            if not messagebox.askyesno('Download code?', text, parent=self):
                return 'Nothing was downloaded.', None
            self.say('Downloading…')
            self.update_idletasks()
            e = capabilities.add_to_catalog(self.app.home, fetch.download(self.app.home, info))
            r = e['report']
            return (f"Downloaded {e['name']}: {r['files']} files, {r['binary_count']} programs or other binary files, "
                    f"{len(r['possible_secrets'])} possible secrets. Allow it for this project if that looks right."), e['id']
        self.run(work)

    def connect(self):
        """Connect a local tool server (stdio MCP), such as an image maker, for this project."""
        ask = lambda title, text, initial='': simpledialog.askstring(title, text, initialvalue=initial, parent=self)
        added = []

        def work():
            command = filedialog.askopenfilename(title='Choose the server program, for example python.exe or node.exe',
                                                 filetypes=[('Programs', '*.exe')], parent=self)
            name = command and ask('Name', 'What should this tool server be called?')
            if not name:
                return None
            args = ask('Arguments', 'What to start it with, separated by |  (for example the path of its script)') or ''
            ops = ask('Allowed tools', 'Which of its tools may the AI use? Separate the names with commas.')
            policy = ops and ask('Data', 'Where does your data go? Write local, or the name of the service.', 'local')
            if not policy:
                return None
            cost = float(ask('Cost', 'About how many dollars does one use cost?', '0') or 0)
            request, row = None, self.page.items.get(self.page.selected)
            if row and row['what'] == 'req' and row['urgent'] and messagebox.askyesno(
                    'Answer the request?', f"Is {name} the answer to the request for {row['title']}?\nNo adds it on its own.", parent=self, default='no'):
                request = row['id'][4:]
            e = capabilities.add_mcp(self.store, name, command, [a.strip() for a in args.split('|') if a.strip()],
                                     [o.strip() for o in ops.split(',') if o.strip()], policy, cost, request=request)
            added.append(e['id'])
            return name+' is connected to this project. Tell your lead it can use it.', e['id']
        self.run(work)
        if added:
            self.schemas(added[0])

    def schemas(self, only=None):
        """Start each connected server once to list its tools. No tool is used."""
        def work():
            servers = [k for k, e in capabilities.view(self.store.read())['enrolled'].items() if e.get('kind') == 'mcp-stdio' and only in (None, k)]
            if not servers:
                return 'No tool servers are connected.', None
            if not messagebox.askyesno('Ask the server?' if len(servers) == 1 else 'Ask the servers?',
                                       f'Start {len(servers)} tool server{"" if len(servers) == 1 else "s"} once to list what they can do?\nNo tool is used.',
                                       parent=self, default='yes'):
                return None
            notes = []
            for k in servers:
                try:
                    out = capabilities.read_schemas(self.store, k)
                    notes.append(f"{k}: {len(out['read'])} tools read"+(f", not offered: {', '.join(out['missing'])}" if out['missing'] else ''))
                except Exception as exc:
                    notes.append(f'{k}: {str(exc)[:80]}')
            return '; '.join(notes)[:300], None
        self.run(work)
