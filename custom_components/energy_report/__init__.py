"""Solar & Battery reports: a priced summary of where your solar, battery and grid energy went."""

from __future__ import annotations

import asyncio
import html
import logging
import re
from datetime import datetime, time, timedelta
from functools import partial

import voluptuous as vol
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_point_in_time, async_track_time_change
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.sun import get_astral_event_date
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ARBITRAGE_ENERGY,
    CONF_ARBITRAGE_GATE,
    CONF_ARBITRAGE_GATE_STATE,
    CONF_BATTERY_CAPACITY,
    CONF_BATTERY_SOC,
    CONF_CHARGE_ENERGY,
    CONF_CURRENCY,
    CONF_DAILY_AFTER_SUNSET,
    CONF_DISCHARGE_ENERGY,
    CONF_EXPORT_ENERGY,
    CONF_EXPORT_RATE,
    CONF_FALLBACK_EXPORT_RATE,
    CONF_FALLBACK_IMPORT_RATE,
    CONF_IMPORT_ENERGY,
    CONF_IMPORT_RATE,
    CONF_INVERTER_EFFICIENCY,
    CONF_NOTIFY_ENTITIES,
    CONF_NOTIFY_SERVICE,
    CONF_OCTOPOINTS,
    CONF_PV_ENERGY,
    CONF_PV_POWER,
    CONF_RATE_SCALE,
    CONF_STANDING_CHARGE,
    CONF_STANDING_CHARGE_FIXED,
    CONF_STANDING_CHARGE_SCALE,
    CONF_TELEGRAM_CHAT_IDS,
    CONF_TELEGRAM_ENTITIES,
    CONF_TELEGRAM_LAYOUT,
    COMPILE_GRACE_SECONDS,
    DEFAULT_CURRENCY,
    DEFAULT_RATE_SCALE,
    DEFAULT_TELEGRAM_LAYOUT,
    DELIVERY_NOTIFY_ENTITY,
    DELIVERY_NOTIFY_SERVICE,
    DELIVERY_TELEGRAM,
    DOMAIN,
    LAYOUT_TABLES,
    NAME,
    OLD_NAME,
    PERIOD_DAILY,
    PERIOD_ENABLE,
    PERIOD_RESOLUTION,
    PERIOD_TIME,
    PERIOD_WEEKLY,
    PERIODS,
    RATE_SCALES,
    MESSAGING_KEYS,
    OCTOPOINTS_PER_POUND,
    SCHEDULE_KEYS,
    SERVICE_GENERATE,
    SERVICE_SEND,
    SIGNAL_PREVIEW,
    SIGNAL_SCHEDULE,
)
from .config_flow import delivery_method, notify_service_target
from .ledger import Ledger, LedgerRead
from .message import Comparison, charge_text, comparison, peak_text, render, render_tables
from .report import (add_totals, battery_sales, choose_fallback, first_low, first_peak, inverter_losses,
                     sales_by_time, sales_parts, summarise)
from .statistics import MIXED, collect, counter_over, level_at, level_history
from .window import COMPARE_DAYS, days_between, is_rolling, previous_window, span_label, window_for

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.BUTTON, Platform.SELECT, Platform.SENSOR, Platform.SWITCH,
             Platform.TEXT, Platform.TIME]

SERVICE_SCHEMA = vol.Schema(
    {
        vol.Optional("period", default=PERIOD_DAILY): vol.In(PERIODS),
        vol.Optional("entry_id"): cv.string,
        vol.Optional("start"): cv.datetime,
        vol.Optional("end"): cv.datetime,
    }
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.title == OLD_NAME:
        # Renamed in 0.6.0. Only the default title is changed, never one the user
        # chose; entity IDs already registered stay as they are.
        hass.config_entries.async_update_entry(entry, title=NAME)
    runtime = hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "timers": {}, "next": {}, "config": options(entry), "preview": None, "ledger": None,
    }
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # After the platforms, so the rate mirrors it prices from are registered.
    runtime["ledger"] = ledger = _ledger(hass, entry)
    entry.async_on_unload(entry.add_update_listener(_updated))
    _register_services(hass)
    _schedule_all(hass, entry)
    _keep_ledger(hass, entry, ledger)
    return True


