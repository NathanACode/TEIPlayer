# -*- coding: utf-8 -*-
"""
tracking.py — Prototype benchmark: screen-region capture + YOLO inference.

Validates per-stage compute cost on the user's machine before integrating with
the toolbar. Runs YOLOv8 ONNX inference via DirectML on AMD GPUs (Radeon),
falling back to CPU automatically.

Setup (one-off):
    py -3.10 -m pip install -r requirements_tracking.txt

Run:
    py -3.10 tracking.py                        # full primary screen, 100 frames
    py -3.10 tracking.py --region 200,100,1280,720
    py -3.10 tracking.py --frames 200 --save out.png

First run converts football-player-detection.pt → .onnx (~5 seconds).
Subsequent runs reuse the .onnx file and skip the conversion entirely
(so ultralytics doesn't have to be installed at runtime if you've already
converted the model on this or another machine).
"""

import argparse
import sys
import time
from pathlib import Path

import numpy as np


# ── Lazy imports with friendly errors ────────────────────────────────────────
def _require(module: str, install_hint: str):
    try:
        return __import__(module)
    except ImportError:
        sys.exit(f"Missing dependency: {module}\n  pip install {install_hint}")

cv2 = _require('cv2',          'opencv-python')
mss = _require('mss',          'mss')
ort = _require('onnxruntime',  'onnxruntime-directml')


# ── Model paths ──────────────────────────────────────────────────────────────
HERE         = Path(__file__).parent
PT_DEFAULT   = HERE / 'football-player-detection.pt'
ONNX_DEFAULT = HERE / 'football-player-detection.onnx'


# ── Model conversion (one-off) ───────────────────────────────────────────────
def ensure_onnx_model(pt_path: Path = PT_DEFAULT,
                      onnx_path: Path = ONNX_DEFAULT,
                      imgsz: int = 640) -> Path:
    if onnx_path.exists():
        return onnx_path
    if not pt_path.exists():
        sys.exit(f"Source weights not found: {pt_path}")
    print(f"Converting {pt_path.name} -> {onnx_path.name} (one-off)...")
    try:
        from ultralytics import YOLO
    except ImportError:
        sys.exit("Conversion requires ultralytics for this one run.\n"
                 "  pip install ultralytics")
    model = YOLO(str(pt_path))
    out = model.export(format='onnx', imgsz=imgsz, opset=12, simplify=False)
    out_path = Path(out)
    if out_path.resolve() != onnx_path.resolve():
        out_path.replace(onnx_path)
    print(f"  -> {onnx_path}  ({onnx_path.stat().st_size / 1e6:.1f} MB)")
    return onnx_path


