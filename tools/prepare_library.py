#!/usr/bin/env python3
"""Batch downloader, loudness normalizer, cue analyzer and karaoke lyrics fetcher.

Usage:
    python tools/prepare_library.py               # Download & prepare all tracks from playlist_seed.json
    python tools/prepare_library.py --limit 20    # Test with first 20 tracks
    python tools/prepare_library.py --block newyear
    python tools/prepare_library.py --no-lyrics   # Skip LRCLIB lyrics lookup
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.audio_analysis import analyze_cues
from app.config import LIBRARY_PATH, MEDIA_DIR, PREORDERS_PATH, SEED_PATH
from app.downloader import download_track_sync
from app.lyrics import fetch_lyrics_sync


def slugify(text: str) -> str:
    translit = {
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
        "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
        "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
        "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
        "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    }
    s = "".join(translit.get(c, c) for c in text.lower())
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:60]


def load_preorders() -> list[dict]:
    """Read optional data/guest_preorders.txt (lines like 'Artist - Title')."""
    if not PREORDERS_PATH.exists():
        return []
    out = []
    for line in PREORDERS_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if " - " in line:
            artist, title = line.split(" - ", 1)
        elif " — " in line:
            artist, title = line.split(" — ", 1)
        else:
            artist, title = "Гостевой хит", line
        tid = f"preorder_{slugify(f'{artist}_{title}')}"
        out.append({
            "id": tid,
            "artist": artist.strip(),
            "title": title.strip(),
            "block": "singalong",
            "lang": "ru" if re.search(r"[а-яА-ЯёЁ]", line) else "en",
            "default_mode": "dance",
            "tags": ["preorder", "hit"],
            "search_query": f"{artist.strip()} - {title.strip()} official audio",
            "karaoke": True,
        })
    return out


def process_one(track: dict, fetch_lyrics: bool = True) -> dict | None:
    tid = track["id"]
    block = track.get("block", "misc")
    target_dir = MEDIA_DIR / block
    mp3 = download_track_sync(track.get("search_query") or f"{track['artist']} - {track['title']}", tid, target_dir=target_dir, normalize=True)
    if not mp3:
        return None
    cues = analyze_cues(mp3)
    lyrics = []
    if fetch_lyrics and (track.get("karaoke") or block in ("singalong", "ru_rock", "newyear", "school_90s", "slow")):
        lyrics = fetch_lyrics_sync(tid, track["artist"], track["title"], cues.get("duration"))
    rel = str(mp3.relative_to(MEDIA_DIR)).replace("\\", "/")
    return {
        **track,
        "file": rel,
        "has_lyrics": bool(lyrics),
        **cues,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare NY AutoDJ music library")
    parser.add_argument("--workers", type=int, default=3, help="Parallel downloads (default 3)")
    parser.add_argument("--limit", type=int, default=0, help="Limit tracks count (0 = all)")
    parser.add_argument("--block", type=str, default="", help="Only prepare a single block")
    parser.add_argument("--no-lyrics", action="store_true", help="Skip LRCLIB karaoke lookup")
    args = parser.parse_args()

    seed = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    blocks = seed.get("blocks", {})
    all_seed = seed.get("tracks", []) + load_preorders()

    # Load existing library so we can resume safely
    existing: dict[str, dict] = {}
    if LIBRARY_PATH.exists():
        try:
            lib = json.loads(LIBRARY_PATH.read_text(encoding="utf-8"))
            for t in lib.get("tracks", []):
                if t.get("file") and (MEDIA_DIR / t["file"]).exists():
                    existing[t["id"]] = t
        except Exception:
            pass

    todo = []
    for t in all_seed:
        if args.block and t.get("block") != args.block:
            continue
        if t["id"] in existing:
            continue
        todo.append(t)

    if args.limit > 0:
        todo = todo[: args.limit]

    print(f"Уже готово треков: {len(existing)}. Осталось скачать и обработать: {len(todo)}")
    if not todo:
        print("Всё уже готово!")
        return

    ok_count = 0
    fail_list: list[str] = []
    started = time.time()

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(process_one, t, not args.no_lyrics): t for t in todo}
        for idx, fut in enumerate(as_completed(futures), start=1):
            t = futures[fut]
            label = f"{t['artist']} — {t['title']}"
            try:
                res = fut.result()
                if res:
                    existing[res["id"]] = res
                    ok_count += 1
                    lrc_mark = "🎤" if res.get("has_lyrics") else "  "
                    print(f"[{idx}/{len(todo)}] ✅ {lrc_mark} {label} ({res['duration']:.0f}с, припев с {res['chorus_start']:.0f}с)")
                else:
                    fail_list.append(label)
                    print(f"[{idx}/{len(todo)}] ❌ {label}")
            except Exception as exc:
                fail_list.append(f"{label} ({exc})")
                print(f"[{idx}/{len(todo)}] ❌ {label}: {exc}")

            # Save progress every 5 tracks so Ctrl+C is always safe
            if idx % 5 == 0 or idx == len(todo):
                LIBRARY_PATH.write_text(
                    json.dumps({"blocks": blocks, "tracks": list(existing.values())}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )

    elapsed = int(time.time() - started)
    print(f"\nГотово за {elapsed // 60}м {elapsed % 60}с! Успешно: {ok_count}, ошибок: {len(fail_list)}, всего в базе: {len(existing)}")
    if fail_list:
        print("Не скачались (можно догрузить позже или через поиск):")
        for f in fail_list[:20]:
            print("  -", f)


if __name__ == "__main__":
    main()