def _ledger(hass: HomeAssistant, entry: ConfigEntry) -> Ledger:
    config = options(entry)
    energy_ids = _energy_ids(config)
    return Ledger(hass, entry.entry_id, energy_ids, _own(hass, entry, "import_rate"),
                  _own(hass, entry, "export_rate"), partial(_fallbacks, hass, config),
                  fingerprint=energy_ids)


def _keep_ledger(hass: HomeAssistant, entry: ConfigEntry, ledger: Ledger) -> None:
    """Bring the hourly record up to date a minute after Home Assistant has
    started - out of the way of everything else starting - then a couple of
    minutes past every hour, when the hour's last five-minute statistics are
    in."""
    async def catch_up(_now=None) -> None:
        try:
            await ledger.update()
        except Exception:  # never let the record take the reports down with it
            _LOGGER.exception("energy_report: could not update the hourly record")

    @callback
    def started(_hass: HomeAssistant) -> None:
        entry.async_on_unload(async_call_later(hass, 60, catch_up))

    entry.async_on_unload(async_at_started(hass, started))
    entry.async_on_unload(async_track_time_change(hass, catch_up, minute=2, second=0))


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Take the hourly record with the entry."""
    await _ledger(hass, entry).remove()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    for cancel in hass.data[DOMAIN][entry.entry_id]["timers"].values():
        cancel()
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id)
        if not hass.data[DOMAIN]:
            hass.services.async_remove(DOMAIN, SERVICE_GENERATE)
            hass.services.async_remove(DOMAIN, SERVICE_SEND)
    return unloaded


async def _updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply schedule and messaging changes in place; reload for anything else.

    The device-page controls write options on every change; a full reload for
    each would recreate every entity, rate mirrors included, each time a switch
    is flicked.
    """
    runtime = hass.data[DOMAIN][entry.entry_id]
    old, new = runtime["config"], options(entry)
    runtime["config"] = new
    changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    if not changed:
        return
    if changed <= SCHEDULE_KEYS | MESSAGING_KEYS:
        # _schedule_all signals the entities to refresh; messaging needs only that.
        if changed & SCHEDULE_KEYS:
            _schedule_all(hass, entry)
        else:
            async_dispatcher_send(hass, SIGNAL_SCHEDULE.format(entry.entry_id))
        return
    await hass.config_entries.async_reload(entry.entry_id)


def options(entry: ConfigEntry) -> dict:
    """Options override data, so editing the entry does not need a reinstall."""
    return {**entry.data, **entry.options}


# --------------------------------------------------------------------------
# building a report


