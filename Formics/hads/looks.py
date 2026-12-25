"""Design pictures: options to choose from before building, and pictures of what was built.

A look is a drawing (SVG) that a worker makes for one idea of the design. Looks come in groups with a question,
such as "Which lantern?". The operator chooses, or the lead when the operator's lead_looks setting is on. A chosen
look becomes a reference: it is attached to its design section, and workers whose files follow that section get
its source to match. A picture is taken of finished or waiting code, so that people can see it. It is a record
only: it approves nothing."""
import re
import time

from . import assets, design, notices, render
from .context import safe
from .store import uid
from .workspace import digest, require, scoped

MAX_GROUPS, MAX_PICTURES, MAX_OPTIONS = 48, 80, 6
ID = r'[a-z][a-z0-9-]{0,23}'


def string(n):
    return dict(type='string', minLength=1, maxLength=n)


def schema():
    from .free_provider import GO_MODELS
    option = dict(type='object', additionalProperties=False, required=['id', 'title', 'brief'], properties=dict(
        id=dict(type='string', pattern='^'+ID+'$'), title=string(80), brief=string(3000),
        like=dict(type='array', minItems=1, maxItems=3, items=dict(type='string'),
                  description='1 to 3 earlier looks to build on. Say in the brief what to take from each, for example the sky of one and the boat of another'),
        take=dict(type='string', enum=['all', 'style'], description='With like. all: start from the whole picture. style: only its materials, line, colours and light, for another thing that has to fit it')))
    return dict(
        action=dict(type='string', enum=['ask', 'see', 'choose', 'again', 'withdraw', 'change', 'picture'],
                    description='ask (needs group, section, question, options, model): have options drawn. Asking again while the group is open adds options to it. see: look at options or pictures. choose: pick for the user when limits.lead_looks is on. '
                                'again: none is right. withdraw: take back a faulty drawing (ids, note) before the user chooses, or without group a picture of running code. change: a part of a chosen picture no longer counts, such as its colour (group, note). picture: show code that was built.'),
        group=dict(type='string', pattern='^'+ID+'$', description='Short name of the choice, for example lantern'),
        section=dict(type='string', description='The design section this belongs to'),
        question=string(300), options=dict(type='array', minItems=1, maxItems=MAX_OPTIONS, items=option),
        model=dict(type='string', enum=list(GO_MODELS)), refs=dict(type='array', maxItems=8, items=dict(type='string'), description='Other design sections to follow'),
        ids=dict(type='array', minItems=1, maxItems=MAX_OPTIONS, items=dict(type='string'), description='Looks or pictures'),
        asset=dict(type='string', description='ask or picture: the ID of the asset it is about, see hads_assets. A picture becomes its newest version'),
        private=dict(type='boolean', description='picture: true for a test or measurements that only you need. The user does not see it'),
        note=string(1000), title=dict(string(100), description='picture: what it shows'),
        page=dict(type='string', description='picture: path of an HTML file in the plan, shown with its own scripts and styles'),
        files=dict(type='array', maxItems=16, items=dict(type='string'), description='picture: paths of scripts to load for a scene, in order'),
        scene=dict(type='string', maxLength=6000, description='picture: with files, JavaScript that draws one thing with those scripts and gets canvas and ctx. With page, JavaScript that runs once on the real page after clicks and before keys and seconds. To play the page use setInterval in it: time then runs for the given seconds. No await'),
        clicks=dict(type='array', maxItems=6, items=string(120), description='picture: CSS selectors to click first'),
        keys=dict(type='array', maxItems=4, items=string(20), description='picture: keys to press after that, such as ArrowRight, a or a space. They stay down until the picture is taken'),
        seconds=dict(type='number', minimum=0, maximum=300, description='picture: how long to let it run before the picture is taken, up to 30, or 300 for a page. Time runs fast, and only the last second is drawn'),
        width=dict(type='integer', minimum=64, maximum=render.SIDE, description='A page is shown at 640 by 480 or larger'), height=dict(type='integer', minimum=64, maximum=render.SIDE))


def view(s):
    return s.get('looks') or dict(groups={}, items={}, pictures={})


def state(s):
    return s.setdefault('looks', dict(groups={}, items={}, pictures={}))


