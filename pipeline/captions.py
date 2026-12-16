"""Step 7 – QuickSport11 Style A (and optional Style B) dynamic ASS captions.

Style A (matches the 1.6M-view Khabib clip & 38K Dana clip):
  * Bebas Neue, ALL CAPS, bold white with thick black outline
  * Positioned at lower-third (~y=74%), horizontally centered, 1-2 lines (2-5 words)
  * Word-by-word opacity/color reveal: spoken words are bright white, upcoming words
    in the same phrase are dimmed grey, with a crisp subtle pop when a new phrase enters.
"""
from __future__ import annotations

import re
from pathlib import Path

from .config import get_settings

# Word-boundary profanity matcher (keeps normal words like "classic", "massive", "pass" intact)
_PROFANITY_RE = re.compile(
    r"\b("
    r"motherfuck\w*|fuck\w*|bullshit\w*|shitt?\w*|bitch\w*|asshole\w*|dumbass\w*|"
    r"cunt\w*|dick(?:s|head\w*)?|puss(?:y|ies)|cock(?:s|sucker\w*)?|"
    r"bastard\w*|whore\w*|slut\w*|nigg\w*|fagg?ot\w*|retard\w*"
    r")\b",
    re.IGNORECASE,
)


def censor_text(text: str) -> str:
    """Replace profanity with first letter + asterisks (e.g. 'fuck.' -> 'f***.')."""
    def _mask(m: re.Match) -> str:
        word = m.group(0)
        return word[0] + "*" * (len(word) - 1)

    return _PROFANITY_RE.sub(_mask, text)


def _rgb_to_ass_bgr(hex_rgb: str) -> str:
    h = hex_rgb.lstrip("#").upper()
    if len(h) != 6:
        return "FFFFFF"
    return f"{h[4:6]}{h[2:4]}{h[0:2]}"


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    cs_total = int(round(seconds * 100))
    cs = cs_total % 100
    s_total = cs_total // 100
    s = s_total % 60
    m_total = s_total // 60
    m = m_total % 60
    h = m_total // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass(text: str) -> str:
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")


def group_words(
    words: list[dict],
    *,
    max_words: int = 5,
    max_chars: int = 30,
    pause_split: float = 0.45,
) -> list[list[dict]]:
    """Group Whisper words into punchy 2-5 word caption phrases."""
    chunks: list[list[dict]] = []
    cur: list[dict] = []

    for w in words:
        token = w["w"].strip()
        if not token:
            continue
        if cur:
            gap = w["s"] - cur[-1]["e"]
            cur_len = sum(len(x["w"].strip()) for x in cur) + len(cur) + len(token)
            prev_end = cur[-1]["w"].strip().rstrip('"\')]')
            should_split = (
                len(cur) >= max_words
                or cur_len > max_chars
                or gap >= pause_split
                or prev_end.endswith((".", "?", "!", ",", ";", ":"))
            )
            if should_split:
                chunks.append(cur)
                cur = []
        cur.append(w)

    if cur:
        chunks.append(cur)

    # Avoid awkward orphan 1-word trailing chunks if they can merge cleanly
    merged: list[list[dict]] = []
    for ch in chunks:
        if (
            merged
            and len(ch) == 1
            and len(merged[-1]) < max_words
            and (ch[0]["s"] - merged[-1][-1]["e"]) < pause_split
            and not merged[-1][-1]["w"].strip().endswith((".", "?", "!"))
        ):
            merged[-1].extend(ch)
        else:
            merged.append(ch)
    return merged


def _wrap_indices(tokens: list[str], max_chars_per_line: int) -> int | None:
    """Return index where a \\N line break should be inserted (None if single line fits)."""
    full = " ".join(tokens)
    if len(tokens) <= 1 or len(full) <= max_chars_per_line:
        return None
    # Pick split that balances both lines best
    best_i, best_score = 1, float("inf")
    for i in range(1, len(tokens)):
        l1 = len(" ".join(tokens[:i]))
        l2 = len(" ".join(tokens[i:]))
        score = max(l1, l2) + abs(l1 - l2) * 0.35
        if score < best_score:
            best_score = score
            best_i = i
    return best_i


