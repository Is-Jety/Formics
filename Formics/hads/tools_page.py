"""The Tools page: what this project asked for and may use, with one button for what happens next.

Requests go through tool_center and capabilities. An approval is bound to the terms on screen: if they
changed meanwhile nothing is recorded. Setting up a tool by hand is a separate tab."""
import time
import tkinter as tk
from tkinter import ttk

from . import capabilities, tool_center
from .dpi import font, px
from .review_ui import Rows, tabs
from .sheet import Sheet
from .theme import ACCENT, BG, EMPHASIS, GREY, LINE, PANEL, SUBTLE, TEXT
from .workspace import digest

TABS = ('Tools', 'By hand')
STEPS = ('Asked', 'Found', 'Your OK', 'Ready')
SHOWN = 80
BADGES = dict(software='app', engine='engine', library='code', repo='code', toolchain='build', installer='setup', vcs='app')
BADGES.update({'asset-tool': 'media', 'mcp-server': 'server', 'mcp-stdio': 'server', '3d-tool': 'app'})


def label_of(e):
    return ' '.join(x for x in (str(e.get('name') or 'Unnamed'), str(e.get('version') or '')[:20]) if x)


def purpose_of(s, k):
    """Why an allowed tool is here, from the request that brought it."""
    for r in (s.get('tool_requests') or {}).values():
        if r.get('state') == 'completed' and (r.get('result') or {}).get('entry_id') == k:
            return r.get('why') or ''
    return next((r.get('why') or '' for r in capabilities.view(s)['requests'].values() if r.get('entry') == k), '')


def listing(s, catalog):
    """[(heading, [row], text when empty)]. Row kind: tr (tool request), req (worker request), cap (tool), blk (refused)."""
    enrolled, ok = capabilities.view(s)['enrolled'], capabilities.health(s)
    you, install, lead, mine, found, refused = [], [], [], [], [], []

    def row(ident, kind, rec, detail, state, step, urgent=False):
        return dict(id=ident, kind='Tool', what=kind, title=str(rec.get('name') or 'Unnamed'), detail=' '.join(detail.split())[:160], state=state,
                    step=step, urgent=urgent, badge=BADGES.get(rec.get('kind'), 'tool'), rec=rec)
    requests = [tool_center.get(None, s, k) for k in (s.get('tool_requests') or {})]
    for r in sorted(requests, key=lambda r: -(r['updated'] or 0)):
        if r['state'] in ('needs_choice', 'needs_approval', 'approved'):
            nothing = r['state'] == 'needs_choice' and not r['matches']
            you.append(row('tr:'+r['id'], 'tr', r, r['why'], 'Not found' if nothing else 'Your OK' if r['state'] == 'needs_approval' else
                           'Pick one' if r['state'] == 'needs_choice' else 'Finish', 1 if r['state'] == 'needs_choice' else 2, True))
        elif r['state'] == 'manual':
            install.append(row('tr:'+r['id'], 'tr', r, r['why'], '', 3))
        elif r['state'] in ('proposed', 'unavailable'):
            lead.append(row('tr:'+r['id'], 'tr', r, r['why'], '', 1))
    linked = {r['capability_request'] for r in requests if r['capability_request'] and r['state'] not in tool_center.TERMINAL_STATES}
    for k, r in sorted(capabilities.view(s)['requests'].items(), key=lambda kv: -(kv[1].get('created') or 0)):
        if k in linked:
            continue
        if r['status'] == 'escalated':
            you.append(row('req:'+k, 'req', r, r.get('why') or '', 'Your OK', 2, True))
        elif r['status'] == 'open':
            lead.append(row('req:'+k, 'req', r, r.get('why') or '', '', 1))
    for k, e in sorted(enrolled.items(), key=lambda kv: kv[1]['name'].casefold()):
        state = {'ok': 'Ready', 'changed': 'Changed', 'missing': 'Missing'}[ok[k]]
        mine.append(row('cap:'+k, 'cap', dict(e, id=k, health=ok[k], allowed=True), purpose_of(s, k) or 'Can: '+', '.join(e.get('operations') or ['be read']),
                        state, 4, state != 'Ready'))
    asked = {(r['rec'].get('terms') or {}).get('entry_id') for r in you}          # already shown above
    for k, e in sorted(catalog.items(), key=lambda kv: kv[1]['name'].casefold()):
        if k not in enrolled and k not in asked:
            found.append(row('cap:'+k, 'cap', dict(e, id=k, allowed=False), str(e.get('version') or 'Version unknown'), '', 0))
    for b in tool_center.blockers(s):
        refused.append(row('blk:'+str(b['id']), 'blk', b, str(b.get('reason') or ''), '', 0))
    return [('Waiting for you', you, ''), ('Install these yourself', install, ''), ('With the lead', lead, ''),
            ('This project can use', mine, 'Nothing yet. Tell the lead what you need in plain words and it prepares it here.'),
            ('Found on this PC', found, ''), ('Said no', refused, '')]


