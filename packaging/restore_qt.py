"""PyInstaller runtime hook, run before the standard PySide6 runtime hook."""


def restore_qt(root):
    import lzma
    import tarfile
    import threading
    from pathlib import Path

    def unpack(group):
        path = Path(root, f"qt-{group}.tar.xz")
        with lzma.open(path) as stream, tarfile.open(fileobj=stream, mode="r|", bufsize=256 * 1024) as tar:
            for item in tar:
                parts = item.name.split("/")
                if (
                    not item.isfile()
                    or parts[0] not in {"PySide6", "shiboken6"}
                    or not item.name.lower().endswith((".pyd", ".dll"))
                    or any(part in ("", ".", "..") or "\\" in part or ":" in part for part in parts)
                ):
                    raise ValueError(f"Unexpected Qt archive entry: {item.name}")
                dest = Path(root, *parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(item) as source, dest.open("xb") as target:
                    while block := source.read(256 * 1024):
                        target.write(block)
            # Read through the XZ checksum, even if tar ended before the final block.
            while stream.read(65536):
                pass
        try:
            path.unlink()
        except OSError:
            # The bootloader also cleans its temporary directory on exit.
            pass

    # Use only threads here. Importing the futures package also pulls in the
    # process pool and multiprocessing runtime during PyInstaller analysis.
    failures = []

    def worker(group):
        try:
            unpack(group)
        except Exception as exc:
            failures.append(exc)

    # Each group has disjoint output paths. The XZ decoder releases the GIL.
    workers = [threading.Thread(target=worker, args=(group,)) for group in ("gui", "bindings")]
    for thread in workers:
        thread.start()
    worker("widgets")
    for thread in workers:
        thread.join()
    if failures:
        raise failures[0]


if __name__ == "__main__":
    import sys

    restore_qt(sys._MEIPASS)
