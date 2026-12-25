"""Kinds of work side by side: looks, mechanics, sound and so on, each with its own progress. Read only.

A file belongs to its department when it has one, else to the kind of design sections it mostly builds
(MECH-JUMP is Mechanics, ART-BOAT is Looks). Design pictures belong to Looks."""
from collections import Counter

from . import looks, pace, planning, reviews
from .adopt import untouched

KINDS = {'MECH': 'Mechanics', 'GAME': 'Mechanics', 'RULES': 'Mechanics', 'ART': 'Looks', 'STYLE': 'Looks', 'LOOK': 'Looks', 'VISUAL': 'Looks', 'SOUND': 'Sound', 'AUDIO': 'Sound',
         'MUSIC': 'Sound', 'UI': 'Screens', 'HUD': 'Screens', 'MENU': 'Screens', 'SCREEN': 'Screens', 'LEVEL': 'World', 'MAP': 'World', 'WORLD': 'World', 'STORY': 'Story',
         'TECH': 'Technical', 'DATA': 'Technical', 'SAVE': 'Technical', 'ENGINE': 'Technical'}
OTHER, ORDER = 'Other files', ('Looks', 'Mechanics', 'Screens', 'World', 'Story', 'Sound', 'Technical')


def finder(s):
    """A function that gives the track of a file."""
    tasks = s['tasks']
    users = Counter(k for t in tasks.values() if t['status'] != 'cancelled' for k in t.get('refs') or {})

    def of(t):
        top, seen = t, set()
        while top['id'] not in seen:
            seen.add(top['id'])
            if top.get('department'):
                return top['department']['name']
            top = tasks.get(top.get('parent')) or top
        if t['path'].lower().endswith(('.html', '.htm', '.css')):
            return 'Screens'        # pages and their styles, whatever else they mention
        score = Counter()
        for k in t.get('refs') or {}:
            kind = KINDS.get(k.split('-')[0])
            if kind:                # a section that many files follow says little about one of them. A story says what, not how.
                score[kind] += (.5 if kind == 'Story' else 1)/max(1, users[k])
        if score['Looks']:
            return 'Looks'          # it has to match the art, whatever it also shows
        return max(ORDER, key=lambda k: score[k]) if +score else OTHER
    return of


def rows(s):
    """[dict(name, done, total, you, lead, stuck, pictures, running)] for every track that has work."""
    out, of = {}, finder(s)

    def track(name):
        return out.setdefault(name, dict(name=name, done=0, total=0, you=0, lead=0, stuck=0, pictures=0, running=[]))
    waits = {r['task']: 'lead' if r.get('delegated') else 'you' for r in reviews.pending(s).values()}
    where = {}
    for k, t in s['tasks'].items():
        if t['status'] == 'cancelled' or untouched(t):
            continue
        where[k] = of(t)
        r = track(where[k])
        r['total'] += 1
        r['done'] += t['status'] == 'verified'
        if k in waits:
            r[waits[k]] += 1
        elif t['status'] in ('failed', 'blocked'):
            r['stuck'] += 1
    for j in planning.jobs(s).values():
        if j['kind'] == 'look' and j['status'] in ('ready', 'running'):
            track('Looks')['pictures'] += 1
    for g in looks.waiting(s):
        track('Looks')['lead' if looks.with_lead(s, g) else 'you'] += 1
    for r in pace.running(s):
        track('Looks' if r['kind'] == 'Design pictures' else where.get(r['task'], r['kind'] if r['kind'] != 'Files' else OTHER))['running'].append(r)
    place = {n: i for i, n in enumerate(ORDER)}
    return sorted(out.values(), key=lambda r: (r['name'] == OTHER, place.get(r['name'], len(ORDER)), r['name']))


def words(r):
    """(short state, what runs now) of one track."""
    state = [f"{r['done']} of {r['total']} done"] if r['total'] else []
    if r['pictures']:
        state.append(f"{r['pictures']} picture{'s' if r['pictures'] > 1 else ''} to draw")
    if r['you']:
        state.append(f"{r['you']} for you")
    if r['lead']:
        state.append(f"{r['lead']} with the lead")
    if r['stuck']:
        state.append(f"{r['stuck']} stuck")
    now = [pace.line(x) for x in r['running'][:2]]
    return ', '.join(state), '   ·   '.join(now)+(f"   and {len(r['running'])-2} more" if len(r['running']) > 2 else '')


def summary(s):
    """For the lead."""
    return {r['name']: ', '.join(x for x in (words(r)[0], f"{len(r['running'])} running" if r['running'] else '') if x) for r in rows(s)}
