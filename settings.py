"""Settings persistence and dialog for TEIPlayer."""
from __future__ import annotations

import json
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QFormLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from paths import user_data_dir

SETTINGS_PATH = user_data_dir() / "tei_settings.json"

# Stored as QKeySequence-parseable strings.
DEFAULT_HOTKEYS: dict[str, str] = {
    "play_pause":   "K",
    "skip_back_5":  "J",
    "skip_back_10": "H",
    "skip_back_30": "G",
    "skip_fwd_5":   "L",
    "skip_fwd_10":  ";",
    "skip_fwd_30":  "'",
    "speed_down":   "[",
    "speed_up":     "]",
    "prev_frame":   "Left",
    "next_frame":   "Right",
    "screenshot":   "#",
    "screenshot_annotated": "P",
    "mute_toggle":  "M",
    "speed_one":    "1",
    "tool_cursor":  "A",
    "tool_select":  "S",
    "tool_pen":     "D",
    "tool_arrow":   "F",
    "tool_shapes":  "Z",
    "tool_sample":  "X",
    "tool_track":   "C",
    "tool_link":    "V",
    "set_trim_in":  "I",
    "set_trim_out": "O",
    "export_clip":  "Shift+E",
    "clear_trim":   "Shift+T",
    "playlist_prev":   "Up",
    "playlist_next":   "Down",
    "playlist_remove": "Backspace",
    "autoplay_toggle": "",
}

HOTKEY_LABELS: dict[str, str] = {
    "play_pause":   "Play / Pause",
    "skip_back_5":  "Skip back 1 s  (J)",
    "skip_back_10": "Skip back 10 s",
    "skip_back_30": "Skip back 30 s",
    "skip_fwd_5":   "Skip forward 1 s  (L)",
    "skip_fwd_10":  "Skip forward 10 s",
    "skip_fwd_30":  "Skip forward 30 s",
    "speed_down":   "Speed −0.25×",
    "speed_up":     "Speed +0.25×",
    "prev_frame":   "Prev frame  (hold: 0.25× reverse)",
    "next_frame":   "Next frame  (hold: 0.25× forward)",
    "screenshot":   "Save screenshot",
    "screenshot_annotated": "Save screenshot + annotations",
    "mute_toggle":  "Mute toggle",
    "speed_one":    "Speed → 1.00×",
    "tool_cursor":  "Tool: cursor  (Shift+: highlighter)",
    "tool_select":  "Tool: select shape",
    "tool_pen":     "Tool: pen",
    "tool_arrow":   "Tool: arrow",
    "tool_shapes":  "Tool: shapes (auto-recognise)",
    "tool_sample":  "Tool: colour sample",
    "tool_track":   "Tool: player tracker",
    "tool_link":    "Tool: tracker lines",
    "set_trim_in":  "Set clip in-point",
    "set_trim_out": "Set clip out-point",
    "export_clip":  "Export trimmed clip",
    "clear_trim":   "Clear trim markers",
    "playlist_prev":   "Playlist: previous item",
    "playlist_next":   "Playlist: next item",
    "playlist_remove": "Playlist: remove selected item",
    "autoplay_toggle": "Autoplay on/off  (unassigned by default)",
}

# Fixed shortcuts shown read-only in the hotkeys tab.
FIXED_SHORTCUTS: list[tuple[str, str]] = [
    ("Play / Pause  (secondary)",   "Space"),
    ("Open file",                   "Ctrl+O"),
    ("Speed −0.25×  (secondary)",   "Q"),
    ("Speed +0.25×  (secondary)",   "W"),
    ("Toggle window frame",         "F11"),
    ("Select cursor tool",          "Esc"),
    ("Undo last stroke",            "Ctrl+Z"),
    ("Clear all annotations",       "Del"),
    ("Quit",                        "Ctrl+Q"),
]


# ── Brand QSS applied to the dialog ──────────────────────────────────────────

_BLUE   = "#132257"
_SPURPLE = "#A072CB"
_LIGHT  = "#74AABB"

