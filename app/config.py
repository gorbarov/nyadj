"""Configuration and paths for Включи Би-2 (NY AutoDJ)."""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("NYADJ_DATA_DIR", str(BASE_DIR / "data")))
MEDIA_DIR = DATA_DIR / "media"
CACHE_DIR = MEDIA_DIR / "cache"
LYRICS_DIR = DATA_DIR / "lyrics"
STATIC_DIR = BASE_DIR / "static"

SEED_PATH = BASE_DIR / "data" / "playlist_seed.json"
LIBRARY_PATH = DATA_DIR / "library.json"
STATE_PATH = DATA_DIR / "runtime_state.json"
STATS_PATH = DATA_DIR / "party_stats.json"
SETTINGS_PATH = DATA_DIR / "settings.json"
PREORDERS_PATH = DATA_DIR / "guest_preorders.txt"

for _d in (DATA_DIR, MEDIA_DIR, CACHE_DIR, LYRICS_DIR, STATIC_DIR):
    _d.mkdir(parents=True, exist_ok=True)


DEFAULT_SETTINGS: dict[str, Any] = {
    "party_title": "Включи Би-2 • Новый год 2027",
    "port": 8080,
    "admin_pin": "1234",
    "co_dj_pin": "",
    "co_dj_name": "Второй диджей",
    "co_djs": [],
    "banned_ids": [],
    "guest_cooldown_sec": 300,
    "max_pending_per_guest": 2,
    "crossfade_sec": 5.0,
    "duck_volume": 0.15,
    "karaoke_default": True,
    "adaptive_vibe": True,
    "schedule_mode": "auto",
    "stats_start_date": "2026-12-31",
    "yt_cookies_browser": "",
    "mode_durations": {
        "dance": 95,
        "popurri": 75,
        "reels": 45,
    },
    "special_buttons": [
        {
            "id": "oleynik",
            "label": "🐟 Я Олейник!",
            "banner": "🐟 Привет Олейнику!",
            "artist": "Scooter",
            "title": "How Much Is The Fish?",
            "track_ids": ["scooter_how_much_is_the_fish", "scooter_fire"],
            "fallback_query": "Scooter How Much Is The Fish official audio",
            "mode": "popurri",
            "play_immediately": True,
        },
        {
            "id": "midnight",
            "label": "🥂 С Новым годом!",
            "banner": "🥂 С НОВЫМ 2027 ГОДОМ!",
            "artist": "Дискотека Авария",
            "title": "Новогодняя",
            "track_ids": ["diskoteka_avariya_novogodnyaya"],
            "fallback_query": "Дискотека Авария Новогодняя",
            "mode": "full",
            "play_immediately": True,
        },
    ],
}


def load_settings() -> dict[str, Any]:
    settings = json.loads(json.dumps(DEFAULT_SETTINGS))
    if SETTINGS_PATH.exists():
        try:
            user_data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(user_data, dict):
                settings.update(user_data)
        except Exception:
            pass
    else:
        save_settings(settings)
    return settings


def save_settings(settings: dict[str, Any]) -> None:
    SETTINGS_PATH.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def list_local_ips() -> list[str]:
    """Return candidate LAN IPv4 addresses sorted with real Wi-Fi/LAN subnets (192.168.*) first.

    Avoids picking VPN TUN interfaces (e.g. 198.18.x.x, 10.8.x.x, 100.64.x.x) when VPN is active!
    """
    found: list[str] = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and ip not in found and not ip.startswith(("127.", "169.254.", "0.")):
                found.append(ip)
    except Exception:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and ip not in found and not ip.startswith(("127.", "169.254.", "0.")):
                found.append(ip)
    except Exception:
        pass

    def _priority(ip: str) -> int:
        if ip.startswith("192.168."):
            return 0  # Home Wi-Fi / router LAN (highest priority)
        if ip.startswith("172."):
            second = int(ip.split(".")[1])
            if 16 <= second <= 31:
                return 1
        if ip.startswith("10."):
            return 2  # Could be corporate LAN or VPN
        if ip.startswith(("198.18.", "198.19.", "100.")):
            return 4  # Typical Clash/v2ray/CGNAT/Tailscale VPN TUN
        return 3

    found.sort(key=_priority)
    return found


def get_local_ip() -> str:
    """Detect the best LAN IPv4 address for phones on the same Wi-Fi."""
    env_ip = os.environ.get("PARTY_HOST_IP", "").strip()
    if env_ip:
        return env_ip
    settings = load_settings()
    pinned = str(settings.get("host_ip", "")).strip()
    if pinned:
        return pinned
    ips = list_local_ips()
    return ips[0] if ips else "127.0.0.1"


def find_binary(name: str) -> str:
    """Find ffmpeg / ffprobe / yt-dlp, checking current venv/bin and ./bin first."""
    venv_bin = Path(sys.executable).parent
    local_bin = BASE_DIR / "bin"
    for candidate in (
        venv_bin / f"{name}.exe",
        venv_bin / name,
        local_bin / f"{name}.exe",
        local_bin / name,
    ):
        if candidate.exists():
            return str(candidate)
    found = shutil.which(name)
    return found or name
