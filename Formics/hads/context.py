import re
from . import evidence
from .workspace import digest,require

def safe(text):
    require(isinstance(text,str) and not re.search(
        r'(?i)(?:private key-----|sk-[a-z0-9_-]{16,}|ghp_\w+|(?:password|token|secret|api[_-]?key)\s*[:=]\s*\S+|Bearer\s+\S+)',text),
        'Remove possible credentials')
    return text

# Generated files (3.31). safe() above treats any "token = x" as a credential, which is right for
# briefs and ledger text but rejects ordinary game code (token counters, secret doors). For worker
# output, block known key formats and credential-named variables holding a secret-looking literal.
KNOWN_KEYS = re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk-[A-Za-z0-9_-]{16,}|\bghp_[A-Za-z0-9]{20,}'
                        r'|\bgithub_pat_\w{20,}|\bAKIA[0-9A-Z]{16}\b|\bxox[abprs]-[A-Za-z0-9-]{10,}'
                        r'|\bBearer\s+[A-Za-z0-9._~+/-]{20,}=*')
NAMED_SECRET = re.compile(r'(?i)(?:password|passwd|pwd|token|secret|api[_-]?key|access[_-]?key|private[_-]?key|'
                          r'client[_-]?secret|auth)\w*["\']?\s*(?::\s*[\w\[\], .]+?)?\s*[:=]\s*[rbuf]{0,2}'
                          r'["\']([^"\'\s]{12,})["\']')
PLACEHOLDER = re.compile(r'(?i)^(?:your|example|sample|dummy|test|fake|placeholder|changeme|xxx|<|\$|\{|%)')


def code_credential(text):
    """Credential found in generated file text, or None. Never returns the matched value."""
    if KNOWN_KEYS.search(text):
        return 'key format'
    for m in NAMED_SECRET.finditer(text):
        value = m.group(1)
        if PLACEHOLDER.search(value) or len(set(value)) < 6:
            continue
        letters, digits = any(c.isalpha() for c in value), any(c.isdigit() for c in value)
        if (letters and digits and len(value) >= 16) or len(value) >= 32:
            return 'named secret'
    return None


def hidden(text):
    """True when a short text must not be repeated in a message: it could be a credential."""
    try:
        safe(text)
    except ValueError:
        return True
    return bool(code_credential(text) or any(re.search(r'\d',m) and re.search(r'[A-Za-z]',m) and (len(m)>31 or m.lower()!=m!=m.upper())
                                            for m in re.findall(r'[A-Za-z0-9+_=-]{20,}',text)))


def safe_code(text):
    require(isinstance(text,str) and not code_credential(text),'Remove possible credentials')
    return text


def record(store,key,text,scope='global',deps=(),kind='requirement',files=(),refs=()):
    require(safe(key) and safe(scope) and safe(kind) and isinstance(deps,(tuple,list))
            and all(safe(d) for d in deps) and key not in deps,'Invalid knowledge metadata')
    evidence.validate(files,'file paths')
    evidence.validate(refs,'design section IDs')
    require(not (files or refs) or kind=='requirement','Only requirements support evidence')
    for name in (*files,*refs):
        safe(name)
    h=digest(safe(text).encode())
    with store.edit({'source':h,'key':key},'operator') as s:
        pins=evidence.capture(s,files,refs) if files or refs else None
        return _append(store,s,key,text,scope,deps,kind,pins)


def affected(s,key):
    latest={x['key']:x for x in s['knowledge']}
    stale={key}
    while True:
        more={x['key'] for x in latest.values() if stale.intersection(x['deps'])}
        if more<=stale:
            break
        stale.update(more)
    return stale


def _append(store,s,key,text,scope,deps,kind,pins):
    previous=[x for x in s['knowledge'] if x['key']==key]
    require(all(x['scope']==scope for x in previous),'Cannot change record scope')
    require(pins or not previous or not previous[-1].get('evidence'),
            'Supply file or section evidence when replacing this requirement')
    available=active(s,scope)
    if kind=='requirement':
        require(not any(available.get(d,{}).get('kind')=='lesson' for d in deps),'Lessons are advisory only')
    require(set(deps)<=available.keys() and all(available[d]['scope'] in ('global',scope) for d in deps),'Unknown or unauthorized dependency')
    stale=affected(s,key)
    require(not stale.intersection(deps),'Circular knowledge dependency')
    for x in s['knowledge']:
        if x['key'] in stale:
            x['verified']=False
    version=len(previous)+1
    row=dict(key=key,id=f'{key}@{version}',version=version,kind=kind,scope=scope,
             source=store.put(text.encode()),verified=True,deps=list(deps),revision=s['snapshot']['head'],
             dep_versions={k:available[k]['id'] for k in deps},
             supersedes=previous[-1]['id'] if previous else None,
             sections=[(i,store.put(text[i:i+400].encode())) for i in range(0,len(text),400)])
    if pins:
        row['evidence']=pins
    s['knowledge'].append(row)
    return row['id']


