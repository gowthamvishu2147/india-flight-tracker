#!/usr/bin/env python3
"""India Flight Price Tracker CLI v3 (round-trip default, real fare moat, junk filter, judgement calls, 24x7 daemon & alerts).

Subcommands:
  config   - Save home airport, alt airports, nights, junk filter, thresholds & alert channels
  airports - Search 117 verified Indian airports & metro/region aliases
  deals    - Home airport -> best cities & countries (ROUND-TRIP default) + positioning-adjusted alt alerts
  explore  - Alias for deals
  search   - Specific route (ROUND-TRIP default; --one-way supported) + junk filter + judgement calls
  book     - Confirm an option ID from last search to retrieve live airline/OTA + Google booking links
  scan     - Flexible date/year scan (up to 365 days, ROUND-TRIP default)
  watch    - Persistent local watchlist (add / list / remove / check --verify --notify)
  moat     - Inspect your local historical fare moat (median, p20, ATL, samples)
  alerts   - View, test, or clear multi-channel deal alerts (macOS / Telegram / Webhook)
  daemon   - Manage the 24x7 macOS LaunchAgent background watcher (install / status / logs / uninstall)
  history  - View watch snapshot history & trend sparklines
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sqlite3
import sys
import time
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import deal_engine as de  # noqa: E402

SKILL_DIR = SCRIPT_DIR.parent
AIRPORTS_FILE = SKILL_DIR / "resources" / "india_airports.json"
DATA_DIR = Path.home() / ".local" / "share" / "india-flight-tracker"
DEFAULT_DB_PATH = DATA_DIR / "tracker.db"
CONFIG_PATH = DATA_DIR / "config.json"
LAST_SEARCH_PATH = DATA_DIR / "last_search.json"
PYTHON_BIN = str(DATA_DIR / "venv" / "bin" / "python")

MAX_LOOKAHEAD_DAYS = 365
AIRLINE_SCHEDULE_ADVISORY_DAYS = 330

DEFAULT_CONFIG: dict[str, Any] = {
    "home_airport": None,
    "alt_airports": [],
    "default_nights": 5,
    "default_currency": "INR",
    "junk_filter": "balanced",
    "min_savings_inr": 3000.0,
    "min_savings_pct": 10.0,
    "alert_cooldown_hours": 24.0,
    "notify_enabled": False,
    "telegram_bot_token": None,
    "telegram_chat_id": None,
    "webhook_url": None,
}

try:
    from fli.models import (
        Airline,
        Airport,
        ExplorePlace,
        ExplorePlaceType,
        ExploreRegion,
        ExploreSearchFilters,
        FlightResult,
        FlightSearchFilters,
        FlightSegment,
        MaxStops,
        PassengerInfo,
        PriceLimit,
        SeatType,
        SortBy,
        TripType,
    )
    from fli.search import SearchExplore, SearchFlights
    from fli.search.exceptions import (
        SearchClientError,
        SearchConnectionError,
        SearchHTTPError,
        SearchParseError,
        SearchRejectedError,
        SearchTimeoutError,
    )
except ImportError as exc:
    print(
        json.dumps(
            {
                "error": "missing_dependency",
                "message": f"Could not import fli ({exc}). Run with: {PYTHON_BIN}",
            },
            indent=2,
        ),
        file=sys.stderr,
    )
    sys.exit(2)


# ---------------------------------------------------------------------------
# Reference data & local config
# ---------------------------------------------------------------------------

def load_india_data() -> dict[str, Any]:
    with AIRPORTS_FILE.open("r", encoding="utf-8") as fh:
        return json.load(fh)


INDIA_DATA = load_india_data()
INDIA_AIRPORTS: dict[str, dict[str, Any]] = INDIA_DATA["airports"]
INDIA_ALIASES: dict[str, list[str]] = INDIA_DATA["aliases"]
DEFAULT_CURRENCY: str = INDIA_DATA.get("default_currency", "INR")
DEFAULT_LANGUAGE: str = INDIA_DATA.get("default_language", "en-IN")
DEFAULT_COUNTRY: str = INDIA_DATA.get("default_country", "IN")


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            stored = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                cfg.update(stored)
        except Exception:
            pass
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass


def save_last_search(entries: list[dict[str, Any]], meta: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "meta": meta,
        "options": entries,
    }
    LAST_SEARCH_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def load_last_search() -> dict[str, Any] | None:
    if not LAST_SEARCH_PATH.exists():
        return None
    try:
        return json.loads(LAST_SEARCH_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None


SEAT_MAP: dict[str, SeatType] = {
    "economy": SeatType.ECONOMY,
    "eco": SeatType.ECONOMY,
    "premium": SeatType.PREMIUM_ECONOMY,
    "premium-economy": SeatType.PREMIUM_ECONOMY,
    "premium_economy": SeatType.PREMIUM_ECONOMY,
    "pe": SeatType.PREMIUM_ECONOMY,
    "business": SeatType.BUSINESS,
    "biz": SeatType.BUSINESS,
    "first": SeatType.FIRST,
    "first-class": SeatType.FIRST,
}
SEAT_LABEL: dict[SeatType, str] = {
    SeatType.ECONOMY: "economy",
    SeatType.PREMIUM_ECONOMY: "premium-economy",
    SeatType.BUSINESS: "business",
    SeatType.FIRST: "first",
}
ALL_CABINS: list[SeatType] = [
    SeatType.ECONOMY,
    SeatType.PREMIUM_ECONOMY,
    SeatType.BUSINESS,
    SeatType.FIRST,
]
STOPS_MAP: dict[str, MaxStops] = {
    "any": MaxStops.ANY,
    "all": MaxStops.ANY,
    "direct": MaxStops.NON_STOP,
    "nonstop": MaxStops.NON_STOP,
    "non-stop": MaxStops.NON_STOP,
    "0": MaxStops.NON_STOP,
    "1": MaxStops.ONE_STOP_OR_FEWER,
    "1stop": MaxStops.ONE_STOP_OR_FEWER,
    "1-stop": MaxStops.ONE_STOP_OR_FEWER,
    "2": MaxStops.TWO_OR_FEWER_STOPS,
    "2stops": MaxStops.TWO_OR_FEWER_STOPS,
    "2-stops": MaxStops.TWO_OR_FEWER_STOPS,
}
STOPS_LABEL: dict[MaxStops, str] = {
    MaxStops.ANY: "any",
    MaxStops.NON_STOP: "direct",
    MaxStops.ONE_STOP_OR_FEWER: "1-stop-max",
    MaxStops.TWO_OR_FEWER_STOPS: "2-stops-max",
}
REGION_MAP: dict[str, ExploreRegion | ExplorePlace] = {
    "anywhere": ExploreRegion.ANYWHERE,
    "world": ExploreRegion.ANYWHERE,
    "europe": ExploreRegion.EUROPE,
    "southern-europe": ExploreRegion.SOUTHERN_EUROPE,
    "asia": ExploreRegion.ASIA,
    "africa": ExploreRegion.AFRICA,
    "north-america": ExploreRegion.NORTH_AMERICA,
    "south-america": ExploreRegion.SOUTH_AMERICA,
    "oceania": ExploreRegion.OCEANIA,
    "india": ExplorePlace(mid=INDIA_DATA.get("country_mid", "/m/03rk0"), type_code=ExplorePlaceType.REGION),
    "domestic": ExplorePlace(mid=INDIA_DATA.get("country_mid", "/m/03rk0"), type_code=ExplorePlaceType.REGION),
}
CURRENCY_SYMBOLS: dict[str, str] = {
    "INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "AED": "AED ", "SGD": "S$", "THB": "฿", "JPY": "¥",
}


# ---------------------------------------------------------------------------
# Formatting & helpers
# ---------------------------------------------------------------------------

def fmt_money(amount: float | None, currency: str = DEFAULT_CURRENCY) -> str:
    if amount is None:
        return "N/A"
    sym = CURRENCY_SYMBOLS.get(currency.upper(), f"{currency.upper()} ")
    if currency.upper() == "INR":
        n = int(round(amount))
        s = str(abs(n))
        if len(s) > 3:
            last3 = s[-3:]
            rest = s[:-3]
            groups = []
            while len(rest) > 2:
                groups.insert(0, rest[-2:])
                rest = rest[:-2]
            if rest:
                groups.insert(0, rest)
            formatted = ",".join(groups) + "," + last3
        else:
            formatted = s
        return f"{'-' if n < 0 else ''}{sym}{formatted}"
    return f"{sym}{amount:,.0f}"


def fmt_duration(minutes: int | None) -> str:
    if not minutes or minutes <= 0:
        return "N/A"
    h, m = divmod(int(minutes), 60)
    if h == 0:
        return f"{m}m"
    if m == 0:
        return f"{h}h"
    return f"{h}h {m}m"


def classify_route(origin: str, destination: str) -> str:
    return "domestic" if (origin in INDIA_AIRPORTS and destination in INDIA_AIRPORTS) else "international"


def expand_airports(raw: str) -> list[str]:
    codes: list[str] = []
    for token in raw.split(","):
        key = token.strip().upper().replace(" ", "_").replace("-", "_")
        if not key:
            continue
        if key in INDIA_ALIASES:
            for c in INDIA_ALIASES[key]:
                if c not in codes:
                    codes.append(c)
        elif key in Airport.__members__:
            if key not in codes:
                codes.append(key)
        else:
            matched = [iata for iata, info in INDIA_AIRPORTS.items() if key.lower().replace("_", " ") == info["city"].lower()]
            if matched:
                for c in matched:
                    if c not in codes:
                        codes.append(c)
            else:
                raise ValueError(f"Unknown airport code or alias: '{token.strip()}'. Run 'airports' to look up Indian codes.")
    if not codes:
        raise ValueError("No valid airport codes provided.")
    return codes


def resolve_origins(raw: str | None, cfg: dict[str, Any]) -> list[str]:
    if raw:
        return expand_airports(raw)
    if cfg.get("home_airport"):
        return expand_airports(cfg["home_airport"])
    raise ValueError("No origin airport specified and no home airport saved. Pass --from <IATA> or run: config set --home <IATA>")


def resolve_alt_airports(home_airports: list[str], raw_alt: str | None, cfg: dict[str, Any], limit: int = 3) -> list[str]:
    home_set = set(home_airports)
    if raw_alt:
        candidates = expand_airports(raw_alt)
    elif cfg.get("alt_airports"):
        candidates = [c for c in cfg["alt_airports"] if c in Airport.__members__]
    else:
        candidates = list(INDIA_ALIASES.get("METROS", ["DEL", "BOM", "BLR", "MAA", "HYD", "CCU"]))
    filtered = [c for c in candidates if c not in home_set]
    return filtered[:limit] if limit > 0 else filtered


def parse_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"Invalid date '{value}'. Expected YYYY-MM-DD.") from exc


def validate_horizon(target_date: date, label: str = "travel date") -> list[str]:
    today = date.today()
    warnings: list[str] = []
    if target_date < today:
        raise ValueError(f"{label} ({target_date.isoformat()}) cannot be in the past.")
    days_out = (target_date - today).days
    if days_out > MAX_LOOKAHEAD_DAYS:
        raise ValueError(f"{label} ({target_date.isoformat()}) is {days_out} days ahead; max lookahead is {MAX_LOOKAHEAD_DAYS} days (1 year).")
    if days_out > AIRLINE_SCHEDULE_ADVISORY_DAYS:
        warnings.append(f"{target_date.isoformat()} is {days_out} days ahead — many airlines release schedules 330–355 days out, so inventory may be sparse.")
    return warnings


def google_flights_url(
    origin: str, destination: str, depart_date: str, return_date: str | None = None,
    seat: SeatType = SeatType.ECONOMY, stops: MaxStops = MaxStops.ANY, currency: str = DEFAULT_CURRENCY,
) -> str:
    cabin_phrase = {
        SeatType.ECONOMY: "economy", SeatType.PREMIUM_ECONOMY: "premium economy",
        SeatType.BUSINESS: "business class", SeatType.FIRST: "first class",
    }[seat]
    stop_phrase = " nonstop" if stops == MaxStops.NON_STOP else ""
    if return_date:
        q = f"Flights from {origin} to {destination} on {depart_date} returning {return_date} {cabin_phrase}{stop_phrase}"
    else:
        q = f"One way flights from {origin} to {destination} on {depart_date} {cabin_phrase}{stop_phrase}"
    return f"https://www.google.com/travel/flights?{urllib.parse.urlencode({'q': q, 'curr': currency.upper(), 'hl': DEFAULT_LANGUAGE, 'gl': DEFAULT_COUNTRY})}"


def parse_airlines(raw: str | None) -> list[Airline] | None:
    if not raw:
        return None
    out: list[Airline] = []
    for tok in raw.split(","):
        code = tok.strip().upper()
        if not code:
            continue
        if code in Airline.__members__:
            out.append(Airline[code])
        else:
            raise ValueError(f"Unknown airline IATA code: '{code}'.")
    return out or None


def with_retry(fn, retries: int = 3, base_delay: float = 1.5):
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            return fn()
        except (SearchConnectionError, SearchTimeoutError, SearchHTTPError, SearchRejectedError) as exc:
            last_exc = exc
            if attempt == retries - 1:
                break
            delay = base_delay * (2 ** attempt) + random.uniform(0.3, 0.9)
            if isinstance(exc, SearchRejectedError):
                delay += 1.5
            time.sleep(delay)
        except (SearchClientError, SearchParseError):
            raise
    assert last_exc is not None
    raise last_exc


def polite_sleep(low: float = 0.25, high: float = 0.65) -> None:
    time.sleep(random.uniform(low, high))


# ---------------------------------------------------------------------------
# Database (SQLite watches, snapshots, alerts + moat tables via deal_engine)
# ---------------------------------------------------------------------------

def get_db(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS watches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            origins TEXT NOT NULL,
            destinations TEXT NOT NULL,
            trip_type TEXT NOT NULL DEFAULT 'round-trip',
            mode TEXT NOT NULL,
            depart_date TEXT,
            return_date TEXT,
            from_date TEXT,
            to_date TEXT,
            trip_duration INTEGER,
            step_days INTEGER DEFAULT 7,
            cabin TEXT NOT NULL DEFAULT 'economy',
            stops TEXT NOT NULL DEFAULT 'any',
            adults INTEGER NOT NULL DEFAULT 1,
            target_price REAL,
            compare_alt INTEGER NOT NULL DEFAULT 0,
            alt_airports TEXT,
            currency TEXT NOT NULL DEFAULT 'INR',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
        """
    )
    existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(watches)").fetchall()}
    for col, ddl in [
        ("trip_type", "TEXT NOT NULL DEFAULT 'round-trip'"),
        ("compare_alt", "INTEGER NOT NULL DEFAULT 0"),
        ("alt_airports", "TEXT"),
    ]:
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE watches ADD COLUMN {col} {ddl}")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            watch_id INTEGER,
            route TEXT NOT NULL,
            route_type TEXT NOT NULL,
            cabin TEXT NOT NULL,
            stops_filter TEXT NOT NULL,
            depart_date TEXT NOT NULL,
            return_date TEXT,
            lowest_price REAL,
            lowest_direct_price REAL,
            lowest_connecting_price REAL,
            best_price REAL,
            best_airline TEXT,
            best_duration_min INTEGER,
            best_stops INTEGER,
            currency TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            details_json TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_type TEXT NOT NULL,
            watch_id INTEGER,
            destination TEXT NOT NULL,
            home_airport TEXT,
            home_price REAL,
            deal_airport TEXT NOT NULL,
            deal_price REAL NOT NULL,
            savings_amount REAL,
            savings_pct REAL,
            trip_type TEXT NOT NULL,
            depart_date TEXT,
            return_date TEXT,
            cabin TEXT,
            airline TEXT,
            currency TEXT NOT NULL,
            message TEXT NOT NULL,
            notified INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )
        """
    )
    de.ensure_moat_schema(conn)
    conn.commit()
    return conn


def log_alert_with_dedup(
    conn: sqlite3.Connection,
    cfg: dict[str, Any],
    *,
    alert_type: str,
    dedup_key: str,
    destination: str,
    deal_airport: str,
    deal_price: float,
    trip_type: str,
    currency: str,
    message: str,
    home_airport: str | None = None,
    home_price: float | None = None,
    savings_amount: float | None = None,
    savings_pct: float | None = None,
    depart_date: str | None = None,
    return_date: str | None = None,
    cabin: str | None = None,
    airline: str | None = None,
    watch_id: int | None = None,
    notify: bool = False,
    urgent: bool = False,
) -> dict[str, Any] | None:
    cooldown = float(cfg.get("alert_cooldown_hours", 24.0))
    if not de.should_send_alert(conn, dedup_key, deal_price, cooldown_hours=cooldown):
        return None

    channels: dict[str, bool] = {}
    if notify:
        title_map = {
            "alt_airport_deal": "Alt-Airport Net Deal!",
            "error_fare": "POSSIBLE ERROR FARE!",
            "all_time_low": "New All-Time Low!",
            "real_deal": "Verified Deal — BOOK NOW",
            "price_drop": "Flight Price Drop!",
            "target_hit": "Target Price Hit!",
        }
        title = title_map.get(alert_type, "Flight Deal Alert")
        subtitle = f"{deal_airport}→{destination} ({fmt_money(deal_price, currency)})"
        channels = de.dispatch_notification(cfg, title, subtitle, message, urgent=urgent)

    de.mark_alert_sent(conn, dedup_key, deal_price)
    notified = 1 if any(channels.values()) else 0
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO alerts (
            alert_type, watch_id, destination, home_airport, home_price,
            deal_airport, deal_price, savings_amount, savings_pct,
            trip_type, depart_date, return_date, cabin, airline,
            currency, message, notified, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            alert_type, watch_id, destination, home_airport, home_price,
            deal_airport, deal_price, savings_amount, savings_pct,
            trip_type, depart_date, return_date, cabin, airline,
            currency, message, notified, now,
        ),
    )
    conn.commit()
    return {
        "alert_type": alert_type,
        "destination": destination,
        "deal_airport": deal_airport,
        "deal_price": deal_price,
        "savings_amount": savings_amount,
        "savings_pct": savings_pct,
        "message": message,
        "channels": channels,
        "notified": bool(notified),
        "created_at": now,
    }


def record_snapshot(
    conn: sqlite3.Connection,
    watch_id: int | None,
    route: str,
    route_type: str,
    cabin: str,
    stops_filter: str,
    depart_date: str,
    return_date: str | None,
    lowest_price: float | None,
    lowest_direct_price: float | None,
    lowest_connecting_price: float | None,
    best_item: dict[str, Any] | None,
    currency: str,
) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO snapshots (
            watch_id, route, route_type, cabin, stops_filter,
            depart_date, return_date, lowest_price, lowest_direct_price,
            lowest_connecting_price, best_price, best_airline,
            best_duration_min, best_stops, currency, checked_at, details_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            watch_id, route, route_type, cabin, stops_filter,
            depart_date, return_date, lowest_price, lowest_direct_price,
            lowest_connecting_price,
            best_item["price"] if best_item else None,
            best_item["primary_airline"] if best_item else None,
            best_item["duration_min"] if best_item else None,
            best_item["stops"] if best_item else None,
            currency, now,
            json.dumps(best_item) if best_item else None,
        ),
    )
    conn.commit()


def sparkline(values: list[float]) -> str:
    if not values:
        return ""
    bars = "▁▂▃▄▅▆▇█"
    lo, hi = min(values), max(values)
    if hi == lo:
        return bars[3] * len(values)
    return "".join(bars[min(len(bars) - 1, int((v - lo) / (hi - lo) * (len(bars) - 1)))] for v in values)


# ---------------------------------------------------------------------------
# Serialization & Live Search Engine
# ---------------------------------------------------------------------------

def _serialize_leg(leg: Any) -> dict[str, Any]:
    dep_code = leg.departure_airport.name if hasattr(leg.departure_airport, "name") else str(leg.departure_airport)
    arr_code = leg.arrival_airport.name if hasattr(leg.arrival_airport, "name") else str(leg.arrival_airport)
    airline_code = leg.airline.name if hasattr(leg.airline, "name") else str(leg.airline)
    return {
        "airline_code": airline_code,
        "flight_number": leg.flight_number,
        "from": dep_code,
        "to": arr_code,
        "depart": leg.departure_datetime.strftime("%Y-%m-%d %H:%M") if leg.departure_datetime else None,
        "arrive": leg.arrival_datetime.strftime("%Y-%m-%d %H:%M") if leg.arrival_datetime else None,
        "duration_min": leg.duration,
        "aircraft": leg.aircraft,
        "overnight": bool(leg.overnight),
    }


def _serialize_single_result(fr: FlightResult) -> dict[str, Any]:
    layovers = []
    for lv in (fr.layovers or []):
        lv_code = lv.airport.name if hasattr(lv.airport, "name") else str(lv.airport)
        layovers.append(
            {
                "airport": lv_code,
                "city": lv.city,
                "duration_min": lv.duration,
                "overnight": bool(lv.overnight),
                "airport_change": bool(lv.change_of_airport),
            }
        )
    return {
        "price": float(fr.price) if fr.price is not None else None,
        "currency": fr.currency or DEFAULT_CURRENCY,
        "duration_min": fr.duration,
        "stops": fr.stops,
        "is_direct": fr.stops == 0,
        "primary_airline": fr.primary_airline_name or (fr.primary_airline.name if fr.primary_airline else None),
        "primary_airline_code": fr.primary_airline.name if fr.primary_airline else None,
        "self_transfer": bool(fr.self_transfer),
        "mixed_cabin": bool(fr.mixed_cabin),
        "co2_kg": round(fr.co2_emissions_g / 1000.0, 1) if fr.co2_emissions_g else None,
        "emissions_tag": fr.emissions_tag,
        "layovers": layovers,
        "legs": [_serialize_leg(leg) for leg in (fr.legs or [])],
    }


def compute_value_score(rec: dict[str, Any]) -> float:
    price = rec.get("price") or 1e9
    dur_h = (rec.get("duration_min") or 0) / 60.0
    stops = rec.get("stops") or 0
    penalty = 0.0
    if stops > 0:
        penalty += 0.08 * stops * price
    if rec.get("self_transfer"):
        penalty += 0.12 * price
    if rec.get("mixed_cabin"):
        penalty += 0.05 * price
    for branch in ("outbound", "return_leg"):
        b = rec.get(branch)
        if not b:
            continue
        for lv in b.get("layovers") or []:
            if lv.get("airport_change"):
                penalty += 0.10 * price
            if lv.get("overnight"):
                penalty += 0.04 * price
    dur_weight = 350.0 if rec.get("route_type") == "domestic" else 900.0
    if rec.get("cabin") in ("business", "first"):
        dur_weight *= 2.5
    return round(price + dur_h * dur_weight + penalty, 2)


def serialize_itinerary(
    item: FlightResult | tuple[FlightResult, ...],
    origin: str, destination: str, depart_date: str, return_date: str | None,
    seat: SeatType, currency: str, passengers: PassengerInfo, searcher: SearchFlights,
) -> dict[str, Any]:
    deep_url = searcher.build_flight_booking_url(
        item, currency=currency.upper(), language=DEFAULT_LANGUAGE,
        country=DEFAULT_COUNTRY, seat_type=seat, passenger_info=passengers,
    )
    if isinstance(item, tuple):
        outbound = _serialize_single_result(item[0])
        ret = _serialize_single_result(item[1]) if len(item) > 1 else None
        rec = {
            "route": f"{origin}-{destination}", "origin": origin, "destination": destination,
            "route_type": classify_route(origin, destination), "trip_type": "round-trip",
            "depart_date": depart_date, "return_date": return_date, "cabin": SEAT_LABEL[seat],
            "price": outbound["price"], "currency": outbound["currency"] or currency,
            "duration_min": (outbound["duration_min"] or 0) + ((ret["duration_min"] or 0) if ret else 0),
            "stops": max(outbound["stops"] or 0, (ret["stops"] or 0) if ret else 0),
            "is_direct": outbound["is_direct"] and (ret["is_direct"] if ret else True),
            "primary_airline": outbound["primary_airline"],
            "self_transfer": bool(outbound["self_transfer"] or (ret and ret["self_transfer"])),
            "mixed_cabin": bool(outbound["mixed_cabin"] or (ret and ret["mixed_cabin"])),
            "outbound": outbound, "return_leg": ret, "booking_deep_link": deep_url,
            "adults": passengers.adults, "children": passengers.children,
            "infants_seat": passengers.infants_in_seat, "infants_lap": passengers.infants_on_lap,
        }
    else:
        single = _serialize_single_result(item)
        rec = {
            "route": f"{origin}-{destination}", "origin": origin, "destination": destination,
            "route_type": classify_route(origin, destination), "trip_type": "one-way",
            "depart_date": depart_date, "return_date": None, "cabin": SEAT_LABEL[seat],
            "price": single["price"], "currency": single["currency"] or currency,
            "duration_min": single["duration_min"], "stops": single["stops"],
            "is_direct": single["is_direct"], "primary_airline": single["primary_airline"],
            "self_transfer": single["self_transfer"], "mixed_cabin": single["mixed_cabin"],
            "outbound": single, "return_leg": None, "booking_deep_link": deep_url,
            "adults": passengers.adults, "children": passengers.children,
            "infants_seat": passengers.infants_in_seat, "infants_lap": passengers.infants_on_lap,
        }
    rec["value_score"] = compute_value_score(rec)
    return rec


def run_flight_query(
    origin: str, destination: str, depart_date: str, return_date: str | None,
    seat: SeatType, stops: MaxStops, sort_by: SortBy, passengers: PassengerInfo,
    currency: str, top_n: int = 8, max_price: int | None = None,
    max_duration: int | None = None, airlines: list[Airline] | None = None,
    airlines_exclude: list[Airline] | None = None,
) -> tuple[list[dict[str, Any]], list[Any], FlightSearchFilters, SearchFlights]:
    segments = [FlightSegment(departure_airport=[[Airport[origin], 0]], arrival_airport=[[Airport[destination], 0]], travel_date=depart_date)]
    trip_type = TripType.ONE_WAY
    if return_date:
        trip_type = TripType.ROUND_TRIP
        segments.append(FlightSegment(departure_airport=[[Airport[destination], 0]], arrival_airport=[[Airport[origin], 0]], travel_date=return_date))
    filters = FlightSearchFilters(
        trip_type=trip_type, passenger_info=passengers, flight_segments=segments,
        stops=stops, seat_type=seat, sort_by=sort_by,
        price_limit=PriceLimit(max_price=max_price) if max_price else None,
        max_duration=max_duration, airlines=airlines, airlines_exclude=airlines_exclude,
    )
    searcher = SearchFlights()
    eff_top = min(top_n, 10) if return_date else top_n
    raw = with_retry(lambda: searcher.search(filters, top_n=eff_top, currency=currency.upper(), language=DEFAULT_LANGUAGE, country=DEFAULT_COUNTRY))
    if not raw:
        return [], [], filters, searcher
    raw_clean = [item for item in raw if item is not None]
    serialized = [serialize_itinerary(item, origin, destination, depart_date, return_date, seat, currency.upper(), passengers, searcher) for item in raw_clean]
    return serialized, raw_clean, filters, searcher


def verify_price_live(
    origin: str, destination: str, depart_date: str, return_date: str | None,
    seat: SeatType, stops: MaxStops, passengers: PassengerInfo, currency: str,
    candidate_price: float, tolerance_pct: float = 10.0,
) -> tuple[bool, float | None]:
    """Anti-false-alarm gate: re-query exact route/date once to confirm fare is live & real."""
    try:
        polite_sleep(1.0, 2.0)
        items, _, _, _ = run_flight_query(
            origin, destination, depart_date, return_date, seat, stops,
            SortBy.CHEAPEST, passengers, currency, top_n=3,
        )
        if not items:
            return False, None
        live_min = min(x["price"] for x in items if x["price"] is not None)
        is_confirmed = live_min <= candidate_price * (1.0 + tolerance_pct / 100.0)
        return is_confirmed, float(live_min)
    except Exception:
        return False, None


def _leg_sig(obj: dict[str, Any]) -> list[tuple[str, str]]:
    return [(l["airline_code"], str(l["flight_number"])) for l in (obj.get("legs") or [])]


def _raw_leg_sig(fr: FlightResult) -> list[tuple[str, str]]:
    return [((l.airline.name if hasattr(l.airline, "name") else str(l.airline)), str(l.flight_number)) for l in (fr.legs or [])]


def dedupe_itineraries(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[Any, ...]] = set()
    out: list[dict[str, Any]] = []
    for it in items:
        ob_sig = tuple((l["airline_code"], l["flight_number"], l["depart"]) for l in it["outbound"]["legs"])
        rl = it.get("return_leg")
        rl_sig = tuple((l["airline_code"], l["flight_number"], l["depart"]) for l in rl["legs"]) if rl else ()
        key = (it["origin"], it["destination"], it["cabin"], it["price"], ob_sig, rl_sig)
        if key not in seen:
            seen.add(key)
            out.append(it)
    return out


def format_itinerary_line(it: dict[str, Any], rank: int | None = None, option_id: int | None = None) -> str:
    prefix = f"  [{option_id}] " if option_id is not None else (f"  {rank}. " if rank is not None else "  • ")
    ob = it["outbound"]
    stop_tag = "Direct" if it["is_direct"] else f"{it['stops']} stop{'s' if it['stops'] != 1 else ''}"
    layover_str = ""
    if ob["layovers"]:
        layover_str = f" via {', '.join(lv['airport'] + ' (' + fmt_duration(lv['duration_min']) + ')' for lv in ob['layovers'])}"
    dep_t = ob["legs"][0]["depart"][11:] if ob["legs"] and ob["legs"][0]["depart"] else "??:??"
    arr_t = ob["legs"][-1]["arrive"][11:] if ob["legs"] and ob["legs"][-1]["arrive"] else "??:??"
    flags = []
    if it.get("self_transfer"):
        flags.append("self-transfer")
    if it.get("mixed_cabin"):
        flags.append("mixed-cabin")
    flag_str = f" [{', '.join(flags)}]" if flags else ""
    rl = it.get("return_leg")
    if rl and rl.get("legs"):
        r_dep = rl["legs"][0]["depart"][11:] if rl["legs"][0]["depart"] else "??:??"
        r_arr = rl["legs"][-1]["arrive"][11:] if rl["legs"][-1]["arrive"] else "??:??"
        time_str = f"Out {dep_t}–{arr_t} ({fmt_duration(ob['duration_min'])}) / Ret {r_dep}–{r_arr} ({fmt_duration(rl['duration_min'])}) | Total {fmt_duration(it['duration_min'])}"
    else:
        time_str = f"{dep_t}–{arr_t} | {fmt_duration(it['duration_min'])}"
    j = it.get("judgement")
    j_tag = f" | [{j['verdict']} {j['score']}/100]" if j else ""
    return (
        f"{prefix}{fmt_money(it['price'], it['currency']):>11} | "
        f"{it['origin']}→{it['destination']} ({it['depart_date']}{' ⇄ ' + it['return_date'] if it.get('return_date') else ''}) | "
        f"{it['primary_airline'] or 'Airline'} | {time_str} | {stop_tag}{layover_str}{flag_str}{j_tag}"
    )


def strip_booking_for_display(it: dict[str, Any], keep_booking: bool) -> dict[str, Any]:
    if keep_booking:
        return it
    copy = dict(it)
    copy.pop("booking_deep_link", None)
    return copy


def print_warnings(warnings: list[str]) -> None:
    for w in warnings:
        print(f"Note: {w}")


# ---------------------------------------------------------------------------
# Commands: config, airports, moat, daemon
# ---------------------------------------------------------------------------

def cmd_config(args: argparse.Namespace) -> None:
    cfg = load_config()
    if args.config_cmd == "show":
        safe = dict(cfg)
        if safe.get("telegram_bot_token"):
            safe["telegram_bot_token"] = "***configured***"
        if safe.get("webhook_url"):
            safe["webhook_url"] = "***configured***"
        if args.json:
            print(json.dumps(safe, indent=2))
            return
        print("India Flight Tracker Configuration:")
        print(f"  Home Airport     : {cfg['home_airport'] or '(not set — run: config set --home BLR)'}")
        print(f"  Alt Airports     : {', '.join(cfg['alt_airports']) if cfg['alt_airports'] else '(auto: METROS minus home)'}")
        print(f"  Default Trip     : round-trip ({cfg['default_nights']} nights)")
        print(f"  Junk Filter      : {cfg['junk_filter']}")
        print(f"  Default Currency : {cfg['default_currency']}")
        print(f"  Alt Net Savings  : ≥ {fmt_money(cfg['min_savings_inr'], cfg['default_currency'])} AND ≥ {cfg['min_savings_pct']}% (after positioning cost!)")
        print(f"  Alert Cooldown   : {cfg['alert_cooldown_hours']}h")
        print(f"  Channels         : macOS={'ON' if cfg['notify_enabled'] else 'OFF'} | Telegram={'ON' if (cfg['telegram_bot_token'] and cfg['telegram_chat_id']) else 'OFF'} | Webhook={'ON' if cfg['webhook_url'] else 'OFF'}")
        print(f"  Config File      : {CONFIG_PATH}")
        return

    if args.home:
        home_list = expand_airports(args.home)
        if len(home_list) != 1:
            raise ValueError("--home must resolve to a single primary airport IATA code.")
        cfg["home_airport"] = home_list[0]
    if args.alt_airports is not None:
        cfg["alt_airports"] = expand_airports(args.alt_airports) if args.alt_airports.strip() else []
    if args.nights is not None:
        cfg["default_nights"] = args.nights
    if args.filter:
        cfg["junk_filter"] = args.filter
    if args.currency:
        cfg["default_currency"] = args.currency.upper()
    if args.min_savings is not None:
        cfg["min_savings_inr"] = float(args.min_savings)
    if args.min_savings_pct is not None:
        cfg["min_savings_pct"] = float(args.min_savings_pct)
    if args.cooldown_hours is not None:
        cfg["alert_cooldown_hours"] = float(args.cooldown_hours)
    if args.notify is not None:
        cfg["notify_enabled"] = (args.notify == "on")
    if args.telegram_bot_token is not None:
        cfg["telegram_bot_token"] = args.telegram_bot_token.strip() or None
    if args.telegram_chat_id is not None:
        cfg["telegram_chat_id"] = args.telegram_chat_id.strip() or None
    if args.webhook_url is not None:
        cfg["webhook_url"] = args.webhook_url.strip() or None
    save_config(cfg)
    print(f"Saved config → Home: {cfg['home_airport']} | Filter: {cfg['junk_filter']} | RT nights: {cfg['default_nights']} | macOS notify: {'ON' if cfg['notify_enabled'] else 'OFF'}")


def cmd_airports(args: argparse.Namespace) -> None:
    if args.aliases:
        if args.json:
            print(json.dumps(INDIA_ALIASES, indent=2))
            return
        print("India Airport Aliases:")
        for alias, codes in sorted(INDIA_ALIASES.items()):
            print(f"  {alias:<14} → {', '.join(codes)}")
        return
    q = (args.query or "").strip().lower()
    region = (args.region or "").strip().lower()
    matches = []
    for code, info in sorted(INDIA_AIRPORTS.items()):
        if region and info["region"].lower() != region:
            continue
        if args.intl_only and not info["international"]:
            continue
        if q and q not in f"{code} {info['city']} {info['state']} {info['name']} {info['region']}".lower():
            continue
        matches.append({"iata": code, **info})
    if args.json:
        print(json.dumps(matches, indent=2))
        return
    print(f"Matched {len(matches)} Indian airports:")
    for m in matches:
        print(f"  {m['iata']}  [{'INTL' if m['international'] else 'DOM '}]  {m['city']} ({m['state']}) — {m['name']}")


def cmd_moat(args: argparse.Namespace) -> None:
    conn = get_db()
    rows = de.get_moat_overview(conn, route_filter=args.route)
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    if not rows:
        print("Local fare moat is empty yet. Every 'search', 'deals', 'scan', and 'watch check' automatically populates it!")
        return
    total_obs = sum(r["samples"] for r in rows)
    print(f"\n=== Local Fare Moat ({total_obs} real observations across {len(rows)} route-cabin buckets) ===")
    for r in rows:
        conf = "HIGH" if r["samples"] >= 20 else ("MED " if r["samples"] >= 10 else ("LOW " if r["samples"] >= 4 else "SEED"))
        print(
            f"  [{conf}] {r['route']:<8} {r['trip_type']:<10} {r['cabin']:<15} | "
            f"n={r['samples']:<4} | Min: {fmt_money(r['min'], r['currency']):>10} | "
            f"p20: {fmt_money(r['p20'], r['currency']):>10} | Med: {fmt_money(r['median'], r['currency']):>10} | "
            f"Max: {fmt_money(r['max'], r['currency']):>10}"
        )


def cmd_daemon(args: argparse.Namespace) -> None:
    if args.daemon_cmd == "install":
        res = de.daemon_install(PYTHON_BIN, str(SCRIPT_DIR / "flight_tracker.py"), interval_minutes=args.interval_minutes)
        if args.json:
            print(json.dumps(res, indent=2))
            return
        print(f"Installed 24x7 watcher daemon ({res['label']}) — runs every {res['interval_minutes']} min (auto-catches up on wake).")
        print(f"  Loaded : {res['loaded']}")
        print(f"  Plist  : {res['plist']}")
        print(f"  Logs   : {res['stdout_log']}")
        if res.get("stderr"):
            print(f"  Note   : {res['stderr']}")
    elif args.daemon_cmd == "uninstall":
        res = de.daemon_uninstall()
        print(json.dumps(res, indent=2) if args.json else f"Daemon {res['label']} removed: {res['removed']}")
    elif args.daemon_cmd == "status":
        st = de.daemon_status()
        if args.json:
            print(json.dumps(st, indent=2))
            return
        print(f"24x7 Watcher Daemon ({st['label']}):")
        print(f"  Installed : {st['installed']} | Loaded: {st['loaded']} | Interval: {st['interval_minutes']} min")
        print(f"  Logs      : {st['log_path']} (exists={st['log_exists']})")
        print(f"  Errors    : {st['err_path']}")
    elif args.daemon_cmd == "logs":
        log_path = DATA_DIR / "watcher.log"
        if not log_path.exists():
            print("No watcher logs yet.")
            return
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        print("\n".join(lines[-args.tail:]))


# ---------------------------------------------------------------------------
# Command: search (round-trip default + moat + junk filter + judgement calls)
# ---------------------------------------------------------------------------

def cmd_search(args: argparse.Namespace) -> None:
    cfg = load_config()
    origins = resolve_origins(args.origin, cfg)
    destinations = expand_airports(args.destination)
    dep_date = parse_date(args.date)
    warnings = validate_horizon(dep_date, "departure date")

    if args.one_way and args.return_date:
        raise ValueError("Cannot combine --one-way with --return.")

    ret_date_str: str | None = None
    trip_label = "one-way"
    if not args.one_way:
        trip_label = "round-trip"
        if args.return_date:
            ret_date = parse_date(args.return_date)
        else:
            nights = args.nights if args.nights is not None else int(cfg.get("default_nights", 5))
            ret_date = dep_date + timedelta(days=nights)
            warnings.append(f"Defaulted to {nights}-night round-trip (return {ret_date.isoformat()}). Pass --return or --one-way to override.")
        if ret_date < dep_date:
            raise ValueError("Return date cannot be before departure date.")
        warnings.extend(validate_horizon(ret_date, "return date"))
        ret_date_str = ret_date.isoformat()

    cabin_arg = args.cabin.lower()
    cabins = ALL_CABINS if cabin_arg == "all" else [SEAT_MAP[cabin_arg]]
    stops_arg = args.stops.lower()
    compare_stops = stops_arg == "compare"
    stop_filter = MaxStops.ANY if compare_stops else STOPS_MAP[stops_arg]
    filter_mode = "none" if args.include_junk else (args.filter or cfg.get("junk_filter", "balanced"))

    passengers = PassengerInfo(adults=args.adults, children=args.children, infants_in_seat=args.infants_seat, infants_lap=args.infants_lap)
    airlines = parse_airlines(args.airlines)
    exclude = parse_airlines(args.exclude_airlines)
    currency = (args.currency or cfg.get("default_currency", DEFAULT_CURRENCY)).upper()

    all_raw: list[dict[str, Any]] = []
    errors: list[str] = []

    for o in origins:
        for d in destinations:
            if o == d:
                continue
            for seat in cabins:
                route_key = f"{o}-{d} ({SEAT_LABEL[seat]})"
                try:
                    sorts = [SortBy.CHEAPEST, SortBy.BEST] if args.sort == "both" else [{
                        "lowest": SortBy.CHEAPEST, "best": SortBy.BEST,
                        "duration": SortBy.DURATION, "departure": SortBy.DEPARTURE_TIME,
                    }[args.sort]]
                    collected: list[dict[str, Any]] = []
                    for s in sorts:
                        items, _, _, _ = run_flight_query(
                            o, d, dep_date.isoformat(), ret_date_str, seat, stop_filter, s,
                            passengers, currency, top_n=min(max(args.top * 2, 10), 10 if ret_date_str else 12),
                            max_price=args.max_price, max_duration=args.max_duration,
                            airlines=airlines, airlines_exclude=exclude,
                        )
                        collected.extend(items)
                        polite_sleep(0.15, 0.35)
                    if compare_stops and not any(r["is_direct"] for r in collected):
                        items, _, _, _ = run_flight_query(
                            o, d, dep_date.isoformat(), ret_date_str, seat, MaxStops.NON_STOP, SortBy.CHEAPEST,
                            passengers, currency, top_n=max(args.top, 5),
                            max_price=args.max_price, max_duration=args.max_duration,
                            airlines=airlines, airlines_exclude=exclude,
                        )
                        collected.extend(items)
                    all_raw.extend(dedupe_itineraries(collected))
                except Exception as exc:
                    errors.append(f"{route_key}: {exc}")

    all_raw = dedupe_itineraries(all_raw)
    conn = get_db()

    # Filter junk itineraries
    clean_items, junk_items, junk_counts = de.filter_junk_itineraries(
        all_raw, mode=filter_mode, requested_cabin=(None if cabin_arg == "all" else cabin_arg)
    )
    active_items = clean_items if clean_items else all_raw
    if not clean_items and junk_items:
        warnings.append("All returned itineraries triggered junk filters — showing raw results flagged as SKIP (JUNK).")

    # Compute moat stats & judgement calls AGAINST PRIOR HISTORY BEFORE recording this batch (prevents first-run ALL_TIME_LOW false alarms!)
    moat_cache: dict[tuple[str, str, str], dict[str, Any]] = {}
    for it in active_items:
        mkey = (it["origin"], it["destination"], it["cabin"])
        if mkey not in moat_cache:
            moat_cache[mkey] = de.get_moat_stats(
                conn, it["origin"], it["destination"], it["route_type"], it["trip_type"],
                it["cabin"], travel_month=it["depart_date"][:7], currency=currency,
            )
        jr = it.get("junk_reasons")
        it["judgement"] = de.judge_itinerary(it, moat_cache[mkey], junk_reasons=jr)

    # Now persist real observations into local fare moat for future checks
    obs_added = de.record_observations(conn, all_raw)

    lowest_sorted = sorted([r for r in active_items if r["price"] is not None], key=lambda x: (x["price"], x["duration_min"] or 0))
    best_sorted = sorted([r for r in active_items if r["price"] is not None], key=lambda x: (-x["judgement"]["score"], x["value_score"], x["price"]))
    direct_sorted = [r for r in lowest_sorted if r["is_direct"]]
    connecting_sorted = [r for r in lowest_sorted if not r["is_direct"]]

    # Alt-airport alert check (positioning-cost adjusted!)
    alerts_triggered: list[dict[str, Any]] = []
    home_ap = cfg.get("home_airport")
    if home_ap and home_ap in origins and len(origins) > 1 and lowest_sorted:
        min_inr = float(cfg.get("min_savings_inr", 3000.0))
        min_pct = float(cfg.get("min_savings_pct", 10.0))
        notify_flag = bool(args.notify or cfg.get("notify_enabled", False) or (cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id")) or cfg.get("webhook_url"))
        for dest in destinations:
            h_opts = [r for r in lowest_sorted if r["origin"] == home_ap and r["destination"] == dest]
            a_opts = [r for r in lowest_sorted if r["origin"] != home_ap and r["destination"] == dest]
            if h_opts and a_opts:
                hp = h_opts[0]["price"]
                ap = a_opts[0]["price"]
                alt_orig = a_opts[0]["origin"]
                pos_cost = de.estimate_positioning_cost(home_ap, alt_orig, currency)
                gross = hp - ap
                net = gross - pos_cost
                pct = (gross / hp * 100.0) if hp else 0.0
                if net >= min_inr and pct >= min_pct:
                    msg = (
                        f"Depart {alt_orig} instead of {home_ap} to {dest} ({trip_label}): "
                        f"{fmt_money(ap, currency)} vs {fmt_money(hp, currency)} — gross save {fmt_money(gross, currency)}, "
                        f"est. positioning {fmt_money(pos_cost, currency)}, NET save {fmt_money(net, currency)} ({pct:.1f}%)!"
                    )
                    al = log_alert_with_dedup(
                        conn, cfg, alert_type="alt_airport_deal",
                        dedup_key=f"alt:{home_ap}:{alt_orig}:{dest}:{dep_date.isoformat()}:{ret_date_str}:{cabin_arg}",
                        destination=dest, home_airport=home_ap, home_price=hp,
                        deal_airport=alt_orig, deal_price=ap,
                        savings_amount=net, savings_pct=round(pct, 1),
                        trip_type=trip_label, depart_date=dep_date.isoformat(), return_date=ret_date_str,
                        cabin=cabin_arg, airline=a_opts[0]["primary_airline"], currency=currency,
                        message=msg, notify=notify_flag, urgent=True,
                    )
                    if al:
                        alerts_triggered.append(al)

    # Save unique option IDs for `book <id>` confirmation flow
    saved_options: list[dict[str, Any]] = []
    id_lookup: dict[tuple[Any, ...], int] = {}

    def assign_id(it: dict[str, Any]) -> int:
        rl_sig = tuple(_leg_sig(it["return_leg"])) if it.get("return_leg") else ()
        key = (it["origin"], it["destination"], it["cabin"], it["price"], tuple(_leg_sig(it["outbound"])), rl_sig)
        if key not in id_lookup:
            oid = len(saved_options) + 1
            id_lookup[key] = oid
            entry = dict(it)
            entry["option_id"] = oid
            saved_options.append(entry)
        return id_lookup[key]

    for it in lowest_sorted[: args.top] + best_sorted[: args.top]:
        assign_id(it)
    cabin_summary = []
    if len(cabins) > 1:
        for seat in cabins:
            label = SEAT_LABEL[seat]
            c_all = [r for r in lowest_sorted if r["cabin"] == label]
            c_dir = [r for r in c_all if r["is_direct"]]
            c_con = [r for r in c_all if not r["is_direct"]]
            c_best = sorted(c_all, key=lambda x: (-x["judgement"]["score"], x["value_score"]))
            for pick in (c_all[:1] + c_best[:1]):
                assign_id(pick)
            cabin_summary.append({
                "cabin": label,
                "lowest": strip_booking_for_display(c_all[0], args.show_booking) if c_all else None,
                "best": strip_booking_for_display(c_best[0], args.show_booking) if c_best else None,
                "lowest_direct": strip_booking_for_display(c_dir[0], args.show_booking) if c_dir else None,
                "lowest_connecting": strip_booking_for_display(c_con[0], args.show_booking) if c_con else None,
            })
    if saved_options:
        save_last_search(saved_options, {"origins": origins, "destinations": destinations, "depart_date": dep_date.isoformat(), "return_date": ret_date_str, "trip_type": trip_label, "cabin": cabin_arg, "currency": currency})

    top_pick = best_sorted[0] if best_sorted else None
    payload = {
        "origins": origins, "destinations": destinations, "trip_type": trip_label,
        "depart_date": dep_date.isoformat(), "return_date": ret_date_str, "cabin": cabin_arg,
        "stops": stops_arg, "filter_mode": filter_mode, "junk_filtered_count": len(junk_items),
        "junk_reasons": junk_counts, "moat_observations_added": obs_added, "currency": currency,
        "warnings": warnings, "errors": errors,
        "top_judgement": top_pick["judgement"] if top_pick else None,
        "lowest": [strip_booking_for_display(r, args.show_booking) for r in lowest_sorted[: args.top]],
        "best": [strip_booking_for_display(r, args.show_booking) for r in best_sorted[: args.top]],
        "direct_lowest": [strip_booking_for_display(r, args.show_booking) for r in direct_sorted[: args.top]],
        "connecting_lowest": [strip_booking_for_display(r, args.show_booking) for r in connecting_sorted[: args.top]],
        "cabin_summary": cabin_summary, "alt_airport_alerts": alerts_triggered,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return

    trip_str = f"{dep_date.isoformat()} ⇄ {ret_date_str} (round-trip)" if ret_date_str else f"{dep_date.isoformat()} (one-way)"
    print(f"\n=== Flight Search: {','.join(origins)} → {','.join(destinations)} | {trip_str} | Cabin: {cabin_arg} | Stops: {stops_arg} | Filter: {filter_mode} ===")
    print_warnings(warnings)
    if errors:
        for e in errors:
            print(f"Warning: {e}")
    if junk_items and clean_items:
        reasons_s = ", ".join(f"{v} {k}" for k, v in sorted(junk_counts.items()))
        print(f"Junk Filter: dropped {len(junk_items)} bad itinerary(s) ({reasons_s}). Pass --include-junk to see all.")
    if alerts_triggered:
        print("\n[NET-POSITIVE ALT-AIRPORT DEAL ALERTS]")
        for al in alerts_triggered:
            print(f"  *** {al['message']} ***")
    if not lowest_sorted:
        print("No flight results returned.")
        return

    if top_pick:
        tj = top_pick["judgement"]
        flags_s = f" | Flags: {', '.join(tj['deal_flags'])}" if tj["deal_flags"] else ""
        print(f"\n[JUDGEMENT CALL: {tj['verdict']} ({tj['score']}/100){flags_s}]")
        print(f"  {tj['rationale']}")

    if len(cabins) > 1:
        print("\n[All Cabin Class Comparison]")
        for row in cabin_summary:
            lo_str = fmt_money(row["lowest"]["price"], currency) if row["lowest"] else "N/A"
            dir_str = fmt_money(row["lowest_direct"]["price"], currency) if row["lowest_direct"] else "None"
            con_str = fmt_money(row["lowest_connecting"]["price"], currency) if row["lowest_connecting"] else "None"
            vd = row["best"]["judgement"]["verdict"] if row["best"] else "-"
            oid = assign_id(row["lowest"]) if row["lowest"] else None
            print(f"  {'[' + str(oid) + '] ' if oid else '    '}{row['cabin']:<16} | Lowest: {lo_str:<11} | Direct: {dir_str:<11} | Conn: {con_str:<11} | {vd}")
    else:
        if args.sort in ("both", "lowest"):
            print(f"\n[Lowest Prices — Top {min(args.top, len(lowest_sorted))}]")
            for it in lowest_sorted[: args.top]:
                print(format_itinerary_line(it, option_id=assign_id(it)))
                if args.show_booking:
                    print(f"      Booking: {it['booking_deep_link']}")
        if args.sort in ("both", "best"):
            print(f"\n[Best Value & Deal Score — Top {min(args.top, len(best_sorted))}]")
            for it in best_sorted[: args.top]:
                print(format_itinerary_line(it, option_id=assign_id(it)))
                if args.show_booking:
                    print(f"      Booking: {it['booking_deep_link']}")
        if compare_stops or (stops_arg == "any" and direct_sorted and connecting_sorted):
            print("\n[Direct vs Connecting Comparison]")
            print(f"  Cheapest Direct    : {fmt_money(direct_sorted[0]['price'], currency) + ' — ' + (direct_sorted[0]['primary_airline'] or '') + ' (' + fmt_duration(direct_sorted[0]['duration_min']) + ')' if direct_sorted else 'None'}")
            print(f"  Cheapest Connecting: {fmt_money(connecting_sorted[0]['price'], currency) + ' — ' + (connecting_sorted[0]['primary_airline'] or '') + ' (' + fmt_duration(connecting_sorted[0]['duration_min']) + ', ' + str(connecting_sorted[0]['stops']) + ' stop)' if connecting_sorted else 'None'}")

    print(f"\nMoat updated: +{obs_added} real fare observation(s) stored.")
    if not args.show_booking:
        print("Booking links withheld until confirmed. Confirm with: book <option_id>")


# ---------------------------------------------------------------------------
# Command: book (confirm & get live airline/OTA + Google Flights booking link)
# ---------------------------------------------------------------------------

def cmd_book(args: argparse.Namespace) -> None:
    if args.list:
        data = load_last_search()
        if not data or not data.get("options"):
            print("No saved search options yet. Run 'search' first.")
            return
        print(f"Saved Search Options ({data['saved_at']} | {data['meta']['trip_type']}):")
        for opt in data["options"]:
            print(format_itinerary_line(opt, option_id=opt["option_id"]))
        return
    opt: dict[str, Any] | None = None
    if args.option_id is not None:
        data = load_last_search()
        if not data or not data.get("options"):
            raise ValueError("No saved search found. Run 'search' first, then confirm with 'book <option_id>'.")
        matches = [o for o in data["options"] if o.get("option_id") == args.option_id]
        if not matches:
            raise ValueError(f"Option #{args.option_id} not found. Run 'book --list'.")
        opt = matches[0]
    else:
        if not (args.origin and args.destination and args.date):
            raise ValueError("Pass an <option_id> OR --from, --to, and --date.")
        cfg = load_config()
        o, d = expand_airports(args.origin)[0], expand_airports(args.destination)[0]
        dep = parse_date(args.date)
        ret_str = None if args.one_way else (parse_date(args.return_date) if args.return_date else (dep + timedelta(days=int(cfg.get("default_nights", 5))))).isoformat()
        items, _, _, _ = run_flight_query(o, d, dep.isoformat(), ret_str, SEAT_MAP[args.cabin.lower()], MaxStops.ANY, SortBy.CHEAPEST, PassengerInfo(adults=args.adults), (args.currency or cfg.get("default_currency", DEFAULT_CURRENCY)).upper(), top_n=1)
        if not items:
            raise ValueError("No live matching flight found.")
        opt = items[0]

    origin, destination, depart_date, return_date = opt["origin"], opt["destination"], opt["depart_date"], opt.get("return_date")
    seat = SEAT_MAP[opt["cabin"]]
    currency = opt.get("currency", DEFAULT_CURRENCY).upper()
    passengers = PassengerInfo(adults=opt.get("adults", 1), children=opt.get("children", 0), infants_in_seat=opt.get("infants_seat", 0), infants_lap=opt.get("infants_lap", 0))
    deep_link = opt.get("booking_deep_link") or google_flights_url(origin, destination, depart_date, return_date, seat, MaxStops.ANY, currency)
    vendors: list[dict[str, Any]] = []
    fetch_error: str | None = None
    try:
        _, raw_items, filters, searcher = run_flight_query(origin, destination, depart_date, return_date, seat, MaxStops.ANY, SortBy.CHEAPEST, passengers, currency, top_n=10)
        ob_sig = _leg_sig(opt["outbound"])
        rl_sig = _leg_sig(opt["return_leg"]) if opt.get("return_leg") else None
        matched_raw = None
        for r_item in raw_items:
            if isinstance(r_item, tuple):
                if _raw_leg_sig(r_item[0]) == ob_sig and (rl_sig is None or (len(r_item) > 1 and _raw_leg_sig(r_item[1]) == rl_sig)):
                    matched_raw = r_item
                    break
            elif _raw_leg_sig(r_item) == ob_sig:
                matched_raw = r_item
                break
        if matched_raw is None and raw_items:
            matched_raw = raw_items[0]
        if matched_raw is not None:
            deep_link = searcher.build_flight_booking_url(matched_raw, currency=currency, language=DEFAULT_LANGUAGE, country=DEFAULT_COUNTRY, seat_type=seat, passenger_info=passengers)
            for bo in (with_retry(lambda: searcher.get_booking_options(matched_raw, filters, currency=currency, language=DEFAULT_LANGUAGE, country=DEFAULT_COUNTRY)) or []):
                vendors.append({"vendor": bo.vendor_name, "is_airline_direct": bool(bo.is_airline_direct), "price": float(bo.price) if bo.price is not None else None, "currency": bo.currency or currency, "fare_name": bo.fare_name, "booking_url": bo.booking_url or bo.google_click_url})
            vendors.sort(key=lambda v: (v["price"] or 1e12, 0 if v["is_airline_direct"] else 1))
    except Exception as exc:
        fetch_error = str(exc)

    if args.json:
        print(json.dumps({"confirmed_itinerary": opt, "google_flights_booking_url": deep_link, "vendor_booking_options": vendors, "vendor_fetch_error": fetch_error}, indent=2))
        return
    print("\n=== Confirmed Flight — Booking Links ===")
    print(format_itinerary_line(opt))
    if vendors:
        print(f"\n[Direct Airline & OTA Booking Options ({len(vendors)})]")
        for i, v in enumerate(vendors, 1):
            print(f"  {i}. [{'AIRLINE DIRECT' if v['is_airline_direct'] else 'OTA'}] {v['vendor']}: {fmt_money(v['price'], v['currency'])}{' | ' + v['fare_name'] if v['fare_name'] else ''}")
            if v["booking_url"]:
                print(f"     → {v['booking_url']}")
    elif fetch_error:
        print(f"\nNote: Live vendor breakdown unavailable ({fetch_error}); use the pre-loaded Google Flights booking link below.")
    print(f"\n[Google Flights Pre-Loaded Booking Page]\n  {deep_link}")


# ---------------------------------------------------------------------------
# Command: deals & explore (round-trip default + moat + judgement + positioning-adjusted alt alerts)
# ---------------------------------------------------------------------------

def _run_explore_for_origin(orig: str, region: ExploreRegion | ExplorePlace, dep_date: date, nights: int | None, seat: SeatType, stops: MaxStops, currency: str, adults: int, max_price: int | None) -> list[dict[str, Any]]:
    searcher = SearchExplore()
    filters = ExploreSearchFilters(
        trip_type=TripType.ROUND_TRIP if nights else TripType.ONE_WAY,
        passenger_info=PassengerInfo(adults=adults), origin=Airport[orig], destination=region,
        departure_date=dep_date.isoformat(), stops=stops, seat_type=seat,
        price_limit=PriceLimit(max_price=max_price) if max_price else None,
        trip_length_window=[4, 23, nights, nights] if nights else None,
    )
    res = with_retry(lambda: searcher.search(filters, currency=currency, language=DEFAULT_LANGUAGE, country=DEFAULT_COUNTRY))
    out = []
    for d in (res.destinations or []):
        if d.price is None or (max_price and d.price > max_price):
            continue
        out.append({
            "origin": orig, "destination": d.name, "airport": d.destination_airport,
            "country": d.country or "Unknown", "route_type": "domestic" if (d.country or "").lower() == "india" else "international",
            "trip_type": "round-trip" if nights else "one-way", "depart_date": d.departure_date or dep_date.isoformat(),
            "return_date": d.arrival_date if nights else None, "price": float(d.price),
            "currency": d.currency or currency, "airline": d.airline_name or d.airline,
            "stops": d.stops, "duration_min": d.duration_minutes,
        })
    return out


def _fallback_hub_deals(orig: str, region_key: str, scope: str, dep_date: date, nights: int | None, seat: SeatType, stops: MaxStops, currency: str, adults: int, max_price: int | None) -> list[dict[str, Any]]:
    hub_catalog = {
        "india": [("DEL", "New Delhi", "India", "domestic"), ("BOM", "Mumbai", "India", "domestic"), ("GOX", "Goa (Mopa)", "India", "domestic"), ("COK", "Kochi", "India", "domestic"), ("HYD", "Hyderabad", "India", "domestic"), ("MAA", "Chennai", "India", "domestic"), ("JAI", "Jaipur", "India", "domestic"), ("CCU", "Kolkata", "India", "domestic")],
        "asia": [("DXB", "Dubai", "United Arab Emirates", "international"), ("BKK", "Bangkok", "Thailand", "international"), ("SIN", "Singapore", "Singapore", "international"), ("KUL", "Kuala Lumpur", "Malaysia", "international"), ("HAN", "Hanoi", "Vietnam", "international"), ("CMB", "Colombo", "Sri Lanka", "international"), ("DPS", "Bali", "Indonesia", "international"), ("NRT", "Tokyo", "Japan", "international")],
        "europe": [("FCO", "Rome", "Italy", "international"), ("LHR", "London", "United Kingdom", "international"), ("CDG", "Paris", "France", "international"), ("FRA", "Frankfurt", "Germany", "international"), ("AMS", "Amsterdam", "Netherlands", "international")],
        "north-america": [("JFK", "New York", "United States", "international"), ("SFO", "San Francisco", "United States", "international"), ("YYZ", "Toronto", "Canada", "international")],
        "oceania": [("MEL", "Melbourne", "Australia", "international"), ("SYD", "Sydney", "Australia", "international")],
        "africa": [("CAI", "Cairo", "Egypt", "international"), ("NBO", "Nairobi", "Kenya", "international"), ("MRU", "Mauritius", "Mauritius", "international")],
    }
    if region_key in ("india", "domestic") or scope == "domestic":
        pool = hub_catalog["india"]
    elif region_key in hub_catalog:
        pool = hub_catalog[region_key]
    else:
        pool = ([] if scope == "international" else hub_catalog["india"][:4]) + ([] if scope == "domestic" else hub_catalog["asia"][:6] + hub_catalog["europe"][:2])
    ret_str = (dep_date + timedelta(days=nights)).isoformat() if nights else None
    pax = PassengerInfo(adults=adults)
    out = []
    for iata, city, country, rtype in pool:
        if iata == orig or iata not in Airport.__members__:
            continue
        try:
            items, _, _, _ = run_flight_query(orig, iata, dep_date.isoformat(), ret_str, seat, stops, SortBy.CHEAPEST, pax, currency, top_n=2, max_price=max_price)
            polite_sleep(0.2, 0.45)
            if items:
                best = min(items, key=lambda x: x["price"] or 1e12)
                out.append({
                    "origin": orig, "destination": city, "airport": iata, "country": country,
                    "route_type": rtype, "trip_type": "round-trip" if nights else "one-way",
                    "depart_date": dep_date.isoformat(), "return_date": ret_str,
                    "price": float(best["price"]), "currency": best["currency"] or currency,
                    "airline": best["primary_airline"], "stops": best["stops"], "duration_min": best["duration_min"],
                })
        except Exception:
            continue
    return out


def cmd_deals_or_explore(args: argparse.Namespace) -> None:
    cfg = load_config()
    origins = resolve_origins(args.origin, cfg)
    region_key = args.region.lower()
    region = REGION_MAP[region_key]
    dep_date = parse_date(args.date) if args.date else (date.today() + timedelta(days=args.days_ahead))
    warnings = validate_horizon(dep_date, "departure date")
    nights: int | None = None if args.one_way else (args.nights if args.nights is not None else int(cfg.get("default_nights", 5)))
    seat = SEAT_MAP[args.cabin.lower()]
    stops = STOPS_MAP[args.stops.lower()]
    currency = (args.currency or cfg.get("default_currency", DEFAULT_CURRENCY)).upper()
    trip_label = f"{nights}-night round-trip" if nights else "one-way"
    scope = getattr(args, "scope", "all")

    home_dests: list[dict[str, Any]] = []
    for orig in origins:
        try:
            res_list = _run_explore_for_origin(orig, region, dep_date, nights, seat, stops, currency, args.adults, args.max_price)
            if not res_list:
                raise RuntimeError("Empty Explore response")
            home_dests.extend(res_list)
            polite_sleep(0.3, 0.6)
        except Exception as exc:
            warnings.append(f"Explore declined {orig} ({type(exc).__name__}); used curated round-trip hub scan fallback.")
            home_dests.extend(_fallback_hub_deals(orig, region_key, scope, dep_date, nights, seat, stops, currency, args.adults, args.max_price))

    if scope == "domestic":
        home_dests = [d for d in home_dests if d["route_type"] == "domestic"]
    elif scope == "international":
        home_dests = [d for d in home_dests if d["route_type"] == "international"]

    conn = get_db()

    # Judge every destination against PRIOR local moat / baseline BEFORE recording current batch
    for d in home_dests:
        ap = d.get("airport") or ""
        if len(ap) == 3:
            moat = de.get_moat_stats(conn, d["origin"], ap, d["route_type"], d["trip_type"], SEAT_LABEL[seat], travel_month=d["depart_date"][:7], currency=currency)
            d["judgement"] = de.judge_itinerary({**d, "cabin": SEAT_LABEL[seat]}, moat)
        else:
            d["judgement"] = None
    obs_added = de.record_observations(conn, [{**d, "cabin": SEAT_LABEL[seat]} for d in home_dests], source="fli-deals")

    home_dests.sort(key=lambda x: (x["price"], x["duration_min"] or 0))
    best_by_country: dict[str, dict[str, Any]] = {}
    for d in home_dests:
        if d["country"] not in best_by_country or d["price"] < best_by_country[d["country"]]["price"]:
            best_by_country[d["country"]] = d
    countries_ranked = sorted(best_by_country.values(), key=lambda x: (x["price"], x["duration_min"] or 0))

    # Positioning-cost-adjusted alt-airport deal detection
    alt_alerts: list[dict[str, Any]] = []
    if getattr(args, "compare_alt", False):
        primary_home = origins[0]
        alt_airports = resolve_alt_airports(origins, getattr(args, "alt_airports", None), cfg, limit=getattr(args, "alt_limit", 3))
        home_map = {(d["airport"] or d["destination"]): d for d in reversed(home_dests)}
        min_inr = float(args.min_savings if args.min_savings is not None else cfg.get("min_savings_inr", 3000.0))
        min_pct = float(args.min_savings_pct if args.min_savings_pct is not None else cfg.get("min_savings_pct", 10.0))
        notify_flag = bool(getattr(args, "notify", False) or cfg.get("notify_enabled", False))
        alt_best_map: dict[str, dict[str, Any]] = {}
        for alt in alt_airports:
            try:
                alt_list = _run_explore_for_origin(alt, region, dep_date, nights, seat, stops, currency, args.adults, args.max_price)
                if not alt_list:
                    raise RuntimeError("Empty Explore response")
            except Exception as exc:
                warnings.append(f"Explore declined alt {alt} ({type(exc).__name__}); checking top home destinations directly.")
                alt_list = []
                ret_str = (dep_date + timedelta(days=nights)).isoformat() if nights else None
                pax = PassengerInfo(adults=args.adults)
                for dest_item in home_dests[:6]:
                    ap_code = dest_item.get("airport")
                    if not ap_code or ap_code == alt or ap_code not in Airport.__members__:
                        continue
                    try:
                        aitems, _, _, _ = run_flight_query(alt, ap_code, dep_date.isoformat(), ret_str, seat, stops, SortBy.CHEAPEST, pax, currency, top_n=2, max_price=args.max_price)
                        polite_sleep(0.2, 0.45)
                        if aitems:
                            ab = min(aitems, key=lambda x: x["price"] or 1e12)
                            alt_list.append({"origin": alt, "destination": dest_item["destination"], "airport": ap_code, "country": dest_item["country"], "route_type": dest_item["route_type"], "trip_type": "round-trip" if nights else "one-way", "depart_date": dep_date.isoformat(), "return_date": ret_str, "price": float(ab["price"]), "currency": ab["currency"] or currency, "airline": ab["primary_airline"], "stops": ab["stops"], "duration_min": ab["duration_min"]})
                    except Exception:
                        continue
            de.record_observations(conn, [{**ad, "cabin": SEAT_LABEL[seat]} for ad in alt_list], source="fli-alt-deals")
            for ad in alt_list:
                key = ad["airport"] or ad["destination"]
                if key not in alt_best_map or ad["price"] < alt_best_map[key]["price"]:
                    alt_best_map[key] = ad

        for key, ad in alt_best_map.items():
            if key not in home_map:
                continue
            hd = home_map[key]
            pos_cost = de.estimate_positioning_cost(primary_home, ad["origin"], currency)
            gross = hd["price"] - ad["price"]
            net = gross - pos_cost
            pct = (gross / hd["price"] * 100.0) if hd["price"] else 0.0
            if net >= min_inr and pct >= min_pct:
                msg = (
                    f"Depart {ad['origin']} instead of {primary_home} to {ad['destination']} ({ad['country']}): "
                    f"{fmt_money(ad['price'], currency)} vs {fmt_money(hd['price'], currency)} — gross {fmt_money(gross, currency)}, "
                    f"est. positioning {fmt_money(pos_cost, currency)}, NET save {fmt_money(net, currency)} ({pct:.1f}%)!"
                )
                al = log_alert_with_dedup(
                    conn, cfg, alert_type="alt_airport_deal",
                    dedup_key=f"alt:{primary_home}:{ad['origin']}:{key}:{ad['depart_date']}:{ad['return_date']}:{SEAT_LABEL[seat]}",
                    destination=f"{ad['destination']} ({ad['airport'] or ''})",
                    home_airport=primary_home, home_price=hd["price"],
                    deal_airport=ad["origin"], deal_price=ad["price"],
                    savings_amount=net, savings_pct=round(pct, 1),
                    trip_type="round-trip" if nights else "one-way",
                    depart_date=ad["depart_date"], return_date=ad["return_date"],
                    cabin=SEAT_LABEL[seat], airline=ad["airline"], currency=currency,
                    message=msg, notify=notify_flag, urgent=True,
                )
                if al:
                    alt_alerts.append(al)

    if args.json:
        print(json.dumps({"home_origins": origins, "region": region_key, "scope": scope, "trip_type": "round-trip" if nights else "one-way", "nights": nights, "moat_observations_added": obs_added, "warnings": warnings, "best_cities": home_dests[: args.top], "best_countries": countries_ranked[: args.top], "alt_airport_alerts": alt_alerts}, indent=2))
        return

    print(f"\n=== Best Deals From {','.join(origins)} → {region_key.upper()} ({scope}) | {dep_date.isoformat()} ({trip_label}) | {SEAT_LABEL[seat]} | {STOPS_LABEL[stops]} ===")
    print_warnings(warnings)
    if not home_dests:
        print("No destinations returned.")
        return
    print(f"\n[Best Cities — Top {min(args.top, len(home_dests))} ({trip_label})]")
    for idx, d in enumerate(home_dests[: args.top], 1):
        stop_s = "Direct" if d["stops"] == 0 else (f"{d['stops']} stop" if d["stops"] is not None else "N/A")
        j_s = f" | [{d['judgement']['verdict']} {d['judgement']['score']}/100]" if d.get("judgement") else ""
        print(f"  {idx:>2}. {fmt_money(d['price'], currency):>11} | [{'DOM' if d['route_type'] == 'domestic' else 'INTL'}] {d['origin']}→{d['destination']} ({d['airport'] or '-'}), {d['country']} | {d['airline'] or '-'} | {stop_s}{j_s}")
    print(f"\n[Best Countries — Top {min(args.top, len(countries_ranked))} ({trip_label})]")
    for idx, d in enumerate(countries_ranked[: args.top], 1):
        print(f"  {idx:>2}. {fmt_money(d['price'], currency):>11} | {d['country']:<22} | Cheapest: {d['destination']} ({d['airport'] or '-'}) | {d['airline'] or '-'}")
    if alt_alerts:
        print(f"\n[NET-POSITIVE ALT-AIRPORT DEAL ALERTS (after positioning cost!)]")
        for al in alt_alerts:
            print(f"  *** {al['message']}")
    elif getattr(args, "compare_alt", False):
        print(f"\n[Alt-Airport Check] Home ({origins[0]}) wins once domestic positioning cost is factored in — no false alarms fired.")
    print(f"\nMoat updated: +{obs_added} real fare observation(s) stored.")


# ---------------------------------------------------------------------------
# Command: scan (round-trip default, up to 365 days)
# ---------------------------------------------------------------------------

def _choose_auto_step(span_days: int) -> int:
    return 1 if span_days <= 14 else (3 if span_days <= 45 else (7 if span_days <= 120 else 10))


def _sample_dates(start: date, end: date, step: int) -> list[date]:
    out, cur = [], start
    while cur <= end:
        out.append(cur)
        cur += timedelta(days=step)
    if out and out[-1] != end and (end - out[-1]).days >= max(1, step // 2):
        out.append(end)
    return out


def cmd_scan(args: argparse.Namespace) -> None:
    cfg = load_config()
    origins = resolve_origins(args.origin, cfg)
    destinations = expand_airports(args.destination)
    start = parse_date(args.from_date) if args.from_date else (date.today() + timedelta(days=1))
    end = parse_date(args.to_date) if args.to_date else (date.today() + timedelta(days=args.days_ahead if args.days_ahead is not None else 30))
    if end < start:
        raise ValueError("End date must be on or after start date.")
    warnings = validate_horizon(start, "start date") + validate_horizon(end, "end date")
    span = (end - start).days + 1
    step = args.step or _choose_auto_step(span)
    sample_days = _sample_dates(start, end, step)
    seat, stops = SEAT_MAP[args.cabin.lower()], STOPS_MAP[args.stops.lower()]
    currency = (args.currency or cfg.get("default_currency", DEFAULT_CURRENCY)).upper()
    trip_duration = None if args.one_way else (args.duration if args.duration is not None else int(cfg.get("default_nights", 5)))
    pax = PassengerInfo(adults=args.adults)
    conn = get_db()
    results: list[dict[str, Any]] = []
    checked_keys: set[tuple[str, str, str]] = set()

    def probe(o: str, d: str, dt: date) -> dict[str, Any] | None:
        ret_s = (dt + timedelta(days=trip_duration)).isoformat() if trip_duration else None
        if ret_s and (parse_date(ret_s) - date.today()).days > MAX_LOOKAHEAD_DAYS:
            return None
        try:
            items, _, _, _ = run_flight_query(o, d, dt.isoformat(), ret_s, seat, stops, SortBy.CHEAPEST, pax, currency, top_n=4, max_price=args.max_price)
            polite_sleep(0.2, 0.45)
            if not items:
                return None
            de.record_observations(conn, items, source="fli-scan")
            clean, _, _ = de.filter_junk_itineraries(items, mode=cfg.get("junk_filter", "balanced"), requested_cabin=SEAT_LABEL[seat])
            pool = clean or items
            ch = min(pool, key=lambda x: x["price"] or 1e12)
            dirs = [x for x in pool if x["is_direct"]]
            return {
                "route": f"{o}-{d}", "origin": o, "destination": d, "depart_date": dt.isoformat(), "return_date": ret_s,
                "month": dt.strftime("%Y-%m"), "lowest_price": ch["price"],
                "lowest_direct_price": min(dirs, key=lambda x: x["price"])["price"] if dirs else None,
                "airline": ch["primary_airline"], "duration_min": ch["duration_min"], "stops": ch["stops"], "currency": currency,
            }
        except Exception:
            return None

    for o in origins:
        for d in destinations:
            if o == d:
                continue
            for dt in sample_days:
                if (o, d, dt.isoformat()) not in checked_keys:
                    checked_keys.add((o, d, dt.isoformat()))
                    rec = probe(o, d, dt)
                    if rec:
                        results.append(rec)
    if args.zoom and results and step > 1:
        for seed in sorted(results, key=lambda x: x["lowest_price"] or 1e12)[:2]:
            sdt = parse_date(seed["depart_date"])
            for off in (-3, -2, -1, 1, 2, 3):
                cand = sdt + timedelta(days=off)
                if start <= cand <= end and (seed["origin"], seed["destination"], cand.isoformat()) not in checked_keys:
                    checked_keys.add((seed["origin"], seed["destination"], cand.isoformat()))
                    rec = probe(seed["origin"], seed["destination"], cand)
                    if rec:
                        results.append(rec)
    results.sort(key=lambda x: (x["lowest_price"] or 1e12, x["duration_min"] or 0))
    monthly: dict[str, dict[str, Any]] = {}
    for r in results:
        if r["month"] not in monthly or r["lowest_price"] < monthly[r["month"]]["lowest_price"]:
            monthly[r["month"]] = r

    if args.json:
        print(json.dumps({"origins": origins, "destinations": destinations, "trip_type": "round-trip" if trip_duration else "one-way", "cheapest_dates": results[: args.top], "monthly_lowest": [monthly[k] for k in sorted(monthly)]}, indent=2))
        return
    print(f"\n=== Date Scan: {','.join(origins)} → {','.join(destinations)} | {start.isoformat()}..{end.isoformat()} (step {step}d) | {'RT ' + str(trip_duration) + 'n' if trip_duration else 'one-way'} ===")
    print_warnings(warnings)
    for idx, r in enumerate(results[: args.top], 1):
        print(f"  {idx:>2}. {fmt_money(r['lowest_price'], currency):>11} | {r['route']} | {r['depart_date']}{' ⇄ ' + r['return_date'] if r['return_date'] else ''} | {r['airline'] or '-'} | {'Direct' if r['stops'] == 0 else str(r['stops'])+' stop'}")
    if len(monthly) > 1:
        print("\n[Lowest Price by Month]")
        for m in sorted(monthly):
            r = monthly[m]
            print(f"  {m}: {fmt_money(r['lowest_price'], currency):>11} on {r['depart_date']} ({r['route']})")


# ---------------------------------------------------------------------------
# Commands: watch (with 4-stage anti-false-alarm verification!), alerts, history
# ---------------------------------------------------------------------------

def cmd_watch_add(args: argparse.Namespace) -> None:
    cfg = load_config()
    origins = resolve_origins(args.origin, cfg)
    destinations = expand_airports(args.destination)
    mode = "range" if (args.from_date or args.to_date or args.days_ahead) else "exact"
    trip_type = "one-way" if args.one_way else "round-trip"
    depart_date = return_date = from_date = to_date = None
    duration = None
    if mode == "exact":
        if not args.date:
            raise ValueError("Provide --date (exact) or --from-date/--to-date/--days-ahead (range).")
        dep = parse_date(args.date)
        validate_horizon(dep, "departure date")
        depart_date = dep.isoformat()
        if trip_type == "round-trip":
            ret = parse_date(args.return_date) if args.return_date else (dep + timedelta(days=int(args.duration or cfg.get("default_nights", 5))))
            validate_horizon(ret, "return date")
            return_date = ret.isoformat()
    else:
        s = parse_date(args.from_date) if args.from_date else (date.today() + timedelta(days=1))
        e = parse_date(args.to_date) if args.to_date else (date.today() + timedelta(days=args.days_ahead or 60))
        validate_horizon(s, "start date")
        validate_horizon(e, "end date")
        from_date, to_date = s.isoformat(), e.isoformat()
        duration = int(args.duration or cfg.get("default_nights", 5)) if trip_type == "round-trip" else None
    cabin = SEAT_LABEL[SEAT_MAP[args.cabin.lower()]]
    alt_csv = ",".join(expand_airports(args.alt_airports)) if args.alt_airports else (",".join(cfg["alt_airports"]) if (args.compare_alt and cfg.get("alt_airports")) else "")
    currency = (args.currency or cfg.get("default_currency", DEFAULT_CURRENCY)).upper()
    conn = get_db()
    cur = conn.execute(
        """INSERT INTO watches (name, origins, destinations, trip_type, mode, depart_date, return_date, from_date, to_date, trip_duration, step_days, cabin, stops, adults, target_price, compare_alt, alt_airports, currency, active, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
        (args.name, ",".join(origins), ",".join(destinations), trip_type, mode, depart_date, return_date, from_date, to_date, duration, args.step, cabin, args.stops.lower(), args.adults, args.target, 1 if (args.compare_alt or alt_csv) else 0, alt_csv, currency, datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()
    print(f"Added watch #{cur.lastrowid}: {args.name} ({','.join(origins)} → {','.join(destinations)}, {trip_type}, {cabin}, target={fmt_money(args.target, currency)})")


def cmd_watch_list(args: argparse.Namespace) -> None:
    conn = get_db()
    rows = conn.execute("SELECT * FROM watches WHERE active = 1 ORDER BY id").fetchall()
    if args.json:
        print(json.dumps([dict(r) for r in rows], indent=2))
        return
    if not rows:
        print("No active watches. Add one with: watch add ...")
        return
    for r in rows:
        st = conn.execute("SELECT MIN(lowest_price) AS atl FROM snapshots WHERE watch_id = ?", (r["id"],)).fetchone()
        lat = conn.execute("SELECT lowest_price FROM snapshots WHERE watch_id = ? ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
        win = f"{r['depart_date']}{' ⇄ ' + r['return_date'] if r['return_date'] else ''}" if r["mode"] == "exact" else f"{r['from_date']}..{r['to_date']}"
        print(f"  #{r['id']} {r['name']} | {r['origins']}→{r['destinations']} ({r['trip_type']}) | {win} | {r['cabin']} | Latest: {fmt_money(lat['lowest_price'] if lat else None, r['currency'])} | ATL: {fmt_money(st['atl'] if st else None, r['currency'])} | Target: {fmt_money(r['target_price'], r['currency'])}{' [ALT-ALERT]' if r['compare_alt'] else ''}")


def cmd_watch_remove(args: argparse.Namespace) -> None:
    conn = get_db()
    cur = conn.execute("UPDATE watches SET active = 0 WHERE id = ?" if args.identifier.isdigit() else "UPDATE watches SET active = 0 WHERE name = ?", (int(args.identifier) if args.identifier.isdigit() else args.identifier,))
    conn.commit()
    print(f"Removed {cur.rowcount} watch(es).")


def cmd_watch_check(args: argparse.Namespace) -> None:
    """Runs the 4-stage anti-false-alarm pipeline: Junk Filter -> Moat Deal Detection -> Live Re-Check -> Cooldown Dedup & Alerts."""
    cfg = load_config()
    conn = get_db()
    notify_flag = bool(args.notify or cfg.get("notify_enabled", False) or (cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id")) or cfg.get("webhook_url"))
    filter_mode = cfg.get("junk_filter", "balanced")
    min_inr = float(cfg.get("min_savings_inr", 3000.0))
    min_pct = float(cfg.get("min_savings_pct", 10.0))

    rows = conn.execute("SELECT * FROM watches WHERE id = ? AND active = 1" if args.id is not None else "SELECT * FROM watches WHERE active = 1 ORDER BY id", (args.id,) if args.id is not None else ()).fetchall()
    if not rows:
        print(f"[{datetime.now().isoformat(timespec='seconds')}] No active watches to check.")
        return

    print(f"\n=== Watch Check [{datetime.now().isoformat(timespec='seconds')}] | Verify: {'ON' if args.verify else 'OFF'} | Filter: {filter_mode} ===")
    for w in rows:
        origins = [x for x in w["origins"].split(",") if x]
        destinations = [x for x in w["destinations"].split(",") if x]
        primary_home = origins[0]
        seat = SEAT_MAP[w["cabin"]]
        stops = MaxStops.ANY if w["stops"] == "compare" else STOPS_MAP[w["stops"]]
        pax = PassengerInfo(adults=w["adults"])
        currency = w["currency"]
        trip_type = w["trip_type"] or "round-trip"

        prev_row = conn.execute("SELECT lowest_price FROM snapshots WHERE watch_id = ? AND lowest_price IS NOT NULL ORDER BY id DESC LIMIT 1", (w["id"],)).fetchone()
        atl_row = conn.execute("SELECT MIN(lowest_price) AS min_p FROM snapshots WHERE watch_id = ? AND lowest_price IS NOT NULL", (w["id"],)).fetchone()
        prev_price = prev_row["lowest_price"] if prev_row else None
        prev_atl = atl_row["min_p"] if atl_row else None

        raw_found: list[dict[str, Any]] = []
        dates_to_check = [(w["depart_date"], w["return_date"])] if w["mode"] == "exact" else [
            (dt.isoformat(), (dt + timedelta(days=w["trip_duration"])).isoformat() if w["trip_duration"] else None)
            for dt in _sample_dates(max(parse_date(w["from_date"]), date.today() + timedelta(days=1)), parse_date(w["to_date"]), w["step_days"] or 7)
        ]
        for dep_s, ret_s in dates_to_check:
            for o in origins:
                for d in destinations:
                    if o == d:
                        continue
                    try:
                        items, _, _, _ = run_flight_query(o, d, dep_s, ret_s, seat, stops, SortBy.CHEAPEST, pax, currency, top_n=5)
                        raw_found.extend(items)
                        polite_sleep(0.25, 0.5)
                    except Exception:
                        pass

        if not raw_found:
            print(f"  #{w['id']} {w['name']}: No results returned.")
            continue

        # Stage 1: Junk Filter
        clean, junk, _ = de.filter_junk_itineraries(raw_found, mode=filter_mode, requested_cabin=w["cabin"])
        if not clean:
            de.record_observations(conn, raw_found, source="fli-watch")
            print(f"  #{w['id']} {w['name']}: {len(junk)} result(s) filtered as JUNK — no alert fired.")
            continue

        clean.sort(key=lambda x: (x["price"] or 1e12, x["duration_min"] or 0))
        cheapest = clean[0]
        directs = [x for x in clean if x["is_direct"]]
        best_item = min(clean, key=lambda x: x["value_score"])

        # Stage 2: Moat Deal Detection & Judgement Call (against PRIOR moat before recording this run)
        moat = de.get_moat_stats(conn, cheapest["origin"], cheapest["destination"], cheapest["route_type"], trip_type, w["cabin"], travel_month=cheapest["depart_date"][:7], currency=currency)
        jdg = de.judge_itinerary(cheapest, moat)
        de.record_observations(conn, raw_found, source="fli-watch")
        cur_p = float(cheapest["price"])

        record_snapshot(conn, w["id"], f"{w['origins']}-{w['destinations']}", cheapest["route_type"], w["cabin"], w["stops"], cheapest["depart_date"], cheapest["return_date"], cur_p, directs[0]["price"] if directs else None, None, best_item, currency)

        candidate_reasons: list[tuple[str, str, bool]] = []
        if "POSSIBLE_ERROR_FARE" in jdg["deal_flags"]:
            candidate_reasons.append(("error_fare", f"POSSIBLE ERROR FARE on {w['name']}: {fmt_money(cur_p, currency)} ({jdg['rationale']})", True))
        elif prev_atl is not None and cur_p < prev_atl:
            candidate_reasons.append(("all_time_low", f"New All-Time Low on {w['name']}: {fmt_money(cur_p, currency)} (was {fmt_money(prev_atl, currency)}). {jdg['rationale']}", True))
        elif de.is_real_deal(jdg):
            candidate_reasons.append(("real_deal", f"{jdg['verdict']} on {w['name']}: {fmt_money(cur_p, currency)} ({jdg['rationale']})", jdg["verdict"] == "BOOK NOW"))
        if w["target_price"] is not None and cur_p <= w["target_price"]:
            candidate_reasons.append(("target_hit", f"Target hit on {w['name']}: {fmt_money(cur_p, currency)} (≤ {fmt_money(w['target_price'], currency)}). {jdg['rationale']}", True))
        if prev_price is not None and cur_p < prev_price * 0.92:
            pct = (prev_price - cur_p) / prev_price * 100.0
            candidate_reasons.append(("price_drop", f"Price drop on {w['name']}: {fmt_money(cur_p, currency)} (-{pct:.1f}% vs prev {fmt_money(prev_price, currency)})", False))

        # Stage 3: Live Re-Check (Anti-False-Alarm Gate) before firing alerts!
        fired_tags: list[str] = []
        if candidate_reasons:
            confirmed = True
            if args.verify:
                confirmed, live_p = verify_price_live(cheapest["origin"], cheapest["destination"], cheapest["depart_date"], cheapest["return_date"], seat, stops, pax, currency, cur_p)
                if not confirmed:
                    print(f"  #{w['id']} {w['name']}: {fmt_money(cur_p, currency)} [{jdg['verdict']}] — suppressed (failed live re-check; likely phantom/expired fare).")
                    candidate_reasons = []
            if confirmed:
                for atype, msg, urgent in candidate_reasons[:1]:  # send single highest-priority alert per watch
                    al = log_alert_with_dedup(
                        conn, cfg, alert_type=atype,
                        dedup_key=f"{atype}:{w['id']}:{cheapest['route']}:{cheapest['depart_date']}:{cheapest['return_date']}",
                        watch_id=w["id"], destination=cheapest["destination"], home_airport=primary_home,
                        home_price=prev_price, deal_airport=cheapest["origin"], deal_price=cur_p,
                        trip_type=trip_type, depart_date=cheapest["depart_date"], return_date=cheapest["return_date"],
                        cabin=w["cabin"], airline=cheapest["primary_airline"], currency=currency,
                        message=msg, notify=notify_flag, urgent=urgent,
                    )
                    if al:
                        fired_tags.append(f"ALERT SENT ({atype})")
                    else:
                        fired_tags.append("cooldown-suppressed")

        # Stage 4: Positioning-cost-adjusted alt-airport deal alert
        if w["compare_alt"] or w["alt_airports"]:
            for alt in resolve_alt_airports(origins, w["alt_airports"] or None, cfg, limit=3):
                dest = cheapest["destination"]
                if alt == dest:
                    continue
                try:
                    aitems, _, _, _ = run_flight_query(alt, dest, cheapest["depart_date"], cheapest["return_date"], seat, stops, SortBy.CHEAPEST, pax, currency, top_n=3)
                    aclean, _, _ = de.filter_junk_itineraries(aitems, mode=filter_mode, requested_cabin=w["cabin"])
                    if not aclean:
                        continue
                    de.record_observations(conn, aclean, source="fli-watch-alt")
                    ab = min(aclean, key=lambda x: x["price"] or 1e12)
                    pos_cost = de.estimate_positioning_cost(primary_home, alt, currency)
                    gross = cur_p - ab["price"]
                    net = gross - pos_cost
                    pct = (gross / cur_p * 100.0) if cur_p else 0.0
                    if net >= min_inr and pct >= min_pct:
                        ok = True
                        if args.verify:
                            ok, _ = verify_price_live(alt, dest, cheapest["depart_date"], cheapest["return_date"], seat, stops, pax, currency, ab["price"])
                        if ok:
                            msg = f"ALT DEAL on {w['name']}: Depart {alt} instead of {primary_home} to {dest} — {fmt_money(ab['price'], currency)} vs {fmt_money(cur_p, currency)} (est. pos {fmt_money(pos_cost, currency)}, NET save {fmt_money(net, currency)} / {pct:.1f}%)!"
                            al = log_alert_with_dedup(conn, cfg, alert_type="alt_airport_deal", dedup_key=f"alt:{w['id']}:{alt}:{dest}:{cheapest['depart_date']}:{cheapest['return_date']}", watch_id=w["id"], destination=dest, home_airport=primary_home, home_price=cur_p, deal_airport=alt, deal_price=ab["price"], savings_amount=net, savings_pct=round(pct, 1), trip_type=trip_type, depart_date=cheapest["depart_date"], return_date=cheapest["return_date"], cabin=w["cabin"], airline=ab["primary_airline"], currency=currency, message=msg, notify=notify_flag, urgent=True)
                            if al:
                                fired_tags.append(f"ALT ALERT: {alt} (-{fmt_money(net, currency)} net)")
                except Exception:
                    continue

        tag_s = f" | {' / '.join(fired_tags)}" if fired_tags else ""
        print(f"  #{w['id']} {w['name']}: {fmt_money(cur_p, currency)} | {cheapest['route']} | [{jdg['verdict']} {jdg['score']}/100] | {jdg['rationale']}{tag_s}")


def cmd_alerts(args: argparse.Namespace) -> None:
    conn = get_db()
    if args.alerts_cmd == "clear":
        cur = conn.execute("DELETE FROM alerts")
        conn.execute("DELETE FROM alert_dedup")
        conn.commit()
        print(f"Cleared {cur.rowcount} alert(s) and cooldown state.")
        return
    if args.alerts_cmd == "test":
        cfg = load_config()
        ch = de.dispatch_notification(cfg, "India Flight Tracker — Test Alert", "All configured channels check", "Your 24x7 flight deal alert system is working!", urgent=True)
        print(json.dumps({"channels": ch}, indent=2))
        return
    rows = conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (args.limit,)).fetchall()
    if args.json:
        print(json.dumps([dict(r) for r in rows], indent=2))
        return
    if not rows:
        print("No alerts recorded yet.")
        return
    for a in rows:
        print(f"  [{a['created_at']}] ({a['alert_type']}){' [sent]' if a['notified'] else ''} {a['message']}")


def cmd_history(args: argparse.Namespace) -> None:
    conn = get_db()
    if args.watch_id is not None:
        rows = conn.execute("SELECT * FROM snapshots WHERE watch_id = ? AND lowest_price IS NOT NULL ORDER BY checked_at ASC", (args.watch_id,)).fetchall()
    elif args.route:
        rows = conn.execute("SELECT * FROM snapshots WHERE UPPER(route) LIKE ? AND lowest_price IS NOT NULL ORDER BY checked_at ASC", (f"%{args.route.upper()}%",)).fetchall()
    else:
        rows = list(reversed(conn.execute("SELECT * FROM snapshots WHERE lowest_price IS NOT NULL ORDER BY checked_at DESC LIMIT 30").fetchall()))
    if not rows:
        print("No price history snapshots found.")
        return
    prices = [r["lowest_price"] for r in rows]
    cur = rows[-1]["currency"]
    print(f"\nPrice History ({len(rows)} snapshots) | Min: {fmt_money(min(prices), cur)} | Avg: {fmt_money(sum(prices)/len(prices), cur)} | Max: {fmt_money(max(prices), cur)} | Latest: {fmt_money(prices[-1], cur)} | Trend: {sparkline(prices[-20:])}")
    for r in rows[-15:]:
        print(f"  {r['checked_at']} | {r['route']} | {r['cabin']} | {r['depart_date']}{' ⇄ ' + r['return_date'] if r['return_date'] else ''} | {fmt_money(r['lowest_price'], r['currency'])} | {r['best_airline'] or '-'}")


# ---------------------------------------------------------------------------
# CLI Argument Parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="India Flight Price Tracker v3 (moat, junk filter, judgement calls, 24x7 daemon & alerts)")
    sub = p.add_subparsers(dest="command", required=True)

    # config
    cp = sub.add_parser("config", help="Manage home airport, junk filter, thresholds & alert channels")
    csub = cp.add_subparsers(dest="config_cmd", required=True)
    cs = csub.add_parser("show")
    cs.add_argument("--json", action="store_true")
    cs.set_defaults(func=cmd_config)
    cset = csub.add_parser("set")
    cset.add_argument("--home")
    cset.add_argument("--alt-airports")
    cset.add_argument("--nights", type=int)
    cset.add_argument("--filter", choices=["strict", "balanced", "none"])
    cset.add_argument("--currency")
    cset.add_argument("--min-savings", type=float)
    cset.add_argument("--min-savings-pct", type=float)
    cset.add_argument("--cooldown-hours", type=float)
    cset.add_argument("--notify", choices=["on", "off"])
    cset.add_argument("--telegram-bot-token")
    cset.add_argument("--telegram-chat-id")
    cset.add_argument("--webhook-url")
    cset.set_defaults(func=cmd_config)

    # airports
    ap = sub.add_parser("airports", help="Search 117 verified Indian airports & aliases")
    ap.add_argument("query", nargs="?")
    ap.add_argument("--region", choices=["north", "south", "east", "west", "central", "northeast", "islands"])
    ap.add_argument("--intl-only", action="store_true")
    ap.add_argument("--aliases", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.set_defaults(func=cmd_airports)

    # moat
    mp = sub.add_parser("moat", help="Inspect your local historical fare moat")
    mp.add_argument("--route", help="Optional route substring filter (e.g. BLR-DXB)")
    mp.add_argument("--json", action="store_true")
    mp.set_defaults(func=cmd_moat)

    # daemon
    dmp = sub.add_parser("daemon", help="Manage 24x7 macOS LaunchAgent watcher")
    dsub = dmp.add_subparsers(dest="daemon_cmd", required=True)
    di = dsub.add_parser("install")
    di.add_argument("--interval-minutes", type=int, default=180)
    di.add_argument("--json", action="store_true")
    di.set_defaults(func=cmd_daemon)
    du = dsub.add_parser("uninstall")
    du.add_argument("--json", action="store_true")
    du.set_defaults(func=cmd_daemon)
    dst = dsub.add_parser("status")
    dst.add_argument("--json", action="store_true")
    dst.set_defaults(func=cmd_daemon)
    dl = dsub.add_parser("logs")
    dl.add_argument("--tail", type=int, default=40)
    dl.set_defaults(func=cmd_daemon)

    # search
    sp = sub.add_parser("search", help="Search flights (round-trip default, junk filter + judgement calls)")
    sp.add_argument("--from", dest="origin")
    sp.add_argument("--to", dest="destination", required=True)
    sp.add_argument("--date", required=True)
    sp.add_argument("--return", dest="return_date")
    sp.add_argument("--nights", type=int)
    sp.add_argument("--one-way", action="store_true")
    sp.add_argument("--class", dest="cabin", default="economy", choices=["economy", "premium-economy", "business", "first", "all"])
    sp.add_argument("--stops", default="any", choices=["any", "direct", "nonstop", "1stop", "2stops", "compare"])
    sp.add_argument("--sort", default="both", choices=["both", "best", "lowest", "duration", "departure"])
    sp.add_argument("--filter", choices=["strict", "balanced", "none"])
    sp.add_argument("--include-junk", action="store_true")
    sp.add_argument("--adults", type=int, default=1)
    sp.add_argument("--children", type=int, default=0)
    sp.add_argument("--infants-seat", type=int, default=0)
    sp.add_argument("--infants-lap", type=int, default=0)
    sp.add_argument("--max-price", type=int)
    sp.add_argument("--max-duration", type=int)
    sp.add_argument("--airlines")
    sp.add_argument("--exclude-airlines")
    sp.add_argument("--currency")
    sp.add_argument("--top", type=int, default=5)
    sp.add_argument("--notify", action="store_true")
    sp.add_argument("--show-booking", action="store_true")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_search)

    # book
    bp = sub.add_parser("book", help="Confirm selected flight ID & get live booking links")
    bp.add_argument("option_id", nargs="?", type=int)
    bp.add_argument("--list", action="store_true")
    bp.add_argument("--from", dest="origin")
    bp.add_argument("--to", dest="destination")
    bp.add_argument("--date")
    bp.add_argument("--return", dest="return_date")
    bp.add_argument("--one-way", action="store_true")
    bp.add_argument("--class", dest="cabin", default="economy", choices=["economy", "premium-economy", "business", "first"])
    bp.add_argument("--adults", type=int, default=1)
    bp.add_argument("--currency")
    bp.add_argument("--json", action="store_true")
    bp.set_defaults(func=cmd_book)

    # deals & explore
    for cmd_name, desc in [
        ("deals", "Find best ROUND-TRIP cities & countries from home airport (with net alt alerts)"),
        ("explore", "Alias for deals"),
    ]:
        dp = sub.add_parser(cmd_name, help=desc)
        dp.add_argument("--from", dest="origin")
        dp.add_argument("--region", default="anywhere", choices=sorted(REGION_MAP.keys()))
        dp.add_argument("--scope", default="all", choices=["all", "domestic", "international"])
        dp.add_argument("--date")
        dp.add_argument("--days-ahead", type=int, default=45)
        dp.add_argument("--nights", type=int)
        dp.add_argument("--one-way", action="store_true")
        dp.add_argument("--class", dest="cabin", default="economy", choices=["economy", "premium-economy", "business", "first"])
        dp.add_argument("--stops", default="any", choices=["any", "direct", "nonstop", "1stop", "2stops"])
        dp.add_argument("--adults", type=int, default=1)
        dp.add_argument("--max-price", type=int)
        dp.add_argument("--compare-alt", action="store_true")
        dp.add_argument("--alt-airports")
        dp.add_argument("--alt-limit", type=int, default=3)
        dp.add_argument("--min-savings", type=float)
        dp.add_argument("--min-savings-pct", type=float)
        dp.add_argument("--notify", action="store_true")
        dp.add_argument("--currency")
        dp.add_argument("--top", type=int, default=12)
        dp.add_argument("--json", action="store_true")
        dp.set_defaults(func=cmd_deals_or_explore)

    # scan
    sc = sub.add_parser("scan", help="Find cheapest dates up to 1 year (round-trip default)")
    sc.add_argument("--from", dest="origin")
    sc.add_argument("--to", dest="destination", required=True)
    sc.add_argument("--from-date")
    sc.add_argument("--to-date")
    sc.add_argument("--days-ahead", type=int)
    sc.add_argument("--duration", type=int)
    sc.add_argument("--one-way", action="store_true")
    sc.add_argument("--step", type=int)
    sc.add_argument("--zoom", action="store_true")
    sc.add_argument("--class", dest="cabin", default="economy", choices=["economy", "premium-economy", "business", "first"])
    sc.add_argument("--stops", default="any", choices=["any", "direct", "nonstop", "1stop", "2stops"])
    sc.add_argument("--adults", type=int, default=1)
    sc.add_argument("--max-price", type=int)
    sc.add_argument("--currency")
    sc.add_argument("--top", type=int, default=10)
    sc.add_argument("--json", action="store_true")
    sc.set_defaults(func=cmd_scan)

    # watch
    wp = sub.add_parser("watch", help="Persistent watchlist with anti-false-alarm verification")
    wsub = wp.add_subparsers(dest="watch_cmd", required=True)
    wa = wsub.add_parser("add")
    wa.add_argument("--name", required=True)
    wa.add_argument("--from", dest="origin")
    wa.add_argument("--to", dest="destination", required=True)
    wa.add_argument("--date")
    wa.add_argument("--return", dest="return_date")
    wa.add_argument("--from-date")
    wa.add_argument("--to-date")
    wa.add_argument("--days-ahead", type=int)
    wa.add_argument("--duration", type=int)
    wa.add_argument("--one-way", action="store_true")
    wa.add_argument("--step", type=int, default=7)
    wa.add_argument("--class", dest="cabin", default="economy", choices=["economy", "premium-economy", "business", "first"])
    wa.add_argument("--stops", default="any", choices=["any", "direct", "nonstop", "1stop", "2stops", "compare"])
    wa.add_argument("--adults", type=int, default=1)
    wa.add_argument("--target", type=float)
    wa.add_argument("--compare-alt", action="store_true")
    wa.add_argument("--alt-airports")
    wa.add_argument("--currency")
    wa.set_defaults(func=cmd_watch_add)
    wl = wsub.add_parser("list")
    wl.add_argument("--json", action="store_true")
    wl.set_defaults(func=cmd_watch_list)
    wr = wsub.add_parser("remove")
    wr.add_argument("identifier")
    wr.set_defaults(func=cmd_watch_remove)
    wc = wsub.add_parser("check")
    wc.add_argument("--id", type=int)
    wc.add_argument("--verify", action="store_true", help="Re-query live fare to block phantom/false alerts")
    wc.add_argument("--notify", action="store_true")
    wc.set_defaults(func=cmd_watch_check)

    # alerts
    alp = sub.add_parser("alerts", help="View, test, or clear multi-channel deal alerts")
    asub = alp.add_subparsers(dest="alerts_cmd", required=True)
    al_l = asub.add_parser("list")
    al_l.add_argument("--limit", type=int, default=20)
    al_l.add_argument("--json", action="store_true")
    al_l.set_defaults(func=cmd_alerts)
    al_t = asub.add_parser("test")
    al_t.set_defaults(func=cmd_alerts)
    al_c = asub.add_parser("clear")
    al_c.set_defaults(func=cmd_alerts)

    # history
    hp = sub.add_parser("history", help="View watch snapshot history & trend sparklines")
    hp.add_argument("--watch-id", type=int)
    hp.add_argument("--route")
    hp.set_defaults(func=cmd_history)

    return p


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        sys.exit(130)


if __name__ == "__main__":
    main()