async def build(hass: HomeAssistant, entry: ConfigEntry, period: str,
                start: datetime | None = None, end: datetime | None = None) -> dict:
    """Collect, price and render one report. Returns every figure, not just text."""
    config = options(entry)
    if start is None or end is None:
        start, end = window_for(period, dt_util.now())
        if period == PERIOD_DAILY:
            # The window ends on a five-minute boundary. If that was only just
            # now, the recorder has not compiled the bucket before it yet.
            wait = (end + timedelta(seconds=COMPILE_GRACE_SECONDS) - dt_util.now()).total_seconds()
            if wait > 0:
                await asyncio.sleep(wait)

    extra_ids = {"arbitrage": config.get(CONF_ARBITRAGE_ENERGY)}
    if PERIOD_RESOLUTION.get(period, "hour") == "5minute":
        # A day in five-minute buckets, every one still kept.
        collected = await collect(
            hass, start, end, "5minute", _energy_ids(config),
            _own(hass, entry, "import_rate"), _own(hass, entry, "export_rate"),
            rate_divisor=1.0,  # the mirror already normalised the units
            extra_ids=extra_ids, power_id=config.get(CONF_PV_POWER),
        )
        fallbacks = _fallbacks(hass, config, collected.buckets)
        totals = _with_losses(config, summarise(collected.buckets, *fallbacks))
        sales = battery_sales(collected.buckets, *fallbacks)
    else:
        gathered = await _gather(hass, entry, config, start, end, extra_ids=extra_ids,
                                 power_id=config.get(CONF_PV_POWER))
        collected, totals, sales = gathered.collected, gathered.totals, gathered.sales

    arbitrage, note = _arbitrage(hass, config, collected.extras)
    has_battery = bool(config.get(CONF_CHARGE_ENERGY) or config.get(CONF_DISCHARGE_ENERGY))
    # Daily only: over a week or a month the battery is full most sunny days,
    # and the first of them says little. The same for the lowest level, which
    # only the tables show.
    soc_id = config.get(CONF_BATTERY_SOC) if has_battery else None
    charge_peak = charge_low = None
    if period == PERIOD_DAILY and soc_id:
        readings = await level_history(hass, soc_id, start, end)
        charge_peak = first_peak(readings, start)
        charge_low = first_low(readings, start)
    standing = _standing_charge(hass, config, start, end)
    # The battery level at both ends. With the capacity it splits what was
    # stored from what was lost; without it the tables still show the levels.
    capacity = config.get(CONF_BATTERY_CAPACITY)
    levels = None
    if soc_id:
        first = await level_at(hass, soc_id, start, inside_before=False)
        last = await level_at(hass, soc_id, end, inside_before=True)
        if first is not None and last is not None:
            levels = (first, last)
    # Points arrive days after a saving session, so a day's change says
    # little: the sentences show them weekly and monthly only, the tables on a
    # day when some arrived.
    points = None
    if points_id := config.get(CONF_OCTOPOINTS):
        points = await counter_over(hass, points_id, start, end)
    currency = config.get(CONF_CURRENCY, DEFAULT_CURRENCY)
    shared = {
        "currency": currency,
        "arbitrage": arbitrage,
        "arbitrage_note": note,
        "has_battery": has_battery,
        "peak": peak_text(period, collected.peak_watts, collected.peak_at),
        "standing": standing,
        "levels": levels,
        "capacity": capacity,
        # Octopoints are worth pence; in any other currency the value is not shown.
        "points_per_pound": OCTOPOINTS_PER_POUND if currency == "£" else None,
        "rolling": is_rolling(period, start, end),
        "efficiency": _efficiency(config),
    }
    previous = await _compare(hass, entry, config, period, start, end, has_battery, currency)
    span = span_label(period, start, end)
    text = render(
        totals, period, span,
        charge=charge_text(*charge_peak, dt_util.as_local(end)) if charge_peak else None,
        points=points if period != PERIOD_DAILY else None,
        **shared,
    )
    tables = render_tables(
        totals, period, span,
        charge_peak=charge_peak, low=charge_low, end=dt_util.as_local(end), points=points,
        sales=sales,
        previous=previous,
        **shared,
    )

    return {
        "message": text,
        "message_tables": tables,
        "period": period,
        "span": span_label(period, start, end),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "solar": round(totals.pv, 3),
        "house": round(totals.house, 3),
        "imported": round(totals.imported, 3),
        "exported": round(totals.exported, 3),
        "charged": round(totals.charged, 3),
        "discharged": round(totals.discharged, 3),
        "solar_to_house": round(totals.solar_to_house, 3),
        "solar_to_battery": round(totals.solar_to_battery, 3),
        "solar_to_grid": round(totals.solar_to_grid, 3),
        "battery_to_house": round(totals.battery_to_house, 3),
        "battery_to_grid": round(totals.battery_to_grid, 3),
        "grid_to_house": round(totals.grid_to_house, 3),
        "grid_to_battery": round(totals.grid_to_battery, 3),
        "battery_churn": round(totals.battery_churn, 3),
        "battery_level_start": levels[0] if levels else None,
        "battery_level_end": levels[1] if levels else None,
        "grid_hunting": round(totals.grid_hunting, 3),
        "covered_percent": round(totals.covered, 1),
        "home_value": round(totals.home_value, 4),
        "export_value": round(totals.export_value, 4),
        "house_cost": round(totals.house_cost, 4),
        "battery_cost": round(totals.battery_cost, 4),
        "inverter_loss": round(totals.inverter_loss, 3),
        "inverter_efficiency": _efficiency(config),
        "total_earnings": round(totals.total_earnings, 4),
        "standing_charge": None if standing is None else round(standing, 4),
        "octopoints": points[0] if points else None,
        "octopoints_change": points[1] if points else None,
        "bill_total": round(totals.house_cost + totals.battery_cost - totals.export_value
                            + (standing or 0.0), 4),
        "arbitrage": None if arbitrage is None else round(arbitrage, 4),
        "peak_watts": collected.peak_watts,
        "peak_at": collected.peak_at.isoformat() if collected.peak_at else None,
        "battery_peak_percent": charge_peak[0] if charge_peak else None,
        "battery_peak_at": charge_peak[1].isoformat() if charge_peak and charge_peak[1] else None,
        "battery_low_percent": charge_low[0] if charge_low else None,
        "battery_low_at": charge_low[1].isoformat() if charge_low and charge_low[1] else None,
        "estimated": totals.estimated,
        "buckets": totals.priced_buckets + totals.unpriced_buckets,
        "unpriced_buckets": totals.unpriced_buckets,
        "previous": None if previous is None else {
            "label": previous.label.lstrip(", "),
            "total_earnings": round(previous.earnings, 4),
            "bill_total": round(previous.bill, 4),
            "solar": round(previous.solar, 3),
            "house": round(previous.house, 3),
            "spread": None if previous.spread is None else round(previous.spread, 4),
        },
    }


