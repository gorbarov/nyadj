"""YouTube search and on-demand track downloader for live requests & library preparation."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .audio_analysis import analyze_cues, normalize_audio
from .config import CACHE_DIR, MEDIA_DIR, find_binary, load_settings
from .lyrics import fetch_lyrics_async


def _yt_cookie_args() -> list[str]:
    browser = str(load_settings().get("yt_cookies_browser", "")).strip()
    return ["--cookies-from-browser", browser] if browser else []


def _yt_proxy_args() -> list[str]:
    proxy = os.environ.get("YT_PROXY", "").strip() or str(load_settings().get("yt_proxy", "")).strip()
    return ["--proxy", proxy] if proxy else []


def _yt_js_args() -> list[str]:
    node = shutil.which("node") or shutil.which("nodejs")
    return ["--js-runtimes", f"node:{node}"] if node else []


def _safe_id(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", raw)[:40]


def _parse_artist_title(raw_title: str, uploader: str) -> tuple[str, str]:
    cleaned = re.sub(
        r"\s*[\(\[](?:official\s*(?:music\s*)?video|official\s*audio|lyric\s*video|lyrics|hd|4k|audio|клип|премьера)[\)\]]",
        "",
        raw_title,
        flags=re.IGNORECASE,
    ).strip()
    for sep in (" — ", " – ", " - ", " | "):
        if sep in cleaned:
            parts = cleaned.split(sep, 1)
            return parts[0].strip(), parts[1].strip()
    clean_up = re.sub(r"\s*-\s*Topic$", "", uploader or "", flags=re.IGNORECASE).strip()
    return (clean_up or "YouTube"), cleaned


def search_youtube_sync(query: str, limit: int = 8) -> list[dict[str, Any]]:
    """Search YouTube via yt-dlp without downloading (fast flat-playlist lookup)."""
    ytdlp = find_binary("yt-dlp")
    cmd = [
        ytdlp,
        f"ytsearch{limit}:{query}",
        "--dump-single-json",
        "--flat-playlist",
        "--no-warnings",
        "--skip-download",
        "--socket-timeout",
        "12",
        *_yt_js_args(),
        *_yt_proxy_args(),
    ]
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=18).decode("utf-8", errors="replace")
        data = json.loads(out)
        entries = data.get("entries") or []
    except Exception:
        return []

    results: list[dict[str, Any]] = []
    for e in entries:
        vid = e.get("id")
        if not vid:
            continue
        dur = e.get("duration") or 0
        # Skip livestreams or 1-hour mixes
        if dur and (dur < 20 or dur > 660):
            continue
        raw_title = e.get("title") or ""
        uploader = e.get("uploader") or e.get("channel") or ""
        artist, title = _parse_artist_title(raw_title, uploader)
        results.append({
            "source": "youtube",
            "yt_id": vid,
            "id": f"yt_{_safe_id(vid)}",
            "artist": artist,
            "title": title,
            "raw_title": raw_title,
            "duration": int(dur) if dur else 0,
            "url": f"https://www.youtube.com/watch?v={vid}",
            "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        })
    return results


async def search_youtube(query: str, limit: int = 8) -> list[dict[str, Any]]:
    return await asyncio.to_thread(search_youtube_sync, query, limit)


def download_track_sync(
    query_or_url: str,
    track_id: str,
    target_dir: Path | None = None,
    normalize: bool = True,
) -> Path | None:
    """Download audio from YouTube (by URL or search query) and normalize to MP3."""
    ytdlp = find_binary("yt-dlp")
    ffmpeg = find_binary("ffmpeg")
    out_dir = target_dir or CACHE_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    final_mp3 = out_dir / f"{track_id}.mp3"
    if final_mp3.exists() and final_mp3.stat().st_size > 10_000:
        return final_mp3

    raw_template = str(out_dir / f"{track_id}.raw.%(ext)s")
    target = query_or_url if query_or_url.startswith("http") else f"ytsearch1:{query_or_url}"

    cmd = [
        ytdlp,
        target,
        "-f",
        "bestaudio[abr<=192]/bestaudio/best",
        "--no-playlist",
        "--no-warnings",
        "--match-filter",
        "duration < 660 & !is_live",
        "--retries",
        "2",
        "--socket-timeout",
        "15",
        *_yt_js_args(),
        *_yt_cookie_args(),
        *_yt_proxy_args(),
        "-o",
        raw_template,
    ]
    if Path(ffmpeg).parent.exists() and Path(ffmpeg).is_file():
        cmd += ["--ffmpeg-location", str(Path(ffmpeg).parent)]

    try:
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
    except Exception:
        return None

    # Find downloaded raw file
    raw_files = sorted(out_dir.glob(f"{track_id}.raw.*"))
    if not raw_files:
        return None
    raw_file = raw_files[0]

    ok = False
    if normalize:
        ok = normalize_audio(raw_file, final_mp3)
    if not ok:
        # Fast fallback transcode without loudnorm
        try:
            subprocess.run(
                [ffmpeg, "-y", "-v", "error", "-i", str(raw_file), "-vn", "-c:a", "libmp3lame", "-b:a", "192k", str(final_mp3)],
                check=True,
                timeout=90,
            )
            ok = True
        except Exception:
            ok = False

    for f in raw_files:
        f.unlink(missing_ok=True)

    return final_mp3 if ok and final_mp3.exists() else None


async def prepare_on_demand_track(
    *,
    track_id: str,
    artist: str,
    title: str,
    url_or_query: str,
    block: str = "request",
    default_mode: str = "full",
    target_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Download, normalize, cue-analyze and fetch lyrics for an on-demand track."""
    dest = target_dir or CACHE_DIR
    mp3_path = await asyncio.to_thread(download_track_sync, url_or_query, track_id, dest, True)
    if not mp3_path:
        return None
    cues = await asyncio.to_thread(analyze_cues, mp3_path)
    lyrics = await fetch_lyrics_async(track_id, artist, title, cues.get("duration"))
    rel_file = str(mp3_path.relative_to(MEDIA_DIR)).replace("\\", "/")
    return {
        "id": track_id,
        "artist": artist,
        "title": title,
        "block": block,
        "lang": "ru" if re.search(r"[а-яА-ЯёЁ]", f"{artist} {title}") else "en",
        "default_mode": default_mode,
        "tags": ["on_demand"],
        "file": rel_file,
        "karaoke": bool(lyrics),
        "has_lyrics": bool(lyrics),
        **cues,
    }
