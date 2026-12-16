"""Step 9 – full single-clip render orchestrator:
download section -> Whisper word timings -> snap cut -> face-track reframe + B-roll v2 + effects ->
sharpness + ASS captions + watermark + ducked random music -> 1080x1920 H.264 MP4 (+ metadata.txt).
"""
from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import cv2

from . import asr, audio, broll, captions, downloader, effects, reframe, store, timing
from .config import get_settings
from .utils import ProgressFn, log, media_duration, noop_progress, rel, tool, write_json


@dataclass
class RenderOptions:
    video_id: str
    start: float
    end: float
    sport: str = "ufc"               # ufc | football
    title: str = "Sports Clip"
    description: str = ""
    hashtags: list[str] | None = None
    emphasis_words: list[str] | None = None
    layout_mode: str = "auto"        # auto | face | blur
    caption_style: str | None = None # A | B (None -> settings default)
    music_enabled: bool | None = None
    music_dir: str | None = None
    music_volume_db: float | None = None
    broll_enabled: bool | None = None
    broll_dir: str | None = None
    sharpen: float | None = None     # 0.0 = off, 0.65 = crisp default
    transition_zoom: bool | None = None
    camera_switch: bool | None = None
    punch_zoom: bool | None = None
    intro_shake: bool | None = None
    watermark: bool | None = None
    watermark_position: str | None = None
    snap_to_sentences: bool | None = None


def _ff_escape(path: Path) -> str:
    """Escape a Windows/POSIX path for use inside an ffmpeg filter option value."""
    s = str(path.resolve()).replace("\\", "/")
    s = s.replace(":", r"\:").replace("'", r"\'")
    return s


def _watermark_xy(position: str, margin: int) -> str:
    pos = (position or "top-right").lower()
    if pos == "top-left":
        return f"{margin}:{margin}"
    if pos == "bottom-left":
        return f"{margin}:H-h-{margin}"
    if pos == "bottom-right":
        return f"W-w-{margin}:H-h-{margin}"
    return f"W-w-{margin}:{margin}"


def _build_ffmpeg_cmd(
    out_mp4: Path,
    audio_m4a: Path,
    ass_path: Path,
    fonts_dir: Path,
    *,
    width: int,
    height: int,
    fps: float,
    encoder: str,
    sharpen: float,
    watermark_path: Path | None,
    watermark_pos: str,
    watermark_width_ratio: float,
    watermark_margin: int,
    watermark_opacity: float,
) -> list[str]:
    st = get_settings().video
    cmd = [
        tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-vcodec", "rawvideo", "-pix_fmt", "bgr24",
        "-s", f"{width}x{height}", "-r", f"{fps:.3f}", "-i", "pipe:0",
        "-i", str(audio_m4a),
    ]

    # Sharpen footage BEFORE captions & watermark so text/logo stay clean without haloing
    sharp_prefix = f"unsharp=5:5:{sharpen:.2f}:5:5:0.0," if sharpen > 0.01 else ""
    ass_filter = f"{sharp_prefix}ass=filename='{_ff_escape(ass_path)}':fontsdir='{_ff_escape(fonts_dir)}'"

    if watermark_path and watermark_path.is_file():
        cmd += ["-i", str(watermark_path)]
        wm_w = max(48, int(round(width * watermark_width_ratio)))
        xy = _watermark_xy(watermark_pos, watermark_margin)
        if watermark_opacity < 0.99:
            wm_chain = f"[2:v]format=rgba,scale={wm_w}:-1,colorchannelmixer=aa={watermark_opacity:.2f}[wm]"
        else:
            wm_chain = f"[2:v]format=rgba,scale={wm_w}:-1[wm]"
        fc = f"[0:v]{ass_filter}[subbed];{wm_chain};[subbed][wm]overlay={xy}:format=auto[vout]"
        cmd += ["-filter_complex", fc, "-map", "[vout]", "-map", "1:a"]
    else:
        cmd += ["-vf", ass_filter, "-map", "0:v", "-map", "1:a"]

    target_br = str(st.get("target_bitrate", "4500k"))
    max_br = str(st.get("max_bitrate", "6500k"))
    buf_br = "9000k"

    if encoder == "h264_nvenc":
        cmd += [
            "-c:v", "h264_nvenc", "-preset", "p6", "-rc", "vbr",
            "-cq", str(st["nvenc_cq"]), "-b:v", target_br, "-maxrate", max_br, "-bufsize", buf_br,
            "-spatial-aq", "1", "-aq-strength", "8",
        ]
    else:
        cmd += [
            "-c:v", "libx264", "-preset", "medium",
            "-crf", str(st["x264_crf"]), "-maxrate", max_br, "-bufsize", buf_br,
        ]

    cmd += [
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        "-shortest",
        "-movflags", "+faststart",
        str(out_mp4),
    ]
    return cmd


