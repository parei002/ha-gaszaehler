"""Tests of the integration inside Home Assistant (synthetic data only)."""

from datetime import date
from unittest.mock import patch

import pytest
from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.gaszaehler.const import DOMAIN, STAT_KWH, STAT_M3

CSV = """datum;stand;zaehler;geschaetzt;hinweis
2025-01-01;1000;A;0;Start
2025-03-01;1600;A;0;
2025-06-01;1800;A;0;
2025-07-01;1830;A;0;Ausbau
2025-07-02;0;B;0;Einbau
2025-10-01;60;B;0;
2025-12-31;350;B;1;Schaetzung
2026-02-01;700;B;0;
"""

ENTRY_DATA = {
    "brennwert": 10.0,
    "zustandszahl": 0.993,
    "arbeitspreis": 8.84,
    "grundpreis": 21.9,
    "abschlag": 190,
    "contract_start": "2025-01-01",
    "contract_end": "2027-12-31",
    "meter": "A",
    "weather_source": "none",
    "heating_limit": 15.0,
    "room_temperature": 20.0,
}


@pytest.fixture(autouse=True)
def _skip_statistics(request):
    """Writing two years of hourly rows is slow; only the statistics test needs it."""
    if "statistics" in request.node.name:
        yield
        return
    with patch("custom_components.gaszaehler.coordinator.GaszaehlerCoordinator.async_write_statistics"):
        yield


@pytest.fixture(autouse=True)
async def _setup_time(
    recorder_mock: Recorder, enable_custom_integrations, hass: HomeAssistant, freezer
) -> None:
    """Fix the clock and time zone."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to("2026-02-10 12:00:00+01:00")


async def _setup(hass: HomeAssistant) -> ConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, title="Gaszähler")
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _state(hass: HomeAssistant, entry: ConfigEntry, platform: str, key: str):
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{key}")
    assert entity_id, f"{platform} {key} not registered"
    return hass.states.get(entity_id)


async def test_setup_wizard_creates_entry(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """The four step assistant creates an entry with history and previous price."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"name": "Gas", "meter_unit": "m3"})
    assert result["step_id"] == "meter"

    bad = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"brennwert": 10, "zustandszahl": 0.993, "meter": "1", "initial_csv": "abc;def"},
    )
    assert bad["errors"] == {"initial_csv": "invalid_csv"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "brennwert": 10,
            "zustandszahl": 0.993,
            "meter": "1",
            "initial_csv": "datum;stand\n2025-01-01;100\n2025-02-01;150",
        },
    )
    assert result["step_id"] == "contract"
    bad = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "arbeitspreis": 8.84,
            "grundpreis": 21.9,
            "prices_gross": True,
            "vat_rate": 19,
            "contract_start": "2027-01-01",
            "contract_end": "2025-01-01",
        },
    )
    assert bad["errors"] == {"contract_end": "end_before_start"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "arbeitspreis": 8.84,
            "grundpreis": 21.9,
            "prices_gross": True,
            "vat_rate": 19,
            "abschlag": 190,
            "contract_start": "2025-01-01",
            "contract_end": "2027-12-31",
            "price_valid_from": "2025-06-01",
            "prev_arbeitspreis": 9.5,
            "prev_grundpreis": 20,
        },
    )
    assert result["step_id"] == "weather"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"weather_source": "none", "heating_limit": 15, "room_temperature": 20, "co2_factor": 0.201},
    )
    assert result["step_id"] == "reminder"
    bad = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"reminder_days": 7, "notify_service": "notify.gibt_es_nicht", "reminder_time": "18:00", "notify_confirm": True},
    )
    assert bad["errors"] == {"notify_service": "unknown_notify"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"reminder_days": 7, "reminder_time": "18:00", "notify_confirm": True},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Gas"
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    coordinator = entry.runtime_data
    assert [r.value for r in coordinator.readings] == [100.0, 150.0]
    assert [(p.valid_from, p.arbeitspreis_ct) for p in coordinator.prices] == [
        (date(2025, 1, 1), 9.5),
        (date(2025, 6, 1), 8.84),
    ]

    again = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert again["type"] is FlowResultType.ABORT


