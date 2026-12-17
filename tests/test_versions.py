"""Versions are files of one style. Installation is tracked per exact file."""

import ctypes
import sys
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from fontTools.ttLib import TTFont
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from test_studio import LibraryCase, build_font

import font_library as lib
import font_studio as ui


def make(directory, style, version, tag=""):
    path = build_font(directory / f"{style}-{version}-{tag}.ttf", style=style)
    with TTFont(BytesIO(path.read_bytes()), recalcTimestamp=False) as font:
        font["name"].setName("Version " + version + tag, 5, 3, 1, 1033)
        font.save(path)
    return path


class VersionTests(LibraryCase):
    def test_eight_files_two_styles_including_external_installations(self):
        self.scan(
            *(make(self.root, style, v) for style in ("Regular", "Bold") for v in ("3.14", "7.00", "7.01"))
        )
        system = self.root / "Windows"
        system.mkdir()
        for style in ("Regular", "Bold"):
            make(system, style, "7.10")
        with patch.object(lib, "windows_installed_font_locations", return_value=([system], [], True)):
            self.db.refresh_installations(self.cancel)
            with patch.object(lib, "font_metadata", side_effect=AssertionError("should reuse cached styles")):
                self.db.refresh_installations(self.cancel)
        row = self.filtered(status="installed")[0]
        self.assertEqual((row["count"], row["installed"], row["installable"], row["updates"]), (2, 2, 0, 0))
        self.assertEqual(len(list(lib.files_in(row))), 8)
        self.assertEqual([f["version"] for f in row["faces"]], ["7.10", "7.10"])
        self.assertEqual(self.filtered("bold 3.14")[0]["preview_version"], "3.14")
        self.assertEqual(len(list(self.library.glob("*.ttf"))), 6)
        self.assertFalse(self.filtered(status="available"))

    def test_preserve_distinct_styles_and_choose_newest_available_version(self):
        old = make(self.root, "Regular", "7.9")
        newer = make(self.root, "Regular", "7.10")
        italic = make(self.root, "Italic", "7.10")
        self.scan(old, newer, italic)
        self.assertEqual(self.filtered()[0]["preview_version"], "7.10")
        self.db.mark_installed(lib.file_hash(old))
        row = self.filtered(status="updates")[0]
        self.assertEqual((row["count"], row["installed"], row["updates"]), (2, 1, 1))
        self.assertEqual(row["preview_version"], "7.9")
        self.assertEqual(row["faces"][0]["update"]["version"], "7.10")
        scoped = lib.folder_catalog([row], {lib.file_hash(newer): str(newer)})
        self.assertEqual(lib.filter_catalog(scoped)[0]["preview_version"], "7.10")
        self.assertFalse(lib.filter_catalog(scoped, "7.9"))
        Path(row["faces"][0]["update"]["path"]).unlink()
        with self.db.conn:
            self.db.conn.execute("UPDATE fonts SET missing=1 WHERE sha256=?", (lib.file_hash(newer),))
        self.assertFalse(self.filtered(status="updates"))
        self.assertEqual(self.filtered()[0]["faces"][0]["latest_file"]["version"], "7.9")

    def test_same_version_number_not_an_upgrade_and_legacy_catalog_migrates(self):
        one = make(self.root, "Regular", "7.00", " build A")
        two = make(self.root, "Regular", "7.00", " build B")
        self.scan(one, two)
        self.db.mark_installed(lib.file_hash(two))
        with self.db.conn:
            self.db.conn.execute("UPDATE fonts SET variant=NULL,version=NULL")
        row = self.filtered()[0]
        self.assertEqual((row["count"], row["installed"], row["updates"]), (1, 1, 0))
        self.assertEqual(row["preview_version"], "7.00")
        self.assertEqual(row["digest"], lib.file_hash(two))
        self.assertEqual(len(list(lib.files_in(row))), 2)
        self.assertEqual(lib.version_key("7.00"), lib.version_key("7.0"))
        self.assertFalse(lib.version_key("n/a"))
        for f in lib.files_in(row):
            self.assertEqual(lib.file_hash(Path(f["path"])), f["sha256"])

    def test_rejected_update_restores_old_font_and_foreign_registration_is_protected(self):
        src = make(self.root, "Regular", "1.0")
        self.scan(src, make(self.root, "Regular", "2.0"))
        self.db.mark_installed(lib.file_hash(src))
        style = self.filtered()[0]["faces"][0]
        old, new = style["active"][0], style["update"]
        label = "Studio Test (Regular)"
        previous = lib.copy_verified(src, self.root, label, old["sha256"])
        old["managed"] = label
        registry, dll = MagicMock(), MagicMock()
        registry.QueryValueEx.return_value = (str(previous), 1)
        gdi = dll.gdi32
        gdi.AddFontResourceW.side_effect = [0, 1]
        with (
            patch.dict(sys.modules, winreg=registry),
            patch.object(ctypes, "windll", dll, create=True),
            patch.object(lib, "user_registrations", return_value={label: src}) as registrations,
        ):
            with self.assertRaises(ValueError):
                lib.update_windows_font(old, new)
            gdi.RemoveFontResourceW.assert_not_called()
            registrations.return_value = {label: previous}
            with self.assertRaises(OSError):
                lib.update_windows_font(old, new)
            gdi.RemoveFontResourceW.assert_called_once_with(str(previous))
            self.assertEqual(gdi.AddFontResourceW.call_args.args, (str(previous),))
            registry.SetValueEx.assert_not_called()
            self.assertEqual(previous.read_bytes(), src.read_bytes())
            gdi.AddFontResourceW.side_effect = None
            lib.update_windows_font(old, new)
            dest = Path(registry.SetValueEx.call_args.args[-1])
            self.assertEqual(lib.file_hash(dest), new["sha256"])
            self.assertTrue(previous.exists())


