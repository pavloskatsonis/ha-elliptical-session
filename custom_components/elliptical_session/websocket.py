"""Websocket commands for the card's session history."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN


@callback
def async_register(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_sessions)
    websocket_api.async_register_command(hass, ws_session)
    websocket_api.async_register_command(hass, ws_stats)


def _controller(hass: HomeAssistant, entry_id: str | None):
    for entry in [e for e in hass.config_entries.async_entries(DOMAIN) if e.state is ConfigEntryState.LOADED]:
        if not entry_id or entry.entry_id == entry_id:
            return entry.runtime_data
    return None


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/sessions", vol.Optional("entry_id"): str, vol.Optional("limit", default=50): int}
)
@callback
def ws_sessions(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Summaries of stored sessions, newest first."""
    c = _controller(hass, msg.get("entry_id"))
    if c is None:
        connection.send_error(msg["id"], "not_found", "Elliptical Session isn't set up")
        return
    sessions = list(reversed(c.archive.sessions))[: max(1, msg["limit"])]
    connection.send_result(msg["id"], {"sessions": sessions, "total": len(c.archive.sessions)})


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/session", vol.Required("session_id"): str, vol.Optional("entry_id"): str}
)
@websocket_api.async_response
async def ws_session(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """One stored session: summary and its per-second samples."""
    c = _controller(hass, msg.get("entry_id"))
    summary = c.archive.summary(msg["session_id"]) if c else None
    if summary is None:
        connection.send_error(msg["id"], "not_found", "Session not found")
        return
    samples = await c.archive.async_samples(msg["session_id"])
    connection.send_result(msg["id"], {"summary": summary, "samples": samples})


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/stats", vol.Optional("entry_id"): str, vol.Optional("weeks", default=12): int}
)
@callback
def ws_stats(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Weekly totals and trends, oldest week first."""
    c = _controller(hass, msg.get("entry_id"))
    if c is None:
        connection.send_error(msg["id"], "not_found", "Elliptical Session isn't set up")
        return
    connection.send_result(msg["id"], c.stats(max(1, min(msg["weeks"], 104))))
