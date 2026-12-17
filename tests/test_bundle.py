"""Test the actual build and startup hooks without requiring installed Qt DLLs."""

import io
import runpy
import tarfile
import tempfile
import unittest
from pathlib import Path

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"
build = runpy.run_path(str(PACKAGING / "qt_bundle.py"))["build_archives"]
restore = runpy.run_path(str(PACKAGING / "restore_qt.py"))["restore_qt"]


class BundleTests(unittest.TestCase):
    def test_every_binary_and_path_survives_the_round_trip(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work) / "נתיב זמני"
            original = {}
            entries = []
            for i, name in enumerate(
                [
                    "PySide6/Qt6Core.dll",
                    "PySide6/Qt6Gui.dll",
                    "PySide6/QtWidgets.pyd",
                    "PySide6/plugins/platforms/qwindows.dll",
                    "shiboken6/VCRUNTIME140.dll",
                    "PySide6/VCRUNTIME140.dll",
                ]
            ):
                data = bytes(range(256)) * i + bytes([i])
                source = Path(work) / f"input{i}"
                source.write_bytes(data)
                original[name] = data
                entries.append((name.replace("/", "\\"), str(source), "BINARY"))
            other = ("python312.dll", "ordinary", "BINARY")
            kept, bundles = build([other, *entries], folder)
            self.assertEqual(kept, [other])
            self.assertEqual(len(bundles), 3)
            restore(folder)
            self.assertEqual(
                {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()},
                original,
            )

    def test_no_write_outside_runtime_or_replacement_of_other_files(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work) / "runtime"
            folder.mkdir()
            for group in ("gui", "widgets", "bindings"):
                with tarfile.open(folder / f"qt-{group}.tar.xz", "w:xz") as tar:
                    item = tarfile.TarInfo("PySide6/../../bad.dll")
                    item.size = 1
                    tar.addfile(item, io.BytesIO(b"x"))
            with self.assertRaises(ValueError):
                restore(folder)
            self.assertFalse((Path(work) / "bad.dll").exists())
