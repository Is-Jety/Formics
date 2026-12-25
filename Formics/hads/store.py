"""Single-writer ledger. Each transaction saves a checkpoint and an immutable event.

Schema 3 stores checkpoints compressed. Every KEYFRAME-th checkpoint holds the full state. The others
hold only the top-level and second-level entries that differ from their keyframe. The stored hash is
always the SHA-256 of the full canonical state, so every read reconstructs and verifies it.
Schema 1 and 2 ledgers keep plain JSON checkpoints until migrated."""
import contextlib, getpass, hashlib, json, os, re, sqlite3, time, uuid, zlib
from pathlib import Path
from .workspace import binding, check, manifest, digest, encode, require, copy_verified, tree, git

from .paths import WORKSPACE
HOME=Path(os.getenv('HADS_HOME',WORKSPACE/'state')).resolve()
CURRENT=3
KEYFRAME=16

def uid():
    return uuid.uuid4().hex


# ---------------------------------------------------------------- checkpoint encoding

def _same(a,b):
    # Compare canonical encodings: 1, 1.0 and True are equal in Python but not in the ledger hash.
    return encode(a)==encode(b)

def diff(base,s):
    out=dict(set={},drop=[k for k in base if k not in s],sub={})
    for k,v in s.items():
        if k in base and _same(base[k],v):
            continue
        if isinstance(v,dict) and isinstance(base.get(k),dict):
            b=base[k]
            out['sub'][k]=dict(set={x:y for x,y in v.items() if x not in b or not _same(b[x],y)},
                               drop=[x for x in b if x not in v])
        else:
            out['set'][k]=v
    return out

def patch(base,d):
    s={k:v for k,v in base.items() if k not in d['drop']}
    for k,change in d['sub'].items():
        s[k]={x:y for x,y in s[k].items() if x not in change['drop']}
        s[k].update(change['set'])
    s.update(d['set'])
    return s

def _key(text):
    return b'Z'+zlib.compress(text.encode(),6)

def decode(payload,db,cache=None):
    """Return the full state stored in one checkpoint payload of any schema."""
    if isinstance(payload,str):
        return json.loads(payload)
    require(isinstance(payload,bytes) and payload[:1] in (b'Z',b'D'),'Unknown checkpoint encoding')
    body=json.loads(zlib.decompress(payload[1:]))
    if payload[:1]==b'Z':
        return body
    base=body['base']
    state=cache.get(base) if cache is not None else None
    if state is None:
        row=db.execute('select payload from checkpoints where seq=?',(base,)).fetchone()
        require(row and isinstance(row[0],bytes) and row[0][:1]==b'Z','Missing checkpoint keyframe')
        state=json.loads(zlib.decompress(row[0][1:]))
        if cache is not None:
            cache.clear()
            cache[base]=state
    return patch(state,body['delta'])

def pack(s,text,h,base_seq=None,base=None):
    """Encode one checkpoint. A delta is kept only when it reconstructs the exact hash."""
    if base is not None and base_seq!=s['cursor']:
        delta=diff(base,s)
        if digest(patch(base,delta))==h:
            return b'D'+zlib.compress(encode(dict(base=base_seq,delta=delta)).encode(),6)
    return _key(text)

def keyframe_for(seq):
    return seq-(seq-1)%KEYFRAME

def version(db):
    return db.execute('pragma user_version').fetchone()[0]

def connect(path,write=False):
    db=sqlite3.connect(path.resolve().as_uri()+('?mode=rw' if write else '?mode=ro'),timeout=10,uri=True)
    db.execute('pragma foreign_keys=on')
    return db

def path_for(name,home):
    require(re.fullmatch('[A-Za-z0-9_-]{1,64}',name) and not Path(name).is_reserved(),'Bad project ID')
    return home/name