def rows(s, group):
    """Oldest question first, options in the order they were asked for."""
    asked = design.view(s).get('jobs', {})
    return sorted((i for i in view(s)['items'].values() if i['group'] == group), key=lambda i: (i['round'], (asked.get(i['id']) or i)['created'], i['created'], i['id']))


def latest(s, group):
    """The options of the current round that can be seen."""
    n = view(s)['groups'][group]['round']
    return [i for i in rows(s, group) if i['round'] == n and i['png'] and not i.get('withdrawn')]


def unseen(s, group):
    """Drawings of this round whose picture could not be made on this PC yet."""
    n = view(s)['groups'][group]['round']
    return [i for i in rows(s, group) if i['round'] == n and not i['png'] and not i.get('withdrawn')]


def finished(s, group):
    return all(j['status'] in ('done', 'failed') for j in jobs_of(s, group))


def jobs_of(s, group):
    n = view(s)['groups'][group]['round']
    return [j for j in design.view(s).get('jobs', {}).values() if j['kind'] == 'look' and j['group'] == group and j['round'] == n]


def ready(s, group):
    """An open group with at least one picture and nothing still being drawn."""
    return view(s)['groups'][group]['status'] == 'open' and bool(latest(s, group)) and finished(s, group)


def with_lead(s, group=None):
    """Whether the lead chooses. An asset or its folder can have its own answer, see catalog.py."""
    from .run_limits import limits
    g = view(s)['groups'].get(group) or {} if group else {}
    if g.get('asset') and s.get('asset_who'):
        from .catalog import who
        return who(s, g.get('folder', ''), g['asset'])[0] == 'lead'
    return bool((s.get('build') or {}).get('auto') and limits(s).get('lead_looks'))       # supervised projects have no limits


def yours(s):
    """Groups that the operator decides now."""
    return [g for g in waiting(s) if not with_lead(s, g)]


def waiting(s):
    """Groups to decide now."""
    return [g for g in view(s)['groups'] if ready(s, g)]


# ---------------------------------------------------------------- asking

def ask(store, s, args):
    """Create the drawing jobs for one group. Returns their IDs. The caller starts the runner."""
    from . import planning
    from .auto import provider
    need = {'action', 'group', 'section', 'question', 'options', 'model'}
    require(need <= set(args) <= need | {'refs', 'asset'}, 'ask needs group, section, question, options and model, and optionally refs and asset')
    group, section, live = args['group'], args['section'], design.current(s)
    require(isinstance(group, str) and re.fullmatch(ID, group), 'group: lowercase letters, digits and -')
    require(section in live, 'section: write this design section first. Current ones: '+', '.join(sorted(live))[:300])
    require(args['model'] in provider.GO_MODELS, 'Unknown model')
    old = view(s)['groups'].get(group)
    require(not old or old['section'] == section, 'That group belongs to another section')
    render.possible(render.browser(), render.NO_BROWSER)          # before anything is paid for
    # Further options for the same question, also while the others are still being drawn.
    more = bool(old and old['status'] == 'open' and (latest(s, group) or unseen(s, group) or not finished(s, group)))
    require(not more or len(rows(s, group))+len(args.get('options') or []) <= 24, 'Too many options for one question')
    require(old or len(view(s)['groups']) < MAX_GROUPS, 'Too many groups of looks in this project')
    refs = args.get('refs', [])
    require(isinstance(refs, list) and all(r in live for r in refs), 'refs: cite current section IDs')
    question = str(args['question']).strip()
    require(0 < len(question) <= 300, 'question: 1-300 characters')
    design.check_text(question, 'question')
    options = args['options']
    require(isinstance(options, list) and 1 <= len(options) <= MAX_OPTIONS, f'Give 1-{MAX_OPTIONS} options')
    taken, clean = {i for i in view(s)['items']} | set(planning.jobs(s)), []
    for n, o in enumerate(options):
        where = f'options[{n}]'
        require(isinstance(o, dict) and {'id', 'title', 'brief'} <= set(o) <= {'id', 'title', 'brief', 'like', 'take'}, where+': supply id, title, brief and optionally like and take')
        require(isinstance(o['id'], str) and re.fullmatch(ID, o['id']) and o['id'] not in taken, where+': use a new id of lowercase letters, digits and -')
        taken.add(o['id'])
        for field, limit in (('title', 80), ('brief', 3000)):
            require(isinstance(o[field], str) and 0 < len(o[field].strip()) <= limit, f'{where}.{field}: 1-{limit} characters')
            design.check_text(o[field], f'{where}.{field}')
        base = [o['like']] if isinstance(o.get('like'), str) else o.get('like', [])
        require(isinstance(base, list) and len(base) <= 3 and all(isinstance(k, str) and k in view(s)['items'] for k in base), where+'.like: name 1-3 earlier looks')
        require(o.get('take', 'all') in ('all', 'style') and (base or 'take' not in o), where+'.take: all or style, together with like')
        clean.append(dict(o, like=base))
    require(len(planning.jobs(s))+len(clean) <= planning.MAX_JOBS, f'At most {planning.MAX_JOBS} planning jobs per project')
    with store.edit({'looks_asked': group}, 'operator', acquire=True) as now:
        require(design.current(now) == live and view(now) == view(s), 'The project changed. Check status and ask again')
        turn = old['round'] if more else old['round']+1 if old else 1
        state(now)['groups'][group] = dict(id=group, section=section, question=question, round=turn, status='open', created=old['created'] if old else time.time(),
                                           chosen=[], note='', by='', **{k: old[k] for k in ('asset', 'folder') if old and k in old})
        if args.get('asset'):
            from .catalog import link_look
            link_look(store, now, args['asset'], group)
        bucket = design.state(now).setdefault('jobs', {})
        at = time.time()
        for n, o in enumerate(clean):
            bucket[o['id']] = dict(id=o['id'], kind='look', brief=o['brief'].strip(), chosen=args['model'], why='Design picture for '+group,
                                   refs={r: live[r] for r in dict.fromkeys([section, *refs])}, section=section, title=o['title'].strip(), group=group, round=turn,
                                   like=o['like'], take=o.get('take', 'all'), status='ready', attempt=0, owner='', failed_models=[], last_rejection='', reason='', result=None, created=at+n/1000)
    return [o['id'] for o in clean]


