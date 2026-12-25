"""Which worker agents this Formics installation can use, and how to connect the rest.

Checks are local only: whether a client is installed, whether it reports being signed in, whether an OpenCode Go
key is saved. No model request is made and no key or account detail is returned. The operator connects agents in
Monitor > Connections; the lead reads this summary with hads_connections and asks the operator for what is missing.
"""
import os
import shutil
import threading
import time
from pathlib import Path

from . import agent_clients
from .paths import CONTROLLER

CACHE_SECONDS = 60
_cache = {}
_lock = threading.Lock()

INSTALL = {
    'claude': 'Install Claude Code (https://docs.anthropic.com/en/docs/claude-code/overview), then sign in.',
    'codex': 'Install the Codex CLI (https://github.com/openai/codex), then sign in.',
    'opencode-go': 'Install OpenCode yourself (https://opencode.ai), then in Monitor > Connections choose it and save an '
                   'OpenCode Go key.',
}


def _client(name):
    try:
        path = agent_clients.executable(name)
    except ValueError:
        return dict(installed=False, connected=False, detail='Not installed', how=INSTALL[name])
    try:
        signed = agent_clients.Subscription(name).signed_in()
    except Exception:
        signed = False
    return dict(installed=True, connected=bool(signed), path_known=bool(path),
                detail='Signed in' if signed else 'Installed, not signed in',
                how='' if signed else f'Sign in from Monitor > Connections ({name} login), then Recheck.')


APPROVALS = '_connections.json'   # in the state folder: operator-approved programs, by path and checksum
TESTED_OPENCODE = '1.19.6'


def _approvals():
    import json
    from .store import HOME
    p = HOME/APPROVALS
    try:
        return json.loads(p.read_text(encoding='utf8')) if p.is_file() else {}
    except (OSError, ValueError):
        return {}


def find_opencode():
    """OpenCode programs the user installed themselves, most likely first. Nothing is installed or run."""
    home = Path.home()
    exe = 'opencode.exe' if os.name == 'nt' else 'opencode'
    found = []
    on_path = shutil.which('opencode')
    if on_path:
        p = Path(on_path)
        if p.suffix.lower() in ('.cmd', '.ps1', '.bat'):   # npm shim: the real program sits beside it
            p = p.parent/'node_modules'/'opencode-ai'/'bin'/exe
        found.append(p)
    local = Path(os.getenv('LOCALAPPDATA', home))
    found += [home/'.opencode'/'bin'/exe, Path(os.getenv('APPDATA', home))/'npm'/'node_modules'/'opencode-ai'/'bin'/exe,
              local/'Programs'/'opencode'/exe, local/'Microsoft'/'WinGet'/'Links'/exe, home/'scoop'/'shims'/exe,
              home/'.bun'/'bin'/exe, home/'.local'/'bin'/exe]
    out = []
    for p in found:
        if p.is_file() and p.resolve() not in out:
            out.append(p.resolve())
    return out