def _stream_encode(
    raw_mp4: Path,
    t0: float,
    plan: list[dict],
    fx: list[dict],
    broll_segments: list[dict],
    out_mp4: Path,
    audio_m4a: Path,
    ass_path: Path,
    *,
    width: int,
    height: int,
    fps: float,
    face_y_target: float,
    encoder: str,
    sharpen: float,
    watermark_path: Path | None,
    watermark_pos: str,
    watermark_width_ratio: float,
    watermark_margin: int,
    watermark_opacity: float,
    progress: ProgressFn,
) -> None:
    fonts_dir = get_settings().path("fonts_dir")
    cmd = _build_ffmpeg_cmd(
        out_mp4, audio_m4a, ass_path, fonts_dir,
        width=width, height=height, fps=fps, encoder=encoder, sharpen=sharpen,
        watermark_path=watermark_path, watermark_pos=watermark_pos,
        watermark_width_ratio=watermark_width_ratio, watermark_margin=watermark_margin,
        watermark_opacity=watermark_opacity,
    )

    cap = cv2.VideoCapture(str(raw_mp4))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open raw clip: {raw_mp4}")
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t0 * 1000.0))

    broll_comp = broll.BrollCompositor(broll_segments, width, height) if broll_segments else None

    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert proc.stdin is not None

    num_frames = len(plan)
    cur_src_idx = int(round(t0 * src_fps))
    cached: object | None = None
    broken_pipe = False

    try:
        for i in range(num_frames):
            want_src_idx = int(round((t0 + i / fps) * src_fps))
            while cached is None or cur_src_idx < want_src_idx:
                ok, frm = cap.read()
                if not ok:
                    break
                cached = frm
                cur_src_idx += 1
            if cached is None:
                break

            t_clip = i / fps
            e = fx[i]
            out_frame = broll_comp.render_at(t_clip, extra_zoom=e.get("trans_zoom", 0.0)) if broll_comp is not None else None
            if out_frame is None:
                p = plan[i]
                out_frame = reframe.render_reframed_frame(
                    cached, width, height,
                    mode=p["mode"], cx=p["cx"], cy=p["cy"],
                    zoom=e["zoom"], dx_px=e["dx"], dy_px=e["dy"],
                    face_y_target=face_y_target,
                )
            try:
                proc.stdin.write(out_frame.tobytes())
            except BrokenPipeError:
                broken_pipe = True
                break

            if i % 15 == 0:
                progress(i / max(num_frames, 1), f"Encoding HD Short ({encoder}) {int(i / max(num_frames, 1) * 100)}%…")
    finally:
        cap.release()
        if broll_comp is not None:
            broll_comp.close()
        try:
            proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass

    _, stderr = proc.communicate()
    if proc.returncode != 0 or broken_pipe:
        err_txt = (stderr or b"").decode("utf-8", errors="replace")[-2000:]
        raise RuntimeError(f"ffmpeg ({encoder}) failed (code {proc.returncode}):\n{err_txt}")


