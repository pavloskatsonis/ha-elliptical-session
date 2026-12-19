"""Calories: from work, from heart rate, combined."""

from __future__ import annotations

import pytest

from homeassistant.core import HomeAssistant

from custom_components.elliptical_session.energy import estimate, keytel_kcal_per_min

ME = {"weight": 74, "age": 50, "sex": "male", "efficiency": 22}


def samples(seconds: int, power: float | None, hr: float | None, console_kcal: float = 0) -> list[list]:
    return [[1_800_000_000 + i, i, hr, 60, power, 10.0, i * 3, console_kcal * (i + 1) / seconds, 8, 8, 0]
            for i in range(seconds)]


def test_from_work() -> None:
    # 30 min at 150 W = 270 kJ of work; at 22 % that's 270 / 0.22 / 4.184 = 293 kcal
    est = estimate(samples(1800, 150, None), {"efficiency": 22})
    assert est["work_kj"] == 270 and est["kcal_work"] == 293
    assert est["kcal_hr"] is None and est["kcal"] == 293


def test_from_heart_rate() -> None:
    # Keytel, man, 74 kg, 50 y, 140 bpm: (-55.0969 + 88.326 + 14.711 + 10.085) / 4.184 = 13.86 kcal/min
    assert keytel_kcal_per_min(140, 74, 50, "male") == pytest.approx(13.86, abs=0.01)
    est = estimate(samples(1800, None, 140), ME)
    assert est["kcal_hr"] == 416 and est["kcal_work"] is None and est["kcal"] == 416


def test_combined_is_the_average() -> None:
    est = estimate(samples(1800, 150, 140, console_kcal=210), ME)
    assert (est["kcal_work"], est["kcal_hr"], est["kcal_console"]) == (293, 416, 210)
    assert est["kcal"] == round((293 + 416) / 2)


def test_heart_rate_gaps_and_too_little() -> None:
    s = samples(600, None, 140)
    for x in s[:200]:
        x[2] = None  # band not yet started: 2/3 coverage, scaled up
    assert estimate(s, ME)["kcal_hr"] == round(keytel_kcal_per_min(140, 74, 50, "male") * 10)
    for x in s[:400]:
        x[2] = None  # only 1/3 of the session: no heart-rate estimate
    assert estimate(s, ME)["kcal_hr"] is None


def test_nothing_known_falls_back_to_the_console() -> None:
    est = estimate(samples(300, None, None, console_kcal=40), {})
    assert est["kcal"] == 40 and est["kcal_work"] is None and est["kcal_hr"] is None


def test_women_and_low_heart_rate() -> None:
    assert keytel_kcal_per_min(140, 60, 40, "female") == pytest.approx(
        (-20.4022 + 0.4472 * 140 - 0.1263 * 60 + 0.074 * 40) / 4.184)
    assert keytel_kcal_per_min(40, 60, 20, "female") == 0, "never negative"


@pytest.mark.parametrize("entry_options", [{"weight": 74, "birth_year": 1976, "sex": "male"}])
async def test_energy_sensor_live(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    await c.async_start()
    hass.states.async_set(ftms.hr_entity, "140")
    for i in range(120):
        ftms.set("time", i + 1)
        ftms.set("power", 150)
        await c._sample_tick()
    c._notify()
    await hass.async_block_till_done()
    st = hass.states.get("sensor.elliptical_calories")
    assert st is not None and st.attributes["from_work"] == round(18 / 0.22 / 4.184)
    assert st.attributes["from_heart_rate"] is not None
    assert int(st.state) == round((st.attributes["from_work"] + st.attributes["from_heart_rate"]) / 2)
