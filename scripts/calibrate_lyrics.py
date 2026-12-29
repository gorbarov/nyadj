#!/usr/bin/env python3
"""Auto-calibrate per-track karaoke lyrics_offset using local Apple Silicon mlx-whisper."""
from __future__ import annotations

import json
import re
import statistics
import subprocess
import sys
import tempfile
import time
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIB_PATH = ROOT / "data" / "library.json"
MEDIA_DIR = ROOT / "data" / "media"
LYRICS_DIR = ROOT / "data" / "lyrics"
MODEL_REPO = "mlx-community/whisper-small-mlx"


def norm_words(text: str) -> list[str]:
    cleaned = re.sub(r"[^a-zа-яё0-9\s]", " ", text.lower().replace("ё", "е"))
    return [w for w in cleaned.split() if len(w) >= 2]


def extract_wav_clip(mp3_path: Path, wav_path: Path, seconds: int = 110) -> bool:
    cmd = [
        "/opt/homebrew/bin/ffmpeg",
        "-y", "-v", "error",
        "-i", str(mp3_path),
        "-t", str(seconds),
        "-ar", "16000", "-ac", "1",
        str(wav_path),
    ]
    return subprocess.run(cmd).returncode == 0


def estimate_offset(lrc_lines: list[dict], whisper_words: list[tuple[float, str]]) -> tuple[float | None, int, float]:
    """Match early LRC lines against Whisper word timestamps and return (median_offset, matches, spread)."""
    if len(whisper_words) < 8:
        return None, 0, 99.0

    # Build sliding windows over Whisper words
    w_texts = [w[1] for w in whisper_words]
    w_times = [w[0] for w in whisper_words]
    n_w = len(w_texts)

    deltas: list[float] = []
    for line in lrc_lines:
        lrc_t = float(line["t"])
        if lrc_t > 100.0:
            break
        lw = norm_words(line["text"])
        if len(lw) < 2:
            continue
        target_str = " ".join(lw)
        win_len = len(lw)

        best_ratio = 0.0
        best_t = None
        for i in range(0, max(1, n_w - win_len + 1)):
            # Only search within +-22s of LRC timestamp to avoid matching repeated choruses
            wt = w_times[i]
            if abs(lrc_t - wt) > 22.0:
                continue
            cand = " ".join(w_texts[i : i + win_len])
            ratio = SequenceMatcher(None, target_str, cand).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_t = wt

        if best_ratio >= 0.72 and best_t is not None:
            deltas.append(lrc_t - best_t)

    if len(deltas) < 3:
        return None, len(deltas), 99.0

    med = statistics.median(deltas)
    inliers = [d for d in deltas if abs(d - med) <= 2.2]
    if len(inliers) < 3:
        return None, len(inliers), 99.0

    final_med = round(statistics.median(inliers), 1)
    spread = round(max(inliers) - min(inliers), 2)
    return final_med, len(inliers), spread


def main() -> None:
    import mlx_whisper

    only_new = "--only-new" in sys.argv
    lib_data = json.loads(LIB_PATH.read_text(encoding="utf-8"))
    tracks = lib_data["tracks"]
    todo = []
    for t in tracks:
        if only_new and "lyrics_offset" in t:
            continue
        lp = LYRICS_DIR / f"{t['id']}.json"
        if lp.exists() and (MEDIA_DIR / t["file"]).exists():
            try:
                lines = json.loads(lp.read_text(encoding="utf-8"))
                if isinstance(lines, list) and len(lines) >= 5:
                    todo.append((t, lines))
            except Exception:
                pass

    print(f"Calibrating {len(todo)} karaoke tracks using {MODEL_REPO}...", flush=True)
    calibrated = 0
    significant = 0
    t0 = time.time()

    with tempfile.TemporaryDirectory() as tmpd:
        wav_path = Path(tmpd) / "clip.wav"
        for idx, (t, lines) in enumerate(todo, 1):
            mp3_path = MEDIA_DIR / t["file"]
            if not extract_wav_clip(mp3_path, wav_path, seconds=110):
                continue
            lang = "ru" if t.get("lang") == "ru" else "en"
            try:
                res = mlx_whisper.transcribe(
                    str(wav_path),
                    path_or_hf_repo=MODEL_REPO,
                    word_timestamps=True,
                    language=lang,
                    condition_on_previous_text=False,
                    verbose=False,
                )
            except Exception as exc:
                print(f"[{idx}/{len(todo)}] ERR {t['id']}: {exc}", flush=True)
                continue

            words: list[tuple[float, str]] = []
            for seg in res.get("segments") or []:
                for w in seg.get("words") or []:
                    toks = norm_words(w.get("word") or "")
                    if toks and w.get("start") is not None:
                        for tk in toks:
                            words.append((float(w["start"]), tk))

            off, hits, spread = estimate_offset(lines, words)
            if off is not None and -20.0 <= off <= 20.0:
                t["lyrics_offset"] = off
                calibrated += 1
                if abs(off) >= 1.0:
                    significant += 1
                    print(f"[{idx}/{len(todo)}] SHIFT {off:+.1f}s ({hits} hits, sp={spread}s): {t['artist']} — {t['title']}", flush=True)
                elif idx % 20 == 0:
                    print(f"[{idx}/{len(todo)}] OK {off:+.1f}s ({hits} hits): {t['artist']} — {t['title']}", flush=True)
            else:
                if idx % 25 == 0:
                    print(f"[{idx}/{len(todo)}] skip ({hits} hits): {t['artist']} — {t['title']}", flush=True)

            if idx % 15 == 0:
                LIB_PATH.write_text(json.dumps(lib_data, ensure_ascii=False, indent=2), encoding="utf-8")

    LIB_PATH.write_text(json.dumps(lib_data, ensure_ascii=False, indent=2), encoding="utf-8")
    elapsed = int(time.time() - t0)
    print(f"DONE in {elapsed}s! Calibrated: {calibrated}/{len(todo)}, significant shifts (>=1s): {significant}", flush=True)


if __name__ == "__main__":
    main()
