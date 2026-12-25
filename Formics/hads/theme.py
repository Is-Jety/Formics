"""One neutral dark palette for every Formics window (close to Claude Code and Codex): dark and light grays,
white text and a single warm accent reserved for things that need attention. Windows title bars follow
the dark theme instead of showing a white frame."""
import re
import sys
import tkinter as tk

BG = '#1f1f1f'          # window background
PANEL = '#2a2a2a'       # cards, inputs, text areas
PANEL_ALT = '#242424'   # alternate table rows
HEADER = '#303030'      # table headers
LINE = '#3a3a3a'        # borders, dividers
TEXT = WHITE = '#ececec'
SUBTLE = '#cfcfcf'      # secondary text in tables and code
GREY = '#9a9a9a'        # captions and hints
EMPHASIS = '#ffffff'    # titles and primary buttons (was the green highlight)
ACCENT = '#d97757'      # attention: warnings, problems, waiting on the operator
RED = '#e5534b'         # errors and removed text
MUTED_A, MUTED_B = '#bdbdbd', '#8f8f8f'   # former blue and lilac series
FILL = '#333333'        # chart fill


def dark_title(window):
    """Ask Windows 10/11 for a dark title bar and border. Silently does nothing elsewhere."""
    if sys.platform != 'win32':
        return
    try:
        import ctypes
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) or window.winfo_id()
        on = ctypes.c_int(1)
        for attribute in (20, 19):   # DWMWA_USE_IMMERSIVE_DARK_MODE (Windows 11 / older Windows 10 builds)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(on), ctypes.sizeof(on)) == 0:
                break
    except Exception:
        pass


def calm_resize(window):
    """Stop Windows from repainting every control at each step of a drag.

    Tk registers its window classes with "redraw everything when the size changes". Each control is a window of
    its own, so a full page took 120-160 ms per step. Tk already redraws a control whose size changed, so the flags
    are not needed. They belong to the class: once per process is enough, and other programs are not affected."""
    if sys.platform != 'win32':
        return
    try:
        import ctypes
        from ctypes import wintypes as w
        user, number = ctypes.WinDLL('user32'), ctypes.c_ssize_t
        user.GetParent.argtypes, user.GetParent.restype = [w.HWND], w.HWND
        user.GetClassLongPtrW.argtypes, user.GetClassLongPtrW.restype = [w.HWND, ctypes.c_int], number
        user.SetClassLongPtrW.argtypes, user.SetClassLongPtrW.restype = [w.HWND, ctypes.c_int, number], number
        window.update_idletasks()
        inner = window.winfo_id()
        for hwnd in (user.GetParent(inner), inner):           # the frame Windows draws, and the class of every control
            style = user.GetClassLongPtrW(hwnd, -26) if hwnd else 0            # GCL_STYLE
            if style & 3:                                                      # CS_VREDRAW | CS_HREDRAW
                user.SetClassLongPtrW(hwnd, -26, style & ~3)
    except Exception:
        pass


def steady(widget, act, pause=110):
    """A <Configure> handler that runs act() at once for a single size change, and during a drag only when it pauses."""
    import time
    seen = dict(job=None, at=0.0, size=None)
    def run():
        seen['job'] = None
        if widget.winfo_exists():
            act()
    def changed(event):
        if seen['size'] == (event.width, event.height):
            return
        seen['size'] = (event.width, event.height)
        now, before = time.monotonic(), seen['at']
        seen['at'] = now
        if seen['job']:
            widget.after_cancel(seen['job'])
            seen['job'] = None
        if now-before > .35:
            act()
        else:
            seen['job'] = widget.after(pause, run)
    def gone(event):
        if event.widget is widget and seen['job']:
            widget.after_cancel(seen['job'])
            seen['job'] = None
    widget.bind('<Destroy>', gone, add='+')
    return changed


def work_area(window):
    """(left, top, right, bottom) of the usable part of the monitor this window is on, or None."""
    if sys.platform != 'win32':
        return None
    try:
        import ctypes
        from ctypes import wintypes as w
        class Info(ctypes.Structure):
            _fields_ = [('size', w.DWORD), ('monitor', w.RECT), ('work', w.RECT), ('flags', w.DWORD)]
        user = ctypes.WinDLL('user32')
        user.MonitorFromWindow.argtypes, user.MonitorFromWindow.restype = [w.HWND, w.DWORD], w.HMONITOR
        user.GetMonitorInfoW.argtypes = [w.HMONITOR, ctypes.c_void_p]
        info = Info(size=ctypes.sizeof(Info))
        if user.GetMonitorInfoW(user.MonitorFromWindow(window.winfo_id(), 2), ctypes.byref(info)):
            return info.work.left, info.work.top, info.work.right, info.work.bottom
    except Exception:
        pass
    return None


