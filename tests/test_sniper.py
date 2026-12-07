"""
Unit and integration tests for OLX Deal Sniper components.
"""

import sqlite3
import tempfile
from pathlib import Path

import pytest

from bot_handlers import is_chat_authorized, parse_offer_id
from config import load_config
from filter import DealFilter
from model_classifier import extract_model_key, format_model_label
from models import Offer, SearchTarget
from notifier import TelegramNotifier
from regions import offer_matches_region
from scraper import OLXScraper
from storage import Storage
from valuation import DealValuator, clean_title_for_stats


def test_offer_price_drop_calculation():
    offer = Offer(
        id=1,
        title="iPhone 15 Pro",
        url="https://olx.ua/test",
        price=30000,
        is_price_drop=True,
        old_price=35000,
    )
    assert offer.price_drop_percent == 14.3


def test_filter_price_range():
    flt = DealFilter(global_stop_words=["дефект"])
    target = SearchTarget(name="Test", min_price=10000, max_price=20000)

    offer_ok = Offer(id=1, title="iPhone 13", url="url", price=15000)
    passes, _ = flt.evaluate(offer_ok, target)
    assert passes is True

    offer_cheap = Offer(id=2, title="iPhone 13", url="url", price=5000)
    passes, reason = flt.evaluate(offer_cheap, target)
    assert passes is False
    assert "нижча за мінімум" in reason

    offer_exp = Offer(id=3, title="iPhone 13", url="url", price=25000)
    passes, reason = flt.evaluate(offer_exp, target)
    assert passes is False
    assert "вища за максимум" in reason


def test_filter_stop_words():
    flt = DealFilter(global_stop_words=["на запчастини", "дефект"])
    target = SearchTarget(name="Test", stop_words=["чохол", "коробка"])

    offer_bad_global = Offer(id=1, title="iPhone 14 на запчастини", url="url", price=15000)
    passes, reason = flt.evaluate(offer_bad_global, target)
    assert passes is False
    assert "Знайдено стоп-слово: 'на запчастини'" in reason

    offer_bad_target = Offer(id=2, title="Оригінальний чохол iPhone 14", url="url", price=15000)
    passes, reason = flt.evaluate(offer_bad_target, target)
    assert passes is False
    assert "Знайдено стоп-слово: 'чохол'" in reason

    offer_clean = Offer(id=3, title="iPhone 14 128GB Neverlock", url="url", price=15000)
    passes, _ = flt.evaluate(offer_clean, target)
    assert passes is True


def test_filter_whitelist():
    flt = DealFilter(global_stop_words=[])
    target = SearchTarget(name="MacBook M1", whitelist=["m1", "m2"])

    offer_matches = Offer(id=1, title="Apple MacBook Air M1 256GB", url="url", price=20000)
    passes, _ = flt.evaluate(offer_matches, target)
    assert passes is True

    offer_no_match = Offer(id=2, title="Apple MacBook Air Intel Core i5", url="url", price=20000)
    passes, reason = flt.evaluate(offer_no_match, target)
    assert passes is False
    assert "білого списку" in reason


def test_filter_local_priority_tagging():
    flt = DealFilter(
        global_stop_words=[],
        priority_region_id=13,
        priority_region_name="Івано-Франківськ",
        priority_cities=["калуш", "коломия", "надвірна"],
    )
    target = SearchTarget(name="Test")

    offer_by_id = Offer(
        id=1,
        title="iPhone 13",
        url="url",
        region_id=13,
        region="Івано-Франківська область",
        city="Івано-Франківськ",
    )
    flt.evaluate(offer_by_id, target)
    assert offer_by_id.is_local is True

    offer_by_town = Offer(
        id=2,
        title="iPhone 13",
        url="url",
        region_id=99,
        region="Область",
        city="Калуш",
    )
    flt.evaluate(offer_by_town, target)
    assert offer_by_town.is_local is True

    offer_kyiv = Offer(
        id=3,
        title="iPhone 13",
        url="url",
        region_id=25,
        region="Київська область",
        city="Київ",
    )
    flt.evaluate(offer_kyiv, target)
    assert offer_kyiv.is_local is False