def _energy_ids(config: dict) -> dict[str, str | None]:
    return {
        "pv": config.get(CONF_PV_ENERGY),
        "imported": config.get(CONF_IMPORT_ENERGY),
        "exported": config.get(CONF_EXPORT_ENERGY),
        "charged": config.get(CONF_CHARGE_ENERGY),
        "discharged": config.get(CONF_DISCHARGE_ENERGY),
    }


def _efficiency(config: dict) -> float | None:
    """The configured inverter efficiency in %, None when it leaves the
    reports as measured."""
    try:
        value = float(config.get(CONF_INVERTER_EFFICIENCY) or 0)
    except (TypeError, ValueError):
        return None
    return value if 0 < value < 100 else None


def _with_losses(config: dict, totals):
    """A stretch's totals with the inverter's loss counted with the battery,
    when an efficiency is configured."""
    efficiency = _efficiency(config)
    return inverter_losses(totals, efficiency / 100) if efficiency else totals


def _fallbacks(hass: HomeAssistant, config: dict, buckets: list) -> tuple[float, float]:
    """The import and export rates for buckets that recorded none."""
    divisor = RATE_SCALES[config.get(CONF_RATE_SCALE, DEFAULT_RATE_SCALE)]
    return (
        _fallback_rate(hass, config.get(CONF_IMPORT_RATE), divisor, config.get(CONF_FALLBACK_IMPORT_RATE),
                       [b.import_rate for b in buckets]),
        _fallback_rate(hass, config.get(CONF_EXPORT_RATE), divisor, config.get(CONF_FALLBACK_EXPORT_RATE),
                       [b.export_rate for b in buckets]),
    )


# How much of the stretch before a weekly or monthly report needs statistics
# for the comparison to be shown: a week that is half missing would make this
# one look twice as good.
COMPARE_COVERAGE = 0.95


