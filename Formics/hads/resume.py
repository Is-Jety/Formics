"""After an operator decision, optionally resume the run (auto_resume limit, default off). 3.21.0.

Decorates the operator decision functions. The decision commits first; the resume attempt can only
start a run through the same gates as hads_run (auto.start_check) and never raises into the caller.
The last outcome is kept in LAST until the Monitor shows it with outcome().

A committed decision also records one idempotent follow-up intent (followup.py)
tied to the decision and the current plan/run identity before the gates run, and the recorded
outcome settles that intent in the same transaction as the receipt. complete() accepts only_if so
an explicit receipts.recheck() can reject a receipt that was already confirmed in the meantime."""
import functools
import time
from contextvars import ContextVar
from .store import uid

_pending = ContextVar('decision',default=None)


def stamp(s,body):
    # Invoked within the committing transaction. A crash before the second
    # transaction leaves an explicit pending outcome rather than a lost click.
    record=_pending.get()
    if not record or record.get('seq') or not isinstance(body,dict):
        return
    target=next((str(body[k])[:40] for k in ('review','amendment_decision','question_operator','capability_decision',
                 'design_decision','asset_review','media_decision') if k in body),'')
    record.update(seq=s['cursor']+1, outcome='Resume not yet confirmed',target=target,at=time.time(),
                  decision=body.get('decision',body.get('choice',body.get('action','saved'))))
    body['decision_id']=record['id']
    receipts=s.setdefault('decision_receipts',[])
    receipts.append(dict(record))
    del receipts[:-20]


def complete(store,record,outcome,*,only_if=None):
    """Record the resume outcome on the receipt and as a committed event, and settle its follow-up
    intent in the same transaction. With only_if, the receipt must still carry one of those
    outcome values or the whole edit is rejected (the explicit recheck path)."""
    if not record.get('seq'):
        return False
    outcome=str(outcome)
    event=dict(resume_receipt=record['id'],decision_seq=record['seq'])
    with store.edit(event,'operator',acquire=True) as state:
        run=state.get('build',{}).get('auto',{}).get('run',{})
        event['outcome']=outcome[:200]
        if outcome=='started':
            event['run_id']=run.get('run_id')
        allowed = only_if if isinstance(only_if,(tuple,list,set)) else ((only_if,) if only_if is not None else None)
        found=False
        for row in state.get('decision_receipts',[]):
            if row['id']==record['id']:
                found=True
                if allowed is not None and row.get('outcome') not in allowed:
                    raise ValueError('Resume receipt already confirmed. Refresh and review again')
                row.update(outcome=event['outcome'],run_id=event.get('run_id'))
                break
        if not found and allowed is not None:
            raise ValueError('Resume receipt expired. Refresh and review again')
        from . import followup
        followup.settle(state,record['id'],event['outcome'],event.get('run_id'))
    return True

LAST = {}
by_lead = ContextVar('by_lead', default=False)      # the decision was the lead's own, so it is no news for the lead


def after(kind):
    def wrap(fn):
        @functools.wraps(fn)
        def inner(store, *args, **kwargs):
            record=dict(id=uid()[:12],kind=kind)
            token=_pending.set(record)
            try:
                out = fn(store, *args, **kwargs)
            finally:
                _pending.reset(token)
            # One idempotent intent per committed decision, before the gates observe the plan/run
            # identity. Bookkeeping only: the gates below remain the only path that can start work.
            try:
                from . import followup
                followup.record(store,record)
            except Exception:
                pass
            from .auto import resume_after_operator
            token=by_lead.set(str(kwargs.get('actor','operator')).startswith(('lead','manager')))
            try:
                result=resume_after_operator(store,kind)
            finally:
                by_lead.reset(token)
            try:
                complete(store,record,result)
            except Exception:
                result += ' (decision saved, resume receipt unavailable)'
            LAST[getattr(store, 'name', '')] = result
            return out
        return inner
    return wrap


def outcome(store):
    """Text for the decision's note, consumed once. Empty when auto-resume is off."""
    last = LAST.pop(getattr(store, 'name', ''), 'off')
    if last == 'off':
        return ''
    if last == 'started':
        return ' Run resumed automatically.'
    if last.startswith('work is running'):
        return ' Work is running and picks it up.'
    return ' Not resumed automatically: ' + last + '.'
