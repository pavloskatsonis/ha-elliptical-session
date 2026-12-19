"""Session archive: per-session sample files, an index, and TCX / CSV export."""

from __future__ import annotations

from datetime import datetime, timezone
import io
import csv
import json
import logging
import os
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# One sample per second while running:
# [epoch_s, elapsed_s, hr, cadence, power_w, speed_kmh, distance_m, energy_kcal,
#  resistance, target_level, segment]
SAMPLE_FIELDS = [
    "time", "elapsed_s", "heart_rate", "cadence", "power_w", "speed_kmh",
    "distance_m", "energy_kcal", "resistance", "target_level", "segment",
]
MIN_ARCHIVE_SECONDS = 60  # shorter sessions are treated as accidental starts


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize(samples: list[list], meta: dict[str, Any]) -> dict[str, Any]:
    """Summary of a session from its samples plus metadata from the controller."""

    def col(i: int, positive: bool = False) -> list[float]:
        out = []
        for s in samples:
            v = s[i]
            if v is None or (positive and v <= 0):
                continue
            out.append(float(v))
        return out

    hr = col(2, True)
    cad = col(3, True)
    power = col(4, True)
    speed = col(5)
    dist = col(6)
    energy = col(7)
    res = col(8, True)
    avg = lambda xs: round(_mean(xs)) if xs else None  # noqa: E731
    return {
        **meta,
        "active_seconds": int(samples[-1][1]) if samples else 0,
        "distance_m": round(max(dist)) if dist else None,
        "energy_kcal": round(max(energy)) if energy else None,
        "hr_avg": avg(hr),
        "hr_max": round(max(hr)) if hr else None,
        "cadence_avg": avg(cad),
        "power_avg": avg(power),
        "power_max": round(max(power)) if power else None,
        "speed_max_kmh": round(max(speed), 1) if speed else None,
        "level_min": round(min(res)) if res else None,
        "level_max": round(max(res)) if res else None,
        "samples": len(samples),
    }


def file_stem(summary: dict[str, Any]) -> str:
    """'2026-12-11 17-05 Rolling hills' (local time, safe for any file system)."""
    start = dt_util.as_local(datetime.fromtimestamp(summary["start"], timezone.utc))
    program = "".join(c for c in summary.get("program", "Session") if c.isalnum() or c in " -_").strip()
    return f"{start:%Y-%m-%d %H-%M} {program or 'Session'}"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_tcx(summary: dict[str, Any], samples: list[list]) -> str:
    """Garmin TCX v2 with heart rate, cadence, distance, speed and watts per second."""
    start = _iso(summary["start"])
    out = io.StringIO()
    w = out.write
    w('<?xml version="1.0" encoding="UTF-8"?>\n')
    w(
        '<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2" '
        'xmlns:ns3="http://www.garmin.com/xmlschemas/ActivityExtension/v2">\n'
    )
    w(' <Activities>\n  <Activity Sport="Other">\n')
    w(f"   <Id>{start}</Id>\n")
    w(f'   <Lap StartTime="{start}">\n')
    w(f"    <TotalTimeSeconds>{summary.get('active_seconds', 0)}</TotalTimeSeconds>\n")
    w(f"    <DistanceMeters>{summary.get('distance_m') or 0}</DistanceMeters>\n")
    if summary.get("speed_max_kmh") is not None:
        w(f"    <MaximumSpeed>{summary['speed_max_kmh'] / 3.6:.3f}</MaximumSpeed>\n")
    w(f"    <Calories>{min(int(summary.get('energy_kcal') or 0), 65535)}</Calories>\n")
    if summary.get("hr_avg"):
        w(f"    <AverageHeartRateBpm><Value>{summary['hr_avg']}</Value></AverageHeartRateBpm>\n")
    if summary.get("hr_max"):
        w(f"    <MaximumHeartRateBpm><Value>{summary['hr_max']}</Value></MaximumHeartRateBpm>\n")
    w("    <Intensity>Active</Intensity>\n")
    if summary.get("cadence_avg"):
        w(f"    <Cadence>{min(summary['cadence_avg'], 254)}</Cadence>\n")
    w("    <TriggerMethod>Manual</TriggerMethod>\n")
    w("    <Track>\n")
    for s in samples:
        ts, _el, hr, cad, power, speed, dist = s[0], s[1], s[2], s[3], s[4], s[5], s[6]
        w("     <Trackpoint>")
        w(f"<Time>{_iso(ts)}</Time>")
        if dist is not None:
            w(f"<DistanceMeters>{float(dist):.1f}</DistanceMeters>")
        if hr:
            w(f"<HeartRateBpm><Value>{int(round(hr))}</Value></HeartRateBpm>")
        if cad is not None:
            w(f"<Cadence>{min(int(round(cad)), 254)}</Cadence>")
        if speed is not None or power is not None:
            w("<Extensions><ns3:TPX>")
            if speed is not None:
                w(f"<ns3:Speed>{float(speed) / 3.6:.3f}</ns3:Speed>")
            if power is not None:
                w(f"<ns3:Watts>{int(round(power))}</ns3:Watts>")
            w("</ns3:TPX></Extensions>")
        w("</Trackpoint>\n")
    w("    </Track>\n")
    w("   </Lap>\n")
    w(f"   <Notes>{escape('Elliptical – ' + str(summary.get('program', '')))}</Notes>\n")
    w("  </Activity>\n </Activities>\n</TrainingCenterDatabase>\n")
    return out.getvalue()


