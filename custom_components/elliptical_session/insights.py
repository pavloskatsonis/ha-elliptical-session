"""Training insight: time in zones, weekly totals, trends, a max heart rate check.

Activity minutes follow the usual health guideline (WHO: 150 minutes of moderate
activity a week, or 75 vigorous): minutes in zones 2–3 (60–80 % of max heart rate)
count once, minutes in zones 4–5 (80 % and up) count twice. Without heart rate,
a session's pedalling minutes count as moderate.

Efficiency factor = average power ÷ average heart rate while pedalling (W per bpm).
Over weeks, a rising value means more power for the same heart rate: better fitness.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.util import dt as dt_util

from .const import ZONE_FRACTIONS

DEFAULT_WEEKLY_GOAL = 150  # activity minutes
MAX_HR_MARGIN = 2  # bpm above the setting before it counts
MAX_HR_SESSIONS = 2  # ... in this many of the recent sessions
MAX_HR_RECENT = 10
MIN_EF_SECONDS = 300  # pedalling with heart rate needed for an efficiency factor


def zone_of(bpm: float, max_hr: float) -> int:
    pct = bpm / max_hr
    zone = 0
    for i, frac in enumerate(ZONE_FRACTIONS[1:6], start=1):
        if pct >= frac - 1e-9:
            zone = i
    return zone


def session_insight(samples: list[list], max_hr: float) -> dict[str, Any]:
    """Per-session values from 1-second samples [epoch, elapsed, hr, cadence, power, …]."""
    zones = [0] * 6
    power_sum = hr_sum = 0.0
    paired = 0
    for s in samples:
        hr, power = s[2], s[4]
        if hr and max_hr:
            zones[zone_of(float(hr), float(max_hr))] += 1
        if hr and power and power > 0:
            power_sum += float(power)
            hr_sum += float(hr)
            paired += 1
    ef = round(power_sum / hr_sum, 3) if paired >= MIN_EF_SECONDS and hr_sum else None
    return {"zones_s": zones if any(zones) else None, "ef": ef}


def activity_minutes(summary: dict[str, Any]) -> float:
    zones = summary.get("zones_s")
    if zones:
        return (zones[2] + zones[3] + 2 * (zones[4] + zones[5])) / 60
    return (summary.get("active_seconds") or 0) / 60


def week_start(ts: float) -> datetime:
    local = dt_util.as_local(datetime.fromtimestamp(ts, timezone.utc))
    monday = local - timedelta(days=local.weekday())
    return monday.replace(hour=0, minute=0, second=0, microsecond=0)


def weekly(sessions: list[dict[str, Any]], weeks: int, now: float) -> list[dict[str, Any]]:
    """The last `weeks` calendar weeks (Monday first), oldest first, empty weeks included."""
    this = week_start(now)
    starts = [this - timedelta(weeks=i) for i in range(weeks - 1, -1, -1)]
    out = {
        s.isoformat(): {
            "start": s.timestamp(), "sessions": 0, "minutes": 0.0, "activity": 0.0, "kcal": 0,
            "zones_min": [0.0] * 6, "_ef": [], "_hrr": [], "hr_max": None,
        }
        for s in starts
    }
    for sm in sessions:
        key = week_start(sm["start"]).isoformat()
        w = out.get(key)
        if w is None:
            continue
        w["sessions"] += 1
        w["minutes"] += (sm.get("active_seconds") or 0) / 60
        w["activity"] += activity_minutes(sm)
        w["kcal"] += sm.get("energy_kcal") or 0
        for i, z in enumerate(sm.get("zones_s") or []):
            w["zones_min"][i] += z / 60
        if sm.get("ef"):
            w["_ef"].append(sm["ef"])
        rec = sm.get("recovery") or {}
        if rec.get("grade"):
            w["_hrr"].append(rec["hrr1"])
        if sm.get("hr_max"):
            w["hr_max"] = max(w["hr_max"] or 0, sm["hr_max"])
    result = []
    for w in out.values():
        ef, hrr = w.pop("_ef"), w.pop("_hrr")
        w["ef"] = round(sum(ef) / len(ef), 3) if ef else None
        w["hrr1"] = round(sum(hrr) / len(hrr), 1) if hrr else None
        w["minutes"] = round(w["minutes"])
        w["activity"] = round(w["activity"])
        w["zones_min"] = [round(z, 1) for z in w["zones_min"]]
        result.append(w)
    return result


def max_hr_hint(sessions: list[dict[str, Any]], max_hr: int) -> dict[str, Any] | None:
    """Suggest a higher max heart rate when recent sessions keep going above it."""
    recent = [s for s in sessions[-MAX_HR_RECENT:] if s.get("hr_max")]
    above = [s["hr_max"] for s in recent if s["hr_max"] >= max_hr + MAX_HR_MARGIN]
    if len(above) < MAX_HR_SESSIONS:
        return None
    return {"highest": max(above), "sessions": len(above), "of": len(recent), "setting": max_hr}
