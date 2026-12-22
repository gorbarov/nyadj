"""Persistent party telemetry & adaptive vibe engine (never cleared by history reset)."""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import STATS_PATH


def _track_score(rec: dict[str, Any]) -> float:
    return round(
        rec.get("extends", 0) * 4.0
        + rec.get("dj_likes", 0) * 4.0
        + rec.get("votes", 0) * 2.0
        + rec.get("requests", 0) * 2.0
        + rec.get("completions", 0) * 1.0
        - rec.get("early_skips", 0) * 3.0,
        1,
    )


class PartyStats:
    """Append-friendly persistent analytics stored in party_stats.json."""

    def __init__(self, path: Path = STATS_PATH, start_date: str = "2026-12-31") -> None:
        self.path = path
        self.start_date = start_date
        self.data: dict[str, Any] = {
            "version": 1,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "tracks": {},
            "blocks": {},
            "hourly": {},
            "youtube_discoveries": [],
            "events": [],
        }
        self.load()

    def is_recording_active(self, now: datetime | None = None) -> bool:
        """Only record persistent stats starting from start_date (e.g. 2026-12-31) so pre-party tests stay clean."""
        if not self.start_date:
            return True
        try:
            parts = [int(x) for x in self.start_date.split("-")]
            cutoff = datetime(parts[0], parts[1], parts[2], 0, 0, 0)
            return (now or datetime.now()) >= cutoff
        except Exception:
            return True

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key in ("tracks", "blocks", "hourly"):
                    if isinstance(raw.get(key), dict):
                        self.data[key] = raw[key]
                for key in ("youtube_discoveries", "events"):
                    if isinstance(raw.get(key), list):
                        self.data[key] = raw[key]
                if raw.get("created_at"):
                    self.data["created_at"] = raw["created_at"]
        except Exception:
            pass

    def save(self) -> None:
        try:
            self.data["updated_at"] = datetime.now().isoformat(timespec="seconds")
            # Cap raw event log at 2000 entries to stay tiny & fast
            if len(self.data["events"]) > 2000:
                self.data["events"] = self.data["events"][-2000:]
            self.path.write_text(
                json.dumps(self.data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _ensure_track(
        self,
        track_id: str,
        artist: str = "",
        title: str = "",
        block: str = "request",
        lang: str = "ru",
        source: str = "library",
    ) -> dict[str, Any]:
        tracks = self.data["tracks"]
        rec = tracks.get(track_id)
        if not rec:
            rec = {
                "id": track_id,
                "artist": artist,
                "title": title,
                "block": block or "request",
                "lang": lang or "ru",
                "source": source,
                "plays": 0,
                "completions": 0,
                "early_skips": 0,
                "extends": 0,
                "dj_likes": 0,
                "requests": 0,
                "votes": 0,
                "total_listen_sec": 0.0,
                "last_played_at": 0.0,
            }
            tracks[track_id] = rec
        else:
            if artist and not rec.get("artist"):
                rec["artist"] = artist
            if title and not rec.get("title"):
                rec["title"] = title
            if block and rec.get("block") in ("", "request") and block != "request":
                rec["block"] = block
        return rec

    def _ensure_block(self, block: str) -> dict[str, Any]:
        blk = block or "request"
        blocks = self.data["blocks"]
        if blk not in blocks:
            blocks[blk] = {
                "plays": 0,
                "completions": 0,
                "early_skips": 0,
                "extends": 0,
                "dj_likes": 0,
                "requests": 0,
                "votes": 0,
            }
        return blocks[blk]

    def _ensure_hour(self, ts: float | None = None) -> tuple[str, dict[str, Any]]:
        dt = datetime.fromtimestamp(ts or time.time())
        key = dt.strftime("%Y-%m-%d %H:00")
        hourly = self.data["hourly"]
        if key not in hourly:
            hourly[key] = {
                "plays": 0,
                "extends": 0,
                "dj_likes": 0,
                "early_skips": 0,
                "requests": 0,
                "votes": 0,
                "blocks": {},
            }
        return key, hourly[key]

    def _push_event(
        self,
        ev_type: str,
        *,
        track_id: str,
        artist: str,
        title: str,
        block: str,
        detail: str = "",
    ) -> None:
        now = time.time()
        hour_key, _ = self._ensure_hour(now)
        self.data["events"].append({
            "ts": round(now, 1),
            "hour": hour_key,
            "type": ev_type,
            "track_id": track_id,
            "artist": artist,
            "title": title,
            "block": block or "request",
            "detail": detail,
        })

    # --- Recording hooks ---

    def record_play_start(self, item: dict[str, Any]) -> None:
        if not self.is_recording_active():
            return
        tid = str(item.get("track_id", ""))
        if not tid:
            return
        artist = str(item.get("artist", ""))
        title = str(item.get("title", ""))
        block = str(item.get("block", "request"))
        lang = str(item.get("lang", "ru"))
        src = "youtube_request" if tid.startswith(("yt_", "req_")) else "library"

        rec = self._ensure_track(tid, artist, title, block, lang, src)
        rec["plays"] += 1
        rec["last_played_at"] = round(time.time(), 1)

        blk = self._ensure_block(block)
        blk["plays"] += 1

        _, hr = self._ensure_hour()
        hr["plays"] += 1
        hr["blocks"][block] = hr["blocks"].get(block, 0) + 1

        self._push_event("play", track_id=tid, artist=artist, title=title, block=block)
        self.save()

    def record_track_finish(
        self,
        item: dict[str, Any],
        *,
        played_sec: float,
        was_manual_skip: bool,
    ) -> None:
        if not self.is_recording_active():
            return
        tid = str(item.get("track_id", ""))
        if not tid:
            return
        artist = str(item.get("artist", ""))
        title = str(item.get("title", ""))
        block = str(item.get("block", "request"))
        lang = str(item.get("lang", "ru"))

        rec = self._ensure_track(tid, artist, title, block, lang)
        listened = max(0.0, float(played_sec))
        rec["total_listen_sec"] = round(rec.get("total_listen_sec", 0.0) + listened, 1)

        blk = self._ensure_block(block)
        _, hr = self._ensure_hour()

        # Early manual skip (< 35s listened) -> negative signal
        if was_manual_skip and listened < 35.0:
            rec["early_skips"] += 1
            blk["early_skips"] += 1
            hr["early_skips"] += 1
            self._push_event(
                "early_skip",
                track_id=tid,
                artist=artist,
                title=title,
                block=block,
                detail=f"{int(listened)}s",
            )
        elif listened >= 30.0 or not was_manual_skip:
            rec["completions"] += 1
            blk["completions"] += 1
            self._push_event(
                "complete",
                track_id=tid,
                artist=artist,
                title=title,
                block=block,
                detail=f"{int(listened)}s",
            )
        self.save()

    def record_extend_full(self, item: dict[str, Any]) -> None:
        if not self.is_recording_active():
            return
        tid = str(item.get("track_id", ""))
        if not tid:
            return
        artist = str(item.get("artist", ""))
        title = str(item.get("title", ""))
        block = str(item.get("block", "request"))
        lang = str(item.get("lang", "ru"))

        rec = self._ensure_track(tid, artist, title, block, lang)
        rec["extends"] += 1
        self._ensure_block(block)["extends"] += 1
        _, hr = self._ensure_hour()
        hr["extends"] += 1
        self._push_event("extend", track_id=tid, artist=artist, title=title, block=block)
        self.save()

    def record_dj_like(self, item: dict[str, Any]) -> None:
        if not self.is_recording_active():
            return
        tid = str(item.get("track_id", ""))
        if not tid:
            return
        artist = str(item.get("artist", ""))
        title = str(item.get("title", ""))
        block = str(item.get("block", "request"))
        lang = str(item.get("lang", "ru"))

        rec = self._ensure_track(tid, artist, title, block, lang)
        rec["dj_likes"] += 1
        self._ensure_block(block)["dj_likes"] += 1
        _, hr = self._ensure_hour()
        hr["dj_likes"] += 1
        self._push_event("dj_like", track_id=tid, artist=artist, title=title, block=block)
        self.save()

    def record_guest_request(
        self,
        *,
        track_id: str,
        artist: str,
        title: str,
        block: str,
        source: str,
        url: str | None = None,
    ) -> None:
        if not self.is_recording_active():
            return
        rec = self._ensure_track(track_id, artist, title, block, source=source)
        rec["requests"] += 1
        rec["votes"] += 1
        blk = self._ensure_block(block)
        blk["requests"] += 1
        blk["votes"] += 1
        _, hr = self._ensure_hour()
        hr["requests"] += 1
        hr["votes"] += 1
        self._push_event("request", track_id=track_id, artist=artist, title=title, block=block, detail=source)

        if source == "youtube":
            existing = next((d for d in self.data["youtube_discoveries"] if d["track_id"] == track_id), None)
            if existing:
                existing["votes"] = existing.get("votes", 1) + 1
                existing["ts"] = round(time.time(), 1)
            else:
                self.data["youtube_discoveries"].insert(0, {
                    "track_id": track_id,
                    "artist": artist,
                    "title": title,
                    "url": url or "",
                    "votes": 1,
                    "ts": round(time.time(), 1),
                })
        self.save()

    def record_guest_vote(self, *, track_id: str, artist: str, title: str, block: str) -> None:
        if not self.is_recording_active():
            return
        rec = self._ensure_track(track_id, artist, title, block)
        rec["votes"] += 1
        self._ensure_block(block)["votes"] += 1
        _, hr = self._ensure_hour()
        hr["votes"] += 1
        for d in self.data["youtube_discoveries"]:
            if d["track_id"] == track_id:
                d["votes"] = d.get("votes", 1) + 1
                break
        self._push_event("vote", track_id=track_id, artist=artist, title=title, block=block)
        self.save()

    # --- Adaptive Vibe Engine ---

    def get_recent_block_weights(self, window_sec: float = 3600.0) -> dict[str, float]:
        """Return soft block weight multipliers [0.45 .. 2.2] from the last hour of party activity."""
        cutoff = time.time() - window_sec
        raw_scores: dict[str, float] = {}
        deltas = {
            "extend": 3.0,
            "dj_like": 3.0,
            "request": 2.0,
            "vote": 1.5,
            "complete": 0.4,
            "early_skip": -2.5,
        }
        for ev in self.data["events"]:
            if ev.get("ts", 0) < cutoff:
                continue
            blk = ev.get("block", "")
            if not blk or blk == "request":
                continue
            delta = deltas.get(ev.get("type", ""), 0.0)
            if delta:
                raw_scores[blk] = raw_scores.get(blk, 0.0) + delta

        weights: dict[str, float] = {}
        for blk, sc in raw_scores.items():
            # Smooth bounded multiplier: 0 -> 1.0, +6 -> 2.2, -5 -> 0.45
            w = 1.0 + sc * 0.2
            weights[blk] = round(max(0.45, min(2.2, w)), 2)
        return weights

    # --- Dashboard Summary ---

    def get_summary(self, blocks_meta: dict[str, Any] | None = None) -> dict[str, Any]:
        meta = blocks_meta or {}
        tracks_list = []
        for rec in self.data["tracks"].values():
            item = dict(rec)
            item["score"] = _track_score(rec)
            bmeta = meta.get(item.get("block", ""), {})
            item["block_label"] = (
                f"{bmeta.get('emoji', '🎵')} {bmeta.get('name', item.get('block', ''))}".strip()
                if bmeta else ("🎁 Заказ из зала" if item.get("block") == "request" else item.get("block", ""))
            )
            tracks_list.append(item)

        top_hits = sorted(
            [t for t in tracks_list if t["score"] > 0 or t["plays"] > 0],
            key=lambda x: (-x["score"], -x["extends"], -x["votes"], -x["plays"]),
        )[:25]

        skipped = sorted(
            [t for t in tracks_list if t.get("early_skips", 0) > 0],
            key=lambda x: (-x["early_skips"], x["score"]),
        )[:20]

        blocks_summary = []
        recent_weights = self.get_recent_block_weights(3600.0)
        for bid, st in self.data["blocks"].items():
            bmeta = meta.get(bid, {})
            label = (
                f"{bmeta.get('emoji', '🎵')} {bmeta.get('name', bid)}".strip()
                if bmeta else ("🎁 Заказ из зала" if bid == "request" else bid)
            )
            score = _track_score(st)
            blocks_summary.append({
                "id": bid,
                "label": label,
                "score": score,
                "recent_weight": recent_weights.get(bid, 1.0),
                **st,
            })
        blocks_summary.sort(key=lambda x: (-x["score"], -x["plays"]))

        hourly_list = []
        for hkey in sorted(self.data["hourly"].keys()):
            hv = self.data["hourly"][hkey]
            top_blk = sorted((hv.get("blocks") or {}).items(), key=lambda kv: -kv[1])[:2]
            top_blk_labels = []
            for bid, cnt in top_blk:
                bmeta = meta.get(bid, {})
                top_blk_labels.append(f"{bmeta.get('emoji', '🎵')} {bmeta.get('name', bid).split('(')[0].strip()} ({cnt})")
            hourly_list.append({
                "hour": hkey,
                "short_hour": hkey[-5:],
                "plays": hv.get("plays", 0),
                "extends": hv.get("extends", 0),
                "dj_likes": hv.get("dj_likes", 0),
                "early_skips": hv.get("early_skips", 0),
                "requests": hv.get("requests", 0),
                "votes": hv.get("votes", 0),
                "top_blocks": top_blk_labels,
            })

        totals = {
            "plays": sum(t.get("plays", 0) for t in tracks_list),
            "unique_tracks": sum(1 for t in tracks_list if t.get("plays", 0) > 0),
            "extends": sum(t.get("extends", 0) for t in tracks_list),
            "dj_likes": sum(t.get("dj_likes", 0) for t in tracks_list),
            "early_skips": sum(t.get("early_skips", 0) for t in tracks_list),
            "requests": sum(t.get("requests", 0) for t in tracks_list),
            "votes": sum(t.get("votes", 0) for t in tracks_list),
            "youtube_discoveries": len(self.data["youtube_discoveries"]),
        }

        return {
            "recording_active": self.is_recording_active(),
            "stats_start_date": self.start_date,
            "created_at": self.data.get("created_at"),
            "updated_at": self.data.get("updated_at"),
            "totals": totals,
            "recent_weights": recent_weights,
            "top_hits": top_hits,
            "skipped": skipped,
            "youtube_discoveries": self.data["youtube_discoveries"][:40],
            "blocks": blocks_summary,
            "hourly": hourly_list[-24:],
        }
