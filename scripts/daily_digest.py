#!/usr/bin/env python3
"""Year-round, multi-airport Daily Deal Digest with boarding-pass images + booking links.

Scans across the next ~11 months from BOTH your home airport (BLR) AND major Indian
airports (MAA, HYD, BOM, DEL, COK), filters junk, judges against your local fare moat,
renders bespoke Zomunk-style boarding-pass JPEG cards, and delivers them with exact
pre-loaded Google Flights booking links to Telegram.
"""

from __future__ import annotations

import argparse
import json
import plistlib
import random
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import deal_card as dc  # noqa: E402
import deal_engine as de  # noqa: E402
import flight_tracker as ft  # noqa: E402

DATA_DIR = Path.home() / ".local" / "share" / "india-flight-tracker"
PYTHON_BIN = str(DATA_DIR / "venv" / "bin" / "python")
DIGEST_LABEL = "com.indiaflighttracker.dailydigest"
DIGEST_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{DIGEST_LABEL}.plist"

# Curated high-value global destinations (rotated across year-round sample windows)
DEST_POOL: list[str] = ["DXB", "SIN", "BKK", "CMB", "FCO", "HAN", "KUL", "DPS", "NRT", "LHR", "CDG", "AUH"]
ALT_HUBS_DEFAULT: list[str] = ["HYD", "MAA", "BOM", "DEL", "COK"]


def pick_year_windows(today: date, seed_offset: int = 0) -> list[tuple[date, int]]:
    """5 spread-out round-trip windows covering the whole year (within reliable schedule horizon)."""
    offsets = [42, 92, 152, 215, 278]
    nights_list = [5, 6, 7, 6, 7]
    windows = []
    for i, (off, n) in enumerate(zip(offsets, nights_list)):
        jitter = ((seed_offset + i * 3) % 7) - 3
        windows.append((today + timedelta(days=max(21, off + jitter)), n))
    return windows


