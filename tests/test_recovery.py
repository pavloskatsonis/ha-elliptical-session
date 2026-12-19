"""Heart-rate recovery after a session."""

from __future__ import annotations

import time

import pytest

from homeassistant.core import HomeAssistant

from custom_components.elliptical_session import controller as ctl, recovery as rec
from custom_components.elliptical_session.archive import build_csv

ON = [{"recovery": True}]


# ---------------------------------------------------------------- the maths

def test_evaluate_grades_and_trend() -> None:
    before = [(-10, 150), (-5, 158), (0, 160)]
    after = [(t, 160 - t * 0.4) for t in range(1, 121)]  # -24 at 60 s, about -47 at 114-120 s
    r = rec.evaluate(before, after, max_hr=185, previous=[20, 22, 18, 25])
    assert r["status"] == "done" and r["hr_stop"] == 160
    assert r["hrr1"] == 24 and r["hrr2"] == 47  # 114-120 s averaged
    assert r["grade"] == "good"
    assert r["usual"] == 21 and r["vs_usual"] == 3


def test_peak_waits_for_a_lagging_band() -> None:
    before = [(-5, 150)]
    after = [(3, 156)] + [(t, 140) for t in range(4, 121)]  # the band catches up after the stop
    r = rec.evaluate(before, after, 185, [])
    assert r["hr_stop"] == 156 and r["hrr1"] == 16 and r["grade"] == "fair"
    assert "usual" not in r, "no trend before three earlier results"


def test_low_effort_is_not_graded() -> None:
    after = [(t, 120 - t * 0.2) for t in range(1, 121)]
    r = rec.evaluate([(0, 120)], after, 185, [])
    assert r["grade"] is None and r["reason"] == "low_effort"
    assert r["hrr1"] == 12, "the numbers are still kept"


def test_grades() -> None:
    assert [rec.grade(x) for x in (5, 12, 13, 20, 21, 30, 31)] == [
        "slow", "slow", "fair", "fair", "good", "good", "excellent"]


def test_describe() -> None:
    assert "−24 bpm after 1 min" in rec.describe({"status": "done", "hrr1": 24, "hrr2": 40, "hr_stop": 160,
                                                  "grade": "good", "usual": 20, "vs_usual": 4})
    assert rec.describe({"status": "cancelled", "reason": "pedalled"}).endswith("you pedalled during the recovery")


def test_csv_has_the_recovery() -> None:
    summary = {"program": "Manual", "recovery": {"stop_ts": 1_800_000_000, "series": [[1, 150], [2, 149]]}}
    lines = build_csv(summary, [[1_799_999_990, 1, 150, 60, 100, 9.5, 10, 1, 5, 5, 0]]).strip().splitlines()
    assert lines[-1].endswith(",recovery") and ",149," in lines[-1]
    assert len(lines[-1].split(",")) == len(lines[0].split(","))


# ---------------------------------------------------------------- in the integration

@pytest.fixture
def fast_recovery(monkeypatch):
    """The controller's wall clock, moved on by hand (`clock["now"] += 1`)."""
    clock = {"now": time.time()}
    monkeypatch.setattr(ctl.time, "time", lambda: clock["now"])
    return clock


async def _session(hass, c, ftms, clock, minutes=2, hr=165):
    await c.async_start()
    hass.states.async_set(ftms.hr_entity, str(hr))
    for _ in range(minutes * 60):
        clock["now"] += 1
        ftms.set("time", int(float(hass.states.get(ftms.ids["time"]).state)) + 1)
        ftms.set("cadence", 60)
        ftms.set("power", 120)
        await c._sample_tick()
    await hass.async_block_till_done()


async def _tick(hass, c, clock, n=1):
    for _ in range(n):
        clock["now"] += 1
        c._recovery_tick()
    await hass.async_block_till_done()


def _stop_pedalling(ftms):
    ftms.set("cadence", 0)
    ftms.set("power", 0)


