"""Sharp text on high-DPI displays.

Without DPI awareness Windows renders HADS windows at 96 DPI and stretches the bitmap, which blurs
text on a 4K monitor at 150-200 % scaling, and Aero Snap sizes the window in stretched units.
enable() must run before the first Tk window. scale(root) then gives the factor used to size fonts,
padding and canvas drawings, which HADS lays out in 96-DPI units."""
import ctypes
import os

_enabled=False


def enable():
    global _enabled
    if _enabled or os.name!='nt':
        return
    _enabled=True
    try:
        # Per-monitor v2 (Windows 10 1703+). Falls back to system awareness on older systems.
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (AttributeError,OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError,OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError,OSError):
            pass


def scale(root):
    try:
        return max(1.0,min(4.0,round(root.winfo_fpixels('1i')/96,2)))
    except Exception:
        return 1.0


factor=1.0


def measure(root):
    """Record the factor for this process's Tk windows and return it."""
    global factor
    factor=scale(root)
    return factor


def px(n):
    return int(round(n*factor))


def font(size,bold=False,family='Segoe UI'):
    """Pixel-sized font for a 96-DPI design size, scaled for this display."""
    return (family,-px(size),'bold' if bold else 'normal')
