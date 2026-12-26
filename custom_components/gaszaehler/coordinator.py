"""Coordinator: persistent storage, calculations and statistics."""

from __future__ import annotations

import logging
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import aiohttp
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from . import calc, dwd
from .calc import PricePeriod, Reading, ReadingError
from .const import (
    CONF_ABSCHLAG,
    CONF_ABSCHLAG_DAY,
    CONF_ANNUAL_KWH,
    CONF_ARBEITSPREIS,
    CONF_BRENNWERT,
    CONF_CO2_FACTOR,
    CONF_CONTRACT_END,
    CONF_CONTRACT_START,
    CONF_DWD_STATION,
    CONF_FILL_GAPS,
    CONF_GRUNDPREIS,
    CONF_HEATING_LIMIT,
    CONF_INITIAL_CSV,
    CONF_METER,
    CONF_METER_UNIT,
    CONF_PREV_ARBEITSPREIS,
    CONF_PREV_GRUNDPREIS,
    CONF_PRICE_VALID_FROM,
    CONF_PRICES_GROSS,
    CONF_REMINDER_DAYS,
    CONF_ROOM_TEMPERATURE,
    CONF_TEMPERATURE_ENTITY,
    CONF_USE_ESTIMATED,
    CONF_VAT_RATE,
    CONF_WEATHER_SOURCE,
    CONF_ZUSTANDSZAHL,
    DEFAULT_ABSCHLAG_DAY,
    DEFAULT_BRENNWERT,
    DEFAULT_CO2_FACTOR,
    DEFAULT_HEATING_LIMIT,
    DEFAULT_METER,
    DEFAULT_METER_UNIT,
    DEFAULT_REMINDER_DAYS,
    DEFAULT_ROOM_TEMPERATURE,
    DEFAULT_VAT_RATE,
    DEFAULT_WEATHER_SOURCE,
    DEFAULT_ZUSTANDSZAHL,
    DOMAIN,
    STAT_COST,
    STAT_KWH,
    STAT_M3,
    STORAGE_VERSION,
    UNIT_KWH,
    WEATHER_DWD,
    WEATHER_OPEN_METEO,
)
from .weather import async_fetch_daily_means

_LOGGER = logging.getLogger(__name__)

type GasConfigEntry = ConfigEntry[GaszaehlerCoordinator]


@dataclass
class GasData:
    """Computed values handed to the entities."""

    values: dict[str, float | int | None] = field(default_factory=dict)
    attributes: dict[str, dict[str, Any]] = field(default_factory=dict)
    monthly: list[dict[str, Any]] = field(default_factory=list)
    last_reading: Reading | None = None


