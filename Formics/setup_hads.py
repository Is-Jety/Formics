"""Install into this dedicated Formics folder. No global package changes."""
import os, sys, subprocess, shutil, venv
from pathlib import Path
base=Path(__file__).resolve().parent
os.chdir(base)
if not (3,12)<=sys.version_info[:2]<=(3,14):
    sys.exit("Use Python 3.12, 3.13 or 3.14. The pinned dependency set is tested on 3.12 and 3.14.")
def run(*args):
    subprocess.run(args,check=True)
npm=shutil.which("npm.cmd" if os.name=="nt" else "npm")
node=shutil.which('node')
if not shutil.which('git'):
    sys.exit("Install Git first (https://git-scm.com), then run setup again.")
run('git','--version')
py=base/'.venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
if not py.exists(): venv.create('.venv',with_pip=True)
run(py,'-m','pip','install','--disable-pip-version-check','-r','requirements.txt')
run(py,'-m','pip','check')
if npm and node:
    run('node','--version')
    run(npm,'ci','--ignore-scripts','--no-audit','--no-fund')
    run('node','node_modules/opencode-ai/postinstall.mjs')
    # Absolute path: Windows does not resolve a relative path with forward slashes when launching a program.
    run(str(base/'node_modules'/'opencode-ai'/'bin'/('opencode.exe' if os.name=='nt' else 'opencode')),'--version')
    # Keep syntax checks independent of the working directory of a project or MCP client.
    (base/'.venv'/'node-path.txt').write_text(str(Path(node).resolve()),encoding='utf8')
    run(py,'smoke.py')
else:
    print("Node.js with npm not found: Formics' own OpenCode copy and JavaScript syntax checks are skipped. "
          "An OpenCode you install yourself can be connected in Monitor > Connections.")
if (base/'rotation.py').is_file():          # the tests are not a part of every copy
    run(py,'rotation.py')
run(py,'-c','import langgraph; from hads import auto')
if subprocess.run([str(py),'-c','import tkinter']).returncode:
    print('This Python has no Tk, so the Formics window can not open. On Debian or Ubuntu install python3-tk.')
print("Formics foundation verified. No AI account connected. See README.md.")
