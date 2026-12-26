"""Reading reminder as Companion push with a text field for the new meter reading."""

from __future__ import annotations

import logging
import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from . import calc
from .const import (
    CONF_NOTIFY_CONFIRM,
    CONF_NOTIFY_SERVICE,
    CONF_REMINDER_DAYS,
    CONF_REMINDER_TIME,
    DEFAULT_REMINDER_DAYS,
    DEFAULT_REMINDER_TIME,
    REPLY_ACTION_PREFIX,
)

if TYPE_CHECKING:
    from .coordinator import GaszaehlerCoordinator

_LOGGER = logging.getLogger(__name__)

TEXTS = {
    "de": {
        "title": "Zähler ablesen",
        "message": "Letzter Stand: {value} {unit} vom {day}. Bitte den aktuellen Zählerstand eintragen.",
        "message_none": "Bitte den aktuellen Zählerstand eintragen.",
        "button": "Zählerstand eingeben",
        "save": "Speichern",
        "placeholder": "z. B. 2195,4",
        "saved_title": "Zählerstand gespeichert",
        "saved": "{value} {unit} für {day} übernommen.",
        "error_title": "Eingabe nicht übernommen",
        "error": "„{text}“ konnte nicht gespeichert werden: {error}",
    },
    "en": {
        "title": "Read the meter",
        "message": "Last value: {value} {unit} on {day}. Please enter the current meter reading.",
        "message_none": "Please enter the current meter reading.",
        "button": "Enter reading",
        "save": "Save",
        "placeholder": "e.g. 2195.4",
        "saved_title": "Reading saved",
        "saved": "{value} {unit} saved for {day}.",
        "error_title": "Entry not saved",
        "error": "\"{text}\" could not be saved: {error}",
    },
}


def interpret_reply(text: str, last_value: float | None) -> float:
    """Convert the text of a push reply into a meter reading.

    ``2.192`` is read as 2192 (German thousands separator) if that fits the
    previous reading better than 2.192 m³ would.
    """
    cleaned = re.sub(r"(m³|m3|kwh)\s*$", "", text.strip(), flags=re.IGNORECASE).strip()
    value = calc.parse_number(cleaned)
    if (
        last_value is not None
        and "," not in cleaned
        and cleaned.count(".") == 1
        and len(cleaned.split(".")[1]) == 3
        and value < last_value <= value * 1000 * 1.5
    ):
        value *= 1000
    return value


class ReminderManager:
    """Sends the reminder once per day and stores the reading entered in the push."""

    def __init__(self, hass: HomeAssistant, coordinator: GaszaehlerCoordinator) -> None:
        """Initialize the manager."""
        self.hass = hass
        self.coordinator = coordinator
        self._unsubs: list[CALLBACK_TYPE] = []
        self._last_sent: date | None = None

    @property
    def action_id(self) -> str:
        """Action name that identifies replies to this entry."""
        return f"{REPLY_ACTION_PREFIX}{self.coordinator.config_entry.entry_id[:8]}"

    @property
    def _service(self) -> str:
        return str(self.coordinator.cfg.get(CONF_NOTIFY_SERVICE) or "").removeprefix("notify.")

    def _t(self, key: str, **kwargs: Any) -> str:
        texts = TEXTS["de" if self.hass.config.language.startswith("de") else "en"]
        unit = "kWh" if self.coordinator.is_kwh else "m³"
        return texts[key].format(unit=unit, **kwargs)

    @callback
    def async_start(self) -> None:
        """Start listening and schedule the daily check."""
        self.async_stop()
        if not self._service:
            return
        raw = str(self.coordinator.cfg.get(CONF_REMINDER_TIME) or DEFAULT_REMINDER_TIME)
        try:
            hour, minute = (int(part) for part in raw.split(":")[:2])
        except ValueError:
            hour, minute = 18, 0
        self._unsubs.append(
            async_track_time_change(self.hass, self._async_tick, hour=hour, minute=minute, second=0)
        )
        self._unsubs.append(self.hass.bus.async_listen("mobile_app_notification_action", self._on_action))

    @callback
    def async_stop(self) -> None:
        """Stop all listeners."""
        while self._unsubs:
            self._unsubs.pop()()

    async def _async_tick(self, _now: datetime) -> None:
        today = dt_util.now().date()
        if self._last_sent == today:
            return
        days = self.coordinator.data.values.get("days_since_reading")
        limit = int(self.coordinator.cfg.get(CONF_REMINDER_DAYS, DEFAULT_REMINDER_DAYS))
        if days is not None and int(days) < limit:
            return
        await self.async_send_reminder()

    async def _async_notify(self, payload: dict[str, Any]) -> None:
        if not self._service:
            raise HomeAssistantError("No notify service configured")
        await self.hass.services.async_call("notify", self._service, payload, blocking=False)

    async def async_send_reminder(self) -> None:
        """Send the reminder with a text input action."""
        last = self.coordinator.data.last_reading
        message = (
            self._t("message", value=f"{last.value:.3f}".replace(".", ",") if self.hass.config.language.startswith("de") else f"{last.value:.3f}", day=last.day.isoformat())
            if last
            else self._t("message_none")
        )
        await self._async_notify(
            {
                "title": self._t("title"),
                "message": message,
                "data": {
                    "tag": self.action_id,
                    "actions": [
                        {
                            "action": self.action_id,
                            "title": self._t("button"),
                            "behavior": "textInput",
                            "textInputButtonTitle": self._t("save"),
                            "textInputPlaceholder": self._t("placeholder"),
                        }
                    ],
                },
            }
        )
        self._last_sent = dt_util.now().date()

    @callback
    def _on_action(self, event: Event) -> None:
        if event.data.get("action") != self.action_id or event.data.get("reply_text") is None:
            return
        self.hass.async_create_task(self._async_handle_reply(str(event.data["reply_text"])))

    async def _async_handle_reply(self, text: str) -> None:
        today = dt_util.now().date()
        try:
            last = self.coordinator.data.last_reading
            value = interpret_reply(text, last.value if last else None)
            await self.coordinator.async_add_reading(today, value)
        except (calc.ReadingError, ValueError, HomeAssistantError) as err:
            await self._async_feedback(self._t("error_title"), self._t("error", text=text, error=err))
            return
        if self.coordinator.cfg.get(CONF_NOTIFY_CONFIRM, True):
            message = self._t("saved", value=f"{value:.3f}", day=today.isoformat())
            if self.coordinator.warning:
                message += f"\n{self.coordinator.warning}"
            await self._async_feedback(self._t("saved_title"), message)

    async def _async_feedback(self, title: str, message: str) -> None:
        try:
            await self._async_notify({"title": title, "message": message, "data": {"tag": self.action_id}})
        except HomeAssistantError:
            _LOGGER.debug("No notify service for feedback")
