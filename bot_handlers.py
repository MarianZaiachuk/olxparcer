"""
Telegram bot handlers for public multi-user subscriptions, per-user filters, favorites, and analytics.
"""

from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    User,
    WebAppInfo,
)

from models import SearchTarget
from storage import Storage
from valuation import DealValuator, clean_title_for_stats

logger = logging.getLogger(__name__)

DISCOUNT_STEPS = (0.0, 10.0, 20.0)


def is_chat_authorized(chat_id: int | None, allowed_chat_id: str | None) -> bool:
    """Checks whether incoming chat matches configured TELEGRAM_CHAT_ID when set."""
    if not allowed_chat_id or not allowed_chat_id.strip():
        return True
    if chat_id is None:
        return False
    return str(chat_id) == allowed_chat_id.strip()


def parse_offer_id(callback_data: str | None) -> int | None:
    """Safely extracts integer offer ID from callback payload like 'fav:123'."""
    if not callback_data or ":" not in callback_data:
        return None
    _, raw_id = callback_data.split(":", maxsplit=1)
    try:
        return int(raw_id)
    except ValueError:
        return None


def _short_target_label(name: str) -> str:
    head = name.split("(", maxsplit=1)[0].split(":", maxsplit=1)[-1].strip()
    return head[:28] if len(head) > 28 else head


def _next_discount_step(current: float) -> float:
    for step in DISCOUNT_STEPS:
        if current < step:
            return step
    return 0.0


