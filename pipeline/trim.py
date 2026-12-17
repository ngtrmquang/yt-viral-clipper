"""Post-render video trimming for finished MP4 files in output/.

Frame-accurate trim using ffmpeg (h264_nvenc -> libx264 fallback) with optional
smooth audio fade-out and sidecar .txt metadata update.
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

from .config import get_settings
from .utils import log, media_duration, rel, run, tool


def _unique_trimmed_path(src: Path) -> Path:
    stem = re.sub(r"_trimmed\d*$", "", src.stem)
    cand = src.with_name(f"{stem}_trimmed{src.suffix}")
    idx = 2
    while cand.exists():
        cand = src.with_name(f"{stem}_trimmed{idx}{src.suffix}")
        idx += 1
    return cand


def _update_sidecar_meta(src_txt: Path, dst_txt: Path, new_dur: float, new_size_mb: float) -> None:
    if not src_txt.is_file():
        return
    text = src_txt.read_text(encoding="utf-8")
    text = re.sub(r"DURATION:\s*[\d.]+s", f"DURATION: {new_dur:.2f}s", text)
    text = re.sub(r"SIZE:\s*[\d.]+\s*MB", f"SIZE: {new_size_mb:.2f} MB", text)
    dst_txt.write_text(text, encoding="utf-8")


def _build_trim_cmd(
    src_mp4: Path,
    tmp_mp4: Path,
    start: float,
    duration: float,
    *,
    encoder: str,
    fade_out_s: float,
) -> list[str]:
    st = get_settings().video
    target_br = str(st.get("target_bitrate", "4500k"))
    max_br = str(st.get("max_bitrate", "6500k"))
    audio_br = str(st.get("audio_bitrate", "128k"))

    cmd = [
        tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{start:.3f}",
        "-i", str(src_mp4),
        "-t", f"{duration:.3f}",
        "-map", "0:v:0",
        "-map", "0:a:0?",
    ]

    if encoder == "h264_nvenc":
        cmd += [
            "-c:v", "h264_nvenc", "-preset", "p6", "-rc", "vbr",
            "-cq", str(st["nvenc_cq"]), "-b:v", target_br, "-maxrate", max_br, "-bufsize", "9000k",
            "-spatial-aq", "1", "-aq-strength", "8",
        ]
    else:
        cmd += [
            "-c:v", "libx264", "-preset", "medium",
            "-crf", str(st["x264_crf"]), "-maxrate", max_br, "-bufsize", "9000k",
        ]

    if fade_out_s > 0.05 and duration > fade_out_s + 0.15:
        fade_start = max(0.0, duration - fade_out_s)
        cmd += ["-af", f"afade=t=out:st={fade_start:.3f}:d={fade_out_s:.3f}"]

    cmd += [
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", audio_br,
        "-movflags", "+faststart",
        str(tmp_mp4),
    ]
    return cmd


def trim_video(
    src_mp4: Path,
    start: float,
    end: float,
    *,
    replace: bool = False,
    fade_out_s: float = 0.35,
) -> dict[str, Any]:
    """Trim an output MP4 to [start, end] seconds.

    Writes to a temp file first so the original is never corrupted on failure.
    """
    src_mp4 = Path(src_mp4).resolve()
    if not src_mp4.is_file():
        raise FileNotFoundError(f"Video not found: {src_mp4}")

    total_dur = media_duration(src_mp4)
    if total_dur <= 0:
        raise RuntimeError("Could not read source video duration.")

    s = max(0.0, float(start))
    e = min(total_dur, float(end))
    if e - s < 0.5:
        raise ValueError("Trimmed clip must be at least 0.5 seconds long.")

    target_dur = round(e - s, 3)
    dst_mp4 = src_mp4 if replace else _unique_trimmed_path(src_mp4)
    tmp_mp4 = dst_mp4.with_name(f".{dst_mp4.stem}.trim_{int(time.time() * 1000)}.mp4")

    enc_pref = get_settings().video.get("encoder", "auto")
    encoders = ["h264_nvenc", "libx264"] if enc_pref == "auto" else [enc_pref]
    used_encoder = encoders[0]
    last_err: Exception | None = None

    t0 = time.perf_counter()
    try:
        for enc in encoders:
            try:
                used_encoder = enc
                cmd = _build_trim_cmd(
                    src_mp4, tmp_mp4, s, target_dur,
                    encoder=enc,
                    fade_out_s=max(0.0, float(fade_out_s)),
                )
                run(cmd)
                last_err = None
                break
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                tmp_mp4.unlink(missing_ok=True)
                log.warning("Trim failed with %s: %s", enc, str(exc)[:300])

        if last_err is not None:
            raise last_err

        os.replace(tmp_mp4, dst_mp4)
    finally:
        tmp_mp4.unlink(missing_ok=True)

    actual_dur = round(media_duration(dst_mp4) or target_dur, 2)
    size_mb = round(dst_mp4.stat().st_size / (1024 * 1024), 2)
    _update_sidecar_meta(src_mp4.with_suffix(".txt"), dst_mp4.with_suffix(".txt"), actual_dur, size_mb)

    elapsed = round(time.perf_counter() - t0, 2)
    log.info(
        "Trimmed %s [%.2fs..%.2fs] -> %s (%.2fs, %.2f MB, %s, %.2fs elapsed)",
        src_mp4.name, s, e, dst_mp4.name, actual_dur, size_mb, used_encoder, elapsed,
    )
    return {
        "name": dst_mp4.name,
        "output_rel": rel(dst_mp4),
        "url": f"/media/{rel(dst_mp4)}",
        "duration": actual_dur,
        "size_mb": size_mb,
        "encoder": used_encoder,
        "replaced": replace,
        "elapsed_s": elapsed,
    }
