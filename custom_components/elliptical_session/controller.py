"""Session logic for the Elliptical Session integration."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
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
from homeassistant.util import dt as dt_util

from . import energy as energy_mod, insights, recovery as rec_mod
from .archive import MIN_ARCHIVE_SECONDS, SessionArchive, build_csv, build_tcx, file_stem, summarize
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
    ZONE_HOLD_SECONDS,
    CONF_DEVICE_ID,
    CONF_DISCONNECT_MINUTES,
    CONF_HR_ENTITY,
    CONF_BAND_ADDRESS,
    HUAMI_MANUFACTURER_ID,
    BAND_TIMEOUT,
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
    STATE_WAITING,
    CONF_WAIT_PEDAL,
    CONF_AUTO_PAUSE,
    WAIT_TIMEOUT,
    AUTO_PAUSE_SECONDS,
    AUTO_RESUME_SECONDS,
    ZONE_FRACTIONS,
)

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
NOTIFICATION_ID = f"{DOMAIN}_connect_failed"

# Timings (overridable in tests)
CONNECT_TIMEOUT = 90.0  # Start / Reconnect: time to wake the console
WAKE_CONNECT_TIMEOUT = 60.0  # console woke up by itself
RECONNECT_TIMEOUT = 600.0  # connection lost during a session
STABLE_SECONDS = 2.0  # connected this long before we send commands
ATTEMPT_GAP = 20.0  # between our own connect attempts
RETRY_KICK_AFTER = 15.0  # console advertising, FTMS still waiting to retry
ADVERT_FRESH = 10.0  # an advertisement this recent means the console is awake
START_ATTEMPTS = 2
POLL = 0.5
RESET_DELAY = 1.0
START_DELAY = 2.0


def _bluetooth():
    """Home Assistant's Bluetooth API, imported only when Bluetooth is running."""
    from homeassistant.components import bluetooth  # noqa: PLC0415

    return bluetooth


def device_entry_ids(device) -> list[str]:
    """Config entries of a device, on old and new Home Assistant versions.

    Newer versions give a device a single `config_entry_id` and deprecate the
    `config_entries` set (removed in 2027.10); older versions only have the set.
    """
    if hasattr(type(device), "config_entry_id") or "config_entry_id" in getattr(device, "__dict__", {}):
        entry_id = getattr(device, "config_entry_id", None)
        return [entry_id] if entry_id else []
    return list(getattr(device, "config_entries", ()))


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


