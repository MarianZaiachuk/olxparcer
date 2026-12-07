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

from models import Offer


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
                    is_local INTEGER NOT NULL DEFAULT 0,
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
            if "is_local" not in offer_columns:
                cursor.execute("ALTER TABLE seen_offers ADD COLUMN is_local INTEGER NOT NULL DEFAULT 0")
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
                    min_discount REAL NOT NULL DEFAULT 0.0,
                    selected_targets TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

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
                "CREATE INDEX IF NOT EXISTS idx_favorites_offer_id ON favorites(offer_id)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_favorites_chat_id ON favorites(chat_id)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_subscribers_active ON subscribers(is_active)"
            )
            conn.commit()

    def _row_to_subscriber(self, row: sqlite3.Row) -> dict:
        raw_targets = row["selected_targets"]
        selected_targets = json.loads(raw_targets) if raw_targets else None
        return {
            "chat_id": int(row["chat_id"]),
            "username": row["username"],
            "first_name": row["first_name"],
            "is_active": bool(row["is_active"]),
            "local_only": bool(row["local_only"]),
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
                        chat_id, username, first_name, is_active, local_only, min_discount,
                        selected_targets, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 0, 0.0, NULL, ?, ?)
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

    def toggle_subscriber_local_only(self, chat_id: int) -> bool:
        now_iso = datetime.now(UTC).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT local_only FROM subscribers WHERE chat_id = ?", (chat_id,))
            row = cursor.fetchone()
            new_val = 0 if (row and row["local_only"]) else 1
            cursor.execute(
                "UPDATE subscribers SET local_only = ?, updated_at = ? WHERE chat_id = ?",
                (new_val, now_iso, chat_id),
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
                "UPDATE subscribers SET selected_targets = NULL, local_only = 0, min_discount = 0.0, updated_at = ? WHERE chat_id = ?",
                (now_iso, chat_id),
            )
            conn.commit()

    def update_subscriber_preferences(
        self,
        chat_id: int,
        *,
        is_active: bool | None = None,
        local_only: bool | None = None,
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
                SET is_active = ?, local_only = ?, min_discount = ?, selected_targets = ?, updated_at = ?
                WHERE chat_id = ?
                """,
                (next_active, next_local, next_discount, next_targets, now_iso, chat_id),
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

        if subscriber.get("local_only") and not offer.is_local:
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

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, price FROM seen_offers WHERE id = ?", (offer.id,))
            row = cursor.fetchone()

            if row is None:
                cursor.execute(
                    """
                    INSERT INTO seen_offers (
                        id, title, price, currency, url, city, region, photo_url, target_name, is_local, first_seen_at, last_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        local_flag,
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
                            is_local = ?
                        WHERE id = ?
                        """,
                        (offer.price, now_iso, offer.title, offer.photo_url, target_name, local_flag, offer.id),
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
                            is_local = ?
                        WHERE id = ?
                        """,
                        (offer.price, now_iso, offer.title, offer.photo_url, target_name, local_flag, offer.id),
                    )
                    conn.commit()
                    return False, None

            cursor.execute(
                """
                UPDATE seen_offers
                SET last_seen_at = ?,
                    photo_url = COALESCE(?, photo_url),
                    target_name = COALESCE(?, target_name),
                    is_local = ?
                WHERE id = ?
                """,
                (now_iso, offer.photo_url, target_name, local_flag, offer.id),
            )
            conn.commit()
            return False, None

    def get_recent_offers(
        self,
        limit: int = 40,
        query: str | None = None,
        target_name: str | None = None,
        local_only: bool = False,
    ) -> list[dict]:
        """Returns recent tracked offers optionally filtered by search text, target category, or locality."""
        conditions: list[str] = ["s.price IS NOT NULL"]
        params: list[object] = []

        if query:
            for word in [w.strip().lower() for w in query.split() if len(w.strip()) >= 2]:
                conditions.append("ulower(s.title) LIKE ?")
                params.append(f"%{word}%")

        if target_name:
            conditions.append("s.target_name = ?")
            params.append(target_name)

        if local_only:
            conditions.append("s.is_local = 1")

        where_sql = " AND ".join(conditions)
        sql = f"""
            SELECT s.id, s.title, s.price, s.currency, s.url, s.city, s.region,
                   s.photo_url, s.target_name, s.is_local, s.first_seen_at, s.last_seen_at,
                   (
                       SELECT ph.old_price
                       FROM price_history ph
                       WHERE ph.offer_id = s.id
                       ORDER BY ph.id DESC
                       LIMIT 1
                   ) AS old_price
            FROM seen_offers s
            WHERE {where_sql}
            ORDER BY s.last_seen_at DESC, s.id DESC
            LIMIT ?
        """
        params.append(max(1, min(int(limit), 100)))

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(sql, params)
            return [dict(row) for row in cursor.fetchall()]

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

    def get_market_statistics(self, query: str, currency: str | None = "UAH") -> dict | None:
        """Computes market statistics across all seen offers matching search keywords."""
        words = [w.strip().lower() for w in query.split() if len(w.strip()) >= 2]
        if not words:
            return None

        clauses = " AND ".join(["ulower(title) LIKE ?" for _ in words])
        params: list[str] = [f"%{w}%" for w in words]

        if currency in (None, "UAH", "грн"):
            currency_clause = "(currency IS NULL OR currency IN ('UAH', 'грн'))"
        else:
            currency_clause = "currency = ?"
            params.append(currency)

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
        count = len(prices)
        if count < 2:
            return None

        min_price = prices[0]
        max_price = prices[-1]
        avg_price = round(sum(prices) / count)
        median_price = round(statistics.median(prices))
        target_buy_price = round(median_price * 0.82)
        est_margin = max(0, median_price - target_buy_price)

        return {
            "query": query,
            "sample_count": count,
            "min_price": min_price,
            "max_price": max_price,
            "avg_price": avg_price,
            "median_price": median_price,
            "target_buy_price": target_buy_price,
            "estimated_margin": est_margin,
        }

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
