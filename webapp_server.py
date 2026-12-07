"""
HTTP server and API endpoints for the OLX Deal Sniper Telegram Mini App.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web

from bot_handlers import is_chat_authorized
from config import AppConfig
from models import Offer
from regions import UKRAINE_REGIONS
from storage import Storage
from valuation import DealValuator, format_model_label

logger = logging.getLogger(__name__)

WEBAPP_DIR = Path(__file__).resolve().parent / "webapp"
STATIC_FILES = {"styles.css": "text/css; charset=utf-8", "app.js": "application/javascript; charset=utf-8"}


def validate_telegram_init_data(
    init_data: str | None,
    bot_token: str,
    max_age_seconds: int = 86400,
) -> dict | None:
    """
    Validates Telegram WebApp initData using official HMAC-SHA256 verification.
    Returns parsed auth context with 'user' and 'chat_id', or None if invalid/expired.
    """
    if not init_data or not bot_token or not bot_token.strip():
        return None

    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", None)
    if not received_hash:
        return None

    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        return None

    now = int(time.time())
    if auth_date <= 0 or (now - auth_date) > max_age_seconds or (auth_date - now) > 300:
        return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.strip().encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(
        secret_key,
        data_check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash):
        return None

    raw_user = pairs.get("user")
    if not raw_user:
        return None
    try:
        user_obj = json.loads(raw_user)
        chat_id = int(user_obj["id"])
    except (ValueError, KeyError, TypeError):
        return None

    return {"user": user_obj, "chat_id": chat_id, "auth_date": auth_date}


def _enrich_offer_row(row: dict, valuator: DealValuator, favorite_ids: set[int]) -> dict:
    old_price = row.get("old_price")
    is_price_drop = bool(
        old_price is not None and row.get("price") is not None and int(row["price"]) < int(old_price)
    )
    offer = Offer(
        id=int(row["id"]),
        title=row["title"],
        url=row["url"] or "",
        price=row.get("price"),
        currency=row.get("currency") or "UAH",
        city=row.get("city") or "Невідомо",
        region=row.get("region") or "Україна",
        photo_url=row.get("photo_url"),
        is_local=bool(row.get("is_local")),
        is_price_drop=is_price_drop,
        old_price=old_price if is_price_drop else None,
    )
    valuator.evaluate(offer)
    return {
        "id": offer.id,
        "title": offer.title,
        "price": offer.price,
        "currency": offer.currency,
        "url": offer.url,
        "city": offer.city,
        "region": offer.region,
        "photo_url": offer.photo_url,
        "target_name": row.get("target_name"),
        "is_local": offer.is_local,
        "is_price_drop": offer.is_price_drop,
        "old_price": offer.old_price,
        "price_drop_percent": offer.price_drop_percent,
        "model_key": offer.model_key,
        "model_label": offer.model_label,
        "market_sample_count": offer.market_sample_count,
        "market_price": offer.market_price,
        "discount_pct": offer.discount_pct,
        "resale_price": offer.resale_price,
        "estimated_profit": offer.estimated_profit,
        "liquidity_label": offer.liquidity_label,
        "deal_verdict": offer.deal_verdict,
        "created_time": row.get("created_time"),
        "first_seen_at": row.get("first_seen_at"),
        "last_seen_at": row.get("last_seen_at"),
        "is_favorite": offer.id in favorite_ids,
    }


def create_webapp(
    storage: Storage,
    valuator: DealValuator,
    config: AppConfig,
) -> web.Application:
    """Creates the aiohttp application powering the Telegram Mini App."""
    app = web.Application()
    target_names = [t.name for t in config.searches]
    allowed_chat_id = None if config.telegram.public_access else config.telegram.chat_id

    def _authenticate(request: web.Request) -> dict | None:
        raw_init = request.headers.get("X-Telegram-Init-Data") or request.query.get("initData")
        auth = validate_telegram_init_data(raw_init, config.telegram.bot_token)
        if auth is None:
            return None
        if not is_chat_authorized(auth["chat_id"], allowed_chat_id):
            return None
        return auth

    def _ensure_user(auth: dict) -> dict:
        chat_id = auth["chat_id"]
        tg_user = auth["user"]
        existing = storage.get_subscriber(chat_id)
        sub, _ = storage.upsert_subscriber(
            chat_id,
            username=tg_user.get("username"),
            first_name=tg_user.get("first_name"),
            activate=(existing is None),
        )
        return sub

    async def handle_health(_request: web.Request) -> web.Response:
        stats = storage.get_stats()
        return web.json_response(
            {
                "status": "ok",
                "offers": stats["total_offers"],
                "active_subscribers": stats["active_subscribers"],
            }
        )

    async def handle_index(_request: web.Request) -> web.Response:
        index_path = WEBAPP_DIR / "index.html"
        if not index_path.exists():
            raise web.HTTPNotFound(text="Mini App frontend not found")
        return web.Response(
            text=index_path.read_text(encoding="utf-8"),
            content_type="text/html",
            charset="utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    async def handle_static(request: web.Request) -> web.Response:
        filename = request.match_info.get("filename", "")
        if filename not in STATIC_FILES:
            raise web.HTTPNotFound()
        file_path = WEBAPP_DIR / filename
        if not file_path.exists():
            raise web.HTTPNotFound()
        return web.Response(
            text=file_path.read_text(encoding="utf-8"),
            headers={
                "Content-Type": STATIC_FILES[filename],
                "Cache-Control": "no-cache",
            },
        )

    async def handle_bootstrap(request: web.Request) -> web.Response:
        raw_init = request.headers.get("X-Telegram-Init-Data", "").strip()
        auth = _authenticate(request) if raw_init else None
        if raw_init and auth is None:
            return web.json_response({"detail": "Invalid or unauthorized Telegram session"}, status=401)

        if auth is not None:
            chat_id = auth["chat_id"]
            sub = _ensure_user(auth)
            fav_ids = [item["offer_id"] for item in storage.get_favorites(limit=200, chat_id=chat_id)]
            stats = storage.get_stats(chat_id=chat_id)
            return web.json_response(
                {
                    "authenticated": True,
                    "preview_mode": False,
                    "user": auth["user"],
                    "subscriber": sub,
                    "targets": target_names,
                    "regions": UKRAINE_REGIONS,
                    "priority_region": config.regions.priority_region_name,
                    "stats": stats,
                    "favorite_ids": fav_ids,
                }
            )

        stats = storage.get_stats()
        return web.json_response(
            {
                "authenticated": False,
                "preview_mode": True,
                "user": None,
                "subscriber": None,
                "targets": target_names,
                "regions": UKRAINE_REGIONS,
                "priority_region": config.regions.priority_region_name,
                "stats": stats,
                "favorite_ids": [],
            }
        )

    async def handle_deals(request: web.Request) -> web.Response:
        auth = _authenticate(request)
        fav_ids: set[int] = set()
        if auth is not None:
            fav_ids = {
                int(item["offer_id"])
                for item in storage.get_favorites(limit=200, chat_id=auth["chat_id"])
            }

        query = request.query.get("q", "").strip() or None
        target = request.query.get("target", "").strip() or None
        region = request.query.get("region", "").strip() or None
        local_only = request.query.get("local_only", "").lower() in {"1", "true", "yes"}
        sort = request.query.get("sort", "newest").strip().lower()
        if sort not in {"best", "newest", "drops", "cheapest"}:
            sort = "newest"

        try:
            limit = max(1, min(int(request.query.get("limit", "40")), 100))
        except ValueError:
            limit = 40

        if sort == "best":
            rows = storage.get_recent_offers(
                limit=250,
                query=query,
                target_name=target,
                local_only=local_only,
                region_filter=region,
                sort="newest",
            )
            enriched = [_enrich_offer_row(row, valuator, fav_ids) for row in rows]
            discounted = [d for d in enriched if d["discount_pct"] is not None and d["discount_pct"] > 0]
            discounted.sort(
                key=lambda d: (d["discount_pct"] or 0.0, d["estimated_profit"] or 0),
                reverse=True,
            )
            deals = discounted[:limit]
        else:
            rows = storage.get_recent_offers(
                limit=limit,
                query=query,
                target_name=target,
                local_only=local_only,
                region_filter=region,
                sort=sort,
            )
            deals = [_enrich_offer_row(row, valuator, fav_ids) for row in rows]

        return web.json_response({"deals": deals, "count": len(deals), "sort": sort})

    async def handle_get_favorites(request: web.Request) -> web.Response:
        auth = _authenticate(request)
        if auth is None:
            return web.json_response({"detail": "Telegram authentication required"}, status=401)
        favs = storage.get_favorites(limit=50, chat_id=auth["chat_id"])
        return web.json_response({"favorites": favs})

    async def handle_add_favorite(request: web.Request) -> web.Response:
        auth = _authenticate(request)
        if auth is None:
            return web.json_response({"detail": "Telegram authentication required"}, status=401)
        _ensure_user(auth)
        try:
            offer_id = int(request.match_info["offer_id"])
        except (ValueError, KeyError):
            return web.json_response({"detail": "Invalid offer_id"}, status=400)

        ok, msg = storage.add_favorite(offer_id, chat_id=auth["chat_id"])
        status_code = 200 if ok or "вже є" in msg else 404
        return web.json_response({"ok": ok, "message": msg}, status=status_code)

    async def handle_remove_favorite(request: web.Request) -> web.Response:
        auth = _authenticate(request)
        if auth is None:
            return web.json_response({"detail": "Telegram authentication required"}, status=401)
        try:
            offer_id = int(request.match_info["offer_id"])
        except (ValueError, KeyError):
            return web.json_response({"detail": "Invalid offer_id"}, status=400)

        removed = storage.remove_favorite(offer_id, chat_id=auth["chat_id"])
        return web.json_response({"ok": True, "removed": removed})

    async def handle_stats(request: web.Request) -> web.Response:
        query = request.query.get("q", "").strip()
        if len(query) < 2:
            return web.json_response({"detail": "Query must be at least 2 characters"}, status=400)

        currency = request.query.get("currency", "UAH")
        stats = storage.get_market_statistics(query, currency=currency)
        if not stats:
            return web.json_response({"found": False, "query": query, "stats": None})

        _, liquidity_label = valuator.estimate_liquidity(query)
        stats["quick_resale_price"] = round(stats["median_price"] * 0.94)
        stats["liquidity_label"] = liquidity_label
        if stats.get("model_key"):
            stats["model_label"] = format_model_label(stats["model_key"])
        return web.json_response({"found": True, "query": query, "stats": stats})

    async def handle_update_preferences(request: web.Request) -> web.Response:
        auth = _authenticate(request)
        if auth is None:
            return web.json_response({"detail": "Telegram authentication required"}, status=401)
        _ensure_user(auth)

        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"detail": "Invalid JSON body"}, status=400)

        reset = bool(payload.get("reset", False))
        selected_targets = payload.get("selected_targets")
        reset_targets = reset
        normalized_targets: list[str] | None = None

        if not reset and selected_targets is not None:
            if not isinstance(selected_targets, list):
                return web.json_response({"detail": "selected_targets must be a list"}, status=400)
            valid_set = set(target_names)
            normalized_targets = [t for t in target_names if t in selected_targets and t in valid_set]
            if set(normalized_targets) == valid_set:
                reset_targets = True
                normalized_targets = None

        region_filter: str | None = None
        clear_region = reset
        if not reset and "region_filter" in payload:
            raw_region = payload.get("region_filter")
            if raw_region is None or str(raw_region).strip() == "":
                clear_region = True
            else:
                candidate = str(raw_region).strip()
                if candidate not in UKRAINE_REGIONS:
                    return web.json_response({"detail": "Unsupported region_filter"}, status=400)
                region_filter = candidate

        is_active = payload.get("is_active")
        local_only = False if reset else payload.get("local_only")
        min_discount = 0.0 if reset else payload.get("min_discount")

        updated = storage.update_subscriber_preferences(
            auth["chat_id"],
            is_active=(bool(is_active) if is_active is not None else None),
            local_only=(bool(local_only) if local_only is not None else None),
            region_filter=region_filter,
            clear_region=clear_region,
            min_discount=(float(min_discount) if min_discount is not None else None),
            selected_targets=normalized_targets,
            reset_targets=reset_targets,
        )
        return web.json_response({"ok": True, "subscriber": updated})

    app.router.add_get("/health", handle_health)
    app.router.add_get("/", handle_index)
    app.router.add_get("/static/{filename}", handle_static)
    app.router.add_get("/api/bootstrap", handle_bootstrap)
    app.router.add_get("/api/deals", handle_deals)
    app.router.add_get("/api/favorites", handle_get_favorites)
    app.router.add_post("/api/favorites/{offer_id}", handle_add_favorite)
    app.router.add_delete("/api/favorites/{offer_id}", handle_remove_favorite)
    app.router.add_get("/api/stats", handle_stats)
    app.router.add_put("/api/preferences", handle_update_preferences)
    return app


async def start_webapp_server(
    app: web.Application,
    host: str = "0.0.0.0",
    port: int = 8080,
) -> web.AppRunner:
    """Starts the aiohttp Mini App web server cleanly in the active event loop."""
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host=host, port=port)
    await site.start()
    logger.info(f"📱 Telegram Mini App server listening on http://{host}:{port}")
    return runner
