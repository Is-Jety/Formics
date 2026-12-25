"""Monitor > Design > Inventory > Outputs > Questions. 3.19.0.

Worker questions with route, history and answer. The operator can answer, redirect to the lead or an
authorized manager, or withdraw (the worker decides from its brief). Each action is rejected if the
question or its assignment changed since it was shown. Read-only without a bound checkout."""
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from . import questions
from .panels import area, label, button, BG, GREEN, PANEL, TEXT, px
from .theme import Window

FILTERS = ('Needs attention', 'All')
LABELS = {'answer': 'Answer', 'redirect': 'Redirect', 'withdraw': 'Withdraw'}


def describe(s, q):
    t = s['tasks'].get(q['task'], {})
    lines = [f"{q['status'].upper()} · {q['scope']} · holder {q['holder']} · route {' → '.join(q['route'])}",
             f"Assignment {q['task']} ({t.get('status', 'missing')}) · {t.get('path', '')}",
             '', q['question']]
    if q.get('options'):
        lines.append('Options: ' + ' | '.join(q['options']))
    if q.get('media'):
        lines.append(f"Media · {q['tool']} · {q['media']['operation']} → {q['media']['path']} · see Media requests")
    if q.get('answer'):
        lines += ['', f"Answer from {q['answered_by']}: {q['answer']}"
                  + ('' if q.get('delivered', True) else ' · not delivered, assignment moved on')]
    lines.append('')
    for h in q['history']:
        lines.append(time.strftime('%H:%M:%S', time.localtime(h['at'])) + f" · {h['event']} · {h['holder']}"
                     + (' · ' + h['why'] if h.get('why') else ''))
    return '\n'.join(lines)


class Questions(Window):
    def __init__(self, parent):
        super().__init__(parent)
        self.title('Worker questions')
        self.store = parent.store
        self.bound = parent.bound
        self.s = parent.s
        self.configure(bg=BG, padx=px(8), pady=px(8))
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x')
        self.mode = ttk.Combobox(bar, state='readonly', values=FILTERS, width=18)
        self.mode.current(0)
        self.mode.bind('<<ComboboxSelected>>', lambda e: self.fill())
        self.mode.pack(side='left')
        button(bar, 'Refresh', self.reload).pack(side='left', padx=px(5))
        self.info = label(self, '', GREEN)
        self.info.pack(fill='x')
        self.list = tk.Listbox(self, height=10, bg=PANEL, fg=TEXT, font=('Consolas', 11), exportselection=False)
        self.list.pack(fill='x')
        self.list.bind('<<ListboxSelect>>', self.show)
        self.actions = tk.Frame(self, bg=BG)
        self.actions.pack(fill='x', pady=px(4))
        self.body = area(self, 16)
        self.body.pack(fill='both', expand=True)
        self.body.configure(state='disabled')
        self.reload()

    def reload(self):
        if self.bound:
            self.s = self.store.read()
        self.all = sorted(questions.view(self.s).values(), key=lambda q: -q['created'])
        self.fill()

    def fill(self):
        attention = self.mode.get() == FILTERS[0]
        self.shown = [q for q in self.all if not attention or q['status'] in ('open', 'ready', 'running')]
        self.list.delete(0, 'end')
        for q in self.shown:
            self.list.insert('end', f"{q['status']:<10} {q['task']:<14} {q['holder']:<12} {q['question'][:70]}")
        self.info.configure(text=f"{len(self.shown)} of {len(self.all)} · ledger event {self.s.get('cursor')}"
                                 + ('' if self.bound else ' · read only, checkout unavailable'))
        self.render(None)

    def show(self, event=None):
        sel = self.list.curselection()
        self.render(self.shown[sel[0]] if sel else None)

    def render(self, q):
        for w in self.actions.winfo_children():
            w.destroy()
        self.body.configure(state='normal')
        self.body.delete('1.0', 'end')
        if q:
            self.body.insert('1.0', describe(self.s, q))
            if self.bound:
                seen = questions.fingerprint(self.s, q['id'])
                for a in questions.actions(self.s, q):
                    button(self.actions, LABELS[a], lambda a=a: self.apply(q, a, seen)).pack(side='left', padx=px(3))
        self.body.configure(state='disabled')

    def apply(self, q, action, expected):
        target = None
        if action == 'redirect':
            options = questions.targets(self.s, q)
            target = simpledialog.askstring('Redirect', 'Send to one of: ' + ', '.join(options), parent=self)
            if not target:
                return
        prompt = {'answer': 'Answer for the worker:', 'redirect': 'Reason (kept in the history):',
                  'withdraw': 'Note for the worker. It will decide using its brief:'}[action]
        text = simpledialog.askstring(LABELS[action], prompt, parent=self)
        if not text:
            return
        try:
            questions.operator_act(self.store, q['id'], expected, action, text, target)
        except (ValueError, OSError) as exc:
            messagebox.showerror('Not applied', str(exc)[:400], parent=self)
        self.reload()
        from . import resume
        done = resume.outcome(self.store).strip()
        if done:
            self.info.configure(text=self.info.cget('text') + ' · ' + done)
