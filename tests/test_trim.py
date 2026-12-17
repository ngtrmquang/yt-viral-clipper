"""Tests for pipeline.trim and /api/trim endpoint."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from pipeline import trim
from pipeline.utils import media_duration, run, tool


def _make_sample_mp4(path: Path, duration: float = 5.0) -> Path:
    run([
        tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c=black:s=360x640:r=30:d={duration}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k",
        str(path),
    ])
    return path


def test_trim_copy_and_sidecar(tmp_path: Path):
    src = _make_sample_mp4(tmp_path / "sample.mp4", duration=5.0)
    src_txt = src.with_suffix(".txt")
    src_txt.write_text("TITLE:\nTest\n\nSPORT: UFC | DURATION: 5.0s | SIZE: 0.10 MB | SHARPEN: 0.65\n", encoding="utf-8")

    res = trim.trim_video(src, 1.0, 3.2, replace=False, fade_out_s=0.35)
    dst = tmp_path / res["name"]
    assert dst.is_file()
    assert dst.name == "sample_trimmed.mp4"
    assert src.is_file()
    assert 2.0 <= res["duration"] <= 2.4
    assert 2.0 <= media_duration(dst) <= 2.4

    dst_txt = dst.with_suffix(".txt")
    assert dst_txt.is_file()
    txt = dst_txt.read_text(encoding="utf-8")
    assert f"DURATION: {res['duration']:.2f}s" in txt


def test_trim_replace_overwrites_in_place(tmp_path: Path):
    src = _make_sample_mp4(tmp_path / "clip.mp4", duration=4.0)
    res = trim.trim_video(src, 0.5, 2.5, replace=True, fade_out_s=0.0)
    assert res["replaced"] is True
    assert res["name"] == "clip.mp4"
    assert 1.8 <= media_duration(src) <= 2.2


def test_trim_rejects_too_short(tmp_path: Path):
    src = _make_sample_mp4(tmp_path / "short.mp4", duration=3.0)
    with pytest.raises(ValueError):
        trim.trim_video(src, 1.0, 1.2)


def test_api_trim_blocks_path_traversal():
    client = TestClient(app)
    r = client.post("/api/trim", json={"rel_path": "../README.md", "start": 0, "end": 2})
    assert r.status_code == 404
