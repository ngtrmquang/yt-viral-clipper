"""Step 3 – download only the needed section of the YouTube video with yt-dlp."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from .config import cookies_path, get_settings
from .utils import ProgressFn, canonical_url, log, media_duration, noop_progress

_PCT = re.compile(r"(\d{1,3}(?:\.\d+)?)%")


def _fmt(max_h: int) -> str:
    return (f"bv*[height<={max_h}][vcodec^=avc1]+ba[ext=m4a]/"
            f"bv*[height<={max_h}]+ba/b[height<={max_h}]/b")


def _run_ytdlp(args: list[str], progress: ProgressFn, label: str) -> None:
    cookie_args = ["--cookies", str(cp)] if (cp := cookies_path()) else []
    cmd = [sys.executable, "-m", "yt_dlp", "--newline", "--no-playlist", "--no-part", *cookie_args, *args]
    log.info("yt-dlp %s", " ".join(args[-3:]))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    tail: list[str] = []
    assert proc.stdout
    for line in proc.stdout:
        tail = (tail + [line.rstrip()])[-30:]
        m = _PCT.search(line)
        if m and "[download]" in line:
            progress(min(float(m.group(1)) / 100, 1.0), f"{label} {m.group(1)}%")
    if proc.wait() != 0:
        raise RuntimeError("yt-dlp failed:\n" + "\n".join(tail))


def download_section(video_id: str, start: float, end: float, out_dir: Path,
                     progress: ProgressFn = noop_progress) -> Path:
    """Download [start, end] (seconds) as out_dir/raw.mp4 with frame-accurate cuts."""
    out = out_dir / "raw.mp4"
    if out.exists() and out.stat().st_size > 10_000:
        return out
    max_h = int(get_settings().clip["max_source_height"])
    for f in out_dir.glob("raw.*"):
        f.unlink(missing_ok=True)
    section = f"*{max(0.0, start):.2f}-{end:.2f}"
    base = ["-f", _fmt(max_h), "--merge-output-format", "mp4", "--download-sections", section,
            "--force-keyframes-at-cuts", "-o", str(out_dir / "raw.%(ext)s")]
    try:
        # re-encode the cut on the GPU (compact & crisp); fall back to yt-dlp defaults
        _run_ytdlp([*base, "--downloader-args",
                    "ffmpeg_o:-c:v h264_nvenc -preset p5 -rc vbr -cq 23 -maxrate 8000k -bufsize 12000k -c:a aac -b:a 128k",
                    canonical_url(video_id)], progress, "Downloading clip")
    except RuntimeError as e:
        log.warning("NVENC section download failed, retrying with defaults: %s", str(e)[-300:])
        for f in out_dir.glob("raw.*"):
            f.unlink(missing_ok=True)
        _run_ytdlp([*base, canonical_url(video_id)], progress, "Downloading clip")
    if not out.exists():
        cands = sorted(out_dir.glob("raw.*"))
        if not cands:
            raise RuntimeError("yt-dlp did not produce a video file.")
        cands[0].rename(out)
    log.info("Downloaded section %.1fs -> %s (%.1fs)", end - start, out.name, media_duration(out))
    return out


def download_audio(video_id: str, out_dir: Path, progress: ProgressFn = noop_progress) -> Path:
    """Full audio track (used only when no captions exist)."""
    existing = sorted(out_dir.glob("audio_full.*"))
    if existing:
        return existing[0]
    _run_ytdlp(["-f", "ba[ext=m4a]/ba", "-o", str(out_dir / "audio_full.%(ext)s"), canonical_url(video_id)],
               progress, "Downloading audio")
    found = sorted(out_dir.glob("audio_full.*"))
    if not found:
        raise RuntimeError("Could not download audio track.")
    return found[0]
