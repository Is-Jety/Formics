"""Controller history. Only project identifiers and known outcomes belong in summaries."""
import json
from datetime import datetime

from .store import connect, latest, path_for
from .workspace import require

GUIDANCE = {
    'Client launch failed': 'Check the approved executable in Connections',
    'Client error': 'Check CLI compatibility and connection before retrying',
    'Timed out': 'Worker reached its time limit',
    'Stalled': 'Provider stopped responding',
    'Reply rejected': 'Check reply format and output limit',
}


def _file(s, key):
    return s.get('tasks', {}).get(key, {}).get('path', key) or 'Unknown task'


def event_name(body, s):
    if not isinstance(body, dict):
        if body == 'Reconcile autonomous run':
            return 'Checked interrupted work against files on disk'
        return _legacy(body, s)
    if body.get('by_lead_of'):
        rest = {k: v for k, v in body.items() if k != 'by_lead_of'}
        return event_name(rest['event'] if set(rest) == {'event'} else rest, s)+' · by the lead of '+str(body['by_lead_of'])[:40]
    if 'files_taken' in body:
        return f"{body['files_taken']} existing files taken into care"
    if 'brought' in body:
        return f"{body['brought']} files brought from the project {str(body.get('from'))[:40]}"
    if 'linked' in body:
        return ('Steering changed · ' if 'steer' in body else 'Project linked · ')+str(body['linked'])[:40]
    if 'unlinked' in body:
        return 'Link removed · '+str(body['unlinked'])[:40]
    if 'godot_smoke' in body:
        return 'Godot · '+body['godot_smoke']
    if 'manager_review' in body:
        return 'Checking manager review · '+body['manager_review'][:8]
    if 'resume_receipt' in body:
        result=body['outcome']
        label={'off':'Automatic resume disabled','started':'Automatic resume requested'}.get(result,result)
        return f"Decision #{body['decision_seq']} · {label}"
    if 'manager_closeout' in body:
        return 'Manager close-out noted · '+str(body['manager_closeout'])[:40]
    if body.get('run')=='interrupted':
        return 'Recovered expired run · no automatic retries'
    if body.get('run')=='incompatible':
        return 'Connection check failed. Check the selected program in Connections.'
    if body.get('run')=='launch_failed':
        return 'Runner failed to start. No work dispatched.'
    if 'run' in body and isinstance(body['run'], str):
        action = {'requested': 'Run requested', 'start': 'Run started',
                  'stop': 'Stop requested'}.get(body['run'], 'Run changed')
        if body.get('only'):
            return action + ' · one attempt · ' + _file(s, body['only'])
        if body.get('auto_resume'):
            return action + ' after approval'
        if body.get('retry'):
            return f"{action} · {len(body['retry'])} retries plus ready work"
        return action
    if 'looks_asked' in body:
        return 'Design pictures asked for · '+str(body['looks_asked'])[:40]
    if 'looks_decided' in body:
        return ('Design picture chosen · ' if body.get('chosen') else 'Other design pictures asked for · ')+str(body['looks_decided'])[:40]
    if 'picture' in body:
        return 'Picture taken of finished work'
    if 'amendment' in body or 'amendment_decision' in body:
        key = body.get('amendment') or body['amendment_decision']
        a = s.get('build', {}).get('amendments', {}).get(key, {})
        paths = [_file(s, r['task']) for r in a.get('redo', [])]
        suffix = ' · revise ' + ', '.join(paths) if paths else ''
        return f"Amendment {key[:8]} {body.get('choice','proposed')}" + suffix
    for field, label in [('design_decision','Design decision'), ('design_proposal','Design proposed'),
                         ('design_baseline','Design baseline'), ('capability_request','Tool requested'),
                         ('enroll','Tool enrolled'), ('limits','Project limits changed'),
                         ('handoff','Handoff recorded'), ('user_decisions_seen','Lead acknowledged decisions')]:
        if field in body:
            return label
    if 'dispatch' in body:
        keys = body['dispatch']
        return 'Checking dispatch · ' + ', '.join(_file(s, k) for k in (keys if isinstance(keys,list) else [keys]))
    call = body.get('call') or body.get('result') or body.get('native_invocation')
    if isinstance(call, str) and call in s.get('usage', {}):
        u = s['usage'][call]
        phase = body.get('worker_stage') or body.get('result_phase') or (
            'Starting worker' if 'native_invocation' in body else u.get('phase'))
        if 'result' in body and (phase or '').startswith('Human review'):
            phase = 'Pending human review'
        detail = GUIDANCE.get(phase, '')
        if (u.get('diagnostic') or {}).get('reason') == 'Reply truncated at output limit' and phase == 'Reply rejected':
            detail = 'Output cut short. Increase the output allowance or split the work'
        if phase == 'Client error':
            info = u.get('diagnostic') or {}
            if type(info.get('exit_code')) is int:
                detail = f"Exit {info['exit_code']}, {len(info.get('stages') or [])} event types. " + detail
        if body.get('paused'):
            detail = 'Dispatch paused after repeated startup failures. Check Connections and retry one file.'
        if 'result' in body:
            if phase in GUIDANCE:
                phase, detail = 'Attempt failed', 'See worker stage for details'
            elif u.get('checks_failed'):
                phase, detail = 'Checks failed', 'Inspect the task before retrying'
            elif phase == 'Pending human review':
                detail = 'Open Reviews to inspect the staged changes'
            elif u.get('state') == 'error' and not detail:
                phase = 'Worker failed'
            else:
                phase = phase or 'Result received'
        path = _file(s, u.get('task'))
        return f"{phase} · {path} · attempt {u.get('attempt','?')} · {call[:8]}" + (' · '+detail if detail else '')
    return _legacy(body, s)


