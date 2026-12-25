"""One-install project hub for Formics: registry, startup choices, link/create previews and
migration preview / rehearsal / explicitly authorized apply. Local only; no network or model calls.

Design:
* The installed app folder, each project's tracked files and each project's private state stay
  separate. New one-install projects keep their state in a writable per-user data area
  (``user_home``); portable/in-place setup stays available (``portable_home``).
* Linking an existing folder never silently overwrites the operator's files. A read-only preview
  lists planned writes and conflicts. Existing lead configuration is surfaced for an explicit
  per-file decision (merge/replace-hads/append/keep). Git history and unrelated files are preserved.
* The project-scoped MCP entry point is the existing ``claude_bridge.py`` with name, identity and
  repository arguments. The MCP configuration adds the project's state home as ``HADS_HOME`` so a
  lead opened in the project folder reaches that project's ledger, not a shared one.
* Migration is rehearsed on disposable copies first: the original project and state are left
  untouched. Applying a migration or rebinding to a real project requires explicit authorization.
"""
import contextlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
import tomllib
from pathlib import Path

from .workspace import (require, digest, encode, manifest, file_hash, copy_verified, tree, git,
                        binding as repo_binding)
from .store import Store, init, uid
from . import claude_project as cp

DENY = ['Bash', 'PowerShell', 'Edit', 'Write', 'NotebookEdit', 'Agent', 'Task', 'WebFetch', 'WebSearch']
IGNORE_BASE = ['/.mcp.json', '/.claude/', '/CLAUDE.md']
IGNORE_AUTO = ['/.codex/', '/AGENTS.md']
NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
MCP = '.mcp.json'
CODEX = '.codex/config.toml'
SETTINGS = '.claude/settings.json'
CLAUDE = 'CLAUDE.md'
AGENTS = 'AGENTS.md'
IGNORE = '.gitignore'
HEX = re.compile(r'[a-f0-9]{64}')


# ---------------------------------------------------------------- state locations

def portable_home():
    """Portable layout: state beside the controller (same default as store.HOME without overrides)."""
    from .paths import WORKSPACE
    return (Path(WORKSPACE) / 'state').resolve()


def user_home(env=None):
    """Writable per-user data area for new one-install projects (unless portable/HADS_HOME is chosen)."""
    env = os.environ if env is None else env
    if env.get('FORMICS_HOME'):
        return Path(env['FORMICS_HOME']).expanduser().resolve()
    if env.get('HADS_HOME'):
        return Path(env['HADS_HOME']).expanduser().resolve()
    if str(env.get('FORMICS_PORTABLE', '')).strip().lower() in ('1', 'true', 'yes'):
        return portable_home()
    if os.name == 'nt':
        base = env.get('LOCALAPPDATA') or str(Path.home() / 'AppData' / 'Local')
    else:
        base = env.get('XDG_STATE_HOME') or str(Path.home() / '.local' / 'state')
    return (Path(base) / 'Formics' / 'state').resolve()


def search_homes(extra=()):
    """State homes a picker/open action checks, in order, deduplicated. Existing layouts keep working."""
    from . import store as store_mod
    candidates = [*extra, user_home(), store_mod.HOME, portable_home(), getattr(cp, 'STATE', store_mod.HOME)]
    out = []
    for p in candidates:
        if not p:
            continue
        q = Path(p).expanduser().resolve()
        if q not in out:
            out.append(q)
    return out


# ---------------------------------------------------------------- registry / open

def _record(home, name):
    home = Path(home).resolve()
    state_dir = home / name
    rec = dict(home=str(home), name=name, state=str(state_dir))
    try:
        b = json.loads((state_dir / 'claude.json').read_text(encoding='utf8'))
        require(isinstance(b, dict) and isinstance(b.get('repo'), str) and isinstance(b.get('id'), str),
                'Invalid project binding')
        rec.update(id=b['id'], folder=str(Path(b['repo']).resolve(strict=False)))
        store = Store(name, home)
        s = store.read()
        rec.update(profile='autonomous' if isinstance((s.get('build') or {}).get('auto'), dict) else 'supervised',
                   status='ok', events=s.get('cursor', 0))
    except Exception as exc:      # tolerate corrupt/moved projects; surface why instead of crashing the picker
        rec.update(status='unavailable', error=str(exc)[:200])
    return rec


