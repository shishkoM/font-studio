"""Thread-local rasterization for the scrolling list. No global font registration."""

from __future__ import annotations

import os
import re
from io import BytesIO
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QGlyphRun, QImage, QPainter, QRawFont

from font_scripts import map_preview_hebrew


class Sample(NamedTuple):
    path: str
    digest: str
    encoding: str | None
    multi: bool
    text: str
    color: str
    pixels: int
    width: int
    height: int
    scale: float


def preview_bytes(data, digest, *, encoding=None, prefix="FS"):
    """Give parallel versions distinct names when they need global Qt registration."""
    from fontTools.ttLib import TTFont

    alias = prefix + digest[:20]
    with TTFont(BytesIO(data), recalcBBoxes=False, recalcTimestamp=False) as font:
        if encoding:
            map_preview_hebrew(font, encoding)
        names = font["name"]
        for record in names.names:
            if record.nameID in (1, 3, 4, 6, 16, 18, 21, 25):
                record.string = alias.encode(record.getEncoding())
        out = BytesIO()
        font.save(out)
        return out.getvalue()


def canvas(spec):
    image = QImage(
        round(spec.width * spec.scale), round(spec.height * spec.scale), QImage.Format_ARGB32_Premultiplied
    )
    image.fill(Qt.transparent)
    return image


def raster(spec):
    """Return an image or prepared bytes for the full Qt shaping path.

    Never send a QRawFont across threads. Unpointed Hebrew and plain Latin
    can be drawn from the selected file without mutating Qt's font database.
    Mixed scripts, combining marks, complex shaping and missing glyphs still
    use Qt's text layout and fallback fonts.
    """
    try:
        data = Path(spec.path).read_bytes()
        rtl = bool(re.fullmatch(r"[א-ת ]+", spec.text))
        if len(spec.text) <= 256 and (rtl or re.fullmatch(r"[a-zA-Z0-9 ]+", spec.text)):
            try:
                if os.name == "nt":
                    # The Windows QRawFont backend can retain native font data
                    # after a thumbnail has been evicted. Use a scoped collection.
                    from windows_preview import render

                    # Windows can reuse outlines across private collections
                    # with identical family names. Isolate parallel versions
                    # from each other and from the dialog's Qt registrations.
                    source = (
                        preview_bytes(data, spec.digest, encoding=spec.encoding, prefix="FW")
                        if spec.multi or spec.encoding
                        else data
                    )
                    image = render(spec, canvas(spec), source, rtl)
                else:
                    source = (
                        preview_bytes(data, spec.digest, encoding=spec.encoding) if spec.encoding else data
                    )
                    image = draw_line(spec, source, rtl)
            except (AttributeError, ImportError, OSError, RuntimeError, TypeError, ValueError, OverflowError):
                image = None
            if image is not None:
                return image
        if spec.multi or spec.encoding:
            return preview_bytes(data, spec.digest, encoding=spec.encoding)
        return data
    except Exception:
        # A missing file or unreadable font affects just its own preview.
        return None


def draw_line(spec, data, rtl):
    size = spec.pixels * spec.scale
    raw = QRawFont(data, size)
    if not raw.isValid():
        return None
    text = spec.text
    ids = raw.glyphIndexesForString(text)
    if len(ids) != len(text) or any(not gid and ch != " " for ch, gid in zip(text, ids)):
        return None
    steps = raw.advancesForGlyphIndexes(ids, QRawFont.LayoutFlag.KernedAdvances)
    if len(steps) != len(ids):
        return None
    advances = [step.x() if gid else size * 0.27 for step, gid in zip(steps, ids)]
    image = canvas(spec)
    if image.isNull():
        return None
    width = sum(advances)
    end = len(ids)
    elide = width > image.width()
    dots = size if elide else 0
    while end and width + dots > image.width():
        end -= 1
        width -= advances[end]
    x = image.width() if rtl else image.width() - width - dots
    y = (image.height() + raw.ascent() - raw.descent()) * 0.5
    positions = []
    visible = []
    for idx in range(end):
        if rtl:
            x -= advances[idx]
        if ids[idx]:
            positions.append(QPointF(x, y))
            visible.append(ids[idx])
        if not rtl:
            x += advances[idx]
    run = QGlyphRun()
    run.setRawFont(raw)
    run.setGlyphIndexes(visible)
    run.setPositions(positions)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.setPen(QColor(spec.color))
        if size > 64:
            # Qt's offscreen glyph cache can return blank runs above 64 physical pixels.
            painter.setRenderHint(QPainter.Antialiasing)
            paths = {glyph: raw.pathForGlyph(glyph) for glyph in set(visible)}
            for glyph, pos in zip(visible, positions):
                painter.fillPath(paths[glyph].translated(pos), QColor(spec.color))
        else:
            painter.drawGlyphRun(QPointF(0, 0), run)
        if elide:
            font = QFont()
            font.setPixelSize(round(size * 0.8))
            painter.setFont(font)
            painter.drawText(QPointF(x - dots if rtl else x, y), "…")
    finally:
        painter.end()
    image.setDevicePixelRatio(spec.scale)
    return image
