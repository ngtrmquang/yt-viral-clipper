"""On-disk layout (organised cache + outputs).

data/
  videos/<video_id>/
    info.json            title, channel, duration
    transcript.json      [{start, end, text}]
    candidates.json      Gemini suggestions
    clips/<clip_id>/     raw.mp4, words.json, plan.json, subs.ass, render.log
output/
  <YYYY-MM-DD>/<slug>__<video_id>_<start>.mp4 (+ .txt with title/description/hashtags)
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from .config import get_settings
from .utils import slugify


def video_dir(video_id: str) -> Path:
    d = get_settings().path("data_dir") / "videos" / video_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def clip_id(start: float, end: float) -> str:
    return f"{int(round(start * 10)):06d}-{int(round(end * 10)):06d}"


def clip_dir(video_id: str, start: float, end: float) -> Path:
    d = video_dir(video_id) / "clips" / clip_id(start, end)
    d.mkdir(parents=True, exist_ok=True)
    return d


def output_path(video_id: str, start: float, title: str) -> Path:
    d = get_settings().path("output_dir") / date.today().isoformat()
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{slugify(title, 50)}__{video_id}_{int(start)}s.mp4"


def models_dir(sub: str = "") -> Path:
    d = get_settings().path("models_dir") / sub
    d.mkdir(parents=True, exist_ok=True)
    return d
