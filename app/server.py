"""FastAPI + WebSocket server for Включи Би-2 (NY AutoDJ)."""
from __future__ import annotations

import asyncio
import io
import json
import os
import time
from typing import Any

import httpx
import segno
from fastapi import FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .autodj import AutoDJState
from .config import DATA_DIR, MEDIA_DIR, STATIC_DIR, get_local_ip, save_settings
from .downloader import invalidate_preview_cache, prepare_on_demand_track, resolve_preview_stream, search_youtube
from .importer import PlaylistImportManager
import json

import_mgr = PlaylistImportManager()

REVIEW_PATH = DATA_DIR / "review_votes.json"


def _load_review() -> dict[str, Any]:
    if REVIEW_PATH.exists():
        try:
            return json.loads(REVIEW_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"votes": {}, "suggestions": []}


def _save_review(data: dict[str, Any]) -> None:
    REVIEW_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

app = FastAPI(title="Включи Би-2 • Новогодний Автодиджей")
state = AutoDJState()


class ConnectionHub:
    def __init__(self) -> None:
        self.clients: dict[WebSocket, str] = {}

    async def connect(self, ws: WebSocket, role: str) -> None:
        await ws.accept()
        self.clients[ws] = role
        if role == "tv":
            state.tv_connected = True
            await self.broadcast_state()

    def disconnect(self, ws: WebSocket) -> None:
        role = self.clients.pop(ws, None)
        if role == "tv":
            state.tv_connected = any(r == "tv" for r in self.clients.values())

    async def broadcast(self, message: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self.clients.keys()):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)

    async def broadcast_state(self) -> None:
        await self.broadcast({"type": "state", "data": state.get_public_state()})

    async def send_to_tv(self, message: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws, role in list(self.clients.items()):
            if role != "tv":
                continue
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


hub = ConnectionHub()


# --- Auth helper ---

def check_admin_pin(pin: str | None, require_owner: bool = False) -> str:
    if not pin:
        raise HTTPException(status_code=401, detail="Нужен PIN-код диджея")
    owner_pin = str(state.settings.get("admin_pin", "2027"))
    if pin == owner_pin:
        return "owner"
    if not require_owner:
        for dj in state.list_co_djs():
            if str(dj.get("pin", "")).strip() == pin:
                return "co_dj"
    raise HTTPException(status_code=403, detail="Неверный PIN-код")


# --- Static & Pages ---

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _serve_page(filename: str) -> HTMLResponse:
    path = STATIC_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"Missing page {filename}")
    return HTMLResponse(path.read_text(encoding="utf-8"))


@app.get("/", response_class=HTMLResponse)
async def home_page() -> HTMLResponse:
    return _serve_page("index.html")


@app.get("/tv", response_class=HTMLResponse)
async def tv_page() -> HTMLResponse:
    return _serve_page("tv.html")


@app.get("/admin", response_class=HTMLResponse)
async def admin_page() -> HTMLResponse:
    return _serve_page("admin.html")


@app.get("/guest", response_class=HTMLResponse)
async def guest_page() -> HTMLResponse:
    return _serve_page("guest.html")


@app.get("/review", response_class=HTMLResponse)
async def review_page() -> HTMLResponse:
    return _serve_page("review.html")


@app.get("/stats", response_class=HTMLResponse)
async def stats_page() -> HTMLResponse:
    return _serve_page("stats.html")


@app.get("/favicon.ico")
async def favicon() -> FileResponse:
    return FileResponse(STATIC_DIR / "icon-192.png", media_type="image/png")