def proposal(s,key,text,files,refs,deps,previous=None,department=None,kind=None):
    """Operator editor. Revisions preserve scope and record type."""
    require(safe(key) and len(key)<=120 and safe(text).strip(),'Supply a key and requirement')
    for names in (files,refs,deps):
        evidence.validate(names,'references')
        for name in names:
            safe(name)
    old=next((x for x in reversed(s['knowledge']) if x['key']==key),None)
    require((old is None and previous is None) or
            (old and old['id']==previous and old['kind'] in ('requirement','lesson')),'Select the latest version first')
    kind = kind if kind is not None else (old['kind'] if old else 'requirement')
    require(kind in ('requirement','lesson') and (not old or old['kind']==kind),'Cannot change record type')
    scope=old['scope'] if old else 'global'
    if department is not None:
        require(not old and isinstance(department,str) and department,'Choose a department for new requirements only')
        scope='department:'+department
    require(kind!='lesson' or scope=='global','Lessons are project-wide. Choose Global.')
    if scope.startswith('department:'):
        require(scope in scopes(s,scope),'Department is no longer active')
    available=active(s,scope)
    impacted=affected(s,key)
    require(not impacted.intersection(deps) and set(deps)<=available.keys() and
            all(available[d]['scope'] in ('global',scope) for d in deps),'Review dependencies first')
    if kind=='requirement':
        require(all(available[d]['kind']!='lesson' for d in deps),'Lessons are advisory only')
    pins=evidence.capture(s,files,refs)
    review=dict(previous=previous,key=key,scope=scope,kind=kind,source=digest(text.encode()),
                before=old.get('evidence') if old else None,after=pins,
                previous_dependencies=old.get('dep_versions',{}) if old else {},
                dependencies={k:available[k]['id'] for k in deps},snapshot=digest(s['snapshot']))
    latest={x['key']:x['id'] for x in s['knowledge']}
    review['dependent_versions']=[latest[k] for k in sorted(impacted-{key})]
    review['comparison']=evidence.comparison(review['before'],pins,review['previous_dependencies'],review['dependencies'])
    return dict(review,confirmation=digest(review))


def revalidation(store, s, key):
    """Prepare an operator confirmation only for unchanged, explicitly cited evidence."""
    old = next((x for x in reversed(s['knowledge']) if x['key']==key), None)
    require(old and old['kind'] in ('requirement','lesson') and old.get('evidence'),
            'Use full review to supply evidence first')
    pins = old['evidence']
    draft = dict(key=key, previous=old['id'], text=store.get(old['source']).decode(),
                 files=list(pins['files']), refs=list(pins['sections']), deps=list(old['deps']))
    preview = proposal(s, **draft)
    require(preview['source']==old['source'] and
            all(pins[k]==preview['after'][k] for k in ('files','sections')) and
            preview['previous_dependencies']==preview['dependencies'],
            'Evidence or prerequisites changed. Use Review selected to compare versions.')
    return dict(preview, draft=draft, previous_head=old['revision'], current_head=s['snapshot']['head'])


def approve_requirement(store,draft,confirmation):
    with store.edit({'requirement':draft['key'],'confirmation':confirmation},'operator',acquire=True) as s:
        require(not s.get('recovery_review') and not any(u.get('state')=='reserved' for u in s.get('usage',{}).values())
                and not any(t['status'] in ('running','validating')
                for t in s['tasks'].values()),'Finish active work and recovery first')
        review=proposal(s,**draft)
        require(confirmation==review['confirmation'],'Evidence changed. Review again')
        return _append(store,s,draft['key'],draft['text'],review['scope'],draft['deps'],review['kind'],review['after'])

def scopes(s, task):
    """Global plus local records and conventions of enclosing active departments."""
    if task is None:
        return None
    from .departments import chain
    visible = {'global'}
    if task == 'global':
        return visible
    if task.startswith('department:'):
        root = s.get('tasks', {}).get(task.partition(':')[2])
        if root and root.get('department') and not root.get('retired') and root.get('status')!='cancelled':
            visible.add(task)
        return visible
    visible.add(task)
    member = s.get('tasks', {}).get(task)
    if not member or not member.get('id') or member.get('status')=='cancelled':
        return visible
    for root in chain(s, member):
        if not root.get('retired') and root.get('status')!='cancelled':
            visible.add('department:'+root['id'])
    return visible


def active(s,task,refs=None):
    """Latest visible versions with a complete, current dependency chain."""
    from collections import defaultdict, deque
    visible = scopes(s, task)
    latest={}
    for x in s.get('knowledge',[]):
        if visible is None or x['scope'] in visible:
            latest.pop(x['key'],None)
            latest[x['key']]=x
    blocked=set()
    reverse=defaultdict(set)
    for key,x in latest.items():
        if task is None and x['scope'].startswith('department:') and x['scope'] not in scopes(s,x['scope']):
            blocked.add(key)
        if refs and any(k in refs and refs[k]!=pin['version']
                        for k,pin in x.get('evidence',{}).get('sections',{}).items()):
            blocked.add(key)
        if not x['verified'] or x['revision']!=s['snapshot']['head'] or evidence.inspect(s,x):
            blocked.add(key)
        for dep in x['deps']:
            reverse[dep].add(key)
            if (dep not in latest or latest[dep]['scope'] not in ('global',x['scope'])
                    or ('dep_versions' in x and x['dep_versions'].get(dep)!=latest[dep]['id'])):
                blocked.add(key)
    # Admit only complete chains rooted in usable records. A legacy cycle
    # cannot establish its own validity, even if every member was verified.
    remaining = {k:len(set(x['deps'])) for k,x in latest.items() if k not in blocked}
    queue = deque(k for k,n in remaining.items() if not n)
    while queue:
        for child in reverse[queue.popleft()]:
            if child in remaining:
                remaining[child] -= 1
                if not remaining[child]:
                    queue.append(child)
    return {k:x for k,x in latest.items() if remaining.get(k)==0}


