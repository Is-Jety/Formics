"""Formics command line for people and AI agents. Run it with the Formics virtual environment
(formics.cmd does that on Windows).

  formics doctor                 check the installation
  formics start                  normal one-install startup: Open a project / Create / Link a folder
  formics open [FOLDER]          open a linked Formics project (by folder) in the monitor
  formics create NAME [--folder F]  preview, then confirm a new project in the user-data area
  formics link FOLDER [--name N]  preview writes/conflicts in an existing folder, then confirm
  formics migrate-preview NAME   read-only preview of moving project state/config to a new home/folder
  formics migrate-rehearse NAME  rehearse that migration on a disposable copy; original stays intact
  formics migrate-apply NAME --confirm  apply a migration after explicit operator authorization
  formics offline-evidence NAME --kind offline_tests|static_checks --tool T --version V
              [--passed N] [--failed N] [--skipped N] [--result TEXT] [--home HOME]
                                 explicitly record real local test/static-check outcome in Verification history
                                 (never runs anything itself; synthetic/simulated/stale input is rejected)
  formics init                   make the folder Formics was extracted into a project (in-place install)
  formics new NAME [--folder F]  create an autonomous project (default folder: Formics Projects/NAME beside Formics,
                                or in your user folder when Formics is inside a Git repository)
              [--supervised] [--no-design-gate]
  formics projects               list all projects of this user
  formics monitor [PROJECT]      open the desktop monitor (newest project by default)
  formics version
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def doctor():
    from hads import VERSION
    from hads.store import HOME
    from hads.game import NODE
    checks = {
        'version': VERSION,
        'python': sys.version.split()[0],
        'python_ok': (3, 12) <= sys.version_info[:2] <= (3, 14),
        'virtual_env': (ROOT/'.venv').is_dir(),
        'opencode_cli (optional, for Go workers)': (ROOT/'node_modules/opencode-ai/bin').is_dir(),
        'node_for_syntax_checks': Path(NODE).is_file() or bool(shutil.which('node')),
        'git': bool(shutil.which('git')),
        'claude_cli': bool(shutil.which('claude')),
        'codex_cli': bool(shutil.which('codex')),
        'state_folder': str(HOME),
    }
    print(json.dumps(checks, indent=1))
    ready = checks['python_ok'] and checks['virtual_env'] and checks['git']
    print('Ready.' if ready else 'Not ready: run Start Formics.cmd, or setup_hads.py with Python 3.12 to 3.14.')
    return 0 if ready else 1


BOOTSTRAP = 'FORMICS-BOOTSTRAP'   # marker in the starter CLAUDE.md / AGENTS.md shipped beside the Formics folder


def install_root():
    """(project folder, top-level name Formics occupies in it) for an in-place install. Windows "Extract All"
    adds a folder named after the zip, e.g. <project>\\Formics-3.10.0\\Formics: the project is then its parent."""
    parent = ROOT.parent
    if re.fullmatch(r'Formics-\d+\.\d+\.\d+', parent.name):
        return parent.parent, parent.name
    return parent, ROOT.name


def bound(home, folder):
    for p in (home.iterdir() if home.is_dir() else []):
        b = p/'claude.json'
        if b.is_file() and Path(json.loads(b.read_text(encoding='utf8')).get('repo', '')).resolve() == folder.resolve():
            return p.name
    return None


def init(args):
    from hads.claude_project import prepare
    from hads.store import HOME
    folder, top = install_root()
    existing = bound(HOME, folder)
    if not existing and (args.separate or args.choose_layout):
        sibling = folder/'game'
        found = bound(HOME,sibling)
        if found:
            print(f'Already registered as {found}. Open {sibling}')
            return 0
        separate=args.separate
        if args.choose_layout and not separate:
            print(f'1. Separate game repository: {sibling} (recommended)\n2. In place: {folder} with game/ content\n3. In place: {folder} at root')
            choice=input('Choose 1, 2, 3 or Q to cancel: ').strip().lower()
            if choice not in ('1','2','3'):
                sys.exit('Cancelled before creating a project.')
            args.delegate_code=input('Let the lead review routine code? Visual and protected work stays with you. [y/N] ').strip().lower()=='y'
            args.godot_playtest=input('Allow operator-confirmed Godot tests of verified game code on this PC? [y/N] ').strip().lower()=='y'
            separate=choice=='1'
            args.content_folder='game' if choice=='2' else ''
        if separate:
            if args.content_folder:
                sys.exit('Separate mode already creates game/ as the project root.')
            name='game'
            n=1
            while (HOME/name).exists():
                n+=1
                name='game-'+str(n)
            result=prepare(sibling,HOME,name=name,profile='auto',design_gate=not args.no_design_gate,godot_playtest=args.godot_playtest,delegate_code=args.delegate_code)
            print(f"Formics is ready. Open {result['folder']} in Claude Code or Codex.")
            return 0
    from hads.layout import validate
    validate(args.content_folder)
    if existing:
        print(json.dumps(dict(project=existing, folder=str(folder), status='already a Formics project'), indent=1))
        return 0
    for starter in ('CLAUDE.md', 'AGENTS.md'):
        p = folder/starter
        if p.is_file() and BOOTSTRAP in p.read_text(encoding='utf8', errors='ignore'):
            p.unlink()   # replaced by the project's lead instructions below
    keep = [top] + [p.name for p in folder.iterdir() if p.name in ('Start Formics.cmd', 'start-formics.sh')
                    or re.fullmatch(r'Formics-[\d.]+\.zip', p.name)]
    others = sorted(p.name for p in folder.iterdir() if p.name not in keep)
    if others:
        sys.exit('This folder already has other files ('+', '.join(others[:5])+'). Extract Formics into a new, empty '
                 'project folder, or use: formics new NAME --folder "PATH".')
    name = re.sub(r'[^a-z0-9]+', '-', folder.name.lower()).strip('-')[:40] or 'project'
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,40}', name):
        name = 'project-'+name
    base, n = name, 2
    while (HOME/name).exists():
        name, n = f'{base}-{n}', n+1
    info = prepare(folder, HOME, name=name, profile='auto', design_gate=not args.no_design_gate, keep=keep,content_folder=args.content_folder,godot_playtest=args.godot_playtest,delegate_code=args.delegate_code)
    print(json.dumps(dict(project=name, folder=info['folder'], profile='autonomous'), indent=1))
    print(f"""
