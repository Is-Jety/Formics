"""Offline interface checks for an operator-selected OpenCode executable."""
import os
import re
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from .workspace import file_hash

REQUIRED = ('--pure','--print-logs','--log-level','--format','--title','--model','--variant','--thinking')


@lru_cache(maxsize=12)
def check(path, sha256, flags=REQUIRED):
    # No workspace, prompt, credentials or model invocation in this probe.
    with tempfile.TemporaryDirectory(prefix='formics-cli-') as tmp:
        env = {k:v for k,v in os.environ.items() if k.upper() in
               ('SYSTEMROOT','WINDIR','PATH','TEMP','TMP','COMSPEC','PATHEXT')}
        env.update(HOME=tmp, USERPROFILE=tmp, APPDATA=tmp, LOCALAPPDATA=tmp,
                   OPENCODE_DISABLE_AUTOUPDATE='true')
        try:
            if file_hash(Path(path)) != sha256:
                return 'Executable changed. Approve it again in Connections.'
            result = subprocess.run([str(path),'run','--help'],cwd=tmp,env=env,
                capture_output=True,stdin=subprocess.DEVNULL,timeout=12,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        except (OSError,subprocess.TimeoutExpired):
            return 'Cannot verify OpenCode run options. Check Connections.'
        if result.returncode:
            return 'OpenCode run --help failed. Check Connections.'
        options = set(re.findall(r'--[a-z][a-z0-9-]*',(result.stdout+result.stderr).decode('utf8','ignore')))
        missing = [flag for flag in flags if flag not in options]
        return ('OpenCode run help lacks '+', '.join(missing)+'. Select a compatible CLI in Connections.'
                if missing else '')
