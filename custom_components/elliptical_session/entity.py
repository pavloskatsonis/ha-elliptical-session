"""Base entity for Elliptical Session."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, VERSION
from .controller import SessionController


class EllipticalEntity(Entity):
    """Thin view on the controller; refreshes when it notifies."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, controller: SessionController, key: str) -> None:
        self.controller = controller
        self._attr_unique_id = f"{controller.entry.entry_id}-{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, controller.entry.entry_id)},
            name="Elliptical",
            manufacturer="Elliptical Session",
            model="Session control",
            sw_version=VERSION,
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.controller.async_add_listener(self.async_write_ha_state))
