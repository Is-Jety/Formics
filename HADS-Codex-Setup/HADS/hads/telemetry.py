"""Read-only, single-snapshot view. No model adapters or controller sessions."""
import contextlib
import ctypes
import json
import os
from datetime import datetime
from .store import connect, decode, latest, path_for
from .policy import report
from .workspace import digest, require


def event_name(body, s):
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
    return 'Controller update'


def snapshot(home,name):
    folder=path_for(name,home)
    require(folder.resolve().parent==home.resolve(),'Unexpected registry path')
    with contextlib.closing(connect(folder/'ledger.sqlite')) as db:
        db.execute('pragma query_only=on')
        db.execute('pragma busy_timeout=200')
        db.execute('begin')
        # Validate the stored identity and digest without invoking Git from a monitor.
        s=latest(db,name,check_binding=False)
        events=[]
        history=[]
        cache={}
        for seq,stamp,actor,body,payload,h in db.execute(
            'select seq,stamp,actor,body,payload,hash from events join checkpoints using(seq) order by seq desc limit 80').fetchall():
            cp=decode(payload,db,cache)
            require(digest(cp)==h,'Bad history checkpoint')
            events.append((seq,datetime.fromtimestamp(stamp).strftime('%H:%M:%S'),actor,event_name(json.loads(body),s)))
            history.append(sum(t['status']=='verified' for t in cp['tasks'].values()))
    usage=report(s)
    counts={k:sum(t['status']==k for t in s['tasks'].values())
            for k in ('running','verified','failed','blocked','ready','waiting','validating','cancelled')}
    pending=[(a['task'],a['scope']) for a in s['approvals'].values() if a['decision']=='pending']
    questions=[n['task'] for n in s['notices'].values() if not n['delivered'] and n.get('question')]
    uncertain=[a['task'] for a in s['actions'].values() if a['state'] in ('started','uncertain')]
    return dict(state=s,events=events,history=history[::-1],usage=usage,counts=counts,pending=pending,
                uncertain=uncertain,questions=questions,db_size=sum(f.stat().st_size for f in folder.glob('*.sqlite')))


class Host:
    def __init__(self):
        self.previous=None

    def sample(self):
        if os.name!='nt':
            return 'Unavailable'
        kernel=ctypes.windll.kernel32
        idle,kernel_time,user=[ctypes.c_ulonglong() for _ in range(3)]
        mem=(ctypes.c_ulonglong*8)()
        mem[0]=ctypes.sizeof(mem)
        if not kernel.GlobalMemoryStatusEx(ctypes.byref(mem)) or not kernel.GetSystemTimes(
                ctypes.byref(idle),ctypes.byref(kernel_time),ctypes.byref(user)):
            return 'Unavailable'
        total=kernel_time.value+user.value
        cpu='…'
        if self.previous and total>self.previous[1]:
            cpu=f'{max(0,100*(1-(idle.value-self.previous[0])/(total-self.previous[1]))):.0f}%'
        self.previous=(idle.value,total)
        return f'Host CPU  {cpu}     RAM  {(mem[1]-mem[2])/2**30:.1f} / {mem[1]/2**30:.1f} GB'