def history(home, name, query='', before=None, limit=80):
    """Read a bounded window without loading historical checkpoint payloads. Search rendered text only."""
    folder = path_for(name, home)
    require(folder.resolve().parent == home.resolve(), 'Unexpected registry path')
    require(1 <= limit <= 200, 'Invalid page size')
    from contextlib import closing
    with closing(connect(folder/'ledger.sqlite')) as db:
        db.execute('pragma query_only=on')
        db.execute('pragma busy_timeout=200')
        db.execute('begin')
        state = latest(db, name, check_binding=False)
        cursor = before if before is not None else state['cursor'] + 1
        events = db.execute('select seq,stamp,actor,body from events where seq < ? order by seq desc limit ?',
                            (cursor, limit+1)).fetchall()
        rows = []
        for seq, stamp, actor, body in events[:limit]:
            row = (seq, datetime.fromtimestamp(stamp).strftime('%Y-%m-%d %H:%M:%S'), actor,
                   event_name(json.loads(body), state))
            if query.casefold() in ' '.join(map(str, row)).casefold():
                rows.append(row)
        return rows, events[limit-1][0] if len(events)>limit else None


def _legacy(body, s):
    if isinstance(body, str):
        return {'takeover':'Session acquired','release':'Session closed','freeze':'Dispatch frozen',
                '/resume':'Dispatch resumed','/pause':'Dispatch paused','/quit':'Session ending',
                'lease renewal':'Lease renewed','End supervised dispatch':'Dispatch ended',
                'Integrate reviewed file':'Integration started'}.get(body,'Operator input recorded')
    if not isinstance(body,dict):
        return 'Event recorded'
    if 'review' in body and 'decision' in body:
        return body['decision']+' · '+s.get('reviews',{}).get(body['review'],{}).get('path','')
    if 'settings' in body:
        return 'Project settings saved'
    if 'profile_checks' in body:
        return 'Verification passed' if body['profile_checks'] else 'Verification failed'
    for field,label in [('effect','Change integrated'),('intent','Integration reserved'),
                        ('approve','Approved'),('reject','Rejected')]:
        if field in body:
            return label+'  ·  '+s['approvals'].get(body[field],{}).get('task','')
    if 'package' in body:
        return 'Game packaged locally'
    if 'model' in body and 'task' in body and (body.get('attempt') or 1)>1:
        return (f"Recovery approved · {body['task']} / {body['model']} · attempt {body['attempt']}"
                f" · {body.get('budget_added',0):,} units added")
    if 'model' in body and 'task' in body:
        return 'Approved '+body['task']+' / '+body['model']
    if 'worker_stage' in body:
        return body['worker_stage']
    if 'one_proposal' in body and body.get('attempt')==3:
        return 'Additional request approved'
    if 'one_proposal' in body and body.get('attempt')==2:
        return 'Retry approved · budget increased by '+str(body['budget_added'])
    if 'result' in body:
        return 'Result received  ·  '+s['usage'].get(body['result'],{}).get('task','')
    if 'test_suite' in body:
        return 'Project checks '+('passed' if body.get('passed') else 'failed')
    for key in ['dispatch','assignment','cancel','replace','verified_existing','blocked']:
        if key in body:
            return key.replace('_',' ').capitalize()+'  ·  '+str(body[key])
    for key in ['one_proposal','native_invocation','checkout','reserve_checkouts','checked','rechecked','release_checkout','suite','gateway',
                'migration','reconcile','plan','answer','source','restored_from','accept_revision']:
        if key in body:
            return key.replace('_',' ').capitalize()
    return 'Project state changed'



def recent(events):
    """Collapse repeated stages in the overview only. Search retains every event."""
    rows=[]
    counts={}
    for row in events:
        label=row[3]
        kind=label.split(' · ')[0]
        if kind in ('Client error','Client launch failed','Reply rejected','Attempt failed','OpenCode progress','Lease renewed'):
            if kind in counts:
                pos,count=counts[kind]
                counts[kind]=(pos,count+1)
                continue
            counts[kind]=(len(rows),1)
        rows.append(row)
    for pos,count in counts.values():
        if count>1:
            rows[pos]=(*rows[pos][:3],f'{count} events · latest: '+rows[pos][3])
    return rows
