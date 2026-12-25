"""Read-only Monitor inventory. Untested during the development hold."""
import base64
import tkinter as tk
from tkinter import ttk
from . import design, inventory, planning
from .panels import area, label, button, BG, GREEN, GREY, px
from .theme import Window


class Inventory(Window):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.store = panel.store
        self.title('Design inventory · read-only snapshot')
        self.configure(bg=BG, padx=px(10), pady=px(8))
        self.geometry(f'{min(px(1060), self.winfo_screenwidth()-60)}x{min(px(730), self.winfo_screenheight()-100)}')
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x')
        label(bar, 'Find section, task or path', GREY).pack(side='left')
        self.search = tk.StringVar()
        ttk.Entry(bar, textvariable=self.search).pack(side='left', fill='x', expand=True, padx=px(8))
        button(bar, 'Refresh snapshot', self.reload).pack(side='right')
        from .design_ui import DesignSearch
        button(bar, 'Search design', lambda: DesignSearch(self)).pack(side='right', padx=px(4))
        button(bar, 'Memory history', lambda:Memory(self)).pack(side='right', padx=px(5))
        button(bar, 'Outputs', lambda:Outputs(self)).pack(side='right')
        from .file_map import open_map
        button(bar,'File map',lambda:open_map(panel.app)).pack(side='right')
        self.pick = ttk.Combobox(self, state='readonly')
        self.pick.pack(fill='x', pady=px(5))
        self.pick.bind('<<ComboboxSelected>>', self.select)
        self.summary = label(self, '', GREEN)
        self.summary.pack(fill='x')
        label(self, 'Only recorded links appear here. Downstream work may need review. Select a row for its source.', GREY).pack(fill='x')
        box = tk.Frame(self, bg=BG)
        box.pack(fill='x', pady=px(5))
        self.rows = ttk.Treeview(box, columns=('kind','link','state','name'), show='headings',
                                 height=8, selectmode='browse')
        for col, heading, width in zip(self.rows['columns'], ('Record','Reference','Status','File or source'), (135,200,110,420)):
            self.rows.heading(col, text=heading)
            self.rows.column(col, width=px(width), minwidth=px(50))
        scroll = ttk.Scrollbar(box, command=self.rows.yview)
        self.rows.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.rows.pack(fill='x', expand=True)
        self.rows.bind('<<TreeviewSelect>>', self.show)
        self.jump = ttk.Combobox(self, state='disabled')
        self.jump.pack(fill='x')
        self.jump.bind('<<ComboboxSelected>>', self.follow)
        self.image = tk.Label(self, bg=BG)
        self.image.pack(side='right')
        self.body = area(self, 7)
        self.body.pack(fill='both', expand=True)
        self.search.trace_add('write', self.filter)
        self.key = None
        self.reload()

    def reload(self):
        self.s = self.panel.state
        self.d = design.view(self.s)
        self.names = {}
        self.links, self.missing = inventory.crosslinks(self.store, self.s)
        for key in inventory.index(self.s, self.links):
            sec = self.d['sections'].get(key)
            title = sec['versions'][-1]['title'] if sec else 'No approved record'
            flag = 'retired' if sec and sec.get('retired') else ''
            self.names[key] = f'{key}   {flag}   {title}'
        self.matches = {k: [v.casefold()] for k, v in self.names.items()}
        for tid, t in self.s.get('tasks', {}).items():
            for key in t.get('refs') or {}:
                self.matches[key].append(f"{tid} {t.get('path')}".casefold())
        self.filter()

    def filter(self, *_):
        q = self.search.get().strip().casefold()
        self.keys = [k for k, values in self.matches.items() if any(q in v for v in values)]
        self.pick['values'] = [self.names[k] for k in self.keys]
        if self.keys:
            self.pick.current(self.keys.index(self.key) if self.key in self.keys else 0)
        else:
            self.pick.set('')
        self.select()

    def select(self, event=None):
        self.rows.delete(*self.rows.get_children())
        self.display('')
        if not self.keys:
            self.summary.config(text='No matching section records')
            return
        self.key = self.keys[self.pick.current()]
        x = inventory.impact(self.s, self.key, self.links)
        self.summary.config(text=(
            f"{self.key} · {x['state']} · current @{x['current'] or '—'}   |   Approved baseline "
            f"{x['baseline'] or '—'} · @{x['approved_revision'] or '—'}   |   Plan baseline {x['plan_baseline'] or '—'}"
            f" · @{x['plan_revision'] or '—'}\n"
            f"{x['citations']} recorded assignments · {x['downstream']} downstream · Concepts compared with baseline "
            + {True:'match', False:'differ', None:'unavailable'}[x['concepts_match_baseline']]
            + (f'\nIncomplete mentions · {len(self.missing)} unreadable sections' if self.missing else '')))
        self.records = x['records']
        first = None
        for i, r in enumerate(self.records):
            link = 'via '+r['via'] if r.get('via') else r.get('relation', '')
            if r.get('inherited_from'):
                link += ' · inherited'
            if r.get('revision') is not None:
                link = f"@{r['revision']} {link}"
            name = r.get('path') or r.get('title') or r['id']
            if r['kind'] == 'assignment':
                name = r['id']+' · '+(r['path'] or 'No path recorded')
            self.rows.insert('', 'end', iid=str(i), values=(r['kind'], link, r.get('state',''), name))
            if first is None and r['kind']=='revision':
                first = str(i)
        if self.records:
            self.rows.selection_set(first or '0')
        else:
            self.display('No related source records available.')

    def follow(self, event):
        self.key = self.jump.get()
        self.search.set('')

    def display(self, text, refs=()):
        self.image.configure(image='')
        self.photo = None
        links = sorted(set(refs).intersection(self.names)-{self.key})
        self.jump.configure(values=links, state='readonly' if links else 'disabled')
        self.jump.set('Go to another cited section…' if links else 'No other section links on this record')
        self.body.configure(state='normal')
        self.body.delete('1.0', 'end')
        self.body.insert('1.0', text)
        self.body.configure(state='disabled')

    def show(self, event):
        selected = self.rows.selection()
        if not selected:
            return
        r = self.records[int(selected[0])]
        k, kind = r['id'], r['kind']
        try:
            if kind == 'revision':
                self.display(f"{self.key}@{r['revision']} · proposal {k}\n\n"+
                             design.text(self.store, self.s, self.key, r['revision']))
            elif kind in ('mentions','mentioned by'):
                source = r['source']
                self.display(f"{source}@{r['source_revision']} → {r['target']} · {r['relation']}\n\n"
                             + design.text(self.store,self.s,source), [k])
            elif kind == 'prior citation':
                t = self.s['tasks'][k]
                previous = next(p for p in t['ref_history'] if p['amendment']==r['amendment'])
                self.display(f"{k} · {r['path']}\nBefore amendment {r['amendment']}\n"
                             f"Previous citations {previous['refs']}\nCurrent citations {t.get('refs',{})}", previous['refs'])
            elif kind == 'assignment':
                t = self.s['tasks'][k]
                refs = t.get('refs') or {}
                self.display(f"{k} · {t.get('path') or 'Path unavailable'}\n{t.get('goal','')}\n\n"
                             f"Depends on {t.get('deps', [])}\nHelpers {t.get('children', [])}\n"
                             f"Parent {t.get('parent') or '—'}\nCitations {refs}\n"
                             f"Inherited from {t.get('refs_from') or '—'}\n{t.get('reason','')}", refs)
            elif kind == 'baseline':
                b = self.d['baselines'][k]
                self.display(f"Baseline {b['number']} · {b['decision']}\n{b['summary']}\n{b.get('note','')}\n"
                             f"{self.key}@{r['revision']} · {r['concept_count']} concepts\n\n"
                             + design.text(self.store,self.s,self.key,r['revision']), b['sections'])
            elif kind == 'proposal':
                p = self.d['proposals'][k]
                self.display(k+'\n'+p['summary']+'\n'+p.get('note','')+'\n'+design.diff(self.store,p),
                             [c['section'] for c in p['changes']])
            elif kind == 'planning':
                j = planning.jobs(self.s)[k]
                body = planning.report(self.store,self.s,k)['text'] if j['status']=='done' else 'Report unavailable'
                self.display(k+'\n'+j['brief']+'\n\n'+body, j['refs'])
            elif kind in ('requirement','lesson'):
                self.display(f"{k} · {r['state']} · recorded evidence @{r['revision']}\n\n"
                             + self.store.get(r['source']).decode())
            elif kind == 'asset request':
                j = self.s['assets']['jobs'][k]
                self.display(f"{k} · {j['operation']} · {j['target']}\nRelated task {j.get('assignment') or '—'}\n"
                             f"{j['why']}\n{j.get('reason','')}",j.get('refs',{}))
            else:
                a = next(a for a in self.d['attachments'][self.key] if a['hash']==r['hash'])
                self.display(f"{k} · {a['type']} · {a.get('width')} × {a.get('height')}\n"
                             f"Included in approved baseline: {r['in_baseline']}\n{r['hash']}")
                if a['type'] in ('png','gif'):
                    photo = tk.PhotoImage(data=base64.b64encode(self.store.get(a['hash'])).decode())
                    self.photo = photo.subsample(max(1, -(-max(photo.width(),photo.height())//px(230))))
                    self.image.configure(image=self.photo)
        except (KeyError, ValueError, OSError, StopIteration, tk.TclError) as exc:
            self.display(f'{kind} {k} · Source unavailable ({type(exc).__name__})')


class Outputs(Window):
    def __init__(self, parent):
        super().__init__(parent)
        self.title('Assignment outputs · snapshot')
        self.store=parent.store
        self.bound=not parent.panel.readonly
        self.configure(bg=BG,padx=px(8),pady=px(8))
        self.s=parent.s
        self.tasks=self.s.get('tasks',{})
        self.ids=sorted(self.tasks,key=lambda k:(bool(self.tasks[k].get('parent')),k))
        self.pick=ttk.Combobox(self,state='readonly',width=76,
            values=[f"{k} · {self.tasks[k]['path']}" for k in self.ids])
        self.pick.pack(fill='x')
        self.pick.bind('<<ComboboxSelected>>',self.show)
        self.info=label(self,'No assignments recorded',GREEN)
        self.info.pack(fill='x')
        controls=tk.Frame(self,bg=BG)
        controls.pack(fill='x')
        self.inspect_button=button(controls,'Recovery preview',self.inspect_outputs)
        self.inspect_button.pack(side='left')
        button(controls,'Show snapshot',self.show).pack(side='left',padx=px(5))
        button(controls,'Media requests',self.media).pack(side='left')
        button(controls,'Questions',self.questions).pack(side='left',padx=px(5))
        self.body=area(self,20)
        self.body.pack(fill='both',expand=True)
        self.body.configure(state='disabled')
        if self.ids:
            self.pick.current(0)
            self.show()
        else:
            self.inspect_button.configure(state='disabled')

    def questions(self):
        from .questions_ui import Questions
        Questions(self)

    def media(self):
        from .media_ui import MediaRequests
        MediaRequests(self)

    def inspect_outputs(self):
        from concurrent.futures import Future
        from threading import Thread
        from .output_recovery import preview
        key=self.ids[self.pick.current()]
        store,bound,snapshot=self.store,self.bound,self.s
        pending=Future()
        self.inspection=pending
        self.inspect_button.configure(state='disabled')
        self.info.configure(text='Reading stored versions and comparing output files…')
        self.body.configure(state='normal')
        self.body.delete('1.0','end')
        self.body.configure(state='disabled')

        def work():
            try:
                state=store.read() if bound else snapshot
                report=preview(store,state,key,bound=bound)
                if bound and store.read()['cursor']!=state['cursor']:
                    report='Project updated during inspection. Refresh before relying on these findings.\n'+report
                pending.set_result(report)
            except Exception as exc:
                pending.set_result('Inspection unavailable · '+type(exc).__name__)

        def display():
            if self.inspection is not pending:
                return
            if not pending.done():
                self.after(100,display)
                return
            self.inspect_button.configure(state='normal')
            self.info.configure(text='Recovery preview · '+key+' · read only')
            self.body.configure(state='normal')
            self.body.insert('1.0',pending.result())
            self.body.configure(state='disabled')

        Thread(target=work,daemon=True).start()
        self.after(100,display)

    def show(self,event=None):
        if not self.ids:
            return
        self.inspection=None
        self.inspect_button.configure(state='normal')
        key=self.ids[self.pick.current()]
        x=inventory.outputs(self.s,key,size=len(self.tasks)+len(self.s.get('assets',{}).get('jobs',{})))
        self.info.configure(text=f"{x['files']} file assignments · {x['media']} media requests · {x['pending']} awaiting review")
        lines=[self.tasks[key]['goal'],x['policy']]
        requests={}
        for rid,request in self.s.get('capabilities',{}).get('requests',{}).items():
            if request.get('media'):
                for origin in request['tasks']:
                    requests.setdefault(origin,[]).append((rid,request))
        for row in x['records']:
            lines.extend(['',f"{row['kind']} · {row['id']} · {row['state']} · {row['path']}",
                          f"Parent {row['parent'] or '—'} · {row.get('operation') or row.get('model')}"])
            if row.get('deps'):
                lines.append('Depends on '+', '.join(row['deps']))
            if row.get('refs'):
                lines.append('Design '+', '.join(f'{k}@{v}' for k,v in row['refs'].items()))
            if row.get('reason'):
                lines.append(row['reason'])
            if row['kind']=='file':
                for q in sorted((q for q in self.s.get('questions',{}).values() if q['task']==row['id']),
                                key=lambda q:q['created'])[-3:]:
                    lines.append(f"Question {q['id'][:8]} · {q['scope']} · {q['status']} · route {' → '.join(q['route'])}")
                    lines.append('  '+q['question'][:240])
                    if q.get('answer'):
                        lines.append(f"  Answer from {q['answered_by']}: {q['answer'][:240]}"
                                     +('' if q.get('delivered') else ' · not delivered, assignment moved on'))
                for rid,r in requests.get(row['id'],[]):
                    spec=r['media']
                    lines.append(f"Request {rid[:8]} · {r['status']} · {r['name']} · {spec['operation']} → {spec['path']}")
                    if r['status']=='open':
                        lines.append('Waiting for the lead to propose one call, answer or decline.')
                    elif r.get('note'):
                        lines.append(r['note'][:240])
            else:
                job=self.s['assets']['jobs'][row['id']]
                if job.get('request'):
                    lines.append(f"Request {job['request'][:8]} · {job['attempt']} attempt(s) · "
                                 f"estimated ${job['estimated_cost']:.4f} · data policy {job['data_policy']}")
                    if job['status']=='interrupted':
                        lines.append('External effects unknown. Reconcile in Media requests before another call.')
                    elif job['status']=='released':
                        lines.append('Path released by the operator. Earlier calls stay recorded.')
                    elif job['status']=='review':
                        lines.append('Inspect the returned file in Monitor > Reviews.')
                    elif job['status']=='ready' and job.get('reason'):
                        lines.append('Dispatch blocked. Fix enrollment or budget, or withdraw it in Media requests.')
        self.body.configure(state='normal')
        self.body.delete('1.0','end')
        self.body.insert('1.0','\n'.join(lines))
        self.body.configure(state='disabled')


class Memory(Window):
    """Operator-only history browser. Use the same snapshot as the inventory."""
    def __init__(self, inventory_window):
        super().__init__(inventory_window)
        self.title('Memory history · snapshot')
        self.configure(bg=BG, padx=px(10), pady=px(8))
        self.store = inventory_window.store
        bar = tk.Frame(self,bg=BG)
        bar.pack(fill='x')
        self.review_only = tk.BooleanVar()
        self.toggle = ttk.Checkbutton(bar,variable=self.review_only,command=self.filter)
        self.toggle.pack(side='left')
        button(bar,'Refresh',lambda:self.load(self.store.read())).pack(side='left')
        if not inventory_window.panel.readonly:
            from .memory_ui import Editor, recheck, share_lesson, import_lessons
            button(bar,'Import lessons',lambda:import_lessons(self)).pack(side='right')
            button(bar,'Share lesson',lambda:share_lesson(self,self.matches[self.pick.current()][0])).pack(side='right')
            self.recheck = button(bar,'Check unchanged',lambda:recheck(self,self.matches[self.pick.current()][0]))
            self.recheck.pack(side='right')
            button(bar,'New record',lambda:Editor(self)).pack(side='right')
            self.revise = button(bar,'Review selected',lambda:Editor(self,self.matches[self.pick.current()][0]))
            self.revise.pack(side='right',padx=px(4))
        label(self, 'Search by key, file, section, dependency or status', GREY).pack(fill='x')
        self.query = tk.StringVar()
        ttk.Entry(self, textvariable=self.query).pack(fill='x', pady=px(5))
        self.pick = ttk.Combobox(self, state='readonly', width=75)
        self.pick.pack(fill='x')
        self.pick.bind('<<ComboboxSelected>>', self.show)
        self.note = label(self, '', GREEN)
        self.note.pack(fill='x')
        self.source = area(self, 18)
        self.source.pack(fill='both', expand=True)
        self.query.trace_add('write', self.filter)
        self.load(inventory_window.s)

    def load(self, s):
        from .context import archive, review_queue
        self.snapshot = s
        self.records = list(archive(s, None))
        self.reverse = {}
        for x, state in self.records:
            if state != 'superseded':
                for dep in x['deps']:
                    self.reverse.setdefault(dep, []).append(x['id'])
        self.queue = {r['id']: r for r in review_queue(s, None)}
        self.toggle.configure(text=f'Needs review ({len(self.queue)})')
        self.filter()

    def filter(self, *_):
        q = self.query.get().strip().casefold()
        self.matches = [(x,state) for x,state in self.records
                        if (not self.review_only.get() or x['id'] in self.queue)
                        and q in ' '.join([x['id'], x['scope'], x['kind'], state, *x['deps'],
                                           *x.get('evidence',{}).get('files',{}),
                                           *x.get('evidence',{}).get('sections',{})]).casefold()]
        if self.review_only.get():
            order = {ident:i for i,ident in enumerate(self.queue)}
            self.matches.sort(key=lambda pair:order[pair[0]['id']])
        self.pick['values'] = [f"{x['id']} · {x['scope']} · {state}" for x,state in self.matches]
        if self.matches:
            self.pick.current(0)
        else:
            self.pick.set('')
        self.show()

    def show(self, event=None):
        from . import context, evidence
        text = ''
        note = 'No matching knowledge records'
        if hasattr(self,'revise'):
            self.revise.configure(state='disabled')
            self.recheck.configure(state='disabled')
        if self.matches:
            x, state = self.matches[self.pick.current()]
            active = context.active(self.snapshot,x['scope'])
            blocked = [k for k in x['deps'] if k not in active]
            updated = [f"{k} → {active[k]['id']}" for k,v in x.get('dep_versions',{}).items()
                       if k in active and active[k]['id']!=v]
            note = 'Active in recorded scope' if state=='active' else 'Historical evidence only · '+state
            text = (f"{x['id']} · {x['kind']} · {x['scope']}\n"
                    f"Recorded HEAD {x['revision'] or 'unavailable'}\nSource {x['source']}\n"
                    f"Supersedes {x.get('supersedes') or '—'}\nDepends on {', '.join(x['deps']) or '—'}\n"
                    f"Blocked prerequisites {', '.join(blocked) or '—'}\nUpdated prerequisites {', '.join(updated) or '—'}\n"
                    f"Latest records citing this key {', '.join(self.reverse.get(x['key'], [])) or '—'}\n\n")
            row = self.queue.get(x['id'])
            if state=='department inactive':
                note = 'Archived convention · department no longer active'
            if row:
                if row.get('unresolved'):
                    note = 'Check for a missing, inaccessible or circular prerequisite'
                elif blocked:
                    note = 'Review prerequisites first'
                elif x['kind'] in ('requirement','lesson'):
                    note = 'Compare evidence before confirming this record'
                text = note+' · '+state+'\n'+text
            try:
                pins = x.get('evidence')
                if pins:
                    text += 'Files · '+(', '.join(pins['files']) or '—')+'\n'
                    text += 'Sections · '+(', '.join(f"{k}@{v['version']}" for k,v in pins['sections'].items()) or '—')+'\n'
                    text += '\n'.join(evidence.inspect(self.snapshot,x))+'\n\n'
                else:
                    text += 'Unknown provenance · no recorded evidence\n\n'
                text += self.store.get(x['source']).decode()
                if hasattr(self,'revise') and state not in ('superseded','department inactive') and x['kind'] in ('requirement','lesson'):
                    self.revise.configure(state='normal')
                    if pins and row and not blocked:
                        self.recheck.configure(state='normal')
            except (OSError, ValueError):
                text += 'Source unavailable'
        self.note.configure(text=note)
        self.source.configure(state='normal')
        self.source.delete('1.0', 'end')
        self.source.insert('1.0', text)
        self.source.configure(state='disabled')
