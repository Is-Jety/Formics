"""Operator-owned, project-wide worker limits. No network calls during discovery."""
import json
import math
from pathlib import Path
import re
from . import agent_clients, free_provider, reservations
from .workspace import require

GO='opencode-go'
CLIENTS=('codex','claude',GO)


def all_clients():
    """The built-in clients plus every agent added in Monitor > Connections."""
    from . import agents
    return (*CLIENTS,*agents.ids())


def discover(home=None):
    home=home or Path.home()
    result={c:[] for c in CLIENTS}
    def load(path):
        try:
            if path.stat().st_size<=24_000_000:
                return json.loads(path.read_bytes())
        except (ValueError,OSError):
            pass
        return {}
    def add(client,name):
        if isinstance(name,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}',name) and name not in result[client]:
            result[client].append(name)
    for client in CLIENTS:
        try:
            if client=='codex':
                for row in load(home/'.codex/models_cache.json')['models']:
                    if row.get('visibility')=='list':
                        add(client,row['slug'])
            elif client=='claude':
                files=(home/'.claude/cache/model-catalog').glob('*.json')
                recent=max(files,key=lambda f:f.stat().st_mtime,default=None)
                if recent:
                    for row in load(recent)['catalog']['config']['models']:
                        add(client,row['id'])
            else:
                models=load(home/'.cache/opencode/models.json')['opencode-go']['models']
                for name in free_provider.GO_MODELS:
                    if name in models:
                        add(client,name)
        except (KeyError,TypeError,AttributeError,OSError):
            pass
    return result


def settings(s):
    from . import agents
    added=agents.load()
    def default(c):
        return agent_clients.DEFAULTS.get(c) or (added[c]['models'][0] if c in added else '')
    return {c:dict(dict(model=default(c),requests=None,slots=None,tokens=None,usd=None),
                   **s.get('provider_limits',{}).get(c,{})) for c in all_clients()}


def check(config):
    require(set(config)==set(all_clients()),'Missing provider')
    for client,row in config.items():
        require(set(row)=={'model','requests','slots','tokens','usd'},'Unknown limit')
        if client==GO:
            require(row['model'] in ('','auto',*free_provider.GO_MODELS),'Unsupported Go model')
        else:
            agent_clients.arguments(client,row['model'])  # 'auto' is a valid name and resolves per request
            require(row['usd'] is None or client not in agent_clients.DEFAULTS,'Subscription billing is separate')
        for field in ('requests','slots','tokens','usd'):
            n=row[field]
            if n is not None:
                require((type(n) is int or field=='usd' and type(n) is float) and 0<=n<=10**12
                        and math.isfinite(n) and (field!='slots' or n<=16),'Invalid '+field)


def save(store,previous,config):
    check(config)
    with store.edit('Provider settings','operator',acquire=True) as s:
        require(not s['owner'] and s['build']['auto']['run']['state'] not in ('starting','running'),
                'Pause active work before changing providers')
        require(settings(s)==previous,'Settings changed. Reopen the dialog.')
        s['provider_limits']=config


def usage(s,client):
    """Measured tokens and dollars once a call settles (or reports usage on failure), else its reservation."""
    rows=[u for u in s['usage'].values() if u.get('engine')==client]
    return dict(requests=len(rows),
        slots=sum(u['state']=='reserved' and u.get('generation')==s['generation'] for u in rows),
        tokens=sum(reservations.charged_tokens(u) for u in rows),
        usd=round(sum(reservations.charged_usd(u) for u in rows),6) if client==GO or client not in agent_clients.DEFAULTS else None)


def blocked(s,client,need=None):
    """Empty when the provider caps admit need (summed requests, slots, tokens and Go dollars) on top of
    current usage. Without need: the legacy single fixed call, a conservative check."""
    cfg=settings(s)[client]
    if not any(cfg[k] is not None for k in ('requests','slots','tokens','usd')):
        return ''
    need=need or reservations.legacy()
    used=usage(s,client)
    for field in ('requests','slots','tokens','usd'):
        if field=='usd' and client in agent_clients.DEFAULTS:
            continue
        if cfg[field] is not None and round(used[field]+need[field],6)>cfg[field]:
            return client+' '+field+' limit reached'
    return ''