def _round(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


async def async_find_station(hass: HomeAssistant, today: date) -> dwd.Station:
    """Nearest active DWD station for the Home Assistant location."""
    stations = await dwd.async_load_stations(async_get_clientsession(hass))
    station = dwd.nearest_station(
        stations, hass.config.latitude, hass.config.longitude, active_since=today - timedelta(days=14)
    )
    if station is None:
        raise ValueError("no active DWD station found")
    return station


class GaszaehlerCoordinator(DataUpdateCoordinator[GasData]):
    """Holds readings, prices and weather data and computes all values."""

    config_entry: GasConfigEntry

    def __init__(self, hass: HomeAssistant, entry: GasConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(hours=6),
        )
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self.readings: list[Reading] = []
        self.prices: list[PricePeriod] = []
        self.temps: dict[date, float] = {}
        self._temps_fetched: datetime | None = None
        self._temps_source: str | None = None
        self.warning: str | None = None
        self.dwd_station: dict[str, Any] | None = None
        self.reminder: Any = None  # ReminderManager, set up in __init__.py
        self.issues: list[str] = []
        # State of the input entities (number, date) used by the save button.
        self.input_value: float | None = None
        self.input_date: date | None = None
        # Skip network access during setup; a background refresh follows.
        self.defer_weather = True

    # ------------------------------------------------------------------ #
    # Configuration helpers
    # ------------------------------------------------------------------ #
    @property
    def cfg(self) -> dict[str, Any]:
        """Return data and options merged (options win) including defaults."""
        merged: dict[str, Any] = {
            CONF_METER_UNIT: DEFAULT_METER_UNIT,
            CONF_BRENNWERT: DEFAULT_BRENNWERT,
            CONF_ZUSTANDSZAHL: DEFAULT_ZUSTANDSZAHL,
            CONF_ABSCHLAG_DAY: DEFAULT_ABSCHLAG_DAY,
            CONF_HEATING_LIMIT: DEFAULT_HEATING_LIMIT,
            CONF_ROOM_TEMPERATURE: DEFAULT_ROOM_TEMPERATURE,
            CONF_REMINDER_DAYS: DEFAULT_REMINDER_DAYS,
            CONF_METER: DEFAULT_METER,
            CONF_USE_ESTIMATED: True,
            CONF_WEATHER_SOURCE: DEFAULT_WEATHER_SOURCE,
            CONF_PRICES_GROSS: True,
            CONF_VAT_RATE: DEFAULT_VAT_RATE,
            CONF_CO2_FACTOR: DEFAULT_CO2_FACTOR,
        }
        merged.update(self.config_entry.data)
        merged.update(self.config_entry.options)
        return merged

    @property
    def is_kwh(self) -> bool:
        """True if the meter counts kWh directly (district heating)."""
        return self.cfg[CONF_METER_UNIT] == UNIT_KWH

    @property
    def factor(self) -> float:
        """kWh per meter unit: Brennwert times Zustandszahl, or 1 for a kWh meter."""
        if self.is_kwh:
            return 1.0
        cfg = self.cfg
        return float(cfg[CONF_BRENNWERT]) * float(cfg[CONF_ZUSTANDSZAHL])

    @property
    def current_meter(self) -> str:
        """Identifier of the meter of the latest reading."""
        ordered = calc.ordered(self.readings)
        return ordered[-1].meter if ordered else str(self.cfg[CONF_METER])

    @property
    def vat_multiplier(self) -> float:
        """Factor that turns entered prices into gross prices."""
        cfg = self.cfg
        return 1.0 if cfg.get(CONF_PRICES_GROSS, True) else 1 + float(cfg.get(CONF_VAT_RATE) or 0) / 100

    def _today(self) -> date:
        return dt_util.now().date()

    @staticmethod
    def _opt_date(value: Any) -> date | None:
        if not value:
            return None
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            return None

    # ------------------------------------------------------------------ #
    # Storage
    # ------------------------------------------------------------------ #
    async def _async_setup(self) -> None:
        """Load persisted data before the first refresh."""
        stored = await self._store.async_load() or {}
        self.readings = calc.ordered(Reading.from_dict(r) for r in stored.get("readings", []))
        self.prices = sorted(
            (PricePeriod.from_dict(p) for p in stored.get("prices", [])),
            key=lambda p: p.valid_from,
        )
        self.temps = {date.fromisoformat(k): float(v) for k, v in stored.get("temps", {}).items()}
        self.dwd_station = stored.get("dwd_station")
        self._temps_source = stored.get("temps_source")
        fetched = stored.get("temps_fetched")
        self._temps_fetched = dt_util.parse_datetime(fetched) if fetched else None

        if "readings" not in stored and (csv_text := self.cfg.get(CONF_INITIAL_CSV)):
            try:
                self.readings = calc.merge_many(
                    [], calc.parse_csv(str(csv_text), default_meter=str(self.cfg[CONF_METER]))
                )
            except ReadingError as err:
                _LOGGER.warning("Initial readings could not be imported: %s", err)
        if not self.prices:
            self._seed_prices()
        if "readings" not in stored or not stored.get("prices"):
            await self._async_save()

    def _seed_prices(self) -> None:
        """Create the first price period(s) from the setup data."""
        cfg = self.cfg
        if cfg.get(CONF_ARBEITSPREIS) is None:
            return
        mult = self.vat_multiplier
        start = self._opt_date(cfg.get(CONF_CONTRACT_START)) or date(self._today().year, 1, 1)
        current = PricePeriod(start, float(cfg[CONF_ARBEITSPREIS]) * mult, float(cfg.get(CONF_GRUNDPREIS, 0.0)) * mult)
        valid_from = self._opt_date(cfg.get(CONF_PRICE_VALID_FROM))
        prev_work = cfg.get(CONF_PREV_ARBEITSPREIS)
        if valid_from and prev_work is not None:
            first = min([start, valid_from, *(r.day for r in self.readings)])
            if first < valid_from:
                self.prices = [
                    PricePeriod(first, float(prev_work) * mult, float(cfg.get(CONF_PREV_GRUNDPREIS) or 0.0) * mult),
                    PricePeriod(valid_from, current.arbeitspreis_ct, current.grundpreis_eur),
                ]
                return
        self.prices = [current]

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "readings": [r.as_dict() for r in self.readings],
                "prices": [p.as_dict() for p in self.prices],
                "temps": {d.isoformat(): round(t, 2) for d, t in self.temps.items()},
                "temps_fetched": self._temps_fetched.isoformat() if self._temps_fetched else None,
                "temps_source": self._temps_source,
                "dwd_station": self.dwd_station,
            }
        )

    # ------------------------------------------------------------------ #
    # Weather
    # ------------------------------------------------------------------ #
    async def _async_update_temperatures(self, today: date) -> None:
        cfg = self.cfg
        entity = cfg.get(CONF_TEMPERATURE_ENTITY)
        source = cfg.get(CONF_WEATHER_SOURCE, DEFAULT_WEATHER_SOURCE)
        use_open_meteo = source == WEATHER_OPEN_METEO
        use_dwd = source == WEATHER_DWD
        if not (entity or use_open_meteo or use_dwd) or not self.readings:
            return
        first = min(r.day for r in self.readings)
        yesterday = today - timedelta(days=1)
        if first > yesterday:
            return

        # A different source or station would mix measurements: start over.
        source_key = f"{source}|{cfg.get(CONF_DWD_STATION) or ''}|{entity or ''}"
        if self._temps_source != source_key:
            if self._temps_source is not None:
                self.temps.clear()
                self._temps_fetched = None
            self._temps_source = source_key

        age = None if self._temps_fetched is None else dt_util.utcnow() - self._temps_fetched
        needs_fetch = (
            age is None
            or age > timedelta(hours=5)
            or (yesterday not in self.temps and age > timedelta(minutes=30))
        )
        if not needs_fetch:
            return

        if not self.temps or min(self.temps) > first:
            start = first
        else:
            start = max(first, max(self.temps) - timedelta(days=14))

        fetched: dict[date, float] = {}
        failed = False
        if use_open_meteo:
            try:
                fetched.update(
                    await async_fetch_daily_means(
                        async_get_clientsession(self.hass),
                        self.hass.config.latitude,
                        self.hass.config.longitude,
                        start,
                        yesterday,
                        self.hass.config.time_zone,
                        today,
                    )
                )
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                failed = True
                _LOGGER.warning("Could not load temperatures from Open-Meteo: %s", err)
        if use_dwd:
            try:
                fetched.update(await self._async_dwd_means(start))
            except (aiohttp.ClientError, TimeoutError, ValueError, zipfile.BadZipFile) as err:
                failed = True
                _LOGGER.warning("Could not load temperatures from the DWD: %s", err)
            missing = {
                d
                for d in calc.daterange(start, yesterday + timedelta(days=1))
                if d not in self.temps and d not in fetched
            }
            if missing and cfg.get(CONF_FILL_GAPS):
                try:
                    extra = await async_fetch_daily_means(
                        async_get_clientsession(self.hass),
                        self.hass.config.latitude,
                        self.hass.config.longitude,
                        min(missing),
                        max(missing),
                        self.hass.config.time_zone,
                        today,
                    )
                    fetched.update({d: t for d, t in extra.items() if d in missing})
                except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                    _LOGGER.warning("Could not fill temperature gaps from Open-Meteo: %s", err)
        if entity:
            try:
                fetched.update(await self._async_sensor_means(str(entity), start))
            except Exception as err:  # noqa: BLE001 - recorder errors must not break the update
                _LOGGER.warning("Could not read temperature statistics of %s: %s", entity, err)
        if fetched:
            self.temps.update(fetched)
        if fetched or not failed:
            self._temps_fetched = dt_util.utcnow()
            await self._async_save()

    async def _async_dwd_means(self, start: date) -> dict[date, float]:
        """Daily means of the configured or nearest DWD station."""
        session = async_get_clientsession(self.hass)
        configured = str(self.cfg.get(CONF_DWD_STATION) or "").strip()
        station_id = configured.zfill(5) if configured else None
        if station_id is not None:
            if not self.dwd_station or self.dwd_station.get("id") != station_id:
                self.dwd_station = {"id": station_id, "name": None}
        else:
            if self.dwd_station is None:
                station = await async_find_station(self.hass, self._today())
                self.dwd_station = {"id": station.station_id, "name": station.name}
                await self._async_save()
        station_id = self.dwd_station["id"]  # type: ignore[index]
        return await dwd.async_fetch_daily_means(session, station_id, start)

    async def _async_sensor_means(self, entity_id: str, start: date) -> dict[date, float]:
        """Daily mean values of a temperature sensor from the recorder statistics."""
        start_dt = dt_util.start_of_local_day(start)
        rows = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            start_dt,
            None,
            {entity_id},
            "day",
            None,
            {"mean"},
        )
        result: dict[date, float] = {}
        for row in rows.get(entity_id, []):
            mean = row.get("mean")
            if mean is None:
                continue
            day = dt_util.as_local(dt_util.utc_from_timestamp(row["start"])).date()
            result[day] = float(mean)
        return result

    # ------------------------------------------------------------------ #
    # Update
    # ------------------------------------------------------------------ #
    async def _async_update_data(self) -> GasData:
        today = self._today()
        if not self.defer_weather:
            await self._async_update_temperatures(today)
        return self._compute(today)

    def _compute(self, today: date) -> GasData:
        cfg = self.cfg
        factor = self.factor
        use_estimated = bool(cfg[CONF_USE_ESTIMATED])
        data = GasData()

        series, issues = calc.build_series(self.readings, use_estimated=use_estimated)
        self.issues = issues
        if not series:
            return data

        daily = calc.daily_consumption(series)
        last_day = series[-1][0]
        hdd = (
            calc.hdd_map(self.temps, float(cfg[CONF_HEATING_LIMIT]), float(cfg[CONF_ROOM_TEMPERATURE]))
            if self.temps
            else None
        )
        model = calc.fit_model(series, hdd) if hdd else None
        ext, estimated = calc.extend_daily(daily, last_day, today, model=model, hdd=hdd)
        coarse = calc.coarse_days(series)
        prices = self.prices

        def agg(start: date, end: date) -> calc.Agg:
            return calc.aggregate(
                ext, start, end, factor=factor, prices=prices, hdd=hdd, estimated_days=estimated
            )

        month_start = calc.month_start(today)
        next_month = calc.add_months(month_start, 1)
        last_month_start = calc.add_months(month_start, -1)
        year_start = date(today.year, 1, 1)
        year_end = date(today.year + 1, 1, 1)

        cur_month = agg(month_start, next_month)
        last_month = agg(last_month_start, month_start)
        year = agg(year_start, year_end)
        last_year = agg(date(today.year - 1, 1, 1), year_start)
        last30 = agg(today - timedelta(days=30), today)
        last7 = agg(today - timedelta(days=7), today)
        same_month_last_year = agg(calc.add_months(month_start, -12), calc.add_months(month_start, -11))

        v = data.values
        attrs = data.attributes

        # Meter
        used = [r for r in calc.ordered(self.readings) if use_estimated or not r.estimated]
        last = used[-1]
        data.last_reading = last
        since = sum(ext.get(d, 0.0) for d in calc.daterange(last_day, today))
        v["last_reading"] = last.value
        attrs["last_reading"] = {
            "date": last.day.isoformat(),
            "meter": last.meter,
            "estimated": last.estimated,
            "note": last.note,
            "readings": len(self.readings),
        }
        v["meter_estimated"] = _round(last.value + since, 1)
        v["days_since_reading"] = (today - last.day).days
        attrs["days_since_reading"] = {
            "reminder_days": int(cfg[CONF_REMINDER_DAYS]),
            "warning": self.warning,
            "issues": issues,
        }

        # Consumption
        v["consumption_month_m3"] = _round(cur_month.m3, 1)
        v["consumption_month_kwh"] = _round(cur_month.kwh, 0)
        attrs["consumption_month_kwh"] = {
            "days_covered": cur_month.days,
            "days_estimated": cur_month.days_estimated,
        }
        has_last_month = last_month.days > 0
        v["consumption_last_month_m3"] = _round(last_month.m3, 1) if has_last_month else None
        v["consumption_last_month_kwh"] = _round(last_month.kwh, 0) if has_last_month else None
        last_month_len = (month_start - last_month_start).days
        attrs["consumption_last_month_kwh"] = {
            "month": last_month_start.strftime("%Y-%m"),
            "complete": last_month.days == last_month_len,
            "days_estimated": last_month.days_estimated,
            "rough": sum(1 for d in calc.daterange(last_month_start, month_start) if d in coarse)
            > last_month_len / 2,
        }
        v["consumption_year_m3"] = _round(year.m3, 1)
        v["consumption_year_kwh"] = _round(year.kwh, 0)
        attrs["consumption_year_kwh"] = {
            "year": today.year,
            "days_covered": year.days,
            "days_estimated": year.days_estimated,
        }
        v["consumption_last_year_kwh"] = _round(last_year.kwh, 0) if last_year.days else None
        attrs["consumption_last_year_kwh"] = {"year": today.year - 1, "days_covered": last_year.days}
        v["consumption_7d_kwh"] = _round(last7.kwh, 0) if last7.days else None
        v["consumption_30d_kwh"] = _round(last30.kwh, 0) if last30.days else None
        v["consumption_last_year_month_kwh"] = (
            _round(same_month_last_year.kwh, 0) if same_month_last_year.days else None
        )
        attrs["consumption_last_year_month_kwh"] = {
            "month": calc.add_months(month_start, -12).strftime("%Y-%m"),
            "days_covered": same_month_last_year.days,
        }
        v["avg_daily_kwh_30d"] = _round(last30.kwh / last30.days, 1) if last30.days else None

        # Costs
        v["cost_month"] = _round(cur_month.cost) if cur_month.days_priced else None
        v["cost_last_month"] = _round(last_month.cost) if last_month.days_priced else None
        attrs["cost_last_month"] = {
            "month": last_month_start.strftime("%Y-%m"),
            "work_price_part": _round(last_month.cost_work),
            "base_price_part": _round(last_month.cost_base),
        }
        v["cost_year"] = _round(year.cost) if year.days_priced else None
        attrs["cost_year"] = {
            "work_price_part": _round(year.cost_work),
            "base_price_part": _round(year.cost_base),
        }

        # Forecast and instalments
        forecast = calc.forecast_remaining(ext, today, model=model, hdd=hdd)
        fc_cost: float | None = None
        if forecast:
            rest, method = forecast
            rest_agg = calc.aggregate(rest, today, year_end, factor=factor, prices=prices)
            fc_kwh = year.kwh + rest_agg.kwh
            fc_cost = (
                year.cost + rest_agg.cost if (year.days_priced or rest_agg.days_priced) else None
            )
            v["year_forecast_kwh"] = _round(fc_kwh, 0)
            v["year_forecast_cost"] = _round(fc_cost)
            attrs["year_forecast_kwh"] = {"method": method}
            attrs["year_forecast_cost"] = {"method": method}
        horizon = today + timedelta(days=60)
        next60 = calc.aggregate(
            calc.forecast_days(ext, today, horizon, model=model, hdd=hdd),
            today,
            horizon,
            factor=factor,
            prices=prices,
        )
        if next60.days:
            v["forecast_next_60d_kwh"] = _round(next60.kwh, 0)
            v["forecast_next_60d_cost"] = _round(next60.cost) if next60.days_priced else None
            attrs["forecast_next_60d_kwh"] = {"until": horizon.isoformat()}
        if hdd:
            past = [p for p in series if p[0] <= year_start]
            model_py = calc.fit_model(past, hdd) if len(past) >= 3 else None
            adjusted = calc.weather_adjusted(model_py, hdd, ext, year_start, today, factor=factor)
            if adjusted:
                v["weather_adjusted_diff_kwh"] = _round(adjusted[1], 0)
                attrs["weather_adjusted_diff_kwh"] = {
                    "expected_kwh": _round(adjusted[0], 0),
                    "note": "actual minus expected with last year's weather model; negative = saved",
                }
        abschlag = float(cfg.get(CONF_ABSCHLAG) or 0)
        contract_start = self._opt_date(cfg.get(CONF_CONTRACT_START))
        contract_end = self._opt_date(cfg.get(CONF_CONTRACT_END))
        if abschlag > 0 and prices:
            paid_now, paid_total = calc.abschlaege_paid(
                abschlag,
                today,
                due_day=int(cfg[CONF_ABSCHLAG_DAY]),
                contract_start=contract_start,
            )
            if year.days_priced:
                v["balance_now"] = _round(paid_now - year.cost)
                attrs["balance_now"] = {"paid_instalments": _round(paid_now), "costs": _round(year.cost)}
            if fc_cost is not None:
                v["balance_forecast"] = _round(paid_total - fc_cost)
                attrs["balance_forecast"] = {
                    "paid_instalments_year": _round(paid_total),
                    "forecast_costs": _round(fc_cost),
                    "note": "positive = Guthaben, negative = Nachzahlung",
                }

        # Contract quantity
        annual = float(cfg.get(CONF_ANNUAL_KWH) or 0)
        price_now = calc.price_for(today, prices)
        derived = False
        if annual <= 0 and abschlag > 0 and price_now:
            annual = calc.derived_annual_kwh(abschlag, price_now.arbeitspreis_ct, price_now.grundpreis_eur)
            derived = annual > 0
        if annual > 0:
            v["contract_used_percent_year"] = _round(100 * year.kwh / annual, 1)
            if forecast:
                v["forecast_percent_of_contract"] = _round(100 * v["year_forecast_kwh"] / annual, 1)
            v["contract_remaining_year_kwh"] = _round(annual - year.kwh, 0)
            attrs["contract_remaining_year_kwh"] = {
                "annual_contract_kwh": _round(annual, 0),
                "used_kwh": _round(year.kwh, 0),
                "derived_from_instalment": derived,
            }
            if contract_start and contract_end and contract_end >= contract_start:
                term_days = (contract_end - contract_start).days + 1
                total = annual * term_days / 365.25
                used_total = agg(contract_start, today).kwh
                v["contract_remaining_total_kwh"] = _round(total - used_total, 0)
                v["contract_used_percent_total"] = _round(100 * used_total / total, 1) if total else None
                attrs["contract_remaining_total_kwh"] = {
                    "contract_kwh_total": _round(total, 0),
                    "used_kwh": _round(used_total, 0),
                    "used_percent": _round(100 * used_total / total, 1) if total else None,
                    "contract_start": contract_start.isoformat(),
                    "contract_end": contract_end.isoformat(),
                    "derived_from_instalment": derived,
                }

        v["co2_year_kg"] = _round(year.kwh * float(cfg[CONF_CO2_FACTOR]), 0)

        # Weather relation
        if hdd:
            v["hdd_month"] = _round(cur_month.hdd, 0) if cur_month.hdd_days else None
            first_day, last_day = min(r.day for r in self.readings), today - timedelta(days=1)
            attrs["hdd_month"] = {
                "weather_station": self.dwd_station,
                "temperatures_from": min(self.temps).isoformat(),
                "temperatures_to": max(self.temps).isoformat(),
                "days_without_temperature": sum(
                    1 for d in calc.daterange(first_day, last_day + timedelta(days=1)) if d not in self.temps
                ),
            }
            v["hdd_last_month"] = _round(last_month.hdd, 0) if last_month.hdd_days else None
            v["kwh_per_hdd_last_month"] = (
                _round(last_month.kwh / last_month.hdd, 2) if last_month.hdd >= 20 else None
            )
        if model:
            v["base_load_kwh_day"] = _round(model.base_m3_day * factor, 1)
            v["heating_kwh_per_hdd"] = _round(model.m3_per_hdd * factor, 2)
            info = {
                "r2": _round(model.r2, 2),
                "intervals_used": model.intervals,
                "reliable": model.reliable,
            }
            attrs["base_load_kwh_day"] = info
            attrs["heating_kwh_per_hdd"] = info

        data.monthly = calc.monthly_table(
            ext, today, factor=factor, prices=prices, hdd=hdd, estimated_days=estimated, coarse=coarse
        )
        v["monthly_overview"] = len(data.monthly)
        attrs["monthly_overview"] = {"months": data.monthly}
        return data

    # ------------------------------------------------------------------ #
    # Mutations (used by services and the input entities)
    # ------------------------------------------------------------------ #
    def _validate(self, candidate: list[Reading]) -> None:
        try:
            calc.build_series(candidate, use_estimated=bool(self.cfg[CONF_USE_ESTIMATED]), strict=True)
        except ReadingError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_reading",
                translation_placeholders={"error": str(err)},
            ) from err

    async def _async_commit(self, readings: list[Reading], *, stats_since: date | None = None) -> None:
        self.readings = readings
        await self._async_save()
        await self.async_refresh()
        self.async_write_statistics(since=stats_since)

    async def async_add_reading(
        self,
        day: date,
        value: float,
        *,
        meter: str | None = None,
        estimated: bool = False,
        note: str = "",
    ) -> None:
        """Add (or replace) a reading."""
        if day > self._today():
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="future_date")
        new = Reading(day, round(float(value), 4), meter or self.current_meter, estimated, note)
        candidate = calc.merge_reading(self.readings, new)
        self._validate(candidate)
        self.warning = calc.plausibility_warning(
            candidate, new, use_estimated=bool(self.cfg[CONF_USE_ESTIMATED])
        )
        if self.warning:
            _LOGGER.warning(self.warning)
        # A reading after all others leaves the older statistics unchanged:
        # only the new section has to be written.
        previous, _ = calc.build_series(self.readings, use_estimated=bool(self.cfg[CONF_USE_ESTIMATED]))
        append_from = previous[-1][0] if previous and day > previous[-1][0] else None
        await self._async_commit(candidate, stats_since=append_from)

    async def async_delete_reading(self, day: date, meter: str | None = None) -> None:
        """Delete the reading(s) of ``day``."""
        remaining = calc.remove_reading(self.readings, day, meter)
        if len(remaining) == len(self.readings):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="reading_not_found",
                translation_placeholders={"date": day.isoformat()},
            )
        self.warning = None
        await self._async_commit(remaining)

    async def async_replace_meter(
        self,
        day: date,
        old_final: float,
        new_start: float = 0.0,
        new_meter: str | None = None,
    ) -> None:
        """Record a meter replacement on ``day``."""
        if day > self._today():
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="future_date")
        old_meter = self.current_meter
        meters = {r.meter for r in self.readings}
        name = new_meter or str(len(meters) + 1)
        if name == old_meter:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="same_meter")
        candidate = calc.merge_reading(
            self.readings, Reading(day, round(float(old_final), 4), old_meter, False, "Ausbau")
        )
        candidate = calc.merge_reading(
            candidate, Reading(day, round(float(new_start), 4), name, False, "Einbau")
        )
        self._validate(candidate)
        self.warning = None
        await self._async_commit(candidate)

    async def async_import_csv(self, text: str, *, unit: str | None = None, replace: bool = False) -> int:
        """Import readings from CSV text; returns the number of imported rows."""
        try:
            parsed = calc.parse_csv(
                text,
                default_meter=self.current_meter,
                kwh_per_m3=self.factor if (unit or self.cfg[CONF_METER_UNIT]) == UNIT_KWH else None,
            )
        except ReadingError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_reading",
                translation_placeholders={"error": str(err)},
            ) from err
        if any(r.day > self._today() for r in parsed):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="future_date")
        candidate = calc.merge_many([] if replace else self.readings, parsed)
        self._validate(candidate)
        self.warning = None
        await self._async_commit(candidate)
        return len(parsed)

    async def async_set_price(self, valid_from: date, arbeitspreis_ct: float, grundpreis_eur: float) -> None:
        """Add (or replace) a price period."""
        periods = [p for p in self.prices if p.valid_from != valid_from]
        mult = self.vat_multiplier
        periods.append(PricePeriod(valid_from, float(arbeitspreis_ct) * mult, float(grundpreis_eur) * mult))
        self.prices = sorted(periods, key=lambda p: p.valid_from)
        await self._async_save()
        await self.async_refresh()
        self.async_write_statistics()

    def export_rows(self, kind: str) -> list[list[Any]]:
        """Rows for the CSV export: ``readings`` or ``daily`` (with weather and costs)."""
        if kind == "readings":
            rows: list[list[Any]] = [
                ["datum", "stand_kwh" if self.is_kwh else "stand_m3", "zaehler", "geschaetzt", "hinweis"]
            ]
            rows += [
                [r.day.isoformat(), r.value, r.meter, int(r.estimated), r.note] for r in calc.ordered(self.readings)
            ]
            return rows
        series, _ = calc.build_series(self.readings, use_estimated=bool(self.cfg[CONF_USE_ESTIMATED]))
        daily = calc.daily_consumption(series) if series else {}
        cfg = self.cfg
        hdd = (
            calc.hdd_map(self.temps, float(cfg[CONF_HEATING_LIMIT]), float(cfg[CONF_ROOM_TEMPERATURE]))
            if self.temps
            else {}
        )
        costs = calc.daily_costs(daily, factor=self.factor, prices=self.prices)
        header = ["datum", "verbrauch_m3", "verbrauch_kwh", "temperatur_c", "heizgradtage", "kosten_eur"]
        if self.is_kwh:
            header.pop(1)
        rows = [header]
        for day in sorted(daily):
            rows.append(
                [
                    day.isoformat(),
                    *([] if self.is_kwh else [round(daily[day], 4)]),
                    round(daily[day] * self.factor, 3),
                    self.temps.get(day, ""),
                    round(hdd[day], 2) if day in hdd else "",
                    round(costs[day], 4) if day in costs else "",
                ]
            )
        return rows

    # ------------------------------------------------------------------ #
    # Long-term statistics (smooth the stair-step for the Energy dashboard)
    # ------------------------------------------------------------------ #
    def async_write_statistics(self, since: date | None = None) -> None:
        """(Re)write the interpolated statistics for the measured period.

        With ``since`` only hours from that day on are written; the older rows
        must still be valid (readings were only appended).
        """
        series, _ = calc.build_series(self.readings, use_estimated=bool(self.cfg[CONF_USE_ESTIMATED]))
        if len(series) < 2:
            return
        daily = calc.daily_consumption(series)
        factor = self.factor
        tz = dt_util.get_default_time_zone()
        german = self.hass.config.language.startswith("de")
        if self.is_kwh:
            specs = (
                (
                    STAT_KWH,
                    "Wärmeverbrauch (Ablesungen, kWh)" if german else "Heat consumption (readings, kWh)",
                    "kWh",
                    "energy",
                    daily,
                ),
                (
                    STAT_COST,
                    "Wärmekosten (Ablesungen)" if german else "Heat cost (readings)",
                    "EUR",
                    None,
                    calc.daily_costs(daily, factor=factor, prices=self.prices),
                ),
            )
        else:
            specs = (
                (STAT_M3, "Gasverbrauch (Ablesungen)" if german else "Gas consumption (readings)", "m³", "volume", daily),
                (
                    STAT_KWH,
                    "Gasverbrauch (Ablesungen, kWh)" if german else "Gas consumption (readings, kWh)",
                    "kWh",
                    "energy",
                    {d: m3 * factor for d, m3 in daily.items()},
                ),
                (
                    STAT_COST,
                    "Gaskosten (Ablesungen)" if german else "Gas cost (readings)",
                    "EUR",
                    None,
                    calc.daily_costs(daily, factor=factor, prices=self.prices),
                ),
            )
        cutoff = dt_util.as_utc(dt_util.start_of_local_day(since)) if since else None
        for statistic_id, name, unit, unit_class, values in specs:
            rows = calc.hourly_cumulative(values, tz)
            if cutoff is not None:
                rows = [row for row in rows if row[0] >= cutoff]
            if not rows:
                continue
            async_add_external_statistics(
                self.hass,
                StatisticMetaData(
                    mean_type=StatisticMeanType.NONE,
                    has_sum=True,
                    name=name,
                    source=DOMAIN,
                    statistic_id=statistic_id,
                    unit_class=unit_class,
                    unit_of_measurement=unit,
                ),
                [StatisticData(start=start, state=total, sum=total) for start, total in rows],
            )