# ── Detector ─────────────────────────────────────────────────────────────────
class PlayerDetector:
    """YOLOv8 ONNX inference. Prefers DirectML (AMD/Intel/NVIDIA via DX12)."""

    def __init__(self, onnx_path: Path, imgsz: int = 640,
                 conf: float = 0.30, iou: float = 0.50):
        self.imgsz = imgsz
        self.conf  = conf
        self.iou   = iou

        avail = ort.get_available_providers()
        providers = []
        if 'DmlExecutionProvider' in avail:
            providers.append('DmlExecutionProvider')
        providers.append('CPUExecutionProvider')

        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

        self.session = ort.InferenceSession(str(onnx_path),
                                             sess_options=opts,
                                             providers=providers)
        self.provider_used = self.session.get_providers()[0]
        self.input_name    = self.session.get_inputs()[0].name

        # Pull class names from ultralytics-exported metadata if present
        meta = self.session.get_modelmeta().custom_metadata_map
        names_str = meta.get('names', '')
        try:
            import ast
            self.names = ast.literal_eval(names_str) if names_str else None
        except Exception:
            self.names = None

    # ── public ────────────────────────────────────────────────────────────
    def detect(self, frame_bgr: np.ndarray) -> tuple[list, dict]:
        timings = {}
        t0 = time.perf_counter()
        blob, ratio, (dw, dh) = self._preprocess(frame_bgr)
        timings['pre'] = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        outputs = self.session.run(None, {self.input_name: blob})
        timings['inf'] = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        dets = self._postprocess(outputs[0], ratio, dw, dh, frame_bgr.shape[:2])
        # Sample multi-patch jersey appearance per detection so trackers can
        # disambiguate identity when players cross. Cheap (~0.02ms per det).
        for d in dets:
            d['appearance'] = self._sample_appearance(frame_bgr, d['bbox'])
        timings['post'] = (time.perf_counter() - t0) * 1000
        return dets, timings

    @staticmethod
    def _sample_appearance(frame_bgr: np.ndarray,
                           bbox: tuple) -> dict | None:
        """Median HSV per patch (chest, shorts), with masking to drop
        background, skin, and shadow pixels. Median (not mean) is what makes
        the masking pay off — a few stray bright pixels can't pull the
        result. Returns a dict whose values may be None if a patch had too
        few usable pixels, or None overall for tiny bboxes.
        """
        x1, y1, x2, y2 = bbox
        w, h = x2 - x1, y2 - y1
        if w < 8 or h < 16:
            return None

        def _patch(rx1: float, ry1: float, rx2: float, ry2: float):
            sx1 = x1 + int(w * rx1)
            sx2 = x1 + int(w * rx2)
            sy1 = y1 + int(h * ry1)
            sy2 = y1 + int(h * ry2)
            if sx2 <= sx1 or sy2 <= sy1:
                return None
            roi = frame_bgr[sy1:sy2, sx1:sx2]
            if roi.size == 0:
                return None
            hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
            flat = hsv.reshape(-1, 3)
            mask = (flat[:, 1] >= 30) & (flat[:, 2] >= 30)
            if mask.sum() < 10:
                return None
            kept = flat[mask]
            h_, s_, v_ = np.median(kept, axis=0)
            return (float(h_), float(s_), float(v_))

        return {
            "chest":  _patch(0.25, 0.20, 0.75, 0.45),
            "shorts": _patch(0.30, 0.55, 0.70, 0.78),
        }

    # ── internals ─────────────────────────────────────────────────────────
    def _preprocess(self, img: np.ndarray):
        """Letterbox to imgsz×imgsz, BGR→RGB, HWC→CHW, /255, add batch dim."""
        h, w = img.shape[:2]
        r = min(self.imgsz / h, self.imgsz / w)
        nh, nw = int(round(h * r)), int(round(w * r))
        resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((self.imgsz, self.imgsz, 3), 114, dtype=np.uint8)
        dw, dh = (self.imgsz - nw) // 2, (self.imgsz - nh) // 2
        canvas[dh:dh + nh, dw:dw + nw] = resized
        rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
        blob = rgb.transpose(2, 0, 1).astype(np.float32) / 255.0
        return blob[None, ...], r, (dw, dh)

    def _postprocess(self, output: np.ndarray, ratio: float,
                     dw: int, dh: int,
                     orig_hw: tuple[int, int]) -> list:
        """YOLOv8 ONNX output: [1, 4+nc, 8400]. Returns list of detections."""
        preds = output[0].T              # (8400, 4+nc)
        boxes_xywh = preds[:, :4]
        scores_all = preds[:, 4:]
        scores  = scores_all.max(axis=1)
        classes = scores_all.argmax(axis=1)

        keep = scores > self.conf
        if not keep.any():
            return []
        boxes_xywh = boxes_xywh[keep]
        scores     = scores[keep]
        classes    = classes[keep]

        cx, cy, bw, bh = boxes_xywh.T
        x1 = cx - bw / 2; y1 = cy - bh / 2
        x2 = cx + bw / 2; y2 = cy + bh / 2

        # Undo letterbox into original-frame coordinates
        x1 = (x1 - dw) / ratio; x2 = (x2 - dw) / ratio
        y1 = (y1 - dh) / ratio; y2 = (y2 - dh) / ratio

        H, W = orig_hw
        x1 = np.clip(x1, 0, W); x2 = np.clip(x2, 0, W)
        y1 = np.clip(y1, 0, H); y2 = np.clip(y2, 0, H)

        boxes_xyxy = np.stack([x1, y1, x2, y2], axis=1)

        # NMS — cv2.dnn.NMSBoxes wants xywh ints
        boxes_for_nms = [[int(b[0]), int(b[1]),
                          int(b[2] - b[0]), int(b[3] - b[1])]
                         for b in boxes_xyxy]
        idx = cv2.dnn.NMSBoxes(
            bboxes=boxes_for_nms,
            scores=scores.tolist(),
            score_threshold=float(self.conf),
            nms_threshold=float(self.iou),
        )
        if len(idx) == 0:
            return []
        idx = np.asarray(idx).flatten()

        out = []
        for i in idx:
            x1i, y1i, x2i, y2i = boxes_xyxy[i].tolist()
            cls = int(classes[i])
            name = self.names[cls] if self.names else str(cls)
            out.append({
                'bbox':  (int(x1i), int(y1i), int(x2i), int(y2i)),
                'conf':  float(scores[i]),
                'class': cls,
                'name':  name,
            })
        return out