class Gathered:
    """A stretch's totals at the best resolution there is."""

    def __init__(self, collected, totals, sales, seconds: float) -> None:
        self.collected = collected
        self.totals = totals
        self.sales = sales
        # How much of the stretch the statistics cover.
        self.seconds = seconds


def _hour(moment: datetime) -> float:
    return dt_util.as_utc(moment).replace(minute=0, second=0, microsecond=0).timestamp()


async def _gather(hass: HomeAssistant, entry: ConfigEntry, config: dict, start: datetime, end: datetime,
                  extra_ids: dict | None = None, power_id: str | None = None) -> Gathered:
    """Totals over a stretch from the hourly record wherever it has the hours,
    then five-minute statistics while the recorder keeps them, and hourly
    statistics only before that - an hour of which is priced at the hour's
    average, wrong for a half-hourly tariff."""
    runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id) or {}
    ledger = runtime.get("ledger")
    recorded = await ledger.read(start, end) if ledger is not None else LedgerRead()
    collected = await collect(hass, start, end, MIXED, _energy_ids(config),
                              _own(hass, entry, "import_rate"), _own(hass, entry, "export_rate"),
                              rate_divisor=1.0, extra_ids=extra_ids, power_id=power_id)
    rest = [b for b in collected.buckets if b.start is None or _hour(b.start) not in recorded.hours]
    fallbacks = _fallbacks(hass, config, rest)
    # The inverter's loss once, over the whole stretch: the hourly record keeps
    # the flows as measured, so every hour of it, however old, is corrected
    # the same way as the five minutes beside it.
    totals = _with_losses(config, add_totals(recorded.totals, summarise(rest, *fallbacks)))
    sales = sales_by_time(recorded.sales + sales_parts(rest, *fallbacks))
    seconds = 3600 * len(recorded.hours) + sum(b.seconds for b in rest)
    return Gathered(collected, totals, sales, seconds)


async def _compare(hass: HomeAssistant, entry: ConfigEntry, config: dict, period: str,
                   start: datetime, end: datetime, has_battery: bool, currency: str) -> Comparison | None:
    """The same figures over the stretch before, to show beside this report's.

    A daily report is set against the average day of the 7 before it, over
    the days the statistics cover, at least one; a weekly or monthly report
    against the period before, only when that is (nearly) all there. None
    when there is not enough to go on - in the first days after installing."""
    prev_start, prev_end, label = previous_window(period, start, end)
    gathered = await _gather(hass, entry, config, prev_start, prev_end)
    span = (prev_end - prev_start).total_seconds()
    covered = gathered.seconds / span if span else 0.0
    totals = gathered.totals
    if period == PERIOD_DAILY:
        days = COMPARE_DAYS * min(covered, 1.0)
        if days < 1:
            return None
        # A day's standing charge, whatever the length of the report itself.
        standing = _standing_charge(hass, config, prev_start, prev_end)
        return comparison(totals, has_battery, label, per=days,
                          standing=None if standing is None else standing / COMPARE_DAYS, currency=currency)
    if covered < COMPARE_COVERAGE:
        return None
    return comparison(totals, has_battery, label,
                      standing=_standing_charge(hass, config, prev_start, prev_end), currency=currency)


def _own(hass: HomeAssistant, entry: ConfigEntry, slug: str) -> str | None:
    """Find an entity this integration created, by its unique id."""
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    return registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{slug}")


def _fallback_rate(hass: HomeAssistant, entity_id: str | None, divisor: float,
                   configured: float | None, recorded: list[float | None]) -> float:
    """Look up what choose_fallback() needs; the choice itself is in report.py."""
    state = hass.states.get(entity_id) if entity_id else None
    return choose_fallback(
        state.attributes.get("average") if state is not None else None,
        configured,
        recorded,
        state.state if state is not None else None,
        divisor,
    )


