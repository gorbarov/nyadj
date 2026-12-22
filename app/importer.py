"""Playlist importer for YouTube / YouTube Music and public Yandex Music playlists."""
from __future__ import annotations

import asyncio
import json
import re
import subprocess
import time
from typing import Any

import httpx

from .config import MEDIA_DIR, find_binary
from .downloader import _parse_artist_title, _yt_proxy_args, prepare_on_demand_track


def _slugify(text: str) -> str:
    translit = {
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
        "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
        "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
        "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
        "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    }
    s = "".join(translit.get(c, c) for c in text.lower())
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:36] or f"grp_{int(time.time()) % 10000}"


def parse_youtube_playlist_sync(url: str, limit: int = 80) -> tuple[str, list[dict[str, Any]]]:
    """Extract track entries from a YouTube / YouTube Music playlist URL via yt-dlp."""
    ytdlp = find_binary("yt-dlp")
    cmd = [
        ytdlp,
        url,
        "--flat-playlist",
        "--dump-single-json",
        "--no-warnings",
        "--playlist-end",
        str(limit),
        *_yt_proxy_args(),
    ]
    out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=45).decode("utf-8", errors="replace")
    data = json.loads(out)
    pl_title = data.get("title") or "YouTube Плейлист"
    entries = data.get("entries") or []
    tracks: list[dict[str, Any]] = []
    for e in entries:
        vid = e.get("id")
        if not vid:
            continue
        dur = e.get("duration") or 0
        if dur and (dur < 20 or dur > 660):
            continue
        raw_title = e.get("title") or ""
        if raw_title in ("[Deleted video]", "[Private video]"):
            continue
        uploader = e.get("uploader") or e.get("channel") or ""
        artist, title = _parse_artist_title(raw_title, uploader)
        tracks.append({
            "id": f"yt_{re.sub(r'[^a-zA-Z0-9_-]', '', vid)[:36]}",
            "artist": artist,
            "title": title,
            "url": f"https://www.youtube.com/watch?v={vid}",
        })
    return pl_title, tracks


