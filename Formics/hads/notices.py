"""Operator decisions the lead should know about. 3.20.0.

Each operator transaction that changes what the lead may rely on appends one short notice inside the
same transaction, so a rolled-back decision leaves no notice. hads_status shows notices newer than the
current lead's last acknowledged cursor. hads_notices_seen {"cursor": n} acknowledges: a lead write
that only moves that pointer. Notices are not instructions to the lead's models; they quote no user text beyond
an operator's own short note."""
import time

KEEP = 60
SHOW = 12
ROOM = 480


def add(s, kind, text):
    rows = s.setdefault('user_decisions', [])   # s['notices'] belongs to the legacy scheduler
    text = str(text)
    if len(text) > ROOM:
        text = text[:ROOM].rsplit(' ', 1)[0]+' …'          # never in the middle of a word
    rows.append(dict(cursor=s['cursor'] + 1, at=time.time(), kind=kind, text=text))
    if len(rows) > KEEP:
        s['user_decisions_evicted_through'] = rows[-KEEP-1]['cursor']
        del rows[:-KEEP]


def _seen(s):
    """Acknowledged cursor for the current lead epoch. A replacement lead starts from zero."""
    from . import succession
    mark = s.get('user_decisions_seen') or {}
    return mark.get('cursor', 0) if mark.get('epoch') == succession.epoch(s) else 0


def unseen(s):
    seen = _seen(s)
    rows = [n for n in s.get('user_decisions', []) if n['cursor'] > seen]
    # A cursor represents a whole transaction. Never acknowledge a partial group.
    end = min(SHOW, len(rows))
    if end and end < len(rows) and rows[end-1]['cursor'] == rows[end]['cursor']:
        boundary = rows[end]['cursor']
        while end and rows[end-1]['cursor'] == boundary:
            end -= 1
        if not end:
            while end < len(rows) and rows[end]['cursor'] == boundary:
                end += 1
    page = rows[:end]
    gap = s.get('user_decisions_evicted_through', 0) > seen
    return dict(unseen=len(rows), notices=page, seen_through=seen, remaining=len(rows)-end,
                history_gap=gap, recovery=('Older notices expired. Check project records before planning.' if gap else None),
                acknowledge=('After acting on these, call hads_notices_seen {"cursor": %d}.' % page[-1]['cursor'])
                if rows else None)


def acknowledge(store, s, cursor):
    from . import succession
    from .workspace import require
    require(type(cursor) is int and 0 < cursor <= s['cursor'], 'Use a cursor from notices')
    with store.edit({'user_decisions_seen': cursor}, 'lead', acquire=True) as now:
        require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
        if cursor > _seen(now):
            require(any(n['cursor'] == cursor for n in unseen(now)['notices']),
                    'Read the oldest unseen page in hads_status before acknowledging this cursor')
        now['user_decisions_seen'] = dict(epoch=succession.epoch(now), cursor=max(_seen(now), cursor))
    return unseen(store.read())
