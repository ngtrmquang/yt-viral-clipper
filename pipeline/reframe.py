"""Step 5 – scene cut detection + face-tracking 9:16 crop trajectory (or blurred-bg fallback).

Uses OpenCV's YuNet DNN face detector (models/face/face_detection_yunet_2023mar.onnx, ~230 KB),
falling back automatically to OpenCV's bundled Haar cascade if the ONNX file isn't available.
"""
from __future__ import annotations

import math
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from . import store
from .config import get_settings
from .utils import ProgressFn, log, noop_progress

YUNET_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
    "face_detection_yunet_2023mar.onnx"
)
YUNET_NAME = "face_detection_yunet_2023mar.onnx"


@dataclass
class FaceBox:
    x: float  # center x in [0, 1]
    y: float  # center y in [0, 1]
    w: float  # width in [0, 1]
    h: float  # height in [0, 1]
    score: float


def ensure_yunet_model() -> Path | None:
    dst = store.models_dir("face") / YUNET_NAME
    if dst.exists() and dst.stat().st_size > 100_000:
        return dst
    try:
        log.info("Downloading YuNet face detector (~230 KB)…")
        urllib.request.urlretrieve(YUNET_URL, dst)
        return dst
    except Exception as e:  # noqa: BLE001
        log.warning("Could not download YuNet (%s); will fall back to Haar cascade", e)
        dst.unlink(missing_ok=True)
        return None


class FaceDetector:
    def __init__(self, width: int, height: int):
        self.w = width
        self.h = height
        self._yunet = None
        self._haar = None
        model_path = ensure_yunet_model()
        if model_path is not None and hasattr(cv2, "FaceDetectorYN"):
            try:
                self._yunet = cv2.FaceDetectorYN.create(
                    str(model_path), "", (width, height), score_threshold=0.65, nms_threshold=0.3
                )
            except Exception as e:  # noqa: BLE001
                log.warning("YuNet init failed (%s); falling back to Haar", e)
        if self._yunet is None:
            xml = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
            self._haar = cv2.CascadeClassifier(str(xml))

    def detect(self, bgr: np.ndarray) -> list[FaceBox]:
        h, w = bgr.shape[:2]
        if self._yunet is not None:
            if (w, h) != (self.w, self.h):
                self._yunet.setInputSize((w, h))
                self.w, self.h = w, h
            _, faces = self._yunet.detect(bgr)
            if faces is None or len(faces) == 0:
                return []
            out = []
            for row in faces:
                fx, fy, fw, fh = float(row[0]), float(row[1]), float(row[2]), float(row[3])
                score = float(row[14])
                if fw <= 0 or fh <= 0:
                    continue
                out.append(
                    FaceBox(
                        x=max(0.0, min(1.0, (fx + fw * 0.5) / w)),
                        y=max(0.0, min(1.0, (fy + fh * 0.5) / h)),
                        w=fw / w,
                        h=fh / h,
                        score=score,
                    )
                )
            return out

        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        rects = self._haar.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=5, minSize=(36, 36))
        out = []
        for fx, fy, fw, fh in rects:
            out.append(
                FaceBox(
                    x=(fx + fw * 0.5) / w,
                    y=(fy + fh * 0.5) / h,
                    w=fw / w,
                    h=fh / h,
                    score=0.8,
                )
            )
        return out


# ---------------------------------------------------------------- pure planning logic (unit-testable)
def detect_scene_cuts(thumbs_gray: list[np.ndarray], threshold: float = 30.0, min_gap_frames: int = 12) -> list[int]:
    """Return sorted frame indices where a hard camera cut occurs (always starts with 0)."""
    cuts = [0]
    if not thumbs_gray:
        return cuts
    last_cut = 0
    for i in range(1, len(thumbs_gray)):
        diff = float(np.mean(np.abs(thumbs_gray[i].astype(np.float32) - thumbs_gray[i - 1].astype(np.float32))))
        if diff >= threshold and (i - last_cut) >= min_gap_frames:
            cuts.append(i)
            last_cut = i
    return cuts