@app.get("/sw.js")
async def service_worker() -> Response:
    sw_path = STATIC_DIR / "sw.js"
    return Response(
        content=sw_path.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


# --- Media & QR ---

@app.get("/media/{track_id}")
async def serve_media(track_id: str) -> FileResponse:
    track = state.library.get(track_id)
    if not track or not track.get("file"):
        raise HTTPException(status_code=404, detail="Track audio file not found")
    full_path = MEDIA_DIR / track["file"]
    if not full_path.exists():
        raise HTTPException(status_code=404, detail="Audio file missing on disk")
    return FileResponse(full_path, media_type="audio/mpeg")


@app.get("/api/preview")
async def preview_audio(
    request: Request,
    track_id: str = Query(""),
    url: str = Query(""),
    q: str = Query(""),
):
    """Stream audio preview directly to DJ/guest device (works even for YouTube without client VPN)."""
    if track_id and track_id in state.library:
        track = state.library[track_id]
        full_path = MEDIA_DIR / track["file"]
        if full_path.exists():
            return FileResponse(full_path, media_type="audio/mpeg")

    target = url.strip() or q.strip()
    if not target and track_id and track_id in state.seed_tracks:
        st = state.seed_tracks[track_id]
        target = st.get("search_query") or f"{st['artist']} - {st['title']}"
    if not target:
        raise HTTPException(status_code=404, detail="Нечего прослушать")

    info = await resolve_preview_stream(target)
    if not info:
        raise HTTPException(status_code=502, detail="Не удалось получить превью с YouTube")

    CHUNK_WINDOW = 524288  # 512 KB bounded Range avoids YouTube's 40 KB/s single-GET throttle

    def _base_headers(stream_info: dict[str, Any]) -> dict[str, str]:
        h: dict[str, str] = {"User-Agent": "Mozilla/5.0"}
        if isinstance(stream_info.get("headers"), dict):
            for hk in ("User-Agent", "Accept", "Accept-Language", "Referer"):
                if hk in stream_info["headers"]:
                    h[hk] = str(stream_info["headers"][hk])
        return h

    def _parse_range(raw: str | None, total: int) -> tuple[int, int, bool]:
        if not raw or not raw.startswith("bytes="):
            return 0, (total - 1 if total > 0 else CHUNK_WINDOW - 1), False
        spec = raw[6:].split(",")[0].strip()
        s_str, _, e_str = spec.partition("-")
        start = int(s_str) if s_str.isdigit() else 0
        if e_str.isdigit():
            end = int(e_str)
            if total > 0:
                end = min(end, total - 1)
        else:
            end = (total - 1) if total > 0 else (start + CHUNK_WINDOW - 1)
        return start, max(start, end), True

    async def _fetch_first_chunk(stream_info: dict[str, Any]):
        hdrs = _base_headers(stream_info)
        total = int(stream_info.get("filesize") or 0)
        start, req_end, is_range = _parse_range(request.headers.get("range"), total)
        first_end = min(start + CHUNK_WINDOW - 1, req_end) if total > 0 or is_range else (start + CHUNK_WINDOW - 1)
        hdrs["Range"] = f"bytes={start}-{first_end}"
        c = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(local_address="0.0.0.0"),
            timeout=httpx.Timeout(15.0, read=20.0),
            follow_redirects=True,
        )
        r = await c.get(stream_info["url"], headers=hdrs)
        return c, r, start, req_end, is_range, total

    client, first_resp, start, req_end, is_range, total = await _fetch_first_chunk(info)
    if first_resp.status_code >= 400:
        await client.aclose()
        invalidate_preview_cache(target)
        info = await resolve_preview_stream(target)
        if not info:
            raise HTTPException(status_code=502, detail="Источник превью недоступен")
        client, first_resp, start, req_end, is_range, total = await _fetch_first_chunk(info)
        if first_resp.status_code >= 400:
            await client.aclose()
            raise HTTPException(status_code=502, detail="Источник превью недоступен")

    # Learn exact total file size from upstream Content-Range: bytes 0-524287/2882700
    cr = first_resp.headers.get("content-range", "")
    if "/" in cr:
        tot_part = cr.rsplit("/", 1)[-1].strip()
        if tot_part.isdigit():
            total = int(tot_part)
            info["filesize"] = total
            if not is_range or not request.headers.get("range", "").split("-")[-1].strip().isdigit():
                req_end = total - 1

    first_bytes = first_resp.content
    content_type = first_resp.headers.get("content-type", info["mime"])
    resp_headers: dict[str, str] = {"Accept-Ranges": "bytes", "X-Accel-Buffering": "no"}
    if total > 0:
        req_end = min(req_end, total - 1)
        resp_headers["Content-Length"] = str(max(0, req_end - start + 1))
        if is_range:
            resp_headers["Content-Range"] = f"bytes {start}-{req_end}/{total}"
    status_code = 206 if is_range else 200
    base_hdrs = _base_headers(info)
    stream_url = info["url"]

    async def _gen():
        try:
            yield first_bytes
            pos = start + len(first_bytes)
            while pos <= req_end:
                nxt_end = min(pos + CHUNK_WINDOW - 1, req_end)
                h = {**base_hdrs, "Range": f"bytes={pos}-{nxt_end}"}
                r = await client.get(stream_url, headers=h)
                if r.status_code >= 400 or not r.content:
                    break
                yield r.content
                pos += len(r.content)
        finally:
            await client.aclose()

    return StreamingResponse(
        _gen(),
        status_code=status_code,
        media_type=content_type,
        headers=resp_headers,
    )


def _public_base_url() -> str:
    env_url = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if env_url:
        return env_url
    ip = get_local_ip()
    port = int(state.settings.get("port", 8080))
    return f"http://{ip}:{port}"