# ── Screen grabber ───────────────────────────────────────────────────────────
class ScreenGrabber:
    def __init__(self, region: tuple[int, int, int, int] | None = None):
        self._sct = mss.mss()
        if region is None:
            mon = self._sct.monitors[1]   # primary screen (monitors[0] = combined)
            self.region = {'left': mon['left'], 'top': mon['top'],
                           'width': mon['width'], 'height': mon['height']}
        else:
            l, t, w, h = region
            self.region = {'left': l, 'top': t, 'width': w, 'height': h}

    def grab(self) -> tuple[np.ndarray, float]:
        t0  = time.perf_counter()
        raw = np.asarray(self._sct.grab(self.region))
        bgr = cv2.cvtColor(raw, cv2.COLOR_BGRA2BGR)
        return bgr, (time.perf_counter() - t0) * 1000


# ── Benchmark ────────────────────────────────────────────────────────────────
def benchmark(region: tuple | None, frames: int, save_path: str | None):
    onnx_path = ensure_onnx_model()
    detector  = PlayerDetector(onnx_path)
    grabber   = ScreenGrabber(region)

    print(f"Provider: {detector.provider_used}")
    print(f"Region:   {grabber.region}")
    if detector.names:
        print(f"Classes:  {detector.names}")

    print("Warming up (5 frames)...")
    for _ in range(5):
        f, _ = grabber.grab()
        detector.detect(f)

    timings = {'cap': [], 'pre': [], 'inf': [], 'post': [], 'total': []}
    last_dets:  list = []
    last_frame: np.ndarray | None = None

    print(f"Running {frames} frames...")
    bench_start = time.perf_counter()
    for i in range(frames):
        t_total = time.perf_counter()
        frame, t_cap = grabber.grab()
        dets,  t_det = detector.detect(frame)
        t_total = (time.perf_counter() - t_total) * 1000

        timings['cap'].append(t_cap)
        timings['pre'].append(t_det['pre'])
        timings['inf'].append(t_det['inf'])
        timings['post'].append(t_det['post'])
        timings['total'].append(t_total)
        last_dets, last_frame = dets, frame

        if (i + 1) % 25 == 0:
            recent = np.mean(timings['total'][-25:])
            print(f"  {i+1:>4}/{frames}  total={recent:5.1f} ms  dets={len(dets)}")

    wall = time.perf_counter() - bench_start

    # ── Report ──────────────────────────────────────────────────────────
    def stat(name: str, vals: list) -> str:
        a = np.array(vals)
        return (f"  {name:<6} mean={a.mean():6.1f}ms  "
                f"p50={np.percentile(a, 50):5.1f}  "
                f"p95={np.percentile(a, 95):5.1f}  "
                f"min={a.min():5.1f}  max={a.max():6.1f}")

    print(f"\nResults ({frames} frames, provider={detector.provider_used}):")
    for k in ('cap', 'pre', 'inf', 'post', 'total'):
        print(stat(k, timings[k]))
    print(f"\n  Wallclock FPS: {frames / wall:.1f}")
    print(f"  Detections in last frame: {len(last_dets)}")
    for d in last_dets[:8]:
        print(f"    {d['name']:<12} conf={d['conf']:.2f}  bbox={d['bbox']}")

    if save_path and last_frame is not None:
        out_img = last_frame.copy()
        for d in last_dets:
            x1, y1, x2, y2 = d['bbox']
            cv2.rectangle(out_img, (x1, y1), (x2, y2), (0, 255, 0), 2)
            cv2.putText(out_img, f"{d['name']} {d['conf']:.2f}",
                        (x1, max(0, y1 - 5)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1, cv2.LINE_AA)
        cv2.imwrite(save_path, out_img)
        print(f"\n  Annotated last frame: {save_path}")


# ── CLI ──────────────────────────────────────────────────────────────────────
def _parse_region(s: str):
    parts = [int(x) for x in s.split(',')]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("region: left,top,width,height")
    return tuple(parts)

def main():
    ap = argparse.ArgumentParser(description="Replay Annotator — tracking benchmark")
    ap.add_argument('--region', type=_parse_region, default=None,
                    help='left,top,width,height (default: full primary screen)')
    ap.add_argument('--frames', type=int, default=100)
    ap.add_argument('--save',   type=str, default='tracking_last.png',
                    help='path to save the annotated last frame')
    args = ap.parse_args()
    benchmark(args.region, args.frames, args.save)

if __name__ == '__main__':
    main()
