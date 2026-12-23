#!/usr/bin/env python3
"""Export non-secret public deal & fare-moat feed JSON for the Telegram Mini App."""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import deal_engine as de  # noqa: E402
import sqlite3

DATA_DIR = Path.home() / ".local" / "share" / "india-flight-tracker"
SHARED_DEALS_PATH = DATA_DIR / "shared_deals.json"
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "tracker.db"


def export_feed(out_path: Path) -> None:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
    shared = json.loads(SHARED_DEALS_PATH.read_text(encoding="utf-8")) if SHARED_DEALS_PATH.exists() else {}
    deals = []
    for d in shared.get("deals") or []:
        deals.append(
            {
                "id": d.get("id"),
                "origin": d.get("origin"),
                "destination": d.get("destination"),
                "city": d.get("city"),
                "country": d.get("country"),
                "price": d.get("price"),
                "usual_price": d.get("usual_price"),
                "depart_date": d.get("depart_date"),
                "return_date": d.get("return_date"),
                "cabin": d.get("cabin", "economy"),
                "airline": d.get("airline"),
                "stops": d.get("stops"),
                "verdict": d.get("verdict"),
                "score": d.get("score"),
                "booking_url": d.get("booking_url"),
            }
        )
    moat_rows = []
    if DB_PATH.exists():
        conn = sqlite3.connect(str(DB_PATH))
        conn.row_factory = sqlite3.Row
        moat_rows = de.get_moat_overview(conn)[:12]
        conn.close()

    # Deliberately excludes telegram_bot_token, telegram_chat_id, webhook_url, watches & personal alert logs!
    payload = {
        "home_airport": cfg.get("home_airport") or "BLR",
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "deals": deals,
        "moat": moat_rows,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Exported {len(deals)} deals & {len(moat_rows)} moat buckets to {out_path}")


if __name__ == "__main__":
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else (SCRIPT_DIR.parent / "miniapp" / "data.json")
    export_feed(dest)
