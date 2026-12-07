"""
Integration and security tests for the Telegram Mini App server and HMAC initData auth.
"""

import hashlib
import hmac
import json
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer

from config import AppConfig, TelegramConfig
from models import Offer, SearchTarget
from storage import Storage
from valuation import DealValuator
from webapp_server import create_webapp, validate_telegram_init_data


def _sign_init_data(bot_token: str, user_payload: dict, auth_date: int | None = None) -> str:
    ts = str(auth_date if auth_date is not None else int(time.time()))
    params = {
        "auth_date": ts,
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(user_payload, separators=(",", ":")),
    }
    data_check = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    params["hash"] = hmac.new(secret, data_check.encode("utf-8"), hashlib.sha256).hexdigest()
    return urlencode(params)


def test_validate_telegram_init_data():
    token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
    signed = _sign_init_data(token, {"id": 555001, "username": "marian", "first_name": "Marian"})

    parsed = validate_telegram_init_data(signed, token)
    assert parsed is not None
    assert parsed["chat_id"] == 555001
    assert parsed["user"]["username"] == "marian"

    tampered = signed.replace("marian", "evil")
    assert validate_telegram_init_data(tampered, token) is None

    expired = _sign_init_data(token, {"id": 555001}, auth_date=int(time.time()) - 200000)
    assert validate_telegram_init_data(expired, token) is None


@pytest.mark.asyncio
async def test_webapp_endpoints_and_auth():
    token = "999888:TestBotTokenForWebAppAuth"
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = Storage(str(Path(tmpdir) / "webapp.db"))
        valuator = DealValuator(storage)
        cfg = AppConfig(
            telegram=TelegramConfig(bot_token=token, public_access=True),
            searches=[
                SearchTarget(name="Apple iPhone"),
                SearchTarget(name="Sony PlayStation 5"),
            ],
        )

        storage.check_and_update(
            Offer(id=1, title="iPhone 14 128GB", url="https://olx.ua/1", price=22000, city="Київ"),
            target_name="Apple iPhone",
        )
        storage.check_and_update(
            Offer(id=2, title="iPhone 14 Pro 256GB", url="https://olx.ua/2", price=26000, city="Львів"),
            target_name="Apple iPhone",
        )
        storage.check_and_update(
            Offer(
                id=3,
                title="iPhone 14 128GB",
                url="https://olx.ua/3",
                price=18500,
                city="Івано-Франківськ",
                is_local=True,
            ),
            target_name="Apple iPhone",
        )
        storage.check_and_update(
            Offer(
                id=4,
                title="iPhone 14 256GB",
                url="https://olx.ua/4",
                price=24000,
                city="Одеса",
                region="Одеська область",
            ),
            target_name="Apple iPhone",
        )

        app = create_webapp(storage, valuator, cfg)
        async with TestClient(TestServer(app)) as client:
            health = await client.get("/health")
            assert health.status == 200
            assert (await health.json())["offers"] == 4

            index_res = await client.get("/")
            assert index_res.status == 200
            assert "OLX Deal Sniper" in await index_res.text()

            css_res = await client.get("/static/styles.css")
            assert css_res.status == 200

            bad_static = await client.get("/static/config.py")
            assert bad_static.status == 404

            # Preview bootstrap without Telegram initData
            preview_boot = await client.get("/api/bootstrap")
            assert preview_boot.status == 200
            preview_json = await preview_boot.json()
            assert preview_json["authenticated"] is False
            assert preview_json["preview_mode"] is True

            # Unauthenticated mutations return 401
            unauth_fav = await client.post("/api/favorites/3")
            assert unauth_fav.status == 401
            unauth_pref = await client.put("/api/preferences", json={"local_only": True})
            assert unauth_pref.status == 401

            # Authenticated requests
            init_header = _sign_init_data(token, {"id": 777111, "first_name": "Tester"})
            headers = {"X-Telegram-Init-Data": init_header}

            boot = await client.get("/api/bootstrap", headers=headers)
            assert boot.status == 200
            boot_json = await boot.json()
            assert boot_json["authenticated"] is True
            assert boot_json["subscriber"]["chat_id"] == 777111

            deals_res = await client.get("/api/deals?local_only=true", headers=headers)
            assert deals_res.status == 200
            deals_json = await deals_res.json()
            assert deals_json["count"] == 1
            assert deals_json["deals"][0]["id"] == 3

            fav_add = await client.post("/api/favorites/3", headers=headers)
            assert fav_add.status == 200
            fav_list = await client.get("/api/favorites", headers=headers)
            assert len((await fav_list.json())["favorites"]) == 1

            fav_del = await client.delete("/api/favorites/3", headers=headers)
            assert fav_del.status == 200
            fav_list_after = await client.get("/api/favorites", headers=headers)
            assert len((await fav_list_after.json())["favorites"]) == 0

            stats_res = await client.get("/api/stats?q=iphone%2014")
            assert stats_res.status == 200
            stats_json = await stats_res.json()
            assert stats_json["found"] is True
            assert stats_json["stats"]["sample_count"] == 3
            assert stats_json["stats"]["model_label"] == "iPhone 14"

            pref_res = await client.put(
                "/api/preferences",
                headers=headers,
                json={
                    "is_active": True,
                    "region_filter": "Київська область",
                    "min_discount": 10,
                    "selected_targets": ["Apple iPhone"],
                },
            )
            assert pref_res.status == 200
            pref_json = await pref_res.json()
            assert pref_json["subscriber"]["region_filter"] == "Київська область"
            assert pref_json["subscriber"]["local_only"] is True
            assert pref_json["subscriber"]["min_discount"] == 10.0
            assert pref_json["subscriber"]["selected_targets"] == ["Apple iPhone"]

            best_res = await client.get("/api/deals?sort=best")
            assert best_res.status == 200
            best_json = await best_res.json()
            assert best_json["sort"] == "best"
            assert best_json["count"] >= 1
            assert best_json["deals"][0]["discount_pct"] > 0
            assert best_json["deals"][0]["model_key"] == "iphone 14"
            assert best_json["deals"][0]["model_label"] == "iPhone 14"
            assert best_json["deals"][0]["market_sample_count"] == 3

            region_res = await client.get("/api/deals?region=%D0%9A%D0%B8%D1%97%D0%B2%D1%81%D1%8C%D0%BA%D0%B0%20%D0%BE%D0%B1%D0%BB%D0%B0%D1%81%D1%82%D1%8C")
            assert region_res.status == 200
            region_json = await region_res.json()
            assert region_json["count"] == 1
            assert region_json["deals"][0]["city"] == "Київ"
