"""Input field for the date of a new meter reading."""

from __future__ import annotations

from datetime import date

from homeassistant.components.date import DateEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import GasConfigEntry, GaszaehlerCoordinator
from .entity import GaszaehlerEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GasConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the input date."""
    async_add_entities([ReadingDate(entry.runtime_data)])


class ReadingDate(GaszaehlerEntity, DateEntity):
    """Date of the reading; today unless another day was chosen."""

    def __init__(self, coordinator: GaszaehlerCoordinator) -> None:
        """Initialize the input."""
        super().__init__(coordinator, "reading_date")

    @property
    def native_value(self) -> date:
        """Return the chosen date or today."""
        return self.coordinator.input_date or dt_util.now().date()

    async def async_set_value(self, value: date) -> None:
        """Store the chosen date."""
        self.coordinator.input_date = value
        self.async_write_ha_state()
