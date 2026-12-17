"""Render a single Windows preview without retaining a DirectWrite font engine.

GDI+ reads a private collection from memory. All native objects are scoped
to one call, including the bitmap that borrows the output QImage's pixels.
"""

import atexit
import ctypes as c
import threading
from contextlib import ExitStack

from PySide6.QtGui import QColor


class StartupInput(c.Structure):
    _fields_ = [
        ("version", c.c_uint),
        ("callback", c.c_void_p),
        ("no_thread", c.c_int),
        ("no_codecs", c.c_int),
    ]


gdip = c.WinDLL("gdiplus.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
token = c.c_void_p()
lock = threading.Lock()
if gdip.GdiplusStartup(c.byref(token), c.byref(StartupInput(1, None, 0, 1)), None):
    raise OSError("GDI+ startup failed")


@atexit.register
def shutdown():
    # A window may close while its last preview is still being drawn.
    with lock:
        if token:
            gdip.GdiplusShutdown(token)
            token.value = None


def check(status):
    if status:
        raise OSError(f"GDI+ status {status}")


def render(spec, image, data, rtl):
    """Only the image survives this call. An unsupported face uses Qt layout instead."""
    with lock, ExitStack() as resources:
        if not token or image.isNull() or len(data) > 0x7FFFFFFF:
            return None
        collection, family, font = c.c_void_p(), c.c_void_p(), c.c_void_p()
        check(gdip.GdipNewPrivateFontCollection(c.byref(collection)))
        resources.callback(gdip.GdipDeletePrivateFontCollection, c.byref(collection))
        check(gdip.GdipPrivateAddMemoryFont(collection, c.c_char_p(data), len(data)))
        count = c.c_int()
        check(gdip.GdipGetFontCollectionFamilyList(collection, 1, c.byref(family), c.byref(count)))
        if not count.value or not family:
            return None
        # On Windows this is a borrowed pointer into the collection. The
        # collection frees its families after we dispose the dependent font.
        # Only a separately cloned family would need GdipDeleteFontFamily.
        size = c.c_float(spec.pixels * spec.scale)
        # One face per library file. Some families contain only bold or italic.
        available = c.c_int()
        for style in (0, 1, 2, 3):
            check(gdip.GdipIsStyleAvailable(family, style, c.byref(available)))
            if available.value:
                check(gdip.GdipCreateFont(family, size, style, 2, c.byref(font)))  # UnitPixel
                break
        if not font:
            return None
        resources.callback(gdip.GdipDeleteFont, font)

        bitmap, graphics, brush, fmt = (c.c_void_p() for _ in range(4))
        pixels = c.c_ubyte.from_buffer(image.bits())
        check(
            gdip.GdipCreateBitmapFromScan0(
                image.width(),
                image.height(),
                image.bytesPerLine(),
                0xE200B,  # PixelFormat32bppPARGB
                c.byref(pixels),
                c.byref(bitmap),
            )
        )
        resources.callback(gdip.GdipDisposeImage, bitmap)
        check(gdip.GdipGetImageGraphicsContext(bitmap, c.byref(graphics)))
        resources.callback(gdip.GdipDeleteGraphics, graphics)
        check(gdip.GdipSetTextRenderingHint(graphics, 4))  # grayscale antialiasing on transparent pixels
        check(gdip.GdipCreateSolidFill(c.c_uint(QColor(spec.color).rgba()), c.byref(brush)))
        resources.callback(gdip.GdipDeleteBrush, brush)
        check(gdip.GdipCreateStringFormat(0x1000 | int(rtl), 0, c.byref(fmt)))  # no wrap, optional RTL
        resources.callback(gdip.GdipDeleteStringFormat, fmt)
        check(gdip.GdipSetStringFormatAlign(fmt, 0 if rtl else 2))
        check(gdip.GdipSetStringFormatLineAlign(fmt, 1))
        check(gdip.GdipSetStringFormatTrimming(fmt, 3))  # character ellipsis
        bounds = (c.c_float * 4)(0, 0, image.width(), image.height())
        check(gdip.GdipDrawString(graphics, c.c_wchar_p(spec.text), -1, font, bounds, fmt, brush))
    image.setDevicePixelRatio(spec.scale)
    return image