def registry(homes=None, *, include_unavailable=True):
    """All registered projects found in the given state homes, bounded to real project folders."""
    homes = search_homes() if homes is None else [Path(h).expanduser().resolve() for h in homes]
    out, seen = [], set()
    for home in homes:
        if not home.is_dir():
            continue
        try:
            entries = sorted(home.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for p in entries:
            if not p.is_dir() or p.name.startswith('_') or not (p / 'claude.json').is_file():
                continue
            try:
                if not (p / 'ledger.sqlite').is_file():
                    continue
            except OSError:
                continue      # unreadable/locked by another user: skip, never fail the whole picker
            key = (str(home), p.name)
            if key in seen:
                continue
            seen.add(key)
            rec = _record(home, p.name)
            if include_unavailable or rec['status'] == 'ok':
                out.append(rec)
    return out


def find_linked(folder, homes=None):
    """Project record whose bound repository is this exact folder (resolved), else None."""
    target = Path(folder).expanduser().resolve(strict=False)
    for rec in registry(homes):
        if rec.get('folder') and Path(rec['folder']).resolve(strict=False) == target:
            return rec
    return None


def open_target(folder, homes=None):
    """Read-only startup lookup: linked project record (reopen it) or unlinked existing folder."""
    folder = Path(folder).expanduser().resolve(strict=False)
    if not folder.exists():
        return dict(status='invalid', folder=str(folder), error='Folder does not exist.')
    if not folder.is_dir():
        return dict(status='invalid', folder=str(folder), error='Not a folder.')
    rec = find_linked(folder, homes)
    if rec:
        return dict(status='linked' if rec['status'] == 'ok' else 'linked-unavailable',
                    project=rec, folder=str(folder))
    return dict(status='unlinked', folder=str(folder),
                note='This folder is not linked to a Formics project yet. Use Link an existing folder to preview the writes.')


# ---------------------------------------------------------------- plan helpers

def _existing_ancestor(folder):
    p = Path(folder)
    while not p.exists() and p != p.parent:
        p = p.parent
    return p


def _folder_summary(repo):
    repo = Path(repo)
    out = dict(exists=repo.exists(), is_dir=repo.is_dir() if repo.exists() else False,
               git=False, branch=None, head=None, files=None)
    if not repo.is_dir():
        return out
    try:
        out['files'] = sum(1 for p in repo.rglob('*') if p.is_file() and not p.is_relative_to(repo / '.git'))
    except OSError:
        out['files'] = None
    top = git(repo, 'rev-parse', '--show-toplevel', optional=True) or ''
    if top and Path(top).resolve() == repo.resolve():
        out['git'] = (repo / '.git').is_dir()
        if out['git']:
            out['branch'] = git(repo, 'symbolic-ref', '--short', 'HEAD', optional=True) or None
            out['head'] = git(repo, 'rev-parse', '--verify', 'HEAD', optional=True) or None
    return out


def _server(home, name, ident, repo):
    return cp.configuration(repo, name, ident, home)['mcpServers']['hads']


def _server_matches(existing, desired):
    if not isinstance(existing, dict):
        return False
    for key in ('type', 'command', 'args'):
        if existing.get(key) != desired.get(key):
            return False
    if existing.get('timeout') not in (None, desired.get('timeout')):
        return False
    env = existing.get('env') or {}
    return isinstance(env, dict) and env.get('HADS_HOME') == desired.get('env', {}).get('HADS_HOME')


def _replace_toml_hads(text, block, desired):
    """Replace the [mcp_servers.hads] table block; returns None when it cannot be replaced safely."""
    lines = text.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if line.strip() == '[mcp_servers.hads]'), None)
    if start is None:
        return None
    end = start + 1
    while end < len(lines) and not lines[end].lstrip().startswith('['):
        end += 1
    merged = ''.join(lines[:start]) + block.rstrip('\n') + '\n' + (('\n' if end < len(lines) else '') + ''.join(lines[end:]) if end < len(lines) else '')
    try:
        parsed = tomllib.loads(merged)
        got = (((parsed.get('mcp_servers') or {}).get('hads')) if isinstance(parsed.get('mcp_servers'), dict) else None)
    except Exception:
        return None
    if got != desired:
        return None
    return merged


