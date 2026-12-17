"""Draw the selected file's outlines without registering fonts in the Windows process."""

from io import BytesIO
from struct import unpack_from

from fontTools.pens.qtPen import QtPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables._g_l_y_f import Glyph
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath

from font_scripts import LEGACY_LAYOUTS, SYMBOL_TAG, scan_map, source_map


def outlines(font, points):
    """Read just the requested TrueType outlines and advances.

    Fall back to fontTools' regular glyph set for components, uncommon cmap
    formats and PostScript curves. Never look up a face by its family name.
    """
    compact = scan_map(font, points)
    result = {}
    if compact:
        cmap, _ = compact
        head = font.getTableData("head")
        long_offsets = unpack_from(">h", head, 50)[0]
        offsets, data = font.getTableData("loca"), font.getTableData("glyf")
        widths = font.getTableData("hmtx")
        count = unpack_from(">H", font.getTableData("hhea"), 34)[0]
        for point, gid in cmap.items():
            if point not in points:
                continue
            if long_offsets:
                start, end = unpack_from(">II", offsets, gid * 4)
            else:
                start, end = (2 * n for n in unpack_from(">HH", offsets, gid * 2))
            if end <= start or end > len(data) or unpack_from(">h", data, start)[0] <= 0:
                continue
            width = unpack_from(">H", widths, min(gid, count - 1) * 4)[0]
            path = QPainterPath()
            glyph = Glyph(data[start:end])
            glyph.expand(None)  # fontTools 4.50 does not expand a raw glyph in draw().
            glyph.draw(QtPen(None, path), None)
            result[point] = (path, width)
    remaining = points - result.keys()
    if remaining:
        names = source_map(font)
        glyphs = font.getGlyphSet()
        for point in remaining:
            if point not in names:
                return None
            glyph = glyphs[names[point]]
            path = QPainterPath()
            glyph.draw(QtPen(glyphs, path))
            result[point] = (path, glyph.width)
    return result


def render(spec, image, data, rtl):
    layout = LEGACY_LAYOUTS.get(spec.encoding, {})
    points = {ch: layout.get(ord(ch), ord(ch)) for ch in spec.text if ch != " "}
    if not points or image.isNull():
        return None
    with TTFont(BytesIO(data), lazy=True) as font:
        em = unpack_from(">H", font.getTableData("head"), 18)[0]
        up, down = unpack_from(">hh", font.getTableData("hhea"), 4)
        paths = outlines(font, set(points.values()))
        if not paths:
            return None
        space = 0xF020 if spec.encoding == SYMBOL_TAG else 32
        compact = scan_map(font, {space})
        advance = em * 0.27
        if compact and (gid := compact[0].get(space)):
            count = unpack_from(">H", font.getTableData("hhea"), 34)[0]
            advance = unpack_from(">H", font.getTableData("hmtx"), min(count - 1, gid) * 4)[0]
    scale = spec.pixels * spec.scale / em
    for path, _ in paths.values():
        path.setFillRule(Qt.WindingFill)
    line = [paths[points[ch]] if ch != " " else (None, advance) for ch in spec.text]
    width = sum(step for _, step in line)
    available = image.width() / scale
    elide = width > available
    if elide:
        while line and width + em > available:
            width -= line.pop()[1]
    x = available if rtl else available - width - (em if elide else 0)
    y = (image.height() + (up + down) * scale) / 2
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.Antialiasing)
        color = QColor(spec.color)
        painter.translate(0, y)
        painter.scale(scale, -scale)
        for path, step in line:
            if rtl:
                x -= step
            if path:
                painter.fillPath(path.translated(x, 0), color)
            if not rtl:
                x += step
        if elide:
            painter.resetTransform()
            dots = QFont()
            dots.setPixelSize(round(spec.pixels * spec.scale * 0.8))
            painter.setFont(dots)
            painter.setPen(color)
            painter.drawText(QPointF((x - em if rtl else x) * scale, y), "…")
    finally:
        painter.end()
    image.setDevicePixelRatio(spec.scale)
    return image
