"""Read-only, single-snapshot view. No model adapters or controller sessions."""
import contextlib
from hashlib import sha256
import ctypes
import json
import os
from datetime import datetime
from .store import connect, decode, latest, path_for
from .policy import report
from .diagnostics import event_name
from .workspace import digest, require


def snapshot(home,name,verified=None):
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
        previous=verified or {}
        fresh={}
        # Cache only derived rows, scoped to this project, event and checkpoint bytes.
        # Include the actual keyframe so a changed base invalidates every dependent delta.
        rows=db.execute('select seq,stamp,actor,body,payload,hash from events join checkpoints using(seq) order by seq desc limit 80').fetchall()
        from .store import keyframe_for
        bases={}
        for seq,stamp,actor,body,payload,h in rows:
            base=None
            if isinstance(payload,bytes) and payload.startswith(b'D'):
                n=keyframe_for(seq)
                if n not in bases:
                    row=db.execute('select payload from checkpoints where seq=?',(n,)).fetchone()
                    require(row and isinstance(row[0],bytes),'Missing history base')
                    bases[n]=sha256(row[0]).digest()
                base=bases[n]
            token=(s['id'],seq,h,sha256(payload.encode() if isinstance(payload,str) else payload).digest(),
                   base,sha256(body.encode() if isinstance(body,str) else body).digest())
            pair=previous.get(token)
            if pair is None:
                cp=decode(payload,db,cache)
                require(digest(cp)==h,'Bad history checkpoint')
                pair=(event_name(json.loads(body),cp),sum(t['status']=='verified' for t in cp['tasks'].values()))
            fresh[token]=pair
            events.append((seq,datetime.fromtimestamp(stamp).strftime('%H:%M:%S'),actor,pair[0]))
            history.append(pair[1])
        if verified is not None:
            verified.clear()
            verified.update(fresh)
    from .linked import glances
    usage=report(s)
    counts={k:sum(t['status']==k for t in s['tasks'].values())
            for k in ('running','verified','failed','blocked','ready','waiting','validating','cancelled')}
    pending=[(a['task'],a['scope']) for a in s['approvals'].values() if a['decision']=='pending']
    questions=[n['task'] for n in s['notices'].values() if not n['delivered'] and n.get('question')]
    uncertain=[a['task'] for a in s['actions'].values() if a['state'] in ('started','uncertain')]
    return dict(state=s,events=events,history=history[::-1],usage=usage,counts=counts,pending=pending,
                uncertain=uncertain,questions=questions,linked=glances(home,s),db_size=sum(f.stat().st_size for f in folder.glob('*.sqlite')))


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
