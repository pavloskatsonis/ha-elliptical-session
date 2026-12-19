"""Recording, archive, TCX/CSV export, Nextcloud upload and the history websocket."""

from __future__ import annotations

import base64
import csv
import io
import xml.etree.ElementTree as ET

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.elliptical_session.archive import build_csv, build_tcx

NS = {"t": "http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2",
      "x": "http://www.garmin.com/xmlschemas/ActivityExtension/v2"}


async def _ride(hass, c, ftms, seconds: int, start_at: int = 0) -> None:
    """Simulate `seconds` of riding: console clock, sensors, one sample per second."""
    for i in range(seconds):
        t = start_at + i + 1
        ftms.set("time", t)
        ftms.set("cadence", 60 + i % 5)
        ftms.set("power", 120 + i % 7)
        ftms.set("speed", 9.5)
        ftms.set("distance", round(t * 2.6))
        ftms.set("energy", t // 10)
        hass.states.async_set(ftms.hr_entity, str(110 + i // 10))
        await hass.async_block_till_done()
        await c._sample_tick()


async def test_session_is_recorded_and_archived(hass: HomeAssistant, setup) -> None:
    c, ftms = setup
    await c.async_start()
    await _ride(hass, c, ftms, 90)
    await c.async_stop()
    await hass.async_block_till_done()
    assert len(c.archive.sessions) == 1
    s = c.archive.sessions[0]
    assert s["program"] == "Rolling hills" and s["active_seconds"] == 90
    assert s["distance_m"] == 234 and s["energy_console_kcal"] == 9
    # no body data configured: the estimate is the work-based one alone
    assert s["energy_kcal"] == s["energy_work_kcal"] == 12 and s["energy_hr_kcal"] is None
    assert s["hr_avg"] == 114 and s["hr_max"] == 118
    assert s["cadence_avg"] == 62 and s["power_max"] == 126
    samples = await c.archive.async_samples(s["id"])
    assert len(samples) == 90 and samples[-1][1] == 90
    assert hass.states.get("sensor.elliptical_session").attributes["sessions"] == 1
    attrs = hass.states.get("sensor.elliptical_session").attributes
    assert attrs["exports"] == [] and attrs["export_status"] == {}


async def test_short_session_not_archived(hass: HomeAssistant, setup) -> None:
    c, ftms = setup
    await c.async_start()
    await _ride(hass, c, ftms, 20)
    await c.async_stop()
    assert c.archive.sessions == []


async def test_samples_survive_restart(hass: HomeAssistant, setup) -> None:
    c, ftms = setup
    await c.async_start()
    await _ride(hass, c, ftms, 30)
    await c._checkpoint_tick()
    assert await hass.config_entries.async_reload(c.entry.entry_id)
    await hass.async_block_till_done()
    c2 = hass.config_entries.async_get_entry(c.entry.entry_id).runtime_data
    assert c2.state == "running" and len(c2.samples) == 30
    await _ride(hass, c2, ftms, 40, start_at=30)
    await c2.async_stop()
    assert c2.archive.sessions[0]["samples"] == 70


def test_tcx_and_csv() -> None:
    summary = {
        "id": "1", "start": 1765465500.0, "program": "Intervals & more", "active_seconds": 3,
        "distance_m": 8, "energy_kcal": 1, "hr_avg": 120, "hr_max": 125, "cadence_avg": 61,
        "speed_max_kmh": 9.7,
    }
    samples = [
        [1765465501.0, 1, 118, 60, 130, 9.5, 2.6, 0, 7, 7, 0],
        [1765465502.0, 2, None, 61, 131, 9.6, 5.2, 0, 7, 7, 0],
        [1765465503.0, 3, 125, 62, None, 9.7, 7.8, 1, 8, 8, 0],
    ]
    root = ET.fromstring(build_tcx(summary, samples))
    lap = root.find("t:Activities/t:Activity/t:Lap", NS)
    # TCX schema order inside a Lap
    order = [el.tag.split("}")[1] for el in lap]
    assert order == ["TotalTimeSeconds", "DistanceMeters", "MaximumSpeed", "Calories", "AverageHeartRateBpm",
                     "MaximumHeartRateBpm", "Intensity", "Cadence", "TriggerMethod", "Track"]
    pts = lap.findall("t:Track/t:Trackpoint", NS)
    assert len(pts) == 3
    assert [el.tag.split("}")[1] for el in pts[0]] == ["Time", "DistanceMeters", "HeartRateBpm", "Cadence", "Extensions"]
    assert pts[1].find("t:HeartRateBpm", NS) is None
    assert pts[0].find("t:Extensions/x:TPX/x:Watts", NS).text == "130"
    assert pts[2].find("t:Extensions/x:TPX/x:Watts", NS) is None
    assert root.find("t:Activities/t:Activity/t:Notes", NS).text == "Elliptical – Intervals & more"
    rows = list(csv.reader(io.StringIO(build_csv(summary, samples))))
    assert rows[0][:3] == ["time_local", "elapsed_s", "heart_rate"] and rows[0][-1] == "program"
    assert len(rows) == 4 and rows[2][2] == "" and rows[3][-1] == "Intervals & more"


# ---------------------------------------------------------------- Nextcloud

class FakeNextcloud:
    """Just enough WebDAV: PROPFIND, MKCOL, PUT, with basic auth."""

    def __init__(self, password: str = "secret") -> None:
        self.password = password
        self.files: dict[str, bytes] = {}
        self.dirs: set[str] = set()
        app = web.Application()
        app.router.add_route("*", "/remote.php/dav/files/{user}/{path:.*}", self.handle)
        app.router.add_route("*", "/remote.php/dav/files/{user}", self.handle)
        self.server = TestServer(app)

    @property
    def url(self) -> str:
        return str(self.server.make_url("")).rstrip("/")

    async def handle(self, request: web.Request) -> web.Response:
        auth = request.headers.get("Authorization", "")
        if auth != "Basic " + base64.b64encode(f"athlete:{self.password}".encode()).decode():
            return web.Response(status=401)
        path = request.match_info.get("path", "")
        if request.method == "PROPFIND":
            return web.Response(status=207)
        if request.method == "MKCOL":
            if path in self.dirs:
                return web.Response(status=405)
            self.dirs.add(path)
            return web.Response(status=201)
        if request.method == "PUT":
            parent = path.rsplit("/", 1)[0]
            if parent not in self.dirs:
                return web.Response(status=409)
            self.files[path] = await request.read()
            return web.Response(status=201)
        return web.Response(status=405)


@pytest.fixture
async def nextcloud(socket_enabled):
    nc = FakeNextcloud()
    await nc.server.start_server()
    yield nc
    await nc.server.close()


async def _configure(hass, c, url, password, ftms, formats=("tcx", "csv"), dests=("nextcloud",), local_dir=None):
    result = await hass.config_entries.options.async_init(c.entry.entry_id)
    export = {"export_formats": list(formats), "export_destinations": list(dests)}
    if local_dir:
        export["local_dir"] = local_dir
    nc = {"nc_url": url, "nc_user": "athlete", "nc_password": password,
          "nc_folder": "Fitness/Elliptical", "nc_skip_hostname": False} if url else {}
    return await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "hr_entity": ftms.hr_entity, "max_hr": 185, "disconnect_minutes": 5,
            "auto_connect": True, "auto_start": True, "export": export, "nextcloud": nc,
        },
    )


async def test_options_validate_nextcloud(hass: HomeAssistant, setup, nextcloud) -> None:
    c, ftms = setup
    bad = await _configure(hass, c, nextcloud.url, "wrong", ftms)
    assert bad["type"] is FlowResultType.FORM and bad["errors"] == {"base": "invalid_auth"}
    nope = await _configure(hass, c, "http://127.0.0.1:9", "secret", ftms)
    assert nope["errors"] == {"base": "cannot_connect"}
    ok = await _configure(hass, c, nextcloud.url, "secret", ftms)
    assert ok["type"] is FlowResultType.CREATE_ENTRY
    assert {"Fitness", "Fitness/Elliptical"} <= nextcloud.dirs, "folder created on save"
    await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry(c.entry.entry_id)
    assert entry.options["nc_password"] == "secret"
    # editing again with the password left empty keeps it
    again = await _configure(hass, c, nextcloud.url, "", ftms)
    assert again["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.config_entries.async_get_entry(c.entry.entry_id).options["nc_password"] == "secret"


async def test_upload_after_stop_and_retry(hass: HomeAssistant, setup, nextcloud) -> None:
    c, ftms = setup
    assert (await _configure(hass, c, nextcloud.url, "secret", ftms))["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    c = hass.config_entries.async_get_entry(c.entry.entry_id).runtime_data

    nextcloud.password = "changed"  # server rejects us for now
    await c.async_start()
    await _ride(hass, c, ftms, 75)
    await c.async_stop()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert c.archive.pending["nextcloud"] and nextcloud.files == {}
    assert c.export_status["nextcloud"] == "error: invalid_auth"
    assert hass.states.get("sensor.elliptical_session").attributes["export_status"] == {"nextcloud": "error: invalid_auth"}

    nextcloud.password = "secret"  # fixed: the hourly retry picks it up
    await c._upload_tick()
    await hass.async_block_till_done()
    assert c.archive.pending["nextcloud"] == [] and c.export_status["nextcloud"] == "ok"
    names = sorted(nextcloud.files)
    assert len(names) == 2 and names[0].startswith("Fitness/Elliptical/") and names[0].endswith("Rolling hills.csv")
    assert names[1].endswith(".tcx")
    tcx = ET.fromstring(nextcloud.files[names[1]])
    assert len(tcx.findall(".//t:Trackpoint", NS)) == 75
    assert c.archive.sessions[0]["exported"] == {"nextcloud": True}


async def test_history_websocket(hass: HomeAssistant, setup, hass_ws_client) -> None:
    c, ftms = setup
    for start in (0, 200):
        await c.async_start()
        await _ride(hass, c, ftms, 65, start_at=start)
        await c.async_stop()
        c.session["end_ts"] -= 3600  # outside the auto-start cooldown
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "elliptical_session/sessions"})
    res = await ws.receive_json()
    assert res["success"] and res["result"]["total"] == 2
    newest = res["result"]["sessions"][0]
    await ws.send_json({"id": 2, "type": "elliptical_session/session", "session_id": newest["id"]})
    res = await ws.receive_json()
    assert res["success"] and len(res["result"]["samples"]) == 65
    await ws.send_json({"id": 3, "type": "elliptical_session/session", "session_id": "nope"})
    assert not (await ws.receive_json())["success"]


async def test_sessions_before_nextcloud_are_uploaded_later(hass: HomeAssistant, setup, nextcloud) -> None:
    c, ftms = setup
    await c.async_start()
    await _ride(hass, c, ftms, 70)
    await c.async_stop()
    assert c.archive.pending == {}  # no destinations yet
    assert (await _configure(hass, c, nextcloud.url, "secret", ftms))["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    c = hass.config_entries.async_get_entry(c.entry.entry_id).runtime_data
    assert len(nextcloud.files) == 2 and c.archive.pending["nextcloud"] == [] and c.export_status["nextcloud"] == "ok"


# ---------------------------------------------------------------- export choices

async def test_local_tcx_only(hass: HomeAssistant, setup, tmp_path) -> None:
    c, ftms = setup
    target = tmp_path / "exports" / "elliptical"
    res = await _configure(hass, c, None, None, ftms, formats=("tcx",), dests=("local",), local_dir=str(target))
    assert res["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    c = hass.config_entries.async_get_entry(c.entry.entry_id).runtime_data
    await c.async_start()
    await _ride(hass, c, ftms, 65)
    await c.async_stop()
    await hass.async_block_till_done(wait_background_tasks=True)
    files = sorted(p.name for p in target.iterdir())
    assert len(files) == 1 and files[0].endswith("Rolling hills.tcx")
    assert c.export_status == {"local": "ok"} and c.archive.sessions[0]["exported"] == {"local": True}
    attrs = hass.states.get("sensor.elliptical_session").attributes
    assert attrs["exports"] == ["local"]


async def test_csv_to_both(hass: HomeAssistant, setup, nextcloud, tmp_path) -> None:
    c, ftms = setup
    res = await _configure(hass, c, nextcloud.url, "secret", ftms, formats=("csv",),
                           dests=("local", "nextcloud"), local_dir=str(tmp_path))
    assert res["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    c = hass.config_entries.async_get_entry(c.entry.entry_id).runtime_data
    await c.async_start()
    await _ride(hass, c, ftms, 65)
    await c.async_stop()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [p.suffix for p in tmp_path.iterdir()] == [".csv"]
    assert len(nextcloud.files) == 1 and next(iter(nextcloud.files)).endswith(".csv")
    assert c.archive.sessions[0]["exported"] == {"local": True, "nextcloud": True}


async def test_export_choices_are_validated(hass: HomeAssistant, setup, tmp_path) -> None:
    c, ftms = setup
    res = await _configure(hass, c, None, None, ftms, dests=("nextcloud",))
    assert res["errors"] == {"base": "nextcloud_missing"}
    res = await _configure(hass, c, None, None, ftms, dests=("local",), local_dir="relative/path")
    assert res["errors"] == {"base": "local_dir"}
    res = await _configure(hass, c, None, None, ftms, formats=(), dests=("local",), local_dir=str(tmp_path))
    assert res["errors"] == {"base": "no_formats"}
    res = await _configure(hass, c, None, None, ftms, formats=(), dests=())
    assert res["type"] is FlowResultType.CREATE_ENTRY  # no exports at all is fine


async def test_enabling_local_later_exports_old_sessions(hass: HomeAssistant, setup, tmp_path) -> None:
    c, ftms = setup
    await c.async_start()
    await _ride(hass, c, ftms, 65)
    await c.async_stop()
    res = await _configure(hass, c, None, None, ftms, dests=("local",), local_dir=str(tmp_path))
    assert res["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert sorted(p.suffix for p in tmp_path.iterdir()) == [".csv", ".tcx"]


async def test_1_2_0_data_is_migrated(hass: HomeAssistant, ftms, ble, monkeypatch, hass_storage) -> None:
    """Old archive (pending list + 'uploaded') and old options (Nextcloud without export keys)."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from custom_components.elliptical_session import controller as ctl

    async def no_export(self):
        return None

    monkeypatch.setattr(ctl.SessionController, "async_export_pending", no_export)
    entry = MockConfigEntry(
        domain="elliptical_session", unique_id=ftms.device_id, data={"device_id": ftms.device_id},
        options={"max_hr": 185, "disconnect_minutes": 5, "nc_url": "https://nc", "nc_user": "u", "nc_password": "p"},
    )
    entry.add_to_hass(hass)
    hass_storage[f"elliptical_session.{entry.entry_id}.sessions"] = {
        "version": 1, "key": "x",
        "data": {"sessions": [{"id": "1", "start": 1.0, "program": "Stairs", "uploaded": True},
                              {"id": "2", "start": 2.0, "program": "Stairs"}],
                 "pending": ["2"]},
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    c = entry.runtime_data
    assert c.export_destinations == ["nextcloud"] and c.export_formats == ["tcx", "csv"]
    assert c.archive.pending == {"nextcloud": ["2"]}
    assert c.archive.sessions[0]["exported"] == {"nextcloud": True} and "uploaded" not in c.archive.sessions[0]
