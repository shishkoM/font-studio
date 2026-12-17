"""Exercise imports, matching, selection and window lifetime without touching a user library."""

import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, TTFont
from PySide6.QtCore import QMargins, QRect, QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import font_library as lib
import font_studio as ui


def build_font(
    path, family="Studio Test", style="Regular", letters="אבגדהוזחטיךכלםמןנסעףפץצקרשת", *, vertical=None
):
    """Small genuine fonts, independent of the OS and local font collection."""
    builder = FontBuilder(1000, isTTF=True)
    cmap = {ord(ch): f"g{ord(ch)}" for ch in letters}
    glyphs = {".notdef": TTGlyphPen(None).glyph()}
    for i, (code, name) in enumerate(cmap.items()):
        low, high = (vertical or {}).get(chr(code), (0, 650))
        pen = TTGlyphPen(None)
        pen.moveTo((80, low))
        pen.lineTo((80, high))
        pen.lineTo((340 + i, low))
        pen.closePath()
        glyphs[name] = pen.glyph()
    builder.setupGlyphOrder(list(glyphs))
    builder.setupCharacterMap(cmap)
    builder.setupGlyf(glyphs)
    builder.setupHorizontalMetrics({name: (530, 0) for name in glyphs})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable(
        {
            "familyName": family,
            "styleName": style,
            "fullName": family + " " + style,
            "psName": family.replace(" ", "") + "-" + style,
        }
    )
    builder.setupOS2(usWeightClass=700 if style == "Bold" else 400)
    builder.setupPost()
    builder.save(path)
    return path


class LibraryCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        data = self.root / "data"
        self.library = self.root / "library"
        self.library.mkdir()
        backups = data / "Backups"
        backups.mkdir(parents=True)
        self.config = data / "settings.json"
        self.enterContext(
            patch.multiple(
                lib,
                DATA_DIR=data,
                LIBRARY_DIR=self.library,
                DB_PATH=data / "fonts.db",
                BACKUP_DIR=backups,
                CONFIG_PATH=self.config,
            )
        )
        self.enterContext(patch.multiple(ui, CONFIG_PATH=self.config, LIBRARY_DIR=self.library))
        self.db = lib.Database()
        self.addCleanup(self.db.close)
        self.regular = build_font(self.root / "א תו.ttf")
        self.bold = build_font(
            self.root / "bold.ttf",
            style="Bold",
            letters="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
        )
        self.other = build_font(self.root / "other.ttf", family="Other")
        self.cancel = threading.Event()

    def scan(self, *paths, **options):
        return lib.scan_fonts(self.db, paths, self.cancel, lambda *args: None, **options)

    def filtered(self, *args, **kwargs):
        return lib.filter_catalog(self.db.catalog(), *args, **kwargs)


