#!/usr/bin/env python3
"""Deal Intelligence Engine for India Flight Price Tracker.

Provides:
  1. Local Fare Moat (SQLite `fare_observations` + percentile stats + cold-start baselines)
  2. Junk Itinerary Filter (strict / balanced / none with transparent drop reasons)
  3. Deal Detector (error/mistake fares, all-time lows, deep discounts, net-positive alt-airport deals)
  4. Judgement Call Engine (0-100 score + BOOK NOW / GOOD DEAL / FAIR / WAIT / SKIP + rationale)
  5. Anti-False-Alarm Pipeline (live re-check, positioning-cost buffer, cooldown deduplication)
  6. Multi-Channel Alert Dispatcher (macOS Notification Center, optional Telegram, Discord/Slack/Webhook)
  7. 24x7 Background Watcher Manager (macOS launchd LaunchAgent)
"""

from __future__ import annotations

import json
import math
import os
import plistlib
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

LAUNCHD_LABEL = "com.indiaflighttracker.watcher"
LAUNCHD_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"

# Rough round-trip domestic positioning costs (INR) between major Indian hubs
# Used to avoid false-positive "alt-airport deal" alerts!
POSITIONING_COST_TABLE: dict[frozenset[str], float] = {
    frozenset({"BLR", "MAA"}): 4200,
    frozenset({"BLR", "HYD"}): 5000,
    frozenset({"BLR", "COK"}): 4800,
    frozenset({"BLR", "BOM"}): 6500,
    frozenset({"BLR", "DEL"}): 9500,
    frozenset({"BLR", "CCU"}): 10000,
    frozenset({"MAA", "HYD"}): 5500,
    frozenset({"MAA", "COK"}): 5200,
    frozenset({"MAA", "BOM"}): 7200,
    frozenset({"MAA", "DEL"}): 9800,
    frozenset({"BOM", "PNQ"}): 1500,
    frozenset({"BOM", "AMD"}): 4800,
    frozenset({"BOM", "GOI"}): 5000,
    frozenset({"BOM", "GOX"}): 5000,
    frozenset({"BOM", "DEL"}): 7500,
    frozenset({"BOM", "HYD"}): 5500,
    frozenset({"DEL", "JAI"}): 2200,
    frozenset({"DEL", "IXC"}): 2500,
    frozenset({"DEL", "LKO"}): 4000,
    frozenset({"DEL", "ATQ"}): 4200,
    frozenset({"DEL", "CCU"}): 8500,
    frozenset({"DEL", "HYD"}): 8000,
    frozenset({"DEL", "MAA"}): 9800,
}

# Cold-start round-trip Economy baseline medians (INR) by destination band (used only when local moat n < 4)
CABIN_MULT = {
    "economy": 1.0,
    "premium-economy": 1.75,
    "business": 3.8,
    "first": 7.5,
}
INTL_BANDS: dict[str, tuple[set[str], float]] = {
    "south_asia": ({"CMB", "KTM", "DAC", "MLE", "PBH"}, 21000.0),
    "gulf": ({"DXB", "AUH", "SHJ", "DOH", "MCT", "BAH", "KWI", "RUH", "JED"}, 27000.0),
    "se_asia": ({"BKK", "DMK", "SIN", "KUL", "HKT", "CNX", "HAN", "SGN", "DAD", "DPS", "CGK", "MNL", "PNH", "RGN"}, 26500.0),
    "east_asia": ({"HKG", "TPE", "ICN", "GMP", "NRT", "HND", "KIX", "PVG", "PEK", "CAN"}, 48000.0),
    "europe": ({"LHR", "LGW", "CDG", "FRA", "MUC", "AMS", "ZRH", "FCO", "MXP", "MAD", "BCN", "VIE", "IST", "ATH", "BRU", "CPH", "DUB"}, 62000.0),
    "north_america": ({"JFK", "EWR", "ORD", "IAD", "BOS", "SFO", "LAX", "SEA", "DFW", "YYZ", "YVR"}, 92000.0),
    "oceania": ({"SYD", "MEL", "BNE", "PER", "AKL"}, 68000.0),
    "africa": ({"CAI", "NBO", "ADD", "JNB", "CPT", "MRU", "SEZ", "DAR"}, 45000.0),
}