@pytest.mark.parametrize("entry_options", ON)
async def test_recovery_after_stop(hass: HomeAssistant, setup, ble, fast_recovery) -> None:
    c, ftms = setup
    clock = fast_recovery
    await _session(hass, c, ftms, clock)
    await c.async_stop()  # still pedalling: wait for the pedals to stop
    assert c.recovery["phase"] == "waiting"
    sid = c.archive.sessions[-1]["id"]
    assert c.archive.summary(sid)["recovery_pending"]
    await _tick(hass, c, clock, 5)
    assert c.recovery["phase"] == "waiting", "getting off the elliptical"
    _stop_pedalling(ftms)
    await _tick(hass, c, clock)
    assert c.recovery["phase"] == "measuring"
    for _ in range(121):
        bpm = int(hass.states.get(ftms.hr_entity).state)
        hass.states.async_set(ftms.hr_entity, str(max(bpm - 1, 90) if _ % 2 else bpm))
        await _tick(hass, c, clock)
    assert c.recovery["phase"] == "done"
    assert c.recovery["hr_stop"] == 165 and c.recovery["hrr1"] == 30 and c.recovery["grade"] == "good"
    summary = c.archive.summary(sid)
    assert summary["recovery"]["hrr2"] == 58 and "recovery_pending" not in summary  # 114-120 s averaged
    assert c._disconnect_unsub is not None, "disconnects only after the recovery"


@pytest.mark.parametrize("entry_options", ON)
async def test_stopped_before_pressing_stop(hass: HomeAssistant, setup, ble, fast_recovery) -> None:
    """Off the elliptical first, Stop on the phone a few seconds later: count from the last stroke."""
    c, ftms = setup
    clock = fast_recovery
    await _session(hass, c, ftms, clock)
    _stop_pedalling(ftms)
    clock["now"] += 6
    await c.async_stop()
    assert c.recovery["phase"] == "measuring"
    assert c.recovery["since"] == pytest.approx(clock["now"] - 6 - 1 + 1, abs=1.5)


@pytest.mark.parametrize("entry_options", ON)
async def test_pedalling_on_cancels(hass: HomeAssistant, setup, ble, fast_recovery) -> None:
    c, ftms = setup
    clock = fast_recovery
    await _session(hass, c, ftms, clock)
    _stop_pedalling(ftms)
    await c.async_stop()
    await _tick(hass, c, clock, 10)
    ftms.set("cadence", 40)
    await _tick(hass, c, clock, 4)
    assert c.recovery["phase"] == "cancelled" and c.recovery["reason"] == "pedalled"
    assert c.archive.sessions[-1]["recovery"]["status"] == "cancelled"
    assert c.state == "finished", "pedalling during recovery doesn't start a session"


@pytest.mark.parametrize("entry_options", ON)
async def test_kept_pedalling(hass: HomeAssistant, setup, ble, fast_recovery) -> None:
    c, ftms = setup
    clock = fast_recovery
    await _session(hass, c, ftms, clock)
    await c.async_stop()
    for _ in range(rec.STOP_WAIT_SECONDS + 2):
        ftms.set("cadence", 55)  # fresh readings keep coming
        await _tick(hass, c, clock)
    assert c.recovery["phase"] == "cancelled" and c.recovery["reason"] == "kept_pedalling"


@pytest.mark.parametrize("entry_options", ON)
async def test_band_drops_out(hass: HomeAssistant, setup, ble, fast_recovery) -> None:
    c, ftms = setup
    clock = fast_recovery
    await _session(hass, c, ftms, clock)
    _stop_pedalling(ftms)
    await c.async_stop()
    hass.states.async_set(ftms.hr_entity, "unavailable")
    await _tick(hass, c, clock, rec.MAX_GAP_SECONDS + 2)
    assert c.recovery["reason"] == "no_heart_rate"


@pytest.mark.parametrize("entry_options", ON)
async def test_new_session_cancels_and_exports_wait(hass: HomeAssistant, setup, ble, fast_recovery) -> None:
    c, ftms = setup
    clock = fast_recovery
    await _session(hass, c, ftms, clock)
    _stop_pedalling(ftms)
    await c.async_stop()
    await c.async_start()
    assert c.recovery["reason"] == "new_session"
    assert "recovery_pending" not in c.archive.sessions[-1]


@pytest.mark.parametrize("entry_options", ON)
async def test_no_heart_rate_no_recovery(hass: HomeAssistant, setup, ble, fast_recovery) -> None:
    c, ftms = setup
    clock = fast_recovery
    await _session(hass, c, ftms, clock)
    hass.states.async_set(ftms.hr_entity, "unknown")
    await c.async_stop()
    assert c.recovery is None and c._rec is None
    assert "recovery_pending" not in c.archive.sessions[-1]


async def test_off_by_option(hass: HomeAssistant, setup, ble, fast_recovery) -> None:
    c, ftms = setup  # the fixture turns recovery off
    await _session(hass, c, ftms, fast_recovery)
    await c.async_stop()
    assert c._rec is None
