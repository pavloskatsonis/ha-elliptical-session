"""Start / Pause / Stop buttons."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EllipticalConfigEntry
from .entity import EllipticalEntity

ICONS = {"start": "mdi:play", "pause": "mdi:pause", "stop": "mdi:stop"}


async def async_setup_entry(
    hass: HomeAssistant, entry: EllipticalConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities(SessionButton(entry.runtime_data, key) for key in ICONS)


class SessionButton(EllipticalEntity, ButtonEntity):
    def __init__(self, controller, key: str) -> None:
        super().__init__(controller, key)
        self._key = key
        self._attr_icon = ICONS[key]

    async def async_press(self) -> None:
        c = self.controller
        if self._key == "start":
            await c.async_start()
        elif self._key == "pause":
            await c.async_pause()
        else:
            await c.async_stop()
