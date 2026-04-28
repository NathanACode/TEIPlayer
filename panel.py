"""Annotation tool panel for TEIPlayer."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QSize, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QButtonGroup,
    QColorDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)


STROKE_PALETTE = [
    "#FF0000",  # Red
    "#FF6600",  # Orange
    "#00CC00",  # Green
    "#00AAFF",  # Blue
    "#FF00FF",  # Magenta
    "#FFFF00",  # Yellow (default stroke)
    "#FFFFFF",  # White
    "#000000",  # Black
]

DEFAULT_STROKE = "#FFFF00"

from paths import asset_dir

ASSET_DIR = asset_dir()

TOOL_DEFS = [
    ("cursor", "▷", "Cursor / video mode  (Esc)"),
    ("select", "⬚", "Select shape  (or Shift+click)"),
    ("pen", "✏", "Pen  (freehand)"),
    ("arrow", "➜", "Arrow  (smoothed on release)"),
    ("shapes", "⬡", "Shapes  (auto-recognised on release)"),
    ("sample", "◎", "Sample colour from video frame"),
    ("track", "⊕", "Track player  (click player → ring at feet)"),
    ("link", "↔", "Link players  (click two tracked players)"),
]

# Tools whose icon is a PNG asset rather than a unicode glyph.
TOOL_ICON_FILES = {
    "cursor": ASSET_DIR / "cursor.png",
    "sample": ASSET_DIR / "sampler.png",
}

FILL_MODES = [
    ("none", "∅", "No fill"),
    ("hatch", "≋", "Hatching (45°)"),
    ("solid", "■", "Solid fill"),
]

EXPANDED_WIDTH = 90
TOP_PAD = 24   # vertical room reserved for the floating toggle

# Gap between the panel frame edge and the fill popup
_POPUP_GAP = 6


_PANEL_QSS = """
QWidget#toolPanelOuter { background: transparent; }
QFrame#panelFrame {
    background-color: rgba(14, 24, 64, 235);
    border-radius: 12px;
    border: 1px solid rgba(160, 114, 203, 70);
}
QFrame#fillPopupFrame {
    background-color: rgba(14, 24, 64, 235);
    border-radius: 12px;
    border: 1px solid rgba(160, 114, 203, 70);
}
QPushButton#tbBtn {
    color: #e8e8ee;
    background: rgba(255,255,255,18);
    border: none;
    border-radius: 8px;
    font-size: 18px;
}
QPushButton#tbBtn:hover { background: rgba(255,255,255,45); }
QPushButton#tbBtn:checked { background: #A072CB; color: #FFFFFF; }
QPushButton#fillModeBtn {
    color: #e8e8ee;
    background: rgba(255,255,255,18);
    border: none;
    border-radius: 6px;
    font-size: 15px;
}
QPushButton#fillModeBtn:hover { background: rgba(255,255,255,45); }
QPushButton#fillModeBtn:checked { background: #A072CB; color: #FFFFFF; }
QPushButton#panelToggle {
    background: rgba(160, 114, 203, 60);
    color: #FFFFFF;
    border: none;
    border-radius: 5px;
    font-size: 11px;
    padding: 0;
}
QPushButton#panelToggle:hover { background: rgba(160, 114, 203, 130); }
QSlider#tbSlider::groove:vertical {
    background: rgba(255,255,255,55);
    width: 4px;
    border-radius: 2px;
}
QSlider#tbSlider::handle:vertical {
    background: #FFFFFF;
    width: 14px;
    height: 14px;
    border-radius: 7px;
    margin: 0 -5px;
}
QSlider#tbSlider::sub-page:vertical { background: rgba(255,255,255,40); }
QSlider#tbSlider::add-page:vertical { background: #A072CB; }
QFrame#panelSep {
    background: rgba(160, 114, 203, 70);
    max-height: 1px;
    min-height: 1px;
}
QLabel#tbLabel { color: #b8c4e0; font-size: 10px; font-weight: bold; }
"""


# ── Shared helpers ────────────────────────────────────────────────────────────

def _inverted_image(path: str) -> QImage:
    img = QImage(path).convertToFormat(QImage.Format.Format_ARGB32)
    img.invertPixels(QImage.InvertMode.InvertRgb)
    return img


def _inverted_icon(path: str) -> QIcon:
    """Load a PNG and invert RGB while preserving alpha — turns a black-on-
    transparent icon into a white-on-transparent one."""
    return QIcon(QPixmap.fromImage(_inverted_image(path)))


def _track_icon(size: int = 36) -> QIcon:
    """Stickman inside a thick circle — matches the on-pitch player ring."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen_w = 3
    white = QColor("#FFFFFF")
    p.setPen(QPen(white, pen_w))
    p.setBrush(Qt.BrushStyle.NoBrush)
    m = pen_w
    p.drawEllipse(m, m, size - 2 * m, size - 2 * m)

    # Stickman geometry (centred, fits inside the ring)
    cx = size / 2
    head_r = size * 0.10
    head_cy = size * 0.30
    torso_top_y = head_cy + head_r
    torso_bot_y = size * 0.65
    arm_y = size * 0.48
    arm_half_w = size * 0.16
    leg_dx = size * 0.13
    leg_y = size * 0.82

    limb_pen = QPen(white, 2.0)
    limb_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(limb_pen)
    # Head (filled)
    p.setBrush(white)
    p.drawEllipse(
        int(cx - head_r), int(head_cy - head_r),
        int(head_r * 2), int(head_r * 2),
    )
    p.setBrush(Qt.BrushStyle.NoBrush)
    # Torso
    p.drawLine(int(cx), int(torso_top_y), int(cx), int(torso_bot_y))
    # Arms
    p.drawLine(
        int(cx - arm_half_w), int(arm_y),
        int(cx + arm_half_w), int(arm_y),
    )
    # Legs
    p.drawLine(int(cx), int(torso_bot_y), int(cx - leg_dx), int(leg_y))
    p.drawLine(int(cx), int(torso_bot_y), int(cx + leg_dx), int(leg_y))
    p.end()
    return QIcon(pm)


