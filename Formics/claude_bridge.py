"""Start a private stdio server for the exact registered Claude Code folder."""
import os
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from hads.claude_project import STATE, picker
from hads.store import Store

if __name__=='__main__':
    if sys.argv[1:]==['--new']:
        picker()
    else:
        from hads.bridge import serve
        name,ident,repo=sys.argv[1:]
        if Path(os.getenv('CLAUDE_PROJECT_DIR',os.getcwd())).resolve()!=Path(repo).resolve():
            raise SystemExit('Open the original local project root in Claude Code.')
        serve(Store(name,STATE),ident,repo)
