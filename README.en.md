[Українською](README.md)

# OLX Deal Sniper

`olx.ua` listing monitor with SQLite price-drop history, median market valuation, and a multi-user Telegram bot built for 24/7 operation.

**Live demo:** [marianzaiachuk.github.io/olxparcer](https://marianzaiachuk.github.io/olxparcer/) — browser-based simulation of filtering rules, price-drop alerts, market stats, and Telegram cards on sample listings.

## Features

- Built-in Telegram Mini App (`OLX App` menu button): live deals feed with search and photos, synced bookmarks, model market analytics, and visual filter controls secured by HMAC-SHA256 `initData` verification.
- Public multi-user Telegram onboarding (`PUBLIC_ACCESS=true`): any user can subscribe via `/start`, customize their own alert rules, and keep private bookmarks.
- Interactive per-user `/filters`: toggle search categories, priority-region-only vs all Ukraine, and minimum market discount threshold (`0%`, `10%`, `20%`).
- Resilient broadcasting: handles Telegram rate limits (`RetryAfter`) and automatically deactivates subscribers who blocked the bot.
- Queries `olx.ua/api/v1/offers/` via `curl_cffi` with TLS profile rotation on retries and jittered polling intervals.
- Stores seen ads, price-drop history (`price_history`), subscribers, and per-user favorites in SQLite.

## Quick Start (`uv`)

```bash
git clone https://github.com/MarianZaiachuk/olxparcer.git
cd olxparcer
uv sync
cp .env.example .env
```

Set `TELEGRAM_BOT_TOKEN` in `.env`, adjust `config.yaml`, then run:

```bash
uv run python main.py --dry-run --once
uv run python main.py
```

## 24/7 Deployment (Railway or Docker)

The repository includes `Dockerfile` and `railway.json` for persistent 24/7 hosting on Railway:

1. Connect the repository to a Railway service.
2. Mount a persistent Volume at `/app/data`.
3. Set `TELEGRAM_BOT_TOKEN`, `DATABASE_PATH=/app/data/seen_ads.db`, `PUBLIC_ACCESS=true` (and optional `TELEGRAM_ADMIN_CHAT_ID`).

Local Docker Compose:

```bash
cp .env.example .env
docker compose up -d --build
```

## Bot Commands

- `/start`, `/menu` — subscribe to notifications and open interactive menu
- `/filters` — configure per-user categories, region filter, and discount threshold
- `/favorites` — list your bookmarked deals
- `/stats <model>` — market median, price range, and recommended buy price
- `/pause`, `/resume` — pause or resume alerts for your chat
- `/status` — database metrics and subscription status

## Tests & Lint

```bash
uv run pytest -v
uv run ruff check .
```

## License

[MIT](LICENSE)