def _plan_link(folder, home, name=None, profile='auto', design_gate=True, delegate_code=False,
               godot_playtest=False, legacy=False, kind='link', decisions=None, ident=None):
    """Pure planning. Returns planned actions, conflicts, blockers and private write instructions."""
    from . import auto, build
    from .godot_smoke import POLICY as GODOT
    from .profiles import DEFAULT as DEFAULT_PROFILE
    home = Path(home).expanduser().resolve()
    folder = Path(folder).expanduser().absolute()
    require(profile in ('auto', 'supervised') and not (legacy and profile == 'auto'), 'Unknown profile')
    require(not legacy, 'Link/create uses autonomous or supervised setup; portable/in-place legacy setup stays in formics init/new')
    if name is None:
        name = 'claude-' + uid()[:10]
    require(isinstance(name, str) and NAME.fullmatch(name), 'Use a project name of lowercase letters, digits, - or _ (max 64)')
    from .store import path_for
    state_dir = path_for(name, home)
    ident = ident or uid()
    repo = folder.resolve(strict=False)
    target = folder
    blockers, conflicts, entries, writes, managed = [], [], [], {}, {}
    actions = {}

    # -------- folder / git preconditions
    exists = target.exists()
    if target.is_symlink() or target.is_junction():
        blockers.append(dict(code='symlink', text='Choose an ordinary folder, not a link or junction.'))
    if kind == 'link':
        if not exists or not target.is_dir():
            blockers.append(dict(code='missing', text='Choose an existing folder to link.'))
        elif any(target.iterdir()):
            pass
    else:
        if exists:
            if not target.is_dir():
                blockers.append(dict(code='not_folder', text='Choose a new folder for the project.'))
            elif any(target.iterdir()):
                blockers.append(dict(code='not_empty', text='Choose a new empty folder. Existing files are never replaced.'))
    if state_dir.exists():
        blockers.append(dict(code='state_exists', text='Project key already registered in this state folder: ' + name + '. Choose another name.'))
    if success_path_conflict(repo, home):
        blockers.append(dict(code='state_inside', text='Keep the project folder and the Formics state folder separate.'))
    git_action = 'init'
    if target.is_dir():
        top = git(target, 'rev-parse', '--show-toplevel', optional=True) or ''
        if top:
            if Path(top).resolve() != repo:
                blockers.append(dict(code='nested_repo', text='Folder is inside another Git repository. Link its repository root or a separate folder.'))
            elif not (repo / '.git').is_dir():
                blockers.append(dict(code='linked_worktree', text='Use the primary checkout (a .git directory), not a linked worktree.'))
            else:
                git_action = 'existing'
    else:
        anchor = _existing_ancestor(target)
        try:
            top = git(anchor, 'rev-parse', '--show-toplevel', optional=True) or ''
        except Exception:
            top = ''
        if top:
            blockers.append(dict(code='nested_repo', text='Choose a new folder outside other Git repositories.'))
    for d in ('.claude', '.codex'):
        p = repo / d
        if p.exists() and (not p.is_dir() or p.is_symlink() or p.is_junction()):
            blockers.append(dict(code='config_dir', path=d, text='Existing ' + d + ' is not an ordinary directory; resolve it manually.'))

    # -------- desired lead configuration
    instructions = cp.INSTRUCTIONS if legacy else (auto.INSTRUCTIONS if profile == 'auto' else build.INSTRUCTIONS)
    server = _server(home, name, ident, repo)
    codex_block = cp.codex_config(server, repo)
    desired_codex = tomllib.loads(codex_block)['mcp_servers']['hads']

    def choose(rel):
        if not isinstance(decisions, dict):
            return None
        return decisions.get(rel)

    def add_write(rel, action, data, existing_text, is_managed):
        writes[rel] = dict(action=action, data=data,
                           existing_sha256=digest(existing_text.encode()) if existing_text is not None else None)
        managed[rel] = is_managed
        entries.append(dict(path=rel, action=action, bytes=len(data) if data is not None else 0,
                            sha256=digest(data) if data is not None else None,
                            existing_sha256=digest(existing_text.encode()) if existing_text is not None else None))

    def add_conflict(rel, kind_name, existing_text, options, reason, proposed_text):
        decision = choose(rel)
        if decision is not None and decision not in options:
            raise ValueError('Invalid decision for ' + rel + ': ' + str(decision)[:40] + '. Choose ' + ', '.join(options))
        row = dict(path=rel, kind=kind_name, options=options, reason=reason,
                   existing_sha256=digest(existing_text.encode()),
                   proposed_sha256=digest(proposed_text.encode()), decision=decision)
        conflicts.append(row)
        if decision is None:
            entries.append(dict(path=rel, action='conflict', bytes=len(proposed_text.encode()),
                                sha256=digest(proposed_text.encode()), options=list(options),
                                existing_sha256=seedigest(existing_text), reason=reason))
        return decision

    def seedigest(text):
        return digest(text.encode())

    # -------- .mcp.json
    p = repo / MCP
    existing = _read_text(p)
    if existing is None:
        data = (json.dumps({'mcpServers': {'hads': server}}, indent=2) + '\n')
        add_write(MCP, 'create', data, None, True)
    else:
        try:
            obj = json.loads(existing)
            require(isinstance(obj, dict), 'not an object')
            servers = obj.get('mcpServers')
            if servers is None:
                servers = {}
                obj['mcpServers'] = servers
            require(isinstance(servers, dict), 'mcpServers is not an object')
        except Exception:
            blockers.append(dict(code='mcp_invalid', path=MCP,
                                 text='Existing .mcp.json is not valid MCP JSON. Resolve it manually before linking.'))
            entries.append(dict(path=MCP, action='blocked', bytes=0, sha256=None))
        else:
            merged = dict(obj)
            merged['mcpServers'] = dict(servers)
            merged['mcpServers']['hads'] = server
            merged_text = json.dumps(merged, indent=2) + '\n'
            current = servers.get('hads')
            if current is None:
                add_write(MCP, 'merge', merged_text, existing, True)
            elif _server_matches(current, server):
                entries.append(dict(path=MCP, action='keep', bytes=0, sha256=digest(existing.encode()), managed=True))
                managed[MCP] = True
            else:
                decision = add_conflict(MCP, 'mcp', existing, ['replace-hads', 'keep'],
                                        'Existing .mcp.json already has a different "hads" MCP server entry.', merged_text)
                if decision == 'replace-hads':
                    add_write(MCP, 'merge', merged_text, existing, True)
                elif decision == 'keep':
                    entries.append(dict(path=MCP, action='keep', bytes=0, sha256=digest(existing.encode()), managed=False))
                    managed[MCP] = False

    # -------- .codex/config.toml (autonomous profile writes it; supervised updates only if it exists)
    p = repo / CODEX
    existing = _read_text(p)
    if profile == 'auto' or existing is not None:
        if existing is None:
            add_write(CODEX, 'create', codex_block, None, True)
        else:
            try:
                parsed = tomllib.loads(existing)
                servers = parsed.get('mcp_servers')
                require(servers is None or isinstance(servers, dict), 'mcp_servers is not a table')
                current = servers.get('hads') if isinstance(servers, dict) else None
            except Exception:
                blockers.append(dict(code='codex_invalid', path=CODEX,
                                     text='Existing .codex/config.toml is not valid TOML. Resolve it manually before linking.'))
                entries.append(dict(path=CODEX, action='blocked', bytes=0, sha256=None))
            else:
                if current is None:
                    merged_text = existing + ('' if existing.endswith('\n') or not existing else '\n') + ('\n' if existing.strip() else '') + codex_block
                    add_write(CODEX, 'merge', merged_text, existing, True)
                elif current == desired_codex:
                    entries.append(dict(path=CODEX, action='keep', bytes=0, sha256=digest(existing.encode()), managed=True))
                    managed[CODEX] = True
                else:
                    replaced = _replace_toml_hads(existing, codex_block, desired_codex)
                    if replaced is None:
                        blockers.append(dict(code='codex_manual', path=CODEX,
                                             text='Existing [mcp_servers.hads] in .codex/config.toml cannot be replaced safely; resolve it manually.'))
                        entries.append(dict(path=CODEX, action='blocked', bytes=0, sha256=None))
                    else:
                        decision = add_conflict(CODEX, 'codex', existing, ['replace-hads', 'keep'],
                                                'Existing .codex/config.toml already has a different "hads" MCP server table.', replaced)
                        if decision == 'replace-hads':
                            add_write(CODEX, 'merge', replaced, existing, True)
                        elif decision == 'keep':
                            entries.append(dict(path=CODEX, action='keep', bytes=0, sha256=digest(existing.encode()), managed=False))
                            managed[CODEX] = False

    # -------- instructions (CLAUDE.md, plus AGENTS.md for autonomous)
    pairs = [(CLAUDE, instructions)] + ([(AGENTS, auto.INSTRUCTIONS)] if profile == 'auto' else [])
    for rel, text_expected in pairs:
        p = repo / rel
        existing = _read_text(p)
        if existing is None:
            add_write(rel, 'create', text_expected, None, True)
        elif existing.strip() == text_expected.strip() or text_expected.strip() in existing:
            entries.append(dict(path=rel, action='keep', bytes=0, sha256=digest(existing.encode()), managed=True))
            managed[rel] = True
        else:
            appended = existing.rstrip() + '\n\n<!-- Formics lead instructions (appended by link) -->\n' + text_expected
            if not appended.endswith('\n'):
                appended += '\n'
            decision = add_conflict(rel, 'instructions', existing, ['append', 'keep'],
                                    'Existing ' + rel + ' has different lead instructions. Append Formics guidance or keep the file unchanged.', appended)
            if decision == 'append':
                add_write(rel, 'append', appended, existing, True)
            elif decision == 'keep':
                entries.append(dict(path=rel, action='keep', bytes=0, sha256=digest(existing.encode()), managed=False))
                managed[rel] = False

    # -------- .claude/settings.json
    p = repo / SETTINGS
    existing = _read_text(p)
    if existing is None:
        data = json.dumps({'permissions': {'deny': DENY}}, indent=2) + '\n'
        add_write(SETTINGS, 'create', data, None, True)
    else:
        try:
            obj = json.loads(existing)
            require(isinstance(obj, dict), 'not an object')
            perms = obj.get('permissions')
            if perms is None:
                perms = {}
                obj['permissions'] = perms
            require(isinstance(perms, dict), 'permissions is not an object')
            deny = perms.get('deny', [])
            require(isinstance(deny, list), 'deny is not a list')
        except Exception:
            blockers.append(dict(code='settings_invalid', path=SETTINGS,
                                 text='Existing .claude/settings.json is not a simple JSON permissions object; resolve it manually.'))
            entries.append(dict(path=SETTINGS, action='blocked', bytes=0, sha256=None))
        else:
            missing = [d for d in DENY if d not in deny]
            if not missing:
                entries.append(dict(path=SETTINGS, action='keep', bytes=0, sha256=digest(existing.encode()), managed=True))
                managed[SETTINGS] = True
            else:
                merged = dict(obj)
                merged['permissions'] = dict(perms)
                merged['permissions']['deny'] = list(deny) + missing
                merged_text = json.dumps(merged, indent=2) + '\n'
                decision = add_conflict(SETTINGS, 'settings', existing, ['merge', 'keep'],
                                        'Existing .claude/settings.json has different denied tools. Merge Formics denials or keep it unchanged.', merged_text)
                if decision == 'merge':
                    add_write(SETTINGS, 'merge', merged_text, existing, True)
                elif decision == 'keep':
                    entries.append(dict(path=SETTINGS, action='keep', bytes=0, sha256=digest(existing.encode()), managed=False))
                    managed[SETTINGS] = False

    # -------- .gitignore (additive only)
    p = repo / IGNORE
    existing = _read_text(p)
    additions = IGNORE_BASE + (IGNORE_AUTO if profile == 'auto' else [])
    if existing is None:
        add_write(IGNORE, 'create', '\n'.join(additions) + '\n', None, True)
    else:
        have = {line.strip() for line in existing.splitlines()}
        missing = [a for a in additions if a not in have]
        if missing:
            merged = existing
            if merged and not merged.endswith('\n'):
                merged += '\n'
            if '# Formics' not in merged:
                merged += '# Formics\n'
            merged += '\n'.join(missing) + '\n'
            add_write(IGNORE, 'merge', merged, existing, True)
        else:
            entries.append(dict(path=IGNORE, action='keep', bytes=0, sha256=digest(existing.encode()), managed=False))
            managed[IGNORE] = False

    # -------- constraints / build defaults mirror claude_project.prepare
    client_policy = auto.CLIENT_POLICY[:-1] + [GODOT] if godot_playtest else auto.CLIENT_POLICY
    constraints = client_policy if profile == 'auto' else build.POLICY
    plan = dict(kind=kind, folder=str(repo), home=str(home), name=name, id=ident, profile=profile,
                design_gate=bool(design_gate and profile == 'auto'), delegate_code=bool(delegate_code),
                godot_playtest=bool(godot_playtest), legacy=legacy,
                git=git_action, git_existing=(git_action == 'existing'),
                planned=entries, conflicts=conflicts, blockers=blockers,
                existing=_folder_summary(repo),
                state=dict(home=str(home), name=name, folder=str(state_dir), exists=state_dir.exists()),
                mcp=dict(command=server['command'], args=list(server['args']), env=dict(server.get('env') or {})),
                links=dict(bridge=str(cp.ROOT / 'claude_bridge.py'), name=name, id=ident, repo=str(repo)),
                notes=['The installed Formics bridge is project-scoped by name, identity and repository; '
                       'HADS_HOME points it at this project state folder.',
                       'Git history and unrelated files are preserved. Preview lists every planned write and any '
                       'conflicting lead configuration needs an explicit decision.'],
                _writes=writes, _managed=managed,
                _constraints=constraints, _instructions=instructions,
                _build=dict(defaults=DEFAULT_PROFILE, auto_limits=auto.DEFAULT_LIMITS))
    return plan