def render_clip(opts: RenderOptions, progress: ProgressFn = noop_progress) -> dict:
    """Execute the full clip render pipeline and return output metadata + timings."""
    st = get_settings()
    t_start = time.perf_counter()
    timings: dict[str, float] = {}

    pad_before = float(st.clip.get("download_padding", 5.0))
    pad_after = float(st.clip.get("download_padding_after", 8.0))
    dl_start = max(0.0, opts.start - pad_before)
    dl_end = opts.end + pad_after
    actual_pad = opts.start - dl_start

    cdir = store.clip_dir(opts.video_id, opts.start, opts.end)

    # 1. Download section (re-download if an older cache had less padding than needed)
    s0 = time.perf_counter()
    progress(0.05, "Downloading clip section from YouTube…")
    existing_raw = cdir / "raw.mp4"
    if existing_raw.exists() and media_duration(existing_raw) < (opts.end - opts.start) + pad_after * 0.6:
        existing_raw.unlink(missing_ok=True)
        (cdir / "words.json").unlink(missing_ok=True)
    raw_mp4 = downloader.download_section(
        opts.video_id, dl_start, dl_end, cdir,
        progress=lambda p, m: progress(0.05 + p * 0.18, m),
    )
    raw_dur = media_duration(raw_mp4)
    timings["download_s"] = round(time.perf_counter() - s0, 2)

    # 2. Whisper word-level timestamps (pass title + keywords so fighter/sports names transcribe cleanly)
    s0 = time.perf_counter()
    progress(0.25, "Aligning word-level captions with Whisper…")
    asr_hint = " ".join([opts.title, *(opts.emphasis_words or []), *(opts.hashtags or [])])[:220]
    raw_words = asr.transcribe_words(raw_mp4, cdir / "words.json", prompt=asr_hint)
    timings["whisper_s"] = round(time.perf_counter() - s0, 2)

    # 3. Refine exact cut boundaries to complete sentences (NEVER cut mid-sentence)
    snap = st.clip["snap_to_sentences"] if opts.snap_to_sentences is None else opts.snap_to_sentences
    desired_len = max(5.0, opts.end - opts.start)
    t0, t1 = timing.refine_bounds(
        raw_words,
        cs=actual_pad,
        ce=min(raw_dur, actual_pad + desired_len),
        snap=bool(snap),
        hard_max=float(st.clip["hard_max_seconds"]),
        media_end=raw_dur,
    )
    words = timing.rebase_words(raw_words, t0, t1)
    clip_dur = round(t1 - t0, 2)
    log.info("Exact cut: [%.2fs .. %.2fs] = %.2fs (%d words)", t0, t1, clip_dur, len(words))

    # 4. Scene cuts + face-tracking framing plan
    s0 = time.perf_counter()
    fps = float(st.video["fps"])
    width = int(st.video["width"])
    height = int(st.video["height"])
    progress(0.38, "Detecting scenes & tracking speaker face…")
    framing = reframe.analyze_video_framing(
        raw_mp4, t0, t1,
        layout_mode=opts.layout_mode,
        target_fps=fps,
        progress=lambda p, m: progress(0.38 + p * 0.16, m),
    )
    exact_dur = framing["num_frames"] / fps
    timings["reframe_scan_s"] = round(time.perf_counter() - s0, 2)

    # 5. B-roll v2 cutaway plan
    use_broll = st.broll["enabled"] if opts.broll_enabled is None else opts.broll_enabled
    broll_dir = opts.broll_dir if opts.broll_dir is not None else st.paths.get("broll_dir")
    broll_segments: list[dict] = []
    if use_broll and broll_dir:
        progress(0.55, f"Selecting {opts.sport.upper()} B-roll cutaways…")
        lib = broll.scan_library(broll_dir, opts.sport)
        if lib:
            broll_segments = broll.plan_broll(
                words, exact_dur, lib,
                context_text=f"{opts.title} {opts.description}",
            )

    # 6. Effects curves (all effects off by default for clean hard cuts)
    fx = effects.build_effect_curves(
        framing["num_frames"], fps, words,
        scene_cuts=framing["scene_cuts"],
        broll_segments=broll_segments,
        emphasis_words=opts.emphasis_words,
        transition_zoom=opts.transition_zoom,
        camera_switch=opts.camera_switch,
        punch_zoom=opts.punch_zoom,
        intro_shake=opts.intro_shake,
    )

    # 7. Dynamic ASS captions
    progress(0.59, "Generating dynamic captions…")
    ass_path = captions.write_ass(
        words, cdir / "subs.ass", width=width, height=height, style_override=opts.caption_style
    )

    # 8. Audio mix (random music + ducking + -14 LUFS) matched to exact video frame duration
    s0 = time.perf_counter()
    progress(0.63, "Mixing random soundtrack & voice ducking…")
    use_music = st.audio.get("enabled", True) if opts.music_enabled is None else opts.music_enabled
    music_dir = (opts.music_dir if opts.music_dir is not None else st.paths.get("music_dir")) if use_music else None
    audio_m4a = cdir / "audio.m4a"
    audio_info = audio.mix_audio(
        raw_mp4, t0, min(raw_dur, t0 + exact_dur), audio_m4a,
        music_dir=music_dir,
        music_volume_db=opts.music_volume_db,
    )
    timings["audio_s"] = round(time.perf_counter() - s0, 2)

    # 9. Compose frames (with sharpness + B-roll) + encode MP4 (NVENC -> libx264 fallback)
    s0 = time.perf_counter()
    out_mp4 = store.output_path(opts.video_id, opts.start, opts.title)
    wm_cfg = st.watermark
    use_wm = wm_cfg["enabled"] if opts.watermark is None else opts.watermark
    wm_path = st.path("watermark") if use_wm else None
    wm_pos = opts.watermark_position or wm_cfg["position"]
    sharpen = float(st.video.get("sharpen", 0.65) if opts.sharpen is None else opts.sharpen)

    enc_pref = st.video["encoder"]
    encoders = ["h264_nvenc", "libx264"] if enc_pref == "auto" else [enc_pref]
    used_encoder = encoders[0]
    last_err: Exception | None = None
    for enc in encoders:
        try:
            used_encoder = enc
            _stream_encode(
                raw_mp4, t0, framing["frames"], fx, broll_segments, out_mp4, audio_m4a, ass_path,
                width=width, height=height, fps=fps,
                face_y_target=float(st.reframe["face_y_target"]),
                encoder=enc,
                sharpen=sharpen,
                watermark_path=wm_path,
                watermark_pos=wm_pos,
                watermark_width_ratio=float(wm_cfg["width_ratio"]),
                watermark_margin=int(wm_cfg["margin_px"]),
                watermark_opacity=float(wm_cfg["opacity"]),
                progress=lambda p, m: progress(0.68 + p * 0.30, m),
            )
            last_err = None
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
            log.warning("Encode failed with %s: %s", enc, str(e)[:400])
    if last_err is not None:
        raise last_err
    # Clean up temporary intermediate audio file to keep cache light
    audio_m4a.unlink(missing_ok=True)
    timings["encode_s"] = round(time.perf_counter() - s0, 2)
    timings["total_s"] = round(time.perf_counter() - t_start, 2)

    # 10. Save metadata sidecar (.txt) & manifest
    tags_str = " ".join(opts.hashtags or [])
    broll_tags = [f"{s['tag']} ({s['start']:.1f}-{s['end']:.1f}s)" for s in broll_segments]
    music_name = Path(audio_info["music_track"]).name if audio_info.get("music_track") else "None"
    size_mb = round(out_mp4.stat().st_size / (1024 * 1024), 2) if out_mp4.exists() else 0.0
    meta_txt = out_mp4.with_suffix(".txt")
    meta_txt.write_text(
        f"TITLE:\n{opts.title}\n\n"
        f"DESCRIPTION:\n{opts.description}\n\n"
        f"HASHTAGS:\n{tags_str}\n\n"
        f"SPORT: {opts.sport.upper()} | DURATION: {clip_dur}s | SIZE: {size_mb} MB | SHARPEN: {sharpen}\n"
        f"MUSIC: {music_name}\n"
        f"B-ROLL: {', '.join(broll_tags) if broll_tags else 'None'}\n"
        f"SOURCE: https://www.youtube.com/watch?v={opts.video_id}&t={int(opts.start)}s\n",
        encoding="utf-8",
    )

    result = {
        "video_id": opts.video_id,
        "sport": opts.sport,
        "output_mp4": str(out_mp4),
        "output_rel": rel(out_mp4),
        "metadata_txt": str(meta_txt),
        "title": opts.title,
        "description": opts.description,
        "hashtags": opts.hashtags or [],
        "duration": clip_dur,
        "size_mb": size_mb,
        "encoder": used_encoder,
        "sharpen": sharpen,
        "words_count": len(words),
        "music_track": audio_info.get("music_track"),
        "music_name": music_name,
        "broll_segments": broll_segments,
        "timings": timings,
    }
    write_json(cdir / "result.json", result)
    progress(1.0, f"Done in {timings['total_s']}s ({size_mb} MB)!")
    log.info("Rendered %s in %.1fs (%.1f MB, %s, B-roll=%d, music=%s)",
             out_mp4.name, timings["total_s"], size_mb, used_encoder, len(broll_segments), music_name)
    return result
