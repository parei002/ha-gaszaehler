"""Tests of the pure calculation logic (synthetic data only)."""

import math
from datetime import date, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.gaszaehler import calc
from custom_components.gaszaehler.calc import PricePeriod, Reading, ReadingError

PRICES = [PricePeriod(date(2025, 1, 1), 8.84, 21.90)]


def _daily_hdd(day: date) -> float:
    temp = 10 + 9 * math.sin(2 * math.pi * (day.timetuple().tm_yday - 110) / 365)
    return calc.heating_degree_day(temp)


def _synthetic_readings(start: date, end: date, step: int, base=1.0, per_hdd=0.8) -> list[Reading]:
    readings: list[Reading] = []
    total = 1000.0
    day = start
    readings.append(Reading(day, total))
    while day < end:
        nxt = min(day + timedelta(days=step), end)
        for d in calc.daterange(day, nxt):
            total += base + per_hdd * _daily_hdd(d)
        readings.append(Reading(nxt, round(total, 3)))
        day = nxt
    return readings


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12345", 12345.0),
        ("12345,678", 12345.678),
        ("12.345,678", 12345.678),
        ("15.36", 15.36),
        (" 2176 m³ ", 2176.0),
    ],
)
def test_parse_number(text: str, expected: float) -> None:
    """Comma is the decimal separator, otherwise the dot is."""
    assert calc.parse_number(text) == expected


def test_parse_date_formats() -> None:
    """ISO and German formats work."""
    assert calc.parse_date("2026-12-13") == date(2026, 12, 13)
    assert calc.parse_date("13.12.2026") == date(2026, 12, 13)
    assert calc.parse_date("1.2.26") == date(2026, 2, 1)


def test_parse_csv_with_header_and_without() -> None:
    """Header names are flexible, headerless files use the default order."""
    text = "Datum;Stand;Zähler;geschätzt\n01.01.2025;15.360,5;A;0\n31.12.2025;623;B;ja\n"
    rows = calc.parse_csv(text)
    assert rows[0] == Reading(date(2025, 1, 1), 15360.5, "A", False, "")
    assert rows[1].estimated is True
    assert rows[1].meter == "B"

    plain = calc.parse_csv("2025-01-01,100\n2025-02-01,150\n", default_meter="X")
    assert [r.value for r in plain] == [100.0, 150.0]
    assert plain[0].meter == "X"


def test_parse_csv_kwh_conversion() -> None:
    """kWh values are converted to m3."""
    rows = calc.parse_csv("2025-01-01;993\n", kwh_per_m3=9.93)
    assert rows[0].value == pytest.approx(100.0)


def test_parse_csv_errors() -> None:
    """Broken files raise a readable error."""
    with pytest.raises(ReadingError):
        calc.parse_csv("")
    with pytest.raises(ReadingError, match="Zeile 2"):
        calc.parse_csv("datum;stand\nkein-datum;5\n")
    with pytest.raises(ReadingError, match="Kopfzeile"):
        calc.parse_csv("foo;bar\n1;2\n")


def test_meter_change_is_continuous() -> None:
    """The cumulative series does not jump when the meter is replaced."""
    readings = [
        Reading(date(2025, 1, 1), 15360, "A"),
        Reading(date(2025, 7, 27), 16255, "A"),
        Reading(date(2025, 7, 28), 0, "B"),
        Reading(date(2025, 11, 25), 318, "B"),
    ]
    series, issues = calc.build_series(readings, strict=True)
    assert issues == []
    assert series[-1][1] - series[0][1] == pytest.approx((16255 - 15360) + 318)
    assert series[2][1] == series[1][1]  # replacement: no jump


def test_meter_change_same_day_order_is_stable() -> None:
    """Old and new meter readings on one day are ordered by meter appearance."""
    readings = [
        Reading(date(2025, 1, 1), 100, "A"),
        Reading(date(2025, 6, 1), 160, "B"),  # new meter first listed on this day
        Reading(date(2025, 6, 1), 150, "A"),  # old meter's final reading added later
    ]
    series, _ = calc.build_series(calc.ordered(readings), strict=True)
    assert [round(c) for _d, c in series] == [100, 150]


def test_falling_value_is_rejected_strictly_and_skipped_leniently() -> None:
    """Decreasing readings of one meter are invalid."""
    readings = [Reading(date(2025, 1, 1), 100), Reading(date(2025, 2, 1), 90), Reading(date(2025, 3, 1), 120)]
    with pytest.raises(ReadingError):
        calc.build_series(readings, strict=True)
    series, issues = calc.build_series(readings)
    assert [c for _d, c in series] == [100, 120]
    assert len(issues) == 1