def success_path_conflict(repo, home):
    repo = Path(repo).resolve(strict=False)
    home = Path(home).resolve(strict=False)
    return repo.is_relative_to(home) or home.is_relative_to(repo)


def _read_text(path):
    try:
        # Preserve the exact bytes/newlines: planned existing hashes are compared with raw file hashes.
        return Path(path).read_bytes().decode('utf8')
    except FileNotFoundError:
        return None


def _public(plan):
    return {k: v for k, v in plan.items() if not k.startswith('_')}


def _status(plan):
    if plan['blockers']:
        return 'blocked'
    if any(not c.get('decision') for c in (plan.get('conflicts') or [])):
        return 'needs_decision'
    return 'ready'


# ---------------------------------------------------------------- link / create previews and apply

def link_preview(folder, home=None, name=None, profile='auto', design_gate=True, delegate_code=False,
                 godot_playtest=False, decisions=None):
    explicit = home is not None
    home = Path(home).expanduser().resolve() if home else user_home()
    folder = Path(folder).expanduser().resolve(strict=False)
    if not folder.exists() or not folder.is_dir():
        return dict(status='blocked', folder=str(folder), home=str(home),
                    planned=[], conflicts=[], blockers=[dict(code='missing', text='Choose an existing folder to link.')],
                    existing=_folder_summary(folder), state=dict(home=str(home), name=name, folder=str(home / (name or '')), exists=False))
    existing = find_linked(folder, [home] if explicit else search_homes())
    if existing and existing.get('status') == 'ok':
        return dict(status='linked', already_linked=existing, folder=str(folder), home=str(existing['home']),
                    planned=[], conflicts=[], blockers=[], notes=['This folder is already linked. Reopen that project instead of linking it again.'])
    plan = _plan_link(folder, home, name=name, profile=profile, design_gate=design_gate,
                      delegate_code=delegate_code, godot_playtest=godot_playtest, kind='link',
                      decisions=decisions)
    return dict(plan, status=_status(plan))


def create_preview(name, folder, home=None, profile='auto', design_gate=True, delegate_code=False,
                   godot_playtest=False, decisions=None):
    home = Path(home).expanduser().resolve() if home else user_home()
    folder = Path(folder).expanduser().resolve(strict=False)
    plan = _plan_link(folder, home, name=name, profile=profile, design_gate=design_gate,
                      delegate_code=delegate_code, godot_playtest=godot_playtest, kind='create',
                      decisions=decisions)
    return dict(plan, status=_status(plan))


