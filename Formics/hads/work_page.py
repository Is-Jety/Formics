"""The Work pages: every file being made, the checks, the costs and the messages sent to workers.

Reading changes nothing. Starting a file, asking for a new version and recording a check go through
the same confirmed steps as before (Monitor.resume_run, amend.request_revision, run_evidence.record)."""
import time
import tkinter as tk
from pathlib import PurePosixPath
from tkinter import ttk

from . import accounting, amend, attention, pace, reservations, reviews, run_evidence
from .adopt import untouched
from .dpi import font, px
from .map_ui import group_of, kind_of
from .review_ui import Rows, offers, tabs
from .sheet import Sheet
from .theme import ACCENT, BG, EMPHASIS, GREY, PANEL, SUBTLE, TEXT
from .workspace import digest

SHOWN = 80
ORDER = ('Needs you', 'Stuck', 'Being made', 'Can start', 'Waiting for other files', 'Done', 'Dropped')
WORDS = {'Done': 'Finished. It passed its checks and is in the project.', 'Can start': 'It can start as soon as work continues.',
         'Waiting for other files': 'It starts when the files it needs are finished.', 'Being made': 'A worker is making it now.',
         'Dropped': 'It is no longer part of the plan.'}


def name_of(path):
    return PurePosixPath(path or '').name or 'Unnamed'


def clock(at):
    return time.strftime('%d %b %H:%M', time.localtime(at)) if at else ''


def needs(s):
    """{task: (kind, id, link)} for blocked files whose next step is the operator's."""
    out = {}
    for g in attention.groups(s):
        if g['kind'] in ('review', 'capability', 'media-request', 'question', 'tool') and g['link']:
            for w in g['affected']:
                if (s['tasks'].get(w.get('id')) or {}).get('status') == 'blocked':
                    out.setdefault(w['id'], (g['kind'], g['link'].get('id'), g['link']))
    return out


def place(s, t, asks, lead):
    """(heading, short state) for one file."""
    status = t['status']
    if status == 'cancelled' or t.get('retired'):
        return 'Dropped', ''
    if t['id'] in asks:
        return 'Needs you', {'review': 'Your review', 'question': 'Question'}.get(asks[t['id']][0], 'Tool')
    if status == 'blocked':
        return 'Stuck', 'Lead reviews' if t['id'] in lead else 'Stuck'
    return {'failed': ('Stuck', 'Failed'), 'running': ('Being made', ''), 'validating': ('Being made', 'Checking'), 'ready': ('Can start', ''),
            'verified': ('Done', 'Worth a look' if t.get('fixes', 0) >= 2 else '')}.get(status, ('Waiting for other files', ''))


def listing(s, by='progress'):
    """[(heading, [row])] in plan order, by progress or by team."""
    tasks = s['tasks']
    order = {k: i for i, k in enumerate((s.get('build') or {}).get('order') or [])}
    busy = {r['task']: pace.words(r['seconds']) for r in pace.running(s) if r['task']}
    asks, lead = needs(s), {r['task'] for r in reviews.pending(s).values() if r.get('delegated')}
    out = {}
    for k, t in sorted(tasks.items(), key=lambda kv: (order.get(kv[0], len(order)), kv[0])):
        head, state = place(s, t, asks, lead)
        state = busy.get(k, state) if head == 'Being made' and not state else state
        waits = [name_of(tasks[d]['path']) for d in t.get('deps') or [] if d in tasks and tasks[d]['status'] != 'verified']
        detail = ('Needs '+', '.join(waits) if head.startswith('Waiting') and waits else t.get('reason') if head in ('Stuck', 'Needs you') and t.get('reason')
                  else 'Was there before' if untouched(t) else t.get('chosen') or 'No model chosen yet')
        if by == 'team':
            state = state or {'Being made': 'Being made', 'Done': 'Done', 'Dropped': 'Dropped', 'Can start': 'Can start'}.get(head, 'Waiting')
        out.setdefault(group_of(tasks, t) if by == 'team' else head, []).append(
            dict(id=k, path=t['path'], title=name_of(t['path']), detail=' '.join(str(detail).split())[:160], state=state, where=head, ask=asks.get(k),
                 urgent=head == 'Needs you' or t['status'] == 'failed', kind=kind_of(t['path']), badge='team' if t.get('children') else None))
    return [(h, out[h]) for h in (ORDER if by == 'progress' else sorted(out)) if h in out]