@app.get("/api/admin/offline-bundle.zip")
async def download_offline_bundle(pin: str = Query(...)) -> StreamingResponse:
    """Stream a zero-compression ZIP of the entire app + ready MP3 library + lyrics for offline fallback."""
    check_admin_pin(pin, require_owner=True)

    async def _zip_stream():
        # Stream uncompressed (-0) zip directly to stdout -> zero RAM spike on 2GB VPS!
        from .config import BASE_DIR, DATA_DIR
        cmd = [
            "python3", "-c",
            (
                "import sys, zipfile; from pathlib import Path; "
                "base, data = Path(sys.argv[1]), Path(sys.argv[2]); "
                "zf = zipfile.ZipFile(sys.stdout.buffer, 'w', compression=zipfile.ZIP_STORED); "
                "skip = {'.git', '.venv', '__pycache__', '.DS_Store'}; "
                "add = lambda p, arc: zf.write(p, arc) if p.is_file() else None; "
                "[add(f, 'nyadj/' + str(f.relative_to(base))) for f in base.rglob('*') "
                " if f.is_file() and not (set(f.parts) & skip) and not str(f.relative_to(base)).startswith('data/')]; "
                "[add(f, 'nyadj/data/' + str(f.relative_to(data))) for f in data.rglob('*') "
                " if f.is_file() and f.name != 'runtime_state.json' and '.raw.' not in f.name and '.tmp.' not in f.name]; "
                "add(base / 'data' / 'playlist_seed.json', 'nyadj/data/playlist_seed.json'); "
                "zf.close()"
            ),
            str(BASE_DIR),
            str(DATA_DIR),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert proc.stdout is not None
        try:
            while True:
                chunk = await proc.stdout.read(256 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            await proc.wait()

    return StreamingResponse(
        _zip_stream(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="nyadj-offline-bundle.zip"'},
    )


@app.get("/api/info")
async def get_network_info() -> dict[str, Any]:
    base = _public_base_url()
    ip = get_local_ip()
    port = int(state.settings.get("port", 8080))
    return {
        "ip": ip,
        "port": port,
        "guest_url": f"{base}/guest",
        "admin_url": f"{base}/admin",
        "tv_url": f"{base}/tv",
        "review_url": f"{base}/review",
    }


@app.get("/api/qr/{target}.svg")
async def get_qr_svg(target: str) -> Response:
    if target not in ("guest", "admin", "tv", "review"):
        raise HTTPException(status_code=404, detail="Unknown QR target")
    url = f"{_public_base_url()}/{target}"
    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=6, border=2, dark="#111827", light="#ffffff")
    return Response(content=buf.getvalue(), media_type="image/svg+xml")


@app.get("/api/state")
async def api_state() -> dict[str, Any]:
    state.ensure_next_item()
    return state.get_public_state()


@app.get("/api/stats")
async def api_stats() -> dict[str, Any]:
    return {
        "adaptive_vibe": bool(state.settings.get("adaptive_vibe", True)),
        **state.stats.get_summary(state.blocks_meta),
    }


@app.get("/api/stats/export")
async def api_stats_export() -> Response:
    payload = json.dumps(state.stats.data, ensure_ascii=False, indent=2)
    return Response(
        content=payload,
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="nyadj-party-stats-2027.json"'},
    )


# --- Search (Local Library + Seed + YouTube) ---

def _norm_search(text: str) -> str:
    return text.lower().replace("ё", "е").replace("!", "").replace("?", "").strip()


@app.get("/api/search")
async def api_search(
    q: str = Query(..., min_length=2),
    include_youtube: bool = Query(True),
) -> dict[str, Any]:
    ql = _norm_search(q)
    local_hits: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for t in state.library.values():
        hay = _norm_search(f"{t['artist']} {t['title']} {' '.join(t.get('tags', []))}")
        if ql in hay:
            local_hits.append({
                "source": "local",
                "id": t["id"],
                "artist": t["artist"],
                "title": t["title"],
                "duration": int(t.get("duration") or 0),
                "block": t.get("block", ""),
                "ready": True,
            })
            seen_ids.add(t["id"])

    # Also match playlist seed entries not yet downloaded
    for t in state.seed_tracks.values():
        if t["id"] in seen_ids:
            continue
        hay = _norm_search(f"{t['artist']} {t['title']}")
        if ql in hay:
            local_hits.append({
                "source": "seed",
                "id": t["id"],
                "artist": t["artist"],
                "title": t["title"],
                "duration": 0,
                "block": t.get("block", ""),
                "url": t.get("search_query", f"{t['artist']} - {t['title']}"),
                "ready": False,
            })

    yt_hits: list[dict[str, Any]] = []
    if include_youtube and len(local_hits) < 10:
        yt_hits = await search_youtube(q.strip(), limit=8)

    return {"local": local_hits[:15], "youtube": yt_hits}


# --- Guest Endpoints ---

class GuestRequestIn(BaseModel):
    guest_id: str
    guest_name: str
    source: str  # local | seed | youtube
    track_id: str
    artist: str
    title: str
    url: str | None = None


class GuestVoteIn(BaseModel):
    guest_id: str


@app.get("/api/guest/catalog")
async def api_guest_catalog(block: str = Query("hit")) -> dict[str, Any]:
    """Return browsable catalog grouped by mood/block for guests (excluding banned tracks)."""
    banned = set(state.settings.get("banned_ids", []))
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()

    for tid, t in state.library.items():
        if tid in banned:
            continue
        merged.append({
            "source": "local",
            "id": tid,
            "artist": t["artist"],
            "title": t["title"],
            "block": t.get("block", "singalong"),
            "tags": t.get("tags", []),
        })
        seen.add(tid)

    for tid, t in state.seed_tracks.items():
        if tid in banned or tid in seen:
            continue
        merged.append({
            "source": "seed",
            "id": tid,
            "artist": t["artist"],
            "title": t["title"],
            "block": t.get("block", "singalong"),
            "tags": t.get("tags", []),
            "url": t.get("search_query", f"{t['artist']} - {t['title']}"),
        })

    if block == "hit":
        filtered = [x for x in merged if "hit" in x.get("tags", []) or x["source"] == "local"]
    elif block == "all":
        filtered = merged
    else:
        filtered = [x for x in merged if x["block"] == block]

    filtered.sort(key=lambda x: (x["source"] != "local", x["artist"].lower(), x["title"].lower()))
    blocks_list = [{"id": "hit", "emoji": "🔥", "name": "Главные хиты"}]
    for bid, meta in state.blocks_meta.items():
        blocks_list.append({"id": bid, "emoji": meta.get("emoji", "🎵"), "name": meta.get("name", bid).split("(")[0].strip()})
    return {"blocks": blocks_list, "tracks": filtered[:60], "total": len(filtered)}


@app.post("/api/guest/request")
async def guest_request(body: GuestRequestIn) -> dict[str, Any]:
    req, message = state.submit_guest_request(
        guest_id=body.guest_id,
        guest_name=body.guest_name,
        source=body.source,
        track_id=body.track_id,
        artist=body.artist,
        title=body.title,
        url=body.url,
    )
    if not req:
        raise HTTPException(status_code=429, detail=message)
    await hub.broadcast_state()
    return {"ok": True, "message": message, "request": req}


@app.post("/api/guest/vote/{req_id}")
async def guest_vote(req_id: str, body: GuestVoteIn) -> dict[str, Any]:
    req = state.toggle_vote(req_id, body.guest_id)
    if not req:
        raise HTTPException(status_code=404, detail="Заявка не найдена или уже обработана")
    await hub.broadcast_state()
    return {"ok": True, "request": req}


# --- Playlist Review & Approval (/review) ---

class ReviewVoteIn(BaseModel):
    voter_id: str
    track_id: str
    vote: str  # up | down | clear


class ReviewSuggestIn(BaseModel):
    voter_id: str
    artist: str
    title: str
    url: str | None = None
    block: str = "singalong"


@app.get("/api/review/data")
async def api_review_data() -> dict[str, Any]:
    rev = _load_review()
    votes_map = rev.get("votes", {})
    banned = set(state.settings.get("banned_ids", []))
    merged: dict[str, dict[str, Any]] = {}
    for tid, t in state.seed_tracks.items():
        merged[tid] = t
    for tid, t in state.library.items():
        merged[tid] = t
    tracks = []
    for tid, t in merged.items():
        tv = votes_map.get(tid, {})
        tags = t.get("tags") or []
        tracks.append({
            "id": tid,
            "artist": t["artist"],
            "title": t["title"],
            "block": t.get("block", "singalong"),
            "lang": t.get("lang", "ru"),
            "downloaded": tid in state.library,
            "banned": tid in banned,
            "from_review": ("from_review" in tags) or tid.startswith("rev_"),
            "up": tv.get("up", []),
            "down": tv.get("down", []),
        })
    return {
        "blocks": state.blocks_meta,
        "tracks": tracks,
        "suggestions": rev.get("suggestions", []),
    }


@app.post("/api/review/vote")
async def api_review_vote(body: ReviewVoteIn) -> dict[str, Any]:
    rev = _load_review()
    votes_map = rev.setdefault("votes", {})
    tv = votes_map.setdefault(body.track_id, {"up": [], "down": []})
    vid = body.voter_id[:40]
    if vid in tv["up"]:
        tv["up"].remove(vid)
    if vid in tv["down"]:
        tv["down"].remove(vid)
    if body.vote == "up":
        tv["up"].append(vid)
    elif body.vote == "down":
        tv["down"].append(vid)
    _save_review(rev)
    return {"ok": True, "up": len(tv["up"]), "down": len(tv["down"])}


@app.post("/api/review/suggest")
async def api_review_suggest(body: ReviewSuggestIn) -> dict[str, Any]:
    rev = _load_review()
    sugs = rev.setdefault("suggestions", [])
    item = {
        "id": f"sug_{int(time.time()*1000) % 1000000}",
        "artist": body.artist.strip()[:60],
        "title": body.title.strip()[:80],
        "url": body.url,
        "block": body.block,
        "up": [body.voter_id[:40]],
        "created_at": time.time(),
    }
    sugs.insert(0, item)
    _save_review(rev)
    return {"ok": True, "item": item}


class ReviewApproveSugIn(BaseModel):
    block: str = "singalong"


@app.post("/api/admin/review/suggestions/{sug_id}/approve")
async def admin_approve_review_suggestion(
    sug_id: str,
    body: ReviewApproveSugIn,
    x_pin: str | None = Header(None),
) -> dict[str, Any]:
    check_admin_pin(x_pin)
    rev = _load_review()
    sugs = rev.get("suggestions", [])
    sug = next((s for s in sugs if s.get("id") == sug_id), None)
    if not sug:
        raise HTTPException(status_code=404, detail="Предложение не найдено")

    from .importer import _slugify
    tid = "rev_" + _slugify(f"{sug['artist']}_{sug['title']}")
    track = state.library.get(tid)
    if not track:
        query_or_url = sug.get("url") or f"{sug['artist']} - {sug['title']} official audio"
        track = await prepare_on_demand_track(
            track_id=tid,
            artist=sug["artist"],
            title=sug["title"],
            url_or_query=query_or_url,
            block=body.block,
        )
        if not track:
            raise HTTPException(status_code=502, detail="Не удалось скачать трек с YouTube")
    tags = list(track.get("tags") or [])
    if "from_review" not in tags:
        tags.append("from_review")
    track["tags"] = tags
    state.add_track_permanently(track, body.block)
    rev["suggestions"] = [s for s in sugs if s.get("id") != sug_id]
    _save_review(rev)
    await hub.broadcast_state()
    return {"ok": True, "track": track}


@app.post("/api/admin/review/suggestions/{sug_id}/reject")
async def admin_reject_review_suggestion(sug_id: str, x_pin: str | None = Header(None)) -> dict[str, Any]:
    check_admin_pin(x_pin)
    rev = _load_review()
    rev["suggestions"] = [s for s in rev.get("suggestions", []) if s.get("id") != sug_id]
    _save_review(rev)
    return {"ok": True}


# --- Admin Endpoints ---

class AuthIn(BaseModel):
    pin: str


@app.post("/api/admin/auth")
async def admin_auth(body: AuthIn) -> dict[str, Any]:
    role = check_admin_pin(body.pin)
    return {"ok": True, "role": role}


class AdminCommandIn(BaseModel):
    action: str
    value: Any = None


@app.post("/api/admin/command")
async def admin_command(body: AdminCommandIn, x_pin: str | None = Header(None)) -> dict[str, Any]:
    role = check_admin_pin(x_pin)
    act = body.action
    val = body.value

    if act == "play":
        if not state.current_item:
            if not state.start_or_advance():
                raise HTTPException(status_code=400, detail="Библиотека пуста! Сначала скачай треки (prepare_library.py) или закажи через поиск.")
            await hub.send_to_tv({"type": "tv_cmd", "action": "load_and_play", "item": state.current_item, "nonce": state.play_nonce})
        else:
            state.paused = False
            await hub.send_to_tv({"type": "tv_cmd", "action": "resume"})

    elif act == "pause":
        state.paused = True
        await hub.send_to_tv({"type": "tv_cmd", "action": "pause"})

    elif act == "toggle_play":
        if not state.current_item:
            if not state.start_or_advance():
                raise HTTPException(status_code=400, detail="Нет скачанных треков в библиотеке.")
            await hub.send_to_tv({"type": "tv_cmd", "action": "load_and_play", "item": state.current_item, "nonce": state.play_nonce})
        else:
            state.paused = not state.paused
            await hub.send_to_tv({"type": "tv_cmd", "action": "pause" if state.paused else "resume"})

    elif act == "toast_duck":
        state.ducked = not state.ducked
        await hub.send_to_tv({
            "type": "tv_cmd",
            "action": "set_duck",
            "ducked": state.ducked,
            "duck_volume": state.settings.get("duck_volume", 0.15),
        })

    elif act == "next":
        item = state.start_or_advance(was_manual_skip=True)
        if item:
            await hub.send_to_tv({"type": "tv_cmd", "action": "crossfade_to", "item": item, "nonce": state.play_nonce})

    elif act == "prev":
        item = state.play_previous()
        if item:
            await hub.send_to_tv({"type": "tv_cmd", "action": "crossfade_to", "item": item, "nonce": state.play_nonce})

    elif act == "jump_chorus":
        if state.current_item:
            target_sec = max(state.current_item.get("chorus_start", 0.0), state.current_item.get("start_sec", 0.0))
            await hub.send_to_tv({"type": "tv_cmd", "action": "seek", "sec": target_sec})

    elif act == "seek":
        if state.current_item and val is not None:
            sec = max(0.0, min(float(state.current_item.get("duration", 300.0)) - 1.0, float(val)))
            await hub.send_to_tv({"type": "tv_cmd", "action": "seek", "sec": sec})

    elif act == "reroll_next":
        state.reroll_next()

    elif act == "extend_full":
        if state.extend_current_to_end():
            await hub.send_to_tv({"type": "tv_cmd", "action": "extend_full", "end_sec": state.current_item["end_sec"]})

    elif act == "like_current":
        state.like_current_track()

    elif act == "toggle_adaptive_vibe":
        state.settings["adaptive_vibe"] = not bool(state.settings.get("adaptive_vibe", True))
        save_settings(state.settings)

    elif act == "set_schedule_mode":
        mode = str(val or "auto")
        if mode in ("auto", "free", "nye"):
            state.settings["schedule_mode"] = mode
            save_settings(state.settings)
            state.upcoming_auto = []
            state.ensure_next_item()

    elif act == "set_cue":
        if isinstance(val, dict):
            state.set_current_cue(str(val.get("kind", "chorus")), val.get("sec"))
        else:
            state.set_current_cue(str(val or "chorus"))
        if state.current_item:
            await hub.send_to_tv({"type": "tv_cmd", "action": "extend_full", "end_sec": state.current_item["end_sec"]})

    elif act == "set_mood":
        state.set_mood(str(val))

    elif act == "insert_next_mood":
        state.insert_one_by_mood(str(val))

    elif act == "set_mode":
        state.set_playback_mode(str(val))

    elif act == "set_volume":
        state.volume = max(0.0, min(1.0, float(val)))
        state.save_runtime_state()
        await hub.send_to_tv({"type": "tv_cmd", "action": "set_volume", "volume": state.volume})

    elif act == "toggle_karaoke":
        state.karaoke_enabled = not state.karaoke_enabled
        state.save_runtime_state()

    elif act == "shift_lyrics":
        if val == "reset" or val == 0:
            state.lyrics_offset = 0.0
        else:
            state.lyrics_offset = max(-30.0, min(30.0, round(state.lyrics_offset + float(val), 1)))

    elif act == "toggle_ban":
        state.toggle_ban(str(val))

    elif act == "remove_queue":
        state.remove_priority(str(val))

    elif act == "move_priority":
        if isinstance(val, dict):
            state.move_priority(str(val.get("uid", "")), int(val.get("delta", 0)))

    elif act == "move_upcoming":
        if isinstance(val, dict):
            state.move_upcoming_auto(str(val.get("uid", "")), int(val.get("delta", 0)))

    elif act == "drop_upcoming":
        state.drop_upcoming_auto(str(val))

    elif act == "play_upcoming":
        item = state.pop_upcoming_by_uid(str(val))
        if item:
            state.start_or_advance(force_item=item, was_manual_skip=True)
            await hub.send_to_tv({"type": "tv_cmd", "action": "crossfade_to", "item": state.current_item, "nonce": state.play_nonce})

    elif act == "set_interleave":
        state.set_interleave_mode(str(val))

    elif act == "trigger_special":
        await _trigger_special_button(str(val))

    elif act == "set_co_dj":
        if role != "owner":
            raise HTTPException(status_code=403, detail="Только главный диджей может выдавать доступ")
        pin_str = str(val or "").strip()
        state.update_co_dj(pin_str)

    elif act == "add_co_dj":
        if role != "owner":
            raise HTTPException(status_code=403, detail="Только главный диджей может выдавать доступ")
        if isinstance(val, dict):
            state.add_co_dj(str(val.get("name", "Диджей")), str(val.get("pin", "")))

    elif act == "remove_co_dj":
        if role != "owner":
            raise HTTPException(status_code=403, detail="Только главный диджей может отзывать доступ")
        state.remove_co_dj(str(val or ""))

    elif act == "reset_history":
        if role != "owner":
            raise HTTPException(status_code=403, detail="Только главный диджей может сбросить историю")
        state.played_ids = []
        state.played_timestamps = {}
        state.wave_index = 0
        state.rebuild_shuffled_decks()
        state.save_runtime_state()

    elif act == "clear_orders":
        if role != "owner":
            raise HTTPException(status_code=403, detail="Только главный диджей может очистить заказы")
        state.priority_queue = []
        state.guest_requests = []
        state.guest_cooldowns = {}
        state.requests_since_auto = 0
        state.ensure_next_item()
        state.save_runtime_state()

    elif act == "reshuffle":
        state.rebuild_shuffled_decks()
        state.upcoming_auto = []
        state.ensure_next_item()

    elif act == "reload_library":
        state.reload_library()
        state.rebuild_shuffled_decks()
        state.ensure_next_item()

    else:
        raise HTTPException(status_code=400, detail=f"Неизвестная команда: {act}")

    st = state.get_public_state()
    await hub.broadcast({"type": "state", "data": st})
    return {"ok": True, "state": st}


async def _trigger_special_button(btn_id: str) -> None:
    btn = next((b for b in state.settings.get("special_buttons", []) if b["id"] == btn_id), None)
    if not btn:
        raise HTTPException(status_code=404, detail="Кнопка не найдена")

    chosen_track = None
    for tid in btn.get("track_ids", []):
        if tid in state.library:
            chosen_track = state.library[tid]
            break

    if not chosen_track:
        # On-demand download fallback!
        tid = btn["track_ids"][0] if btn.get("track_ids") else f"special_{btn_id}"
        chosen_track = await prepare_on_demand_track(
            track_id=tid,
            artist=btn.get("artist") or btn["label"],
            title=btn.get("title") or btn.get("fallback_query", btn["label"]),
            url_or_query=btn.get("fallback_query", btn["label"]),
            block="electronic",
            default_mode=btn.get("mode", "popurri"),
        )
        if not chosen_track:
            raise HTTPException(status_code=503, detail="Не удалось найти/скачать спецтрек")
        state.add_track_to_library(chosen_track)

    if btn.get("play_immediately"):
        item = state._build_queue_item(
            chosen_track,
            mode_override=btn.get("mode", "dance"),
            banner=btn.get("banner"),
            is_priority=True,
        )
        state.start_or_advance(force_item=item)
        await hub.send_to_tv({"type": "tv_cmd", "action": "crossfade_to", "item": state.current_item, "nonce": state.play_nonce})
    else:
        state.enqueue_priority(
            chosen_track,
            position="next",
            mode_override=btn.get("mode", "dance"),
            banner=btn.get("banner"),
        )


class EnqueueIn(BaseModel):
    source: str  # local | seed | youtube
    track_id: str
    artist: str
    title: str
    url: str | None = None
    position: str = "next"  # next | back | now
    requested_by: str | None = None


@app.post("/api/admin/enqueue")
async def admin_enqueue(body: EnqueueIn, x_pin: str | None = Header(None)) -> dict[str, Any]:
    check_admin_pin(x_pin)
    track = state.library.get(body.track_id)
    if not track:
        query_or_url = body.url or f"{body.artist} - {body.title} official audio"
        track = await prepare_on_demand_track(
            track_id=body.track_id,
            artist=body.artist,
            title=body.title,
            url_or_query=query_or_url,
        )
        if not track:
            raise HTTPException(status_code=502, detail="Не удалось скачать это видео с YouTube (возможно, ограничение или длиннее 11 мин) — попробуй другой вариант")
        state.add_track_to_library(track)

    if body.position == "now":
        item = state._build_queue_item(track, requested_by=body.requested_by, is_priority=True)
        state.start_or_advance(force_item=item)
        await hub.send_to_tv({"type": "tv_cmd", "action": "crossfade_to", "item": state.current_item, "nonce": state.play_nonce})
    else:
        state.enqueue_priority(track, requested_by=body.requested_by, position=body.position)

    st = state.get_public_state()
    await hub.broadcast({"type": "state", "data": st})
    return {"ok": True, "state": st}


class LibraryAddIn(BaseModel):
    track_id: str
    artist: str
    title: str
    url: str | None = None
    block: str = "singalong"


@app.get("/api/admin/library")
async def admin_list_library(
    block: str = Query("all"),
    q: str = Query(""),
    x_pin: str | None = Header(None),
) -> dict[str, Any]:
    check_admin_pin(x_pin)
    banned = set(state.settings.get("banned_ids", []))
    played = set(state.played_ids)
    ql = _norm_search(q)

    merged: dict[str, dict[str, Any]] = {}
    for tid, t in state.seed_tracks.items():
        merged[tid] = {
            "id": tid,
            "artist": t["artist"],
            "title": t["title"],
            "block": t.get("block", "singalong"),
            "lang": t.get("lang", "ru"),
            "tags": list(t.get("tags") or []),
            "downloaded": tid in state.library,
            "banned": tid in banned,
            "played": tid in played,
            "url": t.get("search_query", f"{t['artist']} - {t['title']}"),
        }
    for tid, t in state.library.items():
        if tid not in merged:
            merged[tid] = {
                "id": tid,
                "artist": t["artist"],
                "title": t["title"],
                "block": t.get("block", "request"),
                "lang": t.get("lang", "ru"),
                "tags": list(t.get("tags") or []),
                "downloaded": True,
                "banned": tid in banned,
                "played": tid in played,
                "url": None,
            }
        else:
            merged[tid]["tags"] = list(set(merged[tid]["tags"]) | set(t.get("tags") or []))

    items = list(merged.values())
    if block == "banned":
        items = [x for x in items if x["banned"]]
    elif block == "downloaded":
        items = [x for x in items if x["downloaded"]]
    elif block.startswith("import:"):
        items = [x for x in items if block in x.get("tags", [])]
    elif block and block != "all":
        items = [x for x in items if x["block"] == block]

    if ql:
        items = [x for x in items if ql in _norm_search(f"{x['artist']} {x['title']}")]

    items.sort(key=lambda x: (not x["downloaded"], x["banned"], x["artist"].lower(), x["title"].lower()))
    return {"total": len(items), "tracks": items[:150]}


@app.post("/api/admin/library/add")
async def admin_library_add(body: LibraryAddIn, x_pin: str | None = Header(None)) -> dict[str, Any]:
    check_admin_pin(x_pin)
    track = state.library.get(body.track_id)
    if not track:
        query_or_url = body.url or f"{body.artist} - {body.title} official audio"
        track = await prepare_on_demand_track(
            track_id=body.track_id,
            artist=body.artist,
            title=body.title,
            url_or_query=query_or_url,
            block=body.block,
        )
        if not track:
            raise HTTPException(status_code=502, detail="Не удалось скачать трек с YouTube")
    state.add_track_permanently(track, body.block)
    await hub.broadcast_state()
    return {"ok": True, "track": track}


class ImportPlaylistIn(BaseModel):
    url: str
    label: str = ""
    block: str = "singalong"
    limit: int = 60


class BatchBanIn(BaseModel):
    group_tag: str
    ban: bool = True


@app.post("/api/admin/import-playlist")
async def admin_import_playlist(body: ImportPlaylistIn, x_pin: str | None = Header(None)) -> dict[str, Any]:
    check_admin_pin(x_pin)
    try:
        job = await import_mgr.start_import(
            state=state,
            hub=hub,
            url=body.url,
            label=body.label,
            block=body.block,
            limit=body.limit,
        )
        return {"ok": True, "job": job}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/admin/import-status")
async def admin_import_status(x_pin: str | None = Header(None)) -> dict[str, Any]:
    check_admin_pin(x_pin)
    return {
        "job": import_mgr.active_job,
        "groups": state.get_imported_groups_summary(),
    }


@app.post("/api/admin/import-group/ban")
async def admin_batch_ban(body: BatchBanIn, x_pin: str | None = Header(None)) -> dict[str, Any]:
    check_admin_pin(x_pin)
    count = state.batch_ban_group(body.group_tag, body.ban)
    await hub.broadcast_state()
    return {"ok": True, "affected": count}


class ApproveIn(BaseModel):
    position: str = "next"  # next | back


@app.post("/api/admin/requests/{req_id}/approve")
async def admin_approve_request(req_id: str, body: ApproveIn, x_pin: str | None = Header(None)) -> dict[str, Any]:
    check_admin_pin(x_pin)
    req = next((r for r in state.guest_requests if r["id"] == req_id), None)
    if not req:
        raise HTTPException(status_code=404, detail="Заявка не найдена")

    track = state.library.get(req["track_id"])
    if not track:
        req["status"] = "downloading"
        await hub.broadcast_state()
        query_or_url = req.get("url") or f"{req['artist']} - {req['title']} official audio"
        track = await prepare_on_demand_track(
            track_id=req["track_id"],
            artist=req["artist"],
            title=req["title"],
            url_or_query=query_or_url,
        )
        if not track:
            req["status"] = "pending"
            await hub.broadcast_state()
            raise HTTPException(status_code=502, detail="Не удалось скачать трек с YouTube")
        state.add_track_to_library(track)

    req["status"] = "approved"
    banner = "🐟 Привет Олейнику!" if "ОЛЕЙНИК" in (req.get("guest_name") or "").upper() else None
    state.enqueue_priority(track, requested_by=req["guest_name"], position=body.position, banner=banner)
    state.save_runtime_state()
    st = state.get_public_state()
    await hub.broadcast({"type": "state", "data": st})
    return {"ok": True, "state": st}


@app.post("/api/admin/requests/{req_id}/reject")
async def admin_reject_request(req_id: str, x_pin: str | None = Header(None)) -> dict[str, Any]:
    check_admin_pin(x_pin)
    req = next((r for r in state.guest_requests if r["id"] == req_id), None)
    if not req:
        raise HTTPException(status_code=404, detail="Заявка не найдена")
    req["status"] = "rejected"
    state.save_runtime_state()
    st = state.get_public_state()
    await hub.broadcast({"type": "state", "data": st})
    return {"ok": True, "state": st}


# --- WebSocket ---

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket, role: str = "guest") -> None:
    state.ensure_next_item()
    await hub.connect(ws, role)
    try:
        if role != "tv":
            await ws.send_json({"type": "state", "data": state.get_public_state()})
        while True:
            msg = await ws.receive_json()
            mtype = msg.get("type")
            if role == "tv":
                if mtype == "progress":
                    state.progress_sec = float(msg.get("sec", 0.0))
                    tv_paused = bool(msg.get("paused", state.paused))
                    # Auto-recover live playing track after a server restart without interrupting TV audio!
                    if state.current_item is None and isinstance(msg.get("item"), dict) and msg["item"].get("track_id"):
                        state.current_item = msg["item"]
                        state.paused = tv_paused
                        state.ensure_next_item()
                        await hub.broadcast_state()
                    # Lightweight progress broadcast to admins & guests
                    await hub.broadcast({
                        "type": "progress",
                        "sec": round(state.progress_sec, 2),
                        "paused": tv_paused,
                    })
                elif mtype == "need_next":
                    item = state.start_or_advance()
                    if item:
                        await hub.send_to_tv({"type": "tv_cmd", "action": "crossfade_to", "item": item, "nonce": state.play_nonce})
                        await hub.broadcast_state()
                elif mtype == "tv_ready":
                    if state.current_item and not state.paused:
                        await hub.send_to_tv({"type": "tv_cmd", "action": "load_and_play", "item": state.current_item, "nonce": state.play_nonce})
                elif mtype == "tv_hotkey":
                    hact = msg.get("action")
                    if hact == "toggle_play":
                        if not state.current_item:
                            if state.start_or_advance():
                                await hub.send_to_tv({"type": "tv_cmd", "action": "load_and_play", "item": state.current_item, "nonce": state.play_nonce})
                                await hub.broadcast_state()
                        else:
                            state.paused = not state.paused
                            await hub.send_to_tv({"type": "tv_cmd", "action": "pause" if state.paused else "resume"})
                            await hub.broadcast_state()
                    elif hact == "toast_duck":
                        state.ducked = not state.ducked
                        await hub.send_to_tv({
                            "type": "tv_cmd",
                            "action": "set_duck",
                            "ducked": state.ducked,
                            "duck_volume": state.settings.get("duck_volume", 0.15),
                        })
                        await hub.broadcast_state()
            elif mtype == "ping":
                await ws.send_json({"type": "pong", "ts": time.time()})
    except WebSocketDisconnect:
        hub.disconnect(ws)
        if role == "tv":
            await hub.broadcast_state()
    except Exception:
        hub.disconnect(ws)
