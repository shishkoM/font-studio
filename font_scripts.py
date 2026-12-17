"""Script coverage and preview support for legacy Hebrew keyboard fonts."""

from bisect import bisect_left
from statistics import median
from string import ascii_lowercase, ascii_uppercase
from struct import error as StructError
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


LETTER_KEYS = set(HEBREW_KEYS) | set(map(ord, ascii_uppercase + ascii_lowercase + ";,."))
for layout in LEGACY_LAYOUTS.values():
    LETTER_KEYS.update(layout.values())

CMAP_ORDER = ((3, 10), (0, 6), (0, 4), (3, 1), (0, 3), (0, 2), (0, 1), (0, 0), (3, 0))


def scan_map(font, keys=LETTER_KEYS):
    """Read just the letters and script-range witnesses used by the scanner.

    Resolving the full Unicode cmap via glyph names can make fontTools build
    thousands of names and a reverse map, even for fonts with no post names.
    Keep the regular decoder for CFF, unusual formats and edited fonts.
    """
    if "glyf" not in font or font.isLoaded("cmap"):
        return None
    data = font.getTableData("cmap")
    n = unpack_from(">H", data, 2)[0]
    tables = {}
    for i in range(n):
        platform, encoding, offset = unpack_from(">HHI", data, 4 + 8 * i)
        tables.setdefault((platform, encoding), offset)
    selected = next((key for key in CMAP_ORDER if key in tables), None)
    if not selected:
        return None
    start = tables[selected]
    fmt = unpack_from(">H", data, start)[0]
    if fmt == 4:
        length, _, twice = unpack_from(">HHH", data, start + 2)
        if twice < 2 or twice % 2 or length < 16 + 4 * twice or start + length > len(data):
            return None
        count = twice // 2
        ends = unpack_from(f">{count}H", data, start + 14)
        begins = unpack_from(f">{count}H", data, start + 16 + twice)

        def lookup(point, segment):
            delta = unpack_from(">H", data, start + 16 + 2 * twice + 2 * segment)[0]
            word = start + 16 + 3 * twice + 2 * segment
            offset = unpack_from(">H", data, word)[0]
            if not offset:
                return (point + delta) & 65535
            pos = word + offset + 2 * (point - begins[segment])
            if pos + 2 > start + length:
                raise ValueError("invalid cmap offset")
            gid = unpack_from(">H", data, pos)[0]
            return (gid + delta) & 65535 if gid else 0
    elif fmt == 12:
        count = unpack_from(">I", data, start + 12)[0]
        if not count or count > 65536 or start + 16 + 12 * count > len(data):
            return None
        begins, ends, ids = zip(*(unpack_from(">III", data, start + 16 + 12 * i) for i in range(count)))

        def lookup(point, segment):
            return ids[segment] + point - begins[segment]
    else:
        return None
    result = {}
    for point in keys:
        i = bisect_left(ends, point)
        if i < count and begins[i] <= point and (gid := lookup(point, i)):
            result[point] = gid
    for ranges in SCRIPT_RANGES.values():
        for lo, hi in ranges:
            # Skip gaps, keeping only one actual mapped code point per script.
            i = bisect_left(ends, lo)
            while i < count and begins[i] <= hi:
                for point in range(max(begins[i], lo), min(ends[i], hi) + 1):
                    if gid := lookup(point, i):
                        result[point] = gid
                        break
                else:
                    i += 1
                    continue
                break
            else:
                continue
            break
    return (result, selected != (3, 0)) if result else None


def letter_shapes(font, cmap, numeric=False):
    """Return outline fingerprints and vertical bounds just for the letters of interest."""
    keys = LETTER_KEYS
    missing = 0 if numeric else ".notdef"
    names = {cmap[key] for key in keys if key in cmap}
    shapes = {}
    if "glyf" in font:
        # Avoid expanding all the contours, especially for large multilingual fonts.
        if numeric:
            # Reading the raw location table avoids loading all glyph
            # offsets and the full head/maxp tables just to sample a few.
            long_format = unpack_from(">h", font.getTableData("head"), 50)[0]
            locations = font.getTableData("loca")
        else:
            offsets = font["loca"]
        data = font.getTableData("glyf")
        for name in names | {missing}:
            index = name if numeric else font.getGlyphID(name)
            if numeric:
                if long_format:
                    start, end = unpack_from(">II", locations, 4 * index)
                else:
                    start, end = unpack_from(">HH", locations, 2 * index)
                    start *= 2
                    end *= 2
                raw = data[start:end]
            else:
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
        if cmap.get(key) in shapes and shapes[cmap[key]] != shapes.get(missing)
    }


def looks_hebrew(layout, cmap, shapes, glyph_name):
    """Verify an encoding by the letters themselves, independently of the font name."""
    if len({shapes[key] for key in layout.values() if key in shapes}) < 20:
        return False

    def named(letter, key):
        name = glyph_name(cmap[key])
        if not name:
            return False
        from fontTools.agl import toUnicode

        return toUnicode(name) == chr(letter)

    # Both shared glyphs and independent copies of the same outlines occur.
    matches = sum(
        key in shapes and (shapes.get(letter) == shapes[key] or named(letter, key))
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
    try:
        compact = scan_map(font)
    except (IndexError, ValueError, StructError):
        compact = None
    if compact:
        cmap, unicode_map = compact
    else:
        cmap = source_map(font)
        unicode_map = bool(font.getBestCmap())
    points = sorted(cmap)
    post = None

    def glyph_name(gid):
        nonlocal post
        if not compact:
            return gid
        # No standard Macintosh name represents a Hebrew letter. Most
        # fonts use these indices for Latin or omit names completely.
        if post is None:
            post = font.getTableData("post") if "post" in font else b""
        if len(post) < 34 or unpack_from(">I", post)[0] != 0x20000:
            return ""
        if 34 + 2 * gid + 2 <= len(post) and unpack_from(">H", post, 34 + 2 * gid)[0] < 258:
            return ""
        return font.getGlyphName(gid)

    def covers(start, end):
        index = bisect_left(points, start)
        return index < len(points) and points[index] <= end

    tags = []
    if any(covers(a, b) for a, b in ((65, 90), (97, 122), (0xE0, 0xFA), (0x05D0, 0x05EA), (0xF0E0, 0xF0FA))):
        try:
            shapes = letter_shapes(font, cmap, bool(compact))
            native = {shapes[k] for k in HEBREW_KEYS if k in shapes}
            legacy = next(
                (
                    tag
                    for tag, layout in LEGACY_LAYOUTS.items()
                    if looks_hebrew(layout, cmap, shapes, glyph_name)
                ),
                None,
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
            if legacy != KEYBOARD_TAG and not symbols and unicode_map:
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
        # The Windows font matcher also considers the script coverage bits.
        # Do not advertise a private-use symbol charset for the remapped copy.
        os2.recalcUnicodeRanges(font)
        os2.ulUnicodeRange1 |= 1 << 11
        if os2.panose.bFamilyType == 5:
            os2.panose.bFamilyType = 0
        if hasattr(os2, "ulCodePageRange1"):
            os2.ulCodePageRange1 = (os2.ulCodePageRange1 & ~(1 << 31)) | (1 << 5)