def beside(width, height, owner, area=None):
    """Centre width x height on the owner (x, y, w, h) and keep it inside area. Returns (w, h, x, y)."""
    x, y, w, h = owner
    if area:
        left, top, right, bottom = area
        width, height = min(width, right-left-16), min(height, bottom-top-48)   # room for the title bar
    x, y = x+(w-width)//2, y+(h-height)//2
    if area:
        x, y = max(left+8, min(x, right-width-8)), max(top+8, min(y, bottom-height-40))
    return width, height, x, y


class Window(tk.Toplevel):
    """A Formics view. Inside the Monitor it fills the page area with a Back button and
    the operator can move it to its own window. dialog=True keeps a real window for confirmations.

    A real window opens over the one it came from, on the same monitor: without a position Windows
    chooses one, often on another monitor. An owner that is hidden (the startup picker, tests)
    leaves the placement to Windows."""
    _app = None              # the Monitor, while this view is inside its page area

    def __init__(self, master=None, dialog=False, **kw):
        super().__init__(master, **kw)
        self._owner = self.master.winfo_toplevel()
        self._title, self._size, self._close = '', None, None
        self._app = None if dialog else getattr(self._owner, 'formics_app', None)
        if self._app:
            self.tk.call('wm', 'forget', self._w)
            inside = self._app.c if self.master is self._owner else self.master
            self.tk.call('place', self._w, '-in', inside, '-relwidth', 1, '-relheight', 1)
            self.tkraise()
            self._app.opened(self)
        elif self._owner.winfo_viewable():
            super().geometry(f'+{self._owner.winfo_rootx()+48}+{self._owner.winfo_rooty()+48}')
        self.bind('<MouseWheel>', wheel)

    def pop_out(self):
        """Move this view from the page area to its own window."""
        if not self._app:
            return
        app, self._app = self._app, None
        app.closed(self)
        self.tk.call('place', 'forget', self._w)
        self.tk.call('wm', 'manage', self._w)
        super().title(self._title)
        if self._close:
            super().protocol('WM_DELETE_WINDOW', self._close)
        self.geometry(self._size or '900x650')
        self.tkraise()

    def leave(self):
        """What the Back button and the window's own close button do."""
        (self._close or self.destroy)()

    def destroy(self):
        app, self._app = self._app, None
        if app:
            app.closed(self)
        super().destroy()

    def title(self, string=None):
        if not self._app:
            return super().title(string)
        if string is not None:
            self._title = string
            self._app.draw_nav()
        return self._title

    def protocol(self, name=None, func=None):
        if self._app and name == 'WM_DELETE_WINDOW':
            self._close = func
            return ''
        return super().protocol(name, func)

    def minsize(self, width=None, height=None):
        return None if self._app else super().minsize(width, height)

    def withdraw(self):
        return None if self._app else super().withdraw()

    def deiconify(self):
        return None if self._app else super().deiconify()

    def transient(self, master=None):
        return None if self._app else super().transient(master and master.winfo_toplevel())

    def geometry(self, newGeometry=None):
        if self._app:
            self._size = newGeometry or self._size
            return self._size
        size = re.fullmatch(r'(\d+)x(\d+)', newGeometry or '')
        if size and self._owner.winfo_exists() and self._owner.winfo_viewable():
            o = self._owner
            w, h, x, y = beside(int(size[1]), int(size[2]),
                                (o.winfo_rootx(), o.winfo_rooty(), o.winfo_width(), o.winfo_height()), work_area(o))
            newGeometry = f'{w}x{h}+{x}+{y}'      # "+-1900" is a valid position on a monitor to the left
        return super().geometry(newGeometry)


def scroll_page(canvas):
    """Make the wheel scroll this canvas from anywhere over it, including over its controls."""
    def move(delta):
        region = canvas.bbox('all')
        height = region[3]-region[1] if region else 0
        if height > canvas.winfo_height():
            from .dpi import px
            canvas.yview_moveto(max(0, canvas.canvasy(0)-delta/120*px(96))/height)
            canvas.update_idletasks()             # paint the moved controls now, not after the next notch
    canvas.scroll_page = move


