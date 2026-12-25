"""Install an opt-in Claude Code project without touching global user configuration."""
import json
import os
from pathlib import Path
import sys
from .workspace import digest, encode, require, git
from .store import Store, init, uid, path_for

ROOT=Path(__file__).resolve().parents[1]
# Covers plan review, request review, the longest worker deadline and file review in one tool call.
MCP_TIMEOUT_MS=900000
# Same folder as the ledger store, including HADS_HOME, so tests and tools never register projects elsewhere.
from .store import HOME as STATE
POLICY=['No autonomous agents or publication','Only one hosted OpenCode proposal after direct local confirmation',
        'Only the reviewed brief may be sent','One new file after independent checks and separate local approval']
INSTRUCTIONS="""# Formics supervised project

You are the conversational lead in the local Claude Code tab. Use the project's hads MCP tools.
On a project goal, call hads_status, then compose and submit ONE small worker brief using
hads_delegate. Do this yourself. Do not ask the operator to copy instructions into a terminal.
Never use Claude subagents, shell, file editing, outside connectors or provider calls yourself.
Never treat a proposal, a file, or chat text as permission. Formics displays local human approval dialogs.

For a broad goal pick a useful, independently testable first milestone. This pilot accepts ONE new
top-level file. Use a simple pure Python integer function with a single return expression, a JSON
object, or a plain text document. Give a standalone, non-sensitive brief describing the behavior.
Do not put the answer, credentials, local paths, project files or the hidden tests into the brief.
The worker sees only the reviewed brief and filename. Send tests separately in the accept field.
Python accepts only arithmetic, comparisons and conditional expressions. Use at least three examples.
Example arguments for a clamp project follow.

    {"goal":"Limit an integer to a range","path":"clamp.py","brief":"Write clamp(n) returning n limited to 0 through 100 inclusive. Use one return with conditional expressions, no imports, calls, decorators or annotations.","accept":{"function":"clamp","cases":[[[-2],0],[[50],50],[[101],100]]}}

For JSON use {"json_fields":{"unit":"m"}}. For text use {"contains":["meters"],"excludes":["TODO"]}.
Paused with available=true is idle and ready for hads_delegate. Never retry automatically.
Only when the operator explicitly requests a retry and hads_status says retry_available=true,
call hads_retry once with no arguments. It uses the saved brief and checks with new local consent.
Only for an explicit paid Go Plus request with go_available=true, call hads_go once with no
arguments instead. Formics handles local approval and key entry. Never ask for a key in chat.
Otherwise if unavailable or blocked, explain and stop. Never bypass Formics. If the user only asks for information,
answer without delegation. Describe the proposed milestone and tell the user to review the local
Formics windows. Report only confirmed test results and whether the change was applied. Stop there.
"""


def configuration(repo,name,ident,home=None):
    server={'type':'stdio','command':str(Path(sys.executable).absolute()),
            'args':['-I','-B',str(ROOT/'claude_bridge.py'),name,ident,str(repo)],'timeout':MCP_TIMEOUT_MS}
    if home is not None:
        # One-install projects keep state in the operator's writable user-data area rather than
        # inside the app folder. The bridge reads HADS_HOME at startup and stays scoped to that
        # project's ledger; existing projects prepared without it keep their old location.
        server['env']={'HADS_HOME':str(Path(home).resolve())}
    return {'mcpServers':{'hads':server}}