def _apply(plan, decisions=None, confirm=False):
    from . import auto
    from .store import Store as _Store
    require(confirm is True, 'Operator confirmation is required before writing project files.')
    if plan['blockers']:
        raise ValueError('Cannot continue: ' + plan['blockers'][0]['text'])
    declared = {c['path'] for c in plan['conflicts']}
    if decisions is not None:
        require(isinstance(decisions, dict), 'decisions must be an object of path -> choice')
        unknown = set(decisions) - declared
        if unknown:
            raise ValueError('Decision given for a file that is not a listed conflict: ' + ', '.join(sorted(unknown))[:120])
    pending = [c for c in plan['conflicts'] if not isinstance(decisions, dict) or c['path'] not in decisions]
    if pending:
        raise ValueError('Conflicting lead configuration needs an explicit decision for: ' +
                         '; '.join(c['path'] + ' (' + '/'.join(c['options']) + ')' for c in pending)[:300])
    repo = Path(plan['folder'])
    home = Path(plan['home'])
    name = plan['name']
    require(not (home / name).exists(), 'Project key already registered in this state folder')
    if plan['git_existing']:
        require(repo.is_dir(), 'Project folder missing')
        top = git(repo, 'rev-parse', '--show-toplevel', optional=True) or ''
        require(top and Path(top).resolve() == repo.resolve(), 'Project folder changed. Preview again.')
    else:
        repo.mkdir(parents=True, exist_ok=True)
        require(not (repo / '.git').exists(), 'Project folder is now a Git repository. Preview again.')
    # Write only planned files; existing files are replaced atomically after verifying their earlier hash.
    for rel, item in plan['_writes'].items():
        path = repo / rel
        data = item['data'].encode()
        if path.exists():
            require(item['existing_sha256'] is not None and file_hash(path) == item['existing_sha256'],
                    'Project changed during link. Preview again.')
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + '.hads-link-' + uid()[:8])
            try:
                with tmp.open('xb') as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
    if not plan['git_existing']:
        git(repo, 'init', '-q')
    init(name, repo, 'Waiting for a project goal', home, identity=plan['id'],
         constraints=plan['_constraints'], build=True)
    if plan['profile'] == 'auto':
        with _Store(name, home).edit({'profile': 'auto', 'limits': auto.DEFAULT_LIMITS}, 'operator', acquire=True) as s:
            s['build'].update(kind='auto', auto=dict(limits=dict(auto.DEFAULT_LIMITS), run=dict(state='idle')))
            if plan['delegate_code']:
                s['build']['auto']['limits']['lead_reviews'] = True
            if plan['design_gate']:
                s['project_profile'] = dict(plan['_build']['defaults'], design_gate=True)
    managed = {rel: True for rel, flag in plan['_managed'].items() if flag}
    binding = {'id': plan['id'], 'repo': str(repo), 'files': {rel: file_hash(repo / rel) for rel in sorted(managed)}}
    if plan['godot_playtest']:
        binding['godot_playtest'] = True
    with (home / name / 'claude.json').open('x', encoding='utf8') as f:
        f.write(encode(binding))
    # Verify with the same gates a lead session uses.
    store = _Store(name, home)
    cp.check_project(store, plan['id'], repo)
    rec = _record(home, name)
    require(rec['status'] == 'ok', 'Linked project did not reopen: ' + str(rec.get('error', '')))
    return dict(status='linked', project=rec, name=name, id=plan['id'], folder=str(repo), home=str(home),
                profile=plan['profile'], git=plan['git'] if plan['git'] == 'existing' else 'initialized',
                written=[dict(path=e['path'], action=e['action']) for e in plan['planned'] if e['action'] in ('create', 'merge', 'append')],
                mcp=plan['mcp'], links=plan['links'], notes=plan['notes'])


def link_apply(folder, home=None, name=None, profile='auto', design_gate=True, delegate_code=False,
               godot_playtest=False, decisions=None, confirm=False):
    require(confirm is True, 'Operator confirmation is required before writing project files.')
    explicit = home is not None
    home = Path(home).expanduser().resolve() if home else user_home()
    folder = Path(folder).expanduser().resolve(strict=False)
    existing = find_linked(folder, [home] if explicit else search_homes())
    if existing and existing.get('status') == 'ok':
        return dict(status='linked', already_linked=True, project=existing, folder=str(folder), home=str(existing['home']),
                    written=[], notes=['This folder is already linked; it was not modified.'])
    plan = _plan_link(folder, home, name=name, profile=profile, design_gate=design_gate,
                      delegate_code=delegate_code, godot_playtest=godot_playtest, kind='link', decisions=decisions)
    plan['conflicts'] = plan['conflicts']
    return _apply(plan, decisions=decisions, confirm=confirm)


def create_apply(name, folder, home=None, profile='auto', design_gate=True, delegate_code=False,
                 godot_playtest=False, decisions=None, confirm=False):
    require(confirm is True, 'Operator confirmation is required before writing project files.')
    home = Path(home).expanduser().resolve() if home else user_home()
    folder = Path(folder).expanduser().resolve(strict=False)
    plan = _plan_link(folder, home, name=name, profile=profile, design_gate=design_gate,
                      delegate_code=delegate_code, godot_playtest=godot_playtest, kind='create', decisions=decisions)
    return _apply(plan, decisions=decisions, confirm=confirm)


# ---------------------------------------------------------------- migration

def _event_rows(store):
    uri = store.path.resolve().as_uri() + '?mode=ro'
    with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=10)) as db:
        return db.execute('select seq,actor,body,revision from events order by seq').fetchall()


def _state_stats(home, name):
    state = Path(home) / name
    out = dict(home=str(Path(home).resolve()), name=name, state=str(state), exists=state.is_dir(),
               events=0, objects=0, bytes=0)
    if not state.is_dir():
        return out
    try:
        with contextlib.closing(sqlite3.connect((state / 'ledger.sqlite').resolve().as_uri() + '?mode=ro', uri=True, timeout=10)) as db:
            out['events'] = db.execute('select count(*) from events').fetchone()[0]
    except Exception:
        out['events'] = None
    objects = state / 'objects'
    if objects.is_dir():
        files = [p for p in objects.iterdir() if p.is_file()]
        out['objects'] = len(files)
        try:
            out['bytes'] = sum(p.stat().st_size for p in files)
        except OSError:
            out['bytes'] = None
    return out


