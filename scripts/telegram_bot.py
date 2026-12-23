#!/usr/bin/env python3
"""Interactive, chat-ID-locked Telegram bot for India Flight Tracker.

Supports tappable Inline Keyboard buttons so whenever bulk deals or search results
are shared, you can tap any deal (or /links / /book <id>) to get exact booking links.
"""

from __future__ import annotations

import json
import plistlib
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
CLI_PATH = str(SCRIPT_DIR / "flight_tracker.py")
DATA_DIR = Path.home() / ".local" / "share" / "india-flight-tracker"
CONFIG_PATH = DATA_DIR / "config.json"
SHARED_DEALS_PATH = DATA_DIR / "shared_deals.json"
LAST_SEARCH_PATH = DATA_DIR / "last_search.json"
PYTHON_BIN = str(DATA_DIR / "venv" / "bin" / "python")
BOT_LABEL = "com.indiaflighttracker.telegrambot"
BOT_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{BOT_LABEL}.plist"


def load_cfg() -> dict[str, Any]:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def load_json_safe(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def fmt_inr(amount: float | None, currency: str = "INR") -> str:
    if amount is None:
        return "N/A"
    if currency.upper() != "INR":
        return f"{currency.upper()} {amount:,.0f}"
    n = int(round(amount))
    s = str(abs(n))
    if len(s) > 3:
        last3, rest = s[-3:], s[:-3]
        groups = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        s = ",".join(groups) + "," + last3
    return f"₹{s}"


def tg_call(token: str, method: str, payload: dict[str, Any] | None = None, timeout: int = 35) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_reply(
    token: str,
    chat_id: str,
    text: str,
    reply_markup: dict[str, Any] | None = None,
) -> None:
    chunks = [text[i : i + 3800] for i in range(0, len(text), 3800)] or ["(empty)"]
    for idx, chunk in enumerate(chunks):
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": chunk,
            "disable_web_page_preview": True,
        }
        if reply_markup and idx == len(chunks) - 1:
            payload["reply_markup"] = reply_markup
        try:
            tg_call(token, "sendMessage", payload, timeout=15)
        except Exception as exc:
            print(f"[send_reply error] {exc}", file=sys.stderr, flush=True)


def run_cli(args: list[str], timeout: int = 120) -> str:
    try:
        res = subprocess.run([PYTHON_BIN, CLI_PATH, *args], capture_output=True, text=True, timeout=timeout)
        out = (res.stdout or "").strip()
        err = (res.stderr or "").strip()
        if res.returncode != 0 and not out:
            return f"Error: {err or 'command failed'}"
        return out if out else (err or "Done.")
    except subprocess.TimeoutExpired:
        return "Timed out waiting for Google Flights — try again in a moment."
    except Exception as exc:
        return f"Error: {exc}"


HELP_TEXT = (
    "BLR Flight Deals Radar (Round-Trip Default)\n"
    "-------------------------------------------\n"
    "/daily                    — Year-round deal cards + tap-to-book picker\n"
    "/links                    — Select any deal from the latest bulk batch\n"
    "/deals [region] [nights]  — Best cities & countries from BLR\n"
    "/search <DEST> <DATE> [RETURN|oneway] [CABIN]\n"
    "   e.g. /search DXB 2027-02-15 2027-02-20\n"
    "   e.g. /search SIN 2027-03-10 business\n"
    "/book <id>                — Confirm last search option & get booking link\n"
    "/watches                  — List active 24x7 watches\n"
    "/check                    — Run verified check on all watches now\n"
    "/addwatch <NAME> <DEST> <DATE> [RETURN] [TARGET]\n"
    "/alerts                   — Recent verified deal alerts\n"
    "/moat [route]             — Local fare moat stats (e.g. /moat BLR-SIN)\n"
    "/status                   — Config & 24x7 watcher status\n"
    "/help                     — Show this menu"
)