class Tool(Sheet):
    """One request or tool: where it stands, what happens next and the button that does it."""
    def __init__(self, parent, page):
        super().__init__(parent, page)
        self.row = None
        self.choices = []

    def show(self, s, row, catalog):
        """Draw this row. A refresh without changes keeps the note, the choice and the position."""
        key = row and digest([row['id'], row['rec'], self.fresh(row, catalog)])
        if not self.begin(key, row and row['id']):
            return
        self.row, self.s, self.catalog, self.pick, self.choices = row, s, catalog, None, []
        if row is None:
            self.line('Tools are programs and connectors that help build this project. Tell the lead what you need in plain words. '
                      'It finds the tool, and you decide here.', GREY, 14)
            return
        words, facts, actions, noted = self.describe()
        if self.panel.readonly:
            self.says.configure(text='The project folder is missing, so nothing can be changed here.')
            actions, noted = [], False
        self.controls(actions, 'Note for the lead (optional)' if noted else None, self.send)
        self.scrolled()
        self.line(label_of(row['rec']) if row['what'] == 'cap' else row['title'], EMPHASIS, 19, True)
        purpose = row['rec'].get('why') or (purpose_of(s, row['rec']['id']) if row['what'] == 'cap' else '')
        if purpose:
            self.line(' '.join(purpose.split())[:300])
        if row['step']:
            self.steps(row['step'])
        self.line(words, TEXT, 14, gap=8)
        if len(self.choices) > 1 or (self.choices and row['what'] == 'req' and capabilities.match(row['rec'], self.choices[0]) != 'exact'):
            self.chooser()
        self.sections({'Summary': lambda: self.facts(facts), 'Exact details': lambda: self.body(self.details())})

    def fresh(self, row, catalog):
        """What the PC has now for this row, so a new scan redraws it."""
        rec = row['rec']
        return (catalog.get(rec['id']) or {}).get('sha256') if row['what'] == 'cap' else sorted(catalog) if row['what'] == 'req' else None

    def steps(self, done):
        """Asked, Found, Your OK, Ready. Finished steps are light, the current one is marked."""
        bar = tk.Frame(self.top, bg=PANEL)
        bar.pack(fill='x', pady=(px(12), px(4)))
        for n, name in enumerate(STEPS):
            colour = ACCENT if n == done else SUBTLE if n < done else LINE
            cell = tk.Frame(bar, bg=PANEL)
            cell.pack(side='left', fill='x', expand=True, padx=(0, px(6)))
            tk.Frame(cell, bg=colour, height=px(3)).pack(fill='x')
            tk.Label(cell, text=name, bg=PANEL, fg=TEXT if n == done else SUBTLE if n < done else GREY, font=font(13, n == done), anchor='w').pack(fill='x')

    def chooser(self):
        """The programs that could fit. The best match comes first."""
        self.pick = ttk.Combobox(self.top, state='readonly', font=font(13), values=[label_of(e)+'   '+str(e.get('path') or '') for e in self.choices])
        self.pick.set('Choose one')
        self.pick.pack(fill='x', pady=(px(8), 0))

    # ---- words, facts and buttons for each kind of row
    def describe(self):
        return getattr(self, 'about_'+self.row['what'])()

    def about_tr(self):
        r = self.row['rec']
        terms, chosen = r.get('terms') or {}, r.get('selected') or {}
        cost = r.get('cost')
        facts = [('Where', terms.get('url') or terms.get('path') or chosen.get('path') or r['source_text']),
                 ('Version', str(terms.get('version') or terms.get('sha') or terms.get('commit') or r['version'])[:40]),
                 ('License', terms.get('license')), ('Can do', ', '.join(terms.get('operations') or [])),
                 ('Access', r['access']), ('Data', 'Stays on this PC' if terms.get('data_policy') == 'local' else terms.get('data_policy')),
                 ('Cost per use', 'Free' if cost == 0 else f'${cost:.4f}' if isinstance(cost, (int, float)) else None),
                 ('Asked by', self.asker(r))]
        no = ('No thanks', self.refuse, False)
        look = ('Look on this PC', self.look, True)
        if r['state'] == 'needs_approval':
            action = terms.get('action')
            words, name = {
                'enroll_local': ('It is already on this PC. Your OK lets this project use it. Nothing is installed or started.', 'Allow for this project'),
                'download': ('Your OK downloads this exact version so Formics can check it. Nothing in it is run, and you decide again before it is used.',
                             'Download to check it'),
                'enroll_repo': ('It is downloaded and checked. Your OK lets the AI read it. Nothing in it is run or copied into your project.', 'Allow for this project'),
                'enroll_mcp': ('This is a tool server. Your OK connects it to this project. Each use still needs its own OK.', 'Allow for this project'),
                'manual_install': ('Formics never runs installers from a request. If you agree, you run it yourself and then come back here.',
                                   'I will install it')}.get(action, ('Read the details before you agree.', 'Allow for this project'))
            if action == 'enroll_repo':
                f = r.get('findings') or {}
                facts[3:3] = [('Found inside', f"{f.get('files', 0)} files, {f.get('binary_count', 0)} programs or other binary files"),
                              ('Possible secrets', ', '.join(f.get('possible_secrets') or [])), ('Build scripts', ', '.join(f.get('build_scripts') or []))]
            return words, facts, [(name, self.allow, True), no], True
        if r['state'] == 'needs_choice':
            self.choices = list(r['matches'])
            if not self.choices:
                return ('It was not found on this PC. Install it yourself and look again, or ask the lead for something else.',
                        facts, [look, no], True)
            return ('More than one program could fit. Pick the right one.' if len(self.choices) > 1 else 'This might be it. Check it before you go on.',
                    facts, [('Choose this one', self.choose, True), ('Look on this PC', self.look, False), no], True)
        if r['state'] == 'approved':
            return 'You agreed to this, but it was not finished.', facts, [('Finish', self.finish, True), no], True
        if r['state'] == 'manual':
            return ('Run the installer yourself. When it is done, look on this PC and pick the program under "Found on this PC".',
                    facts, [look, no], False)
        online = str(r['source_text']).lower().startswith('http')
        return ('The lead is still working on this. You do not have to do anything.', facts,
                [('Check the source' if online else 'Look on this PC', self.look, False), no], True)

    def about_req(self):
        r = self.row['rec']
        terms = r.get('proposal_terms') or {}
        cost = terms.get('cost')
        facts = [('Where', r.get('source')), ('Other options', r.get('alternatives')), ('Lead says', r.get('lead_note') if r.get('lead_note') != r.get('why') else ''),
                 ('Version', terms.get('version')), ('Access', terms.get('access')), ('Cost per use', f'${cost:.4f}' if isinstance(cost, (int, float)) else None),
                 ('Your note', r.get('operator_note')), ('Asked by', self.asker(r))]
        if r['status'] != 'escalated':
            return 'The lead is still working on this. You do not have to do anything.', facts, [], False
        if r.get('media'):
            return 'This asks to make one picture, sound or other file. You decide that under Media requests.', facts, \
                   [('Open media requests', self.media, True), ('No thanks', self.refuse, False)], True
        order = ('exact', 'related', 'other')
        self.choices = sorted((e for e in self.catalog.values() if e.get('sha256')), key=lambda e: order.index(capabilities.match(r, e)))
        exact = [e for e in self.choices if capabilities.match(r, e) == 'exact']
        if len(exact) == 1:
            self.choices = exact
            facts.insert(0, ('Found', label_of(exact[0])+'  ·  '+exact[0]['path']))
        no, look = ('No thanks', self.refuse, False), ('Look on this PC', self.look, not self.choices)
        if exact:
            return 'It is already on this PC. Your OK lets this project use it. Nothing is installed or started.', facts, \
                   [('Allow for this project', self.give, True), no], True
        if self.choices:
            return 'Formics did not find an exact match. Pick another program from this PC, or install this one and look again.', facts, \
                   [('Allow for this project', self.give, True), look, no], True
        return 'It was not found on this PC. Install it yourself and look again, or ask the lead for something else.', facts, [look, no], True

    def about_cap(self):
        e = self.row['rec']
        src = e.get('source') or {}
        cost = e.get('cost')
        facts = [('Where', e.get('path')), ('From', src.get('origin')), ('Can do', ', '.join(e.get('operations') or [])),
                 ('Data', 'Stays on this PC' if e.get('data_policy', 'local') == 'local' else e.get('data_policy')),
                 ('Cost per use', f'${cost:.4f}' if cost else None), 
                 ('Notes', e.get('notes') if not str(e.get('notes')).startswith(('Approved in Tools', 'Scanned public source')) else None)]
        if not e['allowed']:
            if not e.get('sha256'):
                return 'Windows does not let Formics read this program, so it cannot be allowed. Add the real program file under By hand.', facts, [], False
            return 'It is on this PC, but this project cannot use it yet. Your OK allows it. Nothing is installed or started.', facts, \
                   [('Allow for this project', self.give, True)], False
        gone = ('Remove from this project', self.remove, False)
        if e['health'] == 'ok':
            return ('The AI may read this code. It is never run.' if e.get('kind') == 'repo' else
                    'This project can use it. Each use that starts it still needs its own OK.'), facts, [gone], False
        now = self.catalog.get(e['id'])
        if now and now.get('sha256') and now['sha256'] != e.get('sha256') and capabilities.health(
                dict(capabilities=dict(enrolled={e['id']: now})))[e['id']] == 'ok':
            facts.insert(0, ('New version', label_of(now)))
            return 'The program was updated since you allowed it, so it is on hold. Allow the new version to use it again.', facts, \
                   [('Allow the new version', self.give, True), gone], False
        words = 'The program file is gone, so this project cannot use it.' if e['health'] == 'missing' else \
                'The program file changed since you allowed it, so it is on hold.'
        if e.get('kind') in ('mcp-stdio', 'repo'):
            return words+' Remove it and add it again under By hand.', facts, [gone], False
        return words, facts, [('Look on this PC', self.look, True), gone], False

    def about_blk(self):
        b = self.row['rec']
        more = b.get('suggestions') if isinstance(b.get('suggestions'), dict) else {}
        facts = [('Reason', b.get('reason')), ('Asked by', self.asker(b)), ('Asked', f"{b['count']} times" if (b.get('count') or 1) > 1 else None),
                 ('Could work instead', ', '.join(label_of(x) for x in (more.get('alternatives') or [])[:6])), ('Next', more.get('next_action'))]
        return 'This was refused. The work that asked for it did not fail. The lead can look for another way.', facts, \
               [('What this affects', self.affects, False)], False

    def asker(self, r):
        who = str(r.get('proposed_by') or r.get('requested_by') or r.get('origin') or r.get('role') or '')
        names = {'operator': 'You', 'tools': 'You', 'lead': 'The lead', 'worker': 'A worker'}
        files = [(self.s['tasks'].get(k) or {}).get('path') or k for k in r.get('tasks') or [] if k != 'lead']
        return names.get(who, who.replace('manager:', 'Manager '))+(' for '+', '.join(files[:4]) if files else '')

    def details(self):
        """The exact record in full: what an approval covers and what happened so far."""
        r, lines = self.row['rec'], []
        if self.row['what'] == 'tr':
            if r.get('terms'):
                lines += [f'{k.replace("_", " ")}: {self.plain(v)}' for k, v in r['terms'].items() if v not in (None, '', [], {})]
            if len(self.choices) > 1:
                lines += ['']+[f"{m['name']} {m['version']}  {m['state']}  {m['path']}" for m in self.choices]
            lines += ['']+[time.strftime('%d %b %H:%M', time.localtime(h['at']))+'  '+h['note'] for h in r.get('history') or []]
        elif self.row['what'] == 'req':
            lines = [f"{n.get('origin')}: {n.get('why')}" for n in r.get('notes') or []] or ['No more details.']
            if r.get('media'):
                lines.insert(0, 'operation request: '+self.plain(r['media']))
        elif self.row['what'] == 'cap':
            lines = [f'{k}: {self.plain(r[k])}' for k in ('kind', 'version', 'path', 'sha256', 'size', 'args', 'source', 'build', 'roles', 'notes', 'report') if r.get(k)]
        else:
            more = r.get('suggestions') if isinstance(r.get('suggestions'), dict) else {}
            lines = [f'{k.replace("_", " ")}: {self.plain(v)}' for k, v in more.items() if v]
        return '\n'.join(lines).strip() or 'No more details.'

    @staticmethod
    def plain(v):
        if isinstance(v, dict):
            return ', '.join(f'{k} {x}' for k, x in v.items() if x not in (None, '', [], {}))
        return ', '.join(map(str, v)) if isinstance(v, (list, tuple)) else str(v)

    # ---- actions
    def run(self, work):
        """Do one action and show the result. Problems stay beside the button."""
        try:
            said = work()
        except Exception as exc:
            self.tell('Not done. '+str(exc)[:220])
            return
        if said:
            self.page.refresh(said)

    def chosen(self):
        if self.pick is None:
            return self.choices[0]
        if self.pick.current() < 0:
            raise ValueError('Choose a program from the list first.')
        return self.choices[self.pick.current()]

    def allow(self):
        """Approve exactly the terms on screen, then carry them out."""
        rec, store = self.row['rec'], self.panel.store

        def work():
            now = store.read()
            if (now['tool_requests'].get(rec['id']) or {}).get('terms_digest') != rec['terms_digest']:
                self.page.refresh()
                return 'This request changed. Read it again before you decide.'
            if rec['terms'].get('action') in ('download', 'enroll_mcp'):       # goes online, or connects a program that will be started
                from . import consent
                title, name = tool_center._approval_heading(rec)
                text = tool_center._approval_content(rec)[0].rsplit('\n', 2)[0]
                if not consent.review(title, 'Check the exact source, version, access and cost.', text, name, cancel='Not now'):
                    return 'Nothing changed. The request still waits for you.'
            out = tool_center.approve(store, now, rec['id'], confirm=lambda *a: True)
            if out['status'] not in ('approved', 'already_approved'):
                raise ValueError('The approval could not be recorded.')
            return self.carry_out(rec)
        self.run(work)

    def finish(self):
        self.run(lambda: self.carry_out(self.row['rec']))

    def carry_out(self, rec):
        store = self.panel.store
        if (rec.get('terms') or {}).get('action') == 'download':
            self.tell('Downloading…')
            self.update_idletasks()
        out = tool_center.complete(store, store.read(), rec['id'], actor='operator')
        if out['status'] in ('completed', 'already_completed'):
            from . import resume
            self.page.follow = out.get('entry_id')
            return rec['name']+' is ready for this project.'+(resume.outcome(store) or ' Tell your lead so it can continue.')
        return {'needs_source_approval': 'Downloaded and checked. Look at what was found, then decide if this project may use it.',
                'manual_action_required': 'Now run the installer yourself. Come back here when it is done.',
                'approval_required': 'Something changed ('+(', '.join(out.get('changed') or []) or 'the source')+'). Read it again and decide.'}.get(
                    out['status'], 'Not finished: '+str(out.get('reason') or out['status'])[:200])

    def choose(self):
        def work():
            match = self.chosen()
            out = tool_center.prepare_acquisition(self.panel.store, self.panel.store.read(), dict(request=self.row['rec']['id'], match=match['id']))
            return {'needs_approval': 'Picked '+label_of(match)+'. Check the details, then decide.',
                    'already_enrolled': 'This project can already use '+label_of(match)+'.'}.get(
                        out['status'], 'That program changed since Formics last looked. Use Look on this PC, then choose again.')
        self.run(work)

    def look(self):
        """Scan this PC (nothing is run), then match the request again. A web source is looked up instead."""
        row = self.row

        def work():
            store, r = self.panel.store, row['rec']
            if row['what'] == 'tr' and str(r['source_text']).lower().startswith('http'):
                self.tell('Checking the source…')
                self.update_idletasks()
            else:
                self.tell('Looking…')
                self.update_idletasks()
                items = capabilities.scan(self.panel.app.home)['items']
                if row['what'] != 'tr' or r['state'] == 'manual':
                    return f'Found {len(items)} program{"" if len(items) == 1 else "s"} on this PC. Nothing was run.'
            out = tool_center.prepare_acquisition(store, store.read(), dict(request=r['id']))
            return {'needs_approval': 'Found it. Check the details, then decide.', 'already_enrolled': 'This project can already use it.'}.get(
                out['status'], 'More than one program could fit. Pick the right one.' if out['matches'] else 'Not found on this PC.')
        self.run(work)

    def give(self):
        """Allow a program from this PC, for a worker's request or on its own."""
        row, store = self.row, self.panel.store

        def work():
            if row['what'] == 'cap':
                entry, request = self.catalog[row['rec']['id']], None
            else:
                entry, request = self.chosen(), row['id'][4:]
                if capabilities.match(row['rec'], entry) != 'exact':
                    from tkinter import messagebox
                    if not messagebox.askyesno('Use this instead?', f"Asked for: {row['title']}\nYou picked: {label_of(entry)}\n{entry['path']}\n\n"
                                               'The name or version is different. Use it anyway?', parent=self, default='no'):
                        return None
            capabilities.enroll(store, entry, notes=self.note.get('1.0', 'end') if self.note else '', request=request)
            from . import resume
            self.page.follow = entry['id']
            return entry['name']+' is ready for this project.'+(request and resume.outcome(store) or ' Tell your lead so it can continue.')
        self.run(work)

    def refuse(self):
        def work():
            tool_center.refuse_request(self.panel.store, self.row['rec']['id'], self.note.get('1.0', 'end').strip() if self.note else '')
            from . import resume
            return 'You said no to '+self.row['title']+'. The work that asked for it did not fail.'+(
                resume.outcome(self.panel.store) or ' Tell your lead so it can look for another way.')
        self.run(work)

    def send(self):
        note = self.note.get('1.0', 'end').strip()
        if not note:
            self.tell('Write the note first.')
            self.note.focus_set()
            return

        def work():
            if self.row['what'] == 'req':
                capabilities.operator_decide(self.panel.store, self.row['id'][4:], 'deferred', note)
            else:
                tool_center.note_request(self.panel.store, self.row['rec']['id'], note)
            self.note.delete('1.0', 'end')
            return 'Note saved. The request stays open. Tell your lead to read it.'
        self.run(work)

    def remove(self):
        self.run(lambda: capabilities.remove(self.panel.store, self.row['rec']['id']) or 'This project no longer uses '+self.row['title']+'. It stays on your PC.')

    def media(self):
        from .media_ui import MediaRequests
        MediaRequests(self.panel)

    def affects(self):
        from .tool_ui import open_replan
        tasks = self.row['rec'].get('tasks') or []
        open_replan(self.panel, ref=tasks[0]) if tasks else open_replan(self.panel)


