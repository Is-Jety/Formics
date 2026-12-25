"""Read-only layout preview. Reconstruct allowlisted elements with no active content."""
from html import escape
from html.parser import HTMLParser
import tempfile
from pathlib import Path
import webbrowser
from .workspace import require


class Layout(HTMLParser):
    tags=set('header footer main article section nav div aside span p h1 h2 h3 h4 h5 h6 ul ol li dl dt dd em strong small b i button label select option textarea table tr th td thead tbody br hr pre code details summary fieldset legend progress'.split())

    def __init__(self):
        super().__init__()
        self.parts=[]
        self.hidden=None
        self.styles=[]

    def handle_starttag(self,tag,attrs):
        if self.hidden:
            return
        if tag in ('script','style','title'):
            self.hidden=tag
        elif tag in self.tags:
            props=''.join(' '+k+'="'+escape(v)+'"' for k,v in attrs if k in ('class','id','style') and v)
            self.parts.append('<'+tag+props+'>')

    def handle_endtag(self,tag):
        if self.hidden:
            if self.hidden==tag:
                self.hidden=None
        elif tag in self.tags:
            self.parts.append('</'+tag+'>')

    def handle_data(self,text):
        if self.hidden=='style':
            self.styles.append(text)
        elif not self.hidden:
            self.parts.append(escape(text))


def document(html,styles):
    layout=Layout()
    layout.feed(html)
    layout.close()
    css='\n'.join([*styles,*layout.styles]).replace('<',r'\3c ')
    return ("""<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy"
        content="default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'">
        <title>Formics static layout preview</title><style>"""+css+'</style><body>'+''.join(layout.parts))


def preview(store,review):
    s=store.read()
    require(review['path'].lower().endswith(('.html','.htm','.css')),'Only static layouts are supported')
    raw=store.get(review['stage']).decode()
    styles=[]
    if review['path'].lower().endswith('.css'):
        styles.append(raw)
        raw='<main><h1>Heading</h1><p>Sample paragraph</p><button>Button</button></main>'
    for t in s['tasks'].values():
        if t['path'].lower().endswith('.css') and t.get('stage') and t['stage']!=review['stage']:
            styles.append(store.get(t['stage']).decode())
    with tempfile.NamedTemporaryFile(dir=store.folder,prefix='layout-',suffix='.html',delete=False) as tmp:
        tmp.write(document(raw,styles).encode())
    webbrowser.open(Path(tmp.name).as_uri())
