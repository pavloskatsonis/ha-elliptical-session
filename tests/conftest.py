"""Fixtures: a simulated FTMS elliptical for the Elliptical Session integration."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.elliptical_session import controller as ctl
from custom_components.elliptical_session.const import (
    CONF_DEVICE_ID,
    CONF_DISCONNECT_MINUTES,
    CONF_HR_ENTITY,
    CONF_MAX_HR,
    DOMAIN,
    FTMS_KEYS,
)

PREFIX = "my_elliptical"
DOMAIN_OF = {
    "start": "button", "stop": "button", "pause": "button", "reset": "button",
    "connection": "switch", "set_resistance": "number",
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def fast_timings(monkeypatch):
    monkeypatch.setattr(ctl, "CONNECT_TIMEOUT", 0.5)
    monkeypatch.setattr(ctl, "WAKE_CONNECT_TIMEOUT", 0.5)
    monkeypatch.setattr(ctl, "RECONNECT_TIMEOUT", 2)
    monkeypatch.setattr(ctl, "STABLE_SECONDS", 0.03)
    monkeypatch.setattr(ctl, "ATTEMPT_GAP", 0.1)
    monkeypatch.setattr(ctl, "RETRY_KICK_AFTER", 0.1)
    monkeypatch.setattr(ctl, "POLL", 0.01)
    monkeypatch.setattr(ctl, "RESET_DELAY", 0)
    monkeypatch.setattr(ctl, "START_DELAY", 0)
    monkeypatch.setattr(ctl, "PEDAL_START_SECONDS", 0)


class FakeBluetooth:
    """Stands in for Home Assistant's Bluetooth manager for one address.

    `present` means the console is awake and advertising.
    """

    def __init__(self) -> None:
        self.present = True
        self.seen_cb = None
        self.gone_cb = None
        self.band_cb = None
        self.adverts: dict[str, SimpleNamespace] = {}  # other devices, e.g. a band

    def advertise(self, address: str, manufacturer_data: dict[int, bytes], age: float = 0) -> None:
        """Home Assistant's freshest broadcast from `address`, from whichever adapter."""
        self.adverts[address] = SimpleNamespace(
            time=time.monotonic() - age, manufacturer_data=manufacturer_data, address=address, name="Mi Smart Band 6"
        )
        if self.band_cb:
            self.band_cb(self.adverts[address], None)

    def last(self, address: str):
        if address in self.adverts:
            return self.adverts[address]
        return SimpleNamespace(time=time.monotonic(), manufacturer_data={}) if self.present else None

    def seen(self) -> None:
        self.present = True
        self.seen_cb(None, None)

    def gone(self) -> None:
        self.present = False
        self.gone_cb(None)


@pytest.fixture
def ble(hass, monkeypatch):
    fake = FakeBluetooth()
    hass.config.components.add("bluetooth")

    def register(h, cb, matcher, mode):
        if matcher["address"] == "AA:BB:CC:DD:EE:FF":
            fake.seen_cb = cb
        else:
            assert matcher["connectable"] is False and mode == "passive"
            fake.band_cb = cb
        return lambda: None

    def track(h, cb, address, connectable=True):
        fake.gone_cb = cb
        return lambda: None

    api = SimpleNamespace(
        async_address_present=lambda h, a, connectable=True: fake.present,
        async_last_service_info=lambda h, a, connectable=True: fake.last(a),
        async_register_callback=register,
        async_track_unavailable=track,
        BluetoothCallbackMatcher=lambda **kw: kw,
        BluetoothScanningMode=SimpleNamespace(ACTIVE="active", PASSIVE="passive"),
    )
    monkeypatch.setattr(ctl, "_bluetooth", lambda: api)
    return fake


