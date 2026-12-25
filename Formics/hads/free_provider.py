"""Supervised OpenCode CLI with separate free and one-use Go routes."""
import http.client
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import re
from .local import CLI
from .workspace import encode, require, file_hash
from .adapters import proposal

WORKER_SECONDS=180
GO_MODEL='deepseek-v4.1-flash'
GO_TARGET='opencode-go/'+GO_MODEL
GO_MODELS=('glm-5.3-flash',GO_MODEL,'minimax-m3.1-flash')
BUILD_OUTPUT=8192
BUILD_RESERVE=24576+256+BUILD_OUTPUT
RESERVATION=26880
# Go models are reasoning models. OpenCode 1.19.6 builds variants from each catalog entry's
# reasoning_options. All three Go models list "low". Without a variant the provider default
# applies and JSON mode prints nothing until a part ends, which looks identical to a hang.
GO_VARIANT='low'
# Usage rows record the worker profile so a failure under an older profile does not exclude
# the same model once the invocation settings change. Rows without a profile are legacy.
GO_PROFILE='go-low-24k-raw-relay-plain-v5'
LEGACY_PROFILE='go-default-v0'
BUILD_MAX_ATTEMPTS=8
# Hard ceiling for one Go worker. Inside it, HADS stops a worker only when its relayed stream
# stalls, so a model that is still reasoning or writing is not cut off by a fixed timer.
# Free pilot workers keep a plain 180 s timer.
GO_WORKER_SECONDS=660
FIRST_BYTE_SECONDS=150
STALL_SECONDS=120
PROGRESS_SECONDS=15
# Output room for reasoning plus the answer. The 33,024-unit reservation is unchanged: Go build
# calls split it as 8,192 input and 24,576 output instead of the reverse.
GO_OUTPUT=24576
# Build replies are the raw file, optionally in one code fence. HADS wraps it itself, so a
# JSON escaping slip in generated code can no longer reject an otherwise valid file.
REPLY='raw'
PIN='9a735720499bfaed8fc62db6f45123aebff929f33af885038068e8068da51cf5'
PREFERENCE=('deepseek-v4.1-flash-free','hy4-flash-free','subq-savant-1.4-free')


def zero_prices(tree):
    return (all(zero_prices(x) for x in tree.values()) if isinstance(tree,dict)
            else type(tree) in (int,float) and tree==0)


def eligible(catalog):
    models=[]
    for name in PREFERENCE:
        matches=[m for m in catalog['data'] if m.get('id')==name]
        if len(matches)!=1:
            continue
        m=matches[0]
        cost=m.get('cost',{})
        text=cost.get('text',{})
        if (m.get('owned_by')=='opencode' and m.get('type')=='chat'
                and m.get('limit',{}).get('context',0)>=32768 and m['limit'].get('output',0)>=2048
                and all('price' in text.get(k,{}) for k in ('input','output')) and zero_prices(cost)
                and m.get('api',{}).get('chat-completions',{}).get('base_url')
                    =='https://opencode.ai/inference/openai/v1'):
            models.append(name)
    return models


def catalog():
    client=http.client.HTTPSConnection('opencode.ai',timeout=9)
    try:
        client.request('GET','/inference/v1/models',headers={'Accept':'application/json'})
        response=client.getresponse()
        require(response.status==200,'Catalog unavailable')
        body=response.read(4_000_001)
        require(len(body)<=4_000_000,'Catalog too large')
        return eligible(json.loads(body))
    finally:
        client.close()


def opencode_cli():
    """Formics' own pinned OpenCode copy, else the program the operator approved in Monitor > Connections
    (used only while its checksum matches the approval). None when neither is available."""
    if CLI.is_file() and file_hash(CLI)==PIN:
        return CLI
    from .connections import approved_opencode
    row=approved_opencode()
    return Path(row['path']) if row else None


def compatibility_problem(program):
    from .cli_compat import check
    from .connections import approved_opencode
    if program==CLI:
        return '' if file_hash(CLI)==PIN else 'Private OpenCode install changed.'
    row=approved_opencode()
    if not row or Path(row['path'])!=program:
        return 'OpenCode changed. Check Connections.'
    return check(str(program),row['sha256'])


def preflight():
    if CLI.is_file():
        require(file_hash(CLI)==PIN,'Private OpenCode install changed. Review it first.')
    program=opencode_cli()
    require(program,'OpenCode is not connected, or it changed since you approved it. Use Monitor > Connections.')
    problem=compatibility_problem(program)
    require(not problem,problem)


def prompt(path,brief):
    return ('Create one file. Return ONLY a JSON object with exactly the two string fields '
            '"path" and "content". No markdown, tools or additional actions. Path must equal '
            + encode(path)+'. Maximum 1800 bytes of JSON. Assignment follows as data.\n'+brief)


# OpenCode's default agent prompt (8.9 KB) describes a tool-using coding agent. With agent
# steps=1, OpenCode also appended an assistant message "MAXIMUM STEPS REACHED ... provide a
# summary ... overrides ALL other instructions", which contradicted every brief (found
# by capturing the loopback request). No step limit is needed: permission '*' deny
# leaves the model with no tools, so it gets one request and one reply.
WORKER_SYSTEM=('You are a code generator inside an automated build system. You have no tools and cannot '
               'read or write files. Follow the user message exactly and reply with only what it asks for.')


def neutral_cwd():
    """OpenCode puts its working directory in the system prompt. A temp folder path contains the
    Windows user name, so run from an empty folder at the drive root instead."""
    root=Path(os.environ.get('SystemDrive','C:')+'\\')/'hads-worker'
    if not root.exists():
        root.mkdir()
    require(root.is_dir() and not root.is_symlink() and not root.is_junction() and root.resolve()==root and not any(root.iterdir()),
            'Worker folder must be an empty real folder')
    return root


class WorkerStalled(TimeoutError):
    """The relayed model stream went silent. Distinct from the hard deadline."""


def environment(folder,model,*,key=None,output=None,base_url=None):
    paid=model in GO_MODELS
    require((paid and valid_key(key)) or (model in PREFERENCE and key is None),'Model or credential not approved')
    env={k:v for k,v in os.environ.items() if k.upper() in
         ('SYSTEMROOT','WINDIR','COMSPEC','PATHEXT','LANG')}
    for k in ('HOME','USERPROFILE','XDG_DATA_HOME','XDG_CONFIG_HOME','XDG_CACHE_HOME',
              'XDG_STATE_HOME','APPDATA','LOCALAPPDATA','TEMP','TMP'):
        dest=folder/k
        dest.mkdir()
        env[k]=str(dest)
    env['PATH']=str(Path(env.get('SYSTEMROOT','C:/Windows'))/'System32')
    provider='opencode-go' if paid else 'opencode'
    target=provider+'/'+model
    if paid:
        env['OPENCODE_API_KEY']=key
        # Hard client-side ceiling matching the HADS output reservation. A truncated reply
        # fails fast with a non-stop finish instead of reasoning until the deadline.
        env['OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX']=str(output or BUILD_OUTPUT)
    config={'model':target,'small_model':target,'enabled_providers':[provider],
            'permission':{'*':'deny'},'agent':{'build':{'permission':{'*':'deny'},'prompt':WORKER_SYSTEM}},
            'share':'disabled','autoupdate':False,'mcp':{}}
    if base_url:
        require(paid and re.fullmatch(r'http://127\.0\.0\.1:\d{1,5}/v1',base_url),'Relay must be loopback')
        config['provider']={provider:{'options':{'baseURL':base_url}}}
        env['NO_PROXY']='127.0.0.1'
    env.update(OPENCODE_CONFIG_CONTENT=encode(config),OPENCODE_DISABLE_AUTOUPDATE='1',
               OPENCODE_DISABLE_DEFAULT_PLUGINS='1',OPENCODE_DISABLE_PROJECT_CONFIG='1',
               OPENCODE_DISABLE_CLAUDE_CODE='1',OPENCODE_DISABLE_MODELS_FETCH='1',
               OPENCODE_DISABLE_EXTERNAL_SKILLS='1',OPENCODE_DISABLE_LSP_DOWNLOAD='1')
    return env


def valid_key(key):
    return isinstance(key,str) and 16<=len(key)<=1024 and key.isascii() and key.isprintable() and ' ' not in key


def parse_events(raw,*,paid=False,limit=None):
    # limit: a caller that asked for long outputs (the developer bridge) may accept a larger
    # event stream; reasoning events count toward it. Production workers keep the default.
    require(0<len(raw)<=(limit or (1048576 if paid else 262144)),'Unexpected output size')
    events=[json.loads(line) for line in raw.splitlines() if line.strip()]
    require(all(e.get('type') in ('step_start','step_finish','text','reasoning') for e in events),
            'OpenCode refused the request or attempted an unexpected action')
    starts=[e for e in events if e['type']=='step_start']
    ends=[e['part'] for e in events if e['type']=='step_finish']
    require(len(starts)==len(ends)==1,'Expected one completed step')
    require(ends[0].get('reason')!='length','Reply truncated at output limit')
    require(ends[0].get('reason')=='stop','Step did not stop normally')
    cost=ends[0].get('cost')
    require(type(cost) in (float,int) and math.isfinite(cost) and cost>=0 and (paid or cost==0),
            'Unexpected or missing cost')
    counts=ends[0]['tokens']
    cache=counts.get('cache',{})
    read=cache.get('read',0)
    write=cache.get('write',0)
    reasoning=counts.get('reasoning',0)
    require(all(type(x) is int and x>=0 for x in (counts['input'],counts['output'],read,write,reasoning)),
            'Invalid usage')
    text=''.join(e['part']['text'] for e in events if e['type']=='text').strip()
    result=text,counts['input']+read+write,counts['output']+reasoning,read
    return (*result,cost) if paid else result


def stream_hint(st):
    if st['status'] and st['status']>=400:
        return f"HTTP {st['status']} from provider"
    if st['answer_chars']:
        return 'Writing answer'
    if st['reasoning_chars']:
        return 'Model reasoning'
    if st['status']:
        return 'Provider responded'
    return 'Waiting for provider' if st['requests'] else None


def stream_info(st,now):
    return dict(requests=st['requests'],status=st['status'],chunks=st['chunks'],
                reasoning_chars=st['reasoning_chars'],answer_chars=st['answer_chars'],finish=st['finish'],
                idle_seconds=round(now-st['last'],1) if st['last'] else None,error=st['error'],
                provider_error=st.get('provider_error'))


def monitored(argv,*,cwd,env,input,capture_output,timeout,creationflags,report,activity=None,first=None,idle=None):
    """Drain both streams in memory. Only fixed phase names and counters reach SQLite."""
    buffers=[bytearray(),bytearray()]
    totals=[0,0]
    lock=threading.Lock()
    def drain(pipe,i):
        while chunk:=pipe.read1(16384):
            with lock:
                totals[i]+=len(chunk)
                if i:
                    buffers[i].extend(chunk)
                    del buffers[i][:-32768]
                else:
                    buffers[i].extend(chunk[:max(0,1048577-len(buffers[i]))])
    deadline=time.monotonic()+timeout
    with subprocess.Popen(argv,cwd=cwd,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE,creationflags=creationflags) as proc:
        def send():
            try:
                with proc.stdin:
                    proc.stdin.write(input)
            except OSError:
                pass
        threads=[threading.Thread(target=drain,args=(pipe,i),daemon=True)
                 for i,pipe in enumerate((proc.stdout,proc.stderr))]
        threads.append(threading.Thread(target=send,daemon=True))
        last=None
        started=time.time()
        reported=0
        try:
            for thread in threads:
                thread.start()
            while proc.poll() is None:
                stalled=None
                if activity:
                    st=activity()
                    now=time.time()
                    if st['first'] is None and now-started>=(first or FIRST_BYTE_SECONDS):
                        stalled='No provider response'
                    elif st['last'] and now-st['last']>=(idle or STALL_SECONDS) and not st['finish']:
                        stalled='Stream stalled'
                if stalled:
                    proc.kill()
                    proc.wait()
                    for thread in threads:
                        thread.join(1)
                    with lock:
                        info=diagnostic(bytes(buffers[0]),bytes(buffers[1]))
                    info.update(hint=stalled,stream=stream_info(activity(),time.time()))
                    report('Stalled',info)
                    raise WorkerStalled(stalled)
                if time.monotonic()>=deadline:
                    proc.kill()
                    proc.wait()
                    for thread in threads:
                        thread.join(1)
                    raise subprocess.TimeoutExpired(argv,timeout,output=bytes(buffers[0]),stderr=bytes(buffers[1]))
                with lock:
                    info=diagnostic(bytes(buffers[0]),bytes(buffers[1]))
                    info.update(stdout_bytes=totals[0],stderr_bytes=totals[1])
                if activity:
                    st=activity()
                    hint=stream_hint(st)
                    if hint and not info['hint'].startswith('HTTP'):
                        info['hint']=hint
                    info['stream']=stream_info(st,time.time())
                    # Throttled: one ledger checkpoint per hint change or per PROGRESS_SECONDS.
                    due=time.time()-reported>=PROGRESS_SECONDS and st['chunks']
                else:
                    due=False
                if (info['hint']!=last and sum(totals)) or due:
                    last=info['hint']
                    reported=time.time()
                    report('OpenCode progress',info)
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            for thread in threads:
                thread.join(2)
            require(not any(t.is_alive() for t in threads),'Incomplete client streams')
            return subprocess.CompletedProcess(argv,proc.returncode,bytes(buffers[0]),bytes(buffers[1]))
        finally:
            if proc.poll() is None:
                proc.kill()

