#!/usr/bin/env python3
"""Full end-to-end integration test of the FastAPI + WebSocket server, Range media, QR, and all flows."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from fastapi.testclient import TestClient

from app.audio_analysis import analyze_cues, normalize_audio
from app.config import LIBRARY_PATH, LYRICS_DIR, MEDIA_DIR, STATE_PATH
from app.lyrics import save_cached_lyrics
from app.server import app, state


def _make_mp3(path: Path, freq: int = 330, dur: int = 25) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    wav = path.with_suffix(".wav")
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", f"aevalsrc=0.4*sin(2*PI*{freq}*t):s=44100:d={dur}",
            str(wav),
        ],
        check=True,
        timeout=20,
    )
    assert normalize_audio(wav, path, bitrate="128k")
    wav.unlink(missing_ok=True)


def run_e2e() -> None:
    demo_dir = MEDIA_DIR / "_e2e_demo"
    demo_tracks = [
        ("ruki_vverh_on_tebya_tseluet", "Руки Вверх!", "Он тебя целует", "school_90s", "ru", "popurri", 330),
        ("bi_2_polkovniku_nikto_ne_pishet", "Би-2", "Полковнику никто не пишет", "ru_rock", "ru", "full", 440),
        ("scooter_how_much_is_the_fish", "Scooter", "How Much Is The Fish?", "electronic", "en", "dance", 520),
    ]

    lib_tracks = []
    for tid, artist, title, block, lang, mode, freq in demo_tracks:
        mp3 = demo_dir / f"{tid}.mp3"
        _make_mp3(mp3, freq=freq, dur=25)
        cues = analyze_cues(mp3)
        lib_tracks.append({
            "id": tid, "artist": artist, "title": title, "block": block,
            "lang": lang, "default_mode": mode, "tags": ["hit"],
            "file": f"_e2e_demo/{tid}.mp3", "has_lyrics": tid == "bi_2_polkovniku_nikto_ne_pishet",
            **cues,
        })

    save_cached_lyrics("bi_2_polkovniku_nikto_ne_pishet", [
        {"t": 1.0, "text": "Большие города"},
        {"t": 4.0, "text": "Пустые поезда"},
    ])

    orig_lib = LIBRARY_PATH.read_text(encoding="utf-8") if LIBRARY_PATH.exists() else None
    orig_state = STATE_PATH.read_text(encoding="utf-8") if STATE_PATH.exists() else None

    try:
        LIBRARY_PATH.write_text(json.dumps({"blocks": state.blocks_meta, "tracks": lib_tracks}, ensure_ascii=False), encoding="utf-8")
        STATE_PATH.unlink(missing_ok=True)
        state.reload_library()
        state.played_ids = []
        state.priority_queue = []
        state.guest_requests = []
        state.guest_cooldowns = {}
        state.current_item = None
        state.next_item = None
        state.paused = True
        state.ducked = False

        client = TestClient(app)

        # 1. Pages & QR & Info
        for route in ("/", "/tv", "/admin", "/guest"):
            r = client.get(route)
            assert r.status_code == 200 and "<html" in r.text.lower(), f"Bad page {route}"
        qr = client.get("/api/qr/guest.svg")
        assert qr.status_code == 200 and "<svg" in qr.text
        info = client.get("/api/info").json()
        print(f"[OK] Pages & QR SVG verified (LAN IP detected: {info['ip']}:{info['port']})")

        # 2. Auth PIN & Co-DJ
        from app.config import load_settings
        owner_pin = str(load_settings().get("admin_pin", "1234"))
        assert client.post("/api/admin/auth", json={"pin": "0000"}).status_code == 403
        assert client.post("/api/admin/auth", json={"pin": owner_pin}).json()["role"] == "owner"
        assert client.post("/api/admin/command", headers={"X-Pin": owner_pin}, json={"action": "set_co_dj", "value": "9999"}).status_code == 200
        assert client.post("/api/admin/auth", json={"pin": "9999"}).json()["role"] == "co_dj"
        # Co-DJ cannot revoke/reset history
        assert client.post("/api/admin/command", headers={"X-Pin": "9999"}, json={"action": "reset_history"}).status_code == 403
        # Owner revokes Co-DJ
        assert client.post("/api/admin/command", headers={"X-Pin": owner_pin}, json={"action": "set_co_dj", "value": ""}).status_code == 200
        assert client.post("/api/admin/auth", json={"pin": "9999"}).status_code == 403
        print("[OK] Admin PIN & temporary Co-DJ access verified")

        # 3. WebSocket TV + Play + Range audio streaming + Toast + Oleynik!
        with client.websocket_connect("/ws?role=tv") as tv_ws:
            init_msg = tv_ws.receive_json()
            assert init_msg["type"] == "state" and init_msg["data"]["tv_connected"] is True

            # Start playback
            r = client.post("/api/admin/command", headers={"X-Pin": owner_pin}, json={"action": "toggle_play"})
            assert r.status_code == 200
            cmd_msg = tv_ws.receive_json()
            assert cmd_msg["type"] == "tv_cmd" and cmd_msg["action"] == "load_and_play"
            media_url = cmd_msg["item"]["media_url"]
            st_msg = tv_ws.receive_json()
            assert st_msg["type"] == "state"

            # Verify HTTP Range streaming for instant chorus seeking
            mr = client.get(media_url, headers={"Range": "bytes=0-1023"})
            assert mr.status_code == 206 and len(mr.content) == 1024

            # Toast ducking (15%)
            assert client.post("/api/admin/command", headers={"X-Pin": owner_pin}, json={"action": "toast_duck"}).status_code == 200
            duck_cmd = tv_ws.receive_json()
            assert duck_cmd["action"] == "set_duck" and duck_cmd["ducked"] is True and duck_cmd["duck_volume"] == 0.15
            tv_ws.receive_json()

            # Trigger "Я Олейник!" special button
            assert client.post("/api/admin/command", headers={"X-Pin": owner_pin}, json={"action": "trigger_special", "value": "oleynik"}).status_code == 200
            ol_cmd = tv_ws.receive_json()
            assert ol_cmd["action"] == "crossfade_to"
            assert ol_cmd["item"]["track_id"] == "scooter_how_much_is_the_fish"
            assert "ОЛЕЙНИК" in (ol_cmd["item"].get("banner") or "")
            tv_ws.receive_json()
            print("[OK] TV WebSocket, Range streaming, Toast ducking (15%) & 'Я Олейник!' verified")

        # 4. Guest search -> request -> duplicate upvote -> anti-spam -> admin approve
        sr = client.get("/api/search?q=Би-2&include_youtube=false").json()
        assert len(sr["local"]) >= 1 and sr["local"][0]["id"] == "bi_2_polkovniku_nikto_ne_pishet"

        req_payload = {
            "guest_id": "g_alex", "guest_name": "Алексей", "source": "local",
            "track_id": "bi_2_polkovniku_nikto_ne_pishet",
            "artist": "Би-2", "title": "Полковнику никто не пишет",
        }
        r1 = client.post("/api/guest/request", json=req_payload)
        assert r1.status_code == 200
        req_id = r1.json()["request"]["id"]

        # Duplicate from another guest -> +1 vote!
        r2 = client.post("/api/guest/request", json={**req_payload, "guest_id": "g_olga", "guest_name": "Ольга"})
        assert r2.status_code == 200 and len(r2.json()["request"]["votes"]) == 2

        # Anti-spam for g_alex
        r_spam = client.post("/api/guest/request", json={
            "guest_id": "g_alex", "guest_name": "Алексей", "source": "local",
            "track_id": "ruki_vverh_on_tebya_tseluet", "artist": "Руки Вверх!", "title": "Он тебя целует",
        })
        assert r_spam.status_code == 429

        # Admin approves -> priority queue!
        ra = client.post(f"/api/admin/requests/{req_id}/approve", headers={"X-Pin": owner_pin}, json={"position": "next"})
        assert ra.status_code == 200
        st_after = client.get("/api/state").json()
        assert st_after["priority_queue"][0]["track_id"] == "bi_2_polkovniku_nikto_ne_pishet"
        assert st_after["priority_queue"][0]["requested_by"] == "Алексей"
        print("[OK] Guest search, voting 🔥, anti-spam & admin moderation verified")

        print("\nALL E2E SERVER + WEBSOCKET TESTS PASSED! 🎉")

    finally:
        # Clean up temporary demo files
        for p in demo_dir.glob("*"):
            p.unlink(missing_ok=True)
        if demo_dir.exists():
            demo_dir.rmdir()
        (LYRICS_DIR / "bi_2_polkovniku_nikto_ne_pishet.json").unlink(missing_ok=True)
        if orig_lib is not None:
            LIBRARY_PATH.write_text(orig_lib, encoding="utf-8")
        else:
            LIBRARY_PATH.unlink(missing_ok=True)
        if orig_state is not None:
            STATE_PATH.write_text(orig_state, encoding="utf-8")
        else:
            STATE_PATH.unlink(missing_ok=True)


if __name__ == "__main__":
    run_e2e()
