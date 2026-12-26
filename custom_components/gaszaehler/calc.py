"""Pure calculation logic of the Gaszähler integration.

This module has no Home Assistant imports so it can be tested on its own.

Conventions
-----------
* A reading dated ``D`` is the meter value at 00:00 local time of day ``D``.
* Between two readings the consumption is distributed linearly (equal amount
  per day). Day ``D`` covers ``[D, D + 1)``.
* Meter replacement: the last reading of the old meter and the first reading
  of the new meter are treated as the same moment, so the continuous
  cumulative value does not jump.
* All prices are gross values exactly as printed on the invoice.
"""

from __future__ import annotations

import calendar
import csv
import io
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo

_EPS = 1e-9


class ReadingError(ValueError):
    """Raised when readings are invalid (e.g. a falling meter value)."""


# --------------------------------------------------------------------------- #
# Data classes
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Reading:
    """One manual meter reading."""

    day: date
    value: float
    meter: str = "1"
    estimated: bool = False
    note: str = ""

    def as_dict(self) -> dict:
        """Return a JSON-serialisable dict."""
        return {
            "date": self.day.isoformat(),
            "value": self.value,
            "meter": self.meter,
            "estimated": self.estimated,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: Mapping) -> Reading:
        """Create a reading from :meth:`as_dict` output."""
        return cls(
            day=date.fromisoformat(data["date"]),
            value=float(data["value"]),
            meter=str(data.get("meter", "1")),
            estimated=bool(data.get("estimated", False)),
            note=str(data.get("note", "")),
        )


@dataclass(frozen=True)
class PricePeriod:
    """Gas price valid from a given day (gross)."""

    valid_from: date
    arbeitspreis_ct: float  # ct per kWh
    grundpreis_eur: float  # EUR per month

    def as_dict(self) -> dict:
        """Return a JSON-serialisable dict."""
        return {
            "valid_from": self.valid_from.isoformat(),
            "arbeitspreis_ct": self.arbeitspreis_ct,
            "grundpreis_eur": self.grundpreis_eur,
        }

    @classmethod
    def from_dict(cls, data: Mapping) -> PricePeriod:
        """Create a price period from :meth:`as_dict` output."""
        return cls(
            valid_from=date.fromisoformat(data["valid_from"]),
            arbeitspreis_ct=float(data["arbeitspreis_ct"]),
            grundpreis_eur=float(data["grundpreis_eur"]),
        )


@dataclass
class Agg:
    """Aggregated values over a period."""

    m3: float = 0.0
    kwh: float = 0.0
    cost: float = 0.0
    cost_work: float = 0.0
    cost_base: float = 0.0
    days: int = 0
    days_estimated: int = 0
    days_priced: int = 0
    hdd: float = 0.0
    hdd_days: int = 0


@dataclass(frozen=True)
class HeatModel:
    """Consumption model: m3 per day = base + m3_per_hdd * HDD."""

    base_m3_day: float
    m3_per_hdd: float
    r2: float
    intervals: int

    @property
    def reliable(self) -> bool:
        """Whether the fit is good enough to be used for forecasts."""
        return self.r2 >= 0.5 and self.intervals >= 6

    def predict(self, hdd_day: float) -> float:
        """Predict daily consumption in m3."""
        return self.base_m3_day + self.m3_per_hdd * hdd_day


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
_DMY = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{2}|\d{4})$")
_UNIT_SUFFIX = re.compile(r"\s*(m3|m³|kwh)\s*$", re.IGNORECASE)
_TRUE = {"1", "true", "ja", "j", "yes", "y", "x", "wahr"}


def parse_date(text: str) -> date:
    """Parse ``YYYY-MM-DD`` or ``DD.MM.YYYY`` (also ``DD.MM.YY``)."""
    text = text.strip()
    if m := _DMY.match(text):
        day, month, year = int(m[1]), int(m[2]), int(m[3])
        if year < 100:
            year += 2000
        return date(year, month, day)
    return date.fromisoformat(text[:10])


def parse_number(text: str) -> float:
    """Parse a number. A comma means decimal comma (dots are thousands).

    Without a comma a dot is the decimal point. Thousands separators without a
    decimal comma are therefore not supported (``15.360`` is 15.36).
    """
    text = _UNIT_SUFFIX.sub("", text.strip().replace(" ", "").replace(" ", ""))
    if not text:
        raise ValueError("empty number")
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    return float(text)


