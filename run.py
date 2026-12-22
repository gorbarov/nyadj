#!/usr/bin/env python3
"""Entry point for Включи Би-2 (NY AutoDJ)."""
from __future__ import annotations

import threading
import time
import webbrowser

import uvicorn

from app.config import get_local_ip, load_settings


def main() -> None:
    settings = load_settings()
    port = int(settings.get("port", 8080))
    ip = get_local_ip()
    pin = settings.get("admin_pin", "2027")

    print("=" * 60)
    print("  🎄 «ВКЛЮЧИ БИ-2» — НОВОГОДНИЙ АВТОДИДЖЕЙ")
    print("=" * 60)
    print(f"  📺 Экран ТВ (на этом ноуте):  http://127.0.0.1:{port}/tv")
    print(f"  🎛 Пульт диджея (Android):    http://{ip}:{port}/admin   (PIN: {pin})")
    print(f"  📱 Страница гостей (QR):      http://{ip}:{port}/guest")
    print(f"  🏠 Стартовый центр с QR:      http://127.0.0.1:{port}/")
    print("=" * 60)
    print("  Остановить сервер: Ctrl + C")
    print()

    def _open_browser() -> None:
        time.sleep(1.5)
        try:
            webbrowser.open(f"http://127.0.0.1:{port}/")
        except Exception:
            pass

    threading.Thread(target=_open_browser, daemon=True).start()
    uvicorn.run("app.server:app", host="0.0.0.0", port=port, log_level="warning")


if __name__ == "__main__":
    main()
