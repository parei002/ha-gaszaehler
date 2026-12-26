"""Services of the Gaszähler integration."""

from __future__ import annotations

import csv
import io
from functools import partial
from pathlib import Path

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import GaszaehlerCoordinator

SERVICE_ADD_READING = "add_reading"
SERVICE_DELETE_READING = "delete_reading"
SERVICE_REPLACE_METER = "replace_meter"
SERVICE_IMPORT_READINGS = "import_readings"
SERVICE_SET_PRICE = "set_price"
SERVICE_REFRESH_STATISTICS = "refresh_statistics"
SERVICE_EXPORT_DATA = "export_data"
SERVICE_SEND_REMINDER = "send_reminder"

_NUMBER = vol.All(vol.Coerce(float), vol.Range(min=0))

ADD_READING_SCHEMA = vol.Schema(
    {
        vol.Optional("date"): cv.date,
        vol.Required("value"): _NUMBER,
        vol.Optional("meter"): cv.string,
        vol.Optional("estimated", default=False): cv.boolean,
        vol.Optional("note", default=""): cv.string,
    }
)
DELETE_READING_SCHEMA = vol.Schema({vol.Required("date"): cv.date, vol.Optional("meter"): cv.string})
REPLACE_METER_SCHEMA = vol.Schema(
    {
        vol.Optional("date"): cv.date,
        vol.Required("old_meter_final"): _NUMBER,
        vol.Optional("new_meter_start", default=0): _NUMBER,
        vol.Optional("new_meter"): cv.string,
    }
)
IMPORT_SCHEMA = vol.Schema(
    {
        vol.Optional("file"): cv.string,
        vol.Optional("csv"): cv.string,
        vol.Optional("unit"): vol.In(["m3", "kwh"]),
        vol.Optional("replace", default=False): cv.boolean,
    }
)
SET_PRICE_SCHEMA = vol.Schema(
    {
        vol.Required("valid_from"): cv.date,
        vol.Required("arbeitspreis"): _NUMBER,
        vol.Required("grundpreis"): _NUMBER,
    }
)
EXPORT_SCHEMA = vol.Schema(
    {
        vol.Optional("data", default="daily"): vol.In(["readings", "daily"]),
        vol.Optional("file"): cv.string,
        vol.Optional("decimal_comma", default=True): cv.boolean,
    }
)


def _coordinator(hass: HomeAssistant) -> GaszaehlerCoordinator:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_loaded")
    return entries[0].runtime_data


def async_setup_services(hass: HomeAssistant) -> None:
    """Register all services."""

    async def add_reading(call: ServiceCall) -> None:
        await _coordinator(hass).async_add_reading(
            call.data.get("date") or dt_util.now().date(),
            call.data["value"],
            meter=call.data.get("meter"),
            estimated=call.data["estimated"],
            note=call.data["note"],
        )

    async def delete_reading(call: ServiceCall) -> None:
        await _coordinator(hass).async_delete_reading(call.data["date"], call.data.get("meter"))

    async def replace_meter(call: ServiceCall) -> None:
        await _coordinator(hass).async_replace_meter(
            call.data.get("date") or dt_util.now().date(),
            call.data["old_meter_final"],
            call.data["new_meter_start"],
            call.data.get("new_meter"),
        )

    async def import_readings(call: ServiceCall) -> dict[str, int]:
        coordinator = _coordinator(hass)
        text = call.data.get("csv")
        if call.data.get("file"):
            path = Path(hass.config.path(call.data["file"]))
            if not hass.config.is_allowed_path(str(path)):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="path_not_allowed",
                    translation_placeholders={"path": str(path)},
                )
            try:
                text = await hass.async_add_executor_job(partial(path.read_text, encoding="utf-8-sig"))
            except OSError as err:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="file_unreadable",
                    translation_placeholders={"path": str(path), "error": str(err)},
                ) from err
        if not text:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_import_source")
        imported = await coordinator.async_import_csv(
            text, unit=call.data.get("unit"), replace=call.data["replace"]
        )
        return {"imported": imported}

    async def set_price(call: ServiceCall) -> None:
        await _coordinator(hass).async_set_price(
            call.data["valid_from"], call.data["arbeitspreis"], call.data["grundpreis"]
        )

    async def refresh_statistics(call: ServiceCall) -> None:
        coordinator = _coordinator(hass)
        await coordinator.async_refresh()
        coordinator.async_write_statistics()

    async def export_data(call: ServiceCall) -> dict[str, str]:
        coordinator = _coordinator(hass)
        kind = call.data["data"]
        name = call.data.get("file") or f"www/gaszaehler_{kind}.csv"
        path = Path(hass.config.path(name))
        if not hass.config.is_allowed_path(str(path)):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="path_not_allowed",
                translation_placeholders={"path": str(path)},
            )
        rows = coordinator.export_rows(kind)

        def _write() -> None:
            buffer = io.StringIO()
            writer = csv.writer(buffer, delimiter=";", lineterminator="\n")
            for row in rows:
                writer.writerow(
                    [str(c).replace(".", ",") if call.data["decimal_comma"] and isinstance(c, float) else c for c in row]
                )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(buffer.getvalue(), encoding="utf-8-sig")

        try:
            await hass.async_add_executor_job(_write)
        except OSError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="file_unreadable",
                translation_placeholders={"path": str(path), "error": str(err)},
            ) from err
        return {"file": str(path)}

    async def send_reminder(call: ServiceCall) -> None:
        reminder = _coordinator(hass).reminder
        if reminder is None:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_notify")
        await reminder.async_send_reminder()

    hass.services.async_register(DOMAIN, SERVICE_ADD_READING, add_reading, schema=ADD_READING_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_DELETE_READING, delete_reading, schema=DELETE_READING_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_REPLACE_METER, replace_meter, schema=REPLACE_METER_SCHEMA)
    hass.services.async_register(
        DOMAIN,
        SERVICE_IMPORT_READINGS,
        import_readings,
        schema=IMPORT_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(DOMAIN, SERVICE_SET_PRICE, set_price, schema=SET_PRICE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_REFRESH_STATISTICS, refresh_statistics)
    hass.services.async_register(
        DOMAIN, SERVICE_EXPORT_DATA, export_data, schema=EXPORT_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    hass.services.async_register(DOMAIN, SERVICE_SEND_REMINDER, send_reminder)
