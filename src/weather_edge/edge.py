from __future__ import annotations

from .models import EdgeResult, Station, WeatherEvent
from .weather import DailyDistribution, fetch_daily_distribution


def score_event(
    event: WeatherEvent,
    station: Station,
    model: str,
    forecast_days: int,
    price_field: str,
    min_edge: float,
    min_model_probability: float,
    only_accepting_orders: bool,
) -> tuple[list[EdgeResult], str | None]:
    if not event.target_date:
        return [], "missing target date"
    if event.metric not in {"high", "low"}:
        return [], "unsupported temperature metric"
    if not event.unit:
        return [], "missing temperature unit"

    distribution = fetch_daily_distribution(
        station=station,
        target_date=event.target_date,
        metric=event.metric,
        unit=event.unit,
        model=model,
        forecast_days=forecast_days,
    )
    if not distribution.values:
        return [], f"no ensemble data for {event.target_date}"

    results = score_markets(
        event=event,
        station=station,
        distribution=distribution,
        price_field=price_field,
        min_edge=min_edge,
        min_model_probability=min_model_probability,
        only_accepting_orders=only_accepting_orders,
    )
    return results, None


def score_markets(
    event: WeatherEvent,
    station: Station,
    distribution: DailyDistribution,
    price_field: str,
    min_edge: float,
    min_model_probability: float,
    only_accepting_orders: bool,
    base_risk_flags: list[str] | None = None,
) -> list[EdgeResult]:
    results: list[EdgeResult] = []
    for market in event.markets:
        if only_accepting_orders and not market.accepting_orders:
            continue
        market_probability = market.market_probability(price_field)
        if market_probability is None:
            continue
        model_probability = distribution.probability(market.band)
        edge = model_probability - market_probability
        if edge < min_edge or model_probability < min_model_probability:
            continue
        risk_flags = list(base_risk_flags or [])
        if market.best_bid is not None and market.best_ask is not None:
            if market.best_ask - market.best_bid >= 0.05:
                risk_flags.append("wide_spread")
        if market.liquidity is not None and market.liquidity < 1000:
            risk_flags.append("thin_liquidity")
        results.append(
            EdgeResult(
                event_title=event.title,
                event_slug=event.slug,
                market_question=market.question,
                market_url=market.url,
                market_slug=market.slug,
                station_code=station.code,
                target_date=event.target_date or "",
                metric=event.metric,
                band_label=market.band.label,
                model_probability=model_probability,
                market_probability=market_probability,
                edge=edge,
                expected_value_per_share=edge,
                best_bid=market.best_bid,
                best_ask=market.best_ask,
                liquidity=market.liquidity,
                sample_size=distribution.sample_size,
                risk_flags=risk_flags,
            )
        )
    return sorted(results, key=lambda item: item.edge, reverse=True)
