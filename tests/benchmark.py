"""Reproducible, isolated performance probe. No downloads, installs or user library."""

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))

from fontTools.ttLib import TTFont
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

import font_library as lib
import font_studio as ui


def rss():
    if os.name == "nt":
        import ctypes as c

        counts = (c.c_size_t * 12)()
        proc = c.windll.kernel32.GetCurrentProcess
        proc.restype = c.c_void_p
        if c.windll.psapi.GetProcessMemoryInfo(c.c_void_p(proc()), c.byref(counts), c.sizeof(counts)):
            return counts[2] / 1048576
        return 0
    return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1048576


def bench(base):
    lib.DATA_DIR = base
    lib.DB_PATH = base / "local.sqlite"
    lib.CONFIG_PATH = ui.CONFIG_PATH = base / "settings.json"
    lib.LIBRARY_DIR = ui.LIBRARY_DIR = base / "fonts"
    lib.LIBRARY_DIR.mkdir()
    original = (
        Path(os.environ["WINDIR"]) / "Fonts" / "arial.ttf"
        if os.name == "nt"
        else Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")
    )
    with TTFont(original, recalcBBoxes=False, recalcTimestamp=False) as font:
        for i in range(180):
            family = f"Bench{i:04d}"
            for record in font["name"].names:
                if record.nameID in (1, 3, 4, 6, 16, 18, 21, 25):
                    record.string = family.encode(record.getEncoding())
            font.save(lib.LIBRARY_DIR / (family + ".ttf"))
    db = lib.Database()
    for stage in ("first", "repeat", "repeat"):
        start = time.perf_counter()
        res = lib.scan_fonts(db, [lib.LIBRARY_DIR], threading.Event(), lambda *a: None, reconcile=True)
        catalog = db.catalog()
        assert not res["skipped"] and len(catalog) == 180
        print(f"SCAN {stage} files=180 ms={(time.perf_counter() - start) * 1000:.1f}", flush=True)

    app = QApplication([])
    app.setStyle("Fusion")
    app.setLayoutDirection(Qt.RightToLeft)
    w = ui.FontStudio()
    w.startup_timer.stop()
    w.db = db
    w.set_busy(False)
    w.show()
    w.resize(1000, 700)
    app.processEvents()
    before = rss()
    w.load_catalog(catalog)

    def spin(duration):
        until = time.monotonic() + duration
        while time.monotonic() < until:
            app.processEvents()
            time.sleep(0.001)

    spin(0.35)
    assert w.model.rowCount() == 180
    bar = w.list.verticalScrollBar()
    assert bar.maximum() > 5000
    height = w.list.visualRect(w.model.index(0)).height()
    passes = [
        ("down", range(0, bar.maximum(), height // 2)),
        ("up", range(bar.maximum(), 0, -height // 2)),
    ]
    if os.getenv("FONTSTUDIO_EXTRA_SCROLL"):
        passes += [(direction + "_again", steps) for direction, steps in passes]
    for direction, positions in passes:
        samples = []
        start = time.perf_counter()
        for pos in positions:
            tick = time.perf_counter()
            bar.setValue(pos)
            app.processEvents()
            samples.append((time.perf_counter() - tick) * 1000)
            spin(max(0, 0.016 - (time.perf_counter() - tick)))
        elapsed = time.perf_counter() - start
        spin(0.3)
        if hasattr(w.list, "samples"):
            queue = w.list.samples
            center = w.list.indexAt(w.list.viewport().rect().center())
            assert center.isValid()
            face = w.model.items[center.row()]
            assert any(
                key.digest == face["digest"] and image is not None for key, image in queue.images.items()
            )
            print(
                f"PREVIEWS cached={len(queue.images)} images_mb={queue.bytes / 1048576:.1f} registered={len(w.fonts.cache)}",
                flush=True,
            )
        samples.sort()
        print(
            f"SCROLL {direction} steps={len(samples)} p95_ms={samples[int(0.95 * len(samples))]:.2f} "
            f"worst_ms={max(samples):.2f} over16={sum(ms > 16 for ms in samples)} "
            f"elapsed_s={elapsed:.2f} rss_mb={rss():.1f} delta_mb={rss() - before:.1f}",
            flush=True,
        )
    w.close()
    app.processEvents()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        bench(Path(tmp))
