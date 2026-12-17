"""Drive the packaged app on a disposable GitHub-hosted VM and verify fonts from outside Qt."""

import ctypes as c
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from ctypes import wintypes as wt
from io import BytesIO
from pathlib import Path

STYLES = {
    100: "Thin",
    200: "ExtraLight",
    300: "Light",
    400: "Regular",
    500: "Medium",
    600: "SemiBold",
    700: "Bold",
    800: "ExtraBold",
    900: "Black",
}
KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"


def legacy_name(family, weight):
    return family if weight in (400, 700) else family + " " + STYLES[weight]


def build_font(path, family, weight, version="1.0"):
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "space", "A"])
    fb.setupCharacterMap({32: "space", 65: "A"})
    pen = TTGlyphPen(None)
    pen.moveTo((50, 0))
    pen.lineTo((50, 670))
    pen.lineTo((150 + weight // 3, 0))
    pen.closePath()
    fb.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "space": TTGlyphPen(None).glyph(), "A": pen.glyph()})
    fb.setupHorizontalMetrics({".notdef": (500, 0), "space": (250, 0), "A": (550, 50)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    style = STYLES[weight]
    fb.setupNameTable(
        {
            "familyName": legacy_name(family, weight),
            "styleName": "Bold" if weight == 700 else "Regular",
            "fullName": family + " " + style,
            "psName": family + "-" + style,
            "uniqueFontIdentifier": family + "-" + style,
            "version": "Version " + version,
            16: family,
            17: style,
        }
    )
    fb.setupOS2(
        usWeightClass=weight,
        fsSelection=32 if weight == 700 else 64,
        sTypoAscender=800,
        sTypoDescender=-200,
        usWinAscent=800,
        usWinDescent=200,
    )
    fb.font["head"].macStyle = int(weight == 700)
    fb.setupPost()
    fb.save(path)


def check_gdi(family, expected_version, expected):
    # No application fonts or Qt in this process. Ask GDI for real weights, not simulated bold.
    class LogFont(c.Structure):
        _fields_ = [
            ("dimensions", wt.LONG * 4),
            ("weight", wt.LONG),
            ("style", wt.BYTE * 3),
            ("charset", wt.BYTE),
            ("attributes", wt.BYTE * 4),
            ("name", wt.WCHAR * 32),
        ]

    seen = set()
    callback = c.WINFUNCTYPE(c.c_int, c.POINTER(LogFont), c.c_void_p, wt.DWORD, wt.LPARAM)

    @callback
    def collect(font, metrics, kind, data):
        item = font.contents
        if item.name.startswith(family):
            seen.add((item.name, item.weight))
        return 1

    u, g = c.windll.user32, c.windll.gdi32
    u.GetDC.restype = wt.HDC
    u.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    g.EnumFontFamiliesExW.argtypes = [wt.HDC, c.POINTER(LogFont), callback, wt.LPARAM, wt.DWORD]
    dc = u.GetDC(None)
    if not dc:
        raise c.WinError()
    try:
        for name in {legacy_name(family, w) for w in STYLES}:
            lf = LogFont()
            lf.charset = 1
            lf.name = name
            g.EnumFontFamiliesExW(dc, c.byref(lf), collect, 0, 0)
        # Read the actual Regular face selected for another application. A registry
        # entry alone would not catch a previous version still active in this session.
        from fontTools.ttLib import TTFont

        g.CreateFontIndirectW.argtypes = [c.POINTER(LogFont)]
        g.CreateFontIndirectW.restype = wt.HFONT
        g.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
        g.SelectObject.restype = wt.HGDIOBJ
        g.DeleteObject.argtypes = [wt.HGDIOBJ]
        g.GetFontData.argtypes = [wt.HDC, wt.DWORD, wt.DWORD, c.c_void_p, wt.DWORD]
        g.GetFontData.restype = wt.DWORD
        lf = LogFont()
        lf.name = family
        lf.charset = 1
        lf.weight = 400
        lf.dimensions[0] = -24
        handle = g.CreateFontIndirectW(c.byref(lf))
        assert handle
        original = g.SelectObject(dc, handle)
        try:
            assert original
            size = g.GetFontData(dc, 0, 0, None, 0)
            assert 0 < size < 2**20, size
            data = c.create_string_buffer(size)
            assert g.GetFontData(dc, 0, 0, data, size) == size
            with TTFont(BytesIO(data.raw)) as font:
                version = font["name"].getDebugName(5)
                print("ACTIVE Windows GDI", font["name"].getDebugName(1), version, flush=True)
                assert font["name"].getDebugName(1) == family
                assert version == "Version " + expected_version, (version, expected_version)
        finally:
            if original:
                g.SelectObject(dc, original)
            g.DeleteObject(handle)
    finally:
        u.ReleaseDC(None, dc)
    print("WEIGHTS Windows GDI", sorted(seen), flush=True)
    assert seen == {(legacy_name(family, w), w) for w in expected}, (seen, expected)


def wait(probe, reason, timeout=25):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = probe()
        if value:
            return value
        time.sleep(0.1)
    raise RuntimeError(reason + " " + str(list(windows().values())))


def windows():
    # Enumerate only the test application's visible top-level windows.
    u = c.windll.user32
    found = {}
    callback = c.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    @callback
    def collect(handle, param):
        hwnd = wt.HWND(handle)
        if u.IsWindowVisible(hwnd):
            text = c.create_unicode_buffer(512)
            u.GetWindowTextW(hwnd, text, len(text))
            if text.value.startswith(("Font Studio", "משקלים וסגנונות", "לא כל המשקלים", "שגיאה")):
                found[handle] = text.value
        return True

    u.EnumWindows(collect, 0)
    return found


def find(fragment):
    return next((h for h, title in windows().items() if fragment in title), None)


def press(handle, vk):
    u = c.windll.user32
    code = u.MapVirtualKeyW(vk, 0)
    for msg, bits in ((0x100, 0), (0x101, 0xC0000000)):
        if not u.PostMessageW(wt.HWND(handle), msg, vk, wt.LPARAM(bits | code << 16 | 1)):
            raise c.WinError()
        time.sleep(0.09)


def database(work):
    return work / "FontStudioData" / "fontstudio.sqlite3"


def counts(work, family):
    with sqlite3.connect(database(work)) as db:
        return db.execute(
            "SELECT count(*),coalesce(sum(installed),0) FROM fonts WHERE family=?", (family,)
        ).fetchone()


def regular_versions(work, family):
    with sqlite3.connect(database(work)) as db:
        return db.execute(
            "SELECT version, installed FROM fonts WHERE family=? AND subfamily='Regular' ORDER BY version",
            (family,),
        ).fetchall()


def exercise(work, family, folder, expected, install, *, upgrade=False, stored=None):
    stored = stored or expected
    process = subprocess.Popen([str(work / "FontStudio.exe"), str(folder)], cwd=work)
    try:
        hwnd = wait(
            lambda: find(
                f" — {folder.name} ({len(list(folder.glob('*.ttf')))} קובצי גופן) · תצוגה ללא העתקה"
            ),
            "Preview did not open",
            60,
        )
        if install or upgrade:
            press(hwnd, 0x20)  # import
            wait(lambda: find(" · תוצאות הייבוא"), "Import did not finish")
            assert counts(work, family) == stored
            if upgrade:
                assert regular_versions(work, family) == [("1.0", 1), ("2.0", 0)]
        press(hwnd, 0x77)  # F8 opens the family's weight list
        total, active = expected
        dialog = wait(lambda: find(f"{family} ({active}/{total})"), "Incorrect state in weight dialog")
        print("WEIGHTS packaged UI", windows().get(dialog), "database", counts(work, family), flush=True)
        assert counts(work, family) == stored
        if install or upgrade:
            press(dialog, 0x09)  # from Close to Install or Update
            press(dialog, 0x20)  # explicit confirmation
            if upgrade:
                wait(lambda: regular_versions(work, family) == [("1.0", 0), ("2.0", 1)], "Update failed")
            else:
                wait(lambda: counts(work, family) == (total, total), "Installation failed")
            time.sleep(0.6)
        else:
            # Escape closes on key-down, so a subsequent key-up would target a destroyed HWND.
            assert c.windll.user32.PostMessageW(wt.HWND(dialog), 0x10, 0, 0)
        wait(lambda: not find(family + " ("), "Dialog did not close")
        assert c.windll.user32.PostMessageW(wt.HWND(hwnd), 0x10, 0, 0)
        assert process.wait(timeout=15) == 0
    finally:
        if process.poll() is None:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False)


def registered(family):
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as key:
        result = {}
        for i in range(winreg.QueryInfoKey(key)[1]):
            name, value, _ = winreg.EnumValue(key, i)
            if name.startswith(family + " ("):
                result[name] = Path(value)
        return result


def unregister(family, source, keep=None):
    import winreg

    try:
        values = registered(family)
    except FileNotFoundError:
        return
    for name, path in values.items():
        if keep and name != keep:
            continue
        if not path.name.startswith(family) or path.read_bytes() not in source:
            raise RuntimeError("Refusing to change a non-fixture font")
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, KEY, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE
        ) as key:
            assert winreg.QueryValueEx(key, name)[0] == str(path)
            winreg.DeleteValue(key, name)
        c.windll.gdi32.RemoveFontResourceW(str(path))
        if not keep:
            path.unlink(missing_ok=True)
        else:
            return path