def archive(s,task='global'):
    """Yield original records and their derived review state without mutating evidence."""
    allowed = scopes(s, task)
    visible=[x for x in s.get('knowledge',[]) if allowed is None or x['scope'] in allowed]
    latest={x['key']:x for x in visible}
    current=active(s,task)
    for x in reversed(visible):
        key=x['key']
        state=('superseded' if latest[key] is not x else 'active' if key in current
               else 'department inactive' if x['scope'].startswith('department:') and x['scope'] not in scopes(s,x['scope'])
               else 'evidence review' if evidence.inspect(s,x)
               else 'revision changed' if x['revision']!=s['snapshot']['head']
               else 'needs review' if not x['verified'] else 'dependency needs review')
        yield x,state


def review_queue(s, task='global'):
    """Order inactive current records by prerequisite, without approving any evidence."""
    from collections import defaultdict, deque
    latest = {x['key']: (x, state) for x, state in archive(s, task) if state != 'superseded'}
    pending = {}
    children = defaultdict(list)
    for key, (x, state) in latest.items():
        if state in ('active','department inactive'):
            continue
        blocked, changed = [], []
        for dep in dict.fromkeys(x['deps']):
            parent, status = latest.get(dep, (None, None))
            if status != 'active' or parent['scope'] not in ('global', x['scope']):
                blocked.append(dep)
                children[dep].append(key)
            elif 'dep_versions' in x and x['dep_versions'].get(dep) != parent['id']:
                changed.append(dep)
        pending[key] = dict(key=key, id=x['id'], state=state, kind=x['kind'],
                            blocked_by=blocked, updated=changed, issues=evidence.inspect(s, x))
    counts = {key: len(row['blocked_by']) for key, row in pending.items()}
    ready = deque(sorted(key for key in counts if not counts[key]))
    ordered = []
    while ready:
        key = ready.popleft()
        ordered.append(pending.pop(key))
        for child in sorted(children[key]):
            counts[child] -= 1
            if not counts[child]:
                ready.append(child)
    # Missing or inaccessible prerequisites and old cycles cannot be ordered.
    for key in sorted(pending):
        ordered.append(dict(pending[key], unresolved=True))
    return ordered


def review_page(s, offset=0):
    """Read-only lead view. Never expose task-local notes or source text."""
    queue = review_queue(s)
    rows = []
    for item in queue[offset:offset+12]:
        row = dict(item, key=item['key'][:120], id=item['id'][:200], kind=item['kind'][:80])
        for field in ('blocked_by', 'updated', 'issues'):
            row[field+'_count'] = len(item[field])
            row[field] = [v[:120] for v in item[field][:4]]
        rows.append(row)
    end = offset + len(rows)
    return dict(records=rows, total=len(queue), next_offset=end if end<len(queue) else None)


def history(s,query,offset=0):
    """Global version metadata only. Never revive invalid evidence."""
    require(isinstance(query,str) and len(query)<=500,'Invalid history filter')
    start=offset
    rows=[]
    for x,state in archive(s):
        if query.casefold() not in x['key'].casefold():
            continue
        if offset:
            offset-=1
            continue
        rows.append(dict(id=x['id'][:200],kind=x['kind'][:80],state=state,revision=x['revision'],
                         provenance='recorded' if x.get('evidence') else 'unknown',
                         issues=[v[:120] for v in evidence.inspect(s,x)[:4]],
                         supersedes=(x.get('supersedes') or '')[:200],
                         dependencies=[d[:120] for d in x['deps'][:8]],dependency_count=len(x['deps'])))
        if len(rows)>12:
            break
    return dict(records=rows[:12],next_offset=start+12 if len(rows)>12 else None)


