"""Playlist panel for TEIPlayer."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QMimeData, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

EXPANDED_WIDTH = 160
TOP_PAD = 24   # vertical room reserved for the floating toggle

_PLAYLIST_QSS = """
QWidget#playlistOuter { background: transparent; }
QFrame#playlistFrame {
    background-color: rgba(14, 24, 64, 235);
    border-radius: 12px;
    border: 1px solid rgba(160, 114, 203, 70);
}
QPushButton#plBtn {
    color: #e8e8ee;
    background: rgba(255,255,255,18);
    border: none;
    border-radius: 6px;
    font-size: 13px;
    padding: 0;
}
QPushButton#plBtn:hover { background: rgba(255,255,255,45); }
QPushButton#plBtn:checked { background: #A072CB; color: #FFFFFF; }
QPushButton#plToggle {
    background: rgba(160, 114, 203, 60);
    color: #FFFFFF;
    border: none;
    border-radius: 5px;
    font-size: 11px;
    padding: 0;
}
QPushButton#plToggle:hover { background: rgba(160, 114, 203, 130); }
QListWidget {
    background: transparent;
    border: none;
    color: #e8e8ee;
    font-size: 11px;
    outline: none;
}
QListWidget::item {
    padding: 3px 4px;
    border-radius: 4px;
}
QListWidget::item:selected {
    background: rgba(160, 114, 203, 55);
    color: #FFFFFF;
}
QListWidget::item:hover:!selected { background: rgba(255,255,255,12); }
QFrame#plSep {
    background: rgba(160, 114, 203, 70);
    max-height: 1px;
    min-height: 1px;
}
QLabel#plHdr { color: #b8c4e0; font-size: 10px; font-weight: bold; }
QScrollBar:vertical {
    background: transparent;
    width: 4px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: rgba(160, 114, 203, 120);
    border-radius: 2px;
    min-height: 20px;
}
QScrollBar::handle:vertical:hover { background: #A072CB; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""

# Foreground colour for completed (already-played) items
_COMPLETED_FG = QColor("#4a5a88")
# Background for the currently-playing item
_CURRENT_BG = QColor(160, 114, 203, 70)
_CLEAR_BG = QColor(0, 0, 0, 0)


def _sep() -> QFrame:
    f = QFrame()
    f.setObjectName("plSep")
    f.setFrameShape(QFrame.Shape.HLine)
    f.setFixedHeight(1)
    return f


class _FileList(QListWidget):
    """QListWidget with internal drag-reorder and keyboard removal."""

    remove_requested = pyqtSignal(int)
    play_requested = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.itemDoubleClicked.connect(
            lambda item: self.play_requested.emit(self.row(item))
        )

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            row = self.currentRow()
            if row >= 0:
                self.remove_requested.emit(row)
            event.accept()
            return
        super().keyPressEvent(event)


class PlaylistPanel(QWidget):
    play_index = pyqtSignal(int)
    remove_index = pyqtSignal(int)
    order_changed = pyqtSignal(list)   # new ordered list[str] of paths
    auto_advance_changed = pyqtSignal(bool)
    clear_requested = pyqtSignal()
    save_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("playlistOuter")
        self.setStyleSheet(_PLAYLIST_QSS)
        self._paths: list[str] = []
        self._current_idx = -1
        self._completed: set[int] = set()
        self.setFixedWidth(EXPANDED_WIDTH)
        self._build_ui()

    # ── Build ─────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(0)

        self.panel_frame = QFrame()
        self.panel_frame.setObjectName("playlistFrame")
        outer.addWidget(self.panel_frame, 1)

        layout = QVBoxLayout(self.panel_frame)
        # Top inset reserves room for the floating toggle in MainWindow.
        layout.setContentsMargins(7, TOP_PAD, 7, 10)
        layout.setSpacing(5)

        # Body
        self.body = QWidget()
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(4)
        layout.addWidget(self.body, 1)

        # Header label
        hdr = QLabel("PLAYLIST")
        hdr.setObjectName("plHdr")
        hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.addWidget(hdr)

        # Controls row
        ctrl = QWidget()
        cl = QHBoxLayout(ctrl)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(3)

        self.btn_auto = QPushButton("⏭")
        self.btn_auto.setObjectName("plBtn")
        self.btn_auto.setCheckable(True)
        self.btn_auto.setChecked(True)
        self.btn_auto.setFixedSize(30, 24)
        self.btn_auto.setToolTip(
            "Autoplay: start the next item when one ends"
        )
        self.btn_auto.toggled.connect(self.auto_advance_changed)
        cl.addWidget(self.btn_auto)

        self.btn_clear = QPushButton("⊗")
        self.btn_clear.setObjectName("plBtn")
        self.btn_clear.setFixedSize(30, 24)
        self.btn_clear.setToolTip("Clear playlist")
        self.btn_clear.clicked.connect(self.clear_requested)
        cl.addWidget(self.btn_clear)

        self.btn_save = QPushButton("💾")
        self.btn_save.setObjectName("plBtn")
        self.btn_save.setFixedSize(30, 24)
        self.btn_save.setToolTip("Save playlist as M3U")
        self.btn_save.clicked.connect(self.save_requested)
        cl.addWidget(self.btn_save)

        body.addWidget(ctrl)
        body.addWidget(_sep())

        # File list
        self._list = _FileList()
        self._list.remove_requested.connect(self.remove_index)
        self._list.play_requested.connect(self.play_index)
        self._list.model().rowsMoved.connect(self._on_rows_moved)
        body.addWidget(self._list, 1)

    # ── Public API ────────────────────────────────────────────────────────

    def set_files(self, paths: list[str], current_idx: int = 0) -> None:
        self._paths = list(paths)
        self._completed = set()
        self._current_idx = -1
        self._list.clear()
        for p in paths:
            self._list.addItem(self._make_item(p))
        self.set_current(current_idx)

    def add_file(self, path: str) -> None:
        if path in self._paths:
            return
        self._paths.append(path)
        self._list.addItem(self._make_item(path))

    def remove_row(self, row: int) -> None:
        if not 0 <= row < len(self._paths):
            return
        self._paths.pop(row)
        self._list.takeItem(row)
        # Fix completed set indices
        self._completed = {
            (i - 1 if i > row else i) for i in self._completed if i != row
        }
        if self._current_idx == row:
            self._current_idx = -1
        elif self._current_idx > row:
            self._current_idx -= 1

    def set_current(self, idx: int) -> None:
        # Clear old highlight
        if 0 <= self._current_idx < self._list.count():
            self._list.item(self._current_idx).setBackground(_CLEAR_BG)
        self._current_idx = idx
        if 0 <= idx < self._list.count():
            item = self._list.item(idx)
            item.setBackground(_CURRENT_BG)
            self._list.scrollToItem(item)

    def mark_completed(self, idx: int) -> None:
        self._completed.add(idx)
        if 0 <= idx < self._list.count():
            item = self._list.item(idx)
            item.setForeground(_COMPLETED_FG)

    def count(self) -> int:
        return len(self._paths)

    def paths(self) -> list[str]:
        return list(self._paths)

    def selected_row(self) -> int:
        """Row the user has highlighted, or -1 if none."""
        return self._list.currentRow()

    def select_row(self, row: int) -> None:
        """Highlight a row without playing it."""
        if 0 <= row < self._list.count():
            self._list.setCurrentRow(row)

    def move_selection(self, delta: int) -> None:
        """Move the highlighted row. Called when the list has keyboard focus
        and a window-level arrow shortcut has swallowed the key, so list
        navigation keeps working rather than being silently eaten."""
        count = self._list.count()
        if count == 0:
            return
        row = self._list.currentRow()
        if row < 0:
            row = 0 if delta > 0 else count - 1
        else:
            row = max(0, min(count - 1, row + delta))
        self._list.setCurrentRow(row)

    def list_has_focus(self) -> bool:
        return self._list.hasFocus()

    # ── Internals ─────────────────────────────────────────────────────────

    @staticmethod
    def _make_item(path: str) -> QListWidgetItem:
        stem = Path(path).stem
        label = stem[:18] if len(stem) <= 18 else stem[:15] + "…"
        item = QListWidgetItem(label)
        item.setData(Qt.ItemDataRole.UserRole, path)
        item.setToolTip(path)
        return item

    def _on_rows_moved(self, *_) -> None:
        new_paths = [
            self._list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self._list.count())
        ]
        self._paths = new_paths
        # Re-find current idx after reorder
        if self._current_idx >= 0:
            cur_item = self._list.item(self._current_idx)
            if cur_item:
                cur_path = cur_item.data(Qt.ItemDataRole.UserRole)
                try:
                    self._current_idx = new_paths.index(cur_path)
                except ValueError:
                    self._current_idx = -1
        self.order_changed.emit(new_paths)

