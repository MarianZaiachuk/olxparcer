[English](README.en.md)

# OLX Deal Sniper

Сервіс моніторингу оголошень на `olx.ua` зі збереженням історії цін у SQLite, оцінкою ринкової вартості та відкритим багатокористувацьким Telegram-ботом для роботи 24/7.

**Онлайн-демо:** [marianzaiachuk.github.io/olxparcer](https://marianzaiachuk.github.io/olxparcer/) — інтерактивна симуляція фільтрації, оцінки вигоди, симуляції зниження ціни та Telegram-карток прямо в браузері (на тестових даних).

## Можливості

- Telegram Mini App (`OLX App` у меню бота): стрічка знайдених угод з пошуком і фото, персональне обране, ринковий калькулятор по моделях та візуальні фільтри з авторизацією через HMAC-SHA256 `initData`.
- Публічний доступ у Telegram (`PUBLIC_ACCESS=true`): будь-який користувач може підключитися командою `/start`, керувати своїми фільтрами й зберігати власне обране.
- Персональні фільтри (`/filters`): вибір категорій пошуку, режим «Лише пріоритетний регіон / Уся Україна» та мінімальна знижка від ринку (`0%`, `10%`, `20%`).
- Надійна розсилка: обробка лімітів Telegram (`RetryAfter`) та автоматична деактивація користувачів, які заблокували бота.
- HTTP-запити до внутрішнього API `olx.ua/api/v1/offers/` через `curl_cffi` з ротацією TLS-профілів і випадковим джиттером інтервалу.
- Дедуплікація, трекінг знижень ціни (`price_history`) та ізольовані таблиці обраного й підписників у SQLite.
- Розрахунок медіанної ціни ринку (окремо для UAH та USD), орієнтовної ціни швидкого перепродажу та ліквідності товару.

## Швидкий старт (`uv`)

```bash
git clone https://github.com/MarianZaiachuk/olxparcer.git
cd olxparcer
uv sync
cp .env.example .env
```

Задайте `TELEGRAM_BOT_TOKEN` у `.env`, за потреби налаштуйте `config.yaml` та запустіть:

```bash
uv run python main.py --dry-run --once
uv run python main.py
```

## Постійна робота 24/7 (Railway або Docker)

Репозиторій містить `Dockerfile` і `railway.json` для деплою на Railway з підключеним persistent Volume:

1. Підключіть репозиторій до сервісу на Railway.
2. Додайте Volume із монтуванням на `/app/data`.
3. Вкажіть змінні середовища: `TELEGRAM_BOT_TOKEN`, `DATABASE_PATH=/app/data/seen_ads.db`, `PUBLIC_ACCESS=true` (і за потреби `TELEGRAM_ADMIN_CHAT_ID`).

Локально через Docker Compose:

```bash
cp .env.example .env
docker compose up -d --build
```

## Команди Telegram-бота

- `/start`, `/menu` — підписка на розсилку та інтерактивне меню
- `/filters` — персональний вибір категорій, регіону та порогу знижки
- `/favorites` — персональний список збережених угод
- `/stats <модель>` — медіанна/середня ціна ринку та рекомендована ціна викупу (напр. `/stats iphone 14`)
- `/pause`, `/resume` — призупинити або відновити доставку сповіщень
- `/status` — стан бази даних і вашої підписки

## Тести та лінтинг

```bash
uv run pytest -v
uv run ruff check .
```

## Ліцензія

[MIT](LICENSE)