_DIALOG_QSS = f"""
QDialog {{
    background-color: {_BLUE};
    color: #FFFFFF;
}}
QTabWidget::pane {{
    background: rgba(255,255,255,8);
    border: 1px solid rgba(160,114,203,70);
    border-radius: 6px;
    margin-top: -1px;
}}
QTabBar::tab {{
    background: rgba(255,255,255,14);
    color: #b8c4e0;
    padding: 7px 18px;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    margin-right: 3px;
    font-size: 12px;
}}
QTabBar::tab:selected {{
    background: {_SPURPLE};
    color: #FFFFFF;
    font-weight: bold;
}}
QTabBar::tab:hover:!selected {{
    background: rgba(160,114,203,55);
    color: #FFFFFF;
}}
QLabel {{
    color: #FFFFFF;
    font-size: 12px;
    background: transparent;
}}
QLabel#sectionHdr {{
    color: {_SPURPLE};
    font-size: 10px;
    font-weight: bold;
    letter-spacing: 1px;
}}
QLabel#fixedKey {{
    color: #b8c4e0;
    background: rgba(255,255,255,12);
    border: 1px solid rgba(160,114,203,40);
    border-radius: 4px;
    padding: 2px 8px;
    font-size: 11px;
    font-family: monospace;
}}
QLabel#fixedLabel {{
    color: #8898cc;
    font-size: 12px;
}}
QLabel#noteLabel {{
    color: #8898cc;
    font-size: 10px;
}}
QLineEdit, QSpinBox {{
    background: rgba(255,255,255,18);
    color: #FFFFFF;
    border: 1px solid rgba(160,114,203,70);
    border-radius: 4px;
    padding: 4px 7px;
    font-size: 12px;
    selection-background-color: {_SPURPLE};
}}
QLineEdit:focus, QSpinBox:focus {{
    border: 1px solid {_SPURPLE};
    background: rgba(160,114,203,25);
}}
QKeySequenceEdit {{
    background: rgba(255,255,255,18);
    color: #FFFFFF;
    border: 1px solid rgba(160,114,203,70);
    border-radius: 4px;
    padding: 2px 6px;
    font-size: 12px;
    selection-background-color: {_SPURPLE};
}}
QKeySequenceEdit:focus {{
    border: 1px solid {_SPURPLE};
    background: rgba(160,114,203,25);
}}
QPushButton {{
    background-color: rgba(255,255,255,18);
    color: #FFFFFF;
    border: 1px solid rgba(160,114,203,70);
    border-radius: 4px;
    padding: 5px 12px;
    font-size: 12px;
    min-width: 60px;
}}
QPushButton:hover {{ background-color: rgba(160,114,203,70); }}
QPushButton:pressed {{ background-color: {_SPURPLE}; }}
QPushButton#okBtn {{
    background-color: {_SPURPLE};
    border: 1px solid rgba(255,255,255,40);
    font-weight: bold;
    min-width: 80px;
}}
QPushButton#okBtn:hover {{ background-color: #b085d8; }}
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QScrollBar:vertical {{
    background: rgba(255,255,255,10);
    width: 6px;
    border-radius: 3px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: {_SPURPLE};
    border-radius: 3px;
    min-height: 20px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QFrame#sep {{
    background: rgba(160,114,203,55);
    max-height: 1px;
    min-height: 1px;
}}
QSpinBox::up-button, QSpinBox::down-button {{
    background: rgba(160,114,203,60);
    border: none;
    border-radius: 2px;
    width: 16px;
}}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
    background: {_SPURPLE};
}}
"""


# ── Helpers ───────────────────────────────────────────────────────────────────

def _sep() -> QFrame:
    f = QFrame()
    f.setObjectName("sep")
    f.setFrameShape(QFrame.Shape.HLine)
    f.setFixedHeight(1)
    return f


def _section_header(text: str) -> QLabel:
    lbl = QLabel(text.upper())
    lbl.setObjectName("sectionHdr")
    return lbl


# ── Settings model ────────────────────────────────────────────────────────────