async def test_net_prices_get_vat(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Net prices are stored as gross prices."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={**ENTRY_DATA, "prices_gross": False, "vat_rate": 19}, title="Gaszähler"
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.prices[0].arbeitspreis_ct == pytest.approx(8.84 * 1.19)


async def test_weather_step_offers_dwd_station(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """With the DWD source the nearest station is suggested and can be confirmed."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"name": "Gas", "meter_unit": "m3"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"brennwert": 10, "zustandszahl": 0.99, "meter": "1"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"arbeitspreis": 8.84, "grundpreis": 21.9, "prices_gross": True, "vat_rate": 19, "contract_start": "2025-01-01"},
    )
    from custom_components.gaszaehler.dwd import Station

    with patch(
        "custom_components.gaszaehler.coordinator.async_find_station",
        return_value=Station("01078", "Düsseldorf", 51.3, 6.77, date(2026, 12, 1)),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"weather_source": "dwd", "heating_limit": 15, "room_temperature": 20, "co2_factor": 0.201},
        )
        assert result["step_id"] == "dwd_station"
        assert result["data_schema"].schema  # form is built with the suggestion
    bad = await hass.config_entries.flow.async_configure(result["flow_id"], {"dwd_station": "abc"})
    assert bad["errors"] == {"dwd_station": "invalid_station"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"dwd_station": "1078"})
    assert result["step_id"] == "reminder"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"reminder_days": 14, "reminder_time": "18:00", "notify_confirm": True}
    )
    assert result["data"]["dwd_station"] == "01078"


async def test_options_flow_can_clear_optional_values(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """A cleared optional value is stored as None and wins over the entry data."""
    entry = await _setup(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "settings"})
    assert result["step_id"] == "settings"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "brennwert": 10,
            "zustandszahl": 0.99,
            "abschlag_day": 5,
            "contract_start": "2025-01-01",
            "use_estimated": True,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    assert coordinator.cfg["contract_end"] is None
    assert coordinator.cfg["abschlag"] is None
    assert coordinator.cfg["zustandszahl"] == 0.99


async def test_import_and_sensors(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Import with a meter replacement yields consistent values."""
    entry = await _setup(hass)
    assert _state(hass, entry, "binary_sensor", "reading_due").state == "on"  # no readings yet

    response = await hass.services.async_call(
        DOMAIN, "import_readings", {"csv": CSV}, blocking=True, return_response=True
    )
    assert response == {"imported": 8}
    await hass.async_block_till_done()

    last = _state(hass, entry, "sensor", "last_reading")
    assert float(last.state) == 700
    assert last.attributes["meter"] == "B"
    assert last.attributes["date"] == "2026-02-01"

    # 2025 consumption: A: 830 m3, B: 350 m3 until 31.12 -> 1180 m3 ; January 2026 as well
    year = _state(hass, entry, "sensor", "consumption_year_m3")
    assert float(year.state) > 0
    assert _state(hass, entry, "sensor", "consumption_last_year_kwh").state != "unknown"

    # 31.12.2025 -> 01.02.2026 is 32 days with 350 m3; January has 31 of them.
    jan_m3 = 350 * 31 / 32
    last_month = _state(hass, entry, "sensor", "consumption_last_month_kwh")
    assert float(last_month.state) == pytest.approx(jan_m3 * 9.93, abs=1)
    cost = _state(hass, entry, "sensor", "cost_last_month")
    assert float(cost.state) == pytest.approx(jan_m3 * 9.93 * 0.0884 + 21.90, abs=0.05)

    assert _state(hass, entry, "binary_sensor", "reading_due").state == "off"
    overview = _state(hass, entry, "sensor", "monthly_overview")
    assert int(overview.state) == 14  # 2025-01 .. 2026-02
    assert overview.attributes["months"][0]["month"] == "2025-01"

    remaining_year = _state(hass, entry, "sensor", "contract_remaining_year_kwh")
    assert remaining_year.attributes["derived_from_instalment"] is True
    forecast = _state(hass, entry, "sensor", "balance_forecast")
    assert forecast.state not in ("unknown", "unavailable")


async def test_services_validation(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Invalid readings and dates are rejected with readable errors."""
    entry = await _setup(hass)
    await hass.services.async_call(DOMAIN, "import_readings", {"csv": CSV}, blocking=True)

    with pytest.raises(ServiceValidationError):  # falls below previous reading
        await hass.services.async_call(
            DOMAIN, "add_reading", {"date": "2026-02-05", "value": 100}, blocking=True
        )
    with pytest.raises(ServiceValidationError):  # future
        await hass.services.async_call(
            DOMAIN, "add_reading", {"date": "2026-03-05", "value": 900}, blocking=True
        )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "delete_reading", {"date": "2020-01-01"}, blocking=True)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "import_readings", {}, blocking=True)
    with pytest.raises(ServiceValidationError):  # outside the config folder
        await hass.services.async_call(
            DOMAIN, "import_readings", {"file": "/etc/passwd"}, blocking=True
        )
    assert len(entry.runtime_data.readings) == 8


async def test_input_entities_save_a_reading(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Number, date and button add a reading."""
    entry = await _setup(hass)
    await hass.services.async_call(DOMAIN, "import_readings", {"csv": CSV}, blocking=True)
    registry = er.async_get(hass)
    number = registry.async_get_entity_id("number", DOMAIN, f"{entry.entry_id}_reading_input")
    day = registry.async_get_entity_id("date", DOMAIN, f"{entry.entry_id}_reading_date")
    button = registry.async_get_entity_id("button", DOMAIN, f"{entry.entry_id}_save_reading")

    assert hass.states.get(day).state == "2026-02-10"
    await hass.services.async_call("number", "set_value", {"entity_id": number, "value": 760.5}, blocking=True)
    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    await hass.async_block_till_done()

    last = _state(hass, entry, "sensor", "last_reading")
    assert float(last.state) == 760.5
    assert last.attributes["date"] == "2026-02-10"
    assert _state(hass, entry, "sensor", "days_since_reading").state == "0"

    await hass.services.async_call("number", "set_value", {"entity_id": number, "value": 0}, blocking=True)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)


async def test_meter_replacement_service(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """replace_meter keeps the consumption continuous."""
    entry = await _setup(hass)
    await hass.services.async_call(DOMAIN, "import_readings", {"csv": CSV}, blocking=True)
    await hass.services.async_call(
        DOMAIN,
        "replace_meter",
        {"date": "2026-02-05", "old_meter_final": 770, "new_meter_start": 0, "new_meter": "C"},
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN, "add_reading", {"date": "2026-02-10", "value": 20}, blocking=True
    )
    last = _state(hass, entry, "sensor", "last_reading")
    assert last.attributes["meter"] == "C"
    # 700 -> 770 (4 days) and 20 on the new meter: continuous
    series, _ = __import__("custom_components.gaszaehler.calc", fromlist=["x"]).build_series(
        entry.runtime_data.readings
    )
    assert series[-1][1] - series[-2][1] == pytest.approx(20)


async def test_price_change_and_statistics(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """A new price only affects later months; statistics are written hourly."""
    entry = await _setup(hass)
    await hass.services.async_call(DOMAIN, "import_readings", {"csv": CSV}, blocking=True)
    before = float(_state(hass, entry, "sensor", "cost_last_month").state)
    await hass.services.async_call(
        DOMAIN,
        "set_price",
        {"valid_from": "2026-02-01", "arbeitspreis": 12.0, "grundpreis": 30.0},
        blocking=True,
    )
    assert float(_state(hass, entry, "sensor", "cost_last_month").state) == pytest.approx(before)

    await async_wait_recording_done(hass)
    start = dt_util.as_utc(dt_util.start_of_local_day(date(2025, 1, 1)))
    stats = await recorder_mock.async_add_executor_job(
        statistics_during_period, hass, start, None, {STAT_M3, STAT_KWH}, "day", None, {"change", "sum"}
    )
    m3_rows = stats[STAT_M3]
    assert sum(row["change"] for row in m3_rows) == pytest.approx(
        (1830 - 1000) + (350 - 0) + (700 - 350), abs=1
    )
    assert stats[STAT_KWH][-1]["sum"] == pytest.approx(stats[STAT_M3][-1]["sum"] * 9.93)

    # Appending a reading only writes the new section and keeps the total consistent.
    await hass.services.async_call(DOMAIN, "add_reading", {"date": "2026-02-10", "value": 760}, blocking=True)
    await async_wait_recording_done(hass)
    stats = await recorder_mock.async_add_executor_job(
        statistics_during_period, hass, start, None, {STAT_M3}, "day", None, {"change"}
    )
    assert sum(row["change"] for row in stats[STAT_M3]) == pytest.approx(
        (1830 - 1000) + (350 - 0) + (760 - 350), abs=1
    )


async def test_weather_model_from_cached_temperatures(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """With temperatures the weather sensors are filled."""
    entry = await _setup(hass)
    coordinator = entry.runtime_data
    await hass.services.async_call(DOMAIN, "import_readings", {"csv": CSV}, blocking=True)
    coordinator.temps = {
        date.fromordinal(o): 8.0 + 8.0 * ((o % 365) / 365)
        for o in range(date(2025, 1, 1).toordinal(), date(2026, 2, 10).toordinal())
    }
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, entry, "sensor", "hdd_last_month").state not in ("unknown", "unavailable")


async def test_open_meteo_failure_is_tolerated(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """A failing weather request must not break the integration."""
    import aiohttp

    entry = MockConfigEntry(domain=DOMAIN, data={**ENTRY_DATA, "weather_source": "open_meteo"}, title="Gaszähler")
    entry.add_to_hass(hass)
    with patch(
        "custom_components.gaszaehler.coordinator.async_fetch_daily_means",
        side_effect=aiohttp.ClientError("offline"),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await hass.services.async_call(DOMAIN, "import_readings", {"csv": CSV}, blocking=True)
        await entry.runtime_data.async_refresh()
    assert entry.state.name == "LOADED"
    assert _state(hass, entry, "sensor", "last_reading").state == "700.0"


async def test_unload(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """The entry unloads cleanly."""
    entry = await _setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state.name == "NOT_LOADED"


async def test_kwh_meter_for_district_heating(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """A kWh meter (district heating) needs no gas factors and has no volume sensors."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"name": "Gaszähler", "meter_unit": "kwh"}
    )
    assert result["step_id"] == "meter"
    assert {str(k) for k in result["data_schema"].schema} == {"meter", "initial_csv"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"meter": "FW", "initial_csv": "2025-01-01;1000\n2025-02-01;1500"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"arbeitspreis": 10, "grundpreis": 30, "prices_gross": True, "vat_rate": 19, "contract_start": "2025-01-01"},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"weather_source": "none", "heating_limit": 15, "room_temperature": 20, "co2_factor": 0.1}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"reminder_days": 7, "reminder_time": "18:00", "notify_confirm": True}
    )
    assert result["title"] == "Fernwärme"  # default name follows the unit
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    coordinator = entry.runtime_data
    assert coordinator.is_kwh
    assert coordinator.factor == 1.0
    assert [r.value for r in coordinator.readings] == [1000.0, 1500.0]

    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_consumption_month_m3") is None
    last = _state(hass, entry, "sensor", "last_reading")
    assert last.attributes["unit_of_measurement"] == "kWh"
    assert float(last.state) == 1500
    assert _state(hass, entry, "number", "reading_input").attributes["unit_of_measurement"] == "kWh"

    # 1000 kWh between 01.01. and 01.03.2025 are counted as they are (no conversion)
    await hass.services.async_call(DOMAIN, "add_reading", {"value": 2000, "date": "2025-03-01"}, blocking=True)
    await hass.async_block_till_done()
    months = {m["month"]: m for m in coordinator.data.attributes["monthly_overview"]["months"]}
    assert months["2025-01"]["kwh"] == pytest.approx(500, abs=1)
    assert months["2025-02"]["kwh"] == pytest.approx(500, abs=1)

    rows = coordinator.export_rows("daily")
    assert rows[0] == ["datum", "verbrauch_kwh", "temperatur_c", "heizgradtage", "kosten_eur"]
    assert coordinator.export_rows("readings")[0][1] == "stand_kwh"

    # a CSV without unit is read in the unit of the meter
    assert await coordinator.async_import_csv("2025-04-01;2600") == 1
    assert coordinator.readings[-1].value == 2600
