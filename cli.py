"""Command-line entry point for diagnostics, analysis, and rendering.

Examples:
  .venv/Scripts/python.exe cli.py doctor
  .venv/Scripts/python.exe cli.py analyze "https://www.youtube.com/watch?v=zBhEoGRhM0s"
  .venv/Scripts/python.exe cli.py render "https://www.youtube.com/watch?v=zBhEoGRhM0s" --rank 1
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from pipeline import analyzer, asr, audio, render, store, transcript
from pipeline.config import cookies_path, gemini_api_key, get_settings
from pipeline.utils import fmt_ts, read_json, run, tool, youtube_id


def cmd_doctor(_args: argparse.Namespace) -> int:
    st = get_settings()
    ok_all = True

    def report(ok: bool, name: str, detail: str) -> None:
        nonlocal ok_all
        if not ok:
            ok_all = False
        mark = "[OK]  " if ok else "[FAIL]"
        print(f"{mark} {name:<22} {detail}")

    # 1. ffmpeg / NVENC / libass
    try:
        ff = tool("ffmpeg")
        enc = run([ff, "-hide_banner", "-encoders"]).stdout
        flt = run([ff, "-hide_banner", "-filters"]).stdout
        has_nvenc = "h264_nvenc" in enc
        has_ass = " ass " in flt
        report(True, "ffmpeg", Path(ff).name)
        report(has_nvenc, "h264_nvenc", "available" if has_nvenc else "missing (will use libx264)")
        report(has_ass, "libass (ass filter)", "available" if has_ass else "MISSING")
    except Exception as e:  # noqa: BLE001
        report(False, "ffmpeg", str(e))

    # 2. deno + yt-dlp
    deno = shutil.which("deno")
    report(bool(deno), "deno (JS runtime)", deno or "missing")
    try:
        import yt_dlp
        report(True, "yt-dlp", yt_dlp.version.__version__)
    except Exception as e:  # noqa: BLE001
        report(False, "yt-dlp", str(e))

    # 3. Assets (font + watermark + YuNet)
    font = st.path("fonts_dir") / st.captions["font_file"]
    report(font.is_file(), "font", str(font.name) if font.is_file() else f"missing {font}")
    wm = st.path("watermark")
    report(wm.is_file(), "watermark", str(wm.name) if wm.is_file() else f"missing {wm}")
    yunet = store.models_dir("face") / "face_detection_yunet_2023mar.onnx"
    report(yunet.is_file(), "YuNet face model", "ready" if yunet.is_file() else "will download on first run")
    cp = cookies_path()
    report(True, "YouTube cookies", f"loaded ({cp.name})" if cp else "not set (optional)")

    # 4. CUDA DLLs + CTranslate2 GPU detection
    dlls = asr.add_cuda_dll_dirs()
    try:
        import ctranslate2
        n_cuda = ctranslate2.get_cuda_device_count()
        report(n_cuda > 0, "Whisper CUDA", f"{n_cuda} GPU(s) detected, {len(dlls)} DLL dir(s)")
    except Exception as e:  # noqa: BLE001
        report(False, "Whisper CUDA", str(e))

    # 5. Gemini API key + model reachability
    key = gemini_api_key()
    if not key:
        report(False, "Gemini API", "GEMINI_API_KEY missing in .env")
    else:
        try:
            models = analyzer.list_models()
            want = st.gemini["model"]
            has_want = want in models
            flash_models = [m for m in models if "flash" in m][:5]
            report(
                has_want or bool(models),
                "Gemini API",
                f"key valid ({len(models)} models); target '{want}'={'OK' if has_want else 'NOT FOUND'}; flash={flash_models}",
            )
        except Exception as e:  # noqa: BLE001
            report(False, "Gemini API", f"error: {e}")

    return 0 if ok_all else 1


def cmd_analyze(args: argparse.Namespace) -> int:
    vid = youtube_id(args.url)
    info = transcript.get_video_info(vid, force=args.force)
    print(f"Video: {info.get('title')} ({info.get('channel')}, {fmt_ts(info.get('duration') or 0)})")
    segs = transcript.get_transcript(vid, force=args.force)
    print(f"Transcript: {len(segs)} segments")
    clips = analyzer.suggest_clips(
        vid, segs, info, sport=args.sport, num=args.num, min_s=args.min_s, max_s=args.max_s, force=args.force
    )
    print(f"\nFound {len(clips)} candidate clips:\n")
    for c in clips:
        print(f"  #{c['rank']}  [{fmt_ts(c['start'])} -> {fmt_ts(c['end'])}] ({c['duration']:.1f}s)  score={c['viral_score']}/10")
        print(f"      Title : {c['title']}")
        print(f"      Hook  : {c['hook']}")
        print(f"      Why   : {c['reason']}")
        print(f"      Words : {', '.join(c.get('emphasis_words', []))}\n")
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    vid = youtube_id(args.url)
    cand = None
    if args.rank is not None:
        cached = read_json(store.video_dir(vid) / "candidates.json")
        if not cached or not cached.get("clips"):
            print("No candidates.json found. Run `cli.py analyze <url>` first.", file=sys.stderr)
            return 2
        matches = [c for c in cached["clips"] if c["rank"] == args.rank]
        if not matches:
            print(f"Rank #{args.rank} not found.", file=sys.stderr)
            return 2
        cand = matches[0]
        start, end = float(cand["start"]), float(cand["end"])
    else:
        if args.start is None or args.end is None:
            print("Please pass --rank N or both --start S and --end E.", file=sys.stderr)
            return 2
        start, end = float(args.start), float(args.end)

    opts = render.RenderOptions(
        video_id=vid,
        start=start,
        end=end,
        sport=args.sport,
        title=args.title or (cand["title"] if cand else f"Clip {int(start)}s"),
        description=cand.get("description", "") if cand else "",
        hashtags=cand.get("hashtags", []) if cand else [],
        emphasis_words=cand.get("emphasis_words", []) if cand else [],
        layout_mode=args.layout,
        caption_style=args.style,
        music_enabled=not args.no_music,
        music_dir=args.music_dir,
        broll_enabled=not args.no_broll,
        broll_dir=args.broll_dir,
        sharpen=args.sharpen,
        intro_shake=args.shake,
        watermark=not args.no_watermark,
    )

    def _p(frac: float, msg: str) -> None:
        print(f"  [{int(frac * 100):3d}%] {msg}")

    res = render.render_clip(opts, progress=_p)
    print(f"\nDONE -> {res['output_mp4']}")
    print(f"Meta -> {res['metadata_txt']}")
    print(f"Timings: {res['timings']}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(prog="clipper", description="YT Viral Clipper CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="Check tools, GPU, assets, and Gemini API")

    pa = sub.add_parser("analyze", help="Fetch transcript and ask Gemini for viral clips")
    pa.add_argument("url")
    pa.add_argument("--sport", choices=["ufc", "football"], default="ufc")
    pa.add_argument("--num", type=int, default=None)
    pa.add_argument("--min", dest="min_s", type=float, default=None)
    pa.add_argument("--max", dest="max_s", type=float, default=None)
    pa.add_argument("--force", action="store_true")

    pr = sub.add_parser("render", help="Render a single clip to 9:16 Shorts MP4")
    pr.add_argument("url")
    pr.add_argument("--sport", choices=["ufc", "football"], default="ufc")
    pr.add_argument("--rank", type=int, default=None, help="Rank # from analyze output")
    pr.add_argument("--start", type=float, default=None)
    pr.add_argument("--end", type=float, default=None)
    pr.add_argument("--title", default=None)
    pr.add_argument("--layout", choices=["auto", "face", "blur"], default="auto")
    pr.add_argument("--style", choices=["A", "B"], default=None)
    pr.add_argument("--music-dir", default=None)
    pr.add_argument("--no-music", action="store_true")
    pr.add_argument("--broll-dir", default=None)
    pr.add_argument("--no-broll", action="store_true")
    pr.add_argument("--sharpen", type=float, default=None)
    pr.add_argument("--shake", action="store_true", default=None)
    pr.add_argument("--no-watermark", action="store_true")

    args = p.parse_args()
    return {"doctor": cmd_doctor, "analyze": cmd_analyze, "render": cmd_render}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
