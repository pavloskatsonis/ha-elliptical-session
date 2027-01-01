"""Config flow for Elliptical Session."""

from __future__ import annotations

import logging
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from pathlib import Path

from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import device_registry as dr, selector

from .nextcloud import NextcloudClient, NextcloudError
from .const import (
    CONF_EXPORT_DESTINATIONS,
    CONF_EXPORT_FORMATS,
    CONF_LOCAL_DIR,
    DEFAULT_LOCAL_DIR,
    EXPORT_DESTINATIONS,
    EXPORT_FORMATS,
    CONF_NC_CA_FILE,
    CONF_NC_FOLDER,
    CONF_NC_PASSWORD,
    CONF_NC_SKIP_HOSTNAME,
    CONF_NC_URL,
    CONF_NC_USER,
    DEFAULT_NC_FOLDER,
    CONF_AUTO_CONNECT,
    CONF_AUTO_START,
    CONF_RECOVERY,
    CONF_WEIGHT,
    CONF_BIRTH_YEAR,
    CONF_SEX,
    CONF_EFFICIENCY,
    CONF_WEEKLY_GOAL,
    CONF_WAIT_PEDAL,
    CONF_AUTO_PAUSE,
    CONF_DEVICE_ID,
    CONF_DISCONNECT_MINUTES,
    CONF_HR_ENTITY,
    CONF_BAND_ADDRESS,
    HUAMI_MANUFACTURER_ID,
    CONF_MAX_HR,
    DEFAULT_DISCONNECT_MINUTES,
    DEFAULT_MAX_HR,
    DOMAIN,
)


from .energy import DEFAULT_EFFICIENCY
from .insights import DEFAULT_WEEKLY_GOAL

_LOGGER = logging.getLogger(__name__)

_MAC = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")


def _band_choices(hass) -> list[dict[str, str]]:
    """Mi Band / Amazfit bands Home Assistant has heard recently."""
    try:
        from homeassistant.components import bluetooth  # noqa: PLC0415

        infos = bluetooth.async_discovered_service_info(hass, connectable=False)
    except Exception:  # noqa: BLE001
        return []
    return [
        {"value": i.address, "label": f"{i.name or 'Band'} ({i.address})"}
        for i in infos
        if HUAMI_MANUFACTURER_ID in i.manufacturer_data
    ]


def _settings_schema(defaults: dict[str, Any], bands: list[dict[str, str]] | None = None) -> dict:
    hr_default = defaults.get(CONF_HR_ENTITY)
    band_default = defaults.get(CONF_BAND_ADDRESS)
    bands = list(bands or [])
    if band_default and all(b["value"] != band_default for b in bands):
        bands.insert(0, {"value": band_default, "label": band_default})
    return {
        vol.Optional(
            CONF_BAND_ADDRESS, **({"description": {"suggested_value": band_default}} if band_default else {})
        ): selector.SelectSelector(
            selector.SelectSelectorConfig(options=bands, custom_value=True, mode=selector.SelectSelectorMode.DROPDOWN)
        ),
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
        vol.Required(CONF_WAIT_PEDAL, default=defaults.get(CONF_WAIT_PEDAL, True)): selector.BooleanSelector(),
        vol.Required(CONF_AUTO_PAUSE, default=defaults.get(CONF_AUTO_PAUSE, True)): selector.BooleanSelector(),
        vol.Required(CONF_RECOVERY, default=defaults.get(CONF_RECOVERY, True)): selector.BooleanSelector(),
        **{
            vol.Optional(key, **_suggest(defaults, key)): sel
            for key, sel in (
                (CONF_WEIGHT, selector.NumberSelector(selector.NumberSelectorConfig(
                    min=30, max=250, step=0.5, unit_of_measurement="kg", mode=selector.NumberSelectorMode.BOX))),
                (CONF_BIRTH_YEAR, selector.NumberSelector(selector.NumberSelectorConfig(
                    min=1920, max=2025, step=1, mode=selector.NumberSelectorMode.BOX))),
                (CONF_SEX, selector.SelectSelector(selector.SelectSelectorConfig(
                    options=["male", "female"], translation_key="sex", mode=selector.SelectSelectorMode.DROPDOWN))),
            )
        },
        vol.Required(CONF_EFFICIENCY, default=defaults.get(CONF_EFFICIENCY, DEFAULT_EFFICIENCY)): selector.NumberSelector(
            selector.NumberSelectorConfig(min=15, max=30, step=1, unit_of_measurement="%", mode=selector.NumberSelectorMode.BOX)
        ),
        vol.Required(CONF_WEEKLY_GOAL, default=defaults.get(CONF_WEEKLY_GOAL, DEFAULT_WEEKLY_GOAL)): selector.NumberSelector(
            selector.NumberSelectorConfig(min=0, max=1000, step=5, unit_of_measurement="min", mode=selector.NumberSelectorMode.BOX)
        ),
    }