def test_storage_deduplication_and_price_drops():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "test_seen.db")
        storage = Storage(db_path)

        offer = Offer(
            id=101,
            title="iPhone 13 128GB",
            url="https://olx.ua/test-101",
            price=20000,
            city="Івано-Франківськ",
            region="Івано-Франківська область",
        )

        is_new, old_price = storage.check_and_update(offer)
        assert is_new is True
        assert old_price is None

        is_new_2, old_price_2 = storage.check_and_update(offer)
        assert is_new_2 is False
        assert old_price_2 is None

        offer.price = 18000
        is_new_3, old_price_3 = storage.check_and_update(offer)
        assert is_new_3 is False
        assert old_price_3 == 20000
        assert offer.is_price_drop is True
        assert offer.old_price == 20000

        stats = storage.get_stats()
        assert stats["total_offers"] == 1
        assert stats["total_price_drops"] == 1


def test_storage_favorites():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "test_fav.db")
        storage = Storage(db_path)

        offer = Offer(
            id=505,
            title="Sony PlayStation 5",
            url="https://olx.ua/ps5-505",
            price=15000,
            city="Калуш",
        )
        storage.check_and_update(offer)

        ok, msg = storage.add_favorite(505)
        assert ok is True
        assert "успішно" in msg

        ok2, msg2 = storage.add_favorite(505)
        assert ok2 is False
        assert "вже є" in msg2

        favs = storage.get_favorites()
        assert len(favs) == 1
        assert favs[0]["offer_id"] == 505
        assert favs[0]["price"] == 15000

        removed = storage.remove_favorite(505)
        assert removed is True
        assert len(storage.get_favorites()) == 0


def test_storage_market_statistics():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "test_market.db")
        storage = Storage(db_path)

        offers = [
            Offer(id=1, title="iPhone 14 128GB Blue", url="u1", price=20000),
            Offer(id=2, title="iPhone 14 128GB Black", url="u2", price=22000),
            Offer(id=3, title="iPhone 14 256GB White", url="u3", price=25000),
            Offer(id=4, title="iPhone 14 Pro 128GB", url="u4", price=28000),
            Offer(id=5, title="iPhone 13 128GB", url="u5", price=16000),
        ]
        for o in offers:
            storage.check_and_update(o)

        stats = storage.get_market_statistics("iphone 14")
        assert stats is not None
        assert stats["model_key"] == "iphone 14"
        assert stats["sample_count"] == 3
        assert stats["min_price"] == 20000
        assert stats["max_price"] == 25000
        assert stats["median_price"] == 22000
        assert stats["target_buy_price"] < stats["median_price"]

        pro_stats = storage.get_market_statistics("iphone 14 pro")
        assert pro_stats is None


def test_scraper_build_params():
    scraper = OLXScraper()
    target = SearchTarget(
        name="Test Target",
        query="playstation 5",
        min_price=12000,
        max_price=18000,
        region_id=13,
    )
    params = scraper._build_params(target, limit=25)
    assert params["query"] == "playstation 5"
    assert params["filter_float_price:from"] == 12000
    assert params["filter_float_price:to"] == 18000
    assert params["region_id"] == 13
    assert params["limit"] == 25
    assert params["sort_by"] == "created_at:desc"


def test_deal_valuator():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "test_val.db")
        storage = Storage(db_path)
        valuator = DealValuator(storage)

        score, label = valuator.estimate_liquidity("Apple iPhone 14 Pro 128GB")
        assert score >= 9.0
        assert "Дуже висока" in label

        offers = [
            Offer(id=1, title="iPhone 14 128GB Blue", url="u1", price=24000),
            Offer(id=2, title="iPhone 14 128GB Black", url="u2", price=25000),
            Offer(id=3, title="iPhone 14 128GB White", url="u3", price=26000),
        ]
        for o in offers:
            storage.check_and_update(o)

        deal_offer = Offer(id=99, title="iPhone 14 128GB Red", url="u99", price=20000)
        valuation = valuator.evaluate(deal_offer)

        assert valuation is not None
        assert valuation.market_price == 25000
        assert valuation.discount_pct == 20.0
        assert valuation.quick_resale_price == 23500
        assert valuation.estimated_profit == 3500
        assert "ТОП ПРОПОЗИЦІЯ" in valuation.verdict

        expensive_offer = Offer(id=100, title="iPhone 14 128GB Gold", url="u100", price=29000)
        exp_val = valuator.evaluate(expensive_offer)
        assert exp_val is not None
        assert exp_val.discount_pct < 0
        assert expensive_offer.price > exp_val.market_price


