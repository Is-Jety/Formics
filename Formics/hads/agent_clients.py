"""Local worker adapters. Only controller code can select an executable or arguments."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Protocol

from .context import safe
from .workspace import require

DEFAULTS = {'codex': 'gpt-5.6-luna', 'claude': 'haiku'}
SYSTEM = 'Return only the requested text. Do not use tools, inspect files, delegate, or add Markdown fences.'
TIMEOUT = 100
MAX_REPLY = 196608


@dataclass(frozen=True)
class Request:
    model: str
    prompt: str
    scope: str
    client: str = ""
    reserve: int = 0          # tokens held for this request (hads.reservations)
    usd: float = 0.0          # Go dollars held; zero for subscriptions
    reason: str = ""          # why this model was chosen


@dataclass(frozen=True)
class Reply:
    content: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int = 0
    estimated_usd: float | None = None
    actual_model: str = ''


@dataclass(frozen=True)
class Capabilities:
    """What an adapter offers. Routing and reservations read this instead of provider names."""
    client: str
    kinds: tuple = ('text', 'code')
    tools: bool = False             # workers never get tools; kept explicit for future adapters
    output_cap: bool = False        # the client enforces the output bound itself
    cancel: bool = True             # a running request can be stopped
    usage: bool = True              # reports input and output tokens
    cost: bool = False              # reports a cost figure
    billing: str = 'subscription'   # subscription, metered or local


CAPABILITIES = {
    'codex': Capabilities('codex'),
    'claude': Capabilities('claude', cost=True),
    'opencode-go': Capabilities('opencode-go', output_cap=True, cost=True, billing='metered'),
}

# Structured failure categories shared by every adapter. Recorded on usage rows as failure_category.
FAILURES = ('unavailable', 'auth', 'timeout', 'cancelled', 'limit', 'protocol', 'rejected', 'provider')


class ClientUnavailable(ValueError):
    """The client is not installed in a supported location."""


class Cancelled(RuntimeError):
    """The operator stopped the request while it ran."""


def category(exc):
    """Map any adapter or check failure to one of FAILURES. Never inspects reply content."""
    text = str(exc)
    if isinstance(exc, Cancelled):
        return 'cancelled'
    if isinstance(exc, ClientUnavailable):
        return 'unavailable'
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return 'timeout'
    if 'syntax check failed' in text:           # the rest quotes the parser, which may name anything
        return 'rejected'
    if 'login required' in text or 'credential' in text.lower():
        return 'auth'
    if 'limit' in text.lower() or 'Usage outside' in text:
        return 'limit'
    if text.startswith(('Incomplete', 'Unexpected', 'Expected one', 'Invalid usage', 'Invalid cost', 'Invalid answer')):
        return 'protocol'
    if isinstance(exc, ValueError):
        return 'rejected'
    return 'provider'


class Worker(Protocol):
    capabilities: Capabilities
    def generate(self, request: Request, cancel=None) -> Reply: ...


def executable(client):
    home = Path.home()
    local = home/'AppData/Local'
    if client == 'codex':
        paths = [local/'Programs/OpenAI/Codex/bin/codex.exe', home/'.local/bin/codex.exe']
    elif client == 'claude':
        versions = [p for p in (local/'Claude-Data').glob('*/claude-code/*/*/claude.exe')
                    if re.fullmatch(r'\d+\.\d+\.\d+', p.parents[1].name)]
        paths = [home/'.local/bin/claude.exe', *sorted(versions, reverse=True,
                 key=lambda p: tuple(map(int, p.parents[1].name.split('.'))))]
    else:
        raise ValueError('Unknown client')
    for path in paths:
        if path.is_file():
            return str(path.resolve())
    if os.name != 'nt':
        # Linux and macOS: the client's own installer puts it on PATH.
        import shutil
        found = shutil.which(client)
        if found:
            return str(Path(found).resolve())
    raise ClientUnavailable('Client not installed in a supported location')


def environment():
    allowed = {'PATH','SYSTEMROOT','WINDIR','USERPROFILE','HOMEDRIVE','HOMEPATH','LOCALAPPDATA',
               'APPDATA','TEMP','TMP','PATHEXT','PROGRAMFILES','PROGRAMFILES(X86)','COMSPEC',
               'PROGRAMDATA','SYSTEMDRIVE','USERNAME','USERDOMAIN','OS','PROCESSOR_ARCHITECTURE'}
    env = {k:v for k,v in os.environ.items() if k.upper() in allowed}
    env.update(CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1', DISABLE_AUTOUPDATER='1',
               CLAUDE_CODE_DISABLE_AUTO_MEMORY='1', CLAUDE_CODE_DISABLE_BACKGROUND_TASKS='1')
    return env


def manual(engine):
    """Every engine except OpenCode Go needs the operator's approval for each request."""
    return engine != 'opencode-go'


