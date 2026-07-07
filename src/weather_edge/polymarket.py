from __future__ import annotations

import re
from typing import Any

from .http import get_json, parse_json_maybe
from .models import TemperatureBand, WeatherEvent, WeatherMarket

GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
POLYMARKET_EVENT_URL = "https://polymarket.com/event/{slug}"
POLYMARKET_MARKET_URL = "https://polymarket.com/event/{event_slug}?tid={market_slug}"

MONTHS = {
    "january": "01",
    "february": "02",
    "march": "03",
    "april": "04",
    "may": "05",
    "june": "06",
    "july": "07",
    "august": "08",
    "september": "09",
    "october": "10",
    "november": "11",
    "december": "12",
}


def fetch_daily_temperature_events(limit: int = 12) -> list[WeatherEvent]:
    data = get_json(
        GAMMA_EVENTS_URL,
        {
            "active": "true",
            "closed": "false",
            "limit": limit,
            "tag_slug": "daily-temperature",
        },
    )
    events = _normalize_collection(data)
    parsed = [parse_weather_event(item) for item in events]
    return [event for event in parsed if event.markets]


def fetch_event_by_slug(slug: str) -> WeatherEvent | None:
    data = get_json(GAMMA_EVENTS_URL, {"slug": slug})
    events = _normalize_collection(data)
    if not events:
        return None
    return parse_weather_event(events[0])


def parse_weather_event(item: dict[str, Any]) -> WeatherEvent:
    title = clean_text(item.get("title", ""))
    slug = item.get("slug", "")
    description = clean_text(item.get("description", ""))
    resolution_source = item.get("resolutionSource", "") or ""
    unit = infer_unit(description, item)
    metric = infer_metric(title, description)
    target_date = item.get("eventDate") or infer_date(slug, title, description)
    station_code = infer_station_code(resolution_source, description)
    station_name = infer_station_name(description)
    event_url = POLYMARKET_EVENT_URL.format(slug=slug)

    markets = []
    for market in item.get("markets", []) or []:
        if not isinstance(market, dict):
            continue
        parsed_market = parse_weather_market(market, event_slug=slug, unit=unit)
        if parsed_market:
            markets.append(parsed_market)

    return WeatherEvent(
        title=title,
        slug=slug,
        url=event_url,
        description=description,
        resolution_source=resolution_source,
        station_code=station_code,
        station_name=station_name,
        target_date=target_date,
        metric=metric,
        unit=unit,
        closed=bool(item.get("closed")),
        markets=markets,
        raw=item,
    )


def parse_weather_market(
    item: dict[str, Any], event_slug: str, unit: str | None
) -> WeatherMarket | None:
    question = clean_text(item.get("question", ""))
    slug = item.get("slug", "")
    label = clean_text(item.get("groupItemTitle") or question)
    band = parse_temperature_band(label, unit) or parse_temperature_band(question, unit)
    if not band:
        return None

    prices = parse_json_maybe(item.get("outcomePrices"), [])
    yes_price = to_float(prices[0]) if prices else None
    url = POLYMARKET_MARKET_URL.format(event_slug=event_slug, market_slug=slug)
    return WeatherMarket(
        question=question,
        slug=slug,
        url=url,
        band=band,
        yes_price=yes_price,
        best_bid=to_float(item.get("bestBid")),
        best_ask=to_float(item.get("bestAsk")),
        last_trade_price=to_float(item.get("lastTradePrice")),
        liquidity=to_float(item.get("liquidityNum") or item.get("liquidity")),
        accepting_orders=bool(item.get("acceptingOrders")),
        raw=item,
    )


