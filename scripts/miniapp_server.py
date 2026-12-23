#!/usr/bin/env python3
"""Live local HTTP API server for the India Flight Deals Telegram Mini App.

Endpoints:
  GET  /api/health       - Liveness check
  GET  /api/airports     - All 117 verified Indian airports + aliases
  GET  /api/feed         - Latest public deals + fare moat overview
  POST /api/refresh      - Run live year-round multi-airport scan and return new deals
  POST /api/deals        - Fetch live round-trip deals from ANY Indian airport to any region
  POST /api/search       - Live route search (round-trip default or one-way) with judgement calls & booking links

Runs cleanly behind Cloudflare Tunnel / Tailscale Funnel / reverse proxy for HTTPS in Telegram.
Uses Python stdlib only (zero extra packages).
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import daily_digest as dd  # noqa: E402
import deal_card as dc  # noqa: E402
import deal_engine as de  # noqa: E402
import flight_tracker as ft  # noqa: E402

DATA_DIR = Path.home() / ".local" / "share" / "india-flight-tracker"
SHARED_DEALS_PATH = DATA_DIR / "shared_deals.json"
REFRESH_LOCK = threading.Lock()
ALLOWED_ORIGIN = os.environ.get("MINIAPP_CORS_ORIGIN", "*")


def _build_feed_payload() -> dict[str, Any]:
    cfg = ft.load_config()
    shared = {}
    if SHARED_DEALS_PATH.exists():
        try:
            shared = json.loads(SHARED_DEALS_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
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
                "is_alt_airport": bool(d.get("is_alt_airport")),
                "net_savings": d.get("net_savings"),
                "booking_url": d.get("booking_url"),
            }
        )
    moat_rows = []
    if ft.DEFAULT_DB_PATH.exists():
        conn = ft.get_db()
        moat_rows = de.get_moat_overview(conn)[:16]
        conn.close()
    return {
        "home_airport": cfg.get("home_airport") or "BLR",
        "updated_at": shared.get("saved_at") or datetime.now().strftime("%Y-%m-%d %H:%M"),
        "live_api": True,
        "deals": deals,
        "moat": moat_rows,
    }


def _handle_deals(body: dict[str, Any]) -> dict[str, Any]:
    cfg = ft.load_config()
    origin = str(body.get("origin") or cfg.get("home_airport") or "BLR").strip().upper()
    if origin not in ft.Airport.__members__:
        raise ValueError(f"Unknown origin airport code: {origin}")
    region_key = str(body.get("region") or "anywhere").strip().lower()
    if region_key not in ft.REGION_MAP:
        region_key = "anywhere"
    scope = str(body.get("scope") or "all").strip().lower()
    one_way = bool(body.get("one_way", False))
    nights = None if one_way else max(1, min(30, int(body.get("nights") or cfg.get("default_nights", 5))))
    cabin_key = str(body.get("cabin") or "economy").strip().lower()
    seat = ft.SEAT_MAP.get(cabin_key, ft.SeatType.ECONOMY)
    stops_key = str(body.get("stops") or "any").strip().lower()
    stops = ft.STOPS_MAP.get(stops_key, ft.MaxStops.ANY)
    dep_str = body.get("date")
    dep_dt = ft.parse_date(dep_str) if dep_str else (date.today() + timedelta(days=45))
    ft.validate_horizon(dep_dt, "departure date")
    currency = (cfg.get("default_currency") or "INR").upper()

    region = ft.REGION_MAP[region_key]
    used_fallback = False
    try:
        items = ft._run_explore_for_origin(origin, region, dep_dt, nights, seat, stops, currency, 1, None)
        if not items:
            raise RuntimeError("Empty explore")
    except Exception:
        used_fallback = True
        items = ft._fallback_hub_deals(origin, region_key, scope, dep_dt, nights, seat, stops, currency, 1, None)

    if scope == "domestic":
        items = [x for x in items if x["route_type"] == "domestic"]
    elif scope == "international":
        items = [x for x in items if x["route_type"] == "international"]

    conn = ft.get_db()
    out = []
    for idx, d in enumerate(sorted(items, key=lambda x: x["price"] or 1e12)[:12], 1):
        ap = (d.get("airport") or "").upper()
        moat = de.get_moat_stats(conn, origin, ap, d["route_type"], d["trip_type"], ft.SEAT_LABEL[seat], d["depart_date"][:7], currency) if len(ap) == 3 else {"median": None, "samples": 0, "confidence": "baseline"}
        jdg = de.judge_itinerary({**d, "cabin": ft.SEAT_LABEL[seat]}, moat)
        usual_p = moat.get("median")
        booking_url = ft.google_flights_url(origin, ap, d["depart_date"], d.get("return_date"), seat, stops, currency) if len(ap) == 3 else ""
        out.append(
            {
                "id": idx,
                "origin": origin,
                "destination": ap or d["destination"],
                "city": d["destination"],
                "country": d["country"],
                "price": d["price"],
                "usual_price": usual_p if (usual_p and usual_p > d["price"] * 1.05) else None,
                "depart_date": d["depart_date"],
                "return_date": d.get("return_date"),
                "cabin": ft.SEAT_LABEL[seat],
                "airline": d.get("airline"),
                "stops": d.get("stops"),
                "verdict": jdg["verdict"],
                "score": jdg["score"],
                "rationale": jdg["rationale"],
                "is_alt_airport": origin != (cfg.get("home_airport") or "BLR"),
                "booking_url": booking_url,
            }
        )
    de.record_observations(conn, [{**d, "cabin": ft.SEAT_LABEL[seat]} for d in items], source="miniapp-deals")
    conn.close()
    return {
        "origin": origin,
        "region": region_key,
        "trip_type": "one-way" if one_way else f"{nights}-night round-trip",
        "fallback_used": used_fallback,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "deals": out,
    }


def _handle_search(body: dict[str, Any]) -> dict[str, Any]:
    cfg = ft.load_config()
    origin = str(body.get("origin") or cfg.get("home_airport") or "BLR").strip().upper()
    dest = str(body.get("destination") or "").strip().upper()
    if origin not in ft.Airport.__members__:
        raise ValueError(f"Unknown origin airport: {origin}")
    if dest not in ft.Airport.__members__:
        raise ValueError(f"Unknown destination airport: {dest}")
    if origin == dest:
        raise ValueError("Origin and destination cannot be the same.")
    dep_dt = ft.parse_date(str(body.get("date") or (date.today() + timedelta(days=45)).isoformat()))
    ft.validate_horizon(dep_dt, "departure date")
    one_way = bool(body.get("one_way", False))
    ret_str: str | None = None
    if not one_way:
        if body.get("return_date"):
            ret_dt = ft.parse_date(str(body["return_date"]))
        else:
            nights = max(1, min(30, int(body.get("nights") or cfg.get("default_nights", 5))))
            ret_dt = dep_dt + timedelta(days=nights)
        if ret_dt < dep_dt:
            raise ValueError("Return date cannot be before departure date.")
        ft.validate_horizon(ret_dt, "return date")
        ret_str = ret_dt.isoformat()

    cabin_key = str(body.get("cabin") or "economy").strip().lower()
    seat = ft.SEAT_MAP.get(cabin_key, ft.SeatType.ECONOMY)
    stops_key = str(body.get("stops") or "any").strip().lower()
    stops = ft.STOPS_MAP.get(stops_key, ft.MaxStops.ANY)
    currency = (cfg.get("default_currency") or "INR").upper()
    pax = ft.PassengerInfo(adults=max(1, min(9, int(body.get("adults") or 1))))

    items, _, _, _ = ft.run_flight_query(origin, dest, dep_dt.isoformat(), ret_str, seat, stops, ft.SortBy.CHEAPEST, pax, currency, top_n=8)
    clean, junk, junk_counts = de.filter_junk_itineraries(items, mode=cfg.get("junk_filter", "balanced"), requested_cabin=ft.SEAT_LABEL[seat])
    pool = clean if clean else items

    conn = ft.get_db()
    moat = de.get_moat_stats(conn, origin, dest, ft.classify_route(origin, dest), "one-way" if one_way else "round-trip", ft.SEAT_LABEL[seat], dep_dt.strftime("%Y-%m"), currency)
    de.record_observations(conn, items, source="miniapp-search")
    conn.close()

    meta = dc.DEST_META.get(dest, (dest, "", "✈️", "", "default"))
    out = []
    for idx, it in enumerate(sorted(pool, key=lambda x: (x["price"] or 1e12, x["duration_min"] or 0))[:8], 1):
        jdg = de.judge_itinerary(it, moat, junk_reasons=it.get("junk_reasons"))
        usual_p = moat.get("median")
        out.append(
            {
                "id": idx,
                "origin": origin,
                "destination": dest,
                "city": meta[0],
                "country": meta[1],
                "price": it["price"],
                "usual_price": usual_p if (usual_p and usual_p > it["price"] * 1.05) else None,
                "depart_date": it["depart_date"],
                "return_date": it.get("return_date"),
                "cabin": it["cabin"],
                "airline": it.get("primary_airline"),
                "stops": it.get("stops"),
                "duration_min": it.get("duration_min"),
                "verdict": jdg["verdict"],
                "score": jdg["score"],
                "rationale": jdg["rationale"],
                "is_alt_airport": origin != (cfg.get("home_airport") or "BLR"),
                "booking_url": it.get("booking_deep_link"),
            }
        )
    return {
        "origin": origin,
        "destination": dest,
        "trip_type": "one-way" if one_way else "round-trip",
        "junk_filtered": len(junk),
        "junk_reasons": junk_counts,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "deals": out,
    }


class MiniAppHandler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", ALLOWED_ORIGIN)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self) -> None:
        self._send_json(200, {"ok": True})

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            self._send_json(200, {"ok": True, "ts": datetime.now().isoformat(timespec="seconds")})
        elif path == "/api/airports":
            items = [{"iata": k, "city": v["city"], "state": v["state"], "intl": v["international"]} for k, v in sorted(ft.INDIA_AIRPORTS.items())]
            self._send_json(200, {"airports": items})
        elif path == "/api/feed":
            self._send_json(200, _build_feed_payload())
        else:
            self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length") or 0)
        body: dict[str, Any] = {}
        if length > 0:
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send_json(400, {"error": "invalid_json"})
                return
        try:
            if path == "/api/deals":
                self._send_json(200, _handle_deals(body))
            elif path == "/api/search":
                self._send_json(200, _handle_search(body))
            elif path == "/api/refresh":
                if not REFRESH_LOCK.acquire(blocking=False):
                    self._send_json(429, {"error": "refresh_already_running"})
                    return
                try:
                    send_tg = bool(body.get("send_telegram", False))
                    result = dd.run_digest(top_k=4, send_telegram=send_tg, max_probes=12)
                    feed = _build_feed_payload()
                    feed["refresh_summary"] = {
                        "probes": result["probes_attempted"],
                        "clean": result["candidates_clean"],
                    }
                    self._send_json(200, feed)
                finally:
                    REFRESH_LOCK.release()
            else:
                self._send_json(404, {"error": "not_found"})
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {fmt % args}", flush=True)


def main() -> None:
    port = int(os.environ.get("MINIAPP_PORT", "8787"))
    host = os.environ.get("MINIAPP_HOST", "127.0.0.1")
    srv = ThreadingHTTPServer((host, port), MiniAppHandler)
    print(f"Mini App API listening on http://{host}:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
