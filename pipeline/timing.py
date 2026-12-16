"""Pure timing helpers (unit-tested): complete-sentence boundary snapping so clips NEVER cut mid-thought."""
from __future__ import annotations

import re

_END = (".", "?", "!")
_WEAK_STARTS = {"and", "but", "so", "because", "or", "like", "yeah", "uh", "um", "well"}


def _clean_word(w: str) -> str:
    return re.sub(r"[^a-z]", "", w.lower())


def is_punct_end(words: list[dict], i: int) -> bool:
    """True when Whisper placed terminal sentence punctuation (., ?, !) on word i."""
    w = words[i]["w"].strip().rstrip('"\')]')
    return w.endswith(_END)


def is_sentence_end(words: list[dict], i: int, gap: float = 0.95) -> bool:
    """Sentence boundary: terminal punctuation, or a clear silence pause (>= 0.95s)."""
    if is_punct_end(words, i):
        return True
    return i + 1 < len(words) and (words[i + 1]["s"] - words[i]["e"]) >= gap


def sentence_starts(words: list[dict]) -> list[int]:
    return [0] + [i + 1 for i in range(len(words) - 1) if is_sentence_end(words, i)]


def sentence_ends(words: list[dict], strict_punct: bool = False) -> list[int]:
    if strict_punct:
        return [i for i in range(len(words)) if is_punct_end(words, i)]
    return [i for i in range(len(words)) if is_sentence_end(words, i) or i == len(words) - 1]


def refine_bounds(
    words: list[dict],
    cs: float,
    ce: float,
    *,
    snap: bool = True,
    search_before: float = 4.0,
    search_after: float = 7.5,
    hard_max: float = 50.0,
    lead: float = 0.14,
    tail: float = 0.45,
    media_end: float | None = None,
) -> tuple[float, float]:
    """Return (t0, t1) in raw clip timeline, guaranteed to finish the speaker's final sentence.

    - Start snaps to the cleanest sentence start near `cs` (avoiding weak filler words when possible).
    - End strongly prefers walking FORWARD to the next terminal punctuation (`.`, `?`, `!`) past `ce`
      so the speaker NEVER gets cut off mid-sentence.
    """
    if not words:
        return cs, ce

    first = next((i for i, w in enumerate(words) if w["e"] > cs), 0)
    last = max((i for i, w in enumerate(words) if w["s"] < ce), default=len(words) - 1)

    if snap:
        # 1. Snap START to a clean sentence beginning near `cs`
        punct_starts = [0] + [i + 1 for i in range(len(words) - 1) if is_punct_end(words, i)]
        cand_starts = [i for i in punct_starts if cs - search_before <= words[i]["s"] <= cs + 2.5]
        if not cand_starts:
            cand_starts = [i for i in sentence_starts(words) if cs - search_before <= words[i]["s"] <= cs + 2.5]
        if cand_starts:
            def _start_cost(i: int) -> float:
                dist = abs(words[i]["s"] - cs)
                penalty = 1.2 if _clean_word(words[i]["w"]) in _WEAK_STARTS else 0.0
                return dist + penalty

            first = min(cand_starts, key=_start_cost)

        # 2. Snap END: strongly prefer finishing the sentence (walking forward to terminal punctuation)
        start_t = words[first]["s"]
        punct_ends = [i for i in sentence_ends(words, strict_punct=True) if i >= first]

        # Candidates that finish at/after (ce - 1.5s) up to (ce + search_after) within hard_max
        fwd_ends = [
            i for i in punct_ends
            if (ce - 1.5) <= words[i]["e"] <= (ce + search_after)
            and (words[i]["e"] - start_t) <= hard_max
        ]
        if fwd_ends:
            # Prefer the earliest complete sentence at or after (ce - 0.5s) so we finish the thought cleanly
            after_ce = [i for i in fwd_ends if words[i]["e"] >= ce - 0.5]
            last = after_ce[0] if after_ce else fwd_ends[-1]
        else:
            # If no punctuation after ce within window, check any punctuation before ce that keeps >= 10s
            valid_before = [
                i for i in punct_ends
                if 10.0 <= (words[i]["e"] - start_t) <= hard_max and words[i]["e"] <= ce + search_after
            ]
            if valid_before:
                last = valid_before[-1]
            else:
                # Final fallback: pause-based sentence end forward from ce
                pause_ends = [
                    i for i in sentence_ends(words, strict_punct=False)
                    if i >= first and (ce - 1.5) <= words[i]["e"] <= (ce + search_after)
                    and (words[i]["e"] - start_t) <= hard_max
                ]
                if pause_ends:
                    after_ce = [i for i in pause_ends if words[i]["e"] >= ce - 0.5]
                    last = after_ce[0] if after_ce else pause_ends[-1]

    # Enforce hard_max cleanly on a sentence boundary if still over
    if words[last]["e"] - words[first]["s"] > hard_max:
        punct_within = [
            i for i in sentence_ends(words, strict_punct=True)
            if first <= i <= last and (words[i]["e"] - words[first]["s"]) <= hard_max
        ]
        if punct_within:
            last = punct_within[-1]
        else:
            while last > first and words[last]["e"] - words[first]["s"] > hard_max:
                last -= 1

    t0 = max(0.0, words[first]["s"] - lead)
    t1 = words[last]["e"] + tail

    # Don't bleed into the tail of the previous word or the onset of the next sentence
    if first > 0:
        t0 = max(t0, words[first - 1]["e"] + 0.03)
    if last + 1 < len(words):
        next_s = words[last + 1]["s"]
        if next_s > words[last]["e"] + 0.06:
            t1 = min(t1, next_s - 0.04)
        else:
            # Tight breath between sentences: still give 0.12s release so final consonant never clips
            t1 = words[last]["e"] + 0.12

    if media_end is not None:
        t1 = min(t1, media_end)

    return round(t0, 3), round(max(t1, t0 + 1.0), 3)


def rebase_words(words: list[dict], t0: float, t1: float) -> list[dict]:
    out = []
    for w in words:
        if w["e"] <= t0 + 0.02 or w["s"] >= t1 - 0.02:
            continue
        out.append({**w, "s": round(max(0.0, w["s"] - t0), 3), "e": round(min(t1, w["e"]) - t0, 3)})
    return out
