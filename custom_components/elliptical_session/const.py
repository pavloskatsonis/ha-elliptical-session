"""Constants for the Elliptical Session integration."""

from __future__ import annotations

DOMAIN = "elliptical_session"
VERSION = "1.10.0"

PLATFORMS = ["sensor", "select", "number", "text", "button"]

# Config / options keys
CONF_DEVICE_ID = "device_id"
CONF_HR_ENTITY = "hr_entity"
CONF_BAND_ADDRESS = "band_address"
# Mi Band / Amazfit (Huami) broadcast heart rate in their manufacturer data
HUAMI_MANUFACTURER_ID = 0x0157
BAND_TIMEOUT = 20  # seconds without a broadcast before the heart rate is cleared
CONF_MAX_HR = "max_hr"
CONF_DISCONNECT_MINUTES = "disconnect_minutes"
CONF_AUTO_CONNECT = "auto_connect"
CONF_AUTO_START = "auto_start"
CONF_RECOVERY = "recovery"
CONF_WEIGHT = "weight"
CONF_BIRTH_YEAR = "birth_year"
CONF_SEX = "sex"
CONF_EFFICIENCY = "efficiency"
CONF_WEEKLY_GOAL = "weekly_goal"
CONF_WAIT_PEDAL = "wait_for_pedalling"
CONF_AUTO_PAUSE = "auto_pause"
WAIT_TIMEOUT = 600  # seconds waiting for the first strokes before giving up
AUTO_PAUSE_SECONDS = 5  # not pedalling this long pauses
AUTO_RESUME_SECONDS = 2  # pedalling this long resumes an automatic pause

# Events on Home Assistant's event bus, for automations: f"{DOMAIN}_{kind}"
EVENT_KINDS = ["started", "paused", "resumed", "finished", "zone_changed", "recovery"]
ZONE_HOLD_SECONDS = 10  # a new zone must hold this long before zone_changed fires
CONF_NC_URL = "nc_url"
CONF_NC_USER = "nc_user"
CONF_NC_PASSWORD = "nc_password"
CONF_NC_FOLDER = "nc_folder"
CONF_NC_CA_FILE = "nc_ca_file"
CONF_NC_SKIP_HOSTNAME = "nc_skip_hostname"
DEFAULT_NC_FOLDER = "Fitness/Elliptical"

# Session exports
CONF_EXPORT_FORMATS = "export_formats"
CONF_EXPORT_DESTINATIONS = "export_destinations"
CONF_LOCAL_DIR = "local_dir"
EXPORT_FORMATS = ["tcx", "csv"]
EXPORT_DESTINATIONS = ["local", "nextcloud"]
DEFAULT_LOCAL_DIR = "/media/elliptical"

DEFAULT_MAX_HR = 185
DEFAULT_DISCONNECT_MINUTES = 5

# Auto-start: pedalling for this long (connected, no session) starts a session,
# but not within the cooldown after a session ended.
PEDAL_START_SECONDS = 3
PEDAL_START_COOLDOWN = 60

# Session states
STATE_IDLE = "idle"
STATE_WAITING = "waiting"  # started, the clock waits for the first pedal strokes
STATE_RUNNING = "running"
STATE_PAUSED = "paused"
STATE_FINISHED = "finished"
SESSION_STATES = [STATE_IDLE, STATE_WAITING, STATE_RUNNING, STATE_PAUSED, STATE_FINISHED]

# Programs. Built-in shapes are on a 1-10 scale and get stretched onto the
# configured level range; any number of segments works.
PROGRAM_MANUAL = "Manual"
PROGRAM_HEART_RATE = "Heart rate"
PROGRAM_CUSTOM = "Custom"
PROGRAM_SHAPES: dict[str, list[int]] = {
    "Rolling hills": [2, 3, 4, 5, 4, 3, 5, 6, 7, 6, 5, 6, 8, 9, 8, 6, 5, 4, 3, 2],
    "Hill climb": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1],
    "Intervals": [2, 3, 9, 3, 9, 3, 9, 3, 10, 3, 10, 3, 10, 3, 9, 3, 9, 3, 2, 1],
    "Fat burn": [2, 3, 4, 5, 6, 6, 6, 6, 7, 7, 7, 7, 6, 6, 6, 6, 5, 4, 3, 2],
    "Stairs": [1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 5, 2],
}
PROGRAMS = [PROGRAM_MANUAL, *PROGRAM_SHAPES, PROGRAM_HEART_RATE, PROGRAM_CUSTOM]
OPEN_ENDED_PROGRAMS = {PROGRAM_MANUAL, PROGRAM_HEART_RATE}

DEFAULT_SETTINGS = {
    "program": "Rolling hills",
    "duration": 30,  # minutes; 0 = no limit (Manual / Heart rate only)
    "level_min": 4,
    "level_max": 16,
    "hr_target": 120,
    "custom_profile": "4,6,8,10,12,10,8,10,12,14,16,12,8,6,4",
}

MAX_LEVEL = 32

# Heart-rate zones as fractions of max HR: zone 0 below 50 %, zone 5 from 90 %.
ZONE_FRACTIONS = [0.0, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]

# Heart rate program
HR_WARMUP_SECONDS = 120
HR_ADJUST_INTERVAL = 30
HR_DEADBAND = 5
HR_STATS_INTERVAL = 5

# Keys of the hassio-ftms entities we use, matched on the end of their unique_id
# ("<device unique id>-<key>").
FTMS_KEYS = {
    "time": "time_elapsed",
    "distance": "distance_total",
    "energy": "energy_total",
    "power": "power_instant",
    "cadence": "cadence_instant",
    "step_rate": "step_rate_instant",
    "speed": "speed_instant",
    "resistance": "resistance_level",
    "console_hr": "heart_rate",
    "set_resistance": "target_resistance",
    "start": "start",
    "stop": "stop",
    "pause": "pause",
    "reset": "reset",
    "connection": "connection",
}

SIGNAL_UPDATE = f"{DOMAIN}_update_{{}}"
FRONTEND_URL = f"/{DOMAIN}/elliptical-card.js"
