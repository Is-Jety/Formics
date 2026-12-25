"""The Settings page: short groups, one sentence per setting, and one Save button for all of them.

Nothing changes until Save. Saving goes through settings_queue, which refuses when the settings changed
meanwhile. A change also counts while work runs."""
import json
import tkinter as tk
from tkinter import ttk

from . import auto, capabilities, guide, profiles, settings_queue, stages
from .dpi import font, px
from .review_ui import button, tabs
from .theme import ACCENT, BG, EMPHASIS, GREY, LINE, PANEL, TEXT, scroll_page

GROUPS = {
    'Limits': [('Money', ['spend_cap', 'request_ceiling']), ('Speed and size', ['concurrency', 'attempts', 'max_files'])],
    'Approvals': [('Waits for you', ['design_gate', 'visual', 'patterns', 'roles']), ('Can happen without asking', ['auto_requests', 'auto_writes', 'pictures', 'auto_resume', 'go_ahead']),
                  ('The lead may do this for you', ['lead_reviews', 'redo_reviews', 'lead_design', 'lead_looks', 'lead_plan', 'lead_tools', 'lead_limits']),
                  ('Managers', ['manager_reviews', 'manager_questions'])],
    'Models': [('Choosing a model', ['routing'])],
    'Advanced': [('Helpers', ['depth', 'max_children']), ('What workers are told', ['context', 'memory_requests', 'review_memory_gaps']),
                 ('OpenCode Go requests', ['go_input', 'go_output', 'go_timeout', 'go_first', 'go_idle'])],
    'Templates': []}
INTRO = {'Limits': 'How much a project may spend and how big it may get.',
         'Approvals': 'What waits for you, and what can go ahead without you.',
         'Models': 'Which AI does the work, and separate limits for each one.',
         'Advanced': 'The normal values work for most projects. You rarely need these.',
         'Templates': 'Keep a setup you like and use it in other projects.'}
UNITS = dict(spend_cap='dollars', go_input='tokens', go_output='tokens', go_timeout='seconds', go_first='seconds', go_idle='seconds', context='characters')
NEEDS = dict(redo_reviews='lead_reviews', manager_reviews='lead_reviews')       # only counts while the other is on
RANGES = dict(auto.RANGES, context=(2000, 1000000))


class Switch(tk.Button):
    """An On/Off button for a yes-or-no setting."""
    def __init__(self, parent, var, state):
        super().__init__(parent, width=5, font=font(14, True), padx=px(8), pady=px(5), cursor='hand2', state=state, command=lambda: var.set(not var.get()))
        self.var = var
        self.trace = var.trace_add('write', self.draw)
        self.draw()

    def draw(self, *_):
        on = self.var.get()
        self.configure(text='On' if on else 'Off', bg=EMPHASIS if on else '#3b3b3b', fg=BG if on else TEXT, activebackground=EMPHASIS if on else LINE,
                       activeforeground=BG if on else TEXT, disabledforeground='#8a8a8a')

    def destroy(self):
        self.var.trace_remove('write', self.trace)
        super().destroy()


