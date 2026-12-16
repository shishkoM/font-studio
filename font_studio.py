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
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QRect,
    QRunnable,
    QSignalBlocker,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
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
    QPalette,
    QPen,
    QPixmap,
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
    filter_catalog,
    folder_catalog,
    install_windows_font,
    notify_font_change,
    scan_fonts,
)

APP_NAME = "Font Studio"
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
    "preview_color": "#4e3a98",
    "dark_preview_color": "#cfbfff",
    "last_scan_done": False,
    "last_system_scan": 0,
    "language": "all",
    "last_folder": "",
}


def load_settings():
    settings = DEFAULT_SETTINGS.copy()
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return settings
        for key, default in settings.items():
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
            return item["family"]
        if role == Qt.ItemDataRole.AccessibleDescriptionRole:
            return f"{item['preview_subfamily']} · {status_text(item)}"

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


class PreviewFonts:
    """Share a bounded set of in-memory fonts across the list and both dialogs."""

    MAX_FONTS = 128
    MAX_BYTES = 96 * 1024 * 1024

    def __init__(self):
        self.cache = OrderedDict()
        self.cached_bytes = 0

    def get(self, face, size):
        path = face.get("path")
        if not path:
            return None
        if path in self.cache:
            self.cache.move_to_end(path)
        else:
            # Registering a file path lets Qt keep a Windows file mapping open
            # even after unregistering the font. Close the file before previewing.
            try:
                data = Path(path).read_bytes()
            except OSError:
                return None
            while self.cache and (
                len(self.cache) >= self.MAX_FONTS or self.cached_bytes + len(data) > self.MAX_BYTES
            ):
                self._evict_oldest()
            fid = QFontDatabase.addApplicationFontFromData(data)
            names = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
            used = len(data) if fid >= 0 else 0
            self.cache[path] = (fid, names, used)
            self.cached_bytes += used
        _, names, _ = self.cache[path]
        if not names:
            return None
        family = next((n for n in names if n.casefold() == face["family"].casefold()), names[0])
        font = QFont(family, size)
        font.setStyleName(face.get("preview_subfamily") or face.get("subfamily", ""))
        return font

    def _evict_oldest(self):
        _, (fid, _, used) = self.cache.popitem(last=False)
        if fid >= 0:
            QFontDatabase.removeApplicationFont(fid)
        self.cached_bytes -= used

    def clear(self):
        while self.cache:
            self._evict_oldest()


