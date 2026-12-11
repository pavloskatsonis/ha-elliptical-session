"""Config flow for Elliptical Session."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr, selector

from .const import (
    CONF_AUTO_CONNECT,
    CONF_AUTO_START,
    CONF_DEVICE_ID,
    CONF_DISCONNECT_MINUTES,
    CONF_HR_ENTITY,
    CONF_MAX_HR,
    DEFAULT_DISCONNECT_MINUTES,
    DEFAULT_MAX_HR,
    DOMAIN,
)


def _settings_schema(defaults: dict[str, Any]) -> dict:
    hr_default = defaults.get(CONF_HR_ENTITY)
    return {
        vol.Optional(
            CONF_HR_ENTITY, **({"description": {"suggested_value": hr_default}} if hr_default else {})
        ): selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor")),
        vol.Required(CONF_MAX_HR, default=defaults.get(CONF_MAX_HR, DEFAULT_MAX_HR)): selector.NumberSelector(
            selector.NumberSelectorConfig(min=100, max=230, step=1, unit_of_measurement="bpm", mode=selector.NumberSelectorMode.BOX)
        ),
        vol.Required(
            CONF_DISCONNECT_MINUTES, default=defaults.get(CONF_DISCONNECT_MINUTES, DEFAULT_DISCONNECT_MINUTES)
        ): selector.NumberSelector(
            selector.NumberSelectorConfig(min=1, max=60, step=1, unit_of_measurement="min", mode=selector.NumberSelectorMode.BOX)
        ),
        vol.Required(CONF_AUTO_CONNECT, default=defaults.get(CONF_AUTO_CONNECT, True)): selector.BooleanSelector(),
        vol.Required(CONF_AUTO_START, default=defaults.get(CONF_AUTO_START, True)): selector.BooleanSelector(),
    }


def _clean(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    out[CONF_MAX_HR] = int(out[CONF_MAX_HR])
    out[CONF_DISCONNECT_MINUTES] = int(out[CONF_DISCONNECT_MINUTES])
    if not out.get(CONF_HR_ENTITY):
        out.pop(CONF_HR_ENTITY, None)
    return out


class EllipticalSessionConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pick the FTMS elliptical and the heart-rate source."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_DEVICE_ID])
            self._abort_if_unique_id_configured()
            device = dr.async_get(self.hass).async_get(user_input[CONF_DEVICE_ID])
            title = (device.name_by_user or device.name) if device else "Elliptical"
            data = _clean(user_input)
            return self.async_create_entry(
                title=title or "Elliptical",
                data={CONF_DEVICE_ID: data.pop(CONF_DEVICE_ID)},
                options=data,
            )

        schema = vol.Schema(
            {
                vol.Required(CONF_DEVICE_ID): selector.DeviceSelector(
                    selector.DeviceSelectorConfig(integration="ftms")
                ),
                **_settings_schema({}),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return EllipticalSessionOptionsFlow()


class EllipticalSessionOptionsFlow(OptionsFlow):
    """Change max heart rate, heart-rate source and auto-disconnect."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=_clean(user_input))
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(_settings_schema(dict(self.config_entry.options))),
        )
