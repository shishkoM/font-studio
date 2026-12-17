"""Portable Font Studio catalog, file imports and per-user Windows integration."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from bisect import bisect_left
from pathlib import Path

FONT_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
EXTENSIONS = {".ttf", ".otf", ".ttc", ".otc"}
SCRIPT_RANGES = {
    "he": [(0x0590, 0x05FF), (0xFB1D, 0xFB4F)],
    "en": [(0x0041, 0x005A), (0x0061, 0x007A)],
    "ar": [(0x0600, 0x06FF), (0x0750, 0x077F), (0xFB50, 0xFDFF), (0xFE70, 0xFEFF)],
    "ru": [(0x0400, 0x052F)],
    "el": [(0x0370, 0x03FF), (0x1F00, 0x1FFF)],
    "zh": [(0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF)],
    "ja": [(0x3040, 0x30FF), (0x31F0, 0x31FF)],
    "ko": [(0xAC00, 0xD7AF), (0x1100, 0x11FF)],
}


def font_languages(font):
    """Check the sorted cmap once, even for fonts with tens of thousands of glyphs."""
    points = sorted(font.getBestCmap() or {})

    def covers(start, end):
        index = bisect_left(points, start)
        return index < len(points) and points[index] <= end

    return [lang for lang, ranges in SCRIPT_RANGES.items() if any(covers(a, b) for a, b in ranges)]


def app_root() -> Path:
    return (
        Path(sys.executable).resolve().parent
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent
    )


ROOT = app_root()
try:
    DATA_DIR = ROOT / "FontStudioData"
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=DATA_DIR):
        pass
except OSError:
    DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "FontStudio"
    DATA_DIR.mkdir(parents=True, exist_ok=True)
LIBRARY_DIR = ROOT / "FontLibrary"
try:
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=LIBRARY_DIR):
        pass
except OSError:
    LIBRARY_DIR = DATA_DIR / "FontLibrary"
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "fontstudio.sqlite3"
CONFIG_PATH = DATA_DIR / "settings.json"
BACKUP_DIR = DATA_DIR / "Backups"
BACKUP_DIR.mkdir(parents=True, exist_ok=True)


def safe_name(s: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip(" .")
    return (s or "Font")[:120]


class ScanCancelled(Exception):
    """Unwind only uncommitted work when the user stops a scan."""


def checkpoint(cancel):
    if cancel is not None and cancel.is_set():
        raise ScanCancelled()


def file_hash(path: Path, cancel=None) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            checkpoint(cancel)
            h.update(chunk)
    return h.hexdigest()


def windows_installed_font_locations(cancel=None, *, check_files=True):
    """Return Windows font folders and explicitly registered font files."""
    if os.name != "nt":
        return [], [], False
    complete = True
    roots = []
    files = []
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    roots.append(windir / "Fonts")
    local_fonts = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Microsoft" / "Windows" / "Fonts"
    # A loose file in the per-user folder is not an installation. Require a registry entry.
    try:
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, FONT_KEY) as key:
                    for index in range(winreg.QueryInfoKey(key)[1]):
                        if cancel is not None and cancel.is_set():
                            return [], [], False
                        try:
                            _, value, _ = winreg.EnumValue(key, index)
                            if not isinstance(value, str) or not value.strip():
                                continue
                            expanded = os.path.expandvars(value.strip().strip('"'))
                            candidate = Path(expanded)
                            if not candidate.is_absolute():
                                candidate = (
                                    local_fonts if hive == winreg.HKEY_CURRENT_USER else windir / "Fonts"
                                ) / candidate
                            if candidate.suffix.lower() in EXTENSIONS:
                                files.append(candidate)
                        except OSError:
                            complete = False
            except FileNotFoundError:
                continue
            except OSError:
                complete = False
    except ImportError:
        complete = False
    unique_roots = list(dict.fromkeys(p for p in roots if p.is_dir()))
    unique_files = []
    for path in dict.fromkeys(files):
        if cancel is not None and cancel.is_set():
            return [], [], False
        if not check_files or path.is_file():
            unique_files.append(path)
    return unique_roots, unique_files, complete and (windir / "Fonts") in unique_roots


def is_within_directory(path: Path, directory: Path) -> bool:
    """Return whether path resolves inside directory, including nested folders."""
    try:
        Path(path).resolve().relative_to(Path(directory).resolve())
        return True
    except (OSError, ValueError):
        return False


def _font_face_metadata(font, path: Path):
    """Read one face from a standalone font or a TrueType/OpenType collection."""
    names = font["name"]

    def name(ids):
        for nid in ids:
            try:
                value = names.getDebugName(nid)
                if value and value.strip():
                    return value.strip()
            except Exception:
                pass
        return ""

    family = name([16, 1]) or name([1]) or path.stem
    subfamily = name([17, 2]) or name([2]) or "Regular"
    weight_class = None
    try:
        weight_class = int(font["OS/2"].usWeightClass)
    except Exception:
        pass
    weight = subfamily if weight_class is None else f"{subfamily} ({weight_class})"
    return family, subfamily, weight, font_languages(font)


def font_metadata(path: Path, cancel=None):
    """Own the stream even when a malformed file causes the fontTools constructor to fail."""
    from fontTools.ttLib import TTCollection, TTFont

    with path.open("rb") as stream:
        if path.suffix.lower() in {".ttc", ".otc"}:
            with TTCollection(stream, lazy=True) as collection:
                if not collection.fonts:
                    raise ValueError("אוסף הגופנים ריק")
                metadata = []
                for index, font in enumerate(collection.fonts):
                    checkpoint(cancel)
                    metadata.append((*_font_face_metadata(font, path), index))
                return metadata
        with TTFont(stream, lazy=True, recalcBBoxes=False, recalcTimestamp=False) as font:
            return [(*_font_face_metadata(font, path), 0)]


def extract_collection_faces(
    src: Path, source_digest: str, faces, *, rebuild=False, cancel=None, cache_root=None
):
    """Extract each TTC/OTC face into a cached, independently loadable TTF/OTF."""
    from fontTools.ttLib import TTCollection, TTFont

    output_dir = (cache_root or DATA_DIR) / "ExtractedFonts" / source_digest
    output_dir.mkdir(parents=True, exist_ok=True)
    results = []
    created = []

    def valid_file(path, family, expected_outline):
        try:
            if not path.is_file() or path.stat().st_size == 0:
                return False
            with path.open("rb") as stream, TTFont(stream, lazy=True) as check:
                names = check["name"]
                actual_family = (names.getDebugName(16) or names.getDebugName(1) or "").strip()
                return actual_family.casefold() == family.casefold() and expected_outline in check
        except Exception:
            return False

    checkpoint(cancel)
    with (
        src.open("rb") as stream,
        TTCollection(stream, lazy=True, recalcBBoxes=False, recalcTimestamp=False) as collection,
    ):
        try:
            if len(collection.fonts) != len(faces):
                raise ValueError("מספר פני הגופן השתנה בין שלבי הקריאה")
            for index, (family, subfamily, weight, languages, face_index) in enumerate(faces):
                checkpoint(cancel)
                if face_index != index:
                    raise ValueError("אינדקס פני גופן לא תואם")
                font = collection.fonts[index]
                font.recalcTimestamp = False
                # CFF/CFF2 outlines are OpenType; glyf outlines are TrueType.
                outline = "CFF2" if "CFF2" in font else ("CFF " if "CFF " in font else "glyf")
                suffix = ".otf" if outline in {"CFF ", "CFF2"} else ".ttf"
                filename = f"face-{index:03d}-{safe_name(family)}{suffix}"
                dest = output_dir / filename
                temp = output_dir / f".{filename}.tmp{suffix}"

                if rebuild or not valid_file(dest, family, outline):
                    try:
                        temp.unlink(missing_ok=True)
                        font.save(str(temp))
                        checkpoint(cancel)
                        if not valid_file(temp, family, outline):
                            raise ValueError(f"קובץ הגופן שחולץ אינו תקין: {family}")
                        if not dest.exists():
                            created.append(dest)
                        temp.replace(dest)
                    finally:
                        temp.unlink(missing_ok=True)
                results.append(
                    (family, subfamily, weight, languages, face_index, dest, file_hash(dest, cancel))
                )

            # Never associate extracted faces with a source that changed mid-extraction.
            if file_hash(src, cancel) != source_digest:
                raise ValueError("קובץ המקור השתנה במהלך חילוץ הגופנים")
        except Exception:
            for path in created:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
    return results


class Database:
    def __init__(self, *, preview_dir=None):
        self.preview_dir = preview_dir
        self.lock = threading.RLock()
        self.favorites_backed_up = False
        self.conn = sqlite3.connect(
            ":memory:" if preview_dir else DB_PATH, check_same_thread=False, timeout=30
        )
        self.conn.row_factory = sqlite3.Row
        with self.conn:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute("PRAGMA busy_timeout=30000")
            self.conn.execute("""CREATE TABLE IF NOT EXISTS fonts (
                id INTEGER PRIMARY KEY, family TEXT NOT NULL, subfamily TEXT NOT NULL, weight TEXT NOT NULL,
                path TEXT NOT NULL, source_path TEXT, size INTEGER NOT NULL, sha256 TEXT NOT NULL UNIQUE,
                favorite INTEGER NOT NULL DEFAULT 0, installed INTEGER NOT NULL DEFAULT 0,
                missing INTEGER NOT NULL DEFAULT 0, added_at REAL NOT NULL, languages TEXT NOT NULL DEFAULT '[]')""")
            columns = {r[1] for r in self.conn.execute("PRAGMA table_info(fonts)")}
            if "languages" not in columns:
                self.conn.execute("ALTER TABLE fonts ADD COLUMN languages TEXT NOT NULL DEFAULT '[]'")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_fonts_family ON fonts(family COLLATE NOCASE)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_fonts_sha ON fonts(sha256)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_fonts_fav ON fonts(favorite)")
            self.conn.execute("""CREATE TABLE IF NOT EXISTS collection_cache (
                source_digest TEXT PRIMARY KEY, manifest TEXT NOT NULL)""")

            self.conn.execute("""CREATE TABLE IF NOT EXISTS system_fingerprints (
                path TEXT PRIMARY KEY, size INTEGER, modified INTEGER, created INTEGER, digest TEXT)""")

    def refresh_installations(self, stop):
        """Recheck registered files on startup without parsing or importing the system library."""
        with self.lock:
            known = dict(self.conn.execute("SELECT sha256, installed FROM fonts"))
            if not known:
                return
            sizes = {r[0] for r in self.conn.execute("SELECT DISTINCT size FROM fonts")}
            cache = {row[0]: tuple(row[1:]) for row in self.conn.execute("SELECT * FROM system_fingerprints")}
            manifests = dict(self.conn.execute("SELECT source_digest, manifest FROM collection_cache"))
        folders, registered, complete = windows_installed_font_locations(stop, check_files=False)
        # Windows DirEntry already has the size and timestamps. Do not open every registered
        # path twice, especially when there are thousands of fonts in the system directory.
        remaining = set(registered)
        found, changes = set(), []

        def candidates():
            nonlocal complete
            pending = list(folders)
            while pending:
                checkpoint(stop)
                directory = pending.pop()
                try:
                    with os.scandir(directory) as entries:
                        for entry in entries:
                            checkpoint(stop)
                            if entry.is_dir(follow_symlinks=False):
                                if not Path(entry.path).is_junction():
                                    pending.append(Path(entry.path))
                            elif entry.is_file() and entry.name.lower().endswith(tuple(EXTENSIONS)):
                                path = Path(entry.path)
                                remaining.discard(path)
                                yield path, entry.stat()
                except OSError:
                    complete = False
            for path in remaining:
                checkpoint(stop)
                try:
                    yield path, path.stat()
                except FileNotFoundError:
                    continue
                except OSError:
                    complete = False

        try:
            for path, info in candidates():
                try:
                    collection = path.suffix.lower() in {".ttc", ".otc"}
                    if info.st_size not in sizes and not (collection and manifests):
                        continue
                    stamp = (info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                    old = cache.get(str(path))
                    if old and old[:3] == stamp:
                        digest = old[3]
                    else:
                        digest = file_hash(path, stop)
                        changes.append((str(path), *stamp, digest))
                    if collection:
                        found.update(d for _, d in json.loads(manifests.get(digest, "[]")))
                    else:
                        found.add(digest)
                except (OSError, TypeError, ValueError):
                    complete = False
            checkpoint(stop)
        except ScanCancelled:
            return
        with self.lock, self.conn:
            self.conn.executemany("INSERT OR REPLACE INTO system_fingerprints VALUES(?,?,?,?,?)", changes)
            self.conn.executemany(
                "UPDATE fonts SET installed=? WHERE sha256=?",
                [
                    (int(d in found), d)
                    for d, state in known.items()
                    if (complete or d in found) and state != (d in found)
                ],
            )

    def backup(self, cancel=None):
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() % 1_000_000_000:09d}"
        dest = BACKUP_DIR / f"FontStudioData-{stamp}.sqlite3"
        with self.lock:
            out = sqlite3.connect(dest)
            try:
                self.conn.backup(out, pages=256, progress=lambda *_: checkpoint(cancel), sleep=0.03)
            except (ScanCancelled, sqlite3.Error):
                out.close()
                dest.unlink(missing_ok=True)
                raise
            else:
                out.close()
        cfg = BACKUP_DIR / f"settings-{stamp}.json"
        if CONFIG_PATH.exists():
            shutil.copy2(CONFIG_PATH, cfg)
        # Bound backup growth: keep newest 20 database backups and matching settings snapshots.
        for p in sorted(
            BACKUP_DIR.glob("FontStudioData-*.sqlite3"), key=lambda x: x.stat().st_mtime, reverse=True
        )[20:]:
            try:
                p.unlink()
                p.with_name(p.stem.replace("FontStudioData-", "settings-") + ".json").unlink(missing_ok=True)
            except OSError:
                pass

    def catalog(self, stop=None):
        """Build a snapshot off the UI thread. Searches do not touch SQLite or disk."""
        with self.lock:
            cursor = self.conn.execute("""
                SELECT family, subfamily, weight, languages, path, source_path, installed, missing,
                       favorite, added_at, sha256 FROM fonts
                ORDER BY family COLLATE NOCASE,
                    CASE lower(subfamily) WHEN 'regular' THEN 0 WHEN 'normal' THEN 1
                    WHEN 'book' THEN 2 WHEN 'medium' THEN 3 ELSE 4 END,
                    subfamily COLLATE NOCASE, path
            """)
            records = []
            while batch := cursor.fetchmany(512):
                if stop is not None and stop.is_set():
                    return []
                records.extend(batch)
        families = {}
        for record in records:
            if stop is not None and stop.is_set():
                return []
            face = dict(record)
            face["search"] = (face["family"] + " " + face["weight"] + " " + face["subfamily"]).casefold()
            families.setdefault(face["family"].casefold(), []).append(face)
        return group_families(families.values(), stop)

    def toggle_favorite(self, family):
        if not self.favorites_backed_up:
            self.backup()
            self.favorites_backed_up = True
        with self.lock, self.conn:
            # The family preference applies to every style, including later imports.
            current = self.conn.execute(
                "SELECT MAX(favorite) FROM fonts WHERE family=? COLLATE NOCASE", (family,)
            ).fetchone()[0]
            self.conn.execute(
                "UPDATE fonts SET favorite=? WHERE family=? COLLATE NOCASE", (int(not current), family)
            )
        return not current

    def lookup(self, digest):
        with self.lock:
            return self.conn.execute("SELECT * FROM fonts WHERE sha256=?", (digest,)).fetchone()

    def cached_faces(self, source_digest, cancel=None):
        """Use the complete manifest only when every extracted file still matches its hash."""
        with self.lock:
            entry = self.conn.execute(
                "SELECT manifest FROM collection_cache WHERE source_digest=?", (source_digest,)
            ).fetchone()
        if not entry:
            return None
        result = []
        try:
            for index, (name, digest) in enumerate(json.loads(entry["manifest"])):
                checkpoint(cancel)
                dest = (self.preview_dir or DATA_DIR) / "ExtractedFonts" / source_digest / Path(name).name
                face = self.lookup(digest)
                if not face or not dest.is_file() or file_hash(dest, cancel) != digest:
                    return []
                result.append(
                    (
                        face["family"],
                        face["subfamily"],
                        face["weight"],
                        json.loads(face["languages"]),
                        index,
                        dest,
                        digest,
                    )
                )
        except (OSError, ValueError, TypeError):
            return []
        return result

    def store(self, records, src, installed, source_digest=None):
        """Commit all faces of a file together. Prefer the portable copy on duplicates."""
        added = 0
        with self.lock, self.conn:
            for family, subfamily, weight, languages, _, dest, digest in records:
                old = self.lookup(digest)
                if old:
                    replace = str(dest) != old["path"] and (
                        not installed or old["missing"] or not Path(old["path"]).is_file()
                    )
                    if (
                        replace
                        or old["missing"]
                        or (installed and not old["installed"])
                        or old["languages"] == "[]"
                    ):
                        path = str(dest) if replace else old["path"]
                        source = str(src) if replace else old["source_path"]
                        self.conn.execute(
                            """
                            UPDATE fonts SET path=?,source_path=?,size=?,missing=0,
                                installed=MAX(installed,?),languages=? WHERE id=?
                            """,
                            (
                                path,
                                source,
                                dest.stat().st_size,
                                int(installed),
                                json.dumps(languages),
                                old["id"],
                            ),
                        )
                    continue
                self.conn.execute(
                    """
                    INSERT INTO fonts(family,subfamily,weight,path,source_path,size,sha256,added_at,languages,installed,favorite)
                    VALUES(?,?,?,?,?,?,?,?,?,?,COALESCE((SELECT MAX(favorite) FROM fonts WHERE family=? COLLATE NOCASE),0))
                """,
                    (
                        family,
                        subfamily,
                        weight,
                        str(dest),
                        str(src),
                        dest.stat().st_size,
                        digest,
                        time.time(),
                        json.dumps(languages),
                        int(installed),
                        family,
                    ),
                )
                added += 1
            if source_digest:
                manifest = json.dumps([(r[-2].name, r[-1]) for r in records])
                self.conn.execute(
                    """INSERT INTO collection_cache VALUES(?,?)
                    ON CONFLICT(source_digest) DO UPDATE SET manifest=excluded.manifest
                    WHERE manifest != excluded.manifest""",
                    (source_digest, manifest),
                )
        return added

    def mark_installed(self, digest):
        with self.lock, self.conn:
            self.conn.execute("UPDATE fonts SET installed=1 WHERE sha256=?", (digest,))

    def reconcile(self, verified, installed, cancel):
        """Repair moved cache entries and flag missing/replaced files without deleting history."""
        with self.lock:
            rows = self.conn.execute("SELECT id,path,sha256,missing,installed FROM fonts").fetchall()
        changes = []
        for row in rows:
            if cancel.is_set():
                return
            path = Path(row["path"])
            digest = row["sha256"]
            if not path.is_file() and "ExtractedFonts" in path.parts:
                candidate = DATA_DIR / "ExtractedFonts" / path.parent.name / path.name
                try:
                    if candidate.is_file() and file_hash(candidate) == digest:
                        path = candidate
                except OSError:
                    pass
            missing = not path.is_file() or verified.get(path, digest) != digest
            if row["missing"] and not missing and path not in verified:
                try:
                    missing = file_hash(path) != digest
                except OSError:
                    missing = True
            state = row["installed"] if installed is None else digest in installed
            if (str(path), missing, state) != (row["path"], row["missing"], row["installed"]):
                changes.append((str(path), int(missing), int(state), row["id"]))
        if changes and not cancel.is_set():
            with self.lock, self.conn:
                self.conn.executemany("UPDATE fonts SET path=?,missing=?,installed=? WHERE id=?", changes)

    def close(self):
        with self.lock:
            self.conn.close()


def group_families(groups, stop=None):
    catalog = []
    for faces in groups:
        if stop is not None and stop.is_set():
            return []
        if not faces:
            continue
        catalog.append(
            dict(
                family=faces[0]["family"],
                faces=faces,
                count=len(faces),
                installed=sum(face["installed"] for face in faces),
                missing=sum(face["missing"] for face in faces),
                installable=sum(not f["missing"] and not f["installed"] for f in faces),
                favorite=any(f["favorite"] for f in faces),
                latest=max(f["added_at"] for f in faces),
            )
        )
    return catalog


def folder_catalog(catalog, matched):
    """Restrict styles as well as families. Include duplicates already in the library."""
    return group_families(
        [
            dict(face, source_path=matched[face["sha256"]], favorite=group["favorite"])
            for face in group["faces"]
            if face["sha256"] in matched
        ]
        for group in catalog
    )


def filter_catalog(catalog, query="", favorites=False, language="all", status="all", sort="name"):
    """Match all terms and the script on a single face, retaining family-wide totals."""
    terms = query.casefold().split()
    result = []
    for family in catalog:
        if favorites and not family["favorite"]:
            continue
        if status == "installed" and family["installed"] != family["count"]:
            continue
        if status == "partial" and not 0 < family["installed"] < family["count"]:
            continue
        if status == "available" and not family["installable"]:
            continue
        if status == "missing" and not family["missing"]:
            continue
        match = None
        for face in family["faces"]:
            if language != "all" and f'"{language}"' not in face["languages"]:
                continue
            if terms and not all(term in face["search"] for term in terms):
                continue
            match = face
            if not face["missing"]:
                break
        if match:
            result.append(
                dict(
                    family,
                    path=None if match["missing"] else match["path"],
                    preview_subfamily=match["subfamily"],
                    digest=match["sha256"],
                    languages=match["languages"],
                )
            )
    if sort in ("count", "latest"):
        result.sort(key=lambda family: family[sort], reverse=True)
    return result


def copy_verified(src, directory, stem, digest, *, created=None, cancel=None):
    """Copy via a temporary file. Never overwrite a different font with the same name."""
    suffix = src.suffix.lower()
    for length in (12, 24, 64):
        dest = directory / f"{safe_name(stem)[:90]}-{digest[:length]}{suffix}"
        if dest.exists():
            if file_hash(dest, cancel) == digest:
                return dest
            continue
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
            tmp = Path(temp.name)
        try:
            with src.open("rb") as source, tmp.open("wb") as writer:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    checkpoint(cancel)
                    writer.write(chunk)
            if file_hash(tmp, cancel) != digest:
                raise ValueError("קובץ הגופן השתנה בזמן ההעתקה")
            # On Windows rename is exclusive. Use a hard link for the same property on POSIX.
            if os.name == "nt":
                tmp.rename(dest)
            else:
                os.link(tmp, dest)
            if created is not None:
                created.append(dest)
            return dest
        finally:
            tmp.unlink(missing_ok=True)
    raise FileExistsError("כבר קיים קובץ אחר בשם זה")


def read_source(db, src, installed, digest, cancel=None):
    if src.suffix.lower() in {".ttc", ".otc"}:
        cached = db.cached_faces(digest, cancel)
        # None denotes a pre-manifest cache. An empty result denotes a failed integrity check.
        return cached or extract_collection_faces(
            src,
            digest,
            font_metadata(src, cancel),
            rebuild=cached is not None,
            cancel=cancel,
            cache_root=db.preview_dir,
        )
    old = db.lookup(digest)
    if old and old["languages"] != "[]":
        family, style, weight = old["family"], old["subfamily"], old["weight"]
        languages = json.loads(old["languages"])
    else:
        family, style, weight, languages, _ = font_metadata(src)[0]
    dest = src
    if not installed and db.preview_dir is None and not is_within_directory(src, LIBRARY_DIR):
        previous = Path(old["path"]) if old else None
        if (
            previous
            and previous.is_file()
            and is_within_directory(previous, LIBRARY_DIR)
            and file_hash(previous, cancel) == digest
        ):
            dest = previous
        else:
            dest = copy_verified(src, LIBRARY_DIR, f"{family} - {style}", digest, cancel=cancel)
    return [(family, style, weight, languages, 0, dest, digest)]


def scan_fonts(db, roots, cancel, progress, *, reconcile=False, include_installed=False):
    """Discover files incrementally and report bounded details for failed imports."""
    sources = {}
    verified = {}
    installed_digests = set()
    result = dict(found=0, imported=0, duplicates=0, skipped=0, errors=[], system_complete=False, matched={})
    system_ok = include_installed

    def error(path, exc):
        result["skipped"] += 1
        if len(result["errors"]) < 12:
            result["errors"].append(f"{path} — {exc}")

    def add(path, installed):
        if path.suffix.lower() in EXTENSIONS:
            sources[path] = installed or sources.get(path, False)

    def discover(root, installed):
        def failed(exc):
            nonlocal system_ok
            if installed:
                system_ok = False
            error(exc.filename, exc)

        if root.is_file():
            add(root, installed)
            return
        # os.walk materializes an entire directory before the first cancellation check.
        pending = [root]
        while pending and not cancel.is_set():
            directory = pending.pop()
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        if cancel.is_set():
                            return
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                if entry.name not in {"System Volume Information", "$RECYCLE.BIN", ".git"}:
                                    subdir = Path(entry.path)
                                    if subdir != DATA_DIR and not subdir.is_junction():
                                        pending.append(subdir)
                            elif entry.is_file() and entry.name.lower().endswith(tuple(EXTENSIONS)):
                                add(Path(entry.path), installed)
                        except OSError as exc:
                            failed(exc)
            except OSError as exc:
                failed(exc)

    for root in dict.fromkeys(roots):
        if cancel.is_set():
            break
        discover(Path(root), False)
    if include_installed and not cancel.is_set():
        folders, registered, registry_ok = windows_installed_font_locations(cancel)
        system_ok = system_ok and registry_ok and bool(folders)
        for folder in folders:
            if cancel.is_set():
                break
            discover(folder, True)
        for path in registered:
            add(path, True)

    total = result["found"] = len(sources)
    progress(0, max(total, 1), f"נמצאו {total:,} קבצים. מתחיל בדיקה…")
    last = time.monotonic()
    for i, (src, is_installed) in enumerate(sources.items(), 1):
        if cancel.is_set():
            break
        try:
            digest = file_hash(src, cancel)
            verified[src] = digest
            records = read_source(db, src, is_installed, digest, cancel)
            collection = src.suffix.lower() in {".ttc", ".otc"}
            added = db.store(records, src, is_installed, digest if collection else None)
            if not reconcile:
                result["matched"].update((record[-1], str(src)) for record in records)
            if is_installed:
                installed_digests.update(record[-1] for record in records)
            result["imported"] += added
            result["duplicates"] += len(records) - added
        except ScanCancelled:
            break
        except sqlite3.Error:
            raise
        except Exception as exc:
            if is_installed:
                system_ok = False
            error(src, exc)
        if i == total or time.monotonic() - last >= 0.08:
            progress(
                i,
                total,
                f"נבדקו {i:,} מתוך {total:,} קבצים  ·  נמצאו {result['imported'] + result['duplicates']:,} גופנים",
            )
            last = time.monotonic()
    if reconcile and not cancel.is_set():
        db.reconcile(verified, installed_digests if system_ok else None, cancel)
    result["cancelled"] = cancel.is_set()
    result["system_complete"] = bool(system_ok and not result["cancelled"])
    return result


def install_windows_font(face):
    """Register one verified file for the current user only, without replacing other registry entries."""
    import winreg
    from ctypes import windll

    src = Path(face["path"])
    digest = face["sha256"]
    if file_hash(src) != digest:
        raise ValueError("הקובץ השתנה מאז הסריקה. יש לסרוק מחדש.")
    target = Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "Windows" / "Fonts"
    target.mkdir(parents=True, exist_ok=True)
    base = f"{face['family']} ({face['subfamily']})"

    def activate(path):
        if not windll.gdi32.AddFontResourceW(str(path)):
            raise OSError("Windows לא הצליח להפעיל את המשקל")

    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, FONT_KEY, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE
    ) as key:
        for label in (base, f"{base} - {digest[:12]}"):
            try:
                existing, _ = winreg.QueryValueEx(key, label)
            except FileNotFoundError:
                break
            if isinstance(existing, str):
                previous = Path(os.path.expandvars(existing))
                if previous.is_file() and file_hash(previous) == digest:
                    activate(previous)
                    return
        else:
            raise ValueError("ערך הרישום כבר בשימוש")
        created = []
        dest = copy_verified(src, target, base, digest, created=created)
        registered = False
        try:
            winreg.SetValueEx(key, label, 0, winreg.REG_SZ, str(dest))
            registered = True
            activate(dest)
        except OSError:
            # Roll back only this attempt. Never unregister a pre-existing value or delete a reused font.
            if registered:
                current, _ = winreg.QueryValueEx(key, label)
                if current == str(dest):
                    winreg.DeleteValue(key, label)
            if created and dest.is_file() and file_hash(dest) == digest:
                dest.unlink(missing_ok=True)
            raise


def notify_font_change():
    from ctypes import windll

    # HWND_BROADCAST, WM_FONTCHANGE, SMTO_ABORTIFHUNG
    windll.user32.SendMessageTimeoutW(0xFFFF, 0x001D, 0, 0, 2, 1000, None)
