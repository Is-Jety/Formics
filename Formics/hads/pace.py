"""How long work takes: what runs now, for how long, and how long the same kind of work usually took in this project."""
import time
from statistics import median

KINDS = ('Files', 'Design pictures', 'Research', 'Media', 'Questions')


def kind(s, u):
    if u.get('job'):
        from .planning import jobs
        return 'Design pictures' if (jobs(s).get(u['job']) or {}).get('kind') == 'look' else 'Research'
    return 'Media' if str(u.get('engine', '')).startswith('tool:') else 'Questions' if u.get('question') or u.get('review_id') else 'Files'


def name(s, u):
    """What a request is for, in words the user knows."""
    if u.get('job'):
        from .planning import jobs
        j = jobs(s).get(u['job']) or {}
        return str(j.get('title') or j.get('brief') or u['job'])[:60]
    t = (s.get('tasks') or {}).get(u.get('task')) or {}
    return str(t.get('path') or u.get('task') or 'Request').rsplit('/', 1)[-1][:60]


def took(u):
    """Seconds one finished request took, or None."""
    return u['ended']-u['started'] if u.get('ended') and u.get('started') else None


def words(seconds):
    m = int(seconds//60)
    return 'under a minute' if m < 1 else f'{m} min' if m < 60 else f'{m//60} h {m%60} min'


def usual(s, which):
    """The middle duration of finished work of this kind here. None until three are known."""
    done = [took(u) for u in s['usage'].values() if u['state'] == 'settled' and took(u) and kind(s, u) == which]
    return median(done) if len(done) >= 3 else None


def running(s, now=None):
    """[dict(call, kind, name, seconds, usual, slow)], longest first. Empty when no runner is alive."""
    now = now or time.time()
    if not s.get('owner') or s.get('lease', 0) < now:
        return []
    out, normal = [], {}
    for k, u in s['usage'].items():
        if u['state'] == 'reserved' and u.get('started') and u.get('generation', s.get('generation')) == s.get('generation'):
            which = kind(s, u)
            if which not in normal:
                normal[which] = usual(s, which)
            secs = max(0, now-u['started'])
            out.append(dict(call=k, task=u.get('task'), kind=which, name=name(s, u), seconds=secs, usual=normal[which],
                            slow=bool(normal[which]) and secs > 2*normal[which]+60))
    return sorted(out, key=lambda r: (KINDS.index(r['kind']), -r['seconds']))


def line(r):
    text = f"{r['name']}: {words(r['seconds'])}"
    return text+(', longer than usual' if r['slow'] else f", usually {words(r['usual'])}" if r['usual'] else '')


def summary(s):
    """For the lead, in seconds."""
    return [dict(kind=r['kind'], what=r['name'], seconds=round(r['seconds']), **({'usual_seconds': round(r['usual'])} if r['usual'] else {})) for r in running(s)]


def signal(s):
    """Changes when something may need the lead or the user: the run ended, or a review, question, picture or request came in."""
    from . import attention, looks, reviews, sounds
    run = s['build']['auto']['run']
    return (run['state'] in ('starting', 'running'), sorted(reviews.pending(s)), sorted((x['kind'], str(x['id'])) for x in attention.routed(s)),
            sorted(attention.counts(s).items()), sorted(looks.waiting(s)), sorted(sounds.waiting(s)), sum(t['status'] == 'failed' for t in s['tasks'].values()))


def wait(store, seconds):
    """Return as soon as something needs attention, or after the given time."""
    end, first = time.time()+seconds, None
    while True:
        s = store.read()
        now = signal(s)
        first = first or now
        if now != first or not now[0] or time.time() >= end:
            return s
        time.sleep(min(2, max(.05, end-time.time())))
