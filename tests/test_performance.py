"""Regression checks for cache invalidation, background rendering and scrolling."""

import os
import threading
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fontTools.ttLib import TTFont
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QWheelEvent
from PySide6.QtWidgets import QApplication
from test_studio import LibraryCase, build_font

import font_library as lib
import font_scripts
import font_studio as ui


class FastScanTests(LibraryCase):
    def test_unchanged_files_skip_contents_across_restart_and_replacements_rechecked(self):
        self.scan(self.regular, self.bold)
        self.db.close()
        self.db = lib.Database()
        self.addCleanup(self.db.close)
        with patch.object(lib, "read_source", side_effect=AssertionError("redundant read")) as parse:
            scan = self.scan(self.library, reconcile=True)
            self.assertEqual((scan["duplicates"], scan["skipped"], scan["changed"]), (2, 0, False))
            parse.assert_not_called()
        path = Path(self.filtered("regular")[0]["path"])
        path.write_bytes(self.other.read_bytes())
        with patch.object(lib, "read_source", wraps=lib.read_source) as parse:
            scan = self.scan(self.library, reconcile=True)
            self.assertTrue(scan["changed"])
            self.assertEqual(parse.call_count, 1)
        self.assertTrue(self.filtered("Other"))
        self.assertTrue(self.filtered(status="missing"))

    def test_corrupt_replacement_invalidates_the_old_digest_and_can_be_repaired(self):
        self.scan(self.regular)
        path = Path(self.filtered()[0]["path"])
        original = path.read_bytes()
        path.write_bytes(b"broken font")
        self.assertEqual(self.scan(self.library, reconcile=True)["skipped"], 1)
        self.assertIsNone(self.filtered(status="missing")[0]["path"])
        path.write_bytes(original)
        self.scan(self.library, reconcile=True)
        self.assertFalse(self.filtered(status="missing"))

    def test_preview_cache_is_session_only_and_import_checks_content(self):
        def preview():
            target = lib.Database(preview_dir=self.root)
            try:
                r = lib.scan_fonts(target, [self.regular], self.cancel, lambda *args: None, cache_db=self.db)
                self.assertEqual(r["imported"], 1)
                return target.catalog()[0]["family"]
            finally:
                target.close()

        self.assertEqual(preview(), "Studio Test")
        with patch.object(lib, "font_metadata", side_effect=AssertionError("reparse")) as parse:
            self.assertEqual(preview(), "Studio Test")
            parse.assert_not_called()
        self.assertFalse(self.db.catalog())
        self.assertFalse(list(self.library.iterdir()))
        self.regular.write_bytes(self.other.read_bytes())
        self.assertEqual(preview(), "Other")
        self.regular.write_bytes(self.bold.read_bytes())
        self.assertEqual(self.scan(self.regular)["imported"], 1)
        self.assertEqual(self.filtered()[0]["preview_subfamily"], "Bold")

    def test_sparse_and_full_decoders_agree_on_bmp_and_extended_cmaps(self):
        from test_languages import keyboard_font, legacy_page

        for path in (
            self.regular,
            self.bold,
            keyboard_font(self.root / "keys.ttf"),
            legacy_page(self.root / "old.ttf", 0xF0E0, microsoft_symbol=True),
            build_font(self.root / "fmt12.ttf", letters="אבגדהוזחטיכלמנסעפצקרשתЯΩשعあ日가𐐁"),
        ):
            with TTFont(path, lazy=True) as font:
                self.assertIsNotNone(font_scripts.scan_map(font))
                sparse = lib.font_languages(font)
                font.getBestCmap()
                self.assertEqual(sparse, lib.font_languages(font))
        self.assertTrue({"he", "ru", "el", "ar", "ja", "zh", "ko"} <= set(sparse))