def send_bulk_picker(token: str, chat_id: str) -> None:
    data = load_json_safe(SHARED_DEALS_PATH)
    deals = (data or {}).get("deals") or []
    if not deals:
        send_reply(token, chat_id, "No bulk deal batch saved yet. Tap /daily to scan & get deal cards!")
        return
    keyboard = [
        [
            {
                "text": f"#{d['id']} {d['origin']}→{d['destination']} {d.get('city', '')} ({fmt_inr(d.get('price'))})",
                "callback_data": f"deal:{d['id']}",
            }
        ]
        for d in deals
    ]
    keyboard.append([{"text": "📎 Get All Booking Links", "callback_data": "deal:all"}])
    lines = [f"Latest bulk deals ({data.get('saved_at', '')}) — tap one for its booking link:"]
    for d in deals:
        alt_tag = " [ALT]" if d.get("is_alt_airport") else ""
        lines.append(f"#{d['id']} {d['origin']}→{d['destination']} ({d.get('city', '')}) — {fmt_inr(d.get('price'))}{alt_tag} · {d.get('depart_date')} ⇄ {d.get('return_date') or 'OW'}")
    send_reply(token, chat_id, "\n".join(lines), reply_markup={"inline_keyboard": keyboard})


def handle_deal_callback(token: str, chat_id: str, data_key: str) -> None:
    """Respond to tapped inline button for bulk deals (`deal:<id>` / `deal:all`) or search (`book:<id>`)."""
    if data_key.startswith("book:"):
        opt_id = data_key.split(":", 1)[1]
        if opt_id == "all":
            saved = load_json_safe(LAST_SEARCH_PATH) or {}
            opts = saved.get("options") or []
            if not opts:
                send_reply(token, chat_id, "No saved search options found.")
                return
            lines = ["All booking links from your last search:"]
            for o in opts[:6]:
                lines.append(f"\n#{o['option_id']} {o['origin']}→{o['destination']} {fmt_inr(o.get('price'), o.get('currency', 'INR'))} ({o.get('primary_airline') or ''})\n{o.get('booking_deep_link', '')}")
            send_reply(token, chat_id, "\n".join(lines))
            return
        send_reply(token, chat_id, f"Fetching confirmed booking links for option #{opt_id}…")
        out = run_cli(["book", opt_id, "--json"], timeout=60)
        try:
            payload = json.loads(out)
            it = payload["confirmed_itinerary"]
            url = payload["google_flights_booking_url"]
            vendors = payload.get("vendor_booking_options") or []
            lines = [
                f"Confirmed #{opt_id}: {it['origin']}→{it['destination']} ({it['depart_date']}"
                f"{' ⇄ ' + it['return_date'] if it.get('return_date') else ''})",
                f"Fare: {fmt_inr(it.get('price'), it.get('currency', 'INR'))} · {it.get('primary_airline') or ''} · {it.get('cabin', '').title()}",
            ]
            buttons = [[{"text": "✈️ Open Google Flights Booking", "url": url}]]
            for v in vendors[:3]:
                tag = "DIRECT" if v.get("is_airline_direct") else "OTA"
                lines.append(f"• [{tag}] {v['vendor']}: {fmt_inr(v.get('price'), v.get('currency', 'INR'))}")
                if v.get("booking_url"):
                    buttons.append([{"text": f"Book via {v['vendor']} ({fmt_inr(v.get('price'))})", "url": v["booking_url"]}])
            lines.append(f"\n{url}")
            send_reply(token, chat_id, "\n".join(lines), reply_markup={"inline_keyboard": buttons})
        except Exception:
            send_reply(token, chat_id, out)
        return

    # Bulk deals batch (`deal:<id>` or `deal:all`)
    saved = load_json_safe(SHARED_DEALS_PATH) or {}
    deals = saved.get("deals") or []
    if not deals:
        send_reply(token, chat_id, "No bulk deal batch found. Run /daily to generate fresh cards!")
        return

    target = data_key.split(":", 1)[1]
    if target == "all":
        lines = ["All booking links from the latest bulk batch:"]
        buttons = []
        for d in deals:
            url = d.get("booking_url") or ""
            alt_tag = " [ALT]" if d.get("is_alt_airport") else ""
            lines.append(
                f"\n#{d['id']} {d['origin']}→{d['destination']} ({d.get('city', '')}){alt_tag} — "
                f"{fmt_inr(d.get('price'))} · {d.get('depart_date')} ⇄ {d.get('return_date') or 'OW'}\n{url}"
            )
            if url:
                buttons.append([{"text": f"✈️ Book #{d['id']} {d['origin']}→{d['destination']} ({fmt_inr(d.get('price'))})", "url": url}])
        send_reply(token, chat_id, "\n".join(lines), reply_markup={"inline_keyboard": buttons} if buttons else None)
        return

    match = [d for d in deals if str(d.get("id")) == str(target)]
    if not match:
        send_reply(token, chat_id, f"Deal #{target} not found. Tap /links to see the latest batch.")
        return
    d = match[0]
    url = d.get("booking_url") or ""
    alt_line = f"\nAlt-airport deal: depart {d['origin']} (net save {fmt_inr(d['net_savings'])})" if (d.get("is_alt_airport") and d.get("net_savings")) else ""
    text = (
        f"Booking Link for Deal #{d['id']}: {d['origin']} → {d['destination']} ({d.get('city', '')})\n"
        f"Fare: {fmt_inr(d.get('price'))} · {d.get('cabin', 'economy').title()} · {d.get('airline') or ''}\n"
        f"Dates: {d.get('depart_date')} ⇄ {d.get('return_date') or 'one-way'}\n"
        f"Verdict: {d.get('verdict', '')} ({d.get('score', '-')}/100){alt_line}\n\n"
        f"{url}"
    )
    markup = {"inline_keyboard": [[{"text": f"✈️ Open Booking Page ({fmt_inr(d.get('price'))})", "url": url}]]} if url else None
    send_reply(token, chat_id, text, reply_markup=markup)


def handle_command(token: str, chat_id: str, raw_text: str) -> None:
    parts = raw_text.strip().split()
    if not parts:
        return
    cmd = parts[0].split("@")[0].lower()
    args = parts[1:]

    if cmd in ("/start", "/help"):
        send_reply(token, chat_id, HELP_TEXT)
    elif cmd == "/links":
        send_bulk_picker(token, chat_id)
    elif cmd == "/status":
        send_reply(token, chat_id, f"{run_cli(['config', 'show'], 15)}\n\n{run_cli(['daemon', 'status'], 15)}")
    elif cmd == "/watches":
        send_reply(token, chat_id, run_cli(["watch", "list"], 15))
    elif cmd == "/alerts":
        send_reply(token, chat_id, run_cli(["alerts", "list", "--limit", "10"], 15))
    elif cmd == "/moat":
        send_reply(token, chat_id, run_cli(["moat", *(["--route", args[0].upper()] if args else [])], 15))
    elif cmd == "/daily":
        send_reply(token, chat_id, "Scanning year-round deals across your home & India hubs and generating cards with tap-to-book buttons… (~45s)")
        try:
            r = subprocess.run([PYTHON_BIN, str(SCRIPT_DIR / "daily_digest.py"), "run", "--top", "3", "--send", "--max-probes", "14"], capture_output=True, text=True, timeout=240)
            if r.returncode != 0:
                send_reply(token, chat_id, f"Daily digest error: {(r.stderr or r.stdout)[:400]}")
        except Exception as exc:
            send_reply(token, chat_id, f"Daily digest failed: {exc}")
    elif cmd == "/deals":
        cli_args = ["deals", "--top", "8"]
        if len(args) >= 1 and args[0].lower() in {"anywhere", "india", "domestic", "asia", "europe", "north-america", "south-america", "africa", "oceania"}:
            cli_args += ["--region", args[0].lower()]
            if len(args) >= 2 and args[1].isdigit():
                cli_args += ["--nights", args[1]]
        elif len(args) >= 1 and args[0].isdigit():
            cli_args += ["--nights", args[0]]
        send_reply(token, chat_id, "Checking live round-trip deals…")
        send_reply(token, chat_id, run_cli(cli_args, 120))
    elif cmd == "/search":
        if len(args) < 2:
            send_reply(token, chat_id, "Usage: /search <DEST> <YYYY-MM-DD> [RETURN|oneway] [economy|premium-economy|business|first|all]")
            return
        dest, dep = args[0].upper(), args[1]
        cli_args = ["search", "--to", dest, "--date", dep, "--stops", "compare", "--top", "3"]
        for tok in args[2:]:
            tl = tok.lower()
            if tl in ("oneway", "one-way"):
                cli_args.append("--one-way")
            elif tl in ("economy", "premium-economy", "business", "first", "all"):
                cli_args += ["--class", tl]
            elif len(tok) == 10 and tok[4] == "-":
                cli_args += ["--return", tok]
        send_reply(token, chat_id, f"Searching → {dest} ({dep})…")
        out = run_cli(cli_args, 90)
        # Attach inline booking buttons matching saved options!
        saved = load_json_safe(LAST_SEARCH_PATH) or {}
        opts = saved.get("options") or []
        markup = None
        if opts:
            row = [{"text": f"Book #{o['option_id']} ({fmt_inr(o.get('price'))})", "callback_data": f"book:{o['option_id']}"} for o in opts[:3]]
            markup = {"inline_keyboard": [row, [{"text": "📎 All Search Links", "callback_data": "book:all"}]]}
        send_reply(token, chat_id, out, reply_markup=markup)
    elif cmd in ("/book", "/select"):
        if not args or not args[0].isdigit():
            send_bulk_picker(token, chat_id)
            return
        handle_deal_callback(token, chat_id, f"deal:{args[0]}" if load_json_safe(SHARED_DEALS_PATH) and not load_json_safe(LAST_SEARCH_PATH) else f"book:{args[0]}")
    elif cmd == "/check":
        send_reply(token, chat_id, "Running verified watch check across your routes…")
        send_reply(token, chat_id, run_cli(["watch", "check", "--verify"], 180))
    elif cmd == "/addwatch":
        if len(args) < 3:
            send_reply(token, chat_id, "Usage: /addwatch <NAME> <DEST> <DATE> [RETURN] [TARGET_INR]")
            return
        name, dest, dep = args[0], args[1].upper(), args[2]
        cli_args = ["watch", "add", "--name", name, "--to", dest, "--date", dep, "--compare-alt"]
        for tok in args[3:]:
            if len(tok) == 10 and tok[4] == "-":
                cli_args += ["--return", tok]
            elif tok.isdigit():
                cli_args += ["--target", tok]
        send_reply(token, chat_id, run_cli(cli_args, 20))
    else:
        send_reply(token, chat_id, "Unknown command. Send /help to see all options.")


