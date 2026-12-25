"""Smooth picture scaling with the scaler built into Windows (GDI+). Tk alone only scales in whole steps.

Bitmap(data).cut(box, size) gives any part of a picture at any size as bytes Tk can show. On other systems, or for a
file GDI+ cannot read, Bitmap raises ValueError and the caller falls back to Tk."""
import ctypes
import sys
import weakref

_gdi = None
MOST = 40_000_000           # pixels; a larger picture is refused instead of filling the memory


def _library():
    global _gdi
    if _gdi is None:
        if sys.platform != 'win32':
            raise ValueError('Windows only')
        class Start(ctypes.Structure):
            _fields_ = [('version', ctypes.c_uint32), ('callback', ctypes.c_void_p), ('thread', ctypes.c_int), ('codecs', ctypes.c_int)]
        try:
            gdi, shell = ctypes.WinDLL('gdiplus'), ctypes.WinDLL('shlwapi')
            shell.SHCreateMemStream.argtypes, shell.SHCreateMemStream.restype = [ctypes.c_char_p, ctypes.c_uint], ctypes.c_void_p
        except (OSError, AttributeError) as exc:
            raise ValueError('No picture scaler') from exc
        token = ctypes.c_size_t()
        if gdi.GdiplusStartup(ctypes.byref(token), ctypes.byref(Start(1, None, 0, 0)), None):
            raise ValueError('No picture scaler')
        gdi.stream = shell.SHCreateMemStream
        _gdi = gdi
    return _gdi


class _Data(ctypes.Structure):
    _fields_ = [('width', ctypes.c_uint), ('height', ctypes.c_uint), ('stride', ctypes.c_int), ('format', ctypes.c_int),
                ('scan', ctypes.c_void_p), ('reserved', ctypes.c_size_t)]


def _need(status):
    if status:
        raise ValueError(f'The picture cannot be read ({status})')


def _release(stream):
    """IUnknown::Release, the third entry of every COM object."""
    table = ctypes.cast(ctypes.cast(stream, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(stream)


class Bitmap:
    def __init__(self, data):
        g = self.g = _library()
        stream, raw, w, h = g.stream(data, len(data)), ctypes.c_void_p(), ctypes.c_uint(), ctypes.c_uint()
        if not stream:
            raise ValueError('The picture cannot be read')
        try:
            _need(g.GdipCreateBitmapFromStream(ctypes.c_void_p(stream), ctypes.byref(raw)))
            try:
                g.GdipGetImageWidth(raw, ctypes.byref(w))
                g.GdipGetImageHeight(raw, ctypes.byref(h))
                self.width, self.height = w.value, h.value
                if not 0 < self.width*self.height <= MOST:
                    raise ValueError('The picture is too large to show here')
                # An own decoded copy, so zooming does not unpack the file each time.
                self.image = self._draw(raw, (0, 0, self.width, self.height), (self.width, self.height), 0xE200B, None, 5)
            finally:
                g.GdipDisposeImage(raw)
        finally:
            _release(stream)
        weakref.finalize(self, g.GdipDisposeImage, self.image)

    def _draw(self, image, box, size, kind, background, quality):
        g, made, pen, edge = self.g, ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        _need(g.GdipCreateBitmapFromScan0(size[0], size[1], 0, kind, None, ctypes.byref(made)))
        try:
            _need(g.GdipGetImageGraphicsContext(made, ctypes.byref(pen)))
            try:
                if background is not None:
                    g.GdipGraphicsClear(pen, ctypes.c_uint32(0xFF000000 | background))
                g.GdipSetInterpolationMode(pen, quality)
                g.GdipSetPixelOffsetMode(pen, 4)                          # half: pixels keep their true place
                g.GdipCreateImageAttributes(ctypes.byref(edge))
                g.GdipSetImageAttributesWrapMode(edge, 3, 0, 0)           # mirror at the border, else it gets a dark rim
                f = ctypes.c_float
                _need(g.GdipDrawImageRectRect(pen, image, f(0), f(0), f(size[0]), f(size[1]), *map(f, box), 2, edge, None, None))
            finally:
                if edge:
                    g.GdipDisposeImageAttributes(edge)
                g.GdipDeleteGraphics(pen)
        except ValueError:
            g.GdipDisposeImage(made)
            raise
        return made

    def cut(self, box, size, background=0x151515):
        """The part box=(x, y, width, height) of the picture, drawn at size=(width, height), as PPM bytes for Tk."""
        w, h = max(1, int(size[0])), max(1, int(size[1]))
        # Tiny art and strong enlargements keep their hard pixels. The rest is smoothed.
        hard = w >= box[2] and (max(self.width, self.height) <= 64 or w/box[2] >= 6)
        raw = self._bytes(self._draw(self.image, box, (w, h), 0x21808, background, 5 if hard else 7), w, h)
        return b'P6 %d %d 255\n' % (w, h)+raw

    def raw(self):
        """Every pixel exactly as stored: red, green, blue, row by row."""
        size = (self.width, self.height)
        return self._bytes(self._draw(self.image, (0, 0, *size), size, 0x21808, 0, 5), *size)

    def _bytes(self, made, w, h):
        got = _Data()
        try:
            _need(self.g.GdipBitmapLockBits(made, None, 1, 0x21808, ctypes.byref(got)))
            raw = ctypes.string_at(got.scan, got.stride*h)
            self.g.GdipBitmapUnlockBits(made, ctypes.byref(got))
        finally:
            self.g.GdipDisposeImage(made)
        if got.stride != w*3:
            raw = b''.join(raw[y*got.stride:y*got.stride+w*3] for y in range(h))
        out = bytearray(raw)
        out[0::3], out[2::3] = raw[2::3], raw[0::3]                       # Windows stores blue first
        return bytes(out)
