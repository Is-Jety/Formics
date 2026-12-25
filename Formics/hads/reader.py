"""Local, read-only formatting for design documents. Never evaluate HTML or load links."""
import re
import textwrap
from .dpi import font,px
from .theme import BG,TEXT,EMPHASIS

def cells(line):
    return [v.strip().replace(r'\|','|') for v in re.split(r'(?<!\\)\|',line.strip().strip('|'))]

def plain(text):
    return re.sub(r'\*\*(.+?)\*\*|'+r'\x60([^\x60]+)\x60',lambda m:m[1] or m[2],text)

def table(box,rows,width):
    count=len(rows[0])
    # Split very wide tables into groups, repeating the first column for orientation.
    limit=max(2,width//14)
    for start in range(1,count,limit-1):
        cols=[0,*range(start,min(count,start+limit-1))]
        size=max(6,width//len(cols)-3)
        for n,row in enumerate(rows):
            parts=[textwrap.wrap(plain(row[i]),size) or [''] for i in cols]
            for j in range(max(map(len,parts))):
                line=' │ '.join((v[j] if j<len(v) else '').ljust(size) for v in parts)
                box.insert('end',line+'\n','thead' if not n else 'row')
        box.insert('end','\n')

def render(box,body):
    import tkinter.font as fonts
    mono=font(13,family='Consolas')
    unit=fonts.Font(root=box,font=mono).measure('M')
    width=max(28,(box.winfo_width()-px(36))//max(1,unit)) if box.winfo_width()>1 else 76
    box.configure(font=font(15),spacing1=px(2),spacing3=px(3))
    for name,size in [('title',21),('sub',17),('bold',15)]:
        box.tag_configure(name,font=font(size,True),foreground=TEXT if name=='bold' else EMPHASIS)
    box.tag_configure('title',spacing1=px(12))
    box.tag_configure('code',font=mono,background=BG)
    box.tag_configure('thead',font=font(13,True,'Consolas'),background=EMPHASIS,foreground=BG)
    box.tag_configure('row',font=mono,background=BG)
    lines=body.splitlines()
    i=0
    code=False
    while i<len(lines):
        line=lines[i]
        i+=1
        if line.lstrip().startswith(('\x60'*3,'~~~')):
            code=not code
            continue
        # Indented blocks are code or drawings, such as a level map, and must stay aligned.
        drawn=line.startswith(('    ','\t')) and not re.match(r'\s*([-*+]|\d+\.)\s',line)
        if code or drawn:
            box.insert('end',line+'\n','code')
            continue
        if '|' in line and i<len(lines) and '|' in lines[i]:
            head=cells(line)
            sep=cells(lines[i])
            if len(head)==len(sep)>1 and all(re.fullmatch(':?-+:?',v) for v in sep):
                rows=[head]
                i+=1
                while i<len(lines) and '|' in lines[i] and len(row:=cells(lines[i]))==len(head):
                    rows.append(row)
                    i+=1
                table(box,rows,width)
                continue
        title=re.match(r'^(===|#{1,6})\s+(.+)',line)
        if title:
            box.insert('end',plain(title[2])+'\n','sub' if title[1].startswith('##') else 'title')
            continue
        line=re.sub(r'^(\s*)[-*+]\s+',r'\1•  ',line)
        for part in re.split(r'(\*\*.+?\*\*|\x60[^\x60]+\x60)',line):
            tag='bold' if part.startswith('**') else 'code' if part.startswith('\x60') else 'body'
            box.insert('end',plain(part),tag)
        box.insert('end','\n')
