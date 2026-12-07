"""
SQLite storage for tracking seen ads, price drop history, per-user favorites, subscribers, and market analytics.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from model_classifier import extract_model_key
from models import Offer
from regions import offer_matches_region


class Storage:
    def __init__(self, db_path: str = "data/seen_ads.db"):
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _get_connection(self) -> Generator[sqlite3.Connection, None, None]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.create_function("ulower", 1, lambda s: s.lower() if isinstance(s, str) else "")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_offers (
                    id INTEGER PRIMARY KEY,
                    title TEXT NOT NULL,
                    price INTEGER,
                    currency TEXT,
                    url TEXT,
                    city TEXT,
                    region TEXT,
                    photo_url TEXT,
                    target_name TEXT,
                    model_key TEXT,
                    is_local INTEGER NOT NULL DEFAULT 0,
                    created_time TEXT,
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
                )
                """
            )
            cursor.execute("PRAGMA table_info(seen_offers)")
            offer_columns = {row["name"] for row in cursor.fetchall()}
            if "photo_url" not in offer_columns:
                cursor.execute("ALTER TABLE seen_offers ADD COLUMN photo_url TEXT")
            if "target_name" not in offer_columns:
                cursor.execute("ALTER TABLE seen_offers ADD COLUMN target_name TEXT")
            if "model_key" not in offer_columns:
                cursor.execute("ALTER TABLE seen_offers ADD COLUMN model_key TEXT")
            if "is_local" not in offer_columns:
                cursor.execute("ALTER TABLE seen_offers ADD COLUMN is_local INTEGER NOT NULL DEFAULT 0")
            if "created_time" not in offer_columns:
                cursor.execute("ALTER TABLE seen_offers ADD COLUMN created_time TEXT")

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS price_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    offer_id INTEGER NOT NULL,
                    old_price INTEGER NOT NULL,
                    new_price INTEGER NOT NULL,
                    changed_at TEXT NOT NULL,
                    FOREIGN KEY (offer_id) REFERENCES seen_offers(id)
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS subscribers (
                    chat_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    local_only INTEGER NOT NULL DEFAULT 0,
                    region_filter TEXT,
                    min_discount REAL NOT NULL DEFAULT 0.0,
                    selected_targets TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cursor.execute("PRAGMA table_info(subscribers)")
            sub_columns = {row["name"] for row in cursor.fetchall()}
            if "region_filter" not in sub_columns:
                cursor.execute("ALTER TABLE subscribers ADD COLUMN region_filter TEXT")

            cursor.execute("PRAGMA table_info(favorites)")
            fav_columns = {row["name"] for row in cursor.fetchall()}
            if not fav_columns:
                cursor.execute(
                    """
                    CREATE TABLE favorites (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        chat_id INTEGER NOT NULL DEFAULT 0,
                        offer_id INTEGER NOT NULL,
                        title TEXT NOT NULL,
                        price INTEGER,
                        currency TEXT,
                        url TEXT NOT NULL,
                        city TEXT,
                        added_at TEXT NOT NULL,
                        UNIQUE(chat_id, offer_id),
                        FOREIGN KEY (offer_id) REFERENCES seen_offers(id)
                    )
                    """
                )
            elif "chat_id" not in fav_columns:
                cursor.execute("ALTER TABLE favorites RENAME TO favorites_legacy")
                cursor.execute(
                    """
                    CREATE TABLE favorites (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        chat_id INTEGER NOT NULL DEFAULT 0,
                        offer_id INTEGER NOT NULL,
                        title TEXT NOT NULL,
                        price INTEGER,
                        currency TEXT,
                        url TEXT NOT NULL,
                        city TEXT,
                        added_at TEXT NOT NULL,
                        UNIQUE(chat_id, offer_id),
                        FOREIGN KEY (offer_id) REFERENCES seen_offers(id)
                    )
                    """
                )
                cursor.execute(
                    """
                    INSERT INTO favorites (chat_id, offer_id, title, price, currency, url, city, added_at)
                    SELECT 0, offer_id, title, price, currency, url, city, added_at
                    FROM favorites_legacy
                    """
                )
                cursor.execute("DROP TABLE favorites_legacy")

            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_price_history_offer_id ON price_history(offer_id)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_seen_offers_first_seen ON seen_offers(first_seen_at DESC)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_favorites_offer_id ON favorites(offer_id)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_favorites_chat_id ON favorites(chat_id)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_subscribers_active ON subscribers(is_active)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_seen_offers_model_key ON seen_offers(model_key)"
            )
            self._backfill_model_keys(conn)
            conn.commit()

    def _backfill_model_keys(self, conn: sqlite3.Connection) -> None:
        """Populates/updates canonical model_key on existing offers non-destructively."""
        cursor = conn.cursor()
        cursor.execute("SELECT id, title, model_key FROM seen_offers")
        updates: list[tuple[str | None, int]] = []
        for row in cursor.fetchall():
            expected = extract_model_key(row["title"])
            if row["model_key"] != expected:
                updates.append((expected, row["id"]))
        if updates:
            cursor.executemany("UPDATE seen_offers SET model_key = ? WHERE id = ?", updates)

    def _row_to_subscriber(self, row: sqlite3.Row) -> dict:
        raw_targets = row["selected_targets"]
        selected_targets = json.loads(raw_targets) if raw_targets else None
        region_filter = dict(row).get("region_filter")
        return {
            "chat_id": int(row["chat_id"]),
            "username": row["username"],
            "first_name": row["first_name"],
            "is_active": bool(row["is_active"]),
            "local_only": bool(row["local_only"]),
            "region_filter": region_filter or None,
            "min_discount": float(row["min_discount"] or 0.0),
            "selected_targets": selected_targets,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def upsert_subscriber(
        self,
        chat_id: int,
        username: str | None = None,
        first_name: str | None = None,
        activate: bool = True,
    ) -> tuple[dict, bool]:
        """Creates or updates a subscriber. Returns (subscriber_dict, is_new)."""
        now_iso = datetime.now(UTC).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM subscribers WHERE chat_id = ?", (chat_id,))
            existing = cursor.fetchone()
            if existing is None:
                is_active = 1 if activate else 0
                cursor.execute(
                    """
                    INSERT INTO subscribers (
                        chat_id, username, first_name, is_active, local_only, region_filter,
                        min_discount, selected_targets, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 0, NULL, 0.0, NULL, ?, ?)
                    """,
                    (chat_id, username, first_name, is_active, now_iso, now_iso),
                )
                conn.commit()
                cursor.execute("SELECT * FROM subscribers WHERE chat_id = ?", (chat_id,))
                return self._row_to_subscriber(cursor.fetchone()), True

            next_active = 1 if activate else existing["is_active"]
            cursor.execute(
                """
                UPDATE subscribers
                SET username = COALESCE(?, username),
                    first_name = COALESCE(?, first_name),
                    is_active = ?,
                    updated_at = ?
                WHERE chat_id = ?
                """,
                (username, first_name, next_active, now_iso, chat_id),
            )
            conn.commit()
            cursor.execute("SELECT * FROM subscribers WHERE chat_id = ?", (chat_id,))
            return self._row_to_subscriber(cursor.fetchone()), False

    def get_subscriber(self, chat_id: int) -> dict | None:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM subscribers WHERE chat_id = ?", (chat_id,))
            row = cursor.fetchone()
            return self._row_to_subscriber(row) if row else None

    def get_active_subscribers(self) -> list[dict]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM subscribers WHERE is_active = 1 ORDER BY chat_id ASC")
            return [self._row_to_subscriber(row) for row in cursor.fetchall()]

    def set_subscriber_active(self, chat_id: int, is_active: bool) -> bool:
        now_iso = datetime.now(UTC).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE subscribers SET is_active = ?, updated_at = ? WHERE chat_id = ?",
                (1 if is_active else 0, now_iso, chat_id),
            )
            conn.commit()
            return cursor.rowcount > 0

    def set_subscriber_region(self, chat_id: int, region_filter: str | None) -> str | None:
        now_iso = datetime.now(UTC).isoformat()
        clean_region = region_filter.strip() if region_filter and region_filter.strip() else None
        local_flag = 1 if clean_region else 0
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE subscribers SET region_filter = ?, local_only = ?, updated_at = ? WHERE chat_id = ?",
                (clean_region, local_flag, now_iso, chat_id),
            )
            conn.commit()
            return clean_region

    def toggle_subscriber_local_only(self, chat_id: int, default_region: str = "Івано-Франківська область") -> bool:
        now_iso = datetime.now(UTC).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT local_only FROM subscribers WHERE chat_id = ?", (chat_id,))
            row = cursor.fetchone()
            new_val = 0 if (row and row["local_only"]) else 1
            next_region = default_region if new_val else None
            cursor.execute(
                "UPDATE subscribers SET local_only = ?, region_filter = ?, updated_at = ? WHERE chat_id = ?",
                (new_val, next_region, now_iso, chat_id),
            )
            conn.commit()
            return bool(new_val)

    def set_subscriber_min_discount(self, chat_id: int, min_discount: float) -> float:
        now_iso = datetime.now(UTC).isoformat()
        clamped = max(0.0, float(min_discount))
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE subscribers SET min_discount = ?, updated_at = ? WHERE chat_id = ?",
                (clamped, now_iso, chat_id),
            )
            conn.commit()
            return clamped

    def toggle_subscriber_target(
        self,
        chat_id: int,
        target_name: str,
        all_target_names: list[str],
    ) -> list[str]:
        """Toggle one search category for a subscriber. Returns active target names."""
        now_iso = datetime.now(UTC).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT selected_targets FROM subscribers WHERE chat_id = ?", (chat_id,))
            row = cursor.fetchone()
            if row is None:
                return list(all_target_names)

            raw = row["selected_targets"]
            current = list(all_target_names) if raw is None else json.loads(raw)

            if target_name in current:
                updated = [t for t in current if t != target_name]
            else:
                updated = [t for t in all_target_names if t in current or t == target_name]

            if set(updated) == set(all_target_names):
                stored_value = None
                effective = list(all_target_names)
            else:
                stored_value = json.dumps(updated, ensure_ascii=False)
                effective = updated

            cursor.execute(
                "UPDATE subscribers SET selected_targets = ?, updated_at = ? WHERE chat_id = ?",
                (stored_value, now_iso, chat_id),
            )
            conn.commit()
            return effective

    def reset_subscriber_targets(self, chat_id: int) -> None:
        now_iso = datetime.now(UTC).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE subscribers
                SET selected_targets = NULL, local_only = 0, region_filter = NULL, min_discount = 0.0, updated_at = ?
                WHERE chat_id = ?
                """,
                (now_iso, chat_id),
            )
            conn.commit()

    def update_subscriber_preferences(
        self,
        chat_id: int,
        *,
        is_active: bool | None = None,
        local_only: bool | None = None,
        region_filter: str | None = None,
        clear_region: bool = False,
        min_discount: float | None = None,
        selected_targets: list[str] | None = None,
        reset_targets: bool = False,
    ) -> dict | None:
        """Atomically update subscriber preferences from the Mini App."""
        now_iso = datetime.now(UTC).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM subscribers WHERE chat_id = ?", (chat_id,))
            existing = cursor.fetchone()
            if existing is None:
                return None

            next_active = existing["is_active"] if is_active is None else (1 if is_active else 0)
            existing_region = dict(existing).get("region_filter")

            if reset_targets or clear_region:
                next_region = None
                next_local = 0
            elif region_filter is not None:
                clean_reg = region_filter.strip()
                next_region = clean_reg or None
                next_local = 1 if next_region else 0
            else:
                next_region = existing_region
                next_local = existing["local_only"] if local_only is None else (1 if local_only else 0)

            next_discount = (
                float(existing["min_discount"] or 0.0)
                if min_discount is None
                else max(0.0, float(min_discount))
            )
            if reset_targets:
                next_targets = None
            elif selected_targets is None:
                next_targets = existing["selected_targets"]
            else:
                next_targets = json.dumps(selected_targets, ensure_ascii=False)

            cursor.execute(
                """
                UPDATE subscribers
                SET is_active = ?, local_only = ?, region_filter = ?, min_discount = ?, selected_targets = ?, updated_at = ?
                WHERE chat_id = ?
                """,
                (next_active, next_local, next_region, next_discount, next_targets, now_iso, chat_id),
            )
            conn.commit()
            cursor.execute("SELECT * FROM subscribers WHERE chat_id = ?", (chat_id,))
            return self._row_to_subscriber(cursor.fetchone())

    @staticmethod
    def subscriber_matches_offer(subscriber: dict, offer: Offer, target_name: str) -> bool:
        """Evaluates whether an offer passes the given subscriber's personal preferences."""
        if not subscriber.get("is_active", True):
            return False

        selected_targets = subscriber.get("selected_targets")
        if selected_targets is not None and target_name not in selected_targets:
            return False

        region_filter = subscriber.get("region_filter")
        if region_filter:
            matches_reg = offer_matches_region(offer.region, offer.city, region_filter) or (
                region_filter == "Івано-Франківська область" and offer.is_local
            )
            if not matches_reg:
                return False
        elif subscriber.get("local_only") and not offer.is_local:
            return False

        min_discount = float(subscriber.get("min_discount") or 0.0)
        return min_discount <= 0 or (offer.discount_pct is not None and offer.discount_pct >= min_discount)

    def check_and_update(self, offer: Offer, target_name: str | None = None) -> tuple[bool, int | None]:
        """
        Processes an offer:
        - If new: inserts into DB and returns (True, None).
        - If seen before and price dropped: records price drop, updates price, and returns (False, old_price).
        - If seen before and price increased: updates baseline price and returns (False, None).
        - If seen before with same price: updates timestamp and returns (False, None).
        """
        now_iso = datetime.now(UTC).isoformat()
        local_flag = 1 if offer.is_local else 0
        model_key = extract_model_key(offer.title)

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, price FROM seen_offers WHERE id = ?", (offer.id,))
            row = cursor.fetchone()

            if row is None:
                cursor.execute(
                    """
                    INSERT INTO seen_offers (
                        id, title, price, currency, url, city, region, photo_url, target_name,
                        model_key, is_local, created_time, first_seen_at, last_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        offer.id,
                        offer.title,
                        offer.price,
                        offer.currency,
                        offer.url,
                        offer.city,
                        offer.region,
                        offer.photo_url,
                        target_name,
                        model_key,
                        local_flag,
                        offer.created_time,
                        now_iso,
                        now_iso,
                    ),
                )
                conn.commit()
                return True, None

            old_price = row["price"]

            if offer.price is not None and old_price is not None:
                if offer.price < old_price:
                    cursor.execute(
                        """
                        INSERT INTO price_history (offer_id, old_price, new_price, changed_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (offer.id, old_price, offer.price, now_iso),
                    )
                    cursor.execute(
                        """
                        UPDATE seen_offers
                        SET price = ?, last_seen_at = ?, title = ?,
                            photo_url = COALESCE(?, photo_url),
                            target_name = COALESCE(?, target_name),
                            model_key = ?,
                            is_local = ?,
                            created_time = COALESCE(?, created_time)
                        WHERE id = ?
                        """,
                        (
                            offer.price,
                            now_iso,
                            offer.title,
                            offer.photo_url,
                            target_name,
                            model_key,
                            local_flag,
                            offer.created_time,
                            offer.id,
                        ),
                    )
                    conn.commit()
                    offer.is_price_drop = True
                    offer.old_price = old_price
                    return False, old_price

                if offer.price > old_price:
                    cursor.execute(
                        """
                        UPDATE seen_offers
                        SET price = ?, last_seen_at = ?, title = ?,
                            photo_url = COALESCE(?, photo_url),
                            target_name = COALESCE(?, target_name),
                            model_key = ?,
                            is_local = ?,
                            created_time = COALESCE(?, created_time)
                        WHERE id = ?
                        """,
                        (
                            offer.price,
                            now_iso,
                            offer.title,
                            offer.photo_url,
                            target_name,
                            model_key,
                            local_flag,
                            offer.created_time,
                            offer.id,
                        ),
                    )
                    conn.commit()
                    return False, None

            cursor.execute(
                """
                UPDATE seen_offers
                SET last_seen_at = ?,
                    photo_url = COALESCE(?, photo_url),
                    target_name = COALESCE(?, target_name),
                    model_key = ?,
                    is_local = ?,
                    created_time = COALESCE(?, created_time)
                WHERE id = ?
                """,
                (now_iso, offer.photo_url, target_name, model_key, local_flag, offer.created_time, offer.id),
            )
            conn.commit()
            return False, None

    def get_recent_offers(
        self,
        limit: int = 40,
        query: str | None = None,
        target_name: str | None = None,
        local_only: bool = False,
        region_filter: str | None = None,
        sort: str = "newest",
        drops_only: bool = False,
    ) -> list[dict]:
        """Returns tracked offers filtered by search, target, region, and sort mode."""
        conditions: list[str] = ["s.price IS NOT NULL"]
        params: list[object] = []

        if query:
            for word in [w.strip().lower() for w in query.split() if len(w.strip()) >= 2]:
                conditions.append("ulower(s.title) LIKE ?")
                params.append(f"%{word}%")

        if target_name:
            conditions.append("s.target_name = ?")
            params.append(target_name)

        if local_only and not region_filter:
            conditions.append("s.is_local = 1")

        if drops_only or sort == "drops":
            conditions.append(
                "EXISTS (SELECT 1 FROM price_history ph WHERE ph.offer_id = s.id AND ph.old_price > s.price)"
            )

        if sort == "cheapest":
            order_sql = "s.price ASC, s.first_seen_at DESC"
        elif sort == "drops" or drops_only:
            order_sql = "COALESCE(drop_at, s.last_seen_at) DESC, s.id DESC"
        else:
            order_sql = "s.first_seen_at DESC, s.id DESC"

        clamped_limit = max(1, min(int(limit), 300))
        sql_limit = 400 if region_filter else clamped_limit

        where_sql = " AND ".join(conditions)
        sql = f"""
            SELECT s.id, s.title, s.price, s.currency, s.url, s.city, s.region,
                   s.photo_url, s.target_name, s.is_local, s.created_time,
                   s.first_seen_at, s.last_seen_at,
                   (
                       SELECT ph.old_price
                       FROM price_history ph
                       WHERE ph.offer_id = s.id
                       ORDER BY ph.id DESC
                       LIMIT 1
                   ) AS old_price,
                   (
                       SELECT ph.changed_at
                       FROM price_history ph
                       WHERE ph.offer_id = s.id
                       ORDER BY ph.id DESC
                       LIMIT 1
                   ) AS drop_at
            FROM seen_offers s
            WHERE {where_sql}
            ORDER BY {order_sql}
            LIMIT ?
        """
        params.append(sql_limit)

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(sql, params)
            rows = [dict(row) for row in cursor.fetchall()]

        if region_filter:
            rows = [
                row
                for row in rows
                if offer_matches_region(row.get("region"), row.get("city"), region_filter)
            ]

        return rows[:clamped_limit]

    def get_offer_by_id(self, offer_id: int) -> dict | None:
        """Retrieves a single offer by ID."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM seen_offers WHERE id = ?", (offer_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def add_favorite(self, offer_id: int, chat_id: int = 0) -> tuple[bool, str]:
        """Adds an offer to a user's favorites list."""
        now_iso = datetime.now(UTC).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id FROM favorites WHERE chat_id = ? AND offer_id = ?",
                (chat_id, offer_id),
            )
            if cursor.fetchone() is not None:
                return False, "Оголошення вже є у списку обраних."

            cursor.execute("SELECT * FROM seen_offers WHERE id = ?", (offer_id,))
            row = cursor.fetchone()
            if not row:
                return False, "Оголошення не знайдено в базі."

            cursor.execute(
                """
                INSERT INTO favorites (chat_id, offer_id, title, price, currency, url, city, added_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    row["id"],
                    row["title"],
                    row["price"],
                    row["currency"],
                    row["url"],
                    row["city"],
                    now_iso,
                ),
            )
            conn.commit()
            return True, "Оголошення успішно збережено в обране!"

    def remove_favorite(self, offer_id: int, chat_id: int = 0) -> bool:
        """Removes an offer from a user's favorites."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "DELETE FROM favorites WHERE chat_id = ? AND offer_id = ?",
                (chat_id, offer_id),
            )
            conn.commit()
            return cursor.rowcount > 0

    def get_favorites(self, limit: int = 20, chat_id: int | None = None) -> list[dict]:
        """Returns bookmarked offers with updated prices (scoped by chat_id if provided)."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            if chat_id is None:
                cursor.execute(
                    """
                    SELECT f.id, f.chat_id, f.offer_id, f.title, s.price, f.currency, f.url, f.city, f.added_at
                    FROM favorites f
                    LEFT JOIN seen_offers s ON f.offer_id = s.id
                    ORDER BY f.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                )
            else:
                cursor.execute(
                    """
                    SELECT f.id, f.chat_id, f.offer_id, f.title, s.price, f.currency, f.url, f.city, f.added_at
                    FROM favorites f
                    LEFT JOIN seen_offers s ON f.offer_id = s.id
                    WHERE f.chat_id = ?
                    ORDER BY f.id DESC
                    LIMIT ?
                    """,
                    (chat_id, limit),
                )
            return [dict(row) for row in cursor.fetchall()]

    @staticmethod
    def _build_currency_filter(currency: str | None) -> tuple[str, list[str]]:
        if currency in (None, "UAH", "грн"):
            return "(currency IS NULL OR currency IN ('UAH', 'грн'))", []
        return "currency = ?", [currency]

    @staticmethod
    def _compute_price_stats(prices: list[int], query: str, model_key: str | None) -> dict:
        count = len(prices)
        min_price = prices[0]
        max_price = prices[-1]
        avg_price = round(sum(prices) / count)
        median_price = round(statistics.median(prices))
        target_buy_price = round(median_price * 0.82)
        est_margin = max(0, median_price - target_buy_price)
        return {
            "query": query,
            "model_key": model_key,
            "sample_count": count,
            "min_price": min_price,
            "max_price": max_price,
            "avg_price": avg_price,
            "median_price": median_price,
            "target_buy_price": target_buy_price,
            "estimated_margin": est_margin,
        }

    def get_model_market_statistics(
        self,
        model_key: str,
        currency: str | None = "UAH",
        min_samples: int = 2,
    ) -> dict | None:
        """Computes exact market statistics grouped by canonical model_key."""
        if not model_key:
            return None

        currency_clause, currency_params = self._build_currency_filter(currency)
        sql = f"""
            SELECT price FROM seen_offers
            WHERE price IS NOT NULL AND price > 100 AND {currency_clause} AND model_key = ?
            ORDER BY price ASC
        """
        params: list[object] = [*currency_params, model_key]

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(sql, params)
            rows = cursor.fetchall()

        prices = [row["price"] for row in rows]
        if len(prices) < min_samples:
            return None

        return self._compute_price_stats(prices, query=model_key, model_key=model_key)

    def get_market_statistics(self, query: str, currency: str | None = "UAH") -> dict | None:
        """Computes market statistics using exact model_key when recognized, or keyword search for generic queries."""
        canonical = extract_model_key(query)
        if canonical is not None:
            stats = self.get_model_market_statistics(canonical, currency=currency, min_samples=2)
            if stats is not None:
                stats["query"] = query
            return stats

        words = [
            w.strip().lower()
            for w in query.split()
            if len(w.strip()) >= 2 or w.strip().isdigit()
        ]
        if not words:
            return None

        clauses = " AND ".join(["ulower(title) LIKE ?" for _ in words])
        currency_clause, currency_params = self._build_currency_filter(currency)
        params: list[object] = [*currency_params, *[f"%{w}%" for w in words]]

        sql = f"""
            SELECT price FROM seen_offers
            WHERE price IS NOT NULL AND price > 100 AND {currency_clause} AND {clauses}
            ORDER BY price ASC
        """

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(sql, params)
            rows = cursor.fetchall()

        prices = [row["price"] for row in rows]
        if len(prices) < 2:
            return None

        return self._compute_price_stats(prices, query=query, model_key=None)

    def get_stats(self, chat_id: int | None = None) -> dict[str, int]:
        """Returns statistics about tracked offers and subscribers."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM seen_offers")
            total_offers = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM price_history")
            total_price_drops = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM favorites")
            total_favorites = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM subscribers")
            total_subscribers = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM subscribers WHERE is_active = 1")
            active_subscribers = cursor.fetchone()[0]

            user_favorites = total_favorites
            if chat_id is not None:
                cursor.execute("SELECT COUNT(*) FROM favorites WHERE chat_id = ?", (chat_id,))
                user_favorites = cursor.fetchone()[0]

            return {
                "total_offers": total_offers,
                "total_price_drops": total_price_drops,
                "total_favorites": total_favorites,
                "user_favorites": user_favorites,
                "total_subscribers": total_subscribers,
                "active_subscribers": active_subscribers,
            }