# ---------------------------------------------------------------------------
# 1. Database Schema Extensions (Fare Moat + Cooldown Tracking)
# ---------------------------------------------------------------------------

def ensure_moat_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS fare_observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            route TEXT NOT NULL,
            origin TEXT NOT NULL,
            destination TEXT NOT NULL,
            route_type TEXT NOT NULL,
            trip_type TEXT NOT NULL,
            cabin TEXT NOT NULL,
            is_direct INTEGER NOT NULL DEFAULT 0,
            stops INTEGER NOT NULL DEFAULT 0,
            depart_date TEXT NOT NULL,
            return_date TEXT,
            travel_month TEXT NOT NULL,
            lead_days INTEGER NOT NULL,
            price REAL NOT NULL,
            currency TEXT NOT NULL,
            duration_min INTEGER,
            airline TEXT,
            source TEXT NOT NULL DEFAULT 'fli-google-flights',
            observed_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_obs_lookup ON fare_observations (route, trip_type, cabin, observed_at)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_obs_dest ON fare_observations (destination, trip_type, cabin)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS alert_dedup (
            dedup_key TEXT PRIMARY KEY,
            last_price REAL NOT NULL,
            last_sent_at TEXT NOT NULL
        )
        """
    )
    conn.commit()


def record_observations(
    conn: sqlite3.Connection,
    items: list[dict[str, Any]],
    source: str = "fli-google-flights",
    max_per_route: int = 8,
) -> int:
    """Persist real observed fares into the local moat (keeps top-priced diversity per query)."""
    ensure_moat_schema(conn)
    now = datetime.now().isoformat(timespec="seconds")
    today = date.today()
    grouped_count: dict[tuple[str, str, str, str], int] = {}
    rows = []
    for it in sorted(items, key=lambda x: x.get("price") or 1e12):
        price = it.get("price")
        if not price or price <= 0:
            continue
        origin = it.get("origin")
        dest = it.get("destination") or it.get("airport")
        if not origin or not dest:
            continue
        # Handle explore items where destination is city name and airport holds IATA
        dest_iata = it.get("airport") if (it.get("airport") and len(str(it.get("airport"))) == 3) else dest
        if len(str(dest_iata)) != 3:
            continue
        trip_type = it.get("trip_type") or ("round-trip" if it.get("return_date") else "one-way")
        cabin = it.get("cabin") or "economy"
        dep = it.get("depart_date")
        if not dep:
            continue
        key = (f"{origin}-{dest_iata}", trip_type, cabin, dep)
        cnt = grouped_count.get(key, 0)
        if cnt >= max_per_route:
            continue
        grouped_count[key] = cnt + 1
        try:
            dep_dt = datetime.strptime(dep, "%Y-%m-%d").date()
            lead_days = max(0, (dep_dt - today).days)
            travel_month = dep_dt.strftime("%Y-%m")
        except ValueError:
            lead_days = 0
            travel_month = dep[:7]
        stops = int(it.get("stops") or 0)
        rows.append(
            (
                f"{origin}-{dest_iata}",
                origin,
                dest_iata,
                it.get("route_type") or "international",
                trip_type,
                cabin,
                1 if stops == 0 else 0,
                stops,
                dep,
                it.get("return_date"),
                travel_month,
                lead_days,
                float(price),
                (it.get("currency") or "INR").upper(),
                it.get("duration_min"),
                it.get("primary_airline") or it.get("airline"),
                source,
                now,
            )
        )
    if rows:
        conn.executemany(
            """
            INSERT INTO fare_observations (
                route, origin, destination, route_type, trip_type, cabin,
                is_direct, stops, depart_date, return_date, travel_month,
                lead_days, price, currency, duration_min, airline, source, observed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.commit()
    return len(rows)


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def estimate_cold_start_baseline(
    origin: str,
    dest_iata: str,
    route_type: str,
    trip_type: str,
    cabin: str,
) -> float:
    """Fallback INR baseline when local fare moat has fewer than 4 observations for a route."""
    if route_type == "domestic":
        base_rt = 10500.0
    else:
        base_rt = 42000.0
        for _, (codes, band_rt) in INTL_BANDS.items():
            if dest_iata.upper() in codes:
                base_rt = band_rt
                break
    trip_mult = 1.0 if trip_type == "round-trip" else 0.58
    cab_mult = CABIN_MULT.get(cabin, 1.0)
    return round(base_rt * trip_mult * cab_mult, 0)


def get_moat_stats(
    conn: sqlite3.Connection,
    origin: str,
    dest_iata: str,
    route_type: str,
    trip_type: str,
    cabin: str,
    travel_month: str | None = None,
    currency: str = "INR",
    lookback_days: int = 180,
) -> dict[str, Any]:
    ensure_moat_schema(conn)
    route = f"{origin}-{dest_iata}"
    cutoff = (datetime.now() - timedelta(days=lookback_days)).isoformat(timespec="seconds")

    # Prefer month-matched observations when enough exist, else route-level observations
    rows = []
    scope = "route+month"
    if travel_month:
        rows = conn.execute(
            """
            SELECT price FROM fare_observations
            WHERE route = ? AND trip_type = ? AND cabin = ? AND travel_month = ?
              AND currency = ? AND observed_at >= ?
            ORDER BY price ASC
            """,
            (route, trip_type, cabin, travel_month, currency.upper(), cutoff),
        ).fetchall()
    if len(rows) < 6:
        scope = "route"
        rows = conn.execute(
            """
            SELECT price FROM fare_observations
            WHERE route = ? AND trip_type = ? AND cabin = ?
              AND currency = ? AND observed_at >= ?
            ORDER BY price ASC
            """,
            (route, trip_type, cabin, currency.upper(), cutoff),
        ).fetchall()

    prices = sorted(float(r["price"]) for r in rows)
    n = len(prices)
    if n >= 4:
        confidence = "high" if n >= 20 else ("medium" if n >= 10 else "low")
        return {
            "source": f"local-moat ({scope})",
            "samples": n,
            "confidence": confidence,
            "min": round(prices[0], 0),
            "p15": round(_percentile(prices, 0.15), 0),
            "p25": round(_percentile(prices, 0.25), 0),
            "median": round(_percentile(prices, 0.50), 0),
            "p75": round(_percentile(prices, 0.75), 0),
            "max": round(prices[-1], 0),
        }

    baseline = estimate_cold_start_baseline(origin, dest_iata, route_type, trip_type, cabin)
    return {
        "source": "cold-start-baseline",
        "samples": n,
        "confidence": "baseline",
        "min": round(prices[0], 0) if prices else None,
        "p15": round(baseline * 0.78, 0),
        "p25": round(baseline * 0.86, 0),
        "median": baseline,
        "p75": round(baseline * 1.18, 0),
        "max": round(prices[-1], 0) if prices else None,
    }


def get_moat_overview(conn: sqlite3.Connection, route_filter: str | None = None) -> list[dict[str, Any]]:
    ensure_moat_schema(conn)
    if route_filter:
        rows = conn.execute(
            """
            SELECT route, trip_type, cabin, currency,
                   COUNT(*) AS samples,
                   MIN(price) AS min_p,
                   MAX(price) AS max_p,
                   AVG(price) AS avg_p,
                   MIN(observed_at) AS first_seen,
                   MAX(observed_at) AS last_seen
            FROM fare_observations
            WHERE UPPER(route) LIKE ?
            GROUP BY route, trip_type, cabin, currency
            ORDER BY samples DESC, min_p ASC
            LIMIT 40
            """,
            (f"%{route_filter.upper()}%",),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT route, trip_type, cabin, currency,
                   COUNT(*) AS samples,
                   MIN(price) AS min_p,
                   MAX(price) AS max_p,
                   AVG(price) AS avg_p,
                   MIN(observed_at) AS first_seen,
                   MAX(observed_at) AS last_seen
            FROM fare_observations
            GROUP BY route, trip_type, cabin, currency
            ORDER BY samples DESC, min_p ASC
            LIMIT 40
            """
        ).fetchall()
    out = []
    for r in rows:
        p_rows = conn.execute(
            """
            SELECT price FROM fare_observations
            WHERE route = ? AND trip_type = ? AND cabin = ? AND currency = ?
            ORDER BY price ASC
            """,
            (r["route"], r["trip_type"], r["cabin"], r["currency"]),
        ).fetchall()
        vals = [float(x["price"]) for x in p_rows]
        out.append(
            {
                "route": r["route"],
                "trip_type": r["trip_type"],
                "cabin": r["cabin"],
                "currency": r["currency"],
                "samples": r["samples"],
                "min": round(r["min_p"], 0),
                "p20": round(_percentile(vals, 0.20), 0),
                "median": round(_percentile(vals, 0.50), 0),
                "max": round(r["max_p"], 0),
                "last_seen": r["last_seen"],
            }
        )
    return out


# ---------------------------------------------------------------------------
# 2. Positioning-Cost Estimator (avoids fake alt-airport savings)
# ---------------------------------------------------------------------------

def estimate_positioning_cost(home_iata: str, alt_iata: str, currency: str = "INR") -> float:
    if home_iata.upper() == alt_iata.upper():
        return 0.0
    if currency.upper() != "INR":
        return 60.0
    pair = frozenset({home_iata.upper(), alt_iata.upper()})
    return float(POSITIONING_COST_TABLE.get(pair, 7500.0))


# ---------------------------------------------------------------------------
# 3. Junk Itinerary Filter
# ---------------------------------------------------------------------------

def inspect_junk(
    it: dict[str, Any],
    mode: str = "balanced",
    fastest_duration_min: int | None = None,
    requested_cabin: str | None = None,
) -> list[str]:
    """Return list of junk reasons (empty list = clean itinerary)."""
    if mode == "none":
        return []

    reasons: list[str] = []
    route_type = it.get("route_type", "international")
    stops = int(it.get("stops") or 0)
    dur_min = int(it.get("duration_min") or 0)
    cabin = requested_cabin or it.get("cabin") or "economy"

    max_stops = 1 if (mode == "strict" and route_type == "domestic") else (
        1 if (mode == "strict" and route_type == "international") else (1 if route_type == "domestic" else 2)
    )
    if stops > max_stops:
        reasons.append(f"too-many-stops({stops}>{max_stops})")

    if it.get("self_transfer"):
        reasons.append("self-transfer-unprotected")

    if cabin in ("business", "first") and it.get("mixed_cabin"):
        if mode == "strict":
            reasons.append("mixed-cabin-downgrade")
        else:
            reasons.append("mixed-cabin-warn")

    max_layover = 240 if (mode == "strict" and route_type == "domestic") else (
        360 if route_type == "domestic" else (360 if mode == "strict" else 540)
    )
    min_layover = 55 if route_type == "international" else 40
    overnight_count = 0

    for branch_name in ("outbound", "return_leg"):
        b = it.get(branch_name)
        if not b:
            continue
        for lv in b.get("layovers") or []:
            ld = int(lv.get("duration_min") or 0)
            if lv.get("airport_change"):
                reasons.append("airport-change-layover")
            if ld > max_layover:
                reasons.append(f"long-layover({ld // 60}h{ld % 60}m)")
            elif 0 < ld < min_layover:
                reasons.append(f"risky-short-layover({ld}m)")
            if lv.get("overnight"):
                overnight_count += 1

    if overnight_count >= (1 if mode == "strict" else 2):
        reasons.append(f"overnight-layovers({overnight_count})")

    if fastest_duration_min and fastest_duration_min > 0 and dur_min > 0:
        ratio = dur_min / fastest_duration_min
        limit = 2.0 if mode == "strict" else (3.0 if route_type == "domestic" else 2.6)
        if ratio > limit and (dur_min - fastest_duration_min) > 180:
            reasons.append(f"detour-duration({ratio:.1f}x-fastest)")

    # In balanced mode, warnings like mixed-cabin-warn don't hard-reject unless strict
    if mode == "balanced":
        reasons = [r for r in reasons if r != "mixed-cabin-warn"]
    return sorted(set(reasons))


def filter_junk_itineraries(
    items: list[dict[str, Any]],
    mode: str = "balanced",
    requested_cabin: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """Split itineraries into (clean, junk, reason_counts)."""
    if mode == "none" or not items:
        return list(items), [], {}

    # Compute fastest duration per route so detour checks are fair
    fastest_by_route: dict[str, int] = {}
    for it in items:
        d = it.get("duration_min")
        rk = f"{it.get('origin')}-{it.get('destination')}"
        if d and d > 0:
            if rk not in fastest_by_route or d < fastest_by_route[rk]:
                fastest_by_route[rk] = d

    clean: list[dict[str, Any]] = []
    junk: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for it in items:
        rk = f"{it.get('origin')}-{it.get('destination')}"
        rs = inspect_junk(it, mode=mode, fastest_duration_min=fastest_by_route.get(rk), requested_cabin=requested_cabin)
        if rs:
            j = dict(it)
            j["junk_reasons"] = rs
            junk.append(j)
            for r in rs:
                label = r.split("(")[0]
                counts[label] = counts.get(label, 0) + 1
        else:
            clean.append(it)
    return clean, junk, counts


# ---------------------------------------------------------------------------
# 4. Deal Detector & Judgement Call Engine
# ---------------------------------------------------------------------------

def judge_itinerary(
    it: dict[str, Any],
    moat: dict[str, Any],
    junk_reasons: list[str] | None = None,
) -> dict[str, Any]:
    """Produce a 0-100 Deal Score, clear Verdict, deal flags, and concise rationale."""
    price = float(it.get("price") or 0)
    median = float(moat.get("median") or price or 1.0)
    discount_pct = ((median - price) / median * 100.0) if median > 0 else 0.0
    stops = int(it.get("stops") or 0)
    route_type = it.get("route_type", "international")
    dep_str = it.get("depart_date")
    lead_days = 0
    if dep_str:
        try:
            lead_days = (datetime.strptime(dep_str, "%Y-%m-%d").date() - date.today()).days
        except ValueError:
            pass

    if junk_reasons:
        return {
            "score": 18,
            "verdict": "SKIP (JUNK)",
            "discount_pct": round(discount_pct, 1),
            "deal_flags": [],
            "rationale": f"Rejected even at this price due to: {', '.join(junk_reasons)}.",
            "moat": moat,
        }

    # Base score centered at 55 when price == median
    score = 55.0 + max(-30.0, min(38.0, discount_pct * 1.15))

    deal_flags: list[str] = []
    atl = moat.get("min")
    n = int(moat.get("samples") or 0)
    if discount_pct >= 45.0 and n >= 4:
        deal_flags.append("POSSIBLE_ERROR_FARE")
        score += 10
    elif discount_pct >= 25.0:
        deal_flags.append("DEEP_DISCOUNT")
    elif discount_pct >= 15.0:
        deal_flags.append("BELOW_TYPICAL")

    if atl is not None and n >= 4 and price <= atl:
        deal_flags.append("ALL_TIME_LOW")
        score += 8
    elif n >= 4 and price <= float(moat.get("p15") or 0):
        deal_flags.append("TOP_15_PCT_DEAL")
        score += 5

    if stops == 0:
        score += 7
    elif stops == 1:
        score += 0
    else:
        score -= 8

    # Booking-window timing adjustment (India domestic vs international sweet spots)
    timing_note = ""
    if route_type == "domestic":
        if 21 <= lead_days <= 60:
            score += 4
            timing_note = "ideal domestic window (3–8w out)"
        elif lead_days > 150:
            score -= 6
            timing_note = "early for domestic (>5m out — fares often drop closer in)"
        elif lead_days < 10:
            score -= 5
            timing_note = "last-minute domestic window"
    else:
        if 45 <= lead_days <= 150:
            score += 4
            timing_note = "ideal international window"
        elif lead_days > 300:
            score -= 5
            timing_note = "very early (>10m out — more carriers still loading)"
        elif lead_days < 21:
            score -= 4
            timing_note = "short-notice international"

    score = int(round(max(0, min(100, score))))

    if "POSSIBLE_ERROR_FARE" in deal_flags:
        verdict = "BOOK NOW"
    elif score >= 82:
        verdict = "BOOK NOW"
    elif score >= 68:
        verdict = "GOOD DEAL"
    elif score >= 48:
        verdict = "FAIR / WATCH"
    else:
        verdict = "WAIT / OVERPRICED"

    basis = f"n={n} moat" if moat.get("confidence") != "baseline" else "cold-start baseline"
    if discount_pct >= 5:
        cmp_txt = f"{discount_pct:.0f}% below median ({basis})"
    elif discount_pct <= -5:
        cmp_txt = f"{abs(discount_pct):.0f}% above median ({basis})"
    else:
        cmp_txt = f"near median ({basis})"
    stop_txt = "Direct" if stops == 0 else f"{stops}-stop"
    parts = [cmp_txt, stop_txt]
    if timing_note:
        parts.append(timing_note)
    if "ALL_TIME_LOW" in deal_flags:
        parts.append("new local all-time low")
    if "POSSIBLE_ERROR_FARE" in deal_flags:
        parts.append("rare drop — verify & book promptly")

    return {
        "score": score,
        "verdict": verdict,
        "discount_pct": round(discount_pct, 1),
        "deal_flags": deal_flags,
        "rationale": "; ".join(parts) + ".",
        "moat": moat,
    }


def is_real_deal(judgement: dict[str, Any]) -> bool:
    if judgement["verdict"] in ("BOOK NOW",):
        return True
    flags = set(judgement.get("deal_flags") or [])
    return bool(flags & {"POSSIBLE_ERROR_FARE", "ALL_TIME_LOW", "DEEP_DISCOUNT", "TOP_15_PCT_DEAL"})


# ---------------------------------------------------------------------------
# 5. Alert Deduplication / Anti-Spam Cooldown
# ---------------------------------------------------------------------------

def should_send_alert(
    conn: sqlite3.Connection,
    dedup_key: str,
    price: float,
    cooldown_hours: float = 24.0,
    further_drop_pct: float = 5.0,
) -> bool:
    ensure_moat_schema(conn)
    row = conn.execute(
        "SELECT last_price, last_sent_at FROM alert_dedup WHERE dedup_key = ?",
        (dedup_key,),
    ).fetchone()
    if not row:
        return True
    last_price = float(row["last_price"])
    try:
        last_dt = datetime.fromisoformat(row["last_sent_at"])
        elapsed_h = (datetime.now() - last_dt).total_seconds() / 3600.0
    except Exception:
        elapsed_h = cooldown_hours + 1.0

    # Bypass cooldown if fare dropped materially further
    if last_price > 0 and price <= last_price * (1.0 - further_drop_pct / 100.0):
        return True
    return elapsed_h >= cooldown_hours


def mark_alert_sent(conn: sqlite3.Connection, dedup_key: str, price: float) -> None:
    ensure_moat_schema(conn)
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO alert_dedup (dedup_key, last_price, last_sent_at)
        VALUES (?, ?, ?)
        ON CONFLICT(dedup_key) DO UPDATE SET last_price = excluded.last_price, last_sent_at = excluded.last_sent_at
        """,
        (dedup_key, float(price), now),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# 6. Multi-Channel Alert Dispatcher (macOS + Telegram + Webhook/Discord/Slack)
# ---------------------------------------------------------------------------

def dispatch_notification(
    cfg: dict[str, Any],
    title: str,
    subtitle: str,
    message: str,
    urgent: bool = False,
) -> dict[str, bool]:
    channels: dict[str, bool] = {}

    # 1. Native macOS Notification Center
    if cfg.get("notify_enabled") and sys.platform == "darwin":
        esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
        sound = ' sound name "Glass"' if urgent else ""
        script = f'display notification "{esc(message)}" with title "{esc(title)}" subtitle "{esc(subtitle)}"{sound}'
        try:
            r = subprocess.run(["osascript", "-e", script], check=False, capture_output=True, timeout=5)
            channels["macos"] = (r.returncode == 0)
        except Exception:
            channels["macos"] = False

    # 2. Optional Telegram Bot (free mobile push 24x7)
    tg_token = cfg.get("telegram_bot_token")
    tg_chat = cfg.get("telegram_chat_id")
    if tg_token and tg_chat:
        url = f"https://api.telegram.org/bot{tg_token}/sendMessage"
        payload = json.dumps(
            {
                "chat_id": tg_chat,
                "text": f"*{title}*\n{subtitle}\n{message}",
                "parse_mode": "Markdown",
                "disable_web_page_preview": True,
            }
        ).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=8) as resp:
                channels["telegram"] = (200 <= resp.status < 300)
        except (urllib.error.URLError, TimeoutError, Exception):
            channels["telegram"] = False

    # 3. Optional Webhook (Slack / Discord / n8n / custom)
    webhook = cfg.get("webhook_url")
    if webhook:
        full_text = f"**{title}** — {subtitle}\n{message}"
        body = {"content": full_text, "text": full_text}
        try:
            req = urllib.request.Request(
                webhook,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                channels["webhook"] = (200 <= resp.status < 300)
        except (urllib.error.URLError, TimeoutError, Exception):
            channels["webhook"] = False

    return channels


# ---------------------------------------------------------------------------
# 7. 24x7 Watcher Daemon (macOS launchd LaunchAgent)
# ---------------------------------------------------------------------------

def daemon_install(
    python_path: str,
    script_path: str,
    interval_minutes: int = 180,
    log_dir: Path | None = None,
) -> dict[str, Any]:
    if sys.platform != "darwin":
        raise ValueError("launchd daemon install is macOS-only. Use cron or /schedule on this OS.")
    if interval_minutes < 30:
        raise ValueError("--interval-minutes must be at least 30 to avoid Google Flights rate limiting.")

    logs = log_dir or (Path.home() / ".local" / "share" / "india-flight-tracker")
    logs.mkdir(parents=True, exist_ok=True)
    stdout_log = str(logs / "watcher.log")
    stderr_log = str(logs / "watcher.err.log")

    plist_data = {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": [
            python_path,
            script_path,
            "watch",
            "check",
            "--verify",
            "--notify",
        ],
        "StartInterval": int(interval_minutes * 60),
        "RunAtLoad": True,
        "StandardOutPath": stdout_log,
        "StandardErrorPath": stderr_log,
        "EnvironmentVariables": {
            "PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        },
    }
    LAUNCHD_PLIST.parent.mkdir(parents=True, exist_ok=True)
    with LAUNCHD_PLIST.open("wb") as fh:
        plistlib.dump(plist_data, fh)

    subprocess.run(["launchctl", "unload", str(LAUNCHD_PLIST)], check=False, capture_output=True)
    load_res = subprocess.run(["launchctl", "load", str(LAUNCHD_PLIST)], check=False, capture_output=True, text=True)
    return {
        "label": LAUNCHD_LABEL,
        "plist": str(LAUNCHD_PLIST),
        "interval_minutes": interval_minutes,
        "stdout_log": stdout_log,
        "stderr_log": stderr_log,
        "loaded": (load_res.returncode == 0),
        "stderr": load_res.stderr.strip() if load_res.stderr else None,
    }


def daemon_uninstall() -> dict[str, Any]:
    removed = False
    if LAUNCHD_PLIST.exists():
        subprocess.run(["launchctl", "unload", str(LAUNCHD_PLIST)], check=False, capture_output=True)
        LAUNCHD_PLIST.unlink()
        removed = True
    return {"label": LAUNCHD_LABEL, "removed": removed}


def daemon_status() -> dict[str, Any]:
    logs = Path.home() / ".local" / "share" / "india-flight-tracker"
    log_path = logs / "watcher.log"
    err_path = logs / "watcher.err.log"
    installed = LAUNCHD_PLIST.exists()
    interval_min = None
    if installed:
        try:
            with LAUNCHD_PLIST.open("rb") as fh:
                data = plistlib.load(fh)
            interval_min = int(data.get("StartInterval", 0)) // 60
        except Exception:
            pass
    loaded = False
    if sys.platform == "darwin" and installed:
        res = subprocess.run(["launchctl", "list", LAUNCHD_LABEL], check=False, capture_output=True, text=True)
        loaded = (res.returncode == 0)
    return {
        "label": LAUNCHD_LABEL,
        "installed": installed,
        "loaded": loaded,
        "interval_minutes": interval_min,
        "plist": str(LAUNCHD_PLIST),
        "log_exists": log_path.exists(),
        "log_path": str(log_path),
        "err_path": str(err_path),
    }
