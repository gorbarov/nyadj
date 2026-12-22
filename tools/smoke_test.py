#!/usr/bin/env python3
"""Offline smoke test for Включи Би-2 core modules, audio cue analysis, and HTML/JS syntax."""
from __future__ import annotations

import json
import py_compile
import subprocess
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.audio_analysis import analyze_cues, compute_segment, normalize_audio
from app.config import SEED_PATH, load_settings


def test_python_syntax() -> None:
    py_files = list((BASE_DIR / "app").glob("*.py")) + list((BASE_DIR / "tools").glob("*.py")) + [BASE_DIR / "run.py"]
    for f in py_files:
        py_compile.compile(str(f), doraise=True)
    print(f"[OK] Compiled {len(py_files)} Python files without syntax errors")


def test_seed_playlist() -> None:
    data = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    tracks = data["tracks"]
    blocks = data["blocks"]
    ids = [t["id"] for t in tracks]
    assert len(ids) == len(set(ids)), "Duplicate track IDs found!"
    assert len(tracks) >= 240, f"Expected >= 240 tracks, got {len(tracks)}"
    for t in tracks:
        assert t["block"] in blocks, f"Unknown block {t['block']}"
    oleynik = [t for t in tracks if t.get("easter_egg") == "oleynik"]
    assert len(oleynik) >= 1, "Missing Oleynik easter egg track!"
    serduchka = [t for t in tracks if "Сердючка" in t["artist"]]
    assert len(serduchka) == 1 and "max_once" in serduchka[0]["tags"]
    print(f"[OK] Playlist seed verified: {len(tracks)} tracks across {len(blocks)} blocks")


def test_audio_pipeline() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        raw_wav = tmp_dir / "synthetic.wav"
        norm_mp3 = tmp_dir / "normalized.mp3"

        # Generate a 90s synthetic track:
        # 0-4s silence, 4-25s quiet verse (0.15), 25-75s LOUD chorus (0.9), 75-86s quiet, 86-90s silence
        filter_expr = (
            "aevalsrc="
            "if(lt(t\\,4)\\,0\\,"
            "if(lt(t\\,25)\\,0.15*sin(2*PI*220*t)\\,"
            "if(lt(t\\,75)\\,0.90*(0.6*sin(2*PI*440*t)+0.4*sin(2*PI*554*t))\\,"
            "if(lt(t\\,86)\\,0.12*sin(2*PI*220*t)\\,0))))"
            ":s=44100:d=90"
        )
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", filter_expr, str(raw_wav)],
            check=True,
            timeout=30,
        )
        assert normalize_audio(raw_wav, norm_mp3, bitrate="128k"), "normalize_audio failed"
        cues = analyze_cues(norm_mp3)
        print(f"[INFO] Synthetic track cues: {cues}")
        assert 88 <= cues["duration"] <= 92
        assert cues["intro_end"] >= 2.0, f"Expected silence trim, got intro_end={cues['intro_end']}"
        assert 14.0 <= cues["chorus_start"] <= 40.0, f"Chorus detection missed loud section: {cues}"
        assert cues["outro_start"] <= 89.0

        s_pop, e_pop = compute_segment(cues, "popurri", {"dance": 115, "popurri": 50, "reels": 20})
        assert 35 <= (e_pop - s_pop) <= 52, f"Bad popurri segment: {s_pop}..{e_pop}"
        print("[OK] Audio loudnorm + RMS chorus detection + segment calculation passed!")


def test_autodj_and_lyrics() -> None:
    # Avoid importing httpx in minimal env by testing parse_lrc directly if httpx missing
    try:
        from app.lyrics import parse_lrc
        parsed = parse_lrc("[00:12.50] Полковнику никто не пишет\n[00:16.00] Полковника никто не ждёт")
        assert len(parsed) == 2 and parsed[0]["t"] == 12.5
        print("[OK] LRC karaoke parser verified")
    except ImportError:
        print("[INFO] Skipping httpx-dependent lyrics import (httpx not installed in base macOS Python)")

    # Test AutoDJ core logic with mocked library
    import types
    if "httpx" not in sys.modules:
        sys.modules["httpx"] = types.ModuleType("httpx")
    from app.autodj import AutoDJState

    dj = AutoDJState()
    dj.library = {
        "ru1": {"id": "ru1", "artist": "Би-2", "title": "Полковнику никто не пишет", "block": "ru_rock", "lang": "ru", "default_mode": "full", "tags": ["hit"], "duration": 240, "intro_end": 2, "chorus_start": 48, "peak_start": 55, "outro_start": 236, "file": "demo/ru1.mp3"},
        "en1": {"id": "en1", "artist": "Blur", "title": "Song 2", "block": "alt_drive", "lang": "en", "default_mode": "dance", "tags": ["hit"], "duration": 122, "intro_end": 1, "chorus_start": 28, "peak_start": 32, "outro_start": 120, "file": "demo/en1.mp3"},
        "serd": {"id": "serd", "artist": "Верка Сердючка", "title": "Новогодняя", "block": "newyear", "lang": "ru", "default_mode": "dance", "tags": ["max_once"], "duration": 200, "intro_end": 1, "chorus_start": 40, "peak_start": 45, "outro_start": 198, "file": "demo/serd.mp3"},
        "pop1": {"id": "pop1", "artist": "Руки Вверх!", "title": "Он тебя целует", "block": "school_90s", "lang": "ru", "default_mode": "popurri", "tags": ["hit"], "duration": 240, "intro_end": 1, "chorus_start": 50, "peak_start": 55, "outro_start": 235, "file": "demo/pop1.mp3"},
    }
    dj.played_ids = []
    dj.priority_queue = []
    dj.guest_requests = []
    dj.guest_cooldowns = {}

    # 1. Start & advance
    cur = dj.start_or_advance()
    assert cur is not None
    # 2. Popurri + Extend to end
    dj.set_playback_mode("popurri")
    dj.enqueue_priority(dj.library["pop1"], requested_by="Мария", position="next")
    cur2 = dj.start_or_advance()
    assert cur2["track_id"] == "pop1" and cur2["mode"] == "popurri"
    assert cur2["end_sec"] - cur2["start_sec"] <= 62
    dj.extend_current_to_end()
    assert dj.current_item["mode"] == "full" and dj.current_item["end_sec"] == 235.0

    # 3. Guest request + duplicate -> upvote + anti-spam
    r1, msg1 = dj.submit_guest_request(
        guest_id="g1", guest_name="Олег", source="local",
        track_id="ru1", artist="Би-2", title="Полковнику никто не пишет",
    )
    assert r1 and len(r1["votes"]) == 1
    # Duplicate by another guest turns into upvote!
    r2, msg2 = dj.submit_guest_request(
        guest_id="g2", guest_name="Анна", source="local",
        track_id="ru1", artist="Би-2", title="Полковнику никто не пишет",
    )
    assert r2["id"] == r1["id"] and len(r2["votes"]) == 2
    # Spam by g1 within cooldown blocked!
    r_spam, _ = dj.submit_guest_request(
        guest_id="g1", guest_name="Олег", source="local",
        track_id="en1", artist="Blur", title="Song 2",
    )
    assert r_spam is None

    # Clean temporary runtime_state created during test
    from app.config import STATE_PATH
    STATE_PATH.unlink(missing_ok=True)
    print("[OK] AutoDJ waves, popurri/extend, priority queue, guest voting & anti-spam passed!")


if __name__ == "__main__":
    test_python_syntax()
    test_seed_playlist()
    test_audio_pipeline()
    test_autodj_and_lyrics()
    print("\nALL SMOKE TESTS PASSED! 🎉")