class Settings:
    def __init__(self) -> None:
        self.screenshot_dir: str = str(Path.home())
        self.video_open_dir: str = str(Path.home())
        self.frame_ms: int = 40          # ms per frame (25 fps default)
        self.hotkeys: dict[str, str] = dict(DEFAULT_HOTKEYS)
        self._load()

    def _load(self) -> None:
        if not SETTINGS_PATH.exists():
            return
        try:
            data = json.loads(SETTINGS_PATH.read_text("utf-8"))
            self.screenshot_dir = data.get("screenshot_dir", self.screenshot_dir)
            self.video_open_dir = data.get("video_open_dir", self.video_open_dir)
            self.frame_ms = int(data.get("frame_ms", self.frame_ms))
            for k in DEFAULT_HOTKEYS:
                if k in data.get("hotkeys", {}):
                    self.hotkeys[k] = data["hotkeys"][k]
        except Exception:
            pass

    def save(self) -> None:
        SETTINGS_PATH.write_text(
            json.dumps(
                {
                    "screenshot_dir": self.screenshot_dir,
                    "video_open_dir": self.video_open_dir,
                    "frame_ms": self.frame_ms,
                    "hotkeys": self.hotkeys,
                },
                indent=2,
            ),
            "utf-8",
        )


# ── Rebindable hotkey row ─────────────────────────────────────────────────────

class _HotkeyRow(QWidget):
    def __init__(
        self,
        label: str,
        current_seq: str,
        default_seq: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._default_seq = default_seq
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)

        lbl = QLabel(label)
        lbl.setMinimumWidth(260)

        self.editor = QKeySequenceEdit(QKeySequence(current_seq))
        self.editor.setMaximumSequenceLength(1)
        self.editor.setFixedWidth(130)

        btn_reset = QPushButton("Reset")
        btn_reset.setFixedWidth(56)
        btn_reset.clicked.connect(
            lambda: self.editor.setKeySequence(QKeySequence(self._default_seq))
        )

        lay.addWidget(lbl)
        lay.addWidget(self.editor)
        lay.addWidget(btn_reset)
        lay.addStretch()

    def sequence(self) -> str:
        ks = self.editor.keySequence()
        return ks.toString() if not ks.isEmpty() else ""


# ── Fixed shortcut display row ────────────────────────────────────────────────

class _FixedRow(QWidget):
    def __init__(
        self, label: str, key_display: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)

        lbl = QLabel(label)
        lbl.setObjectName("fixedLabel")
        lbl.setMinimumWidth(260)

        key_lbl = QLabel(key_display)
        key_lbl.setObjectName("fixedKey")
        key_lbl.setFixedWidth(130)
        key_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        locked = QLabel("fixed")
        locked.setObjectName("noteLabel")
        locked.setFixedWidth(56)
        locked.setAlignment(Qt.AlignmentFlag.AlignCenter)

        lay.addWidget(lbl)
        lay.addWidget(key_lbl)
        lay.addWidget(locked)
        lay.addStretch()


# ── Settings dialog ───────────────────────────────────────────────────────────