def build_ass(
    words: list[dict],
    *,
    width: int = 1080,
    height: int = 1920,
    style_override: str | None = None,
) -> str:
    cfg = dict(get_settings().captions)
    style = (style_override or cfg.get("style") or "A").upper()

    font_name = cfg["font_name"]
    font_size = int(cfg["font_size"])
    outline = int(cfg["outline"])
    shadow = int(cfg["shadow"])
    spoken_bgr = _rgb_to_ass_bgr(cfg["spoken_color"])
    upcoming_bgr = _rgb_to_ass_bgr(cfg["upcoming_color"])
    pos_y = int(round(height * float(cfg["position_y"])))
    max_words = int(cfg["max_words"])
    max_chars_line = int(cfg["max_chars_per_line"])
    pause_split = float(cfg["pause_split_seconds"])
    uppercase = bool(cfg["uppercase"])
    pop = bool(cfg["pop"])
    censor = bool(cfg.get("censor_profanity", True))

    if style == "B":
        # Minimalist 1-3 word lowercase style (Feb 2026 channel template)
        uppercase = False
        max_words = 3
        max_chars_line = 18
        font_size = int(round(font_size * 0.72))
        outline = 3
        shadow = 4
        pos_y = int(round(height * 0.65))

    margin_v = max(40, height - pos_y)

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{font_size},&H00{spoken_bgr},&H00{upcoming_bgr},&H00000000,&H96000000,-1,0,0,0,100,100,1.5,0,1,{outline},{shadow},2,60,60,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    if not words:
        return header

    chunks = group_words(
        words,
        max_words=max_words,
        max_chars=max_chars_line * 2,
        pause_split=pause_split,
    )

    lines: list[str] = []
    for ci, ch in enumerate(chunks):
        raw_tokens = [w["w"].strip() for w in ch]
        if censor:
            raw_tokens = [censor_text(t) for t in raw_tokens]
        display_tokens = [t.upper() if uppercase else t for t in raw_tokens]
        split_at = _wrap_indices(display_tokens, max_chars_line)

        chunk_start = float(ch[0]["s"])
        chunk_end = float(ch[-1]["e"])
        if ci + 1 < len(chunks):
            next_start = float(chunks[ci + 1][0]["s"])
            chunk_end = min(next_start, chunk_end + 0.18)
        else:
            chunk_end = chunk_end + 0.25

        if style == "B":
            parts = []
            for idx, tok in enumerate(display_tokens):
                if split_at is not None and idx == split_at:
                    parts.append(r"\N")
                elif idx > 0:
                    parts.append(" ")
                parts.append(_escape_ass(tok))
            prefix = r"{\fscx92\fscy92\t(0,70,\fscx100\fscy100)}" if pop else ""
            lines.append(f"Dialogue: 0,{_ass_time(chunk_start)},{_ass_time(chunk_end)},Default,,0,0,0,,{prefix}{''.join(parts)}")
            continue

        # Style A: emit one Dialogue slice per word step so spoken words turn crisp white
        # and upcoming words stay dimmed grey (&H55<upcoming_bgr> alpha/color).
        for step_idx, w in enumerate(ch):
            ev_s = float(w["s"]) if step_idx > 0 else chunk_start
            if step_idx + 1 < len(ch):
                ev_e = max(ev_s + 0.03, float(ch[step_idx + 1]["s"]))
            else:
                ev_e = max(ev_s + 0.05, chunk_end)

            parts = []
            for idx, tok in enumerate(display_tokens):
                if split_at is not None and idx == split_at:
                    parts.append(r"\N")
                elif idx > 0:
                    parts.append(" ")
                esc = _escape_ass(tok)
                if idx <= step_idx:
                    parts.append(f"{{\\1c&H{spoken_bgr}&\\1a&H00&}}{esc}")
                else:
                    parts.append(f"{{\\1c&H{upcoming_bgr}&\\1a&H38&}}{esc}")

            anim = r"{\fscx94\fscy94\t(0,75,\fscx103\fscy103)\t(75,140,\fscx100\fscy100)}" if (pop and step_idx == 0) else ""
            lines.append(f"Dialogue: 0,{_ass_time(ev_s)},{_ass_time(ev_e)},Default,,0,0,0,,{anim}{''.join(parts)}")

    return header + "\n".join(lines) + "\n"


def write_ass(words: list[dict], out_path: Path, *, width: int = 1080, height: int = 1920,
              style_override: str | None = None) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(build_ass(words, width=width, height=height, style_override=style_override), encoding="utf-8")
    return out_path
