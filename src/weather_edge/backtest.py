from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .http import HttpError, parse_json_maybe
from .models import WeatherEvent, WeatherMarket
from .polymarket import fetch_event_by_slug


@dataclass(frozen=True)
class PredictionRecord:
    captured_at: str | None
    event_slug: str
    market_slug: str
    event_title: str
    market_question: str
    market_url: str
    station_code: str
    target_date: str
    metric: str
    band_label: str
    model_probability: float
    market_probability: float
    edge: float
    best_bid: float | None = None
    best_ask: float | None = None
    liquidity: float | None = None
    risk_flags: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SettledPrediction:
    prediction: PredictionRecord
    actual_yes: int
    brier: float
    market_brier: float
    profit_per_share: float
    roi: float | None

    @property
    def hit(self) -> bool:
        return (self.prediction.model_probability >= 0.5) == bool(self.actual_yes)


@dataclass(frozen=True)
class BacktestReport:
    settled: list[SettledPrediction]
    unresolved: list[PredictionRecord]
    missing: list[PredictionRecord]
    dedupe_mode: str
    errors: list[str] = field(default_factory=list)


def load_history(path: str) -> list[PredictionRecord]:
    records: list[PredictionRecord] = []
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            snapshot = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSONL at line {line_number}: {exc}") from exc
        captured_at = snapshot.get("captured_at")
        for row in snapshot.get("results", []) or []:
            record = prediction_from_row(row, captured_at)
            if record:
                records.append(record)
    return records


def prediction_from_row(row: dict[str, Any], captured_at: str | None) -> PredictionRecord | None:
    event_slug = str(row.get("event_slug") or "")
    market_slug = str(row.get("market_slug") or "") or market_slug_from_url(
        str(row.get("market_url") or "")
    )
    if not event_slug or not market_slug:
        return None
    try:
        model_probability = float(row["model_probability"])
        market_probability = float(row["market_probability"])
        edge = float(row["edge"])
    except (KeyError, TypeError, ValueError):
        return None

    risk_flags = row.get("risk_flags") or []
    if isinstance(risk_flags, str):
        risk_flags = [item for item in risk_flags.split(",") if item]

    return PredictionRecord(
        captured_at=captured_at,
        event_slug=event_slug,
        market_slug=market_slug,
        event_title=str(row.get("event_title") or ""),
        market_question=str(row.get("market_question") or ""),
        market_url=str(row.get("market_url") or ""),
        station_code=str(row.get("station_code") or ""),
        target_date=str(row.get("target_date") or ""),
        metric=str(row.get("metric") or ""),
        band_label=str(row.get("band_label") or ""),
        model_probability=model_probability,
        market_probability=market_probability,
        edge=edge,
        best_bid=optional_float(row.get("best_bid")),
        best_ask=optional_float(row.get("best_ask")),
        liquidity=optional_float(row.get("liquidity")),
        risk_flags=list(risk_flags),
    )


def dedupe_predictions(records: list[PredictionRecord], mode: str) -> list[PredictionRecord]:
    if mode == "none":
        return records
    if mode not in {"first", "latest"}:
        raise ValueError("dedupe mode must be one of: first, latest, none")

    selected: dict[str, PredictionRecord] = {}
    for record in records:
        key = record.market_slug
        if mode == "first":
            selected.setdefault(key, record)
        else:
            selected[key] = record
    return list(selected.values())


def filter_prediction_records(
    records: list[PredictionRecord],
    min_edge: float | None = None,
    max_spread: float | None = None,
    no_same_day: bool = False,
    no_thin_liquidity: bool = False,
) -> list[PredictionRecord]:
    filtered = []
    for record in records:
        if min_edge is not None and record.edge < min_edge:
            continue
        if no_same_day and "same_day" in record.risk_flags:
            continue
        if no_thin_liquidity and "thin_liquidity" in record.risk_flags:
            continue
        if max_spread is not None:
            if record.best_bid is None or record.best_ask is None:
                continue
            if record.best_ask - record.best_bid > max_spread:
                continue
        filtered.append(record)
    return filtered


def run_backtest(records: list[PredictionRecord]) -> BacktestReport:
    event_cache: dict[str, WeatherEvent | None] = {}
    settled: list[SettledPrediction] = []
    unresolved: list[PredictionRecord] = []
    missing: list[PredictionRecord] = []
    errors: list[str] = []

    for record in records:
        if record.event_slug not in event_cache:
            try:
                event_cache[record.event_slug] = fetch_event_by_slug(record.event_slug)
            except HttpError as exc:
                event_cache[record.event_slug] = None
                errors.append(f"{record.event_slug}: {exc}")
        event = event_cache[record.event_slug]
        if event is None:
            missing.append(record)
            continue

        market = next((item for item in event.markets if item.slug == record.market_slug), None)
        if market is None:
            missing.append(record)
            continue

        actual_yes = resolved_yes(market)
        if actual_yes is None:
            unresolved.append(record)
            continue

        brier = (record.model_probability - actual_yes) ** 2
        market_brier = (record.market_probability - actual_yes) ** 2
        profit_per_share = actual_yes - record.market_probability
        roi = (
            profit_per_share / record.market_probability
            if record.market_probability > 0
            else None
        )
        settled.append(
            SettledPrediction(
                prediction=record,
                actual_yes=actual_yes,
                brier=brier,
                market_brier=market_brier,
                profit_per_share=profit_per_share,
                roi=roi,
            )
        )

    return BacktestReport(
        settled=settled,
        unresolved=unresolved,
        missing=missing,
        dedupe_mode="",
        errors=errors,
    )