def parse_temperature_band(text: str, default_unit: str | None) -> TemperatureBand | None:
    text = clean_text(text)
    unit = infer_unit_from_text(text) or default_unit
    compact = text.lower().replace("degrees", "").replace("degree", "")
    compact = compact.replace("fahrenheit", "f").replace("celsius", "c")

    between = re.search(
        r"(?:between\s*)?(-?\d+(?:\.\d+)?)\s*(?:-|to)\s*(-?\d+(?:\.\d+)?)\s*°?\s*([cf])?",
        compact,
    )
    if between:
        low = float(between.group(1))
        high = float(between.group(2))
        return TemperatureBand(
            label=text,
            unit=(between.group(3) or unit or "").upper(),
            min_value=min(low, high),
            max_value=max(low, high),
        )

    below = re.search(
        r"(-?\d+(?:\.\d+)?)\s*°?\s*([cf])?\s*(?:or\s+below|or\s+lower|below|orbelow)",
        compact,
    )
    if below:
        return TemperatureBand(
            label=text,
            unit=(below.group(2) or unit or "").upper(),
            max_value=float(below.group(1)),
        )

    above = re.search(
        r"(-?\d+(?:\.\d+)?)\s*°?\s*([cf])?\s*(?:or\s+higher|or\s+above|higher|above|orhigher)",
        compact,
    )
    if above:
        return TemperatureBand(
            label=text,
            unit=(above.group(2) or unit or "").upper(),
            min_value=float(above.group(1)),
        )

    exact = re.search(r"(-?\d+(?:\.\d+)?)\s*°?\s*([cf])\b", compact)
    if exact:
        value = float(exact.group(1))
        return TemperatureBand(
            label=text,
            unit=exact.group(2).upper(),
            min_value=value,
            max_value=value,
        )

    return None


def clean_text(value: Any) -> str:
    text = str(value or "")
    return (
        text.replace("\u00c2\u00b0", "\u00b0")
        .replace("\u00c2", "")
        .replace("\u2019", "'")
        .replace("\u2018", "'")
        .strip()
    )


def infer_metric(title: str, description: str) -> str:
    text = f"{title} {description}".lower()
    if "lowest temperature" in text:
        return "low"
    if "highest temperature" in text:
        return "high"
    return "unknown"


def infer_unit(description: str, item: dict[str, Any]) -> str | None:
    unit = infer_unit_from_text(description)
    if unit:
        return unit
    for market in item.get("markets", []) or []:
        if isinstance(market, dict):
            unit = infer_unit_from_text(market.get("groupItemTitle") or "")
            if unit:
                return unit
    return None


def infer_unit_from_text(text: str) -> str | None:
    text = clean_text(text).lower()
    explicit = re.search(r"\bdegrees\s+(celsius|fahrenheit)\b", text)
    if explicit:
        return "C" if explicit.group(1) == "celsius" else "F"

    symbol = re.search(r"\u00b0\s*([cf])\b", text)
    if symbol:
        return symbol.group(1).upper()

    if "celsius" in text:
        return "C"
    if "fahrenheit" in text:
        return "F"
    return None


def infer_date(slug: str, title: str, description: str) -> str | None:
    match = re.search(
        r"on-(january|february|march|april|may|june|july|august|september|october|november|december)-(\d{1,2})-(\d{4})",
        slug,
        flags=re.IGNORECASE,
    )
    if match:
        month = MONTHS[match.group(1).lower()]
        return f"{match.group(3)}-{month}-{int(match.group(2)):02d}"

    text = f"{title} {description}"
    iso = re.search(r"\b(20\d{2})-(\d{2})-(\d{2})\b", text)
    if iso:
        return iso.group(0)
    return None


def infer_station_code(resolution_source: str, description: str) -> str | None:
    text = f"{resolution_source} {description}"
    if "Hong Kong Observatory" in text:
        return "HKO"
    matches = re.findall(r"\b([A-Z0-9]{4})\b", text)
    # Wunderground station IDs in these markets are usually four characters,
    # such as ZSPD, KLGA, CYYZ. Prefer codes that appear at the URL tail.
    url_tail = re.search(r"/([A-Z0-9]{4})(?:[/?#.\s]|$)", resolution_source)
    if url_tail:
        return url_tail.group(1).upper()
    return matches[-1].upper() if matches else None


def infer_station_name(description: str) -> str | None:
    match = re.search(r"recorded at the (.*?) Station", description, re.IGNORECASE)
    return clean_text(match.group(1)) if match else None


def to_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _normalize_collection(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("data", "value", "events"):
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []
