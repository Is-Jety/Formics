"""Open the Monitor where the operator last had it, as long as that screen is still connected."""
import ctypes
import json
import os
import re

FILE = '_window.json'
SHAPE = re.compile(r'(\d{2,5})x(\d{2,5})\+(-?\d{1,6})\+(-?\d{1,6})')


def visible(x, y, w, h):
    """True when a strip of the title bar would be on a connected screen."""
    if os.name != 'nt':
        return x >= 0 and y >= 0
    rect = (ctypes.c_long*4)(x+w//4, y, x+w*3//4, y+30)
    find = ctypes.windll.user32.MonitorFromRect
    find.restype = ctypes.c_void_p
    return bool(find(ctypes.byref(rect), 0))


def load(home):
    """(geometry, maximised) to use, or None."""
    try:
        data = json.loads((home/FILE).read_text(encoding='utf8'))
        found = SHAPE.fullmatch(data['geometry'])
        w, h, x, y = map(int, found.groups())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return (data['geometry'], bool(data.get('maximised'))) if visible(x, y, w, h) else None


def save(home, root):
    """Best effort: a window position is never worth an error on closing."""
    try:
        maximised = root.state() == 'zoomed'
        if root.state() not in ('normal', 'zoomed'):
            return
        if SHAPE.fullmatch(root.geometry()):
            (home/FILE).write_text(json.dumps(dict(geometry=root.geometry(), maximised=maximised)), encoding='utf8')
    except (OSError, ValueError):
        pass