def test_estimated_readings_can_be_ignored() -> None:
    """Estimated readings are skipped when requested."""
    readings = [
        Reading(date(2025, 1, 1), 100),
        Reading(date(2025, 2, 1), 500, estimated=True),
        Reading(date(2025, 3, 1), 160),
    ]
    with_est, _ = calc.build_series(readings, use_estimated=True)
    without, _ = calc.build_series(readings, use_estimated=False)
    assert len(with_est) == 2  # the 500 makes the 160 invalid, so it is skipped
    assert [c for _d, c in without] == [100, 160]


def test_daily_consumption_conserves_total() -> None:
    """The interpolated days add up to the measured difference."""
    series = [(date(2025, 1, 1), 100.0), (date(2025, 1, 11), 150.0), (date(2025, 3, 1), 200.0)]
    daily = calc.daily_consumption(series)
    assert sum(daily.values()) == pytest.approx(100.0)
    assert daily[date(2025, 1, 5)] == pytest.approx(5.0)
    assert date(2025, 3, 1) not in daily


def test_aggregate_costs_for_a_full_month() -> None:
    """Cost is kWh times work price plus the monthly base price."""
    daily = {d: 3.0 for d in calc.daterange(date(2026, 1, 1), date(2026, 2, 1))}
    agg = calc.aggregate(daily, date(2026, 1, 1), date(2026, 2, 1), factor=10.0, prices=PRICES)
    assert agg.kwh == pytest.approx(930.0)
    assert agg.cost_work == pytest.approx(930 * 0.0884)
    assert agg.cost_base == pytest.approx(21.90)
    assert agg.cost == pytest.approx(930 * 0.0884 + 21.90)


def test_no_price_before_first_period() -> None:
    """Days before the first price period have no cost."""
    daily = {date(2024, 6, 1): 2.0}
    agg = calc.aggregate(daily, date(2024, 6, 1), date(2024, 6, 2), factor=10.0, prices=PRICES)
    assert agg.days == 1
    assert agg.days_priced == 0
    assert agg.cost == 0


def test_price_change_applies_from_its_date() -> None:
    """A later price period replaces the earlier one."""
    prices = [*PRICES, PricePeriod(date(2026, 1, 1), 10.0, 25.0)]
    assert calc.price_for(date(2025, 12, 31), prices).arbeitspreis_ct == 8.84
    assert calc.price_for(date(2026, 1, 1), prices).arbeitspreis_ct == 10.0


def test_heating_degree_day() -> None:
    """VDI 3807: 20 degrees minus mean temperature below 15 degrees."""
    assert calc.heating_degree_day(5.0) == 15.0
    assert calc.heating_degree_day(15.0) == 0.0
    assert calc.heating_degree_day(18.0) == 0.0


def test_model_recovers_base_and_heating_part() -> None:
    """The regression finds the synthetic base load and heating slope."""
    readings = _synthetic_readings(date(2024, 1, 1), date(2026, 6, 1), step=14)
    series, _ = calc.build_series(readings, strict=True)
    hdd = {d: _daily_hdd(d) for d in calc.daterange(date(2024, 1, 1), date(2026, 6, 1))}
    model = calc.fit_model(series, hdd)
    assert model is not None
    assert model.reliable
    assert model.base_m3_day == pytest.approx(1.0, abs=0.05)
    assert model.m3_per_hdd == pytest.approx(0.8, abs=0.01)
    assert model.r2 > 0.99


def test_model_needs_enough_data() -> None:
    """Too few intervals mean no model."""
    readings = _synthetic_readings(date(2025, 1, 1), date(2025, 2, 1), step=14)
    series, _ = calc.build_series(readings)
    hdd = {d: _daily_hdd(d) for d in calc.daterange(date(2025, 1, 1), date(2025, 2, 1))}
    assert calc.fit_model(series, hdd) is None