def create_bot_router(
    storage: Storage,
    valuator: DealValuator | None = None,
    allowed_chat_id: str | None = None,
    targets_count: int = 0,
    targets: list[SearchTarget] | None = None,
    admin_chat_id: str | None = None,
    priority_region_name: str = "Івано-Франківськ",
    webapp_url: str | None = None,
) -> Router:
    router = Router()
    deal_valuator = valuator or DealValuator(storage)
    target_names = [t.name for t in (targets or [])]
    effective_targets_count = targets_count or len(target_names)

    def _is_authorized(chat_id: int | None) -> bool:
        return is_chat_authorized(chat_id, allowed_chat_id)

    def _is_admin(chat_id: int) -> bool:
        return bool(admin_chat_id and str(chat_id) == admin_chat_id.strip())

    def _ensure_subscriber(chat_id: int, tg_user: User | None = None, activate_if_new: bool = True) -> dict:
        username = tg_user.username if tg_user else None
        first_name = tg_user.first_name if tg_user else None
        existing = storage.get_subscriber(chat_id)
        if existing is None:
            sub, _ = storage.upsert_subscriber(
                chat_id,
                username=username,
                first_name=first_name,
                activate=activate_if_new,
            )
            return sub
        sub, _ = storage.upsert_subscriber(
            chat_id,
            username=username,
            first_name=first_name,
            activate=False,
        )
        return sub

    def _build_main_keyboard(sub: dict) -> InlineKeyboardMarkup:
        toggle_label = "⏸ Пауза сповіщень" if sub["is_active"] else "▶️ Увімкнути сповіщення"
        rows: list[list[InlineKeyboardButton]] = []
        if webapp_url and webapp_url.strip():
            rows.append(
                [
                    InlineKeyboardButton(
                        text="📱 Відкрити Mini App",
                        web_app=WebAppInfo(url=webapp_url.strip()),
                    )
                ]
            )
        rows.extend(
            [
                [
                    InlineKeyboardButton(text="⚙️ Мої фільтри", callback_data="menu:filters"),
                    InlineKeyboardButton(text=toggle_label, callback_data="sub:toggle"),
                ],
                [
                    InlineKeyboardButton(text="⭐ Моє обране", callback_data="menu:favs"),
                    InlineKeyboardButton(text="📡 Статус", callback_data="menu:status"),
                ],
            ]
        )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def _build_home_text(sub: dict) -> str:
        state_line = "🟢 Активна" if sub["is_active"] else "⏸ На паузі"
        return (
            "🦅 <b>OLX Deal Sniper Bot</b>\n"
            "Автоматичний пошук вигідних угод на OLX 24/7 з оцінкою ринкової вартості.\n\n"
            f"🔔 Розсилка: <b>{state_line}</b>\n\n"
            "<b>Команди:</b>\n"
            "• /filters — налаштувати категорії, регіон і знижку\n"
            "• /favorites — ваші збережені оголошення\n"
            "• /stats <code>&lt;модель&gt;</code> — ринкова аналітика (напр. <code>/stats iphone 14</code>)\n"
            "• /pause / /resume — призупинити або відновити сповіщення\n"
            "• /status — статистика бази та вашого профілю"
        )

    def _build_filters_text(sub: dict) -> str:
        region_mode = f"📍 Лише {html.escape(priority_region_name)}" if sub["local_only"] else "🌐 Уся Україна"
        disc = int(sub["min_discount"])
        disc_text = "Усі пропозиції (≥ 0%)" if disc == 0 else f"Від -{disc}% нижче ринку"
        selected = sub.get("selected_targets")
        cat_count = len(target_names) if selected is None else len(selected)
        return (
            "⚙️ <b>Персональні фільтри сповіщень</b>\n\n"
            f"• Регіон: <b>{region_mode}</b>\n"
            f"• Мінімальна знижка: <b>{disc_text}</b>\n"
            f"• Активних категорій: <b>{cat_count}/{len(target_names)}</b>\n\n"
            "Натискайте кнопки нижче, щоб змінити параметри саме для вашого чату:"
        )

    def _build_filters_keyboard(sub: dict) -> InlineKeyboardMarkup:
        local_text = f"📍 Регіон: Лише {priority_region_name}" if sub["local_only"] else "🌐 Регіон: Уся Україна"
        disc = int(sub["min_discount"])
        disc_text = "🏷 Знижка: Будь-яка" if disc == 0 else f"🏷 Знижка: від -{disc}%"

        rows: list[list[InlineKeyboardButton]] = [
            [
                InlineKeyboardButton(text=local_text, callback_data="flt:local"),
                InlineKeyboardButton(text=disc_text, callback_data="flt:disc"),
            ]
        ]

        selected = sub.get("selected_targets")
        active_set = set(target_names) if selected is None else set(selected)
        pair_row: list[InlineKeyboardButton] = []
        for idx, name in enumerate(target_names):
            prefix = "✅" if name in active_set else "⬜"
            pair_row.append(
                InlineKeyboardButton(
                    text=f"{prefix} {_short_target_label(name)}",
                    callback_data=f"flt:tgt:{idx}",
                )
            )
            if len(pair_row) == 2:
                rows.append(pair_row)
                pair_row = []
        if pair_row:
            rows.append(pair_row)

        rows.append(
            [
                InlineKeyboardButton(text="🔄 Скинути все", callback_data="flt:reset"),
                InlineKeyboardButton(text="⬅️ Меню", callback_data="menu:home"),
            ]
        )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def _build_favorites_text(chat_id: int) -> str:
        favs = storage.get_favorites(limit=25, chat_id=chat_id)
        if not favs:
            return (
                "⭐ <b>Ваш список обраного порожній.</b>\n\n"
                "Натискайте кнопку <b>[⭐ В обране]</b> під сповіщеннями, щоб зберігати угоди сюди."
            )
        lines = [f"⭐ <b>Ваші збережені пропозиції ({len(favs)}):</b>\n"]
        for idx, item in enumerate(favs, 1):
            title = html.escape(item["title"])
            price_str = (
                f"{item['price']:,}".replace(",", " ") + " грн"
                if item.get("price")
                else "Ціна не вказана"
            )
            city = html.escape(item.get("city") or "Невідомо")
            url = html.escape(item["url"], quote=True)
            lines.append(f"{idx}. <b>{title}</b>")
            lines.append(f"   💰 Ціна: <b>{price_str}</b> | 📍 {city}")
            lines.append(f'   🔗 <a href="{url}">Відкрити на OLX</a>\n')
        return "\n".join(lines)

    def _build_status_text(chat_id: int, sub: dict) -> str:
        stats = storage.get_stats(chat_id=chat_id)
        delivery = "🟢 Активна" if sub["is_active"] else "⏸ На паузі"
        lines = [
            "📡 <b>Статус монітора OLX</b>",
            f"🔔 Ваша розсилка: <b>{delivery}</b>",
            f"🎯 Активних пошуків: <b>{effective_targets_count}</b>",
            f"📦 Оголошень у базі: <b>{stats['total_offers']}</b>",
            f"📉 Знижень ціни: <b>{stats['total_price_drops']}</b>",
            f"⭐ Ваше обране: <b>{stats['user_favorites']}</b>",
        ]
        if _is_admin(chat_id):
            lines.append(
                f"👥 Підписників (активні/всього): <b>{stats['active_subscribers']}/{stats['total_subscribers']}</b>"
            )
        return "\n".join(lines)

    @router.message(Command("start", "menu", "help"))
    async def cmd_start(message: Message) -> None:
        if not _is_authorized(message.chat.id):
            return
        sub, _ = storage.upsert_subscriber(
            message.chat.id,
            username=message.from_user.username if message.from_user else None,
            first_name=message.from_user.first_name if message.from_user else None,
            activate=True,
        )
        await message.answer(_build_home_text(sub), reply_markup=_build_main_keyboard(sub))

    @router.message(Command("pause"))
    async def cmd_pause(message: Message) -> None:
        if not _is_authorized(message.chat.id):
            return
        _ensure_subscriber(message.chat.id, message.from_user)
        storage.set_subscriber_active(message.chat.id, False)
        sub = storage.get_subscriber(message.chat.id)
        await message.answer(
            "⏸ <b>Сповіщення призупинено.</b>\nНатисніть кнопку нижче або виконайте /resume, щоб увімкнути знову.",
            reply_markup=_build_main_keyboard(sub),
        )

    @router.message(Command("resume"))
    async def cmd_resume(message: Message) -> None:
        if not _is_authorized(message.chat.id):
            return
        sub, _ = storage.upsert_subscriber(
            message.chat.id,
            username=message.from_user.username if message.from_user else None,
            first_name=message.from_user.first_name if message.from_user else None,
            activate=True,
        )
        await message.answer(
            "▶️ <b>Сповіщення відновлено!</b> Ви знову отримуватимете нові угоди.",
            reply_markup=_build_main_keyboard(sub),
        )

    @router.message(Command("filters"))
    async def cmd_filters(message: Message) -> None:
        if not _is_authorized(message.chat.id):
            return
        sub = _ensure_subscriber(message.chat.id, message.from_user)
        await message.answer(_build_filters_text(sub), reply_markup=_build_filters_keyboard(sub))

    @router.message(Command("status"))
    async def cmd_status(message: Message) -> None:
        if not _is_authorized(message.chat.id):
            return
        sub = _ensure_subscriber(message.chat.id, message.from_user)
        await message.answer(_build_status_text(message.chat.id, sub), reply_markup=_build_main_keyboard(sub))

    @router.message(Command("favorites", "fav"))
    async def cmd_favorites(message: Message) -> None:
        if not _is_authorized(message.chat.id):
            return
        _ensure_subscriber(message.chat.id, message.from_user)
        await message.answer(_build_favorites_text(message.chat.id), disable_web_page_preview=True)

    @router.message(Command("stats"))
    async def cmd_stats(message: Message) -> None:
        if not _is_authorized(message.chat.id):
            return
        _ensure_subscriber(message.chat.id, message.from_user)
        args = message.text.split(maxsplit=1) if message.text else []
        if len(args) < 2 or not args[1].strip():
            await message.answer(
                "📊 <b>Будь ласка, вкажіть назву товару.</b>\n"
                "Приклад: <code>/stats iphone 13 pro</code> або <code>/stats ps5</code>"
            )
            return

        query = args[1].strip()
        stats = storage.get_market_statistics(query)

        if not stats:
            await message.answer(
                f"📊 Недостатньо даних у базі для розрахунку ринкової ціни за запитом <b>'{html.escape(query)}'</b>.\n\n"
                "💡 <i>Бот безперервно збирає оголошення. Зачекайте кілька годин моніторингу або спробуйте більш загальний запит.</i>"
            )
            return

        _, liquidity_label = deal_valuator.estimate_liquidity(query)
        report = format_market_report(stats, liquidity_label=liquidity_label)
        await message.answer(report)

    @router.callback_query(F.data == "menu:home")
    async def cb_menu_home(callback: CallbackQuery) -> None:
        chat_id = callback.message.chat.id if callback.message else callback.from_user.id
        if not _is_authorized(chat_id):
            await callback.answer("⛔ Недостатньо прав.", show_alert=True)
            return
        sub = _ensure_subscriber(chat_id, callback.from_user)
        await callback.answer()
        if callback.message:
            await callback.message.edit_text(_build_home_text(sub), reply_markup=_build_main_keyboard(sub))

    @router.callback_query(F.data == "menu:filters")
    async def cb_menu_filters(callback: CallbackQuery) -> None:
        chat_id = callback.message.chat.id if callback.message else callback.from_user.id
        if not _is_authorized(chat_id):
            await callback.answer("⛔ Недостатньо прав.", show_alert=True)
            return
        sub = _ensure_subscriber(chat_id, callback.from_user)
        await callback.answer()
        if callback.message:
            await callback.message.edit_text(_build_filters_text(sub), reply_markup=_build_filters_keyboard(sub))

    @router.callback_query(F.data == "menu:status")
    async def cb_menu_status(callback: CallbackQuery) -> None:
        chat_id = callback.message.chat.id if callback.message else callback.from_user.id
        if not _is_authorized(chat_id):
            await callback.answer("⛔ Недостатньо прав.", show_alert=True)
            return
        sub = _ensure_subscriber(chat_id, callback.from_user)
        await callback.answer()
        if callback.message:
            await callback.message.edit_text(
                _build_status_text(chat_id, sub),
                reply_markup=_build_main_keyboard(sub),
            )

    @router.callback_query(F.data == "menu:favs")
    async def cb_menu_favs(callback: CallbackQuery) -> None:
        chat_id = callback.message.chat.id if callback.message else callback.from_user.id
        if not _is_authorized(chat_id):
            await callback.answer("⛔ Недостатньо прав.", show_alert=True)
            return
        sub = _ensure_subscriber(chat_id, callback.from_user)
        await callback.answer()
        if callback.message:
            await callback.message.edit_text(
                _build_favorites_text(chat_id),
                reply_markup=_build_main_keyboard(sub),
                disable_web_page_preview=True,
            )

    @router.callback_query(F.data == "sub:toggle")
    async def cb_sub_toggle(callback: CallbackQuery) -> None:
        chat_id = callback.message.chat.id if callback.message else callback.from_user.id
        if not _is_authorized(chat_id):
            await callback.answer("⛔ Недостатньо прав.", show_alert=True)
            return
        sub = _ensure_subscriber(chat_id, callback.from_user)
        next_active = not sub["is_active"]
        storage.set_subscriber_active(chat_id, next_active)
        sub = storage.get_subscriber(chat_id)
        await callback.answer("▶️ Розсилку увімкнено" if next_active else "⏸ Розсилку призупинено")
        if callback.message and sub:
            await callback.message.edit_text(_build_home_text(sub), reply_markup=_build_main_keyboard(sub))

    @router.callback_query(F.data == "flt:local")
    async def cb_flt_local(callback: CallbackQuery) -> None:
        chat_id = callback.message.chat.id if callback.message else callback.from_user.id
        if not _is_authorized(chat_id):
            await callback.answer("⛔ Недостатньо прав.", show_alert=True)
            return
        _ensure_subscriber(chat_id, callback.from_user)
        is_local = storage.toggle_subscriber_local_only(chat_id)
        sub = storage.get_subscriber(chat_id)
        await callback.answer(f"📍 Лише {priority_region_name}" if is_local else "🌐 Уся Україна")
        if callback.message and sub:
            await callback.message.edit_text(_build_filters_text(sub), reply_markup=_build_filters_keyboard(sub))

    @router.callback_query(F.data == "flt:disc")
    async def cb_flt_disc(callback: CallbackQuery) -> None:
        chat_id = callback.message.chat.id if callback.message else callback.from_user.id
        if not _is_authorized(chat_id):
            await callback.answer("⛔ Недостатньо прав.", show_alert=True)
            return
        sub = _ensure_subscriber(chat_id, callback.from_user)
        next_disc = _next_discount_step(sub["min_discount"])
        storage.set_subscriber_min_discount(chat_id, next_disc)
        sub = storage.get_subscriber(chat_id)
        await callback.answer("🏷 Будь-яка ціна" if next_disc == 0 else f"🏷 Знижка від -{int(next_disc)}%")
        if callback.message and sub:
            await callback.message.edit_text(_build_filters_text(sub), reply_markup=_build_filters_keyboard(sub))

    @router.callback_query(F.data.startswith("flt:tgt:"))
    async def cb_flt_target(callback: CallbackQuery) -> None:
        chat_id = callback.message.chat.id if callback.message else callback.from_user.id
        if not _is_authorized(chat_id):
            await callback.answer("⛔ Недостатньо прав.", show_alert=True)
            return
        _ensure_subscriber(chat_id, callback.from_user)
        try:
            idx = int(callback.data.split(":")[-1])
        except (ValueError, AttributeError):
            await callback.answer("⚠️ Некоректна категорія.")
            return
        if idx < 0 or idx >= len(target_names):
            await callback.answer("⚠️ Категорію не знайдено.")
            return
        storage.toggle_subscriber_target(chat_id, target_names[idx], target_names)
        sub = storage.get_subscriber(chat_id)
        await callback.answer()
        if callback.message and sub:
            await callback.message.edit_text(_build_filters_text(sub), reply_markup=_build_filters_keyboard(sub))

    @router.callback_query(F.data == "flt:reset")
    async def cb_flt_reset(callback: CallbackQuery) -> None:
        chat_id = callback.message.chat.id if callback.message else callback.from_user.id
        if not _is_authorized(chat_id):
            await callback.answer("⛔ Недостатньо прав.", show_alert=True)
            return
        _ensure_subscriber(chat_id, callback.from_user)
        storage.reset_subscriber_targets(chat_id)
        sub = storage.get_subscriber(chat_id)
        await callback.answer("🔄 Фільтри скинуто")
        if callback.message and sub:
            await callback.message.edit_text(_build_filters_text(sub), reply_markup=_build_filters_keyboard(sub))

    @router.callback_query(F.data.startswith("fav:"))
    async def cb_add_favorite(callback: CallbackQuery) -> None:
        chat_id = callback.message.chat.id if callback.message else callback.from_user.id
        if not _is_authorized(chat_id):
            await callback.answer("⛔ Недостатньо прав.", show_alert=True)
            return
        _ensure_subscriber(chat_id, callback.from_user)

        offer_id = parse_offer_id(callback.data)
        if offer_id is None:
            await callback.answer("⚠️ Некоректний ID оголошення.", show_alert=False)
            return

        success, msg = storage.add_favorite(offer_id, chat_id=chat_id)

        if success:
            await callback.answer("⭐ Товар додано в Обране!", show_alert=False)
            if callback.message and callback.message.reply_markup:
                new_keyboard = []
                for row in callback.message.reply_markup.inline_keyboard:
                    new_row = []
                    for btn in row:
                        if btn.callback_data == f"fav:{offer_id}":
                            new_row.append(
                                InlineKeyboardButton(
                                    text="✅ В обраному", callback_data=f"unfav:{offer_id}"
                                )
                            )
                        else:
                            new_row.append(btn)
                    new_keyboard.append(new_row)
                try:
                    await callback.message.edit_reply_markup(
                        reply_markup=InlineKeyboardMarkup(inline_keyboard=new_keyboard)
                    )
                except Exception as edit_err:  # noqa: BLE001
                    logger.debug(f"Could not update button: {edit_err}")
        else:
            await callback.answer(msg, show_alert=False)

    @router.callback_query(F.data.startswith("unfav:"))
    async def cb_remove_favorite(callback: CallbackQuery) -> None:
        chat_id = callback.message.chat.id if callback.message else callback.from_user.id
        if not _is_authorized(chat_id):
            await callback.answer("⛔ Недостатньо прав.", show_alert=True)
            return

        offer_id = parse_offer_id(callback.data)
        if offer_id is None:
            await callback.answer("⚠️ Некоректний ID оголошення.", show_alert=False)
            return

        storage.remove_favorite(offer_id, chat_id=chat_id)
        await callback.answer("❌ Видалено з Обраного", show_alert=False)

        if callback.message and callback.message.reply_markup:
            new_keyboard = []
            for row in callback.message.reply_markup.inline_keyboard:
                new_row = []
                for btn in row:
                    if btn.callback_data == f"unfav:{offer_id}":
                        new_row.append(
                            InlineKeyboardButton(text="⭐ В обране", callback_data=f"fav:{offer_id}")
                        )
                    else:
                        new_row.append(btn)
                new_keyboard.append(new_row)
            try:
                await callback.message.edit_reply_markup(
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=new_keyboard)
                )
            except Exception as edit_err:  # noqa: BLE001
                logger.debug(f"Could not restore button: {edit_err}")

    @router.callback_query(F.data.startswith("stats:"))
    async def cb_show_stats(callback: CallbackQuery) -> None:
        chat_id = callback.message.chat.id if callback.message else callback.from_user.id
        if not _is_authorized(chat_id):
            await callback.answer("⛔ Недостатньо прав.", show_alert=True)
            return

        offer_id = parse_offer_id(callback.data)
        if offer_id is None:
            await callback.answer("⚠️ Некоректний ID оголошення.", show_alert=True)
            return

        offer = storage.get_offer_by_id(offer_id)
        if not offer:
            await callback.answer("⚠️ Оголошення не знайдено в базі.", show_alert=True)
            return

        query = clean_title_for_stats(offer["title"])
        stats = storage.get_market_statistics(query, currency=offer.get("currency"))

        if not stats or stats["sample_count"] < 2:
            await callback.answer(
                f"📊 Замало даних у базі для точної оцінки '{query}'. Бот продовжує збирати статистику.",
                show_alert=True,
            )
            return

        await callback.answer()
        _, liquidity_label = deal_valuator.estimate_liquidity(offer["title"])
        report = format_market_report(stats, liquidity_label=liquidity_label)
        if callback.message:
            await callback.message.reply(report)

    return router


