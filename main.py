"""TEIPlayer — football (soccer) replay analysis player.

First-iteration playback shell:
  - Open mp4 / m4v / mov
  - Play / pause, timeline scrub, time readout
  - Speed control 0.25x – 4.0x with 1x reset
  - Skip ±1s / ±10s
  - Splash screen using brand assets when no media loaded
  - Empty annotation canvas layered over the video (tools port next)
"""
from __future__ import annotations

import logging
import re
import sys
from pathlib import Path

import os
import tempfile

# Bundled libvlc lookup — point VLC at the plugins folder shipped alongside
# the frozen executable. Must be set before `import vlc`.
from paths import asset_dir as _asset_dir, configure_logging as _configure_logging

_configure_logging()

_bundled_plugins = _asset_dir() / "plugins"
if _bundled_plugins.is_dir():
    os.environ.setdefault("VLC_PLUGIN_PATH", str(_bundled_plugins))
    # Make libvlc.dll discoverable too.
    if hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(str(_asset_dir()))
        except (OSError, FileNotFoundError):
            pass

import vlc
from PyQt6.QtCore import (
    Qt, QEvent, QObject, QProcess, QRect, QSize, QTimer, pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QIcon,
    QImage,
    QImageReader,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSlider,
    QStackedLayout,
    QStackedWidget,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
    QWidget,
)

from canvas import AnnotationCanvas
from panel import ToolPanel
from playlist import PlaylistPanel
from settings import Settings, SettingsDialog


# Brand palette
BLUE = "#132257"
LIGHT_BLUE = "#74AABB"
PITCH = "#5C8968"
SPURPLE = "#A072CB"
GOLD = "#989756"
RED = "#D43A2C"
WHITE = "#FFFFFF"

ASSET_DIR = _asset_dir()
LOGO_PATH = ASSET_DIR / "TEIFullWhiteWPurple.png"
BG_PATH = ASSET_DIR / "tei 2022Background.png"

VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".mkv"}

# Image formats we'd like to handle, in preference order. The set actually
# offered is intersected with what this Qt build can decode (see image_exts),
# so a stripped-down imageformats plugin dir degrades to "unsupported file"
# rather than a confusing failure at load time.
IMAGE_EXT_CANDIDATES = (
    ".png", ".jpg", ".jpeg", ".jfif", ".webp", ".bmp", ".gif", ".tif", ".tiff",
)

IMAGE_INFO_MS = 4000      # how long an image's dimensions sit in the readout
END_HOLD_ARM_MS = 450     # start watching for the end this far out
END_HOLD_MARGIN_MS = 60   # pause this far before the reported end

SKIP_SHORT_MS = 1000
SKIP_MED_MS = 10000
SKIP_LONG_MS = 30000

SPEED_MIN = 0.25
SPEED_MAX = 4.0
SPEED_DEFAULT = 1.0
SPEED_DEAD_ZONE = 0.25  # |rate| below this is treated as paused
SLIDER_RES = 1000
REVERSE_TICK_MS = 100
HOLD_THRESHOLD_MS = 100   # ms before a held arrow key enters 0.25× slow-mo
VOLUME_STEP = 5            # % per wheel notch
VOLUME_HINT_MS = 900       # how long Vol % is shown in the time label
EXPORT_STATUS_MS = 2500    # how long an export result is shown there
FFMPEG_TAIL_LINES = 20     # non-progress ffmpeg output kept for failure logs

# ffmpeg -progress emits bare "key=value" lines (frame=, out_time_us=, speed=,
# progress=, …). Anything not matching this shape is a diagnostic worth keeping.
_PROGRESS_LINE_RE = re.compile(r"^[a-z0-9_]+=")


def _fmt_clip_time(ms: int) -> str:
    """HH-MM-SS form, safe for filenames."""
    s, _ = divmod(max(0, ms), 1000)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{h:02d}-{m:02d}-{s:02d}"