class SettingsPage(tk.Frame):
    def __init__(self, panel, s):
        super().__init__(panel, bg=BG)
        self.panel, self.app, self.store = panel, panel.app, panel.store
        self.fields, self.widgets, self.sides, self.models = {}, {}, {}, None
        self.tab, self.rules, self.busy, self.filling = 'Limits', None, None, False
        self.read(s)
        top = tk.Frame(self, bg=BG)
        top.pack(fill='x', pady=(0, px(8)))
        self.bar = tk.Frame(top, bg=BG)
        self.bar.pack(side='left')
        foot = tk.Frame(self, bg=BG)
        foot.pack(side='bottom', fill='x', pady=(px(8), 0))
        self.save_button = button(foot, 'Save settings', self.save, True)
        self.save_button.pack(side='right')
        self.undo_button = button(foot, 'Undo changes', self.reload)
        self.undo_button.pack(side='right', padx=px(8))
        self.state = tk.Label(foot, bg=BG, fg=GREY, font=font(14), anchor='w', justify='left')
        self.state.pack(side='left', fill='x', expand=True)
        self.state.bind('<Configure>', lambda e: self.state.configure(wraplength=max(60, e.width-8)))
        self.body = tk.Frame(self, bg=BG)
        self.body.pack(fill='both', expand=True)
        for key, value in {**self.cfg, **self.limits}.items():
            if key in guide.NAMES:
                self.fields[key] = tk.BooleanVar(self, value) if type(value) is bool else tk.StringVar(self, self.text(value))
        self.build('Advanced')                     # holds the check rules, which saving always reads
        self.open('Limits')
        for var in self.fields.values():
            var.trace_add('write', lambda *_: self.changed())
        self.show(s)
        self.changed()

    # ---- what is saved now
    @staticmethod
    def text(value):
        return f'{value:g}' if type(value) is float else str(value)

    def read(self, s):
        self.s = s
        self.cfg, self.limits, self.providers = settings_queue.effective(s)
        self.original = settings_queue.version(s)
        self.level = self.level_saved = stages.level(s)

    def saved(self, key):
        return self.cfg[key] if key in self.cfg else self.limits[key]

    def edits(self):
        """Names of the settings that differ from what is saved."""
        out = [k for k, var in self.fields.items() if (var.get() if type(self.saved(k)) is bool else var.get().strip()) !=
               (self.saved(k) if type(self.saved(k)) is bool else self.text(self.saved(k)))]
        if self.rules.get('1.0', 'end').strip() != json.dumps(self.cfg['checks'], indent=2):
            out.append('checks')
        if self.level != self.level_saved:
            out.append('involved')
        return out+(self.models.edits() if self.models else [])

    def unsaved(self):
        return not self.panel.readonly and bool(self.edits())

    def show(self, s):
        """Follow changes made elsewhere, unless something here is half edited."""
        now = (settings_queue.busy(s), bool(s['tasks']), settings_queue.names(s), s.get('settings_problem'))
        if settings_queue.version(s) != self.original:
            if self.edits():
                self.say('These settings were changed somewhere else. Use Undo changes to see them.')
                return
            self.read(s)
            self.fill()
        if now != self.busy:
            if now[1:2] != (self.busy or now)[1:2] or self.busy is None:
                self.lock_rules(bool(s['tasks']) or self.panel.readonly)
            self.busy, self.s = now, s
            self.changed()

    def fill(self, values=None):
        self.filling = True
        for key, var in self.fields.items():
            value = (values or {}).get(key, self.saved(key))
            var.set(value if type(value) is bool else self.text(value))
        self.put_rules((values or self.cfg)['checks'])
        if self.models and not values:
            self.models.fill(self.s)
        self.filling = False
        self.changed()

    def put_rules(self, checks):
        self.rules.configure(state='normal')
        self.rules.delete('1.0', 'end')
        self.rules.insert('1.0', json.dumps(checks, indent=2))
        self.lock_rules(bool(self.s['tasks']) or self.panel.readonly)

    def lock_rules(self, on):
        self.rules.configure(state='disabled' if on else 'normal')

    def say(self, text, bad=True):
        self.said = text
        self.state.configure(text=text, fg=ACCENT if bad else EMPHASIS)

    def changed(self):
        """Keep the Save bar and the settings that depend on another one up to date."""
        if self.filling:
            return
        for key, needed in NEEDS.items():
            if key in self.widgets:
                self.widgets[key].configure(state='normal' if self.fields[needed].get() and not self.panel.readonly else 'disabled')
        self.mark_level()
        n = len(self.edits())
        for w in (self.save_button, self.undo_button):
            w.configure(state='normal' if n and not self.panel.readonly else 'disabled')
        self.save_button.configure(bg=EMPHASIS if n else '#3b3b3b', disabledforeground=GREY)
        self.said = ''
        if self.panel.readonly:
            self.state.configure(text='The project folder is missing, so settings can only be read.', fg=ACCENT)
        elif n:
            self.state.configure(text='1 change is not saved yet.' if n == 1 else f'{n} changes are not saved yet.', fg=ACCENT)
        else:
            issues, later, problem = profiles.preflight(self.s), settings_queue.names(self.s), self.s.get('settings_problem')
            self.state.configure(text=problem or (self.later(later) if later else 'Before work can start: '+', '.join(issues) if issues else 'Everything is saved.'),
                                 fg=ACCENT if problem or issues and not later else EMPHASIS if later else GREY)

    @staticmethod
    def later(names):
        shown = ', '.join(names[:3])+(f' and {len(names)-3} more' if len(names) > 3 else '')
        return 'Saved. Starts when the current run ends: '+shown+'.'

    # ---- the page
    def open(self, tab):
        self.tab = tab
        tabs(self.bar, tuple(GROUPS), tab, self.open)
        for side in self.sides.values():
            side.pack_forget()
        self.build(tab)
        self.sides[tab].pack(fill='both', expand=True)
        self.changed()

    def pick(self, key):
        """Bring up one setting from another page."""
        if key == 'involved':
            self.open('Approvals')
            return
        tab = next((t for t, groups in GROUPS.items() for _, keys in groups if key in keys), None)
        if tab:
            self.open(tab)
            self.widgets[key].focus_set()

    def build(self, tab):
        if tab in self.sides:
            return
        side = self.sides[tab] = tk.Frame(self.body, bg=BG)
        canvas = tk.Canvas(side, bg=BG, highlightthickness=0)
        bar = ttk.Scrollbar(side, command=lambda *a: (canvas.yview(*a), canvas.update_idletasks()))
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)
        scroll_page(canvas)
        page = tk.Frame(canvas, bg=BG)
        inside = canvas.create_window(0, 0, anchor='nw', window=page)
        canvas.bind('<Configure>', lambda e: canvas.itemconfigure(inside, width=e.width))
        page.bind('<Configure>', lambda _: canvas.configure(scrollregion=canvas.bbox('all')))
        self.words(page, INTRO[tab], GREY, 14).pack(fill='x', pady=(0, px(4)))
        if tab == 'Approvals':
            self.levels(page)
        for heading, keys in GROUPS[tab]:
            self.heading(page, heading)
            for key in keys:
                self.row(page, key)
        if tab == 'Models':
            from .provider_ui import Models
            self.models = Models(page, self)
            self.models.pack(fill='x')
        elif tab == 'Advanced':
            self.own_checks(page)
        elif tab == 'Templates':
            self.templates(page)

    def levels(self, page):
        """The three levels. Picking one fills in the switches below; Save makes it count."""
        self.heading(page, 'How involved you want to be')
        box = tk.Frame(page, bg=PANEL, padx=px(14), pady=px(11))
        box.pack(fill='x', padx=(0, px(6)))
        line = tk.Frame(box, bg=PANEL)
        line.pack(fill='x')
        self.level_buttons = {}
        for name, (title, _, _) in stages.LEVELS.items():
            b = self.level_buttons[name] = button(line, title, lambda n=name: self.set_level(n))
            b.configure(state='disabled' if self.panel.readonly else 'normal')
            b.pack(side='left', padx=(0, px(6)))
        self.level_words = self.words(box, '')
        self.level_words.pack(fill='x', pady=(px(8), 0))

    def set_level(self, name):
        self.filling = True
        for key, value in stages.LEVELS[name][2].items():
            self.fields[key].set(value)
        self.filling, self.level = False, name
        self.changed()

    def mark_level(self):
        if 'Approvals' not in self.sides or not hasattr(self, 'level_words'):
            return
        for name, b in self.level_buttons.items():
            on = name == self.level
            b.configure(bg=EMPHASIS if on else '#3b3b3b', fg=BG if on else TEXT)
        own = self.level and [k for k, v in stages.LEVELS[self.level][2].items() if self.fields[k].get() != v]
        self.level_words.configure(text='Pick one to fill in the switches below. You can still change each of them.' if not self.level else
                                   stages.LEVELS[self.level][1]+(f" You changed {len(own)} switch{'es' if len(own) > 1 else ''} yourself." if own else ''))

    def words(self, parent, text, fg=GREY, size=13, bold=False):
        w = tk.Label(parent, text=text, bg=parent.cget('bg'), fg=fg, font=font(size, bold), anchor='w', justify='left')
        w.bind('<Configure>', lambda e: w.configure(wraplength=max(60, e.width-4)))
        return w

    def heading(self, page, text):
        self.words(page, text, TEXT, 16, True).pack(fill='x', pady=(px(14), px(7)))

    def row(self, page, key):
        """One setting: its name and meaning on the left, the control on the right."""
        what, more = guide.SETTINGS[key]
        box = tk.Frame(page, bg=PANEL, padx=px(14), pady=px(9))
        box.pack(fill='x', pady=(0, px(5)), padx=(0, px(6)))
        box.help_setting = key
        right = tk.Frame(box, bg=PANEL)
        right.pack(side='right', padx=(px(16), 0))
        value, off = self.saved(key), 'disabled' if self.panel.readonly else 'normal'
        if key == 'routing':
            w = ttk.Combobox(right, textvariable=self.fields[key], values=profiles.ROUTING, width=16, font=font(14), state='disabled' if self.panel.readonly else 'readonly')
        elif type(value) is bool:
            w = Switch(right, self.fields[key], off)
        else:
            w = tk.Entry(right, textvariable=self.fields[key], width=22 if key in ('patterns', 'roles') else 9, bg=BG, fg=TEXT, insertbackground=TEXT,
                         disabledbackground=BG, disabledforeground=GREY, relief='flat', font=font(15), highlightthickness=1, highlightbackground=LINE,
                         highlightcolor=GREY, state=off, justify='left' if key in ('patterns', 'roles') else 'center')
        w.pack(side='left', ipady=px(3) if isinstance(w, tk.Entry) and not isinstance(w, ttk.Entry) else 0)
        if key in UNITS:
            tk.Label(right, text=UNITS[key], bg=PANEL, fg=GREY, font=font(13), width=9, anchor='w').pack(side='left', padx=(px(7), 0))
        self.widgets[key] = w
        left = tk.Frame(box, bg=PANEL)
        left.pack(side='left', fill='x', expand=True)
        self.words(left, guide.NAMES[key], TEXT, 14, True).pack(fill='x')
        limits = f' From {self.text(RANGES[key][0])} to {self.text(RANGES[key][1])}.' if key in RANGES and RANGES[key][0] is not None else ''
        self.words(left, ' '.join(x for x in (what, more) if x)+limits).pack(fill='x')

    def own_checks(self, page):
        from .panels import area
        self.heading(page, 'Your own file checks')
        self.words(page, 'Rules a file must follow, written as JSON. They can only change before the lead makes a plan.\n'
                         'Example: [{"path": "level.json", "accept": {"json_fields": {"level": 1}}}]').pack(fill='x', pady=(0, px(6)))
        self.rules = area(page, 5)
        self.rules.pack(fill='x', padx=(0, px(6)))
        self.put_rules(self.cfg['checks'])
        self.rules.bind('<KeyRelease>', lambda _: self.changed())
        if self.cfg['name'] != 'General':
            self.words(page, 'This project also keeps its earlier preset: '+self.cfg['name']+'.').pack(fill='x', pady=(px(6), 0))

    def templates(self, page):
        off = 'disabled' if self.panel.readonly else 'normal'
        for heading, text, caption, act, saved in (
                ('Use a saved setup', 'Fills in all settings from a template. You can look them over before you save. This works until the lead makes a plan. '
                                      'What the lead and managers may do for you stays as it is.', 'Load template', self.load, True),
                ('Keep this setup', 'Type a name with letters, digits, _ or -. This project does not change.', 'Save as template', self.keep, False)):
            self.heading(page, heading)
            box = tk.Frame(page, bg=PANEL, padx=px(14), pady=px(12))
            box.pack(fill='x', padx=(0, px(6)))
            self.words(box, text).pack(fill='x', pady=(0, px(8)))
            line = tk.Frame(box, bg=PANEL)
            line.pack(fill='x')
            if saved:
                self.template = ttk.Combobox(line, values=profiles.templates(self.app.home), state='disabled' if self.panel.readonly else 'readonly',
                                             width=26, font=font(14))
                w = self.template
            else:
                w = self.name = ttk.Entry(line, width=28, font=font(14), state=off)
            w.pack(side='left', padx=(0, px(8)))
            b = button(line, caption, act)
            b.configure(state=off)
            b.pack(side='left')

    # ---- saving
    def values(self):
        """(profile, limits) from the page, or ValueError naming the setting that is wrong."""
        out = {}
        for key, var in self.fields.items():
            kind = type(self.saved(key))
            if kind is bool or kind is str:
                out[key] = var.get()
                continue
            lo, hi = RANGES[key]
            try:
                out[key] = kind(var.get().strip())
                good = lo <= out[key] <= hi
            except ValueError:
                good = False
            if not good:
                self.pick(key)
                raise ValueError(f'{guide.NAMES[key]} must be {"a number" if kind is float else "a whole number"} from {self.text(lo)} to {self.text(hi)}.')
        try:
            checks = json.loads(self.rules.get('1.0', 'end'))
        except ValueError:
            self.open('Advanced')
            raise ValueError('Your own file checks are not valid JSON.') from None
        cfg = dict({k: out.get(k, v) for k, v in self.cfg.items()}, checks=checks)
        return profiles.validate(cfg, self.s['binding']['repo']), auto.check_limits({k: out.get(k, v) for k, v in self.limits.items()})

    def save(self):
        try:
            cfg, limits = self.values()
            providers = self.models.values() if self.models else self.providers
            level = self.level if self.level != self.level_saved else None
            if level or [cfg, limits, providers] != [self.cfg, self.limits, self.providers]:
                if cfg['lead_tools'] and not capabilities.load_catalog(self.app.home)['items']:
                    capabilities.scan(self.app.home)
                settings_queue.save(self.store, cfg, limits, providers, self.original, involved=level)
                self.read(self.store.read())
        except Exception as exc:
            self.say('Not saved. '+str(exc)[:220])
            return False
        self.fill()
        self.app.fetch()
        self.say('Saved for '+self.app.project+'.'+(' It counts from the next request on.' if settings_queue.busy(self.s) else ''), False)
        return True

    def reload(self):
        """Put back what is saved."""
        self.read(self.store.read())
        self.fill()

    def load(self):
        try:
            if self.store.read()['tasks']:
                raise ValueError('A template can only be used before the lead makes a plan.')
            if not self.template.get():
                raise ValueError('Choose a template first.')
            cfg, limits = profiles.template(self.app.home, self.template.get())
            profiles.validate(cfg, self.s['binding']['repo'])
        except Exception as exc:
            self.say(str(exc)[:220])
            return
        kept = {k: self.saved(k) for k in ('lead_design', 'lead_tools', 'lead_limits', 'lead_reviews', 'redo_reviews', 'manager_reviews', 'lead_plan', 'lead_looks', 'pictures')}
        self.fill({**cfg, **limits, **kept})
        self.say('Filled in from '+self.template.get()+'. Look it over, then save.')

    def keep(self):
        try:
            profiles.template(self.app.home, self.name.get().strip(), self.values())
        except Exception as exc:
            self.say(str(exc)[:220])
            return
        self.template.configure(values=profiles.templates(self.app.home))
        self.say('Template '+self.name.get().strip()+' is saved.', False)
        self.name.delete(0, 'end')
