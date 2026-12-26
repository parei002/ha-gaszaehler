"""Gaszähler: manual gas meter readings with interpolation, costs and weather relation."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, PLATFORMS

CARD_URL = f"/{DOMAIN}/gaszaehler-card.js"
from .coordinator import GasConfigEntry, GaszaehlerCoordinator
from .notifications import ReminderManager
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the services."""
    async_setup_services(hass)
    await _async_register_card(hass)
    return True


async def _async_register_card(hass: HomeAssistant) -> None:
    """Serve the dashboard card and load it in the frontend (if the frontend is running)."""
    if "http" not in hass.config.components or "frontend" not in hass.config.components:
        return
    from homeassistant.components.frontend import add_extra_js_url
    from homeassistant.components.http import StaticPathConfig

    path = Path(__file__).parent / "frontend" / "gaszaehler-card.js"
    await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, str(path), cache_headers=False)])
    add_extra_js_url(hass, CARD_URL)


async def async_setup_entry(hass: HomeAssistant, entry: GasConfigEntry) -> bool:
    """Set up Gaszähler from a config entry."""
    coordinator = GaszaehlerCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    reminder = ReminderManager(hass, coordinator)
    coordinator.reminder = reminder
    reminder.async_start()
    entry.async_on_unload(reminder.async_stop)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_write_statistics()

    async def _midnight(_now: datetime) -> None:
        await coordinator.async_refresh()

    entry.async_on_unload(async_track_time_change(hass, _midnight, hour=0, minute=1, second=0))
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    async def _load_weather() -> None:
        coordinator.defer_weather = False
        await coordinator.async_refresh()

    entry.async_create_background_task(hass, _load_weather(), "gaszaehler_initial_weather")
    return True


async def _async_reload(hass: HomeAssistant, entry: GasConfigEntry) -> None:
    """Reload after the options changed."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: GasConfigEntry) -> bool:
    """Unload the config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
