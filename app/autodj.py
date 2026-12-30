"""Core AutoDJ engine: schedule, waves, priority queue, guest voting, anti-spam & persistence."""
from __future__ import annotations

import json
import random
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .audio_analysis import compute_segment
from .config import LIBRARY_PATH, MEDIA_DIR, SEED_PATH, STATE_PATH, load_settings, save_settings
from .lyrics import get_cached_lyrics
from .stats import PartyStats

MOOD_PRESETS: dict[str, dict[str, Any]] = {
    "autopilot": {"label": "🤖 Автопилот", "blocks": [], "suggested_mode": None},
    "hot": {"label": "🔥 Ещё жарче", "blocks": ["alt_drive", "electronic", "ru_rock"], "suggested_mode": "dance"},
    "80s": {"label": "💿 Диско 80-х", "blocks": ["eurodance", "school_90s", "bg", "singalong"], "suggested_mode": "dance", "match_80s": True},
    "90s": {"label": "🕺 Девяностые", "blocks": ["school_90s", "eurodance", "wild_angel"], "suggested_mode": "popurri"},
    "rock": {"label": "🎸 Рок", "blocks": ["ru_rock", "alt_drive"], "suggested_mode": "dance"},
    "karaoke": {
        "label": "🎤 Караоке",
        "blocks": ["singalong", "ru_rock", "school_90s", "slow", "wild_angel", "newyear"],
        "suggested_mode": "full",
        "require_lyrics": True,
    },
    "singalong": {"label": "🗣 Поорать", "blocks": ["singalong", "ru_rock", "school_90s"], "suggested_mode": "full"},
    "modern": {"label": "✨ Посвежее", "blocks": ["modern"], "suggested_mode": "dance"},
    "electronic": {"label": "⚡ Клуб / Рейв", "blocks": ["electronic", "eurodance"], "suggested_mode": "dance"},
    "popurri": {"label": "🤪 Попурри / Рилсы", "blocks": ["school_90s", "eurodance", "reels", "wild_angel"], "suggested_mode": "popurri"},
    "slow": {"label": "❤️ Медляк", "blocks": ["slow"], "suggested_mode": "full"},
    "bg": {"label": "🍽 На фоне", "blocks": ["bg"], "suggested_mode": "full"},
    "newyear": {"label": "🎄 Новый год", "blocks": ["newyear", "singalong"], "suggested_mode": "full"},
}

ARTISTS_80S = (
    "abba", "boney m", "modern talking", "c.c. catch", "ricchi e poveri", "adriano celentano",
    "мираж", "ласковый май", "a-ha", "bad boys blue", "sandra", "ottawan", "michael jackson",
    "tina turner", "bon jovi", "queen", "ac/dc", "scorpions", "europe", "roxette", "depeche mode",
    "кино", "технология", "кар-мэн", "комбинация", "юрий шатунов", "игорь николаев",
    "валерий леонтьев", "алла пугач", "софия ротару", "земляне", "браво", "секрет", "машина времени",
    "антонов", "toto cutugno", "al bano", "alphaville", "madonna", "whitney houston",
    "rick astley", "cyndi lauper", "eurythmics", "pet shop boys", "kaoma", "sabrina", "desireless",
    "laura branigan", "george michael", "wham",
)

# Hard/intense dance blocks & tags forbidden during calm evening hours (20:00 - 23:30)
HARD_BLOCKS = {"alt_drive", "electronic", "reels"}
HARD_TAGS = {"rave", "metal", "drive", "explicit_mild", "oleynik"}
CALM_FALLBACK_BLOCKS = {"bg", "singalong", "slow", "newyear"}

# Active dance wave sequence (01:00 - 03:30) — alternating RU / EN / MIX blocks!
DANCE_WAVES = [
    ("school_90s", "popurri"),   # RU
    ("alt_drive", "dance"),      # EN
    ("ru_rock", "full"),         # RU
    ("wild_angel", "dance"),     # EN
    ("singalong", "full"),       # RU
    ("electronic", "dance"),     # EN
    ("modern", "dance"),         # MIX
    ("eurodance", "popurri"),    # EN/RU
    ("ru_rock", "dance"),        # RU
    ("modern", "dance"),         # MIX
    ("school_90s", "popurri"),   # RU
    ("reels", "reels"),          # MIX
    ("alt_drive", "dance"),      # EN
    ("slow", "full"),            # MIX
]


