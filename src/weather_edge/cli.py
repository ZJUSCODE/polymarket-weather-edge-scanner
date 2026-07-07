from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timedelta, timezone
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .backtest import (
    dedupe_predictions,
    filter_prediction_records,
    load_history,
    run_backtest as execute_backtest,
    settled_rows,
    summarize,
)
from .config import load_config, stations_from_config
from .edge import score_markets
from .http import HttpError
from .models import Station
from .paper import summarize_paper_history
from .polymarket import fetch_daily_temperature_events, parse_weather_event
from .weather import DailyDistribution, fetch_daily_distribution


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "scan":
        run_scan(args)
    elif args.command == "list-events":
        run_list_events(args)
    elif args.command == "backtest":
        run_backtest(args)
    elif args.command == "demo":
        run_demo(args)
    elif args.command == "web":
        run_web(args)
    elif args.command == "paper-report":
        run_paper_report(args)
    else:
        parser.print_help()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="weather-edge",
        description="Read-only Polymarket daily temperature edge scanner.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to config JSON. Defaults are embedded; config.example.json is optional.",
    )
    sub = parser.add_subparsers(dest="command")

    scan = sub.add_parser("scan", help="Fetch live Polymarket markets and score edges.")
    scan.add_argument("--limit", type=int, default=None, help="Number of events to fetch.")
    scan.add_argument("--json", action="store_true", help="Print JSON instead of a table.")
    scan.add_argument("--out", default=None, help="Write results to .json or .csv.")
    scan.add_argument("--history", default=None, help="Append scan snapshot to JSONL history.")
    scan.add_argument("--top", type=int, default=None, help="Only show/write the top N rows.")
    scan.add_argument("--min-edge", type=float, default=None, help="Minimum edge, e.g. 0.05.")
    scan.add_argument(
        "--min-model-probability",
        type=float,
        default=None,
        help="Minimum model probability, e.g. 0.01.",
    )
    scan.add_argument(
        "--min-liquidity",
        type=float,
        default=None,
        help="Minimum event liquidity override.",
    )
    scan.add_argument(
        "--price-field",
        choices=["bestAsk", "bestBid", "lastTradePrice", "outcomePrice"],
        default=None,
        help="Market price field used as implied probability.",
    )
    scan.add_argument("--max-spread", type=float, default=None, help="Drop rows above spread.")
    scan.add_argument("--no-same-day", action="store_true", help="Drop same-day rows.")
    scan.add_argument("--no-thin-liquidity", action="store_true", help="Drop thin-liquidity rows.")
    scan.add_argument("--from-date", default=None, help="Earliest event date, YYYY-MM-DD.")
    scan.add_argument("--to-date", default=None, help="Latest event date, YYYY-MM-DD.")
    scan.add_argument(
        "--max-days-ahead",
        type=int,
        default=None,
        help="Latest date relative to today. Defaults to forecast_days - 1.",
    )
    scan.add_argument(
        "--include-past",
        action="store_true",
        help="Do not skip events before today.",
    )
    scan.add_argument(
        "--show-skipped", action="store_true", help="Print events that could not be scored."
    )

    listing = sub.add_parser("list-events", help="List parsed live daily temperature events.")
    listing.add_argument("--limit", type=int, default=None, help="Number of events to fetch.")
    listing.add_argument("--json", action="store_true", help="Print JSON instead of a table.")
    listing.add_argument("--from-date", default=None, help="Earliest event date, YYYY-MM-DD.")
    listing.add_argument("--to-date", default=None, help="Latest event date, YYYY-MM-DD.")
    listing.add_argument("--include-past", action="store_true", help="Show past event dates.")

    backtest = sub.add_parser(
        "backtest", help="Resolve logged predictions and compute calibration metrics."
    )
    backtest.add_argument("--history", required=True, help="JSONL scan history path.")
    backtest.add_argument(
        "--dedupe",
        choices=["latest", "first", "none"],
        default="latest",
        help="How to handle repeated predictions for the same market.",
    )
    backtest.add_argument(
        "--edge-bins",
        default="0,0.05,0.1,0.2,0.4",
        help="Comma-separated lower bounds for edge buckets.",
    )
    backtest.add_argument("--min-edge", type=float, default=None, help="Only backtest rows at or above this edge.")
    backtest.add_argument("--max-spread", type=float, default=None, help="Only backtest rows at or below this spread.")
    backtest.add_argument("--no-same-day", action="store_true", help="Drop same-day rows before backtesting.")
    backtest.add_argument("--no-thin-liquidity", action="store_true", help="Drop thin-liquidity rows before backtesting.")
    backtest.add_argument("--max-records", type=int, default=None, help="Limit records after filtering/dedupe.")
    backtest.add_argument("--json", action="store_true", help="Print JSON summary.")
    backtest.add_argument("--out", default=None, help="Write detailed settled rows to .csv or .json.")

    demo = sub.add_parser("demo", help="Run the scoring logic against an offline fixture.")
    demo.add_argument(
        "--fixture",
        default=str(Path(__file__).resolve().parents[2] / "examples" / "sample_event.json"),
        help="Path to an event fixture JSON.",
    )
    demo.add_argument("--json", action="store_true", help="Print JSON instead of a table.")

    web = sub.add_parser("web", help="Start a local browser dashboard.")
    web.add_argument("--host", default="127.0.0.1", help="Host interface to bind.")
    web.add_argument("--port", type=int, default=8765, help="Port to bind.")
    web.add_argument("--open", action="store_true", help="Open the dashboard in a browser.")

    paper = sub.add_parser("paper-report", help="Summarize paper trading snapshots.")
    paper.add_argument(
        "--history",
        default="logs/paper_trades.jsonl",
        help="Paper trading JSONL path.",
    )
    paper.add_argument("--json", action="store_true", help="Print JSON summary.")
    return parser


