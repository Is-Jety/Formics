"""Browser game interface and local packaging. Never execute a proposed module."""
from html import escape
from pathlib import Path
import os
import re
import subprocess
import tempfile
from .workspace import require

from .paths import WORKSPACE
NODE=WORKSPACE/'runtime/node-v24.24.0-win-x64/node.exe'
# Clones do not include the local runtime. Only use the path recorded during setup.
_node_config=Path(__file__).resolve().parents[1]/'.venv'/'node-path.txt'
if not NODE.is_file() and _node_config.is_file():
    _installed=Path(_node_config.read_text(encoding='utf8').strip())
    if _installed.is_absolute() and _installed.is_file():
        NODE=_installed
PARTS={'start.js':'start(g)','step.js':'step(g,k,dt)','draw.js':'draw(g,c)'}
INTERFACE="""Make a local 960 by 540 Canvas game. Each file declares ONE plain function, no modules or top-level calls.
start(g) initializes an empty mutable state object. step(g,k,dt) updates it at 60 Hz, dt in seconds,
k is a map of held KeyboardEvent.code values e.g. k.ArrowLeft and k.Space. Set g.over=true to finish.
draw(g,c) paints the entire scene and HUD using CanvasRenderingContext2D c. The host clears each frame,
handles pause (P), restart (R), scaling and animation. No DOM, timers, global state, imports, storage,
audio, external resources or network. Use only g for shared state. ASCII source only."""

def syntax(text):
    env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR')}
    with tempfile.TemporaryDirectory() as folder:
        try:
            result=subprocess.run([str(NODE),'--check','--input-type=commonjs','-'],
                input=text.encode(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                cwd=folder,env=env,timeout=5,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        except (OSError,subprocess.TimeoutExpired):
            raise ValueError('Game syntax checker unavailable') from None
    require(result.returncode==0,'JavaScript syntax check failed')

def check_part(path,raw):
    text=raw.decode()
    signature=PARTS[path]
    name,args=signature[:-1].split('(')
    pattern=r'\s*function\s+'+name+r'\s*\(\s*'+r'\s*,\s*'.join(args.split(','))+r'\s*\)\s*\{'
    require(re.match(pattern,text) and text.rstrip().endswith('}'),'Wrong game interface')
    require(text.isascii() and len(raw)<=6400 and not re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]',text),
            'Invalid game source')
    # Static lint only. The operator reviews source and the browser frame restricts privileges.
    require(not re.search(r'(?i)</?script|<!--|https?:|javascript:|\b(?:window|document|location|parent|navigator|'
                          r'globalThis|top|self|localStorage|sessionStorage|indexedDB|fetch|WebSocket|Worker|'
                          r'XMLHttpRequest|eval|Function\s*\(|constructor|import|export|require|setTimeout|'
                          r'setInterval|requestAnimationFrame|process|Deno|Bun)\b',text),'Unsupported browser API')
    require(re.search(r'\bg[.[]',text) and (path!='draw.js' or re.search(r'\bc\.',text)),'Missing game state or drawing')
    syntax('"use strict";\n'+text)
    return 4

LOOP="""
const surface=document.querySelector('canvas'), pen=surface.getContext('2d');
const keys=Object.create(null);
let game,paused=false,then=0,acc=0;
function reset(){game={over:false};start(game);paused=false;acc=0;}
function clearKeys(){for(const key in keys)delete keys[key];}
addEventListener('blur',()=>{clearKeys();paused=true;});
addEventListener('keydown',e=>{
 if(e.ctrlKey||e.altKey||e.metaKey||e.code==='Tab')return;
 e.preventDefault();keys[e.code]=true;
 if(!e.repeat&&e.code==='KeyR')reset();
 if(!e.repeat&&e.code==='KeyP')paused=!paused;
});
addEventListener('keyup',e=>{delete keys[e.code];});
surface.onpointerdown=()=>{surface.focus();paused=false;};
function tick(now){
 acc+=Math.min(0.1,(now-then)/1000);then=now;
 while(acc>=1/60){if(!paused&&!game.over)step(game,keys,1/60);acc-=1/60;}
 pen.reset();pen.save();draw(game,pen);pen.restore();
 if(paused||game.over){
  pen.fillStyle='#071123cc';pen.fillRect(0,0,960,540);
  pen.fillStyle='white';pen.font='bold 32px system-ui';pen.textAlign='center';
  pen.fillText(game.over?'Game over  /  R to restart':'Paused  /  P to resume',480,270);
 }
 requestAnimationFrame(tick);
}
reset();surface.focus();requestAnimationFrame(tick);
"""

def package(title,controls,parts):
    require(list(parts)==list(PARTS),'Incomplete game')
    for path,raw in parts.items():
        check_part(path,raw)
    script='"use strict";\n'+'\n'.join(raw.decode() for raw in parts.values())+'\n'+LOOP
    syntax(script)
    inner="""<!doctype html><meta charset=utf-8>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<style>*{margin:0}canvas{display:block;width:100%;outline:none}</style>
<canvas width="960" height="540" tabindex="0"></canvas><script>"""+script+'</script>'
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title>
<style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:radial-gradient(ellipse at top,#193047,#080e1b 72%);color:#f4f8ff;font:16px system-ui}}
main{{width:min(94vw,126vh,1120px)}}header,footer{{display:flex;align-items:center;justify-content:space-between;gap:1em;flex-wrap:wrap}}
h1{{font-size:clamp(20px,3vw,36px);letter-spacing:-.04em;margin:0}}small{{color:#6df1d9;letter-spacing:.16em;font-weight:700}}
iframe{{display:block;width:100%;aspect-ratio:16/9;border:0;border-radius:14px;background:#071222;box-shadow:0 12px 48px #0006; margin:20px 0}}
footer{{color:#ccdaef;font-size:14px}}b{{color:#8cf2dc}}
</style><main><header><h1>{escape(title)}</h1><small>LOCAL ARCADE</small></header>
<iframe title="Game" sandbox="allow-scripts" srcdoc="{escape(inner,quote=True)}"></iframe>
<footer><span>{escape(controls)}</span><span>Click game to focus &nbsp; <b>P</b> Pause &nbsp; <b>R</b> Restart</span></footer></main></html>"""
