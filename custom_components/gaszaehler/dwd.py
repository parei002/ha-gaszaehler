"""Daily mean temperatures from the open data of the Deutscher Wetterdienst (DWD).

The station list and the station archive are downloaded as plain files, so no
location or other personal data leaves Home Assistant.
"""

from __future__ import annotations

import asyncio
import io
import math
import re
import zipfile
from dataclasses import dataclass
from datetime import date

import aiohttp

from .const import DWD_BASE

STATION_LIST_URL = f"{DWD_BASE}/recent/KL_Tageswerte_Beschreibung_Stationen.txt"
_TIMEOUT = aiohttp.ClientTimeout(total=60)

_STATION_RE = re.compile(
    r"^(\d{5})\s+(\d{8})\s+(\d{8})\s+(-?\d+)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(.+?)\s{2,}(.+?)\s*$"
)


@dataclass(frozen=True)
class Station:
    """A DWD weather station."""

    station_id: str
    name: str
    latitude: float
    longitude: float
    until: date

    def distance_km(self, latitude: float, longitude: float) -> float:
        """Great-circle distance to a point."""
        p1, p2 = math.radians(latitude), math.radians(self.latitude)
        dphi = p2 - p1
        dlmb = math.radians(self.longitude - longitude)
        a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
        return 12742 * math.asin(math.sqrt(a))


def _ymd(text: str) -> date:
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]))


def parse_station_list(text: str) -> list[Station]:
    """Parse ``KL_Tageswerte_Beschreibung_Stationen.txt``."""
    stations: list[Station] = []
    for line in text.splitlines():
        match = _STATION_RE.match(line)
        if not match:
            continue
        try:
            stations.append(
                Station(
                    station_id=match.group(1),
                    name=match.group(7),
                    latitude=float(match.group(5)),
                    longitude=float(match.group(6)),
                    until=_ymd(match.group(3)),
                )
            )
        except ValueError:
            continue
    return stations


def nearest_station(
    stations: list[Station], latitude: float, longitude: float, *, active_since: date
) -> Station | None:
    """Nearest station that still reports data."""
    active = [s for s in stations if s.until >= active_since]
    if not active:
        return None
    return min(active, key=lambda s: s.distance_km(latitude, longitude))


def parse_product_zip(content: bytes) -> dict[date, float]:
    """Read daily mean temperature (TMK) from a station archive."""
    result: dict[date, float] = {}
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        name = next((n for n in archive.namelist() if n.startswith("produkt_klima_tag")), None)
        if name is None:
            return result
        lines = archive.read(name).decode("latin-1").splitlines()
    if not lines:
        return result
    header = [h.strip() for h in lines[0].split(";")]
    try:
        i_date, i_temp = header.index("MESS_DATUM"), header.index("TMK")
    except ValueError:
        return result
    for line in lines[1:]:
        parts = line.split(";")
        if len(parts) <= max(i_date, i_temp):
            continue
        try:
            value = float(parts[i_temp])
            day = _ymd(parts[i_date].strip())
        except ValueError:
            continue
        if value <= -999:
            continue
        result[day] = value
    return result


def _archive_name(listing: str, station_id: str) -> str | None:
    match = re.search(rf'href="(tageswerte_KL_{station_id}_[0-9_]+_(?:akt|hist)\.zip)"', listing)
    return match.group(1) if match else None


async def _get(session: aiohttp.ClientSession, url: str) -> bytes:
    async with session.get(url, timeout=_TIMEOUT) as response:
        response.raise_for_status()
        return await response.read()


async def async_load_stations(session: aiohttp.ClientSession) -> list[Station]:
    """Download the station list."""
    return parse_station_list((await _get(session, STATION_LIST_URL)).decode("latin-1"))


async def async_fetch_daily_means(
    session: aiohttp.ClientSession, station_id: str, start: date
) -> dict[date, float]:
    """Daily mean temperatures of a station from ``start`` on.

    The "recent" archive covers about the last 500 days; the "historical" one
    is only loaded if ``start`` lies before it.
    """
    result: dict[date, float] = {}
    loop = asyncio.get_running_loop()
    for kind in ("recent", "historical"):
        if kind == "historical" and result and min(result) <= start:
            break
        listing = (await _get(session, f"{DWD_BASE}/{kind}/")).decode("utf-8", "replace")
        name = _archive_name(listing, station_id)
        if name is None:
            continue
        content = await _get(session, f"{DWD_BASE}/{kind}/{name}")
        result.update(await loop.run_in_executor(None, parse_product_zip, content))
    return {d: t for d, t in result.items() if d >= start}