def arguments(client, model):
    if client not in DEFAULTS:
        from . import agents
        cfg = agents.get(client)
        require(cfg, 'Unknown agent. Add it in Monitor > Connections.')
        require(isinstance(model,str) and (model in cfg['models'] or model == 'auto'), 'Model not listed for '+client)
        # Recorded in the ledger as the call's command: never a key.
        return ([cfg['program'], *cfg.get('args', [])] if cfg['type'] == 'cli'
                else [cfg['type'], cfg['base_url'], model])
    require(isinstance(model,str) and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}',model),'Invalid model')
    if client == 'codex':
        return ['exec','--json','--ephemeral','--ignore-user-config','--skip-git-repo-check',
                '--sandbox','read-only','--color','never','--model',model,
                '-c','model_reasoning_effort="low"','-c','web_search="disabled"',
                '-c','model_provider="openai"',
                '--disable','shell_tool','--disable','multi_agent','--disable','hooks',
                '--disable','plugins','--disable','apps','-']
    require(client == 'claude','Unknown client')
    return ['-p','--output-format','json','--model',model,'--tools','','--strict-mcp-config',
            '--permission-mode','dontAsk','--disable-slash-commands','--no-session-persistence',
            '--setting-sources','','--system-prompt',SYSTEM,'--max-turns','1']


def parse(client, raw):
    require(0 < len(raw) <= 2_000_000,'Unexpected client output size')
    cost = None
    model = ''
    if client == 'codex':
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        require(events and events[-1]['type']=='turn.completed'
                and not any(e['type'] in ('turn.failed','error') for e in events) and
                sum(e['type']=='turn.completed' for e in events)==1,'Incomplete Codex turn')
        items = [e['item'] for e in events if e['type']=='item.completed']
        require(all(i['type'] in ('reasoning','agent_message') for i in items),'Unexpected client action')
        messages = [i['text'] for i in items if i['type']=='agent_message']
        require(len(messages)==1,'Expected one Codex answer')
        content = messages[0]
        u = events[-1]['usage']
        cached = u.get('cached_input_tokens',0)
        total = u['input_tokens']
    else:
        require(client=='claude','Unknown client')
        data = json.loads(raw)
        require(data.get('type')=='result' and data.get('subtype')=='success' and not data.get('is_error')
                and data.get('num_turns')==1 and data.get('stop_reason') in (None,'end_turn','stop_sequence')
                and not data.get('permission_denials'),'Incomplete Claude turn')
        content = data['result']
        u = data['usage']
        cached = u.get('cache_read_input_tokens',0)
        total = u['input_tokens'] + cached + u.get('cache_creation_input_tokens',0)
        cost = data.get('total_cost_usd')
        model = next(iter(data.get('modelUsage',{})),'')
    out = u['output_tokens']
    require(all(type(n) is int and n>=0 for n in (total,cached,out)) and cached<=total,'Invalid usage')
    require(cost is None or type(cost) in (float,int) and 0<=cost<1e6,'Invalid cost')
    require(isinstance(content,str) and content.strip() and len(content.encode())<=MAX_REPLY,'Invalid answer')
    return Reply(content,total,out,cached,cost,model)


