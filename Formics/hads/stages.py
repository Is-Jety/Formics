"""The order of work: say the idea back, a rough version to try, the look, put them together, finishing touches.

state['stages'] = dict(skip=[step], done={step: row}, asks={step: row}, notes=[row]) once the lead uses it. The step that
is open now follows from what is done. The rough version and the look may go on side by side. Nothing here starts work or
spends money. The one thing it stops is a file plan before the idea was agreed on.

state['involved'] is the operator's choice at the start: how much they want to decide. It fills in the separate automatic
settings (LEVELS) and says whether a step to try waits for them (asks). Only the operator can set it."""
import time

from .adopt import work
from .workspace import digest, require

# step: (name, what the lead does, when it is done, what the user is asked)
STEPS = {
    'idea': ('Idea', 'Say the wish back before anything is built: in plain words what the user will see and do, what you assume and what you leave out for now. '
             'Ask only what is theirs to decide. Their own words go into hads_book at once. After their yes, write the design with hads_design_propose.',
             'The user said yes to your short description.', 'Is this what you mean?'),
    'rough': ('Rough version', 'Build the smallest version that can be tried: the main thing the user does, with plain shapes, no art and no sound. Few files, and looks in other '
              'files than mechanics. Try it yourself as far as you can: what happens to someone who does nothing, and to someone who plays well? Pictures for the look can be drawn meanwhile.',
              'It can be tried, and the main thing works and feels right with plain shapes.', 'Try it. Does the main thing feel right?'),
    'look': ('Look', 'Ask what the user likes, then have pictures drawn with hads_look: one whole screen first, then the main things on it.',
             'The pictures that decide the look are chosen.', 'Look at the pictures in Reviews. Is this the look you want?'),
    'join': ('Put together', 'Bring the chosen pictures into the version that works, with hads_amend. Link each file with add_refs and add_deps. Do not change how it plays on the way. '
             'Compare a picture of the result with the chosen one.',
             'It plays as the rough version did and looks like the chosen pictures.', 'Try it. Does it look and feel right together?'),
    'polish': ('Finishing touches', 'Sound, small effects, texts and difficulty. Read hads_book: every wish must be there and nothing under Never do. Collect what is wrong and repair each file once.',
               'Nothing is left that you or the user would still change. Then call hads_handoff.', 'Try it. Is it finished?'),
}
OPTIONAL = [k for k in STEPS if k != 'idea']
MAX_TEXT = 1200

ON = dict(auto_requests=True, auto_writes=True, pictures=True, auto_resume=True, lead_reviews=True, redo_reviews=True, lead_design=True, lead_plan=True)
LEVELS = {
    'hands_off': ('Just build it', 'You agree on the idea once. After that the lead decides everything and tells you when it is done.',
                  dict(ON, lead_looks=True, visual=False, design_gate=False)),
    'steps': ('Show me the big steps', 'You also try each big step: the rough version, the one with its look, and the end. The lead picks how things look.',
              dict(ON, lead_looks=True, visual=False, design_gate=False)),
    'design': ('Show me the design', 'You also choose how things look, from pictures: characters, objects, screens. The lead makes every coding decision.',
               dict(ON, lead_looks=False, visual=False, design_gate=False)),
    'all': ('Ask me about everything', 'Designs, plan changes, files and pictures all wait for you. This takes the most of your time.',
            dict.fromkeys(ON, False) | dict(auto_requests=True, pictures=True, lead_looks=False, visual=True, design_gate=True)),
}

# What each level asks of the lead, beyond the settings.
MANNER = {
    'hands_off': 'Ask every question you have before the idea is agreed, then go on by yourself to the end.',
    'steps': 'Choose the pictures yourself with hads_look and say in a sentence what you chose. Stop when a step is ready to try.',
    'design': 'Everything that can be seen is the choice of the user: give each character, object, place and screen its own question with hads_look, one or two at a time, '
              'the most important first. After building, take a picture and show how it turned out. Never bring them code or technical choices: you check finished pages, styles and scripts yourself.',
    'all': 'Bring the user each decision, one at a time, with what you would do and why.',
}


# ---------------------------------------------------------------- how involved

def level(s):
    return s.get('involved') if s.get('involved') in LEVELS else None


def choice_open(s):
    """A new autonomous project whose operator has not said how involved they want to be."""
    return bool((s.get('build') or {}).get('auto') and not s.get('involved') and not work(s) and not s.get('player'))


def changed(s):
    """Settings the operator set differently after the choice."""
    from . import settings_queue
    if not level(s):
        return []
    cfg, limits, _ = settings_queue.effective(s)
    return [k for k, v in LEVELS[level(s)][2].items() if (cfg if k in cfg else limits)[k] != v]


def fill(cfg, limits, name):
    """The settings with one level filled in. Money, models and sizes stay as they are."""
    values = LEVELS[name][2]
    return {k: values.get(k, v) for k, v in cfg.items()}, {k: values.get(k, v) for k, v in limits.items()}


