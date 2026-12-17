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
from collections import OrderedDict
from io import BytesIO
from pathlib import Path

from font_scripts import LANGUAGE_REVISION, font_languages

FONT_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
EXTENSIONS = {".ttf", ".otf", ".ttc", ".otc"}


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
        if path.parent == directory and not path.is_symlink():
            return True
        Path(path).resolve().relative_to(Path(directory).resolve())
        return True
    except (OSError, ValueError):
        return False


def font_version(font):
    """Preserve the manufacturer's digits (including trailing zeroes) from OpenType name ID 5."""
    try:
        value = " ".join((font["name"].getDebugName(5) or "").split())
        match = re.search(r"(?:^|\b)(?:version\s*|v\.?\s*)?(\d{1,8}(?:\.\d{1,8}){1,5})\b", value, re.I)
        if match:
            return match[1]
        if value and any(ch.isdigit() for ch in value) and set(value) - {" ", "."}:
            return re.sub(r"^version\s+", "", value, flags=re.I)[:80]
    except (KeyError, ValueError, UnicodeError):
        pass
    try:
        revision = float(font["head"].fontRevision)
        if revision > 0:
            return str(round(revision, 4))
    except (KeyError, ValueError, AttributeError):
        pass
    return ""


def version_key(value):
    """Compare dotted version components numerically, ignoring trailing zero components."""
    if not value or not re.fullmatch(r"\d{1,8}(?:\.\d{1,8}){0,5}", value):
        return ()
    parts = list(map(int, value.split(".")))
    while len(parts) > 1 and not parts[-1]:
        parts.pop()
    return tuple(parts)


def _font_face_metadata(font, path: Path, *, languages=True):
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
    # Keep equally weighted italic, narrow and variable designs distinct.
    os2 = font.get("OS/2")
    width = getattr(os2, "usWidthClass", 5)
    slant = getattr(os2, "fsSelection", 0) & 0x201
    axes = sorted(a.axisTag for a in font["fvar"].axes) if "fvar" in font else []
    variant = f"{width}/{slant}/" + ",".join(axes)
    return family, subfamily, weight, font_languages(font) if languages else [], font_version(font), variant