def test_storage_cyrillic_casefold_and_currency_isolation():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "test_cyr.db")
        storage = Storage(db_path)

        offers = [
            Offer(id=1, title="Зарядна станція EcoFlow Delta 2", url="u1", price=30000, currency="UAH"),
            Offer(id=2, title="ЗАРЯДНА СТАНЦІЯ EcoFlow River 2", url="u2", price=14000, currency="UAH"),
            Offer(id=3, title="Зарядна станція EcoFlow Pro", url="u3", price=900, currency="USD"),
        ]
        for o in offers:
            storage.check_and_update(o)

        uah_stats = storage.get_market_statistics("зарядна станція", currency="UAH")
        assert uah_stats is not None
        assert uah_stats["sample_count"] == 2
        assert uah_stats["median_price"] == 22000

        usd_stats = storage.get_market_statistics("зарядна станція", currency="USD")
        assert usd_stats is None


def test_clean_title_and_m4_liquidity():
    assert clean_title_for_stats("Продам MacBook Air M4 16/256Gb ідеал торг") == "macbook air m4"

    with tempfile.TemporaryDirectory() as tmpdir:
        storage = Storage(str(Path(tmpdir) / "test_m4.db"))
        valuator = DealValuator(storage)
        score, label = valuator.estimate_liquidity("MacBook Air M4 256GB")
        assert score >= 9.0
        assert "Висока" in label


def test_notifier_dynamic_region_label():
    notifier = TelegramNotifier(bot_token="", chat_id="", priority_region_name="Львів")
    offer = Offer(
        id=77,
        title="Sony PlayStation 5 Slim",
        url="https://www.olx.ua/d/uk/ps5",
        price=16000,
        city="Львів",
        region="Львівська область",
        is_local=True,
    )
    caption = notifier._build_caption(offer, "PS5")
    assert "[ЛОКАЛЬНО: ЛЬВІВ / ОБЛАСТЬ]" in caption
    assert "ІВАНО-ФРАНКІВСЬК" not in caption


def test_scraper_url_decoded_query_slug():
    scraper = OLXScraper()
    target = SearchTarget(
        name="Encoded Query",
        url="https://www.olx.ua/uk/list/q-%D0%B7%D0%B0%D1%80%D1%8F%D0%B4%D0%BD%D0%B0-%D1%81%D1%82%D0%B0%D0%BD%D1%86%D1%96%D1%8F/",
    )
    params = scraper._build_params(target)
    assert params["query"] == "зарядна станція"


def test_bot_auth_and_callback_parsing():
    assert is_chat_authorized(12345, "12345") is True
    assert is_chat_authorized(99999, "12345") is False
    assert is_chat_authorized(99999, "") is True
    assert is_chat_authorized(99999, None) is True
    assert is_chat_authorized(None, "12345") is False

    assert parse_offer_id("fav:4201") == 4201
    assert parse_offer_id("stats:99") == 99
    assert parse_offer_id("fav:bad") is None
    assert parse_offer_id("invalid") is None
    assert parse_offer_id(None) is None


def test_storage_subscriber_lifecycle_and_filters():
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = Storage(str(Path(tmpdir) / "test_subs.db"))
        all_targets = ["iPhone", "MacBook", "PS5"]

        sub1, is_new = storage.upsert_subscriber(1001, username="alice", first_name="Alice")
        assert is_new is True
        assert sub1["is_active"] is True

        sub2, is_new2 = storage.upsert_subscriber(2002, username="bob", first_name="Bob")
        assert is_new2 is True
        assert len(storage.get_active_subscribers()) == 2

        local_state = storage.toggle_subscriber_local_only(1001)
        assert local_state is True
        storage.set_subscriber_min_discount(1001, 10.0)
        remaining = storage.toggle_subscriber_target(1001, "PS5", all_targets)
        assert remaining == ["iPhone", "MacBook"]

        sub1 = storage.get_subscriber(1001)
        local_deal = Offer(
            id=11, title="iPhone 15", url="u", price=20000, is_local=True, discount_pct=15.0
        )
        remote_deal = Offer(
            id=12, title="iPhone 15", url="u", price=20000, is_local=False, discount_pct=20.0
        )
        low_disc = Offer(
            id=13, title="iPhone 15", url="u", price=24000, is_local=True, discount_pct=4.0
        )

        assert storage.subscriber_matches_offer(sub1, local_deal, "iPhone") is True
        assert storage.subscriber_matches_offer(sub1, remote_deal, "iPhone") is False
        assert storage.subscriber_matches_offer(sub1, low_disc, "iPhone") is False
        assert storage.subscriber_matches_offer(sub1, local_deal, "PS5") is False
        assert storage.subscriber_matches_offer(sub2, remote_deal, "PS5") is True

        storage.set_subscriber_active(2002, False)
        assert len(storage.get_active_subscribers()) == 1


