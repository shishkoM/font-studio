"""Font Studio • Hebrew RTL desktop font manager."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import traceback
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel,
    QEasingCurve,
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QPoint,
    QRect,
    QRunnable,
    QSignalBlocker,
    QSize,
    Qt,
    QTemporaryFile,
    QThreadPool,
    QTimer,
    QUrl,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QIcon,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QPolygon,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from folder_picker import FolderPicker
from font_library import (
    CONFIG_PATH,
    EXTENSIONS,
    LIBRARY_DIR,
    ROOT,
    Database,
    ScanCancelled,
    files_in,
    filter_catalog,
    folder_catalog,
    install_windows_font,
    notify_font_change,
    scan_fonts,
    update_windows_font,
    version_key,
)
from font_preview import Sample, canvas, preview_bytes, raster
from font_scripts import preview_encoding
from font_updater import download_update, fetch_update, installed_build, launch_update, update_channel

APP_NAME = "Font Studio"
APP_TITLE = APP_NAME
if getattr(sys, "frozen", False):
    try:
        build = (Path(sys._MEIPASS) / "assets" / "fontstudio-build.txt").read_text(encoding="ascii").strip()
        if build.isdecimal():
            APP_TITLE += f" · בנייה {build}"
    except (OSError, UnicodeError):
        pass
SAMPLE_SENTENCE = "דג סקרן שט לו בים זך אך לפתע פגש חבורה נחמדה שצצה כך"
SAMPLE_ALPHABET = "אבגדהוזחטיכלמנסעפצקרשת"
LANGUAGE_LABELS = [
    ("all", "כל השפות"),
    ("he", "עברית"),
    ("en", "אנגלית / לטינית"),
    ("ar", "ערבית"),
    ("ru", "קירילית"),
    ("el", "יוונית"),
    ("zh", "סינית"),
    ("ja", "יפנית"),
    ("ko", "קוריאנית"),
]
LANGUAGE_SAMPLES = {
    "he": SAMPLE_SENTENCE,
    "en": "The quick brown fox jumps over the lazy dog",
    "ar": "نص عربي لتجربة شكل الخط ووضوح الحروف",
    "ru": "Съешь же ещё этих мягких французских булок",
    "el": "Ταχίστη αλώπηξ βαφής ψημένη γη",
    "zh": "天地玄黃 宇宙洪荒",
    "ja": "いろはにほへと ちりぬるを",
    "ko": "키스의 고유조건은 입술끼리 만나야 하고 특별한 기술은 필요치 않다",
}

DEFAULT_SETTINGS = {
    "preview_size": 28,
    "sample_mode": "משפט",
    "preview_text": "",
    "theme": "בהירה",
    "preview_color": "#222843",
    "dark_preview_color": "#f3f4ff",
    "last_scan_done": False,
    "last_system_scan": 0,
    "language": "he",
    "last_folder": "",
    "sidebar": True,
}


def load_settings():
    settings = DEFAULT_SETTINGS.copy()
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return settings
        for key, default in settings.items():
            # A language filter applies to this session, just like the search query.
            if key == "language":
                continue
            value = data.get(key)
            if type(value) is type(default) or (key == "last_system_scan" and isinstance(value, float)):
                settings[key] = value
        settings["preview_size"] = max(14, min(settings["preview_size"], 64))
        for key in ("preview_color", "dark_preview_color"):
            color = QColor(settings[key])
            settings[key] = color.name() if color.isValid() else DEFAULT_SETTINGS[key]
    except (OSError, ValueError):
        pass
    return settings


def save_settings(settings):
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CONFIG_PATH)


class WorkerSignals(QObject):
    progress = Signal(int, int, str)
    done = Signal(object)
    error = Signal(str)


class Worker(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.signals = WorkerSignals()

    def run(self):
        try:
            self.signals.done.emit(self.fn(self.signals.progress.emit))
        except Exception:
            self.signals.error.emit(traceback.format_exc())


class UpdateSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)


class UpdateCheckWorker(QRunnable):
    def __init__(self, build):
        super().__init__()
        self.signals = UpdateSignals()
        self.build = build

    def run(self):
        try:
            self.signals.finished.emit(fetch_update(self.build))
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class UpdateDownloadWorker(QRunnable):
    def __init__(self, info, target_dir):
        super().__init__()
        self.signals = UpdateSignals()
        self.info = info
        self.target_dir = target_dir

    def run(self):
        try:
            self.signals.finished.emit(download_update(self.info, self.target_dir))
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class FontListModel(QAbstractListModel):
    FamilyRole = Qt.ItemDataRole.UserRole + 1

    def __init__(self):
        super().__init__()
        self.items = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.items):
            return None
        item = self.items[index.row()]
        if role == self.FamilyRole:
            return item
        if role == Qt.ItemDataRole.DisplayRole:
            return item.get("weight", item["family"])
        if role == Qt.ItemDataRole.AccessibleDescriptionRole:
            if "subfamily" in item:
                if item["multi"]:
                    return version_status(item)
                return "מותקן" if item["installed"] else "חסר" if item["missing"] else "זמין להתקנה"
            return f"{item['preview_subfamily']} · {status_text(item)} · {version_summary(item)}"

    def replace(self, items):
        self.beginResetModel()
        self.items = items
        self.endResetModel()


def status_text(row):
    count, installed, missing = row["count"], row["installed"], row["missing"]
    if installed == count:
        status = "מותקן"
    elif installed:
        status = f"הותקנו {installed} מתוך {count}"
    else:
        status = "לא מותקן"
    if missing == count:
        return "אין קבצים זמינים"
    return status + (f" · חסרים {missing}" if missing else "")


def version_name(file):
    return file["version"] or "לא ידועה"


def version_status(style):
    if style["active"]:
        versions = list(dict.fromkeys(version_name(v) for v in style["active"]))
        text = ("מותקנת גרסה " if len(versions) == 1 else "מותקנות גרסאות ") + ", ".join(versions)
        if style["update"]:
            text += "   ·   זמינה " + version_name(style["update"])
        return text
    if style["missing"]:
        return "הקובץ לא נמצא"
    return "לא מותקן   ·   גרסה " + version_name(style["latest_file"])


def version_summary(row):
    styles = row.get("whole", row)["faces"]
    installed = {version_name(v) for f in styles for v in f["active"]}
    if len(installed) > 1:
        count = sum(bool(f["active"]) for f in styles)
        return f"{count} מתוך {len(styles)} מותקנים · כמה גרסאות"
    if installed:
        current = next(iter(installed))
        if any(not f["active"] for f in styles):
            count = sum(bool(f["active"]) for f in styles)
            return f"מותקנת {current} ב־{count} מתוך {len(styles)}"
        updates = {version_name(f["update"]) for f in styles if f["update"]}
        return f"מותקנת {current}" + (f"   ·   זמינה {next(iter(updates))}" if len(updates) == 1 else "")
    latest = {version_name(f["latest_file"]) for f in styles if f["latest_file"]}
    if len(latest) == 1:
        return "גרסה " + next(iter(latest))
    return "כמה גרסאות" if latest else "חסרים קבצים"


def can_upgrade(style):
    active = style["active"]
    return bool(style["update"] and len(active) == 1 and active[0]["managed"])


def action_target(row):
    """Open a family action on a style the user can actually install or update."""
    group = row.get("whole", row)
    if group["installable"]:
        choices = [f for f in group["faces"] if not f["installed"] and not f["missing"]]
    else:
        choices = [f for f in group["faces"] if can_upgrade(f)] or [f for f in group["faces"] if f["update"]]
    if not choices or any(v["sha256"] == row["digest"] for f in choices for v in f["versions"]):
        return row
    return dict(row, digest=choices[0]["sha256"])


def populate_versions(combo, style, digest):
    selected = -1
    available = [version_key(f["version"]) for f in style["versions"] if not f["missing"]]
    unique_latest = len(available) > 1 and all(available) and available[0] > available[1]
    with QSignalBlocker(combo):
        combo.clear()
        seen = set()
        for file in style["versions"]:
            name = version_name(file)
            status = (
                "מותקנת"
                if file["installed"]
                else "הקובץ לא נמצא"
                if file["missing"]
                else (
                    "החדשה ביותר"
                    if style["latest_file"]
                    and file["sha256"] == style["latest_file"]["sha256"]
                    and unique_latest
                    else "זמינה"
                )
            )
            item = f"גרסה {name}   ·   {status}"
            label = item if item not in seen else item + f"   ·   קובץ {combo.count() + 1}"
            seen.add(item)
            combo.addItem(label, dict(file, multi=style["multi"]))
            i = combo.count() - 1
            combo.setItemData(i, file["path"], Qt.ToolTipRole)
            if file["missing"]:
                combo.model().item(i).setEnabled(False)
            if not file["missing"] and file["sha256"] == digest:
                selected = i
        combo.setCurrentIndex(
            selected
            if selected >= 0
            else next((i for i, v in enumerate(style["versions"]) if not v["missing"]), 0)
        )
    combo.setEnabled(any(not file["missing"] for file in style["versions"]))


class PreviewFonts:
    """Share bounded Qt font registrations for dialogs and complex text."""

    MAX_FONTS = 16
    MAX_BYTES = 16 * 1024 * 1024

    def __init__(self):
        self.cache = OrderedDict()
        self.cached_bytes = 0

    def get(self, face, size, *, prepared=None):
        path = face.get("path")
        if not path:
            return None
        encoding = preview_encoding(face.get("languages", ""))
        alias = face.get("multi") or encoding
        key = (path, encoding) if alias else path
        if key in self.cache:
            self.cache.move_to_end(key)
        else:
            # Registering a file path lets Qt keep a Windows file mapping open
            # even after unregistering the font. Close the file before previewing.
            try:
                data = prepared if prepared is not None else Path(path).read_bytes()
            except OSError:
                return None
            while self.cache and (
                len(self.cache) >= self.MAX_FONTS or self.cached_bytes + len(data) > self.MAX_BYTES
            ):
                self._evict_oldest()
            if alias and prepared is None:
                try:
                    data = preview_bytes(data, face.get("digest") or face["sha256"], encoding=encoding)
                except Exception:
                    return None
            private_file = None
            if os.name == "nt" and alias:
                # Qt can reuse an in-memory font ID after eviction, returning
                # the previous file's cmap under a newly registered family.
                # Give each remapped or versioned dialog face a unique, short-
                # lived copy. Never hand Qt the path to the user's source.
                suffix = "otf" if data[:4] == b"OTTO" else "ttf"
                private_file = QTemporaryFile(
                    str(Path(tempfile.gettempdir()) / f"FontStudio-XXXXXX.{suffix}")
                )
                if not private_file.open() or private_file.write(data) != len(data):
                    return None
                private_file.close()
                fid = QFontDatabase.addApplicationFont(private_file.fileName())
            else:
                fid = QFontDatabase.addApplicationFontFromData(data)
            names = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
            used = len(data) if fid >= 0 else 0
            self.cache[key] = (fid, names, used, private_file)
            self.cached_bytes += used
        _, names, _, _ = self.cache[key]
        if not names:
            return None
        family = next((n for n in names if n.casefold() == face["family"].casefold()), names[0])
        font = QFont(family, size)
        font.setStyleName(face.get("preview_subfamily") or face.get("subfamily", ""))
        return font

    def _evict_oldest(self):
        _, (fid, _, used, private_file) = self.cache.popitem(last=False)
        if fid >= 0:
            QFontDatabase.removeApplicationFont(fid)
        if private_file is not None:
            private_file.remove()
        self.cached_bytes -= used

    def clear(self):
        while self.cache:
            self._evict_oldest()


def sorted_faces(row):
    def key(face):
        number = face["weight"].rpartition("(")[-1].rstrip(")")
        return (
            int(number) if number.isdecimal() else 400,
            face["subfamily"].casefold() not in ("regular", "normal", "book"),
            face["subfamily"].casefold(),
        )

    return sorted(row["faces"], key=key)


def preview_sample(owner, p, box, face, size):
    font = owner.fonts.get(face, size) if not face.get("missing") or "digest" in face else None
    if not font:
        return False
    paint_sample(p, box, font, owner.sample_text(face), owner.preview_color())
    return True


def paint_sample(p, box, font, sample, color):
    rtl = any("\u0590" <= ch <= "\u08ff" for ch in sample)
    p.setFont(font)
    p.setPen(QColor(color))
    p.drawText(
        box,
        Qt.AlignVCenter
        | Qt.AlignRight
        | Qt.AlignAbsolute
        | Qt.TextSingleLine
        | (Qt.TextForceRightToLeft if rtl else Qt.TextForceLeftToRight),
        QFontMetrics(font).elidedText(sample, Qt.ElideRight, box.width()),
    )


def glyph(p, name, box, color, filled=False):
    """Draw scalable monochrome controls without depending on a symbol font."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(box.x(), box.y())
    p.scale(box.width() / 24, box.height() / 24)
    p.setPen(QPen(QColor(color), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(QColor(color) if filled else Qt.NoBrush)

    def line(*points):
        p.drawPolyline(QPolygon([QPoint(*xy) for xy in points]))

    if name == "star":
        p.drawPolygon(
            QPolygon(
                [
                    QPoint(*pt)
                    for pt in [
                        (12, 2),
                        (15, 9),
                        (22, 10),
                        (17, 15),
                        (18, 22),
                        (12, 18),
                        (6, 22),
                        (7, 15),
                        (2, 10),
                        (9, 9),
                    ]
                ]
            )
        )
    elif name == "all":
        for x in (3, 14):
            for y in (3, 14):
                p.drawRoundedRect(QRect(x, y, 7, 7), 1, 1)
    elif name in ("check", "partial", "alert"):
        p.drawEllipse(QRect(2, 2, 20, 20))
        if name == "partial":
            p.setBrush(QColor(color))
            p.drawPie(QRect(5, 5, 14, 14), 90 * 16, 180 * 16)
        elif name == "check":
            line((7, 12), (11, 16), (17, 9))
        else:
            p.drawLine(12, 7, 12, 13)
            p.drawPoint(12, 17)
    elif name == "down":
        line((12, 3), (12, 15))
        line((7, 10), (12, 15), (17, 10))
        line((3, 16), (3, 20), (21, 20), (21, 16))
    elif name == "folder":
        line((2, 19), (2, 5), (9, 5), (11, 7), (20, 7), (20, 10))
        line((2, 19), (5, 10), (22, 10), (19, 19), (2, 19))
    elif name == "plus":
        p.drawLine(4, 12, 20, 12)
        p.drawLine(12, 4, 12, 20)
    elif name == "refresh":
        p.drawArc(QRect(4, 4, 16, 16), 165 * 16, -290 * 16)
        line((3, 5), (3, 11), (9, 11))
    elif name == "theme":
        path = QPainterPath()
        path.moveTo(20, 15)
        path.cubicTo(12, 18, 6, 10, 10, 3)
        path.cubicTo(-3, 7, 6, 29, 20, 15)
        p.drawPath(path)
    elif name == "search":
        p.drawEllipse(QRect(3, 3, 14, 14))
        p.drawLine(15, 15, 21, 21)
    elif name == "chevron":
        line((15, 6), (9, 12), (15, 18))
    elif name == "menu":
        p.drawRoundedRect(QRect(2, 4, 20, 16), 2, 2)
        p.drawLine(15, 4, 15, 20)
    p.restore()


def symbol(name, color):
    pix = QPixmap(50, 40)
    pix.fill(Qt.transparent)
    with QPainter(pix) as painter:
        glyph(painter, name, QRect(10, 0, 40, 40), color)
    pix.setDevicePixelRatio(2)
    return QIcon(pix)


class FamilyDelegate(QStyledItemDelegate):
    """Keep metadata on one line so the sample gets the full width of the list."""

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner

        self.headers = OrderedDict()
        self.header_bytes = 0
        owner.model.modelReset.connect(self.reset_headers)

    def reset_headers(self):
        self.headers.clear()
        self.header_bytes = 0

    def sizeHint(self, option, index):
        px = self.owner.preview_slider.value() * self.owner.logicalDpiY() / 72
        return QSize(1, max(102, int(px * 1.55) + 55))

    @staticmethod
    def areas(rect):
        y = rect.y() + 10
        left = rect.left() + 16
        right = rect.right() - 16
        compact = rect.width() < 565
        install = 94 if compact else 104
        styles = left + (193 if compact else 218)
        meta = styles + (100 if compact else 120)
        return {
            "install": QRect(left, y, install, 30),
            "try": QRect(left + install + 2, y, 61 if compact else 66, 30),
            "favorite": QRect(styles - 34, y, 32, 30),
            "styles": QRect(styles, y, meta - styles - 4, 30),
            "meta": QRect(meta, y, right - meta - 36, 30),
            "check": QRect(right - 28, y, 32, 30),
            "preview": QRect(left, y + 32, right - left - 34, rect.height() - 50),
        }

    def paint(self, painter, option, index):
        row = index.data(FontListModel.FamilyRole)
        if row:
            painter.save()
            try:
                self.draw_row(painter, option, row)
            finally:
                painter.restore()

    def draw_row(self, p, option, row):
        c = self.owner.colors
        rect = option.rect
        a = self.areas(rect)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        p.setClipRect(rect)
        p.fillRect(rect, QColor(c["tint"] if selected else c["hover"] if hovered else c["card"]))
        p.fillRect(rect.left() + 16, rect.bottom(), rect.width() - 32, 1, QColor(c["line"]))
        if selected:
            p.fillRect(rect.right() - 2, rect.top(), 3, rect.height(), QColor(c["accent"]))
        # Text metrics, icons and version summaries are identical while a
        # row moves. Cache just the transparent header, not full-window bitmaps.
        pointer = self.owner.list.pointer
        action = next((name for name, area in a.items() if hovered and area.contains(pointer)), None)
        scale = self.owner.list.devicePixelRatioF()
        key = (row["digest"], rect.width(), scale, selected, action, c["bg"])
        if key not in self.headers:
            header = QPixmap(round(rect.width() * scale), round(42 * scale))
            header.setDevicePixelRatio(scale)
            header.fill(Qt.transparent)
            hp = QPainter(header)
            try:
                self.draw_header(hp, rect.width(), row, selected, action)
            finally:
                hp.end()
            self.headers[key] = header
            self.header_bytes += header.width() * header.height() * 4
            while len(self.headers) > 1 and self.header_bytes > 4 * 1024 * 1024:
                _, old = self.headers.popitem(last=False)
                self.header_bytes -= old.width() * old.height() * 4
        else:
            self.headers.move_to_end(key)
        p.drawPixmap(rect.topLeft(), self.headers[key])
        if not self.owner.list.samples.draw(p, a["preview"], row):
            p.setPen(QColor(c["warn"]))
            p.drawText(
                a["preview"],
                Qt.AlignVCenter | Qt.AlignRight | Qt.AlignAbsolute,
                "קובץ הגופן לא נמצא במיקום השמור" if not row["path"] else "לא ניתן להציג את הגופן",
            )

    def draw_header(self, p, width, row, selected, action):
        c = self.owner.colors
        a = self.areas(QRect(0, 0, width, 42))
        p.setRenderHint(QPainter.Antialiasing)

        def label(box, text, size, color, bold=False, center=False):
            font = QFont(self.owner.font())
            font.setPixelSize(size)
            font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
            p.setFont(font)
            p.setPen(QColor(color))
            align = Qt.AlignCenter if center else Qt.AlignVCenter | Qt.AlignRight | Qt.AlignAbsolute
            p.drawText(box, align, QFontMetrics(font).elidedText(text, Qt.ElideRight, box.width()))

        def hot(name):
            return action == name

        def chip(box, color):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(color))
            p.drawRoundedRect(box, 7, 7)

        check = a["check"].adjusted(7, 6, -7, -6)
        p.setPen(QPen(QColor(c["accent"] if selected or hot("check") else c["edge"]), 1.4))
        p.setBrush(QColor(c["accent"] if selected else c["card"]))
        p.drawRoundedRect(check, 5, 5)
        if selected:
            p.setPen(QPen(QColor(c["on_accent"]), 1.8, Qt.SolidLine, Qt.RoundCap))
            x, y = check.left(), check.top()
            p.drawLine(x + 4, y + 9, x + 8, y + 13)
            p.drawLine(x + 8, y + 13, x + 14, y + 5)

        meta = a["meta"]
        summary = version_summary(row)
        family_width = QFontMetrics(self.owner.font()).horizontalAdvance(row["family"])
        budget = min(245, meta.width() - max(146, int(family_width * 1.5) + 18))
        if budget >= 180:
            label(QRect(meta.x(), meta.y(), budget, meta.height()), summary, 13, c["sub"], False, True)
            meta = meta.adjusted(budget + 8, 0, 0, 0)
        else:
            # Keep the version visible on small screens even with the sidebar open.
            label(QRect(meta.x(), meta.y() + 16, meta.width(), 17), summary, 12, c["sub"])
            meta = meta.translated(0, -9)
        label(meta, row["family"], 16, c["ink"], True)
        count = row["count"]
        styles = "סגנון אחד" if count == 1 else f"{count} סגנונות"
        if hot("styles"):
            chip(a["styles"], c["tint"])
        label(
            a["styles"].adjusted(10, 0, 0, 0),
            styles,
            13,
            c["accent"] if hot("styles") else c["sub"],
            True,
            True,
        )
        glyph(p, "chevron", QRect(a["styles"].x() + 7, a["styles"].y() + 8, 14, 14), c["sub"])
        label(a["try"], "התנסות", 13, c["accent"] if hot("try") else c["sub"], True, True)
        if not self.owner.preview_dir:
            favorite = row["favorite"]
            glyph(
                p,
                "star",
                a["favorite"].adjusted(6, 5, -6, -5),
                c["gold"] if favorite or hot("favorite") else c["sub"],
                favorite,
            )
        group = row.get("whole", row)
        box = a["install"]
        if self.owner.status.currentData() == "missing" and group["missing"]:
            chip(box, c["action"])
            label(box, "פרטי הקובץ", 13, c["accent"], True, True)
        elif group["updates"] and not group["installable"] and not self.owner.preview_dir:
            chip(box, c["action"])
            managed = any(can_upgrade(f) for f in group["faces"])
            label(box, "עדכון" if managed else "גרסה חדשה", 13, c["accent"], True, True)
        elif group["installed"] == group["count"]:
            glyph(p, "check", box.adjusted(box.width() - 33, 6, -15, -6), c["success"])
            label(box.adjusted(0, 0, -16, 0), "מותקן", 13, c["success"], True, True)
        elif group["installable"] and not self.owner.preview_dir:
            active = hot("install")
            chip(box, c["accent"] if active else c["action"])
            color = c["on_accent"] if active else c["accent"]
            text = f"התקנה ({group['installable']})" if group["installed"] else "התקנה"
            if group["installed"]:
                label(box, text, 13, color, True, True)
            else:
                glyph(p, "down", box.adjusted(box.width() - 34, 6, -16, -6), color)
                label(box.adjusted(0, 0, -16, 0), text, 13, color, True, True)
        else:
            label(
                box,
                "קובץ לא נמצא" if group["missing"] else status_text(group),
                12,
                c["warn"] if group["missing"] else c["sub"],
                False,
                True,
            )


class SampleQueue(QObject):
    """One job at a time, visible first. Scrolling replaces the waiting list."""

    MAX_BYTES = 12 * 1024 * 1024
    MAX_ITEMS = 80

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.owner = view.owner
        self.images = OrderedDict()
        self.bytes = 0
        self.running = None
        self.pending = []
        self.wanted = {}
        self.stopped = False
        self.timer = QTimer(self, singleShot=True, interval=0)
        self.timer.timeout.connect(self.plan)
        self.previous_top = 0
        view.verticalScrollBar().valueChanged.connect(self.schedule)
        view.model().modelReset.connect(self.reset)

    def reset(self):
        self.pending.clear()
        self.wanted.clear()
        self.schedule()

    def schedule(self, *args):
        if not self.stopped and not self.timer.isActive():
            self.timer.start()

    def key(self, row, box):
        size = round(self.owner.preview_slider.value() * self.view.logicalDpiY() / 72)
        return Sample(
            row["path"],
            row["digest"],
            preview_encoding(row["languages"]),
            row["multi"],
            self.owner.sample_text(row),
            self.owner.preview_color(),
            size,
            box.width(),
            box.height(),
            self.view.devicePixelRatioF(),
        )

    def draw(self, painter, box, row):
        if not row["path"]:
            return False
        key = self.key(row, box)
        if key not in self.images:
            if key not in self.wanted:
                self.schedule()
            return True
        self.images.move_to_end(key)
        image = self.images[key]
        if image is None:
            return False
        painter.drawImage(box.topLeft(), image)
        return True

    def plan(self):
        view = self.view
        self.pending.clear()
        self.wanted.clear()
        if self.stopped or not view.isVisible() or not self.owner.model.items:
            return
        viewport = view.viewport()
        top = view.indexAt(QPoint(viewport.width() // 2, 1))
        if not top.isValid():
            return
        rect = view.visualRect(top)
        box = FamilyDelegate.areas(rect)["preview"]
        if rect.height() <= 0 or box.isEmpty():
            return
        first = top.row()
        count = len(self.owner.model.items)
        end = min(count, first + (viewport.height() - rect.y() + rect.height() - 1) // rect.height())
        after = range(end, min(count, end + 5))
        before = range(first - 1, max(-1, first - 6), -1)
        ahead, behind = (after, before) if first >= self.previous_top else (before, after)
        self.previous_top = first
        scale = view.devicePixelRatioF()
        cost = max(1, round(box.width() * scale) * round(box.height() * scale) * 4)
        # At very high DPI do not let prefetch evict a still-visible line.
        self.budget = max(self.MAX_BYTES, (end - first) * cost)
        room = max(0, self.budget // cost - (end - first))
        order = [*range(first, end), *[*ahead, *behind][:room]]
        for i in order:
            row = self.owner.model.items[i]
            if not row["path"]:
                continue
            key = self.key(row, box)
            if key in self.images:
                if first <= i < end:
                    self.images.move_to_end(key)
                continue
            self.wanted[key] = i
            if key != self.running:
                self.pending.append(key)
        self.start_next()

    def start_next(self):
        if self.stopped or self.running is not None or not self.pending or self.timer.isActive():
            return
        key = self.running = self.pending.pop(0)
        worker = Worker(lambda progress: raster(key))
        worker.signals.done.connect(self.ready, Qt.QueuedConnection)
        self.owner.pool.start(worker)

    def ready(self, result):
        key = self.running
        self.running = None
        if self.stopped:
            return
        index = self.wanted.pop(key, None)
        if index is not None and index < len(self.owner.model.items):
            row = self.owner.model.items[index]
            rect = self.view.visualRect(self.owner.model.index(index))
            box = FamilyDelegate.areas(rect)["preview"]
            if self.key(row, box) == key:
                image = self.shaped(row, key, result) if isinstance(result, bytes) else result
                used = image.sizeInBytes() if image is not None else 0
                while self.images and (len(self.images) >= self.MAX_ITEMS or self.bytes + used > self.budget):
                    _, old = self.images.popitem(last=False)
                    if old is not None:
                        self.bytes -= old.sizeInBytes()
                self.images[key] = image
                self.bytes += used
                if box.intersects(self.view.viewport().rect()):
                    self.view.viewport().update(box)
        self.start_next()

    def shaped(self, row, key, data):
        font = self.owner.fonts.get(row, self.owner.preview_slider.value(), prepared=data)
        if not font:
            return None
        image = canvas(key)
        image.setDevicePixelRatio(key.scale)
        font.setPixelSize(key.pixels)
        p = QPainter(image)
        try:
            paint_sample(p, QRect(0, 0, key.width, key.height), font, key.text, key.color)
        finally:
            p.end()
        return image

    def clear(self):
        self.timer.stop()
        self.images.clear()
        self.bytes = 0
        self.pending.clear()
        self.wanted.clear()

    def shutdown(self):
        self.stopped = True
        self.clear()


class FamilyList(QListView):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.pointer = self.viewport().rect().topLeft()
        self.pressed_action = None
        self.hover_action = None
        self.setModel(owner.model)
        self.setItemDelegate(FamilyDelegate(owner))
        self.setUniformItemSizes(True)
        self.setMouseTracking(True)
        self.setSelectionMode(QListView.ExtendedSelection)
        self.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(owner.context_menu)
        self.selectionModel().selectionChanged.connect(owner.on_selection)
        self.setObjectName("fontList")
        self.samples = SampleQueue(self)
        self.wheel = QVariantAnimation(self)
        self.wheel.setDuration(122)
        self.wheel.setEasingCurve(QEasingCurve.OutQuad)
        self.wheel.valueChanged.connect(self.wheel_step)
        self.animating = False
        self.verticalScrollBar().sliderPressed.connect(self.wheel.stop)
        self.verticalScrollBar().valueChanged.connect(self.external_scroll)
        owner.model.modelAboutToBeReset.connect(self.wheel.stop)

    def external_scroll(self, value):
        if not self.animating:
            self.wheel.stop()

    def wheel_step(self, value):
        if (
            self.wheel.state() == QVariantAnimation.Running
            or self.wheel.currentTime() == self.wheel.duration()
        ):
            self.animating = True
            try:
                self.verticalScrollBar().setValue(round(value))
            finally:
                self.animating = False

    def wheelEvent(self, event):
        bar = self.verticalScrollBar()
        delta = event.angleDelta().y()
        pixels = event.pixelDelta().y()
        if event.modifiers() or not bar.maximum() or not (pixels or delta):
            self.wheel.stop()
            super().wheelEvent(event)
            return
        current = bar.value()
        remaining = self.wheel.endValue() - current if self.wheel.state() == QVariantAnimation.Running else 0
        self.wheel.stop()
        if pixels:
            # A precision touchpad supplies a continuous stream, including its own inertia.
            bar.setValue(current - pixels)
        else:
            step = min(bar.pageStep(), QApplication.wheelScrollLines() * 56)
            movement = -delta * step / 120
            if remaining * movement > 0:
                movement += remaining
            # Never build up a backlog of wheel ticks; reverse direction immediately.
            limit = max(step, bar.pageStep())
            target = max(
                bar.minimum(), min(bar.maximum(), current + max(-limit, min(limit, round(movement))))
            )
            if current != target:
                with QSignalBlocker(self.wheel):
                    self.wheel.setStartValue(current)
                    self.wheel.setEndValue(target)
                    self.wheel.setCurrentTime(0)
                self.wheel.start()
        event.accept()

    def action_at(self, pos):
        index = self.indexAt(pos)
        if index.isValid():
            areas = FamilyDelegate.areas(self.visualRect(index))
            for key in (
                ("check", "try", "styles")
                if self.owner.preview_dir
                else ("check", "try", "install", "favorite", "styles")
            ):
                if areas[key].contains(pos):
                    return index, key
        return index, None

    def mouseMoveEvent(self, event):
        self.pointer = event.position().toPoint()
        index, key = self.action_at(self.pointer)
        if key != self.hover_action:
            self.hover_action = key
            self.viewport().setCursor(Qt.PointingHandCursor if key else Qt.ArrowCursor)
            if index.isValid():
                self.viewport().update(self.visualRect(index))
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        self.wheel.stop()
        index, key = self.action_at(event.position().toPoint())
        if key and event.button() == Qt.LeftButton:
            self.pressed_action = (index, key)
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        index, key = self.action_at(event.position().toPoint())
        if event.button() == Qt.LeftButton and index.isValid() and not key:
            self.owner.try_family(index.data(FontListModel.FamilyRole))

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or not self.pressed_action:
            return super().mouseReleaseEvent(event)
        pressed, self.pressed_action = self.pressed_action, None
        index, key = self.action_at(event.position().toPoint())
        if pressed != (index, key):
            return
        row = index.data(FontListModel.FamilyRole)
        if key == "check":
            self.selectionModel().select(index, QItemSelectionModel.Toggle)
        elif key == "favorite":
            self.owner.toggle_favorite(row)
        elif key == "try":
            self.owner.try_family(row)
        elif key in ("install", "styles"):
            self.owner.install_family(action_target(row) if key == "install" else row)

    def viewportEvent(self, event):
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QToolTip

        if event.type() == QEvent.ToolTip:
            index, key = self.action_at(event.pos())
            if index.isValid():
                row = index.data(FontListModel.FamilyRole)
                group = row.get("whole", row)
                install_tip = status_text(group) + " · " + version_summary(group)
                if remaining := group["installable"]:
                    install_tip += (
                        " · נותר משקל אחד להתקנה" if remaining == 1 else f" · נותרו {remaining} משקלים להתקנה"
                    )
                if self.owner.status.currentData() == "missing":
                    install_tip = "הצגת הסגנון והנתיב שבו הקובץ לא נמצא"
                tip = {
                    "favorite": "הסרה מהמועדפים" if row["favorite"] else "הוספה למועדפים",
                    "check": "סימון להשוואה או ביטול הסימון",
                    "try": "התנסות בגופן · Enter",
                    "styles": version_summary(group) + " · כל הגרסאות והמשקלים · F8",
                    "install": install_tip,
                }
                QToolTip.showText(
                    event.globalPos(),
                    tip.get(
                        key,
                        row["family"]
                        + " · "
                        + row["preview_subfamily"]
                        + " · גרסה "
                        + (row["preview_version"] or "לא ידועה"),
                    ),
                    self.viewport(),
                )
                return True
        return super().viewportEvent(event)


def button(text, slot, name="", tip=""):
    control = QPushButton(text)
    control.setObjectName(name)
    control.setCursor(Qt.PointingHandCursor)
    control.setToolTip(tip)
    control.setAutoDefault(False)
    control.clicked.connect(slot)
    return control


def plain_label(text, name=""):
    control = QLabel()
    control.setObjectName(name)
    control.setTextFormat(Qt.PlainText)
    control.setText(text)
    return control


class ComboBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QPen(self.palette().color(QPalette.Text), 1.5))
            x = 15 if self.isRightToLeft() else self.width() - 15
            y = self.height() // 2
            painter.drawLine(x - 4, y - 2, x, y + 2)
            painter.drawLine(x, y + 2, x + 4, y - 2)


class TryDialog(QDialog):
    def __init__(self, owner, row):
        super().__init__(owner)
        self.owner = owner
        self.setWindowTitle("התנסות בגופן")
        self.resize(800, 480)
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label(row["family"], "title"))
        top = QHBoxLayout()
        top.addWidget(QLabel("משקל"))
        self.weight = ComboBox()
        for face in sorted_faces(row.get("whole", row)):
            if not face["missing"]:
                self.weight.addItem(face["weight"], face)
                if any(v["sha256"] == row["digest"] for v in face["versions"]):
                    self.weight.setCurrentIndex(self.weight.count() - 1)
        top.addWidget(self.weight, 1)
        self.versions = ComboBox()
        self.versions.setAccessibleName("גרסה להתנסות")
        self.versions.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        top.addWidget(self.versions, 2)
        top.addWidget(QLabel("גודל"))
        self.size = QSpinBox()
        self.size.setRange(8, 160)
        self.size.setValue(owner.preview_slider.value())
        top.addWidget(self.size)
        layout.addLayout(top)
        self.text = QTextEdit()
        self.text.setAcceptRichText(False)
        self.text.setPlainText(owner.sample_text(row))
        self.text.document().setModified(False)
        self.text.setPlaceholderText("הקלידו כאן כדי לנסות את הגופן")
        self.text.setStyleSheet(f"QTextEdit {{color:{owner.preview_color()};}}")
        layout.addWidget(self.text, 1)
        bar = QHBoxLayout()
        bar.addWidget(
            button("העתקת הטקסט", lambda: QApplication.clipboard().setText(self.text.toPlainText()))
        )
        bar.addStretch()
        bar.addWidget(button("סגירה", self.accept, "primary"))
        layout.addLayout(bar)
        self.failure = plain_label("לא ניתן לטעון את המשקל שנבחר. נסו משקל אחר או סרקו מחדש.", "muted")
        layout.insertWidget(2, self.failure)
        self.weight.currentIndexChanged.connect(self.choose_style)
        self.versions.currentIndexChanged.connect(self.refresh)
        self.size.valueChanged.connect(self.refresh)
        self.choose_style(digest=row["digest"])
        self.text.setFocus()

    def choose_style(self, *args, digest=None):
        style = self.weight.currentData()
        if style:
            populate_versions(self.versions, style, digest or style["sha256"])
        self.refresh()

    def refresh(self):
        face = self.versions.currentData()
        font = self.owner.fonts.get(face, self.size.value()) if face else None
        self.failure.setVisible(not font)
        self.text.setVisible(bool(font))
        if font:
            if not self.text.document().isModified():
                sample = self.owner.sample_text(face)
                if sample != self.text.toPlainText():
                    self.text.setPlainText(sample)
                    self.text.document().setModified(False)
            self.text.setFont(font)
            self.text.document().setDefaultFont(font)


class WeightDelegate(QStyledItemDelegate):
    """A single row per style, with installation status independent of preview selection."""

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner

    def sizeHint(self, option, index):
        return QSize(490, 92)

    def paint(self, p, o, index):
        face = index.data(FontListModel.FamilyRole)
        c = self.owner.colors
        box = o.rect
        p.save()
        try:
            p.setClipRect(box)
            selected = bool(o.state & QStyle.State_Selected)
            p.fillRect(box, QColor(c["tint"] if selected else c["card"]))
            if selected:
                p.fillRect(box.right() - 2, box.top(), 3, box.height(), QColor(c["accent"]))
            p.fillRect(box.left() + 14, box.bottom(), box.width() - 28, 1, QColor(c["line"]))
            head = box.adjusted(16, 8, -16, -58)
            font = QFont(self.owner.font())
            font.setPixelSize(14)
            font.setWeight(QFont.DemiBold)
            p.setFont(font)
            p.setPen(QColor(c["ink"]))
            p.drawText(
                head,
                Qt.AlignVCenter | Qt.AlignRight | Qt.AlignAbsolute,
                QFontMetrics(font).elidedText(face["weight"], Qt.ElideRight, int(head.width() * 0.4)),
            )
            p.setPen(
                QColor(c["success"] if face["installed"] else c["warn"] if face["missing"] else c["sub"])
            )
            p.drawText(
                head,
                Qt.AlignVCenter | Qt.AlignLeft | Qt.AlignAbsolute,
                QFontMetrics(font).elidedText(version_status(face), Qt.ElideRight, int(head.width() * 0.58)),
            )
            sample = face.get("shown", face)
            line = box.adjusted(16, 34, -16, -8)
            if not preview_sample(self.owner, p, line, sample, 22):
                p.setPen(QColor(c["warn"]))
                p.drawText(
                    line,
                    Qt.AlignCenter,
                    "הקובץ לא נמצא במיקום השמור" if face["missing"] else "התצוגה אינה זמינה",
                )
        finally:
            p.restore()


class WeightsDialog(QDialog):
    def __init__(self, owner, row):
        super().__init__(owner)
        self.owner = owner
        self.group = group = row.get("whole", row)
        self.update_pair = None
        self.choices = {}
        self.setWindowTitle(f"משקלים וסגנונות — {group['family']} ({group['installed']}/{group['count']})")
        self.resize(min(808, owner.width() - 50), min(720, owner.height() - 36, 320 + 92 * group["count"]))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(9)
        header = QHBoxLayout()
        title = plain_label(group["family"], "title")
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        title.setAlignment(Qt.AlignRight | Qt.AlignAbsolute | Qt.AlignVCenter)
        header.addWidget(title, 1)
        header.addWidget(
            plain_label(f"{group['installed']} מתוך {group['count']} סגנונות מותקנים", "heading")
        )
        layout.addLayout(header)
        note = "בחרו סגנון כדי לראות את הגרסאות שלו."
        if group is not row and group["count"] != len(row["faces"]):
            note += "  הרשימה כוללת גם סגנונות מתיקיות אחרות בספרייה."
        layout.addWidget(plain_label(note, "muted"))
        self.model = FontListModel()
        self.model.replace([dict(f) for f in sorted_faces(group)])
        self.list = QListView()
        self.list.setAccessibleName("משקלים וסגנונות")
        self.list.setObjectName("weights")
        self.list.setModel(self.model)
        self.list.setItemDelegate(WeightDelegate(owner))
        self.list.setUniformItemSizes(True)
        self.list.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout.addWidget(self.list, 1)
        panel = QFrame()
        panel.setObjectName("panel")
        controls = QVBoxLayout(panel)
        controls.setContentsMargins(12, 10, 12, 10)
        controls.setSpacing(6)
        top = QHBoxLayout()
        self.which = plain_label("", "heading")
        self.which.setMaximumWidth(190)
        top.addWidget(self.which)
        self.versions = ComboBox()
        self.versions.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.versions.setAccessibleName("בחירת גרסה לסגנון")
        top.addWidget(self.versions, 1)
        self.try_btn = button("התנסות", self.try_weight)
        top.addWidget(self.try_btn)
        controls.addLayout(top)
        self.version_note = plain_label("", "muted")
        self.version_note.setWordWrap(True)
        controls.addWidget(self.version_note)
        self.location = plain_label("", "small")
        self.location.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.location.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.location.setLayoutDirection(Qt.LeftToRight)
        controls.addWidget(self.location)
        layout.addWidget(panel)
        bar = QHBoxLayout()
        self.note = plain_label("", "muted")
        self.note.setWordWrap(True)
        bar.addWidget(self.note, 1)
        self.dismiss = button("סגירה", self.reject, "quiet")
        bar.addWidget(self.dismiss)
        self.install = button(f"התקנה למשתמש הנוכחי ({group['installable']})", self.accept, "primary")
        bar.addWidget(self.install)
        self.can_change = not owner.preview_dir and os.name == "nt"
        self.install.setVisible(bool(group["installable"]) and self.can_change)
        self.install.setEnabled(not owner.busy)
        self.upgrade = button("עדכון", self.accept_update, "primary")
        bar.addWidget(self.upgrade)
        layout.addLayout(bar)
        if owner.preview_dir:
            self.note.setText("להתקנה יש לייבא את התיקייה לספרייה.")
        elif owner.busy:
            self.note.setText("אפשר להתקין בסיום הסריקה.")
        elif group["installable"]:
            self.note.setText("יותקנו רק הסגנונות שעדיין לא הותקנו, בגרסה שבחרתם.")
        self.versions.currentIndexChanged.connect(self.select_version)
        self.list.selectionModel().currentChanged.connect(self.update_face)
        current = next(
            (
                i
                for i, f in enumerate(self.model.items)
                if any(v["sha256"] == row["digest"] for v in f["versions"])
            ),
            0,
        )
        if owner.status.currentData() == "missing" and group["missing"]:
            current = next(i for i, f in enumerate(self.model.items) if f["missing"])
        # The initial preview may come from a folder or a version search. Installing an
        # absent style still defaults to its latest file unless explicitly selected.
        if not self.model.items[current]["missing"] and (
            self.model.items[current]["installed"] or owner.preview_dir
        ):
            self.choices[current] = {"sha256": row["digest"]}
        self.list.setCurrentIndex(self.model.index(current))
        self.list.scrollTo(self.model.index(current))
        self.list.doubleClicked.connect(self.try_weight)
        self.dismiss.setFocus()

    def update_face(self, index):
        face = index.data(FontListModel.FamilyRole)
        if not face:
            return
        self.which.setText(QFontMetrics(self.which.font()).elidedText(face["subfamily"], Qt.ElideRight, 180))
        self.which.setToolTip(face["weight"])
        preferred = self.choices.get(index.row(), face)
        populate_versions(self.versions, face, preferred["sha256"])
        self.select_version()

    def select_version(self):
        file = self.versions.currentData()
        index = self.list.currentIndex()
        style = index.data(FontListModel.FamilyRole)
        if not file or not style:
            return
        self.choices[index.row()] = file
        self.model.items[index.row()]["shown"] = file
        self.list.viewport().update(self.list.visualRect(index))
        self.try_btn.setEnabled(not file["missing"])
        self.location.setText(
            QFontMetrics(self.location.font()).elidedText(file["path"], Qt.ElideMiddle, self.width() - 80)
        )
        self.location.setToolTip(file["path"])
        active = style["active"]
        newer = style["update"]
        can_update = self.can_change and can_upgrade(style)
        self.upgrade.setVisible(can_update)
        self.upgrade.setEnabled(not self.owner.busy)
        if can_update:
            self.upgrade.setText(f"עדכון ל־{version_name(newer)}")
            self.upgrade.setToolTip("עדכון הסגנון הנבחר בלבד. קובצי הגרסאות הקודמות יישמרו.")
        if style["missing"]:
            note = "הקובץ לא נמצא בנתיב שלמטה. אם הקובץ עבר לתיקייה אחרת, בחרו בו דרך ״הוספת קבצים״."
        elif active:
            note = version_status(style).split("   ·   ")[0]
            if not file["installed"]:
                note += f"   ·   בתצוגה בלבד {version_name(file)}"
            if newer and not self.owner.preview_dir:
                if can_update:
                    note += ". העדכון חל רק על הסגנון הנבחר."
                elif len(active) > 1:
                    note += ". מותקנות כמה גרסאות. בדקו את ההתקנות ב־Windows."
                else:
                    note += ". עדכון הגופן נעשה דרך Windows או היישום שהתקין אותו."
        elif self.owner.preview_dir:
            note = "הסגנון אינו מותקן. אפשר לצפות בגרסאות לפני הייבוא."
        else:
            note = f"הסגנון אינו מותקן. הגרסה שנבחרה להתקנה היא {version_name(file)}."
        self.version_note.setText(note)

    def accept_update(self):
        style = self.list.currentIndex().data(FontListModel.FamilyRole)
        if self.upgrade.isVisible() and self.upgrade.isEnabled() and style["update"]:
            self.update_pair = (style["active"][0], style["update"])
            self.accept()

    def installation_files(self):
        if self.update_pair:
            return [self.update_pair[1]]
        return [
            self.choices.get(i, f["latest_file"])
            for i, f in enumerate(self.model.items)
            if not f["installed"] and not f["missing"]
        ]

    def try_weight(self):
        face = self.versions.currentData()
        if face and not face["missing"]:
            dialog = TryDialog(
                self.owner, dict(self.group, digest=face["sha256"], languages=face["languages"])
            )
            dialog.exec()
            dialog.deleteLater()


class CompareDialog(QDialog):
    def __init__(self, owner, rows):
        super().__init__(owner)
        self.setWindowTitle("השוואת גופנים")
        self.resize(900, 580)
        self.owner = owner
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label(f"השוואת גופנים  ·  {len(rows)}", "title"))
        top = QHBoxLayout()
        self.text = QLineEdit(owner.sample_text(rows[0]))
        self.text.setPlaceholderText("הקלידו טקסט להשוואה")
        self.text.setClearButtonEnabled(True)
        top.addWidget(self.text, 1)
        top.addWidget(QLabel("גודל"))
        self.size = QSpinBox()
        self.size.setRange(8, 120)
        self.size.setValue(owner.preview_slider.value())
        top.addWidget(self.size)
        layout.addLayout(top)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        content.setObjectName("comparison")
        column = QVBoxLayout(content)
        self.samples = []
        for row in rows:
            card = QFrame()
            card.setObjectName("panel")
            stack = QVBoxLayout(card)
            stack.addWidget(
                plain_label(
                    row["family"]
                    + "   ·   "
                    + row["preview_subfamily"]
                    + "   ·   גרסה "
                    + (row["preview_version"] or "לא ידועה"),
                    "heading",
                )
            )
            sample = plain_label("")
            sample.setStyleSheet(f"color:{owner.preview_color()};")
            sample.setWordWrap(True)
            sample.setTextInteractionFlags(Qt.TextSelectableByMouse)
            stack.addWidget(sample)
            column.addWidget(card)
            self.samples.append((row, sample))
        column.addStretch()
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        layout.addWidget(button("סגירה", self.accept, "primary"), 0, Qt.AlignLeft)
        self.text.textChanged.connect(self.refresh)
        self.size.valueChanged.connect(self.refresh)
        self.refresh()
        self.text.selectAll()
        self.text.setFocus()

    def refresh(self):
        for row, sample in self.samples:
            font = self.owner.fonts.get(row, self.size.value())
            if font:
                sample.setFont(font)
                sample.setText(self.text.text())
            else:
                sample.setText("קובץ הגופן אינו זמין לתצוגה")


LIGHT = dict(
    bg="#f6f8fc",
    edge="#a8b4ca",
    action="#eef1ff",
    card="#ffffff",
    ink="#1c2540",
    sub="#55637c",
    line="#dce2ef",
    accent="#4856ce",
    on_accent="#ffffff",
    tint="#edf0ff",
    hover="#f8faff",
    success="#147c62",
    warn="#a94a20",
    gold="#ad7000",
    field="#f7f9fc",
    primary="#4654d1",
)
DARK = dict(
    bg="#121625",
    edge="#7583a0",
    action="#333f68",
    card="#1d2336",
    ink="#f2f5ff",
    sub="#b5bfd7",
    line="#38415a",
    accent="#b2bcff",
    on_accent="#172147",
    tint="#303a64",
    hover="#262e47",
    success="#75d5b3",
    warn="#ffab85",
    gold="#ffcf59",
    field="#151c2f",
    primary="#5966db",
)


def startup_frame(work_area, margins):
    """Size the outer window in Qt logical coordinates, including the native title bar."""
    bounds = work_area.adjusted(12, 12, -12, -12)
    frame = QRect(0, 0, 1180, 820).marginsAdded(margins)
    frame.setSize(frame.size().boundedTo(bounds.size()))
    # Center by offset, avoiding QRect rounding toward zero on left-hand monitors.
    frame.moveTo(
        bounds.x() + (bounds.width() - frame.width()) // 2,
        bounds.y() + (bounds.height() - frame.height()) // 2,
    )
    return frame


class FontStudio(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(QIcon(str(Path(getattr(sys, "_MEIPASS", ROOT)) / "assets" / "fontstudio.ico")))
        self.first_show = True
        self.setLayoutDirection(Qt.RightToLeft)
        self.setAcceptDrops(True)
        self.settings = load_settings()
        self.favorite_changes = {}
        self.pool = QThreadPool(self)
        self.cancel_event = threading.Event()
        self.stopping = threading.Event()
        self.activity = "startup"
        self.pending = None
        self.picker = None
        self.scope = None
        self.preview_dir = None
        self.preview_catalog = []
        self.last_errors = []
        self.db = None
        self.busy = True
        self.closing = False
        self.catalog = []
        self.chosen = {}
        self.model = FontListModel()
        self.fonts = PreviewFonts()
        self.save_timer = QTimer(self, singleShot=True, interval=350)
        self.save_timer.timeout.connect(self.persist)
        self.search_timer = QTimer(self, singleShot=True, interval=130)
        self.search_timer.timeout.connect(self.refresh)
        self.startup_timer = QTimer(self, singleShot=True)
        self.startup_timer.timeout.connect(self.initialize_database)
        self.update_check_running = False
        self.update_download_running = False
        self.update_worker = None
        self.update_check_manual = False
        self.maintenance_due = True
        self.maintenance = QTimer(self, singleShot=True, interval=1800)
        self.maintenance.timeout.connect(self.scan_default_locations)
        self.init_ui()
        self.apply_theme()
        self.update_selection()
        self.set_busy(True, cancellable=False)
        self.statusBar().showMessage("טוען את הספרייה…")
        self.startup_timer.start(0)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.first_show:
            return
        self.first_show = False
        if self.isMaximized() or self.isFullScreen():
            return
        handle = self.windowHandle()
        margins = handle.frameMargins()
        frame = startup_frame(handle.screen().availableGeometry(), margins)
        client = frame.marginsRemoved(margins).size()
        self.setMinimumSize(QSize(850, 440).boundedTo(client))
        if client.width() < 760:
            self.sidebar.hide()
        self.resize(client)
        # QWidget.move positions the window frame, whereas resize sets the client area.
        self.move(frame.topLeft())

    def init_ui(self):
        help_menu = self.menuBar().addMenu("עזרה")
        self.update_action = help_menu.addAction("בדיקת עדכונים…")
        self.update_action.triggered.connect(lambda: self.check_for_updates(manual=True))
        central = QWidget()
        central.setObjectName("root")
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.sidebar = QScrollArea()
        self.sidebar.setFrameShape(QFrame.NoFrame)
        self.sidebar.setWidgetResizable(True)
        self.sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.sidebar.setFixedWidth(222)
        navigation = QFrame()
        navigation.setObjectName("sidebar")
        self.sidebar.setWidget(navigation)
        side = QVBoxLayout(navigation)
        side.setContentsMargins(14, 10, 14, 6)
        side.setSpacing(2)
        brand = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(self.windowIcon().pixmap(38, 38))
        brand.addWidget(logo)
        name = QVBoxLayout()
        name.setSpacing(1)
        name.addWidget(plain_label("Font Studio", "brand"), 0, Qt.AlignRight | Qt.AlignAbsolute)
        self.summary = plain_label("ספריית הגופנים", "small")
        self.summary.setAlignment(Qt.AlignRight | Qt.AlignAbsolute | Qt.AlignVCenter)
        name.addWidget(self.summary)
        brand.addLayout(name, 1)
        side.addLayout(brand)
        side.addSpacing(8)
        self.scan_btn = button(
            "פתיחת תיקייה", self.choose_folder, "primary", "תצוגה או ייבוא כולל תיקיות משנה · Ctrl+Shift+O"
        )
        self.files_btn = button("הוספת קבצים", self.choose_files, tip="בחירת קובץ אחד או יותר · Ctrl+O")
        self.rescan_btn = button("סריקה מחדש", self.rescan, "nav", "רענון הספרייה וגופני Windows · F5")
        self.theme = button("", self.change_theme, "nav")
        self.library_btn = button(
            "תיקיית הספרייה",
            lambda: self.open_directory(LIBRARY_DIR),
            "nav",
            "פתיחת מיקום קובצי הספרייה בסייר Windows",
        )
        self.collapse = button("", self.toggle_side, "quiet", "הצגה או הסתרה של סרגל הצד · F7")
        self.collapse.setAccessibleName("סרגל הצד")
        self.collapse.setFixedWidth(42)
        self.icons = {
            self.scan_btn: "folder",
            self.files_btn: "plus",
            self.rescan_btn: "refresh",
            self.theme: "theme",
            self.library_btn: "folder",
            self.collapse: "menu",
        }
        for btn in (self.scan_btn, self.files_btn):
            btn.setMinimumHeight(22)
            side.addWidget(btn)
        self.status = ComboBox(navigation)
        self.status.hide()
        self.categories = []
        self.counts = {}
        for i, (code, label, icon) in enumerate(
            [
                ("all", "כל הגופנים", "all"),
                ("installed", "מותקנים", "check"),
                ("partial", "מותקנים חלקית", "partial"),
                ("available", "זמינים להתקנה", "down"),
                ("missing", "קבצים שלא נמצאו", "alert"),
                ("updates", "גרסה חדשה", "refresh"),
            ]
        ):
            if i in (0, 1):
                side.addSpacing(5)
                side.addWidget(plain_label("הספרייה שלי" if i == 0 else "מצב התקנה", "category"))
            self.status.addItem(label, code)
            item = button(label, lambda checked=False, index=i: self.category(index), "nav")
            item.setCheckable(True)
            self.icons[item] = icon
            if code == "missing":
                item.setToolTip(
                    "משפחות שבהן לפחות לסגנון אחד אין קובץ זמין במיקום השמור. מצב ההתקנה ב־Windows נבדק בנפרד."
                )
            self.categories.append(item)
            side.addWidget(item)
            self.add_counter(item)
            if i == 0:
                self.favorites = button("מועדפים", self.refresh, "nav", "הצגת משפחות מועדפות בלבד")
                self.favorites.setCheckable(True)
                self.icons[self.favorites] = "star"
                self.add_counter(self.favorites)
                side.addWidget(self.favorites)
        self.status.currentIndexChanged.connect(self.refresh)
        side.addStretch()
        for btn in (self.library_btn, self.rescan_btn, self.theme):
            side.addWidget(btn)
        root.addWidget(self.sidebar)
        content = QWidget()
        root.addWidget(content, 1)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(19, 16, 19, 4)
        layout.setSpacing(10)
        header = QHBoxLayout()
        header.addWidget(self.collapse)
        self.heading = plain_label("כל הגופנים", "title")
        header.addWidget(self.heading)
        self.results = plain_label("טוען גופנים…", "muted")
        header.addWidget(self.results)
        header.addStretch()
        self.selection_hint = plain_label("", "muted")
        header.addWidget(self.selection_hint)
        self.clear_btn = button("ביטול בחירה", self.clear_selection, "quiet")
        header.addWidget(self.clear_btn)
        self.compare_btn = button(
            "השוואה", self.compare_selected, "primary", "השוואת עד שמונה משפחות · Ctrl+Enter"
        )
        header.addWidget(self.compare_btn)
        layout.addLayout(header)
        self.sidebar.setVisible(self.settings["sidebar"])
        self.scope_bar = QWidget()
        scope_layout = QHBoxLayout(self.scope_bar)
        scope_layout.setContentsMargins(0, 0, 0, 0)
        self.scope_label = plain_label("", "heading")
        self.scope_label.setMinimumWidth(0)
        self.scope_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.scope_import = button("ייבוא לספרייה", self.import_preview, "primary")
        self.scope_folder = button("פתיחה בסייר", self.open_scope)
        self.scope_exit = button("חזרה לספרייה", self.leave_scope)
        scope_layout.addWidget(self.scope_label, 1)
        for widget in (self.scope_import, self.scope_folder, self.scope_exit):
            scope_layout.addWidget(widget)
        self.scope_bar.hide()
        layout.addWidget(self.scope_bar)
        panel = QFrame()
        panel.setObjectName("panel")
        tools = QVBoxLayout(panel)
        tools.setContentsMargins(12, 11, 12, 11)
        tools.setSpacing(10)
        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("חיפוש שם, סגנון, משקל או גרסה…  Ctrl+F")
        self.search.setAccessibleName("חיפוש גופנים")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda: self.search_timer.start())
        self.search_icon = self.search.addAction(QIcon(), QLineEdit.LeadingPosition)
        filters.addWidget(self.search, 1)
        self.language = ComboBox()
        self.language.setAccessibleName("שפה")
        self.language.setToolTip(
            "בכל השפות מוצגת דוגמה בעברית כשיש גופן מתאים במשפחה.\n"
            "באנגלית מוצגים גופנים שיש בהם אלפבית לטיני מלא באותיות קטנות או גדולות."
        )
        for code, label in LANGUAGE_LABELS:
            self.language.addItem(label, code)
        self.language.setCurrentIndex(max(0, self.language.findData(self.settings["language"])))
        self.language.currentIndexChanged.connect(self.refresh)
        filters.addWidget(self.language)
        self.sort = ComboBox()
        for key, text in (("name", "לפי שם"), ("latest", "נוספו לאחרונה"), ("count", "מספר סגנונות")):
            self.sort.addItem(text, key)
        self.sort.setAccessibleName("סדר תצוגה")
        self.sort.currentIndexChanged.connect(self.refresh)
        filters.addWidget(self.sort)
        self.reset = button("ניקוי מסננים", self.reset_filters, "quiet")
        filters.addWidget(self.reset)
        tools.addLayout(filters)
        preview = QHBoxLayout()
        self.preview_text = QLineEdit(self.settings["preview_text"])
        self.preview_text.setAccessibleName("טקסט לתצוגה מקדימה")
        self.preview_text.setPlaceholderText("הקלידו טקסט לתצוגה בכל הגופנים…")
        self.preview_text.setClearButtonEnabled(True)
        self.preview_text.textChanged.connect(self.change_preview)
        preview.addWidget(self.preview_text, 1)
        self.sample_mode = ComboBox()
        self.sample_mode.addItems(["משפט", "אלפבית"])
        self.sample_mode.setAccessibleName("דוגמת טקסט")
        self.sample_mode.setCurrentText(self.settings["sample_mode"])
        self.sample_mode.currentTextChanged.connect(self.change_preview)
        self.sample_mode.setEnabled(not self.preview_text.text().strip())
        preview.addWidget(self.sample_mode)
        self.color_btn = button("", self.choose_preview_color, tip="צבע לדוגמה")
        self.color_btn.setAccessibleName("בחירת צבע")
        self.color_btn.setFixedWidth(40)
        preview.addWidget(self.color_btn)
        preview.addWidget(QLabel("  גודל"))
        self.preview_slider = QSlider(Qt.Horizontal)
        self.preview_slider.setAccessibleName("גודל תצוגה")
        self.preview_slider.setRange(14, 64)
        self.preview_slider.setValue(self.settings["preview_size"])
        self.preview_slider.setFixedWidth(100)
        self.preview_slider.valueChanged.connect(self.change_preview)
        preview.addWidget(self.preview_slider)
        self.size_label = plain_label(str(self.preview_slider.value()), "heading")
        self.size_label.setMinimumWidth(24)
        preview.addWidget(self.size_label)
        preview.addWidget(button("איפוס", self.reset_preview, "quiet", "איפוס הטקסט, הצבע והגודל"))
        tools.addLayout(preview)
        layout.addWidget(panel)

        self.missing_help = plain_label(
            "קובץ של אחד הסגנונות לא נמצא במיקום השמור. לחצו על ״פרטי הקובץ״ כדי לראות את הנתיב.",
            "muted",
        )
        self.missing_help.setWordWrap(True)
        self.missing_help.hide()
        layout.addWidget(self.missing_help)
        self.stack = QStackedWidget()
        self.list = FamilyList(self)
        self.stack.addWidget(self.list)
        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.addStretch()
        self.empty_title = plain_label("טוען את הספרייה…", "title")
        self.empty_note = plain_label("", "muted")
        self.empty_button = button("הוספת קבצים", self.empty_action, "primary")
        self.empty_button.hide()
        for widget in (self.empty_title, self.empty_note, self.empty_button):
            empty_layout.addWidget(widget, 0, Qt.AlignHCenter)
        empty_layout.addStretch()
        self.stack.addWidget(empty)
        self.stack.setCurrentIndex(1)
        layout.addWidget(self.stack, 1)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(170)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(7)
        self.cancel_btn = button("ביטול סריקה", self.cancel_scan, "quiet")
        self.details_btn = button("פרטי סריקה", self.show_errors, "quiet")
        self.details_btn.hide()
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().addPermanentWidget(self.cancel_btn)
        self.statusBar().addPermanentWidget(self.details_btn)

        self.statusBar().setSizeGripEnabled(False)
        self.shortcuts = []
        for sequence, fn in (
            ("Ctrl+F", self.focus_search),
            ("Ctrl+O", self.choose_files),
            ("Ctrl+Shift+O", self.choose_folder),
            ("F5", self.rescan),
            ("F7", self.toggle_side),
            ("F8", self.open_weights),
            ("Ctrl+Return", self.compare_selected),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(fn)
            self.shortcuts.append(shortcut)
        for key, fn in (
            ("Return", self.try_selected),
            ("Enter", self.try_selected),
            ("Ctrl+D", self.favorite_selected),
            ("Escape", self.clear_selection),
        ):
            shortcut = QShortcut(QKeySequence(key), self.list)
            shortcut.setContext(Qt.WidgetShortcut)
            shortcut.activated.connect(fn)
            self.shortcuts.append(shortcut)

    def add_counter(self, control):
        layout = QHBoxLayout(control)
        layout.setContentsMargins(9, 0, 9, 0)
        layout.addStretch()
        label = plain_label("", "count")
        label.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addWidget(label)
        self.counts[control] = label

    def category(self, index):
        if index == 0:
            self.favorites.setChecked(False)
        with QSignalBlocker(self.status):
            self.status.setCurrentIndex(index)
        self.refresh()

    def update_navigation(self, visible):
        index = self.status.currentIndex()
        saved = self.favorites.isChecked()
        totals = (
            len(visible),
            sum(r["installed"] == r["count"] for r in visible),
            sum(0 < r["installed"] < r["count"] for r in visible),
            sum(bool(r["installable"]) for r in visible),
            sum(bool(r["missing"]) for r in visible),
            sum(bool(r["updates"]) for r in visible),
        )
        for i, (btn, total) in enumerate(zip(self.categories, totals)):
            btn.setChecked(i == index and (i > 0 or not saved))
            self.counts[btn].setText(f"{total:,}")
        self.counts[self.favorites].setText(f"{sum(r['favorite'] for r in visible):,}")
        self.heading.setText("מועדפים" if saved and index == 0 else self.status.currentText())
        self.update_icons()

    def toggle_side(self):
        self.sidebar.setVisible(self.sidebar.isHidden())
        self.settings["sidebar"] = not self.sidebar.isHidden()
        self.save_timer.start()

    def update_icons(self):
        for item, icon in self.icons.items():
            color = "white" if item == self.scan_btn else self.colors["accent" if item.isChecked() else "sub"]
            if item.property("iconColor") == color:
                continue
            item.setProperty("iconColor", color)
            item.setIcon(symbol(icon, color))
            item.setIconSize(QSize(23, 18))

    def open_weights(self):
        index = self.list.currentIndex()
        if not index.isValid() and self.model.rowCount():
            index = self.model.index(0)
            self.list.selectionModel().setCurrentIndex(index, QItemSelectionModel.NoUpdate)
        if index.isValid():
            self.install_family(index.data(FontListModel.FamilyRole))

    def apply_theme(self):
        dark = self.settings["theme"] == "כהה"
        self.theme.setText("מצב בהיר" if dark else "מצב כהה")
        self.colors = c = DARK if dark else LIGHT
        palette = self.palette()
        for role, color in [
            (QPalette.Window, "bg"),
            (QPalette.Base, "card"),
            (QPalette.Button, "card"),
            (QPalette.Text, "ink"),
            (QPalette.WindowText, "ink"),
            (QPalette.ButtonText, "ink"),
            (QPalette.Highlight, "primary"),
            (QPalette.PlaceholderText, "sub"),
        ]:
            palette.setColor(role, QColor(c[color]))
        palette.setColor(QPalette.HighlightedText, QColor("#ffffff"))
        self.setPalette(palette)
        self.setStyleSheet(
            """
        QMainWindow, QWidget#root, QWidget#comparison, QDialog,QScrollArea {background:%(bg)s;}
        QLabel, QStatusBar {color:%(ink)s; background:transparent;}
        QLabel#title {font-size:24px; font-weight:700;}
        QLabel#heading {font-size:15px; font-weight:600;}
        QLabel#muted, QStatusBar {font-size:13px; color:%(sub)s;}
        QFrame#panel {background:%(card)s; border:1px solid %(line)s; border-radius:14px;}
        QLineEdit,QComboBox,QSpinBox,QTextEdit {color:%(ink)s; background:%(field)s;
            border:1px solid %(line)s; padding:7px 10px; border-radius:8px; min-height:19px;}
        QLineEdit:focus,QComboBox:focus,QSpinBox:focus,QTextEdit:focus {border-color:%(accent)s;}
        QLineEdit,QComboBox,QPushButton,QSpinBox {font-size:14px;}
        QComboBox {padding-left:24px;}
        QComboBox::drop-down {border:none; width:24px;}
        QComboBox QAbstractItemView,QMenu {background:%(card)s; color:%(ink)s; selection-background-color:%(primary)s;
            selection-color:white; padding:4px; border:1px solid %(line)s;}
        QMenu::item {padding:7px 14px;}
        QMenu::item:selected {background:%(tint)s; color:%(accent)s;}
        QPushButton {color:%(ink)s; background:%(card)s; padding:7px 13px; min-height:19px;
                     border:1px solid %(line)s; border-radius:8px; font-weight:500;}
        QPushButton#quiet {color:%(sub)s; border-color:transparent; background:transparent; padding:7px 8px;}
        QPushButton:hover, QPushButton#quiet:hover,QPushButton:checked {color:%(accent)s; background:%(tint)s; border-color:%(accent)s;}
        QPushButton:focus {border-color:%(accent)s;}
        QPushButton#primary {background:%(primary)s; color:white; border-color:transparent; font-weight:600;}
        QPushButton#primary:hover {background:#3542b1;}
        QPushButton:disabled, QPushButton#primary:disabled, QComboBox:disabled, QPushButton#quiet:disabled {
            color:%(sub)s; background:%(line)s; border-color:transparent;}
        QPushButton#quiet:disabled {background:transparent;}

        QSlider::groove:horizontal, QProgressBar {height:5px; border:none; background:%(line)s; border-radius:2px;}
        QSlider::sub-page:horizontal, QProgressBar::chunk {background:%(accent)s; border-radius:2px;}
        QSlider::handle:horizontal {background:%(accent)s; margin:-5px 0; width:15px; border-radius:7px;}
        QScrollBar:vertical {border:none; background:transparent; width:12px;}
        QScrollBar::handle:vertical {background:%(sub)s; border-radius:4px; margin:2px; min-height:32px;}
        QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
        QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:transparent;}
        QStatusBar::item {border:none;}
        QFrame#sidebar {background:%(card)s; border-left:1px solid %(line)s;}
        QLabel#brand {font-size:19px;font-weight:700;}
        QLabel#category, QLabel#small, QLabel#count {font-size:12px;color:%(sub)s;}
        QLabel#category {font-weight:600;padding:3px 10px;}
        QPushButton#nav {text-align:left; background:transparent;border-color:transparent;
             padding:5px 10px;font-size:14px;color:%(ink)s;}
        QPushButton#nav:checked, QPushButton#nav:hover {background:%(tint)s;color:%(accent)s;}
        QPushButton#nav:checked {font-weight:600;}
        QPushButton#nav:disabled {color:%(edge)s;}
        QPushButton#nav:focus {border-color:%(accent)s;}
        QListView#fontList,QListView#weights {background:%(card)s; border:1px solid %(line)s; border-radius:10px; outline:none;}
        QStatusBar {padding:2px 12px;}
        QScrollBar::handle:vertical {background:%(edge)s; border-radius:3px;}
        QPushButton#primary:focus {border-color:%(ink)s;}
        """
            % c
        )
        self.update_icons()
        self.search_icon.setIcon(symbol("search", c["sub"]))
        self.update_color()
        self.list.viewport().update()

    def change_theme(self):
        self.settings["theme"] = "בהירה" if self.settings["theme"] == "כהה" else "כהה"
        self.apply_theme()
        self.save_timer.start()

    def color_key(self):
        return "dark_preview_color" if self.settings["theme"] == "כהה" else "preview_color"

    def preview_color(self):
        return self.settings[self.color_key()]

    def update_color(self):
        swatch = QPixmap(36, 36)
        swatch.fill(Qt.transparent)
        with QPainter(swatch) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(self.colors["edge"]), 2))
            p.setBrush(QColor(self.preview_color()))
            p.drawEllipse(swatch.rect().adjusted(2, 2, -2, -2))
        swatch.setDevicePixelRatio(2)
        self.color_btn.setIcon(QIcon(swatch))

    def choose_preview_color(self):
        color = QColorDialog.getColor(QColor(self.preview_color()), self, "צבע התצוגה")
        if color.isValid():
            self.settings[self.color_key()] = color.name()
            self.update_color()
            self.change_preview()

    def change_preview(self):
        size = self.preview_slider.value()
        if size != self.settings["preview_size"]:
            self.list.doItemsLayout()
        self.size_label.setText(str(size))
        self.settings.update(
            preview_size=size,
            preview_text=self.preview_text.text(),
            sample_mode=self.sample_mode.currentText(),
        )
        self.sample_mode.setEnabled(not self.preview_text.text().strip())
        self.list.viewport().update()
        self.save_timer.start()

    def reset_preview(self):
        self.settings[self.color_key()] = DEFAULT_SETTINGS[self.color_key()]
        self.update_color()
        self.preview_text.clear()
        self.sample_mode.setCurrentIndex(0)
        self.preview_slider.setValue(DEFAULT_SETTINGS["preview_size"])
        self.change_preview()

    def sample_text(self, row):
        custom = self.preview_text.text()
        if custom.strip():
            return custom
        lang = self.language.currentData()
        tags = row["languages"]
        if lang == "all" or f'"{lang}"' not in tags:
            # Keep the Hebrew sample even when a face also has Latin glyphs.
            lang = "he" if '"he"' in tags else next((k for k in LANGUAGE_SAMPLES if f'"{k}"' in tags), "he")
        alphabet = self.sample_mode.currentIndex() == 1
        if lang == "he" and alphabet:
            return SAMPLE_ALPHABET
        if lang == "en":
            latin = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
            sample = latin if alphabet else LANGUAGE_SAMPLES["en"]
            if '"en-x-upper"' in tags:
                return sample.upper()
            if '"en-x-lower"' in tags:
                return sample.lower()
            if alphabet:
                return latin + " " + latin.lower()
        return LANGUAGE_SAMPLES.get(lang, SAMPLE_SENTENCE)

    def focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def reset_filters(self):
        with QSignalBlocker(self.search), QSignalBlocker(self.status), QSignalBlocker(self.language):
            self.search.clear()
            self.status.setCurrentIndex(0)
            self.language.setCurrentIndex(0)
            self.favorites.setChecked(False)
        self.refresh()
        self.focus_search()

    def empty_action(self):
        if self.db is None:
            self.initialize_database()
        elif self.scope and self.empty_button.text() == "בחירת תיקייה אחרת":
            self.choose_folder()
        elif self.catalog or self.scope:
            self.reset_filters()
        else:
            self.choose_files()

    def refresh(self, *args, keep_scroll=False):
        self.search_timer.stop()
        if self.db is None:
            return
        visible = self.catalog
        if self.scope:
            catalog = self.preview_catalog if self.preview_dir else self.catalog
            visible = folder_catalog(catalog, self.scope["matched"])
            # Match searches and previews within the folder, but keep the installation
            # counters, filters and actions consistent with the complete family.
            by_name = {r["family"].casefold(): r for r in catalog}
            for row in visible:
                group = by_name[row["family"].casefold()]
                row["whole"] = group
                multiples = {v["sha256"] for f in group["faces"] if f["multi"] for v in f["versions"]}
                for face in row["faces"]:
                    face["multi"] = face["sha256"] in multiples
                for key in ("count", "installed", "installable", "missing", "updates"):
                    row[key] = group[key]
        rows = filter_catalog(
            visible,
            self.search.text(),
            self.favorites.isChecked(),
            self.language.currentData(),
            self.status.currentData(),
            self.sort.currentData(),
        )
        missing_filter = self.status.currentData() == "missing"
        self.missing_help.setVisible(missing_filter and bool(rows))
        self.update_navigation(visible)
        selection = self.list.selectionModel()
        scroll = self.list.verticalScrollBar().value()
        top = self.list.indexAt(QPoint(self.list.viewport().width() // 2, 1))
        anchor = top.data() if keep_scroll and top.isValid() else None
        offset = self.list.visualRect(top).y() if anchor else 0
        current = self.list.currentIndex().data()
        with QSignalBlocker(selection):
            self.model.replace(rows)
            if self.chosen or current:
                for i, row in enumerate(rows):
                    if row["family"] in self.chosen:
                        selection.select(self.model.index(i), QItemSelectionModel.Select)
                    if row["family"] == current:
                        selection.setCurrentIndex(self.model.index(i), QItemSelectionModel.NoUpdate)
        if keep_scroll:
            self.list.doItemsLayout()
            if anchor:
                for i, row in enumerate(rows):
                    if row["family"] == anchor:
                        scroll = (
                            self.list.verticalScrollBar().value()
                            + self.list.visualRect(self.model.index(i)).y()
                            - offset
                        )
                        break
        self.list.verticalScrollBar().setValue(scroll if keep_scroll else 0)
        self.stack.setCurrentIndex(0 if rows else 1)
        self.results.setText("משפחה אחת" if len(rows) == 1 else f"{len(rows):,} משפחות")
        self.summary.setText(f"{len(visible):,} משפחות  ·  {sum(f['count'] for f in visible):,} סגנונות")
        self.reset.setEnabled(
            bool(
                self.search.text()
                or self.favorites.isChecked()
                or self.language.currentIndex()
                or self.status.currentIndex()
            )
        )
        if not rows:
            if self.scope and not visible:
                self.empty_title.setText("לא נמצאו גופנים להצגה")
                self.empty_note.setText("התיקייה אינה מכילה גופני TTF, OTF, TTC או OTC שניתן לקרוא.")
                self.empty_button.setText("בחירת תיקייה אחרת")
            elif visible and missing_filter and not any(f["missing"] for f in visible):
                self.empty_title.setText("לכל הסגנונות נמצא קובץ זמין")
                self.empty_note.setText("המסנן מציג רק משפחות שבהן קובץ של סגנון לא נמצא במיקום השמור.")
                self.empty_button.setText("ניקוי מסננים")
            elif visible:
                self.empty_title.setText("אין גופנים מתאימים")
                self.empty_note.setText("אפשר לשנות את החיפוש או לנקות את המסננים.")
                self.empty_button.setText("ניקוי מסננים")
            else:
                self.empty_title.setText("הספרייה עדיין ריקה")
                self.empty_note.setText("גררו לכאן קבצים או תיקיות, או בחרו גופנים מהמחשב.")
                self.empty_button.setText("הוספת קבצים")
            self.empty_button.setVisible(not self.busy or self.can_open())
        self.update_selection()

    def on_selection(self, selected, deselected):
        for index in deselected.indexes():
            self.chosen.pop(index.data(), None)
        for index in selected.indexes():
            row = index.data(FontListModel.FamilyRole)
            self.chosen[row["family"]] = row
        self.update_selection()

    def update_selection(self):
        count = len(self.chosen)
        self.selection_hint.setText(
            "סמנו גופנים להשוואה"
            if not count
            else "אפשר להשוות עד 8 משפחות"
            if count > 8
            else f"נבחרו {count} מתוך 8"
        )
        self.clear_btn.setVisible(bool(count))
        self.compare_btn.setVisible(bool(count))
        self.compare_btn.setEnabled(2 <= count <= 8)
        self.compare_btn.setToolTip(
            "\n".join(list(self.chosen)[:8]) if count else "השוואת עד 8 משפחות · Ctrl+Enter"
        )

    def clear_selection(self):
        self.chosen.clear()
        self.list.clearSelection()
        self.update_selection()

    def compare_selected(self):
        if 2 <= len(self.chosen) <= 8:
            dialog = CompareDialog(self, list(self.chosen.values()))
            dialog.exec()
            dialog.deleteLater()

    def try_selected(self):
        row = self.list.currentIndex().data(FontListModel.FamilyRole)
        if row:
            self.try_family(row)

    def try_family(self, row):
        if not any(not f["missing"] for f in row["faces"]):
            QMessageBox.information(self, "אין קובץ זמין", "יש לייבא את הגופן מחדש.")
            return
        dialog = TryDialog(self, row)
        dialog.exec()
        dialog.deleteLater()

    def favorite_selected(self):
        row = self.list.currentIndex().data(FontListModel.FamilyRole)
        if row:
            self.toggle_favorite(row)

    def toggle_favorite(self, row):
        if self.preview_dir:
            self.statusBar().showMessage("לשמירת מועדפים יש לייבא את התיקייה לספרייה.")
            return
        try:
            value = self.db.toggle_favorite(row["family"])
            if self.busy:
                self.favorite_changes[row["family"]] = value
        except (OSError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "לא ניתן לעדכן מועדפים", str(exc))
            return
        for item in self.catalog:
            if item["family"] == row["family"]:
                item["favorite"] = value
                break
        self.refresh(keep_scroll=True)

    def context_menu(self, pos):
        row = self.list.indexAt(pos).data(FontListModel.FamilyRole)
        if not row:
            return
        menu = QMenu(self)
        test = menu.addAction("התנסות בגופן")
        favorite = menu.addAction("הסרה מהמועדפים" if row["favorite"] else "הוספה למועדפים")
        install = menu.addAction("גרסאות והתקנה…")
        install.setEnabled(
            (bool(row.get("whole", row)["installable"]) or bool(row["updates"]))
            and not self.busy
            and not self.preview_dir
        )
        favorite.setEnabled(not self.preview_dir)
        menu.addSeparator()
        copy = menu.addAction("העתקת שם המשפחה")
        face = next(f for f in files_in(row) if f["sha256"] == row["digest"])
        source = face["source_path"]
        folder = menu.addAction("פתיחת תיקיית הגופן")
        folder.setEnabled(bool(row["path"]))
        origin = menu.addAction("פתיחת תיקיית המקור") if source and source != row["path"] else None
        details = menu.addAction("פרטי המשפחה")
        chosen = menu.exec(self.list.viewport().mapToGlobal(pos))
        if chosen == test:
            self.try_family(row)
        elif chosen == favorite:
            self.toggle_favorite(row)
        elif chosen == install:
            self.install_family(row)
        elif chosen == copy:
            QApplication.clipboard().setText(row["family"])
        elif chosen == folder:
            self.open_directory(Path(row["path"]).parent)
        elif origin is not None and chosen == origin:
            self.open_directory(Path(source).parent)
        elif chosen == details:
            self.install_family(row)
        menu.deleteLater()

    def open_directory(self, directory):
        directory = Path(directory)
        if directory.is_dir():
            if os.name == "nt":
                try:
                    os.startfile(str(directory))
                    return True
                except OSError:
                    pass
            if QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
                return True
        error = QMessageBox(self)
        error.setWindowTitle("לא ניתן לפתוח את התיקייה")
        error.setTextFormat(Qt.PlainText)
        error.setText("בדקו שהתיקייה קיימת ושיש הרשאת גישה אליה.")
        error.setInformativeText(str(directory))
        copy = error.addButton("העתקת הנתיב", QMessageBox.ActionRole)
        error.addButton("סגירה", QMessageBox.RejectRole)
        error.exec()
        if error.clickedButton() == copy:
            QApplication.clipboard().setText(str(directory))
        return False

    def persist(self):
        self.save_timer.stop()
        try:
            save_settings(self.settings)
        except OSError as exc:
            self.statusBar().showMessage(f"שמירת ההגדרות נכשלה · {exc}")

    def set_busy(self, busy, cancellable=True):
        self.busy = busy
        if not busy:
            self.activity = None
        for widget in (self.scan_btn, self.files_btn, self.scope_import):
            widget.setEnabled(self.can_open())
        self.scope_exit.setEnabled(not busy or self.activity == "automatic")
        self.rescan_btn.setEnabled(not busy and self.db is not None)
        self.cancel_btn.setVisible(busy and cancellable)
        self.cancel_btn.setEnabled(busy and cancellable)
        self.progress.setVisible(busy)
        if busy:
            self.progress.setRange(0, 0)
        self.empty_button.setEnabled(self.can_open() or bool(self.catalog) or not busy)
        if self.db is not None and not self.model.items:
            self.empty_button.setVisible(not busy or self.can_open())

    def start_worker(self, work, finished):
        worker = Worker(work)
        worker.signals.progress.connect(self.on_progress)
        worker.signals.done.connect(finished)
        worker.signals.error.connect(self.worker_error)
        self.pool.start(worker)

    def initialize_database(self):
        if self.closing:
            return
        self.activity = "startup"
        self.set_busy(True, False)
        stop = self.stopping

        def open_catalog(progress):
            db = Database()
            try:
                if os.name == "nt":
                    db.refresh_installations(stop, progress=progress)
                return db, db.catalog(stop)
            except Exception:
                db.close()
                raise

        self.start_worker(open_catalog, self.initial_database_loaded)

    def initial_database_loaded(self, result):
        self.db, self.catalog = result
        self.set_busy(False)
        if self.closing:
            self.close()
            return
        self.refresh()
        self.statusBar().showMessage(
            "גררו קבצים או תיקיות לייבוא   ·   לחצו על מספר הסגנונות כדי לראות את כל המשקלים"
        )
        self.maintenance.start()
        self.start_pending()

    def scan_default_locations(self):
        if self.closing:
            return
        if self.scope:
            return
        if self.busy or self.picker or QApplication.activeModalWidget():
            self.maintenance.start()
            return
        age = time.time() - self.settings["last_system_scan"]
        self.run_scan(
            [LIBRARY_DIR],
            automatic=True,
            reconcile=True,
            include_installed=os.name == "nt" and not 0 <= age < 7 * 86400,
        )

    def can_open(self):
        return (
            not self.closing
            and self.pending is None
            and (self.activity in ("startup", "automatic") or (not self.busy and self.db is not None))
        )

    def choose_folder(self):
        if not self.can_open():
            return
        if self.picker:
            self.picker.raise_()
            return
        last = self.settings.get("last_folder")
        picker = FolderPicker(self, Path(last) if last and Path(last).is_dir() else Path.home())
        self.picker = picker
        picker.finished.connect(self.folder_picked)
        picker.open()

    def folder_picked(self, result):
        picker, self.picker = self.picker, None
        if result == QDialog.Accepted and picker.folder and not self.closing:
            self.settings["last_folder"] = str(picker.folder)
            self.save_timer.start()
            self.request_import([picker.folder], preview=picker.preview_only)
        picker.deleteLater()

    def choose_files(self):
        if not self.can_open():
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "בחירת גופנים",
            self.settings.get("last_folder") or str(Path.home()),
            "קובצי גופנים (*.ttf *.otf *.ttc *.otc)",
        )
        if paths:
            self.request_import([Path(p) for p in paths])

    @staticmethod
    def drop_paths(event):
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        return [path for path in paths if path.is_dir() or path.suffix.lower() in EXTENSIONS]

    def dragEnterEvent(self, event):
        if self.can_open() and self.drop_paths(event):
            event.setDropAction(Qt.CopyAction)
            event.accept()

    def dropEvent(self, event):
        paths = self.drop_paths(event)
        if paths and self.can_open():
            event.setDropAction(Qt.CopyAction)
            event.accept()
            self.request_import(paths)

    def request_import(self, roots, *, preview=False):
        if not self.can_open() or not roots:
            return
        if self.activity in ("startup", "automatic"):
            self.pending = (roots, preview)
            self.scan_btn.setEnabled(False)
            self.files_btn.setEnabled(False)
            self.scope_import.setEnabled(False)
            if self.activity == "automatic":
                self.cancel_event.set()
                self.cancel_btn.setEnabled(False)
            self.statusBar().showMessage("מכין את התיקייה לפתיחה…")
            return
        self.run_scan(roots, preview=preview)

    def start_pending(self):
        if self.pending and not self.closing:
            roots, preview = self.pending
            self.pending = None
            self.run_scan(roots, preview=preview)
            return True
        return False

    def rescan(self):
        if self.db and not self.busy:
            if self.scope:
                self.request_import(self.scope["roots"], preview=bool(self.preview_dir))
            else:
                self.maintenance.stop()
                self.run_scan([LIBRARY_DIR], reconcile=True, include_installed=os.name == "nt")

    def run_scan(self, roots, *, automatic=False, reconcile=False, include_installed=False, preview=False):
        if self.busy or self.db is None or self.closing:
            return
        self.cancel_event.clear()
        self.activity = "automatic" if automatic else "scan"
        self.set_busy(True)
        self.statusBar().showMessage("מאתר קובצי גופנים…")
        self.details_btn.hide()
        db, cancel, stop = self.db, self.cancel_event, self.stopping
        known = self.catalog

        def work(progress):
            workspace = (
                tempfile.TemporaryDirectory(prefix="FontStudio-", ignore_cleanup_errors=True)
                if preview
                else None
            )
            target = db
            try:
                if workspace:
                    target = Database(preview_dir=Path(workspace.name))
                elif not automatic:
                    db.backup(cancel)
                result = scan_fonts(
                    target,
                    roots,
                    cancel,
                    progress,
                    reconcile=reconcile,
                    include_installed=include_installed,
                    cache_db=db,
                )
                result.update(
                    automatic=automatic,
                    reconcile=reconcile,
                    include_installed=include_installed,
                    roots=roots,
                    workspace=workspace,
                )
                if stop.is_set() or (cancel.is_set() and (automatic or preview)):
                    return result, []
                if os.name == "nt" and not reconcile and not result["cancelled"]:
                    # A folder can open before the first automatic system scan has run.
                    target.refresh_installations(cancel, cache_db=db)
                    if cancel.is_set():
                        result["cancelled"] = True
                        if preview or stop.is_set():
                            return result, []
                if automatic and not result["changed"]:
                    return result, None
                catalog = target.catalog(stop)
                if preview and os.name != "nt":
                    installed = {f["sha256"] for group in known for f in files_in(group) if f["installed"]}
                    for group in catalog:
                        for f in files_in(group):
                            f["installed"] = int(f["sha256"] in installed)

                return result, catalog
            except ScanCancelled:
                return dict(cancelled=True, workspace=workspace, automatic=automatic), []
            finally:
                if target is not db:
                    target.close()

        self.start_worker(work, self.scan_done)

    def cancel_scan(self):
        self.cancel_event.set()
        self.cancel_btn.setEnabled(False)
        self.statusBar().showMessage("עוצר את הסריקה…")

    def on_progress(self, current, total, message):
        if self.closing or self.cancel_event.is_set():
            return
        self.progress.setRange(0, max(1, total))
        self.progress.setValue(current)
        self.statusBar().showMessage(message)

    def apply_favorite_changes(self):
        # A favorite can change after the scan worker has taken its snapshot.
        if self.favorite_changes:
            for family in self.catalog:
                if family["family"] in self.favorite_changes:
                    family["favorite"] = self.favorite_changes[family["family"]]
            self.favorite_changes.clear()

    def load_catalog(self, catalog):
        self.catalog = catalog
        self.apply_favorite_changes()
        self.fonts.clear()
        # A selection can span searches. Keep the exact face originally picked.
        by_name = {r["family"]: r for r in catalog}
        for name, selected in list(self.chosen.items()):
            family = by_name.get(name)
            match = (
                next(
                    (f for f in files_in(family) if f["sha256"] == selected["digest"] and not f["missing"]),
                    None,
                )
                if family
                else None
            )
            if match:
                selected["path"] = match["path"]
            else:
                del self.chosen[name]
        self.refresh(keep_scroll=True)

    def release_preview(self):
        self.preview_catalog = []
        if self.preview_dir:
            try:
                self.preview_dir.cleanup()
            except OSError as exc:
                self.statusBar().showMessage(f"לא ניתן לנקות קבצים זמניים · {exc}")
            self.preview_dir = None

    def show_scope(self, result, catalog):
        if not self.scope:
            self.saved_filters = (
                self.search.text(),
                self.language.currentIndex(),
                self.status.currentIndex(),
                self.favorites.isChecked(),
                self.list.verticalScrollBar().value(),
            )
        self.clear_selection()
        self.list.samples.clear()
        self.fonts.clear()
        self.release_preview()
        self.scope = result
        self.preview_dir = result["workspace"]
        if self.preview_dir:
            self.preview_catalog = catalog
        else:
            self.catalog = catalog
            self.apply_favorite_changes()
        roots = result["roots"]
        path = roots[0]
        label = (path.name or str(path)) if len(roots) == 1 else f"{len(roots)} פריטים"
        mode = "תצוגה ללא העתקה" if self.preview_dir else "תוצאות הייבוא"
        self.scope_label.setText(f"{mode}   ·   {label}")
        self.scope_label.setToolTip("\n".join(map(str, roots)))
        self.scope_import.setVisible(bool(self.preview_dir and result["matched"]))
        self.scope_bar.show()
        self.setWindowTitle(f"{APP_TITLE} — {label} ({result['found']} קובצי גופן) · {mode}")
        self.rescan_btn.setText("רענון התיקייה")
        with QSignalBlocker(self.search), QSignalBlocker(self.language), QSignalBlocker(self.status):
            self.search.clear()
            self.status.setCurrentIndex(0)
            # Keep the selected language on preview, refresh and import. If
            # none of the folder files are Hebrew, show what was actually opened.
            if self.language.currentData() == "he" and not any(
                '"he"' in f["languages"] and f["sha256"] in result["matched"]
                for group in catalog
                for f in files_in(group)
            ):
                self.language.setCurrentIndex(self.language.findData("all"))
            self.favorites.setChecked(False)
        self.favorites.setEnabled(not self.preview_dir)
        self.refresh()
        if self.scope_import.isVisible():
            self.scope_import.setFocus()

    def leave_scope(self):
        if not self.scope:
            return
        self.clear_selection()
        self.list.samples.clear()
        self.fonts.clear()
        self.release_preview()
        self.scope = None
        self.setWindowTitle(APP_TITLE)
        self.scope_bar.hide()
        self.rescan_btn.setText("סריקה מחדש")
        self.favorites.setEnabled(True)
        query, language, status, favorite, scroll = self.saved_filters
        with QSignalBlocker(self.search), QSignalBlocker(self.language), QSignalBlocker(self.status):
            self.search.setText(query)
            self.language.setCurrentIndex(language)
            self.status.setCurrentIndex(status)
            self.favorites.setChecked(favorite)
        self.refresh()
        self.list.doItemsLayout()
        self.list.verticalScrollBar().setValue(scroll)
        self.statusBar().showMessage("ספריית הגופנים")
        self.details_btn.hide()
        if self.maintenance_due:
            self.maintenance.start()

    def import_preview(self):
        if self.scope and self.preview_dir:
            self.request_import(self.scope["roots"])

    def open_scope(self):
        if self.scope:
            root = self.scope["roots"][0]
            self.open_directory(root if root.is_dir() else root.parent)

    def show_errors(self):
        info = QMessageBox(self)
        info.setWindowTitle("פריטי הסריקה שדולגו")
        info.setTextFormat(Qt.PlainText)
        info.setText("\n".join(self.last_errors))
        info.exec()

    def scan_done(self, payload):
        result, catalog = payload
        self.set_busy(False)
        if self.closing or result.get("cancelled"):
            if result.get("workspace"):
                result["workspace"].cleanup()
            if self.closing:
                self.close()
                return
            if not result.get("automatic") and catalog:
                self.load_catalog(catalog)
            self.statusBar().showMessage("הסריקה בוטלה. גופנים שנשמרו בספרייה זמינים לשימוש.")
            if self.start_pending():
                self.maintenance.start()
            return
        if self.start_pending():
            self.maintenance.start()
            return
        if result["reconcile"]:
            self.maintenance_due = False
            if catalog is not None:
                self.load_catalog(catalog)
            if not result["skipped"]:
                self.settings["last_scan_done"] = True
            if result["system_complete"]:
                self.settings["last_system_scan"] = time.time()
            self.persist()
        else:
            self.show_scope(result, catalog)
        self.last_errors = result["errors"]
        self.details_btn.setVisible(bool(self.last_errors))
        if result.get("workspace"):
            styles = sum(r["count"] for r in catalog)
            text = f"נמצאו {result['found']:,} קבצים  ·  {styles:,} סגנונות בתצוגה  ·  דולגו {result['skipped']:,}"
        else:
            text = (
                f"נסרקו {result['found']:,} קבצים  ·  נוספו {result['imported']:,}  ·  קיימים {result['duplicates']:,}"
                f"  ·  דולגו {result['skipped']:,}"
            )
        if result["include_installed"] and not result["system_complete"]:
            text += "  ·  בדיקת ההתקנות חלקית"
        self.statusBar().showMessage(text)

    def worker_error(self, err):
        self.set_busy(False)
        if self.closing:
            self.close()
            return
        if self.db is not None and self.start_pending():
            return
        if self.db is None:
            self.results.setText("הספרייה לא נטענה")
            self.empty_title.setText("לא ניתן לפתוח את הספרייה")
            self.empty_note.setText("בדקו את הרשאות הכתיבה בתיקיית הנתונים ונסו שוב.")
            self.empty_button.setText("ניסיון נוסף")
            self.empty_button.show()
        self.statusBar().showMessage("הפעולה נכשלה")
        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Warning)
        msg.setWindowTitle("שגיאה")
        msg.setTextFormat(Qt.PlainText)
        msg.setText("לא ניתן להשלים את הפעולה")
        msg.setInformativeText(err.strip().splitlines()[-1])
        msg.setDetailedText(err)
        msg.exec()

    def install_family(self, row):
        dialog = WeightsDialog(self, row)
        group = dialog.group
        accepted = dialog.exec() == QDialog.Accepted
        faces = dialog.installation_files() if accepted else []
        update = dialog.update_pair
        dialog.deleteLater()
        if not accepted or self.preview_dir or self.busy or self.closing or os.name != "nt":
            return
        if not faces:
            return
        self.activity = "install"
        self.set_busy(True, False)
        self.statusBar().showMessage("מתקין גופנים…")
        db = self.db
        stop = self.stopping

        def work(progress):
            db.backup()
            errors = []
            count = 0
            for i, face in enumerate(faces, 1):
                if stop.is_set():
                    break
                progress(i - 1, len(faces), f"מתקין {i} מתוך {len(faces)}  ·  {face['weight']}")
                try:
                    if update:
                        update_windows_font(*update)
                        db.mark_installed(face["sha256"], previous=update[0]["sha256"])
                    else:
                        install_windows_font(face)
                        db.mark_installed(face["sha256"])
                    count += 1
                except (OSError, ValueError) as exc:
                    errors.append(f"{face['weight']} · {exc}")
            if count and not stop.is_set():
                notify_font_change()
            return count, errors, db.catalog(stop), group["family"], update

        self.start_worker(work, self.install_done)

    def install_done(self, result):
        count, errors, catalog, name, update = result
        self.set_busy(False)
        if self.closing:
            self.close()
            return
        self.load_catalog(catalog)
        family = next(r for r in catalog if r["family"] == name)
        text = f"{name}  ·  נוספו {count}  ·  מותקנים {family['installed']} מתוך {family['count']} משקלים"
        if update and count:
            text = f"{name}  ·  {update[1]['subfamily']} עודכן לגרסה {version_name(update[1])}. ייתכן שיש לפתוח יישומים מחדש."
        elif update:
            text = f"{name}  ·  עדכון הגרסה נכשל"
        self.statusBar().showMessage(text)
        if errors:
            message = QMessageBox(self)
            message.setWindowTitle("עדכון הגרסה נכשל" if update else "לא כל המשקלים הותקנו")
            message.setIcon(QMessageBox.Warning)
            message.setTextFormat(Qt.PlainText)
            message.setText(text)
            message.setInformativeText("\n".join(errors[:5]))
            message.setDetailedText("\n".join(errors))
            message.exec()

    def check_for_updates(self, manual=False):
        if os.name != "nt" or not getattr(sys, "frozen", False):
            if manual:
                QMessageBox.information(self, "בדיקת עדכונים", "בדיקת עדכונים זמינה בקובץ ההפעלה של Font Studio.")
            return
        if self.update_check_running or self.update_download_running:
            if manual:
                self.statusBar().showMessage("בדיקת עדכונים או הורדה כבר מתבצעת.")
            return
        build = installed_build()
        if build <= 0:
            if manual:
                QMessageBox.warning(self, "בדיקת עדכונים", "לא ניתן לזהות את מספר הבנייה של קובץ ההפעלה.")
            return
        self.update_check_running = True
        self.update_check_manual = manual
        if manual:
            self.statusBar().showMessage("בודק אם קיימת גרסה חדשה…")
        worker = UpdateCheckWorker(build)
        self.update_worker = worker
        worker.signals.finished.connect(self.update_check_finished)
        worker.signals.failed.connect(self.update_check_failed)
        self.pool.start(worker)

    def update_check_finished(self, info):
        manual = self.update_check_manual
        self.update_check_running = False
        self.update_worker = None
        if info is None:
            if manual:
                QMessageBox.information(
                    self, "Font Studio",
                    "לא נמצאה בנייה חדשה יותר.\\nבנייה מותקנת: {}.\\nערוץ עדכונים: {}.".format(installed_build(), update_channel())
                )
            return
        answer = QMessageBox.question(
            self, "עדכון זמין ל־Font Studio",
            f"קיימת בנייה חדשה: {info.build}.\nהבנייה המותקנת: {installed_build()}.\n\nלהוריד ולאמת את העדכון כעת?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        if answer != QMessageBox.Yes:
            return
        self.update_download_running = True
        self.update_action.setEnabled(False)
        self.statusBar().showMessage(f"מוריד את Font Studio · בנייה {info.build}…")
        worker = UpdateDownloadWorker(info, Path(sys.executable).resolve().parent)
        self.update_worker = worker
        worker.signals.finished.connect(self.update_download_finished)
        worker.signals.failed.connect(self.update_download_failed)
        self.pool.start(worker)

    def update_check_failed(self, error):
        manual = self.update_check_manual
        self.update_check_running = False
        self.update_worker = None
        if manual:
            QMessageBox.warning(self, "בדיקת עדכונים נכשלה", f"לא ניתן לבדוק עדכונים כרגע.\n\n{error}")

    def update_download_finished(self, downloaded):
        self.update_download_running = False
        self.update_worker = None
        self.update_action.setEnabled(True)
        QMessageBox.information(self, "העדכון מוכן", "הקובץ הורד ואומת בהצלחה. Font Studio תיסגר, תתעדכן ותופעל מחדש.")
        try:
            launch_update(downloaded, Path(sys.executable).resolve(), os.getpid(), sys.argv[1:])
            QApplication.quit()
        except Exception as exc:
            QMessageBox.warning(self, "לא ניתן להפעיל את העדכון", f"הקובץ אומת, אך ההחלפה לא התחילה.\n\n{exc}")

    def update_download_failed(self, error):
        self.update_download_running = False
        self.update_worker = None
        self.update_action.setEnabled(True)
        QMessageBox.warning(self, "הורדת העדכון נכשלה", f"התוכנה הנוכחית לא שונתה.\n\n{error}")

    def closeEvent(self, event):
        self.maintenance.stop()
        self.save_timer.stop()
        self.search_timer.stop()
        self.stopping.set()
        self.pending = None
        if self.picker is not None:
            self.picker.reject()
        if self.busy and not self.startup_timer.isActive():
            # Finish the current file before closing SQLite. Never wait on the UI thread.
            self.closing = True
            self.cancel_event.set()
            self.setEnabled(False)
            self.statusBar().showMessage("מסיים את הפעולה וסוגר…")
            event.ignore()
            return
        self.startup_timer.stop()
        self.search_timer.stop()
        self.persist()
        self.list.samples.shutdown()
        self.fonts.clear()
        self.release_preview()
        if self.db is not None:
            self.db.close()
            self.db = None
        event.accept()


def main():
    # A machine-readable probe lets CI verify metadata extracted by the frozen one-file EXE.
    if len(sys.argv) == 3 and sys.argv[1] == "--updater-diagnostics":
        payload = {"build": installed_build(), "channel": update_channel()}
        Path(sys.argv[2]).write_text(json.dumps(payload), encoding="utf-8")
        return
    # Give Windows a stable application identity so the taskbar uses the app icon.
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("shishko.FontStudio")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName(APP_NAME)
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    icon_base = Path(getattr(sys, "_MEIPASS", ROOT))
    icon_path = icon_base / "assets" / "fontstudio.ico"
    app_icon = QIcon(str(icon_path)) if icon_path.is_file() else QIcon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)
    # Construct and show the real window before opening SQLite or scanning fonts.
    win = FontStudio()
    if not app_icon.isNull():
        win.setWindowIcon(app_icon)
    win.show()
    # Check quietly after the window is visible; network access never blocks startup.
    if os.name == "nt" and getattr(sys, "frozen", False):
        QTimer.singleShot(15000, win.check_for_updates)
    # Windows "Open with" and dropping a folder on the executable use the same read-only preview.
    initial = [Path(value).absolute() for value in sys.argv[1:] if value and not value.startswith("-")]
    if initial:
        win.request_import(initial, preview=True)

    # Reinforce native Win32 taskbar icons after the HWND has been created.
    if sys.platform == "win32" and not app_icon.isNull():

        def apply_native_taskbar_icon():
            try:
                import ctypes
                from ctypes import wintypes

                hwnd = wintypes.HWND(int(win.winId()))
                user32 = ctypes.windll.user32
                # Windows icon handles are pointer-sized on x64.
                user32.LoadImageW.argtypes = (
                    wintypes.HINSTANCE,
                    wintypes.LPCWSTR,
                    wintypes.UINT,
                    ctypes.c_int,
                    ctypes.c_int,
                    wintypes.UINT,
                )
                user32.LoadImageW.restype = wintypes.HANDLE
                user32.SendMessageW.argtypes = (
                    wintypes.HWND,
                    wintypes.UINT,
                    wintypes.WPARAM,
                    wintypes.LPARAM,
                )
                user32.SendMessageW.restype = ctypes.c_ssize_t
                big_size = (user32.GetSystemMetrics(11), user32.GetSystemMetrics(12))
                small_size = (user32.GetSystemMetrics(49), user32.GetSystemMetrics(50))
                handles = []
                for icon_size, slot in ((big_size, 1), (small_size, 0)):
                    handle = user32.LoadImageW(None, str(icon_path), 1, icon_size[0], icon_size[1], 0x0010)
                    if handle:
                        user32.SendMessageW(hwnd, 0x0080, slot, handle)
                        handles.append(handle)
                win._taskbar_icon_handles = handles
            except Exception:
                pass

        QTimer.singleShot(250, apply_native_taskbar_icon)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
