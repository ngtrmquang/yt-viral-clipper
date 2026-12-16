"""Step 2 – ask Gemini for the most viral 15–25 s moments (structured JSON output)."""
from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from . import store
from .config import gemini_api_key, get_settings
from .transcript import transcript_as_prompt
from .utils import ProgressFn, log, noop_progress, read_json, write_json

PROMPT_FILE = Path(__file__).parent / "prompts" / "select_clips.md"

SPORT_PROFILES = {
    "ufc": {
        "sport_label": "UFC / MMA",
        "sport_guidance": (
            "Prioritize moments about major MMA/UFC figures (Khabib Nurmagomedov, Islam Makhachev, "
            "Conor McGregor, Dana White, Jon Jones, Ilia Topuria, Alex Pereira, Arman Tsarukyan, "
            "Joe Rogan, Charles Oliveira, Dustin Poirier, Justin Gaethje), fight negotiations, "
            "weight cuts, backstage UFC stories, GOAT debates, and rivalries."
        ),
        "title_example": 'Khabib Explains the Price of Greatness 🧠🥊 #shorts',
        "hashtag_example": "#UFC #MMA #Khabib #DanaWhite #shorts",
    },
    "football": {
        "sport_label": "Football / Soccer",
        "sport_guidance": (
            "Prioritize moments about iconic football/soccer figures & clubs (Cristiano Ronaldo, "
            "Lionel Messi, Kylian Mbappé, Erling Haaland, Neymar, Pep Guardiola, José Mourinho, "
            "Alex Ferguson, Zidane, Real Madrid, Barcelona, Premier League, Champions League, World Cup), "
            "dressing-room stories, GOAT debates, mentality/discipline quotes, and transfer drama."
        ),
        "title_example": 'Ronaldo’s Mindset Will Change Your Perspective 🧠⚽ #shorts',
        "hashtag_example": "#Football #Soccer #Ronaldo #Messi #shorts",
    },
}


class ClipSuggestion(BaseModel):
    start: float = Field(description="clip start in seconds")
    end: float = Field(description="clip end in seconds")
    hook: str
    viral_score: int
    reason: str
    title: str
    description: str
    hashtags: list[str]
    emphasis_words: list[str]


class ClipList(BaseModel):
    clips: list[ClipSuggestion]


def _client():
    from google import genai

    key = gemini_api_key()
    if not key:
        raise RuntimeError("Missing GEMINI_API_KEY. Set it in Settings or in the .env file.")
    return genai.Client(api_key=key)


def list_models() -> list[str]:
    client = _client()
    names = []
    for m in client.models.list():
        actions = getattr(m, "supported_actions", None) or []
        if not actions or "generateContent" in actions:
            names.append(m.name.removeprefix("models/"))
    return names


# ---------------------------------------------------------------- post-processing
def _segment_at(segs: list[dict], t: float) -> int:
    best, best_d = 0, float("inf")
    for i, s in enumerate(segs):
        if s["start"] <= t <= s["end"]:
            return i
        d = min(abs(s["start"] - t), abs(s["end"] - t))
        if d < best_d:
            best, best_d = i, d
    return best


def snap_to_segments(start: float, end: float, segs: list[dict], min_s: float, hard_max: float) -> tuple[float, float]:
    """Align to caption segment edges, then grow/shrink to respect duration limits."""
    if not segs:
        return start, end
    i = _segment_at(segs, start)
    j = _segment_at(segs, end)
    if j < i:
        j = i
    # start: if model start falls in the second half of a segment, take the next one
    if segs[i]["end"] - start < (start - segs[i]["start"]) and i + 1 <= j:
        i += 1
    s, e = segs[i]["start"], segs[j]["end"]
    while e - s < min_s and j + 1 < len(segs):
        j += 1
        e = segs[j]["end"]
    while e - s > hard_max and j > i:
        j -= 1
        e = segs[j]["end"]
    return round(s, 2), round(e, 2)


def _dedupe(clips: list[dict]) -> list[dict]:
    kept: list[dict] = []
    for c in sorted(clips, key=lambda c: -c["viral_score"]):
        overlap = any(min(c["end"], k["end"]) - max(c["start"], k["start"]) > 0.4 * (c["end"] - c["start"])
                      for k in kept)
        if not overlap:
            kept.append(c)
    return kept


# ---------------------------------------------------------------- main entry
def suggest_clips(video_id: str, segs: list[dict], info: dict, *, sport: str = "ufc",
                  num: int | None = None, min_s: float | None = None, max_s: float | None = None,
                  progress: ProgressFn = noop_progress, force: bool = False) -> list[dict]:
    st = get_settings()
    sport = (sport or st.defaults.get("sport") or "ufc").lower()
    if sport not in SPORT_PROFILES:
        sport = "ufc"
    profile = SPORT_PROFILES[sport]

    num = num or st.gemini["num_candidates"]
    min_s = min_s or st.clip["min_seconds"]
    max_s = max_s or st.clip["max_seconds"]
    hard_max = st.clip["hard_max_seconds"]

    path = store.video_dir(video_id) / "candidates.json"
    cache_key = f"v2|{sport}|{st.gemini['model']}|{num}|{min_s}|{max_s}"
    if not force and (cached := read_json(path)) and cached.get("key") == cache_key:
        return cached["clips"]

    prompt = PROMPT_FILE.read_text(encoding="utf-8").format(
        num=num, min_s=min_s, max_s=max_s, hard_max=hard_max,
        title=info.get("title", ""), channel=info.get("channel", ""),
        transcript=transcript_as_prompt(segs),
        **profile,
    )
    from google.genai import types

    progress(0.5, f"Gemini ({st.gemini['model']}) is hunting the best viral moments…")
    log.info("Gemini prompt ~%d chars", len(prompt))
    client = _client()
    resp = client.models.generate_content(
        model=st.gemini["model"],
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=ClipList,
            temperature=st.gemini["temperature"],
        ),
    )
    parsed: ClipList | None = resp.parsed
    if parsed is None:
        parsed = ClipList.model_validate_json(resp.text)

    duration = float(info.get("duration") or segs[-1]["end"])
    clips = []
    for c in parsed.clips:
        d = c.model_dump()
        if not (0 <= d["start"] < d["end"] <= duration + 1):
            continue
        d["ai_start"], d["ai_end"] = d["start"], d["end"]
        d["start"], d["end"] = snap_to_segments(d["start"], d["end"], segs, min_s, hard_max)
        d["duration"] = round(d["end"] - d["start"], 2)
        d["viral_score"] = max(1, min(10, int(d["viral_score"])))
        d["text"] = " ".join(s["text"] for s in segs if s["end"] > d["start"] and s["start"] < d["end"])
        clips.append(d)
    clips = _dedupe(clips)
    for i, c in enumerate(clips):
        c["id"] = store.clip_id(c["start"], c["end"])
        c["rank"] = i + 1
    write_json(path, {"key": cache_key, "clips": clips})
    log.info("Gemini suggested %d clips", len(clips))
    return clips
