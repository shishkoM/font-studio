"""Regression tests for Hebrew-only fonts with misleading Latin mappings."""

import json
from io import BytesIO
from pathlib import Path
from string import ascii_letters
from unittest.mock import patch

from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, TTFont
from test_studio import LibraryCase, build_font

import font_library as lib
import font_studio as ui
from font_scripts import (
    ANSI_TAG,
    HEBREW_KEYS,
    KEYBOARD_TAG,
    LANGUAGE_REVISION,
    SYMBOL_TAG,
)

HEBREW = "".join(map(chr, range(0x05D0, 0x05EB)))


def keyboard_font(path):
    # No Unicode Hebrew or descriptive glyph names. Include all ASCII letters,
    # so counting codepoints or the number of distinct glyphs alone will fail.
    return build_font(
        path,
        "Keyboard",
        letters=ascii_letters + ",.;",
        vertical={"i": (-210, 650), "l": (-260, 650), "e": (-180, 650), "h": (365, 650), "k": (0, 855)},
    )


def legacy_page(path, offset, *, microsoft_symbol=False):
    def letter(ch):
        return chr(offset + ord(ch) - 0x05D0)

    path = build_font(
        path,
        "Legacy",
        letters="".join(map(letter, HEBREW)) + chr(offset - 0xC0),
        vertical={
            letter(ch): bounds
            for ch, bounds in {
                "ך": (-210, 505),
                "ן": (-205, 511),
                "ק": (-208, 513),
                "ל": (0, 734),
                "י": (211, 508),
            }.items()
        },
    )
    if microsoft_symbol:
        with TTFont(BytesIO(path.read_bytes())) as font:
            table = font["cmap"].getcmap(3, 1)
            table.platEncID = 0
            font["cmap"].tables = [table]
            font["OS/2"].panose.bFamilyType = 5
            font.save(path)
    return path