def opencode_version(path):
    import subprocess
    try:
        r = subprocess.run([str(path), '--version'], capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return (r.stdout or r.stderr).strip().splitlines()[0][:40] if r.returncode == 0 else ''
    except (OSError, IndexError, subprocess.TimeoutExpired):
        return ''


def approve_opencode(path):
    """Record the operator's approval of one OpenCode program: path, checksum and version."""
    import json
    from .store import HOME
    from .workspace import file_hash
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError('OpenCode program not found')
    version = opencode_version(path)
    if not version:
        raise ValueError('That program did not report an OpenCode version')
    from .cli_compat import check
    checksum = file_hash(path)
    problem = check(str(path), checksum)
    if problem:
        raise ValueError(problem)
    data = _approvals()
    data['opencode'] = dict(path=str(path), sha256=checksum, version=version, approved=time.time())
    HOME.mkdir(parents=True, exist_ok=True)
    (HOME/APPROVALS).write_text(json.dumps(data, indent=1), encoding='utf8')
    status(refresh=True)
    return data['opencode']


def forget_opencode():
    import json
    from .store import HOME
    data = _approvals()
    data.pop('opencode', None)
    if (HOME/APPROVALS).is_file():
        (HOME/APPROVALS).write_text(json.dumps(data, indent=1), encoding='utf8')
    status(refresh=True)


def approved_opencode():
    """The approved program if it is unchanged since approval, else None."""
    from .workspace import file_hash
    row = _approvals().get('opencode')
    if not row:
        return None
    p = Path(row['path'])
    return row if p.is_file() and file_hash(p) == row['sha256'] else None


def _go():
    from . import free_provider
    program = free_provider.opencode_cli()
    source = ('Formics copy' if program and program == free_provider.CLI else
              'your OpenCode '+(approved_opencode() or {}).get('version', '') if program else '')
    try:
        from . import go_vault
        saved = go_vault.load() is not None
        store = 'Windows Credential Manager'
    except Exception:
        saved, store = False, 'unavailable on this system'
    problem = free_provider.compatibility_problem(program) if program else ''
    connected = bool(program) and saved and not problem
    detail = ('Ready ('+source+')' if connected else 'No OpenCode connected' if not program else 'No key saved')
    return dict(installed=bool(program), connected=connected, key_saved=saved, key_store=store, detail=problem or detail, effective_path=str(program or ''),
                program=source, found=[str(p) for p in find_opencode()], models=list(free_provider.GO_MODELS),
                how='' if connected else INSTALL['opencode-go'])


def status(refresh=False):
    """Cached for a minute: signed-in checks start the client CLIs."""
    with _lock:
        if not refresh and _cache.get('at', 0) > time.time()-CACHE_SECONDS:
            return _cache['rows']
    rows = {
        'claude': dict(name='Claude Code', kind='subscription worker and lead', **_client('claude')),
        'codex': dict(name='Codex', kind='subscription worker and lead', **_client('codex')),
        'opencode-go': dict(name='OpenCode Go', kind='metered worker (your Go key)', **_go()),
    }
    from . import agents
    for agent, cfg in agents.load().items():
        ok, detail = agents.ready(cfg)
        price = (f"${cfg['price_in']}/${cfg['price_out']} per M tokens" if cfg.get('price_in') is not None
                 and cfg.get('price_out') is not None else 'price unknown')
        rows[agent] = dict(name=cfg.get('label') or agent, kind=agents.TYPES[cfg['type']]+' · '+(
                           price if cfg['type'] != 'cli' else 'usage estimated'), installed=True, connected=ok,
                           detail=detail, added=True, type=cfg['type'], models=cfg['models'],
                           how='' if ok else 'Fix it in Monitor > Connections (save its key, or add the program again).')
    with _lock:
        _cache.update(at=time.time(), rows=rows)
    return rows


def for_lead(s):
    """What the lead may plan with. Never contains keys or account details."""
    from . import provider_limits
    rows = status()
    settings = provider_limits.settings(s)
    out = {}
    for key, row in rows.items():
        out[key] = dict(name=row['name'], usable=row['connected'], state=row['detail'], kind=row['kind'],
                        model_setting=settings.get(key, {}).get('model') or 'routing', assignment_model=(
                            key if key != 'opencode-go' else 'one of '+', '.join(row.get('models', []))),
                        **({'models': row['models'], 'approval': 'each request approved by the user'}
                           if row.get('added') else {}))
    return dict(agents=out, note='Plan assignments only for usable agents. If the user wants a missing one, ask them to '
                'connect it in Monitor > Connections (Connections button at the top). Never ask for keys or passwords '
                'in chat. Results are cached for a minute.')


def login_command(name):
    """Command line that opens the client's own sign-in in a new console window."""
    exe = agent_clients.executable(name)
    return [exe, 'login'] if name == 'codex' else [exe, 'auth', 'login']


def open_login(name):
    import subprocess
    args = login_command(name)
    if os.name == 'nt':
        subprocess.Popen(['cmd.exe', '/k', *args], creationflags=subprocess.CREATE_NEW_CONSOLE)
    else:
        terminal = shutil.which('x-terminal-emulator') or shutil.which('gnome-terminal')
        subprocess.Popen([terminal, '--', *args] if terminal else args, creationflags=0)   # visible on purpose: the user signs in