def fmt_ms(ms: int) -> str:
    if ms <= 0:
        return "0:00"
    s, _ = divmod(ms, 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


_image_exts_cache: set[str] | None = None


def image_exts() -> set[str]:
    """Extensions from IMAGE_EXT_CANDIDATES that this Qt build can decode.

    Resolved lazily and cached: QImageReader needs the imageformats plugins
    loaded, which is only reliable once QApplication exists."""
    global _image_exts_cache
    if _image_exts_cache is None:
        available = {
            bytes(f).decode("ascii", "ignore").lower()
            for f in QImageReader.supportedImageFormats()
        }
        _image_exts_cache = {
            ext for ext in IMAGE_EXT_CANDIDATES if ext.lstrip(".") in available
        }
        logging.getLogger("image").info(
            "decodable image types: %s",
            " ".join(sorted(_image_exts_cache)) or "(none)",
        )
    return _image_exts_cache


def is_video(path: str) -> bool:
    return Path(path).suffix.lower() in VIDEO_EXTS


def is_image(path: str) -> bool:
    return Path(path).suffix.lower() in image_exts()


def is_supported(path: str) -> bool:
    """Anything the player can display. Widened to cover stills, which is what
    lets images through drops, playlists, m3u entries and the command line
    without each of those needing its own check."""
    return is_video(path) or is_image(path)


def is_m3u(path: str) -> bool:
    return Path(path).suffix.lower() in (".m3u", ".m3u8")


def open_filter() -> str:
    """File-dialog filter, built from what's actually decodable."""
    vid = " ".join(f"*{e}" for e in sorted(VIDEO_EXTS))
    img = " ".join(f"*{e}" for e in sorted(image_exts()))
    parts = [f"Video and images ({vid} {img})", f"Video ({vid})"]
    if img:
        parts.append(f"Images ({img})")
    parts.append("Playlists (*.m3u *.m3u8)")
    parts.append("All files (*)")
    return ";;".join(parts)


class Splash(QWidget):
    """Idle screen: brand background pattern with the tei logo centred."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._bg = QPixmap(str(BG_PATH)) if BG_PATH.exists() else QPixmap()
        self._logo = QPixmap(str(LOGO_PATH)) if LOGO_PATH.exists() else QPixmap()
        self.setMinimumSize(640, 360)

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        if self._bg.isNull():
            p.fillRect(self.rect(), QColor(BLUE))
        else:
            scaled = self._bg.scaled(
                self.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            p.drawPixmap(
                (self.width() - scaled.width()) // 2,
                (self.height() - scaled.height()) // 2,
                scaled,
            )
        if not self._logo.isNull():
            target_w = max(180, min(self.width() // 3, 360))
            logo = self._logo.scaledToWidth(
                target_w, Qt.TransformationMode.SmoothTransformation
            )
            p.drawPixmap(
                (self.width() - logo.width()) // 2,
                (self.height() - logo.height()) // 2,
                logo,
            )


class ImageView(QWidget):
    """Aspect-preserving still-image display, shown inside the video frame in
    place of the libVLC output.

    Living inside video_frame rather than on its own stacked page is
    deliberate: the annotation canvas is a top-level overlay tracking that
    frame's global geometry, so a still shown here inherits drawing, the
    cursor-mode rules and the panel-toggle repositioning with no changes.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pix = QPixmap()
        self._scaled = QPixmap()
        self.setAutoFillBackground(False)

    def set_image(self, pix: QPixmap) -> None:
        self._pix = pix
        self._scaled = QPixmap()   # invalidate cache
        self.update()

    def clear(self) -> None:
        self._pix = QPixmap()
        self._scaled = QPixmap()
        self.update()

    def has_image(self) -> bool:
        return not self._pix.isNull()

    def source_size(self) -> tuple[int, int]:
        return (self._pix.width(), self._pix.height()) if self.has_image() else (0, 0)

    def rendered_rect(self) -> tuple[int, int, int, int]:
        """(x, y, w, h) of the letterboxed image within this widget — the
        eyedropper needs it to map a click back to a source pixel."""
        if not self.has_image():
            return (0, 0, 0, 0)
        s = self._ensure_scaled()
        return (
            (self.width() - s.width()) // 2,
            (self.height() - s.height()) // 2,
            s.width(),
            s.height(),
        )

    def _ensure_scaled(self) -> QPixmap:
        # Rescaling a large still on every paint is wasteful, so cache per size.
        if self._scaled.isNull() or self._scaled.size() != self._fit_size():
            self._scaled = self._pix.scaled(
                self.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        return self._scaled

    def _fit_size(self):
        return self._pix.scaled(
            self.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        ).size()

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("black"))
        if not self.has_image():
            return
        s = self._ensure_scaled()
        p.drawPixmap(
            (self.width() - s.width()) // 2,
            (self.height() - s.height()) // 2,
            s,
        )


class VideoStage(QWidget):
    """libVLC video frame, with a still-image view stacked inside it. The
    annotation canvas is a separate top-level overlay window managed by
    MainWindow — see AnnotationCanvas.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background-color: black;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.video_frame = QFrame()
        self.video_frame.setStyleSheet("background-color: black;")
        self.video_frame.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.video_frame.setAttribute(
            Qt.WidgetAttribute.WA_DontCreateNativeAncestors, True
        )

        # Fills video_frame, hidden while video plays. libVLC renders straight
        # to the frame's HWND, so this only ever paints when playback is
        # stopped and there is nothing underneath to fight with.
        frame_layout = QVBoxLayout(self.video_frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)
        self.image_view = ImageView(self.video_frame)
        frame_layout.addWidget(self.image_view)
        self.image_view.hide()

        layout.addWidget(self.video_frame)

    def show_image(self, visible: bool) -> None:
        self.image_view.setVisible(visible)
        if visible:
            self.image_view.raise_()


class ExportButton(QWidget):
    """Composite: ✂ button on top, thin spurple progress strip below.
    The strip is its own sibling widget — not a child of the button — to
    sidestep the Qt6 QSS render path that was hiding child overlays until
    the very end of the export."""

    BAR_HEIGHT = 3
    clicked = pyqtSignal()

    def __init__(self, text: str = "✂", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._progress: float = 0.0

        self._btn = QPushButton(text)
        self._btn.setObjectName("frameBtn")
        self._btn.clicked.connect(self.clicked)

        self._bar = QWidget()
        self._bar.setFixedHeight(self.BAR_HEIGHT)
        self._bar.setStyleSheet(
            "background: rgba(255,255,255,28); border-radius: 1px;"
        )
        self._fill = QFrame(self._bar)
        self._fill.setStyleSheet("background: #A072CB; border: none;")
        self._fill.setGeometry(0, 0, 0, self.BAR_HEIGHT)
        self._bar.hide()

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        v.addWidget(self._btn)
        v.addWidget(self._bar)

    # ── Pass-throughs so existing call-sites keep working ────────────────

    def setObjectName(self, name: str) -> None:
        # Forward to the inner button so #frameBtn QSS still applies.
        self._btn.setObjectName(name)
        super().setObjectName(name + "Wrap")

    def setToolTip(self, tip: str) -> None:
        self._btn.setToolTip(tip)

    def setEnabled(self, enabled: bool) -> None:
        self._btn.setEnabled(enabled)

    # ── Progress ─────────────────────────────────────────────────────────

    def set_progress(self, p: float) -> None:
        p = max(0.0, min(1.0, p))
        if abs(p - self._progress) < 0.005:
            return
        self._progress = p
        if p <= 0.0:
            self._bar.hide()
            self._fill.setGeometry(0, 0, 0, self.BAR_HEIGHT)
            return
        if not self._bar.isVisible():
            self._bar.show()
        self._update_fill_geometry()

    def _update_fill_geometry(self) -> None:
        w = max(1, int(self._bar.width() * self._progress))
        self._fill.setGeometry(0, 0, w, self.BAR_HEIGHT)

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        if self._progress > 0.0:
            self._update_fill_geometry()


class TrimSlider(QSlider):
    """Timeline slider that overlays an in/out trim band on top of the
    standard groove. Positions are 0..1 in normalised media time."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._in_pos: float | None = None
        self._out_pos: float | None = None
        self._groove_drag = False

    def set_trim(self, in_pos: float | None, out_pos: float | None) -> None:
        self._in_pos = in_pos
        self._out_pos = out_pos
        self.update()

    # ── Click-to-seek ────────────────────────────────────────────────────
    # QSlider's default groove click pages by pageStep, which on a timeline
    # reads as "nothing happened". Jump straight to the clicked position
    # instead, the way every other video player behaves.

    def _style_rects(self):
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        style = self.style()
        groove = style.subControlRect(
            QStyle.ComplexControl.CC_Slider, opt,
            QStyle.SubControl.SC_SliderGroove, self,
        )
        handle = style.subControlRect(
            QStyle.ComplexControl.CC_Slider, opt,
            QStyle.SubControl.SC_SliderHandle, self,
        )
        return opt, groove, handle

    def _value_at(self, x: int) -> int:
        opt, groove, handle = self._style_rects()
        span = groove.width() - handle.width()
        if span <= 0:
            return self.minimum()
        # Offset by half a handle so the click lands under the cursor rather
        # than under the handle's left edge.
        pos = x - groove.x() - handle.width() // 2
        return QStyle.sliderValueFromPosition(
            self.minimum(), self.maximum(), pos, span, opt.upsideDown
        )

    def _x_at(self, frac: float) -> int:
        """Inverse of _value_at: x of the handle centre at normalised frac.
        Used by paintEvent so trim notches line up with the playhead instead
        of the groove edges — they differ by half a handle at the extremes."""
        _opt, groove, handle = self._style_rects()
        span = groove.width() - handle.width()
        if span <= 0:
            return groove.x()
        frac = max(0.0, min(1.0, frac))
        return int(groove.x() + handle.width() / 2 + frac * span)

    def mousePressEvent(self, ev) -> None:
        if ev.button() != Qt.MouseButton.LeftButton or not self.isEnabled():
            super().mousePressEvent(ev)
            return
        _opt, _groove, handle = self._style_rects()
        if handle.contains(ev.position().toPoint()):
            # On the handle already — let Qt run its normal drag.
            super().mousePressEvent(ev)
            return
        # setSliderDown emits sliderPressed, so the transport's existing
        # pressed/dragged/released seek flow runs unchanged.
        self._groove_drag = True
        self.setSliderDown(True)
        self.setValue(self._value_at(int(ev.position().x())))
        ev.accept()

    def mouseMoveEvent(self, ev) -> None:
        if self._groove_drag:
            # Qt's own drag tracking never armed, so scrub it ourselves.
            self.setValue(self._value_at(int(ev.position().x())))
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        if self._groove_drag:
            self._groove_drag = False
            self.setSliderDown(False)  # emits sliderReleased -> commits seek
            ev.accept()
            return
        super().mouseReleaseEvent(ev)

    def paintEvent(self, ev) -> None:
        super().paintEvent(ev)
        if self._in_pos is None and self._out_pos is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        rect = self.rect()
        cy = rect.center().y()
        band_h = 8
        if self._in_pos is not None and self._out_pos is not None:
            x1 = self._x_at(self._in_pos)
            x2 = self._x_at(self._out_pos)
            if x2 > x1:
                p.fillRect(
                    x1, cy - band_h // 2, x2 - x1, band_h,
                    QColor(160, 114, 203, 130),
                )
        notch_pen = QPen(QColor(160, 114, 203, 230), 2)
        p.setPen(notch_pen)
        for pos in (self._in_pos, self._out_pos):
            if pos is None:
                continue
            x = self._x_at(pos)
            p.drawLine(x, rect.top() + 2, x, rect.bottom() - 2)
        p.end()


class TransportBar(QWidget):
    open_clicked = pyqtSignal()
    play_pause_clicked = pyqtSignal()
    skip_clicked = pyqtSignal(int)        # delta milliseconds
    seek_pressed = pyqtSignal()
    seek_released = pyqtSignal()
    seek_dragged = pyqtSignal(float)      # 0..1
    speed_changed = pyqtSignal(float)
    frame_clicked = pyqtSignal()
    snapshot_clicked = pyqtSignal()
    settings_clicked = pyqtSignal()
    stop_clicked = pyqtSignal()
    loop_toggled = pyqtSignal(bool)
    export_clicked = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controls_collapsed = False

        self.btn_open = QPushButton("Open")

        self.btn_back30 = QPushButton("«30")
        self.btn_back10 = QPushButton("«10")
        self.btn_back1 = QPushButton("«1")
        self.btn_play = QPushButton("Play")
        self.btn_stop = QPushButton("■")
        self.btn_stop.setObjectName("skipBtn")
        self.btn_stop.setToolTip("Stop and unload video")
        self.btn_fwd1 = QPushButton("1»")
        self.btn_fwd10 = QPushButton("10»")
        self.btn_fwd30 = QPushButton("30»")
        for b in (self.btn_back30, self.btn_back10, self.btn_back1,
                  self.btn_fwd1, self.btn_fwd10, self.btn_fwd30):
            b.setObjectName("skipBtn")

        self.timeline = TrimSlider()
        self.timeline.setRange(0, SLIDER_RES)
        self.timeline.setEnabled(False)

        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setMinimumWidth(120)
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.speed_slider.setRange(int(-SPEED_MAX * 100), int(SPEED_MAX * 100))
        self.speed_slider.setValue(int(SPEED_DEFAULT * 100))
        self.speed_slider.setSingleStep(5)
        self.speed_slider.setPageStep(25)
        self.speed_slider.setFixedWidth(220)

        self.speed_label = QLabel("1.00x")
        self.speed_label.setMinimumWidth(64)
        self.speed_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.btn_speed_reset = QPushButton("1x")
        self.btn_speed_reset.setFixedWidth(40)

        self.btn_frame = QPushButton("Frame")
        self.btn_frame.setObjectName("frameBtn")
        self.btn_frame.setToolTip("Toggle window frame (F11)")

        self.btn_snapshot = QPushButton("Snap")
        self.btn_snapshot.setObjectName("frameBtn")
        self.btn_snapshot.setToolTip(
            "Save snapshot of current frame  (Shift: include annotations)"
        )

        self.btn_export = ExportButton("✂")
        self.btn_export.setObjectName("frameBtn")
        self.btn_export.setToolTip("Export trimmed clip  (Shift+E)")

        self.btn_loop = QPushButton("⟲")
        self.btn_loop.setObjectName("frameBtn")
        self.btn_loop.setCheckable(True)
        self.btn_loop.setFixedWidth(32)
        self.btn_loop.setToolTip("Loop playback")

        self.btn_settings = QPushButton("⚙")
        self.btn_settings.setObjectName("frameBtn")
        self.btn_settings.setFixedWidth(32)
        self.btn_settings.setToolTip("Settings")

        # Toggle that retracts the controls row above the timeline. Uses the
        # same #floatToggle styling as the side-panel toggles for consistency.
        self.btn_controls_toggle = QPushButton("▼")
        self.btn_controls_toggle.setObjectName("floatToggle")
        self.btn_controls_toggle.setFixedSize(28, 18)
        self.btn_controls_toggle.setToolTip("Hide controls")
        self.btn_controls_toggle.clicked.connect(self._toggle_controls)

        # Controls row (retractable)
        self.controls_row = QWidget()
        controls = QHBoxLayout(self.controls_row)
        controls.setContentsMargins(10, 6, 10, 4)
        controls.setSpacing(5)
        controls.addWidget(self.btn_open)
        controls.addSpacing(8)
        controls.addWidget(self.btn_back30)
        controls.addWidget(self.btn_back10)
        controls.addWidget(self.btn_back1)
        controls.addWidget(self.btn_play)
        controls.addWidget(self.btn_stop)
        controls.addWidget(self.btn_fwd1)
        controls.addWidget(self.btn_fwd10)
        controls.addWidget(self.btn_fwd30)
        controls.addStretch(1)
        controls.addWidget(QLabel("Speed"))
        controls.addWidget(self.speed_slider)
        controls.addWidget(self.speed_label)
        controls.addWidget(self.btn_speed_reset)
        controls.addStretch(1)
        controls.addWidget(self.btn_snapshot)
        controls.addWidget(self.btn_export)
        controls.addWidget(self.btn_loop)
        controls.addWidget(self.btn_frame)
        controls.addWidget(self.btn_settings)

        # Timeline row (always visible) — toggle, scrubber, time readout.
        self.timeline_row = QWidget()
        tl = QHBoxLayout(self.timeline_row)
        tl.setContentsMargins(10, 2, 10, 6)
        tl.setSpacing(8)
        tl.addWidget(self.btn_controls_toggle)
        tl.addWidget(self.timeline, 1)
        tl.addWidget(self.time_label)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self.controls_row)
        outer.addWidget(self.timeline_row)

        self.btn_open.clicked.connect(self.open_clicked)
        self.btn_stop.clicked.connect(self.stop_clicked)
        self.btn_frame.clicked.connect(self.frame_clicked)
        self.btn_snapshot.clicked.connect(self.snapshot_clicked)
        self.btn_settings.clicked.connect(self.settings_clicked)
        self.btn_export.clicked.connect(self.export_clicked)
        self.btn_loop.toggled.connect(self.loop_toggled)
        self.btn_play.clicked.connect(self.play_pause_clicked)
        self.btn_back30.clicked.connect(lambda: self.skip_clicked.emit(-SKIP_LONG_MS))
        self.btn_back10.clicked.connect(lambda: self.skip_clicked.emit(-SKIP_MED_MS))
        self.btn_back1.clicked.connect(lambda: self.skip_clicked.emit(-SKIP_SHORT_MS))
        self.btn_fwd1.clicked.connect(lambda: self.skip_clicked.emit(SKIP_SHORT_MS))
        self.btn_fwd10.clicked.connect(lambda: self.skip_clicked.emit(SKIP_MED_MS))
        self.btn_fwd30.clicked.connect(lambda: self.skip_clicked.emit(SKIP_LONG_MS))
        self.timeline.sliderPressed.connect(self.seek_pressed)
        self.timeline.sliderReleased.connect(self.seek_released)
        self.timeline.valueChanged.connect(self._on_timeline_changed)
        self.speed_slider.valueChanged.connect(self._on_speed_changed)
        self.speed_slider.sliderReleased.connect(self._on_speed_released)
        self.btn_speed_reset.clicked.connect(
            lambda: self.speed_slider.setValue(int(SPEED_DEFAULT * 100))
        )

        # Prevent any transport widget from stealing keyboard focus so that
        # arrow-key hotkeys always reach MainWindow regardless of mouse use.
        for child in self.findChildren(QWidget):
            child.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def _on_timeline_changed(self, val: int) -> None:
        if self.timeline.isSliderDown():
            self.seek_dragged.emit(val / SLIDER_RES)

    def _on_speed_changed(self, val: int) -> None:
        rate = val / 100.0
        if abs(rate) < SPEED_DEAD_ZONE:
            self.speed_label.setText("0.00x")
            self.speed_changed.emit(0.0)
        else:
            self.speed_label.setText(f"{rate:.2f}x")
            self.speed_changed.emit(rate)

    def _on_speed_released(self) -> None:
        if abs(self.speed_slider.value()) < int(SPEED_DEAD_ZONE * 100):
            self.speed_slider.setValue(0)

    def set_play_label(self, playing: bool) -> None:
        self.btn_play.setText("Pause" if playing else "Play")

    def set_position(self, pos: float) -> None:
        if self.timeline.isSliderDown():
            return
        self.timeline.blockSignals(True)
        self.timeline.setValue(int(pos * SLIDER_RES))
        self.timeline.blockSignals(False)

    def set_times(self, current_ms: int, total_ms: int) -> None:
        self.time_label.setText(f"{fmt_ms(current_ms)} / {fmt_ms(total_ms)}")

    def set_loaded(self, loaded: bool) -> None:
        self.timeline.setEnabled(loaded)

    def _toggle_controls(self) -> None:
        self._controls_collapsed = not self._controls_collapsed
        self.controls_row.setVisible(not self._controls_collapsed)
        self.btn_controls_toggle.setText(
            "▲" if self._controls_collapsed else "▼"
        )
        self.btn_controls_toggle.setToolTip(
            "Show controls" if self._controls_collapsed
            else "Hide controls"
        )


