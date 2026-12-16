"""Unit tests for pure pipeline helpers (timing, captions, reframe, effects, analyzer)."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from pipeline import analyzer, broll, captions, effects, reframe, timing


def test_snap_to_segments_respects_bounds():
    segs = [
        {"start": 0.0, "end": 4.0, "text": "Intro"},
        {"start": 4.0, "end": 10.0, "text": "Hook sentence."},
        {"start": 10.0, "end": 18.0, "text": "Middle part."},
        {"start": 18.0, "end": 23.0, "text": "Punchline."},
        {"start": 23.0, "end": 30.0, "text": "Outro."},
    ]
    s, e = analyzer.snap_to_segments(4.5, 22.0, segs, min_s=15.0, hard_max=30.0)
    assert s == 4.0
    assert e == 23.0
    assert 15.0 <= e - s <= 30.0


def test_refine_bounds_finishes_mid_sentence():
    words = [
        {"w": "previous.", "s": 0.5, "e": 1.0},
        {"w": "Khabib", "s": 2.0, "e": 2.4},
        {"w": "never", "s": 2.45, "e": 2.8},
        {"w": "lost", "s": 2.85, "e": 3.2},
        {"w": "a", "s": 3.25, "e": 3.35},
        {"w": "single", "s": 3.4, "e": 3.8},
        {"w": "round", "s": 3.85, "e": 4.2},
        {"w": "in", "s": 4.25, "e": 4.4},
        {"w": "his", "s": 4.45, "e": 4.7},
        {"w": "life.", "s": 4.75, "e": 5.2},
        {"w": "Next", "s": 6.5, "e": 6.8},
    ]
    # Desired ce=3.1 falls right in the middle of the sentence -> must walk forward to "life." (5.2s)!
    t0, t1 = timing.refine_bounds(words, cs=2.2, ce=3.1, snap=True, media_end=8.0)
    assert 1.03 <= t0 <= 2.0
    assert 5.2 <= t1 <= 6.46
    rebased = timing.rebase_words(words, t0, t1)
    assert rebased[0]["w"] == "Khabib"
    assert rebased[-1]["w"] == "life."


def test_effects_clean_hard_cuts_by_default():
    words = [
        {"w": "First", "s": 0.1, "e": 0.5},
        {"w": "line.", "s": 0.5, "e": 1.0},
        {"w": "Second", "s": 3.0, "e": 3.4},
        {"w": "knockout!", "s": 3.5, "e": 4.0},
    ]
    broll_segs = [{"start": 5.0, "end": 7.5, "tag": "dana_white"}]
    fx = effects.build_effect_curves(
        300, 30.0, words, scene_cuts=[0], broll_segments=broll_segs, emphasis_words=["knockout"]
    )
    # By default ALL zoom/transition/shake effects are off -> pure 1.0x clean hard cuts
    assert all(f["zoom"] == 1.0 and f["trans_zoom"] == 0.0 and f["dx"] == 0.0 for f in fx)
    # Optional transition_zoom still works if explicitly enabled
    fx_on = effects.build_effect_curves(
        300, 30.0, words, scene_cuts=[0], broll_segments=broll_segs, transition_zoom=True
    )
    assert fx_on[150]["zoom"] > 1.08
    assert fx_on[165]["zoom"] == 1.0


def test_captions_style_a_word_reveal():
    words = [
        {"w": "They", "s": 0.0, "e": 0.25},
        {"w": "sent", "s": 0.25, "e": 0.55},
        {"w": "me", "s": 0.55, "e": 0.75},
        {"w": "a", "s": 0.75, "e": 0.85},
        {"w": "contract.", "s": 0.85, "e": 1.3},
    ]
    ass = captions.build_ass(words, style_override="A")
    assert "Bebas Neue" in ass
    assert "THEY" in ass and "CONTRACT." in ass
    # 5 words -> 5 progressive Dialogue slices
    dialogue_lines = [ln for ln in ass.splitlines() if ln.startswith("Dialogue:")]
    assert len(dialogue_lines) == 5
    # First slice has spoken white + dimmed upcoming grey
    assert r"\1a&H38&" in dialogue_lines[0]
    # Last slice has all words spoken (no dimmed upcoming words)
    assert r"\1a&H38&" not in dialogue_lines[-1]


def test_captions_censor_profanity():
    assert captions.censor_text("fuck") == "f***"
    assert captions.censor_text("Fucking!") == "F******!"
    assert captions.censor_text("bullshit.") == "b*******."
    assert captions.censor_text("shit") == "s***"
    assert captions.censor_text("bitch") == "b****"
    # Normal words containing substrings must NOT be censored
    assert captions.censor_text("classic massive pass") == "classic massive pass"

    words = [
        {"w": "Don't", "s": 0.0, "e": 0.3},
        {"w": "give", "s": 0.3, "e": 0.5},
        {"w": "a", "s": 0.5, "e": 0.6},
        {"w": "fuck.", "s": 0.6, "e": 1.0},
    ]
    ass = captions.build_ass(words, style_override="A")
    assert "F***." in ass
    assert "FUCK" not in ass


def test_reframe_scene_cuts_and_smoothing():
    black = np.zeros((36, 64), dtype=np.uint8)
    white = np.full((36, 64), 220, dtype=np.uint8)
    thumbs = [black] * 20 + [white] * 20
    cuts = reframe.detect_scene_cuts(thumbs, threshold=30.0, min_gap_frames=5)
    assert cuts == [0, 20]

    # Small jitter within deadzone should not move the camera
    traj = reframe.smooth_trajectory({0: (0.50, 0.4), 10: (0.52, 0.4), 20: (0.49, 0.4)}, 21, deadzone=0.06)
    assert all(abs(x - 0.50) < 1e-4 for x, _ in traj)


def test_effects_camera_switch_and_punch():
    words = [
        {"w": "First", "s": 0.1, "e": 0.5},
        {"w": "line.", "s": 0.5, "e": 1.0},
        {"w": "Second", "s": 3.0, "e": 3.4},
        {"w": "knockout!", "s": 3.5, "e": 4.0},
    ]
    fx = effects.build_effect_curves(
        150, 30.0, words, emphasis_words=["knockout"], camera_switch=True, punch_zoom=True, intro_shake=False
    )
    assert len(fx) == 150
    assert fx[10]["zoom"] == 1.0
    # After second sentence starts at 3.0s (frame 90), zoom switches up
    assert fx[92]["zoom"] > 1.15
    # At knockout (3.5s -> frame 105+3), punch zoom adds on top
    assert fx[108]["zoom"] > fx[92]["zoom"]
    # Shake disabled -> zero dx/dy
    assert all(f["dx"] == 0.0 and f["dy"] == 0.0 for f in fx)


def test_broll_entity_mentions_and_generic_fallback():
    fake_lib = {
        "dana_white": [Path("d1.mp4"), Path("d2.mp4")],
        "khabib": [Path("k1.mp4"), Path("k2.mp4")],
        "islam": [Path("i1.mp4")],
        "_octagon": [Path("o1.mp4"), Path("o2.mp4")],
        "_crowd": [Path("c1.mp4"), Path("c2.mp4")],
    }
    # 1. Mentions Dana White + Khabib -> picks dana_white & khabib cutaways after intro lock
    words_with_names = [
        {"w": "The", "s": 0.0, "e": 0.3},
        {"w": "story", "s": 0.3, "e": 0.8},
        {"w": "about", "s": 3.0, "e": 3.3},
        {"w": "Dana", "s": 3.4, "e": 3.7},
        {"w": "White", "s": 3.7, "e": 4.0},
        {"w": "and", "s": 9.0, "e": 9.3},
        {"w": "Khabib", "s": 9.4, "e": 9.8},
        {"w": "was", "s": 14.0, "e": 14.3},
        {"w": "crazy.", "s": 18.0, "e": 18.5},
    ]
    segs = broll.plan_broll(words_with_names, clip_dur=20.0, library=fake_lib, seed=42)
    tags = [s["tag"] for s in segs]
    assert "dana_white" in tags
    assert "khabib" in tags
    assert all(s["start"] >= 2.3 for s in segs)
    assert all(s["end"] <= 20.0 - 1.4 for s in segs)

    # 2. No fighter mentioned -> falls back to _octagon / _crowd
    words_generic = [
        {"w": "When", "s": 0.2, "e": 0.5},
        {"w": "you", "s": 4.0, "e": 4.3},
        {"w": "step", "s": 8.0, "e": 8.4},
        {"w": "inside.", "s": 18.0, "e": 18.6},
    ]
    segs_gen = broll.plan_broll(words_generic, clip_dur=20.0, library=fake_lib, seed=42)
    assert len(segs_gen) >= 2
    assert all(s["tag"] in ("_octagon", "_crowd") for s in segs_gen)

