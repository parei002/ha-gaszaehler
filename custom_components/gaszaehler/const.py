"""Constants for the Gaszähler integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "gaszaehler"

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DATE,
    Platform.NUMBER,
    Platform.SENSOR,
]

# Config / options keys
CONF_METER_UNIT = "meter_unit"
CONF_BRENNWERT = "brennwert"
CONF_ZUSTANDSZAHL = "zustandszahl"
CONF_ARBEITSPREIS = "arbeitspreis"
CONF_GRUNDPREIS = "grundpreis"
CONF_ABSCHLAG = "abschlag"
CONF_ABSCHLAG_DAY = "abschlag_day"
CONF_CONTRACT_START = "contract_start"
CONF_CONTRACT_END = "contract_end"
CONF_ANNUAL_KWH = "annual_kwh"
CONF_METER = "meter"
CONF_TEMPERATURE_ENTITY = "temperature_entity"
CONF_NAME = "name"
CONF_INITIAL_CSV = "initial_csv"
CONF_PRICES_GROSS = "prices_gross"
CONF_VAT_RATE = "vat_rate"
CONF_PRICE_VALID_FROM = "price_valid_from"
CONF_PREV_ARBEITSPREIS = "prev_arbeitspreis"
CONF_PREV_GRUNDPREIS = "prev_grundpreis"
CONF_WEATHER_SOURCE = "weather_source"
CONF_FILL_GAPS = "fill_gaps_open_meteo"
CONF_DWD_STATION = "dwd_station"
CONF_CO2_FACTOR = "co2_factor"
CONF_NOTIFY_SERVICE = "notify_service"
CONF_REMINDER_TIME = "reminder_time"
CONF_NOTIFY_CONFIRM = "notify_confirm"

WEATHER_DWD = "dwd"
WEATHER_OPEN_METEO = "open_meteo"
WEATHER_NONE = "none"
CONF_HEATING_LIMIT = "heating_limit"
CONF_ROOM_TEMPERATURE = "room_temperature"
CONF_REMINDER_DAYS = "reminder_days"
CONF_USE_ESTIMATED = "use_estimated"

DEFAULT_BRENNWERT = 10.0
DEFAULT_ZUSTANDSZAHL = 0.95
DEFAULT_ABSCHLAG_DAY = 1
DEFAULT_HEATING_LIMIT = 15.0
DEFAULT_ROOM_TEMPERATURE = 20.0
DEFAULT_REMINDER_DAYS = 14
DEFAULT_METER = "1"
UNIT_M3 = "m3"
UNIT_KWH = "kwh"
DEFAULT_METER_UNIT = UNIT_M3
DEFAULT_NAME = "Gaszähler"
DEFAULT_NAME_KWH = "Fernwärme"
DEFAULT_VAT_RATE = 19.0
DEFAULT_WEATHER_SOURCE = WEATHER_DWD
DEFAULT_REMINDER_TIME = "18:00"

# kg CO2 per kWh natural gas (Umweltbundesamt, rounded)
CO2_KG_PER_KWH = 0.201
DEFAULT_CO2_FACTOR = CO2_KG_PER_KWH

STORAGE_VERSION = 1

# Long-term statistics (external, usable in the Energy dashboard)
STAT_M3 = f"{DOMAIN}:gas_verbrauch_m3"
STAT_KWH = f"{DOMAIN}:gas_verbrauch_kwh"
STAT_COST = f"{DOMAIN}:gas_kosten"

# Weather data (https://open-meteo.com, CC BY 4.0)
OPEN_METEO_ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
OPEN_METEO_FORECAST = "https://api.open-meteo.com/v1/forecast"

# Deutscher Wetterdienst open data (daily station observations, "kl")
DWD_BASE = "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/daily/kl"

REPLY_ACTION_PREFIX = "GASZAEHLER_REPLY_"