def choose(store, name):
    """The operator's choice on Home."""
    from . import settings_queue
    require(name in LEVELS, 'Unknown choice')
    s = store.read()
    cfg, limits, providers = settings_queue.effective(s)
    settings_queue.save(store, *fill(cfg, limits, name), providers, settings_queue.version(s), involved=name)


# ---------------------------------------------------------------- where the project is

def used(s):
    return 'stages' in s


def _of(s):
    return s.get('stages') or dict(skip=[], done={}, asks={}, notes=[])


def open_steps(s):
    """The first step that is not done, and the look beside the rough version."""
    v = _of(s)
    left = [k for k in STEPS if k not in v['done'] and k not in v['skip']]
    return left[:1]+(['look'] if left[:1] == ['rough'] and 'look' in left else [])


def rows(s):
    """[(step, name, 'done' | 'now' | 'you' | 'later')] without the skipped ones, or [] when the lead does not use steps."""
    if not used(s):
        return []
    v, now = _of(s), open_steps(s)
    return [(k, STEPS[k][0], 'you' if k in v['asks'] else 'done' if k in v['done'] else 'now' if k in now else 'later') for k in STEPS if k not in v['skip']]


def waiting(s):
    """{step: what the lead says about it} for steps the operator should look at."""
    return dict(_of(s)['asks'])


def playable(step):
    return step in ('rough', 'join', 'polish')


def _agreed(s):
    from . import design
    return design.gate(s)               # approving the design was the yes, see _ready


def _asks(s, step):
    """Whether this step ends with a question to the user."""
    return not _agreed(s) if step == 'idea' else step != 'look' and level(s) != 'hands_off'        # the look was chosen picture by picture


def summary(s):
    """For the lead, in hads_status."""
    v, now = _of(s), open_steps(s)
    if not used(s) and work(s):
        return {}                                                   # a project from before the steps, or a lead that does without
    out = dict(involved=LEVELS[level(s)][0]+': '+LEVELS[level(s)][1]+' For you: '+MANNER[level(s)] if level(s) else
               'Not chosen. Ask the user how involved they want to be. They choose it on Home in Formics or in Settings > Approvals.' if choice_open(s) else '',
               now=[dict(step=k, do=STEPS[k][1], done_when=STEPS[k][2]) for k in now if k not in v['asks']],
               waiting_for_user=[f"{STEPS[k][0]}: {STEPS[k][3]}" for k in v['asks']],
               user_said=[f"{STEPS[n['step']][0]}: {n['text']}" for n in v['notes'] if n['step'] not in v['done']][-6:],
               finished=list(v['done']), skipped=v['skip'])
    out['next'] = ('Every step is done. For a big new idea use hads_stage back.' if not now else
                   'Close a step with hads_stage finish.' if used(s) else 'Start here: agree on the idea, then hads_stage finish with step idea. A small project may skip steps.')
    return out


# ---------------------------------------------------------------- the lead

def schema():
    text = lambda n, about: dict(type='string', minLength=1, maxLength=n, description=about)
    step = dict(type='string', enum=list(STEPS))
    return dict(
        finish=dict(type='object', additionalProperties=False, required=['step', 'text'], properties=dict(
            step=step, text=text(MAX_TEXT, 'For the user, in plain words. idea: what will be built. Others: what works now, what to pay attention to and what is still missing'),
            said=text(400, 'What the user answered, if they already said yes in your chat. Then Formics does not ask them again. Never make this up'),
            ask=dict(type='boolean', description='true: the user is asked on Home in any case, for example after look, when they want to see what was built first'))),
        back=dict(type='object', additionalProperties=False, required=['step', 'why'], properties=dict(
            step=step, why=text(400, 'Why this step is opened again. Later steps open again too'))),
        skip=dict(type='object', additionalProperties=False, required=['steps', 'why'], properties=dict(
            steps=dict(type='array', minItems=1, maxItems=4, items=dict(type='string', enum=OPTIONAL)), why=text(400, 'Why this project does not need them'))))


def _ready(s, step):
    """Refuse to close a step that is plainly not done."""
    from . import book, design, looks, planning, reviews
    live = [t for t in work(s).values() if t['status'] != 'cancelled' and not t.get('retired')]
    if step == 'idea':
        require(design.current(s) or design.pending(s) or book.active(s), 'Write the idea down first, with hads_design_propose and hads_book')
        require(not design.gate(s) or design.baseline_ready(s), 'The user approves the design here, and that is their yes. Ask for it with hads_design_baseline first')
    elif step == 'look':
        require(any(g['chosen'] for g in looks.view(s)['groups'].values()), 'No picture was chosen yet. Use hads_look, or skip this step if there is nothing to see')
        drawing = any(j['kind'] == 'look' and j['status'] in ('ready', 'running') for j in planning.jobs(s).values())
        require(not drawing and not looks.waiting(s), 'Pictures are still being drawn or wait for a choice')
    else:
        require(any(t['status'] == 'verified' for t in live), 'No file is finished yet, so there is nothing to try')
        if step != 'rough':
            left = [t['path'] for t in live if t['status'] != 'verified']+[r['path'] for r in reviews.pending(s).values()]
            require(not left, 'Not finished yet: '+', '.join(dict.fromkeys(left))[:200])