def _cursor_highlight_icon(size: int = 36) -> QIcon:
    """Composite icon: inverted cursor inside a thick circle (matches the
    on-screen cursor highlight ring)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    cursor_path = ASSET_DIR / "cursor.png"
    cursor_pm = None
    if cursor_path.exists():
        scaled = int(size * 0.55)
        cursor_pm = QPixmap.fromImage(_inverted_image(str(cursor_path))).scaled(
            scaled, scaled,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen_w = 3
    p.setPen(QPen(QColor("#FFFFFF"), pen_w))
    p.setBrush(Qt.BrushStyle.NoBrush)
    m = pen_w
    p.drawEllipse(m, m, size - 2 * m, size - 2 * m)
    if cursor_pm is not None:
        cx = (size - cursor_pm.width()) // 2
        cy = (size - cursor_pm.height()) // 2
        p.drawPixmap(cx, cy, cursor_pm)
    p.end()
    return QIcon(pm)


def _make_swatch(hex_c: str, slot) -> QPushButton:
    sw = QPushButton()
    sw.setFixedSize(19, 19)
    sw.setToolTip(hex_c)
    sw.setStyleSheet(
        f"QPushButton {{ background:{hex_c}; "
        "border:1px solid rgba(255,255,255,55); border-radius:3px; }}"
        "QPushButton:hover { border:2px solid white; }"
    )
    sw.clicked.connect(slot)
    return sw


def _sep() -> QFrame:
    s = QFrame()
    s.setObjectName("panelSep")
    s.setFrameShape(QFrame.Shape.HLine)
    s.setFixedHeight(1)
    return s


def _section_label(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("tbLabel")
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return lbl


def _swatch_row(palette_slice, slot_factory) -> QFrame:
    """Two swatches pinned to exactly 40 px wide (matching button width)."""
    row = QFrame()
    row.setFixedWidth(40)
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(2)
    for hex_c in palette_slice:
        lay.addWidget(_make_swatch(hex_c, slot_factory(hex_c)))
    return row


# ── Fill popup — floats to the right of the panel ────────────────────────────

class FillPopup(QWidget):
    fill_mode_changed = pyqtSignal(str)
    fill_color_changed = pyqtSignal(QColor)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._fill_btns: dict[str, QPushButton] = {}
        self._current_fill = QColor(DEFAULT_STROKE)
        self.setStyleSheet(_PANEL_QSS)
        self._build_ui()
        self.hide()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self._frame = QFrame()
        self._frame.setObjectName("fillPopupFrame")
        outer.addWidget(self._frame)

        fl = QVBoxLayout(self._frame)
        fl.setContentsMargins(7, 8, 7, 12)
        fl.setSpacing(5)

        fl.addWidget(_section_label("Fill"))
        for mode_id, icon, tip in FILL_MODES:
            b = QPushButton(icon)
            b.setObjectName("fillModeBtn")
            b.setFixedSize(40, 30)
            b.setToolTip(tip)
            b.setCheckable(True)
            b.clicked.connect(lambda _, m=mode_id: self._on_fill_mode(m))
            fl.addWidget(b, alignment=Qt.AlignmentFlag.AlignHCenter)
            self._fill_btns[mode_id] = b
        self._fill_btns["none"].setChecked(True)

        fl.addWidget(_section_label("Fill colour"))
        self.btn_fill_color = QPushButton()
        self.btn_fill_color.setFixedSize(40, 30)
        self.btn_fill_color.setToolTip("Fill colour (custom)")
        self.btn_fill_color.clicked.connect(self._pick_fill_color)
        self._refresh_fill_btn()
        fl.addWidget(self.btn_fill_color, alignment=Qt.AlignmentFlag.AlignHCenter)

        for row_start in range(0, len(STROKE_PALETTE), 2):
            fl.addWidget(
                _swatch_row(
                    STROKE_PALETTE[row_start:row_start + 2],
                    lambda c: (lambda: self._on_fill_swatch(QColor(c))),
                ),
                alignment=Qt.AlignmentFlag.AlignHCenter,
            )

    def update_for(self, stroke) -> None:
        for mid, b in self._fill_btns.items():
            b.setChecked(mid == stroke.fill_mode)
        fc = QColor(stroke.fill_color)
        fc.setAlpha(255)
        self._current_fill = fc
        self._refresh_fill_btn()

    def _on_fill_mode(self, mode: str) -> None:
        for mid, b in self._fill_btns.items():
            b.setChecked(mid == mode)
        self.fill_mode_changed.emit(mode)

    def _on_fill_swatch(self, color: QColor) -> None:
        self._current_fill = color
        self._refresh_fill_btn()
        self.fill_color_changed.emit(color)

    def _pick_fill_color(self) -> None:
        c = QColorDialog.getColor(self._current_fill, self, "Fill colour")
        if c.isValid():
            self._on_fill_swatch(c)

    def _refresh_fill_btn(self) -> None:
        c = self._current_fill.name()
        self.btn_fill_color.setStyleSheet(
            f"QPushButton {{ background:{c}; "
            "border: 2px solid rgba(255,255,255,130); border-radius:6px; }}"
            "QPushButton:hover { border: 2px solid white; }"
        )


# ── Main tool panel ───────────────────────────────────────────────────────────

class ToolPanel(QWidget):
    tool_changed = pyqtSignal(str)
    color_changed = pyqtSignal(QColor)
    width_changed = pyqtSignal(int)
    opacity_changed = pyqtSignal(float)
    cursor_highlight_toggled = pyqtSignal(bool)
    undo_clicked = pyqtSignal()
    clear_clicked = pyqtSignal()
    fill_mode_changed = pyqtSignal(str)
    fill_color_changed = pyqtSignal(QColor)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("toolPanelOuter")
        self.setStyleSheet(_PANEL_QSS)
        self._current_color = QColor(DEFAULT_STROKE)
        self._tool_btns: dict[str, QPushButton] = {}
        self.setFixedWidth(EXPANDED_WIDTH)
        self._build_ui()

        # Fill popup wired after UI exists so panel_frame is available
        self._fill_popup = FillPopup(self)
        self._fill_popup.fill_mode_changed.connect(self.fill_mode_changed)
        self._fill_popup.fill_color_changed.connect(self.fill_color_changed)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(0)

        self.panel_frame = QFrame()
        self.panel_frame.setObjectName("panelFrame")
        outer.addWidget(self.panel_frame, 1)

        layout = QVBoxLayout(self.panel_frame)
        # Top inset reserves room for the floating toggle in MainWindow.
        layout.setContentsMargins(7, TOP_PAD, 7, 12)
        layout.setSpacing(5)

        # Body
        self.body = QWidget()
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(5)
        layout.addWidget(self.body)

        # Tool buttons
        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)
        for tool_id, icon, tip in TOOL_DEFS:
            btn = self._make_tb_btn(icon, tip)
            png = TOOL_ICON_FILES.get(tool_id)
            if png is not None and png.exists():
                btn.setText("")
                btn.setIcon(_inverted_icon(str(png)))
                btn.setIconSize(QSize(28, 28))
            btn.setCheckable(True)
            btn.clicked.connect(lambda _, t=tool_id: self.tool_changed.emit(t))
            self._tool_group.addButton(btn)
            self._tool_btns[tool_id] = btn
            body.addWidget(btn)
        self._tool_btns["cursor"].setChecked(True)
        # Custom-drawn stickman-in-ring for the player tracker.
        track_btn = self._tool_btns["track"]
        track_btn.setText("")
        track_btn.setIcon(_track_icon())
        track_btn.setIconSize(QSize(30, 30))
        # Bump glyph size for tools whose default 18px reads small.
        for tid in ("select", "pen", "arrow", "shapes", "link"):
            self._tool_btns[tid].setStyleSheet("font-size: 28px;")

        body.addWidget(_sep())

        # Cursor highlight ring toggle
        self.btn_highlight = self._make_tb_btn("", "Cursor highlight ring (toggle)")
        self.btn_highlight.setIcon(_cursor_highlight_icon())
        self.btn_highlight.setIconSize(QSize(28, 28))
        self.btn_highlight.setCheckable(True)
        self.btn_highlight.toggled.connect(self.cursor_highlight_toggled)
        body.addWidget(self.btn_highlight)

        body.addWidget(_sep())

        # Stroke colour button + swatch grid
        self.btn_color = QPushButton()
        self.btn_color.setFixedSize(32, 32)
        self.btn_color.setToolTip("Stroke colour (custom)")
        self.btn_color.clicked.connect(self._pick_custom_color)
        self._refresh_color_btn()
        body.addWidget(self.btn_color, alignment=Qt.AlignmentFlag.AlignHCenter)

        for row_start in range(0, len(STROKE_PALETTE), 2):
            body.addWidget(
                _swatch_row(
                    STROKE_PALETTE[row_start:row_start + 2],
                    lambda c: (lambda: self._on_stroke_swatch(QColor(c))),
                ),
                alignment=Qt.AlignmentFlag.AlignHCenter,
            )

        body.addWidget(_sep())

        # Width slider
        body.addWidget(_section_label("W"))
        self.width_slider = QSlider(Qt.Orientation.Vertical)
        self.width_slider.setObjectName("tbSlider")
        self.width_slider.setRange(1, 30)
        self.width_slider.setValue(10)
        self.width_slider.setFixedHeight(80)
        self.width_slider.valueChanged.connect(self.width_changed)
        body.addWidget(self.width_slider, alignment=Qt.AlignmentFlag.AlignHCenter)

        body.addWidget(_sep())

        # Opacity slider
        body.addWidget(_section_label("A"))
        self.opacity_slider = QSlider(Qt.Orientation.Vertical)
        self.opacity_slider.setObjectName("tbSlider")
        self.opacity_slider.setRange(10, 100)
        self.opacity_slider.setValue(85)
        self.opacity_slider.setFixedHeight(60)
        self.opacity_slider.valueChanged.connect(
            lambda v: self.opacity_changed.emit(v / 100.0)
        )
        body.addWidget(self.opacity_slider, alignment=Qt.AlignmentFlag.AlignHCenter)

        body.addWidget(_sep())

        # Undo / Clear
        self.btn_undo = self._make_tb_btn("⟲", "Undo  (Ctrl+Z)")
        self.btn_undo.setStyleSheet("font-size: 28px;")
        self.btn_undo.clicked.connect(self.undo_clicked)
        body.addWidget(self.btn_undo)

        self.btn_clear = self._make_tb_btn("🗑", "Clear all  (Del)")
        self.btn_clear.clicked.connect(self.clear_clicked)
        body.addWidget(self.btn_clear)

        body.addStretch(1)

    def _make_tb_btn(self, icon: str, tip: str) -> QPushButton:
        b = QPushButton(icon)
        b.setObjectName("tbBtn")
        b.setFixedSize(40, 40)
        b.setToolTip(tip)
        return b

    # ── Stroke colour ─────────────────────────────────────────────────────

    def _on_stroke_swatch(self, color: QColor) -> None:
        self._current_color = color
        self._refresh_color_btn()
        self.color_changed.emit(color)

    def _pick_custom_color(self) -> None:
        c = QColorDialog.getColor(self._current_color, self, "Stroke colour")
        if c.isValid():
            self._on_stroke_swatch(c)

    def set_stroke_color(self, color: QColor) -> None:
        if color.isValid():
            self._on_stroke_swatch(QColor(color))

    def _refresh_color_btn(self) -> None:
        c = self._current_color.name()
        self.btn_color.setStyleSheet(
            f"QPushButton {{ background:{c}; "
            "border: 2px solid rgba(255,255,255,130); border-radius:7px; }}"
            "QPushButton:hover { border: 2px solid white; }"
        )

    # ── Fill popup ────────────────────────────────────────────────────────

    def show_fill_for(self, stroke) -> None:
        if stroke is not None and getattr(stroke, "is_closed", lambda: False)():
            self._fill_popup.update_for(stroke)
            # Position to the right of the panel frame
            tr = self.panel_frame.mapToGlobal(self.panel_frame.rect().topRight())
            self._fill_popup.move(tr.x() + _POPUP_GAP, tr.y())
            self._fill_popup.show()
            self._fill_popup.raise_()
        else:
            self._fill_popup.hide()

    # ── Tool selection ────────────────────────────────────────────────────

    def select_tool(self, tool_id: str) -> None:
        if tool_id in self._tool_btns:
            self._tool_btns[tool_id].setChecked(True)
            self.tool_changed.emit(tool_id)

    def hide_popups(self) -> None:
        """Called when the panel is hidden so the fill popup doesn't linger."""
        self._fill_popup.hide()