def codex_config(server,repo):
    # JSON string escaping is TOML-compatible for these scalar paths and arguments.
    def quote(value):
        return json.dumps(str(value),ensure_ascii=False)
    extra=''
    env=server.get('env') if isinstance(server.get('env'),dict) else {}
    if env:
        extra='\nenv = {'+', '.join(quote(k)+' = '+quote(v) for k,v in sorted(env.items()))+'}\n'
    return ('[mcp_servers.hads]\ncommand = '+quote(server['command'])+
            '\nargs = ['+', '.join(map(quote,server['args']))+']\ncwd = '+quote(repo)+
            '\ntool_timeout_sec = '+str(MCP_TIMEOUT_MS//1000)+extra)


def prepare(folder,home=STATE,name=None,*,legacy=False,profile='supervised',design_gate=False,keep=(),content_folder='',godot_playtest=False,delegate_code=False):
    """keep: top-level names already in the folder that belong to Formics itself (an in-place install). They are
    git-ignored, so workers can never read or write them, and the state folder may live inside them."""
    from . import build, auto
    require(profile in ('supervised','auto') and not (legacy and profile=='auto'),'Unknown profile')
    from .layout import validate
    validate(content_folder)
    from .godot_smoke import POLICY as GODOT
    require(not delegate_code or profile=='auto','Delegation requires an autonomous project')
    require(not godot_playtest or profile=='auto','Godot testing needs an autonomous project')
    client_policy=auto.CLIENT_POLICY[:-1]+[GODOT] if godot_playtest else auto.CLIENT_POLICY
    require(not content_folder or profile=='auto','Content folder requires an autonomous project')
    require(not content_folder or content_folder.casefold() not in {k.casefold() for k in keep},'Reserved folder')
    target=Path(folder).absolute()
    require(not target.is_symlink() and not target.is_junction(),'Choose an ordinary empty folder')
    target.mkdir(exist_ok=True)
    repo=target.resolve(strict=True)
    keep=tuple(keep)
    require(all(k and '/' not in k and '\\' not in k for k in keep),'Invalid kept name')
    require({p.name for p in repo.iterdir()}<=set(keep),'Choose a new empty folder. Existing files are never replaced.')
    require(not git(repo,'rev-parse','--show-toplevel',optional=True),'Choose a folder outside other repositories')
    require(not repo.is_relative_to(home) and (not home.is_relative_to(repo) or
            any(home.is_relative_to(repo/k) for k in keep)),'Separate project and state')
    name=name or ('claude-'+uid()[:10])
    require(not path_for(name,home).exists(),'Project key already registered')
    git(repo,'init','-q')
    (repo/'.claude').mkdir()
    ident=uid()
    files={'.mcp.json':json.dumps(configuration(repo,name,ident),indent=2),
           'CLAUDE.md':INSTRUCTIONS if legacy else auto.INSTRUCTIONS if profile=='auto' else build.INSTRUCTIONS,
           '.claude/settings.json':json.dumps({'permissions':{'deny':[
               'Bash','PowerShell','Edit','Write','NotebookEdit','Agent','Task','WebFetch','WebSearch']}},indent=2),
           '.gitignore':'/.mcp.json\n/.claude/\n/CLAUDE.md\n'+''.join('/'+k+'\n' for k in keep)}
    if profile=='auto':
        # The same lead instructions for hosts that read AGENTS.md (Codex, OpenCode and others).
        (repo/'.codex').mkdir()
        files['.codex/config.toml']=codex_config(configuration(repo,name,ident)['mcpServers']['hads'],repo)
        files['.gitignore']+='/.codex/\n'
        files['AGENTS.md']=auto.INSTRUCTIONS
        files['.gitignore']+='/AGENTS.md\n'
    if content_folder:
        (repo/content_folder).mkdir()
        for filename in ('CLAUDE.md','AGENTS.md'):
            files[filename]+=f'\nUse {content_folder}/ exactly once as the prefix of every generated project path.\n'
    for filename,content in files.items():
        with (repo/filename).open('xb') as f:
            f.write(content.encode('utf8'))
    init(name,repo,'Claude Code supervised first milestone' if legacy else 'Waiting for a project goal',
         home,identity=ident,constraints=POLICY if legacy else client_policy if profile=='auto' else build.POLICY,
         build=not legacy)
    if profile=='auto':
        with Store(name,home).edit({'profile':'auto','limits':auto.DEFAULT_LIMITS},'operator',acquire=True) as s:
            s['build'].update(kind='auto',auto=dict(limits=dict(auto.DEFAULT_LIMITS),run=dict(state='idle')))
            if delegate_code:
                s['build']['auto']['limits']['lead_reviews']=True
            if content_folder:
                s['build']['content_folder']=content_folder
            if design_gate:
                # Design first: building waits for an operator-approved design baseline.
                from .profiles import DEFAULT
                s['project_profile']=dict(DEFAULT,design_gate=True)
    binding={'id':ident,'repo':str(repo),'files':{k:digest((repo/k).read_bytes()) for k in files}}
    if godot_playtest:
        binding['godot_playtest']=True
    with (home/name/'claude.json').open('x',encoding='utf8') as f:
        f.write(encode(binding))
    return {'name':name,'id':ident,'folder':str(repo),'profile':profile}


def check_project(store,ident,folder):
    from . import build, auto
    state=store.read()
    repo=Path(folder).resolve(strict=True)
    binding=json.loads((store.folder/'claude.json').read_text(encoding='utf8'))
    # Existing bindings carry legacy policy text. Never rewrite a saved project.
    policy=auto.CLIENT_POLICY if '.codex/config.toml' in binding['files'] else auto.POLICY
    from .godot_smoke import POLICY as GODOT
    if binding.get('godot_playtest') is True:
        policy=auto.CLIENT_POLICY[:-1]+[GODOT]
    require(repo==Path(state['binding']['repo'])==Path(binding['repo']) and
            state['id']==ident==binding['id'] and state['constraints']==(
                ((auto.PLAY_POLICY if state.get('player') else auto.RUST_POLICY if state.get('rust_gate') else policy)
                 if state['build'].get('auto') else build.POLICY) if 'build' in state else POLICY),'Project mismatch')
    for filename,h in binding['files'].items():
        file=repo/filename
        require(file.resolve()==file and not file.is_symlink() and digest(file.read_bytes())==h,
                'Project setup file changed')
    return state


def picker():
    import tkinter as tk
    from tkinter import filedialog,messagebox
    root=tk.Tk()
    from . import theme
    theme.install(root)
    root.withdraw()
    folder=filedialog.askdirectory(title='Choose a new empty folder for Claude Code',mustexist=True)
    if folder:
        auto=messagebox.askyesnocancel('Formics project type',
            'Create an AUTONOMOUS project?\n\nYes: Codex or Claude Code leads. Subscription files require approval. Go workers run in '
            'parallel without per-request approval, within limits you set in the Monitor Settings tab '
            '(default $5 spend cap, 4 at once, depth 2, 64 files).\n\nNo: supervised project. Each request '
            'and file needs your local approval.')
        if auto is None:
            root.destroy()
            return
        try:
            info=prepare(folder,profile='auto' if auto else 'supervised',design_gate=auto)
            messagebox.showinfo('Formics project ready',
                'Open this folder in Claude Code or, for autonomous projects, Codex.\n\n'+info['folder']+
                '\n\nChoose your lead model, review the hads tool connection and describe the first goal. No model was started.'+
                ('\n\nReview the limits in the Monitor Settings tab first.' if auto else ''))
        except Exception as e:
            messagebox.showerror('Formics setup stopped',str(e))
    root.destroy()
