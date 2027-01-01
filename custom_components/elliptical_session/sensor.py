"""Sensors: session state, elapsed time and heart rate."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EllipticalConfigEntry
from .const import SESSION_STATES, VERSION
from .entity import EllipticalEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: EllipticalConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    c = entry.runtime_data
    async_add_entities([SessionSensor(c), ElapsedSensor(c), HeartRateSensor(c), EnergySensor(c)])


class SessionSensor(EllipticalEntity, SensorEntity):
    """State of the session; attributes carry everything the card needs."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = SESSION_STATES
    _unrecorded_attributes = frozenset({"levels", "entities", "card_version", "entry_id", "recovery"})

    def __init__(self, controller) -> None:
        super().__init__(controller, "session")

    @property
    def native_value(self) -> str:
        return self.controller.state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        c = self.controller
        return {
            "program": c.settings["program"],
            "levels": c.levels,
            "total_seconds": c.total_seconds,
            "offset": int(c.session["offset"]),
            "session_start": c.session["start_ts"],
            "session_end": c.session["end_ts"],
            "connected": c.connected,
            "connecting": c.connecting,
            "auto_connect": c.auto_connect,
            "auto_start": c.auto_start,
            "sessions": len(c.archive.sessions),
            "exports": c.export_destinations if c.export_formats else [],
            "export_status": c.export_status,
            "recovery": c.recovery,
            "auto_paused": bool(c.session.get("auto_paused")) and c.state == "paused",
            "weekly_goal": c.weekly_goal,
            "max_hr_hint": c.max_hr_hint,
            "entry_id": c.entry.entry_id,
            "card_version": VERSION,
            "entities": c.card_entities(),
        }


class ElapsedSensor(EllipticalEntity, SensorEntity):
    """Session clock in seconds (pauses excluded)."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_suggested_display_precision = 0

    def __init__(self, controller) -> None:
        super().__init__(controller, "elapsed")

    @property
    def native_value(self) -> int:
        return self.controller.elapsed


class HeartRateSensor(EllipticalEntity, SensorEntity):
    """Heart rate from the configured sensor (or the console), with zone and stats."""

    _attr_native_unit_of_measurement = "bpm"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:heart-pulse"
    _unrecorded_attributes = frozenset({"zone_bounds", "max_heart_rate", "zone_seconds"})

    def __init__(self, controller) -> None:
        super().__init__(controller, "heart_rate")

    @property
    def native_value(self) -> int | None:
        hr = self.controller.heart_rate
        return round(hr) if hr else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        from .controller import heart_rate_zone

        c = self.controller
        return {
            "zone": heart_rate_zone(c.heart_rate, c.max_hr),
            "zone_bounds": c.zone_bounds,
            "max_heart_rate": c.max_hr,
            "average": c.hr_average,
            "peak": c.hr_peak,
            "source": c.heart_rate_source,
            "zone_seconds": c.zone_seconds,
        }


class EnergySensor(EllipticalEntity, SensorEntity):
    """Calories of the session: the average of the work-based and heart-rate-based estimates."""

    _attr_native_unit_of_measurement = "kcal"
    _attr_icon = "mdi:fire"

    def __init__(self, controller) -> None:
        super().__init__(controller, "energy")

    @property
    def native_value(self) -> int | None:
        est = self.controller.energy
        return est["kcal"] if est else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        est = self.controller.energy or {}
        return {
            "from_work": est.get("kcal_work"),
            "from_heart_rate": est.get("kcal_hr"),
            "console": est.get("kcal_console"),
            "work_kj": est.get("work_kj"),
        }