def format_market_report(stats: dict, liquidity_label: str = "Висока ⚡ (1-3 дні)") -> str:
    query_safe = html.escape(stats["query"])
    min_p = f"{stats['min_price']:,}".replace(",", " ")
    max_p = f"{stats['max_price']:,}".replace(",", " ")
    avg_p = f"{stats['avg_price']:,}".replace(",", " ")
    med_p = f"{stats['median_price']:,}".replace(",", " ")
    quick_p = f"{round(stats['median_price'] * 0.94):,}".replace(",", " ")
    buy_p = f"{stats['target_buy_price']:,}".replace(",", " ")
    margin_p = f"{stats['estimated_margin']:,}".replace(",", " ")

    return (
        f"📊 <b>РИНКОВА АНАЛІТИКА:</b> <code>{query_safe}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📦 Проаналізовано пропозицій: <b>{stats['sample_count']}</b>\n"
        f"💰 Середня ціна ринку: <b>{avg_p} грн</b>\n"
        f"📈 Медіанна ринкова ціна: <b>{med_p} грн</b>\n"
        f"📉 Діапазон цін: від <b>{min_p}</b> до <b>{max_p} грн</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💵 <b>Швидкий перепродаж (1-3 дні):</b> ~<b>{quick_p} грн</b>\n"
        f"🎯 <b>Рекомендована ціна викупу:</b> до <b>{buy_p} грн</b>\n"
        f"💸 <b>Орієнтовний чистий профіт:</b> ~<b>{margin_p} грн</b> (~18-20%)\n"
        f"⚡ <b>Ліквідність:</b> {liquidity_label}\n"
    )
