from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import time
import urllib.parse
import webbrowser
from typing import Any, Callable

from .cli import build_date_window, date_filter_reason, filter_results, risk_flags_for_event
from .config import load_config, stations_from_config
from .http import HttpError
from .models import Station, WeatherEvent, WeatherMarket
from .observations import ObservationSummary, fetch_metar_observations
from .paper import append_paper_snapshot
from .polymarket import fetch_daily_temperature_events
from .weather import DailyDistribution, fetch_daily_distribution


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


@dataclass
class TradeSignal:
    event_title: str
    event_slug: str
    market_question: str
    market_url: str
    market_slug: str
    station_code: str
    target_date: str
    metric: str
    band_label: str
    temperature_label: str
    side: str
    action: str
    action_label: str
    model_probability: float
    market_probability: float
    yes_model_probability: float
    yes_market_probability: float | None
    no_model_probability: float
    no_market_probability: float | None
    edge: float
    expected_value_per_share: float
    best_bid: float | None
    best_ask: float | None
    liquidity: float | None
    sample_size: int
    risk_flags: list[str]
    signal_quality: str = "watch"
    decision: str = "NO_TRADE"
    decision_reasons: list[str] | None = None
    observed_latest: float | None = None
    observed_high: float | None = None
    observed_low: float | None = None
    observed_at: str | None = None
    observation_status: str | None = None
    observation_source: str | None = None
    days_to_target: int | None = None


def run_server(
    config_path: str | None = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    open_browser: bool = False,
) -> None:
    server = _DashboardServer((host, port), _DashboardHandler, config_path=config_path)
    actual_host, actual_port = server.server_address
    url = f"http://{actual_host}:{actual_port}"
    print(f"Weather Edge dashboard running at {url}")
    print("Press Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping dashboard.")
    finally:
        server.server_close()


class _DashboardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], handler: type[BaseHTTPRequestHandler], config_path: str | None):
        self.config_path = config_path
        super().__init__(server_address, handler)