def init(name,repo,goal,home=HOME,*,identity=None,constraints=None,build=False,schema=CURRENT):
    b=binding(repo)
    home=home.resolve()
    # State may sit inside the project only within a git-ignored folder (an in-place Formics install), never in tracked files.
    inside=home.is_relative_to(b['repo'])
    require(not Path(b['repo']).is_relative_to(home) and (not inside or bool(git(b['repo'],'check-ignore','--no-index','--',
            home.relative_to(b['repo']).parts[0]+'/',optional=True))),'Separate repository and state')
    folder=path_for(name,home)
    folder.mkdir(parents=True,exist_ok=False,mode=0o700)
    (folder/'objects').mkdir()
    state=dict(schema=1,id=identity or uid(),name=name,binding=b,operator=getpass.getuser(),goal=goal,last=goal,
               constraints=constraints or ['Local only','No publication or live agents'],owner='',generation=0,lease=0,
               mode='paused',cursor=1,remaining=50000,tasks={},actions={},approvals={},usage={},knowledge=[],
               notices={},decisions=[],snapshot=manifest(b['repo']),cutoff=0,queue=[],context_used=0)
    if build:
        state.update(build={'order':[]},remaining=0)
    with contextlib.closing(sqlite3.connect(folder/'ledger.sqlite')) as db:
        db.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE events(seq INTEGER PRIMARY KEY,request TEXT UNIQUE,stamp REAL,actor TEXT,body TEXT,revision TEXT);
        CREATE TABLE checkpoints(seq INTEGER PRIMARY KEY REFERENCES events(seq),payload TEXT,hash TEXT);
        CREATE TABLE registry(name TEXT PRIMARY KEY,id TEXT UNIQUE,metadata TEXT);
        """)
        if schema>=2:
            db.execute('create index events_actor_seq on events(actor,seq)')
        db.execute(f'pragma user_version={int(schema)}')
        db.execute('insert into registry values(?,?,?)',(name,state['id'],encode({
            'manifests':[p.name for p in Path(repo).iterdir() if p.name in
                         ['package.json','package-lock.json','requirements.txt','pyproject.toml','AGENTS.md','Cargo.toml']],
            'git':git(repo,'--version'),'provider':'fake','test':'exact content and optional Python syntax',
            'rollback':'restore verified copy separately and reconcile','setup':'see README.md'})))
        save(db,state,uid(),'operator',goal)
        db.commit()
    return state['id']

def save(db,s,key,actor,body):
    s['event_digest']=digest(body)
    db.execute('insert into events values(?,?,?,?,?,?)',(s['cursor'],key,time.time(),actor,encode(body),encode(s['snapshot'])))
    text=encode(s)
    h=hashlib.sha256(text.encode()).hexdigest()
    if version(db)<3:
        payload=text
    else:
        seq=keyframe_for(s['cursor'])
        row=db.execute('select payload from checkpoints where seq=?',(seq,)).fetchone()
        base=json.loads(zlib.decompress(row[0][1:])) if row and isinstance(row[0],bytes) and row[0][:1]==b'Z' else None
        payload=pack(s,text,h,seq,base)
    db.execute('insert into checkpoints values(?,?,?)',(s['cursor'],payload,h))

def latest(db,name,check_binding=True):
    require(version(db) in (1,2,3),'Unsupported schema')
    row=db.execute('select * from checkpoints order by seq desc limit 1').fetchone()
    require(row,'Missing checkpoint. Preserve original state')
    seq,payload,h=row
    s=decode(payload,db)
    if 'event_digest' in s:
        event=db.execute('select body from events where seq=?',(seq,)).fetchone()
        require(event and digest(json.loads(event[0]))==s['event_digest'],'Event payload mismatch')
    require(digest(s)==h and s['schema']==1 and s['cursor']==seq==db.execute('select max(seq) from events').fetchone()[0],
            'Checkpoint corrupt. Preserve original and restore separately')
    require(s['name']==name and db.execute('select id from registry where name=?',(name,)).fetchone()==(s['id'],),
            'Project mismatch')
    require(s['operator']==getpass.getuser(),'Operator mismatch')
    if check_binding:
        check(s['binding'])
    return s

def authorize(s,token,dispatch=False):
    require(token==(s['owner'],s['generation']) and token[0] and s['lease']>time.time(),'Stale or expired session')
    if dispatch:
        require(not s.get('recovery_review'),'Reconcile restored state first')
        require(s['mode']=='running' and s['remaining']>=0 and s['snapshot']==manifest(s['binding']['repo']),
                'Paused, over budget or revision changed')
        require(not any(a['state']=='uncertain' for a in s['actions'].values()),'Reconcile effects first')

class Store:
    def __init__(self,name,home=HOME):
        from .write_queue import WriteQueue
        self.writers=WriteQueue()
        self.name=name
        self.folder=path_for(name,home)
        self.path=self.folder/'ledger.sqlite'
        self.token=None
        self.via=''            # name of the project whose lead works here through a link, see linked.py
        self.read()

    def read(self):
        with contextlib.closing(connect(self.path)) as db:
            db.execute('begin')
            return latest(db,self.name)

    def migrate(self):
        """Upgrade only an unowned, paused ledger after a verified ledger backup. Rewrites earlier
        checkpoints as compressed keyframes and deltas with unchanged hashes, then reclaims space.
        The previous file stays in the backup folder. Events, objects and the repository are untouched."""
        with contextlib.closing(connect(self.path)) as db:
            if version(db)>=CURRENT:
                return 'Already current'
        snapshot=self.read()
        require(not snapshot['owner'] and snapshot['mode']=='paused','Stop controller before migration')
        before=self.path.stat().st_size
        backup=self.backup_ledger()
        with contextlib.closing(connect(self.path,True)) as db,db:
            db.execute('begin immediate')
            require(snapshot==latest(db,self.name),'State changed during backup')
            old=version(db)
            if old<2:
                db.execute('create index events_actor_seq on events(actor,seq)')
            rows=db.execute('select seq,payload,hash from checkpoints order by seq').fetchall()
            base=None
            for seq,payload,h in rows:
                state=decode(payload,db)
                text=encode(state)
                require(hashlib.sha256(text.encode()).hexdigest()==h,'Invalid checkpoint '+str(seq))
                if keyframe_for(seq)==seq:
                    base=state
                    packed=_key(text)
                else:
                    packed=pack(state,text,h,keyframe_for(seq),base)
                db.execute('update checkpoints set payload=? where seq=?',(packed,seq))
            cache={}
            for seq,h in db.execute('select seq,hash from checkpoints order by seq').fetchall():
                row=db.execute('select payload from checkpoints where seq=?',(seq,)).fetchone()
                require(digest(decode(row[0],db,cache))==h,'Migration check failed at '+str(seq))
            db.execute(f'pragma user_version={CURRENT}')
            snapshot['cursor']+=1
            save(db,snapshot,uid(),'controller',{'migration':CURRENT,'from':old,'backup':backup.name})
        with contextlib.closing(connect(self.path,True)) as db:
            db.execute('vacuum')
        self.read()
        return dict(backup=str(backup),schema=CURRENT,bytes_before=before,bytes_after=self.path.stat().st_size)

    def backup_ledger(self):
        """Consistent copy of the ledger alone, checked checkpoint by checkpoint."""
        dest=self.folder.parent/'_backups'/(self.name+'-ledger-'+uid()[:12])
        dest.mkdir(parents=True)
        with contextlib.closing(connect(self.path,True)) as lock:
            lock.execute('begin immediate')
            latest(lock,self.name,check_binding=False)
            with contextlib.closing(connect(self.path)) as src, contextlib.closing(sqlite3.connect(dest/'ledger.sqlite')) as out:
                src.backup(out)
        with contextlib.closing(connect(dest/'ledger.sqlite')) as db:
            require(db.execute('pragma integrity_check').fetchone()==('ok',),'Backup integrity failure')
            cache={}
            for payload,h in db.execute('select payload,hash from checkpoints order by seq').fetchall():
                require(digest(decode(payload,db,cache))==h,'Backup checkpoint mismatch')
        return dest

    def events(self,after=0):
        with contextlib.closing(connect(self.path)) as db:
            latest(db,self.name)
            return [dict(seq=row[0],actor=row[1],body=json.loads(row[2])) for row in db.execute(
                'select seq,actor,body from events where seq>? order by seq limit 25',(after,))]

    @contextlib.contextmanager
    def edit(self,body,actor='controller',key=None,dispatch=False,acquire=False):
        with self.writers.enter(), contextlib.closing(connect(self.path,True)) as db, db:
            db.execute('begin immediate')
            s=latest(db,self.name)
            if not acquire:
                authorize(s,self.token,dispatch)
            holder=s['owner']
            yield s
            if acquire and isinstance(body,dict):
                from .resume import stamp
                stamp(s,body)
            from .upgrade import record
            record(s)          # 3.23.0: highest Formics version to write this project, upgrade notices
            if self.via:
                body={**(body if isinstance(body,dict) else {'event':body}),'by_lead_of':self.via}
            s['cursor']+=1
            # A running supervised worker must outlive its client deadline without a heartbeat.
            duration=120
            if s.get('pilot') and s['mode']=='running':
                from .adapters import extension
                require(hasattr(extension,'lease_seconds'),'Worker adapter unavailable')
                duration=extension.lease_seconds()
            if not s['owner']:
                s['lease']=0
            elif not acquire or s['owner']!=holder:
                # Only the holder (or a new holder after takeover) extends the lease. An operator edit
                # must not keep a dead runner's lease alive (it blocked the next run).
                s['lease']=time.time()+duration
            save(db,s,key or uid(),actor,body)

    def takeover(self,expected,force=False,candidate=None):
        from .recovery import verify_objects
        fresh=uid()
        with self.edit('takeover','operator',acquire=True) as s:
            require(expected==(s['owner'],s['generation']),'Lost takeover race')
            require(force or s['lease']<=time.time(),'Controller active. Use explicit takeover')
            verify_objects(self,s)
            if candidate is not None:
                require(candidate==packet(s),'Changed recovery packet. Review again')
            s.update(owner=fresh,generation=s['generation']+1,mode='paused',cutoff=s['cursor'],context_used=0)
            for slot in s.get('worktrees',{}).values():
                if slot['status'] in ('creating','checking'):
                    slot.update(status='failed',error='Interrupted')
            for a in s['actions'].values():
                if a['state']=='started':
                    a['state']='uncertain'
            for t in s['tasks'].values():
                if t['status'] in ('running','validating'):
                    if t['owner'] in s['usage']:
                        s['usage'][t['owner']]['state']='interrupted'
                    t.update(status='blocked',reason='interrupted',owner='')
        self.token=(fresh,s['generation'])
        return packet(s)

    def rotate(self,reader=None,limit=9000):
        from .recovery import restate,verify_candidate
        with self.edit('freeze','operator') as s:
            s.update(mode='paused',cutoff=s['cursor'])
        for _ in range(3):
            snapshot=self.read()
            candidate=packet(snapshot)
            summary=verify_candidate(self,snapshot,reader or restate,limit)
            require(summary['checkpoint_digest']==candidate['checkpoint_digest'],'Invalid snapshot')
            try:
                result=self.takeover(self.token,True,candidate)
                result['caught_up_through']=snapshot['cursor']
                return result
            except ValueError as e:
                if not str(e).startswith('Changed recovery packet'):
                    raise
        raise ValueError('New events during rotation. Review latest state before retrying')

    def put(self,data):
        h=digest(data)
        p=self.folder/'objects'/h
        if not p.exists():
            # Write aside, then rename: concurrent workers may store identical content, and a
            # reader must never see a partial object. Staging stays outside objects/ for backup checks.
            incoming=self.folder/'.objects-incoming'
            incoming.mkdir(exist_ok=True)
            tmp=incoming/(h+'.'+uid())
            try:
                with tmp.open('xb') as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                try:
                    os.rename(tmp,p)   # never replaces an existing object, so readers are not disturbed
                except (FileExistsError,PermissionError):
                    require(p.exists(),'Bad object')   # a concurrent writer stored the identical object
            finally:
                tmp.unlink(missing_ok=True)
        require(self.get(h)==data,'Bad object')
        return h

    def get(self,h):
        require(re.fullmatch('[a-f0-9]{64}',h),'Bad object ID')
        data=(self.folder/'objects'/h).read_bytes()
        require(digest(data)==h,'Object corrupt')
        return data

    def backup(self):
        dest=self.folder.parent/'_backups'/uid()
        dest.mkdir(parents=True)
        with contextlib.closing(connect(self.path,True)) as lock:
            lock.execute('begin immediate')
            s=latest(lock,self.name)
            with contextlib.closing(connect(self.path)) as src, contextlib.closing(sqlite3.connect(dest/'ledger.sqlite')) as out:
                src.backup(out)
            for name in ('graph.sqlite','assets.sqlite'):
                if (self.folder/name).exists():
                    with contextlib.closing(connect(self.folder/name)) as src, contextlib.closing(sqlite3.connect(dest/name)) as out:
                        src.backup(out)
            copy_verified(self.folder/'objects',dest/'objects')
            # Do not restore Git administrative links into a different repository.
            # Staged candidates are preserved by content hash in objects.
            copy_verified(s['binding']['repo'],dest/'repo',skip_links=True)
            require(manifest(dest/'repo')==manifest(s['binding']['repo']),'Repo mismatch')
            (dest/'manifest.json').write_text(encode(tree(dest)))
        return dest

def restore(src,dest):
    require(not dest.resolve().is_relative_to(src.resolve()),'Restore outside the backup')
    files=tree(src)
    files.pop('manifest.json')
    require(files==json.loads((src/'manifest.json').read_text()),'Backup checksum mismatch')
    copy_verified(src,dest)
    with contextlib.closing(connect(dest/'ledger.sqlite')) as db:
        require(db.execute('pragma integrity_check').fetchone()==('ok',),'SQLite check failed')
        cache={}
        for payload,h in db.execute('select payload,hash from checkpoints order by seq').fetchall():
            require(digest(decode(payload,db,cache))==h,'Invalid checkpoint')
    git(dest/'repo','fsck','--full')
    for p in (dest/'objects').iterdir():
        require(digest(p.read_bytes())==p.name,'Invalid object')
    return dest

def packet(s):
    tasks=s['tasks']
    return {**{k:s[k] for k in ('id','name','goal','last','constraints','owner','generation','cursor','mode','remaining','lease')},
        'checkpoint_digest':digest(s),'revision':s['snapshot']['head'],'manifest':digest(s['snapshot']),
        'changed':manifest(s['binding']['repo'],rust_outputs=bool(s.get('rust_gate')))!=s['snapshot'],
        'tasks':{k:t['status'] for k,t in tasks.items()},
        'blockers':{k:t.get('reason') for k,t in tasks.items() if t['status'] in ('blocked','failed')},
        'queued':len(s['queue']),'recovery_review':s.get('recovery_review'),
        'worktrees':s.get('worktrees',{}),'suite':s.get('suite_run'),
        'running':{k:{'role':t['role'],'attempt':t['attempt'],'heartbeat':t['heartbeat']}
                   for k,t in tasks.items() if t['status'] in ('running','validating')},
        'verified_tests':{k:t['integration_test'] for k,t in tasks.items()
                          if t['status']=='verified' and t.get('integration_test')},
        'evidence':[t['evidence'] for t in tasks.values() if t.get('evidence')],
        'pending':{k:v for k,v in s['approvals'].items() if v['decision']=='pending' or
                   (v['decision']=='approved' and not v['consumed'])},
        'questions':[n for n in s['notices'].values() if not n['delivered'] and n.get('question')],
        'uncertain':[k for k,a in s['actions'].items() if a['state'] in ('uncertain','started')],
        'decisions':s['decisions'][-5:],'calls':len(s['usage']),'cost':sum(u['cost'] for u in s['usage'].values()),
        'next':'Review changes, open questions and effects before resuming' if s['mode']=='paused' else 'Process ready work'}
