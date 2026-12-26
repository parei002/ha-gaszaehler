"""Config flow of the Gaszähler integration: a four step setup assistant."""

from __future__ import annotations

from datetime import date
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
from homeassistant.util import dt as dt_util

from . import calc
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
    CONF_NAME,
    CONF_NOTIFY_CONFIRM,
    CONF_NOTIFY_SERVICE,
    CONF_PREV_ARBEITSPREIS,
    CONF_PREV_GRUNDPREIS,
    CONF_PRICE_VALID_FROM,
    CONF_PRICES_GROSS,
    CONF_REMINDER_DAYS,
    CONF_REMINDER_TIME,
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
    DEFAULT_NAME,
    DEFAULT_NAME_KWH,
    DEFAULT_REMINDER_DAYS,
    DEFAULT_REMINDER_TIME,
    DEFAULT_ROOM_TEMPERATURE,
    DEFAULT_VAT_RATE,
    DEFAULT_WEATHER_SOURCE,
    DEFAULT_ZUSTANDSZAHL,
    DOMAIN,
    UNIT_KWH,
    UNIT_M3,
    WEATHER_DWD,
    WEATHER_NONE,
    WEATHER_OPEN_METEO,
)


def _number(minimum: float, maximum: float, step: float, unit: str | None = None) -> selector.NumberSelector:
    config = selector.NumberSelectorConfig(
        min=minimum, max=maximum, step=step, mode=selector.NumberSelectorMode.BOX
    )
    if unit:
        config["unit_of_measurement"] = unit
    return selector.NumberSelector(config)


_TEMPERATURE_ENTITY = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
)
_WEATHER_SELECT = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=[WEATHER_DWD, WEATHER_OPEN_METEO, WEATHER_NONE],
        translation_key="weather_source",
        mode=selector.SelectSelectorMode.LIST,
    )
)

# Optional values that are stored as None when they are cleared.
_OPTIONAL_KEYS = (
    CONF_ABSCHLAG,
    CONF_CONTRACT_END,
    CONF_ANNUAL_KWH,
    CONF_TEMPERATURE_ENTITY,
    CONF_PRICE_VALID_FROM,
    CONF_PREV_ARBEITSPREIS,
    CONF_PREV_GRUNDPREIS,
    CONF_NOTIFY_SERVICE,
    CONF_DWD_STATION,
)


_UNIT_SELECT = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=[UNIT_M3, UNIT_KWH],
        translation_key="meter_unit",
        mode=selector.SelectSelectorMode.LIST,
    )
)


def _unit_schema() -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_NAME, default=DEFAULT_NAME): selector.TextSelector(),
            vol.Required(CONF_METER_UNIT, default=DEFAULT_METER_UNIT): _UNIT_SELECT,
        }
    )


def _meter_schema(unit: str = UNIT_M3) -> vol.Schema:
    fields: dict[Any, Any] = {}
    if unit != UNIT_KWH:
        fields[vol.Required(CONF_BRENNWERT, default=DEFAULT_BRENNWERT)] = _number(5, 15, 0.001, "kWh/m³")
        fields[vol.Required(CONF_ZUSTANDSZAHL, default=DEFAULT_ZUSTANDSZAHL)] = _number(0.8, 1.1, 0.001)
    fields[vol.Required(CONF_METER, default=DEFAULT_METER)] = selector.TextSelector()
    fields[vol.Optional(CONF_INITIAL_CSV)] = selector.TextSelector(selector.TextSelectorConfig(multiline=True))
    return vol.Schema(fields)


def _contract_schema() -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_ARBEITSPREIS, default=10.0): _number(0, 100, 0.01, "ct/kWh"),
            vol.Required(CONF_GRUNDPREIS, default=0): _number(0, 500, 0.01, "€"),
            vol.Required(CONF_PRICES_GROSS, default=True): selector.BooleanSelector(),
            vol.Required(CONF_VAT_RATE, default=DEFAULT_VAT_RATE): _number(0, 30, 0.1, "%"),
            vol.Optional(CONF_ABSCHLAG): _number(0, 5000, 0.01, "€"),
            vol.Required(CONF_CONTRACT_START): selector.DateSelector(),
            vol.Optional(CONF_CONTRACT_END): selector.DateSelector(),
            vol.Optional(CONF_ANNUAL_KWH): _number(0, 1_000_000, 1, "kWh"),
            vol.Optional(CONF_PRICE_VALID_FROM): selector.DateSelector(),
            vol.Optional(CONF_PREV_ARBEITSPREIS): _number(0, 100, 0.01, "ct/kWh"),
            vol.Optional(CONF_PREV_GRUNDPREIS): _number(0, 500, 0.01, "€"),
        }
    )