def _text(value, limit, name):
    from .context import safe
    require(isinstance(value, str) and 0 < len(value.strip()) <= limit, f'{name}: 1 to {limit} characters')
    safe(value)
    return value.strip()


def _write(s):
    return s.setdefault('stages', dict(skip=[], done={}, asks={}, notes=[]))


def lead(store, s, args):
    """The hads_stage tool."""
    require(isinstance(args, dict) and len(args) <= 1 and set(args) <= set(schema()), 'Use {} to read, or one of finish, back and skip')
    if not args:
        return summary(s) or dict(note='This project started without steps. hads_stage back opens one, for example for a big new idea.')
    from . import succession
    (what, a), = args.items()
    shape = schema()[what]
    require(isinstance(a, dict) and set(shape['required']) <= set(a) <= set(shape['properties']), what+' needs '+' and '.join(shape['required']))
    with store.edit({'stage': what, 'step': str(a.get('step') or a.get('steps'))[:80]}, 'lead', acquire=True) as now:
        require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
        v = _write(now)
        if what == 'skip':
            require(isinstance(a['steps'], list) and a['steps'] and all(k in OPTIONAL for k in a['steps']), 'Only these can be skipped: '+', '.join(OPTIONAL))
            _text(a['why'], 400, 'why')
            gone = set(a['steps'])
            if 'look' in gone:
                gone.add('join')                                    # nothing to bring together
            require(not gone & (set(v['done']) | set(v['asks'])), 'That step is already done or waits for the user')
            v['skip'] = [k for k in STEPS if k in gone | set(v['skip'])]
            note = 'Skipped. Tell the user which steps you leave out and why.'
        elif what == 'back':
            require(a['step'] in STEPS, 'Unknown step')
            why = _text(a['why'], 400, 'why')
            at = list(STEPS).index(a['step'])
            for k in list(STEPS)[at:]:
                v['done'].pop(k, None)
                v['asks'].pop(k, None)
            v['skip'] = [k for k in v['skip'] if k != a['step']]
            for k in list(STEPS)[:at]:
                if k not in v['skip']:
                    v['done'].setdefault(k, dict(text='', by='lead', at=time.time()))
            v['notes'].append(dict(step=a['step'], text=why, by='lead', at=time.time()))
            note = 'Open again.'
        else:
            step = a['step']
            require(step in open_steps(now), 'Not open now. Open: '+(', '.join(open_steps(now)) or 'none'))
            text, said = _text(a['text'], MAX_TEXT, 'text'), _text(a['said'], 400, 'said') if 'said' in a else ''
            _ready(now, step)
            row = dict(text=text, at=time.time())
            require(type(a.get('ask', False)) is bool, 'ask: true or false')
            if (_asks(now, step) or a.get('ask')) and not said:
                v['asks'][step] = row
                note = ('The user finds your text on Home in Formics'+(' with a button to try it' if playable(step) else '')+'. Tell them too, and wait for their answer. '
                        'If they answer in your chat, send finish again with said.'+(' The look can go on meanwhile.' if step == 'rough' and 'look' in open_steps(now) else ''))
            else:
                _close(v, step, dict(row, by='user' if said else 'lead', **({'said': said} if said else {})))
                note = 'Done.'
        del v['notes'][:-40]
    return dict(summary(store.read()), note=note)


def _close(v, step, row):
    v['asks'].pop(step, None)
    v['done'][step] = row


def plan_problem(s):
    """Why files can not be planned yet, or ''. Only for projects that use the steps."""
    if used(s) and 'idea' not in _of(s)['done']:
        return 'The user has not agreed to the idea yet. '+('Wait for their answer on Home, or send hads_stage finish with said if they said yes to you.' if 'idea' in _of(s)['asks']
                                                            else 'Finish the step idea with hads_stage first.')
    return ''


# ---------------------------------------------------------------- the operator, on Home

def ticket(row):
    """What a decision is bound to: exactly the text that was shown."""
    return digest([row['text'], row['at']])


def decide(store, step, seen, go_on, note=''):
    """The operator goes on, or says what is not right yet."""
    from . import notices
    note = note.strip()
    require(go_on or note, 'Say what is not right yet')
    note = _text(note, 2000, 'Your note') if note else ''
    with store.edit({'step': step, 'go_on': bool(go_on)}, 'operator', acquire=True) as s:
        v = _of(s)
        row = v['asks'].get(step)
        require(row and ticket(row) == seen, 'This changed meanwhile. Look at it again')
        if go_on:
            _close(v, step, dict(row, by='user', **({'said': note} if note else {})))
        else:
            v['asks'].pop(step)
        if note:
            v['notes'].append(dict(step=step, text=note, by='user', at=time.time()))
        notices.add(s, 'step', f"{STEPS[step][0]}: the user {'says go on' if go_on else 'is not happy yet'}{'. '+note[:380] if note else ''}"
                    +(' … (all of it in hads_stage {})' if len(note) > 380 else ''))
