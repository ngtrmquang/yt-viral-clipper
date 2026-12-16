"""Step 8 – background music selection, sidechain ducking under speech, and -14 LUFS loudness."""
from __future__ import annotations

import random
from pathlib import Path

from .config import get_settings
from .utils import log, media_duration, run, tool


def list_music_tracks(music_dir: str | Path | None) -> list[Path]:
    if not music_dir:
        return []
    p = Path(music_dir)
    try:
        if not p.is_dir():
            return []
        exts = {e.lower() for e in get_settings().audio["extensions"]}
        tracks = [f for f in p.rglob("*") if f.is_file() and f.suffix.lower() in exts]
        return sorted(tracks)
    except OSError:
        return []


def pick_music_track(music_dir: str | Path | None, seed: int | None = None) -> Path | None:
    tracks = list_music_tracks(music_dir)
    if not tracks:
        return None
    rng = random.Random(seed)
    return rng.choice(tracks)


def mix_audio(
    raw_video: Path,
    t0: float,
    t1: float,
    out_m4a: Path,
    *,
    music_dir: str | Path | None = None,
    music_track: Path | None = None,
    music_volume_db: float | None = None,
) -> dict:
    """Produce final mixed audio (AAC 48kHz) normalized to -14 LUFS, optionally with ducked BGM."""
    cfg = get_settings().audio
    dur = max(0.5, t1 - t0)
    lufs = float(cfg["loudness_lufs"])
    vol_db = float(cfg["music_volume_db"] if music_volume_db is None else music_volume_db)

    track = music_track or pick_music_track(music_dir)
    out_m4a.parent.mkdir(parents=True, exist_ok=True)

    audio_br = str(get_settings().video.get("audio_bitrate", "128k"))

    if track is None or not Path(track).is_file():
        # Voice only -> trim, clean highpass, loudness normalize
        af = f"highpass=f=70,loudnorm=I={lufs}:TP=-1.0:LRA=11"
        run([
            tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{t0:.3f}", "-t", f"{dur:.3f}", "-i", raw_video,
            "-vn", "-af", af, "-ar", "48000", "-ac", "2", "-c:a", "aac", "-b:a", audio_br,
            out_m4a,
        ])
        return {"music_track": None, "music_offset": 0.0}

    track = Path(track)
    track_dur = media_duration(track)
    # Pick a random starting point inside the middle 75% of the track if it's long enough
    if track_dur > dur + 15.0:
        max_off = max(5.0, track_dur - dur - 5.0)
        music_offset = round(random.uniform(5.0, min(max_off, track_dur * 0.65)), 2)
    else:
        music_offset = 0.0

    fade_in = min(float(cfg["fade_in"]), dur * 0.25)
    fade_out = min(float(cfg["fade_out"]), dur * 0.3)
    fade_out_start = max(0.0, dur - fade_out)

    thresh = float(cfg["duck_threshold"])
    ratio = float(cfg["duck_ratio"])
    attack = float(cfg["duck_attack_ms"])
    release = float(cfg["duck_release_ms"])

    # [0:a] = voice, [1:a] = looped/trimmed music
    # Split voice into main voice + sidechain key, duck music under voice, mix, then loudnorm
    filt = (
        f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,highpass=f=70,asplit=2[vmain][vkey];"
        f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,"
        f"atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,"
        f"volume={vol_db}dB,"
        f"afade=t=in:st=0:d={fade_in:.2f},"
        f"afade=t=out:st={fade_out_start:.2f}:d={fade_out:.2f}[bgm];"
        f"[bgm][vkey]sidechaincompress=threshold={thresh}:ratio={ratio}:attack={attack}:release={release}:makeup=1[ducked];"
        f"[vmain][ducked]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
        f"loudnorm=I={lufs}:TP=-1.0:LRA=11[aout]"
    )

    run([
        tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{t0:.3f}", "-t", f"{dur:.3f}", "-i", raw_video,
        "-stream_loop", "-1", "-ss", f"{music_offset:.2f}", "-i", track,
        "-filter_complex", filt,
        "-map", "[aout]", "-ar", "48000", "-ac", "2", "-c:a", "aac", "-b:a", audio_br,
        out_m4a,
    ])
    log.info("Mixed BGM %s (offset %.1fs, %+.0fdB ducked)", track.name, music_offset, vol_db)
    return {"music_track": str(track), "music_offset": music_offset}