class FakeElliptical:
    """Plays the FTMS integration: entity states plus the commands we send."""

    def __init__(self, hass: HomeAssistant, ids: dict[str, str]) -> None:
        self.hass = hass
        self.ids = ids
        self.calls: list[tuple[str, str, str, dict[str, Any]]] = []
        self.connected = False
        self.connectable = True
        self.drop_on_reset = 0  # this many reset commands drop the connection
        self.level = 4

    def set(self, name: str, value: Any) -> None:
        self.hass.states.async_set(self.ids[name], str(value))

    def go_offline(self) -> None:
        self.connected = False
        for name, eid in self.ids.items():
            if name == "connection":
                self.hass.states.async_set(eid, "off")
            else:
                self.hass.states.async_set(eid, STATE_UNAVAILABLE)

    def go_online(self) -> None:
        self.connected = True
        for name, eid in self.ids.items():
            if name == "connection":
                self.hass.states.async_set(eid, "on")
            elif DOMAIN_OF.get(name) == "button":
                self.hass.states.async_set(eid, "unknown")
            elif name in ("resistance", "set_resistance"):
                self.hass.states.async_set(eid, str(self.level))
            else:
                self.hass.states.async_set(eid, "0")

    async def handle(self, controller, domain: str, service: str, name: str, **data: Any) -> None:
        self.calls.append((domain, service, name, data))
        if (domain, service, name) == ("switch", "turn_on", "connection"):
            if self.connectable:
                self.go_online()
        elif (domain, service, name) == ("switch", "turn_off", "connection"):
            self.go_offline()
        elif (domain, service) == ("number", "set_value"):
            self.level = int(data["value"])
            self.set("resistance", self.level)
            self.set("set_resistance", self.level)
        elif (domain, service, name) == ("button", "press", "reset"):
            if self.drop_on_reset:
                self.drop_on_reset -= 1
                self.go_offline()
                return
            self.set("time", 0)

    def presses(self) -> list[str]:
        return [n for d, s, n, _ in self.calls if (d, s) == ("button", "press")]

    def levels_set(self) -> list[int]:
        return [int(x["value"]) for d, s, _, x in self.calls if (d, s) == ("number", "set_value")]


@pytest.fixture
async def ftms(hass: HomeAssistant):
    """Register a fake FTMS device with all the entities the integration looks for."""
    ftms_entry = MockConfigEntry(
        domain="ftms", title="My elliptical", unique_id="AA:BB", data={"address": "AA:BB:CC:DD:EE:FF"}
    )
    ftms_entry.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(
        config_entry_id=ftms_entry.entry_id,
        identifiers={("ftms", "AA:BB")},
        name="My elliptical",
    )
    reg = er.async_get(hass)
    ids: dict[str, str] = {}
    for name, key in FTMS_KEYS.items():
        if name == "step_rate":
            continue  # this console reports cadence, not step rate
        domain = DOMAIN_OF.get(name, "sensor")
        ent = reg.async_get_or_create(
            domain, "ftms", f"AA:BB:CC:DD:EE:FF-{key}",
            device_id=dev.id, config_entry=ftms_entry,
            suggested_object_id=f"{PREFIX}_{key}",
        )
        ids[name] = ent.entity_id
    hr = "sensor.band_heart_rate"
    hass.states.async_set(hr, "unknown")
    fake = FakeElliptical(hass, ids)
    ftms_entry.mock_state(hass, ConfigEntryState.LOADED)
    fake.go_offline()
    fake.device_id = dev.id
    fake.ftms_entry = ftms_entry
    fake.hr_entity = hr
    return fake


@pytest.fixture
def entry_options():
    return {}


@pytest.fixture
async def setup(hass: HomeAssistant, ftms, ble, entry_options, monkeypatch):
    """Set up Elliptical Session on the fake elliptical; returns (controller, fake)."""

    async def fake_service_call(self, domain, service, name, eid, data):
        return await ftms.handle(self, domain, service, name, **data)

    monkeypatch.setattr(ctl.SessionController, "_service_call", fake_service_call)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="My elliptical",
        unique_id=ftms.device_id,
        data={CONF_DEVICE_ID: ftms.device_id},
        # recovery off unless a test asks for it: it holds exports back for two minutes
        options={CONF_HR_ENTITY: ftms.hr_entity, CONF_MAX_HR: 185, CONF_DISCONNECT_MINUTES: 5,
                 "recovery": False, "wait_for_pedalling": False, "auto_pause": False, **entry_options},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry.runtime_data, ftms
