"""
Automated deal valuation, liquidity scoring, and resale profit estimation engine.
"""

from __future__ import annotations

import re

from pydantic import BaseModel

from model_classifier import (
    clean_title_for_stats,
    extract_model_key,
    format_model_label,
)
from models import Offer
from storage import Storage

__all__ = [
    "DealValuation",
    "DealValuator",
    "clean_title_for_stats",
    "extract_model_key",
    "format_model_label",
]


class DealValuation(BaseModel):
    model_key: str | None = None
    model_label: str | None = None
    sample_count: int = 0
    market_price: int
    discount_pct: float
    quick_resale_price: int
    normal_resale_price: int
    estimated_profit: int
    liquidity_score: float
    liquidity_label: str
    verdict: str


HIGH_LIQUIDITY_PATTERNS = [
    (r"\biphone\s*(1[3-7])\b", 9.6, "Дуже висока 🚀 (1-2 дні)"),
    (r"\biphone\s*(1[1-2])\b", 9.2, "Висока ⚡ (2-4 дні)"),
    (r"\bplaystation\s*5\b|\bps5\b", 9.5, "Дуже висока 🚀 (1-3 дні)"),
    (r"\bplaystation\s*4\b|\bps4\b", 8.7, "Висока ⚡ (2-4 дні)"),
    (r"\bsteam\s*deck\b", 9.0, "Висока ⚡ (2-4 дні)"),
    (r"\bmacbook\s*(air|pro)?\s*(m[1-5])\b", 9.1, "Висока ⚡ (2-5 днів)"),
    (r"\becoflow\b|\bbluetti\b", 9.3, "Дуже висока 🔥 (1-3 дні)"),
    (r"\bairpods\s*pro\b|\bairpods\s*max\b", 9.2, "Висока ⚡ (1-3 дні)"),
    (r"\bnintendo\s*switch\s*oled\b", 8.8, "Висока ⚡ (3-5 днів)"),
    (r"\brtx\s*(30[6-8]0|40[6-8]0)\b", 8.9, "Висока ⚡ (2-4 дні)"),
    (r"\bipad\s*(air|pro|mini)?\b", 8.2, "Середня-висока ⚖️ (4-7 днів)"),
    (r"\bapple\s*watch\b", 7.8, "Середня ⚖️ (5-8 днів)"),
]


class DealValuator:
    def __init__(self, storage: Storage):
        self.storage = storage

    def estimate_liquidity(self, title: str) -> tuple[float, str]:
        """Estimates liquidity score (1.0 to 10.0) based on title patterns."""
        title_lower = title.lower()
        for pattern, score, label in HIGH_LIQUIDITY_PATTERNS:
            if re.search(pattern, title_lower):
                return score, label
        return 7.0, "Помірна ⚖️ (1-2 тижні)"

    def evaluate(self, offer: Offer) -> DealValuation | None:
        """
        Analyzes the offer price strictly against other listings with the same canonical model_key.
        Returns valuation metrics: discount %, resale price, profit, and liquidity.
        """
        if not offer.price or offer.price <= 0:
            return None

        model_key = extract_model_key(offer.title)
        model_label = format_model_label(model_key)
        offer.model_key = model_key
        offer.model_label = model_label

        if not model_key:
            offer.market_sample_count = 0
            return None

        stats = self.storage.get_model_market_statistics(
            model_key,
            currency=offer.currency,
            min_samples=1,
        )
        sample_count = stats["sample_count"] if stats else 0
        offer.market_sample_count = sample_count

        if not stats or sample_count < 3:
            return None

        market_price = stats["median_price"]
        discount_pct = round(((market_price - offer.price) / market_price) * 100, 1)
        quick_resale = round(market_price * 0.94)
        normal_resale = market_price
        estimated_profit = quick_resale - offer.price

        liquidity_score, liquidity_label = self.estimate_liquidity(offer.title)

        if discount_pct >= 20 and estimated_profit >= 2500:
            verdict = "🔥 ТОП ПРОПОЗИЦІЯ (Високий прибуток!)"
        elif discount_pct >= 12 and estimated_profit >= 1500:
            verdict = "⭐ ВИГІДНА ЦІНА (Гарна маржа)"
        elif discount_pct > 0:
            verdict = "👍 Трохи дешевше ринку"
        else:
            verdict = "⚖️ По ринку або вище"

        valuation = DealValuation(
            model_key=model_key,
            model_label=model_label,
            sample_count=sample_count,
            market_price=market_price,
            discount_pct=discount_pct,
            quick_resale_price=quick_resale,
            normal_resale_price=normal_resale,
            estimated_profit=estimated_profit,
            liquidity_score=liquidity_score,
            liquidity_label=liquidity_label,
            verdict=verdict,
        )

        offer.market_price = market_price
        offer.discount_pct = discount_pct
        offer.resale_price = quick_resale
        offer.estimated_profit = estimated_profit
        offer.liquidity_score = liquidity_score
        offer.liquidity_label = liquidity_label
        offer.deal_verdict = verdict

        return valuation