def money(u):
    if u.get('engine') in ('codex', 'claude'):
        return 'Subscription'
    known = reservations.reported_usd(u) if u.get('engine') == 'opencode-go' or u['state'] == 'settled' else None
    return f'${known:.4f}' if known is not None else 'Never known' if u.get('released') else 'Not known yet' if u['state'] == 'reserved' else 'Not known'


def model_of(u):
    return str(u.get('model') or u.get('engine') or 'Not recorded')


def story(s, k, u):
    """(what happened, detail) for one request, in the words the worker view already uses."""
    from ._integration import worker_rows
    rows = worker_rows(dict(s, usage={k: u}), time.time())
    if rows:
        detail = rows[0][3]
        return rows[0][1].removeprefix('Go · '), '' if detail == 'Awaiting client output' and u.get('ended') else detail
    return str(u.get('phase') or u['state']).capitalize(), str(u.get('failure') or u.get('review') or '')


class File(Sheet):
    """One file: how far it is, why, who made it and what can be done now."""
    def show(self, s, row):
        t = row and s['tasks'][row['id']]
        calls = [(k, u) for k, u in s['usage'].items() if row and u.get('task') == row['id']]
        if not self.begin(row and digest([t, row['where'], row['state'], calls, bool(s['owner'])]), row and row['id']):
            return
        self.s, self.row, self.calls = s, row, sorted(calls, key=lambda c: (c[1].get('attempt') or 0, c[1].get('started') or 0), reverse=True)
        if row is None:
            self.line('No files planned yet. When the lead has a plan, every file shows up here.', GREY, 14)
            return
        self.t = t
        actions, title = self.actions()
        if self.panel.readonly:
            self.tell('The project folder is missing, so nothing can be started here.')
            actions, title = [], None
        self.controls(actions, title)
        self.scrolled()
        self.line(row['title'], EMPHASIS, 19, True)
        self.line(' '.join(str(t.get('goal') or '').split())[:360])
        self.line(self.words(), TEXT, 14, gap=8)
        views = {'Summary': self.summary, 'File': self.content, 'Tries': self.tries, 'Record': self.record}
        if not self.calls:
            views.pop('Tries')
        self.sections(views)

    def words(self):
        t, head = self.t, self.row['where']
        if head == 'Needs you':
            return 'It waits for your decision.'
        if t['status'] == 'failed':
            return 'It used all its tries without passing.' if t.get('attempt') else 'It could not be finished.'
        if t['status'] == 'blocked':
            return 'The lead is reviewing it.' if self.row['state'] == 'Lead reviews' else 'It cannot continue yet. The lead can sort this out.'
        if t['status'] == 'validating':
            return 'The worker is done. Formics is checking the result.'
        return WORDS[head]

    def startable(self):
        s, t = self.s, self.t
        return not s.get('rust_gate') and not s['owner'] and t['status'] in ('ready', 'failed') and t.get('engine') == 'opencode-go'

    def redoable(self):
        s, t = self.s, self.t
        return not s.get('rust_gate') and not s.get('player') and t['status'] == 'verified' and t.get('stage') and t.get('engine') == 'opencode-go'

    def actions(self):
        """(buttons, title of the note box)"""
        out, title = [], None
        if self.row['ask']:
            kind = self.row['ask'][0]
            out.append(({'review': 'Review this', 'question': 'Open questions', 'media-request': 'Open media requests'}.get(kind, 'Open in Tools'),
                        self.decide, True))
        if self.startable():
            out.append(('Try this file now', lambda: self.app.resume_run(self.app.data['state'], self.row['id']), True))
        if self.redoable():
            title = 'What should change, and what should stay the same?'
            out.append(('Ask for a new version', self.again, False))
        if self.t['status'] in ('failed', 'blocked') and not self.row['ask']:
            out.append(('What can be recovered', self.recover, False))
        out.append(('History', self.history, False))
        return out, title

    # ---- tabs
    def summary(self):
        s, t, tasks = self.s, self.t, self.s['tasks']
        spent = [u for _, u in self.calls if u['state'] == 'settled' and u.get('engine') not in ('codex', 'claude')]
        boss = tasks.get(t.get('parent'))
        def names(keys):
            return ', '.join(name_of(tasks[k]['path']) for k in keys[:8])+(f' and {len(keys)-8} more' if len(keys) > 8 else '')
        needs_, used = [d for d in t.get('deps') or [] if d in tasks], [k for k, u in tasks.items() if self.row['id'] in (u.get('deps') or [])]
        refs = [r for r in t.get('refs') or {}]
        rows = [('Reason', t.get('reason')), ('Made by', 'It was there before' if untouched(t) else t.get('chosen') or t.get('engine')), ('Why this model', t.get('why')),
                ('Team', group_of(tasks, t) if boss or t.get('children') else None),
                ('Manager', name_of(boss['path']), lambda: self.page.pick(boss['id'])) if boss else ('', ''),
                ('Tries', str(t['attempt']) if t.get('attempt') else None),
                ('Cost so far', f"${sum(u.get('cost') or 0 for u in spent):.4f}" if spent else None),
                ('Checks', ', '.join(t.get('checks') or t.get('tests') or [])),
                ('Needs', names(needs_), *([lambda: self.page.pick(needs_[0])] if len(needs_) == 1 else [])),
                ('Needed by', names(used), *([lambda: self.page.pick(used[0])] if len(used) == 1 else [])),
                ('Follows', ', '.join(refs), *([lambda: self.app.goto('Design', refs[0])] if len(refs) == 1 else [])),
                ('Where', t['path'])]
        self.facts(rows)

    def content(self):
        t = self.t
        ref = t.get('stage') or t.get('evidence') or t.get('prior_stage')
        try:
            text = self.panel.store.get(ref).decode('utf8', 'replace') if ref else 'Nothing has been written yet.'
        except (OSError, ValueError, KeyError):
            text = 'This version is no longer stored, so it cannot be shown.'
        if ref and t['status'] != 'verified':
            tk.Label(self.stage, text='The newest try. It is not in your project.', bg=PANEL, fg=ACCENT, font=font(13), anchor='w').pack(fill='x', pady=(0, px(6)))
        self.body(text, 'doc' if ref and self.row['kind'] == 'Documents' else '')

    def tries(self):
        for k, u in self.calls:
            what, detail = story(self.s, k, u)
            box = tk.Frame(self.stage, bg=BG, padx=px(12), pady=px(9))
            box.pack(fill='x', pady=(0, px(6)))
            link = tk.Button(box, text='Read the message', bg='#3b3b3b', fg=TEXT, font=font(13), padx=px(9), pady=px(3), cursor='hand2',
                             command=lambda k=k: self.app.goto('Console', k))
            link.pack(side='right', padx=(px(10), 0))
            facts = '  ·  '.join(x for x in (clock(u.get('started')), model_of(u), money(u)) if x)
            for text, fg, f in ((f"Try {u.get('attempt') or 1}: {what}", TEXT, font(14, True)), (facts, GREY, font(13)), (detail[:300], SUBTLE, font(13))):
                if text:
                    w = tk.Label(box, text=text, bg=BG, fg=fg, font=f, anchor='w', justify='left')
                    w.pack(fill='x')
                    w.bind('<Configure>', lambda e, w=w: self.wrap(w, e.width))

    def record(self):
        t = self.t
        self.body('\n'.join(f'{k.replace("_", " ")}: {v}' for k, v in [('task', self.row['id']), *(
            (k, t.get(k)) for k in ('role', 'status', 'depth', 'parent', 'children', 'deps', 'refs', 'engine', 'chosen', 'failed_models', 'attempt',
                                    'budget', 'output', 'accept', 'tests', 'checks', 'integration_test', 'revision', 'stage', 'evidence', 'slot'))]
            if v not in (None, '', [], {})))

    # ---- actions
    def decide(self):
        """Go where the decision that holds this file is made."""
        kind, ident, link = self.row['ask']
        if link['kind'] == 'window':
            import importlib
            return getattr(importlib.import_module('hads.'+link['module']), link['cls'])(self.panel)
        app = self.app
        app.goto(link['page'])
        if app.page == link['page'] and app.panel:
            app.panel.pick_review(ident) if kind == 'review' else app.panel.pick_waiting(kind, ident)

    def again(self):
        note = self.note.get('1.0', 'end').strip()
        if not note:
            self.tell('Write what should change first.')
            self.note.focus_set()
            return
        try:
            queued = amend.request_revision(self.panel.store, self.panel.store.read(), self.row['id'], note)
        except Exception as exc:
            self.tell('Not sent. '+str(exc)[:220])
            return
        self.note.delete('1.0', 'end')
        self.app.fetch()
        self.app.goto('Design', queued)          # it waits there for approval; no worker starts

    def recover(self):
        from .tool_ui import open_recovery
        open_recovery(self.panel, root=self.row['id'])

    def history(self):
        from .history_ui import open_history
        open_history(self.app.root, self.app.home, self.app.project, self.row['path'])


class Files(tk.Frame):
    """The list of files with a Find box, by progress or by team."""
    VIEWS = ('By progress', 'By team', 'More')

    def __init__(self, panel):
        super().__init__(panel, bg=BG)
        self.panel, self.app = panel, panel.app
        self.s, self.selected, self.items, self.view = None, None, {}, 'By progress'
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x', pady=(0, px(10)))
        self.bar = tk.Frame(bar, bg=BG)
        self.bar.pack(side='left')
        self.query = tk.StringVar(self)
        self.find = find_box(bar, self.query)
        self.query.trace_add('write', lambda *_: self.s and self.fill())
        self.main, self.more = tk.Frame(self, bg=BG), tk.Frame(self, bg=BG)
        left = tk.Frame(self.main, bg=BG, width=px(330))
        left.pack(side='left', fill='y', padx=(0, px(14)))
        left.pack_propagate(False)
        self.list = Rows(left, panel.store, self.select)
        self.list.pack(fill='both', expand=True)
        self.detail = File(self.main, self)
        self.detail.pack(side='left', fill='both', expand=True)
        from .file_map import open_map
        from .operator_views import open_tasks_tree
        offers(self.more, 'Other ways to look at the same files.', [
            ('Task tree', lambda: open_tasks_tree(self.panel, focus=self.selected)), ('File links', lambda: open_map(self.app, self.selected))])
        self.open(self.view)

    def open(self, view):
        self.view = view
        tabs(self.bar, self.VIEWS, view, self.open)
        for frame in (self.main, self.more, self.find):
            frame.pack_forget()
        if view == 'More':
            self.more.pack(fill='both', expand=True)
            return
        self.find.pack(side='right')
        self.main.pack(fill='both', expand=True)
        if self.s:
            self.fill()

    def show(self, s):
        self.s = s
        self.panel.note.configure(text=getattr(self.panel, 'said', ''))
        if self.view != 'More':
            self.fill()

    def fill(self):
        words = self.query.get().lower().split()
        sections, self.items = [], {}
        for head, rows in listing(self.s, 'team' if self.view == 'By team' else 'progress'):
            rows = [r for r in rows if all(w in (r['path']+' '+r['detail']+' '+r['id']).lower() for w in words)]
            shown = rows[:SHOWN]+[r for r in rows[SHOWN:] if r['id'] == self.selected]
            self.items.update({r['id']: r for r in shown})
            if rows:
                sections.append((f'{head} · {len(rows)}' if len(rows) == len(shown) else f'{head} · {len(shown)} of {len(rows)}, use Find for more', shown, ''))
        if not sections:
            sections = [('', [], 'Nothing found.' if words else 'No files planned yet.')]
        if self.selected not in self.items:
            self.selected = next(iter(self.items), None)
        self.list.fill(sections, self.selected)
        self.detail.show(self.s, self.items.get(self.selected))

    def select(self, ident):
        if ident in self.items:
            self.selected = ident
            self.list.mark(ident)
            self.detail.show(self.s, self.items[ident])

    def pick(self, ident):
        """Bring up one file, also when it is outside the shown part of a long list."""
        self.query.set('')
        if ident in self.s['tasks']:
            self.selected = ident
        self.open('By progress' if self.view == 'More' else self.view)


def find_box(parent, query):
    from .guide import ITEMS
    box = tk.Frame(parent, bg=BG)
    entry = ttk.Entry(box, textvariable=query, width=24, font=font(14))
    entry.pack(side='right')
    tk.Label(box, text='Find', bg=BG, fg=GREY, font=font(13)).pack(side='right', padx=px(8))
    box.help_at = entry.help_at = lambda x, y: ('Find', ITEMS['find'], True)
    return box


# ---------------------------------------------------------------- checks

CHECKS = {
    'static': ('Rules for each file', 'Formics reads every finished file again and checks it against its rules. No AI is used.'),
    'static_checks': ('Code check', 'A tool looked for mistakes in the code without running it.'),
    'offline_tests': ('Automatic tests', "The project's own tests were run on this PC."),
    'artifact': ('Finished build', 'The project was built into a program you can run.'),
    'launch': ('It opens', 'The game was started for a few seconds in Godot to see if it opens. This does not test how it plays.'),
    'scenario': ('Scripted playthrough', 'A script walked through a portal in the game and back.'),
    'manual_play': ('You tried it', 'Only you can tell if it works well. Try it, then say here how it went.'),
    'creative_acceptance': ('You like it', 'Only you can tell if the look, sound and feel are right.')}
RESULTS = {'current': 'Passed', 'missing': 'Not done', 'stale': 'Old', 'expired': 'Old', 'failed': 'Failed', 'skipped': 'Skipped', 'unconfirmed': 'Unclear'}
MEANING = {'current': 'It passed for the files as they are now.', 'missing': 'This has not been done yet.',
           'stale': 'Files changed after this check, so it no longer counts.', 'expired': 'This was too long ago to count.',
           'failed': 'It did not pass.', 'skipped': 'It was skipped, so it does not count.', 'unconfirmed': 'It stopped before the result was known.'}