def run_web(args: argparse.Namespace) -> None:
    from .web import run_server

    run_server(
        config_path=args.config,
        host=args.host,
        port=args.port,
        open_browser=args.open,
    )


def run_paper_report(args: argparse.Namespace) -> None:
    summary = summarize_paper_history(args.history)
    if args.json:
        print(json.dumps(summary, indent=2))
        return
    print("Paper trading summary")
    print(f"- history: {summary['history']}")
    print(f"- snapshots: {summary['snapshots']}")
    print(f"- trade snapshots: {summary['trade_snapshots']}")
    print(f"- no-trade snapshots: {summary['no_trade_snapshots']}")
    print(f"- signals: {summary['signals']}")
    print(f"- unique markets: {summary['unique_markets']}")
    print(f"- latest decision: {summary.get('latest_decision') or '-'}")


def run_scan(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    stations = stations_from_config(config)
    poly_cfg = config["polymarket"]
    weather_cfg = config["weather"]
    edge_cfg = config["edge"]
    limit = args.limit or int(poly_cfg.get("event_limit", 12))
    window = build_date_window(
        include_past=args.include_past or not bool(poly_cfg.get("skip_past_dates", True)),
        from_date=args.from_date,
        to_date=args.to_date,
        max_days_ahead=args.max_days_ahead,
        forecast_days=int(weather_cfg.get("forecast_days", 7)),
    )

    try:
        events = fetch_daily_temperature_events(limit=limit)
    except HttpError as exc:
        raise SystemExit(f"Failed to fetch Polymarket events: {exc}") from exc

    all_results = []
    skipped = []
    distribution_cache: dict[tuple[str, str, str, str], DailyDistribution] = {}
    for event in events:
        date_reason = date_filter_reason(event.target_date, window)
        if date_reason:
            skipped.append({"event": event.title, "date": event.target_date, "reason": date_reason})
            continue

        liquidity = _to_float(event.raw.get("liquidity"))
        min_liquidity = (
            float(args.min_liquidity)
            if args.min_liquidity is not None
            else float(poly_cfg.get("min_liquidity", 0))
        )
        if liquidity is not None and liquidity < min_liquidity:
            skipped.append({"event": event.title, "reason": "below min liquidity"})
            continue

        if not event.station_code:
            skipped.append({"event": event.title, "reason": "missing station code"})
            continue
        station = stations.get(event.station_code.upper())
        if not station:
            skipped.append(
                {
                    "event": event.title,
                    "station": event.station_code,
                    "reason": "station not in config",
                }
            )
            continue

        if not event.target_date:
            skipped.append({"event": event.title, "reason": "missing target date"})
            continue
        if event.metric not in {"high", "low"}:
            skipped.append({"event": event.title, "reason": "unsupported temperature metric"})
            continue
        if not event.unit:
            skipped.append({"event": event.title, "reason": "missing temperature unit"})
            continue

        cache_key = (station.code, event.target_date, event.metric, event.unit)
        try:
            if cache_key not in distribution_cache:
                distribution_cache[cache_key] = fetch_daily_distribution(
                    station=station,
                    target_date=event.target_date,
                    metric=event.metric,
                    unit=event.unit,
                    model=weather_cfg.get("model", "icon_seamless"),
                    forecast_days=int(weather_cfg.get("forecast_days", 7)),
                )
            distribution = distribution_cache[cache_key]
            if not distribution.values:
                skipped.append(
                    {
                        "event": event.title,
                        "date": event.target_date,
                        "reason": f"no ensemble data for {event.target_date}",
                    }
                )
                continue
            results = score_markets(
                event=event,
                station=station,
                distribution=distribution,
                price_field=args.price_field or edge_cfg.get("market_price_field", "bestAsk"),
                min_edge=(
                    float(args.min_edge)
                    if args.min_edge is not None
                    else float(edge_cfg.get("min_edge", 0.05))
                ),
                min_model_probability=(
                    float(args.min_model_probability)
                    if args.min_model_probability is not None
                    else float(edge_cfg.get("min_model_probability", 0.01))
                ),
                only_accepting_orders=bool(poly_cfg.get("only_accepting_orders", True)),
                base_risk_flags=risk_flags_for_event(event.target_date),
            )
        except HttpError as exc:
            skipped.append({"event": event.title, "reason": str(exc)})
            continue
        all_results.extend(results)

    all_results.sort(key=lambda item: item.edge, reverse=True)
    all_results = filter_results(
        all_results,
        max_spread=args.max_spread,
        no_same_day=args.no_same_day,
        no_thin_liquidity=args.no_thin_liquidity,
    )
    if args.top is not None:
        all_results = all_results[: args.top]
    if args.out:
        write_scan_output(args.out, all_results, skipped)
    if args.history:
        append_history(args.history, all_results, skipped)
    if args.json:
        print(
            json.dumps(
                {
                    "results": [asdict(item) for item in all_results],
                    "skipped": skipped if args.show_skipped else [],
                },
                indent=2,
            )
        )
    else:
        print_results(all_results)
        if args.show_skipped:
            print_skipped(skipped)


def run_list_events(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    limit = args.limit or int(config["polymarket"].get("event_limit", 12))
    window = build_date_window(
        include_past=args.include_past
        or not bool(config["polymarket"].get("skip_past_dates", True)),
        from_date=args.from_date,
        to_date=args.to_date,
        max_days_ahead=None,
        forecast_days=int(config["weather"].get("forecast_days", 7)),
    )
    try:
        events = fetch_daily_temperature_events(limit=limit)
    except HttpError as exc:
        raise SystemExit(f"Failed to fetch Polymarket events: {exc}") from exc

    events = [event for event in events if not date_filter_reason(event.target_date, window)]
    rows = [
        {
            "title": event.title,
            "slug": event.slug,
            "station": event.station_code,
            "stationName": event.station_name,
            "date": event.target_date,
            "metric": event.metric,
            "unit": event.unit,
            "markets": len(event.markets),
            "url": event.url,
        }
        for event in events
    ]
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print_event_rows(rows)


def run_backtest(args: argparse.Namespace) -> None:
    try:
        records = load_history(args.history)
        records = dedupe_predictions(records, args.dedupe)
        records = filter_prediction_records(
            records,
            min_edge=args.min_edge,
            max_spread=args.max_spread,
            no_same_day=args.no_same_day,
            no_thin_liquidity=args.no_thin_liquidity,
        )
        if args.max_records is not None:
            records = records[: args.max_records]
        report = execute_backtest(records)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Backtest failed: {exc}") from exc

    edge_bins = parse_float_list(args.edge_bins)
    summary = summarize(report, edge_bins)
    summary["history_records"] = len(records)
    summary["dedupe"] = args.dedupe
    summary["filters"] = {
        "min_edge": args.min_edge,
        "max_spread": args.max_spread,
        "no_same_day": args.no_same_day,
        "no_thin_liquidity": args.no_thin_liquidity,
        "max_records": args.max_records,
    }

    if args.out:
        write_backtest_output(args.out, summary, report)

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print_backtest_summary(summary)


def run_demo(args: argparse.Namespace) -> None:
    item = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
    event = parse_weather_event(item)
    station = Station(
        code="ZSPD",
        name="Shanghai Pudong International Airport",
        latitude=31.1434,
        longitude=121.8052,
        timezone="Asia/Shanghai",
    )
    distribution = DailyDistribution(
        station=station,
        target_date="2026-04-29",
        metric="high",
        unit="C",
        values=[
            22.1,
            22.4,
            22.8,
            23.0,
            23.2,
            23.4,
            23.7,
            23.9,
            24.1,
            24.2,
            24.4,
            24.5,
            24.6,
            24.7,
            24.9,
            25.1,
            25.2,
            25.3,
            25.5,
            25.8,
            26.0,
            26.1,
            26.2,
            26.3,
            26.4,
            26.5,
            26.7,
            26.8,
            27.0,
            27.2,
            27.3,
            27.5,
            27.7,
            28.0,
            28.1,
            28.4,
            28.6,
            29.0,
            29.3,
        ],
        model="offline_fixture",
    )
    results = score_markets(
        event=event,
        station=station,
        distribution=distribution,
        price_field="bestAsk",
        min_edge=0.01,
        min_model_probability=0.01,
        only_accepting_orders=True,
        base_risk_flags=[],
    )
    if args.json:
        print(json.dumps([asdict(item) for item in results], indent=2))
    else:
        print_results(results)


def print_results(results: list[Any]) -> None:
    if not results:
        print("No positive edges found with current filters.")
        return
    rows = []
    for item in results:
        rows.append(
            [
                f"{item.edge:.1%}",
                f"{item.model_probability:.1%}",
                f"{item.market_probability:.1%}",
                ascii_temperature_label(item.band_label),
                item.station_code,
                item.target_date,
                item.metric,
                ",".join(item.risk_flags) if item.risk_flags else "-",
                item.event_title[:42],
                item.market_url,
            ]
        )
    print_table(
        ["edge", "model", "market", "band", "station", "date", "metric", "risk", "event", "url"],
        rows,
    )


def print_event_rows(rows: list[dict[str, Any]]) -> None:
    print_table(
        ["station", "date", "metric", "unit", "markets", "title"],
        [
            [
                row.get("station") or "?",
                row.get("date") or "?",
                row.get("metric") or "?",
                row.get("unit") or "?",
                str(row.get("markets") or 0),
                row.get("title") or "",
            ]
            for row in rows
        ],
    )


def print_skipped(skipped: list[dict[str, Any]]) -> None:
    if not skipped:
        return
    print()
    print("Skipped:")
    for item in skipped:
        station = f" [{item.get('station')}]" if item.get("station") else ""
        print(f"- {item.get('event', '?')}{station}: {item.get('reason', '?')}")


def print_backtest_summary(summary: dict[str, Any]) -> None:
    print("Backtest summary")
    print(f"- history records: {summary['history_records']}")
    print(f"- settled: {summary['settled_count']}")
    print(f"- unresolved: {summary['unresolved_count']}")
    print(f"- missing: {summary['missing_count']}")
    print(f"- settled rate: {format_optional_percent(summary.get('settled_rate'))}")
    print(f"- evidence: {summary.get('evidence_status', '-')}")
    print(f"- profitability: {summary.get('profitability_status', '-')}")
    print(f"- brier score: {format_optional_float(summary['brier_score'], 4)}")
    print(f"- market brier: {format_optional_float(summary['market_brier_score'], 4)}")
    print(f"- hit rate: {format_optional_percent(summary['hit_rate'])}")
    print(f"- avg profit/share: {format_optional_float(summary['avg_profit_per_share'], 4)}")
    print(f"- avg ROI: {format_optional_percent(summary['avg_roi'])}")
    if summary.get("error_count"):
        print(f"- fetch errors: {summary['error_count']}")
    print()
    print_table(
        ["edge_bin", "count", "brier", "hit_rate", "profit/share", "roi"],
        [
            [
                item["edge_bin"],
                str(item["count"]),
                format_optional_float(item["brier_score"], 4),
                format_optional_percent(item["hit_rate"]),
                format_optional_float(item["avg_profit_per_share"], 4),
                format_optional_percent(item["avg_roi"]),
            ]
            for item in summary["edge_bins"]
        ],
    )


def filter_results(
    results: list[Any],
    max_spread: float | None,
    no_same_day: bool,
    no_thin_liquidity: bool,
) -> list[Any]:
    filtered = []
    for item in results:
        if no_same_day and "same_day" in item.risk_flags:
            continue
        if no_thin_liquidity and "thin_liquidity" in item.risk_flags:
            continue
        if max_spread is not None:
            if item.best_bid is None or item.best_ask is None:
                continue
            if item.best_ask - item.best_bid > max_spread:
                continue
        filtered.append(item)
    return filtered


def print_table(headers: list[str], rows: list[list[str]]) -> None:
    widths = [len(header) for header in headers]
    for row in rows:
        for idx, value in enumerate(row):
            widths[idx] = max(widths[idx], len(str(value)))
    fmt = "  ".join("{:<" + str(width) + "}" for width in widths)
    print(fmt.format(*headers))
    print(fmt.format(*["-" * width for width in widths]))
    for row in rows:
        print(fmt.format(*[str(value) for value in row]))


def _to_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def ascii_temperature_label(value: str) -> str:
    return (
        value.replace("\u00b0", "")
        .replace("\u00c2", "")
        .replace("deg. ", "")
        .replace("degrees ", "")
    )


def build_date_window(
    include_past: bool,
    from_date: str | None,
    to_date: str | None,
    max_days_ahead: int | None,
    forecast_days: int,
) -> tuple[date | None, date | None]:
    today = date.today()
    start = parse_date(from_date) if from_date else None
    if start is None and not include_past:
        start = today

    if to_date:
        end = parse_date(to_date)
    elif max_days_ahead is not None:
        end = today + timedelta(days=max_days_ahead)
    else:
        end = today + timedelta(days=max(0, forecast_days - 1))
    return start, end


def date_filter_reason(value: str | None, window: tuple[date | None, date | None]) -> str | None:
    if not value:
        return "missing target date"
    event_date = parse_date(value)
    start, end = window
    if start and event_date < start:
        return f"before from-date {start.isoformat()}"
    if end and event_date > end:
        return f"after to-date {end.isoformat()}"
    return None


def risk_flags_for_event(target_date: str) -> list[str]:
    event_date = parse_date(target_date)
    today = date.today()
    if event_date == today:
        return ["same_day"]
    if event_date < today:
        return ["past_date"]
    return []


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise SystemExit(f"Invalid date '{value}', expected YYYY-MM-DD") from exc


def parse_float_list(value: str) -> list[float]:
    try:
        return [float(item.strip()) for item in value.split(",") if item.strip()]
    except ValueError as exc:
        raise SystemExit(f"Invalid --edge-bins '{value}'") from exc


def format_optional_float(value: float | None, digits: int) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def format_optional_percent(value: float | None) -> str:
    return "-" if value is None else f"{value:.1%}"


def write_scan_output(path: str, results: list[Any], skipped: list[dict[str, Any]]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    suffix = target.suffix.lower()
    if suffix == ".json":
        target.write_text(
            json.dumps(
                {
                    "results": [asdict(item) for item in results],
                    "skipped": skipped,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return

    rows = [asdict(item) for item in results]
    for row in rows:
        row["risk_flags"] = ",".join(row.get("risk_flags") or [])
    fieldnames = [
        "edge",
        "model_probability",
        "market_probability",
        "expected_value_per_share",
        "station_code",
        "target_date",
        "metric",
        "band_label",
        "event_title",
        "market_question",
        "market_slug",
        "best_bid",
        "best_ask",
        "liquidity",
        "sample_size",
        "risk_flags",
        "market_url",
    ]
    with target.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def append_history(path: str, results: list[Any], skipped: list[dict[str, Any]]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    snapshot = {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "results": [asdict(item) for item in results],
        "skipped": skipped,
    }
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(snapshot, separators=(",", ":")) + "\n")


def write_backtest_output(path: str, summary: dict[str, Any], report: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    rows = settled_rows(report)
    if target.suffix.lower() == ".json":
        target.write_text(
            json.dumps(
                {
                    "summary": summary,
                    "settled": rows,
                    "unresolved": [item.__dict__ for item in report.unresolved],
                    "missing": [item.__dict__ for item in report.missing],
                    "errors": report.errors,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return

    fieldnames = [
        "captured_at",
        "event_slug",
        "market_slug",
        "station_code",
        "target_date",
        "metric",
        "band_label",
        "model_probability",
        "market_probability",
        "edge",
        "actual_yes",
        "brier",
        "market_brier",
        "hit",
        "profit_per_share",
        "roi",
        "risk_flags",
        "market_url",
    ]
    with target.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