def _standing_charge(hass: HomeAssistant, config: dict, start: datetime,
                     end: datetime) -> float | None:
    """The standing charge for the whole period, in currency units, or None when
    none is configured. Today's daily charge times the days covered: a month
    in which the charge changed is charged at the new one throughout."""
    per_day = None
    if entity_id := config.get(CONF_STANDING_CHARGE):
        state = hass.states.get(entity_id)
        try:
            per_day = float(state.state) if state is not None else None
        except ValueError:
            per_day = None
        if per_day is None:
            _LOGGER.warning("energy_report: standing charge entity %s has no number; "
                            "using the fixed standing charge, if any", entity_id)
    if per_day is None and (config.get(CONF_STANDING_CHARGE_FIXED) or 0) > 0:
        per_day = float(config[CONF_STANDING_CHARGE_FIXED])
    if per_day is None:
        return None
    scale = RATE_SCALES[config.get(CONF_STANDING_CHARGE_SCALE) or DEFAULT_RATE_SCALE]
    return per_day / scale * days_between(dt_util.as_local(start), dt_util.as_local(end))


def _arbitrage(hass: HomeAssistant, config: dict, extras: dict) -> tuple[float | None, str | None]:
    """Optional third-party savings figure, with a gate that fails safe.

    The gate exists because a planner that is merely watching, or stopped, has
    not saved anything. Reporting its figure anyway would claim savings that
    were never made, so anything other than the expected gate state reports zero
    and says why.
    """
    entity_id = config.get(CONF_ARBITRAGE_ENERGY)
    if not entity_id:
        return None, None

    gate = config.get(CONF_ARBITRAGE_GATE)
    if gate:
        wanted = config.get(CONF_ARBITRAGE_GATE_STATE, "off")
        state = hass.states.get(gate)
        if state is None or state.state in ("unknown", "unavailable"):
            return 0.0, "the controller is not running"
        if state.state != wanted:
            return 0.0, "the controller is watching, not controlling"

    return extras.get("arbitrage", 0.0), None


# --------------------------------------------------------------------------
# services


def _register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_GENERATE):
        return

    async def _pick(call: ServiceCall) -> ConfigEntry:
        entries = hass.config_entries.async_entries(DOMAIN)
        if entry_id := call.data.get("entry_id"):
            for entry in entries:
                if entry.entry_id == entry_id:
                    return entry
            raise vol.Invalid(f"no {NAME} entry with id {entry_id}")
        if not entries:
            raise vol.Invalid(f"{NAME} is not set up")
        return entries[0]

    async def generate(call: ServiceCall) -> ServiceResponse:
        entry = await _pick(call)
        return await build(hass, entry, call.data["period"],
                           call.data.get("start"), call.data.get("end"))

    async def send(call: ServiceCall) -> ServiceResponse:
        entry = await _pick(call)
        result = await build(hass, entry, call.data["period"],
                             call.data.get("start"), call.data.get("end"))
        await deliver(hass, entry, result)
        return result

    hass.services.async_register(
        DOMAIN, SERVICE_GENERATE, generate, schema=SERVICE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_SEND, send, schema=SERVICE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )


def plain(message: str) -> str:
    """The message without its Telegram HTML, for anything that would show the
    tags or the escaped "&amp;". A table follows its heading on the same line
    in the HTML, so it is given a line of its own."""
    return html.unescape(re.sub(r"</?[a-z]+>", "", re.sub(r"(?<!\n)<pre>", "\n", message)))


def tables_wanted(config: dict) -> bool:
    """Whether Telegram gets the tables rather than the sentences."""
    return (config.get(CONF_TELEGRAM_LAYOUT) or DEFAULT_TELEGRAM_LAYOUT) == LAYOUT_TABLES