def run_digest(
    *,
    top_k: int = 3,
    send_telegram: bool = True,
    max_probes: int = 20,
    cabin_name: str = "economy",
) -> dict[str, Any]:
    cfg = ft.load_config()
    home = (cfg.get("home_airport") or "BLR").upper()
    alt_pool = [a for a in (cfg.get("alt_airports") or ALT_HUBS_DEFAULT) if a != home]
    currency = (cfg.get("default_currency") or "INR").upper()
    filter_mode = cfg.get("junk_filter", "balanced")
    seat = ft.SEAT_MAP[cabin_name]
    pax = ft.PassengerInfo(adults=1)

    today = date.today()
    day_seed = today.timetuple().tm_yday
    windows = pick_year_windows(today, seed_offset=day_seed)

    # Build a balanced probe matrix: home airport across destinations + alt airports across destinations
    # Rotates daily so over a few days EVERY destination × hub × season gets covered politely!
    rng = random.Random(day_seed)
    dests_rotated = DEST_POOL[:]
    rng.shuffle(dests_rotated)
    alts_rotated = alt_pool[:]
    rng.shuffle(alts_rotated)

    probes: list[tuple[str, str, date, int, bool]] = []
    # Home airport probes (half of budget) across spread-out year windows
    for i, dest in enumerate(dests_rotated[:6]):
        dep_dt, nights = windows[i % len(windows)]
        probes.append((home, dest, dep_dt, nights, False))
    # Non-home airport probes (other half) across spread-out year windows
    for i, dest in enumerate(dests_rotated[:6]):
        alt = alts_rotated[i % len(alts_rotated)]
        dep_dt, nights = windows[(i + 1) % len(windows)]
        probes.append((alt, dest, dep_dt, nights, True))
    # Bonus iconic long-haul / seasonal checks
    for dest in ["FCO", "DXB", "NRT", "LHR"]:
        if len(probes) >= max_probes:
            break
        dep_dt, nights = windows[(day_seed + len(probes)) % len(windows)]
        orig = home if len(probes) % 2 == 0 else alts_rotated[len(probes) % len(alts_rotated)]
        pair_key = (orig, dest, dep_dt)
        if not any((p[0], p[1], p[2]) == pair_key for p in probes):
            probes.append((orig, dest, dep_dt, nights, orig != home))

    probes = probes[:max_probes]
    conn = ft.get_db()
    candidates: list[dict[str, Any]] = []
    home_best_by_dest: dict[str, float] = {}
    errors: list[str] = []

    for orig, dest, dep_dt, nights, is_alt in probes:
        if orig == dest:
            continue
        dep_s = dep_dt.isoformat()
        ret_s = (dep_dt + timedelta(days=nights)).isoformat()
        try:
            items, _, _, _ = ft.run_flight_query(
                orig, dest, dep_s, ret_s, seat, ft.MaxStops.ANY,
                ft.SortBy.CHEAPEST, pax, currency, top_n=4,
            )
            ft.polite_sleep(0.35, 0.75)
            if not items:
                continue
            clean, _, _ = de.filter_junk_itineraries(items, mode=filter_mode, requested_cabin=cabin_name)
            pool = clean or []
            if not pool:
                continue
            best = min(pool, key=lambda x: x["price"] or 1e12)

            # Judge against PRIOR local moat BEFORE saving current batch
            moat = de.get_moat_stats(
                conn, orig, dest, best["route_type"], "round-trip",
                cabin_name, travel_month=dep_s[:7], currency=currency,
            )
            jdg = de.judge_itinerary(best, moat)
            de.record_observations(conn, items, source="fli-daily-digest")

            if not is_alt:
                dk = (dest, dep_s)
                if dk not in home_best_by_dest or best["price"] < home_best_by_dest[dk]:
                    home_best_by_dest[dk] = float(best["price"])

            usual_p = moat.get("median")
            discount_pct = ((usual_p - best["price"]) / usual_p * 100.0) if (usual_p and usual_p > 0) else 0.0
            candidates.append(
                {
                    "origin": orig,
                    "home_airport": home,
                    "destination_iata": dest,
                    "city_name": dc.DEST_META.get(dest, (dest, "", "✈️", "", "default"))[0],
                    "country": dc.DEST_META.get(dest, (dest, "", "✈️", "", "default"))[1],
                    "depart_date": dep_s,
                    "return_date": ret_s,
                    "nights": nights,
                    "price": float(best["price"]),
                    "usual_price": float(usual_p) if usual_p and usual_p > best["price"] * 1.08 else None,
                    "discount_pct": round(discount_pct, 1),
                    "currency": currency,
                    "cabin": cabin_name,
                    "airline": best["primary_airline"],
                    "stops": best["stops"],
                    "duration_min": best["duration_min"],
                    "verdict": jdg["verdict"],
                    "score": jdg["score"],
                    "rationale": jdg["rationale"],
                    "booking_url": best["booking_deep_link"],
                    "is_alt_airport": is_alt,
                    "net_savings": None,
                }
            )
        except Exception as exc:
            errors.append(f"{orig}-{dest} {dep_s}: {exc}")

    # Annotate alt-airport deals with net savings vs home ONLY on the same departure date (avoids cross-season false savings!)
    for c in candidates:
        dk = (c["destination_iata"], c["depart_date"])
        if c["is_alt_airport"] and dk in home_best_by_dest:
            hp = home_best_by_dest[dk]
            pos = de.estimate_positioning_cost(home, c["origin"], currency)
            gross = hp - c["price"]
            c["net_savings"] = round(gross - pos, 0) if gross > pos else None

    # Pick diverse winners: best deals across the year (deduped by destination, ensuring mix of home + non-home!)
    candidates.sort(key=lambda x: (-x["score"], -x["discount_pct"], x["price"]))
    winners: list[dict[str, Any]] = []
    seen_dest: set[str] = set()

    # Ensure top home deal + top alt-airport deal if available
    home_cands = [c for c in candidates if not c["is_alt_airport"]]
    alt_cands = [c for c in candidates if c["is_alt_airport"] and ((c.get("net_savings") or 0) >= 2000 or c["discount_pct"] >= 18)]

    if home_cands:
        winners.append(home_cands[0])
        seen_dest.add(home_cands[0]["destination_iata"])
    if alt_cands:
        for ac in alt_cands:
            if ac["destination_iata"] not in seen_dest:
                winners.append(ac)
                seen_dest.add(ac["destination_iata"])
                break
    for c in candidates:
        if len(winners) >= top_k:
            break
        if c["destination_iata"] not in seen_dest:
            winners.append(c)
            seen_dest.add(c["destination_iata"])

    # Render boarding-pass JPEG cards, save selectable batch, and send to Telegram with interactive buttons!
    sent_results: list[dict[str, Any]] = []
    batch_items: list[dict[str, Any]] = []
    token = cfg.get("telegram_bot_token")
    chat_id = str(cfg.get("telegram_chat_id") or "")

    for idx, w in enumerate(winners, 1):
        w["deal_num"] = idx
        card_path = dc.render_deal_card(w)
        # Keep card captions clean — user selects a deal below to get the exact booking link!
        caption = dc.format_deal_caption({**w, "booking_url": ""})
        tg_ok = False
        tg_err = None
        if send_telegram and token and chat_id:
            resp = dc.send_telegram_photo(token, chat_id, card_path, caption)
            tg_ok = bool(resp.get("ok"))
            if not tg_ok:
                tg_err = str(resp)
            time.sleep(0.5)
        entry = {
            "id": idx,
            "origin": w["origin"],
            "destination": w["destination_iata"],
            "city": w["city_name"],
            "country": w.get("country", ""),
            "price": w["price"],
            "usual_price": w["usual_price"],
            "depart_date": w["depart_date"],
            "return_date": w["return_date"],
            "cabin": w["cabin"],
            "airline": w.get("airline"),
            "stops": w.get("stops"),
            "verdict": w["verdict"],
            "score": w["score"],
            "is_alt_airport": w["is_alt_airport"],
            "net_savings": w["net_savings"],
            "card_path": str(card_path),
            "booking_url": w["booking_url"],
            "telegram_sent": tg_ok,
            "telegram_error": tg_err,
        }
        sent_results.append(entry)
        batch_items.append(entry)

    # Save bulk batch so Telegram buttons, /links, and /book <id> can retrieve exact booking links on tap!
    if batch_items:
        shared_path = DATA_DIR / "shared_deals.json"
        shared_path.write_text(
            json.dumps({"saved_at": datetime.now().isoformat(timespec="seconds"), "deals": batch_items}, indent=2),
            encoding="utf-8",
        )

    # Send interactive Telegram selection picker right beneath the bulk cards
    if send_telegram and token and chat_id and batch_items:
        keyboard = [
            [
                {
                    "text": f"#{b['id']} {b['origin']}→{b['destination']} {b['city']} ({dc.fmt_inr(b['price'])})",
                    "callback_data": f"deal:{b['id']}",
                }
            ]
            for b in batch_items
        ]
        keyboard.append([{"text": "📎 Get All Booking Links", "callback_data": "deal:all"}])
        lines = ["Select a deal below to get the booking link:"]
        for b in batch_items:
            alt_tag = " [ALT]" if b["is_alt_airport"] else ""
            lines.append(f"#{b['id']} {b['origin']}→{b['destination']} ({b['city']}) — {dc.fmt_inr(b['price'])}{alt_tag} · {b['verdict']}")
        import urllib.request
        payload = {
            "chat_id": chat_id,
            "text": "\n".join(lines),
            "reply_markup": {"inline_keyboard": keyboard},
            "disable_web_page_preview": True,
        }
        try:
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=15).read()
        except Exception as exc:
            errors.append(f"picker_send: {exc}")

    return {
        "ran_at": datetime.now().isoformat(timespec="seconds"),
        "home": home,
        "probes_attempted": len(probes),
        "candidates_clean": len(candidates),
        "errors": errors[:5],
        "deals_sent": sent_results,
    }