class ToolsPage(tk.Frame):
    def __init__(self, panel):
        super().__init__(panel, bg=BG)
        self.panel, self.app = panel, panel.app
        self.tab, self.s, self.selected, self.follow, self.sides = 'Tools', None, None, None, {}
        self.items = {}
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x', pady=(0, px(10)))
        self.bar = tk.Frame(bar, bg=BG)
        self.bar.pack(side='left')
        self.body = tk.Frame(self, bg=BG)
        self.body.pack(fill='both', expand=True)
        side = tk.Frame(self.body, bg=BG)
        left = tk.Frame(side, bg=BG, width=px(330))
        left.pack(side='left', fill='y', padx=(0, px(14)))
        left.pack_propagate(False)
        self.list = Rows(left, panel.store, self.select)
        self.list.pack(fill='both', expand=True)
        self.detail = Tool(side, self)
        self.detail.pack(side='left', fill='both', expand=True)
        self.sides['Tools'] = side
        self.open('Tools')

    def open(self, tab):
        self.tab = tab
        names = TABS[:1] if self.panel.readonly else TABS
        tabs(self.bar, names, tab, self.open)
        for side in self.sides.values():
            side.pack_forget()
        if tab not in self.sides:
            from .tools_setup import Setup
            self.sides[tab] = Setup(self.body, self)
        self.sides[tab].pack(fill='both', expand=True)

    def show(self, s):
        self.s = s
        catalog = capabilities.load_catalog(self.app.home)['items']
        sections = []
        for heading, rows, empty in listing(s, catalog):
            if len(rows) > SHOWN:
                heading += f' · first {SHOWN} of {len(rows)}'
            sections.append((heading, rows[:SHOWN], empty))
        self.items = {r['id']: r for _, rows, _ in sections for r in rows}
        if self.follow and 'cap:'+self.follow in self.items:
            self.selected = 'cap:'+self.follow
        self.follow = None
        if self.selected not in self.items:
            self.selected = next(iter(self.items), None)
        self.list.fill(sections, self.selected)
        self.detail.show(s, self.items.get(self.selected), catalog)
        self.catalog = catalog
        self.panel.note.configure(text=getattr(self.panel, 'said', ''))

    def refresh(self, said=None):
        """Read the project again after an action and say what happened."""
        if said is not None:
            self.panel.said = said
        self.app.fetch()
        if self.winfo_exists():
            self.show(self.panel.store.read())

    def select(self, ident):
        if ident in self.items:
            self.selected = ident
            self.panel.said = ''
            self.panel.note.configure(text='')
            self.list.mark(ident)
            self.detail.show(self.s, self.items[ident], self.catalog)

    def pick(self, ident):
        """Bring up one request or tool from another page."""
        self.open('Tools')
        self.select(ident)
