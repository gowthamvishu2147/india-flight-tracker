---
name: india-flight-tracker
description: >-
  24x7 free local-first flight deal engine for 117 Indian airports to anywhere
  worldwide. Builds a local historical fare moat, filters junk itineraries,
  avoids false alarms (live re-check, positioning-cost adjustment, cooldown
  dedup), makes opinionated judgement calls (BOOK NOW / GOOD DEAL / FAIR /
  WAIT / SKIP), searches ROUND-TRIP by default (or --one-way) across all 4
  cabin classes and direct vs connecting options up to 1 year out, renders
  boarding-pass deal cards locally, sends daily year-round multi-airport digests
  with booking links, and connects to a bring-your-own Telegram bot (plus macOS
  and webhook alerts).
---

# India Flight Price Tracker (Antigravity Skill)

Free, local-first flight intelligence, boarding-pass card generator, and 24×7
deal-watching engine for **117 verified Indian airports** to India & worldwide.

- **Engine:** Google Flights via local `fli` (`flights` Python package) — zero
  paid API keys required, defaults to **`INR` (`₹`)** and **round-trip**.
- **Python runner:** `~/.local/share/india-flight-tracker/venv/bin/python`
- **CLI:** [flight_tracker.py](./scripts/flight_tracker.py) · **Deal engine:** [deal_engine.py](./scripts/deal_engine.py)
- **Cards:** [deal_card.py](./scripts/deal_card.py) · **Daily digest:** [daily_digest.py](./scripts/daily_digest.py) · **Bot:** [telegram_bot.py](./scripts/telegram_bot.py)
- **Airport data:** [india_airports.json](./resources/india_airports.json) · **Guide:** [guide.md](./references/guide.md)

## Quick Setup (Bring Your Own Home Airport & Telegram Bot)

```bash
PY=~/.local/share/india-flight-tracker/venv/bin/python
CLI=./scripts/flight_tracker.py

$PY $CLI config set --home BLR --alt-airports MAA,HYD,COK,BOM,DEL --nights 5 --filter balanced
$PY $CLI config set --telegram-bot-token "<YOUR_BOT_TOKEN>" --telegram-chat-id "<YOUR_CHAT_ID>"
$PY $CLI alerts test
```

## Core Commands

- `deals --nights 5 --compare-alt` — Best round-trip cities & countries from your home airport (plus net-positive alt-airport alerts).
- `search --to DXB --date 2027-02-15 --stops compare --class all` — Specific route (round-trip default, `--one-way` optional) with junk filter, judgement call, and held booking links.
- `book <option_id>` — Confirm an option from last search and retrieve live airline/OTA + Google Flights pre-loaded booking links.
- `scan --to BKK --days-ahead 365 --duration 6 --zoom` — Flexible date/year scan across up to 365 days.
- `moat [--route BLR-DXB]` — Inspect your growing local historical fare moat.
- `watch add / list / check --verify / remove` — 4-stage anti-false-alarm watchlist.
- `daemon install --interval-minutes 180` — 24×7 macOS `LaunchAgent` watcher.
- `daily_digest.py run --top 3 --send` / `install --hour 9 --minute 0` — Year-round multi-airport boarding-pass cards with booking links delivered daily.
- `telegram_bot.py configure` / `install` — Customize your Telegram bot profile/menu and run the chat-ID-locked interactive listener.