class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("TEIPlayer — Settings")
        self.setMinimumSize(600, 480)
        self.setStyleSheet(_DIALOG_QSS)
        self._settings = settings
        self._hk_rows: dict[str, _HotkeyRow] = {}

        tabs = QTabWidget()
        tabs.addTab(self._build_files_tab(), "Files & Paths")
        tabs.addTab(self._build_hotkeys_tab(), "Hotkeys")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        # Style the Ok button distinctively
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn:
            ok_btn.setObjectName("okBtn")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)
        lay.addWidget(tabs)
        lay.addWidget(buttons)

    # ── Tabs ──────────────────────────────────────────────────────────────

    def _build_files_tab(self) -> QWidget:
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(14)

        outer.addWidget(_section_header("Folders"))

        form = QWidget()
        fl = QFormLayout(form)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(10)
        fl.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self._ss_edit = QLineEdit(self._settings.screenshot_dir)
        btn_ss = QPushButton("Browse…")
        btn_ss.setFixedWidth(80)
        btn_ss.clicked.connect(self._browse_screenshot_dir)
        row_ss = QWidget()
        rl = QHBoxLayout(row_ss)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)
        rl.addWidget(self._ss_edit)
        rl.addWidget(btn_ss)
        fl.addRow("Screenshot folder:", row_ss)

        self._vid_edit = QLineEdit(self._settings.video_open_dir)
        btn_vid = QPushButton("Browse…")
        btn_vid.setFixedWidth(80)
        btn_vid.clicked.connect(self._browse_video_dir)
        row_vid = QWidget()
        rv = QHBoxLayout(row_vid)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(6)
        rv.addWidget(self._vid_edit)
        rv.addWidget(btn_vid)
        fl.addRow("Default video folder:", row_vid)

        outer.addWidget(form)
        outer.addWidget(_sep())
        outer.addWidget(_section_header("Playback"))

        form2 = QWidget()
        fl2 = QFormLayout(form2)
        fl2.setContentsMargins(0, 0, 0, 0)
        fl2.setSpacing(10)
        fl2.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self._frame_ms_spin = QSpinBox()
        self._frame_ms_spin.setRange(10, 200)
        self._frame_ms_spin.setSuffix(" ms")
        self._frame_ms_spin.setFixedWidth(90)
        self._frame_ms_spin.setValue(self._settings.frame_ms)
        self._frame_ms_spin.setToolTip(
            "Duration of one frame for prev/next frame hotkeys.\n"
            "25 fps → 40 ms    30 fps → 33 ms    50 fps → 20 ms"
        )
        fl2.addRow("Frame duration:", self._frame_ms_spin)
        outer.addWidget(form2)
        outer.addStretch()
        return w

    def _build_hotkeys_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(2)

        # Column headers
        hdr = QWidget()
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(0, 0, 0, 4)
        h_action = QLabel("Action")
        h_action.setObjectName("sectionHdr")
        h_action.setMinimumWidth(260)
        h_key = QLabel("Key")
        h_key.setObjectName("sectionHdr")
        h_key.setFixedWidth(130)
        h_key.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hl.addWidget(h_action)
        hl.addWidget(h_key)
        hl.addStretch()
        lay.addWidget(hdr)
        lay.addWidget(_sep())

        # Rebindable hotkeys
        lay.addWidget(_section_header("Remappable"))
        for key, default_seq in DEFAULT_HOTKEYS.items():
            current_seq = self._settings.hotkeys.get(key, default_seq)
            row = _HotkeyRow(HOTKEY_LABELS.get(key, key), current_seq, default_seq)
            self._hk_rows[key] = row
            lay.addWidget(row)

        lay.addSpacing(8)
        lay.addWidget(_sep())

        # Fixed shortcuts
        lay.addWidget(_section_header("Fixed (always active)"))
        for label, key_str in FIXED_SHORTCUTS:
            lay.addWidget(_FixedRow(label, key_str))

        lay.addStretch()
        scroll.setWidget(inner)
        return scroll

    # ── Browse ────────────────────────────────────────────────────────────

    def _browse_screenshot_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(
            self, "Screenshot folder", self._ss_edit.text()
        )
        if d:
            self._ss_edit.setText(d)

    def _browse_video_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(
            self, "Default video folder", self._vid_edit.text()
        )
        if d:
            self._vid_edit.setText(d)

    # ── Accept ────────────────────────────────────────────────────────────

    def _on_accept(self) -> None:
        s = self._settings
        s.screenshot_dir = self._ss_edit.text().strip() or str(Path.home())
        s.video_open_dir = self._vid_edit.text().strip() or str(Path.home())
        s.frame_ms = self._frame_ms_spin.value()
        for key, row in self._hk_rows.items():
            # Empty is stored too, so clearing a row genuinely unassigns the
            # action — otherwise something like autoplay could be bound but
            # never unbound again. Each row's Reset restores its default.
            s.hotkeys[key] = row.sequence()
        s.save()
        self.accept()
