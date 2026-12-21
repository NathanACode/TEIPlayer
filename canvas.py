"""Annotation canvas, stroke model, and player-tracking worker for TEIPlayer."""
from __future__ import annotations

import collections
import ctypes
import logging
import math
import sys
import threading
import time
from pathlib import Path

from PyQt6.QtCore import (
    QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush, QColor, QCursor, QImage, QPainter, QPainterPath, QPen, QPolygon,
)
from PyQt6.QtWidgets import QWidget


from paths import asset_dir

ASSET_DIR = asset_dir()
ONNX_MODEL_PATH = ASSET_DIR / "football-player-detection.onnx"

# Windows API — VK_SHIFT (0x10) polled for select-mode cursor feedback.
VK_SHIFT = 0x10


_APPEARANCE_PATCHES = ("chest", "shorts")


def _appearance_median(history) -> dict:
    """Per-patch, per-channel median across an iterable of appearance dicts.
    Hue is treated linearly — fine for jerseys that don't span the 0/180 wrap
    (i.e. anything but pure red); good enough for v1."""
    out: dict = {}
    for patch in _APPEARANCE_PATCHES:
        h_vals: list[float] = []
        s_vals: list[float] = []
        v_vals: list[float] = []
        for app in history:
            if app is None:
                continue
            p = app.get(patch)
            if p is None:
                continue
            h_vals.append(p[0])
            s_vals.append(p[1])
            v_vals.append(p[2])
        if not h_vals:
            out[patch] = None
            continue
        h_vals.sort(); s_vals.sort(); v_vals.sort()
        n = len(h_vals)
        mid = n // 2
        if n % 2:
            out[patch] = (h_vals[mid], s_vals[mid], v_vals[mid])
        else:
            out[patch] = (
                (h_vals[mid - 1] + h_vals[mid]) / 2,
                (s_vals[mid - 1] + s_vals[mid]) / 2,
                (v_vals[mid - 1] + v_vals[mid]) / 2,
            )
    return out


# ── Geometry helpers ─────────────────────────────────────────────────────────
def pt_dist(a: QPoint, b: QPoint) -> float:
    return math.hypot(a.x() - b.x(), a.y() - b.y())


def path_len(pts: list[QPoint]) -> float:
    return sum(pt_dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))


def pt_to_seg_dist(pt: QPoint, a: QPoint, b: QPoint) -> float:
    dx, dy = b.x() - a.x(), b.y() - a.y()
    if dx == 0 and dy == 0:
        return pt_dist(pt, a)
    t = max(0.0, min(1.0,
        ((pt.x() - a.x()) * dx + (pt.y() - a.y()) * dy) / (dx * dx + dy * dy)))
    return math.hypot(pt.x() - (a.x() + t * dx), pt.y() - (a.y() + t * dy))


def rdp(points: list[QPoint], epsilon: float) -> list[QPoint]:
    if len(points) <= 2:
        return list(points)
    max_dist, max_idx = 0.0, 0
    for i in range(1, len(points) - 1):
        d = pt_to_seg_dist(points[i], points[0], points[-1])
        if d > max_dist:
            max_dist, max_idx = d, i
    if max_dist > epsilon:
        left = rdp(points[: max_idx + 1], epsilon)
        right = rdp(points[max_idx:], epsilon)
        return left[:-1] + right
    return [points[0], points[-1]]