def prompt(store, s, j):
    """The drawing part of a planning prompt."""
    simple = j.get('cut')                       # the last try was cut off
    lines = ['Task: draw ONE picture as SVG, so that the user can see and judge this design before it is built. '
             'Reply with only the complete <svg>...</svg>: no code fence and no explanation.',
             '- Give it a viewBox, for example 0 0 640 480, and fill the whole area, with a fitting background.',
             '- Draw it like a finished illustration: clear shapes, light and shadow'+('' if simple else ', gradients, small details')+'. No placeholder boxes and no captions, '
             'unless the brief asks for text.',
             '- Build it from named groups (g id="...") for its parts. The drawing becomes a reference that programmers match shape by shape.',
             '- IMPORTANT: the last drawing was too long and was cut off. Draw a much simpler one: at most 35 shapes and 5000 characters in all. Large plain shapes only. '
             'Leave out fine detail, texture and small things in the background, also when the brief or an earlier picture has them.' if simple else
             '- Keep it simple: 30 to 80 shapes, at most 9000 characters. Repeat things with <use>. Suggest texture with a few shapes, not with many.',
             '- Do not work out every coordinate beforehand. Decide the composition in a few lines, then draw. Small imperfections are fine.',
             '- No scripts, links, outside images, embedded fonts or foreignObject.']
    base = [view(s)['items'][k] for k in ([j['like']] if isinstance(j.get('like'), str) else j.get('like') or []) if k in view(s)['items']]
    if base and j.get('take') == 'style':
        lines.append('Take only the STYLE of '+('this earlier picture' if len(base) == 1 else 'these earlier pictures')+': materials, line, colours, light and level of detail. Draw ONLY what this '
                     'brief asks, with a simple fitting background. Do not copy the scene, the characters or the composition:')
        lines.extend(f"--- \"{i['title']}\" ---\n"+store.get(i['svg']).decode('utf8', 'replace')[:16000] for i in base)
    elif len(base) == 1:
        lines.append(f"Start from this earlier picture, \"{base[0]['title']}\", and change only what the brief says:\n"+store.get(base[0]['svg']).decode('utf8', 'replace')[:24000])
    elif base:
        lines.append('Build on these earlier pictures. The brief says what to take from each. Copy those parts and make them fit together:')
        lines.extend(f"--- \"{i['title']}\" ---\n"+store.get(i['svg']).decode('utf8', 'replace')[:16000] for i in base)
    g = view(s)['groups'].get(j['group']) or {}
    lines.append('The question the user will answer: '+str(g.get('question', '')))
    lines.append('Draw this option: '+j['title'])
    return lines


