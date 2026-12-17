"""Measure actual portable starts and replacement of a previous EXE in disposable folders."""

import ctypes as c
import hashlib
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from ctypes import wintypes as wt
from pathlib import Path

from check_install_windows import build_font, database, find, press, wait
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.ttLib import TTCollection, TTFont


def cff_fixture(file):
    glyphs = {ord(ch): f"g{ord(ch)}" for ch in "אבגדהוזחטיךכלםמןנסעףפץצקרשת"}
    names = [".notdef", *glyphs.values()]
    font = FontBuilder(1000, isTTF=False)
    font.setupGlyphOrder(names)
    font.setupCharacterMap(glyphs)
    font.setupHorizontalMetrics({name: (540, 25) for name in names})
    font.setupHorizontalHeader(ascent=800, descent=-200)
    font.setupNameTable({"familyName": "Studio CFF", "styleName": "Regular", "psName": "StudioCFF-Regular"})
    font.setupOS2()
    font.setupPost()
    curves = {}
    for i, name in enumerate(names):
        pen = T2CharStringPen(540, None)
        if i:
            pen.moveTo((25, 0))
            pen.lineTo((210, 600))
            pen.lineTo((380 + i, 0))
            pen.closePath()
        curves[name] = pen.getCharString()
    font.setupCFF("StudioCFF-Regular", {}, curves, {})
    font.save(file)


def launch(work, folder, *, do_import):
    start = time.monotonic()
    process = subprocess.Popen([str(work / "FontStudio.exe"), str(folder)], cwd=work)
    try:
        count = len(list(folder.iterdir()))
        title = f" — {folder.name} ({count} קובצי גופן) · תצוגה ללא העתקה"
        hwnd = wait(lambda: find(title), "Preview did not open", 45)
        elapsed = round((time.monotonic() - start) * 1000)
        if do_import:
            press(hwnd, 0x20)
            wait(lambda: find(" · תוצאות הייבוא"), "Import failed")
        assert c.windll.user32.PostMessageW(wt.HWND(hwnd), 0x10, 0, 0)
        assert process.wait(timeout=15) == 0
        return elapsed
    finally:
        if process.poll() is None:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False)


def run(previous, candidate):
    with tempfile.TemporaryDirectory(prefix="Studio-") as temp:
        work = Path(temp) / "בדיקת עדכון"
        folder = work / "גופנים"
        folder.mkdir(parents=True)
        build_font(folder / "רגיל.ttf", "Studio Previous", 400)
        exe = work / "FontStudio.exe"
        for label, source in [("previous", previous), ("compact", candidate)]:
            shutil.copy2(source, exe)
            samples = [launch(work, folder, do_import=False) for _ in range(3)]
            print(f"STARTUP {label} samples_ms={samples} median_ms={statistics.median(samples)}", flush=True)
            if label == "previous":
                launch(work, folder, do_import=True)
                with closing(sqlite3.connect(database(work))) as db, db:
                    assert (
                        db.execute("UPDATE fonts SET favorite=1 WHERE family='Studio Previous'").rowcount == 1
                    )
        with closing(sqlite3.connect(database(work))) as db, db:
            original, digest, favorite = db.execute(
                "SELECT path,sha256,favorite FROM fonts WHERE family='Studio Previous'"
            ).fetchone()
            assert favorite == 1 and hashlib.sha256(Path(original).read_bytes()).hexdigest() == digest

        cff_fixture(folder / "עברי.otf")
        collection = TTCollection()
        for weight in (400, 700):
            source = work / f"{weight}.ttf"
            build_font(source, "Studio Collection", weight)
            collection.fonts.append(TTFont(source))
        collection.save(folder / "אוסף.ttc")
        collection.close()
        launch(work, folder, do_import=True)
        with closing(sqlite3.connect(database(work))) as db, db:
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert (
                db.execute("SELECT count(*) FROM fonts WHERE family='Studio Collection'").fetchone()[0] == 2
            )
            assert (
                db.execute("SELECT languages FROM fonts WHERE family='Studio CFF'").fetchone()[0].find('"he"')
                >= 0
            )
            assert db.execute("SELECT favorite FROM fonts WHERE family='Studio Previous'").fetchone()[0] == 1
        print(
            "UPGRADE preserved font, hash, favorite and catalog, imported TTF, Hebrew CFF and both TTC faces"
        )


if __name__ == "__main__":
    run(*sys.argv[1:])
