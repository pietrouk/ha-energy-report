"""Setup, Configure and the device-page entities, against a real Home Assistant.

    pip install pytest-homeassistant-custom-component
    pytest tests/test_integration.py

Every chat ID here is made up.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from homeassistant.core import State
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
    mock_restore_cache_with_extra_data,
)

from custom_components.energy_report.const import DOMAIN

CHAT = -1001234567890

ENERGY = {
    "pv_energy": "sensor.pv_total",
    "import_energy": "sensor.grid_in",
    "export_energy": "sensor.grid_out",
    "charge_energy": "sensor.batt_in",
    "discharge_energy": "sensor.batt_out",
}
RATES = {
    "rate_scale": "per_kwh_minor",
    "fallback_import_rate": 25.47,
    "fallback_export_rate": 12,
    "currency": "£",
}
LEVEL = {"state_class": "measurement", "device_class": "battery", "unit_of_measurement": "%"}
SCHEDULE = {
    "enable_daily": True, "daily_time": "19:00:00", "daily_after_sunset": True,
    "enable_weekly": False, "weekly_time": "08:00:00",
    "enable_monthly": False, "monthly_time": "08:00:00",
}


@pytest.fixture
async def world(hass: HomeAssistant):
    """Counters with statistics, a power sensor, a price and a Telegram bot."""
    for entity_id in ENERGY.values():
        hass.states.async_set(entity_id, "100", {
            "state_class": "total_increasing", "device_class": "energy", "unit_of_measurement": "kWh"})
    hass.states.async_set("sensor.pv_power", "1200", {
        "state_class": "measurement", "device_class": "power", "unit_of_measurement": "W"})
    hass.states.async_set("sensor.pv_watts_total", "5", {"device_class": "power"})
    hass.states.async_set("sensor.batt_level", "50", LEVEL)
    hass.states.async_set("sensor.tariff", "25.47")
    return {
        "telegram": async_mock_service(hass, "telegram_bot", "send_message"),
        "notify": async_mock_service(hass, "notify", "send_message"),
    }


async def _setup(hass: HomeAssistant, **extra) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="Energy Report",
                            data={**ENERGY, **RATES, **SCHEDULE, "import_rate": "sensor.tariff", **extra})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_setup_flow_all_the_way(hass: HomeAssistant, world) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["step_id"] == "user"

    # A power sensor where a counter belongs is refused, on that field.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**ENERGY, "pv_energy": "sensor.pv_watts_total"})
    assert result["errors"] == {"pv_energy": "not_a_total"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**ENERGY, "pv_power": "sensor.pv_power"})
    assert result["step_id"] == "rates"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], RATES)
    assert result["step_id"] == "delivery"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"delivery": "telegram"})
    assert result["step_id"] == "delivery_details"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"telegram_chat_ids": "abc"})
    assert result["errors"] == {"telegram_chat_ids": "bad_chat_id"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["errors"] == {"base": "no_chat"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"telegram_chat_ids": f"{CHAT}, 42"})
    assert result["step_id"] == "schedule"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], SCHEDULE)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["telegram_chat_ids"] == [CHAT, 42]
    assert result["data"]["pv_power"] == "sensor.pv_power"


async def test_no_delivery_skips_the_details(hass: HomeAssistant, world) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENERGY)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], RATES)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"delivery": "none"})
    assert result["step_id"] == "schedule"


async def test_device_page_entities(hass: HomeAssistant, world) -> None:
    entry = await _setup(hass, delivery="telegram", telegram_chat_ids=[CHAT])
    for entity_id in (
        "switch.solar_battery_reports_daily_report", "switch.solar_battery_reports_weekly_report",
        "switch.solar_battery_reports_monthly_report", "switch.solar_battery_reports_daily_report_waits_for_sunset",
        "time.solar_battery_reports_daily_report_time", "time.solar_battery_reports_weekly_report_time",
        "time.solar_battery_reports_monthly_report_time",
        "button.solar_battery_reports_send_daily_report_now", "button.solar_battery_reports_send_weekly_report_now",
        "button.solar_battery_reports_send_monthly_report_now",
        "button.solar_battery_reports_preview_daily_report", "button.solar_battery_reports_preview_weekly_report",
        "button.solar_battery_reports_preview_monthly_report", "sensor.solar_battery_reports_report_preview",
        "sensor.solar_battery_reports_next_daily_report", "sensor.solar_battery_reports_next_weekly_report",
        "sensor.solar_battery_reports_next_monthly_report", "sensor.solar_battery_reports_import_rate_recorded",
        "select.solar_battery_reports_messaging_method", "text.solar_battery_reports_messaging_send_to",
        "select.solar_battery_reports_telegram_layout",
    ):
        assert hass.states.get(entity_id) is not None, entity_id

    assert hass.states.get("switch.solar_battery_reports_daily_report").state == "on"
    assert hass.states.get("switch.solar_battery_reports_weekly_report").state == "off"
    assert hass.states.get("sensor.solar_battery_reports_next_daily_report").state not in ("unknown", "unavailable")
    assert hass.states.get("sensor.solar_battery_reports_next_weekly_report").state == "unknown"
    assert hass.states.get("time.solar_battery_reports_daily_report_time").state == "19:00:00"

    # Turning the weekly report on schedules it, without reloading the entry:
    # the rate mirror keeps its state object rather than being recreated.
    mirror_before = hass.states.get("sensor.solar_battery_reports_import_rate_recorded").last_changed
    await hass.services.async_call("switch", "turn_on",
                                   {"entity_id": "switch.solar_battery_reports_weekly_report"}, blocking=True)
    await hass.async_block_till_done()
    assert entry.options["enable_weekly"] is True
    assert hass.states.get("switch.solar_battery_reports_weekly_report").state == "on"
    assert hass.states.get("sensor.solar_battery_reports_next_weekly_report").state not in ("unknown", "unavailable")
    assert hass.states.get("sensor.solar_battery_reports_import_rate_recorded").last_changed == mirror_before

    await hass.services.async_call("time", "set_value",
                                   {"entity_id": "time.solar_battery_reports_weekly_report_time", "time": "09:30:00"},
                                   blocking=True)
    await hass.async_block_till_done()
    assert entry.options["weekly_time"] == "09:30:00"
    nxt = dt_util.as_local(dt_util.parse_datetime(
        hass.states.get("sensor.solar_battery_reports_next_weekly_report").state))
    assert (nxt.weekday(), nxt.hour, nxt.minute) == (0, 9, 30)

    await hass.services.async_call("switch", "turn_off",
                                   {"entity_id": "switch.solar_battery_reports_daily_report"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.solar_battery_reports_next_daily_report").state == "unknown"


async def test_send_button_telegram(hass: HomeAssistant, world) -> None:
    await _setup(hass, delivery="telegram", telegram_chat_ids=[CHAT],
                 telegram_entities=["notify.bot_chat"])
    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.solar_battery_reports_send_weekly_report_now"}, blocking=True)
    calls = world["telegram"]
    assert len(calls) == 2
    assert all(c.data["parse_mode"] == "html" for c in calls)
    # Telegram's HTML mode needs & escaped; plain-text delivery unescapes it.
    assert "<b>SOLAR &amp; BATTERY REPORT</b>\nLast week (" in calls[0].data["message"]
    # Tables unless told otherwise
    assert "<b>🧾 Bill</b><pre>Imported " in calls[0].data["message"]
    assert "</pre>\n\n☀️ Solar: generated " in calls[0].data["message"]
    assert {tuple(c.data.get("entity_id", [])) for c in calls} >= {("notify.bot_chat",)}
    assert [c.data["chat_id"] for c in calls if "chat_id" in c.data] == [[CHAT]]


async def test_telegram_layout_from_the_device_page(hass: HomeAssistant, world) -> None:
    """Text puts Telegram back on the sentences; tables never reach anything
    that is not Telegram."""
    entry = await _setup(hass, delivery="telegram", telegram_chat_ids=[CHAT])
    layout = "select.solar_battery_reports_telegram_layout"
    assert hass.states.get(layout).state == "tables"

    await hass.services.async_call("select", "select_option", {"entity_id": layout, "option": "text"},
                                   blocking=True)
    await hass.async_block_till_done()
    assert entry.options["telegram_layout"] == "text"
    assert hass.states.get(layout).state == "text"
    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.solar_battery_reports_send_daily_report_now"}, blocking=True)
    (call,) = world["telegram"]
    assert "<pre>" not in call.data["message"]
    assert "<b>🧾 Bill</b>\nBill total " in call.data["message"]

    # telegram_bot.send_message as a notify service is Telegram too.
    await hass.services.async_call("select", "select_option", {"entity_id": layout, "option": "tables"},
                                   blocking=True)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "delivery": "notify_service",
                        "notify_service": "telegram_bot.send_message"})
    await hass.async_block_till_done()
    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.solar_battery_reports_send_daily_report_now"}, blocking=True)
    assert "<b>🧾 Bill</b><pre>Imported " in world["telegram"][-1].data["message"]

    # A phone gets the sentences whatever the layout says.
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "delivery": "notify_entity", "notify_entities": ["notify.phone"]})
    await hass.async_block_till_done()
    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.solar_battery_reports_send_daily_report_now"}, blocking=True)
    (call,) = world["notify"]
    assert "\n🧾 Bill\nBill total " in call.data["message"]
    assert "House  Batt" not in call.data["message"] and "<" not in call.data["message"]


async def test_generate_returns_both_layouts(hass: HomeAssistant, world) -> None:
    await _setup(hass, delivery="none")
    result = await hass.services.async_call(DOMAIN, "generate", {"period": "daily"},
                                            blocking=True, return_response=True)
    assert "<pre>" not in result["message"]
    assert "<b>⚡ Energy</b><pre>kWh    House " in result["message_tables"]


@pytest.mark.parametrize(("now", "heading"), [
    # Pressed mid-month: the 30 full days to midnight
    ("2026-10-23T13:00:00+00:00", "Last 30 days (23 Sep - 22 Oct)"),
    # Pressed on the 1st, as the schedule runs it: the calendar month just gone
    ("2026-11-01T10:00:00+00:00", "Last month (October 2026)"),
])
async def test_send_button_notify_entity_is_plain_text(hass: HomeAssistant, world, freezer, now, heading) -> None:
    freezer.move_to(now)
    await _setup(hass, delivery="notify_entity", notify_entities=["notify.phone"])
    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.solar_battery_reports_send_monthly_report_now"}, blocking=True)
    (call,) = world["notify"]
    assert call.data["entity_id"] == ["notify.phone"]
    assert "<b>" not in call.data["message"]
    assert call.data["message"].startswith(f"SOLAR & BATTERY REPORT\n{heading}")


async def test_send_button_without_delivery_says_why(hass: HomeAssistant, world) -> None:
    from homeassistant.exceptions import HomeAssistantError

    await _setup(hass, delivery="none")
    with pytest.raises(HomeAssistantError, match="no messaging is configured"):
        await hass.services.async_call("button", "press",
                                       {"entity_id": "button.solar_battery_reports_send_weekly_report_now"}, blocking=True)


async def test_entry_from_before_delivery_choice_keeps_working(hass: HomeAssistant, world) -> None:
    """0.2 entries only had a notify service; that must still be what they use."""
    legacy = async_mock_service(hass, "notify", "mobile_app_phone")
    await _setup(hass, notify_service="notify.mobile_app_phone")
    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.solar_battery_reports_send_weekly_report_now"}, blocking=True)
    (call,) = legacy
    assert "<b>" not in call.data["message"]


async def test_configure_menu(hass: HomeAssistant, world) -> None:
    entry = await _setup(hass, pv_power="sensor.pv_power", delivery="telegram", telegram_chat_ids=[CHAT])

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert set(result["menu_options"]) == {"energy", "rates", "delivery", "schedule"}
    shown = result["description_placeholders"]
    assert shown["delivery"] == f"Telegram to chat {CHAT}, as tables"
    assert shown["schedule"] == "daily at 19:00 or sunset if later"
    assert "solar sensor.pv_total" in shown["energy"] and "solar power sensor.pv_power" in shown["energy"]
    assert shown["prices"].startswith(
        "import from sensor.tariff, recorded as sensor.solar_battery_reports_import_rate_recorded")
    assert "export: no rate entity, every period at the fallback 12p" in shown["prices"]

    # Energy entities can be changed, and an optional one cleared: stored as
    # None so the value from setup does not show through.
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "energy"})
    assert result["step_id"] == "energy"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**ENERGY, "pv_energy": "sensor.batt_out"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["pv_energy"] == "sensor.batt_out"
    assert entry.options["pv_power"] is None

    # Delivery: switch to a notify entity.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "delivery"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"delivery": "notify_entity"})
    assert result["step_id"] == "delivery_details"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"notify_entities": ["notify.phone"]})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["delivery"] == "notify_entity"
    assert entry.options["pv_energy"] == "sensor.batt_out"  # earlier change kept

    # Telegram details come back pre-filled as text.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "delivery"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"delivery": "telegram"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"telegram_chat_ids": "7, 8"})
    await hass.async_block_till_done()
    assert entry.options["telegram_chat_ids"] == [7, 8]

    # Schedule from the menu reaches the device page entities.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "schedule"})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**SCHEDULE, "enable_monthly": True})
    await hass.async_block_till_done()
    assert hass.states.get("switch.solar_battery_reports_monthly_report").state == "on"
    assert hass.states.get("sensor.solar_battery_reports_next_monthly_report").state not in ("unknown", "unavailable")


async def test_unknown_notify_service_is_refused(hass: HomeAssistant, world) -> None:
    entry = await _setup(hass, delivery="none")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "delivery"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"delivery": "notify_service"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"notify_service": "notify.nope"})
    assert result["errors"] == {"notify_service": "unknown_service"}


async def test_notify_service_must_be_a_notify_service(hass: HomeAssistant, world) -> None:
    """A service that exists but does not send messages is refused by the
    Configure form and by the device page text entity, which any user can set."""
    from homeassistant.exceptions import ServiceValidationError

    async_mock_service(hass, "homeassistant", "restart")
    async_mock_service(hass, "script", "turn_on")
    entry = await _setup(hass, delivery="none")
    for name in ("homeassistant.restart", "script.turn_on", "telegram_bot.send_photo"):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "delivery"})
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"delivery": "notify_service"})
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"notify_service": name})
        assert result["errors"] == {"notify_service": "not_notify_service"}, name

    # telegram_bot.send_message is the one allowed outside notify.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "delivery"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"delivery": "notify_service"})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"notify_service": "telegram_bot.send_message"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError, match="Only notify services"):
        await hass.services.async_call("text", "set_value", {
            "entity_id": "text.solar_battery_reports_messaging_send_to", "value": "homeassistant.restart",
        }, blocking=True)
    assert entry.options["notify_service"] == "telegram_bot.send_message"


async def test_stored_non_notify_service_is_never_called(hass: HomeAssistant, world) -> None:
    """An entry saved before 1.4.1 may hold any service name: delivery refuses
    it rather than calling it."""
    from homeassistant.exceptions import HomeAssistantError

    restart = async_mock_service(hass, "homeassistant", "restart")
    await _setup(hass, delivery="notify_service", notify_service="homeassistant.restart")
    with pytest.raises(HomeAssistantError, match="is not a notify service"):
        await hass.services.async_call("button", "press",
                                       {"entity_id": "button.solar_battery_reports_send_weekly_report_now"}, blocking=True)
    assert restart == []


async def test_daily_waits_for_sunset_without_the_sun_integration(hass: HomeAssistant, world) -> None:
    """Sunset comes from the home location, not from sun.sun, so it works with
    the sun integration not loaded at all."""
    from homeassistant.helpers.sun import get_astral_event_date

    await _setup(hass, delivery="none", daily_time="12:00:00")
    nxt = dt_util.as_local(dt_util.parse_datetime(
        hass.states.get("sensor.solar_battery_reports_next_daily_report").state))
    sunset = dt_util.as_local(get_astral_event_date(hass, "sunset", nxt.date()))
    assert abs((nxt - sunset).total_seconds()) < 1

    await hass.services.async_call("switch", "turn_off",
                                   {"entity_id": "switch.solar_battery_reports_daily_report_waits_for_sunset"},
                                   blocking=True)
    await hass.async_block_till_done()
    nxt = dt_util.as_local(dt_util.parse_datetime(
        hass.states.get("sensor.solar_battery_reports_next_daily_report").state))
    assert (nxt.hour, nxt.minute) == (12, 0)


async def test_rate_mirror_keeps_its_price_across_a_restart(hass: HomeAssistant, world) -> None:
    """Straight after a restart the source is often unknown - Predbat republishes
    on its next cycle - and the mirror must hold the last price, not go blank."""
    hass.states.async_set("sensor.tariff", "unknown")
    mock_restore_cache_with_extra_data(hass, [(
        State("sensor.solar_battery_reports_import_rate_recorded", "0.2547"),
        {"native_value": 0.2547, "native_unit_of_measurement": "£/kWh"},
    )])
    await _setup(hass, delivery="none")
    assert hass.states.get("sensor.solar_battery_reports_import_rate_recorded").state == "0.2547"

    hass.states.async_set("sensor.tariff", "35.66")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.solar_battery_reports_import_rate_recorded").state == "0.3566"


async def test_messaging_from_the_device_page(hass: HomeAssistant, world) -> None:
    from homeassistant.exceptions import ServiceValidationError

    await _setup(hass, delivery="none")
    assert hass.states.get("select.solar_battery_reports_messaging_method").state == "none"
    assert hass.states.get("text.solar_battery_reports_messaging_send_to").state == ""
    mirror_before = hass.states.get("sensor.solar_battery_reports_import_rate_recorded").last_changed

    # A target cannot be set while messaging is off: it would not be clear what it is for.
    with pytest.raises(ServiceValidationError, match="Choose a method first"):
        await hass.services.async_call("text", "set_value", {
            "entity_id": "text.solar_battery_reports_messaging_send_to", "value": "notify.phone"}, blocking=True)

    await hass.services.async_call("select", "select_option", {
        "entity_id": "select.solar_battery_reports_messaging_method", "option": "telegram"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("select.solar_battery_reports_messaging_method").state == "telegram"

    with pytest.raises(ServiceValidationError, match="whole numbers"):
        await hass.services.async_call("text", "set_value", {
            "entity_id": "text.solar_battery_reports_messaging_send_to", "value": "family chat"}, blocking=True)

    await hass.services.async_call("text", "set_value", {
        "entity_id": "text.solar_battery_reports_messaging_send_to", "value": f"notify.bot_chat, {CHAT}"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("text.solar_battery_reports_messaging_send_to").state == f"notify.bot_chat, {CHAT}"
    # Applied in place: the entry was not reloaded.
    assert hass.states.get("sensor.solar_battery_reports_import_rate_recorded").last_changed == mirror_before

    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.solar_battery_reports_send_weekly_report_now"}, blocking=True)
    assert len(world["telegram"]) == 2

    await hass.services.async_call("select", "select_option", {
        "entity_id": "select.solar_battery_reports_messaging_method", "option": "notify_entity"}, blocking=True)
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError, match="notify entities"):
        await hass.services.async_call("text", "set_value", {
            "entity_id": "text.solar_battery_reports_messaging_send_to", "value": "-12345"}, blocking=True)
    await hass.services.async_call("text", "set_value", {
        "entity_id": "text.solar_battery_reports_messaging_send_to", "value": "notify.phone"}, blocking=True)
    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.solar_battery_reports_send_weekly_report_now"}, blocking=True)
    assert world["notify"][-1].data["entity_id"] == ["notify.phone"]


async def test_rate_sensor_says_where_its_price_comes_from(hass: HomeAssistant, world) -> None:
    await _setup(hass, delivery="none")
    attrs = hass.states.get("sensor.solar_battery_reports_import_rate_recorded").attributes
    assert attrs["friendly_name"] == "Solar & Battery reports Import rate (recorded)"
    assert attrs["recorded_from"] == "sensor.tariff"
    assert attrs["source_units"] == "hundredths per kWh"
    assert attrs["configured_fallback_rate"] == 0.2547


async def test_old_default_title_is_renamed(hass: HomeAssistant, world) -> None:
    from homeassistant.helpers import device_registry as dr

    entry = await _setup(hass, delivery="none")
    assert entry.title == "Solar & Battery reports"
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.name == "Solar & Battery reports"


async def test_a_title_the_user_chose_is_kept(hass: HomeAssistant, world) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="Home energy",
                            data={**ENERGY, **RATES, **SCHEDULE, "delivery": "none"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.title == "Home energy"


async def test_daily_report_says_when_the_battery_first_peaked(hass: HomeAssistant, world) -> None:
    """Through the recorder's real state history: full at 14:15, a dip, full
    again from 15:50 - the report gives 14:15, to the minute."""
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

    await _setup(hass, delivery="none", battery_soc="sensor.batt_level")
    end = dt_util.start_of_local_day()
    start = end - timedelta(days=1)
    for hour, minute, level in ((10, 0, "62"), (14, 15, "100"), (15, 5, "99"),
                                (15, 50, "100"), (16, 10, "unavailable"), (16, 11, "97")):
        moment = start.replace(hour=hour, minute=minute, second=7)
        hass.states.async_set("sensor.batt_level", level, LEVEL, timestamp=moment.timestamp())
    await async_wait_recording_done(hass)

    daily = await hass.services.async_call(
        DOMAIN, "generate", {"period": "daily", "start": start, "end": end},
        blocking=True, return_response=True)
    battery = daily["message"].split("🔋 Battery</b>\n", 1)[1].split("\n\n", 1)[0]
    assert battery.splitlines()[-1] == "Peak charge 100%, first reached at 14:15"
    assert daily["battery_peak_percent"] == 100.0
    assert dt_util.parse_datetime(daily["battery_peak_at"]) == start.replace(hour=14, minute=15, second=7)

    for period in ("weekly", "monthly"):
        longer = await hass.services.async_call(
            DOMAIN, "generate", {"period": period, "start": start, "end": end},
            blocking=True, return_response=True)
        assert "Peak charge" not in longer["message"], period
        assert longer["battery_peak_percent"] is None, period


async def test_battery_level_in_setup_and_configure(hass: HomeAssistant, world) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**ENERGY, "battery_soc": "sensor.nope"})
    assert result["errors"] == {"battery_soc": "not_found"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**ENERGY, "battery_soc": "sensor.batt_level"})
    assert result["step_id"] == "rates"

    entry = await _setup(hass, delivery="none", battery_soc="sensor.batt_level")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert "battery level sensor.batt_level" in result["description_placeholders"]["energy"]


async def test_bill_carries_the_standing_charge_for_the_days_covered(hass: HomeAssistant, world) -> None:
    """An entity in pounds, a fixed number in pence, or neither - never in the earnings."""
    end = dt_util.start_of_local_day()
    window = {"start": end - timedelta(days=7), "end": end}

    async def bill(**extra) -> tuple[str, float | None]:
        for entry in hass.config_entries.async_entries(DOMAIN):
            await hass.config_entries.async_remove(entry.entry_id)
        await _setup(hass, delivery="none", **extra)
        result = await hass.services.async_call(
            DOMAIN, "generate", {"period": "weekly", **window}, blocking=True, return_response=True)
        line = result["message"].split("🧾 Bill</b>\n", 1)[1].split("\n", 1)[0]
        assert "standing" not in result["message"].split("☀️", 1)[0]
        return line, result["standing_charge"]

    assert await bill() == ("Bill total £0.00: £0.00 imported, £0.00 exported", None)

    hass.states.async_set("sensor.standing", "0.4242")
    line, standing = await bill(standing_charge_entity="sensor.standing", standing_charge_scale="per_kwh")
    assert line.endswith(", £2.97 standing charge") and standing == pytest.approx(2.9694)

    line, _ = await bill(standing_charge=42.42, standing_charge_scale="per_kwh_minor")
    assert line == "Bill total £2.97: £0.00 imported, £0.00 exported, £2.97 standing charge"

    # An entity with no number falls back to the fixed charge rather than dropping it.
    hass.states.async_set("sensor.standing", "unavailable")
    line, _ = await bill(standing_charge_entity="sensor.standing", standing_charge=40,
                         standing_charge_scale="per_kwh_minor")
    assert line.endswith(", £2.80 standing charge")


async def test_preview_shows_the_report_without_sending_it(hass: HomeAssistant, world) -> None:
    from homeassistant.components.persistent_notification import _async_get_or_create_notifications

    await _setup(hass, delivery="telegram", telegram_chat_ids=[CHAT])
    assert hass.states.get("sensor.solar_battery_reports_report_preview").state == "unknown"

    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.solar_battery_reports_preview_weekly_report"}, blocking=True)
    await hass.async_block_till_done()
    assert world["telegram"] == [] and world["notify"] == []

    (notification,) = [n for key, n in _async_get_or_create_notifications(hass).items() if "preview" in key]
    assert notification["title"] == "Weekly report preview (not sent)"
    assert notification["message"].startswith("**SOLAR & BATTERY REPORT**  \nLast week (")
    # What Telegram would get: the tables, each one a code block so it lines up.
    assert "**🧾 Bill**  \n```\nImported " in notification["message"]
    assert "\n```  \n  \n**⚡ Energy**  \n```\nkWh    House " in notification["message"]

    state = hass.states.get("sensor.solar_battery_reports_report_preview")
    assert state.state.startswith("Weekly: ")
    assert state.attributes["message"].startswith("SOLAR & BATTERY REPORT\nLast week (")
    assert "<b>" not in state.attributes["message"] and "<pre>" not in state.attributes["message"]

    # A second preview replaces the first rather than piling up.
    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.solar_battery_reports_preview_monthly_report"}, blocking=True)
    await hass.async_block_till_done()
    previews = [n for key, n in _async_get_or_create_notifications(hass).items() if "preview" in key]
    assert [n["title"] for n in previews] == ["Monthly report preview (not sent)"]
    assert hass.states.get("sensor.solar_battery_reports_report_preview").state.startswith("Monthly: ")


async def _battery_line(hass: HomeAssistant, period: str, start, end) -> str:
    result = await hass.services.async_call(
        DOMAIN, "generate", {"period": period, "start": start, "end": end}, blocking=True, return_response=True)
    return result["message"].split("🔋 Battery</b>\n", 1)[1].split("\n\n", 1)[0].splitlines()[-1]


async def test_level_at_each_end_from_state_history(hass: HomeAssistant) -> None:
    """Recent periods read the exact level in force at each end. No world
    fixture: the recorder only answers "what was the state at" for moments
    after the first state it ever wrote, so the oldest goes in first."""
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

    end = dt_util.start_of_local_day()
    start = end - timedelta(days=7)
    for moment, level in ((start - timedelta(hours=3), "62"), (start + timedelta(hours=5), "90"),
                          (end - timedelta(hours=2), "50"), (end + timedelta(minutes=30), "70")):
        hass.states.async_set("sensor.batt_level", level, LEVEL, timestamp=moment.timestamp())
    await async_wait_recording_done(hass)

    await _setup(hass, delivery="none", battery_soc="sensor.batt_level", battery_capacity=15.7)
    # No energy statistics here, so nothing came out: the 1.9 kWh fall is loss.
    assert await _battery_line(hass, "weekly", start, end) == \
        "Level 62% → 50%: ran on 1.9 kWh stored earlier, counted now it's used; 1.9 lost in the battery"


async def test_level_at_each_end_from_statistics_once_history_is_gone(hass: HomeAssistant) -> None:
    """A month back is past purge_keep_days: the hourly means beside each end."""
    from homeassistant.components.recorder.models import StatisticMeanType
    from homeassistant.components.recorder.statistics import async_import_statistics
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

    hass.states.async_set("sensor.batt_level", "50", LEVEL)
    end = dt_util.start_of_local_day() - timedelta(days=40)
    start = end - timedelta(days=30)
    async_import_statistics(hass, {
        "mean_type": StatisticMeanType.ARITHMETIC, "has_sum": False, "name": None, "source": "recorder",
        "statistic_id": "sensor.batt_level", "unit_class": None, "unit_of_measurement": "%",
    }, [{"start": start - timedelta(hours=1), "mean": 90.0, "min": 90.0, "max": 90.0},
        {"start": start, "mean": 41.0, "min": 40.0, "max": 42.0},
        {"start": end - timedelta(hours=1), "mean": 3.0, "min": 3.0, "max": 3.0},
        {"start": end, "mean": 80.0, "min": 80.0, "max": 80.0}])
    await async_wait_recording_done(hass)

    await _setup(hass, delivery="none", battery_soc="sensor.batt_level", battery_capacity=15.7)
    assert (await _battery_line(hass, "monthly", start, end)).startswith("Level 41% → 3%: ")

    # Without a capacity it says only what the counters know.
    for entry in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_remove(entry.entry_id)
    await _setup(hass, delivery="none", battery_soc="sensor.batt_level")
    assert (await _battery_line(hass, "monthly", start, end)) == "Net 0.0 kWh"


async def test_octopoints_weekly_monthly_and_days_they_arrive(hass: HomeAssistant, world) -> None:
    """The balance and its change, from hourly statistics: under the Bill in the
    sentences, weekly and monthly; a highlight in the tables, and on a day only
    when some arrived."""
    from homeassistant.components.recorder.models import StatisticMeanType
    from homeassistant.components.recorder.statistics import async_import_statistics
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

    hass.states.async_set("sensor.points", "1396", {"state_class": "total"})
    end = dt_util.start_of_local_day() - timedelta(days=3)
    start = end - timedelta(days=7)
    rows, balance = [], 1044.0
    for hour in range(-24, 7 * 24):
        moment = start + timedelta(hours=hour)
        if moment == start + timedelta(days=2):
            balance += 352  # a saving session's reward lands
        rows.append({"start": moment, "state": balance, "sum": balance - 1044.0})
    async_import_statistics(hass, {
        "mean_type": StatisticMeanType.NONE, "has_sum": True, "name": None, "source": "recorder",
        "statistic_id": "sensor.points", "unit_class": None, "unit_of_measurement": None,
    }, rows)
    await async_wait_recording_done(hass)

    await _setup(hass, delivery="none", octopoints="sensor.points")
    weekly = await hass.services.async_call(
        DOMAIN, "generate", {"period": "weekly", "start": start, "end": end}, blocking=True, return_response=True)
    assert "<b>🐙 Octopoints</b>\n1,396 points, worth £1.75, +352 this week" in weekly["message"]
    assert weekly["message"].index("🧾 Bill") < weekly["message"].index("🐙 Octopoints")
    assert (weekly["octopoints"], weekly["octopoints_change"]) == (1396.0, 352.0)
    # The tables carry them as a highlight instead of a section.
    assert "\n🐙 Octopoints: 1,396 points, worth £1.75, +352 this week" in weekly["message_tables"]
    assert "<b>🐙" not in weekly["message_tables"]

    # A day with none earned: nowhere.
    daily = await hass.services.async_call(
        DOMAIN, "generate", {"period": "daily", "start": end - timedelta(days=1), "end": end},
        blocking=True, return_response=True)
    assert "Octopoints" not in daily["message"] and "Octopoints" not in daily["message_tables"]
    assert (daily["octopoints"], daily["octopoints_change"]) == (1396.0, 0.0)

    # The day the reward landed: a highlight in the tables, still not in the sentences.
    landed = start + timedelta(days=2, hours=12)
    daily = await hass.services.async_call(
        DOMAIN, "generate", {"period": "daily", "start": landed - timedelta(days=1), "end": landed},
        blocking=True, return_response=True)
    assert "Octopoints" not in daily["message"]
    assert "\n🐙 Octopoints: 1,396 points, worth £1.75, +352 in the last 24 hours" in daily["message_tables"]


async def test_octopoints_sensor_needs_statistics(hass: HomeAssistant, world) -> None:
    hass.states.async_set("sensor.points_text", "1396", {})
    hass.states.async_set("sensor.points", "1396", {"state_class": "total"})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENERGY)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**RATES, "octopoints": "sensor.points_text"})
    assert result["errors"] == {"octopoints": "points_not_a_total"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**RATES, "octopoints": "sensor.points"})
    assert result["step_id"] == "delivery"


async def test_free_sessions_from_a_second_price(hass: HomeAssistant, world) -> None:
    """The lower of the tariff and the second price is recorded: a free hour at
    0, a saving session - which raises Predbat's rate - at the normal tariff."""
    hass.states.async_set("predbat.rates", "26.00", {"unit_of_measurement": "p"})
    await _setup(hass, delivery="none", import_rate_lower="predbat.rates")
    recorded = "sensor.solar_battery_reports_import_rate_recorded"
    assert hass.states.get(recorded).state == "0.2547"  # the tariff, 25.47p, is lower
    assert hass.states.get(recorded).attributes["lower_price_from"] == "predbat.rates"

    hass.states.async_set("predbat.rates", "0", {"unit_of_measurement": "p"})  # free session
    await hass.async_block_till_done()
    assert hass.states.get(recorded).state == "0.0"

    hass.states.async_set("predbat.rates", "33.65", {"unit_of_measurement": "p"})  # saving session
    await hass.async_block_till_done()
    assert hass.states.get(recorded).state == "0.2547"

    hass.states.async_set("predbat.rates", "unavailable", {"unit_of_measurement": "p"})
    await hass.async_block_till_done()
    assert hass.states.get(recorded).state == "0.2547"

    # Units come from the entity: a second price in pounds is not divided again.
    hass.states.async_set("predbat.rates", "0.1", {"unit_of_measurement": "GBP/kWh"})
    await hass.async_block_till_done()
    assert hass.states.get(recorded).state == "0.1"