# ── Stroke model ─────────────────────────────────────────────────────────────
class Stroke:
    def __init__(self, tool: str, color: QColor, width: int) -> None:
        self.tool = tool
        self.color = color
        self.width = width
        self.points: list[QPoint] = []
        self.fill_mode = "none"
        self.fill_color = QColor(255, 200, 0, 160)
        self.selected = False

    def is_closed(self) -> bool:
        return self.tool in ("polygon", "circle")

    def _make_path(self) -> QPainterPath:
        path = QPainterPath()
        if self.tool == "polygon" and self.points:
            path.moveTo(QPointF(self.points[0]))
            for p in self.points[1:]:
                path.lineTo(QPointF(p))
            path.closeSubpath()
        elif self.tool == "circle" and len(self.points) >= 2:
            path.addEllipse(QRectF(QRect(self.points[0], self.points[1]).normalized()))
        return path

    def _draw_fill(self, painter: QPainter) -> None:
        if self.fill_mode == "none" or not self.is_closed():
            return
        path = self._make_path()
        if self.fill_mode == "solid":
            painter.save()
            painter.fillPath(path, QBrush(self.fill_color))
            painter.restore()
        elif self.fill_mode == "hatch":
            self._draw_hatch(painter, path)

    def _draw_hatch(self, painter: QPainter, path: QPainterPath) -> None:
        rect = path.boundingRect()
        area = rect.width() * rect.height()
        spacing = max(20.0, min(60.0, math.sqrt(area) / 7.0))
        painter.save()
        painter.setClipPath(path)
        painter.setPen(QPen(self.fill_color, 5.0))
        b_min = rect.top() - rect.right()
        b_max = rect.bottom() - rect.left()
        b = b_min
        while b <= b_max:
            painter.drawLine(
                QPointF(rect.left(), rect.left() + b),
                QPointF(rect.right(), rect.right() + b),
            )
            b += spacing
        painter.restore()

    def draw(self, painter: QPainter, show_selection: bool = True) -> None:
        if not self.points:
            return
        self._draw_fill(painter)
        if self.selected and show_selection:
            glow = QPen(QColor(160, 114, 203, 180), self.width + 5,
                       Qt.PenStyle.SolidLine,
                       Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(glow)
            self._draw_shape(painter)
        if self.tool == "shapes":
            pen = QPen(self.color, self.width, Qt.PenStyle.DashLine,
                       Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            pen.setDashPattern([4, 3])
        else:
            pen = QPen(self.color, self.width, Qt.PenStyle.SolidLine,
                       Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(pen)
        self._draw_shape(painter)

    def _draw_shape(self, painter: QPainter) -> None:
        if len(self.points) < 2:
            return
        start, end = self.points[0], self.points[-1]
        if self.tool in ("pen", "shapes"):
            path = QPainterPath()
            path.moveTo(QPointF(self.points[0]))
            for p in self.points[1:]:
                path.lineTo(QPointF(p))
            painter.drawPath(path)
        elif self.tool == "line":
            painter.drawLine(start, end)
        elif self.tool == "arrow":
            self._draw_smooth_arrow(painter)
        elif self.tool == "circle":
            painter.drawEllipse(QRect(start, end).normalized())
        elif self.tool == "polygon":
            painter.drawPath(self._make_path())

    def _draw_smooth_arrow(self, painter: QPainter) -> None:
        pts = self.points
        if len(pts) < 2:
            return
        ref = max(0, len(pts) - max(4, len(pts) // 3))
        dx = pts[-1].x() - pts[ref].x()
        dy = pts[-1].y() - pts[ref].y()
        if abs(dx) < 0.5 and abs(dy) < 0.5:
            return
        angle = math.atan2(dy, dx)
        alen = max(18, self.width * 5)
        aangle = math.pi / 5
        end = pts[-1]
        shaft_end = QPointF(
            pts[-1].x() - (alen * 0.5) * math.cos(angle),
            pts[-1].y() - (alen * 0.5) * math.sin(angle),
        )
        path = QPainterPath()
        path.moveTo(QPointF(pts[0]))
        if len(pts) == 2:
            path.lineTo(shaft_end)
        else:
            for i in range(1, len(pts) - 1):
                mid = QPointF(
                    (pts[i].x() + pts[i + 1].x()) / 2,
                    (pts[i].y() + pts[i + 1].y()) / 2,
                )
                path.quadTo(QPointF(pts[i]), mid)
            path.lineTo(shaft_end)
        shaft_pen = QPen(self.color, self.width, Qt.PenStyle.SolidLine,
                         Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(shaft_pen)
        painter.drawPath(path)
        p1 = QPoint(int(end.x() - alen * math.cos(angle - aangle)),
                    int(end.y() - alen * math.sin(angle - aangle)))
        p2 = QPoint(int(end.x() - alen * math.cos(angle + aangle)),
                    int(end.y() - alen * math.sin(angle + aangle)))
        painter.setBrush(QBrush(self.color))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(QPolygon([end, p1, p2]))

    def hit_test(self, pt: QPoint) -> bool:
        if self.is_closed():
            return self._make_path().contains(QPointF(pt))
        threshold = self.width + 8
        for i in range(len(self.points) - 1):
            if pt_to_seg_dist(pt, self.points[i], self.points[i + 1]) < threshold:
                return True
        return False

    def center(self) -> QPoint:
        if not self.points:
            return QPoint(0, 0)
        xs = [p.x() for p in self.points]
        ys = [p.y() for p in self.points]
        return QPoint((min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2)


# ── Shape recognizer ─────────────────────────────────────────────────────────
class ShapeRecognizer:
    CLOSE_RATIO = 0.13
    STRAIGHT_RATIO = 0.85

    def recognize(self, points: list[QPoint], color: QColor, width: int) -> Stroke:
        if len(points) < 3:
            s = Stroke("line", color, width)
            s.points = list(points)
            return s
        plen = path_len(points)
        direct = pt_dist(points[0], points[-1])
        closed = direct < max(25, plen * self.CLOSE_RATIO)
        straightness = direct / plen if plen > 0 else 0
        if not closed:
            if straightness >= self.STRAIGHT_RATIO:
                s = Stroke("line", color, width)
                s.points = [points[0], points[-1]]
                return s
            s = Stroke("pen", color, width)
            s.points = list(points)
            return s
        coarse = rdp(points, epsilon=20)
        fine = rdp(points, epsilon=12)
        if len(coarse) <= 2:
            s = Stroke("line", color, width)
            s.points = [points[0], points[-1]]
            return s
        if len(coarse) <= 9:
            s = Stroke("polygon", color, width)
            s.points = fine if len(fine) <= 12 else coarse
            return s
        xs = [p.x() for p in points]
        ys = [p.y() for p in points]
        s = Stroke("circle", color, width)
        s.points = [QPoint(min(xs), min(ys)), QPoint(max(xs), max(ys))]
        return s


# ── Player-tracking worker (background thread) ───────────────────────────────
class TrackerWorker(QObject):
    """Runs YOLO detection on a screen-grabbed region at ~30Hz.

    region_provider: callable returning (left, top, width, height) — the screen
    rectangle to capture. Re-read every frame so the canvas can move/resize
    without restarting the worker.
    """
    detections_ready = pyqtSignal(list)
    error = pyqtSignal(str)
    TARGET_HZ = 30

    def __init__(self, region_provider) -> None:
        super().__init__()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._region_provider = region_provider

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def _loop(self) -> None:
        log = logging.getLogger("tracker.worker")
        log.info("worker starting; model=%s", ONNX_MODEL_PATH)
        try:
            log.info("import: mss")
            import mss
            log.info("import: cv2")
            import cv2
            log.info("import: numpy")
            import numpy as np
            log.info("import: onnxruntime")
            import onnxruntime as ort
            log.info("onnxruntime providers: %s", ort.get_available_providers())
            log.info("import: tracking.PlayerDetector")
            from tracking import PlayerDetector
            log.info("imports complete")
        except BaseException as e:
            # BaseException catches SystemExit too — tracking.py calls
            # sys.exit on missing deps, which would otherwise kill this thread
            # silently in a windowed bundle.
            self.error.emit(f"Tracking deps failed: {e!r}")
            log.exception("tracking deps load failed")
            return
        if not ONNX_MODEL_PATH.exists():
            self.error.emit(f"Model not found: {ONNX_MODEL_PATH}")
            log.error("model not found at %s", ONNX_MODEL_PATH)
            return
        try:
            detector = PlayerDetector(ONNX_MODEL_PATH)
            log.info("detector init OK; provider=%s", detector.provider_used)
        except Exception as e:
            self.error.emit(f"Failed to init detector: {e}")
            log.exception("detector init failed")
            return
        sct = mss.mss()
        target_interval = 1.0 / self.TARGET_HZ
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                l, t, w, h = self._region_provider()
                if w <= 0 or h <= 0:
                    time.sleep(0.05)
                    continue
                raw = np.asarray(sct.grab({"left": l, "top": t, "width": w, "height": h}))
                bgr = cv2.cvtColor(raw, cv2.COLOR_BGRA2BGR)
                dets, _ = detector.detect(bgr)
                self.detections_ready.emit(dets)
            except Exception as e:
                self.error.emit(f"Tracker loop: {e}")
                break
            elapsed = time.monotonic() - t0
            if elapsed < target_interval:
                time.sleep(target_interval - elapsed)


# ── Annotation canvas ────────────────────────────────────────────────────────
class AnnotationCanvas(QWidget):
    """Top-level frameless overlay above the libVLC video frame.

    Always paints a 1-alpha background so the layered window receives mouse
    events at every pixel — the OS click-through behaviour for fully
    transparent layered windows is otherwise unhelpful here.
    """

    selection_changed = pyqtSignal(object)
    sample_requested = pyqtSignal(QPoint)
    wheel_scrolled = pyqtSignal(int)   # delta in wheel notches (+up / -down)
    middle_clicked = pyqtSignal()      # middle mouse button press → mute toggle
    files_dropped = pyqtSignal(list)   # list[str] of local paths
    drag_entered = pyqtSignal(object)  # forwards QDragEnterEvent

    # Tracking constants (tuned in original)
    SMOOTHING_POS = 0.30
    SMOOTHING_SIZE = 0.02
    MATCH_MAX_DIST = 60.0
    VELOCITY_LERP = 0.30
    MISS_VELOCITY_DECAY = 0.5
    # Normalised cost weights — each term is scaled to roughly [0, 1] before
    # being multiplied. Stickiness is a penalty for jumping to a detection box
    # that's not the one we matched last frame, which kills most jersey-clash
    # swaps.
    POS_WEIGHT = 1.0
    COLOR_WEIGHT = 1.0
    STICKY_WEIGHT = 1.5

    def __init__(
        self,
        parent: QWidget | None = None,
        target_widget: QWidget | None = None,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.target = target_widget
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        # Never steal keyboard focus — arrow keys etc. must stay with MainWindow.
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # Accept file drops so the canvas (which sits on top of the video frame)
        # doesn't intercept and discard drag-drop intended for MainWindow.
        self.setAcceptDrops(True)

        # Drawing state
        self.strokes: list[Stroke] = []
        self.current_stroke: Stroke | None = None
        self.selected_stroke: Stroke | None = None
        # Unified creation history for undo: ("stroke"|"track"|"link", item)
        self._undo_stack: list[tuple[str, object]] = []
        self.tool = "cursor"
        self.color = QColor("#FFFF00")
        self.stroke_width = 15
        self.global_opacity = 0.85
        self._dragging_shape = False
        self._drag_start: QPoint | None = None
        self._recognizer = ShapeRecognizer()

        # Cursor highlight
        self.cursor_highlight = False
        self._cursor_pos: QPoint | None = None
        self._cursor_timer = QTimer(self)
        self._cursor_timer.setInterval(30)
        self._cursor_timer.timeout.connect(self._poll_cursor)

        # Shift key polling — drives cursor feedback in cursor tool
        self._shift_active = False
        self._shift_timer = QTimer(self)
        self._shift_timer.setInterval(30)
        self._shift_timer.timeout.connect(self._check_shift)
        self._shift_timer.start()

        # Player tracking
        self._tracker: TrackerWorker | None = None
        self._latest_detections: list = []
        self._tracked_players: list[dict] = []
        self._links: list[dict] = []
        self._link_pending: dict | None = None
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(16)
        self._tick_timer.timeout.connect(self._tick_render)

    # ── External geometry sync ────────────────────────────────────────────
    def follow_target(self) -> None:
        t = self.target
        if t is None or not t.isVisible():
            self.hide()
            return
        top_left = t.mapToGlobal(t.rect().topLeft())
        self.setGeometry(top_left.x(), top_left.y(), t.width(), t.height())
        if not self.isVisible():
            self.show()
            self.raise_()

    # ── Public API ────────────────────────────────────────────────────────
    def set_tool(self, tool: str) -> None:
        if self.tool == "link" and tool != "link":
            self._link_pending = None
        self.tool = tool
        cursors = {
            "cursor": Qt.CursorShape.ArrowCursor,
            "select": Qt.CursorShape.PointingHandCursor,
            "pen": Qt.CursorShape.CrossCursor,
            "arrow": Qt.CursorShape.CrossCursor,
            "shapes": Qt.CursorShape.CrossCursor,
            "sample": Qt.CursorShape.CrossCursor,
            "track": Qt.CursorShape.PointingHandCursor,
            "link": Qt.CursorShape.PointingHandCursor,
        }
        self.setCursor(cursors.get(tool, Qt.CursorShape.ArrowCursor))
        if tool != "select":
            self._deselect()
        self._refresh_tracking_state()
        self.update()

    def set_color(self, color: QColor) -> None:
        self.color = QColor(color)

    def set_width(self, width: int) -> None:
        self.stroke_width = int(width)

    def set_opacity(self, opacity: float) -> None:
        self.global_opacity = max(0.0, min(1.0, opacity))
        self.update()

    def set_cursor_highlight(self, enabled: bool) -> None:
        self.cursor_highlight = bool(enabled)
        if self.cursor_highlight:
            self._cursor_timer.start()
        else:
            self._cursor_timer.stop()
            self._cursor_pos = None
        self.update()

    def undo(self) -> None:
        if not self._undo_stack:
            return
        kind, item = self._undo_stack.pop()
        if kind == "stroke":
            if item in self.strokes:
                self.strokes.remove(item)
            if item is self.selected_stroke:
                self._deselect()
        elif kind == "track":
            if item in self._tracked_players:
                self._drop_tracked_player(item)
                self._refresh_tracking_state()
        elif kind == "link":
            if item in self._links:
                self._links.remove(item)
        self.update()

    def clear(self) -> None:
        self.strokes.clear()
        self._deselect()
        self._tracked_players = []
        self._links = []
        self._link_pending = None
        self._undo_stack = []
        self._refresh_tracking_state()
        self.update()

    def get_strokes(self) -> list[Stroke]:
        return list(self.strokes)

    def set_strokes(self, strokes: list[Stroke]) -> None:
        # Used on file switch — strokes are restored per-clip; trackers and
        # links are clip-scoped and always wipe.
        self._deselect()
        self.strokes = list(strokes)
        self.current_stroke = None
        self._tracked_players = []
        self._links = []
        self._link_pending = None
        self._undo_stack = [("stroke", s) for s in self.strokes]
        self._refresh_tracking_state()
        self.update()

    def update_selected_fill_mode(self, mode: str) -> None:
        if self.selected_stroke and self.selected_stroke.is_closed():
            self.selected_stroke.fill_mode = mode
            self.update()

    def update_selected_fill_color(self, color: QColor) -> None:
        if self.selected_stroke and self.selected_stroke.is_closed():
            c = QColor(color)
            c.setAlpha(160)
            self.selected_stroke.fill_color = c
            self.update()

    # ── Selection ─────────────────────────────────────────────────────────
    def _is_select_mode_for_event(self, event) -> bool:
        return (
            self.tool == "select"
            or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        )

    def _try_select(self, pt: QPoint) -> None:
        for stroke in reversed(self.strokes):
            if stroke.hit_test(pt):
                self._select_stroke(stroke)
                return
        self._deselect()

    def _select_stroke(self, stroke: Stroke) -> None:
        if self.selected_stroke and self.selected_stroke is not stroke:
            self.selected_stroke.selected = False
        self.selected_stroke = stroke
        stroke.selected = True
        self.selection_changed.emit(stroke)
        self.update()

    def _deselect(self) -> None:
        if self.selected_stroke:
            self.selected_stroke.selected = False
        self.selected_stroke = None
        self.selection_changed.emit(None)
        self.update()

    # ── Cursor tracking ───────────────────────────────────────────────────
    def _poll_cursor(self) -> None:
        new_pos = self.mapFromGlobal(QCursor.pos())
        if self._cursor_pos != new_pos:
            self._cursor_pos = new_pos
            self.update()

    def _check_shift(self) -> None:
        if sys.platform != "win32":
            return
        try:
            shift = bool(ctypes.windll.user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)
        except Exception:
            return
        if shift != self._shift_active:
            self._shift_active = shift
            if self.tool == "cursor":
                self.setCursor(
                    Qt.CursorShape.PointingHandCursor if shift
                    else Qt.CursorShape.ArrowCursor
                )

    # ── Mouse ─────────────────────────────────────────────────────────────
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self.middle_clicked.emit()
            event.accept()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pt = event.position().toPoint()

        # Alt+click in any mode → select (overrides normal tool behaviour)
        if self._is_select_mode_for_event(event):
            self._try_select(pt)
            self._drag_start = pt
            self._dragging_shape = self.selected_stroke is not None
            return

        if self.tool == "sample":
            self.sample_requested.emit(pt)
            return
        if self.tool == "track":
            self._handle_track_click(pt)
            return
        if self.tool == "link":
            self._handle_link_click(pt)
            return
        if self.tool in ("pen", "arrow", "shapes"):
            self._deselect()
            self.current_stroke = Stroke(
                self.tool, QColor(self.color), self.stroke_width
            )
            self.current_stroke.points.append(pt)

    def mouseMoveEvent(self, event):
        pt = event.position().toPoint()
        self._cursor_pos = pt
        if self._dragging_shape and self.selected_stroke and self._drag_start:
            delta = pt - self._drag_start
            self._drag_start = pt
            s = self.selected_stroke
            s.points = [
                QPoint(p.x() + delta.x(), p.y() + delta.y()) for p in s.points
            ]
            self.update()
            return
        if self.current_stroke:
            self.current_stroke.points.append(pt)
            self.update()

    # ── Drag-and-drop forwarding ──────────────────────────────────────────
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and any(
            u.isLocalFile() for u in event.mimeData().urls()
        ):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [
            u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()
        ]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()

    def wheelEvent(self, event):
        notches = event.angleDelta().y() // 120
        if notches:
            self.wheel_scrolled.emit(notches)
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging_shape = False
            self._drag_start = None
        if event.button() != Qt.MouseButton.LeftButton or not self.current_stroke:
            return
        pts = self.current_stroke.points
        added: Stroke | None = None
        if self.tool == "shapes" and len(pts) >= 3:
            added = self._recognizer.recognize(
                pts, QColor(self.color), self.stroke_width
            )
        elif self.tool == "arrow" and len(pts) >= 2:
            added = Stroke("arrow", QColor(self.color), self.stroke_width)
            added.points = rdp(pts, epsilon=4)
        elif len(pts) >= 2:
            added = self.current_stroke
        if added is not None:
            self.strokes.append(added)
            self._undo_stack.append(("stroke", added))
        self.current_stroke = None
        self.update()

    # ── Player tracking lifecycle ─────────────────────────────────────────
    def _refresh_tracking_state(self) -> None:
        should_run = self.tool == "track" or bool(self._tracked_players)
        is_running = self._tracker is not None and self._tick_timer.isActive()
        if should_run and not is_running:
            self._start_tracker()
        elif not should_run and is_running:
            self._stop_tracker()

    def _start_tracker(self) -> None:
        if self._tracker is None:
            self._tracker = TrackerWorker(self._region_for_tracking)
            self._tracker.detections_ready.connect(self._on_detections)
            self._tracker.error.connect(
                lambda m: logging.getLogger("tracker").error("%s", m)
            )
        self._tracker.start()
        if not self._tick_timer.isActive():
            self._tick_timer.start()

    def _stop_tracker(self) -> None:
        if self._tracker:
            self._tracker.stop()
        self._latest_detections = []
        self._tick_timer.stop()

    def shutdown_tracker(self) -> None:
        """Called from main on app close so the worker thread joins cleanly."""
        if self._tracker:
            self._tracker.stop()
            self._tracker = None
        self._tick_timer.stop()

    def _region_for_tracking(self) -> tuple[int, int, int, int]:
        g = self.frameGeometry()
        return (g.x(), g.y(), g.width(), g.height())

    # ── Detection matching ────────────────────────────────────────────────
    def _on_detections(self, dets: list) -> None:
        self._latest_detections = dets
        candidates: list[tuple[float, int, int]] = []
        for ti, tp in enumerate(self._tracked_players):
            tx1, ty1, tx2, ty2 = tp["target"]
            tcx, tcy = (tx1 + tx2) / 2, (ty1 + ty2) / 2
            vx, vy = tp.get("velocity", (0.0, 0.0))
            pcx, pcy = tcx + vx, tcy + vy
            tp_app = tp.get("appearance")
            last_bbox = tp.get("last_bbox")
            lcx = lcy = 0.0
            if last_bbox is not None:
                lx1, ly1, lx2, ly2 = last_bbox
                lcx, lcy = (lx1 + lx2) / 2, (ly1 + ly2) / 2
            for di, det in enumerate(dets):
                if tp.get("class") is not None and det.get("class") != tp["class"]:
                    continue
                x1, y1, x2, y2 = det["bbox"]
                dcx, dcy = (x1 + x2) / 2, (y1 + y2) / 2
                pos_d = math.hypot(dcx - pcx, dcy - pcy)
                if pos_d > self.MATCH_MAX_DIST:
                    continue
                # Each term is normalised to ~[0, 1] before weighting so colour
                # actually influences the choice when two players are close.
                cost = self.POS_WEIGHT * (pos_d / self.MATCH_MAX_DIST)
                d_app = det.get("appearance")
                if tp_app and d_app:
                    hue_ds: list[float] = []
                    sat_ds: list[float] = []
                    for patch in _APPEARANCE_PATCHES:
                        tp_p = tp_app.get(patch)
                        d_p = d_app.get(patch)
                        if tp_p is None or d_p is None:
                            continue
                        h1, s1, _ = tp_p
                        h2, s2, _ = d_p
                        hue_ds.append(min(abs(h1 - h2), 179.0 - abs(h1 - h2)))
                        sat_ds.append(abs(s1 - s2))
                    if hue_ds:
                        avg_hue = sum(hue_ds) / len(hue_ds)
                        avg_sat = sum(sat_ds) / len(sat_ds)
                        col_d = (avg_hue / 90.0) + 0.3 * (avg_sat / 128.0)
                        cost += self.COLOR_WEIGHT * col_d
                if last_bbox is not None:
                    stick_d = math.hypot(dcx - lcx, dcy - lcy)
                    cost += self.STICKY_WEIGHT * (stick_d / self.MATCH_MAX_DIST)
                candidates.append((cost, ti, di))

        candidates.sort()
        used_t: set[int] = set()
        used_d: set[int] = set()
        matches: dict[int, dict] = {}
        for s, ti, di in candidates:
            if ti in used_t or di in used_d:
                continue
            matches[ti] = dets[di]
            used_t.add(ti)
            used_d.add(di)

        for ti, tp in enumerate(self._tracked_players):
            if ti in matches:
                new_bbox = matches[ti]["bbox"]
                ox1, oy1, ox2, oy2 = tp["target"]
                ocx, ocy = (ox1 + ox2) / 2, (oy1 + oy2) / 2
                nx1, ny1, nx2, ny2 = new_bbox
                ncx, ncy = (nx1 + nx2) / 2, (ny1 + ny2) / 2
                ovx, ovy = tp.get("velocity", (0.0, 0.0))
                a = self.VELOCITY_LERP
                tp["velocity"] = (
                    ovx + (ncx - ocx - ovx) * a,
                    ovy + (ncy - ocy - ovy) * a,
                )
                tp["target"] = new_bbox
                tp["last_bbox"] = new_bbox
                tp["missed"] = 0
                new_app = matches[ti].get("appearance")
                hist = tp.get("appearance_hist")
                if new_app is not None and hist is not None:
                    hist.append(new_app)
                    tp["appearance"] = _appearance_median(hist)
            else:
                tp["missed"] += 1
                ovx, ovy = tp.get("velocity", (0.0, 0.0))
                tp["velocity"] = (
                    ovx * self.MISS_VELOCITY_DECAY,
                    ovy * self.MISS_VELOCITY_DECAY,
                )

        for tp in [tp for tp in self._tracked_players if tp["missed"] >= 30]:
            self._drop_tracked_player(tp)
        if not self._tracked_players:
            self._refresh_tracking_state()

    def _tick_render(self) -> None:
        if not self._tracked_players:
            return
        ap, az = self.SMOOTHING_POS, self.SMOOTHING_SIZE
        for tp in self._tracked_players:
            dx1, dy1, dx2, dy2 = tp["display"]
            tx1, ty1, tx2, ty2 = tp["target"]
            dcx, dcy = (dx1 + dx2) / 2, (dy1 + dy2) / 2
            dw, dh = dx2 - dx1, dy2 - dy1
            tcx, tcy = (tx1 + tx2) / 2, (ty1 + ty2) / 2
            tw, th = tx2 - tx1, ty2 - ty1
            ncx = dcx + (tcx - dcx) * ap
            ncy = dcy + (tcy - dcy) * ap
            nw = dw + (tw - dw) * az
            nh = dh + (th - dh) * az
            tp["display"] = (
                ncx - nw / 2, ncy - nh / 2,
                ncx + nw / 2, ncy + nh / 2,
            )
        self.update()

    def _drop_tracked_player(self, tp: dict) -> None:
        if tp in self._tracked_players:
            self._tracked_players.remove(tp)
        # Drop any links that referenced this player, and any undo entries
        # for the player or those links.
        dropped_links = [
            l for l in self._links if l["a"] is tp or l["b"] is tp
        ]
        self._links = [l for l in self._links if l not in dropped_links]
        self._undo_stack = [
            (k, it) for (k, it) in self._undo_stack
            if not (k == "track" and it is tp)
            and not (k == "link" and it in dropped_links)
        ]
        if self._link_pending is tp:
            self._link_pending = None

    # ── Track / Link click handlers ───────────────────────────────────────
    def _handle_track_click(self, pt: QPoint) -> None:
        px, py = pt.x(), pt.y()
        # Click an existing tracked player → remove ring (and its links)
        for tp in self._tracked_players:
            x1, y1, x2, y2 = tp["display"]
            if x1 <= px <= x2 and y1 <= py <= y2:
                self._drop_tracked_player(tp)
                self._refresh_tracking_state()
                self.update()
                return
        # Else find nearest current detection
        best, best_dist = None, 120.0
        for det in self._latest_detections:
            x1, y1, x2, y2 = det["bbox"]
            cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
            d = math.hypot(px - cx, py - cy)
            if d < best_dist:
                best_dist = d
                best = det
        if best is not None:
            initial_app = best.get("appearance")
            hist: collections.deque = collections.deque(maxlen=15)
            if initial_app is not None:
                # Seed with copies so the first matches don't get pulled by a
                # single noisy detection.
                for _ in range(5):
                    hist.append(initial_app)
            tp = {
                "display": best["bbox"],
                "target": best["bbox"],
                "last_bbox": best["bbox"],
                "colour": QColor(self.color),
                "class": best.get("class"),
                "appearance": initial_app,
                "appearance_hist": hist,
                "velocity": (0.0, 0.0),
                "missed": 0,
            }
            self._tracked_players.append(tp)
            self._undo_stack.append(("track", tp))
            self.update()

    @staticmethod
    def _link_endpoint(tp: dict) -> tuple[float, float]:
        x1, y1, x2, y2 = tp["display"]
        return (x1 + x2) / 2, y2

    def _handle_link_click(self, pt: QPoint) -> None:
        px, py = pt.x(), pt.y()
        target: dict | None = None
        for tp in self._tracked_players:
            x1, y1, x2, y2 = tp["display"]
            if x1 <= px <= x2 and y1 <= py <= y2:
                target = tp
                break
        if target is None:
            for link in list(self._links):
                ax, ay = self._link_endpoint(link["a"])
                bx, by = self._link_endpoint(link["b"])
                d = pt_to_seg_dist(
                    QPoint(px, py),
                    QPoint(int(ax), int(ay)),
                    QPoint(int(bx), int(by)),
                )
                if d < 12:
                    self._links.remove(link)
                    self._undo_stack = [
                        (k, it) for (k, it) in self._undo_stack
                        if not (k == "link" and it is link)
                    ]
                    self.update()
                    return
            if self._link_pending is not None:
                self._link_pending = None
                self.update()
            return
        if self._link_pending is None:
            self._link_pending = target
            self.update()
            return
        if self._link_pending is target:
            self._link_pending = None
            self.update()
            return
        pair = {id(self._link_pending), id(target)}
        for existing in self._links:
            if {id(existing["a"]), id(existing["b"])} == pair:
                self._link_pending = None
                self.update()
                return
        link = {"a": self._link_pending, "b": target, "colour": QColor(self.color)}
        self._links.append(link)
        self._undo_stack.append(("link", link))
        self._link_pending = None
        self.update()

    # ── Paint ─────────────────────────────────────────────────────────────
    def render_overlay(self, out_size: QSize, src_rect: QRect) -> QImage:
        """Annotation content on transparency, sized out_size, mapping the
        canvas-coordinate src_rect onto the whole output.

        src_rect is the area the picture actually occupies — excluding
        letterbox bars — so marks drawn over the black surround fall outside
        the saved image, as they should.

        Transient editing UI is left out: the alpha hit-test background, the
        selection glow, the pending-link marker and the cursor ring. Strokes
        are vector paths, so the painter is scaled rather than the result,
        which keeps edges crisp at native video resolution.
        """
        img = QImage(
            max(1, out_size.width()), max(1, out_size.height()),
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        img.fill(Qt.GlobalColor.transparent)
        if src_rect.width() <= 0 or src_rect.height() <= 0:
            return img
        painter = QPainter(img)
        painter.scale(
            out_size.width() / src_rect.width(),
            out_size.height() / src_rect.height(),
        )
        painter.translate(-src_rect.x(), -src_rect.y())
        self._paint_content(painter, for_export=True)
        painter.end()
        return img

    def paintEvent(self, _ev):
        painter = QPainter(self)
        self._paint_content(painter, for_export=False)

    def _paint_content(self, painter: QPainter, for_export: bool) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not for_export:
            # Always paint a 1-alpha background so the layered window receives
            # mouse events at every pixel (Windows alpha hit-testing). An
            # export wants genuine transparency, so it skips this.
            painter.fillRect(self.rect(), QColor(0, 0, 0, 1))
        painter.setOpacity(self.global_opacity)
        for stroke in self.strokes:
            stroke.draw(painter, show_selection=not for_export)
        if self.current_stroke:
            self.current_stroke.draw(painter, show_selection=not for_export)

        # Tracking links — drawn first so player rings overlay them
        if self._links:
            painter.setOpacity(1.0)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for link in self._links:
                ax, ay = self._link_endpoint(link["a"])
                bx, by = self._link_endpoint(link["b"])
                painter.setPen(QPen(link["colour"], 4,
                                    Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap))
                painter.drawLine(QPointF(ax, ay), QPointF(bx, by))

        # Player rings
        if self._tracked_players:
            painter.setOpacity(1.0)
            for tp in self._tracked_players:
                x1, y1, x2, y2 = tp["display"]
                bw = x2 - x1
                cx = (x1 + x2) / 2
                cy = y2
                rx = max(22, bw * 0.55)
                ry = max(8, rx * 0.32)
                rect = QRectF(cx - rx, cy - ry, rx * 2, ry * 2)
                c = tp["colour"]
                fill = QColor(c.red(), c.green(), c.blue(), 70)
                painter.setBrush(QBrush(fill))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(rect)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(c, 2.0, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap))
                painter.drawArc(rect, 0, 180 * 16)
                painter.setPen(QPen(c, 5.5, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap))
                painter.drawArc(rect, 180 * 16, 180 * 16)

            if not for_export and self._link_pending in self._tracked_players:
                tp = self._link_pending
                x1, y1, x2, y2 = tp["display"]
                bw = x2 - x1
                cx = (x1 + x2) / 2
                cy = y2
                rx = max(22, bw * 0.55) + 7
                ry = max(8, rx * 0.32) + 3
                painter.setOpacity(0.85)
                pen = QPen(QColor(255, 255, 255, 220), 2,
                           Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap)
                pen.setDashPattern([4, 3])
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QPointF(cx, cy), rx, ry)

        # Cursor highlight — on-screen aid only, never in an export.
        if not for_export and self.cursor_highlight and self._cursor_pos \
                and self.rect().contains(self._cursor_pos):
            painter.setOpacity(0.75)
            painter.setPen(QPen(self.color, 7.5, Qt.PenStyle.SolidLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(self._cursor_pos, 24, 24)