class VersionWindowTests(LibraryCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setLayoutDirection(Qt.RightToLeft)

    def dialog(self):
        win = ui.FontStudio()
        win.startup_timer.stop()
        win.busy = False
        self.addCleanup(win.close)
        dlg = ui.WeightsDialog(win, self.filtered()[0])
        self.addCleanup(dlg.close)
        dlg.show()
        return dlg

    def test_one_selection_per_style_defaults_to_latest(self):
        self.scan(
            *(make(self.root, style, v) for style in ("Regular", "Bold") for v in ("3.14", "7.00", "7.01"))
        )
        dlg = self.dialog()
        self.assertEqual(dlg.model.rowCount(), 2)
        self.assertEqual(dlg.versions.count(), 3)
        self.assertIn("החדשה ביותר", dlg.versions.currentText())
        self.assertEqual([f["version"] for f in dlg.installation_files()], ["7.01", "7.01"])
        dlg.versions.setCurrentIndex(2)
        self.assertEqual(dlg.model.items[0]["shown"]["version"], "3.14")
        dlg.list.setCurrentIndex(dlg.model.index(1))
        dlg.list.setCurrentIndex(dlg.model.index(0))
        self.assertIn("3.14", dlg.versions.currentText())
        self.assertEqual([f["version"] for f in dlg.installation_files()], ["3.14", "7.01"])

    def test_primary_action_selects_the_relevant_weight(self):
        regular = make(self.root, "Regular", "2.0")
        old = make(self.root, "Bold", "1.0")
        new = make(self.root, "Bold", "2.0")
        self.scan(regular, old, new)
        self.db.mark_installed(lib.file_hash(regular))
        row = self.filtered()[0]
        self.assertEqual(ui.action_target(row)["digest"], lib.file_hash(new))
        self.db.mark_installed(lib.file_hash(old))
        row = self.filtered()[0]
        self.assertEqual(row["digest"], lib.file_hash(regular))
        self.assertEqual(ui.action_target(row)["digest"], lib.file_hash(old))

    def test_installed_version_stays_visible_while_previewing_another(self):
        old = make(self.root, "Regular", "7.00")
        self.scan(old, make(self.root, "Regular", "7.01"), make(self.root, "Bold", "7.01"))
        self.db.mark_installed(lib.file_hash(old))
        dlg = self.dialog()
        self.assertIn("מותקנת", dlg.versions.currentText())
        self.assertIn("7.00", dlg.versions.currentText())
        self.assertIn("7.01", dlg.model.index(0).data(Qt.AccessibleDescriptionRole))
        self.assertTrue(dlg.upgrade.isHidden())
        before = dlg.owner.fonts.get(dlg.versions.currentData(), 18)
        dlg.versions.setCurrentIndex(0)
        after = dlg.owner.fonts.get(dlg.versions.currentData(), 18)
        self.assertNotEqual(before.family(), after.family())
        self.assertIn("מותקנת גרסה 7.00", dlg.version_note.text())
        self.assertIn("בתצוגה בלבד 7.01", dlg.version_note.text())
        self.assertEqual([f["subfamily"] for f in dlg.installation_files()], ["Bold"])
        self.assertEqual(self.filtered()[0]["preview_version"], "7.00")
