"""Startup project picker for one Formics installation.

Normal startup choices: **Open a Formics project**, **Create a project**, **Link an existing
folder**. The picker lists projects already registered in the operator's state homes, identifies
an already-linked folder and reopens it, previews every write before Create/Link, and surfaces
conflicting lead configuration for an explicit decision. Nothing is written until the operator
confirms the preview. Launching the monitor is injected by ``formics start``; hidden-root tests
pass their own recorder through ``on_open`` and never start a process.
"""
import re
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from pathlib import Path

from . import project_hub
from .dpi import px
from .theme import BG, EMPHASIS as GREEN, GREY, RED
from .theme import Window


class ProjectPicker(Window):
    def __init__(self, parent=None, home=None, homes=None, on_open=None, askfolder=None,
                 askname=None, askdecision=None):
        super().__init__(parent)
        from . import panels
        self._panels = panels
        self.home = Path(home).expanduser().resolve() if home else project_hub.user_home()
        base = list(homes) if homes is not None else project_hub.search_homes()
        self.homes = []
        for h in [self.home, *base]:
            q = Path(h).expanduser().resolve()
            if q not in self.homes:
                self.homes.append(q)
        self.on_open = on_open
        self.askfolder = askfolder or self._askfolder
        self.askname = askname or self._askname
        self.askdecision = askdecision or self._askdecision
        self.records = []
        self.pending = None
        self.preview = None
        self.record = None
        self.error = None
        self.title('Formics  /  Projects')
        self.configure(bg=BG, padx=px(12), pady=px(10))
        try:
            self.geometry(f'{min(px(980), self.winfo_screenwidth() - 60)}x{min(px(760), self.winfo_screenheight() - 110)}')
        except tk.TclError:
            pass
        panels.label(self, 'Formics  ·  one installation, your projects', GREEN, 16).pack(fill='x')
        panels.label(self, 'Choose an existing Formics project, create a new project, or link an existing folder. '
                           'Projects can live in any folder you choose; each keeps its own tracked files and private '
                           'state in the user-data area. Portable/in-place setup stays available with formics init/new.',
                     GREY).pack(fill='x', pady=px(4))
        self.winfo_children()[-1].configure(wraplength=px(900))
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x', pady=px(4))
        self.open_button = panels.button(bar, 'Open a Formics project', self.choose_open, True)
        self.open_button.pack(side='left', padx=(0, px(6)))
        self.create_button = panels.button(bar, 'Create a project', self.choose_create)
        self.create_button.pack(side='left', padx=(0, px(6)))
        self.link_button = panels.button(bar, 'Link an existing folder', self.choose_link)
        self.link_button.pack(side='left')
        panels.button(bar, 'Refresh', self.refresh).pack(side='right')

        body = tk.Frame(self, bg=BG)
        body.pack(fill='both', expand=True, pady=px(4))
        left = tk.Frame(body, bg=BG)
        left.pack(side='left', fill='both', expand=False)
        right = tk.Frame(body, bg=BG)
        right.pack(side='left', fill='both', expand=True, padx=(px(10), 0))
        panels.label(left, 'Projects on this installation', GREEN).pack(anchor='w')
        self.list = tk.Listbox(left, width=44, height=16, exportselection=False, activestyle='none')
        self.list.pack(fill='both', expand=True)
        self.list.bind('<Double-Button-1>', self._open_selected)
        self.list.bind('<<ListboxSelect>>', self._select)
        panels.label(left, 'State home: ' + str(self.home), GREY).pack(anchor='w', pady=(px(5), 0))
        self.count = panels.label(left, '', GREY)
        self.count.pack(anchor='w')

        panels.label(right, 'Preview · nothing is written until you confirm', GREEN).pack(anchor='w')
        self.preview_text = tk.Text(right, height=18, wrap='word', font=('Consolas', 10), bg='#2a2a2a', fg='#ececec', insertbackground='#ececec')
        self.preview_text.pack(fill='both', expand=True, pady=px(3))
        buttons = tk.Frame(right, bg=BG)
        buttons.pack(fill='x')
        self.confirm_button = panels.button(buttons, 'Confirm link / create…', self.confirm_pending, True)
        self.confirm_button.pack(side='left', padx=(0, px(5)))
        self.cancel_button = panels.button(buttons, 'Cancel preview', self.cancel_pending)
        self.cancel_button.pack(side='left')
        self.note = panels.label(self, '', GREEN)
        self.note.pack(fill='x', pady=px(4))
        self.detail = panels.label(self, '', GREY)
        self.detail.pack(fill='x')
        self.refresh()
        self._sync()

    # ---- helpers
    def _askfolder(self, title='Choose a folder', initialdir=None):
        start = initialdir or (self.home.parent if self.home.parent.is_dir() else self.home)
        return filedialog.askdirectory(parent=self, title=title, mustexist=True, initialdir=str(start))

    def _askname(self, title, prompt):
        return simpledialog.askstring(title, prompt, parent=self)

    def _askdecision(self, title, text):
        return messagebox.askyesnocancel('Formics  /  ' + title, text, parent=self)

    def _say(self, text, error=False):
        self.note.config(text=text, fg=RED if error else GREEN)

    def _set_preview(self, text):
        self.preview_text.delete('1.0', 'end')
        self.preview_text.insert('1.0', text or '')

    def _sync(self):
        ready = self.pending is not None and self.preview is not None and self.preview.get('status') in ('ready', 'needs_decision')
        try:
            self.confirm_button.config(state='normal' if ready else 'disabled')
            self.cancel_button.config(state='normal' if self.pending is not None else 'disabled')
        except tk.TclError:
            pass

    def _format(self, out):
        lines = [f"{out.get('status', '').upper()}  ·  {out.get('kind', '') or ''}  ·  {out.get('folder', '')}"]
        if out.get('notes'):
            lines += ['', 'Notes:'] + ['  · ' + n for n in out['notes']]
        if out.get('blockers'):
            lines += ['', 'Blockers (resolve before applying):']
            for b in out['blockers']:
                lines.append('  · ' + str(b.get('text', b))[:300])
        lines += ['', f"State home: {out.get('home', '')}  ·  project key: {out.get('name', '')}  ·  profile: {out.get('profile', '')}"]
        lines.append(f"Git: {'existing repository (history preserved)' if out.get('git') == 'existing' else 'new repository will be initialized'}")
        if out.get('existing'):
            ex = out['existing']
            lines.append(f"Existing folder: {ex.get('files')} file(s), git={ex.get('git')}")
        if out.get('conflicts'):
            lines += ['', 'Conflicting lead configuration needs an explicit decision:']
            for c in out['conflicts']:
                lines.append(f"  · {c['path']}  ·  options: {' / '.join(c['options'])}")
                lines.append('    ' + c['reason'])
                lines.append(f"    existing sha256: {str(c.get('existing_sha256'))[:16]}…")
        lines += ['', 'Planned writes:']
        for row in out.get('planned', []):
            lines.append(f"  {row['action']:8} {row['path']}" + (f"  ({row['bytes']:,} bytes, sha256 {str(row.get('sha256'))[:12]}…)" if row.get('sha256') else ''))
        if out.get('mcp'):
            lines += ['', 'Project-scoped Formics bridge entry:',
                      '  bridge: ' + str(out.get('links', {}).get('bridge', '')),
                      '  args: ' + ' '.join(str(a) for a in out['mcp'].get('args', [])),
                      '  env: HADS_HOME=' + str((out['mcp'].get('env') or {}).get('HADS_HOME', ''))]
        return '\n'.join(lines)

    # ---- registry
    def refresh(self):
        try:
            self.records = project_hub.registry(self.homes)
        except OSError as exc:
            self.records = []
            self._say('Could not scan projects: ' + str(exc)[:200], error=True)
        self.list.delete(0, 'end')
        for rec in self.records:
            state = rec.get('status')
            where = rec.get('folder') or 'folder unknown'
            self.list.insert('end', f"{rec['name']}  ·  {state}  ·  {where}")
        ok = sum(1 for r in self.records if r.get('status') == 'ok')
        self.count.config(text=f"{len(self.records)} registered · {ok} ready · searched {len(self.homes)} state home(s)")

    def _select(self, _event=None):
        sel = self.list.curselection()
        if not sel or sel[0] >= len(self.records):
            return
        rec = self.records[sel[0]]
        self.detail.config(text=f"{rec['name']} · {rec.get('profile', '')} · id {rec.get('id', '')[:12]} · home {rec.get('home')} · {rec.get('folder')}")

    def _open_selected(self, _event=None):
        sel = self.list.curselection()
        if sel and sel[0] < len(self.records):
            return self.open_record(self.records[sel[0]])
        return None

    # ---- open
    def _open_record(self, rec):
        self.record = rec
        if rec.get('status') == 'ok':
            self._say(f"Opening {rec['name']}  ·  {rec['folder']}  ·  state {rec['home']}")
            if callable(self.on_open):
                self.on_open(rec)
        else:
            self._say(f"{rec['name']} is registered but unavailable: {rec.get('error', 'state unreadable')}", error=True)
        return rec

    def open_record(self, rec):
        return self._open_record(rec)

    def open_folder(self, folder):
        """Read-only lookup: identify an already-linked folder and reopen it; else explain how to link."""
        out = project_hub.open_target(folder, self.homes)
        if out['status'] == 'linked':
            self._set_preview(f"Already linked: {out['project']['name']}  ·  {out['project']['folder']}\n"
                              f"state home: {out['project']['home']}\nThis folder reopens that project; nothing was written.")
            self._open_record(out['project'])
            self._say(f"Already linked folder identified and reopened: {out['project']['name']}.")
        elif out['status'] == 'linked-unavailable':
            self._set_preview('Registered project is unavailable: ' + str(out['project'].get('error', '')))
            self._say('Linked project unavailable: ' + str(out['project'].get('error', ''))[:200], error=True)
        elif out['status'] == 'unlinked':
            self._set_preview(f"{out['folder']}\n\nNot linked to a Formics project yet. Use Link an existing folder to preview "
                              "the exact writes and any conflicting lead configuration.")
            self._say('Folder is not linked yet. Nothing was written.')
        else:
            self._say(out.get('error', 'Invalid folder.'), error=True)
        return out

    def choose_open(self):
        folder = self.askfolder(title='Open a Formics project: choose the project folder')
        return self.open_folder(folder) if folder else None

    # ---- link / create preview + confirmation
    def preview_link(self, folder, name=None, profile='auto', design_gate=True):
        self.preview = project_hub.link_preview(folder, home=self.home, name=name, profile=profile,
                                                design_gate=design_gate)
        self.pending = dict(kind='link', folder=str(folder), name=name, profile=profile,
                            design_gate=design_gate, preview=self.preview)
        self._set_preview(self._format(self.preview))
        status = self.preview.get('status')
        if status == 'linked':
            self.pending = None
            self._say('Already linked; reopening the existing project.')
            return self.preview
        self._say('Preview ready. Review conflicts/writes, then confirm.' if status in ('ready', 'needs_decision')
                  else 'Blocked: ' + str(self.preview.get('blockers', [{}])[0].get('text', ''))[:220],
                  error=status == 'blocked')
        self._sync()
        return self.preview

    def preview_create(self, name, folder, profile='auto', design_gate=True):
        self.preview = project_hub.create_preview(name, folder, home=self.home, profile=profile,
                                                  design_gate=design_gate)
        self.pending = dict(kind='create', name=name, folder=str(folder), profile=profile,
                            design_gate=design_gate, preview=self.preview)
        self._set_preview(self._format(self.preview))
        status = self.preview.get('status')
        self._say('Preview ready. Review planned writes, then confirm.' if status in ('ready', 'needs_decision')
                  else 'Blocked: ' + str(self.preview.get('blockers', [{}])[0].get('text', ''))[:220],
                  error=status == 'blocked')
        self._sync()
        return self.preview

    def choose_link(self):
        folder = self.askfolder(title='Link an existing folder: choose the project root')
        if not folder:
            return None
        return self._preview(self.preview_link, folder)

    def choose_create(self):
        name = self.askname('Create a project', 'Project name:')
        if not name:
            return None
        folder = self.askfolder(title='Create a project: choose a new empty folder or an existing empty folder')
        if not folder:
            return None
        # The key names a state folder. Turn an ordinary title such as "3.35ds test" into a valid one.
        key = re.sub(r'[^a-z0-9_-]+', '-', name.strip().lower()).strip('-_')[:64]
        if not key:
            self._say('Use at least one letter (a-z) or digit in the project name.', error=True)
            return None
        return self._preview(self.preview_create, key, folder)

    def _preview(self, build, *args):
        """Show why a preview could not be built. Tk would otherwise drop the error silently."""
        try:
            return build(*args)
        except (ValueError, OSError) as exc:
            self.cancel_pending()
            self._say('Windows does not let Formics write there. Choose another folder.' if isinstance(exc, PermissionError) else
                      'Cannot use this project: ' + str(exc)[:240], error=True)
            return None

    def _decide_conflicts(self, conflicts):
        decisions = {}
        for c in conflicts:
            options = list(c['options'])
            answer = self.askdecision(c['path'], c['reason'] + '\n\nYes = ' + options[0] + '\nNo = ' + (options[1] if len(options) > 1 else options[0]) + '\nCancel = do not apply')
            if answer is None:
                return None
            decisions[c['path']] = options[0] if answer else (options[1] if len(options) > 1 else 'keep')
        return decisions

    def confirm_pending(self, decisions=None):
        """Apply the pending create/link after confirmation. Returns the result or None (error shown in-window)."""
        if self.pending is None or self.preview is None:
            self._say('Nothing to confirm. Choose Create or Link and review a preview first.', error=True)
            return None
        if self.preview.get('status') == 'blocked':
            self._say('Blocked: ' + str(self.preview.get('blockers', [{}])[0].get('text', ''))[:240], error=True)
            return None
        p = self.pending
        if decisions is None:
            if self.preview.get('conflicts'):
                decisions = self._decide_conflicts(self.preview['conflicts'])
                if decisions is None:
                    self._say('Cancelled at the conflicting lead configuration decision. Nothing was written.')
                    return None
            else:
                decisions = {}
        try:
            if p['kind'] == 'link':
                out = project_hub.link_apply(p['folder'], home=self.home, name=p['name'], profile=p['profile'],
                                             design_gate=p['design_gate'], decisions=decisions, confirm=True)
            else:
                out = project_hub.create_apply(p['name'], p['folder'], home=self.home, profile=p['profile'],
                                               design_gate=p['design_gate'], decisions=decisions, confirm=True)
        except (ValueError, OSError) as exc:
            self._say('Not applied: ' + str(exc)[:260], error=True)
            return None
        self.pending = None
        self.preview = None
        self._sync()
        self.refresh()
        rec = out.get('project')
        self._set_preview(f"Applied: {out.get('name')}  ·  {out.get('folder')}\n"
                          f"state home: {out.get('home')}\n"
                          + '\n'.join('  ' + w['action'] + '  ' + w['path'] for w in out.get('written', []))
                          + '\n\nOpen the project folder in Claude Code or Codex; its .mcp.json/.codex config binds the '
                            'installed Formics bridge to this project identity, path and state home.')
        if rec:
            self._open_record(rec)
        return out

    def cancel_pending(self):
        self.pending = None
        self.preview = None
        self._set_preview('')
        self._say('Preview cancelled. Nothing was written.')
        self._sync()


def start_picker(on_open=None, home=None):
    """Open the picker as a normal startup window (used by ``formics start``)."""
    root = tk.Tk()
    from . import theme
    theme.install(root)
    root.withdraw()
    win = ProjectPicker(root, home=home, on_open=on_open)
    win.protocol('WM_DELETE_WINDOW', lambda: (win.destroy(), root.destroy()))
    win.deiconify()
    win.lift()
    win.mainloop()
    return win
