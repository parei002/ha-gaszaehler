"""Sensors of the Gaszähler integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfTime, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GasConfigEntry, GaszaehlerCoordinator
from .entity import GaszaehlerEntity

PARALLEL_UPDATES = 0

M3 = UnitOfVolume.CUBIC_METERS
KWH = UnitOfEnergy.KILO_WATT_HOUR
EUR = "EUR"


def _gas(key: str, precision: int = 1) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.GAS,
        native_unit_of_measurement=M3,
        suggested_display_precision=precision,
    )


def _energy(key: str) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=KWH,
        suggested_display_precision=0,
    )


def _money(key: str) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=EUR,
        suggested_display_precision=2,
    )


def _plain(key: str, unit: str | None, precision: int = 1) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key,
        translation_key=key,
        native_unit_of_measurement=unit,
        suggested_display_precision=precision,
    )


SENSORS: tuple[SensorEntityDescription, ...] = (
    _gas("last_reading", 1),
    _gas("meter_estimated", 1),
    SensorEntityDescription(
        key="days_since_reading",
        translation_key="days_since_reading",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.DAYS,
        suggested_display_precision=0,
    ),
    _gas("consumption_month_m3"),
    _energy("consumption_month_kwh"),
    _gas("consumption_last_month_m3"),
    _energy("consumption_last_month_kwh"),
    _gas("consumption_year_m3", 0),
    _energy("consumption_year_kwh"),
    _energy("consumption_last_year_kwh"),
    _energy("consumption_7d_kwh"),
    _energy("consumption_30d_kwh"),
    _energy("consumption_last_year_month_kwh"),
    _energy("forecast_next_60d_kwh"),
    _money("forecast_next_60d_cost"),
    _plain("weather_adjusted_diff_kwh", "kWh", 0),
    _plain("contract_used_percent_year", "%", 0),
    _plain("contract_used_percent_total", "%", 0),
    _plain("forecast_percent_of_contract", "%", 0),
    _plain("avg_daily_kwh_30d", "kWh/d"),
    _money("cost_month"),
    _money("cost_last_month"),
    _money("cost_year"),
    _energy("year_forecast_kwh"),
    _money("year_forecast_cost"),
    _money("balance_now"),
    _money("balance_forecast"),
    _energy("contract_remaining_year_kwh"),
    _energy("contract_remaining_total_kwh"),
    _plain("co2_year_kg", "kg", 0),
    _plain("hdd_month", "Kd", 0),
    _plain("hdd_last_month", "Kd", 0),
    _plain("kwh_per_hdd_last_month", "kWh/Kd", 2),
    _plain("base_load_kwh_day", "kWh/d", 1),
    _plain("heating_kwh_per_hdd", "kWh/Kd", 2),
    SensorEntityDescription(
        key="monthly_overview",
        translation_key="monthly_overview",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


# Sensors that only exist for a volume meter (m3); a kWh meter has no volume.
_VOLUME_ONLY = {"consumption_month_m3", "consumption_last_month_m3", "consumption_year_m3"}
# Meter readings are shown in the unit of the meter.
_READING_KEYS = {"last_reading", "meter_estimated"}


def _descriptions(kwh_meter: bool) -> tuple[SensorEntityDescription, ...]:
    if not kwh_meter:
        return SENSORS
    return tuple(
        _energy(d.key) if d.key in _READING_KEYS else d for d in SENSORS if d.key not in _VOLUME_ONLY
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GasConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        GaszaehlerSensor(coordinator, description) for description in _descriptions(coordinator.is_kwh)
    )


class GaszaehlerSensor(GaszaehlerEntity, SensorEntity):
    """A calculated gas sensor."""

    # The month table can be large; keep it out of the recorder database.
    _unrecorded_attributes = frozenset({"months", "issues"})

    def __init__(self, coordinator: GaszaehlerCoordinator, description: SensorEntityDescription) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | int | None:
        """Return the calculated value."""
        return self.coordinator.data.values.get(self._key)

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """Return additional information such as the calculation method."""
        return self.coordinator.data.attributes.get(self._key)
