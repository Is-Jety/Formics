"""Files go on while the one they use still waits for the lead's review.

Without this, five files that build on each other are made one by one, each waiting for a review. Here a file may start from the
version that is in review. Nothing unfinished gets into the project by that: a file can only be approved after the files it uses.
If one of them comes back in another version, the review of the next file says so and shows what is different, and the lead decides
whether it still fits. Only reviews of the lead count, at most two steps ahead, and only for files the lead reviews itself."""
import difflib
import re
from pathlib import Path

from . import reviews
from .run_limits import limits

STEPS = 2
OUTSIDE = re.compile(r'\s*(?:(?:pub|export|static|async|default|public)\s+)*(?:func|def|function|fn|class|class_name|extends|signal|enum|const|var|let|interface|struct|type|@export|import|preload)\b')
SHOWN = 5000


def _in_review(s):
    from .review_policy import manager
    usage = s['usage']
    def with_manager(r):
        """A manager answers within the run, so its own file and the others can wait for that."""
        call = usage.get(r.get('review_call'))
        return bool(manager(s, s['tasks'][r['task']])) and (call is None or call['state'] == 'reserved')
    return {r['task'] for r in reviews.pending(s).values() if r.get('delegated') and not r.get('repair') and r['task'] in s['tasks'] and not with_manager(r)}


def _steps(s, key, waiting, seen=()):
    """0: finished. 1 or more: in review, that many steps ahead of what is finished. None: not there yet."""
    t = s['tasks'][key]
    if t['status'] == 'verified':
        return 0
    if key not in waiting or t['status'] != 'blocked' or not t.get('stage') or key in seen or len(seen) >= STEPS:
        return None
    below = [_steps(s, k, waiting, (*seen, key)) for k in (*t['deps'], *t['children'])]
    return None if None in below else 1+max(below, default=0)


def usable(s, t):
    """Whether everything this file uses is there: finished, or good enough to go on with."""
    rows = [*t['deps'], *t['children']]
    if all(s['tasks'][k]['status'] == 'verified' for k in rows):
        return True
    from . import profiles
    from .review_policy import CODE, PAGES
    mine = CODE if profiles.current(s)['visual'] else CODE | PAGES          # as in review_policy.eligible
    if not limits(s).get('go_ahead') or not limits(s).get('lead_reviews') or t.get('engine', 'opencode-go') != 'opencode-go' or Path(t['path']).suffix.lower() not in mine:
        return False
    waiting = _in_review(s)
    found = [_steps(s, k, waiting) for k in rows]
    return None not in found and max(found) <= STEPS


def built_on(s, t):
    """{task: version} of the files in review that a request starts from."""
    return {k: s['tasks'][k]['stage'] for k in (*t['deps'], *t['children']) if s['tasks'][k]['status'] == 'blocked' and s['tasks'][k].get('stage')}


def missing(s, t):
    """Why this file can not be approved yet, or ''."""
    first = [x for k in t.get('built_on') or {} if (x := s['tasks'][k])['status'] != 'verified' and k in (*t.get('deps', ()), *t.get('children', ()))]
    if not first:
        return ''
    gone = [x['path'] for x in first if x['status'] in ('failed', 'cancelled')]
    if gone:
        return f"{t['path']} uses {', '.join(gone)}, which is not in the project. Repair that with hads_amend, or decline this file"
    return f"{t['path']} uses {', '.join(x['path'] for x in first)}. Decide about that first"


def changed(store, s, t):
    """[dict(path, diff)] for files that have another version now than the one this file was made for."""
    out = []
    for k, old in (t.get('built_on') or {}).items():
        x = s['tasks'].get(k)
        new = x and x.get('stage')
        if not new or new == old:
            continue
        a, b = (store.get(h).decode('utf8', 'replace').splitlines() for h in (old, new))
        text = '\n'.join(difflib.unified_diff(a, b, 'the version it was made for', 'the version now', lineterm='', n=1))
        # Names, parameters, signals and fixed values are what another file can depend on.
        if not any(OUTSIDE.match(l) for l in {*a} ^ {*b}):
            out.append(dict(path=x['path'], note='Only the inside of its functions changed. The names and values this file can use are the same.'))
            continue
        out.append(dict(path=x['path'], diff=text[:SHOWN]+('\n... (shortened)' if len(text) > SHOWN else '')))
    return out
