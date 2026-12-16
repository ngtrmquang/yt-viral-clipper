"""Step 1 – video info + timestamped transcript.

Order of attempts:
  1. youtube-transcript-api (fast, manual or auto captions)
  2. yt-dlp auto-subs (json3)
  3. faster-whisper on the downloaded audio track (slow, always works)
"""
from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

from . import store
from .config import cookies_path
from .utils import ProgressFn, canonical_url, log, noop_progress, read_json, run, write_json

_NOISE = re.compile(r"\[(?:music|applause|laughter|__)\]", re.I)


def _clean(text: str) -> str:
    text = html.unescape(text.replace("\n", " "))
    text = _NOISE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------- info
def get_video_info(video_id: str, force: bool = False) -> dict:
    path = store.video_dir(video_id) / "info.json"
    if not force and (cached := read_json(path)):
        return cached
    import yt_dlp

    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    if cp := cookies_path():
        opts["cookiefile"] = str(cp)
    with yt_dlp.YoutubeDL(opts) as ydl:
        raw = ydl.extract_info(canonical_url(video_id), download=False)
    info = {
        "id": video_id,
        "title": raw.get("title"),
        "channel": raw.get("channel") or raw.get("uploader"),
        "duration": raw.get("duration"),
        "thumbnail": raw.get("thumbnail"),
        "upload_date": raw.get("upload_date"),
        "max_height": max((f.get("height") or 0) for f in raw.get("formats", []) or [{}]),
    }
    write_json(path, info)
    return info


# ---------------------------------------------------------------- transcript
def _via_transcript_api(video_id: str) -> list[dict]:
    from youtube_transcript_api import YouTubeTranscriptApi

    http_client = None
    if cp := cookies_path():
        try:
            import http.cookiejar
            import requests

            cj = http.cookiejar.MozillaCookieJar(str(cp))
            cj.load(ignore_discard=True, ignore_expires=True)
            sess = requests.Session()
            sess.cookies = cj
            http_client = sess
        except Exception as e:  # noqa: BLE001
            log.warning("Could not load cookies for transcript API (%s); continuing without cookies", e)

    api = YouTubeTranscriptApi(http_client=http_client)
    tl = api.list(video_id)
    try:
        tr = tl.find_manually_created_transcript(["en", "en-US", "en-GB"])
    except Exception:
        tr = tl.find_transcript(["en", "en-US", "en-GB"])
    fetched = tr.fetch()
    segs = []
    for s in fetched:
        text = _clean(s.text)
        if text:
            segs.append({"start": round(s.start, 2), "end": round(s.start + s.duration, 2), "text": text})
    return segs


def _via_ytdlp_subs(video_id: str, workdir: Path) -> list[dict]:
    out_tmpl = str(workdir / "subs.%(ext)s")
    cookie_args = ["--cookies", str(cp)] if (cp := cookies_path()) else []
    run([sys.executable, "-m", "yt_dlp", *cookie_args, "--skip-download", "--write-auto-subs", "--write-subs",
         "--sub-langs", "en.*,en", "--sub-format", "json3", "-o", out_tmpl, canonical_url(video_id)])
    files = sorted(workdir.glob("subs*.json3"))
    if not files:
        raise RuntimeError("yt-dlp found no English subtitles.")
    data = json.loads(files[0].read_text(encoding="utf-8"))
    segs = []
    for ev in data.get("events", []):
        if "segs" not in ev:
            continue
        text = _clean("".join(s.get("utf8", "") for s in ev["segs"]))
        if not text:
            continue
        start = ev.get("tStartMs", 0) / 1000
        segs.append({"start": round(start, 2), "end": round(start + ev.get("dDurationMs", 0) / 1000, 2),
                     "text": text})
    return segs


def _fix_overlaps(segs: list[dict]) -> list[dict]:
    segs = sorted(segs, key=lambda s: s["start"])
    for a, b in zip(segs, segs[1:]):
        if a["end"] > b["start"]:
            a["end"] = b["start"]
    return [s for s in segs if s["end"] > s["start"]]


def get_transcript(video_id: str, progress: ProgressFn = noop_progress, force: bool = False) -> list[dict]:
    vdir = store.video_dir(video_id)
    path = vdir / "transcript.json"
    if not force and (cached := read_json(path)):
        return cached

    errors = []
    for name, fn in (("youtube-transcript-api", lambda: _via_transcript_api(video_id)),
                     ("yt-dlp subtitles", lambda: _via_ytdlp_subs(video_id, vdir))):
        try:
            progress(0.1, f"Fetching transcript via {name}…")
            segs = fn()
            if len(segs) > 5:
                segs = _fix_overlaps(segs)
                write_json(path, segs)
                log.info("Transcript: %d segments via %s", len(segs), name)
                return segs
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {e}")
            log.warning("Transcript via %s failed: %s", name, str(e)[:300])

    progress(0.15, "No YouTube captions found – transcribing audio with Whisper…")
    from .asr import transcribe_full_audio
    from .downloader import download_audio

    audio = download_audio(video_id, vdir)
    segs = transcribe_full_audio(audio, progress=progress)
    if not segs:
        raise RuntimeError("Could not retrieve transcript.\n" + "\n".join(errors))
    write_json(path, segs)
    return segs


def transcript_as_prompt(segs: list[dict]) -> str:
    """Compact '[123.4] text' lines; merges tiny auto-caption fragments into ~6 s lines."""
    lines, buf, buf_start = [], [], None
    for s in segs:
        if buf_start is None:
            buf_start = s["start"]
        buf.append(s["text"])
        if s["end"] - buf_start >= 6 or s["text"].endswith((".", "?", "!")):
            lines.append(f"[{buf_start:.1f}] {' '.join(buf)}")
            buf, buf_start = [], None
    if buf:
        lines.append(f"[{buf_start:.1f}] {' '.join(buf)}")
    return "\n".join(lines)