async def test_rate_recorded_from_the_schedule_on_the_minute(hass: HomeAssistant, world, freezer) -> None:
    """The source's state still says the old price at 16:00 - Predbat's Octopus
    sensors update minutes late - but its schedule says 16:00, and so does the
    recorded rate. The same for the second price's change list."""
    freezer.move_to("2026-10-08T14:59:30+00:00")  # 15:59:30 BST
    slots = [{"start": "2026-10-08T15:30:00+0100", "end": "2026-10-08T16:00:00+0100", "value_inc_vat": 0.2425},
             {"start": "2026-10-08T16:00:00+0100", "end": "2026-10-08T19:00:00+0100", "value_inc_vat": 0.3396}]
    hass.states.async_set("sensor.octopus_import", "0.2425", {"rates": slots})
    hass.states.async_set("predbat.rates", "24.25", {"unit_of_measurement": "p", "results": {
        "2026-10-08T00:00:00+0100": 24.25, "2026-10-08T16:00:00+0100": 0.0, "2026-10-08T17:00:00+0100": 33.96,
        "2026-10-08T19:00:00+0100": 24.25}})
    await _setup(hass, delivery="none", import_rate="sensor.octopus_import", rate_scale="per_kwh",
                 import_rate_lower="predbat.rates")
    recorded = "sensor.solar_battery_reports_import_rate_recorded"
    assert hass.states.get(recorded).state == "0.2425"

    freezer.move_to("2026-10-08T15:00:00+00:00")  # 16:00:00 BST: a free hour by Predbat's list
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(recorded).state == "0.0"

    freezer.move_to("2026-10-08T16:00:00+00:00")  # 17:00: the peak, though the state never moved
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(recorded).state == "0.3396"


