from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .http import get_json
from .models import Station, TemperatureBand

OPEN_METEO_ENSEMBLE_URL = "https://ensemble-api.open-meteo.com/v1/ensemble"


@dataclass(frozen=True)
class DailyDistribution:
    station: Station
    target_date: str
    metric: str
    unit: str
    values: list[float]
    model: str

    @property
    def sample_size(self) -> int:
        return len(self.values)

    def probability(self, band: TemperatureBand) -> float:
        if not self.values:
            return 0.0
        if band.unit and band.unit.upper() != self.unit.upper():
            values = [convert_temperature(value, self.unit, band.unit) for value in self.values]
        else:
            values = self.values
        hits = sum(1 for value in values if band.contains(value))
        return hits / len(values)


def fetch_daily_distribution(
    station: Station,
    target_date: str,
    metric: str,
    unit: str,
    model: str = "icon_seamless",
    forecast_days: int = 7,
) -> DailyDistribution:
    data = get_json(
        OPEN_METEO_ENSEMBLE_URL,
        {
            "latitude": station.latitude,
            "longitude": station.longitude,
            "hourly": "temperature_2m",
            "models": model,
            "forecast_days": forecast_days,
            "timezone": station.timezone or "auto",
        },
    )
    values_c = daily_member_extremes(data, target_date, metric)
    values = [convert_temperature(value, "C", unit) for value in values_c]
    return DailyDistribution(
        station=station,
        target_date=target_date,
        metric=metric,
        unit=unit,
        values=values,
        model=model,
    )


def daily_member_extremes(data: dict[str, Any], target_date: str, metric: str) -> list[float]:
    hourly = data.get("hourly") or {}
    times = hourly.get("time") or []
    if not times:
        return []

    indexes = [idx for idx, value in enumerate(times) if str(value).startswith(target_date)]
    if not indexes:
        return []

    member_keys = sorted(
        key
        for key in hourly
        if re.fullmatch(r"temperature_2m_member\d+", key)
        and isinstance(hourly.get(key), list)
    )
    if not member_keys and isinstance(hourly.get("temperature_2m"), list):
        member_keys = ["temperature_2m"]

    reducer = max if metric == "high" else min
    extremes: list[float] = []
    for key in member_keys:
        series = hourly.get(key) or []
        values = [
            float(series[idx])
            for idx in indexes
            if idx < len(series) and series[idx] is not None
        ]
        if values:
            extremes.append(reducer(values))
    return extremes


def convert_temperature(value: float, from_unit: str, to_unit: str) -> float:
    from_unit = from_unit.upper()
    to_unit = to_unit.upper()
    if from_unit == to_unit:
        return value
    if from_unit == "C" and to_unit == "F":
        return value * 9 / 5 + 32
    if from_unit == "F" and to_unit == "C":
        return (value - 32) * 5 / 9
    raise ValueError(f"Unsupported temperature conversion: {from_unit} to {to_unit}")
