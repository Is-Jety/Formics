"""Repository-relative output boundaries. Existing projects default to the repository root."""
from pathlib import Path
import re
from .workspace import require

def validate(folder):
    require(isinstance(folder,str) and (not folder or
        re.fullmatch('[A-Za-z0-9_][A-Za-z0-9_-]{0,39}',folder) and not Path(folder).is_reserved()),
        'Use a single ordinary content folder name or leave it blank')
    return folder

def root(s):
    return validate(s.get('build',{}).get('content_folder',''))

def allowed(s,path):
    prefix=root(s)
    return not prefix or (isinstance(path,str) and path.startswith(prefix+'/') and
                          not path.startswith(prefix+'/'+prefix+'/'))
