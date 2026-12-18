"""Offline default. Additional engines must be installed with the controller, never a project."""
import json
from importlib.util import find_spec
from .workspace import require,encode
from .context import safe

def proposal(req,text):
    require(len(text.encode())<=req['output_limit'],'Response too long')
    obj=json.loads(safe(text))
    require(isinstance(obj,dict),'Expected object')
    if req.get('tools')==['decide']:
        require(set(obj)=={'choice','reason'} and obj['choice'] in req['choices']
                and isinstance(obj['reason'],str) and obj['reason'].strip(),'Invalid decision')
        return obj
    if set(obj)=={'question'}:
        require(isinstance(obj['question'],str) and obj['question'].strip(),'Need specific question')
    else:
        require(set(obj)=={'path','content'} and obj['path']==req['scope'] and
                isinstance(obj['content'],str) and 'propose' in req['tools'],'Invalid operation')
    return obj

class Script:
    def __call__(self,req):
        text=encode(req['fixture'])
        return proposal(req,text),len(encode(req['messages']).encode()),len(text.encode())

class Offline:
    OFFLINE=HOSTED=METERED=()
    WORKTREE_POOL='.formics'


if find_spec(__package__+'._integration') is None:
    extension=Offline()
else:
    from . import _integration as extension