class Check(Sheet):
    def show(self, s, row, offer):
        if not self.begin(row and digest([row, offer.get('blockers')]), row and row['id']):
            return
        self.s, self.row = s, row
        if row['id'].startswith('file:'):
            self.controls([('Open this file', lambda: self.app.goto('Tasks', row['task']), True)])
            self.scrolled()
            self.line(row['title'], EMPHASIS, 19, True)
            self.line('This file did not pass its rules. Ask the lead to fix it.', TEXT, 14, gap=8)
            self.sections({'Summary': lambda: self.facts([('Problem', row['detail']), ('Where', row['path'])])})
            return
        r, kind = row['rec'], row['id']
        actions, title, blocked = [], None, []
        if kind == 'static':
            actions = [('Check the files', self.verify, r['state'] != 'current')]
        elif kind == 'manual_play':
            actions, title = [('It works well', lambda: self.record(True), True), ('It has problems', lambda: self.record(False), False)], 'What did you try, and what did you see?'
        elif kind == 'creative_acceptance':
            actions, title = [('I am happy with it', lambda: self.record(True), True), ('Not yet', lambda: self.record(False), False)], 'What do you like, or what should change?'
        elif kind in ('launch', 'scenario'):
            if offer[kind]['offer']:
                actions = [('Open it in Godot' if kind == 'launch' else 'Run the playthrough', lambda: self.godot(kind == 'scenario'), offer[kind]['needed'])]
            else:
                blocked = [b['text'] for b in offer[kind]['blockers']]
        if self.panel.readonly:
            self.tell('The project folder is missing, so nothing can be checked here.')
            actions, title = [], None
        self.controls(actions, title)
        self.scrolled()
        name, about = CHECKS[kind]
        self.line(name, EMPHASIS, 19, True)
        self.line(about)
        self.line(MEANING[r['state']], TEXT, 14, gap=8)
        report = s.get('profile_report') or {}
        views = {'Summary': lambda: self.facts([
            ('Result', r['result']), ('When', clock(r['at'])), ('Done with', ' '.join(x for x in (r['tool'], r['version']) if x)),
            ('Real', 'No, this was a practice run' if r['simulated'] else None), ('Missing', '\n'.join(blocked[:4]))] or [('', '')])}
        if kind == 'static' and report.get('rows'):
            views['Each file'] = lambda: self.body('\n'.join(
                f"{'Passed' if x['passed'] else 'Failed'}  {x['path']}\n        {x.get('reason') or ', '.join(x['checks'])}" for x in report['rows']))
        self.sections(views)

    def work(self, act, said):
        try:
            act()
        except Exception as exc:
            self.tell('Not done. '+str(exc)[:220])
            return
        self.panel.said = said() if callable(said) else said
        self.app.fetch()

    def verify(self):
        from . import profiles
        done = []
        self.work(lambda: done.append(profiles.verify(self.panel.store)),
                  lambda: 'Every file passed its rules.' if done[0]['passed'] else 'Some files did not pass. They are listed on the left.')

    def record(self, good):
        note = self.note.get('1.0', 'end').strip()
        if not note:
            self.tell('Write a short note about what you checked first.')
            self.note.focus_set()
            return
        def act():
            run_evidence.record(self.panel.store, self.row['id'], 'passed' if good else 'failed', note)
            self.note.delete('1.0', 'end')
        self.work(act, 'Saved for the files as they are now.')

    def godot(self, scenario):
        from . import godot_smoke
        godot_smoke.launch(self.app, scenario)        # asks first