def test_storage_per_user_favorites_isolation_and_migration():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "legacy.db")
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE seen_offers (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                price INTEGER,
                currency TEXT,
                url TEXT,
                city TEXT,
                region TEXT,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            );
            CREATE TABLE price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                offer_id INTEGER NOT NULL,
                old_price INTEGER NOT NULL,
                new_price INTEGER NOT NULL,
                changed_at TEXT NOT NULL
            );
            CREATE TABLE favorites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                offer_id INTEGER UNIQUE NOT NULL,
                title TEXT NOT NULL,
                price INTEGER,
                currency TEXT,
                url TEXT NOT NULL,
                city TEXT,
                added_at TEXT NOT NULL
            );
            INSERT INTO seen_offers VALUES (700, 'MacBook Pro M2', 42000, 'UAH', 'https://olx.ua/700', 'Київ', 'Київська область', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            INSERT INTO favorites (offer_id, title, price, currency, url, city, added_at)
            VALUES (700, 'MacBook Pro M2', 42000, 'UAH', 'https://olx.ua/700', 'Київ', '2026-01-01T00:00:00Z');
            """
        )
        conn.commit()
        conn.close()

        storage = Storage(db_path)
        legacy_favs = storage.get_favorites(chat_id=0)
        assert len(legacy_favs) == 1

        ok_a, _ = storage.add_favorite(700, chat_id=111)
        ok_b, _ = storage.add_favorite(700, chat_id=222)
        assert ok_a is True
        assert ok_b is True
        assert len(storage.get_favorites(chat_id=111)) == 1
        assert len(storage.get_favorites(chat_id=222)) == 1

        storage.remove_favorite(700, chat_id=111)
        assert len(storage.get_favorites(chat_id=111)) == 0
        assert len(storage.get_favorites(chat_id=222)) == 1


@pytest.mark.asyncio
async def test_notifier_broadcast_deactivates_blocked_users(monkeypatch: pytest.MonkeyPatch):
    notifier = TelegramNotifier(bot_token="123456:fake_token", chat_id="")
    offer = Offer(id=88, title="iPhone 14", url="https://olx.ua/88", price=19000)

    async def fake_send(chat_id, off, target_name):
        del off, target_name
        return "blocked" if chat_id == 222 else "sent"

    monkeypatch.setattr(notifier, "send_deal_to_chat", fake_send)

    blocked_ids: list[int] = []
    subs = [{"chat_id": 111}, {"chat_id": 222}, {"chat_id": 333}]
    sent = await notifier.broadcast_deal(
        offer,
        "iPhone",
        subs,
        on_blocked=lambda cid: blocked_ids.append(cid),
    )
    assert sent == 2
    assert blocked_ids == [222]
    await notifier.close()


def test_config_env_overrides(monkeypatch: pytest.MonkeyPatch):
    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_file = Path(tmpdir) / "config.yaml"
        cfg_file.write_text("telegram:\n  bot_token: ''\n", encoding="utf-8")
        db_target = str(Path(tmpdir) / "custom" / "bot.db")

        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok-test")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "111")
        monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_ID", "999")
        monkeypatch.setenv("PUBLIC_ACCESS", "false")
        monkeypatch.setenv("DATABASE_PATH", db_target)

        cfg = load_config(str(cfg_file))
        assert cfg.telegram.bot_token == "tok-test"
        assert cfg.telegram.admin_chat_id == "999"
        assert cfg.telegram.public_access is False
        assert cfg.database.path == db_target


def test_ukraine_region_matching_and_subscriber_filter():
    assert offer_matches_region("Київська область", "Київ", None) is True
    assert offer_matches_region("Київська область", "Київ", "Київська область") is True
    assert offer_matches_region("Закарпатська область", "Ужгород", "Закарпатська область") is True
    assert offer_matches_region("Київська область", "Київ", "Львівська область") is False

    with tempfile.TemporaryDirectory() as tmpdir:
        storage = Storage(str(Path(tmpdir) / "reg.db"))
        storage.upsert_subscriber(5001)
        storage.set_subscriber_region(5001, "Львівська область")
        sub = storage.get_subscriber(5001)
        assert sub["region_filter"] == "Львівська область"

        lviv_offer = Offer(id=1, title="MacBook Air M2", url="u1", price=30000, city="Львів", region="Львівська область")
        kyiv_offer = Offer(id=2, title="MacBook Air M2", url="u2", price=30000, city="Київ", region="Київська область")
        assert storage.subscriber_matches_offer(sub, lviv_offer, "MacBook") is True
        assert storage.subscriber_matches_offer(sub, kyiv_offer, "MacBook") is False


def test_canonical_clean_title_grouping():
    assert clean_title_for_stats("Приставка Sony PS4 Pro 1TB (б/в)") == "ps4 pro"
    assert clean_title_for_stats("Apple iPhone 14 Pro 256GB Deep Purple") == "iphone 14 pro"
    assert clean_title_for_stats("Зарядна станція EcoFlow Delta 2") == "ecoflow delta 2"


def test_get_recent_offers_orders_by_first_seen():
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = Storage(str(Path(tmpdir) / "order.db"))
        first_offer = Offer(id=1, title="Old Ad", url="u1", price=10000, city="Київ")
        second_offer = Offer(id=2, title="Brand New Ad", url="u2", price=12000, city="Київ")
        storage.check_and_update(first_offer)
        storage.check_and_update(second_offer)
        # Re-polling first_offer updates last_seen_at, but newest must still put second_offer first
        storage.check_and_update(first_offer)

        rows = storage.get_recent_offers(limit=10, sort="newest")
        assert [r["id"] for r in rows] == [2, 1]


def test_model_classifier_ecoflow_and_spam_guards():
    assert extract_model_key("Ecoflow river 3, 245 wh, 600W") == "ecoflow river 3"
    assert extract_model_key("Ecoflow river 3 plus, 1200W, 286Wh ІДЕАЛ") == "ecoflow river 3 plus"
    assert extract_model_key("Зарядна станція EcoFlow River 3 Max  572Wh") == "ecoflow river 3 max"
    assert (
        extract_model_key("зярядна станція Ecoflow River 3 max Plus 858 вт/год 600 вт")
        == "ecoflow river 3 max plus"
    )
    assert extract_model_key("Зарядна станція Ecoflow River 2") == "ecoflow river 2"
    assert extract_model_key("Зарядна станція EcoFlow RIVER 2 Pro") == "ecoflow river 2 pro"
    assert extract_model_key("EcoFlow river 2pro") == "ecoflow river 2 pro"
    assert extract_model_key("Зарядна станція EcoFlow River 2 Max") == "ecoflow river 2 max"
    assert (
        extract_model_key("EcoFlow RIVER 260 Gen4 — Офіційна Продукція | ГАРАНТІЯ 5 РОКІВ")
        == "ecoflow river 260"
    )
    assert extract_model_key("Зарядна станція EcoFlow DELTA 2") == "ecoflow delta 2"
    assert (
        extract_model_key("Зарядна станція EcoFlow DELTA 3 Classic 1024 Вт·год 1800 Вт LiFePO4")
        == "ecoflow delta 3 classic"
    )
    assert extract_model_key("EcoFlow delta 2 extra battery") == "ecoflow delta 2 extra battery"
    assert (
        extract_model_key("Додаткова батарея EcoFlow Smart Extra Battery для газонокосарки EcoFlow Blade")
        is None
    )
    assert (
        extract_model_key("Нова зарядна станція Aferiy AF-P010 800 Вт, 512 Вт/год, ДБЖ! Рівня EcoFlow")
        is None
    )
    assert (
        extract_model_key("Нова станція Oukitel P800E 800Вт 512 Вт-год LiFePO4 ДБЖ ecoflow")
        is None
    )


def test_model_classifier_apple_and_consoles():
    assert extract_model_key("iPhone 14 128GB Blue") == "iphone 14"
    assert extract_model_key("iPhone 14 plus") == "iphone 14 plus"
    assert extract_model_key("Айфон 16 про 256") == "iphone 16 pro"
    assert extract_model_key("IPhone 16pro в ідеальному стані! 128ГБ") == "iphone 16 pro"
    assert extract_model_key("Телефон İPhone 16 Pro") == "iphone 16 pro"
    assert extract_model_key("Іphone 16 pro max Андроид") is None
    assert extract_model_key("Apple Iphone 17 Air 256 Gb") == "iphone 17 air"
    assert extract_model_key("Iphone 17 256 GB Black") == "iphone 17"

    assert extract_model_key("MacBook Air M1 2020 13.3” 8/256 GB Space Gray") == "macbook air m1"
    assert extract_model_key("MacBook Pro 14 2021 M1 Pro 16GB RAM 512GB SSD") == "macbook pro 14 m1 pro"
    assert extract_model_key("MacBook Pro 16’ 2019 Intel i9 64GB RAM 1TB SSD") == "macbook pro 16 intel"
    assert extract_model_key("техника ноутбук") is None

    assert extract_model_key("iPad Pro 12.9 M1 128gb WiFi") == "ipad pro 12.9 m1"
    assert extract_model_key("Планшет Apple iPad Pro 12.9 A1584, 256 GB") == "ipad pro 12.9 legacy"
    assert extract_model_key("iPad Air 5 10.9 64Gb M1 2023") == "ipad air m1"
    assert extract_model_key("Продам Apple iPad A16") == "ipad 11"

    assert extract_model_key("Apple Watch SE 3 40mm Midnight Aluminum Case") == "apple watch se 3"
    assert extract_model_key("epple watch 8, 45 мм, епл воч 8") == "apple watch 8"
    assert extract_model_key("Apple AirPods Max USB-C (2024), Starlight") == "airpods max 2"
    assert extract_model_key("Прoдaм Sony РlаyStаtiоn 5 с дисководoм") == "ps5"
    assert extract_model_key("Steam Deck OLED 512GB") == "steam deck oled"
    assert format_model_label("ecoflow river 3 plus") == "EcoFlow River 3 Plus"


def test_deal_valuator_strict_per_model_isolation():
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = Storage(str(Path(tmpdir) / "val_iso.db"))
        valuator = DealValuator(storage)

        # 3 River 2 Max offers (~18000), 3 River 3 Plus offers (~16000), only 1 River 3 offer
        seed_offers = [
            Offer(id=1, title="Зарядна станція EcoFlow River 2 Max", url="u1", price=17500),
            Offer(id=2, title="Зарядна станція EcoFlow River 2 Max", url="u2", price=18000),
            Offer(id=3, title="Зарядна станція EcoFlow River 2 Max", url="u3", price=18500),
            Offer(id=4, title="Ecoflow river 3 plus 286Wh", url="u4", price=15500),
            Offer(id=5, title="Ecoflow river 3 plus 1200W", url="u5", price=16000),
            Offer(id=6, title="EcoFlow RIVER 3 Plus LiFePO4", url="u6", price=16500),
        ]
        for off in seed_offers:
            storage.check_and_update(off)

        river3 = Offer(id=10, title="Ecoflow river 3, 245 wh, 600W", url="u10", price=12400)
        val_r3 = valuator.evaluate(river3)
        assert val_r3 is None
        assert river3.model_key == "ecoflow river 3"
        assert river3.model_label == "EcoFlow River 3"
        assert river3.market_sample_count == 0

        river3_plus = Offer(id=11, title="Ecoflow river 3 plus, 1200W, 286Wh", url="u11", price=14800)
        val_r3p = valuator.evaluate(river3_plus)
        assert val_r3p is not None
        assert val_r3p.model_key == "ecoflow river 3 plus"
        assert val_r3p.market_price == 16000
        assert val_r3p.sample_count == 3


def test_storage_backfills_model_key_on_legacy_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "backfill.db")
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE seen_offers (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                price INTEGER,
                currency TEXT,
                url TEXT,
                city TEXT,
                region TEXT,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            );
            INSERT INTO seen_offers VALUES (1, 'Ecoflow river 3, 245 wh', 12400, 'UAH', 'u1', 'Косів', 'Івано-Франківська область', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            INSERT INTO seen_offers VALUES (2, 'Ecoflow river 3 plus, 286Wh', 14800, 'UAH', 'u2', 'Косів', 'Івано-Франківська область', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            INSERT INTO seen_offers VALUES (3, 'Ecoflow river 3 plus 1200W', 15200, 'UAH', 'u3', 'Київ', 'Київська область', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            """
        )
        conn.commit()
        conn.close()

        storage = Storage(db_path)
        stats_plus = storage.get_model_market_statistics("ecoflow river 3 plus", min_samples=2)
        assert stats_plus is not None
        assert stats_plus["sample_count"] == 2
        assert stats_plus["median_price"] == 15000
        assert storage.get_model_market_statistics("ecoflow river 3", min_samples=2) is None
