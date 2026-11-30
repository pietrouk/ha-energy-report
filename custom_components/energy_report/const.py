"""Constants and configuration keys."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "energy_report"
# What people see. The domain stays energy_report so existing installs, entity
# IDs and automations calling energy_report.generate keep working.
NAME: Final = "Solar & Battery reports"
OLD_NAME: Final = "Energy Report"

# --- energy sources. Every one must be a sensor with long-term statistics,
# that is state_class total or total_increasing. A power sensor (state_class
# measurement) has no "change" to sum and silently reports nothing, so the
# config flow rejects one rather than letting it fail quietly later.
CONF_PV_ENERGY: Final = "pv_energy"
CONF_IMPORT_ENERGY: Final = "import_energy"
CONF_EXPORT_ENERGY: Final = "export_energy"
CONF_CHARGE_ENERGY: Final = "charge_energy"
CONF_DISCHARGE_ENERGY: Final = "discharge_energy"
# House load is not an input: it is worked out per bucket from the five counters
# above, which keeps it in step with them inside every five-minute bucket.

# --- optional: a PV power sensor (W, state_class measurement), for the peak.
CONF_PV_POWER: Final = "pv_power"
# --- optional: a battery level sensor (%), for the daily report's peak charge.
# Read from the recorder's state history, not statistics, so the time is the
# minute it happened rather than the five-minute bucket it fell in.
CONF_BATTERY_SOC: Final = "battery_soc"
# --- optional: usable battery capacity in kWh. With the battery level it splits
# what went into the battery and did not come out into what is still stored
# and what was lost: over a month the level ends near where it began, so
# almost all of that difference is loss.
CONF_BATTERY_CAPACITY: Final = "battery_capacity"
# --- optional: the inverter's efficiency each way, in %. Battery counters sit
# on the battery's side of the inverter, so what it loses converting lands in
# the house load, which is worked out as whatever the counters leave over.
# Below 100 the reports move an estimate of it to the battery. 100, or unset,
# leaves everything as measured.
CONF_INVERTER_EFFICIENCY: Final = "inverter_efficiency"

# --- rates. Any entity whose state is a number: a tariff sensor, or something
# like predbat.rates that is not in the sensor domain at all and so gets no
# statistics of its own. The integration mirrors whatever it is pointed at into
# a recorded sensor, which is what makes per-bucket pricing possible at all.
CONF_IMPORT_RATE: Final = "import_rate"
CONF_EXPORT_RATE: Final = "export_rate"
CONF_RATE_SCALE: Final = "rate_scale"
# --- optional: a second import price, such as Predbat's predbat.rates, that
# knows about Octopus free electricity sessions the tariff sensor does not. The
# lower of the two is recorded, so a free hour is priced at 0 while a saving
# session - which raises Predbat's rate by the reward, paid in Octopoints - is
# priced at the normal tariff.
CONF_IMPORT_RATE_LOWER: Final = "import_rate_lower"
CONF_FALLBACK_IMPORT_RATE: Final = "fallback_import_rate"
CONF_FALLBACK_EXPORT_RATE: Final = "fallback_export_rate"
# --- optional: the daily standing charge, for the Bill section only. Never part
# of the earnings: it is paid with or without solar and a battery. An entity
# (Predbat publishes the Octopus one), else a fixed number, each in its own
# units - Predbat's rates are in pence but its standing charge sensor is in
# pounds.
CONF_STANDING_CHARGE: Final = "standing_charge_entity"
CONF_STANDING_CHARGE_FIXED: Final = "standing_charge"
CONF_STANDING_CHARGE_SCALE: Final = "standing_charge_scale"
# --- optional: an Octopus Octoplus points balance, such as the Octopus Energy
# integration's octoplus_points sensor, for weekly and monthly reports. Read
# from long-term statistics, so it needs a state class of total.
CONF_OCTOPOINTS: Final = "octopoints"
# Octopus redeems 8 Octopoints for 1p.
OCTOPOINTS_PER_POUND: Final = 800

# --- optional extras
CONF_ARBITRAGE_ENERGY: Final = "arbitrage_sensor"
CONF_ARBITRAGE_GATE: Final = "arbitrage_gate"
CONF_ARBITRAGE_GATE_STATE: Final = "arbitrage_gate_state"
CONF_CURRENCY: Final = "currency"

# --- delivery. Telegram gets the message as HTML, so the headings are bold and
# the tables line up; everything else gets plain text, because a phone
# notification would show the tags literally.
CONF_DELIVERY: Final = "delivery"
DELIVERY_TELEGRAM: Final = "telegram"
DELIVERY_NOTIFY_ENTITY: Final = "notify_entity"
DELIVERY_NOTIFY_SERVICE: Final = "notify_service"
DELIVERY_NONE: Final = "none"
DELIVERY_METHODS: Final = [DELIVERY_TELEGRAM, DELIVERY_NOTIFY_ENTITY,
                           DELIVERY_NOTIFY_SERVICE, DELIVERY_NONE]
CONF_TELEGRAM_ENTITIES: Final = "telegram_entities"
CONF_TELEGRAM_CHAT_IDS: Final = "telegram_chat_ids"
CONF_NOTIFY_ENTITIES: Final = "notify_entities"
CONF_NOTIFY_SERVICE: Final = "notify_service"
# How Telegram gets the report: tables (aligned in monospace blocks, which only
# Telegram shows) or the same sentences every other method gets.
CONF_TELEGRAM_LAYOUT: Final = "telegram_layout"
LAYOUT_TABLES: Final = "tables"
LAYOUT_TEXT: Final = "text"
LAYOUTS: Final = [LAYOUT_TABLES, LAYOUT_TEXT]
DEFAULT_TELEGRAM_LAYOUT: Final = LAYOUT_TABLES

# --- schedules
CONF_DAILY_TIME: Final = "daily_time"
CONF_DAILY_AFTER_SUNSET: Final = "daily_after_sunset"
CONF_WEEKLY_TIME: Final = "weekly_time"
CONF_MONTHLY_TIME: Final = "monthly_time"
CONF_ENABLE_DAILY: Final = "enable_daily"
CONF_ENABLE_WEEKLY: Final = "enable_weekly"
CONF_ENABLE_MONTHLY: Final = "enable_monthly"

# Settings that take effect without reloading the entry: the schedule is
# rearmed, and messaging is read afresh each time a report is sent. Changing
# anything else - entities, prices - reloads.
SCHEDULE_KEYS: Final = frozenset({
    CONF_ENABLE_DAILY, CONF_DAILY_TIME, CONF_DAILY_AFTER_SUNSET,
    CONF_ENABLE_WEEKLY, CONF_WEEKLY_TIME,
    CONF_ENABLE_MONTHLY, CONF_MONTHLY_TIME,
})
MESSAGING_KEYS: Final = frozenset({
    CONF_DELIVERY, CONF_TELEGRAM_ENTITIES, CONF_TELEGRAM_CHAT_IDS,
    CONF_NOTIFY_ENTITIES, CONF_NOTIFY_SERVICE, CONF_TELEGRAM_LAYOUT,
})

DEFAULT_CURRENCY: Final = "£"
DEFAULT_DAILY_TIME: Final = "19:00:00"
DEFAULT_WEEKLY_TIME: Final = "08:00:00"
DEFAULT_MONTHLY_TIME: Final = "08:00:00"

# Rates are quoted either in whole currency units (0.2635) or in hundredths
# (26.35p). Dividing by this brings whatever the source reports into currency
# units per kWh, which is what report.py works in.
RATE_SCALES: Final = {"per_kwh": 1.0, "per_kwh_minor": 100.0}
DEFAULT_RATE_SCALE: Final = "per_kwh_minor"

PERIOD_DAILY: Final = "daily"
PERIOD_WEEKLY: Final = "weekly"
PERIOD_MONTHLY: Final = "monthly"
PERIODS: Final = [PERIOD_DAILY, PERIOD_WEEKLY, PERIOD_MONTHLY]

# Per period: the option that turns it on, its default, and the option holding
# its time. The switches, time pickers and scheduler all read from here.
PERIOD_ENABLE: Final = {
    PERIOD_DAILY: (CONF_ENABLE_DAILY, True),
    PERIOD_WEEKLY: (CONF_ENABLE_WEEKLY, False),
    PERIOD_MONTHLY: (CONF_ENABLE_MONTHLY, False),
}
PERIOD_TIME: Final = {
    PERIOD_DAILY: (CONF_DAILY_TIME, DEFAULT_DAILY_TIME),
    PERIOD_WEEKLY: (CONF_WEEKLY_TIME, DEFAULT_WEEKLY_TIME),
    PERIOD_MONTHLY: (CONF_MONTHLY_TIME, DEFAULT_MONTHLY_TIME),
}

# Sent whenever settings or the next run times change, so the entities showing
# them update.
SIGNAL_SCHEDULE: Final = "energy_report_schedule_{}"
# Sent when a preview has been built, for the sensor holding it.
SIGNAL_PREVIEW: Final = "energy_report_preview_{}"

SERVICE_GENERATE: Final = "generate"
SERVICE_SEND: Final = "send"

# Five-minute statistics only survive recorder purge_keep_days, so they are used
# for the daily report - which never looks back further than 24 hours - and
# hourly for the rest. On a flat tariff the two agree exactly. On a half-hourly
# tariff the daily report is exact, every five-minute bucket falling inside one
# price, while weekly and monthly average within the hour. Nothing longer-lived
# than hourly statistics exists to do better.
PERIOD_RESOLUTION: Final = {
    PERIOD_DAILY: "5minute",
    PERIOD_WEEKLY: "hour",
    PERIOD_MONTHLY: "hour",
}

# state_class values that produce a summable "change" in long-term statistics.
STATISTIC_STATE_CLASSES: Final = {"total", "total_increasing"}

# The recorder compiles each five-minute bucket a few seconds after it closes.
# The daily window ends on a boundary; the report waits this long past it so the
# bucket just before exists before anything is read.
COMPILE_GRACE_SECONDS: Final = 60