def resolved_yes(market: WeatherMarket) -> int | None:
    status = str(market.raw.get("umaResolutionStatus") or "").lower()
    closed = bool(market.raw.get("closed"))
    if not closed and status != "resolved":
        return None

    prices = parse_json_maybe(market.raw.get("outcomePrices"), [])
    if not isinstance(prices, list) or not prices:
        return None
    try:
        yes_price = float(prices[0])
    except (TypeError, ValueError):
        return None
    if yes_price >= 0.99:
        return 1
    if yes_price <= 0.01:
        return 0
    return None


def summarize(report: BacktestReport, edge_bins: list[float]) -> dict[str, Any]:
    settled = report.settled
    brier_score = average([item.brier for item in settled])
    market_brier_score = average([item.market_brier for item in settled])
    hit_rate = average([1.0 if item.hit else 0.0 for item in settled])
    avg_profit_per_share = average([item.profit_per_share for item in settled])
    avg_roi = average([item.roi for item in settled if item.roi is not None])
    summary: dict[str, Any] = {
        "settled_count": len(settled),
        "unresolved_count": len(report.unresolved),
        "missing_count": len(report.missing),
        "settled_rate": settled_rate(report),
        "brier_score": brier_score,
        "market_brier_score": market_brier_score,
        "hit_rate": hit_rate,
        "avg_profit_per_share": avg_profit_per_share,
        "avg_roi": avg_roi,
        "edge_bins": summarize_bins(settled, edge_bins),
        "error_count": len(report.errors),
        "evidence_status": evidence_status(len(settled)),
        "profitability_status": profitability_status(len(settled), avg_profit_per_share),
    }
    return summary


def summarize_bins(settled: list[SettledPrediction], thresholds: list[float]) -> list[dict[str, Any]]:
    bins: list[dict[str, Any]] = []
    ordered = sorted(set(thresholds))
    for index, low in enumerate(ordered):
        high = ordered[index + 1] if index + 1 < len(ordered) else None
        if high is None:
            bucket = [item for item in settled if item.prediction.edge >= low]
            label = f">={low:.0%}"
        else:
            bucket = [
                item
                for item in settled
                if item.prediction.edge >= low and item.prediction.edge < high
            ]
            label = f"{low:.0%}-{high:.0%}"
        bins.append(
            {
                "edge_bin": label,
                "count": len(bucket),
                "brier_score": average([item.brier for item in bucket]),
                "hit_rate": average([1.0 if item.hit else 0.0 for item in bucket]),
                "avg_profit_per_share": average([item.profit_per_share for item in bucket]),
                "avg_roi": average([item.roi for item in bucket if item.roi is not None]),
            }
        )
    return bins


def settled_rows(report: BacktestReport) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in report.settled:
        prediction = item.prediction
        rows.append(
            {
                "captured_at": prediction.captured_at,
                "event_slug": prediction.event_slug,
                "market_slug": prediction.market_slug,
                "station_code": prediction.station_code,
                "target_date": prediction.target_date,
                "metric": prediction.metric,
                "band_label": prediction.band_label,
                "model_probability": prediction.model_probability,
                "market_probability": prediction.market_probability,
                "edge": prediction.edge,
                "actual_yes": item.actual_yes,
                "brier": item.brier,
                "market_brier": item.market_brier,
                "hit": item.hit,
                "profit_per_share": item.profit_per_share,
                "roi": item.roi,
                "risk_flags": ",".join(prediction.risk_flags),
                "market_url": prediction.market_url,
            }
        )
    return rows


def market_slug_from_url(url: str) -> str:
    parsed = urlparse(url)
    tid = parse_qs(parsed.query).get("tid")
    return tid[0] if tid else ""


def average(values: list[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def settled_rate(report: BacktestReport) -> float | None:
    total = len(report.settled) + len(report.unresolved) + len(report.missing)
    if total == 0:
        return None
    return len(report.settled) / total


def evidence_status(settled_count: int) -> str:
    if settled_count == 0:
        return "no_settled_samples"
    if settled_count < 30:
        return "insufficient_samples"
    return "usable_sample"


def profitability_status(settled_count: int, avg_profit_per_share: float | None) -> str:
    if evidence_status(settled_count) != "usable_sample":
        return "not_enough_data"
    if avg_profit_per_share is None:
        return "unknown"
    return "profitable_sample" if avg_profit_per_share > 0 else "unprofitable_sample"


def optional_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None