_HEADER_ALIASES = {
    "date": {"datum", "date", "ablesedatum", "ablesung"},
    "value": {"stand", "value", "zaehlerstand", "reading", "wert", "m3"},
    "meter": {"zaehler", "meter", "zaehlernummer", "zaehler-id"},
    "estimated": {"geschaetzt", "estimated", "schaetzung"},
    "note": {"hinweis", "note", "notiz", "bemerkung", "kommentar"},
}


def _norm(header: str) -> str:
    return (
        header.strip()
        .lower()
        .replace("ä", "ae")
        .replace("ö", "oe")
        .replace("ü", "ue")
        .replace("ß", "ss")
        .replace("³", "3")
    )


def parse_csv(
    text: str, *, default_meter: str = "1", kwh_per_m3: float | None = None
) -> list[Reading]:
    """Parse readings from CSV text.

    Header columns (any order, German or English): ``datum``, ``stand``,
    optional ``zaehler``, ``geschaetzt``, ``hinweis``. Without header the
    columns are taken in that order. If ``kwh_per_m3`` is given the values are
    interpreted as kWh and converted to m3.
    """
    text = text.lstrip("﻿")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise ReadingError("Die Datei ist leer.")
    first = lines[0]
    delimiter = ";" if ";" in first else "\t" if "\t" in first else ","
    rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter))

    columns = {"date": 0, "value": 1, "meter": 2, "estimated": 3, "note": 4}
    start = 0
    try:
        parse_date(rows[0][0])
    except (ValueError, IndexError):
        header = [_norm(h) for h in rows[0]]
        columns = {}
        for key, aliases in _HEADER_ALIASES.items():
            for idx, name in enumerate(header):
                if name in aliases:
                    columns[key] = idx
                    break
        if "date" not in columns or "value" not in columns:
            raise ReadingError(
                "Kopfzeile nicht erkannt: benötigt werden die Spalten 'datum' und 'stand'."
            )
        start = 1

    readings: list[Reading] = []
    for line_no, row in enumerate(rows[start:], start=start + 1):

        def cell(key: str, _row: list[str] = row) -> str:
            idx = columns.get(key)
            return _row[idx].strip() if idx is not None and idx < len(_row) else ""

        try:
            day = parse_date(cell("date"))
            value = parse_number(cell("value"))
        except ValueError as err:
            raise ReadingError(f"Zeile {line_no}: ungültiges Datum oder ungültiger Zählerstand ({err}).") from err
        if kwh_per_m3:
            value = value / kwh_per_m3
        readings.append(
            Reading(
                day=day,
                value=round(value, 4),
                meter=cell("meter") or default_meter,
                estimated=cell("estimated").lower() in _TRUE,
                note=cell("note"),
            )
        )
    return readings


# --------------------------------------------------------------------------- #
# Readings management
# --------------------------------------------------------------------------- #
def ordered(readings: Iterable[Reading]) -> list[Reading]:
    """Sort by day; readings of the same day follow the order the meters appeared in."""
    items = list(readings)
    first: dict[str, tuple[date, int]] = {}
    for idx, reading in enumerate(items):
        current = first.get(reading.meter)
        if current is None or (reading.day, idx) < current:
            first[reading.meter] = (reading.day, idx)
    rank = {meter: i for i, (meter, _) in enumerate(sorted(first.items(), key=lambda kv: kv[1]))}
    return sorted(items, key=lambda r: (r.day, rank[r.meter]))


def merge_reading(readings: Sequence[Reading], new: Reading) -> list[Reading]:
    """Add ``new``; a reading of the same day and meter is replaced."""
    result = [r for r in readings if not (r.day == new.day and r.meter == new.meter)]
    result.append(new)
    return ordered(result)


def merge_many(readings: Sequence[Reading], new: Iterable[Reading]) -> list[Reading]:
    """Merge several readings (see :func:`merge_reading`)."""
    result = list(readings)
    for item in new:
        result = merge_reading(result, item)
    return result


def remove_reading(readings: Sequence[Reading], day: date, meter: str | None = None) -> list[Reading]:
    """Remove readings of ``day`` (optionally only for one meter)."""
    return [r for r in readings if not (r.day == day and (meter is None or r.meter == meter))]