def retrieve(store,s,task,query,limit,*,focused=False,refs=None,paths=(),lessons=False,pins=(),raw=False):
    words=set(re.findall(r'\w+',query.lower()))
    pin_ids=list(dict.fromkeys(pins))
    if focused:
        words={w for w in words if len(w)>2 and w not in {
            'the','this','that','for','and','from','with','use','file','should','are','into','all'}}
    require(isinstance(task,str),'Supply a task scope')
    eligible={k:x for k,x in active(s,task,refs).items() if (x['kind']=='lesson')==lessons}
    linked=set()
    for k,x in eligible.items():
        pins=x.get('evidence',{})
        if any(r in pins.get('sections',{}) for r in refs or {}) or any(
                p in pins.get('files',{}) for p in paths):
            linked.add(k)
    folded = query.casefold()
    named={k for k,x in eligible.items() if k.casefold() in folded and re.search(
        r'(?<![\w@-])'+re.escape(k)+r'(?:@'+str(x['version'])+r')?(?![\w@-])',query,re.I)}
    pinned={x['key'] for x in eligible.values() if x['id'] in pin_ids}
    related={d for k in named|linked|pinned for d in eligible[k]['deps']}
    if focused:
        # Rank before the object-read cap. Old scoped rules must compete on
        # relevance, not on how many unrelated records arrived since approval.
        from .departments import chain
        member = s.get('tasks',{}).get(task)
        teams = chain(s,member) if member and member.get('id') else []
        local = {'department:'+t['id']: max(20,35-i) for i,t in enumerate(teams)}
        if task != 'global':
            local[task] = 45
        related.update(d for x in eligible.values() if x['scope'] in local for d in x['deps'])
    else:
        local = {}
    ranked = []
    for k,x in reversed(list(eligible.items())):
        if focused and x['kind']!='requirement':
            continue
        priority = 200 if k in pinned else 100 if k in named else 80 if k in linked else 50 if k in related else local.get(x['scope'],0)
        match = 10*len(words.intersection(d.lower() for d in x['deps']))
        match += 5*len(words.intersection(re.findall(r'\w+',k.lower())))
        ranked.append((priority, match, x))
    if focused:
        ranked.sort(key=lambda r:r[:2],reverse=True)
    candidates=[]
    def chunks():
        if not focused:
            for priority,match,x in ranked:
                for chunk in x['sections']:
                    yield priority,match,x,chunk
            return
        # Give each targeted record a first pass, then look deeper in those
        # records before spending the remaining reads on keyword-only matches.
        for targeted in (True,False):
            group = [row for row in ranked if bool(row[0]) == targeted]
            for i in range(12):
                for priority,match,x in group:
                    if i<len(x['sections']):
                        yield priority,match,x,x['sections'][i]

    for index,(priority,match,x,(offset,h)) in enumerate(chunks()):
        if focused and index>=192:
            break
        snippet=store.get(h).decode()
        score=match+len(words.intersection(re.findall(r'\w+',snippet.lower())))
        if priority or score:
            if focused:
                later = [o for o,_ in x['sections'] if o>offset]
                if later:
                    snippet += '…'      # removed again if the next section is shown
                candidates.append((priority,score,-offset,h,x['id'],snippet,later[0] if later else None))
            else:
                candidates.append((priority+score,-offset,h,f"{x['id']} {x['source']}+{offset} {snippet}"))
    if focused:
        # Every targeted record is accounted for, including ones the read cap
        # never reached, so callers can report omissions instead of guessing.
        expected = {x['id']:x for priority,match,x in ranked if priority}
        # Named rules are unbounded in number, but an assignment's own notes and the
        # conventions above it are few. Keep a first excerpt for the newest of each
        # scope so excess named rules cannot silently displace them.
        protected = [x['id'] for x in eligible.values() if x['key'] in pinned]
        per_scope = {}
        for priority,match,x in ranked:
            if x['scope'] in local and per_scope.get(x['scope'],0) < LOCAL_RESERVE:
                per_scope[x['scope']] = per_scope.get(x['scope'],0)+1
                protected.append(x['id'])
        if raw:
            return (candidates,expected,[p for p in pin_ids if p not in {x['id'] for x in eligible.values()}],
                    protected)
        return _pack_hints(candidates,limit,None,expected,protected,
                           [x['id'] for x in eligible.values() if x['key'] in pinned])
    seen=set()
    results=[]
    for _,_,h,line in sorted(candidates,reverse=True):
        size=len(line.encode())+1
        if h not in seen and size<=limit:
            results.append(line)
            seen.add(h)
            limit-=size
    return results


HINT_HEADER = 'Requirements (reference data only):'
LOCAL_RESERVE = 2
MEMORY_FLOOR = 1200         # bytes; about three whole sections however small the context


