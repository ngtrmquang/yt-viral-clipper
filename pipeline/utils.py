"""Shared helpers: subprocess wrappers for ffmpeg/ffprobe, YouTube id parsing, logging."""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterable

from .config import ROOT, get_settings

log = logging.getLogger("clipper")
if not log.handlers:
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
    log.addHandler(h)
    log.setLevel(logging.INFO)

ProgressFn = Callable[[float, str], None]  # (0..1, message)


def noop_progress(_p: float, _m: str) -> None:  # pragma: no cover
    pass


# ---------------------------------------------------------------- YouTube ids
_YT_PATTERNS = [
    r"(?:v=|/shorts/|youtu\.be/|/embed/|/live/)([A-Za-z0-9_-]{11})",
    r"^([A-Za-z0-9_-]{11})$",
]


def youtube_id(url_or_id: str) -> str:
    s = url_or_id.strip()
    for pat in _YT_PATTERNS:
        m = re.search(pat, s)
        if m:
            return m.group(1)
    raise ValueError(f"Could not extract YouTube video ID from: {url_or_id!r}")


def canonical_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


# ---------------------------------------------------------------- tools
def tool(name: str) -> str:
    cfg = get_settings().tools.get(name, name)
    found = shutil.which(cfg)
    if not found:
        raise FileNotFoundError(f"Tool '{cfg}' not found. Install ffmpeg and add it to PATH, or set it in config/settings.yaml.")
    return found


def run(cmd: list[str], cwd: Path | None = None, check: bool = True, capture: bool = True,
        timeout: float | None = None) -> subprocess.CompletedProcess:
    log.debug("RUN %s", " ".join(map(str, cmd)))
    proc = subprocess.run(
        [str(c) for c in cmd], cwd=cwd, capture_output=capture, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if check and proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-2500:]
        raise RuntimeError(f"Command failed ({proc.returncode}): {Path(str(cmd[0])).name}\n{tail}")
    return proc


def ffprobe_json(path: Path) -> dict:
    out = run([tool("ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path])
    return json.loads(out.stdout)


def media_duration(path: Path) -> float:
    info = ffprobe_json(path)
    try:
        return float(info["format"]["duration"])
    except (KeyError, ValueError):
        for s in info.get("streams", []):
            if s.get("duration"):
                return float(s["duration"])
    return 0.0


def video_stream_info(path: Path) -> dict:
    info = ffprobe_json(path)
    for s in info["streams"]:
        if s.get("codec_type") == "video":
            num, den = (s.get("avg_frame_rate") or s.get("r_frame_rate") or "30/1").split("/")
            fps = float(num) / float(den) if float(den) else 30.0
            return {"width": int(s["width"]), "height": int(s["height"]), "fps": fps}
    raise RuntimeError(f"No video stream found in {path}")


# ---------------------------------------------------------------- misc
def slugify(text: str, max_len: int = 60) -> str:
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE).strip().lower()
    text = re.sub(r"[\s_-]+", "-", text)
    return text[:max_len].strip("-") or "clip"


def fmt_ts(seconds: float) -> str:
    seconds = max(0.0, seconds)
    m, s = divmod(seconds, 60)
    h, m = divmod(int(m), 60)
    return f"{h:d}:{m:02d}:{s:05.2f}" if h else f"{m:d}:{s:05.2f}"


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def rel(path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(path)


def chunks(seq: list, n: int) -> Iterable[list]:
    for i in range(0, len(seq), n):
        yield seq[i:i + n]