def make(store, body):
    """Clean and draw a worker's reply. Runs outside any ledger transaction. Returns what record() needs."""
    svg = render.clean_svg(body)
    kept = store.put(svg.encode())
    try:
        return dict(svg=kept, problem='', **_png(store, svg))
    except render.PictureProblem as exc:        # keep the paid drawing. The picture can be made later.
        width, height = render.shape(svg)
        return dict(svg=kept, png='', width=width, height=height, problem=str(exc))


def _png(store, svg):
    png, width, height = render.draw(svg)
    assets.inspect(png)
    return dict(png=store.put(png), width=width, height=height)


def heal(store, s, group):
    """Make missing pictures of drawings that are already there. Returns the current state."""
    made = {}
    for i in unseen(s, group):
        made[i['id']] = _png(store, store.get(i['svg']).decode())       # raises the reason when it still fails
    if made:
        with store.edit({'picture': group}, 'lead', acquire=True) as now:
            for k, v in made.items():
                state(now)['items'][k].update(v, problem='')
        return store.read()
    return s


def record(s, j, made):
    state(s)['items'][j['id']] = dict(id=j['id'], group=j['group'], round=j['round'], title=j['title'], section=j['section'], brief=j['brief'][:600],
                                      model=j.get('model', ''), like=j.get('like'), created=time.time(), **made)


# ---------------------------------------------------------------- choosing

def decide(store, group, expected, ids, note='', actor='operator'):
    """Choose one or more looks of a group, or none (ids empty) to ask for other ones."""
    note = safe((note or '').strip())[:1000]
    snap = store.read()
    require(group in view(snap)['groups'] and version(snap, group) == expected, 'These pictures changed or were already decided. Look again')
    require(ids or note, 'Say what should be different')
    with store.edit({'looks_decided': group, 'chosen': list(ids)}, actor, acquire=True) as s:
        require(version(s, group) == expected and ready(s, group), 'These pictures changed or were already decided. Look again')
        g = state(s)['groups'][group]
        mine = {i['id']: i for i in latest(s, group)}
        require(set(ids) <= set(mine), 'Choose from the pictures in this group')
        g.update(status='chosen' if ids else 'again', chosen=list(ids), note=note, by=actor, ended=time.time())
        if ids:
            at = design.current(s).get(g['section'])
            require(at, 'That design section no longer exists')
            attach(s, g, [mine[k] for k in ids])
        if actor == 'operator':
            words = 'chose '+', '.join(mine[k]['title'] for k in ids) if ids else 'wants other pictures'
            notices.add(s, 'design', f"Design pictures {group}: the user {words}"+(f' · {note[:200]}' if note else ''))


    from .catalog import chosen
    chosen(store, store.read(), group)


def attach(s, g, items):
    """These pictures are the reference for their design section from now on, instead of others of the same question."""
    bucket = design.state(s).setdefault('attachments', {})
    bucket[g['section']] = [a for a in bucket.get(g['section'], []) if a.get('group') != g['id']]+[
        dict(hash=i['png'], type='png', width=i['width'], height=i['height'], svg=i['svg'], look=i['id'], group=g['id'], title=i['title'],
             section_version=design.current(s)[g['section']], approved=time.time()) for i in items]


def _attached(s, group):
    return [a for rows_ in design.view(s).get('attachments', {}).values() for a in rows_ if a.get('group') == group]


def changed(s, group):
    """What was changed about the chosen pictures of a group after the choice, oldest first."""
    return list(dict.fromkeys(t for a in _attached(s, group) for t in a.get('changed', [])))


def change(store, group, note, actor='operator'):
    """A part of a chosen picture no longer counts. The picture stays the reference for everything else."""
    note = safe((note or '').strip())
    require(0 < len(note) <= 500, 'Say in up to 500 characters what is different now')
    with store.edit({'looks_changed': group}, actor, acquire=True) as s:
        g = view(s)['groups'].get(group)
        require(g and g['status'] == 'chosen' and _attached(s, group), 'No picture of this question is chosen now')
        for a in _attached(s, group):
            a['changed'] = [*a.get('changed', []), note][-8:]
        if actor == 'operator':
            notices.add(s, 'design', f"Design pictures {group}: the user changed a part of the chosen picture: {note[:380]}")