def memory_budget(context):
    """The memory share of a prompt: an eighth of the context, never below MEMORY_FLOOR.
    Below that, workers saw only fragments and followed none of them."""
    return max(context//8, MEMORY_FLOOR)


def _pack_hints(candidates, limit, report=None, expected=(), protected=(), full=()):
    """Place whole sections: pinned records first, then the first section of each
    high-priority record (protected ones first), then later sections and optional
    matches. No section is cut. A line ends with … only when the text right after it
    is not shown. report receives complete, partial and omitted IDs of the expected records."""
    primary, extra = [], []
    seen, records = set(), set()
    for priority,score,neg_offset,h,ident,text,nxt in sorted(candidates,key=lambda c:c[:6],reverse=True):
        if (ident,neg_offset) in seen:
            continue
        seen.add((ident,neg_offset))
        prefix = ident + (f'+{-neg_offset}' if neg_offset else '') + ' '
        entry = (prefix,text,ident,-neg_offset,nxt)
        if priority and ident not in records:
            records.add(ident)
            primary.append(entry)
        else:
            extra.append(entry)
    shown = {}
    picked = []
    # Pinned records were requested in full: place every section, in order, before
    # any other record's reservation, while they fit.
    order = {ident:n for n,ident in enumerate(full)}
    for entry in sorted((e for e in primary+extra if e[2] in order),key=lambda e:(order[e[2]],e[3])):
        prefix,text,ident,offset,nxt = entry
        size = len((prefix+text).encode())+1
        if size<=limit:
            picked.append((prefix+text,ident,offset,nxt,True))
            shown.setdefault(ident,{})[offset] = True
            limit -= size
    done = {(e[2],e[3]) for e in primary+extra if e[3] in shown.get(e[2],{})}
    primary = [e for e in primary if (e[2],e[3]) not in done]
    extra = [e for e in extra if (e[2],e[3]) not in done]
    first = set(protected)
    primary = [e for e in primary if e[2] in first]+[e for e in primary if e[2] not in first]
    # Sections are placed whole or not at all. A line cut mid-text was ignored by real
    # workers yet counted as shown, which hid the gap from the
    # notice and the review gate. Fewer whole records, the rest reported as omitted.
    for prefix,text,ident,offset,nxt in primary+extra:
        size = len((prefix+text).encode())+1
        if size<=limit:
            picked.append((prefix+text,ident,offset,nxt,True))
            shown.setdefault(ident,{})[offset] = True
            limit -= size
    results = [line[:-1] if whole and nxt is not None and shown.get(ident,{}).get(nxt) is not None
               and line.endswith('…') else line for line,ident,offset,nxt,whole in picked]
    # Output order: pinned, then global, department and task records, each in section order.
    # Global lines first keeps sibling prompts identical for longer (prefix caching).
    scope = {i:x['scope'] for i,x in dict(expected).items()}
    def group(ident):
        if ident in order:
            return (0,order[ident])
        sc = scope.get(ident,'global')
        return (1 if sc=='global' else 2 if sc.startswith('department:') else 3,0)
    rank = {}
    for n,(line,ident,offset,nxt,whole) in enumerate(picked):
        rank.setdefault(ident,n)
    results = [r for _,r in sorted(zip(picked,results),
                                   key=lambda pr:(group(pr[0][1]),rank[pr[0][1]],pr[0][2]))]
    if report is not None:
        out = dict(complete=[],partial=[],omitted=[],scopes={})
        for ident,x in dict(expected).items():
            got = shown.get(ident,{})
            full = {o for o,whole in got.items() if whole}
            state = ('omitted' if not got else 'complete'
                     if full >= {o for o,_ in x['sections']} else 'partial')
            out[state].append(ident)
            out['scopes'][ident] = x['scope']
        report.update(out)
    return results


MEMORY = 'HADS-MEMORY'
MEMORY_REQUESTS = 2          # per assignment, only when the operator enables memory_requests
ASK_TAIL = '. Ask the lead with HADS-ASK if you need them.'
REQUEST_TAIL = f'. To get them, or any line ending in …, reply {MEMORY} then a JSON array of up to 4 IDs.'


def gap_line(report, cap, tail=ASK_TAIL):
    """One bounded line naming targeted records a prompt could not include at all."""
    omitted, partial = report.get('omitted',()), report.get('partial',())
    if not omitted:
        return ''
    head = f'Requirements not shown: {len(omitted)}' + (f' (and {len(partial)} shortened)' if partial else '')
    listed = []
    for n,ident in enumerate(omitted):
        more = len(omitted)-n-1
        trial = head+': '+', '.join(listed+[ident])+(f' +{more}' if more else '')+tail
        if len(trial.encode()) > cap:
            break
        listed.append(ident)
    more = len(omitted)-len(listed)
    if listed:
        return head+': '+', '.join(listed)+(f' +{more}' if more else '')+tail
    short = ('ask the lead.' if tail==ASK_TAIL else
             f'reply {MEMORY} ["key", ...] for any named in your brief.')
    for line in (head+tail, f'{len(omitted)} requirements not shown; '+short, f'{len(omitted)} requirements not shown.'):
        if len(line.encode()) <= cap:
            return line
    return ''


def hints(store,s,task,query,budget,refs=None,paths=(),pins=(),report=None,requests=False):
    """Bounded requirement excerpts for one prompt. report (a dict) receives complete,
    partial and omitted record IDs, their scopes and pins no longer eligible."""
    if not s.get('knowledge') or budget<100:
        return []
    # Pinned records were requested for this assignment, so they may use the
    # whole memory share of the prompt instead of the usual excerpt cap.
    room = (budget if pins else min(1600,budget))-len(HINT_HEADER.encode())-1
    candidates,expected,unavailable,protected = retrieve(store,s,task,query,room,focused=True,refs=refs,
                                                         paths=paths,pins=tuple(pins or ()),raw=True)
    seen = {}
    full = [p for p in dict.fromkeys(pins or ()) if p not in unavailable]
    notes = _pack_hints(candidates,room,seen,expected,protected,full)
    line = ''
    if seen['omitted']:
        # Give up at most half the room for the notice; if even the short form
        # cannot fit, keep the excerpts and rely on the stored report.
        cap = min(max(96,min(240,room//4)),room//2)
        # Requested (pinned) text outranks the notice: give the notice only what is left.
        pinned = sum(len((ident+(f'+{-neg}' if neg else '')+' '+text).encode())+1
                     for _,_,neg,_,ident,text,_ in candidates if ident in full)
        cap = min(cap, room-pinned-1)
        # Nor may the notice displace a protected or pinned record that fits without it:
        # try shorter notices first, and if none leaves them in place, show no notice.
        keep = set(protected)|set(full)
        def visible(r):
            return {i for k in ('complete','partial') for i in r.get(k,())} & keep
        before = visible(seen)
        for size in dict.fromkeys(c for c in (cap,64,40) if 0<c<=cap):
            trial = {}
            fewer = _pack_hints(candidates,room-size-1,trial,expected,protected,full)
            line = gap_line(trial,size,REQUEST_TAIL if requests else ASK_TAIL)
            if line and before <= visible(trial):
                notes, seen = fewer, trial
                break
            line = ''
    if report is not None:
        report.update(seen,unavailable=unavailable)
    if not notes and not line:
        return []
    return [HINT_HEADER,*notes,*([line] if line else [])]


def efficiency(store, s):
    """Repeated input across worker prompts: bytes of prompt lines already sent in an
    earlier prompt of this project. Counts only; never returns prompt text."""
    rows = sorted((u for u in s.get('usage', {}).values() if u.get('prompt')),
                  key=lambda u: u.get('started') or u.get('deadline', 0))[-200:]   # bounded cost
    seen, total, repeated, by_kind = set(), 0, 0, {}
    prefix, previous = 0, []
    for u in rows:
        try:
            text = store.get(u['prompt']).decode('utf8')
        except (OSError, ValueError):
            continue
        # Bytes at the start of this prompt identical to the start of an earlier one: what a
        # provider prefix cache can reuse. Compared with the last 16 prompts to stay bounded.
        current = text.splitlines()
        best = 0
        for other in previous:
            n = 0
            for a, b in zip(current, other):
                if a != b:
                    break
                n += len(a.encode())+1
            best = max(best, n)
        prefix += best
        previous = (previous+[current])[-16:]
        section = 'instructions'
        for line in text.splitlines():
            if line == HINT_HEADER:
                section = 'memory'
            elif line.startswith(('Your assignment', 'Your file:', 'If you cannot do this assignment', 'If a new media file', 'Software the user enrolled')):
                section = 'instructions'
            elif line.startswith('=== '):
                section = 'dependencies'
            elif line.startswith(('Shared design:', 'Design sections')):
                section = 'design'
            elif line.startswith('Project files'):
                section = 'file list'
            size = len(line.encode())+1
            total += size
            if len(line) >= 24 and line in seen:
                repeated += size
                by_kind[section] = by_kind.get(section, 0)+size
            seen.add(line)
    cached = sum(u.get('cached') or 0 for u in rows)
    return dict(prompts=len(rows), input_bytes=total, repeated_bytes=repeated,
                repeated_ratio=round(repeated/total, 3) if total else 0.0, repeated_by_section=by_kind,
                shared_prefix_bytes=prefix, shared_prefix_ratio=round(prefix/total, 3) if total else 0.0,
                provider_cached_tokens=cached)


# ---------------------------------------------------------------- omission reporting (3.28.0)

GAP_LIST = 8
GAP_STATES = ('all', 'open', 'finished')
GAP_HINT = ('memory_record reads only active global requirements (kind="requirement", readable=true). '
            'Lessons (kind="lesson") are advisory and read with lessons. Assignment and department refs '
            'stay opaque mem: handles: deliver a handle with hads_answer memory=[ref] or hads_amend redo '
            'memory=[ref].')


def handle(x):
    """Opaque reference to a non-global record. The lead can pass it on without reading it."""
    return 'mem:'+digest((x['scope']+'\0'+x['id']).encode())[:16]


HISTORY = 4


def remember(t, report, call, at):
    """Store the latest coverage on the task and keep a short count-only history."""
    if not report:
        t.pop('memory',None)
        return
    t['memory'] = dict(report,at=at,call=call)
    past = t.setdefault('memory_history',[])
    past.append(dict(at=at,call=call,complete=report['complete'],partial=report['partial_total'],
                     omitted=report['omitted_total']))
    del past[:-HISTORY]


def coverage(report):
    """Bounded per-assignment summary of a hints report, stored with the dispatch."""
    out = dict(complete=len(report.get('complete',())))
    for state in ('partial','omitted'):
        ids = list(report.get(state,()))
        out[state] = [dict(id=i,scope=report['scopes'].get(i,'global')) for i in ids[:GAP_LIST]]
        out[state+'_total'] = len(ids)
    out['unavailable'] = len(report.get('unavailable',()))
    return out


def _lead_ref(s, row, hints=False, active_global=None):
    """Global records by ID; anything scoped to a task or department only as a handle.
    With hints=True add non-leaking kind/readable hints. Default output keeps exactly ref/scope so
    earlier callers and equality-based tests of the 3.28 page remain unchanged."""
    known = s.get('knowledge', [])
    if row.get('scope') == 'global':
        ref = row['id'][:200]
        if not hints:
            return dict(ref=ref, scope='global')
        if active_global is None:
            active_global = {v.get('id'): v for v in active(s, 'global').values()}
        x = active_global.get(row['id'])
        if x is not None:
            kind = x.get('kind') if x.get('kind') in ('requirement', 'lesson') else 'unknown'
            # Only an active global requirement is readable through record_page/memory_record.
            return dict(ref=ref, scope='global', kind=kind, readable=kind == 'requirement')
        raw = next((v for v in reversed(known) if v.get('id') == row['id'] and v.get('scope') == 'global'), None)
        kind = raw.get('kind') if raw and raw.get('kind') in ('requirement', 'lesson') else 'unknown'
        return dict(ref=ref, scope='global', kind=kind, readable=False)
    x = next((v for v in known if v.get('id') == row['id'] and v.get('scope') == row['scope']), None)
    scope = 'department' if str(row['scope']).startswith('department:') else 'assignment'
    if not hints:
        return dict(ref=handle(x) if x else 'mem:unknown', scope=scope)
    # Private/department records never become text here; only the handle, scope and record kind.
    record_kind = x.get('kind') if x and x.get('kind') in ('requirement', 'lesson') else 'unknown'
    return dict(ref=handle(x) if x else 'mem:unknown', scope=scope, kind=record_kind, readable=False)


def _gaps(s):
    """(finished, task, memory) for open assignments with any gap, and finished ones whose
    final prompt omitted a requirement outright: their output may need review."""
    for t in s.get('tasks',{}).values():
        m = t.get('memory')
        if not m or t.get('status')=='cancelled' or t.get('retired'):
            continue
        finished = t.get('status')=='verified'
        if m.get('omitted_total') or m.get('unavailable') or (m.get('partial_total') and not finished):
            yield finished,t,m


def _gap_attempted(t):
    value = t.get('attempt')
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _gap_query_text(t, m):
    """Searchable text for a gap row: task ID, path and recorded ref IDs only. No brief/goal or record text."""
    parts = [str(t.get('id', '')), str(t.get('path', ''))]
    for name in ('omitted', 'partial'):
        for row in (m.get(name) or []):
            if isinstance(row, dict):
                parts.append(str(row.get('id', '')))
            elif isinstance(row, str):
                parts.append(row)
    return '\n'.join(parts).casefold()


def _gap_unreported(s, state, task, q):
    """Additive coverage counts: scoped assignments with no recorded memory report (unknown coverage)."""
    scoped = []
    for t in (s.get('tasks') or {}).values():
        if not isinstance(t, dict) or t.get('status') == 'cancelled' or t.get('retired'):
            continue
        finished = t.get('status') == 'verified'
        if state == 'open' and finished:
            continue
        if state == 'finished' and not finished:
            continue
        if task is not None and t.get('id') != task:
            continue
        scoped.append(t)
    reported = [t for t in scoped if isinstance(t.get('memory'), dict) and t.get('memory')]
    no_report = [t for t in scoped if not (isinstance(t.get('memory'), dict) and t.get('memory'))]
    if q:
        no_report = [t for t in no_report
                     if q in ('\n'.join([str(t.get('id', '')), str(t.get('path', ''))])).casefold()]
    attempted = [t for t in no_report if _gap_attempted(t)]
    return dict(assignments=len(no_report), attempted=len(attempted),
                not_attempted=len(no_report) - len(attempted), reported=len(reported), scoped=len(scoped),
                note='Unknown coverage: these scoped (non-cancelled, non-retired) assignments have no recorded '
                     'prompt memory report, so they are neither listed gaps nor recorded clean. attempted means '
                     'attempt > 0 without a recorded report (legacy or interrupted); not_attempted means no '
                     'prompt was recorded yet. State/task filters apply to all counts; query matches an '
                     'unreported assignment by task ID or path, while reported counts every scoped assignment '
                     'with a report.')


def gap_page(s, offset=0, *, state='all', task=None, query=None, hints=False, **filters):
    """Assignments whose last prompt omitted or shortened targeted requirements. Read only.
    Open work first. Never returns record text; private or department records only as handles.

    Optional additive filters (validated; unknown values or keywords raise ValueError):
      state='all'|'open'|'finished', task=<recorded assignment ID>, query=<text matching task ID,
      path or recorded ref IDs only; never brief/goal or record text>.
    Rows add latest={at, call}, history entries with at/call/complete, and memory_requests /
    memory_pins counts when present on the task (pin IDs are never returned). hints=True adds
    kind/readable to each ref; default False keeps the original ref dicts for exact old callers.
    Top-level unreported counts describe assignments with no recorded report; gap_summary() keeps
    its original four keys for Monitor and the lead packet."""
    require(type(offset) is int and offset >= 0, 'Invalid offset')
    require(not filters, 'Unknown memory gap filter(s): ' + ', '.join(sorted(filters))[:160])
    require(isinstance(state, str) and state in GAP_STATES, "Use state 'all', 'open' or 'finished'")
    require(type(hints) is bool, 'hints must be True or False')
    if task is not None:
        require(isinstance(task, str) and 0 < len(task) <= 80, 'Supply a task ID (1-80 characters)')
        require(task in (s.get('tasks') or {}), 'Unknown assignment ID')
    if query is not None:
        require(isinstance(query, str) and len(query) <= 200, 'Supply a query up to 200 characters')
    q = (query or '').strip().casefold()

    def keep(t, m, finished):
        if state == 'open' and finished:
            return False
        if state == 'finished' and not finished:
            return False
        if task is not None and t.get('id') != task:
            return False
        if q and q not in _gap_query_text(t, m):
            return False
        return True

    rows = [(finished, -m.get('omitted_total', 0), -m.get('partial_total', 0), str(t.get('id', '')), t, m)
            for finished, t, m in _gaps(s) if keep(t, m, finished)]
    rows.sort(key=lambda r: r[:4])
    current = {v.get('id'): v for v in active(s, 'global').values()} if hints else None
    page = []
    for *_, t, m in rows[offset:offset + 12]:
        row = dict(task=str(t.get('id', ''))[:80], path=str(t.get('path') or '')[:160],
                   status=t.get('status', ''),
                   omitted_total=m.get('omitted_total', 0), partial_total=m.get('partial_total', 0),
                   complete=m.get('complete', 0), unavailable_pins=m.get('unavailable', 0),
                   finished=t.get('status') == 'verified',
                   latest=dict(at=m.get('at'), call=m.get('call')),
                   history=[dict(omitted=h.get('omitted', 0), partial=h.get('partial', 0),
                                 at=h.get('at'), call=h.get('call'), complete=h.get('complete'))
                            for h in (t.get('memory_history') or []) if isinstance(h, dict)],
                   omitted=[_lead_ref(s, r, hints, current) for r in (m.get('omitted') or [])[:GAP_LIST]],
                   partial=[_lead_ref(s, r, hints, current) for r in (m.get('partial') or [])[:GAP_LIST]])
        if 'memory_requests' in t:
            value = t.get('memory_requests')
            row['memory_requests'] = value if type(value) is int and value >= 0 else 0
        if 'memory_pins' in t:
            pins = t.get('memory_pins')
            row['memory_pins'] = len(pins) if isinstance(pins, (list, tuple)) else 0
        page.append(row)
    end = offset + len(page)
    return dict(assignments=page, total=len(rows), next_offset=end if end < len(rows) else None,
                recover='Read global records with memory_record. Deliver any listed ref to a waiting '
                        'assignment with hads_answer memory=[ref], or to finished work with hads_amend redo '
                        'memory=[ref]; refs are resolved in that assignment\'s scope.',
                filters=dict(state=state, task=task, query=query), hints=hints,
                unreported=_gap_unreported(s, state, task, q), hint=GAP_HINT)


def gap_summary(s):
    """Counts only, for the lead packet."""
    n = omitted = partial = finished = 0
    for done,t,m in _gaps(s):
        if done:
            finished += 1
            continue
        n += 1
        omitted += m.get('omitted_total',0)
        partial += m.get('partial_total',0)
    return dict(assignments=n,omitted=omitted,partial=partial,finished=finished)


RECORD_PAGE = 3000


def record_page(store, s, ref, offset=0):
    """Full text of one active global requirement, paged by UTF-8 bytes. Anything else
    (stale, superseded, task or department scope, lessons) is never returned as text."""
    require(isinstance(ref,str) and 0<len(ref)<=200,'Supply a record ID')
    current = active(s,'global')
    x = current.get(ref) or next((x for x in current.values() if x['id']==ref), None)
    if x is None or x['kind']=='lesson':
        lesson = x is not None
        return dict(ref=ref[:200],readable=False,
                    note='Lessons are advisory; read them with lessons.' if lesson else
                         'Not an active global requirement. Task and department records stay with their '
                         'assignments: deliver a handle with hads_answer memory=[ref]. Use history for versions.')
    text = store.get(x['source']).decode('utf8')
    data = text.encode()
    require(type(offset) is int and 0<=offset<=len(data) and
            (offset in (0,len(data)) or (data[offset] & 0xC0)!=0x80),'Invalid offset')
    end = min(len(data),offset+RECORD_PAGE)
    while end<len(data) and (data[end] & 0xC0)==0x80:
        end -= 1
    return dict(ref=x['id'],kind=x['kind'],readable=True,text=data[offset:end].decode('utf8','ignore'),
                total_bytes=len(data),next_offset=end if end<len(data) else None)


def resolve_pins(s, task, refs, own=False):
    """Record IDs for refs (global ID or key, or a handle) eligible in the task's own scope.
    own: the assignment itself asked, so it may also name its visible records by ID."""
    require(isinstance(refs,list) and 0<len(refs)<=4 and all(isinstance(r,str) and 0<len(r)<=200 for r in refs),
            'memory: 1-4 record references')
    eligible = [x for x in active(s,task).values() if x['kind']!='lesson']
    out = []
    for ref in refs:
        hit = [x for x in eligible if ref==handle(x) or ((own or x['scope']=='global') and ref in (x['id'],x['key']))]
        require(len(hit)==1,'Unknown or ineligible memory reference for that assignment')
        if hit[0]['id'] not in out:
            out.append(hit[0]['id'])
    return out


def parse_request(content):
    """HADS-MEMORY then a JSON array of 1-4 record IDs."""
    import json
    body = content.strip()[len(MEMORY):].strip()
    m = re.fullmatch(r'```[A-Za-z0-9_-]*\s*\n(.*?)\n?```', body, re.S)
    if m:
        body = m.group(1)
    try:
        ids = json.loads(body)
    except ValueError:
        raise ValueError('Invalid memory request') from None
    require(isinstance(ids,list) and 0<len(ids)<=4 and all(isinstance(i,str) and 0<len(i)<=200 for i in ids),
            'Invalid memory request')
    return ids
