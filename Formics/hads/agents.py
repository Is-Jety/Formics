"""Worker agents the operator added in Monitor > Connections, beyond Claude Code, Codex and OpenCode Go.

Types
- openai: any OpenAI-compatible chat API (OpenAI, OpenRouter, DeepSeek, Groq, Mistral, a local Ollama or LM Studio...)
- anthropic: the Anthropic Messages API
- cli: a command-line program that reads the prompt on stdin and prints the answer (approved by checksum)

Stored per installation in state/_agents.json (no secrets). Keys live in Windows Credential Manager as
Formics.Agent.<id>, or in the environment variable FORMICS_KEY_<ID> (Linux, scripts, tests). Every added agent is a
manual engine: each request is approved by the operator, like Claude Code and Codex workers.
"""
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from .workspace import require

FILE = '_agents.json'
TYPES = {'openai': 'API provider (OpenAI-compatible)', 'anthropic': 'Anthropic API', 'cli': 'Command-line agent'}
ANTHROPIC_URL = 'https://api.anthropic.com'
ID = re.compile(r'[a-z][a-z0-9-]{1,23}')
MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@-]{0,119}')
OVERHEAD = {'openai': 256, 'anthropic': 256, 'cli': 4096}


def _home():
    from .store import HOME
    return HOME


def load():
    p = _home()/FILE
    try:
        data = json.loads(p.read_text(encoding='utf8')) if p.is_file() else {}
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict) and ID.fullmatch(k)}


def ids():
    return list(load())


def get(agent):
    return load().get(agent)


def _reserved():
    from .free_provider import GO_MODELS
    from .agent_clients import DEFAULTS
    return {'opencode-go', 'auto', *DEFAULTS, *GO_MODELS}


def validate(cfg):
    require(isinstance(cfg, dict), 'Expected settings')
    require(ID.fullmatch(cfg.get('id', '')) and cfg['id'] not in _reserved(),
            'Name: 2-24 lowercase letters, digits or hyphens, not codex, claude or a Go model')
    require(cfg.get('type') in TYPES, 'Choose a type')
    models = cfg.get('models')
    require(isinstance(models, list) and 1 <= len(models) <= 20 and all(isinstance(m, str) and MODEL.fullmatch(m) for m in models),
            'List 1-20 model names, separated by commas')
    for field in ('price_in', 'price_out'):
        v = cfg.get(field)
        require(v is None or (type(v) in (int, float) and 0 <= v <= 10000), 'Prices are USD per million tokens, or blank')
    require(cfg.get('context') is None or (type(cfg['context']) is int and 8192 <= cfg['context'] <= 10_000_000),
            'Context window: blank or 8192 or more tokens')
    if cfg['type'] == 'cli':
        program = Path(cfg.get('program', ''))
        require(program.is_absolute() and program.is_file(), 'Choose the program file')
        args = cfg.get('args', [])
        require(isinstance(args, list) and len(args) <= 24 and all(isinstance(a, str) and len(a) <= 400 for a in args),
                'Up to 24 arguments')
    else:
        url = cfg.get('base_url') or (ANTHROPIC_URL if cfg['type'] == 'anthropic' else '')
        u = urlparse(url)
        local = u.hostname in ('127.0.0.1', 'localhost', '::1')
        require(u.scheme == 'https' or (u.scheme == 'http' and local),
                'Base URL must use https, or http only for this computer (localhost)')
        require(u.hostname and not u.username and not u.password and not u.query and not u.fragment, 'Invalid base URL')
        cfg['base_url'] = url.rstrip('/')
        require(type(cfg.get('needs_key', True)) is bool, 'Invalid key setting')
    return cfg


def add(cfg, key=None):
    """Add or replace an agent. For cli the program is approved now: its checksum is recorded."""
    from .workspace import file_hash
    cfg = validate(dict(cfg))
    if cfg['type'] == 'cli':
        cfg['sha256'] = file_hash(Path(cfg['program']))
    cfg['added'] = time.time()
    if key:
        save_key(cfg['id'], key)
    data = load()
    data[cfg['id']] = cfg
    home = _home()
    home.mkdir(parents=True, exist_ok=True)
    (home/FILE).write_text(json.dumps(data, indent=1), encoding='utf8')
    return cfg


def remove(agent):
    data = load()
    data.pop(agent, None)
    (_home()/FILE).write_text(json.dumps(data, indent=1), encoding='utf8')
    try:
        from . import go_vault
        go_vault.remove_secret(target(agent))
    except Exception:
        pass


def target(agent):
    return 'Formics.Agent.'+agent


def env_name(agent):
    return 'FORMICS_KEY_'+agent.upper().replace('-', '_')


def save_key(agent, key):
    from . import go_vault
    go_vault.save_secret(target(agent), key)


def key(agent):
    """The agent's key, or None. Environment first (Linux, scripts, tests), then Windows Credential Manager."""
    value = os.environ.get(env_name(agent))
    if value:
        return value
    try:
        from . import go_vault
        return go_vault.load_secret(target(agent))
    except Exception:
        return None


def ready(cfg):
    """(usable, detail) without contacting the agent."""
    if cfg['type'] == 'cli':
        from .workspace import file_hash
        p = Path(cfg['program'])
        if not p.is_file():
            return False, 'Program missing'
        return (True, 'Ready') if file_hash(p) == cfg.get('sha256') else (False, 'Program changed since you added it')
    if cfg.get('needs_key', True) and not key(cfg['id']):
        return False, 'No key saved'
    return True, 'Ready'


def cost(cfg, inp, out):
    """USD for measured tokens when the operator gave prices, else None (unknown, never zero)."""
    if cfg.get('price_in') is None or cfg.get('price_out') is None:
        return None
    return round(inp*cfg['price_in']/1e6 + out*cfg['price_out']/1e6, 6)