def goes_to_telegram(config: dict) -> bool:
    """Whether the configured messaging ends up in Telegram, which alone can
    show the tables."""
    method = delivery_method(config)
    if method == DELIVERY_TELEGRAM:
        return True
    if method == DELIVERY_NOTIFY_SERVICE:
        return notify_service_target(config.get(CONF_NOTIFY_SERVICE) or "") == ("telegram_bot", "send_message")
    return False


def for_telegram(config: dict, result: dict) -> str:
    """The version of a built report that Telegram gets."""
    if tables_wanted(config) and result.get("message_tables"):
        return result["message_tables"]
    return result["message"]


async def deliver(hass: HomeAssistant, entry: ConfigEntry, result: dict) -> None:
    """Send a built report the configured way. Raises if no way is configured.
    Telegram gets the tables or the sentences, as chosen; everything else gets
    the sentences as plain text."""
    config = options(entry)
    method = delivery_method(config)
    message = result["message"]

    if method == DELIVERY_TELEGRAM:
        base = {"message": for_telegram(config, result), "parse_mode": "html"}
        entities = config.get(CONF_TELEGRAM_ENTITIES) or []
        chat_ids = config.get(CONF_TELEGRAM_CHAT_IDS) or []
        if not entities and not chat_ids:
            raise HomeAssistantError(f"{NAME}: no Telegram chat is configured")
        # Two calls rather than one: which of entity_id and chat_id the bot
        # honours when it is given both has changed between releases.
        if entities:
            await hass.services.async_call(
                "telegram_bot", "send_message", base | {"entity_id": entities}, blocking=True)
        if chat_ids:
            await hass.services.async_call(
                "telegram_bot", "send_message", base | {"chat_id": chat_ids}, blocking=True)
        return

    if method == DELIVERY_NOTIFY_ENTITY:
        entities = config.get(CONF_NOTIFY_ENTITIES) or []
        if not entities:
            raise HomeAssistantError(f"{NAME}: no notify entity is configured")
        await hass.services.async_call(
            "notify", "send_message", {"entity_id": entities, "message": plain(message)},
            blocking=True)
        return

    if method == DELIVERY_NOTIFY_SERVICE:
        # Checked again here, not only when it is saved: an entry set up before
        # 1.4.1 may hold any service name.
        target = notify_service_target(config.get(CONF_NOTIFY_SERVICE) or "")
        if target is None:
            raise HomeAssistantError(
                f"{NAME}: {config.get(CONF_NOTIFY_SERVICE)} is not a notify service, so the "
                f"report was not sent. Choose a notify service under Configure."
            )
        domain, service = target
        data = {"message": plain(message)}
        if domain == "telegram_bot":
            data = {"message": for_telegram(config, result), "parse_mode": "html"}
        await hass.services.async_call(domain, service, data, blocking=True)
        return

    raise HomeAssistantError(
        f"{NAME}: no messaging is configured. Choose it on the device page or under Configure, "
        f"or use {DOMAIN}.{SERVICE_GENERATE} and send the message yourself."
    )


def markdown(message: str) -> str:
    """The message as Markdown, for a notification in Home Assistant itself:
    bold and italic kept, every line break kept as one, and a table as a code
    block so its columns still line up."""
    parts = re.split(r"<pre>(.*?)</pre>", message, flags=re.S)
    out = []
    for i, part in enumerate(parts):
        if i % 2:
            # On a line of its own, as a code fence must be.
            out.append(f"  \n```\n{html.unescape(part)}\n```")
        else:
            text = re.sub(r"</?i>", "*", re.sub(r"</?b>", "**", part))
            out.append(html.unescape(text).replace("\n", "  \n"))
    return "".join(out)