class ImportTests(LibraryCase):
    def test_search_and_language_choose_same_face(self):
        self.assertEqual(self.scan(self.bold, self.regular)["imported"], 2)
        self.assertEqual(self.filtered()[0]["preview_subfamily"], "Regular")
        self.assertEqual(self.filtered("studio 700", language="en")[0]["preview_subfamily"], "Bold")
        self.assertFalse(self.filtered("Bold", language="he"))
        self.assertFalse(self.filtered("%"))
        self.assertFalse(self.filtered("_"))
        self.db.mark_installed(lib.file_hash(self.regular))
        row = self.filtered("Regular")[0]
        self.assertEqual((row["installed"], row["count"], row["installable"]), (1, 2, 1))
        self.assertEqual(row["preview_subfamily"], "Regular")
        self.assertTrue(self.filtered(status="partial"))
        self.assertTrue(self.filtered(status="available"))
        self.assertFalse(self.filtered(status="installed"))

    def test_reimport_repairs_missing_and_preserves_family_favorite(self):
        self.scan(self.regular)
        self.db.toggle_favorite("Studio Test")
        row = self.filtered()[0]
        Path(row["path"]).unlink()
        self.scan(self.library, reconcile=True)
        self.assertIsNone(self.filtered(status="missing")[0]["path"])
        result = self.scan(self.regular, self.bold)
        self.assertEqual((result["duplicates"], result["imported"]), (1, 1))
        self.assertFalse(self.filtered(status="missing"))
        self.assertTrue(all(f["favorite"] for f in self.filtered(favorites=True)[0]["faces"]))

    def test_legacy_path_duplicate_and_changed_content(self):
        self.scan(self.regular)
        dest = Path(self.filtered()[0]["path"])
        moved = dest.rename(self.library / "legacy.ttf")
        self.scan(self.library, reconcile=True)
        self.assertEqual(self.filtered()[0]["path"], str(moved))
        with patch.object(lib, "font_metadata", side_effect=AssertionError("should reuse metadata")):
            self.assertEqual(self.scan(self.regular)["duplicates"], 1)
        self.assertEqual(list(self.library.iterdir()), [moved])
        moved.write_bytes(self.other.read_bytes())
        self.scan(self.library, reconcile=True)
        self.assertEqual(self.filtered(status="missing")[0]["family"], "Studio Test")
        self.assertEqual(self.filtered("other")[0]["path"], str(moved))

    def test_broken_file_does_not_block_good_file(self):
        bad = self.root / "bad.ttf"
        bad.write_bytes(b"not a font")
        result = self.scan(bad, self.regular, self.regular)
        self.assertEqual((result["found"], result["skipped"], result["imported"]), (2, 1, 1))
        self.assertIn("bad.ttf", result["errors"][0])

    def test_copy_collision_and_source_change(self):
        digest = lib.file_hash(self.regular)
        occupied = self.library / f"font-{digest[:12]}.ttf"
        occupied.write_bytes(b"existing")
        dest = lib.copy_verified(self.regular, self.library, "font", digest)
        self.assertNotEqual(dest, occupied)
        self.assertEqual(occupied.read_bytes(), b"existing")
        with self.assertRaises(ValueError):
            lib.copy_verified(self.other, self.library, "changed", digest)
        self.assertEqual(len(list(self.library.iterdir())), 2)

    def test_collection_cache_and_move(self):
        collection = TTCollection()
        collection.fonts = [TTFont(path) for path in (self.regular, self.bold)]
        path = self.root / "collection.ttc"
        collection.save(path)
        collection.close()
        self.assertEqual(self.scan(path)["imported"], 2)
        with patch.object(lib, "font_metadata", side_effect=AssertionError("expected the manifest cache")):
            self.assertEqual(self.scan(path)["duplicates"], 2)
        original = self.filtered()[0]
        cached = Path(original["path"])
        cached.write_bytes(self.bold.read_bytes())
        self.assertEqual(self.scan(path)["duplicates"], 2)
        self.assertEqual(lib.file_hash(cached), original["digest"])
        self.assertEqual(original["count"], 2)
        for face in original["faces"]:
            self.assertTrue(Path(face["path"]).is_file())
            self.assertTrue(face["path"].endswith(".ttf"))
        new_root = self.root / "new"
        new_root.mkdir()
        (lib.DATA_DIR / "ExtractedFonts").rename(new_root / "ExtractedFonts")
        with patch.object(lib, "DATA_DIR", new_root):
            self.scan(self.library, reconcile=True)
        self.assertTrue(Path(self.filtered()[0]["path"]).is_relative_to(new_root))

    def test_older_schema_keeps_existing_favorite(self):
        with self.db.conn:
            self.db.conn.execute("ALTER TABLE fonts DROP COLUMN languages")
            self.db.conn.execute("DROP TABLE collection_cache")
            self.db.conn.execute(
                """INSERT INTO fonts(family,subfamily,weight,path,sha256,size,added_at,favorite)
                VALUES('Studio Test','Regular','Regular (400)','old.ttf',?,15,0,1)""",
                (lib.file_hash(self.regular),),
            )
        self.db.close()
        self.db = lib.Database()
        self.addCleanup(self.db.close)
        self.assertEqual(self.scan(self.regular)["duplicates"], 1)
        self.assertEqual(len(self.filtered(language="he", favorites=True)), 1)

    def test_failed_registry_write_cleans_only_new_copy(self):
        import ctypes
        import sys
        from unittest.mock import MagicMock

        self.scan(self.regular)
        face = self.filtered()[0]["faces"][0]
        registry = MagicMock()
        registry.QueryValueEx.side_effect = FileNotFoundError()
        registry.SetValueEx.side_effect = PermissionError("denied")
        with (
            patch.dict(sys.modules, winreg=registry),
            patch.dict(os.environ, LOCALAPPDATA=str(self.root)),
            patch.object(ctypes, "windll", Mock(), create=True),
        ):
            with self.assertRaises(PermissionError):
                lib.install_windows_font(face)
            dest = Path(registry.SetValueEx.call_args.args[-1])
            self.assertFalse(dest.exists())
            dest.write_bytes(self.regular.read_bytes())
            with self.assertRaises(PermissionError):
                lib.install_windows_font(face)
            self.assertTrue(dest.exists())
            self.assertTrue(Path(face["path"]).is_file())

    def test_windows_rejection_removes_new_registration_only(self):
        import ctypes
        import sys
        from unittest.mock import MagicMock

        self.scan(self.regular)
        face = self.filtered()[0]["faces"][0]
        registry = MagicMock()
        windll = Mock()
        windll.gdi32.AddFontResourceW.return_value = 0
        registrations = {}

        def query(key, name):
            if name not in registrations:
                raise FileNotFoundError()
            return registrations[name], 1

        registry.QueryValueEx.side_effect = query
        registry.SetValueEx.side_effect = lambda key, label, _, kind, value: registrations.update(
            {label: value}
        )
        registry.DeleteValue.side_effect = lambda key, label: registrations.pop(label)
        with (
            patch.dict(sys.modules, winreg=registry),
            patch.dict(os.environ, LOCALAPPDATA=str(self.root)),
            patch.object(ctypes, "windll", windll, create=True),
        ):
            with self.assertRaisesRegex(OSError, "Windows"):
                lib.install_windows_font(face)
            _, label, _, _, value = registry.SetValueEx.call_args.args
            self.assertFalse(registrations)
            self.assertFalse(Path(value).exists())
            Path(value).write_bytes(self.regular.read_bytes())
            registrations[label] = value
            with self.assertRaisesRegex(OSError, "Windows"):
                lib.install_windows_font(face)
            self.assertEqual(registrations, {label: value})
            self.assertTrue(Path(value).exists())
            self.assertEqual(registry.DeleteValue.call_count, 1)

    def test_startup_reconciles_hashes_and_keeps_uncertain_results(self):
        self.scan(self.regular, self.bold)
        system = self.root / "System"
        system.mkdir()
        with patch.object(
            lib, "windows_installed_font_locations", return_value=([system], [self.regular], True)
        ):
            self.db.refresh_installations(self.cancel)
            self.assertEqual(self.filtered()[0]["installed"], 1)
            with patch.object(lib, "file_hash", side_effect=AssertionError("unchanged file read twice")):
                self.db.refresh_installations(self.cancel)
            self.regular.write_bytes(self.bold.read_bytes())
            self.db.refresh_installations(self.cancel)
            self.assertEqual(
                [f["subfamily"] for f in self.filtered()[0]["faces"] if f["installed"]], ["Bold"]
            )
        with patch.object(lib, "windows_installed_font_locations", return_value=([system], [], False)):
            self.db.refresh_installations(self.cancel)
            self.assertEqual(self.filtered()[0]["installed"], 1)
        with patch.object(lib, "windows_installed_font_locations", return_value=([system], [], True)):
            self.cancel.set()
            self.db.refresh_installations(self.cancel)
            self.assertEqual(self.filtered()[0]["installed"], 1)
            self.cancel.clear()
            self.db.refresh_installations(self.cancel)
            self.assertEqual(self.filtered()[0]["installed"], 0)

    def test_rollback_on_second_face_error(self):
        path = self.regular
        first = (*lib.font_metadata(path)[0], path, lib.file_hash(path))
        second = (*lib.font_metadata(self.bold)[0], self.root / "absent.ttf", "bad")
        with self.assertRaises(FileNotFoundError):
            self.db.store([first, second], path, False)
        self.assertEqual(self.db.catalog(), [])

    def test_cancellation_and_incomplete_system_scan_preserve_installed_flags(self):
        self.scan(self.regular)
        self.db.mark_installed(lib.file_hash(self.regular))
        folder = self.root / "system"
        folder.mkdir()
        self.cancel.set()
        result = self.scan(self.library, reconcile=True, include_installed=True)
        self.assertTrue(result["cancelled"])
        self.assertFalse(result["system_complete"])
        self.cancel.clear()
        with patch.object(lib, "windows_installed_font_locations", return_value=([folder], [], False)):
            self.scan(self.library, reconcile=True, include_installed=True)
        self.assertTrue(self.filtered(status="installed"))
        with patch.object(lib, "windows_installed_font_locations", return_value=([folder], [], True)):
            self.scan(self.library, reconcile=True, include_installed=True)
        self.assertFalse(self.filtered(status="installed"))

    def test_registered_file_does_not_mark_its_neighbors_installed(self):
        folder = self.root / "system"
        folder.mkdir()
        self.scan(self.regular)
        path = self.filtered()[0]["path"]
        with patch.object(
            lib, "windows_installed_font_locations", return_value=([folder], [self.regular], True)
        ):
            result = self.scan(self.library, reconcile=True, include_installed=True)
        self.assertTrue(result["system_complete"])
        self.assertEqual(self.filtered(status="installed")[0]["path"], path)
        self.assertFalse(self.filtered("Other"))

    def test_backup_contains_committed_wal_rows_and_limits_both_files(self):
        self.scan(self.regular)
        self.config.write_text("{}")
        for _ in range(22):
            self.db.backup()
        dbs = list(lib.BACKUP_DIR.glob("*.sqlite3"))
        self.assertEqual(len(dbs), 20)
        self.assertEqual(len(list(lib.BACKUP_DIR.glob("*.json"))), 20)
        backup = sqlite3.connect(dbs[0])
        self.addCleanup(backup.close)
        self.assertEqual(backup.execute("SELECT COUNT(*) FROM fonts").fetchone()[0], 1)

    def test_install_checks_hash_and_does_not_replace_unrelated_registration(self):
        import ctypes
        import sys
        from unittest.mock import MagicMock

        self.scan(self.regular)
        face = self.filtered()[0]["faces"][0]
        registry = MagicMock()
        registry.QueryValueEx.side_effect = [(str(self.other), 1), FileNotFoundError()]
        with (
            patch.dict(sys.modules, winreg=registry),
            patch.dict(os.environ, LOCALAPPDATA=str(self.root)),
            patch.object(ctypes, "windll", Mock(), create=True),
        ):
            lib.install_windows_font(face)
            args = registry.SetValueEx.call_args.args
            self.assertIn(face["sha256"][:12], args[1])
            self.assertEqual(lib.file_hash(Path(args[-1])), face["sha256"])
            Path(face["path"]).write_bytes(b"changed")
            with self.assertRaises(ValueError):
                lib.install_windows_font(face)
            self.assertEqual(registry.SetValueEx.call_count, 1)

    def test_cancel_during_multi_face_export_rolls_back_and_skips_the_rest(self):
        ttc = TTCollection()
        ttc.fonts = [TTFont(self.regular), TTFont(self.bold)]
        path = self.root / "two.ttc"
        ttc.save(path)
        ttc.close()
        save = TTFont.save
        calls = []

        def stop_after_first(font, *args, **kwargs):
            save(font, *args, **kwargs)
            calls.append(True)
            self.cancel.set()

        with patch.object(TTFont, "save", stop_after_first):
            result = self.scan(path)
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["skipped"], 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.db.catalog(), [])
        self.assertEqual(list((lib.DATA_DIR / "ExtractedFonts").rglob("*.ttf")), [])

    def test_cancel_during_copy_leaves_no_partial_font(self):
        digest = lib.file_hash(self.regular)
        self.cancel.set()
        with self.assertRaises(lib.ScanCancelled):
            lib.copy_verified(self.regular, self.library, "test", digest, cancel=self.cancel)
        self.assertEqual(list(self.library.iterdir()), [])


