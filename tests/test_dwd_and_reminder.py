"""Tests of the DWD client, the push reminder and the export (synthetic data only)."""

import io
import zipfile
from datetime import date
from unittest.mock import patch

import pytest
from homeassistant.components.recorder import Recorder
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
)

from custom_components.gaszaehler import dwd
from custom_components.gaszaehler.const import DOMAIN
from custom_components.gaszaehler.notifications import interpret_reply

from .test_integration import (  # noqa: F401
    CSV,
    ENTRY_DATA,
    _setup_time,
    _skip_statistics,
)

STATIONS = """Stations_id von_datum bis_datum Stationshoehe geoBreite geoLaenge Stationsname Bundesland
----------- --------- --------- ------------- --------- --------- ----------------------------------------- ----------
01078 19350101 20261210     37     51.2960    6.7686 Düsseldorf                               Nordrhein-Westfalen
00001 19370101 19860630    478     47.8413    8.8493 Aach                                     Baden-Württemberg
02667 19570701 20261210     92     50.8646    7.1575 Köln-Bonn                                Nordrhein-Westfalen
"""


def test_station_list_and_nearest() -> None:
    stations = dwd.parse_station_list(STATIONS)
    assert [s.station_id for s in stations] == ["01078", "00001", "02667"]
    assert stations[0].name == "Düsseldorf"
    near = dwd.nearest_station(stations, 51.1, 6.95, active_since=date(2026, 12, 1))
    assert near is not None and near.station_id == "01078"
    assert dwd.nearest_station(stations, 47.8, 8.8, active_since=date(2026, 12, 1)).station_id != "00001"


