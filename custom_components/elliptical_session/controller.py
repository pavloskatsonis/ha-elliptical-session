"""Session logic for the Elliptical Session integration."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store

from .const import (
    CONF_AUTO_CONNECT,
    CONF_AUTO_START,
    CONF_DEVICE_ID,
    CONF_DISCONNECT_MINUTES,
    CONF_HR_ENTITY,
    CONF_MAX_HR,
    DEFAULT_DISCONNECT_MINUTES,
    DEFAULT_MAX_HR,
    DEFAULT_SETTINGS,
    DOMAIN,
    FTMS_KEYS,
    HR_ADJUST_INTERVAL,
    HR_DEADBAND,
    HR_STATS_INTERVAL,
    HR_WARMUP_SECONDS,
    MAX_LEVEL,
    OPEN_ENDED_PROGRAMS,
    PEDAL_START_COOLDOWN,
    PEDAL_START_SECONDS,
    PROGRAM_CUSTOM,
    PROGRAM_HEART_RATE,
    PROGRAM_MANUAL,
    PROGRAM_SHAPES,
    PROGRAMS,
    STATE_FINISHED,
    STATE_IDLE,
    STATE_PAUSED,
    STATE_RUNNING,
    ZONE_FRACTIONS,
)

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
NOTIFICATION_ID = f"{DOMAIN}_connect_failed"

# Timings (overridable in tests)
CONNECT_WAIT = 15.0
RELOAD_WAIT = 30.0
POLL = 0.5
RESET_DELAY = 1.0
START_DELAY = 2.0


def _bluetooth():
    """Home Assistant's Bluetooth API, imported only when Bluetooth is running."""
    from homeassistant.components import bluetooth  # noqa: PLC0415

    return bluetooth


def _clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, value))


def parse_profile(text: str | None) -> list[int]:
    """Parse '4,6,8' into levels, ignoring junk."""
    out: list[int] = []
    for part in (text or "").split(","):
        try:
            out.append(_clamp(round(float(part.strip())), 1, MAX_LEVEL))
        except ValueError:
            continue
    return out


def program_levels(settings: dict[str, Any]) -> list[int]:
    """Resistance level per segment for the selected program."""
    program = settings["program"]
    if program == PROGRAM_CUSTOM:
        return parse_profile(settings["custom_profile"])
    shape = PROGRAM_SHAPES.get(program)
    if not shape:
        return []
    a, b = int(settings["level_min"]), int(settings["level_max"])
    lo, hi = min(a, b), max(a, b)
    return [int(round(lo + (s - 1) * (hi - lo) / 9 + 1e-9)) for s in shape]


def heart_rate_zone(bpm: float | None, max_hr: float) -> int | None:
    """Zone 0-5 by % of max HR (0: <50 %, 1: 50-60 %, ... 5: 90 % and up)."""
    if bpm is None or bpm <= 0 or max_hr <= 0:
        return None
    pct = bpm / max_hr
    zone = 0
    for i, frac in enumerate(ZONE_FRACTIONS[1:6], start=1):
        if pct >= frac - 1e-9:
            zone = i
    return zone


