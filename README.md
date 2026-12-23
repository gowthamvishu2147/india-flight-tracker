# India Flight Tracker ✈️

A **100% free, local-first** 24×7 flight deal engine & **Antigravity Skill** for **117 verified Indian airports** to domestic and international destinations worldwide — complete with **boarding-pass deal cards**, **local historical fare moat**, **junk filtering**, **judgement calls**, **anti-false-alarm checks**, and **bring-your-own Telegram bot alerts**.

<p align="center">
  <img src="assets/sample-rome.jpg" width="48%" alt="Sample Rome boarding-pass deal card" />
  <img src="assets/sample-dubai.jpg" width="48%" alt="Sample Dubai alt-airport deal card" />
</p>

<p align="center">
  <img src="assets/avatar.jpg" width="110" alt="Bot radar avatar" />
</p>

> Zero paid APIs. Zero subscriptions. Bring your own home airport and Telegram bot token — no credentials are included in this repository.

---

## Features

- **117 Verified Indian Airports + Aliases** (`METROS`, `DELHI`, `MUMBAI`, `GOA`, `KERALA`, `SOUTH_INDIA`, `MAJOR_INTL`, etc.)
- **Round-Trip by Default** across all commands (`--one-way` supported explicitly everywhere)
- **Home Airport → Best Cities & Countries (`deals`)** with automatic fallback if Google Explore throttles
- **Direct vs Connecting + All 4 Cabin Classes** (`economy`, `premium-economy`, `business`, `first`, or `--class all`)
- **Year-Round Scanning (up to 365 days)** with smart auto-stepping, monthly lowest summary, and `--zoom` drilldown
- **Local Historical Fare Moat (`moat`)** — every search/digest populates your own SQLite percentile dataset (`min / p20 / median / max`)
- **Junk Itinerary Filter** (`balanced` default / `strict` / `none`) — strips brutal layovers, risky short connections, self-transfers, airport changes, excessive stops, and detour marathons
- **Opinionated Judgement Calls** (`BOOK NOW` / `GOOD DEAL` / `FAIR / WATCH` / `WAIT / OVERPRICED` / `SKIP (JUNK)`) with 0–100 score & rationale
- **4-Stage Anti-False-Alarm Pipeline** — junk filter → prior-moat comparison → live re-verification (`--verify`) → positioning-cost adjustment (alt hubs) & `24h` cooldown dedup
- **Boarding-Pass Deal Cards** (`1200×600` JPEG rendered locally via SVG → `qlmanage` → `sips`, zero paid credits) with custom duotone destination poster artwork for 25+ destinations
- **Confirmed Booking Links (`book <id>`)** — holds links until confirmed during searches, and attaches exact pre-loaded Google Flights booking deep-links (with flight numbers, dates, cabin, and passengers) on daily deal cards
- **Interactive 2-Way Telegram Bot** (chat-ID-locked!) + **24×7 macOS `LaunchAgent`** scheduling (3h watchlist monitor + daily 9:00 AM year-round multi-airport digest)

---

## Quick Start

### 1. Clone & Install

```bash
git clone https://github.com/gowthamvishu2147/india-flight-tracker.git
cd india-flight-tracker

# Create an isolated Python 3.12+ environment (works with uv or python3 -m venv)
mkdir -p ~/.local/share/india-flight-tracker
python3 -m venv ~/.local/share/india-flight-tracker/venv
~/.local/share/india-flight-tracker/venv/bin/pip install -r requirements.txt

# Optional: install globally as an Antigravity Skill
mkdir -p ~/.gemini/config/skills/india-flight-tracker
cp -R SKILL.md scripts resources references ~/.gemini/config/skills/india-flight-tracker/
```

*(Boarding-pass card rendering uses macOS built-in `qlmanage` and `sips`. On Linux, swap those two calls in `scripts/deal_card.py` for `rsvg-convert` / `cairosvg` + Pillow.)*

### 2. Set Your Home Airport

```bash
PY=~/.local/share/india-flight-tracker/venv/bin/python
CLI=~/.gemini/config/skills/india-flight-tracker/scripts/flight_tracker.py

$PY $CLI config set --home BLR --alt-airports MAA,HYD,COK,BOM,DEL --nights 5 --filter balanced
$PY $CLI config show
```

