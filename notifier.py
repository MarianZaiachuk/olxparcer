"""
Telegram notification module using aiogram with rich card formatting, multi-user broadcast, and rate-limit handling.
"""

from __future__ import annotations

import asyncio
import html
import logging
from collections.abc import Callable

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from models import Offer

logger = logging.getLogger(__name__)


class TelegramNotifier:
    def __init__(
        self,
        bot_token: str,
        chat_id: str = "",
        priority_region_name: str = "Івано-Франківськ",
    ):
        self.bot_token = bot_token.strip()
        self.chat_id = chat_id.strip()
        self.priority_region_name = priority_region_name
        self.bot: Bot | None = None

        if self.bot_token:
            self.bot = Bot(
                token=self.bot_token,
                default=DefaultBotProperties(parse_mode=ParseMode.HTML),
            )

    @property
    def is_configured(self) -> bool:
        return bool(self.bot)

    async def close(self) -> None:
        if self.bot and self.bot.session:
            await self.bot.session.close()

    def _format_price(self, price: int | None, currency: str = "UAH") -> str:
        if price is None:
            return "Не вказана"
        curr_label = "грн" if currency in ("UAH", "грн") else currency
        return f"{price:,}".replace(",", " ") + f" {curr_label}"

    def _build_caption(self, offer: Offer, target_name: str) -> str:
        safe_title = html.escape(offer.title)
        safe_city = html.escape(offer.city or "Невідомо")
        safe_region = html.escape(offer.region or "Україна")
        safe_target = html.escape(target_name)
        safe_url = html.escape(offer.url, quote=True)

        lines = []

        if offer.is_local:
            safe_priority = html.escape(self.priority_region_name.upper())
            lines.append(f"⚡ <b>[ЛОКАЛЬНО: {safe_priority} / ОБЛАСТЬ]</b>")
            lines.append("<i>(Можна забрати особисто / оглянути на місці!)</i>\n")

        if offer.is_price_drop and offer.old_price:
            drop_pct = offer.price_drop_percent or 0
            lines.append(f"📉 <b>ЦІНУ ЗНИЖЕНО НА {drop_pct}%!</b>")
            lines.append(f"💰 Було: <s>{self._format_price(offer.old_price, offer.currency)}</s>")
            lines.append(f"🔥 Стало: <b>{self._format_price(offer.price, offer.currency)}</b>")
        else:
            lines.append("🎯 <b>НОВЕ ОГОЛОШЕННЯ!</b>")
            lines.append(f"💰 Ціна: <b>{self._format_price(offer.price, offer.currency)}</b>")

        lines.append(f"\n📦 <b>{safe_title}</b>")
        lines.append(f"🏷 Категорія: <i>{safe_target}</i>")
        lines.append(f"📍 Локація: <b>{safe_city}</b> ({safe_region})")

        if offer.created_time:
            time_str = offer.created_time.replace("T", " ").split("+")[0]
            lines.append(f"🕒 Опубліковано: {time_str}")

        if offer.market_price and offer.discount_pct is not None:
            lines.append("\n━━━━━━━━━━━━━━━━━━━━")
            if offer.deal_verdict:
                lines.append(f"<b>{offer.deal_verdict}</b>")

            sign = "-" if offer.discount_pct > 0 else "+"
            if offer.model_label and offer.market_sample_count:
                safe_model = html.escape(offer.model_label)
                lines.append(
                    f"📊 Оцінка ринку ({safe_model}, {offer.market_sample_count} шт.): ~<b>{self._format_price(offer.market_price, offer.currency)}</b>"
                )
            else:
                lines.append(f"📊 Оцінка ринку: ~<b>{self._format_price(offer.market_price, offer.currency)}</b>")
            lines.append(f"📉 Різниця з ринком: <b>{sign}{abs(offer.discount_pct)}%</b>")

            if offer.resale_price:
                lines.append(f"💵 Можна продати швидко: ~<b>{self._format_price(offer.resale_price, offer.currency)}</b>")
            if offer.estimated_profit and offer.estimated_profit > 0:
                lines.append(f"💸 Орієнтовний профіт: ~<b>+{self._format_price(offer.estimated_profit, offer.currency)}</b>")
            if offer.liquidity_label:
                lines.append(f"⚡ Ліквідність: <b>{offer.liquidity_label}</b>")
            lines.append("━━━━━━━━━━━━━━━━━━━━")

        lines.append(f'\n👉 <a href="{safe_url}"><b>ВІДКРИТИ НА OLX</b></a>')

        return "\n".join(lines)

    def _build_inline_keyboard(self, offer: Offer) -> InlineKeyboardMarkup:
        """Constructs interactive buttons below the notification."""
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="👉 Відкрити на OLX", url=offer.url),
                ],
                [
                    InlineKeyboardButton(text="⭐ В обране", callback_data=f"fav:{offer.id}"),
                    InlineKeyboardButton(text="📊 Ринкова ціна", callback_data=f"stats:{offer.id}"),
                ],
            ]
        )

    async def send_deal_to_chat(self, chat_id: int | str, offer: Offer, target_name: str) -> str:
        """
        Sends an ad card to one specific Telegram chat.
        Returns 'sent', 'blocked', or 'error'.
        """
        if not self.bot:
            logger.warning("TelegramNotifier has no bot token. Skipping alert.")
            return "error"

        caption = self._build_caption(offer, target_name)
        reply_markup = self._build_inline_keyboard(offer)

        if offer.photo_url and len(caption) <= 1024:
            try:
                await self.bot.send_photo(
                    chat_id=chat_id,
                    photo=offer.photo_url,
                    caption=caption,
                    reply_markup=reply_markup,
                )
                return "sent"
            except TelegramForbiddenError:
                return "blocked"
            except TelegramRetryAfter as e:
                logger.warning(f"Telegram flood limit: sleeping {e.retry_after + 1}s")
                await asyncio.sleep(e.retry_after + 1)
                try:
                    await self.bot.send_photo(
                        chat_id=chat_id,
                        photo=offer.photo_url,
                        caption=caption,
                        reply_markup=reply_markup,
                    )
                    return "sent"
                except TelegramForbiddenError:
                    return "blocked"
                except Exception as retry_err:  # noqa: BLE001
                    logger.debug(f"Photo retry fallback ({retry_err})")
            except TelegramBadRequest as bad_req:
                msg_lower = str(bad_req).lower()
                if "chat not found" in msg_lower or "blocked" in msg_lower:
                    return "blocked"
                logger.debug(f"Photo rejected ({bad_req}), falling back to text...")
            except Exception as photo_err:  # noqa: BLE001
                logger.debug(f"Could not send photo ({photo_err}), sending text fallback...")

        try:
            await self.bot.send_message(
                chat_id=chat_id,
                text=caption,
                reply_markup=reply_markup,
                disable_web_page_preview=False,
            )
            return "sent"
        except TelegramForbiddenError:
            return "blocked"
        except TelegramRetryAfter as e:
            logger.warning(f"Telegram flood limit: sleeping {e.retry_after + 1}s")
            await asyncio.sleep(e.retry_after + 1)
            try:
                await self.bot.send_message(
                    chat_id=chat_id,
                    text=caption,
                    reply_markup=reply_markup,
                    disable_web_page_preview=False,
                )
                return "sent"
            except TelegramForbiddenError:
                return "blocked"
            except Exception as retry_err:  # noqa: BLE001
                logger.error(f"Failed message retry for chat {chat_id}: {retry_err}")
                return "error"
        except TelegramBadRequest as bad_req:
            msg_lower = str(bad_req).lower()
            if "chat not found" in msg_lower or "blocked" in msg_lower:
                return "blocked"
            logger.error(f"Bad request sending to {chat_id}: {bad_req}")
            return "error"
        except Exception as e:  # noqa: BLE001
            logger.error(f"Failed to send Telegram notification to {chat_id} for offer {offer.id}: {e}")
            return "error"

    async def broadcast_deal(
        self,
        offer: Offer,
        target_name: str,
        subscribers: list[dict],
        on_blocked: Callable[[int], object] | None = None,
    ) -> int:
        """Broadcasts an offer card to multiple active subscribers."""
        if not self.bot or not subscribers:
            return 0

        sent_count = 0
        for sub in subscribers:
            chat_id = sub["chat_id"]
            outcome = await self.send_deal_to_chat(chat_id, offer, target_name)
            if outcome == "sent":
                sent_count += 1
            elif outcome == "blocked":
                logger.info(f"Subscriber {chat_id} blocked the bot; deactivating.")
                if on_blocked is not None:
                    on_blocked(int(chat_id))
            await asyncio.sleep(0.05)

        return sent_count

    async def send_deal_notification(self, offer: Offer, target_name: str) -> bool:
        """Backward-compatible single-chat sender using default self.chat_id."""
        if not self.is_configured or not self.chat_id:
            logger.warning("TelegramNotifier is not configured with default chat_id. Skipping alert.")
            return False
        return (await self.send_deal_to_chat(self.chat_id, offer, target_name)) == "sent"

    async def send_system_message(self, text: str, chat_id: int | str | None = None) -> bool:
        """Sends a system status or startup message to explicit chat_id or default self.chat_id."""
        target = chat_id or self.chat_id
        if not self.bot or not target:
            return False
        try:
            await self.bot.send_message(chat_id=target, text=text)
            return True
        except Exception as e:  # noqa: BLE001
            logger.error(f"Failed to send system message: {e}")
            return False