def is_two_shot(faces: list[FaceBox], aspect_ratio: float = 16 / 9) -> bool:
    """True if there are two prominent faces too far apart to fit inside a single 9:16 crop."""
    if len(faces) < 2:
        return False
    ranked = sorted(faces, key=lambda f: f.w * f.h, reverse=True)
    a, b = ranked[0], ranked[1]
    area_a, area_b = a.w * a.h, b.w * b.h
    if area_b < 0.55 * area_a:
        return False
    crop_w_norm = (9 / 16) / max(aspect_ratio, 0.5)
    return abs(a.x - b.x) > crop_w_norm * 0.85


def smooth_trajectory(
    observations: dict[int, tuple[float, float]],
    num_frames: int,
    *,
    deadzone: float = 0.06,
    follow_speed: float = 0.12,
    default_xy: tuple[float, float] = (0.5, 0.4),
) -> list[tuple[float, float]]:
    """Interpolate sparse face observations and smooth with a deadzone so camera never jitters."""
    if num_frames <= 0:
        return []
    if not observations:
        return [default_xy] * num_frames

    keys = sorted(observations.keys())
    raw_x = np.interp(np.arange(num_frames), keys, [observations[k][0] for k in keys])
    raw_y = np.interp(np.arange(num_frames), keys, [observations[k][1] for k in keys])

    cx, cy = float(raw_x[0]), float(raw_y[0])
    out: list[tuple[float, float]] = []
    for i in range(num_frames):
        tx, ty = float(raw_x[i]), float(raw_y[i])
        dx = tx - cx
        if abs(dx) > deadzone:
            target = tx - math.copysign(deadzone, dx)
            cx += (target - cx) * follow_speed
        dy = ty - cy
        if abs(dy) > deadzone * 0.8:
            target_y = ty - math.copysign(deadzone * 0.8, dy)
            cy += (target_y - cy) * follow_speed
        out.append((round(cx, 5), round(cy, 5)))
    return out


def _choose_primary_face(faces: list[FaceBox], prev_x: float | None) -> FaceBox:
    if prev_x is None or len(faces) == 1:
        return max(faces, key=lambda f: f.w * f.h * f.score)
    # Prefer large faces that stay near the previous tracked speaker
    return max(faces, key=lambda f: (f.w * f.h * f.score) / (0.25 + abs(f.x - prev_x)))


def build_scene_plan(
    frame_faces: dict[int, list[FaceBox]],
    scene_cuts: list[int],
    num_frames: int,
    *,
    src_aspect: float = 16 / 9,
    min_face_presence: float = 0.35,
    two_shot_blur: bool = True,
    deadzone: float = 0.06,
    follow_speed: float = 0.12,
    force_mode: str = "auto",
) -> list[dict]:
    """Produce per-frame layout instructions: {mode: 'crop'|'blur', cx: float, cy: float}."""
    if num_frames <= 0:
        return []
    if force_mode == "blur":
        return [{"mode": "blur", "cx": 0.5, "cy": 0.5} for _ in range(num_frames)]

    bounds = sorted(set([0, *(c for c in scene_cuts if 0 < c < num_frames), num_frames]))
    plan: list[dict] = [{"mode": "blur", "cx": 0.5, "cy": 0.5} for _ in range(num_frames)]

    for s_start, s_end in zip(bounds, bounds[1:]):
        length = s_end - s_start
        sampled = sorted(f for f in frame_faces if s_start <= f < s_end)
        if not sampled:
            mode = "crop" if force_mode == "face" else "blur"
            for i in range(s_start, s_end):
                plan[i] = {"mode": mode, "cx": 0.5, "cy": 0.4}
            continue

        obs: dict[int, tuple[float, float]] = {}
        two_shot_hits = 0
        prev_x: float | None = None
        for f_idx in sampled:
            faces = frame_faces[f_idx]
            if not faces:
                continue
            if two_shot_blur and is_two_shot(faces, src_aspect):
                two_shot_hits += 1
            best = _choose_primary_face(faces, prev_x)
            prev_x = best.x
            obs[f_idx - s_start] = (best.x, best.y)

        presence = len(obs) / max(len(sampled), 1)
        mostly_two_shot = (two_shot_hits / max(len(sampled), 1)) >= 0.45

        use_blur = False
        if force_mode == "auto":
            if presence < min_face_presence or (two_shot_blur and mostly_two_shot):
                use_blur = True

        if use_blur:
            for i in range(s_start, s_end):
                plan[i] = {"mode": "blur", "cx": 0.5, "cy": 0.5}
        else:
            traj = smooth_trajectory(obs, length, deadzone=deadzone, follow_speed=follow_speed)
            for off, (cx, cy) in enumerate(traj):
                plan[s_start + off] = {"mode": "crop", "cx": cx, "cy": cy}

    return plan


