"""Script coverage and preview support for legacy Hebrew keyboard fonts."""

from bisect import bisect_left
from statistics import median
from string import ascii_lowercase, ascii_uppercase
from struct import unpack_from

# Hebrew letters in Unicode order (including the five final forms).
HEBREW_KEYS = dict(zip(range(0x05D0, 0x05EB), map(ord, "tcdsvuzjyhlfkonibxg;p.mera,"), strict=True))
KEYBOARD_TAG = "he-x-keyboard"
LANGUAGE_REVISION = 1

SCRIPT_RANGES = {
    "ar": [(0x0600, 0x06FF), (0x0750, 0x077F), (0xFB50, 0xFDFF), (0xFE70, 0xFEFF)],
    "ru": [(0x0400, 0x052F)],
    "el": [(0x0370, 0x03FF), (0x1F00, 0x1FFF)],
    "zh": [(0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF)],
    "ja": [(0x3040, 0x30FF), (0x31F0, 0x31FF)],
    "ko": [(0xAC00, 0xD7AF), (0x1100, 0x11FF)],
}


def letter_shapes(font, cmap):
    """Return outline fingerprints and vertical bounds just for the letters of interest."""
    keys = set(HEBREW_KEYS) | set(map(ord, ascii_uppercase + ascii_lowercase + ";,."))
    names = {cmap[key] for key in keys if key in cmap}
    shapes = {}
    if "glyf" in font:
        # Avoid expanding all the contours, especially for large multilingual fonts.
        offsets = font["loca"]
        data = font.getTableData("glyf")
        for name in names | {".notdef"}:
            index = font.getGlyphID(name)
            raw = data[offsets[index] : offsets[index + 1]]
            if len(raw) >= 10:
                count, left, bottom, right, top = unpack_from(">5h", raw)
                if count and right > left and top > bottom:
                    shapes[name] = (raw, bottom, top)
    elif "CFF " in font or "CFF2" in font:
        from fontTools.pens.boundsPen import ControlBoundsPen
        from fontTools.pens.recordingPen import RecordingPen

        glyphs = font.getGlyphSet()
        for name in names | {".notdef"}:
            if name not in glyphs:
                continue
            outline = RecordingPen()
            glyphs[name].draw(outline)
            pen = ControlBoundsPen(glyphs)
            outline.replay(pen)
            if pen.bounds:
                left, bottom, right, top = pen.bounds
                if right > left and top > bottom:
                    shapes[name] = (repr(outline.value), bottom, top)
    return {
        key: shapes[cmap[key]]
        for key in keys
        if cmap.get(key) in shapes and shapes[cmap[key]] != shapes.get(".notdef")
    }


def keyboard_hebrew(cmap, shapes):
    """Some pre-Unicode fonts put א under t, ב under c, etc. Never infer this from a family name."""
    if len({shapes[key] for key in HEBREW_KEYS.values() if key in shapes}) < 20:
        return False
    from fontTools.agl import toUnicode

    # Both shared glyphs and independent copies of the same outlines occur.
    matches = sum(
        key in shapes and (shapes.get(letter) == shapes[key] or toUnicode(cmap[key]) == chr(letter))
        for letter, key in HEBREW_KEYS.items()
    )
    if matches >= 12:
        return True

    # With generic names and only ASCII slots, use the characteristic baseline
    # of final nun/kaf and qof, high yod and tall lamed, relative to body letters.
    if not all(ord(k) in shapes for k in "tcdvbnihlek"):
        return False
    bottom = median(shapes[ord(k)][1] for k in "tcdvbn")
    top = median(shapes[ord(k)][2] for k in "tcdvbn")
    height = top - bottom
    if height <= 0:
        return False
    descenders = sum(shapes[ord(k)][1] < bottom - 0.12 * height for k in "ile")
    finals = all(ord(k) in shapes and shapes[ord(k)][1] < bottom - 0.12 * height for k in ";.")
    yod = shapes[ord("h")][1] > bottom + 0.22 * height
    lamed = shapes[ord("k")][2] > top + 0.1 * height
    return descenders >= 2 and descenders + yod + lamed + finals >= 4


def font_languages(font):
    """Keep script tags for filtering and optional private subtags for automatic samples."""
    cmap = font.getBestCmap() or {}
    points = sorted(cmap)

    def covers(start, end):
        index = bisect_left(points, start)
        return index < len(points) and points[index] <= end

    tags = []
    if covers(65, 90) or covers(97, 122) or covers(0x05D0, 0x05EA):
        try:
            shapes = letter_shapes(font, cmap)
            native = {shapes[k] for k in HEBREW_KEYS if k in shapes}
            keyboard = keyboard_hebrew(cmap, shapes)
            if native or keyboard:
                tags.append("he")
            if keyboard and len(native) < 20:
                tags.append(KEYBOARD_TAG)

            def alphabet(letters):
                # A single A, a box repeated under 26 names, or Hebrew aliases
                # cannot be used to display an English pangram.
                distinct = {shapes[ord(c)] for c in letters if ord(c) in shapes} - native
                return len(distinct) == len(letters)

            os2 = font.get("OS/2")
            symbols = getattr(getattr(os2, "panose", None), "bFamilyType", 0) == 5
            if not keyboard and not symbols:
                lower, upper = alphabet(ascii_lowercase), alphabet(ascii_uppercase)
                if lower or upper:
                    tags.append("en")
                    if not (lower and upper):
                        tags.append("en-x-lower" if lower else "en-x-upper")
        except Exception:
            # Bad outlines must not prevent cataloguing an otherwise readable file.
            if covers(0x05D0, 0x05EA):
                tags.append("he")
    tags.extend(lang for lang, ranges in SCRIPT_RANGES.items() if any(covers(a, b) for a, b in ranges))
    return tags


def map_preview_hebrew(font):
    """Patch only the temporary Qt copy, leaving the installed and portable files byte-identical."""
    cmap = font.getBestCmap()
    mapped = {letter: cmap[key] for letter, key in HEBREW_KEYS.items() if key in cmap}
    tables = font["cmap"].tables
    if not any(table.isUnicode() and table.format in (4, 12) for table in tables):
        from fontTools.ttLib.tables._c_m_a_p import CmapSubtable

        table = CmapSubtable.newSubtable(4)
        table.platformID, table.platEncID, table.language = 3, 1, 0
        table.cmap = dict(cmap)
        tables[:] = [t for t in tables if (t.platformID, t.platEncID) != (3, 1)]
        tables.append(table)
    for table in tables:
        if table.isUnicode() and table.format in (4, 12):
            # Remove the repurposed slots as well. In particular, three
            # periods used for elision would otherwise render as ץץץ.
            for key in HEBREW_KEYS.values():
                table.cmap.pop(key, None)
            table.cmap.update(mapped)
    os2 = font.get("OS/2")
    if os2 is not None:
        os2.ulUnicodeRange1 |= 1 << 11
        if hasattr(os2, "ulCodePageRange1"):
            os2.ulCodePageRange1 |= 1 << 5