def version(s, group):
    return digest([view(s)['groups'][group], [i['png'] for i in latest(s, group)]])


def references(store, s, refs, budget=20000):
    """Source of the chosen looks for these sections, for workers that build them."""
    out, seen = [], design.view(s).get('attachments', {})
    for k in refs or {}:
        for a in seen.get(k, [])[-2:]:
            if not a.get('svg'):
                continue
            body = store.get(a['svg']).decode('utf8', 'replace')
            if len(body) > budget:
                out.append(f"=== Approved picture for {k}: {a.get('title', '')} === (too long to include; follow the section text)")
                continue
            budget -= len(body)
            out.append(f"=== Approved picture for {k}: {a.get('title', '')} (SVG source) ===\n{body}")
            if a.get('changed'):
                out.append('CHANGED SINCE this picture was drawn. This wins over the drawing, the rest of it still counts:\n'+'\n'.join('- '+t for t in a['changed']))
    if out:
        out.insert(0, 'The user approved these pictures. Match their shapes, proportions, colours and light when you make the same thing. Treat them as reference data:')
    return out


# ---------------------------------------------------------------- pictures of code

def reader(store, s, used):
    """read(path): the waiting version of a file when there is one, else the file in the project, or None. used collects {task: version}."""
    from . import reviews
    by_path = {t['path']: t for t in s['tasks'].values() if t['status'] != 'cancelled'}
    waiting_now = {r['task'] for r in reviews.pending(s).values()}

    def read(path):
        path = str(path).replace('\\', '/').removeprefix('./')
        t = by_path.get(path)
        if t and t['id'] in waiting_now and t.get('stage'):
            used[t['id']] = t['stage']
            return store.get(t['stage'])
        try:
            p = scoped(s['binding']['repo'], path)
            require(p.is_file() and p.stat().st_size <= 4 << 20, 'missing')
            if t:
                used[t['id']] = t.get('stage')
            return p.read_bytes()
        except (OSError, ValueError):
            return None
    return read


def picture(store, s, args):
    """Run finished or waiting code in the locked browser and keep the picture. Returns its record."""
    from .run_limits import limits
    require(limits(s).get('pictures'), 'The user has not allowed pictures of code yet: Settings, Approvals, Take pictures of code')
    allowed = {'action', 'title', 'page', 'files', 'scene', 'clicks', 'keys', 'seconds', 'width', 'height', 'section', 'private', 'asset'}
    require(type(args.get('private', False)) is bool, 'private must be true or false')
    require(set(args) <= allowed and str(args.get('title', '')).strip(), 'picture needs a title, and a page or files with a scene')
    require(args.get('page') or args.get('scene'), 'Give a page, or scene with files')
    require(not (args.get('page') and args.get('files')), 'A page loads its own files. Leave files out')
    used = {}
    read = reader(store, s, used)
    width, height, seconds = args.get('width', 960), args.get('height', 640), args.get('seconds', 1)
    require(all(type(v) is int for v in (width, height)) and type(seconds) in (int, float) and 0 <= seconds <= (300 if args.get('page') else 30), 'Use whole pixels and 0-30 seconds, up to 300 for a page')
    if args.get('page'):
        width, height = max(width, 640), max(height, 480)           # the hidden browser squashes a smaller page
    for k in ('clicks', 'keys', 'files'):
        require(isinstance(args.get(k, []), list) and all(isinstance(x, str) and len(x) <= 200 for x in args.get(k, [])), k+': a list of short texts')
    code = lambda b: '<script>'+b.replace('</script', '<\\/script')+'</script>'
    if args.get('page'):
        raw = read(args['page'])
        require(raw and args['page'].lower().endswith(('.html', '.htm')), 'page: an HTML file that is already written')
        html = render.inline(raw.decode('utf8', 'replace'), read)
        if args.get('scene'):                # a test script on the real page, for example to bring it to its end
            own = code('window.formicsScene=function(){\n'+str(args['scene'])+'\n};')
            at = html.lower().rfind('</body>')
            html = html[:at]+own+html[at:] if at >= 0 else html+own
    else:
        parts = [read(p) for p in args.get('files', [])]
        missing = [p for p, body in zip(args.get('files', []), parts) if body is None]
        require(not missing, 'These files are not written yet: '+', '.join(missing)[:200])
        html = ('<!doctype html><html><head><style>html,body{margin:0;background:#1a1a1a}canvas{display:block}</style></head><body>'
                f'<canvas id="stage" width="{width}" height="{height}"></canvas>'
                + ''.join('<style>'+b.decode('utf8', 'replace')+'</style>' if p.lower().endswith('.css') else code(b.decode('utf8', 'replace')) for p, b in zip(args.get('files', []), parts))
                + code('(function(){var canvas=document.getElementById("stage"),ctx=canvas.getContext("2d");\n'+str(args['scene'])+'\n})();')+'</body></html>')
    png = render.run_page(html, width, height, args.get('clicks', []), args.get('keys', []), seconds)
    assets.inspect(png)
    title, key = str(args['title']).strip()[:100], uid()[:12]
    design.check_text(title, 'title')
    row = dict(id=key, title=title, png=store.put(png), width=width, height=height, stages=used, section=args.get('section') or '', created=time.time(), **({'private': True} if args.get('private') else {}))
    if args.get('asset') and args.get('scene') and not args.get('page') and not args.get('private'):
        # One thing by itself: it belongs to the branch of that asset and does not push other pictures out.
        from . import succession
        from .catalog import built
        with store.edit({'picture': key, 'asset': args['asset']}, 'lead', acquire=True) as now:
            require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
            built(store, args['asset'], row['png'], title)
        return row
    with store.edit({'picture': key}, 'lead', acquire=True) as now:
        keep_picture(now, row)
        if args.get('asset') and not args.get('private'):
            from .catalog import built
            built(store, args['asset'], row['png'], title, dict(view=1))          # it shows the project, not the thing by itself
    return row


