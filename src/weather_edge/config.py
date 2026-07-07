from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import Station


DEFAULT_CONFIG: dict[str, Any] = {
    "polymarket": {
        "event_limit": 80,
        "min_liquidity": 0,
        "only_accepting_orders": True,
        "skip_past_dates": True,
    },
    "weather": {
        "model": "icon_seamless",
        "forecast_days": 7,
    },
    "edge": {
        "min_edge": 0.05,
        "min_model_probability": 0.01,
        "market_price_field": "bestAsk",
    },
    "observations": {
        "enabled": True,
        "metar_hours": 36,
        "block_same_day_without_observation": True,
    },
    "paper": {
        "enabled": True,
        "history": "logs/paper_trades.jsonl",
    },
    "stations": {
        "ZSPD": {
            "name": "Shanghai Pudong International Airport",
            "latitude": 31.1434,
            "longitude": 121.8052,
            "timezone": "Asia/Shanghai",
        },
        "KLGA": {
            "name": "LaGuardia Airport",
            "latitude": 40.7769,
            "longitude": -73.8740,
            "timezone": "America/New_York",
        },
        "KMIA": {
            "name": "Miami International Airport",
            "latitude": 25.7933,
            "longitude": -80.2906,
            "timezone": "America/New_York",
        },
        "KSEA": {
            "name": "Seattle-Tacoma International Airport",
            "latitude": 47.4502,
            "longitude": -122.3088,
            "timezone": "America/Los_Angeles",
        },
        "KATL": {
            "name": "Hartsfield-Jackson Atlanta International Airport",
            "latitude": 33.6407,
            "longitude": -84.4277,
            "timezone": "America/New_York",
        },
        "KORD": {
            "name": "Chicago O'Hare International Airport",
            "latitude": 41.9742,
            "longitude": -87.9073,
            "timezone": "America/Chicago",
        },
        "KAUS": {
            "name": "Austin-Bergstrom International Airport",
            "latitude": 30.1975,
            "longitude": -97.6664,
            "timezone": "America/Chicago",
        },
        "KBKF": {
            "name": "Buckley Space Force Base",
            "latitude": 39.7017,
            "longitude": -104.7517,
            "timezone": "America/Denver",
        },
        "KLAX": {
            "name": "Los Angeles International Airport",
            "latitude": 33.9416,
            "longitude": -118.4085,
            "timezone": "America/Los_Angeles",
        },
        "KSFO": {
            "name": "San Francisco International Airport",
            "latitude": 37.6213,
            "longitude": -122.3790,
            "timezone": "America/Los_Angeles",
        },
        "KDAL": {
            "name": "Dallas Love Field",
            "latitude": 32.8471,
            "longitude": -96.8518,
            "timezone": "America/Chicago",
        },
        "EGLC": {
            "name": "London City Airport",
            "latitude": 51.5053,
            "longitude": 0.0553,
            "timezone": "Europe/London",
        },
        "LFPB": {
            "name": "Paris-Le Bourget Airport",
            "latitude": 48.9694,
            "longitude": 2.4414,
            "timezone": "Europe/Paris",
        },
        "RKSI": {
            "name": "Incheon International Airport",
            "latitude": 37.4602,
            "longitude": 126.4407,
            "timezone": "Asia/Seoul",
        },
        "RJTT": {
            "name": "Tokyo Haneda Airport",
            "latitude": 35.5494,
            "longitude": 139.7798,
            "timezone": "Asia/Tokyo",
        },
        "SBGR": {
            "name": "Sao Paulo-Guarulhos International Airport",
            "latitude": -23.4356,
            "longitude": -46.4731,
            "timezone": "America/Sao_Paulo",
        },
        "SAEZ": {
            "name": "Buenos Aires Ezeiza International Airport",
            "latitude": -34.8222,
            "longitude": -58.5358,
            "timezone": "America/Argentina/Buenos_Aires",
        },
        "HKO": {
            "name": "Hong Kong Observatory",
            "latitude": 22.3022,
            "longitude": 114.1746,
            "timezone": "Asia/Hong_Kong",
        },
        "CYYZ": {
            "name": "Toronto Pearson International Airport",
            "latitude": 43.6777,
            "longitude": -79.6248,
            "timezone": "America/Toronto",
        },
    },
}


def load_config(path: str | None) -> dict[str, Any]:
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    if path:
        user_config = json.loads(Path(path).read_text(encoding="utf-8"))
        deep_update(config, user_config)
    return config


def deep_update(target: dict[str, Any], patch: dict[str, Any]) -> None:
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            deep_update(target[key], value)
        else:
            target[key] = value


def stations_from_config(config: dict[str, Any]) -> dict[str, Station]:
    stations: dict[str, Station] = {}
    for code, item in config.get("stations", {}).items():
        stations[code.upper()] = Station(
            code=code.upper(),
            name=item.get("name", code.upper()),
            latitude=float(item["latitude"]),
            longitude=float(item["longitude"]),
            timezone=item.get("timezone", "auto"),
        )
    return stations
