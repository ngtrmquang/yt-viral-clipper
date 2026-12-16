"""Step 6 – retention effects: scene/B-roll transition zoom (default), plus optional zoom/shake."""
from __future__ import annotations

import math
import re

from .config import get_settings
from .timing import sentence_starts


def _norm_word(w: str) -> str:
    return re.sub(r"[^a-z0-9]", "", w.lower())


def find_emphasis_times(words: list[dict], emphasis_words: list[str], min_gap: float = 2.5) -> list[float]:
    """Match Gemini's emphasis words against Whisper word timestamps."""
    targets = {_norm_word(w) for w in emphasis_words if _norm_word(w)}
    if not targets or not words:
        return []
    hits: list[float] = []
    for w in words:
        if _norm_word(w["w"]) in targets:
            t = float(w["s"])
            if not hits or (t - hits[-1]) >= min_gap:
                hits.append(t)
    return hits


def collect_transition_times(
    scene_cuts: list[int] | None,
    broll_segments: list[dict] | None,
    fps: float,
) -> list[float]:
    """Return sorted timestamps (seconds) where a visual cut occurs (camera cut or B-roll in/out)."""
    times: list[float] = []
    for c in scene_cuts or []:
        if c > 0:
            times.append(c / fps)
    for seg in broll_segments or []:
        if seg.get("start", 0) > 0:
            times.append(float(seg["start"]))
        if seg.get("end", 0) > 0:
            times.append(float(seg["end"]))
    times.sort()
    # Deduplicate cuts that land within 0.15s of each other
    deduped: list[float] = []
    for t in times:
        if not deduped or (t - deduped[-1]) >= 0.15:
            deduped.append(t)
    return deduped


def build_effect_curves(
    num_frames: int,
    fps: float,
    words: list[dict],
    *,
    scene_cuts: list[int] | None = None,
    broll_segments: list[dict] | None = None,
    emphasis_words: list[str] | None = None,
    transition_zoom: bool | None = None,
    camera_switch: bool | None = None,
    punch_zoom: bool | None = None,
    intro_shake: bool | None = None,
) -> list[dict]:
    """Return per-frame {zoom, trans_zoom, dx, dy} values.

    By default, ONLY `transition_zoom` is active: a crisp zoom-out snap right when cutting
    between scenes or B-roll clips, keeping shots steady with zero random mid-sentence jumps.
    """
    cfg = get_settings().effects
    use_trans = cfg.get("transition_zoom", False) if transition_zoom is None else transition_zoom
    use_cam = cfg.get("camera_switch", False) if camera_switch is None else camera_switch
    use_punch = cfg.get("punch_zoom", False) if punch_zoom is None else punch_zoom
    use_shake = cfg.get("intro_shake", False) if intro_shake is None else intro_shake

    trans_amt = float(cfg.get("transition_zoom_amount", 0.12))
    trans_dur = max(0.05, float(cfg.get("transition_zoom_duration", 0.22)))
    cam_zoom = float(cfg["camera_switch_zoom"])
    cam_gap = float(cfg["camera_switch_min_gap"])
    punch_amt = float(cfg["punch_zoom_amount"])
    shake_sec = float(cfg["intro_shake_seconds"])
    shake_px = float(cfg["intro_shake_px"])

    cut_times = collect_transition_times(scene_cuts, broll_segments, fps)

    # Optional virtual multi-cam (off by default)
    toggle_times: list[float] = []
    if use_cam and words:
        last_t = 0.0
        for idx in sentence_starts(words):
            t = float(words[idx]["s"])
            if t < cam_gap or (t - last_t) < cam_gap:
                continue
            if any(abs(t - ct) < 1.0 for ct in cut_times):
                continue
            toggle_times.append(t)
            last_t = t

    # Optional punch-zoom on emphasis words (off by default)
    punch_times = find_emphasis_times(words, emphasis_words or []) if use_punch else []

    out: list[dict] = []
    for i in range(num_frames):
        t = i / fps

        # 1. Transition-only zoom: starts at +trans_amt right on the cut frame and eases smoothly to 0
        tz = 0.0
        if use_trans:
            for ct in cut_times:
                dt = t - ct
                if 0.0 <= dt <= trans_dur:
                    # Smooth cubic ease-out back to 1.0x
                    u = 1.0 - (dt / trans_dur)
                    tz = max(tz, trans_amt * (u ** 3))

        # 2. Optional camera switch
        toggles_passed = sum(1 for tt in toggle_times if t >= tt)
        base_zoom = cam_zoom if (toggles_passed % 2 == 1) else 1.0

        # 3. Optional punch zoom
        punch = 0.0
        for pt in punch_times:
            dt = t - pt
            if 0.0 <= dt <= 0.55:
                env = (dt / 0.09) if dt < 0.09 else math.exp(-4.5 * (dt - 0.09))
                punch = max(punch, punch_amt * env)

        # 4. Optional intro shake
        dx = 0.0
        dy = 0.0
        if use_shake and t < shake_sec:
            decay = (1.0 - t / shake_sec) ** 2
            dx = shake_px * decay * (0.65 * math.sin(2 * math.pi * 7.5 * t) + 0.35 * math.sin(2 * math.pi * 13.0 * t + 1.1))
            dy = shake_px * 0.7 * decay * (0.6 * math.cos(2 * math.pi * 6.2 * t + 0.4) + 0.4 * math.sin(2 * math.pi * 11.3 * t))

        out.append({
            "zoom": round(base_zoom + tz + punch, 4),
            "trans_zoom": round(tz, 4),
            "dx": round(dx, 2),
            "dy": round(dy, 2),
        })

    return out
