"""Build three lossless Qt archives, keeping compatible libraries together."""

import hashlib
import lzma
import tarfile
from pathlib import Path


def group_for(name):
    path = Path(name.replace("\\", "/"))
    if path.parts[0].lower() not in ("pyside6", "shiboken6") or path.suffix.lower() not in (".dll", ".pyd"):
        return None
    if path.name.lower() == "qt6gui.dll" or "plugins" in path.parts:
        return "gui"
    if path.name.lower() in {"qt6core.dll", "qt6widgets.dll"}:
        return "widgets"
    return "bindings"


def build_archives(entries, directory):
    directory.mkdir(exist_ok=True, parents=True)
    remaining, archives, groups = [], [], {}
    for dest, src, kind in entries:
        group = group_for(dest)
        if group is None:
            remaining.append((dest, src, kind))
        else:
            groups.setdefault(group, []).append((dest.replace("\\", "/"), Path(src)))
    if set(groups) != {"bindings", "gui", "widgets"}:
        raise ValueError("Incomplete Qt runtime. Check the Windows wheel layout.")

    for group, files in groups.items():
        path = directory / f"qt-{group}.tar.xz"
        filters = [
            {"id": lzma.FILTER_X86},
            {"id": lzma.FILTER_LZMA2, "preset": 7 | lzma.PRESET_EXTREME},
        ]
        original = {}
        with lzma.open(path, "wb", filters=filters) as stream, tarfile.open(fileobj=stream, mode="w|") as tar:
            for name, source in sorted(files):
                data = source.read_bytes()
                member = tarfile.TarInfo(name)
                member.size = len(data)
                original[name] = hashlib.sha256(data).digest()
                with source.open("rb") as f:
                    tar.addfile(member, f)

        # Verify every resource before the EXE is assembled.
        with tarfile.open(path, mode="r:xz") as tar:
            restored = {item.name: hashlib.sha256(tar.extractfile(item).read()).digest() for item in tar}
        if restored != original or len(original) != len(files):
            raise ValueError(f"Qt archive verification failed: {group}")
        print(f"BUNDLE {group} verified={len(files)} bytes={path.stat().st_size}", flush=True)
        archives.append((path.name, str(path), "DATA"))
    return remaining, archives
