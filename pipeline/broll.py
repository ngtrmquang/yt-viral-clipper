"""B-roll v2 – local clip library scanner, transcript-aware cutaway planner, and frame sampler.

Expected folder layout:
  <broll_dir>/
    UFC/
      dana_white/*.mp4
      islam/*.mp4
      khabib/*.mp4
      _octagon/*.mp4      # leading '_' = generic sport cutaway (fallback & pacing fill)
      _crowd/*.mp4
    Football/
      ronaldo/*.mp4
      messi/*.mp4
      _stadium/*.mp4
      ...
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from . import reframe
from .config import get_settings
from .utils import log, media_duration

# Extra aliases so natural spoken names match folder tags even when only surname/nickname is said
BUILT_IN_ALIASES: dict[str, list[str]] = {
    "islam": ["islam", "makhachev", "makachev", "makhachevs"],
    "khabib": ["khabib", "habib", "nurmagomedov", "nurmagomedovs"],
    "dana_white": ["dana white", "dana", "dana whites"],
    "conor": ["conor", "mcgregor", "mcgregors", "notorious"],
    "jon_jones": ["jon jones", "jones", "bones"],
    "topuria": ["topuria", "ilia", "ilia topuria"],
    "pereira": ["pereira", "alex pereira", "poatan"],
    "ronaldo": ["ronaldo", "cristiano", "cr7"],
    "messi": ["messi", "lionel", "leo messi"],
    "mbappe": ["mbappe", "kylian", "kylian mbappe"],
    "haaland": ["haaland", "erling"],
    "neymar": ["neymar"],
    "guardiola": ["guardiola", "pep"],
    "mourinho": ["mourinho", "jose mourinho"],
}

SPORT_DIR_ALIASES: dict[str, tuple[str, ...]] = {
    "ufc": ("ufc", "mma"),
    "football": ("football", "soccer"),
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9\s]", " ", text.lower()).strip()


def resolve_sport_dir(base_dir: str | Path | None, sport: str) -> Path | None:
    """Resolve <base_dir>/<Sport> (case-insensitive) or use <base_dir> if it already holds tag folders."""
    if not base_dir:
        return None
    base = Path(base_dir)
    try:
        if not base.is_dir():
            return None
    except OSError:
        return None

    sport_key = (sport or "ufc").lower()
    want_names = SPORT_DIR_ALIASES.get(sport_key, (sport_key,))
    subdirs = [d for d in base.iterdir() if d.is_dir()]
    for d in subdirs:
        if d.name.lower() in want_names:
            return d

    # If the user pointed directly at a sport folder (e.g. .../Clip/UFC) that contains video subfolders
    exts = {e.lower() for e in get_settings().broll["extensions"]}
    for d in subdirs:
        if any(f.is_file() and f.suffix.lower() in exts for f in d.iterdir()):
            # Avoid accidentally loading UFC clips when Football was selected on the root folder
            if d.name.lower() not in ("ufc", "mma", "football", "soccer"):
                return base
    return None


def scan_library(base_dir: str | Path | None, sport: str) -> dict[str, list[Path]]:
    """Return {tag_name: [video_paths]} for the selected sport."""
    sport_dir = resolve_sport_dir(base_dir, sport)
    if sport_dir is None:
        return {}
    exts = {e.lower() for e in get_settings().broll["extensions"]}
    lib: dict[str, list[Path]] = {}
    for sub in sorted(sport_dir.iterdir()):
        if not sub.is_dir():
            continue
        clips = sorted(f for f in sub.rglob("*") if f.is_file() and f.suffix.lower() in exts)
        if clips:
            lib[sub.name.lower()] = clips
    return lib


def library_summary(base_dir: str | Path | None, sport: str) -> dict:
    sport_dir = resolve_sport_dir(base_dir, sport)
    lib = scan_library(base_dir, sport)
    entities = {k: len(v) for k, v in lib.items() if not k.startswith("_")}
    generics = {k: len(v) for k, v in lib.items() if k.startswith("_")}
    return {
        "sport": sport,
        "resolved_dir": str(sport_dir) if sport_dir else "",
        "total_clips": sum(len(v) for v in lib.values()),
        "entities": entities,
        "generics": generics,
    }


def _aliases_for_tag(tag: str) -> set[str]:
    t = tag.lower().strip()
    aliases = set(BUILT_IN_ALIASES.get(t, []))
    clean = t.replace("_", " ").strip()
    aliases.add(clean)
    # Add individual distinctive parts (len >= 4) so "dana_white" also matches "dana"
    for part in clean.split():
        if len(part) >= 4 and part not in ("white", "green", "black", "brown", "young", "fight"):
            aliases.add(part)
    return {_norm(a) for a in aliases if _norm(a)}


def find_entity_mentions(words: list[dict], entity_tags: list[str], context_text: str = "") -> list[tuple[float, str]]:
    """Return sorted [(time_s, tag)] where each entity folder is spoken in the transcript."""
    if not entity_tags:
        return []
    tag_aliases = {tag: _aliases_for_tag(tag) for tag in entity_tags}
    tokens = [_norm(w.get("w", "")) for w in words]

    hits: list[tuple[float, str]] = []
    for i, tok in enumerate(tokens):
        if not tok:
            continue
        bigram = f"{tok} {tokens[i + 1]}".strip() if i + 1 < len(tokens) else ""
        t = float(words[i]["s"])
        for tag, aliases in tag_aliases.items():
            if bigram in aliases or tok in aliases:
                hits.append((t, tag))
                break

    # Fallback: if Whisper slightly garbled a fighter's accented name (e.g. "Dana White"),
    # check the clip's title/hook context and queue one mention near the first third of the clip.
    if not hits and context_text and words:
        ctx_norm = f" {_norm(context_text)} "
        clip_dur = max(float(words[-1]["e"]), 1.0)
        matched_tags = [
            tag for tag, aliases in tag_aliases.items()
            if any(f" {al} " in ctx_norm for al in aliases)
        ]
        for idx, tag in enumerate(matched_tags[:2]):
            hits.append((round(clip_dur * (0.28 + idx * 0.30), 2), tag))

    return sorted(hits, key=lambda x: x[0])


def plan_broll(
    words: list[dict],
    clip_dur: float,
    library: dict[str, list[Path]],
    *,
    context_text: str = "",
    seed: int | None = None,
) -> list[dict]:
    """Build a non-overlapping list of B-roll cutaways: [{start, end, tag, clip_path, clip_offset, reason}].

    Rules:
      1. Keep the speaker on screen during the opening hook (intro_lock_s) and closing beat (outro_lock_s).
      2. Whenever the transcript mentions an entity folder (islam, khabib, dana_white, ...),
         insert a 2-3s cutaway of that entity right on the mention.
      3. If no entity was mentioned (or coverage is still below target_coverage), fill natural gaps
         with generic '_' folders (_octagon, _crowd), never repeating the same clip back-to-back.
    """
    if not library or clip_dur < 6.0:
        return []

    cfg = get_settings().broll
    intro_lock = float(cfg["intro_lock_s"])
    outro_lock = float(cfg["outro_lock_s"])
    min_cut = float(cfg["min_cut_s"])
    max_cut = float(cfg["max_cut_s"])
    min_gap = float(cfg["min_gap_s"])
    max_cov = float(cfg["max_coverage"])
    target_cov = float(cfg["target_coverage"])

    win_start = intro_lock
    win_end = clip_dur - outro_lock
    if win_end - win_start < min_cut:
        return []

    rng = random.Random(seed)
    entity_tags = [k for k in library if not k.startswith("_")]
    generic_tags = [k for k in library if k.startswith("_")]

    used_files: set[Path] = set()
    tag_pools: dict[str, list[Path]] = {}
    for k, files in library.items():
        pool = list(files)
        rng.shuffle(pool)
        tag_pools[k] = pool

    def pick_clip(tag: str) -> tuple[Path, float]:
        pool = tag_pools[tag]
        chosen = next((p for p in pool if p not in used_files), None)
        if chosen is None:
            chosen = rng.choice(pool)
        used_files.add(chosen)
        dur = media_duration(chosen) if chosen.is_file() else 10.0
        # Choose a clean random sub-window inside the clip (avoid very first/last 0.3s)
        if dur > max_cut + 1.0:
            off = round(rng.uniform(0.3, max(0.35, dur - max_cut - 0.3)), 2)
        else:
            off = 0.0
        return chosen, off

    segments: list[dict] = []

    def can_place(s: float, e: float) -> bool:
        if s < win_start or e > win_end or (e - s) < min_cut * 0.85:
            return False
        total = sum(seg["end"] - seg["start"] for seg in segments) + (e - s)
        if total > clip_dur * max_cov:
            return False
        for seg in segments:
            if not (e + min_gap <= seg["start"] or s >= seg["end"] + min_gap):
                return False
        return True

    def add_seg(s: float, e: float, tag: str, reason: str) -> bool:
        s = round(max(win_start, s), 2)
        e = round(min(win_end, e), 2)
        if not can_place(s, e):
            return False
        clip_path, offset = pick_clip(tag)
        segments.append({
            "start": s,
            "end": e,
            "tag": tag,
            "clip_path": str(clip_path),
            "clip_offset": offset,
            "reason": reason,
        })
        segments.sort(key=lambda x: x["start"])
        return True

    # Phase 1: Entity mentions (islam / khabib / dana_white / ...)
    mentions = find_entity_mentions(words, entity_tags, context_text=context_text)
    for t_hit, tag in mentions:
        cut_len = round(rng.uniform(min_cut, max_cut), 2)
        s = max(win_start, t_hit - 0.15)
        e = min(win_end, s + cut_len)
        if e - s < min_cut:
            s = max(win_start, e - min_cut)
        add_seg(s, e, tag, f"mention:{tag}")

    # Phase 2: Fill remaining rhythm gaps with generic sport folders (_octagon / _crowd)
    if generic_tags:
        rng.shuffle(generic_tags)
        g_idx = 0
        # Build candidate anchor points spaced across [win_start, win_end]
        cursor = win_start + 0.3
        while cursor + min_cut <= win_end:
            cov = sum(seg["end"] - seg["start"] for seg in segments) / clip_dur
            if cov >= target_cov:
                break
            cut_len = round(rng.uniform(min_cut, max_cut), 2)
            tag = generic_tags[g_idx % len(generic_tags)]
            if add_seg(cursor, cursor + cut_len, tag, "generic"):
                g_idx += 1
                cursor += cut_len + min_gap + 0.8
            else:
                cursor += 0.9

    if segments:
        summary = ", ".join(f"{s['tag']}({s['start']:.1f}-{s['end']:.1f}s)" for s in segments)
        log.info("B-roll plan (%d cuts): %s", len(segments), summary)
    return segments


# ---------------------------------------------------------------- streaming B-roll frame renderer
@dataclass
class _ActiveClip:
    seg: dict
    cap: cv2.VideoCapture
    src_fps: float
    src_dur: float
    mode: str       # 'crop' | 'blur'
    cx: float
    cy: float
    cur_idx: int
    cached: np.ndarray | None


class BrollCompositor:
    """Lazily opens B-roll video files only during their cutaway windows and renders 9:16 frames."""

    def __init__(self, segments: list[dict], out_w: int, out_h: int):
        self.segments = sorted(segments, key=lambda s: s["start"])
        self.out_w = out_w
        self.out_h = out_h
        self.push_zoom = float(get_settings().broll.get("push_zoom", 1.06))
        self.face_y_target = float(get_settings().reframe.get("face_y_target", 0.36))
        self._active: _ActiveClip | None = None
        self._detector: reframe.FaceDetector | None = None

    def close(self) -> None:
        if self._active is not None:
            self._active.cap.release()
            self._active = None

    def _open_segment(self, seg: dict) -> _ActiveClip | None:
        self.close()
        path = Path(seg["clip_path"])
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            log.warning("Could not open B-roll clip: %s", path)
            return None
        src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        frame_cnt = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
        src_dur = frame_cnt / src_fps if frame_cnt > 0 else 10.0

        offset = float(seg.get("clip_offset", 0.0))
        if offset >= max(0.5, src_dur - 0.5):
            offset = 0.0
        cap.set(cv2.CAP_PROP_POS_MSEC, offset * 1000.0)
        ok, first = cap.read()
        if not ok or first is None:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            offset = 0.0
            ok, first = cap.read()
        if not ok or first is None:
            cap.release()
            return None

        sh, sw = first.shape[:2]
        aspect = sw / max(sh, 1)
        mode = "crop"
        cx, cy = 0.5, 0.42

        # Detect face on the opening frame to center fighter close-ups cleanly
        if self._detector is None:
            self._detector = reframe.FaceDetector(640, 360)
        scale = min(1.0, 640.0 / max(sw, 1))
        small = cv2.resize(first, (max(64, int(sw * scale)), max(64, int(sh * scale))))
        faces = self._detector.detect(small)

        if 0.85 <= aspect < 1.35:
            # Square / 4:3 fight footage (e.g. 1080x1080 octagon): blurred top/bottom keeps full action in frame
            if len(faces) == 1 and (faces[0].w * faces[0].h) > 0.08:
                mode = "crop"
                cx, cy = faces[0].x, faces[0].y
            else:
                mode = "blur"
                cx, cy = 0.5, 0.5
        elif faces:
            best = max(faces, key=lambda f: f.w * f.h * f.score)
            cx, cy = best.x, best.y

        cur_idx = int(round(offset * src_fps))
        self._active = _ActiveClip(
            seg=seg, cap=cap, src_fps=src_fps, src_dur=src_dur,
            mode=mode, cx=cx, cy=cy, cur_idx=cur_idx, cached=first,
        )
        return self._active

    def render_at(self, t: float, extra_zoom: float = 0.0) -> np.ndarray | None:
        """If `t` falls inside a B-roll segment, return the rendered 9:16 BGR frame; else None."""
        seg = next((s for s in self.segments if s["start"] <= t < s["end"]), None)
        if seg is None:
            if self._active is not None:
                self.close()
            return None

        if self._active is None or self._active.seg is not seg:
            if self._open_segment(seg) is None:
                return None

        act = self._active
        assert act is not None
        local_dt = max(0.0, t - seg["start"])
        want_t = float(seg.get("clip_offset", 0.0)) + local_dt
        if act.src_dur > 0.5 and want_t >= act.src_dur - 0.1:
            # Seamlessly loop if B-roll clip is shorter than the cutaway window
            want_t = want_t % max(0.5, act.src_dur - 0.1)
            act.cap.set(cv2.CAP_PROP_POS_MSEC, want_t * 1000.0)
            act.cur_idx = int(round(want_t * act.src_fps)) - 1

        want_idx = int(round(want_t * act.src_fps))
        while act.cached is None or act.cur_idx < want_idx:
            ok, frm = act.cap.read()
            if not ok:
                act.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                act.cur_idx = 0
                ok, frm = act.cap.read()
                if not ok:
                    break
            act.cached = frm
            act.cur_idx += 1

        if act.cached is None:
            return None

        # Subtle smooth push-in (1.00 -> push_zoom) + optional cut transition zoom
        frac = min(1.0, local_dt / max(seg["end"] - seg["start"], 0.1))
        zoom = 1.0 + (self.push_zoom - 1.0) * frac + max(0.0, float(extra_zoom))
        return reframe.render_reframed_frame(
            act.cached, self.out_w, self.out_h,
            mode=act.mode, cx=act.cx, cy=act.cy,
            zoom=zoom, dx_px=0.0, dy_px=0.0,
            face_y_target=self.face_y_target,
        )
