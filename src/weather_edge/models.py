from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Station:
    code: str
    name: str
    latitude: float
    longitude: float
    timezone: str = "auto"


@dataclass(frozen=True)
class TemperatureBand:
    label: str
    unit: str
    min_value: float | None = None
    max_value: float | None = None

    def contains(self, value: float) -> bool:
        rounded = round(value)
        if self.min_value is not None and rounded < self.min_value:
            return False
        if self.max_value is not None and rounded > self.max_value:
            return False
        return True


@dataclass
class WeatherMarket:
    question: str
    slug: str
    url: str
    band: TemperatureBand
    yes_price: float | None
    best_bid: float | None
    best_ask: float | None
    last_trade_price: float | None
    liquidity: float | None
    accepting_orders: bool
    raw: dict[str, Any] = field(repr=False)

    def market_probability(self, field_name: str = "bestAsk") -> float | None:
        value = {
            "bestBid": self.best_bid,
            "bestAsk": self.best_ask,
            "lastTradePrice": self.last_trade_price,
            "outcomePrice": self.yes_price,
        }.get(field_name)
        return value if value is not None else self.yes_price


@dataclass
class WeatherEvent:
    title: str
    slug: str
    url: str
    description: str
    resolution_source: str
    station_code: str | None
    station_name: str | None
    target_date: str | None
    metric: str
    unit: str | None
    closed: bool
    markets: list[WeatherMarket]
    raw: dict[str, Any] = field(repr=False)


@dataclass(frozen=True)
class EdgeResult:
    event_title: str
    event_slug: str
    market_question: str
    market_url: str
    market_slug: str
    station_code: str
    target_date: str
    metric: str
    band_label: str
    model_probability: float
    market_probability: float
    edge: float
    expected_value_per_share: float
    best_bid: float | None
    best_ask: float | None
    liquidity: float | None
    sample_size: int
    risk_flags: list[str] = field(default_factory=list)