def invoke(args, folder, payload=None, timeout=TIMEOUT, cancel=None):
    """Run a client with a deadline. cancel: an optional callable polled about once a second;
    when it returns true the process tree is stopped and Cancelled is raised."""
    import time
    options = dict(cwd=folder,env=environment(),creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    def stop(p):
        if os.name=='nt':
            subprocess.run([str(Path(os.environ['SYSTEMROOT'])/'System32/taskkill.exe'),'/PID',str(p.pid),'/T','/F'],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,**options)
        p.kill()
        p.wait()
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        p = subprocess.Popen(args,stdin=subprocess.PIPE,stdout=out,stderr=err,**options)
        deadline = time.monotonic()+timeout
        try:
            if payload:
                p.stdin.write(payload)
            p.stdin.close()
        except OSError:
            pass
        while True:
            try:
                p.wait(timeout=1)
                break
            except subprocess.TimeoutExpired:
                if cancel and cancel():
                    stop(p)
                    raise Cancelled('Request stopped') from None
                if time.monotonic()>deadline:
                    stop(p)
                    raise TimeoutError('Client timeout') from None
        if p.returncode:
            raise RuntimeError('Client exited with code '+str(p.returncode))
        out.seek(0)
        err.seek(0)
        return out.read(2_000_001),err.read(4096)


class Subscription:
    def __init__(self, client):
        self.name = client
        self.capabilities = CAPABILITIES[client]

    def signed_in(self):
        with tempfile.TemporaryDirectory() as work:
            cli = executable(self.name)
            if self.name=='codex':
                out,err = invoke([cli,'login','status'],work,timeout=15)
                return b'Logged in using ChatGPT' in out+err
            out,_ = invoke([cli,'auth','status','--json'],work,timeout=15)
            info = json.loads(out)
            return info.get('loggedIn') is True and info.get('authMethod')=='claude.ai'

    def generate(self, request, cancel=None):
        require(self.signed_in(),'Subscription login required')
        args = arguments(self.name,request.model)
        safe(request.prompt)
        require(0<len(request.prompt.encode())<=196608,'Prompt outside limits')
        prompt = (SYSTEM+'\n' if self.name=='codex' else '')+request.prompt
        with tempfile.TemporaryDirectory() as work:
            raw,_ = invoke([executable(self.name),*args],work,prompt.encode(),cancel=cancel)
        return parse(self.name,raw)


class OpenCodeGo:
    """Keep the existing relay, price checks, credential and progress callback in-process."""
    capabilities = CAPABILITIES['opencode-go']

    def __init__(self, call, key):
        self.call, self.key = call,key

    def generate(self, request, cancel=None):
        from . import free_provider
        obj,i,o,cached,cost = free_provider.invoke(request.model,request.prompt,self.call,key=self.key)
        return Reply(obj['content'],i,o,cached,cost,request.model)


class Fake:
    """Scripted adapter for acceptance tests and benchmarks. Never contacts a provider.
    script: a list of Reply objects or exceptions, consumed in order."""
    def __init__(self, script, capabilities=Capabilities('fake', billing='local')):
        self.script, self.capabilities, self.requests = list(script), capabilities, []

    def generate(self, request, cancel=None):
        require(isinstance(request, Request) and request.prompt and request.model, 'Invalid request')
        self.requests.append(request)
        if cancel and cancel():
            raise Cancelled('Request stopped')
        step = self.script.pop(0)
        if isinstance(step, BaseException):
            raise step
        require(type(step.input_tokens) is int and type(step.output_tokens) is int, 'Invalid usage')
        return step


# ---------------------------------------------------------------- agents added in Monitor > Connections

def _post(url, headers, body, timeout, cancel=None):
    import urllib.error
    import urllib.request
    if cancel and cancel():
        raise Cancelled('Request stopped')
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method='POST', headers={'Content-Type': 'application/json', **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(4_000_001)
    except urllib.error.HTTPError as e:
        e.close()
        if e.code in (401, 403):
            raise ValueError('API credential rejected') from None
        if e.code == 429:
            raise RuntimeError('Provider rate limit') from None
        raise RuntimeError(f'Provider error {e.code}') from None
    except (urllib.error.URLError, OSError) as e:
        if isinstance(getattr(e, 'reason', None), TimeoutError) or isinstance(e, TimeoutError):
            raise TimeoutError('Provider timeout') from None
        raise ClientUnavailable('Provider unreachable') from None
    require(len(raw) <= 4_000_000, 'Unexpected client output size')
    return json.loads(raw)


def _checked(content, inp, out, cached=0):
    require(isinstance(content, str) and content.strip() and len(content.encode()) <= MAX_REPLY, 'Invalid answer')
    require(all(type(n) is int and n >= 0 for n in (inp, out, cached)) and cached <= inp, 'Invalid usage')
    return content


class OpenAICompatible:
    """Any OpenAI-compatible /chat/completions endpoint. The output bound is sent as max_tokens (enforced)."""
    def __init__(self, cfg, output_limit=None):
        self.cfg, self.output_limit = cfg, output_limit
        self.capabilities = Capabilities(cfg['id'], output_cap=True, cancel=False, cost=cfg.get('price_in') is not None,
                                         billing='metered' if cfg.get('needs_key', True) else 'local')

    def generate(self, request, cancel=None):
        from . import agents
        key = agents.key(self.cfg['id'])
        require(key or not self.cfg.get('needs_key', True), 'API credential missing. Save it in Monitor > Connections.')
        body = dict(model=request.model, messages=[dict(role='system', content=SYSTEM), dict(role='user', content=request.prompt)])
        if self.output_limit:
            body['max_tokens'] = self.output_limit
        data = _post(self.cfg['base_url']+'/chat/completions', {'Authorization': 'Bearer '+key} if key else {}, body, 600, cancel)
        try:
            choice = data['choices'][0]
            if choice.get('finish_reason') == 'length':
                raise ValueError('Reply truncated at output limit')
            u = data.get('usage') or {}
            inp, out = u.get('prompt_tokens', 0), u.get('completion_tokens', 0)
            cached = (u.get('prompt_tokens_details') or {}).get('cached_tokens') or 0
            content = _checked(choice['message']['content'], inp, out, cached)
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ValueError('Unexpected reply shape') from None
        from . import agents
        return Reply(content, inp, out, cached, agents.cost(self.cfg, inp, out), str(data.get('model', request.model))[:80])


class AnthropicAPI:
    """The Anthropic Messages API. max_tokens carries the output bound (enforced)."""
    def __init__(self, cfg, output_limit=None):
        self.cfg, self.output_limit = cfg, output_limit
        self.capabilities = Capabilities(cfg['id'], output_cap=True, cancel=False, cost=cfg.get('price_in') is not None,
                                         billing='metered')

    def generate(self, request, cancel=None):
        from . import agents
        key = agents.key(self.cfg['id'])
        require(key, 'API credential missing. Save it in Monitor > Connections.')
        body = dict(model=request.model, max_tokens=self.output_limit or 8192, system=SYSTEM,
                    messages=[dict(role='user', content=request.prompt)])
        data = _post(self.cfg['base_url']+'/v1/messages', {'x-api-key': key, 'anthropic-version': '2023-06-01'}, body, 600, cancel)
        try:
            if data.get('stop_reason') == 'max_tokens':
                raise ValueError('Reply truncated at output limit')
            text = ''.join(b['text'] for b in data['content'] if b.get('type') == 'text')
            u = data['usage']
            cached = u.get('cache_read_input_tokens', 0) or 0
            inp = u['input_tokens'] + cached + (u.get('cache_creation_input_tokens', 0) or 0)
            out = u['output_tokens']
            content = _checked(text, inp, out, cached)
        except (KeyError, TypeError):
            raise ValueError('Unexpected reply shape') from None
        return Reply(content, inp, out, cached, agents.cost(self.cfg, inp, out), str(data.get('model', request.model))[:80])


class CommandLine:
    """A program that reads the prompt on stdin and prints the answer. Usage is estimated, not measured."""
    def __init__(self, cfg, output_limit=None):
        self.cfg = cfg
        self.capabilities = Capabilities(cfg['id'], usage=False, billing='local')

    def generate(self, request, cancel=None):
        from . import agents
        from .reservations import tokens
        ok, detail = agents.ready(self.cfg)
        if not ok:
            raise ClientUnavailable(detail)
        safe(request.prompt)
        args = [self.cfg['program'], *[a.replace('{model}', request.model) for a in self.cfg.get('args', [])]]
        with tempfile.TemporaryDirectory() as work:
            raw, _ = invoke(args, work, (SYSTEM+'\n\n'+request.prompt).encode(), timeout=600, cancel=cancel)
        content = raw.decode('utf8', errors='replace').strip()
        return Reply(_checked(content, 0, 0), tokens(SYSTEM+request.prompt), tokens(content), 0, None, request.model)


ADAPTERS = {'openai': OpenAICompatible, 'anthropic': AnthropicAPI, 'cli': CommandLine}


def worker(engine, output_limit=None):
    """The adapter for a manual engine: a signed-in client, or an agent added in Connections."""
    if engine in DEFAULTS:
        return Subscription(engine)
    from . import agents
    cfg = agents.get(engine)
    if not cfg:
        raise ClientUnavailable('Agent not connected. Add it in Monitor > Connections.')
    return ADAPTERS[cfg['type']](cfg, output_limit)
