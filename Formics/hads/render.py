"""Turn drawings and pages made in code into PNG pictures, with the browser that is already on this PC.

Drawings (SVG) are rebuilt from an allowlist first: no scripts, links, outside files or embedded pages.
Pages and scenes run their own code, so they need the operator's `pictures` setting. They run in a sandboxed
frame of a hidden browser with an empty temporary profile, no network, no storage and a deadline. Nothing from
the project folder is served to them except the files that are put into the page here."""
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from html import escape
from pathlib import Path

from .workspace import require

SIDE, MAX_PNG, MAX_SVG = 1600, 8 << 20, 60000
NO_BROWSER = 'No Edge or Chrome was found on this PC, so pictures can not be made'
SVG = 'http://www.w3.org/2000/svg'
XLINK = 'http://www.w3.org/1999/xlink'
TAGS = set('''svg g defs symbol use title desc path rect circle ellipse line polyline polygon text tspan textPath clipPath mask pattern
 linearGradient radialGradient stop filter feGaussianBlur feOffset feMerge feMergeNode feBlend feColorMatrix feComposite feFlood feMorphology
 feTurbulence feDisplacementMap feDropShadow feComponentTransfer feFuncR feFuncG feFuncB feFuncA feSpecularLighting feDiffuseLighting
 fePointLight feDistantLight feSpotLight style marker'''.split())
OUTSIDE = re.compile(r'(?i)(?:url\s*\(\s*["\']?(?!["\']?#)|@import|javascript:|data:|expression\s*\(|https?:|file:|\\)')
POLICY = "default-src 'none'; style-src 'unsafe-inline'; {}img-src data:; form-action 'none'; base-uri 'none'"


def clean_svg(text):
    """The SVG in a reply, rebuilt from allowed parts. ValueError says what is wrong in words a worker can use."""
    found = re.search(r'<svg\b.*</svg\s*>', text or '', re.S | re.I)
    require(found, 'Reply with one complete <svg>...</svg> drawing')
    raw = found.group(0)
    require(len(raw) <= MAX_SVG, f'Drawing too large: keep it under {MAX_SVG} characters')
    require('<!' not in re.sub(r'<!--.*?-->', '', raw, flags=re.S), 'No DOCTYPE, entities or CDATA in the drawing')
    if 'xmlns=' not in raw.split('>', 1)[0]:
        raw = raw.replace('<svg', f'<svg xmlns="{SVG}"', 1)
    if 'xlink:' in raw and 'xmlns:xlink' not in raw:
        raw = raw.replace('<svg', f'<svg xmlns:xlink="{XLINK}"', 1)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError('The drawing is not valid SVG: '+str(exc)[:120]) from None

    def rebuild(node):
        name = node.tag.replace('{'+SVG+'}', '') if isinstance(node.tag, str) else ''
        if name not in TAGS:
            return None
        out = ET.Element('{'+SVG+'}'+name)
        for key, value in node.attrib.items():
            key = 'href' if key == '{'+XLINK+'}href' else key
            if '{' in key or key.lower().startswith('on') or key == 'href' and not value.startswith('#') or OUTSIDE.search(value):
                continue
            out.set(key, value)
        out.text, out.tail = node.text, node.tail
        if name == 'style' and OUTSIDE.search(node.text or ''):
            out.text = ''
        for child in node:
            made = rebuild(child)
            if made is not None:
                out.append(made)
            elif child.tail and len(out):
                out[-1].tail = (out[-1].tail or '')+child.tail
        return out
    clean = rebuild(root)
    require(clean is not None and len(clean), 'The drawing is empty')
    if not clean.get('viewBox'):
        size = [re.fullmatch(r'\s*(\d+(?:\.\d+)?)(?:px)?\s*', clean.get(k, '')) for k in ('width', 'height')]
        require(all(size), 'Give the svg a viewBox')
        clean.set('viewBox', '0 0 '+' '.join(m.group(1) for m in size))
    ET.register_namespace('', SVG)
    return ET.tostring(clean, encoding='unicode')


def shape(svg, longest=960):
    """(width, height) in pixels for a drawing, from its viewBox."""
    box = [float(x) for x in re.split(r'[\s,]+', ET.fromstring(svg).get('viewBox').strip())]
    require(len(box) == 4 and box[2] > 0 and box[3] > 0 and max(box[2:])/min(box[2:]) <= 8, 'Use a viewBox with a normal width and height')
    k = longest/max(box[2:])
    return max(64, round(box[2]*k)), max(64, round(box[3]*k))


class PictureProblem(ValueError):
    """This PC could not make the picture. The drawing or page may be fine, so asking a worker again does not help."""


def possible(ok, why):
    if not ok:
        exc = PictureProblem(why)
        exc.refusal = True
        raise exc