async def test_comparison_with_the_week_before(hass: HomeAssistant, world) -> None:
    """A weekly report sets its figures beside the week before, from hourly
    statistics - and leaves the comparison out when that week is mostly missing."""
    from homeassistant.components.recorder.models import StatisticMeanType
    from homeassistant.components.recorder.statistics import async_import_statistics
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

    week = dt_util.start_of_local_day() - timedelta(days=dt_util.now().weekday() + 7)
    first = week - timedelta(days=10)
    # 0.2 kWh of solar every hour; the grid 1 kWh an hour the week before, 2 this week.
    sums = {"sensor.pv_total": 0.0, "sensor.grid_in": 0.0}
    rows = {entity_id: [] for entity_id in sums}
    hour = first
    while hour < week + timedelta(days=7):
        sums["sensor.pv_total"] += 0.2
        sums["sensor.grid_in"] += 2.0 if hour >= week else 1.0
        for entity_id, total in sums.items():
            rows[entity_id].append({"start": hour, "state": total, "sum": total})
        hour += timedelta(hours=1)
    for entity_id, entity_rows in rows.items():
        async_import_statistics(hass, {
            "mean_type": StatisticMeanType.NONE, "has_sum": True, "name": None, "source": "recorder",
            "statistic_id": entity_id, "unit_class": "energy", "unit_of_measurement": "kWh",
        }, entity_rows)
    await async_wait_recording_done(hass)

    await _setup(hass, delivery="none")
    result = await hass.services.async_call(
        DOMAIN, "generate", {"period": "weekly", "start": week, "end": week + timedelta(days=7)},
        blocking=True, return_response=True)
    before = result["previous"]
    assert before["label"] == "previous week"
    assert round(before["solar"], 1) == round(0.2 * 168, 1)
    assert round(before["house"], 1) == round(1.2 * 168, 1)
    tables = result["message_tables"]
    assert f"\n  vs £{0.2 * 168 * 0.2547:.2f} previous week</pre>" in tables
    assert f"☀️ Solar: generated 33.6 kWh (vs {0.2 * 168:.1f} kWh previous week)" in tables
    assert f"🏠 House load: 369.6 kWh (vs {1.2 * 168:.1f} kWh previous week)" in tables

    # The week before that has only its last three days: no comparison.
    earlier = await hass.services.async_call(
        DOMAIN, "generate", {"period": "weekly", "start": week - timedelta(days=7), "end": week},
        blocking=True, return_response=True)
    assert earlier["previous"] is None
    assert " vs " not in earlier["message_tables"]