async def preview(hass: HomeAssistant, entry: ConfigEntry, period: str) -> dict:
    """Build a report and show it in Home Assistant, sending nothing: as a
    notification, formatted, and on the Report preview sensor."""
    result = await build(hass, entry, period)
    # What would be sent: the tables when they would go to Telegram.
    config = options(entry)
    shown = for_telegram(config, result) if goes_to_telegram(config) else result["message"]
    hass.data[DOMAIN][entry.entry_id]["preview"] = result | {
        "generated_at": dt_util.now(), "shown": shown}
    async_dispatcher_send(hass, SIGNAL_PREVIEW.format(entry.entry_id))
    # One notification per entry, replaced by the next preview.
    persistent_notification.async_create(
        hass, markdown(shown), title=f"{period.capitalize()} report preview (not sent)",
        notification_id=f"{DOMAIN}_{entry.entry_id}_preview")
    return result


async def run(hass: HomeAssistant, entry: ConfigEntry, period: str) -> dict:
    """Build a report and send it: what the schedule and the buttons do."""
    result = await build(hass, entry, period)
    await deliver(hass, entry, result)
    return result


# --------------------------------------------------------------------------
# schedules


def _schedule_all(hass: HomeAssistant, entry: ConfigEntry) -> None:
    config = options(entry)
    runtime = hass.data[DOMAIN][entry.entry_id]
    for period, (key, default) in PERIOD_ENABLE.items():
        enabled = config.get(key)
        if default if enabled is None else enabled:
            _schedule(hass, entry, period)
        else:
            if cancel := runtime["timers"].pop(period, None):
                cancel()
            runtime["next"].pop(period, None)
    async_dispatcher_send(hass, SIGNAL_SCHEDULE.format(entry.entry_id))


def _parse_time(value: str, default: str) -> time:
    parsed = dt_util.parse_time(value or default) or dt_util.parse_time(default)
    return parsed


def _next_run(hass: HomeAssistant, entry: ConfigEntry, period: str,
              after: datetime) -> datetime:
    """When this period should next fire, strictly after `after`."""
    config = options(entry)
    key, default = PERIOD_TIME[period]
    at = _parse_time(config.get(key), default)
    candidate = dt_util.start_of_local_day(after).replace(
        hour=at.hour, minute=at.minute, second=at.second
    )

    if period == PERIOD_DAILY:
        while candidate <= after:
            candidate += timedelta(days=1)
        if config.get(CONF_DAILY_AFTER_SUNSET) is not False:
            # Whichever is later, the clock time or sunset. Compared as times,
            # never by asking the sun entity what state it is in: that state
            # lags the astronomical sunset by several minutes, which opens a
            # window where neither the clock nor the sun condition is true and
            # the report is silently skipped.
            sunset = get_astral_event_date(hass, "sunset", candidate.date())
            if sunset is not None:
                sunset = dt_util.as_local(sunset)
                if sunset > candidate:
                    candidate = sunset
        return candidate

    if period == PERIOD_WEEKLY:
        while candidate <= after or candidate.weekday() != 0:
            candidate += timedelta(days=1)
        return candidate

    while candidate <= after or candidate.day != 1:
        candidate += timedelta(days=1)
    return candidate


def _schedule(hass: HomeAssistant, entry: ConfigEntry, period: str) -> None:
    when = _next_run(hass, entry, period, dt_util.now())

    async def _fire(_now: datetime) -> None:
        # Re-arm first: a failure building or delivering the report must not
        # stop every future one.
        _schedule(hass, entry, period)
        try:
            await run(hass, entry, period)
        except Exception:  # noqa: BLE001 - a scheduled job has nowhere to raise
            _LOGGER.exception("energy_report: %s report failed", period)

    _LOGGER.debug("energy_report: next %s report at %s", period, when)
    # One timer per period, replaced rather than added to: _fire re-arms on every
    # run, so appending would leave a year of dead cancellers to unwind.
    runtime = hass.data[DOMAIN][entry.entry_id]
    if previous := runtime["timers"].get(period):
        previous()
    runtime["timers"][period] = async_track_point_in_time(hass, _fire, when)
    runtime["next"][period] = when
    async_dispatcher_send(hass, SIGNAL_SCHEDULE.format(entry.entry_id))