def font_metadata(path: Path, cancel=None, *, languages=True, data=None):
    """Own the stream even when a malformed file causes the fontTools constructor to fail."""
    from fontTools.ttLib import TTCollection, TTFont

    with BytesIO(data) if data is not None else path.open("rb") as stream:
        if path.suffix.lower() in {".ttc", ".otc"}:
            with TTCollection(stream, lazy=True) as collection:
                if not collection.fonts:
                    raise ValueError("אוסף הגופנים ריק")
                metadata = []
                for index, font in enumerate(collection.fonts):
                    checkpoint(cancel)
                    metadata.append((*_font_face_metadata(font, path, languages=languages), index))
                return metadata
        with TTFont(stream, lazy=True, recalcBBoxes=False, recalcTimestamp=False) as font:
            return [(*_font_face_metadata(font, path, languages=languages), 0)]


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
            for index, (family, subfamily, weight, languages, version, variant, face_index) in enumerate(
                faces
            ):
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
                    (
                        family,
                        subfamily,
                        weight,
                        languages,
                        version,
                        variant,
                        face_index,
                        dest,
                        file_hash(dest, cancel),
                    )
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
        # Temporary previews keep only bounded, in-memory metadata. No font bytes.
        self.preview_metadata = OrderedDict()
        self.preview_files = OrderedDict()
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
            if "language_revision" not in columns:
                self.conn.execute("ALTER TABLE fonts ADD COLUMN language_revision INTEGER NOT NULL DEFAULT 0")
            elif "languages" not in columns:
                self.conn.execute("UPDATE fonts SET language_revision=0")
            for field in ("file_modified", "file_created"):
                if field not in columns:
                    self.conn.execute(f"ALTER TABLE fonts ADD COLUMN {field} INTEGER")
            for field in ("version", "variant"):
                if field not in columns:
                    self.conn.execute(f"ALTER TABLE fonts ADD COLUMN {field} TEXT")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_fonts_family ON fonts(family COLLATE NOCASE)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_fonts_sha ON fonts(sha256)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_fonts_fav ON fonts(favorite)")
            self.conn.execute("""CREATE TABLE IF NOT EXISTS collection_cache (
                source_digest TEXT PRIMARY KEY, manifest TEXT NOT NULL)""")

            self.conn.execute("""CREATE TABLE IF NOT EXISTS system_fingerprints (
                path TEXT PRIMARY KEY, size INTEGER, modified INTEGER, created INTEGER, digest TEXT)""")

            self.conn.execute("""CREATE TABLE IF NOT EXISTS system_styles (
                path TEXT PRIMARY KEY, size INTEGER, modified INTEGER, created INTEGER, styles TEXT)""")

    def fill_metadata(self, stop=None, progress=None):
        """Read old catalogs once, in batches on the worker, without changing their font files."""
        with self.lock:
            rows = self.conn.execute(
                "SELECT path,sha256 FROM fonts WHERE (variant IS NULL OR language_revision < ?) AND missing=0",
                (LANGUAGE_REVISION,),
            ).fetchall()
        for i in range(0, len(rows), 64):
            if progress:
                progress(i, len(rows), f"מעדכן זיהוי שפות בספרייה · נבדקו {i:,} מתוך {len(rows):,} קבצים")
            changes = []
            for path, digest in rows[i : i + 64]:
                if stop and stop.is_set():
                    return
                try:
                    source = Path(path)
                    if not source.is_file() or file_hash(source, stop) != digest:
                        continue
                    _, _, _, tags, version, variant, _ = font_metadata(source, stop)[0]
                    changes.append((version, variant, json.dumps(tags), LANGUAGE_REVISION, digest))
                except ScanCancelled:
                    return
                except Exception:
                    # An unreadable legacy file must not prevent opening the rest of the library.
                    continue
            with self.lock, self.conn:
                self.conn.executemany(
                    "UPDATE fonts SET version=?, variant=?, languages=?, language_revision=? WHERE sha256=?",
                    changes,
                )

        if rows and progress:
            progress(len(rows), len(rows), "זיהוי השפות הסתיים. בודק אילו גופנים מותקנים…")

    def refresh_installations(self, stop, *, cache_db=None, progress=None):
        """Match installed versions by their actual hash, including other builds of a known style."""
        self.fill_metadata(stop, progress)
        cache_db = cache_db or self
        with self.lock:
            known = dict(self.conn.execute("SELECT sha256, installed FROM fonts"))
            if not known:
                return
            wanted = {
                style_identity(*r) for r in self.conn.execute("SELECT family,weight,variant FROM fonts")
            }
            manifests = dict(self.conn.execute("SELECT source_digest, manifest FROM collection_cache"))
        with cache_db.lock:
            styles = {row[0]: tuple(row[1:]) for row in cache_db.conn.execute("SELECT * FROM system_styles")}
            cache = {
                row[0]: tuple(row[1:]) for row in cache_db.conn.execute("SELECT * FROM system_fingerprints")
            }
            for row in cache_db.conn.execute(
                "SELECT path,size,file_modified,file_created,sha256 FROM fonts WHERE installed=1 AND missing=0 "
                "AND file_modified IS NOT NULL"
            ):
                cache.setdefault(row[0], tuple(row[1:]))
        folders, registered, complete = windows_installed_font_locations(stop, check_files=False)
        # Windows DirEntry already has the size and timestamps. Do not open every registered
        # path twice, especially when there are thousands of fonts in the system directory.
        remaining = set(registered)
        found, changes, style_changes = set(), [], []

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
                    stamp = (info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                    old = cache.get(str(path))
                    digest = old[3] if old and old[:3] == stamp else None
                    if digest in known:
                        found.add(digest)
                        continue
                    if collection and digest in manifests:
                        found.update(d for _, d in json.loads(manifests[digest]))
                        continue
                    # Sizes differ between versions. Cache just the names/style identities
                    # of unrelated Windows fonts, and only parse matching fonts in full.
                    cached = styles.get(str(path))
                    if cached and cached[:3] == stamp:
                        keys = json.loads(cached[3])
                    else:
                        try:
                            keys = [
                                style_identity(meta[0], meta[2], meta[5])
                                for meta in font_metadata(path, stop, languages=False)
                            ]
                        except ScanCancelled:
                            raise
                        except OSError:
                            raise
                        except Exception:
                            # An unrelated malformed system font is not a candidate.
                            continue
                        style_changes.append((str(path), *stamp, json.dumps(keys)))
                    if not any(tuple(key) in wanted for key in keys):
                        continue
                    if not digest:
                        digest = file_hash(path, stop)
                        changes.append((str(path), *stamp, digest))
                    if digest in known:
                        found.add(digest)
                    elif collection and digest in manifests:
                        found.update(d for _, d in json.loads(manifests[digest]))
                    else:
                        try:
                            records = read_source(self, path, True, digest, stop)
                        except ScanCancelled:
                            raise
                        except Exception:
                            complete = False
                            continue
                        matching = [r for r in records if style_identity(r[0], r[2], r[5]) in wanted]
                        if matching:
                            self.store(matching, path, True)
                            found.update(r[-1] for r in matching)
                except (OSError, TypeError, ValueError):
                    complete = False
            checkpoint(stop)
        except ScanCancelled:
            return
        with cache_db.lock, cache_db.conn:
            cache_db.conn.executemany("INSERT OR REPLACE INTO system_fingerprints VALUES(?,?,?,?,?)", changes)
            cache_db.conn.executemany("INSERT OR REPLACE INTO system_styles VALUES(?,?,?,?,?)", style_changes)
        with self.lock, self.conn:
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
        self.fill_metadata(stop)
        with self.lock:
            cursor = self.conn.execute("""
                SELECT family, subfamily, weight, languages, path, source_path, installed, missing,
                       favorite, added_at, sha256, version, variant FROM fonts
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
        registrations = user_registrations()
        for record in records:
            if stop is not None and stop.is_set():
                return []
            face = dict(record)
            face["managed"] = owned_registration(face, registrations) if face["installed"] else None
            face["version"] = face["version"] or ""
            face["search"] = " ".join(
                [face["family"], face["weight"], face["subfamily"], face["version"]]
            ).casefold()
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
                if (
                    not face
                    or face["variant"] is None
                    or not dest.is_file()
                    or file_hash(dest, cancel) != digest
                ):
                    return []
                if face["language_revision"] < LANGUAGE_REVISION:
                    tags = font_metadata(dest, cancel)[0][3]
                else:
                    tags = json.loads(face["languages"])
                result.append(
                    (
                        face["family"],
                        face["subfamily"],
                        face["weight"],
                        tags,
                        face["version"],
                        face["variant"],
                        index,
                        dest,
                        digest,
                    )
                )
        except (OSError, ValueError, TypeError):
            return []
        return result

    def unchanged_files(self):
        """Only current, verified, standalone faces can use the inexpensive stat check."""
        with self.lock:
            return {
                path: (size, modified, created, digest)
                for path, size, modified, created, digest in self.conn.execute(
                    "SELECT path,size,file_modified,file_created,sha256 FROM fonts "
                    "WHERE missing=0 AND file_modified IS NOT NULL AND variant IS NOT NULL AND language_revision=?",
                    (LANGUAGE_REVISION,),
                )
            }

    def store(self, records, src, installed, source_digest=None, *, source_stat=None):
        """Commit all faces of a file together. Prefer the portable copy on duplicates."""
        added = 0
        with self.lock, self.conn:
            for family, subfamily, weight, languages, version, variant, _, dest, digest in records:
                old = self.lookup(digest)
                info = source_stat if source_stat is not None and dest == src else dest.stat()
                stamp = (info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                if old:
                    replace = str(dest) != old["path"] and (
                        not installed or old["missing"] or not Path(old["path"]).is_file()
                    )
                    if (
                        replace
                        or old["missing"]
                        or (installed and not old["installed"])
                        or old["language_revision"] < LANGUAGE_REVISION
                        or old["variant"] is None
                        or (
                            str(dest) == old["path"]
                            and stamp != (old["size"], old["file_modified"], old["file_created"])
                        )
                    ):
                        path = str(dest) if replace else old["path"]
                        source = str(src) if replace else old["source_path"]
                        if path != str(dest):
                            stamp = (old["size"], old["file_modified"], old["file_created"])
                        self.conn.execute(
                            """
                            UPDATE fonts SET path=?,source_path=?,size=?,file_modified=?,file_created=?,missing=0,
                                installed=MAX(installed,?),languages=?,version=?,variant=?,language_revision=? WHERE id=?
                            """,
                            (
                                path,
                                source,
                                *stamp,
                                int(installed),
                                json.dumps(languages),
                                version,
                                variant,
                                LANGUAGE_REVISION,
                                old["id"],
                            ),
                        )
                    continue
                self.conn.execute(
                    """
                    INSERT INTO fonts(family,subfamily,weight,path,source_path,size,file_modified,file_created,sha256,added_at,languages,installed,version,variant,language_revision,favorite)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,COALESCE((SELECT MAX(favorite) FROM fonts WHERE family=? COLLATE NOCASE),0))
                """,
                    (
                        family,
                        subfamily,
                        weight,
                        str(dest),
                        str(src),
                        *stamp,
                        digest,
                        time.time(),
                        json.dumps(languages),
                        int(installed),
                        version,
                        variant,
                        LANGUAGE_REVISION,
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

    def mark_installed(self, digest, previous=None):
        with self.lock, self.conn:
            if previous:
                self.conn.execute("UPDATE fonts SET installed=0 WHERE sha256=?", (previous,))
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
            present = path in verified or path.is_file()
            if not present and "ExtractedFonts" in path.parts:
                candidate = DATA_DIR / "ExtractedFonts" / path.parent.name / path.name
                try:
                    if candidate.is_file() and file_hash(candidate) == digest:
                        path = candidate
                        present = True
                except OSError:
                    pass
            missing = not present or verified.get(path, digest) != digest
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


def style_identity(family, weight, variant):
    return (family.casefold(), " ".join(weight.casefold().split()), variant or "5/0/")


def style_entry(versions):
    """One selectable style, retaining exact file-level installation and availability."""
    versions = sorted(
        versions, key=lambda v: (version_key(v["version"]), v["installed"], v["sha256"]), reverse=True
    )
    active = [v for v in versions if v["installed"]]
    available = [v for v in versions if not v["missing"]]
    latest = next(iter(available), None)
    primary = next((v for v in active if not v["missing"]), latest or versions[0])
    update = None
    if latest and active and all(version_key(v["version"]) for v in active):
        if version_key(latest["version"]) > version_key(active[0]["version"]):
            update = latest
    return dict(
        primary,
        versions=versions,
        active=active,
        installed=int(bool(active)),
        missing=int(not available),
        latest_file=latest,
        update=update,
        multi=len(versions) > 1,
    )


def group_families(groups, stop=None):
    catalog = []
    for records in groups:
        if stop is not None and stop.is_set():
            return []
        if not records:
            continue
        buckets = {}
        for file in records:
            key = style_identity(file["family"], file["weight"], file["variant"])
            buckets.setdefault(key, []).append(file)
        faces = [style_entry(files) for files in buckets.values()]
        catalog.append(
            dict(
                family=faces[0]["family"],
                faces=faces,
                count=len(faces),
                installed=sum(f["installed"] for f in faces),
                missing=sum(f["missing"] for f in faces),
                installable=sum(not f["missing"] and not f["installed"] for f in faces),
                updates=sum(bool(f["update"]) for f in faces),
                favorite=any(f["favorite"] for f in records),
                latest=max(f["added_at"] for f in records),
            )
        )
    return catalog


def files_in(group):
    return (v for face in group["faces"] for v in face["versions"])


def folder_catalog(catalog, matched):
    """Search files in the folder, even if an installed version elsewhere is normally preferred."""
    return group_families(
        [
            dict(v, source_path=matched[v["sha256"]], favorite=group["favorite"])
            for v in files_in(group)
            if v["sha256"] in matched
        ]
        for group in catalog
    )


def match_version(face, terms, language):
    # In all languages, give the same Hebrew face priority as in the Hebrew filter.
    if not terms and language == "all" and (not face["multi"] or '"he"' in face["languages"]):
        return face
    ordered = sorted(face["versions"], key=lambda f: (f["missing"], not f["installed"]))
    first = None
    for file in ordered:
        if language != "all" and f'"{language}"' not in file["languages"]:
            continue
        if not all(term in file["search"] for term in terms):
            continue
        first = first or file
        if language != "all" or file["missing"]:
            return first
        if '"he"' in file["languages"]:
            return file
    return first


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
        if status == "updates" and not family["updates"]:
            continue
        if status == "missing" and not family["missing"]:
            continue
        match = None
        for face in family["faces"]:
            candidate = match_version(face, terms, language)
            if not candidate:
                continue
            preferred = not candidate["missing"] and (language != "all" or '"he"' in candidate["languages"])
            if preferred or match is None or (match["missing"] and not candidate["missing"]):
                match = candidate
                multiple = face["multi"]
            if preferred:
                break
        if match:
            result.append(
                dict(
                    family,
                    path=None if match["missing"] else match["path"],
                    preview_subfamily=match["subfamily"],
                    preview_version=match["version"],
                    multi=multiple,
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


def read_source(db, src, installed, digest, cancel=None, *, cache_db=None, data=None):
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
    cache = cache_db or db
    if old is None and cache is not db:
        old = cache.lookup(digest)
    if old and old["language_revision"] >= LANGUAGE_REVISION and old["variant"] is not None:
        family, style, weight = old["family"], old["subfamily"], old["weight"]
        languages = json.loads(old["languages"])
        version, variant = old["version"], old["variant"]
    else:
        metadata = cache.preview_metadata.get(digest)
        if metadata is None:
            metadata = font_metadata(src, data=data)[0]
            if db.preview_dir:
                cache.preview_metadata[digest] = metadata
                if len(cache.preview_metadata) > 8192:
                    cache.preview_metadata.popitem(last=False)
        family, style, weight, languages, version, variant, _ = metadata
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
    return [(family, style, weight, languages, version, variant, 0, dest, digest)]


def scan_fonts(db, roots, cancel, progress, *, reconcile=False, include_installed=False, cache_db=None):
    """Discover files incrementally and report bounded details for failed imports."""
    sources = {}
    verified = {}
    unchanged = db.unchanged_files() if reconcile else {}
    started_changes = db.conn.total_changes
    previews = (cache_db or db).preview_files if db.preview_dir else None
    installed_digests = set()
    result = dict(found=0, imported=0, duplicates=0, skipped=0, errors=[], system_complete=False, matched={})
    system_ok = include_installed

    def error(path, exc):
        result["skipped"] += 1
        if len(result["errors"]) < 12:
            result["errors"].append(f"{path} — {exc}")

    def add(path, installed, info=None):
        if path.suffix.lower() in EXTENSIONS:
            prev = sources.get(path)
            sources[path] = (installed or bool(prev and prev[0]), info or (prev and prev[1]))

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
                                add(Path(entry.path), installed, entry.stat() if os.name == "nt" else None)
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
    for i, (src, (is_installed, info)) in enumerate(sources.items(), 1):
        if cancel.is_set():
            break
        try:
            collection = src.suffix.lower() in {".ttc", ".otc"}
            cached = unchanged.get(str(src)) if not collection else None
            info = info or src.stat()
            stamp = (info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            if cached and cached[:3] == stamp:
                digest = cached[3]
                verified[src] = digest
                result["duplicates"] += 1
                if is_installed:
                    installed_digests.add(digest)
            else:
                data = None
                previous = previews.get(src) if previews is not None and not collection else None
                if previous and previous[:3] == stamp:
                    digest = previous[3]
                elif not collection and info.st_size <= 4 * 1024 * 1024:
                    # Read once for the fingerprint and the parser. Bound memory
                    # even if the file grows while the directory is being scanned.
                    with src.open("rb") as stream:
                        data = stream.read(info.st_size + 1)
                    if len(data) != info.st_size:
                        raise ValueError("קובץ הגופן השתנה בזמן הסריקה")
                    digest = hashlib.sha256(data).hexdigest()
                    checkpoint(cancel)
                else:
                    digest = file_hash(src, cancel)
                # Even a replacement that cannot be parsed invalidates the old digest.
                verified[src] = digest
                records = read_source(db, src, is_installed, digest, cancel, cache_db=cache_db, data=data)
                data = None
                if previews is not None and not collection:
                    previews[src] = (*stamp, digest)
                    previews.move_to_end(src)
                    if len(previews) > 8192:
                        previews.popitem(last=False)
                added = db.store(records, src, is_installed, digest if collection else None, source_stat=info)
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
    result["changed"] = db.conn.total_changes != started_changes
    return result


def owned_registration(face, registrations):
    """Recognize only this app's digest-named copies in the current user's Fonts folder."""
    base = f"{face['family']} ({face['subfamily']})"
    digest = face["sha256"]
    for label in (base, f"{base} - {digest[:12]}"):
        path = registrations.get(label)
        if (
            path
            and path.suffix.lower() in {".ttf", ".otf"}
            and any(path.stem == f"{safe_name(base)[:90]}-{digest[:length]}" for length in (12, 24, 64))
        ):
            return label
    return None


def user_registrations():
    if os.name != "nt":
        return {}
    import winreg

    target = Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "Windows" / "Fonts"
    result = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, FONT_KEY) as key:
            for i in range(winreg.QueryInfoKey(key)[1]):
                name, value, kind = winreg.EnumValue(key, i)
                if kind == winreg.REG_SZ and value and Path(value).parent == target:
                    result[name] = Path(value)
    except OSError:
        return {}
    return result


def update_windows_font(old, new):
    """Switch a single managed registration. Keep the old font file for later use."""
    import winreg
    from ctypes import windll

    same_style = style_identity(old["family"], old["weight"], old["variant"]) == style_identity(
        new["family"], new["weight"], new["variant"]
    )
    if (
        not same_style
        or not version_key(old["version"])
        or version_key(new["version"]) <= version_key(old["version"])
    ):
        raise ValueError("גרסת העדכון אינה תואמת לסגנון המותקן")
    registrations = user_registrations()
    label = owned_registration(old, registrations)
    if not label or label != old.get("managed"):
        raise ValueError("אפשר לעדכן רק גופן שהותקן למשתמש הנוכחי דרך Font Studio")
    previous = registrations[label]
    src = Path(new["path"])
    if file_hash(previous) != old["sha256"] or file_hash(src) != new["sha256"]:
        raise ValueError("הקובץ השתנה. יש לרענן את הספרייה.")
    base = f"{old['family']} ({old['subfamily']})"
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, FONT_KEY, 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
    ) as key:
        dest = copy_verified(src, previous.parent, base, new["sha256"])
        if winreg.QueryValueEx(key, label)[0] != str(previous):
            raise ValueError("הרישום השתנה. יש לרענן את הספרייה.")
        gdi = windll.gdi32
        if not gdi.RemoveFontResourceW(str(previous)):
            raise OSError("לא ניתן לשחרר את הגרסה המותקנת. סגרו יישומים שמשתמשים בגופן ונסו שוב.")
        activated = False
        try:
            if not gdi.AddFontResourceW(str(dest)):
                raise OSError("Windows לא הצליח להפעיל את הגרסה החדשה")
            activated = True
            winreg.SetValueEx(key, label, 0, winreg.REG_SZ, str(dest))
        except OSError:
            if activated:
                gdi.RemoveFontResourceW(str(dest))
            if not gdi.AddFontResourceW(str(previous)):
                raise OSError("הרישום הישן נשמר. יש להיכנס מחדש ל־Windows כדי להפעיל אותו.")
            raise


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