class SessionController:
    """Owns settings, session state and the program logic for one elliptical."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self.settings: dict[str, Any] = dict(DEFAULT_SETTINGS)
        self.session: dict[str, Any] = self._blank_session()
        self.ftms: dict[str, str] = {}
        self.ftms_entry_id: str | None = None
        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[Callable[[], None]] = []
        self._disconnect_unsub: Callable[[], None] | None = None
        self._lock = asyncio.Lock()
        self._busy = False
        self.connecting = False
        self.address: str | None = None
        self._asleep: bool | None = None  # None = unknown (no Bluetooth info)
        self._pedal_since: float | None = None

    # ------------------------------------------------------------ setup
    @staticmethod
    def _blank_session() -> dict[str, Any]:
        return {
            "state": STATE_IDLE,
            "base": 0,
            "mark": 0,
            "offset": 0,
            "applied": 0,
            "start_ts": None,
            "end_ts": None,
            "hr_sum": 0,
            "hr_n": 0,
            "hr_peak": 0,
        }

    @property
    def options(self) -> dict[str, Any]:
        return {**self.entry.data, **self.entry.options}

    @property
    def max_hr(self) -> int:
        return int(self.options.get(CONF_MAX_HR, DEFAULT_MAX_HR))

    @property
    def hr_entity(self) -> str | None:
        return self.options.get(CONF_HR_ENTITY) or None

    @property
    def disconnect_minutes(self) -> float:
        return float(self.options.get(CONF_DISCONNECT_MINUTES, DEFAULT_DISCONNECT_MINUTES))

    @property
    def auto_connect(self) -> bool:
        return bool(self.options.get(CONF_AUTO_CONNECT, True))

    @property
    def auto_start(self) -> bool:
        return bool(self.options.get(CONF_AUTO_START, True))

    async def async_setup(self) -> None:
        stored = await self._store.async_load() or {}
        self.settings.update({k: v for k, v in (stored.get("settings") or {}).items() if k in DEFAULT_SETTINGS})
        if self.settings["program"] not in PROGRAMS:
            self.settings["program"] = DEFAULT_SETTINGS["program"]
        self.session.update(stored.get("session") or {})

        self._resolve_ftms()
        self._unsubs.append(
            self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_updated)
        )
        self._track_states()
        self._unsubs.append(
            async_track_time_interval(self.hass, self._hr_stats_tick, timedelta(seconds=HR_STATS_INTERVAL))
        )
        self._unsubs.append(
            async_track_time_interval(self.hass, self._hr_program_tick, timedelta(seconds=HR_ADJUST_INTERVAL))
        )
        self._watch_bluetooth()
        # After a restart: if we're not in a session but still connected, let go later.
        if not self.active and self._is_on("connection"):
            self._schedule_disconnect()

    async def async_unload(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._cancel_disconnect()
        await self._store.async_save(self._data_to_store())

    def _resolve_ftms(self) -> None:
        reg = er.async_get(self.hass)
        device_id = self.options.get(CONF_DEVICE_ID)
        found: dict[str, str] = {}
        for ent in er.async_entries_for_device(reg, device_id, include_disabled_entities=True):
            if ent.platform != "ftms" or not ent.unique_id:
                continue
            for name, key in FTMS_KEYS.items():
                if ent.unique_id.endswith(f"-{key}"):
                    found[name] = ent.entity_id
        self.ftms = found
        device = dr.async_get(self.hass).async_get(device_id) if device_id else None
        self.ftms_entry_id = None
        if device:
            for entry_id in device.config_entries:
                cfg = self.hass.config_entries.async_get_entry(entry_id)
                if cfg and cfg.domain == "ftms":
                    self.ftms_entry_id = entry_id
                    self.address = cfg.data.get("address") or self.address
            if not self.address:
                for kind, value in device.connections:
                    if kind == dr.CONNECTION_BLUETOOTH:
                        self.address = value.upper()
        missing = [k for k in ("time", "resistance", "set_resistance", "start", "stop", "pause", "reset") if k not in found]
        if missing:
            _LOGGER.warning("Elliptical: FTMS entities not found for %s (enable them in the FTMS integration)", missing)

    @callback
    def _registry_updated(self, event: Event) -> None:
        if event.data.get("action") in ("create", "update", "remove"):
            before = dict(self.ftms)
            self._resolve_ftms()
            if before != self.ftms:
                self._track_states()
            self._notify()  # entity ids for the card may have changed

    def _track_states(self) -> None:
        if getattr(self, "_state_unsub", None):
            self._state_unsub()
        watched = [eid for eid in self.ftms.values()]
        if self.hr_entity:
            watched.append(self.hr_entity)
        self._state_unsub = async_track_state_change_event(self.hass, watched, self._state_changed)
        self._unsubs.append(lambda: self._state_unsub())

    # ------------------------------------------------------------ listeners
    @callback
    def async_add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb)

    @callback
    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()

    def _save(self) -> None:
        self._store.async_delay_save(self._data_to_store, 2)

    def _data_to_store(self) -> dict[str, Any]:
        return {"settings": self.settings, "session": self.session}

    # ------------------------------------------------------------ state helpers
    def _state(self, name: str):
        eid = self.ftms.get(name)
        return self.hass.states.get(eid) if eid else None

    def _available(self, name: str) -> bool:
        st = self._state(name)
        return st is not None and st.state != STATE_UNAVAILABLE

    def _num(self, name: str) -> float | None:
        st = self._state(name)
        if st is None or st.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        try:
            return float(st.state)
        except ValueError:
            return None

    def _is_on(self, name: str) -> bool:
        st = self._state(name)
        return st is not None and st.state == STATE_ON

    @property
    def state(self) -> str:
        return self.session["state"]

    @property
    def active(self) -> bool:
        return self.state in (STATE_RUNNING, STATE_PAUSED)

    @property
    def connected(self) -> bool:
        return self._is_on("connection") and self._available("resistance")

    @property
    def console_time(self) -> int:
        return int(self._num("time") or 0)

    @property
    def elapsed(self) -> int:
        if self.state == STATE_IDLE:
            return 0
        now_s = self.session["mark"] if self.state in (STATE_PAUSED, STATE_FINISHED) else self.console_time
        return max(int(now_s) - int(self.session["base"]), 0)

    @property
    def levels(self) -> list[int]:
        return program_levels(self.settings)

    @property
    def total_seconds(self) -> int:
        d = int(self.settings["duration"])
        if d <= 0:
            d = 0 if self.settings["program"] in OPEN_ENDED_PROGRAMS else 30
        return d * 60

    def segment(self) -> int:
        levels, total = self.levels, self.total_seconds
        if not levels or not total or self.state == STATE_IDLE:
            return -1
        return min(int(self.elapsed * len(levels) / total), len(levels) - 1)

    @property
    def heart_rate(self) -> float | None:
        if self.hr_entity:
            st = self.hass.states.get(self.hr_entity)
            try:
                v = float(st.state) if st else 0
            except ValueError:
                v = 0
            if v > 0:
                return v
        v = self._num("console_hr")
        return v if v and v > 0 else None

    @property
    def heart_rate_source(self) -> str:
        if self.hr_entity:
            st = self.hass.states.get(self.hr_entity)
            try:
                if st and float(st.state) > 0:
                    return "external"
            except ValueError:
                pass
        v = self._num("console_hr")
        return "console" if v and v > 0 else "none"

    @property
    def zone_bounds(self) -> list[int]:
        return [round(f * self.max_hr) for f in ZONE_FRACTIONS]

    @property
    def hr_average(self) -> int | None:
        n = self.session["hr_n"]
        return round(self.session["hr_sum"] / n) if n else None

    @property
    def hr_peak(self) -> int | None:
        return self.session["hr_peak"] or None

    # ------------------------------------------------------------ settings
    async def async_set_setting(self, key: str, value: Any) -> None:
        if key == "program" and value not in PROGRAMS:
            raise HomeAssistantError(f"Unknown program {value}")
        self.settings[key] = value
        self._save()
        self._notify()

    async def async_adjust_level(self, delta: int) -> None:
        """−/+ : shifts the whole curve during a program, else sets the level."""
        if self.active and self.levels and self.settings["program"] not in OPEN_ENDED_PROGRAMS:
            self.session["offset"] = _clamp(int(self.session["offset"]) + int(delta), -16, 16)
            self._save()
            self._notify()
            await self._run_program()
            return
        cur = self._num("resistance")
        if cur is None:
            cur = self._num("set_resistance") or 1
        await self._set_resistance(_clamp(round(cur + delta), 1, MAX_LEVEL))

    # ------------------------------------------------------------ actions on the machine
    async def _call(self, domain: str, service: str, name: str, **data: Any) -> None:
        eid = self.ftms.get(name)
        if not eid:
            raise HomeAssistantError(f"Elliptical entity '{name}' not found")
        await self.hass.services.async_call(domain, service, {"entity_id": eid, **data}, blocking=True)

    async def _press(self, name: str) -> None:
        await self._call("button", "press", name)

    async def _set_resistance(self, level: int) -> None:
        await self._call("number", "set_value", "set_resistance", value=level)

    async def _wait_until(self, check: Callable[[], bool], timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if check():
                return True
            await asyncio.sleep(POLL)
        return check()

    async def _ensure_connected(self) -> bool:
        if self._available("start"):
            return True
        if "connection" in self.ftms:
            try:
                await self._call("switch", "turn_on", "connection")
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Elliptical: connection switch failed", exc_info=True)
            if await self._wait_until(lambda: self._available("start"), CONNECT_WAIT):
                return True
        # The FTMS integration may be waiting to retry (machine was off when HA
        # started). Reloading it forces a fresh connect.
        if self.ftms_entry_id:
            try:
                await self.hass.config_entries.async_reload(self.ftms_entry_id)
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Elliptical: FTMS reload failed", exc_info=True)
            self._resolve_ftms()
            if not self._available("start") and "connection" in self.ftms:
                try:
                    await self._call("switch", "turn_on", "connection")
                except Exception:  # noqa: BLE001
                    pass
            return await self._wait_until(lambda: self._available("start"), RELOAD_WAIT)
        return False

    # ------------------------------------------------------------ session control
    async def async_start(self) -> None:
        if self._busy or self.state == STATE_RUNNING:
            return
        self._busy = True
        try:
            if self.state == STATE_PAUSED:
                await self._press("start")
                self.session["base"] += max(self.console_time - int(self.session["mark"]), 0)
                self.session["state"] = STATE_RUNNING
                self._save()
                self._notify()
                await self._run_program()
                return

            self._cancel_disconnect()
            self.connecting = True
            self._notify()
            try:
                ok = await self._ensure_connected()
            finally:
                self.connecting = False
                self._notify()
            if not ok:
                persistent_notification.async_create(
                    self.hass,
                    "Couldn't connect to the elliptical. Wake the console (press a key or "
                    "pedal a few strokes), check that the iConsole+ app isn't connected, "
                    "then press Start again.",
                    title="Elliptical",
                    notification_id=NOTIFICATION_ID,
                )
                if not self.active:
                    self._schedule_disconnect()
                raise HomeAssistantError("Couldn't connect to the elliptical")
            persistent_notification.async_dismiss(self.hass, NOTIFICATION_ID)

            await self._press("reset")
            await asyncio.sleep(RESET_DELAY)
            await self._press("start")
            await asyncio.sleep(START_DELAY)

            self.session.update(
                self._blank_session()
                | {
                    "state": STATE_RUNNING,
                    "base": self.console_time,
                    "start_ts": time.time(),
                }
            )
            if self.settings["program"] in OPEN_ENDED_PROGRAMS:
                level = _clamp(int(min(self.settings["level_min"], self.settings["level_max"])), 1, MAX_LEVEL)
                await self._set_resistance(level)
                self.session["applied"] = level
            self._save()
            self._notify()
            await self._run_program()
        finally:
            self._busy = False

    async def async_pause(self) -> None:
        if self.state != STATE_RUNNING:
            return
        self.session["mark"] = self.console_time
        await self._press("pause")
        self.session["state"] = STATE_PAUSED
        self._save()
        self._notify()

    async def async_stop(self, completed: bool = False) -> None:
        if not self.active:
            return
        if self.state == STATE_RUNNING:
            self.session["mark"] = self.console_time
        try:
            await self._press("stop")
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Elliptical: stop command failed", exc_info=True)
        self.session["state"] = STATE_FINISHED
        self.session["end_ts"] = time.time()
        self._save()
        self._notify()
        self._log_session(completed)
        self._schedule_disconnect()

    def _log_session(self, completed: bool) -> None:
        s = self.elapsed
        dist = (self._num("distance") or 0) / 1000
        kcal = int(self._num("energy") or 0)
        msg = (
            f"{'completed' if completed else 'stopped'} {self.settings['program']} – "
            f"{s // 60}:{s % 60:02d}, {dist:.2f} km, {kcal} kcal"
        )
        if self.hr_average:
            msg += f", HR avg {self.hr_average} / max {self.hr_peak} bpm"
        data = {"name": "Elliptical", "message": msg, "domain": DOMAIN}
        session_eid = self.card_entities().get("session")
        if session_eid:
            data["entity_id"] = session_eid
        self.hass.bus.async_fire("logbook_entry", data)

    # ------------------------------------------------------------ wake detection
    def _watch_bluetooth(self) -> None:
        """Notice when the console wakes up (starts advertising again)."""
        if not self.address or "bluetooth" not in self.hass.config.components:
            return
        try:
            bluetooth = _bluetooth()
            self._asleep = not bluetooth.async_address_present(self.hass, self.address, connectable=True)
            self._unsubs.append(
                bluetooth.async_register_callback(
                    self.hass,
                    self._ble_seen,
                    bluetooth.BluetoothCallbackMatcher(address=self.address, connectable=True),
                    bluetooth.BluetoothScanningMode.ACTIVE,
                )
            )
            self._unsubs.append(
                bluetooth.async_track_unavailable(self.hass, self._ble_gone, self.address, connectable=True)
            )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Elliptical: Bluetooth tracking unavailable", exc_info=True)

    @callback
    def _ble_gone(self, _info=None) -> None:
        # A connected console usually stops advertising; that isn't sleep.
        if self._is_on("connection") or self.active:
            return
        self._asleep = True

    @callback
    def _ble_seen(self, _info=None, _change=None) -> None:
        if not self._asleep:
            return
        self._asleep = False
        if (
            not self.auto_connect
            or self.active
            or self._busy
            or self.connecting
            or self._is_on("connection")
        ):
            return
        _LOGGER.debug("Elliptical: console woke up, connecting")
        self.hass.async_create_task(self._wake_connect())

    async def _wake_connect(self) -> None:
        if self._busy or self.active:
            return
        self._busy = True
        self.connecting = True
        self._notify()
        try:
            ok = await self._ensure_connected()
        finally:
            self.connecting = False
            self._busy = False
            self._notify()
        if ok and not self.active:
            self._schedule_disconnect()
            self._check_pedalling()

    # ------------------------------------------------------------ auto-start
    def _check_pedalling(self) -> None:
        if (
            not self.auto_start
            or self.state not in (STATE_IDLE, STATE_FINISHED)
            or self._busy
            or self.connecting
            or not self.connected
        ):
            self._pedal_since = None
            return
        end = self.session.get("end_ts")
        if self.state == STATE_FINISHED and end and time.time() - end < PEDAL_START_COOLDOWN:
            return
        moving = any((self._num(k) or 0) > 0 for k in ("cadence", "step_rate", "power", "speed"))
        if not moving:
            self._pedal_since = None
            return
        now = time.monotonic()
        if self._pedal_since is None:
            self._pedal_since = now
            if PEDAL_START_SECONDS > 0:
                return
        if now - self._pedal_since >= PEDAL_START_SECONDS:
            self._pedal_since = None
            _LOGGER.debug("Elliptical: pedalling detected, starting a session")
            self.hass.async_create_task(self._auto_start())

    async def _auto_start(self) -> None:
        try:
            await self.async_start()
        except HomeAssistantError as err:
            _LOGGER.warning("Elliptical: automatic start failed: %s", err)

    # ------------------------------------------------------------ auto-disconnect
    def _cancel_disconnect(self) -> None:
        if self._disconnect_unsub:
            self._disconnect_unsub()
            self._disconnect_unsub = None

    def _schedule_disconnect(self) -> None:
        self._cancel_disconnect()
        if "connection" not in self.ftms:
            return
        self._disconnect_unsub = async_call_later(
            self.hass, self.disconnect_minutes * 60, self._disconnect_now
        )

    async def _disconnect_now(self, _now=None) -> None:
        self._disconnect_unsub = None
        if self.active or not self._is_on("connection"):
            return
        try:
            await self._call("switch", "turn_off", "connection")
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Elliptical: disconnect failed", exc_info=True)

    # ------------------------------------------------------------ reacting to the machine
    @callback
    def _state_changed(self, event: Event) -> None:
        eid = event.data["entity_id"]
        new = event.data.get("new_state")
        if eid == self.ftms.get("connection") and new is not None:
            if new.state == STATE_ON and not self.active and not self._busy:
                self._schedule_disconnect()
            elif new.state == STATE_OFF:
                self._cancel_disconnect()
        if eid == self.ftms.get("time"):
            self.hass.async_create_task(self._run_program())
        if eid in (self.ftms.get(k) for k in ("cadence", "step_rate", "power", "speed")):
            self._check_pedalling()
        self._notify()

    async def _run_program(self) -> None:
        if self.state != STATE_RUNNING or self._lock.locked():
            return
        async with self._lock:
            console = self.console_time
            if console < int(self.session["base"]):
                self.session["base"] = 0  # console clock was reset after our baseline
                self._save()
            total = self.total_seconds
            if total and self.elapsed >= total:
                await self.async_stop(completed=True)
                return
            levels = self.levels
            if not levels or not total or self.settings["program"] in OPEN_ENDED_PROGRAMS:
                return
            seg = min(int(self.elapsed * len(levels) / total), len(levels) - 1)
            target = _clamp(levels[seg] + int(self.session["offset"]), 1, MAX_LEVEL)
            if target != int(self.session["applied"]):
                try:
                    await self._set_resistance(target)
                    self.session["applied"] = target
                    self._save()
                except Exception:  # noqa: BLE001
                    _LOGGER.warning("Elliptical: could not set resistance %s", target, exc_info=True)

    async def _hr_stats_tick(self, _now=None) -> None:
        if self.state != STATE_RUNNING:
            return
        hr = self.heart_rate
        if not hr:
            return
        self.session["hr_sum"] += int(hr)
        self.session["hr_n"] += 1
        self.session["hr_peak"] = max(int(self.session["hr_peak"]), int(hr))
        self._save()
        self._notify()

    async def _hr_program_tick(self, _now=None) -> None:
        if self.state != STATE_RUNNING or self.settings["program"] != PROGRAM_HEART_RATE:
            return
        hr = self.heart_rate
        if not hr or self.elapsed < HR_WARMUP_SECONDS:
            return
        err = hr - int(self.settings["hr_target"])
        if err > 3 * HR_DEADBAND:
            step = -2
        elif err > HR_DEADBAND:
            step = -1
        elif err < -3 * HR_DEADBAND:
            step = 2
        elif err < -HR_DEADBAND:
            step = 1
        else:
            return
        a, b = int(self.settings["level_min"]), int(self.settings["level_max"])
        lo, hi = min(a, b), max(a, b)
        cur = self._num("resistance")
        if cur is None:
            cur = self.session["applied"] or lo
        new = _clamp(int(cur) + step, lo, hi)
        if new != int(cur):
            await self._set_resistance(new)
            self.session["applied"] = new
            self._save()

    # ------------------------------------------------------------ for the card
    def card_entities(self) -> dict[str, str]:
        reg = er.async_get(self.hass)
        own: dict[str, str] = {}
        for platform, key in (
            ("sensor", "session"),
            ("sensor", "elapsed"),
            ("sensor", "heart_rate"),
            ("select", "program"),
            ("number", "duration"),
            ("number", "level_min"),
            ("number", "level_max"),
            ("number", "hr_target"),
            ("text", "custom_profile"),
            ("button", "start"),
            ("button", "pause"),
            ("button", "stop"),
        ):
            eid = reg.async_get_entity_id(platform, DOMAIN, f"{self.entry.entry_id}-{key}")
            if eid:
                own[key] = eid
        ftms = {k: v for k, v in self.ftms.items() if k in (
            "resistance", "set_resistance", "power", "cadence", "step_rate",
            "speed", "distance", "energy", "connection",
        )}
        return {**own, **{f"ftms_{k}": v for k, v in ftms.items()}}