def worker_seconds(paid):
    return GO_WORKER_SECONDS if paid else WORKER_SECONDS


FENCE=re.compile(r'```[A-Za-z0-9_+-]*[ \t]*\n(.*?)\n?```',re.S)


def raw_file(req,text):
    """Raw reply: a single fenced block, else the whole reply. A legacy {path,content} object is
    also accepted. Returns the same object shape as proposal() for unchanged downstream checks."""
    body=text.strip()
    if body.startswith('{'):
        try:
            obj=proposal(req,body)
        except ValueError:
            pass
        else:
            if 'content' in obj:
                return obj
    return proposal(req,encode(dict(path=req['scope'],content=unfence(body))))


def unfence(text):
    """File text from a raw reply: the inside of a single code fence, else the whole reply. Shared by
    Go and subscription workers (Claude fenced a one-line file)."""
    body=text.strip()
    from .edits import present
    if present(body):
        return body+'\n'       # edits of a long file. Fences around the blocks do not matter, and the file itself may hold some
    blocks=FENCE.findall(body)
    if blocks:
        require(len(blocks)==1,'Multiple code blocks')
        body=blocks[0]
    elif '```' in body:
        raise ValueError('Unclosed code block')
    require(body.strip(),'Empty file')
    return body.strip('\n')+'\n'


def reply_shape(text):
    """Fixed labels describing a rejected reply. No content."""
    body=text.strip()
    labels=[]
    if not body:
        return ['empty']
    if '```' in body:
        labels.append('code fence')
    if body[0]=='{':
        labels.append('starts with brace')
    elif body[0] not in '`':
        labels.append('starts with text')
    if not body.isascii():
        labels.append('non-ASCII')
    return labels


def argv(model):
    paid=model in GO_MODELS
    args=[str(opencode_cli() or CLI),'run','--pure','--print-logs','--log-level','INFO',
          '--format','json','--title','HADS single proposal',
          '--model',('opencode-go/' if paid else 'opencode/')+model]
    if paid:
        # --thinking makes JSON mode emit a reasoning event when reasoning ends. Its text stays
        # in memory and only a fixed stage label reaches the ledger.
        args+=['--variant',GO_VARIANT,'--thinking']
    return args


def invoke(model,message,req,*,key=None):
    preflight()
    paid=model in GO_MODELS
    require((paid or model in PREFERENCE) and req['tools']==['propose'],'Unauthorized operation')
    relay=None
    activity=None
    if paid and req.get('monitor_streams'):
        from . import relay as relay_module
        relay,stats=relay_module.start(key,req.get('upstream',relay_module.UPSTREAM))
        activity=stats.snapshot
    try:
        return run_worker(model,message,req,key,paid,relay,activity)
    finally:
        if relay:
            relay.shutdown()
            relay.server_close()


def run_worker(model,message,req,key,paid,relay,activity):
    with tempfile.TemporaryDirectory(prefix='hads-worker-') as tmp:
        folder=Path(tmp)
        base=f'http://127.0.0.1:{relay.server_port}/v1' if relay else None
        env=environment(folder,model,key=key,output=req.get('output_limit') if paid else None,base_url=base)
        # No credential on argv, in the task, or in the controller's global environment.
        report=req.get('progress',lambda *args:None)
        report('Waiting for OpenCode')
        try:
            runner=monitored if req.get('monitor_streams') else subprocess.run
            options={'report':report,'activity':activity,**{k:req[k] for k in ('first','idle') if k in req}} if req.get('monitor_streams') else {}
            p=runner(argv(model),cwd=neutral_cwd() if paid else folder,env=env,input=message.encode(),
                             capture_output=True,timeout=req.get('timeout') or worker_seconds(paid),creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),**options)
        except subprocess.TimeoutExpired as exc:
            report('Timed out',diagnostic(exc.stdout,exc.stderr))
            raise
        except WorkerStalled:
            # Already reported with stream counts. TimeoutError subclasses OSError, so catch first.
            raise
        except OSError:
            report('Client launch failed')
            raise
        info=diagnostic(p.stdout,p.stderr,p.returncode)
        if activity:
            info['stream']=stream_info(activity(),time.time())
        report('Client error' if p.returncode else 'Checking response',info)
        require(not p.returncode,'OpenCode did not complete. No fallback.')
        text=''
        try:
            text,*usage=parse_events(p.stdout.decode('utf8'),paid=paid,limit=req.get('events_bytes'))
            # Autonomous projects allow larger files than the token-based output_limit in bytes.
            limit=dict(req,output_limit=req.get('reply_bytes',req['output_limit']))
            if req.get('reply')=='auto' and text.lstrip().startswith(('HADS-SPLIT','HADS-NEED')):
                obj=proposal(limit,encode(dict(path=req['scope'],content=text.strip())))
            elif req.get('reply') in ('raw','auto'):
                obj=raw_file(limit,text)
            else:
                obj=proposal(req,text)
        except ValueError as exc:
            # Keep provider-reported usage and a fixed error category. Never the reply itself.
            info=dict(info)
            info.update(hint='Reply rejected',error=type(exc).__name__,reason=getattr(exc,'msg',None) or
                        (str(exc) if str(exc) in REJECTIONS else 'Invalid reply'),
                        shape=reply_shape(text),reply_bytes=len(text.encode()),
                        reported=reported_usage(p.stdout))
            report('Reply rejected',info)
            raise
        require(not paid or key not in encode(obj),'Credential detected in response')
        return obj,*usage