def browser():
    """The Chromium browser on this PC (Edge comes with Windows), or None."""
    # The runner starts with few environment variables, so the usual folders are also named by the Windows drive.
    drive = (os.environ.get('SYSTEMROOT') or os.environ.get('WINDIR') or 'C:')[:2]
    roots = [os.environ.get(k) for k in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA')]+[drive+'\\Program Files (x86)', drive+'\\Program Files']*(os.name == 'nt')
    for tail in ('Microsoft/Edge/Application/msedge.exe', 'Google/Chrome/Application/chrome.exe'):
        for root in roots:
            if root and (Path(root)/tail).is_file():
                return Path(root)/tail
    for name in ('chromium', 'google-chrome', 'chromium-browser', 'microsoft-edge'):
        if shutil.which(name):
            return Path(shutil.which(name))
    return None


def shoot(document, width, height, timeout=45):
    """One picture of a complete HTML document. The document is trusted wrapping around untrusted content."""
    exe = browser()
    possible(exe, NO_BROWSER)
    require(64 <= width <= SIDE and 64 <= height <= SIDE, f'Pictures are 64 to {SIDE} pixels on each side')
    folder = Path(tempfile.mkdtemp(prefix='formics-picture-'))
    try:
        page, out = folder/'page.html', folder/'picture.png'
        page.write_text(document, encoding='utf8')
        args = [str(exe), '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check', '--disable-extensions', '--disable-sync',
                '--disable-background-networking', '--disable-features=IsolateSandboxedIframes', '--virtual-time-budget=1000', '--disable-component-update', '--disable-default-apps', '--mute-audio', '--hide-scrollbars',
                '--force-device-scale-factor=1', '--host-resolver-rules=MAP * ~NOTFOUND', '--proxy-server=127.0.0.1:9',
                '--user-data-dir='+str(folder/'profile'), f'--window-size={width},{height}', '--screenshot='+str(out)]
        env = {k: v for k, v in os.environ.items() if k.upper() in ('SYSTEMROOT', 'WINDIR', 'PATH', 'HOME', 'LANG', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'SYSTEMDRIVE')}
        env.update(TEMP=str(folder), TMP=str(folder), LOCALAPPDATA=str(folder), USERPROFILE=str(folder), APPDATA=str(folder))
        try:
            subprocess.run([*args, page.as_uri()], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout,
                           env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except subprocess.TimeoutExpired:
            possible(False, 'Taking the picture took too long')
        raw = out.read_bytes() if out.is_file() else b''
    finally:
        for _ in range(5):              # the browser lets go of its profile a moment after it ends
            shutil.rmtree(folder, ignore_errors=True)
            if not folder.exists():
                break
            time.sleep(.2)
    possible(raw.startswith(b'\x89PNG') and len(raw) <= MAX_PNG, 'The browser did not return a picture')
    return raw


def draw(svg):
    """(png, width, height) of a cleaned drawing. No code runs."""
    width, height = shape(svg)
    head = '<meta http-equiv="Content-Security-Policy" content="'+POLICY.format('')+'">'
    return shoot('<!doctype html><meta charset="utf-8">'+head+'<style>html,body{margin:0;background:#fff}svg{display:block;width:100vw;height:100vh}</style>'
                 +svg, width, height), width, height


# Runs before the page's own code: a clock that this script steps by itself, storage that forgets, clicks, keys and visible
# errors. While it skips ahead, canvases on the page are not painted: only the last second is, which keeps long waits quick.
# All steps are done before the page counts as loaded, so the picture shows exactly the asked moment.
PRELUDE = '''(function(){var S=%s,now=0,start=Date.now(),id=1,Q=[],real=Date.now.bind(Date);
var box=function(){var d={};return{getItem:function(k){return k in d?d[k]:null},setItem:function(k,v){d[k]=String(v)},removeItem:function(k){delete d[k]},clear:function(){d={}},key:function(i){return Object.keys(d)[i]||null},get length(){return Object.keys(d).length}}};
["localStorage","sessionStorage"].forEach(function(n){try{Object.defineProperty(window,n,{value:box(),configurable:true})}catch(e){}});
var add=function(f,ms,every,args){var k=id++;Q.push({k:k,f:f,at:now+Math.max(1,+ms||0),every:every?Math.max(1,+ms||0):0,a:args});return k};
var drop=function(k){Q=Q.filter(function(q){return q.k!==k})};
window.setTimeout=function(f,ms){return add(f,ms,false,[].slice.call(arguments,2))};window.setInterval=function(f,ms){return add(f,ms,true,[].slice.call(arguments,2))};
window.clearTimeout=window.clearInterval=window.cancelAnimationFrame=drop;
window.requestAnimationFrame=function(f){var k=id++;Q.push({k:k,f:f,at:now+F,every:0,raf:true});return k};var F=1000/60;
performance.now=function(){return now};Date.now=function(){return start+now};
var say=function(m){if(document.getElementById("formics-error"))return;var b=document.createElement("div");b.id="formics-error";b.textContent="Script error: "+m;b.style.cssText="position:fixed;left:0;right:0;bottom:0;z-index:99999;background:#b00020;color:#fff;font:14px sans-serif;padding:6px";(document.body||document.documentElement).appendChild(b)};
window.addEventListener("error",function(e){say(e.message)});
var fast=false,C=window.CanvasRenderingContext2D&&CanvasRenderingContext2D.prototype;
if(C)["fill","stroke","fillRect","strokeRect","clearRect","fillText","strokeText","drawImage"].forEach(function(n){var f=C[n];C[n]=function(){if(!(fast&&this.canvas.isConnected))return f.apply(this,arguments)}});
var run=function(until,limit){while(real()<limit){var n=null;for(var i=0;i<Q.length;i++)if(Q[i].at<=until&&(!n||Q[i].at<n.at))n=Q[i];if(!n)break;now=Math.max(now,n.at);
if(n.every)n.at=now+n.every;else drop(n.k);try{typeof n.f==="function"?n.f.apply(window,n.raf?[now]:n.a||[]):0}catch(e){say(e.message)}}now=Math.max(now,until)};
var settle=function(end){if(document.getAnimations)document.getAnimations().forEach(function(a){try{if(end&&isFinite(a.effect.getComputedTiming().endTime))a.finish()}catch(e){}})};
var code=function(k){return/^[a-z]$/i.test(k)?"Key"+k.toUpperCase():/^[0-9]$/.test(k)?"Digit"+k:k===" "?"Space":k==="Shift"||k==="Control"||k==="Alt"?k+"Left":k};
window.addEventListener("load",function(){var limit=real()+12000;run(100,limit);settle(false);S.clicks.forEach(function(c){var e=document.querySelector(c);if(e)e.click();else say("nothing to click at "+c);run(now+100,limit)});
if(window.formicsScene)try{window.formicsScene()}catch(e){say(e.message)}
S.keys.forEach(function(k){[window,document].forEach(function(w){w.dispatchEvent(new KeyboardEvent("keydown",{key:k,code:code(k)}))})});var end=now+S.seconds*1000;fast=true;run(end-1000,limit);fast=false;settle(S.seconds>1);run(end,limit)})})();'''


def run_page(html, width, height, clicks=(), keys=(), seconds=1.0):
    """A picture of a page after its own code ran for some seconds. Only with the operator's setting."""
    prelude = '<script>'+(PRELUDE % json.dumps(dict(clicks=list(clicks), keys=list(keys), seconds=seconds))).replace('</', '<\\/')+'</script>'
    at = re.search(r'(?i)<head[^>]*>', html)
    inner = html[:at.end()]+prelude+html[at.end():] if at else '<!doctype html><head>'+prelude+'</head>'+re.sub(r'(?i)<!doctype[^>]*>', '', html)
    head = '<meta http-equiv="Content-Security-Policy" content="'+POLICY.format("script-src 'unsafe-inline'; ")+'">'
    document = ('<!doctype html><meta charset="utf-8">'+head+'<style>html,body{margin:0;height:100%;overflow:hidden;background:#fff}iframe{border:0;width:100vw;height:100vh;display:block}</style>'
                '<iframe sandbox="allow-scripts" srcdoc="'+escape(inner, quote=True)+'"></iframe>')
    return shoot(document, width, height)


def inline(html, read):
    """Put a page's own local scripts, styles and pictures into it. read(path) gives bytes or None."""
    def local(value):
        value = value.strip().split('?')[0].split('#')[0]
        return value if value and not re.match(r'(?i)[a-z][a-z0-9+.-]*:|//', value) else None

    def script(m):
        src = re.search(r'''(?i)\bsrc\s*=\s*["']?([^"'\s>]+)''', m.group(1))
        body = read(local(src.group(1))) if src and local(src.group(1)) else None
        if not src:
            return m.group(0)
        kind = ' type="module"' if re.search(r'(?i)type\s*=\s*["\']?module', m.group(1)) else ''
        return f'<script{kind}>'+(body or b'').decode('utf8', 'replace').replace('</script', '<\\/script')+'</script>'

    def link(m):
        href = re.search(r'''(?i)\bhref\s*=\s*["']?([^"'\s>]+)''', m.group(0))
        body = read(local(href.group(1))) if href and re.search(r'(?i)stylesheet', m.group(0)) and local(href.group(1)) else None
        return '<style>'+body.decode('utf8', 'replace').replace('</style', '<\\/style')+'</style>' if body else ''

    def image(m):
        body = read(local(m.group(2))) if local(m.group(2)) else None
        kind = {'png': 'png', 'jpg': 'jpeg', 'jpeg': 'jpeg', 'gif': 'gif', 'webp': 'webp', 'svg': 'svg+xml'}.get(m.group(2).split('?')[0].rsplit('.', 1)[-1].lower())
        return m.group(1)+'"data:image/'+kind+';base64,'+base64.b64encode(body).decode()+'"' if body and kind else m.group(0)
    html = re.sub(r'(?is)<script\b([^>]*)>.*?</script\s*>', script, html)
    html = re.sub(r'(?i)<link\b[^>]*>', link, html)
    return re.sub(r'''(?i)(<img\b[^>]*?\bsrc\s*=\s*)["']([^"']+)["']''', image, html)