def _weather_schema() -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_WEATHER_SOURCE, default=DEFAULT_WEATHER_SOURCE): _WEATHER_SELECT,
            vol.Optional(CONF_TEMPERATURE_ENTITY): _TEMPERATURE_ENTITY,
            vol.Required(CONF_FILL_GAPS, default=False): selector.BooleanSelector(),
            vol.Required(CONF_HEATING_LIMIT, default=DEFAULT_HEATING_LIMIT): _number(5, 25, 0.5, "°C"),
            vol.Required(CONF_ROOM_TEMPERATURE, default=DEFAULT_ROOM_TEMPERATURE): _number(15, 25, 0.5, "°C"),
            vol.Required(CONF_CO2_FACTOR, default=DEFAULT_CO2_FACTOR): _number(0, 1, 0.001, "kg/kWh"),
        }
    )


def _station_schema() -> vol.Schema:
    return vol.Schema({vol.Optional(CONF_DWD_STATION): selector.TextSelector()})


def _reminder_schema(hass: HomeAssistant) -> vol.Schema:
    services = hass.services.async_services_for_domain("notify")
    devices = sorted(f"notify.{name}" for name in services if name.startswith("mobile_app_"))
    return vol.Schema(
        {
            vol.Required(CONF_REMINDER_DAYS, default=DEFAULT_REMINDER_DAYS): _number(1, 365, 1, "d"),
            vol.Optional(CONF_NOTIFY_SERVICE): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=devices, custom_value=True, mode=selector.SelectSelectorMode.DROPDOWN
                )
            ),
            vol.Required(CONF_REMINDER_TIME, default=DEFAULT_REMINDER_TIME): selector.TimeSelector(),
            vol.Required(CONF_NOTIFY_CONFIRM, default=True): selector.BooleanSelector(),
        }
    )


def _settings_schema(unit: str = UNIT_M3) -> vol.Schema:
    fields: dict[Any, Any] = {}
    if unit != UNIT_KWH:
        fields[vol.Required(CONF_BRENNWERT)] = _number(5, 15, 0.001, "kWh/m³")
        fields[vol.Required(CONF_ZUSTANDSZAHL)] = _number(0.8, 1.1, 0.001)
    fields.update(
        {
            vol.Optional(CONF_ABSCHLAG): _number(0, 5000, 0.01, "€"),
            vol.Required(CONF_ABSCHLAG_DAY): _number(1, 28, 1),
            vol.Required(CONF_CONTRACT_START): selector.DateSelector(),
            vol.Optional(CONF_CONTRACT_END): selector.DateSelector(),
            vol.Optional(CONF_ANNUAL_KWH): _number(0, 1_000_000, 1, "kWh"),
            vol.Required(CONF_USE_ESTIMATED): selector.BooleanSelector(),
        }
    )
    return vol.Schema(fields)


