"""Button that saves the entered meter reading."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import GasConfigEntry, GaszaehlerCoordinator
from .entity import GaszaehlerEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GasConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the button."""
    async_add_entities([SaveReadingButton(entry.runtime_data)])


class SaveReadingButton(GaszaehlerEntity, ButtonEntity):
    """Saves the value of the input field with the chosen date."""

    def __init__(self, coordinator: GaszaehlerCoordinator) -> None:
        """Initialize the button."""
        super().__init__(coordinator, "save_reading")

    async def async_press(self) -> None:
        """Save the reading."""
        value = self.coordinator.input_value
        if value is None or value <= 0:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_value")
        day = self.coordinator.input_date or dt_util.now().date()
        await self.coordinator.async_add_reading(day, value)
        self.coordinator.input_value = value
        self.coordinator.input_date = None