# ---------------------------------------------------------------- video analysis pass
def analyze_video_framing(
    video_path: Path,
    t0: float,
    t1: float,
    *,
    layout_mode: str = "auto",
    target_fps: float = 30.0,
    progress: ProgressFn = noop_progress,
) -> dict:
    """Scan [t0, t1] of video_path and return framing plan indexed by output frame (at target_fps)."""
    st = get_settings().reframe
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video: {video_path}")

    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    src_aspect = src_w / max(src_h, 1)

    num_out = max(1, int(math.ceil((t1 - t0) * target_fps)))
    if layout_mode == "blur":
        cap.release()
        return {
            "num_frames": num_out,
            "src_w": src_w,
            "src_h": src_h,
            "src_fps": src_fps,
            "scene_cuts": [0],
            "frames": [{"mode": "blur", "cx": 0.5, "cy": 0.5} for _ in range(num_out)],
        }

    scale = min(1.0, float(st["analysis_width"]) / max(src_w, 1))
    aw = max(64, int(round(src_w * scale)))
    ah = max(64, int(round(src_h * scale)))
    detector = FaceDetector(aw, ah)
    step = max(1, int(st["detect_every_n_frames"]))

    cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t0 * 1000.0))
    thumbs: list[np.ndarray] = []
    frame_faces: dict[int, list[FaceBox]] = {}

    cur_src_idx = int(round(t0 * src_fps))
    cached_frame: np.ndarray | None = None

    for out_i in range(num_out):
        want_src_idx = int(round((t0 + out_i / target_fps) * src_fps))
        while cached_frame is None or cur_src_idx < want_src_idx:
            ok, frm = cap.read()
            if not ok:
                break
            cached_frame = frm
            cur_src_idx += 1
        if cached_frame is None:
            break

        tiny = cv2.cvtColor(cv2.resize(cached_frame, (64, 36)), cv2.COLOR_BGR2GRAY)
        thumbs.append(tiny)

        if out_i % step == 0:
            small = cv2.resize(cached_frame, (aw, ah)) if scale < 1.0 else cached_frame
            frame_faces[out_i] = detector.detect(small)

        if out_i % 30 == 0:
            progress(out_i / num_out, f"Tracking faces {int(out_i / num_out * 100)}%…")

    cap.release()
    scene_cuts = detect_scene_cuts(thumbs, threshold=float(st["scene_cut_threshold"]), min_gap_frames=int(target_fps * 0.4))
    frames = build_scene_plan(
        frame_faces,
        scene_cuts,
        num_out,
        src_aspect=src_aspect,
        min_face_presence=float(st["min_face_presence"]),
        two_shot_blur=bool(st["two_shot_blur"]),
        deadzone=float(st["deadzone"]),
        follow_speed=float(st["follow_speed"]),
        force_mode=layout_mode,
    )
    crop_ratio = sum(1 for f in frames if f["mode"] == "crop") / max(len(frames), 1)
    log.info("Reframe plan: %d frames, %d scenes, %.0f%% face-crop", num_out, len(scene_cuts), crop_ratio * 100)
    return {
        "num_frames": num_out,
        "src_w": src_w,
        "src_h": src_h,
        "src_fps": src_fps,
        "scene_cuts": scene_cuts,
        "frames": frames,
    }


