from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Any

from .http import HttpError, get_json
from .models import Station
from .weather import convert_temperature

AWC_METAR_URL = "https://aviationweather.gov/api/data/metar"


@dataclass(frozen=True)
class ObservationSummary:
    station_code: str
    target_date: str
    source: str
    status: str
    latest_temperature_c: float | None = None
    observed_high_c: float | None = None
    observed_low_c: float | None = None
    latest_observed_at: str | None = None
    sample_size: int = 0
    message: str | None = None

    @property
    def available(self) -> bool:
        return self.status == "ok" and self.sample_size > 0

    def latest_temperature(self, unit: str) -> float | None:
        if self.latest_temperature_c is None:
            return None
        return convert_temperature(self.latest_temperature_c, "C", unit)

    def observed_high(self, unit: str) -> float | None:
        if self.observed_high_c is None:
            return None
        return convert_temperature(self.observed_high_c, "C", unit)

    def observed_low(self, unit: str) -> float | None:
        if self.observed_low_c is None:
            return None
        return convert_temperature(self.observed_low_c, "C", unit)


def fetch_metar_observations(
    station: Station,
    target_date: str,
    hours: int = 36,
) -> ObservationSummary:
    if len(station.code) != 4:
        return ObservationSummary(
            station_code=station.code,
            target_date=target_date,
            source="NOAA/AWC METAR",
            status="unsupported_station",
            message="METAR observations require a four-character station code.",
        )

    try:
        data = get_json(
            AWC_METAR_URL,
            {
                "ids": station.code,
                "format": "json",
                "hours": hours,
            },
            timeout=20,
            retries=1,
        )
    except HttpError as exc:
        return ObservationSummary(
            station_code=station.code,
            target_date=target_date,
            source="NOAA/AWC METAR",
            status="unavailable",
            message=str(exc),
        )

    records = data if isinstance(data, list) else []
    temps: list[tuple[str | None, float]] = []
    for item in records:
        if not isinstance(item, dict):
            continue
        temp_c = metar_temperature_c(item)
        if temp_c is None:
            continue
        observed_at = observed_time(item)
        if observed_at and not observed_at.startswith(target_date):
            continue
        temps.append((observed_at, temp_c))

    if not temps:
        return ObservationSummary(
            station_code=station.code,
            target_date=target_date,
            source="NOAA/AWC METAR",
            status="empty",
            message=f"No METAR temperatures found for {target_date}.",
        )

    ordered = sorted(temps, key=lambda item: item[0] or "")
    latest_at, latest_temp = ordered[-1]
    values = [item[1] for item in ordered]
    return ObservationSummary(
        station_code=station.code,
        target_date=target_date,
        source="NOAA/AWC METAR",
        status="ok",
        latest_temperature_c=latest_temp,
        observed_high_c=max(values),
        observed_low_c=min(values),
        latest_observed_at=latest_at,
        sample_size=len(values),
    )


def metar_temperature_c(item: dict[str, Any]) -> float | None:
    for key in ("temp", "temp_c", "temperature", "temperature_c"):
        value = item.get(key)
        parsed = optional_float(value)
        if parsed is not None:
            return parsed

    raw = str(item.get("rawOb") or item.get("raw_text") or item.get("raw") or "")
    return parse_raw_metar_temperature(raw)


def parse_raw_metar_temperature(raw: str) -> float | None:
    match = re.search(r"\s(M?\d{2})/(?:M?\d{2}|//)\s", f" {raw} ")
    if not match:
        return None
    token = match.group(1)
    if token.startswith("M"):
        return -float(token[1:])
    return float(token)


def observed_time(item: dict[str, Any]) -> str | None:
    for key in ("obsTime", "obs_time", "reportTime", "time", "receiptTime"):
        value = item.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
        text = str(value)
        if text.endswith("Z"):
            return text.replace("Z", "+00:00")
        return text
    return None


def optional_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None
