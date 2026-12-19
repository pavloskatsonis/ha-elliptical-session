"""Time in zones, weekly totals, trends, max heart rate check."""

from __future__ import annotations

from datetime import datetime

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.elliptical_session import insights
from custom_components.elliptical_session.const import DOMAIN


def samples(hrs: list[float | None], power: float | None = 150) -> list[list]:
    return [[1_800_000_000 + i, i, hr, 60, power, 10, i, i, 8, 8, 0] for i, hr in enumerate(hrs)]


def test_time_in_zones_and_efficiency() -> None:
    # max 200: 95 → Z0, 110 → Z1, 130 → Z2, 150 → Z3, 170 → Z4, 190 → Z5
    hrs = [95] * 10 + [110] * 20 + [130] * 60 + [150] * 300 + [170] * 30 + [190] * 5 + [None] * 7
    r = insights.session_insight(samples(hrs), 200)
    assert r["zones_s"] == [10, 20, 60, 300, 30, 5]
    assert r["ef"] == pytest.approx(150 / (sum(h for h in hrs if h) / 425), abs=0.001)


def test_no_efficiency_for_short_or_powerless() -> None:
    assert insights.session_insight(samples([140] * 100), 185)["ef"] is None
    assert insights.session_insight(samples([140] * 600, power=None), 185)["ef"] is None
    assert insights.session_insight(samples([None] * 600), 185)["zones_s"] is None


def test_activity_minutes() -> None:
    assert insights.activity_minutes({"zones_s": [60, 60, 600, 600, 120, 60]}) == 26  # 20 + 2 × 3
    assert insights.activity_minutes({"active_seconds": 1200}) == 20, "no heart rate: pedalling minutes"


def _session(when: datetime, **kw) -> dict:
    return {"id": str(when.timestamp()), "start": when.timestamp(), "active_seconds": 1800,
            "energy_kcal": 300, "zones_s": [0, 0, 900, 600, 300, 0], **kw}


def test_weekly(hass: HomeAssistant) -> None:
    dt_util.set_default_time_zone(dt_util.get_time_zone("Europe/Athens"))
    tz = dt_util.get_default_time_zone()
    now = datetime(2026, 12, 19, 10, 0, tzinfo=tz)  # a Saturday
    sessions = [
        _session(datetime(2026, 12, 14, 0, 30, tzinfo=tz), ef=1.0, recovery={"grade": "good", "hrr1": 24}),
        _session(datetime(2026, 12, 18, 19, 0, tzinfo=tz), ef=1.2, hr_max=180),
        _session(datetime(2026, 12, 13, 23, 30, tzinfo=tz), ef=0.9),  # Sunday: the week before
        _session(datetime(2026, 9, 1, 12, 0, tzinfo=tz)),  # too old
    ]
    weeks = insights.weekly(sessions, 4, now.timestamp())
    assert len(weeks) == 4 and [w["sessions"] for w in weeks] == [0, 0, 1, 2]
    this = weeks[-1]
    assert datetime.fromtimestamp(this["start"], tz).strftime("%a %d") == "Mon 14"
    assert this["minutes"] == 60 and this["kcal"] == 600
    assert this["activity"] == 2 * (15 + 10 + 2 * 5)
    assert this["zones_min"][2] == 30
    assert this["ef"] == 1.1 and this["hrr1"] == 24 and this["hr_max"] == 180
    assert weeks[0]["ef"] is None and weeks[0]["activity"] == 0


def test_max_hr_hint() -> None:
    def ses(peak):
        return {"hr_max": peak}
    assert insights.max_hr_hint([ses(180), ses(186), ses(170)], 185) is None, "1 bpm over is noise"
    assert insights.max_hr_hint([ses(188)], 185) is None, "once isn't enough"
    hint = insights.max_hr_hint([ses(188), ses(160), ses(191)], 185)
    assert hint == {"highest": 191, "sessions": 2, "of": 3, "setting": 185}


async def test_archived_session_has_insights_and_stats(hass: HomeAssistant, setup, ble, hass_ws_client) -> None:
    c, ftms = setup
    await c.async_start()
    hass.states.async_set(ftms.hr_entity, "150")
    for i in range(400):
        ftms.set("time", i + 1)
        ftms.set("power", 120)
        await c._sample_tick()
    assert c.zone_seconds[4] == 400  # 150 of 185 = 81 %: zone 4
    await c.async_stop()
    sm = c.archive.sessions[-1]
    assert sum(sm["zones_s"]) == 400 and sm["ef"] == pytest.approx(0.8)

    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": f"{DOMAIN}/stats", "weeks": 2})
    res = (await client.receive_json())["result"]
    assert res["goal"] == 150 and len(res["weeks"]) == 2
    assert res["weeks"][-1]["sessions"] == 1


async def test_backfill_old_sessions(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    await c.async_start()
    hass.states.async_set(ftms.hr_entity, "130")
    for i in range(120):
        ftms.set("time", i + 1)
        await c._sample_tick()
    await c.async_stop()
    sm = c.archive.sessions[-1]
    del sm["zones_s"], sm["ef"]  # as if recorded by 1.7
    await c._backfill_insights()
    assert sum(sm["zones_s"]) == 120
