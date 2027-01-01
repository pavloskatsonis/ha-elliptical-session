"""Behaviour tests for Elliptical Session against a simulated elliptical."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from pytest_homeassistant_custom_component.common import async_fire_time_changed
import pytest

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from custom_components.elliptical_session import controller as ctl
from custom_components.elliptical_session.const import DOMAIN, FRONTEND_URL
from custom_components.elliptical_session.controller import device_entry_ids, heart_rate_zone, program_levels


async def test_config_flow(hass: HomeAssistant, ftms) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"device_id": ftms.device_id, "hr_entity": ftms.hr_entity, "max_hr": 190, "disconnect_minutes": 3},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "My elliptical"
    assert result["options"] == {
        "hr_entity": ftms.hr_entity, "max_hr": 190, "disconnect_minutes": 3,
        "auto_connect": True, "auto_start": True, "recovery": True, "efficiency": 22, "weekly_goal": 150,
        "wait_for_pedalling": True, "auto_pause": True,
    }
    # Same elliptical twice is refused
    again = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    again = await hass.config_entries.flow.async_configure(
        again["flow_id"], {"device_id": ftms.device_id, "max_hr": 190, "disconnect_minutes": 3}
    )
    assert again["type"] is FlowResultType.ABORT


async def test_options_flow_changes_max_hr(hass: HomeAssistant, setup) -> None:
    c, _ = setup
    result = await hass.config_entries.options.async_init(c.entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"hr_entity": "sensor.band_heart_rate", "max_hr": 200, "disconnect_minutes": 10,
         "auto_connect": False, "auto_start": False, "export": {}, "nextcloud": {}},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    c2 = hass.config_entries.async_get_entry(c.entry.entry_id).runtime_data
    assert c2.max_hr == 200
    assert c2.zone_bounds == [0, 100, 120, 140, 160, 180, 200]
    assert c2.auto_connect is False and c2.auto_start is False


async def test_entities_and_card(hass: HomeAssistant, setup, hass_client) -> None:
    c, ftms = setup
    st = hass.states.get("sensor.elliptical_session")
    assert st is not None and st.state == "idle"
    ents = st.attributes["entities"]
    assert ents["program"] == "select.elliptical_program"
    assert ents["start"] == "button.elliptical_start"
    assert ents["ftms_resistance"] == ftms.ids["resistance"]
    assert ents["ftms_set_resistance"] == ftms.ids["set_resistance"]
    assert "ftms_step_rate" not in ents and ents["ftms_cadence"] == ftms.ids["cadence"]
    assert hass.states.get("select.elliptical_program").state == "Rolling hills"
    assert hass.states.get("number.elliptical_duration").state == "30"
    assert hass.states.get("sensor.elliptical_elapsed").state == "0"
    client = await hass_client()
    resp = await client.get(FRONTEND_URL)
    assert resp.status == 200
    assert "customElements.define(\"elliptical-card\"" in await resp.text()


async def test_start_connects_runs_program_and_finishes(hass: HomeAssistant, setup) -> None:
    c, ftms = setup
    assert not ftms.connected
    seen = []
    c.async_add_listener(lambda: seen.append(c.connecting))
    await hass.services.async_call("button", "press", {"entity_id": "button.elliptical_start"}, blocking=True)
    assert True in seen and c.connecting is False, "card is told while connecting"
    await hass.async_block_till_done()
    assert ftms.connected, "Start must connect first"
    assert ftms.presses()[:2] == ["reset", "start"]
    assert hass.states.get("sensor.elliptical_session").state == "running"

    levels = program_levels(c.settings)  # Rolling hills over 4-16, 20 segments of 90 s
    assert levels[0] == 5 and len(levels) == 20
    ftms.set("time", 1)
    await hass.async_block_till_done()
    assert ftms.levels_set()[-1] == levels[0]

    ftms.set("time", 5 * 90 + 3)
    await hass.async_block_till_done()
    assert ftms.levels_set()[-1] == levels[5]
    assert hass.states.get("sensor.elliptical_elapsed").state == str(5 * 90 + 3)

    # −/+ during a program shifts the curve
    await hass.services.async_call(DOMAIN, "adjust_level", {"delta": 2}, blocking=True)
    await hass.async_block_till_done()
    assert ftms.levels_set()[-1] == levels[5] + 2
    assert hass.states.get("sensor.elliptical_session").attributes["offset"] == 2

    # Time's up -> stop, logbook entry, disconnect 5 minutes later
    events = []
    hass.bus.async_listen("logbook_entry", lambda e: events.append(e))
    ftms.set("distance", 4210)
    ftms.set("energy", 262)
    ftms.set("time", 1800)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.elliptical_session").state == "finished"
    assert ftms.presses()[-1] == "stop"
    assert events and "completed Rolling hills – 30:00, 4.21 km, 262 kcal" in events[0].data["message"]
    assert events[0].data["entity_id"] == "sensor.elliptical_session"
    assert ftms.connected
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert not ftms.connected, "should disconnect a few minutes after the session"


async def test_pause_excludes_paused_time(hass: HomeAssistant, setup) -> None:
    c, ftms = setup
    await c.async_start()
    ftms.set("time", 300)
    await hass.async_block_till_done()
    await c.async_pause()
    ftms.set("time", 330)  # console clock kept running while paused
    await hass.async_block_till_done()
    assert c.elapsed == 300
    await c.async_start()  # resume
    ftms.set("time", 340)
    await hass.async_block_till_done()
    assert c.elapsed == 310
    assert ftms.presses().count("reset") == 1, "resume must not reset the console"


async def test_manual_level_buttons(hass: HomeAssistant, setup) -> None:
    c, ftms = setup
    await c.async_set_setting("program", "Manual")
    await c.async_start()
    assert ftms.levels_set()[-1] == 4  # starts at the bottom of the range
    await c.async_adjust_level(1)
    await c.async_adjust_level(1)
    assert ftms.levels_set()[-1] == 6
    assert c.total_seconds == 1800  # 30 min default still applies


async def test_heart_rate_program(hass: HomeAssistant, setup) -> None:
    c, ftms = setup
    await c.async_set_setting("program", "Heart rate")
    await c.async_start()
    hass.states.async_set(ftms.hr_entity, "140")
    ftms.set("time", 60)
    await hass.async_block_till_done()
    n = len(ftms.levels_set())
    await c._hr_program_tick()
    assert len(ftms.levels_set()) == n, "no changes during the 2-minute warm-up"
    ftms.set("resistance", 10)
    ftms.set("time", 200)
    await hass.async_block_till_done()
    await c._hr_program_tick()  # 140 vs target 120: +20 -> two levels down
    assert ftms.levels_set()[-1] == 8
    hass.states.async_set(ftms.hr_entity, "112")
    await c._hr_program_tick()  # -8 -> one level up
    assert ftms.levels_set()[-1] == 9
    hass.states.async_set(ftms.hr_entity, "123")
    n = len(ftms.levels_set())
    await c._hr_program_tick()  # inside ±5
    assert len(ftms.levels_set()) == n


def test_zones_by_percent_of_max() -> None:
    # 0: <50 %, 1: 50-60 %, 2: 60-70 %, 3: 70-80 %, 4: 80-90 %, 5: 90 %+
    m = 185
    assert heart_rate_zone(80, m) == 0
    assert heart_rate_zone(92.5, m) == 1
    assert heart_rate_zone(111, m) == 2
    assert heart_rate_zone(130, m) == 3
    assert heart_rate_zone(150, m) == 4
    assert heart_rate_zone(166.5, m) == 5
    assert heart_rate_zone(190, m) == 5
    assert heart_rate_zone(None, m) is None


async def test_heart_rate_sensor_and_stats(hass: HomeAssistant, setup) -> None:
    c, ftms = setup
    await c.async_start()
    for bpm in (100, 120, 150):
        hass.states.async_set(ftms.hr_entity, str(bpm))
        await hass.async_block_till_done()
        await c._hr_stats_tick()
    await hass.async_block_till_done()
    st = hass.states.get("sensor.elliptical_heart_rate")
    assert st.state == "150"
    assert st.attributes["zone"] == 4
    assert st.attributes["zone_bounds"] == [0, 92, 111, 130, 148, 166, 185]
    assert st.attributes["average"] == 123 and st.attributes["peak"] == 150
    assert st.attributes["source"] == "external"
    # band stops broadcasting -> falls back to the console
    hass.states.async_set(ftms.hr_entity, "unknown")
    ftms.set("console_hr", 97)
    await hass.async_block_till_done()
    st = hass.states.get("sensor.elliptical_heart_rate")
    assert st.state == "97" and st.attributes["source"] == "console"


async def test_connect_failure_notifies(hass: HomeAssistant, setup, monkeypatch) -> None:
    c, ftms = setup
    created = []
    monkeypatch.setattr(
        ctl.persistent_notification, "async_create",
        lambda hass, message, title=None, notification_id=None: created.append((notification_id, message)),
    )
    ftms.connectable = False
    with pytest.raises(HomeAssistantError):
        await c.async_start()
    assert c.state == "idle"
    ours = [m for nid, m in created if nid == "elliptical_session_connect_failed"]
    assert ours and "Wake the console" in ours[0]
    assert c.connecting is False
    assert hass.states.get("sensor.elliptical_session").attributes["connecting"] is False
    assert [x for x in ftms.calls if x[:3] == ("switch", "turn_on", "connection")]
    assert ftms.presses() == [], "nothing is sent to an unreachable machine"


async def test_manual_connect_disconnects_when_idle(hass: HomeAssistant, setup) -> None:
    c, ftms = setup
    await ftms.handle(c, "switch", "turn_on", "connection")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert not ftms.connected


async def test_settings_survive_reload(hass: HomeAssistant, setup) -> None:
    c, ftms = setup
    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.elliptical_program", "option": "Intervals"}, blocking=True
    )
    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.elliptical_duration", "value": 45}, blocking=True
    )
    await hass.services.async_call(
        "text", "set_value", {"entity_id": "text.elliptical_custom_profile", "value": "5,9,5"}, blocking=True
    )
    assert await hass.config_entries.async_reload(c.entry.entry_id)
    await hass.async_block_till_done()
    c2 = hass.config_entries.async_get_entry(c.entry.entry_id).runtime_data
    assert c2.settings["program"] == "Intervals"
    assert c2.settings["duration"] == 45
    assert c2.settings["custom_profile"] == "5,9,5"
    assert hass.states.get("select.elliptical_program").state == "Intervals"


def test_custom_profile_parsing() -> None:
    s = {"program": "Custom", "custom_profile": "4, 6,x,40,10.4", "level_min": 4, "level_max": 16}
    assert program_levels(s) == [4, 6, 32, 10]


# ---------------------------------------------------------------- wake & pedal

async def test_wake_connects_and_lets_go(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    assert c.address == "AA:BB:CC:DD:EE:FF"
    seen = []
    c.async_add_listener(lambda: seen.append(c.connecting))
    ble.gone()  # asleep
    ble.seen()  # and now advertises
    await hass.async_block_till_done()
    assert ftms.connected and True in seen and c.connecting is False
    assert hass.states.get("sensor.elliptical_session").state == "idle", "connect only, no session"
    # nobody pedals: let go after the idle timeout
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert not ftms.connected
    # still awake and advertising after we let go: must not reconnect
    n = len(ftms.calls)
    ble.seen()
    await hass.async_block_till_done()
    assert len(ftms.calls) == n and not ftms.connected
    # falls asleep, wakes again: connect
    ble.gone()
    ble.seen()
    await hass.async_block_till_done()
    assert ftms.connected


async def test_silence_while_connected_is_not_sleep(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    ble.gone()
    ble.seen()
    await hass.async_block_till_done()
    assert ftms.connected
    ble.gone()  # connected consoles stop advertising
    await ftms.handle(c, "switch", "turn_off", "connection")
    await hass.async_block_till_done()
    n = len(ftms.calls)
    ble.seen()
    await hass.async_block_till_done()
    assert len(ftms.calls) == n and not ftms.connected


async def test_pedalling_starts_a_session(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    ftms.set("cadence", 55)  # not connected yet: nothing happens
    await hass.async_block_till_done()
    assert c.state == "idle"
    ble.gone()
    ble.seen()
    await hass.async_block_till_done()
    ftms.set("cadence", 58)
    await hass.async_block_till_done()
    assert c.state == "running"
    assert ftms.presses()[:2] == ["reset", "start"]
    # stop, keep pedalling: no new session during the cooldown
    await c.async_stop()
    ftms.set("cadence", 40)
    ftms.set("cadence", 41)
    await hass.async_block_till_done()
    assert c.state == "finished"


async def test_pedalling_ignored_while_already_running(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    await c.async_start()
    n = ftms.presses().count("start")
    ftms.set("cadence", 60)
    ftms.set("cadence", 61)
    await hass.async_block_till_done()
    assert ftms.presses().count("start") == n


@pytest.mark.parametrize("entry_options", [{"auto_connect": False, "auto_start": False}])
async def test_both_can_be_switched_off(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    ble.seen()
    await hass.async_block_till_done()
    assert not ftms.connected
    await ftms.handle(c, "switch", "turn_on", "connection")
    ftms.set("cadence", 60)
    ftms.set("cadence", 62)
    await hass.async_block_till_done()
    assert c.state == "idle"


def test_device_entry_ids_old_and_new_registry() -> None:
    from types import SimpleNamespace

    class NewDevice:  # Home Assistant 2026.10+: one entry, `config_entries` deprecated
        config_entry_id = "ftms1"

        @property
        def config_entries(self):
            raise AssertionError("deprecated attribute must not be used")

    assert device_entry_ids(NewDevice()) == ["ftms1"]
    assert device_entry_ids(SimpleNamespace(config_entries={"ftms1"})) == ["ftms1"]
    assert device_entry_ids(SimpleNamespace(config_entry_id=None)) == []


# ---------------------------------------------------------------- connecting gently

def _turn_ons(ftms) -> int:
    return len([x for x in ftms.calls if x[:3] == ("switch", "turn_on", "connection")])


async def test_start_waits_for_the_console_to_wake(hass: HomeAssistant, setup, ble, monkeypatch) -> None:
    c, ftms = setup
    monkeypatch.setattr(ctl, "CONNECT_TIMEOUT", 3)
    ble.present = False  # asleep: asking now would only make the FTMS integration restart
    task = hass.async_create_task(c.async_start())
    await asyncio.sleep(0.3)
    assert c.connecting and _turn_ons(ftms) == 0, "don't poke a sleeping console"
    ble.present = True  # pedalled awake
    await task
    assert _turn_ons(ftms) == 1
    assert c.state == "running" and ftms.presses()[:2] == ["reset", "start"]


async def test_a_retrying_ftms_is_left_to_home_assistant(hass: HomeAssistant, setup, ble, monkeypatch) -> None:
    c, ftms = setup
    monkeypatch.setattr(ctl, "RETRY_KICK_AFTER", 5)
    reloads = []
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reloads.append)
    ftms.ftms_entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    for eid in ftms.ids.values():
        hass.states.async_set(eid, "unavailable")
    task = hass.async_create_task(c.async_start())
    await asyncio.sleep(0.2)
    # Home Assistant notices the console and sets the FTMS integration up again
    ftms.ftms_entry.mock_state(hass, ConfigEntryState.LOADED)
    ftms.go_online()
    await task
    assert reloads == [] and _turn_ons(ftms) == 0, "no restarts of our own on top"
    assert c.state == "running"


async def test_a_stuck_retry_gets_one_reload(hass: HomeAssistant, setup, ble, monkeypatch) -> None:
    c, ftms = setup
    monkeypatch.setattr(ctl, "CONNECT_TIMEOUT", 3)
    reloads = []

    def reload(entry_id):
        reloads.append(entry_id)
        ftms.ftms_entry.mock_state(hass, ConfigEntryState.LOADED)
        ftms.go_online()

    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload)
    ftms.ftms_entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    for eid in ftms.ids.values():
        hass.states.async_set(eid, "unavailable")
    await c.async_start()
    assert reloads == [ftms.ftms_entry.entry_id]
    assert c.state == "running"


async def test_connection_dropping_while_starting_is_retried(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    ftms.drop_on_reset = 1
    await c.async_start()
    assert _turn_ons(ftms) == 2
    assert ftms.presses() == ["reset", "reset", "start"]
    assert c.state == "running"


async def test_never_running_without_the_machine(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    ftms.drop_on_reset = 5
    with pytest.raises(HomeAssistantError):
        await c.async_start()
    assert c.state == "idle", "the card must not say Running when the console never started"


async def test_reconnects_during_a_session(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    await c.async_start()
    ftms.set("time", 1)
    await hass.async_block_till_done()
    level = int(c.session["applied"])
    assert level
    ftms.level = 1  # the console forgets the level when the connection drops
    seen = []
    c.async_add_listener(lambda: seen.append(c.connecting))
    ftms.go_offline()
    await hass.async_block_till_done()
    await asyncio.wait_for(c._reconnect_task, 3)
    assert True in seen, "the card says it's reconnecting"
    await hass.async_block_till_done()
    assert ftms.connected and not c.connecting
    assert ftms.levels_set()[-1] == level
    assert c.state == "running"


async def test_reconnect_stops_with_the_session(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    await c.async_start()
    ble.present = False
    ftms.go_offline()
    await hass.async_block_till_done()
    task = c._reconnect_task
    assert task and not task.done()
    await c.async_stop()
    await asyncio.wait_for(task, 2)
    assert not c.connecting


async def test_reconnect_service(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    await hass.services.async_call(DOMAIN, "connect", {}, blocking=True)
    assert ftms.connected and c.state == "idle"