def wheel(event):
    """Window-level wheel handler: scroll the nearest scroll_page canvas under the pointer."""
    w = event.widget
    if isinstance(w, (tk.Text, tk.Listbox)) and w.yview() != (0.0, 1.0):
        return                                    # it scrolls its own content
    while isinstance(w, tk.Misc):
        if hasattr(w, 'scroll_page'):
            w.scroll_page(event.delta)
            return
        w = w.master


def install(root):
    """Dark title bars for this root and every later Toplevel, and dark ttk widgets."""
    done = set()
    def mapped(event):
        w = event.widget
        if w.winfo_toplevel() is w and str(w) not in done:
            done.add(str(w))
            dark_title(w)
    root.bind_class('Toplevel', '<Map>', mapped, add='+')
    root.bind('<Map>', mapped, add='+')
    dark_title(root)
    calm_resize(root)
    try:
        from tkinter import ttk
        style = ttk.Style(root)
        style.theme_use('clam')
        # Scrolling a page must not change a closed drop-down that passes under the pointer.
        root.unbind_class('TCombobox', '<MouseWheel>')
        for name in ('TCombobox', 'TEntry', 'TSpinbox'):
            style.configure(name, fieldbackground=PANEL, background=LINE, foreground=TEXT, arrowcolor=TEXT,
                            bordercolor=LINE, lightcolor=PANEL, darkcolor=PANEL, insertcolor=TEXT)
        style.map('TCombobox', fieldbackground=[('readonly', PANEL)], selectbackground=[('readonly', PANEL)],
                  selectforeground=[('readonly', TEXT)])
        style.configure('TCheckbutton', background=BG, foreground=TEXT, indicatorbackground=PANEL,
                        indicatorforeground=TEXT, focuscolor=BG)
        style.map('TCheckbutton', background=[('active', BG)], indicatorbackground=[('selected', PANEL), ('active', LINE)])
        for orient in ('Vertical.TScrollbar', 'Horizontal.TScrollbar'):
            style.configure(orient, troughcolor=BG, background=LINE, arrowcolor=GREY, bordercolor=BG,
                            lightcolor=LINE, darkcolor=LINE, gripcount=0)
            style.map(orient, background=[('active', '#4a4a4a')])
        style.configure('TFrame', background=BG)
        from tkinter import font
        line = font.nametofont('TkDefaultFont', root=root).metrics('linespace')
        style.configure('Treeview', background=PANEL, fieldbackground=PANEL, foreground=TEXT,
                        bordercolor=LINE, lightcolor=LINE, darkcolor=LINE, rowheight=round(line*1.65))
        style.map('Treeview', background=[('selected', SUBTLE)], foreground=[('selected', BG)])
        style.configure('Treeview.Heading', background=HEADER, foreground=TEXT, relief='flat',
                        padding=(6, 5), font='TkHeadingFont')
        style.map('Treeview.Heading', background=[('active', LINE)])
        style.configure('TNotebook', background=BG, borderwidth=0)
        style.configure('TNotebook.Tab', background=PANEL_ALT, foreground=SUBTLE, padding=(12, 6),
                        bordercolor=BG, lightcolor=BG, darkcolor=BG)
        style.map('TNotebook.Tab', background=[('selected', LINE), ('active', HEADER)],
                  foreground=[('selected', EMPHASIS)])
        style.configure('TLabel', background=BG, foreground=TEXT)
        style.configure('TRadiobutton', background=BG, foreground=TEXT, indicatorbackground=PANEL)
        style.map('TRadiobutton', background=[('active', BG)], indicatorbackground=[('selected', SUBTLE)])
        style.configure('TButton', background=HEADER, foreground=TEXT, padding=(10, 5), relief='flat')
        style.map('TButton', background=[('pressed', PANEL), ('active', LINE)],
                  foreground=[('disabled', GREY)])
        for option, value in (('Button.background', LINE), ('Button.foreground', TEXT), ('Button.activeBackground', PANEL),
                              ('Button.activeForeground', TEXT), ('Button.disabledForeground', GREY), ('Button.relief', 'flat'),
                              ('Entry.background', PANEL), ('Entry.foreground', TEXT), ('Entry.insertBackground', TEXT),
                              ('Entry.relief', 'flat'), ('Listbox.background', PANEL), ('Listbox.foreground', TEXT)):
            root.option_add('*'+option, value, 'startupFile')    # controls that set no colours of their own
        root.option_add('*TCombobox*Listbox.background', PANEL)
        root.option_add('*TCombobox*Listbox.foreground', TEXT)
        root.option_add('*TCombobox*Listbox.selectBackground', LINE)
    except Exception:
        pass
    root.configure(bg=BG)