def _walk_strings(value, needle, path='', found=None, budget=None):
    if found is None:
        found = []
    if budget is None:
        budget = [80]
    if budget[0] <= 0 or len(found) >= 8:
        return found
    budget[0] -= 1
    needle = needle.casefold()
    if isinstance(value, str):
        if needle in value.casefold() and len(found) < 8:
            found.append(path or '<root>')
    elif isinstance(value, dict):
        for k, v in value.items():
            _walk_strings(v, needle, (path + '.' if path else '') + str(k), found, budget)
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            _walk_strings(v, needle, path + '[' + str(i) + ']', found, budget)
    return found


def _object_refs(s, src_state):
    hashes = sorted(set(HEX.findall(encode(s))))
    present = []
    objects = Path(src_state) / 'objects'
    for h in hashes[:20000]:
        if (objects / h).is_file():
            present.append(h)
    return present


def _migration_paths(source_home, name, dest_home=None, dest_folder=None):
    source_home = Path(source_home).expanduser().resolve()
    rec = _record(source_home, name)
    require(rec.get('status') == 'ok', 'Source project unavailable: ' + str(rec.get('error', 'missing project')))
    src_folder = Path(rec['folder']).resolve(strict=False)
    dest_home = Path(dest_home).expanduser().resolve() if dest_home else user_home()
    dest_folder = Path(dest_folder).expanduser().resolve(strict=False) if dest_folder else src_folder
    return rec, source_home, dest_home, src_folder, dest_folder


def _migration_plan(source_home, name, dest_home=None, dest_folder=None):
    rec, source_home, dest_home, src_folder, dst_folder = _migration_paths(source_home, name, dest_home, dest_folder)
    move = dst_folder != src_folder
    blockers, changes = [], []
    if dest_home == source_home:
        blockers.append(dict(code='same_home', text='Choose a different destination state folder (for example the user-data area); migration copies state to a new home.'))
    if dst_folder.exists() and move:
        if not dst_folder.is_dir():
            blockers.append(dict(code='dest_not_folder', text='Destination project path exists and is not a folder.'))
        elif any(dst_folder.iterdir()):
            blockers.append(dict(code='dest_busy', text='Destination project folder already exists and is not empty. Choose a new destination.'))
    if move and success_path_conflict(dst_folder, dest_home):
        blockers.append(dict(code='state_inside', text='Keep the destination project folder and destination state folder separate.'))
    if (dest_home / name).exists():
        blockers.append(dict(code='dest_state', text='Destination state folder already exists: ' + str(dest_home / name)))
    profile = rec['profile']
    ident = rec['id']
    server = _server(dest_home, name, ident, dst_folder)
    existing = _read_text(src_folder / MCP)
    mcp_after = None
    if existing is None:
        mcp_after = json.dumps({'mcpServers': {'hads': server}}, indent=2) + '\n'
        changes.append(dict(file=MCP, action='create', summary='Create project-scoped MCP entry bound to the destination folder and state home.'))
    else:
        try:
            obj = json.loads(existing)
            require(isinstance(obj, dict), 'not object')
            servers = obj.get('mcpServers')
            if servers is None:
                servers = {}
                obj['mcpServers'] = servers
            require(isinstance(servers, dict), 'mcpServers not object')
            obj = dict(obj)
            obj['mcpServers'] = dict(servers)
            obj['mcpServers']['hads'] = server
            mcp_after = json.dumps(obj, indent=2) + '\n'
            if mcp_after != existing:
                changes.append(dict(file=MCP, action='update', before_sha256=digest(existing.encode()),
                                    after_sha256=digest(mcp_after.encode()),
                                    summary='Rebind hads MCP entry to the destination folder and state home.'))
        except Exception:
            blockers.append(dict(code='mcp_invalid', path=MCP, text='Existing .mcp.json is not valid MCP JSON; resolve it before migrating.'))
    # Codex config: update when it exists or autonomous setup expects it.
    existing_codex = _read_text(src_folder / CODEX)
    codex_after = None
    if existing_codex is not None or profile == 'autonomous':
        block = cp.codex_config(server, dst_folder)
        desired = tomllib.loads(block)['mcp_servers']['hads']
        if existing_codex is None:
            codex_after = block
            changes.append(dict(file=CODEX, action='create', summary='Create Codex MCP binding for the destination.'))
        else:
            try:
                parsed = tomllib.loads(existing_codex)
                servers = parsed.get('mcp_servers')
                current = servers.get('hads') if isinstance(servers, dict) else None
                if current is None:
                    codex_after = existing_codex + ('' if existing_codex.endswith('\n') or not existing_codex else '\n') + ('\n' if existing_codex.strip() else '') + block
                elif current == desired:
                    codex_after = existing_codex
                else:
                    codex_after = _replace_toml_hads(existing_codex, block, desired)
                    if codex_after is None:
                        blockers.append(dict(code='codex_manual', path=CODEX, text='Existing [mcp_servers.hads] in .codex/config.toml cannot be replaced safely; resolve it manually.'))
                if codex_after is not None and codex_after != existing_codex and not any(c.get('file') == CODEX for c in changes):
                    changes.append(dict(file=CODEX, action='update', before_sha256=digest(existing_codex.encode()),
                                        after_sha256=digest(codex_after.encode()), summary='Rebind Codex MCP entry to the destination.'))
            except Exception:
                blockers.append(dict(code='codex_invalid', path=CODEX, text='Existing .codex/config.toml is not valid TOML; resolve it before migrating.'))
    # State references to the old project path.
    store = Store(name, source_home)
    s = store.read()
    refs = _walk_strings(s, str(src_folder)) if move else []
    changes.append(dict(kind='state-copy', before=str(source_home / name), after=str(dest_home / name),
                        summary='Copy project state (ledger, events, checkpoints, objects, claude.json) to the destination home.'))
    if move:
        changes.append(dict(kind='binding.repo', before=str(src_folder), after=str(dst_folder),
                            summary='Rewrite project binding and git identity for the destination repository; preserve history, approvals and object references.'))
    else:
        changes.append(dict(kind='binding.home', before=str(source_home), after=str(dest_home),
                            summary='Keep the project folder in place; point its bridge configuration at the destination state home.'))
    changes.append(dict(kind='claude.json', before=str(source_home / name / 'claude.json'), after=str(dest_home / name / 'claude.json'),
                        summary='Rehash the binding files after configuration updates.'))
    source_stats = _state_stats(source_home, name)
    source_stats['folder'] = str(src_folder)
    dest_state = dest_home / name
    destination = dict(home=str(dest_home), folder=str(dst_folder), state=str(dest_state),
                       exists=dest_state.exists(), folder_exists=dst_folder.exists(),
                       folder_empty=(dst_folder.is_dir() and not any(dst_folder.iterdir())) if dst_folder.exists() else True)
    return dict(status='blocked' if blockers else 'ready', name=name, id=ident, profile=profile,
                source=source_stats, destination=destination, move_folder=move,
                changes=changes, blockers=blockers,
                path_references=refs,
                notes=['Preview only. Nothing is copied or rewritten until the operator authorizes apply.',
                       'Rehearse first on disposable copies; the original project and state stay intact.',
                       'Applying to a real project requires explicit operator authorization and a fresh preview.'],
                _src_folder=str(src_folder), _mcp_after=mcp_after, _codex_after=codex_after)