class AutoDJState:
    def __init__(self) -> None:
        self.settings: dict[str, Any] = load_settings()
        self.blocks_meta: dict[str, Any] = {}
        self.seed_tracks: dict[str, dict[str, Any]] = {}
        self.library: dict[str, dict[str, Any]] = {}  # Only playable tracks with audio files

        # Live runtime state
        self.mood: str = "autopilot"
        self.playback_mode: str = "auto"  # auto | full | dance | popurri | reels
        self.interleave_mode: str = "2:1"  # all | 2:1 | 1:1
        self.requests_since_auto: int = 0
        self.paused: bool = True
        self.ducked: bool = False  # 15% volume for toasts
        self.volume: float = 0.85
        self.karaoke_enabled: bool = bool(self.settings.get("karaoke_default", True))
        self.crossfade_sec: float = float(self.settings.get("crossfade_sec", 5.0))

        self.current_item: dict[str, Any] | None = None
        self.prev_items: list[dict[str, Any]] = []  # Stack of recently played items for ⏮ Prev
        self.next_item: dict[str, Any] | None = None
        self.upcoming_auto: list[dict[str, Any]] = []  # Pre-planned upcoming autopilot queue
        self.extended_to_end: bool = False
        self.current_liked: bool = False
        self.current_started_at: float = 0.0
        self.progress_sec: float = 0.0
        self.play_nonce: int = 0
        self.lyrics_offset: float = 0.0
        self.banner: dict[str, Any] | None = None
        self.stats = PartyStats(start_date=str(self.settings.get("stats_start_date", "2026-12-31")))

        self.priority_queue: list[dict[str, Any]] = []
        self.guest_requests: list[dict[str, Any]] = []
        self.guest_cooldowns: dict[str, float] = {}
        self.played_ids: list[str] = []
        self.played_timestamps: dict[str, float] = {}
        self.block_decks: dict[str, list[str]] = {}  # Pre-shuffled Fisher-Yates decks per block
        self.wave_index: int = 0
        self.last_langs: list[str] = []
        self.tv_connected: bool = False

        self.reload_library()
        self.load_runtime_state()
        self.rebuild_shuffled_decks()

    def reload_library(self) -> None:
        if SEED_PATH.exists():
            seed_data = json.loads(SEED_PATH.read_text(encoding="utf-8"))
            self.blocks_meta = seed_data.get("blocks", {})
            self.seed_tracks = {t["id"]: t for t in seed_data.get("tracks", [])}

        self.library = {}
        if LIBRARY_PATH.exists():
            lib_data = json.loads(LIBRARY_PATH.read_text(encoding="utf-8"))
            tracks = lib_data.get("tracks", []) if isinstance(lib_data, dict) else lib_data
            for t in tracks:
                rel = t.get("file")
                if rel and (MEDIA_DIR / rel).exists():
                    self.library[t["id"]] = t

    def add_track_to_library(self, track: dict[str, Any]) -> None:
        self.library[track["id"]] = track
        self._persist_library()

    def _persist_library(self) -> None:
        payload = {
            "blocks": self.blocks_meta,
            "tracks": list(self.library.values()),
        }
        LIBRARY_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def load_runtime_state(self) -> None:
        if not STATE_PATH.exists():
            return
        try:
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            self.played_ids = data.get("played_ids", [])
            self.played_timestamps = {str(k): float(v) for k, v in (data.get("played_timestamps") or {}).items()}
            self.wave_index = int(data.get("wave_index", 0))
            self.mood = data.get("mood", "autopilot")
            self.playback_mode = data.get("playback_mode", "auto")
            self.interleave_mode = data.get("interleave_mode", "2:1")
            self.volume = float(data.get("volume", 0.85))
            self.karaoke_enabled = bool(data.get("karaoke_enabled", True))
            self.priority_queue = [
                q for q in data.get("priority_queue", [])
                if q.get("track_id") in self.library
            ]
            self.guest_requests = data.get("guest_requests", [])
        except Exception:
            pass

    def save_runtime_state(self) -> None:
        payload = {
            "played_ids": self.played_ids[-600:],
            "played_timestamps": self.played_timestamps,
            "wave_index": self.wave_index,
            "mood": self.mood,
            "playback_mode": self.playback_mode,
            "interleave_mode": self.interleave_mode,
            "volume": self.volume,
            "karaoke_enabled": self.karaoke_enabled,
            "priority_queue": self.priority_queue,
            "guest_requests": self.guest_requests[-80:],
        }
        try:
            STATE_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    # --- Schedule & Track Selection ---

    def _is_nye_window(self, now: datetime | None = None) -> bool:
        """Return True when the Dec 31 18:00 -> Jan 1 07:00 timed schedule should be active."""
        mode = str(self.settings.get("schedule_mode", "auto"))
        if mode == "nye":
            return True
        if mode == "free":
            return False
        dt = now or datetime.now()
        return (dt.month == 12 and dt.day == 31 and dt.hour >= 18) or (dt.month == 1 and dt.day == 1 and dt.hour < 7)

    def _is_olivier_window(self, now: datetime | None = None) -> bool:
        """Return True during relaxed daytime hours on Jan 1-2 (10:00-17:00) in auto schedule mode."""
        if str(self.settings.get("schedule_mode", "auto")) != "auto":
            return False
        dt = now or datetime.now()
        return dt.month == 1 and dt.day in (1, 2) and 10 <= dt.hour < 17

    def current_schedule_phase(self, now: datetime | None = None) -> tuple[str, list[str], str]:
        """Return (phase_label, preferred_blocks, suggested_mode) for current wall-clock time."""
        dt = now or datetime.now()
        if self._is_olivier_window(dt):
            if self.wave_index % 4 == 0:
                return "10:00–17:00 • ☕ Доедаем оливье (🎄)", ["newyear", "bg"], "full"
            chill_cycle = ["bg", "bg", "singalong", "slow"]
            blk = chill_cycle[self.wave_index % len(chill_cycle)]
            return "10:00–17:00 • ☕ Доедаем оливье", [blk, "bg"], "full"
        if not self._is_nye_window(dt):
            if self.wave_index % 5 == 0:
                return "Свободные волны (🎄 Новогоднее)", ["newyear"], "full"
            block, wmode = DANCE_WAVES[self.wave_index % len(DANCE_WAVES)]
            return f"Свободные волны ({self._block_label(block)})", [block], wmode

        hm = dt.hour * 60 + dt.minute

        # 18:00 - 20:00 -> Pleasant background + NY track every 3rd song
        if 18 * 60 <= hm < 20 * 60:
            if self.wave_index % 3 == 0:
                return "18:00–20:00 • Приятный фон (🎄)", ["newyear", "bg"], "full"
            return "18:00–20:00 • Приятный фон", ["bg"], "full"

        # 20:00 - 23:00 -> Warmer & livelier + NY track every 3rd song
        if 20 * 60 <= hm < 23 * 60:
            if self.wave_index % 3 == 0:
                return "20:00–23:00 • Вечерний разогрев (🎄)", ["newyear"], "full"
            warm_cycle = ["singalong", "school_90s", "wild_angel", "modern", "bg"]
            blk = warm_cycle[self.wave_index % len(warm_cycle)]
            return "20:00–23:00 • Вечерний разогрев", [blk, "singalong", "bg"], "full"

        # 23:00 - 01:00 -> New Year prime: 1-2 NY tracks per 1 regular upbeat hit
        if (23 * 60 <= hm < 24 * 60) or (0 <= hm < 1 * 60):
            prime_cycle = ["newyear", "newyear", "singalong", "newyear", "school_90s", "eurodance"]
            blk = prime_cycle[self.wave_index % len(prime_cycle)]
            return "23:00–01:00 • Новогодний прайм 🎄", [blk, "newyear", "singalong"], "full"

        # 01:00 - 04:00 -> Full dance waves + NY sprinkle every 5th track
        if 1 * 60 <= hm < 4 * 60:
            if self.wave_index % 5 == 0:
                return "01:00–04:00 • Танцпол (🎄 Новогоднее)", ["newyear"], "dance"
            block, wmode = DANCE_WAVES[self.wave_index % len(DANCE_WAVES)]
            return f"01:00–04:00 • Танцпол ({self._block_label(block)})", [block], wmode

        # 04:00 - 07:00 -> Calmer soulful afterparty
        if 4 * 60 <= hm < 7 * 60:
            after_cycle = ["slow", "bg", "singalong", "ru_rock", "newyear"]
            blk = after_cycle[self.wave_index % len(after_cycle)]
            return "04:00+ • Спокойный афтепати", [blk, "slow", "bg"], "full"

        # Outside 18:00-07:00 even in forced NYE mode
        if self.wave_index % 5 == 0:
            return "Волны (🎄 Новогоднее)", ["newyear"], "full"
        block, wmode = DANCE_WAVES[self.wave_index % len(DANCE_WAVES)]
        return f"Волны ({self._block_label(block)})", [block], wmode

    def _block_label(self, block_id: str) -> str:
        if block_id == "request":
            return "🎁 Заказ из зала"
        meta = self.blocks_meta.get(block_id, {})
        return f"{meta.get('emoji', '🎵')} {meta.get('name', block_id)}"

    def _build_queue_item(
        self,
        track: dict[str, Any],
        *,
        requested_by: str | None = None,
        mode_override: str | None = None,
        banner: str | None = None,
        is_priority: bool = False,
    ) -> dict[str, Any]:
        eff_mode = mode_override or self._resolve_mode(track)
        start_sec, end_sec = compute_segment(track, eff_mode, self.settings.get("mode_durations", {}))
        return {
            "uid": uuid.uuid4().hex[:10],
            "track_id": track["id"],
            "artist": track["artist"],
            "title": track["title"],
            "block": track.get("block", "request"),
            "block_label": self._block_label(track.get("block", "request")),
            "lang": track.get("lang", "en"),
            "duration": float(track.get("duration") or 180.0),
            "intro_end": float(track.get("intro_end") or 0.0),
            "chorus_start": float(track.get("chorus_start") or 0.0),
            "peak_start": float(track.get("peak_start") or 0.0),
            "outro_start": float(track.get("outro_start") or track.get("duration") or 180.0),
            "mode": eff_mode,
            "start_sec": start_sec,
            "end_sec": end_sec,
            "requested_by": requested_by,
            "banner": banner,
            "is_priority": is_priority,
            "media_url": f"/media/{track['id']}",
            "has_lyrics": bool(get_cached_lyrics(track["id"])),
        }

    def _resolve_mode(self, track: dict[str, Any], wave_mode: str | None = None) -> str:
        if self.playback_mode != "auto":
            return self.playback_mode
        if self.mood != "autopilot":
            preset = MOOD_PRESETS.get(self.mood, {})
            if preset.get("suggested_mode"):
                return preset["suggested_mode"]
        if wave_mode:
            return wave_mode
        return track.get("default_mode", "full")

    def rebuild_shuffled_decks(self) -> None:
        """Rebuild full Fisher-Yates shuffled decks per block with artist de-clustering."""
        by_block: dict[str, list[dict[str, Any]]] = {}
        banned = set(self.settings.get("banned_ids", []))
        for tid, t in self.library.items():
            if tid in banned:
                continue
            by_block.setdefault(t.get("block", "singalong"), []).append(t)

        new_decks: dict[str, list[str]] = {}
        for blk, tracks in by_block.items():
            random.shuffle(tracks)
            # Spread same-artist tracks apart inside the deck
            ordered: list[dict[str, Any]] = []
            pool = list(tracks)
            while pool:
                last_art = (ordered[-1].get("artist") or "").lower() if ordered else ""
                idx = next((i for i, x in enumerate(pool) if (x.get("artist") or "").lower() != last_art), 0)
                ordered.append(pool.pop(idx))
            new_decks[blk] = [t["id"] for t in ordered]
        self.block_decks = new_decks

    def _is_calm_time(self, now: datetime | None = None) -> bool:
        """Return True during calm evening hours (Dec 31 18:00-23:00) or Jan 1-2 daytime (10:00-17:00)."""
        dt = now or datetime.now()
        if self._is_olivier_window(dt):
            return True
        if not self._is_nye_window(dt):
            return False
        hm = dt.hour * 60 + dt.minute
        return 18 * 60 <= hm < 23 * 60

    def _is_hard_track(self, t: dict[str, Any]) -> bool:
        if t.get("block") in HARD_BLOCKS:
            return True
        if set(t.get("tags") or []) & HARD_TAGS:
            return True
        return False

    def _is_80s_track(self, t: dict[str, Any]) -> bool:
        tags = {str(x).lower() for x in (t.get("tags") or [])}
        if "80s" in tags:
            return True
        art = (t.get("artist") or "").lower()
        return any(k in art for k in ARTISTS_80S)

    def _pick_auto_track(
        self,
        exclude_ids: set[str],
        recent_langs: list[str] | None = None,
        mood_override: str | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        if not self.library:
            return None, None

        eff_mood = mood_override or self.mood
        calm_guard = False
        require_lyrics = False
        require_80s = False
        wave_mode: str | None = None
        if eff_mood == "autopilot":
            _, target_blocks, wave_mode = self.current_schedule_phase()
            calm_guard = self._is_calm_time()
            self.wave_index += 1
            # Adaptive vibe boost: softly steer dance waves toward blocks that rocked the floor in the last hour
            if self.settings.get("adaptive_vibe", True) and not calm_guard and target_blocks:
                recent_w = self.stats.get_recent_block_weights(3600.0)
                if recent_w:
                    dance_blocks = list(dict.fromkeys(b for b, _ in DANCE_WAVES))
                    cur_blk = target_blocks[0]
                    cur_w = recent_w.get(cur_blk, 1.0)
                    hot_blocks = [(b, recent_w[b]) for b in dance_blocks if recent_w.get(b, 1.0) >= 1.35]
                    if cur_w <= 0.65:
                        # Recently skipped block -> softly swap to a weighted healthy dance block
                        pool_b = [b for b in dance_blocks if recent_w.get(b, 1.0) >= 0.85]
                        if pool_b:
                            weights_b = [recent_w.get(b, 1.0) for b in pool_b]
                            chosen_b = random.choices(pool_b, weights=weights_b, k=1)[0]
                            target_blocks = [chosen_b] + [b for b in target_blocks if b != chosen_b]
                    elif hot_blocks and random.random() < 0.35:
                        pool_b = [b for b, _ in hot_blocks]
                        weights_b = [w for _, w in hot_blocks]
                        chosen_b = random.choices(pool_b, weights=weights_b, k=1)[0]
                        target_blocks = [chosen_b] + [b for b in target_blocks if b != chosen_b]
        else:
            preset = MOOD_PRESETS.get(eff_mood, MOOD_PRESETS["autopilot"])
            target_blocks = preset.get("blocks", [])
            wave_mode = preset.get("suggested_mode")
            require_lyrics = bool(preset.get("require_lyrics", False))
            require_80s = bool(preset.get("match_80s", False))

        now_ts = time.time()
        replay_window_sec = 12 * 3600.0  # Auto-forget after 12h so next day (Jan 1) plays fresh!
        min_repeat_sec = 1800.0  # Hard 30-min floor even on tiny pools
        played_recently = {
            tid for tid, ts in self.played_timestamps.items()
            if (now_ts - ts) < replay_window_sec
        }
        played_set = played_recently | exclude_ids
        banned_set = set(self.settings.get("banned_ids", []))
        recent_artists = {
            (self.library.get(pid) or {}).get("artist", "").lower()
            for pid in self.played_ids[-6:]
        }
        if self.current_item:
            recent_artists.add((self.current_item.get("artist") or "").lower())

        def is_valid(t: dict[str, Any], allow_played: bool = False, strict_calm: bool = True) -> bool:
            tid = t["id"]
            if tid in exclude_ids or tid in banned_set:
                return False
            if "max_once" in t.get("tags", []) and tid in played_recently:
                return False
            if strict_calm and calm_guard and self._is_hard_track(t):
                return False
            if require_lyrics and not get_cached_lyrics(tid):
                return False
            if require_80s and not self._is_80s_track(t):
                return False
            last_ts = self.played_timestamps.get(tid, 0.0)
            if last_ts and (now_ts - last_ts) < min_repeat_sec:
                return False
            if not allow_played and tid in played_set:
                return False
            return True

        # Strict max-2-in-a-row language balance (tracks both played & upcoming slots!)
        langs_tail = recent_langs if recent_langs is not None else self.last_langs
        want_other_lang = None
        if len(langs_tail) >= 2 and langs_tail[-1] == langs_tail[-2]:
            want_other_lang = "en" if langs_tail[-1] == "ru" else "ru"

        # 1. Try pulling from pre-shuffled decks for target_blocks
        for strict_prefs in (True, False):
            for blk in target_blocks:
                deck = self.block_decks.get(blk)
                if not deck:
                    self.rebuild_shuffled_decks()
                    deck = self.block_decks.get(blk, [])
                for idx, tid in enumerate(list(deck)):
                    t = self.library.get(tid)
                    if not t or not is_valid(t, allow_played=False, strict_calm=True):
                        continue
                    if strict_prefs:
                        if (t.get("artist") or "").lower() in recent_artists:
                            continue
                        if want_other_lang and t.get("lang") != want_other_lang:
                            continue
                    deck.pop(idx)
                    return t, wave_mode

        # 2. Fallback pool: during calm hours, stay strictly in calm blocks!
        all_tracks = list(self.library.values())
        fallback_pool = (
            [t for t in all_tracks if t.get("block") in CALM_FALLBACK_BLOCKS and not self._is_hard_track(t)]
            if calm_guard
            else all_tracks
        )
        candidates = [t for t in fallback_pool if is_valid(t, allow_played=False, strict_calm=True)]
        if not candidates:
            candidates = [t for t in fallback_pool if is_valid(t, allow_played=True, strict_calm=True)]
        if not candidates:
            candidates = [
                t for t in all_tracks
                if t["id"] not in banned_set
                and t["id"] not in exclude_ids
                and (not require_lyrics or get_cached_lyrics(t["id"]))
                and (not require_80s or self._is_80s_track(t))
            ] or all_tracks

        no_repeat_artist = [c for c in candidates if (c.get("artist") or "").lower() not in recent_artists]
        if no_repeat_artist:
            candidates = no_repeat_artist
        if want_other_lang:
            alt = [c for c in candidates if c.get("lang") == want_other_lang]
            if alt:
                candidates = alt

        return random.choice(candidates), wave_mode

    def ensure_upcoming(self, count: int = 12) -> list[dict[str, Any]]:
        """Keep upcoming_auto topped up with `count` pre-planned autopilot tracks."""
        # Remove banned or missing tracks
        banned = set(self.settings.get("banned_ids", []))
        self.upcoming_auto = [
            it for it in self.upcoming_auto
            if it["track_id"] in self.library and it["track_id"] not in banned
        ]
        if not self.library:
            return []

        exclude = {it["track_id"] for it in self.upcoming_auto}
        if self.current_item:
            exclude.add(self.current_item["track_id"])
        for q in self.priority_queue:
            exclude.add(q["track_id"])

        langs_window = list(self.last_langs[-2:]) + [it.get("lang", "en") for it in self.upcoming_auto[-2:]]
        guard = 0
        while len(self.upcoming_auto) < min(count, max(1, len(self.library) - 1)) and guard < count * 2:
            guard += 1
            chosen, wave_mode = self._pick_auto_track(exclude, recent_langs=langs_window[-2:])
            if not chosen:
                break
            eff_mode = self._resolve_mode(chosen, wave_mode)
            item = self._build_queue_item(chosen, mode_override=eff_mode, is_priority=False)
            self.upcoming_auto.append(item)
            exclude.add(chosen["id"])
            langs_window.append(chosen.get("lang", "en"))

        return self.upcoming_auto

    def _interleave_limit(self) -> int:
        if self.interleave_mode == "1:1":
            return 1
        if self.interleave_mode == "2:1":
            return 2
        return 9999

    def _should_pick_priority(self, pq: list[dict[str, Any]], auto_q: list[dict[str, Any]], streak: int) -> bool:
        if not pq:
            return False
        if not auto_q:
            return True
        if pq[0].get("urgent"):
            return True
        return streak < self._interleave_limit()

    def get_combined_upcoming(self, limit: int = 16) -> list[dict[str, Any]]:
        self.ensure_upcoming(limit)
        pq = list(self.priority_queue)
        aq = list(self.upcoming_auto)
        streak = self.requests_since_auto
        merged: list[dict[str, Any]] = []
        while len(merged) < limit and (pq or aq):
            if self._should_pick_priority(pq, aq, streak):
                item = pq.pop(0)
                merged.append(item)
                streak += 1
            else:
                merged.append(aq.pop(0))
                streak = 0
        return merged

    def move_priority(self, uid: str, delta: int) -> bool:
        idx = next((i for i, x in enumerate(self.priority_queue) if x["uid"] == uid), -1)
        if idx < 0:
            return False
        new_idx = max(0, min(len(self.priority_queue) - 1, idx + delta))
        if new_idx == idx:
            return False
        item = self.priority_queue.pop(idx)
        self.priority_queue.insert(new_idx, item)
        self.ensure_next_item()
        self.save_runtime_state()
        return True

    def pop_upcoming_by_uid(self, uid: str) -> dict[str, Any] | None:
        for i, q in enumerate(self.priority_queue):
            if q["uid"] == uid:
                item = self.priority_queue.pop(i)
                self.ensure_next_item()
                self.save_runtime_state()
                return item
        for i, a in enumerate(self.upcoming_auto):
            if a["uid"] == uid:
                item = self.upcoming_auto.pop(i)
                self.ensure_upcoming()
                self.ensure_next_item()
                return item
        return None

    def set_interleave_mode(self, mode: str) -> None:
        if mode not in ("all", "2:1", "1:1"):
            return
        self.interleave_mode = mode
        self.requests_since_auto = 0
        self.ensure_next_item()
        self.save_runtime_state()

    def move_upcoming_auto(self, uid: str, delta: int) -> bool:
        idx = next((i for i, x in enumerate(self.upcoming_auto) if x["uid"] == uid), -1)
        if idx < 0:
            return False
        new_idx = max(0, min(len(self.upcoming_auto) - 1, idx + delta))
        if new_idx == idx:
            return False
        item = self.upcoming_auto.pop(idx)
        self.upcoming_auto.insert(new_idx, item)
        self.ensure_next_item()
        return True

    def drop_upcoming_auto(self, uid: str) -> bool:
        before = len(self.upcoming_auto)
        self.upcoming_auto = [x for x in self.upcoming_auto if x["uid"] != uid]
        if len(self.upcoming_auto) != before:
            self.ensure_upcoming()
            self.ensure_next_item()
            return True
        return False

    def ensure_next_item(self) -> dict[str, Any] | None:
        """Guarantee self.next_item matches the very first item in combined interleaved queue."""
        combined = self.get_combined_upcoming(1)
        self.next_item = combined[0] if combined else None
        return self.next_item

    def start_or_advance(
        self,
        force_item: dict[str, Any] | None = None,
        *,
        was_manual_skip: bool = False,
        push_history: bool = True,
    ) -> dict[str, Any] | None:
        """Advance playback to next track respecting interleave_mode (all | 2:1 | 1:1)."""
        prev_item = self.current_item
        if prev_item:
            elapsed_prog = max(0.0, self.progress_sec - float(prev_item.get("start_sec", 0.0)))
            elapsed_wall = (time.time() - self.current_started_at) if self.current_started_at else 0.0
            played_sec = max(elapsed_prog, min(elapsed_wall, float(prev_item.get("duration", 300.0))))
            self.stats.record_track_finish(prev_item, played_sec=played_sec, was_manual_skip=was_manual_skip)
            if push_history:
                self.prev_items.append(dict(prev_item))
                if len(self.prev_items) > 15:
                    self.prev_items = self.prev_items[-15:]

        if force_item is not None:
            item = force_item
        else:
            self.ensure_upcoming()
            if self._should_pick_priority(self.priority_queue, self.upcoming_auto, self.requests_since_auto):
                item = self.priority_queue.pop(0)
                self.requests_since_auto += 1
            elif self.upcoming_auto:
                item = self.upcoming_auto.pop(0)
                self.requests_since_auto = 0
            else:
                return None

        self.current_item = item
        self.extended_to_end = False
        self.current_liked = False
        self.current_started_at = time.time()
        self.lyrics_offset = float((self.library.get(item["track_id"]) or {}).get("lyrics_offset") or 0.0)
        self.progress_sec = item["start_sec"]
        self.play_nonce += 1
        self.paused = False

        if item["track_id"] not in self.played_ids:
            self.played_ids.append(item["track_id"])
        self.played_timestamps[item["track_id"]] = time.time()
        self.last_langs = (self.last_langs + [item.get("lang", "en")])[-4:]
        self.stats.record_play_start(item)

        if item.get("banner"):
            self.banner = {"text": item["banner"], "until": time.time() + 6.5}
        elif item.get("requested_by"):
            who = item["requested_by"]
            prefix = "🎶 Заказ из зала" if who in ("Гость", "Зал", "") else f"🎶 Заказ от {who}"
            self.banner = {
                "text": f"{prefix}: {item['artist']} — {item['title']}",
                "until": time.time() + 6.5,
            }

        self.next_item = None
        self.ensure_next_item()
        self.save_runtime_state()
        return self.current_item

    def play_previous(self) -> dict[str, Any] | None:
        """Return to the previously played track (⏮ Prev)."""
        if not self.prev_items:
            return None
        prev = self.prev_items.pop()
        # Re-build fresh uid so TV always crossfades cleanly back to it
        track = self.library.get(prev["track_id"])
        if track:
            prev = self._build_queue_item(
                track,
                requested_by=prev.get("requested_by"),
                mode_override=prev.get("mode", "full"),
                is_priority=False,
            )
        else:
            prev["uid"] = uuid.uuid4().hex[:10]
        return self.start_or_advance(force_item=prev, was_manual_skip=False, push_history=False)

    def reroll_next(self) -> dict[str, Any] | None:
        """Drop first autopilot upcoming track and roll a fresh one."""
        if self.priority_queue:
            return self.priority_queue[0]
        if self.upcoming_auto:
            self.upcoming_auto.pop(0)
        self.ensure_upcoming()
        self.ensure_next_item()
        return self.next_item

    def set_current_cue(self, kind: str, sec: float | None = None) -> bool:
        """Manually adjust chorus_start or end_sec for the currently playing track and persist it."""
        if not self.current_item:
            return False
        tid = self.current_item["track_id"]
        track = self.library.get(tid)
        if not track:
            return False
        pos = round(float(sec if sec is not None else self.progress_sec), 1)
        dur = float(track.get("duration") or self.current_item.get("duration") or 180.0)
        if kind == "chorus":
            pos = max(0.0, min(dur - 15.0, pos))
            track["chorus_start"] = pos
            self.current_item["chorus_start"] = pos
        elif kind == "end":
            pos = max(float(self.current_item.get("start_sec", 0.0)) + 15.0, min(dur, pos))
            track["custom_end"] = pos
            self.current_item["end_sec"] = pos
        elif kind == "reset":
            track.pop("custom_end", None)
            s, e = compute_segment(track, self.current_item.get("mode", "full"), self.settings.get("mode_durations", {}))
            self.current_item["start_sec"] = s
            self.current_item["end_sec"] = e
        self._persist_library()
        return True

    def extend_current_to_end(self) -> bool:
        if not self.current_item:
            return False
        if not self.extended_to_end:
            self.stats.record_extend_full(self.current_item)
        self.extended_to_end = True
        self.current_item["end_sec"] = self.current_item["outro_start"]
        self.current_item["mode"] = "full"
        return True

    def like_current_track(self) -> bool:
        if not self.current_item or self.current_liked:
            return False
        self.current_liked = True
        self.stats.record_dj_like(self.current_item)
        return True

    def set_mood(self, mood_id: str) -> None:
        if mood_id not in MOOD_PRESETS:
            return
        self.mood = mood_id
        if MOOD_PRESETS[mood_id].get("require_lyrics"):
            self.karaoke_enabled = True
        self.upcoming_auto = []
        self.ensure_next_item()
        self.save_runtime_state()

    def insert_one_by_mood(self, mood_id: str) -> dict[str, Any] | None:
        """Insert a single track matching mood_id as the very next song without changing autopilot mood."""
        if mood_id not in MOOD_PRESETS or mood_id == "autopilot":
            return None
        exclude = {q["track_id"] for q in self.priority_queue}
        if self.current_item:
            exclude.add(self.current_item["track_id"])
        track, wave_mode = self._pick_auto_track(exclude, mood_override=mood_id)
        if not track:
            return None
        if MOOD_PRESETS[mood_id].get("require_lyrics"):
            self.karaoke_enabled = True
        return self.enqueue_priority(track, position="next", mode_override=wave_mode)

    def set_playback_mode(self, mode: str) -> None:
        if mode not in ("auto", "full", "dance", "popurri", "reels"):
            return
        self.playback_mode = mode
        for item in self.upcoming_auto:
            if item["track_id"] in self.library:
                t = self.library[item["track_id"]]
                eff = self._resolve_mode(t)
                s, e = compute_segment(t, eff, self.settings.get("mode_durations", {}))
                item["mode"] = eff
                item["start_sec"] = s
                item["end_sec"] = e
        self.ensure_next_item()
        self.save_runtime_state()

    def enqueue_priority(
        self,
        track: dict[str, Any],
        *,
        requested_by: str | None = None,
        position: str = "next",  # next | back
        mode_override: str | None = None,
        banner: str | None = None,
    ) -> dict[str, Any]:
        item = self._build_queue_item(
            track,
            requested_by=requested_by,
            mode_override=mode_override,
            banner=banner,
            is_priority=True,
        )
        if position == "next":
            item["urgent"] = True
            self.priority_queue.insert(0, item)
        else:
            item["urgent"] = False
            self.priority_queue.append(item)
        self.ensure_next_item()
        self.save_runtime_state()
        return item

    def remove_priority(self, uid: str) -> bool:
        before = len(self.priority_queue)
        self.priority_queue = [q for q in self.priority_queue if q["uid"] != uid]
        if len(self.priority_queue) != before:
            self.next_item = None
            self.ensure_next_item()
            self.save_runtime_state()
            return True
        return False

    # --- Guest Requests & Voting ---

    def submit_guest_request(
        self,
        *,
        guest_id: str,
        guest_name: str,
        source: str,
        track_id: str,
        artist: str,
        title: str,
        url: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        now = time.time()
        clean_name = (guest_name or "Гость").strip()[:30] or "Гость"

        # If same song is already pending -> convert into upvote!
        norm_key = f"{artist.lower().strip()}|{title.lower().strip()}"
        for req in self.guest_requests:
            if req["status"] == "pending":
                req_key = f"{req['artist'].lower().strip()}|{req['title'].lower().strip()}"
                if req["track_id"] == track_id or req_key == norm_key:
                    if guest_id not in req["votes"]:
                        req["votes"].append(guest_id)
                        blk = (self.library.get(req["track_id"]) or self.seed_tracks.get(req["track_id"]) or {}).get("block", "request")
                        self.stats.record_guest_vote(
                            track_id=req["track_id"],
                            artist=req["artist"],
                            title=req["title"],
                            block=blk,
                        )
                        self.save_runtime_state()
                        return req, "Песня уже в списке — твой голос 🔥 +1 засчитан!"
                    return req, "Ты уже голосовал(а) за эту песню!"

        # Anti-spam checks
        cooldown = int(self.settings.get("guest_cooldown_sec", 300))
        last_ts = self.guest_cooldowns.get(guest_id, 0.0)
        if now - last_ts < cooldown:
            left = int(cooldown - (now - last_ts))
            mins = left // 60
            secs = left % 60
            return None, f"Подожди {mins}м {secs:02d}с перед новой заявкой (а пока можно голосовать 🔥 за чужие!)."

        max_pend = int(self.settings.get("max_pending_per_guest", 2))
        my_pending = sum(1 for r in self.guest_requests if r["status"] == "pending" and r["guest_id"] == guest_id)
        if my_pending >= max_pend:
            return None, "У тебя уже есть активные заявки на рассмотрении — дождись решения диджея!"

        req = {
            "id": uuid.uuid4().hex[:10],
            "guest_id": guest_id,
            "guest_name": clean_name,
            "source": source,
            "track_id": track_id,
            "artist": artist,
            "title": title,
            "url": url,
            "votes": [guest_id],
            "status": "pending",  # pending | downloading | approved | rejected
            "created_at": now,
        }
        self.guest_requests.append(req)
        self.guest_cooldowns[guest_id] = now
        blk = (self.library.get(track_id) or self.seed_tracks.get(track_id) or {}).get("block", "request")
        self.stats.record_guest_request(
            track_id=track_id,
            artist=artist,
            title=title,
            block=blk,
            source=source,
            url=url,
        )
        self.save_runtime_state()
        return req, "Заявка отправлена диджею! 🎄"

    def toggle_vote(self, req_id: str, guest_id: str) -> dict[str, Any] | None:
        for req in self.guest_requests:
            if req["id"] == req_id and req["status"] == "pending":
                if guest_id in req["votes"]:
                    if len(req["votes"]) > 1:
                        req["votes"].remove(guest_id)
                else:
                    req["votes"].append(guest_id)
                    blk = (self.library.get(req["track_id"]) or self.seed_tracks.get(req["track_id"]) or {}).get("block", "request")
                    self.stats.record_guest_vote(
                        track_id=req["track_id"],
                        artist=req["artist"],
                        title=req["title"],
                        block=blk,
                    )
                self.save_runtime_state()
                return req
        return None

    def get_pending_requests(self) -> list[dict[str, Any]]:
        pending = [r for r in self.guest_requests if r["status"] in ("pending", "downloading")]
        pending.sort(key=lambda r: (-len(r.get("votes", [])), r.get("created_at", 0)))
        return pending

    def get_public_state(self) -> dict[str, Any]:
        phase_label, _, _ = self.current_schedule_phase()
        banner = self.banner
        if banner and time.time() > banner.get("until", 0):
            self.banner = None
            banner = None

        lyrics = []
        if self.current_item and self.karaoke_enabled:
            lyrics = get_cached_lyrics(self.current_item["track_id"])

        upcoming = self.get_combined_upcoming(16)
        self.next_item = upcoming[0] if upcoming else None

        return {
            "party_title": self.settings.get("party_title", "Включи Би-2"),
            "mood": self.mood,
            "mood_label": MOOD_PRESETS.get(self.mood, {}).get("label", self.mood),
            "mood_presets": {k: v["label"] for k, v in MOOD_PRESETS.items()},
            "phase_label": phase_label,
            "playback_mode": self.playback_mode,
            "interleave_mode": self.interleave_mode,
            "paused": self.paused,
            "ducked": self.ducked,
            "duck_volume": self.settings.get("duck_volume", 0.15),
            "volume": self.volume,
            "crossfade_sec": self.crossfade_sec,
            "karaoke_enabled": self.karaoke_enabled,
            "adaptive_vibe": bool(self.settings.get("adaptive_vibe", True)),
            "schedule_mode": str(self.settings.get("schedule_mode", "auto")),
            "nye_schedule_active": self._is_nye_window(),
            "extended_to_end": self.extended_to_end,
            "current_liked": self.current_liked,
            "current": self.current_item,
            "prev_item": self.prev_items[-1] if self.prev_items else None,
            "next": self.next_item,
            "progress_sec": round(self.progress_sec, 2),
            "play_nonce": self.play_nonce,
            "lyrics_offset": round(self.lyrics_offset, 1),
            "priority_queue": self.priority_queue,
            "upcoming": upcoming,
            "pending_requests": self.get_pending_requests(),
            "recent_requests": self.guest_requests[-15:][::-1],
            "banner": banner,
            "lyrics": lyrics,
            "library_count": len(self.library),
            "seed_count": len(self.seed_tracks),
            "played_count": len(self.played_ids),
            "banned_count": len(self.settings.get("banned_ids", [])),
            "blocks_meta": self.blocks_meta,
            "tv_connected": self.tv_connected,
            "special_buttons": [
                {"id": b["id"], "label": b["label"]}
                for b in self.settings.get("special_buttons", [])
            ],
            "co_djs": self.list_co_djs(),
            "co_dj_active": bool(self.list_co_djs()),
            "server_time": datetime.now().strftime("%H:%M"),
        }

    def list_co_djs(self) -> list[dict[str, str]]:
        djs = list(self.settings.get("co_djs") or [])
        legacy_pin = str(self.settings.get("co_dj_pin", "")).strip()
        if legacy_pin and not any(d.get("pin") == legacy_pin for d in djs):
            djs.append({"name": self.settings.get("co_dj_name", "Второй диджей"), "pin": legacy_pin})
        return djs

    def add_co_dj(self, name: str, pin: str) -> None:
        pin = pin.strip()
        name = (name or "Диджей").strip()[:24] or "Диджей"
        if not pin:
            return
        djs = [d for d in self.list_co_djs() if d.get("pin") != pin]
        djs.append({"name": name, "pin": pin})
        self.settings["co_djs"] = djs
        self.settings["co_dj_pin"] = ""
        save_settings(self.settings)

    def remove_co_dj(self, pin: str) -> None:
        pin = pin.strip()
        djs = [d for d in self.list_co_djs() if d.get("pin") != pin]
        self.settings["co_djs"] = djs
        if str(self.settings.get("co_dj_pin", "")).strip() == pin:
            self.settings["co_dj_pin"] = ""
        save_settings(self.settings)

    def update_co_dj(self, pin: str, name: str = "Второй диджей") -> None:
        pin = pin.strip()
        if pin:
            self.add_co_dj(name, pin)
        else:
            self.settings["co_djs"] = []
            self.settings["co_dj_pin"] = ""
            save_settings(self.settings)

    def toggle_ban(self, track_id: str) -> bool:
        banned = list(self.settings.get("banned_ids", []))
        if track_id in banned:
            banned.remove(track_id)
            is_banned = False
        else:
            banned.append(track_id)
            is_banned = True
        self.settings["banned_ids"] = banned
        save_settings(self.settings)
        # If banned track was queued as next autopilot track, reroll it
        if is_banned and self.next_item and not self.next_item.get("is_priority") and self.next_item["track_id"] == track_id:
            self.reroll_next()
        return is_banned

    def batch_ban_group(self, group_tag: str, ban: bool) -> int:
        """Ban or unban all tracks belonging to an imported playlist tag."""
        banned = set(self.settings.get("banned_ids", []))
        affected = 0
        all_tracks = {**self.seed_tracks, **self.library}
        for tid, t in all_tracks.items():
            if group_tag in (t.get("tags") or []):
                if ban:
                    banned.add(tid)
                else:
                    banned.discard(tid)
                affected += 1
        self.settings["banned_ids"] = sorted(banned)
        save_settings(self.settings)
        if ban and self.next_item and not self.next_item.get("is_priority") and self.next_item["track_id"] in banned:
            self.reroll_next()
        return affected

    def get_imported_groups_summary(self) -> list[dict[str, Any]]:
        groups_meta = list(self.settings.get("imported_groups") or [])
        banned = set(self.settings.get("banned_ids", []))
        all_tracks = {**self.seed_tracks, **self.library}
        out = []
        for g in groups_meta:
            tag = g.get("tag", "")
            matched = [tid for tid, t in all_tracks.items() if tag in (t.get("tags") or [])]
            banned_cnt = sum(1 for tid in matched if tid in banned)
            out.append({
                "tag": tag,
                "label": g.get("label", tag),
                "total": len(matched),
                "banned": banned_cnt,
            })
        return out

    def add_track_permanently(self, track: dict[str, Any], block: str) -> None:
        track["block"] = block if block in self.blocks_meta else "singalong"
        self.add_track_to_library(track)
        self.seed_tracks[track["id"]] = {
            "id": track["id"],
            "artist": track["artist"],
            "title": track["title"],
            "block": track["block"],
            "lang": track.get("lang", "ru"),
            "default_mode": track.get("default_mode", "dance"),
            "tags": track.get("tags", ["custom"]),
            "search_query": f"{track['artist']} - {track['title']} official audio",
            "karaoke": bool(track.get("has_lyrics")),
            "easter_egg": None,
        }
        if SEED_PATH.exists():
            seed_payload = {"blocks": self.blocks_meta, "tracks": list(self.seed_tracks.values())}
            SEED_PATH.write_text(json.dumps(seed_payload, ensure_ascii=False, indent=2), encoding="utf-8")