Formics is ready in {info['folder']}.
Open this folder in Claude Code or Codex (start a new session there if one is already open), approve the
"hads" tools when asked, and say what you want to build. The lead plans with you first.""")
    return 0


def default_folder(name):
    """Beside Formics, or in the user's own folder when Formics itself is inside a Git repository."""
    from hads.workspace import git
    inside = ROOT.parent.is_dir() and git(ROOT.parent, 'rev-parse', '--show-toplevel', optional=True)
    return (Path.home() if inside else ROOT.parent)/'Formics Projects'/name


def new(args):
    from hads.claude_project import prepare
    from hads.store import HOME
    name = args.name.strip().lower()
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,40}', name):
        sys.exit('Use a short project name of lowercase letters, digits and hyphens, for example space-game.')
    folder = Path(args.folder).expanduser() if args.folder else default_folder(name)
    auto = not args.supervised
    try:
        folder.parent.mkdir(parents=True, exist_ok=True)
        info = prepare(folder, HOME, name=name, profile='auto' if auto else 'supervised', design_gate=auto and not args.no_design_gate,content_folder=args.content_folder,godot_playtest=args.godot_playtest,delegate_code=args.delegate_code)
    except ValueError as exc:
        sys.exit('No project was made. '+str(exc)[:300])
    except PermissionError:
        sys.exit(f'No project was made. Windows does not let Formics write to {folder}. Choose another place with --folder.')
    except OSError as exc:
        sys.exit(f'No project was made in {folder}. {exc.strerror or type(exc).__name__}')
    print(json.dumps(dict(project=name, folder=info['folder'], profile='autonomous' if auto else 'supervised'), indent=1))
    print(f"""
Next steps for the user:
1. Open {info['folder']} in Claude Code or Codex (a new session in that folder).
2. Approve the "hads" MCP server when the client asks, then describe what to build.
3. Watch and approve work in the monitor: formics monitor {name}
The lead plans with the user first; nothing is sent to a worker model until the user's limits and approvals allow it.""")
    return 0