class FamilyDelegate(QStyledItemDelegate):
    """Compute paint and hit areas together, including after a zoom or resize."""

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner

    def sizeHint(self, option, index):
        px = self.owner.preview_slider.value() * self.owner.logicalDpiY() / 72
        return QSize(650, max(96, int(px * 1.65) + 24))

    @staticmethod
    def areas(rect):
        cy = rect.center().y()
        left = rect.left() + 14
        meta_width = max(165, min(240, rect.width() // 5))
        edge = rect.right() - meta_width - 52
        return {
            "try": QRect(left, cy - 17, 70, 34),
            "install": QRect(left + 78, cy - 17, 76, 34),
            "favorite": QRect(left + 162, cy - 17, 34, 34),
            "preview": QRect(left + 212, rect.top() + 6, edge - left - 228, rect.height() - 12),
            "meta": QRect(edge + 12, cy - 34, meta_width - 10, 68),
            "check": QRect(rect.right() - 42, cy - 16, 32, 32),
        }

    def paint(self, painter, option, index):
        row = index.data(FontListModel.FamilyRole)
        if not row:
            return
        painter.save()
        try:
            self.draw_row(painter, option, row)
        finally:
            painter.restore()

    def draw_row(self, p, option, row):
        c = self.owner.colors
        rect = option.rect.adjusted(1, 4, -1, -4)
        p.setClipRect(rect)
        areas = self.areas(option.rect)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(c["accent"] if selected else c["line"]), 1))
        p.setBrush(QColor(c["tint"] if selected else c["hover"] if hovered else c["card"]))
        p.drawRoundedRect(rect, 12, 12)

        def label(box, text, size, color, bold=False, center=False):
            font = QFont(self.owner.font())
            font.setPixelSize(size)
            font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
            p.setFont(font)
            p.setPen(QColor(color))
            align = Qt.AlignCenter if center else Qt.AlignVCenter | Qt.AlignRight | Qt.AlignAbsolute
            p.drawText(box, align, QFontMetrics(font).elidedText(text, Qt.ElideRight, box.width()))

        check = areas["check"].adjusted(7, 7, -7, -7)
        p.setPen(QPen(QColor(c["accent"] if selected else c["sub"]), 1))
        p.setBrush(QColor(c["accent"] if selected else c["card"]))
        p.drawRoundedRect(check, 5, 5)
        if selected:
            label(check, "✓", 14, c["on_accent"], True, True)
        meta = areas["meta"]
        x, y, w = meta.x(), meta.y(), meta.width()
        label(QRect(x, y, w, 24), row["family"], 16, c["ink"], True)
        count = row["count"]
        styles = "סגנון אחד" if count == 1 else f"{count} סגנונות"
        label(QRect(x, y + 25, w, 20), f"{styles}  ·  \u2066{row['preview_subfamily']}\u2069", 13, c["sub"])
        status_color = c["warn"] if row["missing"] else c["success"] if row["installed"] else c["sub"]
        label(QRect(x, y + 47, w, 20), status_text(row), 12, status_color, True)
        p.setPen(QColor(c["line"]))
        p.drawLine(x - 12, y + 5, x - 12, y + 63)

        box = areas["preview"]
        if self.owner.preview_dir:
            box.setLeft(areas["try"].right() + 15)
        font = self.owner.fonts.get(row, self.owner.preview_slider.value())
        if font:
            sample = self.owner.sample_text(row)
            text = QFontMetrics(font).elidedText(sample, Qt.ElideRight, box.width())
            p.setFont(font)
            p.setPen(QColor(self.owner.preview_color()))
            p.drawText(
                box,
                Qt.AlignVCenter
                | Qt.AlignRight
                | Qt.AlignAbsolute
                | Qt.TextSingleLine
                | (
                    Qt.TextForceRightToLeft
                    if any("\u0590" <= ch <= "\u08ff" for ch in sample)
                    else Qt.TextForceLeftToRight
                ),
                text,
            )
        else:
            label(box, "קובץ התצוגה חסר" if not row["path"] else "לא ניתן להציג את הגופן", 14, c["warn"])

        for name, title in (("try", "התנסות"), ("install", "התקנה")):
            if self.owner.preview_dir and name != "try":
                return
            active = bool(font) if name == "try" else bool(row["installable"])
            if name == "install" and not active:
                title = "מותקן" if row["installed"] == count else "חסר"
            action = areas[name]
            hot = hovered and action.contains(self.owner.list.pointer)
            p.setPen(QColor(c["accent"] if hot and active else c["line"]))
            p.setBrush(QColor(c["tint"] if active and (name == "try" or hot) else c["card"]))
            p.drawRoundedRect(action, 8, 8)
            label(action, title, 13, c["accent"] if active else c["sub"], True, True)
        label(
            areas["favorite"],
            "★" if row["favorite"] else "☆",
            23,
            c["gold"] if row["favorite"] else c["sub"],
            False,
            True,
        )


