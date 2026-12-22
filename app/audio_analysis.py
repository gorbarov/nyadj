"""Fast audio analysis (RMS energy curve -> chorus/peak cues) and loudness normalization."""
from __future__ import annotations

import array
import math
import subprocess
from pathlib import Path
from typing import Any

from .config import find_binary


def probe_duration(audio_path: Path) -> float:
    """Return track duration in seconds via ffprobe."""
    ffprobe = find_binary("ffprobe")
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=15).decode().strip()
        return max(0.0, float(out))
    except Exception:
        return 0.0


def normalize_audio(src_path: Path, dst_path: Path, bitrate: str = "192k") -> bool:
    """Convert & loudness-normalize an audio file to -14 LUFS MP3 for consistent club output."""
    ffmpeg = find_binary("ffmpeg")
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst_path.with_suffix(".tmp.mp3")
    cmd = [
        ffmpeg,
        "-y",
        "-v",
        "error",
        "-i",
        str(src_path),
        "-vn",
        "-af",
        "loudnorm=I=-14:TP=-1.5:LRA=11",
        "-ar",
        "44100",
        "-ac",
        "2",
        "-c:a",
        "libmp3lame",
        "-b:a",
        bitrate,
        str(tmp_path),
    ]
    try:
        subprocess.run(cmd, check=True, timeout=180)
        tmp_path.replace(dst_path)
        return True
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        return False


def analyze_cues(audio_path: Path) -> dict[str, Any]:
    """Compute intro/outro silence trimming and peak chorus/popurri/reels cue points via RMS energy.

    Uses pure Python + ffmpeg 4kHz mono PCM stream (~50ms per track, zero numpy dependencies).
    """
    duration = probe_duration(audio_path)
    if duration <= 5.0:
        return {
            "duration": round(duration, 2),
            "intro_end": 0.0,
            "chorus_start": 0.0,
            "peak_start": 0.0,
            "outro_start": round(duration, 2),
        }

    ffmpeg = find_binary("ffmpeg")
    sr = 4000
    cmd = [
        ffmpeg,
        "-v",
        "error",
        "-i",
        str(audio_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sr),
        "-f",
        "s16le",
        "-",
    ]
    try:
        raw = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=30)
    except Exception:
        return _fallback_cues(duration)

    samples = array.array("h")
    samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
    total_secs = len(samples) // sr
    if total_secs < 10:
        return _fallback_cues(duration)

    # 1-second RMS energy curve
    rms: list[float] = []
    for sec in range(total_secs):
        chunk = samples[sec * sr : (sec + 1) * sr]
        energy = math.sqrt(sum(x * x for x in chunk) / sr)
        rms.append(energy)

    sorted_rms = sorted(rms)
    median_e = sorted_rms[len(sorted_rms) // 2] or 1.0
    silence_thresh = median_e * 0.18

    # Trim dead intro/outro silence
    intro_end = 0
    for i, e in enumerate(rms[: min(25, total_secs // 3)]):
        if e >= silence_thresh:
            intro_end = max(0, i - 1)
            break

    outro_start = total_secs
    for i in range(total_secs - 1, max(intro_end + 5, total_secs - 35), -1):
        if rms[i] >= silence_thresh:
            outro_start = min(total_secs, i + 2)
            break

    # Find best chorus start using a ~32s chorus window + verse->chorus energy jump
    active_span = max(1, outro_start - intro_end)
    win_chorus = min(32, max(16, active_span // 3))
    lo = max(intro_end, int(total_secs * 0.14))
    hi = min(outro_start - win_chorus, int(total_secs * 0.72))
    if hi <= lo:
        chorus_start = intro_end
    else:
        best_score = -1.0
        best_start = lo
        prefix = [0.0] * (total_secs + 1)
        for i, e in enumerate(rms):
            prefix[i + 1] = prefix[i] + e
        for s in range(lo, hi + 1):
            window_energy = (prefix[s + win_chorus] - prefix[s]) / win_chorus
            # Compare energy right after s vs right before s (detect chorus drop!)
            pre_lo = max(intro_end, s - 6)
            pre_e = (prefix[s] - prefix[pre_lo]) / max(1, s - pre_lo)
            post_hi = min(total_secs, s + 8)
            post_e = (prefix[post_hi] - prefix[s]) / max(1, post_hi - s)
            rise_ratio = post_e / max(1.0, pre_e)
            rise_bonus = 1.0 + min(0.45, max(0.0, (rise_ratio - 1.12) * 0.5))
            # Mild preference for first/second chorus over very late outro chorus
            position_bonus = 1.0 - 0.08 * ((s - lo) / max(1, hi - lo))
            score = window_energy * rise_bonus * position_bonus
            if score > best_score:
                best_score = score
                best_start = s
        chorus_start = max(intro_end, best_start)

    # Find best 25s peak window inside/near chorus for "reels" mode
    win_reel = min(25, max(12, active_span))
    reel_lo = max(intro_end, chorus_start)
    reel_hi = min(outro_start - win_reel, chorus_start + 45)
    peak_start = chorus_start
    if reel_hi > reel_lo:
        best_r = -1.0
        for s in range(reel_lo, reel_hi + 1):
            val = sum(rms[s : s + win_reel]) / win_reel
            if val > best_r:
                best_r = val
                peak_start = s

    return {
        "duration": round(duration, 2),
        "intro_end": float(intro_end),
        "chorus_start": float(chorus_start),
        "peak_start": float(peak_start),
        "outro_start": float(min(duration, outro_start)),
    }


def _fallback_cues(duration: float) -> dict[str, Any]:
    return {
        "duration": round(duration, 2),
        "intro_end": 0.0,
        "chorus_start": round(duration * 0.28, 1),
        "peak_start": round(duration * 0.35, 1),
        "outro_start": round(max(0.0, duration - 2.0), 1),
    }


def compute_segment(track: dict[str, Any], mode: str, mode_durations: dict[str, int]) -> tuple[float, float]:
    """Return (start_sec, end_sec) for the requested playback mode."""
    duration = float(track.get("duration") or 180.0)
    intro = float(track.get("intro_end") or 0.0)
    outro = float(track.get("outro_start") or duration)
    if outro <= intro + 5:
        outro = duration
    chorus = float(track.get("chorus_start") or min(duration * 0.25, max(0.0, outro - 40.0)))
    peak = float(track.get("peak_start") or chorus)

    if mode == "full" or duration <= 75.0:
        return round(intro, 2), round(outro, 2)

    if mode == "dance":
        target = float(mode_durations.get("dance", 115))
        start = max(intro, chorus - 22.0)
        end = min(outro, start + target)
        if end - start < 50.0:
            start = intro
            end = min(outro, intro + target)
        return round(start, 2), round(end, 2)

    if mode == "popurri":
        target = float(mode_durations.get("popurri", 60))
        start = max(intro, chorus)
        end = min(outro, start + target)
        if end - start < 35.0:
            start = max(intro, outro - target)
            end = outro
        return round(start, 2), round(end, 2)

    if mode == "reels":
        target = float(mode_durations.get("reels", 25))
        start = max(intro, peak)
        end = min(outro, start + target)
        if end - start < 15.0:
            start = max(intro, outro - target)
            end = outro
        return round(start, 2), round(end, 2)

    return round(intro, 2), round(outro, 2)