def install_daily_launchd(hour: int = 9, minute: int = 0) -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    plist = {
        "Label": DIGEST_LABEL,
        "ProgramArguments": [PYTHON_BIN, str(Path(__file__).resolve()), "run", "--top", "3", "--send"],
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "StandardOutPath": str(DATA_DIR / "daily_digest.log"),
        "StandardErrorPath": str(DATA_DIR / "daily_digest.err.log"),
        "EnvironmentVariables": {"PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
    }
    DIGEST_PLIST.parent.mkdir(parents=True, exist_ok=True)
    with DIGEST_PLIST.open("wb") as fh:
        plistlib.dump(plist, fh)
    subprocess.run(["launchctl", "unload", str(DIGEST_PLIST)], check=False, capture_output=True)
    res = subprocess.run(["launchctl", "load", str(DIGEST_PLIST)], check=False, capture_output=True, text=True)
    return {
        "label": DIGEST_LABEL,
        "schedule": f"Daily at {hour:02d}:{minute:02d} local time",
        "plist": str(DIGEST_PLIST),
        "loaded": res.returncode == 0,
        "log": str(DATA_DIR / "daily_digest.log"),
    }


def main() -> None:
    p = argparse.ArgumentParser(description="Daily Year-Round Boarding-Pass Deal Digest")
    sub = p.add_subparsers(dest="cmd", required=True)

    rp = sub.add_parser("run")
    rp.add_argument("--top", type=int, default=3)
    rp.add_argument("--send", action="store_true")
    rp.add_argument("--max-probes", type=int, default=16)
    rp.add_argument("--class", dest="cabin", default="economy", choices=["economy", "premium-economy", "business", "first"])

    ip = sub.add_parser("install")
    ip.add_argument("--hour", type=int, default=9)
    ip.add_argument("--minute", type=int, default=0)

    sp = sub.add_parser("status")

    args = p.parse_args()
    if args.cmd == "run":
        out = run_digest(top_k=args.top, send_telegram=args.send, max_probes=args.max_probes, cabin_name=args.cabin)
        print(json.dumps(out, indent=2))
    elif args.cmd == "install":
        print(json.dumps(install_daily_launchd(args.hour, args.minute), indent=2))
    elif args.cmd == "status":
        installed = DIGEST_PLIST.exists()
        r = subprocess.run(["launchctl", "list", DIGEST_LABEL], check=False, capture_output=True) if installed else None
        print(json.dumps({"label": DIGEST_LABEL, "installed": installed, "loaded": bool(r and r.returncode == 0), "plist": str(DIGEST_PLIST)}, indent=2))


if __name__ == "__main__":
    main()
