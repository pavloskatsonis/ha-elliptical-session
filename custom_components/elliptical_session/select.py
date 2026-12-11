"""Program selector."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EllipticalConfigEntry
from .const import PROGRAMS
from .entity import EllipticalEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: EllipticalConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([ProgramSelect(entry.runtime_data)])


class ProgramSelect(EllipticalEntity, SelectEntity):
    _attr_options = PROGRAMS
    _attr_icon = "mdi:chart-bar"

    def __init__(self, controller) -> None:
        super().__init__(controller, "program")

    @property
    def current_option(self) -> str:
        return self.controller.settings["program"]

    async def async_select_option(self, option: str) -> None:
        await self.controller.async_set_setting("program", option)