def build_csv(summary: dict[str, Any], samples: list[list]) -> str:
    """Every sample, local time, plus resistance / target level / segment."""
    out = io.StringIO()
    wr = csv.writer(out)
    wr.writerow(["time_local", *SAMPLE_FIELDS[1:], "program"])
    program = summary.get("program", "")
    for s in samples:
        t = dt_util.as_local(datetime.fromtimestamp(s[0], timezone.utc)).strftime("%Y-%m-%d %H:%M:%S")
        wr.writerow([t, *["" if v is None else v for v in s[1:]], program])
    rec = summary.get("recovery") or {}
    if rec.get("series") and rec.get("stop_ts"):
        # heart rate for the 2 minutes after the pedals stopped, one row per reading
        blank = [""] * (len(SAMPLE_FIELDS) - 3)
        for sec, hr in rec["series"]:
            t = dt_util.as_local(datetime.fromtimestamp(rec["stop_ts"] + sec, timezone.utc)).strftime("%Y-%m-%d %H:%M:%S")
            wr.writerow([t, "", hr, *blank, "recovery"])
    return out.getvalue()


class SessionArchive:
    """Keeps every session's samples on disk and an index of summaries."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.hass = hass
        self.dir = Path(hass.config.path(DOMAIN, entry_id))
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry_id}.sessions")
        self.sessions: list[dict[str, Any]] = []  # summaries, oldest first
        # destination ("local" / "nextcloud") -> session ids not yet exported there
        self.pending: dict[str, list[str]] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.sessions = data.get("sessions", [])
        pending = data.get("pending", {})
        if isinstance(pending, list):  # 1.2.0 stored the Nextcloud queue only
            pending = {"nextcloud": pending}
        self.pending = {k: list(v) for k, v in pending.items()}
        for s in self.sessions:  # 1.2.0 marked uploads with "uploaded"
            if s.pop("uploaded", False):
                s.setdefault("exported", {})["nextcloud"] = True

    def _save(self) -> None:
        self._store.async_delay_save(lambda: {"sessions": self.sessions, "pending": self.pending}, 1)

    async def async_flush_now(self) -> None:
        await self._store.async_save({"sessions": self.sessions, "pending": self.pending})

    # ---- files (run in executor)
    def _write(self, name: str, payload: Any) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / f".{name}.tmp"
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.dir / name)

    def _read(self, name: str) -> Any:
        p = self.dir / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def _remove(self, name: str) -> None:
        (self.dir / name).unlink(missing_ok=True)

    # ---- in-progress session (survives restarts)
    async def async_save_current(self, samples: list[list]) -> None:
        await self.hass.async_add_executor_job(self._write, "current.json", samples)

    async def async_load_current(self) -> list[list]:
        return await self.hass.async_add_executor_job(self._read, "current.json") or []

    async def async_clear_current(self) -> None:
        await self.hass.async_add_executor_job(self._remove, "current.json")

    # ---- finished sessions
    async def async_add(self, summary: dict[str, Any], samples: list[list], destinations: list[str]) -> None:
        await self.hass.async_add_executor_job(self._write, f"{summary['id']}.json", samples)
        self.sessions = [s for s in self.sessions if s["id"] != summary["id"]] + [summary]
        for dest in destinations:
            queue = self.pending.setdefault(dest, [])
            if summary["id"] not in queue:
                queue.append(summary["id"])
        self._save()

    def queue_missing(self, dest: str) -> None:
        """Queue every session not yet exported to `dest` (e.g. a newly enabled one)."""
        queue = self.pending.setdefault(dest, [])
        for s in self.sessions:
            if not s.get("exported", {}).get(dest) and s["id"] not in queue:
                queue.append(s["id"])
        self._save()

    def write_export(self, folder: str, files: dict[str, tuple[bytes, str]]) -> None:
        """Write export files into a local folder (executor)."""
        target = Path(folder)
        target.mkdir(parents=True, exist_ok=True)
        for name, (content, _ctype) in files.items():
            tmp = target / f".{name}.tmp"
            tmp.write_bytes(content)
            os.replace(tmp, target / name)

    async def async_samples(self, session_id: str) -> list[list]:
        if not any(s["id"] == session_id for s in self.sessions):
            return []
        return await self.hass.async_add_executor_job(self._read, f"{session_id}.json") or []

    def summary(self, session_id: str) -> dict[str, Any] | None:
        return next((s for s in self.sessions if s["id"] == session_id), None)

    def mark_exported(self, session_id: str, dest: str) -> None:
        queue = self.pending.get(dest, [])
        if session_id in queue:
            queue.remove(session_id)
        s = self.summary(session_id)
        if s is not None:
            s.setdefault("exported", {})[dest] = True
        self._save()
