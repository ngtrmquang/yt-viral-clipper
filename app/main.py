"""FastAPI local web server for QuickSport11 Studio."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from pipeline import analyzer, audio, broll, render, transcript, trim
from pipeline.config import (
    ROOT,
    cookies_status,
    gemini_api_key,
    get_settings,
    save_gemini_api_key,
    save_local,
)
from pipeline.utils import read_json, rel, youtube_id

from .jobs import JobManager

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="QuickSport11 Studio")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
jobs = JobManager()


# ---------------------------------------------------------------- request schemas
class AnalyzeReq(BaseModel):
    url: str
    sport: str = "ufc"
    min_s: float = 18.0
    max_s: float = 32.0
    num: int = 8
    force: bool = False


class ClipSpec(BaseModel):
    start: float
    end: float
    title: str = "Sports Clip"
    description: str = ""
    hashtags: list[str] = []
    emphasis_words: list[str] = []


class RenderSettingsMix(BaseModel):
    sport: str = "ufc"
    music_enabled: bool = True
    music_dir: str = ""
    music_volume_db: float = -17.0
    broll_enabled: bool = True
    broll_dir: str = ""
    sharpen: float = 0.65
    layout_mode: str = "auto"
    caption_style: str = "A"
    transition_zoom: bool = False
    camera_switch: bool = False
    punch_zoom: bool = False
    intro_shake: bool = False
    watermark: bool = True
    watermark_position: str = "top-right"


class RenderReq(RenderSettingsMix):
    video_id: str
    clips: list[ClipSpec]


class AutopilotReq(RenderSettingsMix):
    url: str
    count: int = 1
    min_s: float = 18.0
    max_s: float = 32.0
    force: bool = False


class FolderReq(BaseModel):
    path: str
    target: str = "music"  # music | broll


class PickFolderReq(BaseModel):
    target: str = "music"  # music | broll


class ApiKeyReq(BaseModel):
    api_key: str


class CookiesPathReq(BaseModel):
    path: str


class RevealReq(BaseModel):
    rel_path: str


class TrimReq(BaseModel):
    rel_path: str
    start: float
    end: float
    replace: bool = False
    fade_out_s: float = 0.35


def _persist_ui_paths(music_dir: str, broll_dir: str, sport: str) -> None:
    patch: dict[str, Any] = {"defaults": {"sport": sport}}
    paths_patch: dict[str, str] = {}
    if music_dir:
        paths_patch["music_dir"] = music_dir
    if broll_dir:
        paths_patch["broll_dir"] = broll_dir
    if paths_patch:
        patch["paths"] = paths_patch
    save_local(patch)


def _raw_cache_mb() -> float:
    data_dir = get_settings().path("data_dir") / "videos"
    if not data_dir.exists():
        return 0.0
    total = sum(f.stat().st_size for f in data_dir.rglob("raw.*") if f.is_file())
    total += sum(f.stat().st_size for f in data_dir.rglob("audio.m4a") if f.is_file())
    return round(total / (1024 * 1024), 2)


# ---------------------------------------------------------------- pages & config
@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css_v = int((STATIC_DIR / "app.css").stat().st_mtime)
    js_v = int((STATIC_DIR / "app.js").stat().st_mtime)
    html = html.replace('href="/static/app.css"', f'href="/static/app.css?v={css_v}"')
    html = html.replace('src="/static/app.js"', f'src="/static/app.js?v={js_v}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/api/config")
def api_config() -> dict[str, Any]:
    st = get_settings()
    mdir = st.paths.get("music_dir") or ""
    bdir = st.paths.get("broll_dir") or ""
    tracks = audio.list_music_tracks(mdir) if mdir else []
    key = gemini_api_key()
    key_hint = f"••••{key[-4:]}" if key and len(key) >= 4 else ("Configured" if key else "")
    return {
        "sport": st.defaults.get("sport", "ufc"),
        "autopilot_clips": st.defaults.get("autopilot_clips", 1),
        "gemini_key_set": bool(key),
        "gemini_key_hint": key_hint,
        "cookies": cookies_status(),
        "music_dir": mdir,
        "music_count": len(tracks),
        "music_sample": [t.name for t in tracks[:8]],
        "broll_dir": bdir,
        "broll_summary": {
            "ufc": broll.library_summary(bdir, "ufc"),
            "football": broll.library_summary(bdir, "football"),
        },
        "video": {"sharpen": st.video.get("sharpen", 0.65)},
        "clip": st.clip,
        "broll": st.broll,
        "captions": st.captions,
        "effects": st.effects,
        "watermark": st.watermark,
        "audio": {
            "enabled": st.audio.get("enabled", True),
            "music_volume_db": st.audio["music_volume_db"],
        },
        "gemini_model": st.gemini["model"],
        "cache_mb": _raw_cache_mb(),
    }


@app.post("/api/api-key")
def api_set_api_key(req: ApiKeyReq) -> dict[str, Any]:
    save_gemini_api_key(req.api_key)
    return api_config()


@app.post("/api/cookies-path")
def api_set_cookies_path(req: CookiesPathReq) -> dict[str, Any]:
    path = req.path.strip()
    if path:
        p = Path(path)
        if not p.is_absolute():
            p = ROOT / p
        if not p.is_file():
            raise HTTPException(400, f"Cookies file not found: {path}")
    save_local({"paths": {"cookies_file": path}})
    return api_config()


@app.post("/api/pick-cookies")
def api_pick_cookies() -> dict[str, Any]:
    def _pick() -> str:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        file_path = filedialog.askopenfilename(
            title="Select YouTube cookies.txt",
            filetypes=[("Netscape Cookies (*.txt)", "*.txt"), ("All Files", "*.*")],
        )
        root.destroy()
        return file_path or ""

    try:
        chosen = _pick()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Could not open file picker: {e}") from e
    if chosen:
        save_local({"paths": {"cookies_file": chosen}})
    return {"chosen": chosen, "config": api_config()}


@app.post("/api/folder")
def api_set_folder(req: FolderReq) -> dict[str, Any]:
    path = req.path.strip()
    if path and not Path(path).is_dir():
        raise HTTPException(400, f"Folder not found: {path}")
    key = "broll_dir" if req.target == "broll" else "music_dir"
    save_local({"paths": {key: path}})
    return api_config()


@app.post("/api/pick-folder")
def api_pick_folder(req: PickFolderReq | None = None) -> dict[str, Any]:
    target = (req.target if req else "music") or "music"
    title = "Select B-roll Library Folder" if target == "broll" else "Select Background Music Folder"

    def _pick() -> str:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        folder = filedialog.askdirectory(title=title)
        root.destroy()
        return folder or ""

    try:
        chosen = _pick()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Could not open folder picker: {e}") from e
    if chosen:
        key = "broll_dir" if target == "broll" else "music_dir"
        save_local({"paths": {key: chosen}})
    return {"chosen": chosen, "config": api_config()}


@app.post("/api/cache/clean")
def api_clean_cache() -> dict[str, Any]:
    """Delete heavy raw downloaded clips while keeping transcripts, AI suggestions & rendered Shorts."""
    data_dir = get_settings().path("data_dir") / "videos"
    freed = 0
    removed = 0
    if data_dir.exists():
        for pat in ("raw.*", "audio.m4a", "audio_full.*"):
            for f in data_dir.rglob(pat):
                if f.is_file():
                    freed += f.stat().st_size
                    f.unlink(missing_ok=True)
                    removed += 1
    return {"removed": removed, "freed_mb": round(freed / (1024 * 1024), 2), "cache_mb": _raw_cache_mb()}


# ---------------------------------------------------------------- 1-click autopilot
@app.post("/api/autopilot")
def api_autopilot(req: AutopilotReq) -> dict:
    """One-click flow: paste YouTube URL -> analyze -> auto-render top N Shorts."""
    try:
        vid = youtube_id(req.url)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    count = max(1, min(3, int(req.count)))
    _persist_ui_paths(req.music_dir, req.broll_dir, req.sport)

    def _task(progress):
        progress(0.03, "1/4 Fetching video info & transcript…")
        info = transcript.get_video_info(vid, force=req.force)
        segs = transcript.get_transcript(
            vid, progress=lambda p, m: progress(0.04 + p * 0.14, f"1/4 {m}"), force=req.force
        )
        progress(0.20, f"2/4 AI selecting top viral {req.sport.upper()} moments…")
        clips = analyzer.suggest_clips(
            vid, segs, info, sport=req.sport, min_s=req.min_s, max_s=req.max_s,
            progress=lambda p, m: progress(0.20 + p * 0.16, f"2/4 {m}"), force=req.force,
        )
        if not clips:
            raise RuntimeError("No high-potential viral moments found in this video.")

        chosen = clips[:count]
        outputs = []
        base_p = 0.38
        span = (1.0 - base_p) / len(chosen)
        for idx, c in enumerate(chosen):
            prefix = f"3/4 Short {idx + 1}/{len(chosen)}:"
            opts = render.RenderOptions(
                video_id=vid,
                start=float(c["start"]),
                end=float(c["end"]),
                sport=req.sport,
                title=c["title"],
                description=c.get("description", ""),
                hashtags=c.get("hashtags", []),
                emphasis_words=c.get("emphasis_words", []),
                layout_mode=req.layout_mode,
                caption_style=req.caption_style,
                music_enabled=req.music_enabled,
                music_dir=req.music_dir or None,
                music_volume_db=req.music_volume_db,
                broll_enabled=req.broll_enabled,
                broll_dir=req.broll_dir or None,
                sharpen=req.sharpen,
                transition_zoom=req.transition_zoom,
                camera_switch=req.camera_switch,
                punch_zoom=req.punch_zoom,
                intro_shake=req.intro_shake,
                watermark=req.watermark,
                watermark_position=req.watermark_position,
            )
            res = render.render_clip(
                opts, progress=lambda p, m, i=idx: progress(base_p + (i + p) * span, f"{prefix} {m}")
            )
            outputs.append(res)

        return {"video_id": vid, "sport": req.sport, "info": info, "clips": clips, "outputs": outputs}

    label = f"Generate {count} {req.sport.upper()} Short(s) — {vid}"
    return jobs.submit("autopilot", label, _task)


# ---------------------------------------------------------------- manual analyze & render
@app.post("/api/analyze")
def api_analyze(req: AnalyzeReq) -> dict:
    try:
        vid = youtube_id(req.url)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    save_local({"defaults": {"sport": req.sport}})

    def _task(progress):
        progress(0.05, "Fetching YouTube video metadata…")
        info = transcript.get_video_info(vid, force=req.force)
        segs = transcript.get_transcript(vid, progress=lambda p, m: progress(0.1 + p * 0.35, m), force=req.force)
        clips = analyzer.suggest_clips(
            vid, segs, info, sport=req.sport, num=req.num, min_s=req.min_s, max_s=req.max_s,
            progress=lambda p, m: progress(0.5 + p * 0.45, m), force=req.force,
        )
        return {"video_id": vid, "sport": req.sport, "info": info, "segments_count": len(segs), "clips": clips}

    return jobs.submit("analyze", f"Analyze {vid} ({req.sport.upper()})", _task)


@app.post("/api/render")
def api_render(req: RenderReq) -> dict:
    if not req.clips:
        raise HTTPException(400, "No clips selected to render.")
    _persist_ui_paths(req.music_dir, req.broll_dir, req.sport)

    submitted = []
    for c in req.clips:
        opts = render.RenderOptions(
            video_id=req.video_id,
            start=c.start,
            end=c.end,
            sport=req.sport,
            title=c.title,
            description=c.description,
            hashtags=c.hashtags,
            emphasis_words=c.emphasis_words,
            layout_mode=req.layout_mode,
            caption_style=req.caption_style,
            music_enabled=req.music_enabled,
            music_dir=req.music_dir or None,
            music_volume_db=req.music_volume_db,
            broll_enabled=req.broll_enabled,
            broll_dir=req.broll_dir or None,
            sharpen=req.sharpen,
            transition_zoom=req.transition_zoom,
            camera_switch=req.camera_switch,
            punch_zoom=req.punch_zoom,
            intro_shake=req.intro_shake,
            watermark=req.watermark,
            watermark_position=req.watermark_position,
        )
        job = jobs.submit("render", f"Render ({req.sport.upper()}): {c.title[:44]}",
                          lambda p, o=opts: render.render_clip(o, progress=p))
        submitted.append(job)
    return {"jobs": submitted}


# ---------------------------------------------------------------- jobs & SSE
@app.get("/api/jobs")
def api_jobs() -> list[dict]:
    return jobs.list_recent(25)


@app.get("/api/jobs/{job_id}")
def api_job(job_id: str) -> dict:
    j = jobs.get(job_id)
    if not j:
        raise HTTPException(404, "Job not found")
    return j


@app.get("/api/jobs/{job_id}/events")
async def api_job_events(job_id: str) -> StreamingResponse:
    j = jobs.get(job_id)
    if not j:
        raise HTTPException(404, "Job not found")

    async def gen():
        q = jobs.subscribe(job_id)
        try:
            cur = jobs.get(job_id)
            yield f"data: {json.dumps(cur, ensure_ascii=False)}\n\n"
            if cur and cur["status"] in ("done", "error"):
                return
            while True:
                try:
                    snap = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield f"data: {json.dumps(snap, ensure_ascii=False)}\n\n"
                    if snap["status"] in ("done", "error"):
                        return
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            jobs.unsubscribe(job_id, q)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


# ---------------------------------------------------------------- outputs & history
@app.get("/api/outputs")
def api_outputs() -> list[dict]:
    out_root = get_settings().path("output_dir")
    if not out_root.exists():
        return []
    mp4s = sorted(out_root.rglob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)[:40]
    items = []
    for p in mp4s:
        meta_path = p.with_suffix(".txt")
        meta = meta_path.read_text(encoding="utf-8") if meta_path.exists() else ""
        items.append({
            "name": p.name,
            "rel_path": rel(p),
            "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
            "mtime": p.stat().st_mtime,
            "url": f"/media/{rel(p)}",
            "meta_text": meta,
        })
    return items


@app.get("/api/history")
def api_history() -> list[dict]:
    vroot = get_settings().path("data_dir") / "videos"
    if not vroot.exists():
        return []
    out = []
    for d in sorted(vroot.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)[:15]:
        info = read_json(d / "info.json")
        cands = read_json(d / "candidates.json")
        if info:
            key = (cands or {}).get("key", "")
            parts = key.split("|")
            sport = next((p for p in parts if p in ("ufc", "football")), "ufc")
            out.append({
                "video_id": d.name,
                "sport": sport,
                "info": info,
                "clips": (cands or {}).get("clips", []),
            })
    return out


@app.get("/media/{file_path:path}")
def serve_media(file_path: str) -> FileResponse:
    target = (ROOT / file_path).resolve()
    out_root = get_settings().path("output_dir").resolve()
    if not str(target).startswith(str(out_root)) or not target.is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(target, media_type="video/mp4", filename=target.name)


@app.post("/api/reveal")
def api_reveal(req: RevealReq) -> dict:
    target = (ROOT / req.rel_path).resolve()
    out_root = get_settings().path("output_dir").resolve()
    if not target.is_relative_to(out_root) or not target.exists():
        raise HTTPException(404, "File not found")
    if os.name == "nt":
        subprocess.Popen(["explorer", "/select,", str(target)])
    return {"ok": True}


@app.post("/api/trim")
def api_trim(req: TrimReq) -> dict[str, Any]:
    target = (ROOT / req.rel_path).resolve()
    out_root = get_settings().path("output_dir").resolve()
    if not target.is_relative_to(out_root) or not target.is_file() or target.suffix.lower() != ".mp4":
        raise HTTPException(404, "Video file not found")
    try:
        return trim.trim_video(
            target,
            req.start,
            req.end,
            replace=req.replace,
            fade_out_s=req.fade_out_s,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Trim failed: {e}") from e