def test_forecast_with_weather_model_is_close_to_truth() -> None:
    """With typical weather the year forecast matches the synthetic truth."""
    today = date(2026, 6, 15)
    readings = _synthetic_readings(date(2024, 1, 1), today, step=14)
    series, _ = calc.build_series(readings, strict=True)
    hdd = {d: _daily_hdd(d) for d in calc.daterange(date(2024, 1, 1), date(2026, 12, 31))}
    model = calc.fit_model(series, hdd)
    daily = calc.daily_consumption(series)
    forecast = calc.forecast_remaining(daily, today, model=model, hdd=hdd)
    assert forecast is not None
    rest, method = forecast
    assert method == "hdd"
    truth = sum(1.0 + 0.8 * _daily_hdd(d) for d in calc.daterange(today, date(2027, 1, 1)))
    assert sum(rest.values()) == pytest.approx(truth, rel=0.03)


def test_forecast_falls_back_to_previous_year_then_linear() -> None:
    """Without a model the previous year shape or the recent rate is used."""
    today = date(2026, 6, 15)
    daily = {d: 2.0 for d in calc.daterange(date(2025, 1, 1), today)}
    rest, method = calc.forecast_remaining(daily, today, model=None, hdd=None)
    assert method == "vorjahr"
    assert sum(rest.values()) == pytest.approx(2.0 * len(rest))

    daily_new = {d: 2.0 for d in calc.daterange(date(2026, 1, 1), today)}
    _rest, method = calc.forecast_remaining(daily_new, today, model=None, hdd=None)
    assert method == "linear"
    assert calc.forecast_remaining({}, today, model=None, hdd=None) is None


def test_extend_daily_fills_days_after_last_reading() -> None:
    """Days after the last reading are estimated and flagged."""
    daily = {d: 4.0 for d in calc.daterange(date(2026, 11, 1), date(2026, 12, 1))}
    ext, est = calc.extend_daily(daily, date(2026, 12, 1), date(2026, 12, 4), model=None, hdd=None)
    assert est == {date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)}
    assert ext[date(2026, 12, 2)] == pytest.approx(4.0)


def test_instalments_and_derived_quantity() -> None:
    """Paid instalments follow the due day; the quantity is derived from the instalment."""
    paid, total = calc.abschlaege_paid(190, date(2026, 12, 15), due_day=1, contract_start=date(2025, 1, 1))
    assert (paid, total) == (2280, 2280)
    paid, _ = calc.abschlaege_paid(190, date(2026, 3, 10), due_day=15, contract_start=date(2025, 1, 1))
    assert paid == 190 * 2
    _paid, total = calc.abschlaege_paid(100, date(2026, 8, 1), due_day=1, contract_start=date(2026, 7, 1))
    assert total == 600
    assert calc.derived_annual_kwh(190, 8.84, 21.90) == pytest.approx(22819, abs=1)


def test_monthly_table_flags_incomplete_and_rough_months() -> None:
    """The current month is incomplete; long intervals are rough."""
    series = [(date(2026, 1, 1), 0.0), (date(2026, 4, 1), 90.0), (date(2026, 4, 11), 120.0)]
    daily = calc.daily_consumption(series)
    rows = calc.monthly_table(
        daily,
        date(2026, 4, 11),
        factor=10.0,
        prices=[],
        hdd=None,
        estimated_days=set(),
        coarse=calc.coarse_days(series),
    )
    assert rows[0]["rough"] is True
    assert rows[0]["m3"] == pytest.approx(31.0)
    assert rows[3]["rough"] is False
    assert rows[3]["complete"] is False


def test_hourly_cumulative_handles_daylight_saving() -> None:
    """A 23-hour day is spread over 23 hours and the sum is preserved."""
    tz = ZoneInfo("Europe/Berlin")
    daily = {date(2026, 3, 28): 24.0, date(2026, 3, 29): 23.0, date(2026, 3, 30): 24.0}
    rows = calc.hourly_cumulative(daily, tz)
    assert len(rows) == 24 + 23 + 24
    assert rows[-1][1] == pytest.approx(71.0)
    assert all(row[0].minute == 0 for row in rows)
    assert [row[1] for row in rows] == sorted(row[1] for row in rows)


def test_plausibility_warning() -> None:
    """A jump far above the usual rate raises a warning."""
    readings = [Reading(date(2025, 1, 1) + timedelta(days=10 * i), 20.0 * i) for i in range(8)]
    ok = Reading(date(2025, 3, 22), 160 + 25)
    assert calc.plausibility_warning(calc.merge_reading(readings, ok), ok) is None
    spike = Reading(date(2025, 3, 22), 160 + 400)
    assert calc.plausibility_warning(calc.merge_reading(readings, spike), spike) is not None