class _DashboardHandler(BaseHTTPRequestHandler):
    server: _DashboardServer

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[web] {self.address_string()} - {fmt % args}")

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.path in {"/", "/index.html"}:
            self._send_html(INDEX_HTML)
            return
        if parsed.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if parsed.path == "/api/status":
            self._send_api(lambda: status_payload(self.server.config_path))
            return
        if parsed.path == "/api/events":
            self._send_api(lambda: events_payload(self.server.config_path, read_scan_params(query)))
            return
        if parsed.path == "/api/scan":
            self._send_api(lambda: run_scan_job(self.server.config_path, read_scan_params(query)))
            return
        if parsed.path == "/api/stream":
            self._send_stream(query)
            return
        self._send_json({"error": "not_found", "message": f"No route for {parsed.path}"}, status=404)

    def _send_api(self, producer: Callable[[], dict[str, Any]]) -> None:
        try:
            self._send_json(producer())
        except (Exception, SystemExit) as exc:
            self._send_json(
                {
                    "error": "request_failed",
                    "message": str(exc) or exc.__class__.__name__,
                },
                status=500,
            )

    def _send_stream(self, query: dict[str, list[str]]) -> None:
        params = read_scan_params(query)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        def emit(event: str, payload: dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            self.wfile.write(f"event: {event}\n".encode("utf-8"))
            self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
            self.wfile.flush()

        try:
            run_scan_job(self.server.config_path, params, progress=emit)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (Exception, SystemExit) as exc:
            try:
                emit(
                    "error_event",
                    {
                        "message": str(exc) or exc.__class__.__name__,
                        "finished_at": iso_now(),
                    },
                )
            except (BrokenPipeError, ConnectionResetError):
                return

    def _send_html(self, html: str) -> None:
        data = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def status_payload(config_path: str | None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": True,
        "server_time": iso_now(),
        "config_path": config_path or "embedded defaults",
    }
    try:
        config = load_config(config_path)
        payload.update(
            {
                "config_loaded": True,
                "station_count": len(config.get("stations", {})),
                "default_event_limit": config.get("polymarket", {}).get("event_limit"),
                "default_min_edge": config.get("edge", {}).get("min_edge"),
                "weather_model": config.get("weather", {}).get("model"),
            }
        )
    except Exception as exc:
        payload.update({"config_loaded": False, "message": str(exc)})
    return payload


def events_payload(config_path: str | None, params: dict[str, Any]) -> dict[str, Any]:
    config = load_config(config_path)
    limit = int(params["limit"] or config["polymarket"].get("event_limit", 80))
    window = build_date_window(
        include_past=bool(params["include_past"])
        or not bool(config["polymarket"].get("skip_past_dates", True)),
        from_date=params["from_date"],
        to_date=params["to_date"],
        max_days_ahead=params["max_days_ahead"],
        forecast_days=int(config["weather"].get("forecast_days", 7)),
    )
    events = fetch_daily_temperature_events(limit=limit)
    rows = []
    for event in events:
        reason = date_filter_reason(event.target_date, window)
        if reason:
            continue
        rows.append(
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
        )
    return {"events": rows, "count": len(rows), "fetched": len(events), "server_time": iso_now()}


def run_scan_job(
    config_path: str | None,
    params: dict[str, Any],
    progress: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    started_at = iso_now()
    config = load_config(config_path)
    stations = stations_from_config(config)
    poly_cfg = config["polymarket"]
    weather_cfg = config["weather"]
    edge_cfg = config["edge"]
    observation_cfg = config.get("observations", {})
    paper_cfg = config.get("paper", {})

    limit = int(params["limit"] or poly_cfg.get("event_limit", 80))
    top = params["top"]
    price_field = params["price_field"] or edge_cfg.get("market_price_field", "bestAsk")
    min_edge = (
        float(params["min_edge"])
        if params["min_edge"] is not None
        else float(edge_cfg.get("min_edge", 0.05))
    )
    min_model_probability = (
        float(params["min_model_probability"])
        if params["min_model_probability"] is not None
        else float(edge_cfg.get("min_model_probability", 0.01))
    )
    min_liquidity = (
        float(params["min_liquidity"])
        if params["min_liquidity"] is not None
        else float(poly_cfg.get("min_liquidity", 0))
    )
    forecast_days = int(weather_cfg.get("forecast_days", 7))
    window = build_date_window(
        include_past=bool(params["include_past"]) or not bool(poly_cfg.get("skip_past_dates", True)),
        from_date=params["from_date"],
        to_date=params["to_date"],
        max_days_ahead=params["max_days_ahead"],
        forecast_days=forecast_days,
    )

    def emit(event: str, payload: dict[str, Any]) -> None:
        if progress:
            progress(event, payload)

    emit(
        "start",
        {
            "started_at": started_at,
            "limit": limit,
            "min_edge": min_edge,
            "price_field": price_field,
            "message": "Fetching Polymarket events",
        },
    )

    try:
        events = fetch_daily_temperature_events(limit=limit)
    except HttpError as exc:
        raise RuntimeError(f"Failed to fetch Polymarket events: {exc}") from exc

    all_results = []
    skipped: list[dict[str, Any]] = []
    distribution_cache: dict[tuple[str, str, str, str], DailyDistribution] = {}
    observation_cache: dict[tuple[str, str], ObservationSummary] = {}
    emit("events", {"count": len(events), "message": f"Fetched {len(events)} events"})

    for index, event in enumerate(events, start=1):
        base_event = {
            "index": index,
            "total": len(events),
            "title": event.title,
            "station": event.station_code,
            "date": event.target_date,
            "metric": event.metric,
        }
        emit("progress", {**base_event, "phase": "event"})

        date_reason = date_filter_reason(event.target_date, window)
        if date_reason:
            skipped.append({"event": event.title, "date": event.target_date, "reason": date_reason})
            emit("skipped", {**base_event, "reason": date_reason, "skipped": skipped[-20:]})
            continue
        if params["no_same_day"] and event.target_date and is_same_day(event.target_date):
            reason = "same-day blocked by executable filter"
            skipped.append({"event": event.title, "date": event.target_date, "reason": reason})
            emit("skipped", {**base_event, "reason": reason, "skipped": skipped[-20:]})
            continue

        liquidity = to_float(event.raw.get("liquidity"))
        if liquidity is not None and liquidity < min_liquidity:
            skipped.append({"event": event.title, "reason": "below min liquidity"})
            emit("skipped", {**base_event, "reason": "below min liquidity", "skipped": skipped[-20:]})
            continue

        if not event.station_code:
            skipped.append({"event": event.title, "reason": "missing station code"})
            emit("skipped", {**base_event, "reason": "missing station code", "skipped": skipped[-20:]})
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
            emit("skipped", {**base_event, "reason": "station not in config", "skipped": skipped[-20:]})
            continue

        if not event.target_date:
            skipped.append({"event": event.title, "reason": "missing target date"})
            emit("skipped", {**base_event, "reason": "missing target date", "skipped": skipped[-20:]})
            continue
        if event.metric not in {"high", "low"}:
            skipped.append({"event": event.title, "reason": "unsupported temperature metric"})
            emit("skipped", {**base_event, "reason": "unsupported temperature metric", "skipped": skipped[-20:]})
            continue
        if not event.unit:
            skipped.append({"event": event.title, "reason": "missing temperature unit"})
            emit("skipped", {**base_event, "reason": "missing temperature unit", "skipped": skipped[-20:]})
            continue

        observation = None
        if event.target_date and is_same_day(event.target_date) and observation_cfg.get("enabled", True):
            observation_key = (station.code, event.target_date)
            if observation_key not in observation_cache:
                observation_cache[observation_key] = fetch_metar_observations(
                    station=station,
                    target_date=event.target_date,
                    hours=int(observation_cfg.get("metar_hours", 36)),
                )
            observation = observation_cache[observation_key]

        cache_key = (station.code, event.target_date, event.metric, event.unit)
        try:
            if cache_key not in distribution_cache:
                emit("progress", {**base_event, "phase": "weather"})
                distribution_cache[cache_key] = fetch_daily_distribution(
                    station=station,
                    target_date=event.target_date,
                    metric=event.metric,
                    unit=event.unit,
                    model=weather_cfg.get("model", "icon_seamless"),
                    forecast_days=forecast_days,
                )
            distribution = distribution_cache[cache_key]
            if not distribution.values:
                reason = f"no ensemble data for {event.target_date}"
                skipped.append({"event": event.title, "date": event.target_date, "reason": reason})
                emit("skipped", {**base_event, "reason": reason, "skipped": skipped[-20:]})
                continue

            results = score_trade_signals(
                event=event,
                station=station,
                distribution=distribution,
                price_field=price_field,
                min_edge=min_edge,
                min_model_probability=min_model_probability,
                only_accepting_orders=bool(poly_cfg.get("only_accepting_orders", True)),
                base_risk_flags=risk_flags_for_event(event.target_date),
                observation=observation,
            )
        except HttpError as exc:
            skipped.append({"event": event.title, "reason": str(exc)})
            emit("skipped", {**base_event, "reason": str(exc), "skipped": skipped[-20:]})
            continue

        all_results.extend(results)
        current = post_process_results(all_results, params)
        emit(
            "partial",
            {
                **base_event,
                "new_results": len(results),
                "result_count": len(current),
                "results": serialize_results(current),
                "skipped": skipped[-20:],
            },
        )

    final_results = post_process_results(all_results, params)
    summary = {
        "started_at": started_at,
        "finished_at": iso_now(),
        "duration_seconds": round(time.perf_counter() - started, 2),
        "event_count": len(events),
        "result_count": len(final_results),
        "skipped_count": len(skipped),
        "station_count": len(stations),
        "params": {
            "limit": limit,
            "top": top,
            "min_edge": min_edge,
            "min_model_probability": min_model_probability,
            "min_liquidity": min_liquidity,
            "price_field": price_field,
            "include_past": bool(params["include_past"]),
            "max_spread": params["max_spread"],
            "no_same_day": bool(params["no_same_day"]),
            "no_thin_liquidity": bool(params["no_thin_liquidity"]),
        },
    }
    paper_path = str(paper_cfg.get("history", "logs/paper_trades.jsonl"))
    payload = {
        "summary": summary,
        "results": serialize_results(final_results),
        "skipped": skipped if params["show_skipped"] else [],
    }
    if paper_cfg.get("enabled", True) and params["paper_log"]:
        append_paper_snapshot(paper_path, final_results, summary, skipped)
        summary["paper_history"] = paper_path
        summary["paper_decision"] = "TRADE" if final_results else "NO_TRADE"
    emit("complete", payload)
    return payload


def score_trade_signals(
    event: WeatherEvent,
    station: Station,
    distribution: DailyDistribution,
    price_field: str,
    min_edge: float,
    min_model_probability: float,
    only_accepting_orders: bool,
    base_risk_flags: list[str] | None = None,
    observation: ObservationSummary | None = None,
) -> list[TradeSignal]:
    signals: list[TradeSignal] = []
    for market in event.markets:
        if only_accepting_orders and not market.accepting_orders:
            continue

        yes_model_probability = distribution.probability(market.band)
        yes_market_probability = market.market_probability(price_field)
        no_model_probability = 1 - yes_model_probability
        no_market_probability = no_ask_from_yes_book(market)
        risk_flags = risk_flags_for_market(market, base_risk_flags)

        if (
            yes_market_probability is not None
            and yes_model_probability >= min_model_probability
            and yes_model_probability - yes_market_probability >= min_edge
        ):
            signals.append(
                build_trade_signal(
                    event=event,
                    station=station,
                    distribution=distribution,
                    market=market,
                    side="YES",
                    model_probability=yes_model_probability,
                    market_probability=yes_market_probability,
                    yes_model_probability=yes_model_probability,
                    yes_market_probability=yes_market_probability,
                    no_model_probability=no_model_probability,
                    no_market_probability=no_market_probability,
                    risk_flags=risk_flags,
                    observation=observation,
                )
            )

        if (
            no_market_probability is not None
            and no_model_probability >= min_model_probability
            and no_model_probability - no_market_probability >= min_edge
        ):
            signals.append(
                build_trade_signal(
                    event=event,
                    station=station,
                    distribution=distribution,
                    market=market,
                    side="NO",
                    model_probability=no_model_probability,
                    market_probability=no_market_probability,
                    yes_model_probability=yes_model_probability,
                    yes_market_probability=yes_market_probability,
                    no_model_probability=no_model_probability,
                    no_market_probability=no_market_probability,
                    risk_flags=risk_flags,
                    observation=observation,
                )
            )
    return sorted(signals, key=lambda item: item.edge, reverse=True)


def build_trade_signal(
    event: WeatherEvent,
    station: Station,
    distribution: DailyDistribution,
    market: WeatherMarket,
    side: str,
    model_probability: float,
    market_probability: float,
    yes_model_probability: float,
    yes_market_probability: float | None,
    no_model_probability: float,
    no_market_probability: float | None,
    risk_flags: list[str],
    observation: ObservationSummary | None,
) -> TradeSignal:
    edge = model_probability - market_probability
    temperature_label = market.band.label
    action_label = (
        f"BUY YES @ {temperature_label}"
        if side == "YES"
        else f"BUY NO @ {temperature_label}"
    )
    quality, decision, reasons = signal_decision(
        side=side,
        edge=edge,
        market=market,
        sample_size=distribution.sample_size,
        risk_flags=risk_flags,
        event_date=event.target_date,
    )
    unit = event.unit or distribution.unit
    return TradeSignal(
        event_title=event.title,
        event_slug=event.slug,
        market_question=market.question,
        market_url=market.url,
        market_slug=market.slug,
        station_code=station.code,
        target_date=event.target_date or "",
        metric=event.metric,
        band_label=market.band.label,
        temperature_label=temperature_label,
        side=side,
        action=f"BUY {side}",
        action_label=action_label,
        model_probability=model_probability,
        market_probability=market_probability,
        yes_model_probability=yes_model_probability,
        yes_market_probability=yes_market_probability,
        no_model_probability=no_model_probability,
        no_market_probability=no_market_probability,
        edge=edge,
        expected_value_per_share=edge,
        best_bid=market.best_bid,
        best_ask=market.best_ask,
        liquidity=market.liquidity,
        sample_size=distribution.sample_size,
        risk_flags=list(risk_flags),
        signal_quality=quality,
        decision=decision,
        decision_reasons=reasons,
        observed_latest=observation.latest_temperature(unit) if observation else None,
        observed_high=observation.observed_high(unit) if observation else None,
        observed_low=observation.observed_low(unit) if observation else None,
        observed_at=observation.latest_observed_at if observation else None,
        observation_status=observation.status if observation else None,
        observation_source=observation.source if observation else None,
        days_to_target=days_to_target(event.target_date),
    )


def no_ask_from_yes_book(market: WeatherMarket) -> float | None:
    if market.best_bid is None:
        return None
    return max(0.0, min(1.0, 1 - market.best_bid))


def risk_flags_for_market(market: WeatherMarket, base_risk_flags: list[str] | None) -> list[str]:
    risk_flags = list(base_risk_flags or [])
    if market.best_bid is not None and market.best_ask is not None:
        if market.best_ask - market.best_bid >= 0.05:
            risk_flags.append("wide_spread")
    if market.liquidity is not None and market.liquidity < 1000:
        risk_flags.append("thin_liquidity")
    return risk_flags


def signal_decision(
    side: str,
    edge: float,
    market: WeatherMarket,
    sample_size: int,
    risk_flags: list[str],
    event_date: str | None,
) -> tuple[str, str, list[str]]:
    reasons = []
    if "same_day" in risk_flags:
        reasons.append("same_day_blocked")
    if "wide_spread" in risk_flags:
        reasons.append("spread_too_wide")
    if "thin_liquidity" in risk_flags:
        reasons.append("thin_liquidity")
    if sample_size < 20:
        reasons.append("small_weather_sample")
    if edge < 0.08:
        reasons.append("edge_below_execution_threshold")
    if days_to_target(event_date) == 0:
        reasons.append("target_is_today")
    if market.best_bid is None or market.best_ask is None:
        reasons.append("missing_bid_ask")

    decision = "PAPER_BUY" if not reasons else "NO_TRADE"
    if decision == "PAPER_BUY" and edge >= 0.15:
        quality = "executable"
    elif decision == "PAPER_BUY":
        quality = "candidate"
    else:
        quality = "watch"
    return quality, decision, reasons


def is_same_day(value: str) -> bool:
    return value == date.today().isoformat()


def days_to_target(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return (date.fromisoformat(value) - date.today()).days
    except ValueError:
        return None


def post_process_results(results: list[Any], params: dict[str, Any]) -> list[Any]:
    ordered = sorted(results, key=lambda item: item.edge, reverse=True)
    filtered = filter_results(
        ordered,
        max_spread=params["max_spread"],
        no_same_day=bool(params["no_same_day"]),
        no_thin_liquidity=bool(params["no_thin_liquidity"]),
    )
    filtered = [item for item in filtered if getattr(item, "decision", "") == "PAPER_BUY"]
    top = params["top"]
    return filtered[:top] if top is not None else filtered


def serialize_results(results: list[Any]) -> list[dict[str, Any]]:
    rows = []
    for item in results:
        row = asdict(item)
        if item.best_bid is not None and item.best_ask is not None:
            row["spread"] = item.best_ask - item.best_bid
        else:
            row["spread"] = None
        row["risk_level"] = risk_level(item.risk_flags)
        rows.append(row)
    return rows


def risk_level(flags: list[str]) -> str:
    if "wide_spread" in flags:
        return "high"
    if "same_day" in flags or "thin_liquidity" in flags:
        return "medium"
    return "low"


def read_scan_params(query: dict[str, list[str]]) -> dict[str, Any]:
    price_field = first(query, "priceField", None)
    if price_field not in {None, "bestAsk", "bestBid", "lastTradePrice", "outcomePrice"}:
        raise ValueError("priceField must be bestAsk, bestBid, lastTradePrice, or outcomePrice")
    return {
        "limit": read_int(query, "limit", 30, minimum=1, maximum=300),
        "top": read_optional_int(query, "top", 25, minimum=1, maximum=200),
        "min_edge": read_optional_float(query, "minEdge", 0.05),
        "min_model_probability": read_optional_float(query, "minModelProbability", None),
        "min_liquidity": read_optional_float(query, "minLiquidity", None),
        "price_field": price_field,
        "max_spread": read_optional_float(query, "maxSpread", 0.05),
        "no_same_day": read_bool(query, "noSameDay", True),
        "no_thin_liquidity": read_bool(query, "noThinLiquidity", True),
        "include_past": read_bool(query, "includePast", False),
        "show_skipped": read_bool(query, "showSkipped", True),
        "paper_log": read_bool(query, "paperLog", True),
        "from_date": first(query, "fromDate", None) or None,
        "to_date": first(query, "toDate", None) or None,
        "max_days_ahead": read_optional_int(query, "maxDaysAhead", None, minimum=0, maximum=30),
    }


def first(query: dict[str, list[str]], name: str, default: str | None) -> str | None:
    values = query.get(name)
    if not values:
        return default
    return values[0]


def read_bool(query: dict[str, list[str]], name: str, default: bool) -> bool:
    value = first(query, name, None)
    if value is None or value == "":
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def read_int(
    query: dict[str, list[str]],
    name: str,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    value = read_optional_int(query, name, default, minimum, maximum)
    assert value is not None
    return value


def read_optional_int(
    query: dict[str, list[str]],
    name: str,
    default: int | None,
    minimum: int,
    maximum: int,
) -> int | None:
    raw = first(query, name, None)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value < minimum or value > maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def read_optional_float(
    query: dict[str, list[str]],
    name: str,
    default: float | None,
) -> float | None:
    raw = first(query, name, None)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc


def to_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


INDEX_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Polymarket Weather Edge</title>
  <style>
    :root {
      --bg: #f7f5ef;
      --surface: #fffefa;
      --panel: #ffffff;
      --ink: #20242c;
      --muted: #667085;
      --line: #d8dee8;
      --teal: #0f766e;
      --blue: #2556d9;
      --amber: #a16207;
      --red: #b42318;
      --green: #15803d;
      --shadow: 0 10px 30px rgba(38, 45, 67, 0.08);
    }

    * { box-sizing: border-box; }

    body {
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: "Segoe UI", "Microsoft YaHei", Arial, sans-serif;
      letter-spacing: 0;
    }

    button, input, select {
      font: inherit;
      letter-spacing: 0;
    }

    .app-header {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 18px;
      align-items: end;
      padding: 18px 28px;
      border-bottom: 1px solid var(--line);
      background: var(--surface);
    }

    .brand {
      display: flex;
      gap: 14px;
      align-items: center;
      min-width: 0;
    }

    .brand-mark {
      width: 42px;
      height: 42px;
      display: grid;
      place-items: center;
      border: 1px solid #b7c6d9;
      background: linear-gradient(135deg, #e6fff8, #fef3c7 56%, #e7efff);
      color: #19324d;
      font-weight: 800;
      border-radius: 8px;
      flex: 0 0 auto;
    }

    h1 {
      margin: 0;
      font-size: 28px;
      line-height: 1.1;
      font-weight: 750;
    }

    .subline {
      margin-top: 5px;
      color: var(--muted);
      font-size: 13px;
    }

    .server-state {
      min-width: 260px;
      padding: 10px 12px;
      border: 1px solid var(--line);
      background: #ffffff;
      border-radius: 8px;
      color: var(--muted);
      font-size: 13px;
    }

    .toolbar {
      display: grid;
      grid-template-columns: repeat(9, minmax(95px, 1fr));
      gap: 10px;
      padding: 14px 28px;
      background: #ffffff;
      border-bottom: 1px solid var(--line);
    }

    .field {
      display: grid;
      gap: 5px;
      min-width: 0;
    }

    .field label {
      color: var(--muted);
      font-size: 12px;
    }

    input, select {
      width: 100%;
      min-height: 36px;
      border: 1px solid #cfd6e2;
      border-radius: 7px;
      background: #fff;
      color: var(--ink);
      padding: 7px 9px;
    }

    .check-field {
      display: flex;
      align-items: center;
      gap: 8px;
      min-height: 36px;
      padding-top: 18px;
      color: var(--ink);
      font-size: 13px;
    }

    .check-field input {
      width: 18px;
      min-height: 18px;
      accent-color: var(--teal);
    }

    .actions {
      display: flex;
      gap: 9px;
      align-items: end;
      justify-content: flex-end;
    }

    .primary, .secondary {
      min-height: 38px;
      border: 1px solid transparent;
      border-radius: 8px;
      padding: 0 14px;
      cursor: pointer;
      white-space: nowrap;
    }

    .primary {
      background: var(--teal);
      color: white;
      font-weight: 700;
    }

    .primary:disabled {
      opacity: 0.58;
      cursor: wait;
    }

    .secondary {
      background: #f8fafc;
      border-color: #cfd6e2;
      color: var(--ink);
    }

    .status-band {
      display: grid;
      grid-template-columns: repeat(5, minmax(130px, 1fr));
      gap: 10px;
      padding: 14px 28px;
    }

    .metric {
      min-height: 78px;
      padding: 13px 14px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--panel);
      box-shadow: var(--shadow);
    }

    .metric .label {
      color: var(--muted);
      font-size: 12px;
    }

    .metric .value {
      margin-top: 7px;
      font-size: 24px;
      font-weight: 800;
      line-height: 1;
    }

    .metric .small {
      margin-top: 7px;
      color: var(--muted);
      font-size: 12px;
      overflow-wrap: anywhere;
    }

    .progress-shell {
      height: 6px;
      margin: 0 28px;
      background: #e2e8f0;
      border-radius: 999px;
      overflow: hidden;
    }

    .progress-bar {
      height: 100%;
      width: 0;
      background: linear-gradient(90deg, var(--teal), var(--blue), #d97706);
      transition: width 180ms ease;
    }

    .main-grid {
      display: grid;
      grid-template-columns: minmax(0, 1.8fr) minmax(320px, 0.9fr);
      gap: 16px;
      padding: 16px 28px 28px;
    }

    .panel {
      min-width: 0;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--panel);
      box-shadow: var(--shadow);
      overflow: hidden;
    }

    .panel-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      padding: 13px 15px;
      border-bottom: 1px solid var(--line);
      background: #fbfcff;
    }

    .panel-title {
      font-weight: 750;
    }

    .panel-note {
      color: var(--muted);
      font-size: 12px;
      overflow-wrap: anywhere;
    }

    .table-wrap {
      overflow: auto;
      max-height: 620px;
    }

    table {
      width: 100%;
      border-collapse: collapse;
      min-width: 980px;
    }

    th, td {
      padding: 10px 12px;
      border-bottom: 1px solid #e7ebf2;
      text-align: left;
      vertical-align: top;
      font-size: 13px;
    }

    th {
      position: sticky;
      top: 0;
      z-index: 1;
      background: #f8fafc;
      color: #475467;
      font-weight: 700;
    }

    .edge {
      color: var(--green);
      font-weight: 800;
    }

    .action-cell {
      font-weight: 800;
      white-space: nowrap;
    }

    .action-cell.yes {
      color: var(--green);
    }

    .action-cell.no {
      color: var(--red);
    }

    .muted {
      color: var(--muted);
    }

    .event-title {
      max-width: 300px;
      overflow-wrap: anywhere;
      font-weight: 650;
    }

    .risk-list {
      display: flex;
      flex-wrap: wrap;
      gap: 5px;
      min-width: 120px;
    }

    .risk {
      display: inline-flex;
      align-items: center;
      min-height: 22px;
      padding: 2px 7px;
      border-radius: 999px;
      background: #eef2ff;
      color: #3730a3;
      font-size: 12px;
    }

    .risk.high { background: #fee2e2; color: var(--red); }
    .risk.medium { background: #fef3c7; color: var(--amber); }
    .risk.low { background: #dcfce7; color: var(--green); }

    .open-link {
      color: var(--blue);
      text-decoration: none;
      font-weight: 700;
    }

    .side-stack {
      display: grid;
      gap: 16px;
      align-content: start;
    }

    .chart {
      display: grid;
      gap: 9px;
      padding: 14px;
    }

    .bar-row {
      display: grid;
      grid-template-columns: minmax(84px, 110px) 1fr 54px;
      gap: 9px;
      align-items: center;
      font-size: 12px;
    }

    .bar-track {
      height: 12px;
      border-radius: 999px;
      background: #e7ebf2;
      overflow: hidden;
    }

    .bar {
      height: 100%;
      width: 0;
      border-radius: inherit;
      background: linear-gradient(90deg, var(--teal), var(--blue));
    }

    .feed {
      max-height: 260px;
      overflow: auto;
      padding: 8px 14px 14px;
    }

    .feed-item {
      display: grid;
      gap: 4px;
      padding: 9px 0;
      border-bottom: 1px solid #edf0f5;
      font-size: 13px;
    }

    .empty {
      padding: 24px 15px;
      color: var(--muted);
      font-size: 13px;
    }

    .error {
      margin: 12px 28px 0;
      display: none;
      padding: 10px 12px;
      border: 1px solid #fecaca;
      border-radius: 8px;
      background: #fff1f2;
      color: var(--red);
      font-size: 13px;
    }

    @media (max-width: 1150px) {
      .toolbar { grid-template-columns: repeat(4, minmax(120px, 1fr)); }
      .main-grid { grid-template-columns: 1fr; }
    }

    @media (max-width: 760px) {
      .app-header {
        grid-template-columns: 1fr;
        padding: 15px;
      }
      h1 { font-size: 22px; }
      .toolbar {
        grid-template-columns: 1fr 1fr;
        padding: 12px 15px;
      }
      .status-band {
        grid-template-columns: 1fr 1fr;
        padding: 12px 15px;
      }
      .main-grid {
        padding: 12px 15px 22px;
      }
      .progress-shell {
        margin: 0 15px;
      }
      .actions {
        grid-column: span 2;
        justify-content: stretch;
      }
      .actions button { flex: 1; }
    }
  </style>
</head>
<body>
  <header class="app-header">
    <div class="brand">
      <div class="brand-mark">WX</div>
      <div>
        <h1>Polymarket Weather Edge</h1>
        <div class="subline">实时扫描天气预测市场，按可执行 YES / NO 模型信号排序。</div>
      </div>
    </div>
    <div class="server-state" id="serverState">连接本地服务中...</div>
  </header>

  <section class="toolbar" aria-label="scan controls">
    <div class="field">
      <label for="limit">事件数量</label>
      <input id="limit" type="number" min="1" max="300" value="30">
    </div>
    <div class="field">
      <label for="top">显示前 N 条</label>
      <input id="top" type="number" min="1" max="200" value="25">
    </div>
    <div class="field">
      <label for="minEdge">最小 Edge</label>
      <input id="minEdge" type="number" min="-1" max="1" step="0.01" value="0.05">
    </div>
    <div class="field">
      <label for="maxSpread">最大价差</label>
      <input id="maxSpread" type="number" min="0" max="1" step="0.01" value="0.05">
    </div>
    <div class="field">
      <label for="priceField">市场价格</label>
      <select id="priceField">
        <option value="bestAsk">bestAsk</option>
        <option value="bestBid">bestBid</option>
        <option value="lastTradePrice">lastTradePrice</option>
        <option value="outcomePrice">outcomePrice</option>
      </select>
    </div>
    <label class="check-field"><input id="includePast" type="checkbox"> 包含过去日期</label>
    <label class="check-field"><input id="noSameDay" type="checkbox" checked disabled> 排除当天</label>
    <label class="check-field"><input id="noThinLiquidity" type="checkbox" checked> 排除薄流动性</label>
    <div class="actions">
      <button class="primary" id="scanNow" type="button">立即扫描</button>
      <button class="secondary" id="autoToggle" type="button" aria-pressed="true">自动刷新: 开</button>
    </div>
  </section>

  <section class="status-band" aria-label="scan status">
    <div class="metric">
      <div class="label">状态</div>
      <div class="value" id="scanState">待启动</div>
      <div class="small" id="scanPhase">-</div>
    </div>
    <div class="metric">
      <div class="label">机会数</div>
      <div class="value" id="resultCount">0</div>
      <div class="small">当前筛选后结果</div>
    </div>
    <div class="metric">
      <div class="label">事件进度</div>
      <div class="value" id="eventCount">0/0</div>
      <div class="small" id="currentEvent">-</div>
    </div>
    <div class="metric">
      <div class="label">跳过</div>
      <div class="value" id="skippedCount">0</div>
      <div class="small">无数据/过滤/未配置</div>
    </div>
    <div class="metric">
      <div class="label">下次刷新</div>
      <div class="value" id="nextRun">--</div>
      <div class="small" id="lastRun">尚未完成</div>
    </div>
  </section>

  <div class="progress-shell"><div class="progress-bar" id="progressBar"></div></div>
  <div class="error" id="errorBox"></div>

  <main class="main-grid">
    <section class="panel">
      <div class="panel-head">
        <div class="panel-title">Edge 排行</div>
        <div class="panel-note" id="tableNote">等待扫描结果</div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>方向</th>
              <th>温度</th>
              <th>Edge</th>
              <th>模型</th>
              <th>市场</th>
              <th>站点</th>
              <th>日期</th>
              <th>风险</th>
              <th>事件</th>
              <th>链接</th>
            </tr>
          </thead>
          <tbody id="resultBody"></tbody>
        </table>
        <div class="empty" id="emptyState">还没有结果。</div>
      </div>
    </section>

    <aside class="side-stack">
      <section class="panel">
        <div class="panel-head">
          <div class="panel-title">Top Edge</div>
          <div class="panel-note">按百分比</div>
        </div>
        <div class="chart" id="chart"></div>
      </section>
      <section class="panel">
        <div class="panel-head">
          <div class="panel-title">扫描日志</div>
          <div class="panel-note" id="feedNote">最近 20 条</div>
        </div>
        <div class="feed" id="feed"></div>
      </section>
    </aside>
  </main>

  <script>
    const state = {
      rows: [],
      skipped: [],
      source: null,
      scanning: false,
      auto: true,
      intervalSeconds: 90,
      nextRunAt: null,
      currentIndex: 0,
      totalEvents: 0,
      lastSummary: null
    };

    const el = id => document.getElementById(id);
    const fmtPct = value => typeof value === "number" ? (value * 100).toFixed(1) + "%" : "-";
    const fmtNum = value => typeof value === "number" ? value.toFixed(3) : "-";
    const shortText = (value, max) => {
      const text = value || "-";
      return text.length > max ? text.slice(0, max - 1) + "..." : text;
    };

    function params() {
      const query = new URLSearchParams();
      query.set("limit", el("limit").value || "30");
      query.set("top", el("top").value || "25");
      query.set("minEdge", el("minEdge").value || "0.05");
      query.set("priceField", el("priceField").value || "bestAsk");
      if (el("maxSpread").value !== "") query.set("maxSpread", el("maxSpread").value);
      if (el("includePast").checked) query.set("includePast", "1");
      query.set("noSameDay", "1");
      query.set("noThinLiquidity", el("noThinLiquidity").checked ? "1" : "0");
      query.set("showSkipped", "1");
      query.set("paperLog", "1");
      return query.toString();
    }

    async function loadStatus() {
      try {
        const response = await fetch("/api/status");
        const data = await response.json();
        const parts = [
          data.config_loaded ? "配置已加载" : "配置异常",
          data.station_count ? data.station_count + " 个站点" : "",
          data.weather_model || ""
        ].filter(Boolean);
        el("serverState").textContent = parts.join(" · ") || "本地服务在线";
      } catch (error) {
        el("serverState").textContent = "本地服务无响应";
      }
    }

    function runScan() {
      if (state.scanning) return;
      clearError();
      state.scanning = true;
      state.nextRunAt = null;
      state.currentIndex = 0;
      state.totalEvents = 0;
      state.rows = [];
      state.skipped = [];
      state.lastSummary = null;
      renderAll();
      updateStatus("扫描中", "连接实时流");
      setProgress(0);
      el("scanNow").disabled = true;

      if (state.source) state.source.close();
      if (!window.EventSource) {
        fetchScan();
        return;
      }

      const source = new EventSource("/api/stream?" + params());
      state.source = source;
      source.addEventListener("start", event => {
        const data = JSON.parse(event.data);
        updateStatus("扫描中", data.message || "获取市场");
        addFeed("开始", data.message || "Fetching markets");
      });
      source.addEventListener("events", event => {
        const data = JSON.parse(event.data);
        state.totalEvents = data.count || 0;
        el("eventCount").textContent = "0/" + state.totalEvents;
        addFeed("市场", data.message || ("Fetched " + state.totalEvents + " events"));
      });
      source.addEventListener("progress", event => {
        const data = JSON.parse(event.data);
        state.currentIndex = data.index || state.currentIndex;
        state.totalEvents = data.total || state.totalEvents;
        el("eventCount").textContent = state.currentIndex + "/" + state.totalEvents;
        el("currentEvent").textContent = shortText(data.title, 46);
        updateStatus("扫描中", data.phase === "weather" ? "获取天气集合预报" : "解析市场");
        setProgress(state.totalEvents ? state.currentIndex / state.totalEvents : 0);
      });
      source.addEventListener("skipped", event => {
        const data = JSON.parse(event.data);
        state.skipped = data.skipped || state.skipped;
        el("skippedCount").textContent = String(state.skipped.length);
        addFeed("跳过", (data.station ? data.station + " · " : "") + (data.reason || "-"));
      });
      source.addEventListener("partial", event => {
        const data = JSON.parse(event.data);
        state.rows = actionableRows(data.results || []);
        state.skipped = data.skipped || state.skipped;
        renderAll();
        if (data.new_results > 0) {
          addFeed("命中", shortText(data.title, 54) + " · +" + data.new_results);
        }
      });
      source.addEventListener("complete", event => {
        const data = JSON.parse(event.data);
        state.rows = actionableRows(data.results || []);
        state.skipped = data.skipped || [];
        state.lastSummary = data.summary || null;
        renderAll();
        finishScan(data.summary);
        source.close();
      });
      source.addEventListener("error_event", event => {
        const data = JSON.parse(event.data);
        showError(data.message || "扫描失败");
        finishScan(null);
        source.close();
      });
      source.onerror = () => {
        if (state.scanning) {
          showError("实时连接中断，已停止本次扫描。");
          finishScan(null);
        }
        source.close();
      };
    }

    async function fetchScan() {
      try {
        const response = await fetch("/api/scan?" + params());
        const data = await response.json();
        if (!response.ok) throw new Error(data.message || "扫描失败");
        state.rows = actionableRows(data.results || []);
        state.skipped = data.skipped || [];
        state.lastSummary = data.summary || null;
        renderAll();
        finishScan(data.summary);
      } catch (error) {
        showError(error.message || String(error));
        finishScan(null);
      }
    }

    function finishScan(summary) {
      state.scanning = false;
      el("scanNow").disabled = false;
      const duration = summary && typeof summary.duration_seconds === "number"
        ? summary.duration_seconds.toFixed(1) + "s"
        : "-";
      updateStatus("完成", "耗时 " + duration);
      el("lastRun").textContent = summary ? new Date(summary.finished_at).toLocaleTimeString() : "失败";
      setProgress(1);
      if (state.auto) state.nextRunAt = Date.now() + state.intervalSeconds * 1000;
    }

    function renderAll() {
      renderRows();
      renderChart();
      renderFeedSummary();
      el("resultCount").textContent = String(state.rows.length);
      el("skippedCount").textContent = String(state.skipped.length);
      el("tableNote").textContent = state.rows.length ? "按 edge 降序，点击链接打开市场" : "当前筛选没有命中";
    }

    function renderRows() {
      const body = el("resultBody");
      body.replaceChildren();
      el("emptyState").style.display = state.rows.length ? "none" : "block";
      for (const row of state.rows) {
        const tr = document.createElement("tr");
        addCell(tr, row.action || "-", "action-cell " + String(row.side || "").toLowerCase());
        addCell(tr, row.temperature_label || row.band_label || "-");
        addCell(tr, fmtPct(row.edge), "edge");
        addCell(tr, fmtPct(row.model_probability));
        addCell(tr, fmtPct(row.market_probability));
        addCell(tr, row.station_code || "-");
        addCell(tr, (row.target_date || "-") + " · " + (row.metric || "-"));
        const riskTd = document.createElement("td");
        const list = document.createElement("div");
        list.className = "risk-list";
        const flags = row.risk_flags && row.risk_flags.length ? row.risk_flags : ["low_risk"];
        for (const flag of flags) {
          const span = document.createElement("span");
          span.className = "risk " + (row.risk_level || "low");
          span.textContent = flag;
          list.appendChild(span);
        }
        riskTd.appendChild(list);
        tr.appendChild(riskTd);
        addCell(tr, row.event_title || "-", "event-title");
        const linkTd = document.createElement("td");
        const link = document.createElement("a");
        link.className = "open-link";
        link.href = row.market_url;
        link.target = "_blank";
        link.rel = "noreferrer";
        link.textContent = "打开";
        linkTd.appendChild(link);
        tr.appendChild(linkTd);
        body.appendChild(tr);
      }
    }

    function actionableRows(rows) {
      return rows.filter(row => !(row.risk_flags || []).includes("same_day"));
    }

    function addCell(tr, value, className) {
      const td = document.createElement("td");
      if (className) td.className = className;
      td.textContent = value;
      tr.appendChild(td);
    }

    function renderChart() {
      const chart = el("chart");
      chart.replaceChildren();
      if (!state.rows.length) {
        const empty = document.createElement("div");
        empty.className = "empty";
        empty.textContent = "暂无可视化数据。";
        chart.appendChild(empty);
        return;
      }
      const maxEdge = Math.max(...state.rows.map(row => row.edge || 0), 0.01);
      for (const row of state.rows.slice(0, 10)) {
        const item = document.createElement("div");
        item.className = "bar-row";
        const label = document.createElement("div");
        label.textContent = (row.action || "-") + " " + (row.station_code || "-") + " " + (row.temperature_label || row.band_label || "");
        const track = document.createElement("div");
        track.className = "bar-track";
        const bar = document.createElement("div");
        bar.className = "bar";
        bar.style.width = Math.max(4, Math.min(100, (row.edge || 0) / maxEdge * 100)) + "%";
        track.appendChild(bar);
        const value = document.createElement("div");
        value.textContent = fmtPct(row.edge);
        item.append(label, track, value);
        chart.appendChild(item);
      }
    }

    function addFeed(label, text) {
      const feed = el("feed");
      const item = document.createElement("div");
      item.className = "feed-item";
      const top = document.createElement("strong");
      top.textContent = label + " · " + new Date().toLocaleTimeString();
      const body = document.createElement("span");
      body.className = "muted";
      body.textContent = text || "-";
      item.append(top, body);
      feed.prepend(item);
      while (feed.children.length > 20) feed.removeChild(feed.lastChild);
    }

    function renderFeedSummary() {
      el("feedNote").textContent = "结果 " + state.rows.length + " · 跳过 " + state.skipped.length;
    }

    function updateStatus(value, phase) {
      el("scanState").textContent = value;
      el("scanPhase").textContent = phase || "-";
    }

    function setProgress(value) {
      const pct = Math.max(0, Math.min(100, value * 100));
      el("progressBar").style.width = pct + "%";
    }

    function showError(message) {
      el("errorBox").textContent = message;
      el("errorBox").style.display = "block";
    }

    function clearError() {
      el("errorBox").textContent = "";
      el("errorBox").style.display = "none";
    }

    function tick() {
      if (!state.auto) {
        el("nextRun").textContent = "--";
        return;
      }
      if (!state.nextRunAt) {
        el("nextRun").textContent = state.scanning ? "扫描中" : "--";
        return;
      }
      const remaining = Math.ceil((state.nextRunAt - Date.now()) / 1000);
      if (remaining <= 0) {
        state.nextRunAt = null;
        runScan();
      } else {
        el("nextRun").textContent = remaining + "s";
      }
    }

    el("scanNow").addEventListener("click", runScan);
    el("autoToggle").addEventListener("click", () => {
      state.auto = !state.auto;
      el("autoToggle").textContent = "自动刷新: " + (state.auto ? "开" : "关");
      el("autoToggle").setAttribute("aria-pressed", state.auto ? "true" : "false");
      state.nextRunAt = state.auto && !state.scanning ? Date.now() + state.intervalSeconds * 1000 : null;
      tick();
    });

    for (const id of ["limit", "top", "minEdge", "maxSpread", "priceField", "includePast", "noThinLiquidity"]) {
      el(id).addEventListener("change", () => {
        if (!state.scanning) runScan();
      });
    }

    loadStatus();
    setInterval(tick, 1000);
    runScan();
  </script>
</body>
</html>
"""
