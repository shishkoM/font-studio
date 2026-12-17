"""Script coverage and preview support for legacy Hebrew keyboard fonts."""

from bisect import bisect_left
from statistics import median
from string import ascii_lowercase, ascii_uppercase
from struct import unpack_from

# Hebrew letters in Unicode order (including the five final forms).
HEBREW_KEYS = dict(zip(range(0x05D0, 0x05EB), map(ord, "tcdsvuzjyhlfkonibxg;p.mera,"), strict=True))
KEYBOARD_TAG = "he-x-keyboard"
SYMBOL_TAG = "he-x-symbol"
ANSI_TAG = "he-x-1255"
# Some Windows symbol fonts shift every byte into the U+F000 private area.
LEGACY_LAYOUTS = {
    KEYBOARD_TAG: HEBREW_KEYS,
    SYMBOL_TAG: {letter: 0xF0E0 + i for i, letter in enumerate(HEBREW_KEYS)},
    ANSI_TAG: {letter: 0xE0 + i for i, letter in enumerate(HEBREW_KEYS)},
}
LANGUAGE_REVISION = 2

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
    for layout in LEGACY_LAYOUTS.values():
        keys.update(layout.values())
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


def looks_hebrew(layout, cmap, shapes):
    """Verify an encoding by the letters themselves, independently of the font name."""
    if len({shapes[key] for key in layout.values() if key in shapes}) < 20:
        return False
    from fontTools.agl import toUnicode

    # Both shared glyphs and independent copies of the same outlines occur.
    matches = sum(
        key in shapes and (shapes.get(letter) == shapes[key] or toUnicode(cmap[key]) == chr(letter))
        for letter, key in layout.items()
    )
    if matches >= 12:
        return True

    # Legacy post tables often give misleading Latin names to Hebrew letters.
    # Check the characteristic final forms, qof, high yod and tall lamed
    # against the median body height. Ordinary accented Latin fails this test.
    bounds = {chr(letter): shapes[key][1:] for letter, key in layout.items() if key in shapes}
    body = "אבגדהנמ"
    if not all(k in bounds for k in body + "ןךקיל"):
        return False
    bottom = median(bounds[k][0] for k in body)
    top = median(bounds[k][1] for k in body)
    height = top - bottom
    if height <= 0:
        return False
    descenders = sum(bounds[k][0] < bottom - 0.12 * height for k in "ןךק")
    finals = all(k in bounds and bounds[k][0] < bottom - 0.12 * height for k in "ףץ")
    yod = bounds["י"][0] > bottom + 0.22 * height
    lamed = bounds["ל"][1] > top + 0.1 * height
    return descenders >= 2 and descenders + yod + lamed + finals >= 4


def preview_encoding(tags):
    return next((key for key in LEGACY_LAYOUTS if key in tags), None)


def source_map(font):
    cmap = font.getBestCmap()
    if cmap:
        return cmap
    # Older files may contain only a Windows Symbol subtable.
    symbol = font["cmap"].getcmap(3, 0)
    return symbol.cmap if symbol else {}


def font_languages(font):
    """Keep script tags for filtering and optional private subtags for automatic samples."""
    cmap = source_map(font)
    points = sorted(cmap)

    def covers(start, end):
        index = bisect_left(points, start)
        return index < len(points) and points[index] <= end

    tags = []
    if any(covers(a, b) for a, b in ((65, 90), (97, 122), (0xE0, 0xFA), (0x05D0, 0x05EA), (0xF0E0, 0xF0FA))):
        try:
            shapes = letter_shapes(font, cmap)
            native = {shapes[k] for k in HEBREW_KEYS if k in shapes}
            legacy = next(
                (tag for tag, layout in LEGACY_LAYOUTS.items() if looks_hebrew(layout, cmap, shapes)), None
            )
            if native or legacy:
                tags.append("he")
            if legacy and len(native) < 20:
                tags.append(legacy)

            def alphabet(letters):
                # A single A, a box repeated under 26 names, or Hebrew aliases
                # cannot be used to display an English pangram.
                distinct = {shapes[ord(c)] for c in letters if ord(c) in shapes} - native
                return len(distinct) == len(letters)

            os2 = font.get("OS/2")
            symbols = getattr(getattr(os2, "panose", None), "bFamilyType", 0) == 5
            if legacy != KEYBOARD_TAG and not symbols and font.getBestCmap():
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


def map_preview_hebrew(font, encoding):
    """Build a Unicode cmap only for the in-memory copy registered with Qt."""
    from fontTools.ttLib.tables._c_m_a_p import CmapSubtable

    source = source_map(font)
    layout = LEGACY_LAYOUTS[encoding]
    if encoding == SYMBOL_TAG:
        # Restore spacing, numbers and punctuation from the same Windows byte page.
        cmap = {
            k - 0xF000: name
            for k, name in source.items()
            if 0xF020 <= k <= 0xF07E and not chr(k - 0xF000).isalpha()
        }
    else:
        cmap = {k: name for k, name in source.items() if k not in layout.values()}
    if encoding in (ANSI_TAG, SYMBOL_TAG):
        offset = 0xF000 if encoding == SYMBOL_TAG else 0
        # Hebrew vowels and punctuation in the Windows Hebrew code page.
        for byte in range(0xC0, 0xD4):
            if byte + offset in source and byte != 0xCA:
                cmap[0x05B0 + byte - 0xC0] = source[byte + offset]
    cmap.update({letter: source[key] for letter, key in layout.items() if key in source})
    if 32 not in cmap and "space" in font.getGlyphOrder():
        cmap[32] = "space"
    # Windows may prefer a Microsoft symbol subtable over a Unicode table.
    # Give both DirectWrite and Qt an unambiguous Unicode mapping.
    tables = []
    for platform, enc in ((0, 3), (3, 1)):
        table = CmapSubtable.newSubtable(4)
        table.platformID, table.platEncID, table.language = platform, enc, 0
        table.cmap = {k: v for k, v in cmap.items() if k < 0xFFFF}
        tables.append(table)
    if any(k > 0xFFFF for k in cmap):
        table = CmapSubtable.newSubtable(12)
        table.platformID, table.platEncID, table.language = 3, 10, 0
        table.cmap = cmap
        tables.append(table)
    font["cmap"].tables = tables
    os2 = font.get("OS/2")
    if os2 is not None:
        os2.ulUnicodeRange1 |= 1 << 11
        if os2.panose.bFamilyType == 5:
            os2.panose.bFamilyType = 0
        if hasattr(os2, "ulCodePageRange1"):
            os2.ulCodePageRange1 = (os2.ulCodePageRange1 & ~(1 << 31)) | (1 << 5)