def run_polling() -> None:
    cfg = load_cfg()
    token = cfg.get("telegram_bot_token")
    allowed_chat = str(cfg.get("telegram_chat_id") or "")
    if not token or not allowed_chat:
        print("Missing telegram_bot_token or telegram_chat_id in config.json", file=sys.stderr)
        sys.exit(1)

    offset = 0
    try:
        init = tg_call(token, "getUpdates", {"timeout": 1}, timeout=10)
        results = init.get("result", [])
        if results:
            offset = int(results[-1]["update_id"]) + 1
    except Exception:
        pass

    print(f"Telegram bot listener started (locked to chat_id={allowed_chat}, inline buttons ON).", flush=True)
    while True:
        try:
            upd = tg_call(token, "getUpdates", {"offset": offset, "timeout": 25}, timeout=35)
            for item in upd.get("result", []):
                offset = int(item["update_id"]) + 1

                # Handle Inline Keyboard button taps!
                cb = item.get("callback_query")
                if cb:
                    cb_id = cb.get("id")
                    cb_msg = cb.get("message") or {}
                    cb_chat = str((cb_msg.get("chat") or {}).get("id") or "")
                    cb_data = str(cb.get("data") or "")
                    try:
                        tg_call(token, "answerCallbackQuery", {"callback_query_id": cb_id}, timeout=8)
                    except Exception:
                        pass
                    if cb_chat == allowed_chat and cb_data:
                        handle_deal_callback(token, cb_chat, cb_data)
                    continue

                msg = item.get("message") or {}
                cid = str((msg.get("chat") or {}).get("id") or "")
                text = (msg.get("text") or "").strip()
                if cid == allowed_chat and text:
                    handle_command(token, cid, text)
        except urllib.error.URLError:
            time.sleep(5)
        except TimeoutError:
            continue
        except Exception as exc:
            print(f"[poll error] {exc}", file=sys.stderr, flush=True)
            time.sleep(5)


