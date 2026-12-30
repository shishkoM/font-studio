# -*- mode: python ; coding: utf-8 -*-
"""Lean one-file Windows build for Font Studio.

Packaging-only configuration: font_studio.py and runtime behavior are unchanged.
"""
import os
import runpy
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

# Resolve all build inputs relative to this spec file, not the process working directory.
project_root = Path(SPECPATH).resolve().parent

data_files = [(str(project_root / "assets" / "fontstudio.ico"), "assets")]
build_number = os.environ.get("GITHUB_RUN_NUMBER", "")
if build_number.isdecimal():
    stamp = project_root / "build" / "fontstudio-build.txt"
    stamp.parent.mkdir(exist_ok=True)
    stamp.write_text(build_number, encoding="ascii")
    data_files.append((str(stamp), "assets"))
update_channel = os.environ.get("FONTSTUDIO_UPDATE_CHANNEL", "latest")
if update_channel:
    channel_stamp = project_root / "build" / "fontstudio-update-channel.txt"
    channel_stamp.write_text(update_channel, encoding="ascii")
    data_files.append((str(channel_stamp), "assets"))

a = Analysis(
    [str(project_root / "font_studio.py")],
    pathex=[str(project_root)],
    binaries=[],
    datas=data_files,
    # FontTools loads SFNT table modules by tag. Its other imports are
    # statically discoverable, including the CFF and legacy preview paths.
    hiddenimports=collect_submodules("fontTools.ttLib.tables"),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(project_root / "packaging" / "restore_qt.py")] if os.name == "nt" else [],
    excludes=[
        "tkinter", "unittest", "pydoc",
        "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.Qt3DInput",
        "PySide6.QtCharts", "PySide6.QtDataVisualization",
        "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
        "PySide6.QtNetwork", "PySide6.QtOpenGL",
        "PySide6.QtPdf", "PySide6.QtPdfWidgets",
        "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets",
        "PySide6.QtRemoteObjects", "PySide6.QtScxml", "PySide6.QtSensors",
        "PySide6.QtSerialPort", "PySide6.QtSql", "PySide6.QtSvg",
        "PySide6.QtTest", "PySide6.QtWebChannel",
        "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebSockets", "PySide6.QtXml",
    ],
    noarchive=False,
)

# The application uses Qt Widgets on Windows and loads its ICO through Qt.
required_qt_plugins = (
    "platforms/qwindows.dll",
    "styles/qmodernwindowsstyle.dll",
    "imageformats/qico.dll",
)
unneeded_dlls = {
    "opengl32sw.dll",
    "d3dcompiler_47.dll",
    "qt6network.dll",
    "qt6svg.dll",
    "ucrtbase.dll",
}
filtered_binaries = []
for entry in a.binaries:
    destination = entry[0].replace("\\", "/").lower()
    basename = Path(destination).name.lower()
    if basename in unneeded_dlls or basename.startswith("api-ms-win-"):
        continue
    if "/qt/plugins/" in destination or "/plugins/" in destination:
        if not any(destination.endswith(plugin) for plugin in required_qt_plugins):
            continue
    filtered_binaries.append(entry)
a.binaries = filtered_binaries

# Font Studio does not load Qt translation catalogs.
a.datas = [entry for entry in a.datas if not entry[0].lower().endswith(".qm")]

if os.name == "nt":
    # Qt is restored before PyInstaller's standard PySide6 runtime hook.
    # Keep the Python interpreter and all bootstrap dependencies in the normal archive.
    build_archives = runpy.run_path(str(project_root / "packaging" / "qt_bundle.py"))["build_archives"]
    a.binaries, qt_archives = build_archives(a.binaries, project_root / "build" / "qt")
    a.datas.extend(qt_archives)

pyz = PYZ(a.pure, cipher=block_cipher)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="FontStudio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=["python3.dll", "qwindows.dll", "qmodernwindowsstyle.dll", "qico.dll"],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[str(project_root / "assets" / "fontstudio.ico")],
)