def migration_preview(source_home, name, *, dest_home=None, dest_folder=None):
    """Read-only migration preview: detected project, source/destination state, binding and config changes."""
    return _public(_migration_plan(source_home, name, dest_home, dest_folder))


def _atomic_write(path, data, expected_sha=None):
    path = Path(path)
    if path.exists() and expected_sha is not None:
        require(file_hash(path) == expected_sha, 'Source changed during migration. Preview again.')
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.hads-migrate-' + uid()[:8])
    try:
        with tmp.open('xb') as f:
            f.write(data.encode() if isinstance(data, str) else data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _migrate(source_home, name, dest_home, dst_folder, *, rehearsal=False, logical=None):
    rec, source_home, dest_home, src_folder, logical_folder = _migration_paths(source_home, name, dest_home, dst_folder)
    ident = rec['id']
    profile = rec['profile']
    src_state = source_home / name
    dst_state = dest_home / name
    dst_folder = Path(dst_folder).resolve(strict=False)
    move = dst_folder != src_folder
    require(not dst_state.exists(), 'Destination state folder already exists')
    if move:
        require(not dst_folder.exists() or (dst_folder.is_dir() and not any(dst_folder.iterdir())),
                'Destination project folder exists and is not empty')
    # Fingerprint the original before touching the destination.
    orig_fp = dict(ledger=file_hash(src_state / 'ledger.sqlite'),
                   claude=file_hash(src_state / 'claude.json'),
                   manifest=digest(manifest(src_folder)))
    events_before = _event_rows(Store(name, source_home))
    s_before = Store(name, source_home).read()
    approvals_before = json.dumps(s_before.get('approvals'), sort_keys=True)
    decisions_before = json.dumps(s_before.get('decisions'), sort_keys=True)
    refs = _object_refs(s_before, src_state)
    dest_home.mkdir(parents=True, exist_ok=True)
    if dst_folder.exists() and move:
        try:
            dst_folder.rmdir()
        except OSError:
            raise ValueError('Destination project folder is not empty')
    if move:
        copy_verified(src_folder, dst_folder, skip_links=True)
    copy_verified(src_state, dst_state)
    # Rewrite lead configuration at the destination.
    server = _server(dest_home, name, ident, dst_folder)
    mcp_path = dst_folder / MCP
    existing = _read_text(mcp_path)
    if existing is None:
        _atomic_write(mcp_path, json.dumps({'mcpServers': {'hads': server}}, indent=2) + '\n')
    else:
        try:
            obj = json.loads(existing)
            require(isinstance(obj, dict) and (obj.get('mcpServers') is None or isinstance(obj.get('mcpServers'), dict)), 'invalid')
        except Exception:
            raise ValueError('Existing .mcp.json is not valid MCP JSON; resolve it before migrating.')
        obj = dict(obj)
        obj['mcpServers'] = dict(obj.get('mcpServers') or {})
        obj['mcpServers']['hads'] = server
        _atomic_write(mcp_path, json.dumps(obj, indent=2) + '\n', digest(existing.encode()))
    codex_path = dst_folder / CODEX
    existing_codex = _read_text(codex_path)
    if existing_codex is not None or profile == 'autonomous':
        block = cp.codex_config(server, dst_folder)
        desired = tomllib.loads(block)['mcp_servers']['hads']
        if existing_codex is None:
            _atomic_write(codex_path, block)
        else:
            try:
                parsed = tomllib.loads(existing_codex)
                servers = parsed.get('mcp_servers') if isinstance(parsed.get('mcp_servers'), dict) else {}
                current = servers.get('hads')
            except Exception:
                raise ValueError('Existing .codex/config.toml is not valid TOML; resolve it before migrating.')
            if current is None:
                merged = existing_codex + ('' if existing_codex.endswith('\n') or not existing_codex else '\n') + ('\n' if existing_codex.strip() else '') + block
                _atomic_write(codex_path, merged, digest(existing_codex.encode()))
            elif current != desired:
                replaced = _replace_toml_hads(existing_codex, block, desired)
                if replaced is None:
                    raise ValueError('Existing [mcp_servers.hads] table cannot be replaced safely; resolve .codex/config.toml manually.')
                _atomic_write(codex_path, replaced, digest(existing_codex.encode()))
    # Binding file.
    old_b = json.loads((src_state / 'claude.json').read_text(encoding='utf8'))
    new_files, missing = {}, []
    for rel in sorted(old_b.get('files') or {}):
        p = dst_folder / rel
        if p.is_file():
            new_files[rel] = file_hash(p)
        else:
            missing.append(rel)
    if missing:
        raise ValueError('Binding files missing at destination: ' + ', '.join(missing[:5]))
    new_b = dict(old_b, repo=str(dst_folder), files=new_files)
    _atomic_write(dst_state / 'claude.json', encode(new_b))
    # Ledger binding + snapshot (config files are normally gitignored; if tracked, record the honest new snapshot).
    store = Store(name, dest_home)
    new_manifest = manifest(dst_folder)
    snapshot_before = digest(s_before.get('snapshot'))
    with store.edit({'migration': encode({'from_home': str(source_home), 'to_home': str(dest_home),
                                          'from_repo': str(src_folder), 'to_repo': str(dst_folder),
                                          'from_state': str(src_state), 'to_state': str(dst_state)})},
                    'operator', acquire=True) as s:
        require(s['id'] == ident, 'Project identity mismatch')
        if move:
            s['binding'] = repo_binding(dst_folder)
        elif s['binding'].get('repo') != str(dst_folder):
            s['binding'] = dict(s['binding'], repo=str(dst_folder))
        if manifest(dst_folder) != s['snapshot']:
            s['snapshot'] = new_manifest
    # Reopen and verify with the normal project gates and history/object checks.
    reopened = Store(name, dest_home)
    s_after = reopened.read()
    checks = {}
    try:
        cp.check_project(reopened, ident, dst_folder)
        checks['project_gate'] = True
        checks['project_gate_error'] = None
    except Exception as exc:
        checks['project_gate'] = False
        checks['project_gate_error'] = str(exc)[:240]
    after_events = _event_rows(reopened)
    checks['history_preserved'] = len(after_events) >= len(events_before) and after_events[:len(events_before)] == events_before
    checks['events_before'] = len(events_before)
    checks['events_after'] = len(after_events)
    checks['source_events'] = len(events_before)
    checks['destination_events'] = len(after_events)
    checks['approvals_equal'] = json.dumps(s_after.get('approvals'), sort_keys=True) == approvals_before
    checks['decisions_equal'] = json.dumps(s_after.get('decisions'), sort_keys=True) == decisions_before
    checks['cursor_before'] = s_before.get('cursor')
    checks['cursor_after'] = s_after.get('cursor')
    checks['snapshot_before'] = snapshot_before
    checks['snapshot_after'] = digest(s_after.get('snapshot'))
    checks['snapshot_preserved'] = checks['snapshot_before'] == checks['snapshot_after']
    checks['binding_repo'] = str(s_after.get('binding', {}).get('repo')) == str(dst_folder)
    object_ok, object_missing = True, []
    for h in refs:
        try:
            data = reopened.get(h)
            require(digest(data) == h, 'digest mismatch')
        except Exception:
            object_ok = False
            object_missing.append(h[:12])
    checks['object_references'] = len(refs)
    checks['object_references_ok'] = object_ok
    checks['object_references_missing'] = object_missing[:8]
    src_objects = {p.name for p in (src_state / 'objects').iterdir() if p.is_file()} if (src_state / 'objects').is_dir() else set()
    dst_objects = {p.name for p in (dst_state / 'objects').iterdir() if p.is_file()} if (dst_state / 'objects').is_dir() else set()
    checks['objects_preserved'] = src_objects == dst_objects
    checks['objects_count'] = len(dst_objects)
    unresolved = _walk_strings(s_after, str(src_folder)) if move else []
    unresolved = [p for p in unresolved if not p.startswith('binding.')]
    checks['unresolved_path_references'] = unresolved[:8]
    orig_after = dict(ledger=file_hash(src_state / 'ledger.sqlite'),
                      claude=file_hash(src_state / 'claude.json'),
                      manifest=digest(manifest(src_folder)))
    checks['original_unchanged'] = orig_fp == orig_after and (move or rehearsal)
    checks['source_config_changed_in_place'] = (not move and not rehearsal and orig_fp != orig_after)
    verified = all([checks['project_gate'], checks['history_preserved'], checks['approvals_equal'],
                    checks['decisions_equal'], checks['binding_repo'], checks['object_references_ok'],
                    checks['objects_preserved']])
    out = dict(status='applied' if not rehearsal and verified else 'rehearsed' if rehearsal and verified else 'failed',
               rehearsal=bool(rehearsal), verified=bool(verified), name=name, id=ident, profile=profile,
               source=dict(home=str(source_home), folder=str(src_folder), state=str(src_state)),
               destination=dict(home=str(dest_home), folder=str(dst_folder), state=str(dst_state),
                                logical=(logical.get('destination') if isinstance(logical, dict) else None)),
               move_folder=move, checks=checks, events_before=len(events_before), events_after=len(after_events),
               snapshot_changed=not checks['snapshot_preserved'],
               path_references_before=(logical.get('path_references') if isinstance(logical, dict) else []),
               notes=['Original project and state verified byte-identical after the copy.' if checks['original_unchanged']
                      else 'Source configuration was rebound in place; original state folder was left intact.'])
    return out


def migration_rehearse(source_home, name, *, dest_home=None, dest_folder=None, stage=None):
    """Copy project + state into a disposable stage and run the full migration + reopen verification there.

    The original project and state are never modified. The stage is returned for inspection (or is a
    caller-provided new directory); nothing is applied to the real destination.
    """
    preview = migration_preview(source_home, name, dest_home=dest_home, dest_folder=dest_folder)
    if preview['status'] == 'blocked':
        return dict(preview, status='blocked', rehearsal=True, verified=False,
                    notes=preview.get('notes', []) + ['Rehearsal did not start because the preview has blockers.'])
    if stage is None:
        stage = tempfile.mkdtemp(prefix='formics-migration-')
        stage = Path(stage)
    else:
        stage = Path(stage).expanduser().resolve(strict=False)
        require(not stage.exists(), 'Stage folder must not exist yet')
        stage.mkdir(parents=True)
    require(stage.is_dir(), 'Stage path is not a folder')
    rec, source_home, dest_home, src_folder, dst_folder = _migration_paths(source_home, name, dest_home, dest_folder)
    stage_home = stage / 'state'
    stage_folder = stage / 'project'
    result = _migrate(source_home, name, stage_home, stage_folder, rehearsal=True, logical=preview)
    result['stage'] = str(stage)
    result['planned_destination'] = preview['destination']
    result['changes'] = preview['changes']
    result['rehearsal_paths'] = dict(home=str(stage_home), folder=str(stage_folder), state=str(stage_home / name))
    result['original_unchanged'] = result['checks']['original_unchanged']
    return result


def apply_migration(source_home, name, *, dest_home=None, dest_folder=None, confirm=False):
    """Apply a migration after explicit operator authorization. Disposable copies only in this wave."""
    require(confirm is True, 'Explicit operator authorization is required to apply a migration to a project.')
    preview = migration_preview(source_home, name, dest_home=dest_home, dest_folder=dest_folder)
    if preview['status'] == 'blocked':
        raise ValueError('Migration blocked: ' + preview['blockers'][0]['text'])
    rec, source_home, dest_home, src_folder, dst_folder = _migration_paths(source_home, name, dest_home, dest_folder)
    result = _migrate(source_home, name, dest_home, dst_folder, rehearsal=False, logical=preview)
    result['changes'] = preview['changes']
    result['planned_destination'] = preview['destination']
    return result