class Checks(tk.Frame):
    def __init__(self, panel):
        super().__init__(panel, bg=BG)
        self.panel, self.app, self.selected, self.items, self.cache = panel, panel.app, None, {}, None
        left = tk.Frame(self, bg=BG, width=px(330))
        left.pack(side='left', fill='y', padx=(0, px(14)))
        left.pack_propagate(False)
        self.list = Rows(left, panel.store, self.select)
        self.list.pack(fill='both', expand=True)
        self.detail = Check(self, self)
        self.detail.pack(side='left', fill='both', expand=True)

    def show(self, s):
        self.panel.note.configure(text=getattr(self.panel, 'said', ''))
        key = (s['cursor'], int(time.time()//60))              # reading the evidence checks files; once a minute is enough
        if self.cache and self.cache[0] == key:
            return
        self.cache = (key, run_evidence.summary(s))
        self.s, evidence = s, self.cache[1]
        godot = evidence['project']['godot_permitted']
        rows = {r['kind']: r for r in evidence['rows'] if r['recorded'] or r['kind'] not in ('launch', 'scenario', 'artifact')
                or (godot and r['kind'] != 'artifact')}
        def row(kind):
            r = rows[kind]
            return dict(id=kind, title=CHECKS[kind][0], detail=(r['result'] or MEANING[r['state']])[:120], state=RESULTS[r['state']],
                        urgent=r['state'] == 'failed', badge='you' if kind in run_evidence.MANUAL else 'auto', rec=r)
        bad = [dict(id='file:'+r['task'], task=r['task'], path=r['path'], title=name_of(r['path']), detail=r.get('reason') or '', state='Failed', urgent=True,
                    kind=kind_of(r['path'])) for r in (s.get('profile_report') or {}).get('rows', []) if not r['passed'] and r['task'] in s['tasks']]
        sections = [('Files that did not pass', bad, ''), ('Done by the PC', [row(k) for k in CHECKS if k in rows and k not in run_evidence.MANUAL], ''),
                    ('Only you can do', [row(k) for k in run_evidence.MANUAL if k in rows], '')]
        self.items = {r['id']: r for _, rs, _ in sections for r in rs}
        if self.selected not in self.items:
            self.selected = next(iter(self.items))
        self.list.fill(sections, self.selected)
        self.detail.show(s, self.items[self.selected], evidence['offer'])

    def select(self, ident):
        if ident in self.items:
            self.selected = ident
            self.panel.said = ''
            self.panel.note.configure(text='')
            self.list.mark(ident)
            self.detail.show(self.s, self.items[ident], self.cache[1]['offer'])


# ---------------------------------------------------------------- costs

class Costs(tk.Frame):
    VIEWS = {'By file': (('File', 300), ('Model', 200), ('Tries', 70), ('Time', 100), ('Tokens', 110), ('Cost', 110), ('State', 130)),
             'By model': (('Model', 260), ('Requests', 100), ('Worked', 100), ('Failed', 90), ('Too slow', 90), ('Tokens', 110), ('Cost', 120)),
             'Every request': (('When', 130), ('File', 240), ('Model', 190), ('Result', 160), ('Took', 100), ('Tokens', 90), ('Cost', 120), ('Why this model', 260))}

    def __init__(self, panel):
        super().__init__(panel, bg=BG)
        self.panel, self.app, self.view, self.s, self.shown = panel, panel.app, 'By file', None, None
        self.top = tk.Frame(self, bg=BG)
        self.top.pack(fill='x', pady=(0, px(12)))
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x', pady=(0, px(8)))
        self.bar = tk.Frame(bar, bg=BG)
        self.bar.pack(side='left')
        from .review_ui import button
        button(bar, 'Change the limit', lambda: self.app.goto('Settings', 'spend_cap')).pack(side='right')
        self.words = tk.Label(self, bg=BG, fg=GREY, font=font(13), anchor='w', justify='left')
        self.words.pack(side='bottom', fill='x', pady=(px(8), 0))
        self.words.bind('<Configure>', lambda e: self.words.configure(wraplength=max(60, e.width-4)))
        box = tk.Frame(self, bg=BG)
        box.pack(fill='both', expand=True)
        self.table = ttk.Treeview(box, show='headings', selectmode='browse')
        scroll = ttk.Scrollbar(box, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.table.pack(side='left', fill='both', expand=True)
        self.table.bind('<Double-1>', self.follow)
        self.table.bind('<Return>', self.follow)

    def rows(self, s):
        """[(task or None, values)] for the chosen view, most expensive or newest first."""
        def tokens(us):
            return f"{sum((u.get('input') or 0)+(u.get('output') or 0) for u in us if u['state'] == 'settled'):,}"

        def cost(us):
            paid = [u for u in us if u.get('engine') not in ('codex', 'claude')]
            if not paid:
                return 'Subscription' if us else '$0'
            return f'${sum(reservations.reported_usd(u) or 0 for u in paid):.4f}'+(' +' if any(reservations.reported_usd(u) is None and not u.get('released') for u in paid) else '')

        def time_of(us):
            known = [pace.took(u) for u in us if pace.took(u)]
            return pace.words(sum(known)) if known else ''

        def weight(us):
            return -sum(reservations.reported_usd(u) or 0 for u in us)
        used = list(s['usage'].values())
        path = lambda k: (s['tasks'].get(k) or {}).get('path') or str(k)
        if self.view == 'Every request':
            return [(u.get('task'), (clock(u.get('started')) or 'Not started', path(u.get('task')), model_of(u), story(s, k, u)[0], time_of([u]), tokens([u]), money(u), u.get('reason') or ''))
                    for k, u in sorted(s['usage'].items(), key=lambda kv: -(kv[1].get('started') or kv[1].get('deadline') or 0))]
        groups = {}
        for u in used:
            groups.setdefault(u.get('task') if self.view == 'By file' else model_of(u), []).append(u)
        if self.view == 'By model':
            return [(None, (m, len(us), sum(bool(u.get('verified')) for u in us), sum(u['state'] == 'error' or bool(u.get('checks_failed')) for u in us),
                            sum(u.get('failure') in ('TimeoutExpired', 'TimeoutError', 'WorkerStalled') for u in us), tokens(us), cost(us)))
                    for m, us in sorted(groups.items(), key=lambda kv: weight(kv[1]))]
        heads = {r['id']: head for head, rows in listing(s) for r in rows}
        return [(k, (path(k), model_of(us[-1]), len(us), time_of(us), tokens(us), cost(us), heads.get(k, ''))) for k, us in sorted(groups.items(), key=lambda kv: weight(kv[1]))]

    def show(self, s):
        self.s = s
        key = (s['cursor'], self.view)
        if key == self.shown:
            return
        self.shown = key
        from .accounting import breakdown
        from .auto import limits
        amount, cap = breakdown(s), limits(s)['spend_cap']
        for child in (*self.top.winfo_children(), *self.bar.winfo_children()):
            child.destroy()
        spent, ended = amount['settled']+amount['tool_estimates']+amount['failed'], accounting.unpriced(s)
        plans = sum(u.get('engine') in ('codex', 'claude') for u in s['usage'].values())
        for n, (name, value, note) in enumerate((('Spent', f'${spent:.4f}', f"${amount['failed']:.4f} of it for answers that were cut off or unusable" if amount['failed'] else 'By workers and tools'), ('Set aside', f"${amount['holds']:.4f}", f"{amount['unsettled_calls']} without a final price"),
                                  ('Limit', f'${cap:.2f}', f"${max(0, cap-amount['cap_used']):.2f} left"), ('Subscription requests', str(plans), 'Not counted in dollars'))):
            card = tk.Frame(self.top, bg=PANEL, padx=px(14), pady=px(10))
            card.grid(row=0, column=n, sticky='nsew', padx=(0, 0 if n == 3 else px(8)))
            self.top.columnconfigure(n, weight=1, uniform='card')
            card.help_card = name
            for text, fg, f in ((name, GREY, font(13)), (value, ACCENT if name == 'Spent' and cap and amount['cap_used'] > .8*cap else EMPHASIS, font(20, True)), (note, GREY, font(12))):
                tk.Label(card, text=text, bg=PANEL, fg=fg, font=f, anchor='w').pack(fill='x')
        tabs(self.bar, tuple(self.VIEWS), self.view, self.open)
        if ended and not self.panel.readonly:
            from .review_ui import button
            button(self.bar, 'Stop counting what was set aside', lambda: self.release(ended)).pack(side='left', padx=(px(14), 0))
        heads = self.VIEWS[self.view]
        self.table.configure(columns=[h for h, _ in heads])
        for n, (h, width) in enumerate(heads):
            self.table.heading(h, text=h, anchor='w')
            self.table.column(h, width=px(width), minwidth=px(60), stretch=n == 0 or h == 'Why this model', anchor='w')
        self.table.delete(*self.table.get_children())
        self.lines = {}
        for task, values in self.rows(s):
            self.lines[self.table.insert('', 'end', values=values)] = task
        self.words.configure(text=('Nothing has been requested yet.' if not self.lines else 'Double-click a file to open it. A + means more may be added when the final price is known.')
                             + ' This is what Formics counted. Your provider\'s bill can differ, and your chat with the lead is not included.')

    def open(self, view):
        self.view = view
        self.show(self.s)

    def release(self, ended):
        from tkinter import messagebox
        amount = sum(accounting.usage_usd(self.s['usage'][k]) for k in ended)
        if not messagebox.askyesno('Stop counting it?', f'{len(ended)} request{"s" if len(ended) > 1 else ""} ended without a price. Formics counts ${amount:.4f} for them, to be safe.\n\n'
                                   'If you stop counting it, that money becomes available again under your limit. Your provider may still have charged for it, so look at its bill first.', parent=self):
            return
        try:
            accounting.release(self.panel.store, ended)
            self.panel.said = f'${amount:.4f} no longer counts towards your limit.'
        except (ValueError, OSError) as exc:
            self.panel.said = 'Not changed. '+str(exc)[:160]
        self.panel.note.configure(text=self.panel.said)
        self.app.fetch()

    def follow(self, _=None):
        task = self.lines.get((self.table.selection() or ('',))[0])
        if task in self.s['tasks']:
            self.app.goto('Tasks', task)


# ---------------------------------------------------------------- messages

class Message(Sheet):
    def show(self, s, row):
        u = row and s['usage'][row['id']]
        if not self.begin(row and digest([row['id'], u.get('prompt'), u['state'], row['state']]), row and row['id']):
            return
        if row is None:
            self.line('No messages yet. Each time a worker is asked to do something, the exact message is kept here.', GREY, 14)
            return
        task = u.get('task')
        self.controls([('Open this file', lambda: self.app.goto('Tasks', task), False)] if task in s['tasks'] else [])
        self.scrolled()
        self.line(row['title'], EMPHASIS, 19, True)
        what, detail = story(s, row['id'], u)
        self.line(what+(f'. {detail}' if detail else ''))
        program = u['engine'] if u.get('engine') in ('codex', 'claude') else 'opencode'
        self.sections({'Message': lambda: self.body(self.app.prompt_text(s, u)),
                       'Standing rules': lambda: self.body(u.get('system') or 'None were recorded for this request.'),
                       'Record': lambda: (self.facts([('Model', model_of(u)), ('Started', clock(u.get('started'))), ('Cost', money(u)), ('Why this model', u.get('reason')),
                                                      ('Request', row['id'])]),
                                          self.body(program+' '+' '.join(u.get('argv') or ['(settings not recorded)'])))})


class Messages(tk.Frame):
    def __init__(self, panel):
        super().__init__(panel, bg=BG)
        self.panel, self.app, self.s, self.selected, self.items = panel, panel.app, None, None, {}
        left = tk.Frame(self, bg=BG, width=px(330))
        left.pack(side='left', fill='y', padx=(0, px(14)))
        left.pack_propagate(False)
        self.query = tk.StringVar(self)
        find_box(left, self.query).pack(fill='x', pady=(0, px(8)))
        self.query.trace_add('write', lambda *_: self.s and self.show(self.s))
        self.list = Rows(left, panel.store, self.select)
        self.list.pack(fill='both', expand=True)
        self.detail = Message(self, self)
        self.detail.pack(side='left', fill='both', expand=True)

    def show(self, s):
        self.s = s
        words, rows = self.query.get().lower().split(), []
        for k, u in sorted(s['usage'].items(), key=lambda kv: -(kv[1].get('started') or kv[1].get('deadline') or 0)):
            path = (s['tasks'].get(u.get('task')) or {}).get('path') or str(u.get('task'))
            r = dict(id=k, title=name_of(path), detail=model_of(u)+('  ·  '+clock(u['started']) if u.get('started') else ''), state=f"Try {u.get('attempt') or 1}",
                     badge='text')
            if all(w in (path+' '+r['detail']).lower() for w in words):
                rows.append(r)
        shown = rows[:SHOWN]+[r for r in rows[SHOWN:] if r['id'] == self.selected]
        self.items = {r['id']: r for r in shown}
        if self.selected not in self.items:
            self.selected = next(iter(self.items), None)
        self.list.fill([('Newest first' if len(shown) == len(rows) else f'Newest {len(shown)} of {len(rows)}', shown, 'Nothing found.' if words else 'No messages yet.')], self.selected)
        self.detail.show(s, self.items.get(self.selected))

    def select(self, ident):
        if ident in self.items:
            self.selected = ident
            self.list.mark(ident)
            self.detail.show(self.s, self.items[ident])

    def pick(self, ident):
        """Bring up one request by its id or the start of it."""
        self.query.set('')
        self.selected = next((k for k in self.s['usage'] if k.startswith(str(ident))), self.selected)
        self.show(self.s)


PAGES = {'Tasks': Files, 'Verification': Checks, 'Resources': Costs, 'Console': Messages}
