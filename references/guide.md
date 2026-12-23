# India Flight Tracker — Reference Guide

## 1. Local Fare Moat (`fare_observations`)
Every real fare observed via `search`, `deals`, `scan`, `watch check`, and `daily_digest` is stored locally in `~/.local/share/india-flight-tracker/tracker.db`.
- Confidence tiers: `HIGH (n≥20)`, `MED (n=10–19)`, `LOW (n=4–9)`, `SEED / cold-start-baseline (n<4)`.
- Current fares are always judged **before** inserting the current batch so first-run checks never fire fake `ALL_TIME_LOW` alerts.

## 2. Junk Itinerary Filter (`--filter balanced|strict|none`)
- Removes brutal layovers (`>6h` dom / `>9h` intl in balanced), risky short connections (`<40m` / `<55m`), self-transfers, airport-change layovers, excessive stops, multiple overnights, and marathon detour routes.

## 3. Judgement Calls (0–100 Score)
- `BOOK NOW` (`≥82` or error fare) · `GOOD DEAL` (`68–81`) · `FAIR / WATCH` (`48–67`) · `WAIT / OVERPRICED` (`<48`) · `SKIP (JUNK)`.

## 4. 4-Stage Anti-False-Alarm Pipeline
1. Junk Filter → 2. Prior-moat Deal Detection → 3. Live Re-Check (`--verify`) → 4. Positioning-cost deduction (alt airports) + `24h` Cooldown Deduplication.

## 5. Bring-Your-Own Alert Channels
- **Telegram Bot:** create via `@BotFather` (`/newbot`), message your bot once, get your `chat_id` via `@userinfobot` or `getUpdates`, save via `config set --telegram-bot-token ... --telegram-chat-id ...` (`config.json` is automatically `chmod 600`).
- **macOS Notification Center:** toggle with `config set --notify on|off`.
- **Webhook (Discord / Slack / n8n):** `config set --webhook-url ...`.