def build_series(
    readings: Sequence[Reading], *, use_estimated: bool = True, strict: bool = False
) -> tuple[list[tuple[date, float]], list[str]]:
    """Return the continuous cumulative series ``[(day, m3)]`` and issues.

    With ``strict`` an invalid reading raises :class:`ReadingError`; otherwise
    it is skipped and reported in the issue list.
    """
    items = ordered(r for r in readings if use_estimated or not r.estimated)
    series: list[tuple[date, float]] = []
    issues: list[str] = []
    offset = 0.0
    prev: Reading | None = None
    for reading in items:
        if prev is not None and reading.meter != prev.meter:
            # Meter replaced: continuous at the swap.
            new_offset = prev.value + offset - reading.value
            cum = reading.value + new_offset
            candidate_offset = new_offset
        else:
            candidate_offset = offset
            cum = reading.value + offset
            if prev is not None and reading.value < prev.value - _EPS:
                message = (
                    f"Zählerstand {reading.value:g} am {reading.day:%d.%m.%Y} ist niedriger "
                    f"als der vorherige Stand {prev.value:g} vom {prev.day:%d.%m.%Y}."
                )
                if strict:
                    raise ReadingError(message)
                issues.append(message)
                continue
        if series and series[-1][0] == reading.day:
            if abs(series[-1][1] - cum) > 1e-6:
                message = f"Zwei unterschiedliche Stände am {reading.day:%d.%m.%Y}."
                if strict:
                    raise ReadingError(message)
                issues.append(message)
                continue
        else:
            series.append((reading.day, cum))
        offset = candidate_offset
        prev = reading
    return series, issues


def intervals(
    series: Sequence[tuple[date, float]],
) -> Iterator[tuple[date, float, date, float, int]]:
    """Yield ``(d1, c1, d2, c2, days)`` for consecutive readings."""
    for (d1, c1), (d2, c2) in zip(series, series[1:], strict=False):
        days = (d2 - d1).days
        if days > 0:
            yield d1, c1, d2, c2, days


def daily_consumption(series: Sequence[tuple[date, float]]) -> dict[date, float]:
    """Linear interpolation: m3 for each day between first and last reading."""
    daily: dict[date, float] = {}
    for d1, c1, _d2, c2, days in intervals(series):
        rate = (c2 - c1) / days
        for i in range(days):
            daily[d1 + timedelta(days=i)] = rate
    return daily


def plausibility_warning(
    readings: Sequence[Reading], new: Reading, *, use_estimated: bool = True
) -> str | None:
    """Warn if the new reading implies an unusually high consumption rate."""
    series, _ = build_series(readings, use_estimated=use_estimated)
    rates = [(d1, d2, (c2 - c1) / n) for d1, c1, d2, c2, n in intervals(series) if n >= 3]
    if len(rates) < 5:
        return None
    adjacent = [r for r in rates if r[0] == new.day or r[1] == new.day]
    others = [r[2] for r in rates if r not in adjacent]
    if not adjacent or not others:
        return None
    peak = max(others)
    for _d1, _d2, rate in adjacent:
        if rate > 1.5 * peak and rate > 5:
            return (
                f"Der neue Stand ergibt {rate:.1f} m³/Tag, mehr als das 1,5-Fache des bisher "
                f"höchsten Werts ({peak:.1f} m³/Tag). Bitte prüfen."
            )
    return None


# --------------------------------------------------------------------------- #
# Dates, weather
# --------------------------------------------------------------------------- #
def daterange(start: date, end: date) -> Iterator[date]:
    """Yield days from ``start`` up to but excluding ``end``."""
    day = start
    while day < end:
        yield day
        day += timedelta(days=1)


def month_start(day: date) -> date:
    """First day of the month of ``day``."""
    return day.replace(day=1)


def add_months(day: date, months: int) -> date:
    """Return the first day of the month ``months`` after ``day``'s month."""
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def heating_degree_day(tmean: float, limit: float = 15.0, room: float = 20.0) -> float:
    """Heizgradtag (VDI 3807): ``room - tmean`` if ``tmean < limit`` else 0."""
    return room - tmean if tmean < limit else 0.0


def hdd_map(temps: Mapping[date, float], limit: float = 15.0, room: float = 20.0) -> dict[date, float]:
    """Convert daily mean temperatures to heating degree days."""
    return {d: heating_degree_day(t, limit, room) for d, t in temps.items()}


