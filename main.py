"""
Main orchestrator for OLX Deal Sniper with public multi-user Telegram bot support.
"""

import argparse
import asyncio
import logging
import os
import random
import signal
import sys
from datetime import datetime

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

from aiogram import Dispatcher
from aiogram.types import BotCommand, MenuButtonWebApp, WebAppInfo

from bot_handlers import create_bot_router
from config import AppConfig, load_config
from filter import DealFilter
from notifier import TelegramNotifier
from scraper import OLXScraper
from storage import Storage
from valuation import DealValuator
from webapp_server import create_webapp, start_webapp_server

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("OLXSniper")


class DealSniper:
    def __init__(self, config: AppConfig, dry_run: bool = False, proxy: str | None = None):
        self.config = config
        self.dry_run = dry_run
        self.storage = Storage(config.database.path)
        self.deal_filter = DealFilter(
            global_stop_words=config.global_stop_words,
            priority_region_id=config.regions.priority_region_id,
            priority_region_name=config.regions.priority_region_name,
            priority_cities=config.regions.priority_cities,
        )
        self.scraper = OLXScraper(proxy=proxy)
        self.valuator = DealValuator(self.storage)
        self.notifier = TelegramNotifier(
            bot_token=config.telegram.bot_token,
            chat_id=config.telegram.chat_id,
            priority_region_name=config.regions.priority_region_name,
        )
        self.admin_chat_id = (config.telegram.admin_chat_id or config.telegram.chat_id).strip()
        self.is_running = True
        self.stop_event = asyncio.Event()
        self._cleaned_up = False

        self.dp: Dispatcher | None = None
        self.bot_task: asyncio.Task | None = None
        self.webapp_runner = None

        if self.notifier.is_configured and self.notifier.bot and not self.dry_run:
            allowed_chat_id = None if config.telegram.public_access else config.telegram.chat_id
            self.dp = Dispatcher()
            self.dp.include_router(
                create_bot_router(
                    self.storage,
                    valuator=self.valuator,
                    allowed_chat_id=allowed_chat_id,
                    targets_count=len(config.searches),
                    targets=config.searches,
                    admin_chat_id=self.admin_chat_id,
                    priority_region_name=config.regions.priority_region_name,
                    webapp_url=config.telegram.webapp_url,
                )
            )

    async def initialize(self) -> None:
        """Verifies database, registers default chat, sets bot commands, and starts polling."""
        default_chat = self.config.telegram.chat_id.strip()
        if default_chat:
            try:
                self.storage.upsert_subscriber(int(default_chat), activate=True)
            except ValueError:
                logger.warning(f"TELEGRAM_CHAT_ID не є числовим ID: {default_chat!r}")

        stats = self.storage.get_stats()
        logger.info(
            f"База даних ({self.config.database.path}): {stats['total_offers']} оголошень, "
            f"{stats['total_price_drops']} знижень цін, "
            f"{stats['active_subscribers']}/{stats['total_subscribers']} активних підписників."
        )

        if not self.dry_run:
            webapp = create_webapp(self.storage, self.valuator, self.config)
            self.webapp_runner = await start_webapp_server(
                webapp,
                port=self.config.telegram.webapp_port,
            )

        if not self.dry_run and self.notifier.is_configured and self.notifier.bot:
            try:
                await self.notifier.bot.set_my_commands(
                    [
                        BotCommand(command="start", description="Головне меню та підписка"),
                        BotCommand(command="top", description="Топ вигідних пропозицій зараз"),
                        BotCommand(command="latest", description="Найновіші додані оголошення"),
                        BotCommand(command="drops", description="Зниження цін"),
                        BotCommand(command="filters", description="Вибрати область, категорії й знижку"),
                        BotCommand(command="favorites", description="Мої збережені оголошення"),
                        BotCommand(command="stats", description="Ринкова ціна по моделі"),
                        BotCommand(command="status", description="Стан бази та моєї підписки"),
                        BotCommand(command="pause", description="Призупинити сповіщення"),
                        BotCommand(command="resume", description="Увімкнути сповіщення знову"),
                        BotCommand(command="help", description="Довідка по командах"),
                    ]
                )
                if self.config.telegram.webapp_url:
                    await self.notifier.bot.set_chat_menu_button(
                        menu_button=MenuButtonWebApp(
                            text="OLX App",
                            web_app=WebAppInfo(url=self.config.telegram.webapp_url),
                        )
                    )
            except Exception as cmd_err:  # noqa: BLE001
                logger.warning(f"Не вдалося оновити меню команд Telegram: {cmd_err}")

            if self.dp:
                logger.info("🤖 Запуск публічного Telegram-бота (polling)...")
                self.bot_task = asyncio.create_task(
                    self.dp.start_polling(self.notifier.bot, handle_signals=False)
                )

            if self.admin_chat_id:
                targets_count = len(self.config.searches)
                access_label = "Відкритий (/start)" if self.config.telegram.public_access else "Приватний"
                await self.notifier.send_system_message(
                    f"🚀 <b>OLX Deal Sniper запущено!</b>\n"
                    f"🎯 Активних пошуків: <b>{targets_count}</b>\n"
                    f"👥 Режим доступу: <b>{access_label}</b> ({stats['active_subscribers']} активних)\n"
                    f"⏱ Інтервал опитування: <b>{self.config.monitoring.check_interval_seconds}s (±{self.config.monitoring.jitter_seconds}s)</b>\n"
                    f"📍 Пріоритетний регіон: <b>{self.config.regions.priority_region_name}</b>",
                    chat_id=self.admin_chat_id,
                )

    async def check_target(self, target, is_first_run: bool) -> int:
        """
        Polls a single search target, applies filters, updates DB, and broadcasts alerts to matching subscribers.
        Returns total messages sent across subscribers.
        """
        logger.info(f"🔎 Перевірка категорії: '{target.name}'...")
        offers = await self.scraper.fetch_offers(
            target=target,
            limit=self.config.monitoring.offers_limit,
        )

        notifications_sent = 0

        for offer in offers:
            passes, reason = self.deal_filter.evaluate(offer, target)
            if not passes:
                logger.debug(f"Пропуск ID {offer.id} ('{offer.title}'): {reason}")
                continue

            is_new, _old_price = self.storage.check_and_update(offer, target_name=target.name)

            if is_first_run and not self.config.monitoring.notify_on_startup:
                continue

            if is_new or offer.is_price_drop:
                self.valuator.evaluate(offer)

                if (
                    self.config.filtering.skip_above_market
                    and offer.market_price is not None
                    and offer.discount_pct is not None
                    and offer.discount_pct < self.config.filtering.min_discount_percent
                ):
                    logger.info(
                        f"⏩ Пропуск (дорожче ринку): {offer.title} | "
                        f"Ціна: {offer.price} грн > Ринок: {offer.market_price} грн ({offer.discount_pct}%)"
                    )
                    continue

                badge = "📍 [ЛОКАЛЬНО]" if offer.is_local else "🌐 [РЕГІОНИ]"
                action_type = "ЦІНУ ЗНИЖЕНО" if offer.is_price_drop else "НОВЕ"
                logger.info(
                    f"🔥 {badge} [{action_type}] Знайдено: {offer.title} | "
                    f"Ціна: {offer.price} {offer.currency} | Місто: {offer.city}"
                )

                if not self.dry_run:
                    active_subs = self.storage.get_active_subscribers()
                    matching_subs = [
                        sub
                        for sub in active_subs
                        if self.storage.subscriber_matches_offer(sub, offer, target.name)
                    ]
                    if matching_subs:
                        sent = await self.notifier.broadcast_deal(
                            offer,
                            target.name,
                            matching_subs,
                            on_blocked=lambda cid: self.storage.set_subscriber_active(cid, False),
                        )
                        notifications_sent += sent
                else:
                    logger.info("[DRY-RUN] Сповіщення не відправлено (увімкнено сухий запуск).")

        return notifications_sent

    async def run_cycle(self, is_first_run: bool) -> None:
        """Runs one full cycle over all configured targets with target-level isolation."""
        for target in self.config.searches:
            if not self.is_running or self.stop_event.is_set():
                break
            try:
                await self.check_target(target, is_first_run=is_first_run)
            except Exception as e:  # noqa: BLE001
                logger.error(f"Помилка при перевірці цілі '{target.name}': {e}")

            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=2.0)
                break
            except TimeoutError:
                pass

    async def start(self, once: bool = False) -> None:
        """Main monitoring loop with responsive stop event handling."""
        await self.initialize()

        first_run = True
        logger.info("📡 Моніторинг активовано. Очікування нових оголошень...")

        while self.is_running and not self.stop_event.is_set():
            cycle_start = datetime.now()
            try:
                await self.run_cycle(is_first_run=first_run)
                first_run = False
                elapsed = (datetime.now() - cycle_start).total_seconds()
                logger.debug(f"Цикл моніторингу завершено за {elapsed:.2f} сек.")

                if once:
                    logger.info("Параметр --once активний: завершення роботи після першого циклу.")
                    break

                base_interval = self.config.monitoring.check_interval_seconds
                jitter = self.config.monitoring.jitter_seconds
                actual_sleep = max(5.0, base_interval + random.uniform(-jitter, jitter))

                logger.info(f"💤 Наступна перевірка через {actual_sleep:.1f} сек...")
                try:
                    await asyncio.wait_for(self.stop_event.wait(), timeout=actual_sleep)
                    break
                except TimeoutError:
                    pass

            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Непередбачена помилка в головному циклі")
                logger.info("Перезапуск через 10 секунд...")
                try:
                    await asyncio.wait_for(self.stop_event.wait(), timeout=10.0)
                    break
                except TimeoutError:
                    pass

        await self.cleanup()

    async def cleanup(self) -> None:
        """Cleans up bot polling, network sessions, and resources."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        logger.info("Зупинка сервісу та закриття сесій...")

        if self.dp and self.notifier.bot and self.bot_task and not self.bot_task.done():
            try:
                await self.dp.stop_polling()
            except RuntimeError:
                pass

        if self.bot_task:
            self.bot_task.cancel()
            try:
                await self.bot_task
            except asyncio.CancelledError:
                pass

        if self.webapp_runner:
            await self.webapp_runner.cleanup()

        await self.scraper.close()
        await self.notifier.close()
        logger.info("Роботу коректно завершено.")


def main():
    parser = argparse.ArgumentParser(description="OLX Deal Sniper Monitor")
    parser.add_argument("--config", default="config.yaml", help="Шлях до config.yaml")
    parser.add_argument("--dry-run", action="store_true", help="Запуск без надсилання в Telegram")
    parser.add_argument("--once", action="store_true", help="Виконати один цикл перевірки та вийти")
    parser.add_argument("--proxy", default=None, help="HTTP/SOCKS5 проксі (або змінна OLX_PROXY)")
    args = parser.parse_args()

    config = load_config(args.config)
    proxy = args.proxy or os.getenv("OLX_PROXY") or None
    sniper = DealSniper(config=config, dry_run=args.dry_run, proxy=proxy)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def shutdown():
        sniper.is_running = False
        sniper.stop_event.set()

    try:
        loop.add_signal_handler(signal.SIGINT, shutdown)
        loop.add_signal_handler(signal.SIGTERM, shutdown)
    except NotImplementedError:
        pass

    try:
        loop.run_until_complete(sniper.start(once=args.once))
    except KeyboardInterrupt:
        sniper.is_running = False
        sniper.stop_event.set()
        loop.run_until_complete(sniper.cleanup())
    finally:
        loop.close()


if __name__ == "__main__":
    main()