### 3. Add Your Own Telegram Bot (Free, ~60 Seconds)

1. Message **`@BotFather`** on Telegram → `/newbot` → choose a name & username → copy your **`BOT_TOKEN`**.
2. Open your new bot and send **`hi`** (or tap **Start**).
3. Get your numeric **`CHAT_ID`** from **`@userinfobot`** (or `https://api.telegram.org/bot<BOT_TOKEN>/getUpdates`).
4. Save them locally (stored in `~/.local/share/india-flight-tracker/config.json` with `chmod 600`):

```bash
$PY $CLI config set --telegram-bot-token "YOUR_BOT_TOKEN" --telegram-chat-id "YOUR_CHAT_ID" --notify off
$PY $CLI alerts test
```

*(Want macOS desktop notifications too? Pass `--notify on`. Also supports Discord/Slack/n8n via `--webhook-url`.)*

### 4. Customize Your Bot Profile, Menu & Daily Deals

```bash
SD=~/.gemini/config/skills/india-flight-tracker/scripts

# Set bot display name, description, bio & interactive / command menu
$PY $SD/telegram_bot.py configure

# (Optional) Upload assets/avatar.jpg as your bot's profile photo via Telegram Bot API
# or upload it manually in @BotFather -> /setuserpic

# Start the 2-way interactive bot listener (locked strictly to your chat_id!)
$PY $SD/telegram_bot.py install

# Send a live year-round multi-airport boarding-pass deal drop right now
$PY $SD/daily_digest.py run --top 3 --send

# Schedule daily 09:00 AM boarding-pass deal cards (macOS LaunchAgent)
$PY $SD/daily_digest.py install --hour 9 --minute 0

# Schedule 24x7 watchlist checks every 3 hours (macOS LaunchAgent)
$PY $CLI daemon install --interval-minutes 180
```

---

## Common CLI Usage

```bash
# Best round-trip cities & countries from your home airport (+ net alt-airport alerts)
$PY $CLI deals --nights 5 --compare-alt

# Search specific route (round-trip default, all 4 cabins, direct vs connecting)
$PY $CLI search --to SIN --date 2027-02-15 --return 2027-02-20 --class all --stops compare

# Explicit one-way search
$PY $CLI search --from BLR --to DEL --date 2027-02-10 --one-way --stops compare

# Confirm a numbered option to get booking links
$PY $CLI book 1

# Scan cheapest dates up to 1 full year ahead
$PY $CLI scan --to BKK --days-ahead 365 --duration 6 --zoom

# Inspect your local historical fare moat
$PY $CLI moat
```

### Telegram Bot Commands

| Command | Action |
|---|---|
| `/daily` | Year-round scan across home & alt Indian hubs + boarding-pass cards + **tap-to-book picker** |
| `/links` | Re-open interactive inline buttons to pick any deal from the latest bulk batch & get its booking link |
| `/deals [region] [nights]` | Best round-trip cities & countries from your home airport |
| `/search <DEST> <DATE> [RETURN\|oneway] [CABIN]` | Live route search + junk filter + judgement call |
| `/book <id>` | Confirm last option & receive booking links |
| `/watches` · `/check` · `/addwatch` | Manage & check your 24×7 watchlist from your phone |
| `/moat [route]` · `/alerts` · `/status` | Fare moat stats, recent alerts & daemon status |

---

## Security & Disclaimers

- **Zero hardcoded credentials:** `config.json`, `*.db`, `*.log`, and generated `cards/` are all excluded via `.gitignore`.
- **Chat-ID lock:** `telegram_bot.py` ignores messages from any `chat_id` other than your configured ID.
- **Honest limitations:** Local `launchd` daemons run whenever your Mac is awake and online (auto-catching up after wake). Flight fares are fetched via the open-source [`flights`](https://github.com/punitarani/fli) library; Google Flights may intermittently rate-limit automated queries, and prices can fluctuate until ticketed. Dates >330 days out may show partial airline schedules.

## License

MIT — see [LICENSE](LICENSE).