def _errors(hass: HomeAssistant, data: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """Validate one step; returns errors and description placeholders."""
    errors: dict[str, str] = {}
    placeholders: dict[str, str] = {}
    start, end = data.get(CONF_CONTRACT_START), data.get(CONF_CONTRACT_END)
    if start and end:
        try:
            if date.fromisoformat(end) < date.fromisoformat(start):
                errors[CONF_CONTRACT_END] = "end_before_start"
        except ValueError:
            errors[CONF_CONTRACT_END] = "invalid_date"
    if data.get(CONF_PRICE_VALID_FROM) and data.get(CONF_PREV_ARBEITSPREIS) is None:
        errors[CONF_PREV_ARBEITSPREIS] = "previous_price_missing"
    if csv_text := data.get(CONF_INITIAL_CSV):
        try:
            calc.parse_csv(str(csv_text), default_meter=str(data.get(CONF_METER, DEFAULT_METER)))
        except calc.ReadingError as err:
            errors[CONF_INITIAL_CSV] = "invalid_csv"
            placeholders["error"] = str(err)
    if service := data.get(CONF_NOTIFY_SERVICE):
        if not hass.services.has_service("notify", str(service).removeprefix("notify.")):
            errors[CONF_NOTIFY_SERVICE] = "unknown_notify"
    station = str(data.get(CONF_DWD_STATION) or "").strip()
    if station and not (station.isdigit() and len(station) <= 5):
        errors[CONF_DWD_STATION] = "invalid_station"
    return errors, placeholders


def _clean(data: dict[str, Any]) -> dict[str, Any]:
    result = dict(data)
    if result.get(CONF_DWD_STATION):
        result[CONF_DWD_STATION] = str(result[CONF_DWD_STATION]).strip().zfill(5)
    if result.get(CONF_NOTIFY_SERVICE):
        result[CONF_NOTIFY_SERVICE] = str(result[CONF_NOTIFY_SERVICE]).removeprefix("notify.")
    return result


async def _suggest_station(hass: HomeAssistant) -> tuple[str, str]:
    """Return the nearest DWD station as (id, description) or ("", reason)."""
    from .coordinator import (
        async_find_station,
    )

    try:
        station = await async_find_station(hass, dt_util.now().date())
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return "", "-"
    return station.station_id, f"{station.name} ({station.station_id})"


class GaszaehlerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Setup assistant: meter, contract, weather, reminders."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._data: dict[str, Any] = {}

    async def _step(
        self,
        step_id: str,
        schema: vol.Schema,
        user_input: dict[str, Any] | None,
        next_step: Any,
        *,
        placeholders: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        extra: dict[str, str] = dict(placeholders or {})
        if user_input is not None:
            errors, found = _errors(self.hass, {**self._data, **user_input})
            extra.update(found)
            if not errors:
                self._data.update(user_input)
                return await next_step()
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
            description_placeholders={"error": "", **extra},
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Step 1: name and unit of the meter (m3 for gas, kWh for district heating)."""
        if user_input is None:
            return self.async_show_form(step_id="user", data_schema=_unit_schema(), description_placeholders={"error": ""})
        self._data.update(user_input)
        if user_input[CONF_METER_UNIT] == UNIT_KWH and user_input[CONF_NAME] == DEFAULT_NAME:
            self._data[CONF_NAME] = DEFAULT_NAME_KWH
        return await self.async_step_meter()

    async def async_step_meter(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Step 2: conversion factors (m3 only), meter name, optional history."""
        unit = self._data.get(CONF_METER_UNIT, UNIT_M3)
        return await self._step(
            "meter",
            _meter_schema(unit),
            user_input,
            self.async_step_contract,
            placeholders={"unit": "kWh" if unit == UNIT_KWH else "m³"},
        )

    async def async_step_contract(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Step 2: contract, prices and instalment."""
        return await self._step("contract", _contract_schema(), user_input, self.async_step_weather)

    async def async_step_weather(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Step 3: weather source and heating degree days."""

        async def _next() -> ConfigFlowResult:
            if self._data.get(CONF_WEATHER_SOURCE) == WEATHER_DWD:
                return await self.async_step_dwd_station()
            return await self.async_step_reminder()

        return await self._step("weather", _weather_schema(), user_input, _next)

    async def async_step_dwd_station(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Step 3b: confirm the nearest DWD station or enter another one."""
        if user_input is None:
            station_id, text = await _suggest_station(self.hass)
            return self.async_show_form(
                step_id="dwd_station",
                data_schema=self.add_suggested_values_to_schema(_station_schema(), {CONF_DWD_STATION: station_id}),
                description_placeholders={"station": text, "error": ""},
            )
        return await self._step(
            "dwd_station", _station_schema(), user_input, self.async_step_reminder, placeholders={"station": "-"}
        )

    async def async_step_reminder(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Step 4: reminder and push notification."""

        async def _create() -> ConfigFlowResult:
            data = _clean(self._data)
            return self.async_create_entry(title=str(data.get(CONF_NAME, DEFAULT_NAME)), data=data)

        return await self._step("reminder", _reminder_schema(self.hass), user_input, _create)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> GaszaehlerOptionsFlow:
        """Return the options flow."""
        return GaszaehlerOptionsFlow()


class GaszaehlerOptionsFlow(OptionsFlow):
    """Change the settings later. Price changes are made with the set_price service."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Menu: which part to change."""
        return self.async_show_menu(step_id="init", menu_options=["settings", "weather", "reminder"])

    def _current(self) -> dict[str, Any]:
        return {
            CONF_ABSCHLAG_DAY: DEFAULT_ABSCHLAG_DAY,
            CONF_REMINDER_DAYS: DEFAULT_REMINDER_DAYS,
            CONF_REMINDER_TIME: DEFAULT_REMINDER_TIME,
            CONF_NOTIFY_CONFIRM: True,
            CONF_USE_ESTIMATED: True,
            CONF_WEATHER_SOURCE: DEFAULT_WEATHER_SOURCE,
            CONF_CO2_FACTOR: DEFAULT_CO2_FACTOR,
            CONF_HEATING_LIMIT: DEFAULT_HEATING_LIMIT,
            CONF_ROOM_TEMPERATURE: DEFAULT_ROOM_TEMPERATURE,
            CONF_METER_UNIT: DEFAULT_METER_UNIT,
            CONF_BRENNWERT: DEFAULT_BRENNWERT,
            CONF_ZUSTANDSZAHL: DEFAULT_ZUSTANDSZAHL,
            **self.config_entry.data,
            **self.config_entry.options,
        }

    async def _form(
        self, step_id: str, schema: vol.Schema, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        current = self._current()
        if user_input is not None:
            errors, _ = _errors(self.hass, {**current, **user_input})
            if not errors:
                result = {**self.config_entry.options, **user_input}
                for key in schema.schema:
                    if key.schema in _OPTIONAL_KEYS:
                        result.setdefault(key.schema, None)
                return self.async_create_entry(data=_clean(result))
            current = {**current, **user_input}
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, current),
            errors=errors,
            description_placeholders={"error": ""},
        )

    async def async_step_settings(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Meter factors, instalment and contract."""
        return await self._form("settings", _settings_schema(self._current()[CONF_METER_UNIT]), user_input)

    async def async_step_weather(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Weather source and heating degree days."""
        schema = _weather_schema().extend({vol.Optional(CONF_DWD_STATION): selector.TextSelector()})
        return await self._form("weather", schema, user_input)

    async def async_step_reminder(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Reminder and push notification."""
        return await self._form("reminder", _reminder_schema(self.hass), user_input)