def band_heart_rate(manufacturer_data: dict[int, bytes]) -> int | None:
    """Heart rate from a Mi Band / Amazfit broadcast (4th byte), None if it has none."""
    data = manufacturer_data.get(HUAMI_MANUFACTURER_ID)
    if not data or len(data) < 4:
        return None
    hr = data[3]
    return hr if 0 < hr < 0xFF else None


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
        self._reconnect_task: asyncio.Task | None = None
        self._band_hr: int | None = None
        # heart-rate recovery after a session (see recovery.py)
        self.recovery: dict[str, Any] | None = None  # what the card shows
        self._rec: dict[str, Any] | None = None  # the measurement in progress
        self._rec_unsub: Callable[[], None] | None = None
        self._last_energy: dict[str, Any] | None = None  # the finished session's estimate
        self._zone_fired: int | None = None  # last zone announced by zone_changed
        self._still_since: float | None = None  # auto-pause: pedals still since
        self._moving_since: float | None = None  # auto-resume: pedalling since
        self._zone_candidate: tuple[int, float] | None = None  # (zone, since)
        self.address: str | None = None
        self._asleep: bool | None = None  # None = unknown (no Bluetooth info)
        self._pedal_since: float | None = None
        self.archive = SessionArchive(hass, entry.entry_id)
        self.samples: list[list] = []
        self.export_status: dict[str, str] = {}
        self._uploading = False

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
    def band_address(self) -> str | None:
        address = self.options.get(CONF_BAND_ADDRESS)
        return address.upper() if address else None

    @property
    def disconnect_minutes(self) -> float:
        return float(self.options.get(CONF_DISCONNECT_MINUTES, DEFAULT_DISCONNECT_MINUTES))

    @property
    def auto_connect(self) -> bool:
        return bool(self.options.get(CONF_AUTO_CONNECT, True))

    @property
    def auto_start(self) -> bool:
        return bool(self.options.get(CONF_AUTO_START, True))

    @property
    def profile(self) -> dict[str, Any]:
        """Body data for the calorie estimate (see energy.py)."""
        o = self.options
        birth = o.get(CONF_BIRTH_YEAR)
        return {
            "weight": o.get(CONF_WEIGHT),
            "age": dt_util.now().year - int(birth) if birth else None,
            "sex": o.get(CONF_SEX),
            "efficiency": o.get(CONF_EFFICIENCY, energy_mod.DEFAULT_EFFICIENCY),
        }

    @property
    def energy(self) -> dict[str, Any] | None:
        """Calories so far (running session) or of the last session."""
        if self.active:
            return energy_mod.estimate(self.samples, self.profile) if self.samples else None
        return self._last_energy

    # ------------------------------------------------------------ events for automations
    @property
    def device_id(self) -> str | None:
        device = dr.async_get(self.hass).async_get_device(identifiers={(DOMAIN, self.entry.entry_id)})
        return device.id if device else None

    def _fire(self, kind: str, **data: Any) -> None:
        """elliptical_session_<kind> on the event bus, e.g. to switch a fan on."""
        payload = {
            "entry_id": self.entry.entry_id,
            "device_id": self.device_id,
            "program": self.settings.get("program"),
            **data,
        }
        self.hass.bus.async_fire(f"{DOMAIN}_{kind}", payload)

    def _track_zone(self, hr: float | None) -> None:
        """Fire zone_changed once a new zone has held for ZONE_HOLD_SECONDS."""
        zone = heart_rate_zone(hr, self.max_hr)
        if zone is None or zone == self._zone_fired:
            self._zone_candidate = None
            return
        now = time.time()
        if self._zone_candidate is None or self._zone_candidate[0] != zone:
            self._zone_candidate = (zone, now)
        if now - self._zone_candidate[1] >= ZONE_HOLD_SECONDS:
            previous, self._zone_fired, self._zone_candidate = self._zone_fired, zone, None
            self._fire("zone_changed", zone=zone, previous=previous, heart_rate=round(hr))

    @property
    def weekly_goal(self) -> int:
        return int(self.options.get(CONF_WEEKLY_GOAL, insights.DEFAULT_WEEKLY_GOAL))

    @property
    def zone_seconds(self) -> list[int] | None:
        """Time in each heart-rate zone so far (running session)."""
        return insights.session_insight(self.samples, self.max_hr)["zones_s"] if self.active else None

    @property
    def max_hr_hint(self) -> dict[str, Any] | None:
        return insights.max_hr_hint(self.archive.sessions, self.max_hr)

    def stats(self, weeks: int = 12) -> dict[str, Any]:
        return {
            "goal": self.weekly_goal,
            "max_hr": self.max_hr,
            "weeks": insights.weekly(self.archive.sessions, weeks, time.time()),
            "max_hr_hint": self.max_hr_hint,
        }

    async def _backfill_insights(self) -> None:
        """Zones and efficiency for sessions recorded before 1.8.0."""
        changed = False
        for sm in list(self.archive.sessions):
            if "zones_s" in sm:
                continue
            samples = await self.archive.async_samples(sm["id"])
            sm.update(insights.session_insight(samples, sm.get("max_hr_setting") or self.max_hr))
            changed = True
        if changed:
            self.archive._save()  # noqa: SLF001
            self._notify()

    @property
    def wait_for_pedalling(self) -> bool:
        return bool(self.options.get(CONF_WAIT_PEDAL, True))

    @property
    def auto_pause(self) -> bool:
        return bool(self.options.get(CONF_AUTO_PAUSE, True))

    @property
    def measure_recovery(self) -> bool:
        return bool(self.options.get(CONF_RECOVERY, True))

    async def async_setup(self) -> None:
        stored = await self._store.async_load() or {}
        self.settings.update({k: v for k, v in (stored.get("settings") or {}).items() if k in DEFAULT_SETTINGS})
        if self.settings["program"] not in PROGRAMS:
            self.settings["program"] = DEFAULT_SETTINGS["program"]
        self.session.update(stored.get("session") or {})
        await self.archive.async_load()
        # a recovery that a restart interrupted: export the session without it
        if any(s.pop("recovery_pending", None) for s in self.archive.sessions):
            self.archive._save()  # noqa: SLF001
        self.entry.async_create_background_task(self.hass, self._backfill_insights(), f"{DOMAIN} insights")
        if self.active:
            self.samples = await self.archive.async_load_current()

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
        self._unsubs.append(async_track_time_interval(self.hass, self._sample_tick, timedelta(seconds=1)))
        self._unsubs.append(async_track_time_interval(self.hass, self._checkpoint_tick, timedelta(seconds=60)))
        self._unsubs.append(async_track_time_interval(self.hass, self._upload_tick, timedelta(hours=1)))
        if self.export_formats:
            # Sessions recorded before a destination was enabled go there too.
            for dest in self.export_destinations:
                self.archive.queue_missing(dest)
                self.export_status[dest] = "pending" if self.archive.pending.get(dest) else "ok"
            self._kick_exports()
        self._watch_bluetooth()
        self._watch_band()
        # After a restart: if we're not in a session but still connected, let go later.
        if not self.active and self._is_on("connection"):
            self._schedule_disconnect()
        # Restarted mid-session without a connection: get it back.
        self._maybe_reconnect()

    async def async_unload(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._cancel_disconnect()
        if self._reconnect_task:
            self._reconnect_task.cancel()
        if self._rec_unsub:  # the session is exported without it at the next start
            self._rec_unsub()
            self._rec_unsub = None
            self._rec = None
        await self._store.async_save(self._data_to_store())
        if self.active and self.samples:
            await self.archive.async_save_current(self.samples)
        await self.archive.async_flush_now()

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
            for entry_id in device_entry_ids(device):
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
        return self.state in (STATE_WAITING, STATE_RUNNING, STATE_PAUSED)

    @property
    def connected(self) -> bool:
        return self._is_on("connection") and self._available("resistance")

    @property
    def console_time(self) -> int:
        return int(self._num("time") or 0)

    @property
    def elapsed(self) -> int:
        if self.state in (STATE_IDLE, STATE_WAITING):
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
        if self._band_hr:
            return float(self._band_hr)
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
        if self._band_hr:
            return "band"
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
        if not self._available(name):
            # Home Assistant only logs a warning for an unavailable entity, so
            # the command would silently go nowhere.
            raise HomeAssistantError("The elliptical isn't connected")
        await self._service_call(domain, service, name, eid, data)

    async def _service_call(self, domain: str, service: str, name: str, eid: str, data: dict[str, Any]) -> None:
        await self.hass.services.async_call(domain, service, {"entity_id": eid, **data}, blocking=True)

    async def _press(self, name: str) -> None:
        await self._call("button", "press", name)

    async def _set_resistance(self, level: int) -> None:
        await self._call("number", "set_value", "set_resistance", value=level)

    def _ftms_state(self) -> ConfigEntryState | None:
        entry = self.hass.config_entries.async_get_entry(self.ftms_entry_id) if self.ftms_entry_id else None
        return entry.state if entry else None

    def _console_awake(self) -> bool:
        """True if the console advertised a moment ago (a sleeping console is silent)."""
        if not self.address or "bluetooth" not in self.hass.config.components:
            return True  # no Bluetooth information: just try
        try:
            info = _bluetooth().async_last_service_info(self.hass, self.address, connectable=True)
        except Exception:  # noqa: BLE001
            return True
        return info is not None and time.monotonic() - info.time < ADVERT_FRESH

    async def _try_switch_on(self) -> None:
        try:
            await self._call("switch", "turn_on", "connection")
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Elliptical: connection switch failed", exc_info=True)

    async def _connect(self, timeout: float, keep_going: Callable[[], bool] = lambda: True) -> bool:
        """Wait until the elliptical is connected, nudging the FTMS integration gently.

        Asks for a connection only while the console is awake (advertising).
        Asking while it sleeps makes the FTMS integration restart itself, and
        Home Assistant restarts it again when the console wakes; restarts that
        pile up drop a connection that was just made. So: connect once, and
        leave a waiting FTMS integration to Home Assistant, which retries it as
        soon as the console shows up.
        """
        end = time.monotonic() + timeout
        stable_since: float | None = None
        awake_since: float | None = None
        last_attempt = float("-inf")
        attempt: asyncio.Task | None = None
        while time.monotonic() < end and keep_going():
            now = time.monotonic()
            if self._available("start") and self._is_on("connection"):
                if stable_since is None:
                    stable_since = now
                if now - stable_since >= STABLE_SECONDS:
                    return True
                await asyncio.sleep(POLL)
                continue
            stable_since = None
            awake = self._console_awake()
            awake_since = (awake_since or now) if awake else None
            state = self._ftms_state()
            busy = attempt is not None and not attempt.done()
            if not busy and awake and now - last_attempt >= ATTEMPT_GAP:
                if state is ConfigEntryState.LOADED:
                    last_attempt = now
                    _LOGGER.debug("Elliptical: console awake, connecting")
                    attempt = self.hass.async_create_task(self._try_switch_on())
                elif (
                    state is ConfigEntryState.SETUP_RETRY
                    and awake_since is not None
                    and now - awake_since >= RETRY_KICK_AFTER
                ):
                    # Home Assistant normally retries it on the first advertisement.
                    last_attempt = now
                    _LOGGER.debug("Elliptical: FTMS still waiting to retry, reloading it once")
                    self.hass.config_entries.async_schedule_reload(self.ftms_entry_id)
            await asyncio.sleep(POLL)
        return False

    # ------------------------------------------------------------ session control
    async def async_start(self) -> None:
        if self._busy or self.state in (STATE_RUNNING, STATE_WAITING):
            return
        self._busy = True
        if self._rec:
            self._finish_recovery({"status": "cancelled", "reason": "new_session"})
        try:
            if self.state == STATE_PAUSED:
                await self._press("start")
                self.session["base"] += max(self.console_time - int(self.session["mark"]), 0)
                self.session["state"] = STATE_RUNNING
                auto = bool(self.session.pop("auto_paused", False))
                self._still_since = None
                self._save()
                self._notify()
                self._fire("resumed", elapsed=self.elapsed, auto=auto)
                await self._run_program()
                return

            self._cancel_disconnect()
            self.connecting = True
            self._notify()
            ok = started = False
            try:
                for n in range(START_ATTEMPTS):
                    ok = await self._connect(CONNECT_TIMEOUT)
                    if not ok:
                        break
                    if await self._begin_on_console(start=not self.wait_for_pedalling):
                        started = True
                        break
                    _LOGGER.warning("Elliptical: connection dropped while starting (attempt %s)", n + 1)
            finally:
                self.connecting = False
                self._notify()
            if not started:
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

            self.session.update(self._blank_session() | {"state": STATE_WAITING, "wait_ts": time.time()})
            self.samples = []
            self._last_energy = None
            self._zone_fired = self._zone_candidate = None
            if self.settings["program"] in OPEN_ENDED_PROGRAMS:
                level = _clamp(int(min(self.settings["level_min"], self.settings["level_max"])), 1, MAX_LEVEL)
                self.session["applied"] = level
                try:
                    await self._set_resistance(level)
                except HomeAssistantError:
                    _LOGGER.debug("Elliptical: couldn't set the first level", exc_info=True)
            self._save()
            self._notify()
            if not self.wait_for_pedalling:
                await self._begin_counting(already_started=True)
        finally:
            self._busy = False

    async def _begin_counting(self, already_started: bool = False) -> None:
        """The first strokes (or Start, without waiting): start the console's clock and ours."""
        if not already_started:
            try:
                await self._press("start")
                await asyncio.sleep(START_DELAY)
            except Exception:  # noqa: BLE001 - try again at the next tick
                _LOGGER.debug("Elliptical: start on the first strokes failed", exc_info=True)
                return
        self.session.update({"state": STATE_RUNNING, "base": self.console_time, "start_ts": time.time()})
        self.session.pop("wait_ts", None)
        self.session["id"] = str(int(self.session["start_ts"] * 1000))
        self._still_since = None
        self._save()
        self._notify()
        self._fire("started", duration=self.total_seconds or None)
        await self._run_program()

    async def _motion_tick(self) -> None:
        """Every second: first strokes start the clock; stopping pauses, pedalling resumes."""
        if self._busy or self._lock.locked():
            return
        state = self.state
        if state == STATE_WAITING:
            if self._pedalling():
                self._busy = True
                try:
                    await self._begin_counting()
                finally:
                    self._busy = False
            elif time.time() - float(self.session.get("wait_ts") or time.time()) > WAIT_TIMEOUT:
                _LOGGER.info("Elliptical: nobody started pedalling, session cancelled")
                await self.async_stop()
            return
        if not self.auto_pause or not self.connected:
            self._still_since = self._moving_since = None
            return
        now = time.time()
        moving = self._pedalling()
        if state == STATE_RUNNING:
            if moving:
                self._still_since = None
            else:
                self._still_since = self._still_since or now
                if now - self._still_since >= AUTO_PAUSE_SECONDS:
                    self._still_since = None
                    await self.async_pause(auto=True)
        elif state == STATE_PAUSED and self.session.get("auto_paused"):
            if moving:
                self._moving_since = self._moving_since or now
                if now - self._moving_since >= AUTO_RESUME_SECONDS:
                    self._moving_since = None
                    await self.async_start()
            else:
                self._moving_since = None

    async def _begin_on_console(self, start: bool = True) -> bool:
        """Reset (and start) the console's own session. False if the connection dropped."""
        try:
            await self._press("reset")
            await asyncio.sleep(RESET_DELAY)
            if start:
                await self._press("start")
                await asyncio.sleep(START_DELAY)
        except Exception:  # noqa: BLE001 - unavailable, or the FTMS write failed
            _LOGGER.debug("Elliptical: start sequence failed", exc_info=True)
            return False
        return self.connected

    async def async_connect(self) -> None:
        """Connect on request (the card's Reconnect), outside of Start."""
        if self._busy or self.connecting:
            return
        self._busy = True
        self._cancel_disconnect()
        self.connecting = True
        self._notify()
        try:
            ok = await self._connect(CONNECT_TIMEOUT)
        finally:
            self.connecting = False
            self._busy = False
            self._notify()
        if ok:
            await self._after_reconnect()
        if not self.active:
            self._schedule_disconnect()
        if not ok:
            raise HomeAssistantError("Couldn't connect to the elliptical. Wake the console and try again.")

    async def _after_reconnect(self) -> None:
        """Back in a session after a dropped connection: put the level back."""
        level = int(self.session.get("applied") or 0)
        if self.active and level:
            try:
                await self._set_resistance(level)
            except HomeAssistantError:
                _LOGGER.debug("Elliptical: couldn't restore the level", exc_info=True)

    def _maybe_reconnect(self) -> None:
        if (
            not self.active
            or self.connected
            or self._busy
            or self.connecting
            or (self._reconnect_task and not self._reconnect_task.done())
        ):
            return
        _LOGGER.info("Elliptical: connection lost during a session, reconnecting")
        # In the background: it may wait minutes for the console.
        self._reconnect_task = self.entry.async_create_background_task(
            self.hass, self._auto_reconnect(), "elliptical_session reconnect"
        )

    async def _auto_reconnect(self) -> None:
        self.connecting = True
        self._notify()
        try:
            ok = await self._connect(RECONNECT_TIMEOUT, keep_going=lambda: self.active)
        finally:
            self.connecting = False
            self._notify()
        if ok:
            _LOGGER.info("Elliptical: reconnected")
            await self._after_reconnect()

    async def async_pause(self, auto: bool = False) -> None:
        if self.state != STATE_RUNNING:
            return
        self.session["mark"] = self.console_time
        await self._press("pause")
        self.session["state"] = STATE_PAUSED
        self.session["auto_paused"] = auto  # an automatic pause resumes when pedalling again
        self._moving_since = None
        self._save()
        self._notify()
        self._fire("paused", elapsed=self.elapsed, auto=auto)

    async def async_stop(self, completed: bool = False) -> None:
        if not self.active:
            return
        if self.state == STATE_WAITING:  # never started: nothing to record
            try:
                await self._press("stop")
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Elliptical: stop command failed", exc_info=True)
            self.session.update(self._blank_session())
            self._save()
            self._notify()
            self._schedule_disconnect()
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
        tail = [(s[0], s[2], (s[3] or 0) > 0 or (s[4] or 0) > 0) for s in self.samples[-90:]]
        recover = self.measure_recovery and self.heart_rate is not None
        elapsed, hr_avg, hr_peak = self.elapsed, self.hr_average, self.hr_peak
        session_id = await self._archive_session(completed, recovery_pending=recover)
        sm = self.archive.summary(session_id) if session_id else None
        self._fire(
            "finished",
            completed=completed,
            session_id=session_id,
            active_seconds=elapsed,
            distance_m=(sm or {}).get("distance_m"),
            kcal=(sm or {}).get("energy_kcal") if sm else (self._num("energy") or None),
            hr_avg=(sm or {}).get("hr_avg") or hr_avg,
            hr_max=(sm or {}).get("hr_max") or hr_peak,
            zones_s=(sm or {}).get("zones_s"),
            recovery=recover and bool(session_id),
        )
        if recover and session_id:
            self._start_recovery(session_id, tail)
        else:
            self._schedule_disconnect()

    def _log_session(self, completed: bool) -> None:
        s = self.elapsed
        dist = (self._num("distance") or 0) / 1000
        est = energy_mod.estimate(self.samples, self.profile) if self.samples else {}
        kcal = int(est.get("kcal") or self._num("energy") or 0)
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

    # ------------------------------------------------------------ recording & archive
    async def _sample_tick(self, _now=None) -> None:
        await self._motion_tick()
        if self.state != STATE_RUNNING:
            return
        rate = self._num("step_rate") if "step_rate" in self.ftms else self._num("cadence")
        r = lambda v, n=1: None if v is None else round(v, n)  # noqa: E731
        hr = self.heart_rate
        self._track_zone(hr)
        self.samples.append(
            [
                round(time.time(), 1),
                self.elapsed,
                round(hr) if hr else None,
                r(rate, 0),
                r(self._num("power"), 0),
                r(self._num("speed"), 2),
                r(self._num("distance"), 0),
                r(self._num("energy"), 0),
                r(self._num("resistance"), 0),
                int(self.session["applied"]) or None,
                self.segment(),
            ]
        )

    async def _checkpoint_tick(self, _now=None) -> None:
        if self.active and self.samples:
            await self.archive.async_save_current(self.samples)

    async def _archive_session(self, completed: bool, recovery_pending: bool = False) -> str | None:
        samples, self.samples = self.samples, []
        await self.archive.async_clear_current()
        if self.elapsed < MIN_ARCHIVE_SECONDS or not samples:
            return None
        meta = {
            "id": self.session.get("id") or str(int(self.session["start_ts"] or time.time())),
            "start": self.session["start_ts"],
            "end": self.session["end_ts"],
            "program": self.settings["program"],
            "completed": completed,
            "duration_setting": self.settings["duration"],
            "max_hr_setting": self.max_hr,
        }
        summary = summarize(samples, meta)
        summary.update(insights.session_insight(samples, self.max_hr))
        est = energy_mod.estimate(samples, self.profile)
        self._last_energy = est
        summary.update(
            energy_kcal=est["kcal"],
            energy_work_kcal=est["kcal_work"],
            energy_hr_kcal=est["kcal_hr"],
            energy_console_kcal=est["kcal_console"],
            work_kj=est["work_kj"],
        )
        if recovery_pending:
            summary["recovery_pending"] = True  # exported once the recovery is in
        await self.archive.async_add(summary, samples, self.export_destinations if self.export_formats else [])
        self._notify()
        if not recovery_pending:
            self._kick_exports()
        return summary["id"]

    # ------------------------------------------------------------ heart-rate recovery
    def _pedalling(self) -> bool:
        """Pedals moving right now (fresh, non-zero cadence or power)."""
        if not self.connected:
            return False
        now = dt_util.utcnow()
        for key in ("cadence", "step_rate", "power"):
            st = self._state(key)
            if st is None:
                continue
            try:
                value = float(st.state)
            except (TypeError, ValueError):
                continue
            # a console that stops sending keeps showing its last value
            reported = getattr(st, "last_reported", None) or st.last_updated
            if value > 0 and (now - reported).total_seconds() < 5:
                return True
        return False

    def _start_recovery(self, session_id: str, tail: list[tuple[float, Any, bool]]) -> None:
        """Measure how fast the heart rate drops, from the moment the pedals stop."""
        now = time.time()
        rec = {"session_id": session_id, "hr": [(t, hr) for t, hr, _m in tail if hr], "stop": None,
               "started": now, "moving_since": None, "last_hr": now}
        if not self._pedalling():
            # Already stopped before Stop was pressed: count from the last pedal stroke,
            # if that was just now (after a long pause there is nothing left to measure).
            moving = [t for t, _hr, m in tail if m]
            last = moving[-1] + 1 if moving else now
            rec["stop"] = last if now - last <= rec_mod.PEAK_BEFORE else now
        self._rec = rec
        self._rec_unsub = async_track_time_interval(self.hass, self._recovery_tick, timedelta(seconds=1))
        self._recovery_tick()

    def _publish_recovery(self) -> None:
        rec = self._rec
        if rec is None:
            return
        if rec["stop"] is None:
            self.recovery = {"phase": "waiting", "until": rec["started"] + rec_mod.STOP_WAIT_SECONDS}
        else:
            self.recovery = {"phase": "measuring", "since": rec["stop"], "until": rec["stop"] + rec_mod.RECOVERY_SECONDS}

    @callback
    def _recovery_tick(self, _now=None) -> None:
        rec = self._rec
        if rec is None:
            return
        now = time.time()
        hr = self.heart_rate
        if hr:
            rec["hr"].append((now, hr))
            rec["last_hr"] = now
        elif now - rec["last_hr"] > rec_mod.MAX_GAP_SECONDS:
            self._finish_recovery({"status": "cancelled", "reason": "no_heart_rate"})
            return
        moving = self._pedalling()
        if rec["stop"] is None:
            if not moving:
                rec["stop"] = now
                _LOGGER.debug("Elliptical: pedals stopped, measuring heart-rate recovery")
            elif now - rec["started"] > rec_mod.STOP_WAIT_SECONDS:
                self._finish_recovery({"status": "cancelled", "reason": "kept_pedalling"})
                return
        else:
            if moving:
                rec["moving_since"] = rec["moving_since"] or now
                if now - rec["moving_since"] >= rec_mod.RESUME_SECONDS:
                    self._finish_recovery({"status": "cancelled", "reason": "pedalled"})
                    return
            else:
                rec["moving_since"] = None
            if now - rec["stop"] >= rec_mod.RECOVERY_SECONDS:
                stop = rec["stop"]
                before = [(t - stop, v) for t, v in rec["hr"] if t <= stop]
                after = [(t - stop, v) for t, v in rec["hr"] if t > stop]
                previous = [
                    s["recovery"]["hrr1"]
                    for s in self.archive.sessions
                    if s.get("recovery", {}).get("grade") and s["id"] != rec["session_id"]
                ]
                result = rec_mod.evaluate(before, after, self.max_hr, previous)
                result["stop_ts"] = round(stop, 1)
                self._finish_recovery(result)
                return
        previous_phase = (self.recovery or {}).get("phase")
        self._publish_recovery()
        if self.recovery["phase"] != previous_phase:
            self._notify()

    def _finish_recovery(self, result: dict[str, Any]) -> None:
        rec, self._rec = self._rec, None
        if self._rec_unsub:
            self._rec_unsub()
            self._rec_unsub = None
        if rec is None:
            return
        summary = self.archive.summary(rec["session_id"])
        if summary is not None:
            summary["recovery"] = result
            summary.pop("recovery_pending", None)
            self.archive._save()  # noqa: SLF001
        self.recovery = {k: v for k, v in result.items() if k != "series"}
        self.recovery["phase"] = result["status"]
        self._fire("recovery", session_id=rec["session_id"], **self.recovery)
        _LOGGER.debug("Elliptical: %s", rec_mod.describe(result))
        data = {"name": "Elliptical", "message": rec_mod.describe(result), "domain": DOMAIN}
        session_eid = self.card_entities().get("session")
        if session_eid:
            data["entity_id"] = session_eid
        self.hass.bus.async_fire("logbook_entry", data)
        self._notify()
        self._kick_exports()
        if not self.active:
            self._schedule_disconnect()

    # ------------------------------------------------------------ exports
    @property
    def export_formats(self) -> list[str]:
        return [f for f in self.options.get(CONF_EXPORT_FORMATS, EXPORT_FORMATS) if f in EXPORT_FORMATS]

    @property
    def export_destinations(self) -> list[str]:
        o = self.options
        if CONF_EXPORT_DESTINATIONS in o:
            dests = [d for d in o[CONF_EXPORT_DESTINATIONS] if d in EXPORT_DESTINATIONS]
        else:  # before 1.3: Nextcloud was used whenever it was configured
            dests = ["nextcloud"] if o.get(CONF_NC_URL) else []
        if "nextcloud" in dests and self.nextcloud is None:
            dests.remove("nextcloud")
        return dests

    @property
    def local_dir(self) -> str:
        return self.options.get(CONF_LOCAL_DIR) or DEFAULT_LOCAL_DIR

    @property
    def nextcloud(self) -> NextcloudClient | None:
        o = self.options
        if not (o.get(CONF_NC_URL) and o.get(CONF_NC_USER) and o.get(CONF_NC_PASSWORD)):
            return None
        return NextcloudClient(
            self.hass,
            o[CONF_NC_URL],
            o[CONF_NC_USER],
            o[CONF_NC_PASSWORD],
            o.get(CONF_NC_FOLDER) or DEFAULT_NC_FOLDER,
            o.get(CONF_NC_CA_FILE) or None,
            bool(o.get(CONF_NC_SKIP_HOSTNAME)),
        )

    def _kick_exports(self) -> None:
        if self.export_destinations and self.export_formats:
            for dest in self.export_destinations:
                if self.archive.pending.get(dest):
                    self.export_status[dest] = "pending"
            self.hass.async_create_background_task(self.async_export_pending(), f"{DOMAIN} export")

    async def _upload_tick(self, _now=None) -> None:
        await self.async_export_pending()

    def _export_files(self, summary: dict[str, Any], samples: list[list]) -> dict[str, tuple[bytes, str]]:
        stem = file_stem(summary)
        files: dict[str, tuple[bytes, str]] = {}
        if "tcx" in self.export_formats:
            files[f"{stem}.tcx"] = (build_tcx(summary, samples).encode(), "application/vnd.garmin.tcx+xml")
        if "csv" in self.export_formats:
            files[f"{stem}.csv"] = (build_csv(summary, samples).encode(), "text/csv")
        return files

    async def async_export_pending(self) -> None:
        """Write / upload sessions that haven't reached every chosen destination yet."""
        if self._uploading or not self.export_formats:
            return
        self._uploading = True
        try:
            for dest in self.export_destinations:
                client = self.nextcloud if dest == "nextcloud" else None
                failed = False
                for sid in list(self.archive.pending.get(dest, [])):
                    summary = self.archive.summary(sid)
                    if summary is None:
                        self.archive.mark_exported(sid, dest)
                        continue
                    if summary.get("recovery_pending"):
                        continue
                    files = self._export_files(summary, await self.archive.async_samples(sid))
                    try:
                        if dest == "local":
                            await self.hass.async_add_executor_job(self.archive.write_export, self.local_dir, files)
                        else:
                            await client.async_upload(files)
                    except NextcloudError as err:
                        self.export_status[dest] = f"error: {err.reason}"
                        _LOGGER.warning("Elliptical: upload to Nextcloud failed (%s), will retry: %s", err.reason, err)
                        failed = True
                        break
                    except OSError as err:
                        self.export_status[dest] = "error: write_failed"
                        _LOGGER.warning("Elliptical: couldn't write to %s, will retry: %s", self.local_dir, err)
                        failed = True
                        break
                    self.archive.mark_exported(sid, dest)
                if not failed:
                    self.export_status[dest] = "ok"
        finally:
            self._uploading = False
            self._notify()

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

    def _watch_band(self) -> None:
        """Read heart rate straight from the band's broadcasts.

        Home Assistant collects broadcasts from every adapter (the Pi's own
        Bluetooth and every proxy) and keeps the freshest one per device, so a
        broadcast missed by one adapter can still arrive through another.
        """
        if not self.band_address or "bluetooth" not in self.hass.config.components:
            return
        try:
            bluetooth = _bluetooth()
            self._unsubs.append(
                bluetooth.async_register_callback(
                    self.hass,
                    self._band_update,
                    bluetooth.BluetoothCallbackMatcher(address=self.band_address, connectable=False),
                    bluetooth.BluetoothScanningMode.PASSIVE,
                )
            )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Elliptical: band tracking unavailable", exc_info=True)
            return
        # Unchanged broadcasts don't call back, and silence never does: check every second.
        self._unsubs.append(async_track_time_interval(self.hass, self._band_update, timedelta(seconds=1)))
        self._band_update()

    @callback
    def _band_update(self, *_args) -> None:
        hr = None
        try:
            info = _bluetooth().async_last_service_info(self.hass, self.band_address, connectable=False)
        except Exception:  # noqa: BLE001
            info = None
        if info is not None and time.monotonic() - info.time <= BAND_TIMEOUT:
            hr = band_heart_rate(info.manufacturer_data)
        if hr != self._band_hr:
            self._band_hr = hr
            self._notify()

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
            ok = await self._connect(WAKE_CONNECT_TIMEOUT)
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
        if self._rec:  # measuring the recovery: pedalling cancels it, it doesn't start a session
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
        if eid in (self.ftms.get("connection"), self.ftms.get("start")):
            self._maybe_reconnect()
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
            ("sensor", "energy"),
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