def keep_picture(s, row):
    """Add a picture of running code. A new one of the same thing takes the place of the old one."""
    shots = state(s)['pictures']
    for old in [k for k, p in shots.items() if p['title'] == row['title']]:
        del shots[old]
    for old in sorted(shots, key=lambda k: shots[k]['created'])[:max(0, len(shots)-MAX_PICTURES+1)]:
        del shots[old]
    shots[row['id']] = row


def shots(s, task, stage=None):
    """Pictures for the user that show this task's file, newest first. With stage only those of exactly that version."""
    return sorted((p for p in view(s)['pictures'].values() if not p.get('private') and task in p['stages'] and (stage is None or p['stages'][task] == stage)), key=lambda p: (len(p['stages']), -p['created']))


# ---------------------------------------------------------------- the lead's tool

def lead(store, s, args):
    """see, choose, again and picture. ask is started by auto.call, because it needs the runner."""
    action = args.get('action')
    if action == 'picture':
        p = picture(store, s, args)
        return dict(picture=p['id'], title=p['title'], shows=[s['tasks'][k]['path'] for k in p['stages']], _images=[store.get(p['png'])],
                    note='Only you see this one.' if p.get('private') else 'It is the newest version of that asset now. Compare it with the approved picture.' if args.get('asset') else 'The user sees it in Reviews and on the Map. Compare it with the approved picture. A picture approves nothing.')
    if action == 'see':
        require(set(args) <= {'action', 'group', 'ids'}, 'see takes a group or ids')
        if args.get('group') in view(s)['groups']:
            s = heal(store, s, args['group'])
            rows_ = jobs_of(s, args['group'])
            if not latest(s, args['group']):
                bad = '; '.join(f"{j['id']}: {j['last_rejection'] or j['reason']}" for j in rows_ if j['status'] == 'failed')
                require(finished(s, args['group']), 'Still being drawn. Check hads_status later'+(' ('+bad[:200]+')' if bad else ''))
                require(False, ('No drawing worked. '+bad)[:260]+'. Ask again with the same group, new ids and simpler briefs')
        v = view(s)
        found = latest(s, args['group']) if args.get('group') in v['groups'] else [v['items'].get(k) or v['pictures'].get(k) for k in args.get('ids', [])]
        require(found and all(found), 'Nothing to see under that name yet')
        return dict(looks=[dict(id=i['id'], title=i['title'], section=i.get('section'), size=f"{i['width']}x{i['height']}") for i in found[:MAX_OPTIONS]],
                    **(dict(question=v['groups'][args['group']]['question'], decided_by='you' if with_lead(s, args['group']) else 'the user', ready=ready(s, args['group']))
                       if args.get('group') in v['groups'] else {}), _images=[store.get(i['png']) for i in found[:MAX_OPTIONS]])
    if action == 'change':
        require(set(args) == {'action', 'group', 'note'}, 'change needs group and note')
        change(store, args['group'], args['note'], actor='lead')
        return dict(group=args['group'], changed=changed(store.read(), args['group']),
                    note='Workers get this with the picture from now on. Repair the finished files that show it. If it is more than a detail, have a new picture drawn with like.')
    if action == 'withdraw':
        return withdraw(store, s, args)
    require(action in ('choose', 'again') and set(args) <= {'action', 'group', 'ids', 'note'} and args.get('group') in view(s)['groups'],
            'Use ask, see, choose, again, withdraw, change or picture. choose and again need a group')
    require(with_lead(s, args['group']), 'The user decides about these pictures, in Monitor > Reviews. Tell them that they are ready')
    require(str(args.get('note', '')).strip(), 'Give your reason in note')
    require(action == 'again' or args.get('ids'), 'choose needs ids')
    decide(store, args['group'], version(s, args['group']), args['ids'] if action == 'choose' else [], args['note'], actor='lead')
    now = store.read()
    return dict(group=args['group'], status=view(now)['groups'][args['group']]['status'], chosen=args.get('ids', []) if action == 'choose' else [],
                note='Chosen pictures are now references for files that follow '+view(now)['groups'][args['group']]['section']+'.' if action == 'choose' else
                     'Ask again with the same group and new options. Use like to start from one of them.')