class PerformanceWindowTests(LibraryCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setLayoutDirection(Qt.RightToLeft)

    def test_same_name_previews_use_the_selected_outlines_and_release_the_source(self):
        images = []
        for i, bounds in enumerate(((0, 720), (0, 270), (0, 720))):
            path = build_font(self.root / f"face-{i}.ttf", "Same Name", letters="אב", vertical={"א": bounds})
            spec = ui.Sample(str(path), lib.file_hash(path), None, True, "אאא", "#253655", 48, 400, 90, 1.5)
            image = ui.raster(spec)
            self.assertIsInstance(image, QImage)
            path.unlink()
            self.assertEqual(image.devicePixelRatio(), 1.5)
            left = image.copy(0, 0, 220, 135)
            self.assertFalse(any(bytes(left.constBits())))
            images.append(sum(bytes(image.constBits())[3::4]))
        self.assertGreater(images[1], 0)
        self.assertGreater(images[0], images[1] * 1.5)
        self.assertEqual(images[0], images[2])

    def setup_list(self):
        self.scan(self.regular)
        win = ui.FontStudio()
        win.startup_timer.stop()
        win.db = self.db
        win.set_busy(False)
        win.show()
        self.addCleanup(win.close)
        item = self.filtered()[0]
        self.rows = [dict(item, family=f"Fixture{i}", digest=f"{i:064x}") for i in range(100)]
        win.model.replace(self.rows)
        win.stack.setCurrentWidget(win.list)
        QApplication.processEvents()
        win.list.doItemsLayout()
        self.win = win
        self.view = win.list
        self.bar = win.list.verticalScrollBar()
        self.queue = win.list.samples

    def wait_for(self, condition):
        end = time.monotonic() + 5
        while not condition() and time.monotonic() < end:
            QApplication.processEvents()
            time.sleep(0.003)
        self.assertTrue(condition())

    def wheel(self, angle, pixels=0):
        event = QWheelEvent(
            QPointF(16, 16),
            QPointF(16, 16),
            QPoint(0, pixels),
            QPoint(0, angle),
            Qt.NoButton,
            Qt.NoModifier,
            Qt.ScrollUpdate,
            False,
        )
        self.view.wheelEvent(event)
        self.assertTrue(event.isAccepted())

    def test_wheel_interpolates_reverses_and_defers_to_trackpad_or_scrollbar(self):
        self.setup_list()
        self.bar.setValue(1000)
        steps = []
        self.bar.valueChanged.connect(steps.append)
        self.wheel(-120)
        self.wait_for(lambda: len(steps) >= 2)
        self.assertEqual(steps, sorted(steps))
        self.assertLess(steps[0], steps[-1])
        old = self.bar.value()
        self.wheel(120)
        self.wait_for(lambda: self.bar.value() < old)
        old = self.bar.value()
        self.wheel(0, -13)
        self.assertEqual(self.bar.value(), old + 13)
        self.assertEqual(self.view.wheel.state(), ui.QVariantAnimation.Stopped)
        self.wheel(-120)
        self.bar.setValue(350)
        self.assertEqual(self.view.wheel.state(), ui.QVariantAnimation.Stopped)
        self.assertEqual(self.bar.value(), 350)

    def test_paint_never_reads_a_font_and_new_viewport_supersedes_slow_work(self):
        started, release = threading.Event(), threading.Event()
        calls = []
        render = ui.raster

        def slow(key):
            calls.append((key, threading.get_ident()))
            if len(calls) == 1:
                started.set()
                release.wait(3)
            return render(key)

        with patch.object(ui, "raster", slow):
            try:
                self.setup_list()
                self.wait_for(started.is_set)
                self.bar.setValue(self.bar.maximum() // 2)
                self.bar.setValue(self.bar.maximum())
                self.win.preview_text.setText("אב")
                self.view.grab()
                self.wait_for(lambda: any(k.text == "אב" for k in self.queue.wanted))
                self.assertEqual(len(calls), 1)
                self.assertNotEqual(calls[0][1], threading.get_ident())
            finally:
                release.set()
            self.wait_for(
                lambda: len(self.queue.images) > 0 and not self.queue.running and not self.queue.pending
            )
            self.assertTrue(all(k.text == "אב" and int(k.digest, 16) > 70 for k in self.queue.images))
            self.assertTrue(all(isinstance(x, QImage) and not x.isNull() for x in self.queue.images.values()))
            self.assertLessEqual(self.queue.bytes, self.queue.budget)
            self.assertFalse(self.win.fonts.cache)
            self.win.preview_text.setText("שָׁלוֹם 42")
            self.wait_for(lambda: any(k.text == "שָׁלוֹם 42" and v for k, v in self.queue.images.items()))

    def test_refresh_preserves_top_family_and_pixel_offset(self):
        self.setup_list()
        rows = self.rows
        self.win.catalog = rows
        self.win.refresh()
        self.view.doItemsLayout()
        self.bar.setValue(1525)
        pos = QPoint(20, 1)
        top = self.view.indexAt(pos)
        family, offset = top.data(), self.view.visualRect(top).y()
        self.win.catalog = [dict(rows[0], family="Inserted"), *rows]
        self.win.refresh(keep_scroll=True)
        moved = self.view.indexAt(pos)
        self.assertEqual((moved.data(), self.view.visualRect(moved).y()), (family, offset))