def _suggest(defaults: dict[str, Any], key: str) -> dict:
    value = defaults.get(key)
    return {"description": {"suggested_value": value}} if value not in (None, "") else {}


def _clean(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    out[CONF_MAX_HR] = int(out[CONF_MAX_HR])
    for key, cast in ((CONF_WEIGHT, float), (CONF_BIRTH_YEAR, int), (CONF_EFFICIENCY, int), (CONF_WEEKLY_GOAL, int)):
        if out.get(key) in (None, ""):
            out.pop(key, None)
        else:
            out[key] = cast(out[key])
    if not out.get(CONF_SEX):
        out.pop(CONF_SEX, None)
    out[CONF_DISCONNECT_MINUTES] = int(out[CONF_DISCONNECT_MINUTES])
    if not out.get(CONF_HR_ENTITY):
        out.pop(CONF_HR_ENTITY, None)
    band = (out.get(CONF_BAND_ADDRESS) or "").strip().upper().replace("-", ":")
    if band:
        out[CONF_BAND_ADDRESS] = band
    else:
        out.pop(CONF_BAND_ADDRESS, None)
    return out


def _band_error(data: dict[str, Any]) -> dict[str, str]:
    band = data.get(CONF_BAND_ADDRESS)
    return {CONF_BAND_ADDRESS: "band_address"} if band and not _MAC.match(band) else {}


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
            errors = _band_error(data)
            if not errors:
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
                **_settings_schema(user_input or {}, _band_choices(self.hass)),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return EllipticalSessionOptionsFlow()


def _export_schema(o: dict[str, Any]) -> vol.Schema:
    dests = o.get(CONF_EXPORT_DESTINATIONS, ["nextcloud"] if o.get(CONF_NC_URL) else [])
    return vol.Schema(
        {
            vol.Optional(CONF_EXPORT_FORMATS, default=o.get(CONF_EXPORT_FORMATS, EXPORT_FORMATS)): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[{"value": "tcx", "label": "TCX (fitness apps)"}, {"value": "csv", "label": "CSV (spreadsheets)"}],
                    multiple=True,
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Optional(CONF_EXPORT_DESTINATIONS, default=dests): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[{"value": "local", "label": "Local folder"}, {"value": "nextcloud", "label": "Nextcloud"}],
                    multiple=True,
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Optional(CONF_LOCAL_DIR, default=o.get(CONF_LOCAL_DIR, DEFAULT_LOCAL_DIR)): selector.TextSelector(),
        }
    )


def _check_local_dir(path: str) -> bool:
    """Create the folder if needed and confirm we can write there (executor)."""
    import os  # noqa: PLC0415

    try:
        Path(path).mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    return os.access(path, os.W_OK)


NC_KEYS = (CONF_NC_URL, CONF_NC_USER, CONF_NC_PASSWORD, CONF_NC_FOLDER, CONF_NC_CA_FILE, CONF_NC_SKIP_HOSTNAME)


def _nextcloud_schema(o: dict[str, Any]) -> vol.Schema:
    def sv(key: str) -> dict:
        return {"description": {"suggested_value": o.get(key)}} if o.get(key) else {}

    return vol.Schema(
        {
            vol.Optional(CONF_NC_URL, **sv(CONF_NC_URL)): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.URL)
            ),
            vol.Optional(CONF_NC_USER, **sv(CONF_NC_USER)): selector.TextSelector(),
            # Left empty when editing = keep the stored app password
            vol.Optional(CONF_NC_PASSWORD): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
            vol.Optional(CONF_NC_FOLDER, default=o.get(CONF_NC_FOLDER, DEFAULT_NC_FOLDER)): selector.TextSelector(),
            vol.Optional(CONF_NC_CA_FILE, **sv(CONF_NC_CA_FILE)): selector.TextSelector(),
            vol.Optional(CONF_NC_SKIP_HOSTNAME, default=bool(o.get(CONF_NC_SKIP_HOSTNAME, False))): selector.BooleanSelector(),
        }
    )


