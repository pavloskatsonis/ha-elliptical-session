"""Heart rate straight from a Mi Band's broadcasts."""

from __future__ import annotations

import pytest

from homeassistant.core import HomeAssistant

from custom_components.elliptical_session.const import CONF_BAND_ADDRESS, DOMAIN
from custom_components.elliptical_session.controller import band_heart_rate

BAND = "DB:D6:2E:A0:F2:1B"


def huami(hr: int) -> dict[int, bytes]:
    return {0x0157: bytes([0x02, 0x00, 0xFF, hr, 0x10, 0x20])}


def test_parse() -> None:
    assert band_heart_rate(huami(124)) == 124
    assert band_heart_rate(huami(0)) is None, "no reading (no workout on the band)"
    assert band_heart_rate(huami(0xFF)) is None
    assert band_heart_rate({0x0157: b"\x01\x02"}) is None
    assert band_heart_rate({0x004C: b"\x01\x02\x03\x04"}) is None


@pytest.mark.parametrize("entry_options", [{CONF_BAND_ADDRESS: BAND}])
async def test_band_heart_rate(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    hr = "sensor.elliptical_heart_rate"
    assert c.heart_rate is None
    ble.advertise(BAND, huami(131))
    await hass.async_block_till_done()
    assert c.heart_rate == 131 and c.heart_rate_source == "band"
    assert hass.states.get(hr).state == "131"
    assert hass.states.get(hr).attributes["zone"] == 3


@pytest.mark.parametrize("entry_options", [{CONF_BAND_ADDRESS: BAND}])
async def test_band_beats_the_sensor_and_falls_back(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    hass.states.async_set(ftms.hr_entity, "100")
    ble.advertise(BAND, huami(140))
    await hass.async_block_till_done()
    assert c.heart_rate == 140
    ble.advertise(BAND, huami(0))  # workout on the band ended
    await hass.async_block_till_done()
    assert c.heart_rate == 100 and c.heart_rate_source == "external"


@pytest.mark.parametrize("entry_options", [{CONF_BAND_ADDRESS: BAND}])
async def test_silent_band_times_out(hass: HomeAssistant, setup, ble) -> None:
    c, ftms = setup
    ble.advertise(BAND, huami(120), age=5)  # heard 5 s ago (maybe by the other adapter)
    await hass.async_block_till_done()
    assert c.heart_rate == 120, "a few seconds of silence is fine"
    ble.adverts[BAND].time -= 30  # nothing for over 20 s
    c._band_update()
    assert c.heart_rate is None


@pytest.mark.parametrize("entry_options", [{CONF_BAND_ADDRESS: BAND}])
async def test_unchanged_broadcasts_keep_it_alive(hass: HomeAssistant, setup, ble) -> None:
    """Home Assistant doesn't call back for identical broadcasts; the 1 s check covers it."""
    c, ftms = setup
    ble.advertise(BAND, huami(118))
    await hass.async_block_till_done()
    ble.band_cb = None  # identical broadcasts: no callbacks, only a fresher time
    ble.adverts[BAND].time -= 15  # pretend the callback came 15 s ago...
    c._band_update()
    assert c.heart_rate == 118, "...the reading is still within the 20 s limit"


async def test_options_flow_band_address(hass: HomeAssistant, setup, ble) -> None:
    c, _ = setup
    result = await hass.config_entries.options.async_init(c.entry.entry_id)
    base = {"max_hr": 185, "disconnect_minutes": 5, "auto_connect": True, "auto_start": True,
            "export": {"export_formats": ["tcx"], "export_destinations": []}, "nextcloud": {}}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**base, CONF_BAND_ADDRESS: "not a mac"}
    )
    assert result["errors"] == {CONF_BAND_ADDRESS: "band_address"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**base, CONF_BAND_ADDRESS: "db-d6-2e-a0-f2-1b"}
    )
    assert result["type"] == "create_entry"
    assert c.entry.options[CONF_BAND_ADDRESS] == BAND