# --------------------------------------------------------------------------- #
# Prices and costs
# --------------------------------------------------------------------------- #
def price_for(day: date, prices: Sequence[PricePeriod]) -> PricePeriod | None:
    """Return the price period valid on ``day``."""
    valid = [p for p in prices if p.valid_from <= day]
    return max(valid, key=lambda p: p.valid_from) if valid else None


def aggregate(
    daily: Mapping[date, float],
    start: date,
    end: date,
    *,
    factor: float,
    prices: Sequence[PricePeriod],
    hdd: Mapping[date, float] | None = None,
    estimated_days: frozenset[date] | set[date] = frozenset(),
) -> Agg:
    """Aggregate ``daily`` (m3) over ``[start, end)``."""
    agg = Agg()
    for day in daterange(start, end):
        m3 = daily.get(day)
        if m3 is None:
            continue
        kwh = m3 * factor
        agg.m3 += m3
        agg.kwh += kwh
        agg.days += 1
        if day in estimated_days:
            agg.days_estimated += 1
        if hdd is not None and day in hdd:
            agg.hdd += hdd[day]
            agg.hdd_days += 1
        if price := price_for(day, prices):
            work = kwh * price.arbeitspreis_ct / 100
            base = price.grundpreis_eur / calendar.monthrange(day.year, day.month)[1]
            agg.cost_work += work
            agg.cost_base += base
            agg.cost += work + base
            agg.days_priced += 1
    return agg


def daily_costs(
    daily: Mapping[date, float], *, factor: float, prices: Sequence[PricePeriod]
) -> dict[date, float]:
    """Cost in EUR per day (work price plus pro-rata base price)."""
    result: dict[date, float] = {}
    for day, m3 in daily.items():
        if price := price_for(day, prices):
            base = price.grundpreis_eur / calendar.monthrange(day.year, day.month)[1]
            result[day] = m3 * factor * price.arbeitspreis_ct / 100 + base
    return result


def coarse_days(series: Sequence[tuple[date, float]], threshold: int = 35) -> set[date]:
    """Days that lie in a reading interval longer than ``threshold`` days.

    Their monthly values are only a rough linear spread.
    """
    result: set[date] = set()
    for d1, _c1, _d2, _c2, n in intervals(series):
        if n > threshold:
            result.update(d1 + timedelta(days=i) for i in range(n))
    return result


def monthly_table(
    daily: Mapping[date, float],
    today: date,
    *,
    factor: float,
    prices: Sequence[PricePeriod],
    hdd: Mapping[date, float] | None,
    estimated_days: set[date],
    coarse: set[date] | frozenset[date] = frozenset(),
) -> list[dict]:
    """Month by month overview from the first month with data to ``today``."""
    if not daily:
        return []
    first = month_start(min(daily))
    last = month_start(today)
    rows: list[dict] = []
    current = first
    while current <= last:
        nxt = add_months(current, 1)
        agg = aggregate(
            daily, current, nxt, factor=factor, prices=prices, hdd=hdd, estimated_days=estimated_days
        )
        length = (nxt - current).days
        rows.append(
            {
                "month": current.strftime("%Y-%m"),
                "m3": round(agg.m3, 1),
                "kwh": round(agg.kwh),
                "cost": round(agg.cost, 2) if agg.days_priced else None,
                "hdd": round(agg.hdd, 1) if agg.hdd_days else None,
                "days": agg.days,
                "complete": agg.days == length,
                "estimated_days": agg.days_estimated,
                "rough": sum(1 for d in daterange(current, nxt) if d in coarse) > length / 2,
            }
        )
        current = nxt
    return rows