class EllipticalSessionOptionsFlow(OptionsFlow):
    """Heart rate, connection behaviour and Nextcloud export."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        current = dict(self.config_entry.options)
        errors: dict[str, str] = {}
        if user_input is not None:
            nc = dict(user_input.pop("nextcloud", {}) or {})
            export = dict(user_input.pop("export", {}) or {})
            data = _clean(user_input)
            errors = _band_error(data)
            data[CONF_EXPORT_FORMATS] = [f for f in export.get(CONF_EXPORT_FORMATS, EXPORT_FORMATS) if f in EXPORT_FORMATS]
            data[CONF_EXPORT_DESTINATIONS] = [
                d for d in export.get(CONF_EXPORT_DESTINATIONS, []) if d in EXPORT_DESTINATIONS
            ]
            data[CONF_LOCAL_DIR] = (export.get(CONF_LOCAL_DIR) or DEFAULT_LOCAL_DIR).strip()
            nc = {k: (v.strip() if isinstance(v, str) else v) for k, v in nc.items()}
            if nc.get(CONF_NC_URL) and not nc.get(CONF_NC_PASSWORD):
                nc[CONF_NC_PASSWORD] = current.get(CONF_NC_PASSWORD, "")
            if not errors and nc.get(CONF_NC_URL):
                errors = await self._test_nextcloud(nc)
                data.update({k: nc.get(k) for k in NC_KEYS if nc.get(k) not in (None, "")})
                data[CONF_NC_SKIP_HOSTNAME] = bool(nc.get(CONF_NC_SKIP_HOSTNAME))
            dests = data[CONF_EXPORT_DESTINATIONS]
            if not errors and dests and not data[CONF_EXPORT_FORMATS]:
                errors = {"base": "no_formats"}
            if not errors and "nextcloud" in dests and not nc.get(CONF_NC_URL):
                errors = {"base": "nextcloud_missing"}
            if not errors and "local" in dests:
                local = data[CONF_LOCAL_DIR]
                if not local.startswith("/") or not await self.hass.async_add_executor_job(_check_local_dir, local):
                    errors = {"base": "local_dir"}
            if not errors:
                return self.async_create_entry(data=data)
            current = {**current, **data, **nc}

        schema = vol.Schema(
            {
                **_settings_schema(current, _band_choices(self.hass)),
                vol.Required("export"): section(_export_schema(current), {"collapsed": False}),
                vol.Required("nextcloud"): section(
                    _nextcloud_schema(current), {"collapsed": not current.get(CONF_NC_URL)}
                ),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            errors=errors,
            description_placeholders={"nc_url_example": "https://cloud.example.com"},
        )

    async def _test_nextcloud(self, nc: dict[str, Any]) -> dict[str, str]:
        url = nc.get(CONF_NC_URL, "")
        if not url.startswith(("https://", "http://")):
            return {"base": "invalid_url"}
        if not nc.get(CONF_NC_USER) or not nc.get(CONF_NC_PASSWORD):
            return {"base": "missing_login"}
        ca = nc.get(CONF_NC_CA_FILE)
        if ca:
            path = Path(ca if ca.startswith("/") else self.hass.config.path(ca))
            if not await self.hass.async_add_executor_job(path.is_file):
                return {"base": "ca_file"}
            nc[CONF_NC_CA_FILE] = str(path)
        client = NextcloudClient(
            self.hass, url, nc[CONF_NC_USER], nc[CONF_NC_PASSWORD],
            nc.get(CONF_NC_FOLDER) or DEFAULT_NC_FOLDER, nc.get(CONF_NC_CA_FILE), bool(nc.get(CONF_NC_SKIP_HOSTNAME)),
        )
        try:
            await client.async_test()
        except NextcloudError as err:
            _LOGGER.warning("Elliptical: Nextcloud test failed (%s): %s", err.reason, err)
            return {"base": err.reason}
        return {}