class MainWindow(QMainWindow):
    POLL_MS = 200

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("TEIPlayer")
        self.resize(1200, 720)
        self.setAcceptDrops(True)

        self._settings = Settings()

        self.vlc_instance: vlc.Instance = vlc.Instance(
            ["--quiet", "--no-snapshot-preview"]
        )
        self.player: vlc.MediaPlayer = self.vlc_instance.media_player_new()
        self._user_seeking = False
        self._media_loaded = False

        self._reverse_rate = 0.0
        self._reverse_accum_ms = 0.0
        self._reverse_last_target: int | None = None
        self._reverse_timer = QTimer(self)
        self._reverse_timer.setInterval(REVERSE_TICK_MS)
        self._reverse_timer.timeout.connect(self._reverse_step)

        # Forward slow-mo uses the same pause-and-set_time scheme as reverse,
        # rather than libVLC's set_rate(0.25). That avoids a "jump" on resume
        # caused by buffered frames decoded at the old rate.
        self._forward_rate = 0.0
        self._forward_accum_ms = 0.0
        self._forward_last_target: int | None = None
        self._forward_timer = QTimer(self)
        self._forward_timer.setInterval(REVERSE_TICK_MS)
        self._forward_timer.timeout.connect(self._forward_step)

        # Status hold — deadline (ms-since-epoch) until which the time label
        # shows a transient message ("Vol N%", "Export OK", …) instead of the
        # elapsed/total readout. See _flash_status().
        self._status_hold_until = 0

        # Held-arrow slow-motion state
        self._held_direction = 0  # -1 reverse, 0 idle, 1 forward
        self._pending_hold_direction = 0
        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.timeout.connect(self._enter_slow_mo)

        # End-of-video handling
        self._last_known_length = 0   # cached before player.stop() loses it
        self._pending_seek_ms: int | None = None  # deferred seek after async play()

        # Trim state
        self._trim_in_ms: int | None = None
        self._trim_out_ms: int | None = None
        self._ffmpeg_proc: QProcess | None = None
        self._export_total_us: int = 0
        # Channels are merged, so ffmpeg's diagnostics arrive interleaved with
        # -progress output on stdout. Keep the last few non-progress lines
        # around — on failure they are the only explanation we get.
        self._ffmpeg_tail: list[str] = []

        # Playlist state
        self._playlist: list[str] = []
        self._playlist_idx: int = -1
        self._current_path: str | None = None
        self._loop: bool = False
        self._auto_advance: bool = True
        self._per_file_annotations: dict[str, list] = {}

        # Still-image state. Deliberately separate from _media_loaded: every
        # transport action is already gated on that flag, so leaving it False
        # for an image makes play/seek/speed/trim no-ops for free.
        self._image_loaded: bool = False
        self._end_hold_armed: bool = False
        self._current_image: QImage | None = None
        self._image_info: str = ""

        self.splash = Splash()
        self.stage = VideoStage()

        self.pages = QStackedWidget()
        self.pages.addWidget(self.splash)
        self.pages.addWidget(self.stage)
        self.pages.currentChanged.connect(self._on_page_changed)

        # Annotation canvas: top-level frameless window tracking the video frame.
        self.canvas = AnnotationCanvas(parent=self, target_widget=self.stage.video_frame)

        self.tool_panel = ToolPanel()
        self._prev_tool = "cursor"

        self.playlist_panel = PlaylistPanel()
        self.playlist_panel.hide()

        self.transport = TransportBar()

        central = QWidget()
        v = QVBoxLayout(central)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        self.upper = QWidget()
        h = QHBoxLayout(self.upper)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        h.addWidget(self.tool_panel)
        h.addWidget(self.playlist_panel)
        h.addWidget(self.pages, 1)

        v.addWidget(self.upper, 1)
        v.addWidget(self.transport)
        self.setCentralWidget(central)

        # Floating toggle buttons. Top-level Tool windows so they can stack
        # above the AnnotationCanvas (which is also a Tool window covering the
        # video). They follow MainWindow's geometry via _position_floating_toggles.
        self.btn_tool_toggle = self._make_float_toggle(
            "▲", "Collapse annotations", self._toggle_tool_panel
        )
        self.btn_playlist_toggle = self._make_float_toggle(
            "▲", "Collapse playlist", self._toggle_playlist_panel
        )

        self._wire_transport()
        self._wire_panel()
        self._wire_playlist()
        self._wire_shortcuts()

        self.poll = QTimer(self)
        self.poll.setInterval(self.POLL_MS)
        self.poll.timeout.connect(self._tick)
        self.poll.start()

    def _wire_transport(self) -> None:
        t = self.transport
        t.open_clicked.connect(self._open_file)
        t.play_pause_clicked.connect(self._toggle_play)
        t.skip_clicked.connect(self._skip)
        t.seek_pressed.connect(self._begin_seek)
        t.seek_released.connect(self._end_seek)
        t.seek_dragged.connect(self._on_seek_drag)
        t.speed_changed.connect(self._set_speed)
        t.frame_clicked.connect(self._toggle_frame)
        t.snapshot_clicked.connect(self._on_snapshot_clicked)
        t.settings_clicked.connect(self._open_settings)
        t.stop_clicked.connect(self._stop_media)
        t.loop_toggled.connect(self._set_loop)
        t.export_clicked.connect(self._export_clip)

    def _wire_playlist(self) -> None:
        p = self.playlist_panel
        p.play_index.connect(self._load_playlist_index)
        p.remove_index.connect(self._remove_playlist_index)
        p.order_changed.connect(self._on_playlist_order_changed)
        p.auto_advance_changed.connect(self._set_auto_advance)
        p.clear_requested.connect(self._clear_playlist)
        p.save_requested.connect(self._save_m3u)

    def _wire_panel(self) -> None:
        p = self.tool_panel
        c = self.canvas
        p.tool_changed.connect(self._on_tool_changed)
        p.color_changed.connect(c.set_color)
        p.width_changed.connect(c.set_width)
        p.opacity_changed.connect(c.set_opacity)
        p.cursor_highlight_toggled.connect(c.set_cursor_highlight)
        p.undo_clicked.connect(c.undo)
        p.clear_clicked.connect(c.clear)
        p.fill_mode_changed.connect(c.update_selected_fill_mode)
        p.fill_color_changed.connect(c.update_selected_fill_color)
        c.selection_changed.connect(self.tool_panel.show_fill_for)
        c.sample_requested.connect(self._on_sample)
        c.wheel_scrolled.connect(self._adjust_volume)
        c.middle_clicked.connect(self._toggle_mute)
        c.files_dropped.connect(self._handle_dropped_paths)
        # Apply panel defaults to canvas (yellow stroke, etc.)
        c.set_color(p._current_color)

    def _on_tool_changed(self, tool: str) -> None:
        self.canvas.set_tool(tool)
        if tool != "sample":
            self._prev_tool = tool

    def wheelEvent(self, event):
        # Wheel anywhere on the main window adjusts volume too.
        notches = event.angleDelta().y() // 120
        if notches:
            self._adjust_volume(notches)
            event.accept()

    def _adjust_volume(self, notches: int) -> None:
        if notches == 0:
            return
        current = self.player.audio_get_volume()
        if current < 0:
            current = 100
        new = max(0, min(100, current + notches * VOLUME_STEP))
        self.player.audio_set_volume(new)
        self._flash_status(f"Vol {new}%")

    def _flash_status(self, text: str, hold_ms: int = VOLUME_HINT_MS) -> None:
        """Show a transient message in the time label and hold it there.

        _tick() rewrites that label on every timer fire, so a bare setText()
        survives only until the next tick — the hold deadline is what makes
        the message readable."""
        from PyQt6.QtCore import QDateTime
        self._status_hold_until = QDateTime.currentMSecsSinceEpoch() + hold_ms
        self.transport.time_label.setText(text)

    # ── Frame capture ────────────────────────────────────────────────────

    def _current_frame_image(self) -> QImage | None:
        """Native-resolution image of what is on screen: the decoded video
        frame via libVLC, or the loaded still."""
        if self._image_loaded:
            return self._current_image
        if not self._media_loaded:
            return None
        vw = self.player.video_get_width()
        vh = self.player.video_get_height()
        if vw <= 0 or vh <= 0:
            return None
        fd, tmp_path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            if self.player.video_take_snapshot(0, tmp_path, vw, vh) != 0:
                return None
            img = QImage(tmp_path)
            return None if img.isNull() else img
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def _picture_rect_on_canvas(self) -> tuple[int, int, int, int]:
        """(x, y, w, h) of the picture within the canvas, excluding letterbox
        bars. Shared by the eyedropper and annotated capture so the
        aspect-fit arithmetic lives in exactly one place."""
        if self._image_loaded:
            return self.stage.image_view.rendered_rect()
        vw = self.player.video_get_width()
        vh = self.player.video_get_height()
        cw, ch = self.canvas.width(), self.canvas.height()
        if vw <= 0 or vh <= 0 or cw <= 0 or ch <= 0:
            return (0, 0, 0, 0)
        video_aspect = vw / vh
        canvas_aspect = cw / ch
        if video_aspect > canvas_aspect:
            rw, rh = cw, int(cw / video_aspect)
        else:
            rh, rw = ch, int(ch * video_aspect)
        return ((cw - rw) // 2, (ch - rh) // 2, rw, rh)

    def _on_snapshot_clicked(self) -> None:
        # Shift-click the Snap button for the annotated variant, mirroring the
        # Shift+cursor-key and Shift+click idioms already used elsewhere.
        mods = QApplication.keyboardModifiers()
        self._write_snapshot(
            bool(mods & Qt.KeyboardModifier.ShiftModifier)
        )

    def _save_snapshot(self) -> None:
        self._write_snapshot(False)

    def _save_snapshot_annotated(self) -> None:
        self._write_snapshot(True)

    def _write_snapshot(self, with_annotations: bool) -> None:
        """Save the current frame or still as PNG at native resolution.

        With annotations, the canvas is re-rendered at the output size rather
        than scaled up from screen size — strokes are vector paths, so they
        stay crisp — and transient editing UI is excluded. Marks drawn over
        the letterbox bars fall outside the picture and are cropped away."""
        img = self._current_frame_image()
        if img is None:
            return

        if with_annotations:
            x, y, w, h = self._picture_rect_on_canvas()
            if w <= 0 or h <= 0:
                self._flash_status("Nothing to capture", EXPORT_STATUS_MS)
                return
            overlay = self.canvas.render_overlay(
                QSize(img.width(), img.height()), QRect(x, y, w, h)
            )
            composed = img.copy()
            p = QPainter(composed)
            p.drawImage(0, 0, overlay)
            p.end()
            img = composed

        stem = Path(self._current_path).stem if self._current_path else "snapshot"
        suffix = "_annotated" if with_annotations else ""
        default = str(
            Path(self._settings.screenshot_dir) / f"{stem}{suffix}.png"
        )
        path, _ = QFileDialog.getSaveFileName(
            self, "Save snapshot", default, "PNG image (*.png)"
        )
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
        self._settings.screenshot_dir = str(Path(path).parent)
        self._settings.save()
        if img.save(path, "PNG"):
            self._flash_status(
                "Snapshot saved" + (" (annotated)" if with_annotations else ""),
                EXPORT_STATUS_MS,
            )
            logging.getLogger("snapshot").info(
                "saved %s (annotated=%s)", path, with_annotations
            )
        else:
            self._flash_status("Snapshot failed", EXPORT_STATUS_MS)
            logging.getLogger("snapshot").error("failed to save %s", path)

    def _on_sample(self, pt) -> None:
        """Sample tool clicked at a canvas-local point — read that pixel from
        the current frame or still, apply as stroke colour, revert tool."""
        try:
            img = self._current_frame_image()
            if img is None:
                return
            x, y, w, h = self._picture_rect_on_canvas()
            if w <= 0 or h <= 0:
                return
            px, py = pt.x(), pt.y()
            if not (x <= px < x + w and y <= py < y + h):
                return
            sx = int((px - x) * img.width() / w)
            sy = int((py - y) * img.height() / h)
            if 0 <= sx < img.width() and 0 <= sy < img.height():
                self.tool_panel.set_stroke_color(QColor(img.pixel(sx, sy)))
        finally:
            self.tool_panel.select_tool(self._prev_tool or "cursor")

    # Remappable shortcuts (rebuilt when settings change).
    _dyn_shortcuts: list  # list[QShortcut]

    def _wire_shortcuts(self) -> None:
        self._dyn_shortcuts = []

        def fix(seq: str, slot) -> None:
            QShortcut(QKeySequence(seq), self).activated.connect(slot)

        # Always-active, non-remappable
        fix("Space",  self._toggle_play)
        fix("Ctrl+O", self._open_file)
        fix("F11",    self._toggle_frame)
        fix("Escape", lambda: self.tool_panel.select_tool("cursor"))
        fix("Ctrl+Z", self.canvas.undo)
        fix("Delete", self._delete_pressed)
        fix("Ctrl+Q", self.close)
        # Secondary speed aliases (Q/W mirror [/])
        fix("Q", lambda: self._step_speed(-0.25))
        fix("W", lambda: self._step_speed(0.25))

        self._apply_hotkeys()

    def _apply_hotkeys(self) -> None:
        for sc in self._dyn_shortcuts:
            sc.deleteLater()
        self._dyn_shortcuts.clear()

        hk = self._settings.hotkeys

        def bind(action: str, slot) -> None:
            seq = hk.get(action, "")
            if not seq:
                return
            try:
                sc = QShortcut(QKeySequence(seq), self)
                sc.activated.connect(slot)
                self._dyn_shortcuts.append(sc)
            except Exception:
                pass

        bind("play_pause",   self._toggle_play)
        bind("skip_back_5",  lambda: self._skip(-1000))
        bind("skip_back_10", lambda: self._skip(-10000))
        bind("skip_back_30", lambda: self._skip(-30000))
        bind("skip_fwd_5",   lambda: self._skip(1000))
        bind("skip_fwd_10",  lambda: self._skip(10000))
        bind("skip_fwd_30",  lambda: self._skip(30000))
        bind("speed_down",   lambda: self._step_speed(-0.25))
        bind("speed_up",     lambda: self._step_speed(0.25))
        bind("screenshot",   self._save_snapshot)
        bind("screenshot_annotated", self._save_snapshot_annotated)
        bind("playlist_prev",   lambda: self._playlist_step(-1))
        bind("playlist_next",   lambda: self._playlist_step(1))
        bind("playlist_remove", self._delete_playlist_item)
        bind("autoplay_toggle", self._toggle_autoplay)
        bind("mute_toggle",  self._toggle_mute)
        bind("speed_one",    lambda: self.transport.speed_slider.setValue(
            int(SPEED_DEFAULT * 100)
        ))
        bind("tool_cursor",  lambda: self.tool_panel.select_tool("cursor"))
        bind("tool_select",  lambda: self.tool_panel.select_tool("select"))
        bind("tool_pen",     lambda: self.tool_panel.select_tool("pen"))
        bind("tool_arrow",   lambda: self.tool_panel.select_tool("arrow"))
        bind("tool_shapes",  lambda: self.tool_panel.select_tool("shapes"))
        bind("tool_sample",  lambda: self.tool_panel.select_tool("sample"))
        bind("tool_track",   lambda: self.tool_panel.select_tool("track"))
        bind("tool_link",    lambda: self.tool_panel.select_tool("link"))
        bind("set_trim_in",  self._set_trim_in)
        bind("set_trim_out", self._set_trim_out)
        bind("clear_trim",   self._clear_trim)
        bind("export_clip",  self._export_clip)
        # Shift + cursor-tool key → toggle the cursor highlighter
        cursor_seq = hk.get("tool_cursor", "")
        if cursor_seq:
            try:
                sc = QShortcut(QKeySequence("Shift+" + cursor_seq), self)
                sc.activated.connect(self._toggle_cursor_highlight)
                self._dyn_shortcuts.append(sc)
            except Exception:
                pass
        # prev_frame / next_frame handled via keyPressEvent (need hold detection)

    def _toggle_cursor_highlight(self) -> None:
        self.tool_panel.btn_highlight.toggle()

    def attach_player(self) -> None:
        """Bind libvlc output to the video frame's native HWND. Call after show()."""
        hwnd = int(self.stage.video_frame.winId())
        if sys.platform == "win32":
            self.player.set_hwnd(hwnd)
        elif sys.platform == "darwin":
            self.player.set_nsobject(hwnd)
        else:
            self.player.set_xwindow(hwnd)

    def _stop_media(self) -> None:
        # Stop button: unload current file but keep playlist intact.
        self._stop_media_keep_playlist()

    def _stop_media_keep_playlist(self) -> None:
        if not self._media_loaded and not self._image_loaded:
            return
        self._save_current_annotations()
        self._stop_reverse()
        self._held_direction = 0
        self._pending_seek_ms = None
        self.player.stop()
        self._unload_image()
        self._media_loaded = False
        self._current_path = None
        self._last_known_length = 0
        self.transport.set_loaded(False)
        self.transport.set_play_label(False)
        self.transport.set_position(0.0)
        self.transport.set_times(0, 0)
        self.pages.setCurrentWidget(self.splash)
        self.canvas.hide()
        self.canvas.set_strokes([])
        self.setWindowTitle("TEIPlayer")

    def _delete_pressed(self) -> None:
        # Defer to playlist when its list has focus; otherwise clear annotations.
        if self.playlist_panel.isVisible() and self.playlist_panel.list_has_focus():
            return
        self.canvas.clear()

    # ── Trim & export ────────────────────────────────────────────────────

    def _set_trim_in(self) -> None:
        if not self._media_loaded:
            return
        cur = self.player.get_time()
        if cur < 0:
            return
        self._trim_in_ms = int(cur)
        if self._trim_out_ms is not None and self._trim_out_ms <= self._trim_in_ms:
            self._trim_out_ms = None
        self._refresh_trim_overlay()
        logging.getLogger("trim").info("in=%d ms", self._trim_in_ms)

    def _set_trim_out(self) -> None:
        if not self._media_loaded:
            return
        cur = self.player.get_time()
        if cur < 0:
            return
        self._trim_out_ms = int(cur)
        if self._trim_in_ms is not None and self._trim_out_ms <= self._trim_in_ms:
            self._trim_in_ms = None
        self._refresh_trim_overlay()
        logging.getLogger("trim").info("out=%d ms", self._trim_out_ms)

    def _clear_trim(self) -> None:
        self._trim_in_ms = None
        self._trim_out_ms = None
        self._refresh_trim_overlay()

    def _refresh_trim_overlay(self) -> None:
        total = self._last_known_length or self.player.get_length() or 0
        if total <= 0:
            self.transport.timeline.set_trim(None, None)
            return
        in_pos = self._trim_in_ms / total if self._trim_in_ms is not None else None
        out_pos = self._trim_out_ms / total if self._trim_out_ms is not None else None
        self.transport.timeline.set_trim(in_pos, out_pos)

    def _suggested_clip_filename(self) -> str:
        if not self._current_path or self._trim_in_ms is None or self._trim_out_ms is None:
            return "clip.mp4"
        stem = Path(self._current_path).stem
        return f"{stem}_{_fmt_clip_time(self._trim_in_ms)}_to_{_fmt_clip_time(self._trim_out_ms)}.mp4"

    def _export_clip(self) -> None:
        if self._ffmpeg_proc is not None and self._ffmpeg_proc.state() != QProcess.ProcessState.NotRunning:
            self._flash_status("Export in progress…")
            return
        if not self._current_path:
            return
        if self._image_loaded:
            # Trim can never be set on a still, so the message below would be
            # actively misleading here.
            self._flash_status("Can't export a still", EXPORT_STATUS_MS)
            return
        if self._trim_in_ms is None or self._trim_out_ms is None:
            self._flash_status("Set in (I) and out (O) first", EXPORT_STATUS_MS)
            return
        if self._trim_out_ms <= self._trim_in_ms:
            self._flash_status("Out must be after in", EXPORT_STATUS_MS)
            return
        ffmpeg_exe = ASSET_DIR / "ffmpeg.exe"
        if not ffmpeg_exe.exists():
            self._flash_status("ffmpeg.exe missing", EXPORT_STATUS_MS)
            logging.getLogger("export").error("ffmpeg.exe not at %s", ffmpeg_exe)
            return
        suggested = str(Path(self._settings.video_open_dir) / self._suggested_clip_filename())
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Export clip", suggested, "MP4 video (*.mp4)"
        )
        if not out_path:
            return
        if not out_path.lower().endswith(".mp4"):
            out_path += ".mp4"
        in_s = self._trim_in_ms / 1000.0
        dur_s = (self._trim_out_ms - self._trim_in_ms) / 1000.0
        self._export_total_us = int(dur_s * 1_000_000)
        self._ffmpeg_tail = []
        # -ss BEFORE -i: input-side seek, so ffmpeg jumps to the in-point
        # instead of decoding and discarding everything ahead of it. Since we
        # re-encode, this is still frame-accurate — ffmpeg decodes from the
        # preceding keyframe and trims. Placing -ss after -i costs minutes on a
        # long source for no accuracy gain. libx264 + aac into mp4.
        # -progress pipe:1 makes ffmpeg stream out_time_us etc. to stdout so we
        # can drive the export button's progress fill in real time.
        args = [
            "-y", "-hide_banner", "-loglevel", "error",
            "-progress", "pipe:1", "-nostats",
            "-ss", f"{in_s:.3f}",
            "-i", self._current_path,
            "-t", f"{dur_s:.3f}",
            "-c:v", "libx264", "-preset", "fast", "-crf", "18",
            "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart",
            out_path,
        ]
        self._ffmpeg_proc = QProcess(self)
        self._ffmpeg_proc.setProgram(str(ffmpeg_exe))
        self._ffmpeg_proc.setArguments(args)
        # Merge stderr into stdout so progress + any error lines arrive on a
        # single channel (avoids Windows pipe-buffering corner cases when one
        # channel is unread).
        self._ffmpeg_proc.setProcessChannelMode(
            QProcess.ProcessChannelMode.MergedChannels
        )
        self._ffmpeg_proc.readyReadStandardOutput.connect(self._on_ffmpeg_progress)
        self._ffmpeg_proc.finished.connect(
            lambda code, status, p=out_path: self._on_export_finished(code, status, p)
        )
        self._ffmpeg_proc.errorOccurred.connect(
            lambda err: logging.getLogger("export").error("ffmpeg QProcess error: %s", err)
        )
        self.transport.time_label.setText("Exporting…")
        self.transport.btn_export.set_progress(0.0)
        logging.getLogger("export").info(
            "ffmpeg %s", " ".join(f'"{a}"' if " " in a else a for a in args)
        )
        self._ffmpeg_proc.start()

    def _on_ffmpeg_progress(self) -> None:
        if self._ffmpeg_proc is None:
            return
        raw = bytes(self._ffmpeg_proc.readAllStandardOutput()).decode(errors="ignore")
        if not raw:
            return
        log = logging.getLogger("export")
        out_us: int | None = None
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            log.debug("ffmpeg: %s", line)
            if not _PROGRESS_LINE_RE.match(line):
                # Not a -progress key=value pair, so it's a diagnostic.
                self._ffmpeg_tail.append(line)
                del self._ffmpeg_tail[:-FFMPEG_TAIL_LINES]
                continue
            if self._export_total_us <= 0:
                continue
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    out_us = int(line.split("=", 1)[1])
                except ValueError:
                    pass
            elif line.startswith("out_time="):
                # HH:MM:SS.microseconds fallback (older ffmpeg builds).
                ts = line.split("=", 1)[1]
                try:
                    h, m, sus = ts.split(":")
                    if "." in sus:
                        s, us = sus.split(".", 1)
                        us = us.ljust(6, "0")[:6]
                    else:
                        s, us = sus, "0"
                    out_us = ((int(h) * 3600 + int(m) * 60 + int(s)) * 1_000_000
                              + int(us))
                except (ValueError, IndexError):
                    pass
        if out_us is not None:
            p = out_us / self._export_total_us
            log.info("progress %.1f%% (%d/%d us)", p * 100,
                     out_us, self._export_total_us)
            self.transport.btn_export.set_progress(p)

    def _on_export_finished(self, code: int, status, out_path: str) -> None:
        self.transport.btn_export.set_progress(0.0)
        ok = (code == 0 and status == QProcess.ExitStatus.NormalExit)
        if ok:
            self._flash_status("Export OK", EXPORT_STATUS_MS)
            logging.getLogger("export").info("export complete: %s", out_path)
        else:
            # Diagnostics came in on the merged stdout channel, collected by
            # _on_ffmpeg_progress — reading stderr here would always be empty.
            detail = "\n".join(self._ffmpeg_tail).strip() or "(no ffmpeg output)"
            self._flash_status("Export failed", EXPORT_STATUS_MS)
            logging.getLogger("export").error(
                "export failed (code=%s):\n%s", code, detail
            )
        self._ffmpeg_proc = None

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self._settings, self)
        if dlg.exec():
            self._apply_hotkeys()

    def _open_file(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Open video or image", self._settings.video_open_dir,
            open_filter(),
        )
        if not paths:
            return
        self._settings.video_open_dir = str(Path(paths[0]).parent)
        self._settings.save()
        # Routed through the drop handler so an .m3u picked here is expanded
        # rather than added to the playlist as a literal entry.
        if not self._handle_dropped_paths(paths):
            self._flash_status("Nothing playable selected", EXPORT_STATUS_MS)

    def _add_to_playlist(self, paths: list[str]) -> None:
        added_any = False
        for p in paths:
            if p not in self._playlist:
                self._playlist.append(p)
                self.playlist_panel.add_file(p)
                added_any = True
        if added_any:
            self._update_playlist_visibility()

    def _make_float_toggle(self, text: str, tip: str, slot) -> QPushButton:
        btn = QPushButton(text, self)
        btn.setObjectName("floatToggle")
        btn.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.NoDropShadowWindowHint
        )
        btn.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        btn.setFixedSize(44, 18)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setToolTip(tip)
        btn.clicked.connect(slot)
        return btn

    def _update_playlist_visibility(self) -> None:
        has_files = len(self._playlist) >= 2
        self.btn_playlist_toggle.setVisible(has_files)
        if not has_files:
            self.playlist_panel.hide()
        self._position_floating_toggles()
        self._refresh_canvas_geometry()

    def _position_floating_toggles(self) -> None:
        if not self.isVisible():
            return
        # Anchor at the upper widget's top-left in global screen coords.
        origin = self.upper.mapToGlobal(self.upper.rect().topLeft())
        gap = 4
        margin = 6
        self.btn_tool_toggle.move(origin.x() + margin, origin.y() + margin)
        self.btn_playlist_toggle.move(
            origin.x() + margin + self.btn_tool_toggle.width() + gap,
            origin.y() + margin,
        )
        if not self.btn_tool_toggle.isVisible():
            self.btn_tool_toggle.show()
        if (
            len(self._playlist) >= 2
            and not self.btn_playlist_toggle.isVisible()
        ):
            self.btn_playlist_toggle.show()
        self.btn_tool_toggle.raise_()
        self.btn_playlist_toggle.raise_()

    def _toggle_tool_panel(self) -> None:
        visible = not self.tool_panel.isVisible()
        self.tool_panel.setVisible(visible)
        if not visible:
            self.tool_panel.hide_popups()
        self.btn_tool_toggle.setText("▲" if visible else "▼")
        self.btn_tool_toggle.setToolTip(
            "Collapse annotations" if visible else "Expand annotations"
        )
        self._position_floating_toggles()
        self._refresh_canvas_geometry()

    def _toggle_playlist_panel(self) -> None:
        if len(self._playlist) < 2:
            return
        visible = not self.playlist_panel.isVisible()
        self.playlist_panel.setVisible(visible)
        self.btn_playlist_toggle.setText("▲" if visible else "▼")
        self.btn_playlist_toggle.setToolTip(
            "Collapse playlist" if visible else "Expand playlist"
        )
        self._position_floating_toggles()
        self._refresh_canvas_geometry()

    def _refresh_canvas_geometry(self) -> None:
        """Re-position the AnnotationCanvas after a layout change so it stays
        flush over the video frame and doesn't drift onto the side panels —
        which silently absorbed mouse clicks meant for the playlist."""
        if self.pages.currentWidget() is self.stage:
            # Defer to after the layout pass so video_frame.width()/height()
            # reflect the new column widths.
            QTimer.singleShot(0, self.canvas.follow_target)

    # ── Playlist navigation ──────────────────────────────────────────────

    def _delete_playlist_item(self) -> None:
        """Backspace removes an entry. Prefers the row the user highlighted,
        falling back to the one playing — the list seldom holds focus, since
        transport widgets are NoFocus so hotkeys reach MainWindow."""
        if not self._playlist:
            return
        row = self.playlist_panel.selected_row()
        if row < 0:
            row = self._playlist_idx
        if not 0 <= row < len(self._playlist):
            return
        name = Path(self._playlist[row]).name
        self._remove_playlist_index(row)
        # Keep a row selected where the removed one was, so repeated presses
        # keep clearing entries and it is visible which is next in line.
        # Without this, removing the playing entry leaves nothing selected
        # and nothing playing, and Backspace goes dead with items still left.
        remaining = len(self._playlist)
        if remaining:
            self.playlist_panel.select_row(min(row, remaining - 1))
        self._flash_status(f"Removed {name}", EXPORT_STATUS_MS)
        logging.getLogger("playlist").info("removed row %d (%s)", row, name)

    def _playlist_step(self, delta: int) -> None:
        """Step to the previous/next entry. A window-level shortcut swallows
        the key before the list widget sees it, so when the list has focus the
        move is forwarded there instead and arrow navigation still works."""
        if self.playlist_panel.isVisible() and self.playlist_panel.list_has_focus():
            self.playlist_panel.move_selection(delta)
            return
        if not self._playlist:
            return
        idx = self._playlist_idx
        if idx < 0:
            self._load_playlist_index(0 if delta > 0 else len(self._playlist) - 1)
            return
        new_idx = idx + delta
        if not 0 <= new_idx < len(self._playlist):
            self._flash_status(
                "Start of playlist" if new_idx < 0 else "End of playlist",
                EXPORT_STATUS_MS,
            )
            return
        self._load_playlist_index(new_idx)

    def _hold_final_frame(self) -> None:
        """Armed by _tick when autoplay is off: pause on the closing frame
        instead of letting playback end and blank the surface."""
        if self._auto_advance or self._loop or not self._media_loaded:
            return
        if not self.player.is_playing():
            return
        self.player.pause()
        self.transport.set_play_label(False)
        if self._playlist_idx >= 0:
            self.playlist_panel.mark_completed(self._playlist_idx)
        logging.getLogger("playlist").info(
            "held final frame at %d/%d ms (autoplay off)",
            self.player.get_time(), self._last_known_length,
        )

    def _toggle_autoplay(self) -> None:
        # Drive the button so its checked state and the flag never diverge;
        # toggled fires synchronously into _set_auto_advance.
        self.playlist_panel.btn_auto.toggle()
        self._flash_status(
            "Autoplay on" if self._auto_advance else "Autoplay off",
            EXPORT_STATUS_MS,
        )

    def _save_current_annotations(self) -> None:
        if self._current_path is not None:
            self._per_file_annotations[self._current_path] = self.canvas.get_strokes()

    def _restore_annotations_for(self, path: str) -> None:
        strokes = self._per_file_annotations.get(path, [])
        self.canvas.set_strokes(strokes)

    def _load_playlist_index(self, idx: int) -> None:
        if not 0 <= idx < len(self._playlist):
            return
        self._save_current_annotations()
        path = self._playlist[idx]
        self._playlist_idx = idx
        self.playlist_panel.set_current(idx)
        self._load_file(path)
        self._restore_annotations_for(path)

    def _remove_playlist_index(self, row: int) -> None:
        if not 0 <= row < len(self._playlist):
            return
        path = self._playlist[row]
        was_current = (row == self._playlist_idx)
        self._playlist.pop(row)
        self.playlist_panel.remove_row(row)
        self._per_file_annotations.pop(path, None)
        if was_current:
            self._playlist_idx = -1
            self._stop_media_keep_playlist()
        elif row < self._playlist_idx:
            self._playlist_idx -= 1
        self._update_playlist_visibility()

    def _on_playlist_order_changed(self, new_paths: list) -> None:
        self._playlist = list(new_paths)
        if self._current_path in self._playlist:
            self._playlist_idx = self._playlist.index(self._current_path)
            self.playlist_panel.set_current(self._playlist_idx)
        else:
            self._playlist_idx = -1

    def _set_auto_advance(self, enabled: bool) -> None:
        self._auto_advance = bool(enabled)

    def _set_loop(self, enabled: bool) -> None:
        self._loop = bool(enabled)

    def _handle_playback_ended(self) -> None:
        idx = self._playlist_idx
        if idx >= 0:
            self.playlist_panel.mark_completed(idx)
        # Loop has priority: re-play current file from start
        if self._loop and self._current_path is not None:
            self._load_file(self._current_path)
            return
        # Auto-advance to next playlist entry, if any
        if self._auto_advance and idx >= 0 and idx + 1 < len(self._playlist):
            self._load_playlist_index(idx + 1)

    def _clear_playlist(self) -> None:
        self._save_current_annotations()
        self._playlist.clear()
        self._per_file_annotations.clear()
        self._playlist_idx = -1
        self.playlist_panel.set_files([], current_idx=-1)
        self._update_playlist_visibility()
        self._stop_media_keep_playlist()

    def _save_m3u(self) -> None:
        if not self._playlist:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save playlist", str(Path(self._settings.video_open_dir) / "playlist.m3u"),
            "M3U playlist (*.m3u)"
        )
        if not path:
            return
        if not path.lower().endswith(".m3u"):
            path += ".m3u"
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("#EXTM3U\n")
                for p in self._playlist:
                    f.write(p + "\n")
        except OSError:
            pass

    def _load_file(self, path: str) -> None:
        if is_image(path):
            self._load_image(path)
            return
        self._unload_image()
        self._stop_reverse()
        media = self.vlc_instance.media_new(path)
        self.player.set_media(media)
        self.player.play()
        self._media_loaded = True
        self._end_hold_armed = False
        self._current_path = path
        # Trim points are clip-scoped — wipe on file switch.
        self._clear_trim()
        self.transport.set_loaded(True)
        self.pages.setCurrentWidget(self.stage)
        self.setWindowTitle(f"TEIPlayer — {Path(path).name}")

    # ── Still images ─────────────────────────────────────────────────────

    def _load_image(self, path: str) -> None:
        """Display a still. Playback is torn down first so libVLC isn't
        drawing into the frame the ImageView is about to paint over."""
        reader = QImageReader(path)
        reader.setAutoTransform(True)   # honour EXIF orientation on JPEGs
        img = reader.read()
        if img.isNull():
            self._flash_status("Can't read image", EXPORT_STATUS_MS)
            logging.getLogger("image").error(
                "failed to read %s: %s", path, reader.errorString()
            )
            return

        self._stop_reverse()
        self._held_direction = 0
        self._pending_seek_ms = None
        self.player.stop()
        self._media_loaded = False
        self._last_known_length = 0

        self._image_loaded = True
        self._current_image = img
        self._current_path = path
        self.stage.image_view.set_image(QPixmap.fromImage(img))
        self.stage.show_image(True)

        self._clear_trim()
        self.transport.set_loaded(False)
        self.transport.set_play_label(False)
        self.transport.set_position(0.0)
        self.pages.setCurrentWidget(self.stage)
        self.setWindowTitle(f"TEIPlayer — {Path(path).name}")

        self._image_info = (
            f"{Path(path).suffix.lstrip('.').upper()} · "
            f"{img.width()}×{img.height()}"
        )
        self._flash_status(self._image_info, IMAGE_INFO_MS)
        logging.getLogger("image").info(
            "shown %s (%dx%d)", Path(path).name, img.width(), img.height()
        )

    def _unload_image(self) -> None:
        if not self._image_loaded and not self.stage.image_view.has_image():
            return
        self._image_loaded = False
        self._current_image = None
        self._image_info = ""
        self.stage.show_image(False)
        self.stage.image_view.clear()

    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasUrls():
            for url in e.mimeData().urls():
                if not url.isLocalFile():
                    continue
                p = url.toLocalFile()
                if is_supported(p) or is_m3u(p):
                    e.acceptProposedAction()
                    return
        e.ignore()

    def dropEvent(self, e) -> None:
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if self._handle_dropped_paths(paths):
            e.acceptProposedAction()
        else:
            e.ignore()

    def _handle_dropped_paths(self, paths: list[str]) -> bool:
        videos: list[str] = []
        m3us: list[str] = []
        for p in paths:
            if is_supported(p):
                videos.append(p)
            elif is_m3u(p):
                m3us.append(p)
        had_m3u = bool(m3us)
        for m in m3us:
            videos.extend(self._read_m3u(m))
        if not videos:
            return False
        first_new = videos[0]
        already_present = first_new in self._playlist
        self._add_to_playlist(videos)
        if not already_present or not self._media_loaded:
            self._load_playlist_index(self._playlist.index(first_new))
        # Dropping an m3u implies the user wants to see the resulting playlist.
        if had_m3u and len(self._playlist) >= 2:
            self._force_expand_playlist()
        return True

    def open_from_cli(self, paths: list[str]) -> None:
        """Load files named on the command line — file association, Explorer's
        "Open with", or dropping onto the .exe. Routed through the same handler
        as an in-window drop so playlist/m3u behaviour is identical.

        Deferred to the first event-loop pass: attach_player() has bound the
        HWND by now, but the window is not mapped until the loop runs and
        libvlc wants a realised surface before play()."""
        resolved = [str(Path(p)) for p in paths]
        QTimer.singleShot(0, lambda: self._handle_dropped_paths(resolved))

    def _force_expand_playlist(self) -> None:
        if self.playlist_panel.isVisible():
            return
        self.playlist_panel.show()
        self.btn_playlist_toggle.setText("▲")
        self.btn_playlist_toggle.setToolTip("Collapse playlist")
        self._position_floating_toggles()
        self._refresh_canvas_geometry()

    @staticmethod
    def _read_m3u(path: str) -> list[str]:
        # Try utf-8-sig (handles BOM); fall back to cp1252 for legacy editors.
        text: str | None = None
        for enc in ("utf-8-sig", "cp1252"):
            try:
                with open(path, "r", encoding=enc) as f:
                    text = f.read()
                break
            except (OSError, UnicodeDecodeError):
                continue
        if text is None:
            return []
        base = Path(path).resolve().parent
        out: list[str] = []
        for raw in text.splitlines():
            ln = raw.strip()
            if not ln or ln.startswith("#"):
                continue
            entry = Path(ln)
            if not entry.is_absolute():
                entry = (base / entry).resolve()
            sp = str(entry)
            if entry.exists() and is_supported(sp):
                out.append(sp)
        return out

    def _is_active(self) -> bool:
        return (
            bool(self.player.is_playing())
            or self._reverse_timer.isActive()
            or self._forward_timer.isActive()
        )

    def _toggle_play(self) -> None:
        if not self._media_loaded:
            return
        if self._is_active():
            self._stop_reverse()
            if self.player.is_playing():
                self.player.pause()
            return
        rate = self.transport.speed_slider.value() / 100.0
        if abs(rate) < SPEED_DEAD_ZONE:
            # Slider in dead zone — snap to 1x; setValue triggers _set_speed via signal.
            self.transport.speed_slider.setValue(int(SPEED_DEFAULT * 100))
        elif rate > 0:
            self.player.set_rate(rate)
            self.player.play()
        else:
            self._start_reverse(rate)

    def _skip(self, ms: int) -> None:
        if not self._media_loaded:
            return
        if self.player.get_state() == vlc.State.Stopped:
            # After end-of-video auto-stop, resume and seek to the requested offset.
            total = self._last_known_length
            target = max(0, total + ms) if ms < 0 else max(0, ms)
            self.player.play()
            self._pending_seek_ms = target
            return
        cur = self.player.get_time()
        if cur < 0:
            return
        new = max(0, cur + ms)
        total = self.player.get_length()
        if total > 0:
            new = min(new, total - 50)
        self.player.set_time(new)

    def _begin_seek(self) -> None:
        self._user_seeking = True

    def _end_seek(self) -> None:
        self._user_seeking = False
        pos = self.transport.timeline.value() / SLIDER_RES
        self.player.set_position(max(0.0, min(0.999, pos)))

    def _on_seek_drag(self, pos: float) -> None:
        self.player.set_position(max(0.0, min(0.999, pos)))

    def _set_speed(self, rate: float) -> None:
        if not self._media_loaded:
            return
        if rate == 0:
            self._stop_reverse()
            if self.player.is_playing():
                self.player.pause()
            return
        if rate > 0:
            self._stop_reverse()
            self.player.set_rate(rate)
            if not self.player.is_playing():
                self.player.play()
            return
        self._start_reverse(rate)

    def _start_reverse(self, rate: float) -> None:
        self._reverse_rate = rate
        self._reverse_accum_ms = 0.0
        self._reverse_last_target = None
        if self.player.is_playing():
            self.player.pause()
        # Step immediately so the first reverse frame appears without waiting
        # for the timer's first tick.
        self._reverse_step()
        if not self._reverse_timer.isActive():
            self._reverse_timer.start()

    def _stop_reverse(self) -> None:
        if self._reverse_timer.isActive():
            self._reverse_timer.stop()
        self._reverse_rate = 0.0
        self._reverse_accum_ms = 0.0
        self._reverse_last_target = None

    def _start_forward(self, rate: float) -> None:
        self._forward_rate = rate
        self._forward_accum_ms = 0.0
        self._forward_last_target = None
        self._stop_reverse()
        if self.player.is_playing():
            self.player.pause()
        self._forward_step()
        if not self._forward_timer.isActive():
            self._forward_timer.start()

    def _stop_forward(self) -> None:
        if self._forward_timer.isActive():
            self._forward_timer.stop()
        self._forward_rate = 0.0
        self._forward_accum_ms = 0.0
        self._forward_last_target = None

    def _forward_step(self) -> None:
        if not self._media_loaded:
            return
        cur = self.player.get_time()
        if cur < 0:
            return
        total = self.player.get_length()
        frame_ms = max(1, int(self._settings.frame_ms))
        if self._forward_last_target is not None and abs(
            cur - self._forward_last_target
        ) > frame_ms * 2:
            return
        self._forward_accum_ms += abs(self._forward_rate) * REVERSE_TICK_MS
        if self._forward_accum_ms < frame_ms:
            return
        frames = int(self._forward_accum_ms // frame_ms)
        self._forward_accum_ms -= frames * frame_ms
        target = cur + frames * frame_ms
        target = (target // frame_ms) * frame_ms
        if total > 0:
            target = min(target, total - 50)
        self._forward_last_target = target
        self.player.set_time(target)

    def _reverse_step(self) -> None:
        if not self._media_loaded:
            return
        cur = self.player.get_time()
        if cur <= 0:
            self._stop_reverse()
            self.transport.speed_slider.blockSignals(True)
            self.transport.speed_slider.setValue(0)
            self.transport.speed_slider.blockSignals(False)
            self.transport.speed_label.setText("0.00x")
            return
        frame_ms = max(1, int(self._settings.frame_ms))
        # If the previous seek hasn't been displayed yet (decoder is behind),
        # skip this tick — keeps us from queuing seeks faster than the
        # decoder can apply them, which is what causes the post-release jump.
        if self._reverse_last_target is not None and abs(
            cur - self._reverse_last_target
        ) > frame_ms * 2:
            return
        # Accumulate fractional video time and only seek when we have at
        # least one whole frame to step. Gives true rate × playback instead of
        # snapping every tick to a frame boundary (which inflated 0.25× to
        # ~0.4× under the previous logic).
        self._reverse_accum_ms += abs(self._reverse_rate) * REVERSE_TICK_MS
        if self._reverse_accum_ms < frame_ms:
            return
        frames = int(self._reverse_accum_ms // frame_ms)
        self._reverse_accum_ms -= frames * frame_ms
        target = max(0, cur - frames * frame_ms)
        target = (target // frame_ms) * frame_ms
        self._reverse_last_target = target
        self.player.set_time(target)

    def _step_speed(self, delta: float) -> None:
        current = self.transport.speed_slider.value() / 100.0
        new_rate = max(-SPEED_MAX, min(SPEED_MAX, current + delta))
        self.transport.speed_slider.setValue(int(new_rate * 100))

    def _toggle_mute(self) -> None:
        muted = self.player.audio_get_mute()
        self.player.audio_set_mute(not muted)
        if not muted:
            self._flash_status("Muted")
        else:
            self._flash_status(f"Vol {self.player.audio_get_volume()}%")

    def _frame_step(self, direction: int) -> None:
        if not self._media_loaded:
            return
        cur = self.player.get_time()
        if cur < 0:
            return
        self.player.set_time(max(0, cur + direction * self._settings.frame_ms))

    @staticmethod
    def _resolve_hotkey_qt_key(seq_str: str, fallback) -> object:
        ks = QKeySequence(seq_str)
        return ks[0].key() if not ks.isEmpty() else fallback

    # Arrow key handling is routed through the app-level _ArrowEventFilter
    # below so it doesn't depend on which child widget happens to hold focus.

    def _enter_slow_mo(self) -> None:
        direction = self._pending_hold_direction
        if direction == 0 or self._held_direction == direction:
            return
        self._held_direction = direction
        if direction == -1:
            self._start_reverse(-0.25)
        else:
            self._start_forward(0.25)

    def _arrow_keys(self) -> tuple[object, object]:
        hk = self._settings.hotkeys
        prev_key = self._resolve_hotkey_qt_key(hk.get("prev_frame", "Left"), Qt.Key.Key_Left)
        next_key = self._resolve_hotkey_qt_key(hk.get("next_frame", "Right"), Qt.Key.Key_Right)
        return prev_key, next_key

    def _on_arrow_press(self, event) -> bool:
        if not self._media_loaded:
            return False
        prev_key, next_key = self._arrow_keys()
        k = event.key()
        if k not in (prev_key, next_key):
            return False
        if not event.isAutoRepeat():
            direction = -1 if k == prev_key else 1
            self._frame_step(direction)
            self._pending_hold_direction = direction
            self._hold_timer.start(HOLD_THRESHOLD_MS)
            logging.getLogger("arrow").info("press dir=%d", direction)
        return True

    def _on_arrow_release(self, event) -> bool:
        if event.isAutoRepeat():
            return False
        prev_key, next_key = self._arrow_keys()
        k = event.key()
        if k not in (prev_key, next_key):
            return False
        self._hold_timer.stop()
        self._pending_hold_direction = 0
        if self._held_direction == -1:
            self._stop_reverse()
        elif self._held_direction == 1:
            self._stop_forward()
        self._held_direction = 0
        logging.getLogger("arrow").info("release")
        return True

    def _toggle_frame(self) -> None:
        frameless = bool(self.windowFlags() & Qt.WindowType.FramelessWindowHint)
        if not frameless:
            # Enter borderless-windowed fullscreen: save current geometry, then
            # expand to fill the screen the window is currently on.
            self._pre_fs_geometry = self.normalGeometry()
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
            self.show()
            screen = self.screen()
            fs_geo = screen.geometry() if screen else self.geometry()
            QTimer.singleShot(0, lambda: (
                self.setGeometry(fs_geo), self.canvas.follow_target()
            ))
        else:
            # Exit to windowed mode: restore saved geometry.
            geo = getattr(self, "_pre_fs_geometry", None) or self.geometry()
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint, False)
            self.show()
            QTimer.singleShot(0, lambda: (
                self.setGeometry(geo), self.canvas.follow_target()
            ))

    def _on_page_changed(self, idx: int) -> None:
        if self.pages.widget(idx) is self.stage:
            self.canvas.follow_target()
        else:
            self.canvas.hide()
        self._position_floating_toggles()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if self.pages.currentWidget() is self.stage:
            self.canvas.follow_target()
        self._position_floating_toggles()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if self.pages.currentWidget() is self.stage:
            self.canvas.follow_target()
        self._position_floating_toggles()

    def moveEvent(self, e) -> None:
        super().moveEvent(e)
        if self.pages.currentWidget() is self.stage:
            self.canvas.follow_target()
        self._position_floating_toggles()

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == QEvent.Type.WindowStateChange:
            if self.isMinimized():
                self.canvas.hide()
                self.btn_tool_toggle.hide()
                self.btn_playlist_toggle.hide()
            elif self.pages.currentWidget() is self.stage:
                self.canvas.follow_target()
                self._position_floating_toggles()

    def closeEvent(self, e) -> None:
        self.canvas.shutdown_tracker()
        self.canvas.close()
        self.btn_tool_toggle.close()
        self.btn_playlist_toggle.close()
        super().closeEvent(e)

    def _tick(self) -> None:
        if self._image_loaded:
            # A still has no playback clock. Keep the readout on the image
            # info once any transient status (volume, mute) has expired —
            # without this the label would be left showing "Vol 60%" forever,
            # since the normal set_times() path below never runs.
            from PyQt6.QtCore import QDateTime
            if QDateTime.currentMSecsSinceEpoch() >= self._status_hold_until:
                self.transport.time_label.setText(self._image_info)
            return
        if not self._media_loaded:
            return

        # Cache length while the player knows it (lost after stop()).
        cur_len = self.player.get_length()
        if cur_len > 0:
            self._last_known_length = cur_len

        # Deferred seek: wait for player to enter Playing state before seeking,
        # because play() is asynchronous in libVLC.
        if self._pending_seek_ms is not None and self.player.is_playing():
            self.player.set_time(self._pending_seek_ms)
            self.player.pause()
            self._pending_seek_ms = None

        # With autoplay off, pause just before the end so the closing frame
        # stays on screen — letting libVLC reach Ended tears the output surface
        # down to black, which is no use in an OBS scene. _tick only runs every
        # POLL_MS (200ms), far too coarse to land on the final frame, so once
        # we are within range arm a one-shot timer for the exact moment.
        if cur_len > 0:
            t_now = self.player.get_time()
            if t_now >= 0 and cur_len - t_now > END_HOLD_ARM_MS:
                # Re-arms if the user seeks back out of range.
                self._end_hold_armed = False
            elif (t_now >= 0 and not self._end_hold_armed
                    and not self._auto_advance and not self._loop
                    and self.player.is_playing()):
                self._end_hold_armed = True
                QTimer.singleShot(
                    max(0, cur_len - t_now - END_HOLD_MARGIN_MS),
                    self._hold_final_frame,
                )

        # Detect end of playback — State.Ended is terminal; stop() resets to
        # Stopped so that play() / controls work again on the next interaction.
        if self.player.get_state() == vlc.State.Ended:
            self._stop_reverse()
            self.player.stop()
            self.transport.set_play_label(False)
            self.transport.set_position(1.0)
            self.transport.set_times(self._last_known_length, self._last_known_length)
            self._handle_playback_ended()
            return

        self.transport.set_play_label(self._is_active())
        if not self._user_seeking:
            pos = self.player.get_position()
            if pos >= 0:
                self.transport.set_position(pos)
        # A transient status message owns the time label until its hold expires.
        from PyQt6.QtCore import QDateTime
        if QDateTime.currentMSecsSinceEpoch() >= self._status_hold_until:
            self.transport.set_times(
                max(0, self.player.get_time()), max(0, self.player.get_length())
            )


QSS = f"""
QMainWindow, QWidget {{ background-color: {BLUE}; color: {WHITE}; }}
QLabel {{ color: {WHITE}; font-size: 12px; }}
QPushButton {{
    background-color: #1a2c66;
    color: {WHITE};
    border: 1px solid #2a3d80;
    border-radius: 4px;
    padding: 6px 10px;
    font-size: 12px;
    min-width: 36px;
}}
QPushButton:hover {{ background-color: #25387a; }}
QPushButton:pressed {{ background-color: {SPURPLE}; }}
QPushButton:disabled {{ color: #6678a8; background-color: #142053; }}
QPushButton#skipBtn {{
    padding: 4px 6px;
    min-width: 30px;
    font-size: 11px;
}}
QPushButton#frameBtn {{
    padding: 4px 10px;
    min-width: 50px;
    font-size: 11px;
}}
QSlider::groove:horizontal {{
    background: #1a2c66;
    height: 4px;
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {SPURPLE};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: {WHITE};
    width: 12px;
    height: 12px;
    margin: -5px 0;
    border-radius: 6px;
}}
QSlider::handle:horizontal:hover {{ background: {SPURPLE}; }}
QPushButton#floatToggle {{
    background: rgba(160, 114, 203, 180);
    color: {WHITE};
    border: none;
    border-radius: 5px;
    padding: 0;
    font-size: 11px;
    min-width: 0;
}}
QPushButton#floatToggle:hover {{ background: {SPURPLE}; }}
"""


class _ArrowEventFilter(QObject):
    """App-level arrow key router. The previous keyPressEvent override on
    MainWindow only fired when MainWindow had keyboard focus — and since
    QSliders/QPushButtons can briefly steal focus on click, that left arrow
    keys silently dead in some sessions. An app-level filter sees the events
    no matter which child widget is currently focused.
    """

    def __init__(self, mainwin) -> None:
        super().__init__(mainwin)
        self._win = mainwin

    def eventFilter(self, obj, event) -> bool:
        et = event.type()
        if et != QEvent.Type.KeyPress and et != QEvent.Type.KeyRelease:
            return False
        # Skip only when a modal dialog (Settings, file picker) is active, so
        # those still receive arrow keys for navigation/text editing.
        # activeWindow() was previously used here but returns None on cold
        # startup until the user interacts with the window — leading to
        # arrow keys being silently dropped until something else (e.g. F11)
        # forced the window active.
        if QApplication.activeModalWidget() is not None:
            return False
        if et == QEvent.Type.KeyPress:
            return self._win._on_arrow_press(event)
        return self._win._on_arrow_release(event)


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("TEIPlayer")
    app.setStyleSheet(QSS)
    icon_path = ASSET_DIR / "TEIPlayer.ico"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    win = MainWindow()
    win.show()
    win.attach_player()
    # Install AFTER show() so MainWindow is the active window when first
    # arrow key arrives.
    win._arrow_filter = _ArrowEventFilter(win)
    app.installEventFilter(win._arrow_filter)

    # Anything passed on the command line. Qt's own switches start with "-";
    # everything else is only accepted if it actually exists on disk, so a
    # stale association or typo cannot inject a phantom playlist entry.
    cli_paths = [
        a for a in sys.argv[1:]
        if not a.startswith("-") and Path(a).is_file()
    ]
    if cli_paths:
        win.open_from_cli(cli_paths)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