class ScriptTests(LibraryCase):
    def test_partial_latin_empty_repeated_or_hebrew_glyphs_are_not_english(self):
        partial = build_font(self.root / "partial.ttf", "Partial", letters=HEBREW + "Turoxmsg")
        self.assertEqual(lib.font_metadata(partial)[0][3], ["he"])
        path = build_font(self.root / "latin.ttf", letters=HEBREW + ascii_letters)
        for case in ("blank", "same", "alias"):
            with self.subTest(case=case), TTFont(path) as font:
                cmap = font.getBestCmap()
                for n, char in enumerate(ascii_letters):
                    if case == "alias":
                        cmap[ord(char)] = cmap[ord(HEBREW[n % len(HEBREW)])]
                    else:
                        glyph = TTGlyphPen(None).glyph() if case == "blank" else font["glyf"][cmap[65]]
                        font["glyf"][cmap[ord(char)]] = glyph
                stream = BytesIO()
                font.save(stream)
                stream.seek(0)
                with TTFont(stream) as reread:
                    self.assertEqual(lib.font_languages(reread), ["he"])

    def test_keyboard_preview_covers_every_letter_without_changing_disk(self):
        path = keyboard_font(self.root / "keys.ttf")
        original = path.read_bytes()
        self.scan(path)
        self.assertFalse(self.filtered(language="en"))
        row = self.filtered(language="he")[0]
        self.assertIn(KEYBOARD_TAG, json.loads(row["languages"]))
        converted = ui.preview_bytes(original, row["digest"], encoding=KEYBOARD_TAG)
        with TTFont(BytesIO(converted)) as preview, TTFont(path) as source:
            cmap = preview.getBestCmap()
            self.assertNotIn(ord("."), cmap)
            self.assertEqual(cmap[ord("א")], source.getBestCmap()[ord("t")])
            self.assertEqual(cmap[ord("ת")], source.getBestCmap()[ord(",")])
            self.assertEqual(cmap[ord("ץ")], source.getBestCmap()[ord(".")])
            for letter, key in HEBREW_KEYS.items():
                self.assertEqual(cmap[letter], source.getBestCmap()[key])
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(Path(row["path"]).read_bytes(), original)

    def test_old_windows_symbol_and_hebrew_byte_pages_require_letter_evidence(self):
        for offset, tag in ((0xF0E0, SYMBOL_TAG), (0xE0, ANSI_TAG)):
            for symbol in (True, False):
                with self.subTest(offset=offset, symbol=symbol):
                    path = legacy_page(self.root / "legacy.ttf", offset, microsoft_symbol=symbol)
                    self.assertEqual(lib.font_metadata(path)[0][3], ["he", tag])
                    data = ui.preview_bytes(path.read_bytes(), lib.file_hash(path), encoding=tag)
                    with TTFont(BytesIO(data)) as preview:
                        cmap = preview.getBestCmap()
                        self.assertIsNone(preview["cmap"].getcmap(3, 0))
                        self.assertIsNotNone(preview["cmap"].getcmap(3, 1))
                        self.assertIn(32, cmap)
                        self.assertEqual(
                            [cmap[ord(ch)] for ch in HEBREW], [f"g{k}" for k in range(offset, offset + 27)]
                        )
            other = build_font(self.root / "icons.ttf", letters="".join(map(chr, range(offset, offset + 27))))
            self.assertNotIn("he", lib.font_metadata(other)[0][3])

    def test_dual_mapping_rejects_keyboard_aliases_even_with_uppercase(self):
        path = build_font(self.root / "alias.ttf", "Aliased", letters=HEBREW + ascii_letters + ",.;")
        with TTFont(path) as font:
            cmap = font.getBestCmap()
            for letter, key in HEBREW_KEYS.items():
                cmap[key] = cmap[letter]
            self.assertEqual(lib.font_languages(font), ["he"])

    def test_all_can_choose_hebrew_version_while_showing_installed_state(self):
        regular = build_font(self.root / "latin.ttf", letters=ascii_letters)
        self.scan(regular, self.regular)
        self.db.mark_installed(lib.file_hash(regular))
        row = self.filtered()[0]
        self.assertEqual(row["digest"], self.filtered(language="he")[0]["digest"])
        self.assertEqual(row["installed"], 1)
        self.assertEqual(row["faces"][0]["active"][0]["sha256"], lib.file_hash(regular))
        self.assertEqual(self.filtered(language="en")[0]["digest"], lib.file_hash(regular))

    def test_existing_collection_reclassified_once_and_favorite_preserved(self):
        path = self.root / "fonts.ttc"
        ttc = TTCollection()
        ttc.fonts = [TTFont(keyboard_font(self.root / "keys.ttf")), TTFont(self.bold)]
        ttc.save(path)
        ttc.close()
        self.scan(path)
        with self.db.conn:
            self.db.conn.execute("UPDATE fonts SET languages=?,favorite=1", (json.dumps(["en"]),))
            self.db.conn.execute("ALTER TABLE fonts DROP COLUMN language_revision")
        self.db.close()
        self.db = lib.Database()
        self.addCleanup(self.db.close)
        self.cancel.set()
        self.db.fill_metadata(self.cancel)
        self.assertEqual(self.db.conn.execute("SELECT sum(language_revision) FROM fonts").fetchone()[0], 0)
        self.cancel.clear()
        he = self.filtered(language="he", favorites=True)
        self.assertEqual([r["family"] for r in he], ["Keyboard"])
        self.assertEqual(self.db.lookup(he[0]["digest"])["language_revision"], LANGUAGE_REVISION)
        with patch.object(lib, "font_metadata", side_effect=AssertionError("must reuse updated cache")):
            self.assertEqual(self.scan(path)["duplicates"], 2)
            self.assertEqual([r["family"] for r in self.filtered(language="en")], ["Studio Test"])

    def test_all_prefers_matching_hebrew_weight_without_hiding_other_styles(self):
        regular = build_font(self.root / "latin.ttf", letters=ascii_letters)
        bold = build_font(self.root / "he.ttf", style="Bold")
        self.scan(regular, bold)
        self.assertEqual(self.filtered()[0]["digest"], self.filtered(language="he")[0]["digest"])
        self.assertEqual(self.filtered()[0]["count"], 2)
        self.assertEqual(self.filtered("regular")[0]["digest"], lib.file_hash(regular))
        self.assertEqual(self.filtered(language="en")[0]["digest"], lib.file_hash(regular))
        self.assertFalse(self.filtered("bold", language="en"))
        with self.db.conn:
            self.db.conn.execute("UPDATE fonts SET missing=1 WHERE subfamily='Bold'")
        self.assertEqual(self.filtered()[0]["digest"], lib.file_hash(regular))