def install_launchd() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    plist = {
        "Label": BOT_LABEL,
        "ProgramArguments": [PYTHON_BIN, str(Path(__file__).resolve()), "listen"],
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(DATA_DIR / "telegram_bot.log"),
        "StandardErrorPath": str(DATA_DIR / "telegram_bot.err.log"),
        "EnvironmentVariables": {"PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
    }
    BOT_PLIST.parent.mkdir(parents=True, exist_ok=True)
    with BOT_PLIST.open("wb") as fh:
        plistlib.dump(plist, fh)
    subprocess.run(["launchctl", "unload", str(BOT_PLIST)], check=False, capture_output=True)
    res = subprocess.run(["launchctl", "load", str(BOT_PLIST)], check=False, capture_output=True, text=True)
    print(json.dumps({"label": BOT_LABEL, "loaded": res.returncode == 0, "stderr": res.stderr.strip() or None}, indent=2))


def configure_profile() -> None:
    cfg = load_cfg()
    token = cfg["telegram_bot_token"]
    home = str(cfg.get("home_airport") or "India").upper()
    name_res = tg_call(token, "setMyName", {"name": f"{home} Flight Deals"})
    short_res = tg_call(token, "setMyShortDescription", {"short_description": f"24×7 {home} round-trip flight deal radar · Real fare moat · Junk-free INR alerts"})
    desc_res = tg_call(
        token,
        "setMyDescription",
        {
            "description": (
                f"Personal 24×7 flight deal tracker from {home} to India & worldwide.\n\n"
                "• Round-trip by default (supports one-way)\n"
                "• Direct vs Connecting + all 4 cabins\n"
                "• Local fare moat & judgement calls (BOOK NOW / WAIT)\n"
                "• Filters junk layovers & prevents false alarms\n"
                "• Tap any shared deal button to get instant booking links"
            )
        },
    )
    cmd_res = tg_call(
        token,
        "setMyCommands",
        {
            "commands": [
                {"command": "daily", "description": "Year-round deal cards + tap-to-book picker"},
                {"command": "links", "description": "Select a deal from latest bulk batch"},
                {"command": "deals", "description": f"Best round-trip cities & countries from {home}"},
                {"command": "search", "description": "Search route: /search DXB 2027-02-15"},
                {"command": "book", "description": "Confirm option & get booking links"},
                {"command": "watches", "description": "List active 24×7 flight watches"},
                {"command": "check", "description": "Run verified watch check now"},
                {"command": "addwatch", "description": "Add watch: /addwatch Name DEST DATE"},
                {"command": "alerts", "description": "View recent verified deal alerts"},
                {"command": "moat", "description": "View local fare moat statistics"},
                {"command": "status", "description": "Config & watcher daemon status"},
                {"command": "help", "description": "Show all commands & examples"},
            ]
        },
    )
    print(json.dumps({"setMyName": name_res.get("ok"), "setMyShortDescription": short_res.get("ok"), "setMyDescription": desc_res.get("ok"), "setMyCommands": cmd_res.get("ok")}, indent=2))


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "listen"
    if action == "configure":
        configure_profile()
    elif action == "install":
        install_launchd()
    elif action == "listen":
        run_polling()
    else:
        print("Usage: telegram_bot.py [configure|install|listen]", file=sys.stderr)
        sys.exit(1)
