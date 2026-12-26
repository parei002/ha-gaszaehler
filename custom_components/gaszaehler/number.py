"""Input field for a new meter reading."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import UnitOfEnergy, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .coordinator import GasConfigEntry, GaszaehlerCoordinator
from .entity import GaszaehlerEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GasConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the input number."""
    async_add_entities([ReadingInputNumber(entry.runtime_data)])


class ReadingInputNumber(GaszaehlerEntity, NumberEntity, RestoreEntity):
    """Meter reading to be saved with the button."""

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 99_999_999
    _attr_native_step = 0.001

    def __init__(self, coordinator: GaszaehlerCoordinator) -> None:
        """Initialize the input."""
        super().__init__(coordinator, "reading_input")
        self._attr_native_unit_of_measurement = (
            UnitOfEnergy.KILO_WATT_HOUR if coordinator.is_kwh else UnitOfVolume.CUBIC_METERS
        )

    async def async_added_to_hass(self) -> None:
        """Restore the previously entered value."""
        await super().async_added_to_hass()
        if self.coordinator.input_value is None and (state := await self.async_get_last_state()):
            try:
                self.coordinator.input_value = float(state.state)
            except ValueError:
                self.coordinator.input_value = None

    @property
    def native_value(self) -> float | None:
        """Return the entered value, defaulting to the last reading."""
        if self.coordinator.input_value is not None:
            return self.coordinator.input_value
        last = self.coordinator.data.last_reading
        return last.value if last else None

    async def async_set_native_value(self, value: float) -> None:
        """Store the entered value."""
        self.coordinator.input_value = value
        self.async_write_ha_state()
