"""Folder chooser with a visible destination, typed paths and no shell extensions."""

from pathlib import Path

from PySide6.QtCore import QDir, QStandardPaths, Qt
from PySide6.QtWidgets import (
    QDialog,
    QFileSystemModel,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QVBoxLayout,
)

from font_library import EXTENSIONS


class FolderPicker(QDialog):
    def __init__(self, parent, initial):
        super().__init__(parent)
        self.setWindowTitle("פתיחת תיקיית גופנים")
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(730, 490)
        self.setMinimumSize(560, 360)
        self.folder = None
        self.preview_only = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)
        heading = QLabel("בחירת תיקייה")
        heading.setObjectName("title")
        layout.addWidget(heading)

        def action(bar, text, callback, primary=False):
            btn = QPushButton(text)
            btn.setAutoDefault(False)
            if primary:
                btn.setObjectName("primary")
            btn.clicked.connect(callback)
            bar.addWidget(btn)
            return btn

        places = QHBoxLayout()
        action(places, "מחשב זה", lambda: self.navigate(None))
        for label, location in (
            ("בית", QStandardPaths.HomeLocation),
            ("שולחן העבודה", QStandardPaths.DesktopLocation),
            ("הורדות", QStandardPaths.DownloadLocation),
            ("מסמכים", QStandardPaths.DocumentsLocation),
        ):
            path = QStandardPaths.writableLocation(location)
            if path:
                action(places, label, lambda checked=False, p=path: self.navigate(Path(p)))
        places.addStretch()
        layout.addLayout(places)
        top = QHBoxLayout()
        self.up = action(top, "תיקיית אב", self.go_up)
        self.address = QLineEdit()
        self.address.setAccessibleName("נתיב התיקייה")
        self.address.setLayoutDirection(Qt.LeftToRight)
        self.address.setPlaceholderText("הדביקו נתיב לתיקייה")
        self.address.setClearButtonEnabled(True)
        self.address.returnPressed.connect(self.go_to_address)
        self.address.textEdited.connect(self.edited)
        top.addWidget(self.address, 1)
        action(top, "מעבר", self.go_to_address)
        layout.addLayout(top)

        self.model = QFileSystemModel(self)
        self.model.setOption(QFileSystemModel.DontUseCustomDirectoryIcons, True)
        self.model.setOption(QFileSystemModel.DontWatchForChanges, True)
        self.model.setFilter(QDir.AllDirs | QDir.Files | QDir.NoDotAndDotDot | QDir.Drives)
        self.model.setNameFilters(["*" + ext for ext in sorted(EXTENSIONS)])
        self.model.setNameFilterDisables(False)
        self.view = QListView()
        self.view.setModel(self.model)
        self.view.setEditTriggers(QListView.NoEditTriggers)
        self.view.setUniformItemSizes(True)
        self.view.setStyleSheet("QListView::item {padding: 5px;}")
        self.view.doubleClicked.connect(self.descend)
        self.view.selectionModel().currentChanged.connect(self.highlight)
        self.model.sort(0)
        layout.addWidget(self.view, 1)
        self.note = QLabel()
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        controls = QHBoxLayout()
        self.open_button = action(controls, "פתיחה ללא העתקה", lambda: self.confirm(True), True)
        self.import_button = action(controls, "ייבוא לספרייה", lambda: self.confirm(False))
        controls.addStretch()
        action(controls, "ביטול", self.reject)
        layout.addLayout(controls)
        self.current = None
        self.navigate(initial)
        self.address.setFocus()
        self.address.selectAll()

    def edited(self):
        self.view.clearSelection()
        self.note.setText("לחצו על מעבר כדי להציג את התיקייה, או בחרו פעולה למטה.")

    def path(self):
        value = self.address.text().strip().strip('"')
        if not value:
            return None
        try:
            return Path(value).expanduser().absolute()
        except (OSError, RuntimeError, ValueError):
            return None

    def go_up(self):
        if self.current is not None:
            self.navigate(self.current.parent if self.current != self.current.parent else None)

    def go_to_address(self):
        self.navigate(self.path())

    def highlight(self, index):
        if not index.isValid():
            return
        path = Path(self.model.filePath(index))
        if self.model.isDir(index):
            self.address.setText(str(path))
            self.note.setText("התיקייה המסומנת וכל תיקיות המשנה שלה ייכללו בפעולה.")
        else:
            self.address.setText(str(path.parent))
            self.note.setText("הפעולה תחול על כל הגופנים בתיקייה ובתיקיות המשנה שלה.")

    def descend(self, index):
        if self.model.isDir(index):
            self.navigate(Path(self.model.filePath(index)))

    def navigate(self, folder):
        if folder is not None and not folder.is_dir():
            self.note.setText("התיקייה אינה זמינה. בדקו את הנתיב ואת הרשאות הגישה.")
            return
        self.current = folder
        self.up.setEnabled(folder is not None)
        root = self.model.setRootPath(str(folder) if folder is not None else "")
        self.view.setRootIndex(root)
        self.view.setCurrentIndex(self.model.index(-1, 0))
        self.address.setText(str(folder) if folder is not None else "")
        self.note.setText(
            "לחיצה כפולה פותחת תיקיית משנה. הפעולה כוללת את כל תיקיות המשנה."
            if folder
            else "בחרו כונן או הדביקו נתיב לתיקייה."
        )

    def confirm(self, preview):
        path = self.path()
        if path is None or not path.is_dir():
            self.note.setText("בחרו תיקייה זמינה או הדביקו נתיב מלא לתיקייה.")
            return
        self.folder = path.absolute()
        self.preview_only = preview
        self.accept()