async def test_half_hourly_prices_survive_weeks_and_months(hass: HomeAssistant, world) -> None:
    """The battery charging in the cheap half of an hour is priced at the cheap
    rate in a weekly report, not at the hour's average: from five-minute
    statistics while the recorder has them, and from the hourly record after."""
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.db_schema import StatisticsShortTerm
    from homeassistant.components.recorder.models import StatisticMeanType
    from homeassistant.components.recorder.statistics import (
        async_import_statistics,
        statistics_during_period,
    )
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

    entry = await _setup(hass, delivery="none")
    rate_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_import_rate")
    hour = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(hours=3)
    older = hour - timedelta(hours=2)

    def meta(entity_id, energy):
        return {"mean_type": StatisticMeanType.NONE if energy else StatisticMeanType.ARITHMETIC,
                "has_sum": energy, "name": None, "source": "recorder", "statistic_id": entity_id,
                "unit_class": "energy" if energy else None, "unit_of_measurement": "kWh" if energy else None}

    # Hourly: 3 kWh into the battery from the grid in each hour, at the hour's
    # average price - half 34.53p, half 9.4p.
    hourly = [(older - timedelta(hours=1), 0.0), (older, 3.0), (hour - timedelta(hours=1), 3.0), (hour, 6.0)]
    for entity_id in ("sensor.grid_in", "sensor.batt_in"):
        async_import_statistics(hass, meta(entity_id, True),
                                [{"start": at, "state": total, "sum": total} for at, total in hourly])
    async_import_statistics(hass, meta(rate_id, False),
                            [{"start": at, "mean": 0.21965} for at, _ in hourly])
    # Five minutes, for the later hour only: nothing until half past, then
    # half a kWh every five minutes at the cheap rate.
    slots = [hour + timedelta(minutes=5 * n) for n in range(-1, 12)]
    sums = [0.5 * max(n - 5, 0) for n in range(-1, 12)]
    for entity_id in ("sensor.grid_in", "sensor.batt_in"):
        get_instance(hass).async_import_statistics(
            meta(entity_id, True), [{"start": at, "state": s, "sum": s} for at, s in zip(slots, sums)],
            StatisticsShortTerm)
    get_instance(hass).async_import_statistics(
        meta(rate_id, False), [{"start": at, "mean": 0.3453 if at < hour + timedelta(minutes=30) else 0.094}
                               for at in slots], StatisticsShortTerm)
    await async_wait_recording_done(hass)

    async def weekly():
        return await hass.services.async_call(
            DOMAIN, "generate", {"period": "weekly", "start": older - timedelta(hours=3),
                                 "end": hour + timedelta(hours=2)}, blocking=True, return_response=True)

    # Not yet recorded: the later hour from its five minutes, the older one
    # from its hour - and the later hour's own hourly row not counted again.
    first = await weekly()
    assert first["grid_to_battery"] == 6.0
    assert first["battery_cost"] == pytest.approx(3 * 0.21965 + 3 * 0.094, abs=1e-4)

    # Recorded: the hour priced at five minutes, kept for good.
    ledger = hass.data[DOMAIN][entry.entry_id]["ledger"]
    assert await ledger.update() == 1
    await async_wait_recording_done(hass)
    cost_id = f"{DOMAIN}:{entry.entry_id.lower()}_battery_cost"
    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, hour - timedelta(hours=1), hour + timedelta(hours=2), {cost_id},
        "hour", None, {"change"})
    assert [(r["start"], round(r["change"], 4)) for r in rows[cost_id]] == [(hour.timestamp(), 0.282)]
    assert (await weekly())["battery_cost"] == pytest.approx(first["battery_cost"], abs=1e-4)
    # Nothing new to add a second time.
    assert await ledger.update() == 0

    # Pointed at other sensors, the record starts again from what's still kept.
    ledger.fingerprint = "other sensors"
    assert await ledger.update() == 1

    # Removing the entry takes the record with it.
    assert await hass.config_entries.async_remove(entry.entry_id)
    await async_wait_recording_done(hass)
    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, hour - timedelta(hours=1), hour + timedelta(hours=2), {cost_id},
        "hour", None, {"change"})
    assert rows == {}