# --------------------------------------------------------------------------- #
# Model, extrapolation and forecast
# --------------------------------------------------------------------------- #
def fit_model(
    series: Sequence[tuple[date, float]],
    hdd: Mapping[date, float],
    *,
    min_days: int = 5,
    min_intervals: int = 6,
) -> HeatModel | None:
    """Least squares fit ``m3 = a * days + b * HDD`` over reading intervals."""
    pts: list[tuple[int, float, float]] = []
    for d1, c1, d2, c2, n in intervals(series):
        if n < min_days:
            continue
        days = [d1 + timedelta(days=i) for i in range(n)]
        if any(d not in hdd for d in days):
            continue
        pts.append((n, sum(hdd[d] for d in days), c2 - c1))
    if len(pts) < min_intervals:
        return None
    snn = sum(n * n for n, _h, _y in pts)
    snh = sum(n * h for n, h, _y in pts)
    shh = sum(h * h for _n, h, _y in pts)
    sny = sum(n * y for n, _h, y in pts)
    shy = sum(h * y for _n, h, y in pts)
    det = snn * shh - snh * snh
    if det <= 1e-9 * max(snn * shh, 1.0):
        return None
    a = (sny * shh - shy * snh) / det
    b = (shy * snn - sny * snh) / det
    if a < 0:
        a, b = 0.0, (shy / shh if shh > 0 else 0.0)
    if b < 0:
        a, b = (sny / snn if snn > 0 else 0.0), 0.0
    mean_y = sum(y for _n, _h, y in pts) / len(pts)
    ss_res = sum((y - a * n - b * h) ** 2 for n, h, y in pts)
    ss_tot = sum((y - mean_y) ** 2 for _n, _h, y in pts)
    r2 = 1 - ss_res / ss_tot if ss_tot > _EPS else 0.0
    return HeatModel(base_m3_day=a, m3_per_hdd=b, r2=r2, intervals=len(pts))


def reference_hdd(hdd: Mapping[date, float], day: date, window: int = 3) -> float | None:
    """Mean HDD of the same calendar day (±``window`` days) in earlier years."""
    values: list[float] = []
    years = {d.year for d in hdd if d.year < day.year}
    for year in years:
        last = calendar.monthrange(year, day.month)[1]
        base = date(year, day.month, min(day.day, last))
        near = [hdd[base + timedelta(days=k)] for k in range(-window, window + 1) if (base + timedelta(days=k)) in hdd]
        if len(near) >= window:
            values.append(sum(near) / len(near))
    return sum(values) / len(values) if values else None


def extend_daily(
    daily: Mapping[date, float],
    last_reading: date,
    today: date,
    *,
    model: HeatModel | None,
    hdd: Mapping[date, float] | None,
    lookback: int = 30,
) -> tuple[dict[date, float], set[date]]:
    """Fill the days after the last reading up to yesterday with an estimate."""
    extended = dict(daily)
    estimated: set[date] = set()
    if last_reading >= today or not daily:
        return extended, estimated
    recent = [daily[d] for d in daterange(last_reading - timedelta(days=lookback), last_reading) if d in daily]
    mean_rate = sum(recent) / len(recent) if recent else 0.0
    for day in daterange(last_reading, today):
        if model and model.reliable and hdd is not None and day in hdd:
            value = model.predict(hdd[day])
        else:
            value = mean_rate
        extended[day] = max(value, 0.0)
        estimated.add(day)
    return extended, estimated


def forecast_remaining(
    daily: Mapping[date, float],
    today: date,
    *,
    model: HeatModel | None,
    hdd: Mapping[date, float] | None,
) -> tuple[dict[date, float], str] | None:
    """Forecast m3 per day from ``today`` to the end of the year.

    Returns ``(values, method)`` where method is ``hdd`` (weather model with
    typical weather), ``vorjahr`` (previous year scaled to this year) or
    ``linear``. ``None`` if the year has too little data.
    """
    year = today.year
    start = date(year, 1, 1)
    end = date(year + 1, 1, 1)
    ytd_days = list(daterange(start, today))
    covered = sum(1 for d in ytd_days if d in daily)
    if not ytd_days or covered < 0.9 * len(ytd_days):
        return None
    remaining_days = list(daterange(today, end))
    if not remaining_days:
        return {}, "hdd"

    if model and model.reliable and hdd:
        result: dict[date, float] = {}
        for day in remaining_days:
            ref = reference_hdd(hdd, day)
            if ref is None:
                result = {}
                break
            result[day] = model.predict(ref)
        if result:
            return result, "hdd"

    def last_year(d: date) -> date:
        return date(d.year - 1, d.month, min(d.day, calendar.monthrange(d.year - 1, d.month)[1]))

    if all(last_year(d) in daily for d in remaining_days) and all(last_year(d) in daily for d in ytd_days):
        ytd_now = sum(daily.get(d, 0.0) for d in ytd_days)
        ytd_prev = sum(daily[last_year(d)] for d in ytd_days)
        ratio = min(max(ytd_now / ytd_prev, 0.6), 1.4) if ytd_prev > _EPS else 1.0
        return {d: daily[last_year(d)] * ratio for d in remaining_days}, "vorjahr"

    recent = [daily[d] for d in daterange(today - timedelta(days=60), today) if d in daily]
    rate = sum(recent) / len(recent) if recent else 0.0
    return {d: rate for d in remaining_days}, "linear"