def projects():
    from hads import project_hub
    rows = [dict(project=r['name'], folder=r.get('folder'), status=r['status']) for r in project_hub.registry()]
    print(json.dumps(rows, indent=1))
    return 0


def monitor(project=None, home=None):
    exe = Path(sys.executable)
    windowed = exe.with_name('pythonw.exe')
    args = [str(windowed if windowed.is_file() else exe), '-I', '-B', str(ROOT/'gui.py'), 'monitor', *([project] if project else [])]
    flags = getattr(subprocess, 'DETACHED_PROCESS', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
    env = None
    if home is not None:
        # A one-install project's state may live in the user-data area; the monitor and its
        # project-scoped bridge must use that ledger, never a shared one.
        env = dict(os.environ)
        env['HADS_HOME'] = str(Path(home).resolve())
    subprocess.Popen(args, cwd=str(ROOT), env=env, creationflags=flags if os.name == 'nt' else 0, close_fds=True)
    print('Monitor opened' + (' on '+project if project else '') + '.')
    return 0


# ---------------------------------------------------------------- one-install hub commands

def _hub_home(args, *, portable_default=False):
    from hads import project_hub
    if getattr(args, 'portable', False):
        return project_hub.portable_home()
    if getattr(args, 'home', None):
        return Path(args.home).expanduser().resolve()
    if getattr(args, 'to_home', None):
        return Path(args.to_home).expanduser().resolve()
    if portable_default:
        from hads import store as _store
        return Path(_store.HOME).expanduser().resolve()
    return project_hub.user_home()


def _print_json(data):
    print(json.dumps(data, indent=1, ensure_ascii=False, default=str))


def start(args):
    """Normal startup: picker with Open a Formics project / Create a project / Link an existing folder."""
    from hads import project_hub
    home = _hub_home(args)
    opened = []

    def launch(rec):
        opened.append(rec['name'])
        if not getattr(args, 'no_monitor', False):
            try:
                monitor(rec['name'], home=rec['home'])
            except OSError as exc:
                print('Could not launch the monitor: ' + str(exc)[:200])

    try:
        from hads import project_hub_ui
        project_hub_ui.start_picker(on_open=launch, home=home)
        return 0
    except Exception as exc:      # no desktop/Tk: readable fallback, no writes
        print('Formics project picker needs a local desktop (Tk): ' + str(exc)[:200])
        rows = project_hub.registry(project_hub.search_homes([home]))
        print('Projects found (' + str(len(rows)) + '):')
        for rec in rows:
            print(f"  {rec['name']}  ·  {rec['status']}  ·  {rec.get('folder', '')}")
        print('Choices from a terminal: formics open FOLDER | formics create NAME --folder PATH | formics link FOLDER')
        return 1


def open_project(args):
    from hads import project_hub
    if not args.folder:
        return start(args)
    home = Path(args.home).expanduser().resolve() if getattr(args, 'home', None) else None
    homes = [home] if home else project_hub.search_homes()
    out = project_hub.open_target(args.folder, homes)
    _print_json(out)
    if out['status'] == 'linked' and not getattr(args, 'no_monitor', False):
        rec = out['project']
        try:
            monitor(rec['name'], home=rec['home'])
        except OSError as exc:
            print('Could not launch the monitor: ' + str(exc)[:200])
            return 1
    return 0 if out['status'] in ('linked', 'unlinked') and (out['status'] == 'linked' or out['status'] == 'unlinked') else 1


def _parse_decisions(text):
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        sys.exit('--decisions must be a JSON object mapping file paths to choices')
    if not isinstance(value, dict):
        sys.exit('--decisions must be a JSON object mapping file paths to choices')
    return value


def link_folder(args):
    from hads import project_hub
    home = _hub_home(args)
    decisions = _parse_decisions(args.decisions)
    profile = args.profile
    design_gate = not args.no_design_gate
    try:
        if args.confirm:
            out = project_hub.link_apply(args.folder, home=home, name=args.name, profile=profile,
                                         design_gate=design_gate, decisions=decisions, confirm=True)
        else:
            out = project_hub.link_preview(args.folder, home=home, name=args.name, profile=profile,
                                           design_gate=design_gate, decisions=decisions)
    except ValueError as exc:
        sys.exit('Link stopped: ' + str(exc)[:600])
    _print_json(out)
    return 0 if out.get('status') in ('ready', 'linked', 'needs_decision') else 1


def create_project(args):
    from hads import project_hub
    home = _hub_home(args)
    folder = Path(args.folder).expanduser() if args.folder else (Path.home() / 'Formics Projects' / args.name)
    profile = 'supervised' if args.supervised else 'auto'
    decisions = _parse_decisions(args.decisions)
    design_gate = not args.no_design_gate and profile == 'auto'
    try:
        if args.confirm:
            out = project_hub.create_apply(args.name, folder, home=home, profile=profile, design_gate=design_gate,
                                           delegate_code=args.delegate_code, godot_playtest=args.godot_playtest,
                                           decisions=decisions, confirm=True)
        else:
            out = project_hub.create_preview(args.name, folder, home=home, profile=profile, design_gate=design_gate,
                                             delegate_code=args.delegate_code, godot_playtest=args.godot_playtest,
                                             decisions=decisions)
    except ValueError as exc:
        sys.exit('Create stopped: ' + str(exc)[:600])
    _print_json(out)
    return 0 if out.get('status') in ('ready', 'linked', 'needs_decision') else 1


def _migrate_args(args):
    from hads import project_hub
    src = Path(args.home).expanduser().resolve() if getattr(args, 'home', None) else None
    if src is None:
        src = project_hub.portable_home()
    dst = Path(args.to_home).expanduser().resolve() if getattr(args, 'to_home', None) else project_hub.user_home()
    dst_folder = Path(args.to_folder).expanduser().resolve(strict=False) if getattr(args, 'to_folder', None) else None
    return src, dst, dst_folder


def migrate_preview(args):
    from hads import project_hub
    src, dst, dst_folder = _migrate_args(args)
    try:
        out = project_hub.migration_preview(src, args.name, dest_home=dst, dest_folder=dst_folder)
    except ValueError as exc:
        sys.exit('Migration preview stopped: ' + str(exc)[:400])
    _print_json(out)
    return 0 if out.get('status') == 'ready' else 1


def migrate_rehearse(args):
    from hads import project_hub
    src, dst, dst_folder = _migrate_args(args)
    try:
        out = project_hub.migration_rehearse(src, args.name, dest_home=dst, dest_folder=dst_folder, stage=args.stage)
    except ValueError as exc:
        sys.exit('Migration rehearsal stopped: ' + str(exc)[:400])
    _print_json(out)
    return 0 if out.get('verified') else 1


def migrate_apply(args):
    from hads import project_hub
    src, dst, dst_folder = _migrate_args(args)
    if not args.confirm:
        sys.exit('Applying a migration to a project requires explicit operator authorization: pass --confirm after reviewing migrate-preview/rehearse.')
    try:
        out = project_hub.apply_migration(src, args.name, dest_home=dst, dest_folder=dst_folder, confirm=True)
    except ValueError as exc:
        sys.exit('Migration apply stopped: ' + str(exc)[:600])
    _print_json(out)
    return 0 if out.get('verified') else 1


def record_offline_evidence(args):
    """Operator/local runner recording only: store what actually ran and its bounded counts."""
    from hads import offline_evidence
    from hads.store import Store
    home = _hub_home(args)
    try:
        store = Store(args.name, home)
        out = offline_evidence.record(store, args.kind, tool=args.tool, version=args.version,
                                      passed=args.passed, failed=args.failed, skipped=args.skipped,
                                      result=args.result or None)
    except (ValueError, OSError) as exc:
        sys.exit('Offline evidence not recorded: ' + str(exc)[:400])
    _print_json(out)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog='formics', description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('doctor')
    i = sub.add_parser('init')
    i.add_argument('--separate',action='store_true',help='Create a sibling game repository')
    i.add_argument('--choose-layout',action='store_true')
    i.add_argument('--content-folder',default='')
    i.add_argument('--no-design-gate', action='store_true')
    sub.add_parser('version')
    sub.add_parser('projects')
    m = sub.add_parser('monitor')
    m.add_argument('project', nargs='?')
    n = sub.add_parser('new')
    n.add_argument('name')
    n.add_argument('--folder')
    n.add_argument('--content-folder',default='')
    n.add_argument('--supervised', action='store_true')
    n.add_argument('--no-design-gate', action='store_true')
    for command in (i,n):
        command.add_argument('--delegate-code',action='store_true',help='Delegate routine code review to the lead')
        command.add_argument('--godot-playtest',action='store_true',help='Allow locally confirmed bounded launches of generated Godot code')
    s = sub.add_parser('start')
    s.add_argument('--home')
    s.add_argument('--portable', action='store_true')
    s.add_argument('--no-monitor', action='store_true')
    o = sub.add_parser('open')
    o.add_argument('folder', nargs='?')
    o.add_argument('--home')
    o.add_argument('--no-monitor', action='store_true')
    c = sub.add_parser('create')
    c.add_argument('name')
    c.add_argument('--folder')
    c.add_argument('--home')
    c.add_argument('--portable', action='store_true')
    c.add_argument('--supervised', action='store_true')
    c.add_argument('--no-design-gate', action='store_true')
    c.add_argument('--delegate-code', action='store_true', help='Delegate routine code review to the lead (autonomous only)')
    c.add_argument('--godot-playtest', action='store_true', help='Allow locally confirmed bounded Godot launches (autonomous only)')
    c.add_argument('--decisions', help='JSON object mapping conflicting lead-config paths to explicit choices')
    c.add_argument('--confirm', action='store_true', help='Operator confirmation: write the previewed project files')
    l = sub.add_parser('link')
    l.add_argument('folder')
    l.add_argument('--name')
    l.add_argument('--profile', choices=['auto', 'supervised'], default='auto')
    l.add_argument('--home')
    l.add_argument('--portable', action='store_true')
    l.add_argument('--no-design-gate', action='store_true')
    l.add_argument('--decisions', help='JSON object mapping conflicting lead-config paths to explicit choices')
    l.add_argument('--confirm', action='store_true', help='Operator confirmation: write the previewed link changes')
    ev = sub.add_parser('offline-evidence')
    ev.add_argument('name')
    ev.add_argument('--home')
    ev.add_argument('--portable', action='store_true')
    ev.add_argument('--kind', choices=['offline_tests', 'static_checks'], required=True)
    ev.add_argument('--tool', required=True, help='Tool or runner that actually ran (for example unittest, pytest, py_compile)')
    ev.add_argument('--version', required=True, help='Tool and/or runtime version actually used')
    ev.add_argument('--passed', type=int, default=0)
    ev.add_argument('--failed', type=int, default=0)
    ev.add_argument('--skipped', type=int, default=0)
    ev.add_argument('--result', default='', help='Bounded plain-text summary (no prompts, secrets or raw output)')
    for name in ('migrate-preview', 'migrate-rehearse', 'migrate-apply'):
        mg = sub.add_parser(name)
        mg.add_argument('name')
        mg.add_argument('--home', help='Source state home (default: portable workspace state)')
        mg.add_argument('--to-home', help='Destination state home (default: writable user-data area)')
        mg.add_argument('--to-folder', help='Optional destination project folder (state-only migration when omitted)')
        if name == 'migrate-rehearse':
            mg.add_argument('--stage', help='New disposable directory for the rehearsal copy (default: temp dir)')
        if name == 'migrate-apply':
            mg.add_argument('--confirm', action='store_true', help='Explicit operator authorization to apply')
    args = parser.parse_args(argv)
    if args.command == 'version':
        from hads import VERSION
        print('Formics', VERSION)
        return 0
    if args.command == 'doctor':
        return doctor()
    if args.command == 'new':
        return new(args)
    if args.command == 'init':
        return init(args)
    if args.command == 'projects':
        return projects()
    if args.command == 'start':
        return start(args)
    if args.command == 'open':
        return open_project(args)
    if args.command == 'create':
        return create_project(args)
    if args.command == 'link':
        return link_folder(args)
    if args.command == 'migrate-preview':
        return migrate_preview(args)
    if args.command == 'migrate-rehearse':
        return migrate_rehearse(args)
    if args.command == 'migrate-apply':
        return migrate_apply(args)
    if args.command == 'offline-evidence':
        return record_offline_evidence(args)
    if args.project:                       # it can be in any of the places where projects are kept
        from hads import project_hub
        found = next((r for r in project_hub.registry() if r['name'] == args.project), None)
        if found:
            return monitor(args.project, home=found['home'])
    return monitor(args.project)


if __name__ == '__main__':
    sys.exit(main())