async def test_inverter_loss_counted_with_the_battery_in_every_hour(hass: HomeAssistant, world) -> None:
    """With an efficiency set, the inverter's loss comes out of the house the
    same way from five-minute statistics, from the hourly record, from an hour
    recorded before discharge_value was, and after the efficiency is changed -
    so weeks, months and their comparisons stay like for like."""
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.db_schema import StatisticsShortTerm
    from homeassistant.components.recorder.models import StatisticMeanType
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

    entry = await _setup(hass, delivery="none", inverter_efficiency=92)
    rate_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_import_rate")
    hour = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(hours=3)

    def meta(entity_id, energy):
        return {"mean_type": StatisticMeanType.NONE if energy else StatisticMeanType.ARITHMETIC,
                "has_sum": energy, "name": None, "source": "recorder", "statistic_id": entity_id,
                "unit_class": "energy" if energy else None, "unit_of_measurement": "kWh" if energy else None}

    # The first half hour the battery runs the house, 0.2 kWh off its counter
    # every five minutes at 34.53p; the second it charges, 0.5 kWh on its
    # counter for 0.55 from the grid at 9.4p.
    slots = [hour + timedelta(minutes=5 * n) for n in range(-1, 12)]
    out = [0.2 * min(max(n + 1, 0), 6) for n in range(-1, 12)]
    into = [0.5 * max(n - 5, 0) for n in range(-1, 12)]
    grid = [0.55 * max(n - 5, 0) for n in range(-1, 12)]
    for entity_id, sums in (("sensor.batt_out", out), ("sensor.batt_in", into), ("sensor.grid_in", grid)):
        get_instance(hass).async_import_statistics(
            meta(entity_id, True), [{"start": at, "state": s, "sum": s} for at, s in zip(slots, sums)],
            StatisticsShortTerm)
    get_instance(hass).async_import_statistics(
        meta(rate_id, False), [{"start": at, "mean": 0.3453 if at < hour + timedelta(minutes=30) else 0.094}
                               for at in slots], StatisticsShortTerm)
    await async_wait_recording_done(hass)

    charging = 3.0 * (1 / 0.92 - 1)
    discharging = 1.2 * 0.08
    want = {"house": round(1.5 - charging - discharging, 3),
            "inverter_loss": round(charging + discharging, 3),
            "grid_to_house": round(0.3 - charging, 3),
            "grid_to_battery": round(3.0 + charging, 3),
            "home_value": round((1.2 - discharging) * 0.3453, 4),
            "battery_cost": round((3.0 + charging) * 0.094, 4)}

    async def weekly():
        result = await hass.services.async_call(
            DOMAIN, "generate", {"period": "weekly", "start": hour - timedelta(hours=1),
                                 "end": hour + timedelta(hours=2)}, blocking=True, return_response=True)
        return {key: result[key] for key in want}

    assert await weekly() == want, "from five-minute statistics"

    ledger = hass.data[DOMAIN][entry.entry_id]["ledger"]
    assert await ledger.update() == 1
    await async_wait_recording_done(hass)
    assert await weekly() == want, "from the hourly record"

    # An hour recorded by 1.8.0 has no discharge_value; it is estimated from
    # the hour's own prices.
    done = __import__("asyncio").Event()
    get_instance(hass).async_clear_statistics(
        [f"{DOMAIN}:{entry.entry_id.lower()}_discharge_value"],
        on_done=lambda: hass.loop.call_soon_threadsafe(done.set))
    await done.wait()
    await async_wait_recording_done(hass)
    assert await weekly() == want, "from an hour recorded before discharge_value"

    # A new efficiency applies to every recorded hour, with nothing rebuilt.
    hass.config_entries.async_update_entry(entry, options={**entry.options, "inverter_efficiency": 95})
    await hass.async_block_till_done()
    assert await hass.data[DOMAIN][entry.entry_id]["ledger"].update() == 0
    again = await weekly()
    assert again["inverter_loss"] == round(3.0 * (1 / 0.95 - 1) + 1.2 * 0.05, 3)

    # And none at all reports everything as measured.
    hass.config_entries.async_update_entry(entry, options={**entry.options, "inverter_efficiency": 100})
    await hass.async_block_till_done()
    plain = await weekly()
    assert (plain["house"], plain["inverter_loss"]) == (1.5, 0.0)
