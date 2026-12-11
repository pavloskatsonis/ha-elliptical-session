"""Session settings as number entities."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.number import NumberEntity, NumberEntityDescription, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EllipticalConfigEntry
from .const import MAX_LEVEL
from .entity import EllipticalEntity


@dataclass(frozen=True, kw_only=True)
class SettingDescription(NumberEntityDescription):
    setting: str


DESCRIPTIONS = (
    SettingDescription(
        key="duration", setting="duration", native_min_value=0, native_max_value=120, native_step=5,
        native_unit_of_measurement=UnitOfTime.MINUTES, icon="mdi:timer-outline",
    ),
    SettingDescription(
        key="level_min", setting="level_min", native_min_value=1, native_max_value=MAX_LEVEL, native_step=1,
        icon="mdi:arrow-collapse-down",
    ),
    SettingDescription(
        key="level_max", setting="level_max", native_min_value=1, native_max_value=MAX_LEVEL, native_step=1,
        icon="mdi:arrow-collapse-up",
    ),
    SettingDescription(
        key="hr_target", setting="hr_target", native_min_value=80, native_max_value=200, native_step=1,
        native_unit_of_measurement="bpm", icon="mdi:heart-cog",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: EllipticalConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities(SettingNumber(entry.runtime_data, d) for d in DESCRIPTIONS)


class SettingNumber(EllipticalEntity, NumberEntity):
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG
    entity_description: SettingDescription

    def __init__(self, controller, description: SettingDescription) -> None:
        super().__init__(controller, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float:
        return self.controller.settings[self.entity_description.setting]

    async def async_set_native_value(self, value: float) -> None:
        await self.controller.async_set_setting(self.entity_description.setting, int(value))
