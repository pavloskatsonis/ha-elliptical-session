"""Elliptical Session: programs, heart-rate zones and a dashboard card for FTMS ellipticals."""

from __future__ import annotations

from pathlib import Path

import voluptuous as vol

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, FRONTEND_URL, PLATFORMS, VERSION
from . import websocket
from .controller import SessionController

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type EllipticalConfigEntry = ConfigEntry[SessionController]

_ENTRY_SCHEMA = {vol.Optional("entry_id"): cv.string}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the dashboard card and register services."""
    card = Path(__file__).parent / "frontend" / "elliptical-card.js"
    await hass.http.async_register_static_paths(
        [StaticPathConfig(FRONTEND_URL, str(card), True)]
    )
    # Versioned URL so browsers pick up a new card after an update.
    add_extra_js_url(hass, f"{FRONTEND_URL}?v={VERSION}")

    def _controller(call: ServiceCall) -> SessionController:
        entries = [
            e for e in [e for e in hass.config_entries.async_entries(DOMAIN) if e.state is ConfigEntryState.LOADED]
            if not call.data.get("entry_id") or e.entry_id == call.data["entry_id"]
        ]
        if not entries:
            raise ServiceValidationError("No elliptical session is set up")
        return entries[0].runtime_data

    async def start(call: ServiceCall) -> None:
        await _controller(call).async_start()

    async def pause(call: ServiceCall) -> None:
        await _controller(call).async_pause()

    async def stop(call: ServiceCall) -> None:
        await _controller(call).async_stop()

    async def connect(call: ServiceCall) -> None:
        await _controller(call).async_connect()

    async def adjust_level(call: ServiceCall) -> None:
        await _controller(call).async_adjust_level(call.data["delta"])

    websocket.async_register(hass)
    hass.services.async_register(DOMAIN, "start", start, vol.Schema(_ENTRY_SCHEMA))
    hass.services.async_register(DOMAIN, "pause", pause, vol.Schema(_ENTRY_SCHEMA))
    hass.services.async_register(DOMAIN, "stop", stop, vol.Schema(_ENTRY_SCHEMA))
    hass.services.async_register(DOMAIN, "connect", connect, vol.Schema(_ENTRY_SCHEMA))
    hass.services.async_register(
        DOMAIN,
        "adjust_level",
        adjust_level,
        vol.Schema({**_ENTRY_SCHEMA, vol.Required("delta"): vol.All(vol.Coerce(int), vol.Range(-10, 10))}),
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: EllipticalConfigEntry) -> bool:
    controller = SessionController(hass, entry)
    await controller.async_setup()
    entry.runtime_data = controller
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    controller._notify()  # all entities exist now: publish their ids to the card
    entry.async_on_unload(entry.add_update_listener(_options_updated))
    return True


async def _options_updated(hass: HomeAssistant, entry: EllipticalConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: EllipticalConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        await entry.runtime_data.async_unload()
    return ok
