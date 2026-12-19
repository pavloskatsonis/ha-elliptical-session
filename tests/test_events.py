"""Events and device triggers for automations."""

from __future__ import annotations

import pytest

from homeassistant.components import automation
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import async_capture_events, async_get_device_automations

from custom_components.elliptical_session import controller as ctl
from custom_components.elliptical_session.const import DOMAIN


async def _ride(hass, c, ftms, seconds, hr=None, clock=None):
    for _ in range(seconds):
        if hr is not None:
            hass.states.async_set(ftms.hr_entity, str(hr))
        if clock is not None:
            clock["now"] += 1
        ftms.set("time", int(float(hass.states.get(ftms.ids["time"]).state)) + 1)
        await c._sample_tick()
    await hass.async_block_till_done()


async def test_session_events(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    started = async_capture_events(hass, f"{DOMAIN}_started")
    paused = async_capture_events(hass, f"{DOMAIN}_paused")
    resumed = async_capture_events(hass, f"{DOMAIN}_resumed")
    finished = async_capture_events(hass, f"{DOMAIN}_finished")
    await c.async_start()
    await hass.async_block_till_done()
    assert len(started) == 1 and started[0].data["program"] == c.settings["program"]
    assert started[0].data["device_id"] == c.device_id is not None
    await _ride(hass, c, ftms, 70, hr=140)
    await c.async_pause()
    await c.async_start()
    await c.async_stop()
    await hass.async_block_till_done()
    assert len(paused) == 1 and len(resumed) == 1
    f = finished[0].data
    assert f["completed"] is False and f["session_id"] and f["active_seconds"] >= 60
    assert f["hr_avg"] == 140 and sum(f["zones_s"]) == 70


async def test_zone_changed_needs_to_hold(hass: HomeAssistant, setup, ble, monkeypatch) -> None:
    c, ftms = setup
    clock = {"now": 1_800_000_000.0}
    monkeypatch.setattr(ctl.time, "time", lambda: clock["now"])
    zones = async_capture_events(hass, f"{DOMAIN}_zone_changed")
    await c.async_start()
    await _ride(hass, c, ftms, 12, hr=120, clock=clock)  # 65 % of 185: zone 2
    assert [e.data["zone"] for e in zones] == [2] and zones[0].data["previous"] is None
    await _ride(hass, c, ftms, 5, hr=135, clock=clock)  # 73 %: zone 3, but only briefly
    await _ride(hass, c, ftms, 12, hr=120, clock=clock)
    assert [e.data["zone"] for e in zones] == [2], "a short excursion doesn't count"
    await _ride(hass, c, ftms, 12, hr=150, clock=clock)  # 81 %: zone 4
    assert [(e.data["zone"], e.data["previous"]) for e in zones] == [(2, None), (4, 2)]


async def test_device_triggers(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    triggers = await async_get_device_automations(hass, DeviceAutomationType.TRIGGER, c.device_id)
    assert {t["type"] for t in triggers} >= {"started", "finished", "zone_changed", "recovery"}

    calls = []
    hass.services.async_register("test", "record", lambda call: calls.append(call.data))
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {"platform": "device", "domain": DOMAIN, "device_id": c.device_id, "type": "started"},
                    "action": {"service": "test.record", "data": {"what": "started"}},
                },
                {
                    "trigger": {"platform": "device", "domain": DOMAIN, "device_id": c.device_id,
                                "type": "zone_changed", "zone": 4},
                    "action": {"service": "test.record", "data": {"what": "zone 4"}},
                },
            ]
        },
    )
    await c.async_start()
    await hass.async_block_till_done()
    c._fire("zone_changed", zone=3, previous=2, heart_rate=135)
    c._fire("zone_changed", zone=4, previous=3, heart_rate=150)
    await hass.async_block_till_done()
    assert [x["what"] for x in calls] == ["started", "zone 4"]