def forecast_days(
    daily: Mapping[date, float],
    start: date,
    end: date,
    *,
    model: HeatModel | None,
    hdd: Mapping[date, float] | None,
) -> dict[date, float]:
    """Forecast m3 per day for ``start`` <= day < ``end`` (any horizon).

    Uses the weather model with typical weather, otherwise the previous year
    scaled by the last 90 days, otherwise the mean of the last 60 days.
    """
    days = list(daterange(start, end))
    if not days:
        return {}
    if model and model.reliable and hdd:
        result = {d: model.predict(ref) for d in days if (ref := reference_hdd(hdd, d)) is not None}
        if len(result) == len(days):
            return result

    def last_year(d: date) -> date:
        return date(d.year - 1, d.month, min(d.day, calendar.monthrange(d.year - 1, d.month)[1]))

    ref_days = list(daterange(start - timedelta(days=90), start))
    if all(last_year(d) in daily for d in days) and all(d in daily and last_year(d) in daily for d in ref_days):
        now = sum(daily[d] for d in ref_days)
        prev = sum(daily[last_year(d)] for d in ref_days)
        ratio = min(max(now / prev, 0.6), 1.4) if prev > _EPS else 1.0
        return {d: daily[last_year(d)] * ratio for d in days}
    recent = [daily[d] for d in daterange(start - timedelta(days=60), start) if d in daily]
    rate = sum(recent) / len(recent) if recent else 0.0
    return {d: rate for d in days}


def weather_adjusted(
    model: HeatModel | None,
    hdd: Mapping[date, float] | None,
    daily: Mapping[date, float],
    start: date,
    end: date,
    *,
    factor: float,
) -> tuple[float, float] | None:
    """Expected kWh from ``model`` for the real weather and the difference.

    Only days with weather and consumption data count; at least 90 % of the
    period must be covered. Returns ``(expected_kwh, actual_minus_expected)``.
    """
    if not model or not model.reliable or not hdd:
        return None
    days = list(daterange(start, end))
    usable = [d for d in days if d in hdd and d in daily]
    if not days or len(usable) < 0.9 * len(days):
        return None
    expected = sum(model.predict(hdd[d]) for d in usable) * factor
    actual = sum(daily[d] for d in usable) * factor
    return expected, actual - expected


def abschlaege_paid(
    abschlag: float, today: date, *, due_day: int, contract_start: date | None, year: int | None = None
) -> tuple[float, float]:
    """Return ``(paid_so_far, total_for_year)`` of the monthly instalments."""
    year = year or today.year
    first_month = 1
    if contract_start and contract_start.year == year:
        first_month = contract_start.month
    elif contract_start and contract_start.year > year:
        return 0.0, 0.0
    total_months = 12 - first_month + 1
    paid_months = 0
    for month in range(first_month, 13):
        due = date(year, month, min(due_day, calendar.monthrange(year, month)[1]))
        if due <= today:
            paid_months += 1
    return paid_months * abschlag, total_months * abschlag


def derived_annual_kwh(abschlag: float, arbeitspreis_ct: float, grundpreis_eur: float) -> float:
    """Annual quantity covered by the instalments (instalment minus base price)."""
    if arbeitspreis_ct <= 0:
        return 0.0
    return max(abschlag - grundpreis_eur, 0.0) * 12 / (arbeitspreis_ct / 100)


# --------------------------------------------------------------------------- #
# Hourly series for long-term statistics
# --------------------------------------------------------------------------- #
def hourly_cumulative(daily: Mapping[date, float], tz: tzinfo) -> list[tuple[datetime, float]]:
    """Spread daily values evenly over their hours.

    Returns ``(hour_start_utc, cumulative_sum_at_end_of_hour)`` starting at 0.
    """
    if not daily:
        return []
    first, last = min(daily), max(daily)
    rows: list[tuple[datetime, float]] = []
    total = 0.0
    day = first
    while day <= last:
        value = daily.get(day, 0.0)
        begin = datetime.combine(day, time(0, 0), tzinfo=tz).astimezone(timezone.utc)
        finish = datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=tz).astimezone(timezone.utc)
        hours = round((finish - begin).total_seconds() / 3600)
        for i in range(hours):
            total += value / hours
            rows.append((begin + timedelta(hours=i), total))
        day += timedelta(days=1)
    return rows