def _zip(rows: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Metadaten_Geographie_01078.txt", "x")
        archive.writestr("produkt_klima_tag_20250101_20261210_01078.txt", rows)
    return buffer.getvalue()


def test_parse_product_zip() -> None:
    rows = (
        "STATIONS_ID;MESS_DATUM;QN_3;FX;FM;QN_4;RSK;RSKF;SDK;SHK_TAG;NM;VPM;PM;TMK;UPM;TXK;TNK;TGK;eor\n"
        "1078;20250101;10;8.0;2.0;3;0.0;0;1.0;0;5.0;6.0;1010.0;   3.2;80.0;5.0;1.0;0.0;eor\n"
        "1078;20250102;10;8.0;2.0;3;0.0;0;1.0;0;5.0;6.0;1010.0; -999;80.0;5.0;1.0;0.0;eor\n"
        "1078;20250103;10;8.0;2.0;3;0.0;0;1.0;0;5.0;6.0;1010.0;  -1.5;80.0;5.0;1.0;0.0;eor\n"
    )
    assert dwd.parse_product_zip(_zip(rows)) == {date(2025, 1, 1): 3.2, date(2025, 1, 3): -1.5}


def test_archive_name() -> None:
    listing = '<a href="tageswerte_KL_01078_20250101_20261210_akt.zip">x</a> <a href="tageswerte_KL_01079_1_2_akt.zip">y</a>'
    assert dwd._archive_name(listing, "01078") == "tageswerte_KL_01078_20250101_20261210_akt.zip"
    assert dwd._archive_name(listing, "09999") is None


@pytest.mark.parametrize(
    ("text", "last", "expected"),
    [
        ("2195,4", 2190.0, 2195.4),
        ("2195.4", 2190.0, 2195.4),
        ("2.192", 2190.0, 2192.0),  # German thousands separator
        ("2.192", 1.0, 2.192),  # a real 2.192 m3 meter
        ("2 195,4 m³", 2190.0, 2195.4),
    ],
)
def test_interpret_reply(text: str, last: float, expected: float) -> None:
    assert interpret_reply(text, last) == pytest.approx(expected)


async def _setup(hass: HomeAssistant, **extra):
    entry = MockConfigEntry(domain=DOMAIN, data={**ENTRY_DATA, **extra}, title="Gaszähler")
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call(DOMAIN, "import_readings", {"csv": CSV}, blocking=True)
    return entry


async def test_push_reply_stores_reading(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """A reply to the push is stored as reading of today and confirmed."""
    calls = async_mock_service(hass, "notify", "mobile_app_pixel")
    entry = await _setup(hass, notify_service="mobile_app_pixel")
    manager = entry.runtime_data.reminder

    await hass.services.async_call(DOMAIN, "send_reminder", blocking=True)
    assert calls[0].data["data"]["actions"][0]["behavior"] == "textInput"
    action = manager.action_id

    hass.bus.async_fire("mobile_app_notification_action", {"action": "OTHER", "reply_text": "800"})
    hass.bus.async_fire("mobile_app_notification_action", {"action": action, "reply_text": "720,5"})
    await hass.async_block_till_done()
    assert entry.runtime_data.readings[-1].value == pytest.approx(720.5)
    assert entry.runtime_data.readings[-1].day == dt_util.now().date()
    assert "720" in calls[-1].data["message"]

    hass.bus.async_fire("mobile_app_notification_action", {"action": action, "reply_text": "abc"})
    await hass.async_block_till_done()
    assert entry.runtime_data.readings[-1].value == pytest.approx(720.5)
    assert calls[-1].data["title"] in ("Eingabe nicht übernommen", "Entry not saved")


async def test_daily_check_respects_interval(recorder_mock: Recorder, hass: HomeAssistant, freezer) -> None:
    """The reminder is only sent when the last reading is old enough."""
    calls = async_mock_service(hass, "notify", "mobile_app_pixel")
    entry = await _setup(hass, notify_service="mobile_app_pixel", reminder_days=14)
    manager = entry.runtime_data.reminder
    await manager._async_tick(dt_util.now())  # last reading 9 days ago
    assert calls == []
    freezer.move_to("2026-02-20 18:00:00+01:00")
    await entry.runtime_data.async_refresh()
    await manager._async_tick(dt_util.now())
    assert len(calls) == 1
    await manager._async_tick(dt_util.now())  # only once per day
    assert len(calls) == 1


async def test_export_and_new_sensors(recorder_mock: Recorder, hass: HomeAssistant, tmp_path) -> None:
    """The CSV export has decimal commas; the new sensors are filled."""
    hass.config.allowlist_external_dirs.add(str(tmp_path))
    hass.config.config_dir = str(tmp_path)
    entry = await _setup(hass, annual_kwh=20000)
    result = await hass.services.async_call(
        DOMAIN, "export_data", {"data": "daily", "file": "daily.csv"}, blocking=True, return_response=True
    )
    text = (tmp_path / "daily.csv").read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    assert lines[0].startswith("datum;verbrauch_m3;verbrauch_kwh;temperatur_c;heizgradtage;kosten_eur")
    assert lines[1].startswith("2025-01-01;") and "," in lines[1]
    assert result["file"].endswith("daily.csv")

    values = entry.runtime_data.data.values
    assert values["contract_used_percent_year"] is not None
    assert values["consumption_7d_kwh"] is not None
    assert values["forecast_next_60d_kwh"] > 0


async def test_changing_station_discards_old_temperatures(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Measurements of two stations are never mixed."""
    first = {date(2025, 1, 1) + __import__("datetime").timedelta(days=i): 5.0 for i in range(400)}
    second = {date(2025, 1, 1) + __import__("datetime").timedelta(days=i): 1.0 for i in range(100)}
    with patch("custom_components.gaszaehler.dwd.async_fetch_daily_means", return_value=first):
        entry = await _setup(hass, weather_source="dwd", dwd_station="01078")
        await entry.runtime_data.async_refresh()
    coordinator = entry.runtime_data
    assert len(coordinator.temps) >= 400
    assert coordinator.dwd_station == {"id": "01078", "name": None}

    with patch("custom_components.gaszaehler.dwd.async_fetch_daily_means", return_value=second):
        hass.config_entries.async_update_entry(entry, options={"dwd_station": "02667"})
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        await coordinator.async_refresh()
    assert len(coordinator.temps) == 100
    assert set(coordinator.temps.values()) == {1.0}
    assert coordinator.dwd_station["id"] == "02667"
    attrs = hass.states.async_all("sensor")
    assert any("days_without_temperature" in s.attributes for s in attrs)


async def test_gaps_are_filled_from_open_meteo_only_when_enabled(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """DWD gaps are filled from Open-Meteo, but only if the option is on."""
    from datetime import timedelta

    dwd_days = {date(2025, 1, 1) + timedelta(days=i): 5.0 for i in range(300)}
    gap_days = {date(2025, 1, 1) + timedelta(days=i): 2.0 for i in range(500)}
    for fill, expected in ((False, 300), (True, 405)):
        for entry in hass.config_entries.async_entries(DOMAIN):
            await hass.config_entries.async_remove(entry.entry_id)
        with (
            patch("custom_components.gaszaehler.dwd.async_fetch_daily_means", return_value=dwd_days),
            patch("custom_components.gaszaehler.coordinator.async_fetch_daily_means", return_value=gap_days),
        ):
            entry = await _setup(hass, weather_source="dwd", dwd_station="01078", fill_gaps_open_meteo=fill)
            await entry.runtime_data.async_refresh()
        temps = entry.runtime_data.temps
        assert len([d for d in temps if d <= date(2026, 2, 9)]) == expected
        if fill:
            assert temps[date(2025, 1, 1)] == 5.0  # the DWD value wins
            assert temps[date(2026, 2, 9)] == 2.0