class FamilyList(QListView):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.pointer = self.viewport().rect().topLeft()
        self.pressed_action = None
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

    def action_at(self, pos):
        index = self.indexAt(pos)
        if index.isValid():
            areas = FamilyDelegate.areas(self.visualRect(index))
            for key in (
                ("check", "try") if self.owner.preview_dir else ("check", "try", "install", "favorite")
            ):
                if areas[key].contains(pos):
                    return index, key
        return index, None

    def mouseMoveEvent(self, event):
        self.pointer = event.position().toPoint()
        index, key = self.action_at(self.pointer)
        self.viewport().setCursor(Qt.PointingHandCursor if key else Qt.ArrowCursor)
        if index.isValid():
            self.viewport().update(self.visualRect(index))
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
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
        elif key == "install" and row["installable"]:
            self.owner.install_family(row)

    def viewportEvent(self, event):
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QToolTip

        if event.type() == QEvent.ToolTip:
            index, key = self.action_at(event.pos())
            if index.isValid():
                row = index.data(FontListModel.FamilyRole)
                tip = {
                    "favorite": "הסרה מהמועדפים" if row["favorite"] else "הוספה למועדפים",
                    "check": "סימון להשוואה או ביטול הסימון",
                    "try": "התנסות בגופן · Enter",
                    "install": f"התקנת {row['installable']} משקלים זמינים"
                    if row["installable"]
                    else status_text(row),
                }
                QToolTip.showText(
                    event.globalPos(),
                    tip.get(key, row["family"] + " · " + row["preview_subfamily"]),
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
        for face in row["faces"]:
            if not face["missing"]:
                self.weight.addItem(face["weight"], face)
                if face["sha256"] == row["digest"]:
                    self.weight.setCurrentIndex(self.weight.count() - 1)
        top.addWidget(self.weight, 1)
        top.addWidget(QLabel("גודל"))
        self.size = QSpinBox()
        self.size.setRange(8, 160)
        self.size.setValue(owner.preview_slider.value())
        top.addWidget(self.size)
        layout.addLayout(top)
        self.text = QTextEdit()
        self.text.setAcceptRichText(False)
        self.text.setPlainText(owner.sample_text(row))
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
        self.weight.currentIndexChanged.connect(self.refresh)
        self.size.valueChanged.connect(self.refresh)
        self.refresh()
        self.text.setFocus()

    def refresh(self):
        face = self.weight.currentData()
        font = self.owner.fonts.get(face, self.size.value()) if face else None
        self.failure.setVisible(not font)
        self.text.setVisible(bool(font))
        if font:
            self.text.setFont(font)
            self.text.document().setDefaultFont(font)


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
            stack.addWidget(plain_label(row["family"] + "   ·   " + row["preview_subfamily"], "heading"))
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
    bg="#f3f5fb",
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


class FontStudio(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(str(Path(getattr(sys, "_MEIPASS", ROOT)) / "assets" / "fontstudio.ico")))
        self.resize(1180, 820)
        self.setMinimumSize(850, 570)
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
        self.maintenance_due = True
        self.maintenance = QTimer(self, singleShot=True, interval=1800)
        self.maintenance.timeout.connect(self.scan_default_locations)
        self.init_ui()
        self.apply_theme()
        self.update_selection()
        self.set_busy(True, cancellable=False)
        self.statusBar().showMessage("טוען את הספרייה…")
        self.startup_timer.start(0)

    def init_ui(self):
        central = QWidget()
        central.setObjectName("root")
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(24, 18, 24, 9)
        layout.setSpacing(11)
        header = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(self.windowIcon().pixmap(48, 48))
        header.addWidget(logo)
        heading = QVBoxLayout()
        heading.setSpacing(1)
        heading.addWidget(plain_label("ספריית הגופנים", "title"))
        self.summary = plain_label("Font Studio", "muted")
        heading.addWidget(self.summary)
        header.addLayout(heading)
        header.addStretch()
        self.scan_btn = button(
            "פתיחת תיקייה", self.choose_folder, "primary", "תצוגה או ייבוא כולל תיקיות משנה · Ctrl+Shift+O"
        )
        self.files_btn = button("הוספת קבצים", self.choose_files, tip="בחירת קובץ אחד או יותר · Ctrl+O")
        self.rescan_btn = button("סריקה מחדש", self.rescan, tip="רענון הספרייה וגופני Windows · F5")
        self.theme = button("", self.change_theme, "quiet")
        for control in (self.scan_btn, self.files_btn, self.rescan_btn, self.theme):
            header.addWidget(control)
        layout.addLayout(header)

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
        tools.setContentsMargins(14, 13, 14, 13)
        tools.setSpacing(10)
        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("חיפוש שם, סגנון או משקל…  Ctrl+F")
        self.search.setAccessibleName("חיפוש גופנים")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda: self.search_timer.start())
        filters.addWidget(self.search, 1)
        self.language = ComboBox()
        self.language.setAccessibleName("שפה")
        for code, label in LANGUAGE_LABELS:
            self.language.addItem(label, code)
        self.language.setCurrentIndex(max(0, self.language.findData(self.settings["language"])))
        self.language.currentIndexChanged.connect(self.change_language)
        filters.addWidget(self.language)
        self.status = ComboBox()
        self.status.setAccessibleName("מצב התקנה")
        for code, label in [
            ("all", "כל המצבים"),
            ("installed", "מותקנים במלואם"),
            ("partial", "מותקנים חלקית"),
            ("available", "זמינים להתקנה"),
            ("missing", "קבצים חסרים"),
        ]:
            self.status.addItem(label, code)
        self.status.currentIndexChanged.connect(self.refresh)
        filters.addWidget(self.status)
        self.favorites = button("★  מועדפים", self.refresh, tip="הצגת משפחות מועדפות בלבד")
        self.favorites.setCheckable(True)
        filters.addWidget(self.favorites)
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
        self.color_btn = button("צבע", self.choose_preview_color)
        preview.addWidget(self.color_btn)
        preview.addWidget(QLabel("  גודל"))
        self.preview_slider = QSlider(Qt.Horizontal)
        self.preview_slider.setAccessibleName("גודל תצוגה")
        self.preview_slider.setRange(14, 64)
        self.preview_slider.setValue(self.settings["preview_size"])
        self.preview_slider.setFixedWidth(120)
        self.preview_slider.valueChanged.connect(self.change_preview)
        preview.addWidget(self.preview_slider)
        self.size_label = plain_label(str(self.preview_slider.value()), "heading")
        self.size_label.setMinimumWidth(24)
        preview.addWidget(self.size_label)
        preview.addWidget(button("איפוס", self.reset_preview, "quiet", "איפוס הטקסט, הצבע והגודל"))
        tools.addLayout(preview)
        layout.addWidget(panel)

        above = QHBoxLayout()
        self.results = plain_label("טוען גופנים…", "heading")
        above.addWidget(self.results)
        self.sort = ComboBox()
        for key, text in (("name", "לפי שם"), ("latest", "נוספו לאחרונה"), ("count", "מספר סגנונות")):
            self.sort.addItem(text, key)
        self.sort.setAccessibleName("סדר תצוגה")
        self.sort.currentIndexChanged.connect(self.refresh)
        above.addWidget(self.sort)
        above.addStretch()
        self.selection_hint = plain_label("", "muted")
        above.addWidget(self.selection_hint)
        self.clear_btn = button("ביטול בחירה", self.clear_selection, "quiet")
        above.addWidget(self.clear_btn)
        self.compare_btn = button(
            "השוואה", self.compare_selected, "primary", "השוואת עד שמונה משפחות · Ctrl+Enter"
        )
        above.addWidget(self.compare_btn)
        layout.addLayout(above)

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
        self.library_btn = button(
            "תיקיית הספרייה",
            lambda: self.open_directory(LIBRARY_DIR),
            "quiet",
            "פתיחת מיקום קובצי הספרייה בסייר Windows",
        )
        self.details_btn = button("פרטי סריקה", self.show_errors, "quiet")
        self.details_btn.hide()
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().addPermanentWidget(self.cancel_btn)
        self.statusBar().addPermanentWidget(self.details_btn)
        self.statusBar().addPermanentWidget(self.library_btn)
        self.statusBar().setSizeGripEnabled(False)
        self.shortcuts = []
        for sequence, fn in (
            ("Ctrl+F", self.focus_search),
            ("Ctrl+O", self.choose_files),
            ("Ctrl+Shift+O", self.choose_folder),
            ("F5", self.rescan),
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
        QListView#fontList {border:none; outline:none; background:transparent;}
        QSlider::groove:horizontal, QProgressBar {height:5px; border:none; background:%(line)s; border-radius:2px;}
        QSlider::sub-page:horizontal, QProgressBar::chunk {background:%(accent)s; border-radius:2px;}
        QSlider::handle:horizontal {background:%(accent)s; margin:-5px 0; width:15px; border-radius:7px;}
        QScrollBar:vertical {border:none; background:transparent; width:12px;}
        QScrollBar::handle:vertical {background:%(sub)s; border-radius:4px; margin:2px; min-height:32px;}
        QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
        QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:transparent;}
        QStatusBar::item {border:none;}
        """
            % c
        )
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
        swatch = QPixmap(15, 15)
        swatch.fill(QColor(self.preview_color()))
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
        if lang == "all":
            lang = next((k for k in LANGUAGE_SAMPLES if f'"{k}"' in row["languages"]), "he")
        if self.sample_mode.currentIndex() == 1:
            if lang == "he":
                return SAMPLE_ALPHABET
            if lang == "en":
                return "ABCDEFGHIJKLMNOPQRSTUVWXYZ abcdefghijklmnopqrstuvwxyz"
        return LANGUAGE_SAMPLES.get(lang, SAMPLE_SENTENCE)

    def focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def change_language(self):
        if not self.scope:
            self.settings["language"] = self.language.currentData()
        self.save_timer.start()
        self.refresh()

    def reset_filters(self):
        with QSignalBlocker(self.search), QSignalBlocker(self.status), QSignalBlocker(self.language):
            self.search.clear()
            self.status.setCurrentIndex(0)
            self.language.setCurrentIndex(0)
            self.favorites.setChecked(False)
        self.change_language()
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
            visible = (
                self.preview_catalog
                if self.preview_dir
                else folder_catalog(self.catalog, self.scope["matched"])
            )
        rows = filter_catalog(
            visible,
            self.search.text(),
            self.favorites.isChecked(),
            self.language.currentData(),
            self.status.currentData(),
            self.sort.currentData(),
        )
        selection = self.list.selectionModel()
        scroll = self.list.verticalScrollBar().value()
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
        self.list.verticalScrollBar().setValue(scroll if keep_scroll else 0)
        self.stack.setCurrentIndex(0 if rows else 1)
        self.results.setText(f"{len(rows):,} משפחות")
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
        install = menu.addAction("התקנת המשקלים הזמינים…")
        install.setEnabled(bool(row["installable"]) and not self.busy and not self.preview_dir)
        favorite.setEnabled(not self.preview_dir)
        menu.addSeparator()
        copy = menu.addAction("העתקת שם המשפחה")
        face = next(f for f in row["faces"] if f["sha256"] == row["digest"])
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
            info = QMessageBox(self)
            info.setWindowTitle("פרטי המשפחה")
            info.setTextFormat(Qt.PlainText)
            info.setText(row["family"] + "  ·  " + status_text(row))
            info.setInformativeText("\n".join(f"{f['weight']} — {f['path']}" for f in row["faces"]))
            info.exec()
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
        self.statusBar().showMessage("לייבוא מהיר אפשר לגרור קבצים ותיקיות לחלון")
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
                    target, roots, cancel, progress, reconcile=reconcile, include_installed=include_installed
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
                catalog = target.catalog(stop)
                if preview:
                    installed = {f["sha256"] for group in known for f in group["faces"] if f["installed"]}
                    for group in catalog:
                        for f in group["faces"]:
                            f["installed"] = int(f["sha256"] in installed)
                    catalog = folder_catalog(catalog, result["matched"])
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
                    (f for f in family["faces"] if f["sha256"] == selected["digest"] and not f["missing"]),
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
        self.setWindowTitle(f"{APP_NAME} — {label} ({len(result['matched'])})")
        self.rescan_btn.setText("רענון התיקייה")
        with QSignalBlocker(self.search), QSignalBlocker(self.language), QSignalBlocker(self.status):
            self.search.clear()
            self.status.setCurrentIndex(0)
            self.language.setCurrentIndex(0)
            self.favorites.setChecked(False)
        self.favorites.setEnabled(not self.preview_dir)
        self.refresh()
        if self.scope_import.isVisible():
            self.scope_import.setFocus()

    def leave_scope(self):
        if not self.scope:
            return
        self.clear_selection()
        self.fonts.clear()
        self.release_preview()
        self.scope = None
        self.setWindowTitle(APP_NAME)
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
            text = f"נמצאו {result['found']:,} קבצים  ·  {len(result['matched']):,} גופנים בתצוגה  ·  דולגו {result['skipped']:,}"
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
        if self.preview_dir:
            self.statusBar().showMessage("להתקנת גופנים בחרו תחילה בייבוא לספרייה.")
            return
        if self.busy:
            self.statusBar().showMessage("ניתן להתקין גופנים בסיום הסריקה")
            return
        if os.name != "nt":
            QMessageBox.information(self, "התקנת גופנים", "ההתקנה זמינה ב־Windows בלבד.")
            return
        faces = [f for f in row["faces"] if not f["installed"] and not f["missing"]]
        if not faces:
            return
        confirm = QMessageBox(self)
        confirm.setWindowTitle("אישור התקנה")
        confirm.setTextFormat(Qt.PlainText)
        confirm.setText(f"להתקין עבור המשתמש הנוכחי את המשקלים הזמינים של {row['family']}?")
        confirm.setInformativeText("\n".join("• " + f["weight"] for f in faces))
        accept = confirm.addButton("התקנה", QMessageBox.AcceptRole)
        cancel = confirm.addButton("ביטול", QMessageBox.RejectRole)
        confirm.setDefaultButton(cancel)
        confirm.exec()
        if confirm.clickedButton() != accept or self.busy:
            return
        self.activity = "install"
        self.set_busy(True, False)
        self.statusBar().showMessage("מתקין גופנים…")
        db = self.db
        stop = self.stopping

        def work(progress):
            db.backup()
            errors = []
            for face in faces:
                if stop.is_set():
                    break
                try:
                    install_windows_font(face)
                    db.mark_installed(face["sha256"])
                except (OSError, ValueError) as exc:
                    errors.append(f"{face['weight']} · {exc}")
            count = len(faces) - len(errors)
            if count and not stop.is_set():
                notify_font_change()
            return count, errors, db.catalog(stop)

        self.start_worker(work, self.install_done)

    def install_done(self, result):
        count, errors, catalog = result
        self.set_busy(False)
        if self.closing:
            self.close()
            return
        self.load_catalog(catalog)
        text = f"נרשמו {count} גופנים למשתמש הנוכחי. ייתכן שיהיה צורך להפעיל יישומים מחדש."
        self.statusBar().showMessage(text)
        if errors:
            QMessageBox.warning(self, "שגיאה בהתקנה", text + "\n" + "\n".join(errors))
        else:
            QMessageBox.information(self, "ההתקנה הושלמה", text)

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
        self.fonts.clear()
        self.release_preview()
        if self.db is not None:
            self.db.close()
            self.db = None
        event.accept()


def main():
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