# ---------------------------------------------------------------- per-frame renderer
def render_reframed_frame(
    src_bgr: np.ndarray,
    out_w: int,
    out_h: int,
    *,
    mode: str,
    cx: float,
    cy: float,
    zoom: float = 1.0,
    dx_px: float = 0.0,
    dy_px: float = 0.0,
    face_y_target: float = 0.36,
) -> np.ndarray:
    """Render one 9:16 BGR frame from a 16:9/4:3 source frame with zoom + shake offsets."""
    sh, sw = src_bgr.shape[:2]
    target_aspect = out_w / out_h  # 9/16 = 0.5625

    if mode == "blur":
        # Background: fill 9:16 + heavy blur + slight dim
        bg_crop_w = int(round(sh * target_aspect))
        if bg_crop_w <= sw:
            bx0 = (sw - bg_crop_w) // 2
            bg = src_bgr[:, bx0 : bx0 + bg_crop_w]
        else:
            bg = src_bgr
        # Downscale -> blur -> upscale is 10x faster and looks smoother
        bg_small = cv2.resize(bg, (out_w // 6, out_h // 6), interpolation=cv2.INTER_AREA)
        bg_small = cv2.GaussianBlur(bg_small, (21, 21), 0)
        canvas = cv2.resize(bg_small, (out_w, out_h), interpolation=cv2.INTER_LINEAR)
        canvas = (canvas.astype(np.float32) * 0.58).astype(np.uint8)

        # Foreground: fit width with subtle zoom
        fg_w = int(round(out_w * zoom))
        fg_h = int(round(fg_w * (sh / sw)))
        fg = cv2.resize(src_bgr, (fg_w, fg_h), interpolation=cv2.INTER_CUBIC)
        x0 = (out_w - fg_w) // 2 + int(round(dx_px))
        y0 = (out_h - fg_h) // 2 + int(round(dy_px))

        # Paste clipped region safely
        sx0, sy0 = max(0, -x0), max(0, -y0)
        dx0, dy0 = max(0, x0), max(0, y0)
        cw = min(fg_w - sx0, out_w - dx0)
        ch = min(fg_h - sy0, out_h - dy0)
        if cw > 0 and ch > 0:
            canvas[dy0 : dy0 + ch, dx0 : dx0 + cw] = fg[sy0 : sy0 + ch, sx0 : sx0 + cw]
        return canvas

    # Face-crop full-bleed 9:16
    zoom = max(1.0, float(zoom))
    if sw / max(sh, 1) >= target_aspect:
        # Landscape / square source: height-limited
        crop_h = sh / zoom
        crop_w = crop_h * target_aspect
    else:
        # Already vertical source
        crop_w = sw / zoom
        crop_h = crop_w / target_aspect

    # Convert shake offsets from output pixels to source pixels
    shift_x = -dx_px * (crop_w / out_w)
    shift_y = -dy_px * (crop_h / out_h)

    center_x = cx * sw + shift_x
    # Position the tracked face at face_y_target of the cropped vertical frame
    top_y = cy * sh - face_y_target * crop_h + shift_y

    x0 = max(0.0, min(sw - crop_w, center_x - crop_w * 0.5))
    y0 = max(0.0, min(sh - crop_h, top_y))

    # Sub-pixel crop via warpAffine (INTER_CUBIC keeps upscaled 9:16 crops crisp)
    sx = out_w / crop_w
    sy = out_h / crop_h
    mat = np.array([[sx, 0.0, -x0 * sx], [0.0, sy, -y0 * sy]], dtype=np.float32)
    return cv2.warpAffine(
        src_bgr, mat, (out_w, out_h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT_101
    )
