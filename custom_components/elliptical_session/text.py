"""Custom program profile."""

from __future__ import annotations

from homeassistant.components.text import TextEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EllipticalConfigEntry
from .entity import EllipticalEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: EllipticalConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([CustomProfile(entry.runtime_data)])


class CustomProfile(EllipticalEntity, TextEntity):
    """Absolute levels (1-32), comma separated; the card lets you draw it."""

    _attr_native_max = 255
    _attr_pattern = r"^[0-9 ,.]*$"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:chart-bar-stacked"

    def __init__(self, controller) -> None:
        super().__init__(controller, "custom_profile")

    @property
    def native_value(self) -> str:
        return self.controller.settings["custom_profile"]

    async def async_set_value(self, value: str) -> None:
        await self.controller.async_set_setting("custom_profile", value)
