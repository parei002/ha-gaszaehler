"""Daily mean temperatures from Open-Meteo (no API key needed)."""

from __future__ import annotations

import logging
from datetime import date, timedelta

import aiohttp

from .const import OPEN_METEO_ARCHIVE, OPEN_METEO_FORECAST

_LOGGER = logging.getLogger(__name__)

# The archive lags a few days behind; newer days come from the forecast API.
ARCHIVE_DELAY_DAYS = 7
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)


def parse_daily(payload: dict) -> dict[date, float]:
    """Extract ``{day: mean temperature}`` from an Open-Meteo response."""
    daily = payload.get("daily") or {}
    days = daily.get("time") or []
    temps = daily.get("temperature_2m_mean") or []
    result: dict[date, float] = {}
    for day, temp in zip(days, temps, strict=False):
        if temp is None:
            continue
        result[date.fromisoformat(day)] = float(temp)
    return result


async def async_fetch_daily_means(
    session: aiohttp.ClientSession,
    latitude: float,
    longitude: float,
    start: date,
    end: date,
    time_zone: str,
    today: date,
) -> dict[date, float]:
    """Return daily mean temperatures for ``start``..``end`` (inclusive).

    Raises :class:`aiohttp.ClientError` or :class:`TimeoutError` on failures.
    """
    result: dict[date, float] = {}
    archive_end = min(end, today - timedelta(days=ARCHIVE_DELAY_DAYS))
    base = {
        "latitude": f"{latitude:.2f}",
        "longitude": f"{longitude:.2f}",
        "daily": "temperature_2m_mean",
        "timezone": time_zone,
    }
    if start <= archive_end:
        params = {**base, "start_date": start.isoformat(), "end_date": archive_end.isoformat()}
        async with session.get(OPEN_METEO_ARCHIVE, params=params, timeout=REQUEST_TIMEOUT) as resp:
            resp.raise_for_status()
            result.update(parse_daily(await resp.json()))

    recent_start = max(start, archive_end + timedelta(days=1))
    if recent_start <= end:
        past_days = min((today - recent_start).days + 1, 92)
        params = {**base, "past_days": str(max(past_days, 1)), "forecast_days": "1"}
        async with session.get(OPEN_METEO_FORECAST, params=params, timeout=REQUEST_TIMEOUT) as resp:
            resp.raise_for_status()
            recent = parse_daily(await resp.json())
        # Only whole days that are in the past and inside the requested range.
        result.update({d: t for d, t in recent.items() if recent_start <= d <= end and d < today})
    _LOGGER.debug("Fetched %d daily temperatures from Open-Meteo", len(result))
    return result