def diagnostic(stdout,stderr,code=None):
    # Never store native logs, paths, text fragments or exception messages.
    out,err=stdout or b'',stderr or b''
    hint='Streams unavailable' if stdout is None or stderr is None else (
        'No client output' if not out and not err else 'Client output received')
    sample=(err[-32768:]+out[:4096]).lower()
    for token,label in [(b'quota','Quota signal'),(b'status=429','Rate limit signal'),
                        (b'"statuscode":429','Rate limit signal'),(b'rate limit','Rate limit signal'),
                        (b'status=401','Authentication signal'),(b'invalid api key','Authentication signal'),
                        (b'status=403','Access denied signal'),(b'certificate','TLS signal'),
                        (b'unauthorized','Authentication signal'),(b'enotfound','DNS signal'),
                        (b'econnrefused','Connection refused'),(b'step_start','Step started'),
                        (b'service=llm','Model client reached'),(b'service=session','Session initialized'),
                        (b'service=provider','Provider loading'),(b'service=config','Configuration loading')]:
        if token in sample:
            hint=label
            break
    # Event stages are fixed JSON type names searched across all captured stdout, since a
    # reasoning event can push later events past any short prefix.
    stages=[label for pattern,label in STAGES if pattern.search(out)]
    codes=re.findall(rb'\b(?:status(?:code)?|http(?:/\d(?:\.\d)?)?)["\s:=]+([45]\d\d)\b',sample)
    if codes:
        hint='HTTP '+codes[-1].decode()+' / '+hint
    elif b'retrying' in sample or b'retry-after' in sample:
        hint='Provider retry signal'
    elif b'etimedout' in sample or b'connect timeout' in sample:
        hint='Connection timeout'
    elif 'Step finished' in stages:
        hint='Step finished'
    elif 'Response text received' in stages:
        hint='Response text received'
    elif 'Reasoning finished' in stages:
        hint='Reasoning finished'
    return dict(stdout_bytes=len(out),stderr_bytes=len(err),exit_code=code,hint=hint,stages=stages)


def reported_usage(stdout):
    """Best effort: provider-reported tokens, cost and finish reason from step_finish. Numbers
    and a fixed reason label only."""
    out={}
    for line in (stdout or b'').splitlines():
        try:
            event=json.loads(line)
        except ValueError:
            continue
        if not isinstance(event,dict) or event.get('type')!='step_finish':
            continue
        part=event.get('part') or {}
        tokens=part.get('tokens') or {}
        cache=tokens.get('cache') or {}
        def n(x):
            return x if type(x) is int and x>=0 else 0
        out=dict(input=n(tokens.get('input'))+n(cache.get('read'))+n(cache.get('write')),
                 output=n(tokens.get('output'))+n(tokens.get('reasoning')),reasoning=n(tokens.get('reasoning')),
                 cost=part.get('cost') if type(part.get('cost')) in (int,float) else None,
                 finish=part.get('reason') if part.get('reason') in ('stop','length','tool-calls','content-filter','error','other','unknown') else 'other')
    return out


REJECTIONS={'Reply truncated at output limit','Step did not stop normally','Expected one completed step',
            'Unexpected output size','Unexpected or missing cost','Invalid usage',
            'OpenCode refused the request or attempted an unexpected action','Multiple code blocks','Unclosed code block','Empty file','Response too long','Expected object',
            'Invalid operation','Need specific question','Invalid decision'}


STAGES=[(re.compile(rb'"type":\s*"'+name+rb'"'),label) for name,label in
        [(b'step_start','Step started'),(b'reasoning','Reasoning finished'),(b'text','Response text received'),
         (b'tool_use','Tool use attempted'),(b'error','Client error event'),(b'step_finish','Step finished')]]
