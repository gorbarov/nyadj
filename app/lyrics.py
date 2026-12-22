"""Synchronized karaoke lyrics fetcher & LRC parser using free LRCLIB API."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx

from .config import LYRICS_DIR

LRC_LINE_RE = re.compile(r"\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]")


def parse_lrc(lrc_text: str) -> list[dict[str, Any]]:
    """Parse LRC timestamped lyrics into sorted list of {t, text}."""
    entries: list[dict[str, Any]] = []
    for raw_line in lrc_text.splitlines():
        matches = list(LRC_LINE_RE.finditer(raw_line))
        if not matches:
            continue
        text = LRC_LINE_RE.sub("", raw_line).strip()
        if not text:
            continue
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac = m.group(3) or "0"
            ms = int(frac.ljust(3, "0")[:3])
            t = mins * 60.0 + secs + ms / 1000.0
            entries.append({"t": round(t, 2), "text": text})
    entries.sort(key=lambda x: x["t"])
    return entries


def get_cached_lyrics(track_id: str) -> list[dict[str, Any]]:
    path = LYRICS_DIR / f"{track_id}.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def save_cached_lyrics(track_id: str, lines: list[dict[str, Any]]) -> None:
    path = LYRICS_DIR / f"{track_id}.json"
    path.write_text(json.dumps(lines, ensure_ascii=False, indent=2), encoding="utf-8")


def fetch_lyrics_sync(track_id: str, artist: str, title: str, duration: float | None = None) -> list[dict[str, Any]]:
    """Fetch synced LRC lyrics from lrclib.net (blocking, used by prepare_library.py)."""
    cached = get_cached_lyrics(track_id)
    if cached:
        return cached
    try:
        with httpx.Client(timeout=8.0, headers={"User-Agent": "VklyuchiBi2-NYAutoDJ/1.0"}) as client:
            params: dict[str, Any] = {"artist_name": artist, "track_name": title}
            if duration and duration > 10:
                params["duration"] = int(round(duration))
            r = client.get("https://lrclib.net/api/get", params=params)
            if r.status_code == 200:
                data = r.json()
                synced = data.get("syncedLyrics")
                if synced:
                    lines = parse_lrc(synced)
                    if lines:
                        save_cached_lyrics(track_id, lines)
                        return lines
            # Fallback to fuzzy search
            r2 = client.get("https://lrclib.net/api/search", params={"q": f"{artist} {title}"})
            if r2.status_code == 200:
                items = r2.json()
                if isinstance(items, list):
                    for item in items:
                        synced = item.get("syncedLyrics")
                        if synced:
                            lines = parse_lrc(synced)
                            if lines:
                                save_cached_lyrics(track_id, lines)
                                return lines
    except Exception:
        pass
    return []


def _pick_best_synced(items: list[dict[str, Any]], duration: float | None) -> list[dict[str, Any]]:
    candidates = [it for it in items if it.get("syncedLyrics")]
    if not candidates:
        return []
    if duration and duration > 10:
        candidates.sort(key=lambda it: abs(float(it.get("duration") or 0) - duration))
        # Reject wildly mismatched versions (>25s difference) if duration is known
        best = candidates[0]
        if best.get("duration") and abs(float(best["duration"]) - duration) > 25:
            return []
        return parse_lrc(best["syncedLyrics"])
    return parse_lrc(candidates[0]["syncedLyrics"])


async def fetch_lyrics_async(track_id: str, artist: str, title: str, duration: float | None = None) -> list[dict[str, Any]]:
    """Async version for live guest requests with duration matching."""
    cached = get_cached_lyrics(track_id)
    if cached:
        return cached
    try:
        async with httpx.AsyncClient(timeout=6.0, headers={"User-Agent": "VklyuchiBi2-NYAutoDJ/1.0"}) as client:
            params: dict[str, Any] = {"artist_name": artist, "track_name": title}
            if duration and duration > 10:
                params["duration"] = int(round(duration))
            r0 = await client.get("https://lrclib.net/api/get", params=params)
            if r0.status_code == 200:
                synced = r0.json().get("syncedLyrics")
                if synced:
                    lines = parse_lrc(synced)
                    if lines:
                        save_cached_lyrics(track_id, lines)
                        return lines
            r = await client.get("https://lrclib.net/api/search", params={"q": f"{artist} {title}"})
            if r.status_code == 200:
                items = r.json()
                if isinstance(items, list):
                    lines = _pick_best_synced(items, duration)
                    if lines:
                        save_cached_lyrics(track_id, lines)
                        return lines
    except Exception:
        pass
    return []
