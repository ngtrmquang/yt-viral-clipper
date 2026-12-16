"""Step 4 – word-level timestamps with faster-whisper.

Whisper runs in a *child process* (python -m pipeline.asr ...):
  * a missing CUDA/cuDNN DLL can hard-crash the interpreter -> we just retry on CPU
  * VRAM (4 GB on a GTX 1650) is fully released after every job
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from .config import ROOT, get_settings
from .utils import ProgressFn, log, noop_progress, tool


def _decode_audio_16k(media: str) -> "np.ndarray":
    """Decode any media file to 16 kHz mono float32 numpy array via ffmpeg (bypasses PyAV)."""
    import numpy as np

    proc = subprocess.run(
        [tool("ffmpeg"), "-v", "error", "-i", media, "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1"],
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg audio decode failed: {proc.stderr.decode('utf-8', errors='replace')[-500:]}")
    return np.frombuffer(proc.stdout, dtype=np.float32)


# ---------------------------------------------------------------- CUDA DLLs (Windows pip wheels)
def add_cuda_dll_dirs() -> list[str]:
    added = []
    if os.name != "nt":
        return added
    import site

    roots = [Path(p) for p in site.getsitepackages()] + [Path(sys.prefix) / "Lib" / "site-packages"]
    for root in roots:
        for sub in ("nvidia/cublas/bin", "nvidia/cudnn/bin", "nvidia/cuda_runtime/bin"):
            d = root / sub
            if d.is_dir() and str(d) not in added:
                os.add_dll_directory(str(d))
                os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")
                added.append(str(d))
    return added


def _load_model(device: str):
    add_cuda_dll_dirs()
    from faster_whisper import WhisperModel

    st = get_settings()
    ctype = st.asr["compute_type_cuda"] if device == "cuda" else st.asr["compute_type_cpu"]
    root = st.path("models_dir") / "whisper"
    root.mkdir(parents=True, exist_ok=True)
    return WhisperModel(st.asr["model"], device=device, compute_type=ctype, download_root=str(root),
                        cpu_threads=max(2, (os.cpu_count() or 4) - 1))


# ---------------------------------------------------------------- child-process entry points
def _worker(mode: str, media: str, out: str, device: str, prompt: str = "") -> None:
    model = _load_model(device)
    audio_f32 = _decode_audio_16k(media)
    if mode == "words":
        segments, _ = model.transcribe(audio_f32, language="en", word_timestamps=True, beam_size=5,
                                       vad_filter=False, condition_on_previous_text=False,
                                       initial_prompt=prompt or None)
        words = []
        for seg in segments:
            for w in seg.words or []:
                words.append({"w": w.word.strip(), "s": round(w.start, 3), "e": round(w.end, 3),
                              "p": round(w.probability, 3)})
        Path(out).write_text(json.dumps({"device": device, "words": words}), encoding="utf-8")
    else:  # full transcript fallback
        segments, info = model.transcribe(audio_f32, language="en", vad_filter=True, beam_size=1)
        segs = []
        for seg in segments:
            segs.append({"start": round(seg.start, 2), "end": round(seg.end, 2), "text": seg.text.strip()})
            print(f"PROGRESS {seg.end / max(info.duration, 1):.3f}", flush=True)
        Path(out).write_text(json.dumps({"device": device, "segments": segs}), encoding="utf-8")


def _spawn(mode: str, media: Path, out: Path, progress: ProgressFn, prompt: str = "") -> dict:
    cfg = get_settings().asr["device"]
    devices = ["cuda", "cpu"] if cfg == "auto" else [cfg]
    # Ignore any stale user HuggingFace token when fetching public Whisper models
    env = dict(os.environ)
    env["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    env.pop("HF_TOKEN", None)
    env.pop("HUGGING_FACE_HUB_TOKEN", None)
    last_err = ""
    for dev in devices:
        cmd = [sys.executable, "-m", "pipeline.asr", mode, str(media), str(out), dev, prompt]
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace",
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        tail: list[str] = []
        assert proc.stdout
        for line in proc.stdout:
            if line.startswith("PROGRESS "):
                progress(float(line.split()[1]), f"Whisper ({dev}) {float(line.split()[1]) * 100:.0f}%")
            else:
                tail = (tail + [line.rstrip()])[-15:]
        if proc.wait() == 0 and out.exists():
            data = json.loads(out.read_text(encoding="utf-8"))
            log.info("Whisper done on %s", dev)
            return data
        last_err = "\n".join(tail)
        log.warning("Whisper on %s failed (exit %s): %s", dev, proc.returncode, last_err[-500:])
    raise RuntimeError("Whisper failed:\n" + last_err)


def transcribe_words(media: Path, out_json: Path, progress: ProgressFn = noop_progress,
                     prompt: str = "") -> list[dict]:
    if out_json.exists():
        return json.loads(out_json.read_text(encoding="utf-8"))["words"]
    progress(0.0, "Transcribing word timestamps with Whisper…")
    return _spawn("words", media, out_json, progress, prompt=prompt)["words"]


def transcribe_full_audio(media: Path, progress: ProgressFn = noop_progress) -> list[dict]:
    out = media.with_suffix(".whisper.json")
    return _spawn("full", media, out, progress)["segments"]


if __name__ == "__main__":
    _worker(*sys.argv[1:6])