async def parse_yandex_playlist(url: str, limit: int = 80) -> tuple[str, list[dict[str, Any]]]:
    """Extract tracks from a public Yandex Music playlist URL."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://music.yandex.ru/",
    }
    raw_tracks: list[dict[str, Any]] = []
    pl_title = "Яндекс Музыка"

    # Format 1: /users/<owner>/playlists/<kind>
    m_old = re.search(r"music\.yandex\.[a-z]+/users/([^/?#]+)/playlists/(\d+)", url)
    # Format 2: /playlists/<uuid>
    m_uuid = re.search(r"music\.yandex\.[a-z]+/playlists/([a-zA-Z0-9._-]+)", url)

    async with httpx.AsyncClient(timeout=15.0, headers=headers, follow_redirects=True) as client:
        if m_old:
            owner, kind = m_old.group(1), m_old.group(2)
            r = await client.get(
                "https://music.yandex.ru/handlers/playlist.jsx",
                params={"owner": owner, "kinds": kind, "lang": "ru"},
            )
            if r.status_code == 200:
                payload = r.json().get("playlist") or {}
                pl_title = payload.get("title") or pl_title
                raw_tracks = payload.get("tracks") or []
        elif m_uuid:
            uuid_str = m_uuid.group(1)
            # Public API endpoint for modern Yandex Music playlist links
            r = await client.get(f"https://api.music.yandex.net/playlist/{uuid_str}")
            if r.status_code == 200:
                payload = r.json().get("result") or {}
                pl_title = payload.get("title") or pl_title
                for item in payload.get("tracks") or []:
                    tr = item.get("track") if isinstance(item, dict) and "track" in item else item
                    if isinstance(tr, dict):
                        raw_tracks.append(tr)

    tracks: list[dict[str, Any]] = []
    for tr in raw_tracks[:limit]:
        title = (tr.get("title") or "").strip()
        if not title:
            continue
        artists = [a.get("name", "").strip() for a in (tr.get("artists") or []) if a.get("name")]
        artist = ", ".join(artists) or "Яндекс Музыка"
        tid = f"ym_{_slugify(f'{artist}_{title}')}"
        tracks.append({
            "id": tid,
            "artist": artist,
            "title": title,
            "url": f"{artist} - {title} official audio",
        })
    return pl_title, tracks


async def parse_playlist_url(url: str, limit: int = 80) -> tuple[str, list[dict[str, Any]]]:
    clean = url.strip()
    if "yandex." in clean:
        return await parse_yandex_playlist(clean, limit=limit)
    if "youtube.com" in clean or "youtu.be" in clean:
        return await asyncio.to_thread(parse_youtube_playlist_sync, clean, limit)
    raise ValueError("Поддерживаются ссылки на плейлисты Яндекс Музыки и YouTube / YouTube Music")


class PlaylistImportManager:
    def __init__(self) -> None:
        self.active_job: dict[str, Any] | None = None
        self._task: asyncio.Task | None = None

    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start_import(
        self,
        *,
        state: Any,
        hub: Any,
        url: str,
        label: str,
        block: str = "singalong",
        limit: int = 60,
    ) -> dict[str, Any]:
        if self.is_running():
            raise RuntimeError("Уже идёт импорт другого плейлиста — дождись завершения!")

        pl_title, entries = await parse_playlist_url(url, limit=max(1, min(150, limit)))
        if not entries:
            raise ValueError("Не удалось найти треки по ссылке (проверь, что плейлист публичный / открыт по ссылке).")

        final_label = (label or pl_title or "Импорт").strip()[:40]
        group_tag = f"import:{_slugify(final_label)}"

        # Register group metadata in settings
        groups = list(state.settings.get("imported_groups") or [])
        groups = [g for g in groups if g.get("tag") != group_tag]
        groups.insert(0, {"tag": group_tag, "label": final_label, "source_url": url, "created_at": int(time.time())})
        state.settings["imported_groups"] = groups
        from .config import save_settings
        save_settings(state.settings)

        self.active_job = {
            "status": "running",
            "label": final_label,
            "group_tag": group_tag,
            "total": len(entries),
            "done": 0,
            "added": 0,
            "skipped": 0,
            "failed": 0,
            "current": "",
        }
        self._task = asyncio.create_task(self._worker(state, hub, entries, group_tag, final_label, block))
        return self.active_job

    async def _worker(
        self,
        state: Any,
        hub: Any,
        entries: list[dict[str, Any]],
        group_tag: str,
        label: str,
        block: str,
    ) -> None:
        assert self.active_job is not None
        target_dir = MEDIA_DIR / "imported" / group_tag.replace("import:", "")
        target_dir.mkdir(parents=True, exist_ok=True)

        for idx, e in enumerate(entries, start=1):
            self.active_job["current"] = f"{e['artist']} — {e['title']}"
            tid = e["id"]

            # If already in library, just attach the group tag!
            if tid in state.library:
                t = state.library[tid]
                tags = list(t.get("tags") or [])
                if group_tag not in tags:
                    tags.append(group_tag)
                    t["tags"] = tags
                    t["import_label"] = label
                    state.add_track_permanently(t, t.get("block", block))
                self.active_job["skipped"] += 1
                self.active_job["done"] = idx
                continue

            track = await prepare_on_demand_track(
                track_id=tid,
                artist=e["artist"],
                title=e["title"],
                url_or_query=e["url"],
                block=block,
                default_mode="dance",
                target_dir=target_dir,
            )
            if track:
                tags = list(track.get("tags") or [])
                if group_tag not in tags:
                    tags.append(group_tag)
                track["tags"] = tags
                track["import_label"] = label
                state.add_track_permanently(track, block)
                self.active_job["added"] += 1
            else:
                self.active_job["failed"] += 1

            self.active_job["done"] = idx
            if idx % 3 == 0:
                await hub.broadcast_state()

        self.active_job["status"] = "done"
        self.active_job["current"] = ""
        await hub.broadcast_state()