def run(exe):
    family = "FS" + uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        shutil.copy2(exe, work / "FontStudio.exe")
        first, rest, all_faces = [work / n for n in ("ראשון", "נוספים", "משפחה")]
        for folder in (first, rest, all_faces):
            folder.mkdir()
        source = {}
        for w, style in STYLES.items():
            path = all_faces / f"{style}.ttf"
            build_font(path, family, w)
            source[w] = path.read_bytes()
            shutil.copy2(path, first if w == 400 else rest)

        def verify(weights, version="1.0"):
            values = registered(family)
            assert len(values) == len(weights), values
            for w in weights:
                path = values[f"{family} ({STYLES[w]})"]
                assert hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(source[w]).digest()
            print("INSTALL verified registry and hashes", sorted(weights), flush=True)
            subprocess.run(
                [sys.executable, __file__, "--gdi", family, version, *map(str, weights)], check=True
            )

        orphan = previous = None
        fixtures = list(source.values())
        try:
            exercise(work, family, first, (1, 0), True)
            with sqlite3.connect(database(work)) as db:
                tags = db.execute("SELECT languages FROM fonts WHERE family=?", (family,)).fetchone()[0]
                assert "en" not in json.loads(tags), tags
                print("LANGUAGE packaged EXE excluded single-A fixture from English", flush=True)
                db.execute(
                    "UPDATE fonts SET language_revision=0,languages=? WHERE family=?",
                    (json.dumps(["en"]), family),
                )
            verify([400])
            exercise(work, family, rest, (9, 1), True)
            with sqlite3.connect(database(work)) as db:
                rev, tags = db.execute(
                    "SELECT language_revision,languages FROM fonts WHERE family=? AND subfamily='Regular'",
                    (family,),
                ).fetchone()
                assert rev > 0 and "en" not in json.loads(tags), (rev, tags)
                print("LANGUAGE packaged EXE corrected stale classification after restart", flush=True)
            verify(STYLES)
            # Stale flags must be repaired from Windows, even before the scheduled full scan.
            with sqlite3.connect(database(work)) as db:
                db.execute("UPDATE fonts SET installed=0 WHERE family=?", (family,))
            exercise(work, family, all_faces, (9, 9), False)
            verify(STYLES)
            orphan = unregister(family, source.values(), f"{family} (Medium)")
            assert orphan and orphan.is_file()
            exercise(work, family, all_faces, (9, 8), False)
            print("REOPEN detected one unregistered weight despite leftover file", flush=True)
            exercise(work, family, all_faces, (9, 8), True)
            verify(STYLES)
            exercise(work, family, all_faces, (9, 9), False)
            print("INSTALL verified repair of the missing weight and another clean restart", flush=True)
            # A new version is a second file, not an extra weight. Update Regular only.
            newer = work / "גרסאות"
            newer.mkdir()
            path = newer / "Regular-2.ttf"
            build_font(path, family, 400, "2.0")
            previous = registered(family)[f"{family} (Regular)"]
            old_bytes = source[400]
            source[400] = path.read_bytes()
            fixtures.append(source[400])
            exercise(work, family, newer, (9, 9), False, upgrade=True, stored=(10, 9))
            verify(STYLES, "2.0")
            assert previous.read_bytes() == old_bytes
            shutil.copy2(path, all_faces)
            # Check actual Windows state on a cold start even if the DB claims the opposite.
            with sqlite3.connect(database(work)) as db:
                db.execute(
                    "UPDATE fonts SET installed=1-installed WHERE family=? AND subfamily='Regular'", (family,)
                )
            exercise(work, family, all_faces, (9, 9), False, stored=(10, 9))
            assert regular_versions(work, family) == [("1.0", 0), ("2.0", 1)]
            verify(STYLES, "2.0")
            print(
                "VERSIONS confirmed 10 files, 9 installed styles, Regular 1.0 -> 2.0, old file preserved, restart verified",
                flush=True,
            )
        finally:
            unregister(family, fixtures)
            if (
                previous
                and previous.exists()
                and previous.name.startswith(family)
                and previous.read_bytes() in fixtures
            ):
                previous.unlink()
            if orphan:
                orphan.unlink(missing_ok=True)


if __name__ == "__main__":
    if not (
        sys.platform == "win32"
        and os.getenv("GITHUB_ACTIONS") == "true"
        and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
    ):
        raise SystemExit("Disposable Windows GitHub-hosted runner required")
    if sys.argv[1] == "--gdi":
        check_gdi(sys.argv[2], sys.argv[3], set(map(int, sys.argv[4:])))
    else:
        run(Path(sys.argv[1]).resolve())