class WindowTests(LibraryCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setLayoutDirection(Qt.RightToLeft)

    def wait_until(self, condition):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            # qWait can hold the Python GIL on Windows across every filesystem call in a worker.
            QApplication.processEvents()
            time.sleep(0.005)
        self.assertTrue(condition())

    def open_window(self):
        self.scan(self.regular, self.bold, self.other)
        self.win = ui.FontStudio()
        self.addCleanup(self.win.close)
        self.win.show()
        self.wait_until(lambda: not self.win.busy)
        self.win.maintenance.stop()

    def click(self, key):
        index = self.win.model.index(0)
        box = ui.FamilyDelegate.areas(self.win.list.visualRect(index))[key]
        QTest.mouseClick(self.win.list.viewport(), Qt.LeftButton, pos=box.center())

    def test_switch_english_all_hebrew_with_legacy_keyboard_and_bilingual_fonts(self):
        from string import ascii_letters, ascii_uppercase

        from PySide6.QtGui import QImage, QRawFont
        from test_languages import HEBREW, keyboard_font, legacy_page

        keyboard = keyboard_font(self.root / "keyboard.ttf")
        bilingual = build_font(self.root / "dual.ttf", "Dual", letters=HEBREW + ascii_letters)
        caps = build_font(self.root / "caps.ttf", "Caps", letters=ascii_uppercase)
        symbol = legacy_page(self.root / "symbol.ttf", 0xF0E0, microsoft_symbol=True)
        self.scan(keyboard, bilingual, caps, symbol)
        self.open_window()
        w = self.win

        def display(lang):
            w.language.setCurrentIndex(w.language.findData(lang))
            w.grab()
            return {row["family"]: w.sample_text(row) for row in w.model.items}

        english = display("en")
        self.assertEqual(set(english), {"Studio Test", "Dual", "Caps"})
        self.assertEqual(english["Dual"], ui.LANGUAGE_SAMPLES["en"])
        self.assertEqual(english["Caps"], ui.LANGUAGE_SAMPLES["en"].upper())
        all_fonts = display("all")
        for family in ("Keyboard", "Legacy"):
            row = next(r for r in w.model.items if r["family"] == family)
            requested = w.fonts.get(row, 22)
            font = QRawFont.fromFont(requested, ui.QFontDatabase.Hebrew)
            ids = font.glyphIndexesForString(HEBREW)
            self.assertEqual(
                font.familyName(), requested.family(), (family, row["languages"], font.familyName())
            )
            self.assertTrue(font.familyName().startswith("FS"))
            self.assertEqual(len(ids), len(HEBREW))
            self.assertTrue(
                all(ids),
                (family, row["languages"], font.familyName(), ids, bytes(font.fontTable("cmap"))[:68].hex()),
            )
            # Test the actual scrolling path separately from the dialog's Qt font.
            key = w.list.samples.key(row, ui.QRect(0, 0, 850, 80))._replace(text=HEBREW)
            image = ui.raster(key)
            self.assertIsInstance(image, QImage, family)
            self.assertTrue(any(bytes(image.constBits())), family)
        hebrew = display("he")
        self.assertEqual(set(hebrew), {"Studio Test", "Dual", "Keyboard", "Other", "Legacy"})
        for family, sentence in hebrew.items():
            self.assertEqual(sentence, ui.SAMPLE_SENTENCE)
            self.assertEqual(all_fonts[family], sentence)
        w.sample_mode.setCurrentIndex(1)
        self.assertEqual(display("all")["Keyboard"], ui.SAMPLE_ALPHABET)
        w.preview_text.setText("דוגמה משלי")
        self.assertEqual(display("he")["Keyboard"], "דוגמה משלי")
        self.assertEqual(display("all")["Keyboard"], "דוגמה משלי")
        self.assertNotIn("Keyboard", display("en"))

    def test_hebrew_on_first_launch_and_restart_even_after_a_saved_filter(self):
        self.assertEqual(ui.load_settings()["language"], "he")
        self.config.write_text('{"language":"all","preview_size":31}')
        self.open_window()
        self.assertEqual(self.win.language.currentData(), "he")
        self.assertEqual(self.win.preview_slider.value(), 31)
        self.win.language.setCurrentIndex(self.win.language.findData("en"))
        self.assertEqual(self.win.language.currentData(), "en")
        self.win.close()
        self.open_window()
        self.assertEqual(self.win.language.currentData(), "he")
        self.assertEqual(self.win.preview_slider.value(), 31)

    def test_startup_outer_frame_fits_work_area_with_taskbar_and_scaling(self):
        margins = QMargins(8, 31, 8, 8)
        for work in (
            QRect(0, 0, 1366, 728),  # bottom taskbar
            QRect(0, 48, 1280, 672),  # top taskbar
            QRect(-1220, -90, 1220, 790),  # second monitor, left taskbar
            QRect(1920, 0, 852, 504),  # high scaling
            QRect(0, 0, 770, 430),
            QRect(0, 0, 1920, 1040),
        ):
            with self.subTest(work=work):
                frame = ui.startup_frame(work, margins)
                self.assertTrue(work.adjusted(12, 12, -12, -12).contains(frame))
                self.assertEqual(frame.center(), work.center())
                client = frame.marginsRemoved(margins)
                self.assertEqual(
                    client.size(), QSize(min(1180, work.width() - 40), min(820, work.height() - 63))
                )

    def test_first_show_fits_and_does_not_reset_user_size(self):
        self.open_window()
        w = self.win
        self.assertTrue(w.screen().availableGeometry().contains(w.frameGeometry()), w.frameGeometry())
        w.resize(w.width(), min(w.height(), 457))
        QApplication.processEvents()
        size = w.size()
        self.assertGreater(w.sidebar.verticalScrollBar().maximum(), 0)
        w.sidebar.ensureWidgetVisible(w.theme)
        self.assertTrue(
            w.sidebar.viewport().rect().contains(w.theme.mapTo(w.sidebar.viewport(), w.theme.rect().center()))
        )
        w.hide()
        w.show()
        QApplication.processEvents()
        self.assertEqual(w.size(), size)

    def test_missing_filter_explains_the_path_and_points_to_the_unavailable_style(self):
        self.open_window()
        w = self.win
        regular = self.filtered("regular studio")[0]
        bold = self.filtered("bold")[0]
        Path(bold["path"]).unlink()
        self.scan(self.library, reconcile=True)
        w.load_catalog(self.db.catalog())
        w.categories[4].click()
        self.assertTrue(w.missing_help.isVisible())
        self.assertIn("פרטי הקובץ", w.missing_help.text())
        self.assertEqual(w.model.rowCount(), 1)
        self.assertTrue(Path(regular["path"]).is_file())
        dialog = ui.WeightsDialog(w, w.model.items[0])
        self.addCleanup(dialog.close)
        self.assertEqual(dialog.which.text(), "Bold")
        self.assertEqual(dialog.location.toolTip(), bold["path"])
        self.assertIn("הוספת קבצים", dialog.version_note.text())
        self.assertFalse(dialog.try_btn.isEnabled())
        self.scan(self.bold)
        w.load_catalog(self.db.catalog())
        self.assertEqual(w.model.rowCount(), 0)
        self.assertFalse(w.missing_help.isVisible())
        self.assertIn("קובץ זמין", w.empty_title.text())

    def test_preview_allows_renaming_a_visible_font_and_limits_cache(self):
        self.open_window()
        w = self.win
        w.grab()
        row, other = w.model.items
        font = w.fonts.get(row, 28)
        self.assertIsNotNone(font)
        path = Path(row["path"])
        moved = path.rename(path.with_suffix(".moved"))
        self.assertIsNotNone(w.fonts.get(row, 32))
        w.fonts.MAX_FONTS = 1
        w.fonts.clear()
        moved.rename(path)
        self.assertIsNotNone(w.fonts.get(row, 28))
        self.assertIsNotNone(w.fonts.get(other, 28))
        self.assertEqual(list(w.fonts.cache), [other["path"]])
        w.fonts.clear()
        self.assertEqual(w.fonts.cached_bytes, 0)

    def test_folder_picker_preview_then_import_restores_filters(self):
        self.open_window()
        w = self.win
        folder = self.root / "אוסף עם רווחים"
        nested = folder / "תיקיית משנה"
        nested.mkdir(parents=True)
        duplicate = folder / "כפול.ttf"
        duplicate.write_bytes(self.bold.read_bytes())
        new = build_font(nested / "new.TTF", family="Unique Family")
        (folder / "broken.otf").write_bytes(b"bad")
        w.search.setText("Other")
        w.language.setCurrentIndex(1)
        w.refresh()
        self.assertEqual(w.model.rowCount(), 1)
        original = set(self.library.iterdir())
        QTest.mouseClick(w.scan_btn, Qt.LeftButton)
        picker = w.picker
        self.assertTrue(picker.isVisible())
        picker.address.setText(str(folder))
        QTest.keyClick(picker.address, Qt.Key_Return)
        self.wait_until(lambda: picker.model.rowCount(picker.view.rootIndex()) >= 3)
        index = picker.model.index(str(nested))
        self.assertTrue(index.isValid())
        picker.descend(index)
        self.assertTrue(picker.path().samefile(nested))
        QTest.mouseClick(picker.up, Qt.LeftButton)
        self.assertTrue(picker.path().samefile(folder))
        QTest.mouseClick(picker.open_button, Qt.LeftButton)
        self.wait_until(lambda: not w.busy)
        self.assertTrue(w.scope_import.isVisible())
        self.assertEqual(w.language.currentData(), "he")
        self.assertEqual([r["family"] for r in w.model.items], ["Unique Family"])
        w.language.setCurrentIndex(w.language.findData("all"))
        self.assertEqual(w.model.rowCount(), 2)
        self.assertIn("Unique Family", [r["family"] for r in w.model.items])
        self.assertEqual(w.model.items[0]["preview_subfamily"], "Bold")
        self.assertTrue(w.details_btn.isVisible())
        self.assertEqual(original, set(self.library.iterdir()))
        self.assertIsNone(self.db.lookup(lib.file_hash(new)))
        w.grab()
        QTest.mouseClick(w.scope_import, Qt.LeftButton)
        self.wait_until(lambda: not w.busy)
        self.assertEqual(w.scope["imported"], 1)
        self.assertEqual(w.scope["duplicates"], 1)
        self.assertEqual(w.model.rowCount(), 2)
        self.assertEqual(len(set(self.library.iterdir()) - original), 1)
        self.assertTrue(Path(self.db.lookup(lib.file_hash(new))["path"]).is_file())
        QTest.mouseClick(w.scope_exit, Qt.LeftButton)
        self.assertEqual(w.search.text(), "Other")
        self.assertEqual(w.language.currentData(), "he")
        self.assertEqual(w.model.rowCount(), 1)
        self.assertFalse(w.scope_bar.isVisible())

    def test_invalid_then_empty_folder(self):
        self.open_window()
        w = self.win
        w.scan_btn.click()
        picker = w.picker
        picker.address.setText(str(self.root / "absent"))
        picker.import_button.click()
        self.assertTrue(picker.isVisible())
        self.assertIsNone(picker.folder)
        empty = self.root / "empty"
        empty.mkdir()
        picker.address.setText(str(empty))
        picker.import_button.click()
        self.wait_until(lambda: not w.busy)
        self.assertTrue(w.empty_button.isVisible())
        self.assertEqual(w.model.rowCount(), 0)
        w.empty_button.click()
        self.assertTrue(w.picker.isVisible())
        w.picker.reject()
        w.scope_exit.click()
        self.assertEqual(w.model.rowCount(), 2)

    def test_import_takes_priority_during_background_scan(self):
        self.open_window()
        w = self.win
        started = threading.Event()
        original = lib.scan_fonts

        def wait_for_request(db, roots, cancel, progress, **kwargs):
            if kwargs.get("reconcile"):
                started.set()
                self.assertTrue(cancel.wait(4))
            return original(db, roots, cancel, progress, **kwargs)

        folder = self.root / "nested"
        folder.mkdir()
        build_font(folder / "test.ttf", family="First Choice")
        with patch.object(ui, "scan_fonts", wait_for_request):
            w.scan_default_locations()
            self.wait_until(started.is_set)
            self.assertTrue(w.scan_btn.isEnabled())
            w.scan_btn.click()
            w.picker.address.setText(str(folder))
            w.picker.import_button.click()
            self.wait_until(lambda: not w.busy)
            self.assertTrue(w.scope_bar.isVisible())
            self.assertEqual([r["family"] for r in w.model.items], ["First Choice"])
            self.assertIsNone(w.pending)
            self.assertEqual(w.settings["last_system_scan"], 0)

    def test_startup_open_folder_and_cleanup_collection(self):
        folder = self.root / "collections"
        folder.mkdir()
        ttc = TTCollection()
        ttc.fonts = [TTFont(self.regular), TTFont(self.bold)]
        ttc.save(folder / "two.ttc")
        ttc.close()
        window = ui.FontStudio()
        self.addCleanup(window.close)
        window.show()
        window.request_import([folder], preview=True)
        self.wait_until(lambda: not window.busy)
        self.assertEqual(window.model.items[0]["count"], 2)
        self.assertEqual(self.db.catalog(), [])
        self.assertFalse((lib.DATA_DIR / "ExtractedFonts").exists())
        temp = Path(window.preview_dir.name)
        self.assertEqual(len(list(temp.rglob("*.ttf"))), 2)
        window.close()
        self.assertFalse(temp.exists())

    def test_explorer_opens_the_requested_directory(self):
        self.open_window()
        with (
            patch.object(ui.QDesktopServices, "openUrl", return_value=True) as desktop,
            patch.object(os, "startfile", create=True) as native,
        ):
            self.win.library_btn.click()
            if os.name == "nt":
                native.assert_called_once_with(str(self.library))
                native.side_effect = OSError("no shell")
                self.win.library_btn.click()
            self.assertEqual(Path(desktop.call_args.args[0].toLocalFile()), self.library)

    def test_close_does_not_reload_the_catalog_after_cancellation(self):
        self.open_window()
        w = self.win
        started = threading.Event()

        def work(db, roots, cancel, progress, **kwargs):
            started.set()
            cancel.wait(3)
            return {"cancelled": True}

        with patch.object(ui, "scan_fonts", work), patch.object(w.db, "catalog", wraps=w.db.catalog) as read:
            w.run_scan([self.library], automatic=True)
            self.wait_until(started.is_set)
            w.close()
            self.wait_until(lambda: not w.isVisible())
            read.assert_not_called()
            self.assertIsNone(w.db)

    def test_selection_across_searches_and_preview_dialogs(self):
        self.open_window()
        w = self.win
        w.language.setCurrentIndex(w.language.findData("all"))
        self.click("check")
        w.search.setText("bold")
        self.wait_until(lambda: w.model.rowCount() == 1)
        self.click("check")
        self.click("favorite")
        self.assertEqual(len(w.chosen), 2)
        self.assertTrue(w.compare_btn.isEnabled())
        w.preview_text.setText("<b>אב</b>")
        dialog = ui.CompareDialog(w, list(w.chosen.values()))
        self.assertEqual(len(dialog.samples), 2)
        for _, label in dialog.samples:
            self.assertEqual(label.textFormat(), Qt.PlainText)
            self.assertEqual(label.text(), w.preview_text.text())
        live = ui.TryDialog(w, w.model.items[0])
        self.assertIn("Bold", live.weight.currentText())
        self.assertEqual(live.text.toPlainText(), w.preview_text.text())
        w.reset_filters()
        self.assertEqual(len(w.list.selectedIndexes()), 2)
        w.clear_selection()
        self.assertFalse(w.chosen)
        w.favorites.click()
        self.assertEqual(w.model.rowCount(), 1)

    def test_navigation_and_whole_family_dialog_from_import_scope(self):
        self.open_window()
        w = self.win
        w.db.mark_installed(lib.file_hash(self.regular))
        w.load_catalog(w.db.catalog())
        w.categories[2].click()
        self.assertEqual(w.model.rowCount(), 1)
        self.assertEqual(w.counts[w.categories[2]].text(), "1")
        w.toggle_side()
        self.assertTrue(w.sidebar.isHidden())
        w.toggle_side()
        with patch.object(lib, "windows_installed_font_locations", return_value=([], [self.regular], True)):
            w.request_import([self.bold])
            self.wait_until(lambda: not w.busy)
        self.assertEqual(w.language.currentData(), "all")
        row = w.model.items[0]
        self.assertEqual(len(row["faces"]), 1)
        self.assertEqual(row["count"], 2)
        self.assertEqual(w.counts[w.categories[2]].text(), "1")
        dialog = ui.WeightsDialog(w, row)
        dialog.show()
        self.addCleanup(dialog.close)
        self.assertEqual(dialog.group["installed"], 1)
        self.assertEqual(dialog.group["installable"], 1)
        self.assertEqual(dialog.model.rowCount(), 2)
        self.assertEqual(dialog.model.index(0).data(), "Regular (400)")
        self.assertEqual(dialog.model.index(1).data(), "Bold (700)")
        self.assertEqual(dialog.model.index(0).data(Qt.AccessibleDescriptionRole), "מותקן")
        dialog.grab()
        dialog.close()
        w.leave_scope()
        self.assertEqual(w.language.currentData(), "he")
        self.assertEqual(w.status.currentData(), "partial")
        self.assertTrue(w.categories[2].isChecked())
        w.categories[0].click()
        self.assertEqual(w.model.rowCount(), 2)

    def test_no_installation_on_cancel(self):
        self.open_window()

        def cancel():
            modal = QApplication.activeModalWidget()
            if modal:
                modal.reject()

        with patch.object(ui, "install_windows_font") as install:
            ui.QTimer.singleShot(100, cancel)
            self.click("install")
            self.assertFalse(self.win.busy)
            install.assert_not_called()

    def test_zoom_dark_mode_filter_reset_and_settings_recovery(self):
        self.config.write_text('{"preview_size":"bad", "preview_color":"invalid", "last_system_scan":"?"}')
        self.open_window()
        w = self.win
        self.assertEqual(w.preview_slider.value(), 28)
        w.resize(850, 570)
        w.preview_slider.setValue(64)
        w.change_theme()
        w.grab()
        box = w.list.visualRect(w.model.index(0))
        self.assertGreater(box.height(), 96)
        areas = ui.FamilyDelegate.areas(box)
        self.assertFalse(areas["preview"].intersects(areas["meta"]))
        self.assertFalse(areas["preview"].intersects(areas["favorite"]))
        self.assertNotEqual(w.preview_color(), ui.DEFAULT_SETTINGS["preview_color"])
        w.status.setCurrentIndex(1)
        self.assertEqual(w.stack.currentIndex(), 1)
        w.empty_button.click()
        self.assertEqual(w.model.rowCount(), 2)
        w.close()
        self.assertEqual(ui.load_settings()["preview_size"], 64)

    def test_startup_uses_current_query_not_stale_worker_controls(self):
        self.scan(self.regular, self.other)
        window = ui.FontStudio()
        self.addCleanup(window.close)
        window.search.setText("other")
        window.show()
        self.wait_until(lambda: not window.busy)
        self.assertEqual([r["family"] for r in window.model.items], ["Other"])

    def test_cancelled_scan_not_recorded_as_success(self):
        self.open_window()
        self.win.scan_done(
            (
                dict(
                    cancelled=True,
                    automatic=True,
                    reconcile=True,
                    system_complete=False,
                    imported=0,
                    duplicates=0,
                    skipped=0,
                ),
                self.db.catalog(),
            )
        )
        self.assertEqual(self.win.settings["last_system_scan"], 0)
        self.assertFalse(self.win.settings["last_scan_done"])

    def test_close_while_scanning_waits_for_worker(self):
        self.open_window()
        started = threading.Event()

        def work(db, roots, cancel, progress, **kwargs):
            started.set()
            cancel.wait(3)
            db.catalog()
            return {}

        with patch.object(ui, "scan_fonts", work):
            self.win.run_scan([self.library], automatic=True)
            self.wait_until(started.is_set)
            self.assertFalse(self.win.close())
            self.wait_until(lambda: not self.win.isVisible())
            self.assertIsNone(self.win.db)


if __name__ == "__main__":
    unittest.main()
