"""Try a web project before deciding: the page with its own files in one locked copy, opened in the user's browser.

The copy runs in a sandboxed frame without network, storage or access to files, like the pictures (render.py), but at normal
speed and with sound. A file that waits for a review is used in its new version, so a decision can follow playing it."""
import re
import webbrowser
from html import escape

from . import looks, render
from .workspace import digest, require

START = '''<script>(function(){var box=function(){var d={};return{getItem:function(k){return k in d?d[k]:null},setItem:function(k,v){d[k]=String(v)},removeItem:function(k){delete d[k]},clear:function(){d={}},key:function(i){return Object.keys(d)[i]||null},get length(){return Object.keys(d).length}}};
["localStorage","sessionStorage"].forEach(function(n){try{Object.defineProperty(window,n,{value:box(),configurable:true})}catch(e){}});
window.addEventListener("error",function(e){if(document.getElementById("formics-error"))return;var b=document.createElement("div");b.id="formics-error";b.textContent="Something went wrong in this page: "+e.message;b.style.cssText="position:fixed;left:0;right:0;bottom:0;z-index:99999;background:#b00020;color:#fff;font:15px sans-serif;padding:8px";(document.body||document.documentElement).appendChild(b)})})();</script>'''
WEB = ('.html', '.htm', '.js', '.css', '.json', '.svg')


def page(s, path=''):
    """The page to open for a file of this project, or ''. A page opens itself, other web files open the main page."""
    from . import godot
    if godot.is_godot(s):
        main = godot.root_of(s)+'project.godot'
        made = any(t['path'] == main and (t['status'] == 'verified' or t.get('stage')) for t in s['tasks'].values())
        return main if made and (not path or path.lower().endswith(('.gd', '.tscn', '.tres', '.gdshader', '.godot'))) else ''
    live = [t for t in s['tasks'].values() if t['status'] != 'cancelled' and (t['status'] == 'verified' or t.get('stage'))]
    pages = sorted((t['path'] for t in live if t['path'].lower().endswith(('.html', '.htm'))), key=lambda p: (p.count('/'), not p.lower().endswith('index.html'), p))
    if path and not path.lower().endswith(WEB):
        return ''
    return path if path in pages else pages[0] if pages else ''


class FromAddress(ValueError):
    """The locked copy can not show this page: it loads its parts by their address."""


def build(store, s, path):
    """(document, waiting files in it)"""
    used = {}
    read = looks.reader(store, s, used)
    raw = read(path)
    require(raw, 'The page is not written yet')
    html = render.inline(raw.decode('utf8', 'replace'), read)
    if re.search(r'''(?m)^\s*(?:import|export)\b[^;\n]*["']\.{1,2}/|\}\s*from\s*["']\.{1,2}/|new\s+(?:Shared)?Worker\s*\(\s*(?:new\s+URL\s*\(\s*)?["']|<script[^>]*type=["']module["'][^>]*src=''', html):
        raise FromAddress('This page loads its parts in a way that only works from an address')
    at = re.search(r'(?i)<head[^>]*>', html)
    inner = html[:at.end()]+START+html[at.end():] if at else '<!doctype html><head>'+START+'</head>'+re.sub(r'(?i)<!doctype[^>]*>', '', html)
    policy = render.POLICY.format("script-src 'unsafe-inline'; media-src data: blob:; font-src data:; ")
    document = ('<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="'+policy+'"><title>Trying '+escape(path)+' · Formics</title>'
                '<style>html,body{margin:0;height:100%;overflow:hidden;background:#111}iframe{border:0;width:100vw;height:100vh;display:block}</style>'
                '<iframe sandbox="allow-scripts allow-pointer-lock" allow="autoplay; fullscreen; gamepad" srcdoc="'+escape(inner, quote=True)+'" onload="this.focus()" autofocus></iframe>')
    from . import reviews
    waiting = {r['task'] for r in reviews.pending(s).values()}
    return document, [s['tasks'][k]['path'] for k in used if k in waiting]


def open_page(store, s, path=''):
    """Open the page in the user's browser. Returns a sentence that says what was opened."""
    target = page(s, path)
    require(target, 'There is no page to try yet')
    if target.endswith('project.godot'):
        from . import godot, reviews
        godot.play(store, s)
        new = len([1 for r in reviews.pending(s).values() if r['path'].startswith(godot.root_of(s))])
        return 'The game is starting in its own window'+(', with the new versions that wait for you.' if new else '. That takes some seconds.')
    try:
        document, waiting = build(store, s, target)
    except FromAddress:
        from urllib.parse import quote
        from . import reviews, served
        require(webbrowser.open(served.address(store, s['binding']['repo'])+quote(target)), 'Your browser could not be opened')
        new = [r['path'].rsplit('/', 1)[-1] for r in reviews.pending(s).values() if r['path'].lower().endswith((*WEB, '.mjs'))]
        return 'Opened in your browser'+(', with the new version of '+', '.join(new[:3]) if new else '')+'. It works as long as Formics is open.'
    folder = store.folder/'previews'
    folder.mkdir(exist_ok=True)
    file = folder/('try-'+digest(document.encode())[:16]+'.html')
    if not file.exists():
        for old in sorted(folder.glob('try-*.html'), key=lambda p: p.stat().st_mtime)[:-4]:
            old.unlink(missing_ok=True)          # these copies are ours, and only the newest few are useful
        file.write_text(document, encoding='utf8')
    require(webbrowser.open(file.as_uri()), 'Your browser could not be opened')
    names = ', '.join(p.rsplit('/', 1)[-1] for p in waiting[:3])
    return 'Opened in your browser'+(f', with the new version of {names}.' if waiting else '.')
