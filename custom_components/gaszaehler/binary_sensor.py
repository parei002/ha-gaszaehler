"""Binary sensor: is a new reading due?"""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_REMINDER_DAYS, DEFAULT_REMINDER_DAYS
from .coordinator import GasConfigEntry, GaszaehlerCoordinator
from .entity import GaszaehlerEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GasConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensor."""
    async_add_entities([ReadingDueBinarySensor(entry.runtime_data)])


class ReadingDueBinarySensor(GaszaehlerEntity, BinarySensorEntity):
    """On when the last reading is older than the configured reminder interval."""

    def __init__(self, coordinator: GaszaehlerCoordinator) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator, "reading_due")

    @property
    def is_on(self) -> bool:
        """Return True if a new reading is due."""
        days = self.coordinator.data.values.get("days_since_reading")
        if days is None:
            return True
        limit = int(self.coordinator.cfg.get(CONF_REMINDER_DAYS, DEFAULT_REMINDER_DAYS))
        return int(days) >= limit