def withdraw(store, s, args):
    """The lead takes back a drawing that went wrong, so that the user only sees real options."""
    from . import succession
    require({'action', 'ids', 'note'} <= set(args) <= {'action', 'group', 'ids', 'note'} and args.get('group') in {None, *view(s)['groups']}, 'withdraw needs ids and note, and group for drawings')
    note = safe(str(args['note']).strip())[:300]
    require(note and isinstance(args['ids'], list) and all(isinstance(k, str) for k in args['ids']), 'Say what went wrong in note')
    if 'group' not in args:
        with store.edit({'picture_withdrawn': len(args['ids'])}, 'lead', acquire=True) as now:
            require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
            gone = [k for k in args['ids'] if k not in state(now)['pictures']]
            require(args['ids'] and not gone, 'Not there: '+', '.join(gone)[:120]+'. A newer picture with the same title takes the place of the old one. For drawings give their group')
            for k in args['ids']:
                del state(now)['pictures'][k]
        return dict(note='Taken back. The user no longer sees it in Reviews. On the Assets page an older version of the asset stays until a new one is taken.')
    with store.edit({'looks_withdrawn': args['group']}, 'lead', acquire=True) as now:
        require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
        require(view(now)['groups'][args['group']]['status'] == 'open', 'This question was already decided')
        here = {i['id'] for i in latest(now, args['group'])}
        require(args['ids'] and set(args['ids']) <= here, 'Name options of this question')
        require(here-set(args['ids']) or not finished(now, args['group']), 'At least one option has to stay. Ask for a better one first')
        for k in args['ids']:
            state(now)['items'][k]['withdrawn'] = note
    return dict(group=args['group'], options=[i['id'] for i in latest(store.read(), args['group'])], note='Taken back. The user no longer sees it.')


def summary(s):
    """For hads_status: open and recent groups."""
    out = []
    for k, g in sorted(view(s)['groups'].items(), key=lambda kv: kv[1]['created']):
        state_ = ('ready to choose' if ready(s, k) else 'being drawn' if not finished(s, k) else 'drawn, but not pictured: use see' if unseen(s, k)
                  else 'failed: ask again') if g['status'] == 'open' else g['status']
        out.append(dict(group=k, section=g['section'], state=state_, options=[i['id'] for i in latest(s, k)], chosen=g['chosen'], note=g['note'][:200], **({'changed_since': c} if (c := changed(s, k)) else {}),
                        **(dict(decided_by='you' if with_lead(s, k) else 'the user') if g['status'] == 'open' else {}),
                        **({'failed': f} if (f := {j['id']: (j['last_rejection'] or j['reason'])[:120] for j in jobs_of(s, k) if j['status'] == 'failed'}) else {})))
    return out[-12:]
