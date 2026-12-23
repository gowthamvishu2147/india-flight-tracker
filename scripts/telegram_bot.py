#!/usr/bin/env python3
"""Lightweight, chat-ID-locked interactive Telegram bot for India Flight Tracker.

Runs via Telegram long polling (`getUpdates`, zero open ports, zero paid APIs).
Only responds to the configured `telegram_chat_id` in ~/.local/share/india-flight-tracker/config.json.
"""

from __future__ import annotations

import json
import os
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
PYTHON_BIN = str(DATA_DIR / "venv" / "bin" / "python")
BOT_LABEL = "com.indiaflighttracker.telegrambot"
BOT_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{BOT_LABEL}.plist"


def load_cfg() -> dict[str, Any]:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def tg_call(token: str, method: str, payload: dict[str, Any] | None = None, timeout: int = 35) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_reply(token: str, chat_id: str, text: str) -> None:
    chunks = [text[i : i + 3800] for i in range(0, len(text), 3800)] or ["(empty)"]
    for chunk in chunks:
        try:
            tg_call(
                token,
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": chunk,
                    "disable_web_page_preview": True,
                },
                timeout=15,
            )
        except Exception as exc:
            print(f"[send_reply error] {exc}", file=sys.stderr, flush=True)


def run_cli(args: list[str], timeout: int = 120) -> str:
    try:
        res = subprocess.run(
            [PYTHON_BIN, CLI_PATH, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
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
    "India Flight Deals Radar (Round-Trip Default)\n"
    "---------------------------------------------\n"
    "/deals [region] [nights]  — Best cities & countries from your home airport\n"
    "   e.g. /deals  or  /deals asia 7  or  /deals india 4\n"
    "/daily                    — Year-round deal cards (all India hubs + links!)\n"
    "/search <DEST> <DATE> [RETURN|oneway] [CABIN]\n"
    "   e.g. /search DXB 2027-02-15 2027-02-20\n"
    "   e.g. /search SIN 2027-03-10 business\n"
    "   e.g. /search DEL 2027-02-10 oneway\n"
    "/book <id>                — Confirm last search option & get booking links\n"
    "/watches                  — List active 24x7 watches\n"
    "/check                    — Run verified check on all watches now\n"
    "/addwatch <NAME> <DEST> <DATE> [RETURN] [TARGET]\n"
    "   e.g. /addwatch GoBali DPS 2027-05-10 2027-05-17 30000\n"
    "/alerts                   — Recent verified deal alerts\n"
    "/moat [route]             — Local fare moat stats (e.g. /moat BLR-SIN)\n"
    "/status                   — Config & 24x7 watcher status\n"
    "/help                     — Show this menu"
)


def handle_command(token: str, chat_id: str, raw_text: str) -> None:
    parts = raw_text.strip().split()
    if not parts:
        return
    cmd = parts[0].split("@")[0].lower()
    args = parts[1:]

    if cmd in ("/start", "/help"):
        send_reply(token, chat_id, HELP_TEXT)
    elif cmd == "/status":
        cfg_txt = run_cli(["config", "show"], timeout=15)
        dm_txt = run_cli(["daemon", "status"], timeout=15)
        send_reply(token, chat_id, f"{cfg_txt}\n\n{dm_txt}")
    elif cmd == "/watches":
        send_reply(token, chat_id, run_cli(["watch", "list"], timeout=15))
    elif cmd == "/alerts":
        send_reply(token, chat_id, run_cli(["alerts", "list", "--limit", "10"], timeout=15))
    elif cmd == "/moat":
        cli_args = ["moat"]
        if args:
            cli_args += ["--route", args[0].upper()]
        send_reply(token, chat_id, run_cli(cli_args, timeout=15))
    elif cmd == "/daily":
        send_reply(token, chat_id, "Scanning year-round deals across your home & other India hubs and generating boarding-pass cards… (~60s)")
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
        send_reply(token, chat_id, "Checking live round-trip deals from your home airport…")
        send_reply(token, chat_id, run_cli(cli_args, timeout=120))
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
        send_reply(token, chat_id, f"Searching {load_cfg().get('home_airport', 'HOME')} → {dest} ({dep})…")
        send_reply(token, chat_id, run_cli(cli_args, timeout=90))
    elif cmd == "/book":
        if not args or not args[0].isdigit():
            send_reply(token, chat_id, run_cli(["book", "--list"], timeout=15))
            return
        send_reply(token, chat_id, f"Fetching confirmed booking links for option #{args[0]}…")
        send_reply(token, chat_id, run_cli(["book", args[0]], timeout=60))
    elif cmd == "/check":
        send_reply(token, chat_id, "Running verified watch check across your routes…")
        send_reply(token, chat_id, run_cli(["watch", "check", "--verify"], timeout=180))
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
        send_reply(token, chat_id, run_cli(cli_args, timeout=20))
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
    # Skip old backlog on startup
    try:
        init = tg_call(token, "getUpdates", {"timeout": 1}, timeout=10)
        results = init.get("result", [])
        if results:
            offset = int(results[-1]["update_id"]) + 1
    except Exception:
        pass

    print(f"Telegram bot listener started (locked to chat_id={allowed_chat}).", flush=True)
    while True:
        try:
            upd = tg_call(token, "getUpdates", {"offset": offset, "timeout": 25}, timeout=35)
            for item in upd.get("result", []):
                offset = int(item["update_id"]) + 1
                msg = item.get("message") or {}
                chat = msg.get("chat") or {}
                cid = str(chat.get("id") or "")
                text = (msg.get("text") or "").strip()
                if cid != allowed_chat or not text:
                    continue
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
    print(json.dumps({"label": BOT_LABEL, "plist": str(BOT_PLIST), "loaded": res.returncode == 0, "stderr": res.stderr.strip() or None}, indent=2))


def configure_profile() -> None:
    cfg = load_cfg()
    token = cfg["telegram_bot_token"]
    chat_id = str(cfg["telegram_chat_id"])

    home = str(cfg.get("home_airport") or "India").upper()
    name_res = tg_call(token, "setMyName", {"name": f"{home} Flight Deals"})
    short_res = tg_call(
        token,
        "setMyShortDescription",
        {"short_description": f"24×7 {home} round-trip flight deal radar · Real fare moat · Junk-free INR alerts"},
    )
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
                "• Net-positive alt-airport alerts across Indian hubs\n"
                "• Boarding-pass deal cards with booking links"
            )
        },
    )
    cmd_res = tg_call(
        token,
        "setMyCommands",
        {
            "commands": [
                {"command": "daily", "description": "Year-round deal cards + booking links"},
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
    welcome = tg_call(
        token,
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": "Your Flight Deals Radar bot is configured & live!\n\nTap the Menu button (bottom-left) to use /daily, /deals, /search, /book, /watches, /check, /moat, /alerts, and /status.\n\n(Locked strictly to your private chat ID.)",
            "disable_web_page_preview": True,
        },
    )
    print(
        json.dumps(
            {
                "setMyName": name_res.get("ok"),
                "setMyShortDescription": short_res.get("ok"),
                "setMyDescription": desc_res.get("ok"),
                "setMyCommands": cmd_res.get("ok"),
                "welcomeSent": welcome.get("ok"),
            },
            indent=2,
        )
    )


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
