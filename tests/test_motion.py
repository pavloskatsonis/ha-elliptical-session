"""The clock starts with the first strokes; stopping pauses, pedalling resumes."""

from __future__ import annotations

import pytest

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.elliptical_session import controller as ctl
from custom_components.elliptical_session.const import AUTO_PAUSE_SECONDS, DOMAIN, WAIT_TIMEOUT

ON = [{"wait_for_pedalling": True, "auto_pause": True}]


@pytest.fixture
def clock(monkeypatch):
    now = {"t": 1_800_000_000.0}
    monkeypatch.setattr(ctl.time, "time", lambda: now["t"])
    return now


async def _tick(hass, c, clock, n=1):
    for _ in range(n):
        clock["t"] += 1
        await c._sample_tick()
    await hass.async_block_till_done()


def _pedal(ftms, cadence):
    ftms.set("cadence", cadence)
    ftms.set("power", 120 if cadence else 0)


@pytest.mark.parametrize("entry_options", ON)
async def test_clock_waits_for_the_first_strokes(hass: HomeAssistant, setup, ble, clock) -> None:
    c, ftms = setup
    started = async_capture_events(hass, f"{DOMAIN}_started")
    _pedal(ftms, 0)
    await c.async_start()
    assert c.state == "waiting" and c.elapsed == 0
    assert ftms.presses() == ["reset"], "the console's clock isn't started yet"
    await _tick(hass, c, clock, 5)
    assert c.state == "waiting" and not started
    _pedal(ftms, 55)
    await _tick(hass, c, clock)
    assert c.state == "running" and ftms.presses() == ["reset", "start"]
    assert len(started) == 1


@pytest.mark.parametrize("entry_options", ON)
async def test_stop_while_waiting_records_nothing(hass: HomeAssistant, setup, ble, clock) -> None:
    c, ftms = setup
    _pedal(ftms, 0)
    await c.async_start()
    await c.async_stop()
    assert c.state == "idle" and c.archive.sessions == []


@pytest.mark.parametrize("entry_options", ON)
async def test_nobody_pedals(hass: HomeAssistant, setup, ble, clock) -> None:
    c, ftms = setup
    _pedal(ftms, 0)
    await c.async_start()
    clock["t"] += WAIT_TIMEOUT + 1
    await _tick(hass, c, clock)
    assert c.state == "idle"


@pytest.mark.parametrize("entry_options", ON)
async def test_auto_pause_and_resume(hass: HomeAssistant, setup, ble, clock) -> None:
    c, ftms = setup
    paused = async_capture_events(hass, f"{DOMAIN}_paused")
    resumed = async_capture_events(hass, f"{DOMAIN}_resumed")
    await c.async_start()
    _pedal(ftms, 60)  # the first strokes
    await _tick(hass, c, clock)
    assert c.state == "running"
    _pedal(ftms, 0)
    await _tick(hass, c, clock, AUTO_PAUSE_SECONDS - 1)
    assert c.state == "running", "a short stop isn't a pause"
    await _tick(hass, c, clock, 2)
    assert c.state == "paused" and paused[0].data["auto"] is True
    _pedal(ftms, 50)
    await _tick(hass, c, clock, 3)
    assert c.state == "running" and resumed[0].data["auto"] is True


@pytest.mark.parametrize("entry_options", ON)
async def test_manual_pause_stays(hass: HomeAssistant, setup, ble, clock) -> None:
    c, ftms = setup
    await c.async_start()
    _pedal(ftms, 60)  # the first strokes
    await _tick(hass, c, clock)
    await c.async_pause()
    await _tick(hass, c, clock, 5)
    assert c.state == "paused", "pedalling doesn't undo a pause you pressed"


@pytest.mark.parametrize("entry_options", [{"wait_for_pedalling": True, "auto_pause": True}])
async def test_no_auto_pause_without_connection(hass: HomeAssistant, setup, ble, clock) -> None:
    c, ftms = setup
    await c.async_start()
    _pedal(ftms, 60)  # the first strokes
    await _tick(hass, c, clock)
    ble.present = False
    ftms.go_offline()
    await _tick(hass, c, clock, AUTO_PAUSE_SECONDS + 2)
    assert c.state == "running", "a dropped connection isn't a stop: it reconnects"


async def test_without_waiting_starts_at_once(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup  # the fixture turns both off
    await c.async_start()
    assert c.state == "running" and ftms.presses() == ["reset", "start"]
