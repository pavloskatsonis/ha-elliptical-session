/*
 * elliptical-card.js — dashboard card for the Elliptical Session integration.
 * Served and registered by the integration itself; no resource to add.
 *
 *   type: custom:elliptical-card
 *   entity: sensor.elliptical_session   # optional, found automatically
 *   title: Elliptical                   # optional
 *   graph: true                         # optional, session graphs
 */

const CARD_VERSION = "2.10.0";
const DOMAIN = "elliptical_session";
const MAX_LEVEL = 32;

const fmtTime = (s) => {
  s = Math.max(0, Math.round(s || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return h
    ? `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}`
    : `${m}:${String(sec).padStart(2, "0")}`;
};

// green (easy) -> yellow -> red (hard)
// Zones 0-5 by % of max heart rate (bounds come from the integration)
const ZONES = [
  { name: "Rest", color: "#90a4ae" },
  { name: "Very light", color: "#78909c" },
  { name: "Light", color: "#29b6f6" },
  { name: "Moderate", color: "#66bb6a" },
  { name: "Hard", color: "#ffa726" },
  { name: "Maximum", color: "#ef5350" },
];
const HR_PROGRAM = "Heart rate";

// Series colours: reference categorical slots (red, blue, orange, violet),
// light and dark steps. Each sits in its own panel, so identity never rests on hue.
const SERIES = {
  light: { hr: "#ec4647", cad: "#257de0", pow: "#f47230", res: "#6a4ce2" },
  dark: { hr: "#eb6263", cad: "#338ced", pow: "#e76624", res: "#9887ef" },
};
const GW = 600; // graph viewBox width
const GH = 52; // graph panel height (px and viewBox units)
const niceCeil = (v, step) => Math.max(step, Math.ceil(v / step) * step);
const fmtClock = (ms) => fmtTime(Math.max(0, ms) / 1000);

const levelColor = (lvl) => {
  const t = Math.min(1, Math.max(0, (lvl - 1) / (MAX_LEVEL * 0.75)));
  return `hsl(${Math.round(130 - 130 * t)}, 70%, 48%)`;
};

class EllipticalCard extends HTMLElement {
  setConfig(config) {
    this._config = { title: "Elliptical", ...(config || {}) };
    this._e = {};
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      this.shadowRoot.addEventListener("click", (ev) => this._onClick(ev));
      const hover = (ev) => this._onHover(ev);
      this.shadowRoot.addEventListener("pointermove", hover);
      this.shadowRoot.addEventListener("pointerdown", hover);
      this.addEventListener("pointerleave", () => {
        if (this._hoverF != null) {
          this._hoverF = null;
          this._scheduleRender();
        }
      });
    }
    this._sig = null;
    if (this._hass) this._render();
  }

  // Find the integration's session sensor and take every entity id from it.
  _resolve(hass) {
    let id = this._config.entity;
    if (!id || !hass.states[id]) {
      id = Object.keys(hass.states).find((k) => {
        const a = hass.states[k].attributes;
        return k.startsWith("sensor.") && a && a.card_version && a.entities && a.entry_id;
      });
    }
    this._sessionId = id;
    const a = (id && hass.states[id] && hass.states[id].attributes) || {};
    const e = a.entities || {};
    this._entryId = a.entry_id;
    this._e = {
      session: id,
      elapsed: e.elapsed,
      heart: e.heart_rate,
      calories: e.energy,
      program: e.program,
      duration: e.duration,
      lo: e.level_min,
      hi: e.level_max,
      hrTarget: e.hr_target,
      custom: e.custom_profile,
      start: e.start,
      pause: e.pause,
      stop: e.stop,
      resistance: e.ftms_resistance,
      resistanceSet: e.ftms_set_resistance,
      power: e.ftms_power,
      stepRate: e.ftms_step_rate,
      cadence: e.ftms_cadence,
      speed: e.ftms_speed,
      distance: e.ftms_distance,
      energy: e.ftms_energy,
      connection: e.ftms_connection,
    };
    for (const k of Object.keys(this._e)) if (!this._e[k]) delete this._e[k];
  }

  set hass(hass) {
    this._hass = hass;
    this._resolve(hass);
    const sig = Object.values(this._e)
      .map((id) => {
        const s = hass.states[id];
        return s ? `${s.state}|${s.last_updated}` : "-";
      })
      .join(";");
    if (sig !== this._sig) {
      this._sig = sig;
      this._render();
    }
    this._syncStream();
    this._syncHistory();
  }

  connectedCallback() {
    this._histKey = null;
    if (this._hass) this._syncStream();
  }

  disconnectedCallback() {
    this._stopStream();
    this._recTimer = clearInterval(this._recTimer);
  }

  // ---------- session history (graphs) ----------
  _graphIds() {
    const st = this._hass.states;
    return {
      hr: this._e.heart,
      cad: st[this._e.stepRate] ? this._e.stepRate : this._e.cadence,
      pow: this._e.power,
      res: this._e.resistance,
    };
  }

  _syncStream() {
    if (!this._hass || !this._config) return;
    const state = this._val("session");
    const sa = this._attrs();
    const startTs = Number(sa.session_start) || 0;
    if (!this.isConnected || this._config.graph === false || !state || state === "idle" || !startTs) {
      if (this._streamKey) {
        this._stopStream();
        this._series = null;
      }
      return;
    }
    const endTs = state === "finished" && Number(sa.session_end) > startTs ? Number(sa.session_end) : null;
    const ids = this._graphIds();
    const key = [startTs, endTs, ...Object.values(ids)].join("|");
    if (key === this._streamKey) return;

    this._stopStream();
    this._streamKey = key;
    this._series = { hr: [], cad: [], pow: [], res: [] };
    this._win = { start: startTs * 1000, end: endTs ? endTs * 1000 : null };
    const byId = {};
    for (const [k, id] of Object.entries(ids)) byId[id] = k;
    const msg = {
      type: "history/stream",
      entity_ids: Object.values(ids),
      start_time: new Date(startTs * 1000).toISOString(),
      minimal_response: true,
      no_attributes: true,
      significant_changes_only: false,
    };
    if (endTs) msg.end_time = new Date(endTs * 1000).toISOString();
    this._unsubP = this._hass.connection.subscribeMessage((m) => this._onStream(m, byId, key), msg);
    this._unsubP.catch((err) => console.warn("elliptical-card: history stream failed", err));
  }

  _stopStream() {
    if (this._unsubP) this._unsubP.then((u) => u && u()).catch(() => {});
    this._unsubP = null;
    this._streamKey = null;
  }

  _onStream(msg, byId, key) {
    if (key !== this._streamKey || !this._series || !msg || !msg.states) return;
    for (const [id, list] of Object.entries(msg.states)) {
      const k = byId[id];
      if (!k || !Array.isArray(list)) continue;
      const arr = this._series[k];
      let sorted = true;
      for (const e of list) {
        const t = Number(e.lu != null ? e.lu : e.lc) * 1000;
        if (!Number.isFinite(t)) continue;
        const v = parseFloat(e.s);
        if (arr.length && t < arr[arr.length - 1][0]) sorted = false;
        arr.push([t, Number.isFinite(v) ? v : null]);
      }
      if (!sorted) arr.sort((a, b) => a[0] - b[0]);
    }
    this._scheduleRender();
  }

  _scheduleRender() {
    if (this._raf) return;
    this._raf = requestAnimationFrame(() => {
      this._raf = null;
      this._render();
    });
  }

  // ---------- session history ----------
  _syncHistory() {
    const a = this._attrs();
    const count = Number(a.sessions) || 0;
    const key = `${count}|${this._histLimit || 10}|${a.nextcloud}|${(a.recovery || {}).phase}`;
    if (!this._hass || !this._entryId || key === this._histKey) return;
    this._histKey = key;
    if (!count) {
      this._history = [];
      return;
    }
    this._hass
      .callWS({ type: `${DOMAIN}/stats`, entry_id: this._entryId, weeks: 12 })
      .then((r) => {
        this._stats = r;
        this._scheduleRender();
      })
      .catch((e) => console.warn("elliptical-card: stats", e));
    this._hass
      .callWS({ type: `${DOMAIN}/sessions`, entry_id: this._entryId, limit: this._histLimit || 10 })
      .then((r) => {
        this._history = r.sessions || [];
        this._histTotal = r.total || this._history.length;
        this._scheduleRender();
      })
      .catch((e) => console.warn("elliptical-card: history", e));
  }

  async _openSession(id) {
    if (this._histView && this._histView.id === id) return;
    try {
      const r = await this._hass.callWS({ type: `${DOMAIN}/session`, entry_id: this._entryId, session_id: id });
      const series = { hr: [], cad: [], pow: [], res: [] };
      for (const x of r.samples || []) {
        const t = x[0] * 1000;
        series.hr.push([t, x[2]]);
        series.cad.push([t, x[3]]);
        series.pow.push([t, x[4]]);
        series.res.push([t, x[8]]);
      }
      const sm = r.summary;
      const last = r.samples && r.samples.length ? r.samples[r.samples.length - 1][0] : sm.end;
      this._histView = {
        id,
        series,
        win: { start: sm.start * 1000, end: (sm.end || last) * 1000 },
        hrBand: false,
        closable: true,
        sub: (() => {
          return this._kcalLine(sm.energy_kcal, sm.energy_work_kcal, sm.energy_hr_kcal, sm.energy_console_kcal);
        })(),
        zones: sm.zones_s || null,
        ef: sm.ef || null,
        label: `${this._fmtDay(sm.start)} · ${sm.program}${
          sm.recovery && sm.recovery.status === "done"
            ? ` · recovery −${sm.recovery.hrr1} / −${sm.recovery.hrr2} bpm${sm.recovery.grade ? ` (${sm.recovery.grade})` : ""}`
            : ""
        }`,
      };
      this._hoverF = null;
      this._render();
    } catch (e) {
      console.warn("elliptical-card: session", e);
    }
  }

  _fmtDay(ts) {
    const d = new Date(ts * 1000);
    return `${d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })} ${d.toLocaleTimeString(
      undefined,
      { hour: "2-digit", minute: "2-digit" }
    )}`;
  }

  _historyList() {
    const list = this._history || [];
    if (!list.length) return "";
    const a = this._attrs();
    const dests = Array.isArray(a.exports) ? a.exports : [];
    const status = a.export_status || {};
    const NAMES = { local: "local folder", nextcloud: "Nextcloud" };
    const ncLine = dests
      .map((d) => {
        const st = status[d] || "pending";
        if (st === "ok") return `<span class="ncok">saved to ${NAMES[d] || d}</span>`;
        if (st === "pending") return `<span>saving to ${NAMES[d] || d}…</span>`;
        return `<span class="ncerr">${NAMES[d] || d}: ${st.replace("error: ", "").replace(/_/g, " ")} · will retry</span>`;
      })
      .join(" · ");
    const rows = list
      .map((s) => {
        const km = s.distance_m != null ? `${(s.distance_m / 1000).toFixed(2)} km` : "";
        const kcal = s.energy_kcal != null ? `${s.energy_kcal} kcal` : "";
        const hr = s.hr_avg ? `♥ ${s.hr_avg}` : "";
        const rc = s.recovery && s.recovery.status === "done" ? `<span title="heart-rate recovery, 1 min">↓${s.recovery.hrr1}</span>` : "";
        const meta = [fmtTime(s.active_seconds), km, kcal, hr, rc].filter(Boolean).join(" · ");
        const sel = this._histView && this._histView.id === s.id ? "sel" : "";
        const missing = dests.filter((d) => !(s.exported && s.exported[d]));
        const wait = missing.length
          ? `<span class="hwait" title="not yet saved to ${missing.map((d) => NAMES[d] || d).join(" and ")}">⏳</span>`
          : "";
        return `<button class="hrow ${sel}" data-action="history" data-id="${s.id}">
            <span class="hd">${this._fmtDay(s.start)}</span>
            <span class="hp">${s.program}${wait}</span>
            <span class="hm">${meta}</span>
            ${s.zones_s ? `<span class="hz">${this._zoneStack(s.zones_s)}</span>` : ""}
          </button>`;
      })
      .join("");
    const more =
      (this._histTotal || 0) > list.length
        ? `<a class="lnk" data-action="history-more">show more (${this._histTotal - list.length})</a>`
        : "";
    return `
      <div class="hist">
        <div class="gtitle">History · ${this._histTotal || list.length} sessions ${ncLine ? "· " + ncLine : ""}</div>
        ${rows}
        ${more}
      </div>`;
  }

  _onHover(ev) {
    const g = ev.target && ev.target.closest ? ev.target.closest(".graphs") : null;
    if (!g) {
      if (this._hoverF != null) {
        this._hoverF = null;
        this._scheduleRender();
      }
      return;
    }
    const svg = g.querySelector("svg.gs");
    if (!svg) return;
    const r = svg.getBoundingClientRect();
    const f = Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width));
    if (f !== this._hoverF) {
      this._hoverF = f;
      this._scheduleRender();
    }
  }

  getCardSize() {
    return 9;
  }

  static getStubConfig() {
    return {};
  }

  // ---------- helpers ----------
  _st(key) {
    return this._hass && this._hass.states[this._e[key]];
  }
  _val(key) {
    const s = this._st(key);
    return s ? s.state : undefined;
  }
  _num(key, dflt = NaN) {
    const v = parseFloat(this._val(key));
    return Number.isFinite(v) ? v : dflt;
  }
  _ok(key) {
    const v = this._val(key);
    return v !== undefined && v !== "unavailable" && v !== "unknown";
  }
  _call(domain, service, data) {
    return this._hass.callService(domain, service, data);
  }
  _setNumber(key, value) {
    const id = this._e[key];
    const [domain] = id.split(".");
    return this._call(domain, "set_value", { entity_id: id, value });
  }

  _attrs() {
    const st = this._st("session");
    return (st && st.attributes) || {};
  }

  _model() {
    const a = this._attrs();
    const state = this._val("session") || "idle";
    const program = a.program || "Manual";
    const levels = Array.isArray(a.levels) ? a.levels : [];
    const total = Number(a.total_seconds) || 0;
    const elapsed = this._num("elapsed", 0);
    const n = levels.length;
    const active = state === "running" || state === "paused" || state === "waiting";
    const openEnded = program === "Manual" || program === HR_PROGRAM;
    const hasProgram = n > 0 && total > 0 && !openEnded;
    const segSec = hasProgram ? total / n : 0;
    const seg = hasProgram && state !== "idle" ? Math.min(Math.floor(elapsed / segSec), n - 1) : -1;
    const offset = Number(a.offset) || 0;
    return {
      state,
      program,
      levels: openEnded ? [] : levels,
      total,
      elapsed,
      n: openEnded ? 0 : n,
      active,
      hasProgram,
      segSec,
      seg,
      offset,
      connected: !!a.connected,
      connecting: !!a.connecting,
      autoConnect: a.auto_connect !== false,
      autoStart: a.auto_start !== false,
    };
  }

  // ---------- actions ----------
  _onClick(ev) {
    const el = ev.target.closest("[data-action]");
    if (!el || el.hasAttribute("disabled")) return;
    const action = el.dataset.action;
    const m = this._model();
    const press = (k) => this._call("button", "press", { entity_id: this._e[k] });

    switch (action) {
      case "start":
        return press("start");
      case "pause":
        return press("pause");
      case "stop":
        return press("stop");
      case "connect":
        return this._call(DOMAIN, "connect", { entry_id: this._entryId });
      case "level":
        // The integration decides: shift the program during a session, else set the level.
        return this._call(DOMAIN, "adjust_level", { entry_id: this._entryId, delta: Number(el.dataset.delta) });
      case "program":
        return this._call("select", "select_option", {
          entity_id: this._e.program,
          option: el.dataset.value,
        });
      case "duration": {
        const v = Math.max(0, Math.min(120, this._num("duration", 30) + Number(el.dataset.delta)));
        return this._setNumber("duration", v);
      }
      case "hr": {
        const key = el.dataset.key;
        const lim = [80, 200];
        const v = Math.max(lim[0], Math.min(lim[1], this._num(key, 120) + Number(el.dataset.delta)));
        return this._setNumber(key, v);
      }
      case "range": {
        const key = el.dataset.key;
        const v = Math.max(1, Math.min(MAX_LEVEL, this._num(key, 1) + Number(el.dataset.delta)));
        return this._setNumber(key, v);
      }
      case "chart":
        return this._editCustom(ev, el, m);
      case "history":
        return this._openSession(el.dataset.id);
      case "kcal-info":
        this._kcalInfo = !this._kcalInfo;
        return this._render();
      case "trends":
        this._showTrends = !this._showTrends;
        return this._render();
      case "history-close":
        this._histView = null;
        this._hoverF = null;
        return this._render();
      case "history-more":
        this._histLimit = (this._histLimit || 10) + 20;
        this._histKey = null;
        return this._syncHistory();
      case "segments": {
        const lv = m.levels.slice();
        if (Number(el.dataset.delta) > 0 && lv.length < 60) lv.push(lv.length ? lv[lv.length - 1] : 8);
        if (Number(el.dataset.delta) < 0 && lv.length > 1) lv.pop();
        return this._saveCustom(lv);
      }
    }
  }

  _editCustom(ev, el, m) {
    if (m.program !== "Custom" || m.active || !m.n) return;
    const r = el.getBoundingClientRect();
    const idx = Math.min(m.n - 1, Math.max(0, Math.floor(((ev.clientX - r.left) / r.width) * m.n)));
    const lvl = Math.min(MAX_LEVEL, Math.max(1, Math.round((1 - (ev.clientY - r.top) / r.height) * MAX_LEVEL)));
    const lv = m.levels.slice();
    lv[idx] = lvl;
    this._saveCustom(lv);
  }

  _saveCustom(levels) {
    let s = levels.join(",");
    if (s.length > 255) s = s.slice(0, s.lastIndexOf(",", 255));
    return this._call("text", "set_value", { entity_id: this._e.custom, value: s });
  }

  // ---------- rendering ----------
  _chart(m) {
    const W = 600;
    const H = 160;
    if (m.program === HR_PROGRAM) return this._hr(m, true);
    if (!m.n) {
      const pct = m.total ? Math.min(100, (m.elapsed / m.total) * 100) : 0;
      return `
        <div class="manual">
          <div>${m.program === "Custom" ? "Custom profile is empty – add bars below" : "Manual mode – set the level with − / +"}</div>
          ${m.total ? `<div class="bar"><div style="width:${pct}%"></div></div>` : ""}
        </div>`;
    }
    const bw = W / m.n;
    const gap = Math.min(3, bw * 0.15);
    const shift = m.state === "idle" ? 0 : m.offset;
    let bars = "";
    m.levels.forEach((lvl, i) => {
      const eff = Math.max(1, Math.min(MAX_LEVEL, lvl + shift));
      const h = (eff / MAX_LEVEL) * (H - 4);
      const cls = m.seg < 0 ? "" : i < m.seg ? "past" : i === m.seg ? "now" : "future";
      bars += `<rect class="${cls}" x="${i * bw + gap / 2}" y="${H - h}" width="${bw - gap}" height="${h}" rx="2" fill="${levelColor(eff)}"/>`;
    });
    let grid = "";
    for (const g of [8, 16, 24]) {
      const y = H - (g / MAX_LEVEL) * (H - 4);
      grid += `<line x1="0" x2="${W}" y1="${y}" y2="${y}" class="grid"/>`;
    }
    const x = m.seg >= 0 ? Math.min(W, (m.elapsed / m.total) * W) : -10;
    const editable = m.program === "Custom" && !m.active;
    const totalMin = Math.round(m.total / 60);
    return `
      <div class="chart ${editable ? "editable" : ""}">
        <div class="ylab">${[8, 16, 24, 32]
          .map((v) => `<span style="top:${H - (v / MAX_LEVEL) * (H - 4) - 6}px">${v}</span>`)
          .join("")}</div>
        <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" data-action="chart">
          ${grid}${bars}
          <line x1="${x}" x2="${x}" y1="0" y2="${H}" class="cursor"/>
        </svg>
      </div>
      <div class="xlab"><span>0'</span><span>${+(totalMin / 2).toFixed(1)}'</span><span>${totalMin}'</span></div>
      ${editable ? `<div class="hint">Tap the chart to set a bar's level ·
          <a data-action="segments" data-delta="-1">− bar</a>
          <a data-action="segments" data-delta="1">+ bar</a> · ${m.n} bars</div>` : ""}`;
  }

  _nextInfo(m) {
    if (!m.hasProgram || m.seg < 0 || m.state === "finished") return "";
    const shift = m.offset;
    const segTxt = `Segment ${m.seg + 1}/${m.n}`;
    if (m.seg >= m.n - 1) return `${segTxt} · last one`;
    const next = Math.max(1, Math.min(MAX_LEVEL, m.levels[m.seg + 1] + shift));
    const inS = (m.seg + 1) * m.segSec - m.elapsed;
    const cur = Math.max(1, Math.min(MAX_LEVEL, m.levels[m.seg] + shift));
    const arrow = next > cur ? "▲" : next < cur ? "▼" : "▶";
    return `${segTxt} · next ${arrow} level ${next} in ${fmtTime(inS)}`;
  }

  // Current heart rate, its zone colour and the session's avg/max
  _hrInfo() {
    const s = this._st("heart");
    const hr = this._ok("heart") ? this._num("heart") : NaN;
    const has = Number.isFinite(hr) && hr > 0;
    const a = (s && s.attributes) || {};
    const zone = has && a.zone != null ? Number(a.zone) : null;
    const zc = zone != null ? ZONES[zone].color : "var(--secondary-text-color)";
    const stats = [a.average != null ? `avg ${a.average}` : "", a.peak != null ? `max ${a.peak}` : ""]
      .filter(Boolean)
      .join(" · ");
    return { hr, has, a, zone, zc, stats };
  }

  // Outside the Heart rate program, heart rate takes Speed's tile (on FTMS ellipticals
  // speed is usually derived from cadence) once there is one, and stays for the session.
  _hrTile(m) {
    if (m.program === HR_PROGRAM) return false;
    const { has, a } = this._hrInfo();
    return has || a.average != null;
  }

  _hr(m, big) {
    const { hr, has, a, zone, zc } = this._hrInfo();
    const target = this._num("hrTarget", 120);
    if (!big && !this._hrTile(m)) return "";
    // Zone bounds in bpm come from the integration (% of max heart rate). Each zone
    // gets an equal-width segment; bpm is placed proportionally inside its zone.
    const mx = Number(a.max_heart_rate) || 185;
    const b =
      Array.isArray(a.zone_bounds) && a.zone_bounds.length === ZONES.length + 1
        ? a.zone_bounds.map(Number)
        : [0, 0.5, 0.6, 0.7, 0.8, 0.9, 1].map((f) => Math.round(f * mx));
    const pos = (bpm) => {
      const n = ZONES.length;
      if (bpm <= b[0]) return 0;
      if (bpm >= b[n]) return 100;
      let i = 0;
      while (i < n - 1 && bpm >= b[i + 1]) i++;
      return ((i + (bpm - b[i]) / (b[i + 1] - b[i])) / n) * 100;
    };
    const { stats } = this._hrInfo();
    const isProg = m.program === HR_PROGRAM;
    const segs = ZONES.map(
      (z, i) => `<div class="zseg ${zone === i ? "on" : ""}" style="background:${z.color}" title="${b[i]}–${b[i + 1]} bpm"><span>Z${i}</span></div>`
    ).join("");
    const band = isProg
      ? `<div class="tband" style="left:${pos(target - 5)}%;width:${pos(target + 5) - pos(target - 5)}%"></div>`
      : "";
    const marker = has ? `<div class="hrmark" style="left:${pos(hr)}%"></div>` : "";
    const step = (key, d, label) =>
      `<button class="mini" data-action="hr" data-key="${key}" data-delta="${d}">${label}</button>`;
    return `
      <div class="hr ${big ? "hrbig" : ""}">
        ${
          big
            ? `<div class="hrtop">
                <span class="hrv" style="color:${zc}"><ha-icon icon="mdi:heart-pulse"></ha-icon>${has ? Math.round(hr) : "–"}</span><small>bpm</small>
                ${has ? "" : `<span class="zt">waiting for heart rate…</span>`}
                <span class="hrstats">${stats}</span>
              </div>`
            : ""
        }
        ${
          big
            ? `<div class="zones">${segs}${band}${marker}</div>`
            : `<div class="hrline"><div class="zones">${segs}${band}${marker}</div><span class="hrstats">${stats}</span></div>`
        }
        ${
          big
            ? `<div class="hrctl">
                <span class="lbl">Target</span>${step("hrTarget", -2, "−")}
                <span class="val">${target} bpm</span>${step("hrTarget", 2, "+")}
                <span class="note">±5 bpm · level adjusts every 30 s after 2:00</span>
              </div>
              ${has ? "" : `<div class="note">No heart rate yet. Start a workout on the band, which only broadcasts heart rate during one.</div>`}`
            : ""
        }
      </div>`;
  }

  // value of a step-held series at time t (last sample at or before t)
  _valueAt(arr, t) {
    let lo = 0;
    let hi = arr.length - 1;
    let ans = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (arr[mid][0] <= t) {
        ans = mid;
        lo = mid + 1;
      } else hi = mid - 1;
    }
    return ans < 0 ? null : arr[ans][1];
  }

  _liveView(m) {
    if (!this._series || !this._win) return null;
    return {
      series: this._series,
      win: this._win,
      hrBand: m.program === HR_PROGRAM,
      label: `Session · ${m.state === "finished" ? "last session" : "live"}`,
      zones: (() => {
        const st = this._st("heart");
        const z = st && st.attributes && st.attributes.zone_seconds;
        if (z) return z;
        const last = (this._history || [])[0];
        return m.state === "finished" && last ? last.zones_s || null : null;
      })(),
      sub: (() => {
        const st = this._st("calories");
        if (!st || !this._ok("calories")) return "";
        const a = st.attributes || {};
        return this._kcalLine(Math.round(Number(st.state)), a.from_work, a.from_heart_rate, a.console);
      })(),
    };
  }

  _graph(m, view) {
    if (!view) return "";
    const t0 = view.win.start;
    const t1 = Math.max(view.win.end || Date.now(), t0 + 60000);
    const span = t1 - t0;
    const x = (t) => ((Math.min(Math.max(t, t0), t1) - t0) / span) * GW;
    const dark = !!(this._hass.themes && this._hass.themes.darkMode);
    const C = SERIES[dark ? "dark" : "light"];
    const isHr = view.hrBand;
    const target = this._num("hrTarget", 120);
    const hoverT = this._hoverF != null ? t0 + this._hoverF * span : null;
    const rateLabel = this._graphIds().cad === this._e.stepRate ? "Steps" : "Cadence";

    const panels = [
      { k: "hr", label: "Heart rate", unit: "bpm" },
      { k: "cad", label: rateLabel, unit: "/min", stats: true },
      { k: "pow", label: "Power", unit: "W", stats: true },
      { k: "res", label: "Resistance", unit: "", step: true },
    ];

    const body = panels
      .map((pn) => {
        const raw = view.series[pn.k] || [];
        // samples inside the window, plus the value carried in at t0
        const pts = [];
        const carry = this._valueAt(raw, t0);
        if (carry != null) pts.push([t0, carry]);
        for (const p of raw) if (p[0] > t0 && p[0] <= t1) pts.push(p);
        const vals = pts.map((p) => p[1]).filter((v) => v != null);
        // Time-weighted average and max, leaving out stops (0) and gaps
        let avg = null;
        let max = null;
        if (pn.stats) {
          let sum = 0;
          let dur = 0;
          for (let i = 0; i < pts.length; i++) {
            const v = pts[i][1];
            if (v == null || !(v > 0)) continue;
            const dt = (i + 1 < pts.length ? pts[i + 1][0] : t1) - pts[i][0];
            sum += v * dt;
            dur += dt;
            if (max == null || v > max) max = v;
          }
          if (dur > 0) avg = sum / dur;
        }

        let lo;
        let hi;
        if (pn.k === "hr") {
          const ext = isHr ? [target - 5, target + 5] : [];
          const all = vals.concat(ext);
          lo = all.length ? Math.floor((Math.min(...all) - 5) / 10) * 10 : 60;
          hi = all.length ? Math.ceil((Math.max(...all) + 5) / 10) * 10 : 160;
          if (hi - lo < 30) hi = lo + 30;
        } else if (pn.k === "res") {
          lo = 0;
          hi = Math.max(16, niceCeil(vals.length ? Math.max(...vals) : 0, 4));
        } else {
          lo = 0;
          hi = niceCeil((vals.length ? Math.max(...vals) : 0) * 1.1, pn.k === "pow" ? 50 : 20);
        }
        const y = (v) => GH - 2 - ((v - lo) / (hi - lo)) * (GH - 4);

        // downsample long sessions to ~1 point per viewBox unit
        let draw = pts;
        if (pts.length > GW * 2 && !pn.step) {
          const buckets = new Map();
          for (const [t, v] of pts) {
            const b = Math.round(x(t));
            if (v == null) {
              buckets.set(b, null);
              continue;
            }
            const cur = buckets.get(b);
            if (cur === null) continue;
            if (cur) {
              cur.s += v;
              cur.n += 1;
            } else buckets.set(b, { t, s: v, n: 1 });
          }
          draw = [...buckets.entries()].map(([b, c]) => (c === null ? [t0 + (b / GW) * span, null] : [c.t, c.s / c.n]));
        }

        // path with gaps at unknown values, held to the end of the window
        let d = "";
        let area = "";
        let pen = false;
        let lastX = 0;
        let lastY = 0;
        let segStart = 0;
        const closeArea = () => {
          if (pn.step && pen) area += `M${segStart},${GH} ${d.slice(d.lastIndexOf("M") + 1)} L${lastX},${GH} Z `;
        };
        for (const [t, v] of draw) {
          const X = x(t).toFixed(1);
          if (v == null) {
            if (pen) {
              d += pn.step ? ` H${X}` : "";
              lastX = X;
              closeArea();
            }
            pen = false;
            continue;
          }
          const Y = y(v).toFixed(1);
          if (!pen) {
            d += `M${X},${Y}`;
            segStart = X;
            pen = true;
          } else d += pn.step ? ` H${X} V${Y}` : ` L${X},${Y}`;
          lastX = X;
          lastY = Y;
        }
        if (pen) {
          const endX = x(t1).toFixed(1);
          d += pn.step ? ` H${endX}` : ` L${endX},${lastY}`;
          lastX = endX;
          closeArea();
        }

        const band =
          pn.k === "hr" && isHr
            ? `<rect class="tb" x="0" width="${GW}" y="${y(target + 5)}" height="${Math.max(1, y(target - 5) - y(target + 5))}"/>`
            : "";
        const cross = hoverT != null ? `<line class="gx" x1="${x(hoverT)}" x2="${x(hoverT)}" y1="0" y2="${GH}"/>` : "";
        const shown = hoverT != null ? this._valueAt(raw, hoverT) : vals.length ? this._valueAt(raw, t1) : null;
        const valTxt = shown == null ? "–" : `${Math.round(shown)}${pn.unit ? ` <small>${pn.unit}</small>` : ""}`;
        const statTxt = avg != null ? `<span class="gst">avg ${Math.round(avg)} · max ${Math.round(max)}</span>` : "";
        const avgLine = avg != null ? `<line class="gavg" stroke="${C[pn.k]}" x1="0" x2="${GW}" y1="${y(avg).toFixed(1)}" y2="${y(avg).toFixed(1)}"/>` : "";
        return `
          <div class="gp">
            <div class="gh">
              <span class="key" style="background:${C[pn.k]}"></span>
              <span class="gl">${pn.label}</span>
              <span class="gv">${valTxt}</span>
              ${statTxt}
              <span class="gr">${lo}–${hi}</span>
            </div>
            <svg class="gs" viewBox="0 0 ${GW} ${GH}" preserveAspectRatio="none" style="height:${GH}px">
              <line class="gmid" x1="0" x2="${GW}" y1="${GH / 2}" y2="${GH / 2}"/>
              ${band}
              ${area ? `<path d="${area}" fill="${C[pn.k]}" opacity=".16"/>` : ""}
              ${avgLine}
              ${d ? `<path d="${d}" fill="none" stroke="${C[pn.k]}" class="gline"/>` : ""}
              ${cross}
            </svg>
          </div>`;
      })
      .join("");

    const mid = hoverT != null ? `<b>${fmtClock(hoverT - t0)}</b>` : fmtClock(span / 2);
    return `
      <div class="graphs">
        <div class="gtitle">${view.label}${
          view.closable ? ` · <a class="lnk" data-action="history-close">back to ${this._series ? "current" : "list"}</a>` : ""
        }</div>
        ${view.sub || ""}
        ${
          view.zones
            ? `<div class="gzones">${this._zoneStack(view.zones, true)}${
                view.ef ? `<span class="gsub" title="average power ÷ average heart rate">${view.ef.toFixed(2)} W/bpm</span>` : ""
              }</div>`
            : ""
        }
        ${body}
        <div class="gt"><span>0:00</span><span>${mid}</span><span>${fmtClock(span)}</span></div>
      </div>`;
  }

  _recoveryLive(m) {
    const r = this._attrs().recovery;
    return !!r && (r.phase === "waiting" || r.phase === "measuring") && m.state === "finished";
  }

  // Heart-rate recovery after a session (the integration measures it; see recovery.py)
  _recovery(m) {
    const r = this._attrs().recovery;
    const live = this._recoveryLive(m);
    if (live && !this._recTimer) this._recTimer = setInterval(() => this._render(), 1000);
    if (!live && this._recTimer) this._recTimer = clearInterval(this._recTimer);
    if (!r || m.state !== "finished") return "";
    const { hr, has, zc } = this._hrInfo();
    const hrNow = has ? `<span class="rhr" style="color:${zc}">${Math.round(hr)}<small> bpm</small></span>` : "";
    // the browser's clock may differ a little from Home Assistant's
    const left = Math.min(120, Math.max(0, Math.ceil(Number(r.until || 0) - Date.now() / 1000)));
    if (r.phase === "waiting")
      return `<div class="rec"><ha-icon icon="mdi:heart-pulse"></ha-icon>
        <span class="rt"><b>Recovery</b> · stop pedalling and stand still. The 2 minutes start when the pedals stop.</span>${hrNow}</div>`;
    if (r.phase === "measuring")
      return `<div class="rec"><ha-icon icon="mdi:heart-pulse"></ha-icon>
        <span class="rt"><b>Recovery</b> · stand still · ${fmtTime(left)} left</span>${hrNow}</div>`;
    if (r.phase === "done") {
      const GR = { excellent: "#43a047", good: "#7cb342", fair: "#f9a825", slow: "#e53935" };
      const grade = r.grade
        ? `<span class="rgrade" style="background:${GR[r.grade] || "gray"}">${r.grade}</span>`
        : `<span class="rnote">not graded: the session didn't end with enough effort</span>`;
      const usual = r.vs_usual != null ? `<span class="rnote">${r.vs_usual >= 0 ? "+" : ""}${r.vs_usual} vs your usual ${r.usual}</span>` : "";
      return `<div class="rec done"><ha-icon icon="mdi:heart-pulse"></ha-icon>
        <span class="rt"><b>Recovery</b> · −${r.hrr1} bpm in 1 min · −${r.hrr2} in 2 min <span class="rnote">(from ${r.hr_stop})</span></span>${grade}${usual}</div>`;
    }
    const WHY = {
      kept_pedalling: "you kept pedalling",
      pedalled: "you pedalled during the 2 minutes",
      no_heart_rate: "the heart rate dropped out",
      new_session: "a new session started",
    };
    return `<div class="rec off"><ha-icon icon="mdi:heart-off"></ha-icon>
      <span class="rt">Recovery not measured: ${WHY[r.reason] || "cancelled"}</span></div>`;
  }

  // Stacked bar of time per zone; with labels, the zones of a minute or more
  _zoneStack(secs, labels = false) {
    const total = secs.reduce((a, b) => a + b, 0);
    if (!total) return "";
    const segs = secs
      .map((v, i) => (v > 0 ? `<i style="flex:${v};background:${ZONES[i].color}" title="Z${i} ${Math.round(v / 60)} min"></i>` : ""))
      .join("");
    const txt = labels
      ? secs
          .map((v, i) => (v >= 60 ? `<span><b style="color:${ZONES[i].color}">Z${i}</b> ${Math.round(v / 60)}′</span>` : ""))
          .filter(Boolean)
          .join(" ")
      : "";
    return `<span class="zstack">${segs}</span>${txt ? `<span class="ztxt">${txt}</span>` : ""}`;
  }

  // This week's totals against the goal, the max-HR hint, and the trends panel
  _weekPanel() {
    const st = this._stats;
    if (!st || !Array.isArray(st.weeks) || !st.weeks.length) return "";
    const w = st.weeks[st.weeks.length - 1];
    const goal = Number(st.goal) || 0;
    const pct = goal ? Math.min(100, (w.activity / goal) * 100) : 0;
    const zones = w.zones_min.map((m) => m * 60);
    const hint = st.max_hr_hint
      ? `<div class="warn small"><ha-icon icon="mdi:heart-flash"></ha-icon><span>Your heart rate reached
          ${st.max_hr_hint.highest} bpm in ${st.max_hr_hint.sessions} of your last ${st.max_hr_hint.of} sessions,
          above your maximum of ${st.max_hr_hint.setting}. The zones depend on it: raise it under Configure.</span></div>`
      : "";
    return `
      <div class="week">
        <div class="gtitle">This week · ${w.sessions} session${w.sessions === 1 ? "" : "s"} · ${w.minutes} min · ${w.kcal} kcal ·
          <a class="lnk" data-action="trends">${this._showTrends ? "hide trends" : "trends"}</a></div>
        ${
          goal
            ? `<div class="goal"><span class="gbar"><i style="width:${pct}%"></i></span>
                <span class="gtxt"><b>${w.activity}</b> / ${goal} activity min</span></div>`
            : ""
        }
        ${w.zones_min.some((z) => z > 0) ? `<div class="gzones">${this._zoneStack(zones, true)}</div>` : ""}
        ${hint}
        ${this._showTrends ? this._trends(st) : ""}
      </div>`;
  }

  _trends(st) {
    const weeks = st.weeks;
    const n = weeks.length;
    const W = 300;
    const H = 44;
    const xw = W / n;
    const fmtWeek = (ts) => new Date(ts * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short" });
    const chart = (title, key, unit, { bars = false, goal = null, digits = 0, better = "up" } = {}) => {
      const vals = weeks.map((w) => (w[key] == null ? null : Number(w[key])));
      const known = vals.filter((v) => v != null);
      if (!known.length) return "";
      const hi = Math.max(...known, goal || 0) * 1.1 || 1;
      const lo = bars ? 0 : Math.min(...known) * 0.9;
      const y = (v) => H - 2 - ((v - lo) / (hi - lo || 1)) * (H - 4);
      let body = "";
      if (bars) {
        body = vals
          .map((v, i) => (v ? `<rect x="${i * xw + 2}" width="${xw - 4}" y="${y(v)}" height="${H - y(v)}" rx="2" class="tbar"/>` : ""))
          .join("");
        if (goal) body += `<line class="tgoal" x1="0" x2="${W}" y1="${y(goal)}" y2="${y(goal)}"/>`;
      } else {
        const pts = vals.map((v, i) => (v == null ? null : [i * xw + xw / 2, y(v)])).filter(Boolean);
        body =
          `<polyline class="tline" points="${pts.map((p) => p.join(",")).join(" ")}"/>` +
          pts.map((p) => `<line x1="${p[0]}" x2="${p[0]}" y1="${p[1]}" y2="${p[1]}" class="tdot"/>`).join("");
      }
      // Totals: this week is still running, so show the weekly average of the earlier weeks.
      // Averages (efficiency, recovery): the latest vs the earlier weeks with data.
      const last = known[known.length - 1];
      const prev = known.slice(0, -1);
      let delta = "";
      if (bars) {
        const full = vals.slice(0, -1).map((v) => v || 0);
        if (full.length) delta = `<span class="gr0">avg ${Math.round(full.reduce((x, v) => x + v, 0) / full.length)} per week</span>`;
      } else if (prev.length) {
        const avg = prev.reduce((a, b) => a + b, 0) / prev.length;
        const d = last - avg;
        const good = better === "up" ? d > 0 : d < 0;
        if (Math.abs(d) >= (digits ? 0.01 : 1))
          delta = `<span class="${good ? "up" : "down"}">${d > 0 ? "▲" : "▼"} ${Math.abs(d).toFixed(digits)} vs earlier weeks</span>`;
      }
      return `<div class="trend">
          <div class="gh"><span class="gl">${title}${bars ? " · this week" : ""}</span><span class="gv">${(bars ? vals[n - 1] || 0 : last).toFixed(digits)} <small>${unit}</small></span>${delta}</div>
          <svg class="gs" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="height:${H}px">${body}</svg>
        </div>`;
    };
    return `
      <div class="trends">
        ${chart("Activity minutes", "activity", "min", { bars: true, goal: Number(st.goal) || null })}
        ${chart("Efficiency", "ef", "W/bpm", { digits: 2 })}
        ${chart("Recovery, 1 min", "hrr1", "bpm", { digits: 0 })}
        ${chart("Calories", "kcal", "kcal", { bars: true })}
        <div class="gt"><span>${fmtWeek(weeks[0].start)}</span><span>weekly · last ${n} weeks</span><span>this week</span></div>
        <div class="note">Efficiency is average power ÷ average heart rate: rising means more power for the same
          heart rate. Activity minutes count zones 2–3 once and zones 4–5 twice.</div>
      </div>`;
  }

  // "312 kcal (average) · from power 300 · from heart rate 324 · console's own 164", with an ⓘ
  // that explains them (a tooltip on desktop, a tap on a phone)
  _kcalLine(kcal, work, hr, console) {
    const known = [work, hr, console].filter((v) => v != null).length;
    if (kcal == null || known < 2) return "";
    const both = work != null && hr != null;
    const part = (label, v, tip) => (v != null ? `<span title="${tip}">${label} ${v}</span>` : "");
    const parts = [
      `<b title="The calories shown in the tile, History and exports">${kcal} kcal${both ? " (average)" : ""}</b>`,
      part("from power", work, "The console's power added up over the session, divided by your efficiency (Configure)"),
      part("from heart rate", hr, "From your heart rate, weight, age and sex (Configure)"),
      part("console's own", console, "The console's own count, for comparison only: it doesn't know your weight"),
    ].filter(Boolean);
    const info = this._kcalInfo
      ? `<div class="kinfo">
          <div><b>${both ? "Average" : "Result"}</b>: ${both ? "of the two estimates, " : ""}shown in the Calories tile, History and exports.</div>
          <div><b>From power</b>: the work at the pedals ÷ your efficiency (about 22 % of what you burn reaches the pedals).</div>
          <div><b>From heart rate</b>: a formula using your heart rate, weight, age and sex.</div>
          <div><b>Console's own</b>: for comparison only. It doesn't know your weight, so it's usually lower.</div>
          <div>Both estimates include what your body burns at rest, and should land within about 20 % of each other.</div>
        </div>`
      : "";
    return `<div class="gsub kline">🔥 ${parts.join(" · ")} <a class="lnk" data-action="kcal-info" title="What do these mean?">ⓘ</a></div>${info}`;
  }

  _metric(label, value, unit) {
    return `<div class="metric"><div class="mv">${value}<small>${unit || ""}</small></div><div class="ml">${label}</div></div>`;
  }

  _metrics(m) {
    const n = (key, digits = 0) => (this._ok(key) ? this._num(key).toFixed(digits) : "–");
    const rateKey = this._ok("stepRate") ? "stepRate" : "cadence";
    const dist = this._ok("distance") ? (this._num("distance") / 1000).toFixed(2) : "–";
    let hrTile = "";
    if (this._hrTile(m)) {
      const { hr, has, zc } = this._hrInfo();
      hrTile = `<div class="metric hrt"><div class="mv" style="color:${zc}">${
        has ? Math.round(hr) : "–"
      }<small> bpm</small></div><div class="ml">HR</div></div>`;
    }
    let out =
      hrTile +
      this._metric("Power", n("power"), " W") +
      this._metric(rateKey === "stepRate" ? "Steps" : "Cadence", n(rateKey), " /min") +
      (hrTile ? "" : this._metric("Speed", n("speed", 1), " km/h")) +
      this._metric("Distance", dist, " km") +
      (this._ok("calories")
        ? this._metric("Calories", n("calories"), " kcal")
        : this._metric("Energy", n("energy"), " kcal"));
    return out;
  }

  _setup(m) {
    const prog = this._st("program");
    const options = (prog && prog.attributes.options) || [];
    const dur = this._num("duration", 30);
    const lo = this._num("lo", 4);
    const hi = this._num("hi", 16);
    const step = (action, extra, delta, label) =>
      `<button class="mini" data-action="${action}" ${extra} data-delta="${delta}">${label}</button>`;
    const usesRange = m.program !== "Custom";
    const isHr = m.program === HR_PROGRAM;
    const hrRows = isHr
      ? `<div class="row">
            <span class="lbl">Target HR</span>
            <button class="mini" data-action="hr" data-key="hrTarget" data-delta="-2">−</button>
            <span class="val">${this._num("hrTarget", 120)}</span>
            <button class="mini" data-action="hr" data-key="hrTarget" data-delta="2">+</button>
          </div>`
      : "";
    return `
      <div class="setup">
        <div class="chips">
          ${options
            .map(
              (o) =>
                `<button class="chip ${o === m.program ? "sel" : ""}" data-action="program" data-value="${o}">${o}</button>`
            )
            .join("")}
        </div>
        <div class="rows">
          <div class="row">
            <span class="lbl">Duration</span>
            ${step("duration", "", -5, "−")}
            <span class="val">${dur > 0 ? `${dur} min` : m.program === "Manual" || isHr ? "no limit" : "30 min"}</span>
            ${step("duration", "", 5, "+")}
          </div>
          ${
            usesRange
              ? `<div class="row">
            <span class="lbl">${m.program === "Manual" ? "Start level" : isHr ? "Level range" : "Levels"}</span>
            ${step("range", 'data-key="lo"', -1, "−")}
            <span class="val">${lo}</span>
            ${step("range", 'data-key="lo"', 1, "+")}
            ${
              m.program === "Manual"
                ? ""
                : `<span class="dash">to</span>
            ${step("range", 'data-key="hi"', -1, "−")}
            <span class="val">${hi}</span>
            ${step("range", 'data-key="hi"', 1, "+")}`
            }
          </div>`
              : ""
          }
          ${hrRows}
        </div>
      </div>`;
  }

  _render() {
    if (!this._hass || !this._config || !this.shadowRoot) return;
    if (!this._sessionId) {
      this.shadowRoot.innerHTML = `<style>${EllipticalCard.styles}</style>
        <ha-card><div class="info">Elliptical Session isn't set up yet: add it under
        Settings → Devices &amp; services → Add integration.</div></ha-card>`;
      return;
    }
    const m = this._model();
    const level = this._ok("resistance") ? this._num("resistance").toFixed(0) : "–";
    const remaining = m.total ? Math.max(0, m.total - m.elapsed) : null;
    const stateLabel = m.connecting
      ? "Connecting…"
      : m.state === "paused" && this._attrs().auto_paused
      ? "Paused · pedal to go on"
      : { idle: "Ready", waiting: "Waiting", running: "Running", paused: "Paused", finished: "Finished" }[m.state] || m.state;
    const showOffset = m.hasProgram && m.program !== "Manual" && m.state !== "idle" && m.offset !== 0;
    const startLabel = m.state === "paused" ? "Resume" : m.state === "finished" ? "New session" : "Start";

    this.shadowRoot.innerHTML = `
      <style>${EllipticalCard.styles}</style>
      <ha-card>
        <div class="head">
          <div class="title">${this._config.title}<span class="prog">${m.program}</span></div>
          <div class="status ${m.connecting ? "connecting" : m.state}">
            <span class="dot"></span>${stateLabel}
          </div>
        </div>

        ${
          m.connected && m.state === "waiting"
            ? `<div class="info go"><ha-icon icon="mdi:bike"></ha-icon>
                <span><b>Start pedalling</b> · the clock starts with your first strokes.</span></div>`
            : m.connected
            ? !m.active && m.autoStart && !this._recoveryLive(m)
              ? `<div class="info"><ha-icon icon="mdi:bluetooth-connect"></ha-icon>
                  <span>Connected · start pedalling to begin ${m.program}</span></div>`
              : ""
            : m.active && m.connecting
            ? `<div class="warn"><ha-icon icon="mdi:bluetooth-connect"></ha-icon>
                <span>Lost the connection · reconnecting… keep pedalling, or press a key on the console.</span></div>`
            : m.active
            ? `<div class="warn"><ha-icon icon="mdi:bluetooth-off"></ha-icon>
                <span>Lost the connection to the elliptical. Check that it's on and the iConsole+ app is closed.</span>
                <button class="mini wide" data-action="connect">Reconnect</button></div>`
            : m.connecting
            ? `<div class="info"><ha-icon icon="mdi:bluetooth-connect"></ha-icon>
                <span>Connecting… wake the console if it's dark: press a key or pedal a few strokes.</span></div>`
            : `<div class="info"><ha-icon icon="mdi:bluetooth"></ha-icon>
                <span>${
                  m.autoConnect
                    ? `Not connected · wake the console to connect${m.autoStart ? ", then start pedalling" : ""}`
                    : "Not connected · wake the console, then press Start"
                }</span></div>`
        }

        <div class="layout"><div class="main">
        <div class="hero">
          <div class="clock">
            <div class="big">${fmtTime(m.elapsed)}</div>
            <div class="sub">${remaining !== null ? `${fmtTime(remaining)} left of ${fmtTime(m.total)}` : "no time limit"}</div>
          </div>
          <div class="level">
            <button class="round" data-action="level" data-delta="-1" ${m.connected ? "" : "disabled"}><ha-icon icon="mdi:minus"></ha-icon></button>
            <div class="lv">
              <div class="big" style="color:${level === "–" ? "inherit" : levelColor(Number(level))}">${level}</div>
              <div class="sub">level${showOffset ? ` (${m.offset > 0 ? "+" : ""}${m.offset})` : ""}</div>
            </div>
            <button class="round" data-action="level" data-delta="1" ${m.connected ? "" : "disabled"}><ha-icon icon="mdi:plus"></ha-icon></button>
          </div>
        </div>

        ${this._recovery(m)}
        ${this._chart(m)}
        <div class="next">${this._nextInfo(m)}</div>
        ${m.program === HR_PROGRAM ? "" : this._hr(m, false)}

        <div class="metrics">${this._metrics(m)}</div>

        <div class="controls">
          <button class="ctl go" data-action="start" ${m.state === "running" || m.state === "waiting" || m.connecting ? "disabled" : ""}>
            <ha-icon icon="mdi:play"></ha-icon>${startLabel}</button>
          <button class="ctl" data-action="pause" ${m.state === "running" ? "" : "disabled"}>
            <ha-icon icon="mdi:pause"></ha-icon>Pause</button>
          <button class="ctl stop" data-action="stop" ${m.active ? "" : "disabled"}>
            <ha-icon icon="mdi:stop"></ha-icon>Stop</button>
        </div>

        ${m.active ? "" : this._setup(m)}
        </div>
        ${(() => {
          const view = this._histView || this._liveView(m);
          const side = this._graph(m, view) + this._weekPanel() + this._historyList();
          return side.trim() ? `<div class="side">${side}</div>` : "";
        })()}
        </div>
      </ha-card>`;
  }

  static get styles() {
    return `
      :host { display: block; }
      ha-card { padding: 16px; container-type: inline-size; }
      .layout { display: flex; flex-direction: column; gap: 16px; }
      @container (min-width: 820px) {
        .layout { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 24px; align-items: start; }
        .side { position: sticky; top: 0; }
      }
      .graphs { touch-action: pan-y; }
      .gtitle { font-size: .85em; color: var(--secondary-text-color); margin-bottom: 4px; }
      .zstack { display:flex; height: 8px; border-radius: 4px; overflow: hidden; gap: 1px; flex: 1; min-width: 60px; }
      .zstack i { display:block; height: 100%; }
      .ztxt { display:flex; gap: 8px; font-size: .8em; color: var(--secondary-text-color); white-space: nowrap; font-variant-numeric: tabular-nums; }
      .gzones { display:flex; align-items:center; gap: 10px; margin: 2px 0 8px; flex-wrap: wrap; }
      .hz { grid-column: 1 / span 2; display:flex; margin-top: 4px; }
      .hz .zstack { height: 4px; }
      .week { margin: 14px 0 4px; }
      .goal { display:flex; align-items:center; gap: 10px; margin: 4px 0 6px; }
      .gbar { flex: 1; height: 10px; border-radius: 5px; background: var(--secondary-background-color); overflow: hidden; }
      .gbar i { display:block; height: 100%; background: #66bb6a; border-radius: 5px; }
      .gtxt { font-size: .85em; color: var(--secondary-text-color); white-space: nowrap; }
      .gtxt b { color: var(--primary-text-color); }
      .warn.small { font-size: .85em; margin: 6px 0; }
      .trends { margin-top: 8px; }
      .trend { margin-bottom: 8px; }
      .trend .up { color: #43a047; font-size: .85em; }
      .trend .gr0 { color: var(--secondary-text-color); font-size: .85em; }
      .trend .down { color: #e53935; font-size: .85em; }
      .tbar { fill: var(--primary-color); opacity: .55; }
      .tgoal { stroke: #66bb6a; stroke-width: 1.5; stroke-dasharray: 5 4; vector-effect: non-scaling-stroke; }
      .tline { fill: none; stroke: var(--primary-color); stroke-width: 2; vector-effect: non-scaling-stroke; }
      .tdot { stroke: var(--primary-color); stroke-width: 6; stroke-linecap: round; vector-effect: non-scaling-stroke; }
      .kline b { font-weight: 600; color: var(--primary-text-color); }
      .kinfo { font-size: .8em; color: var(--secondary-text-color); background: var(--secondary-background-color);
               border-radius: 8px; padding: 6px 10px; margin: 0 0 8px; line-height: 1.45; }
      .kinfo div + div { margin-top: 3px; }
      .kinfo b { color: var(--primary-text-color); font-weight: 600; }
      .gsub { font-size: .8em; color: var(--secondary-text-color); margin: -2px 0 6px; font-variant-numeric: tabular-nums; }
      .gp { margin-bottom: 8px; }
      .gh { display:flex; align-items:baseline; gap: 8px; font-size: .85em; }
      .gh .key { width: 14px; height: 3px; border-radius: 2px; align-self: center; }
      .gl { color: var(--secondary-text-color); }
      .gv { font-weight: 600; font-variant-numeric: tabular-nums; color: var(--primary-text-color); }
      .gv small { font-weight: 400; color: var(--secondary-text-color); }
      .gst { font-size: .9em; color: var(--secondary-text-color); font-variant-numeric: tabular-nums; white-space: nowrap; }
      .gavg { stroke-width: 1.5; vector-effect: non-scaling-stroke; stroke-dasharray: 6 4; opacity: .7; }
      .gr { margin-left: auto; font-size: .8em; color: var(--secondary-text-color); font-variant-numeric: tabular-nums; }
      .gs { width: 100%; display: block; margin-top: 2px; border-bottom: 1px solid var(--divider-color); }
      .gmid { stroke: var(--divider-color); stroke-width: 1; vector-effect: non-scaling-stroke; stroke-dasharray: 3 3; }
      .gline { stroke-width: 2; vector-effect: non-scaling-stroke; stroke-linejoin: round; stroke-linecap: round; }
      .tb { fill: var(--primary-text-color); opacity: .08; }
      .gx { stroke: var(--primary-text-color); stroke-width: 1; vector-effect: non-scaling-stroke; }
      .gt { display:flex; justify-content:space-between; font-size: .75em; color: var(--secondary-text-color);
            font-variant-numeric: tabular-nums; }
      .gt b { color: var(--primary-text-color); }
      .lnk { color: var(--primary-color); cursor: pointer; }
      .hist { margin-top: 18px; }
      .hrow { display: grid; grid-template-columns: auto 1fr; grid-template-rows: auto auto; column-gap: 10px;
              width: 100%; text-align: left; padding: 8px 10px; margin: 4px 0; border-radius: 10px;
              border: 1px solid var(--divider-color); background: none; }
      .hrow:hover, .hrow.sel { background: var(--secondary-background-color); }
      .hrow.sel { border-color: var(--primary-color); }
      .hd { font-variant-numeric: tabular-nums; color: var(--secondary-text-color); font-size: .85em; }
      .hp { font-weight: 600; font-size: .9em; }
      .hm { grid-column: 1 / span 2; font-size: .85em; color: var(--secondary-text-color); font-variant-numeric: tabular-nums; }
      .hwait { margin-left: 6px; font-size: .85em; }
      .ncok { color: var(--success-color, #43a047); }
      .ncerr { color: var(--error-color, #db4437); }
      button { font: inherit; color: inherit; cursor: pointer; }
      button[disabled] { opacity: .35; cursor: default; }
      .head { display:flex; justify-content:space-between; align-items:center; margin-bottom: 8px; }
      .title { font-size: 1.25em; font-weight: 600; }
      .prog { margin-left: 10px; font-weight: 400; color: var(--secondary-text-color); font-size: .8em; }
      .status { display:flex; align-items:center; gap:6px; font-size:.85em; padding:3px 10px; border-radius:12px;
                background: var(--secondary-background-color); }
      .dot { width:8px; height:8px; border-radius:50%; background: var(--disabled-text-color, #999); }
      .status.running .dot { background: var(--success-color, #43a047); animation: pulse 1.4s infinite; }
      .status.paused .dot { background: var(--warning-color, #ffa000); }
      .status.waiting .dot { background: var(--success-color, #43a047); animation: pulse .8s infinite; opacity: .6; }
      .info.go { color: var(--primary-text-color); }
      .info.go ha-icon { color: var(--success-color, #43a047); }
      .status.finished .dot { background: var(--primary-color); }
      .status.connecting .dot { background: var(--info-color, #039be5); animation: pulse .8s infinite; }
      @keyframes pulse { 50% { opacity: .3; } }
      .warn { display:flex; align-items:center; gap:10px; padding:8px 12px; margin:6px 0 10px; border-radius:10px;
              background: rgba(255,160,0,.12); font-size:.9em; }
      .warn span { flex:1; }
      .info { display:flex; align-items:center; gap:8px; margin:2px 0 8px; font-size:.85em; color: var(--secondary-text-color); }
      .info ha-icon { --mdc-icon-size: 16px; }
      .hero { display:flex; justify-content:space-between; align-items:center; gap:12px; margin: 8px 0 12px; flex-wrap: wrap; }
      .big { font-size: 3em; font-weight: 600; line-height: 1; font-variant-numeric: tabular-nums; }
      .sub { color: var(--secondary-text-color); font-size: .85em; margin-top: 4px; }
      .level { display:flex; align-items:center; gap: 14px; }
      .lv { text-align:center; min-width: 64px; }
      .round { width: 52px; height: 52px; border-radius: 50%; border: 1px solid var(--divider-color);
               background: var(--secondary-background-color); display:flex; align-items:center; justify-content:center; }
      .round:active:not([disabled]) { transform: scale(.94); }
      .chart { position: relative; height: 160px; padding-left: 22px; }
      .chart svg { width: 100%; height: 100%; display:block; }
      .chart.editable svg { cursor: crosshair; outline: 1px dashed var(--divider-color); border-radius: 4px; }
      .ylab { position:absolute; left:0; top:0; bottom:0; width: 20px; font-size:.65em; color: var(--secondary-text-color); }
      .ylab span { position:absolute; left:0; line-height: 12px; }
      .grid { stroke: var(--divider-color); stroke-width: 1; vector-effect: non-scaling-stroke; stroke-dasharray: 3 3; }
      rect.past { opacity: .9; }
      rect.future { opacity: .35; }
      rect.now { opacity: 1; stroke: var(--primary-text-color); stroke-width: 2; vector-effect: non-scaling-stroke; }
      .cursor { stroke: var(--primary-text-color); stroke-width: 2; vector-effect: non-scaling-stroke; }
      .xlab { display:flex; justify-content:space-between; font-size:.7em; color: var(--secondary-text-color);
              padding-left: 22px; margin-top: 2px; }
      .hint { font-size:.8em; color: var(--secondary-text-color); margin-top: 6px; }
      .hint a { color: var(--primary-color); cursor: pointer; margin: 0 4px; }
      .next { min-height: 1.2em; font-size: .9em; margin: 6px 0 4px; color: var(--primary-text-color); }
      .manual { height: 100px; display:flex; flex-direction:column; justify-content:center; gap:12px;
                color: var(--secondary-text-color); text-align:center; border:1px dashed var(--divider-color); border-radius: 8px; padding: 0 16px; }
      .manual .bar { height: 8px; background: var(--secondary-background-color); border-radius: 4px; overflow: hidden; }
      .manual .bar div { height: 100%; background: var(--primary-color); }
      .metrics { display:grid; grid-template-columns: repeat(auto-fit, minmax(62px, 1fr)); gap: 6px; margin: 12px 0; }
      .metric { background: var(--secondary-background-color); border-radius: 10px; padding: 8px; min-width: 0; }
      .mv { white-space: nowrap; font-size: 1.1em; font-weight: 600; font-variant-numeric: tabular-nums; }
      .mv small { font-size: .55em; font-weight: 400; color: var(--secondary-text-color); }
      .ml { font-size: .75em; color: var(--secondary-text-color); }
      .controls { display:grid; grid-template-columns: 1.4fr 1fr 1fr; gap: 8px; }
      .ctl { display:flex; align-items:center; justify-content:center; gap:6px; padding: 12px; border-radius: 12px;
             border: 1px solid var(--divider-color); background: var(--secondary-background-color); font-weight: 600; }
      .ctl.go:not([disabled]) { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: transparent; }
      .ctl.stop:not([disabled]) { color: var(--error-color, #db4437); }
      .setup { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--divider-color); }
      .chips { display:flex; flex-wrap:wrap; gap:6px; margin-bottom: 10px; }
      .chip { padding: 6px 12px; border-radius: 16px; border: 1px solid var(--divider-color); background: none; font-size:.9em; }
      .chip.sel { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: transparent; }
      .rows { display:flex; flex-direction:column; gap: 8px; }
      .row { display:flex; align-items:center; gap: 8px; }
      .lbl { width: 80px; color: var(--secondary-text-color); font-size: .9em; }
      .val { min-width: 56px; text-align:center; font-variant-numeric: tabular-nums; }
      .dash { color: var(--secondary-text-color); margin: 0 4px; white-space: nowrap; }
      .mini { width: 32px; height: 32px; border-radius: 8px; border: 1px solid var(--divider-color); background: none; }
      .mini.wide { width: auto; padding: 0 12px; }
      .hr { margin: 10px 0 0; }
      .rec { display:flex; align-items:center; gap: 8px; flex-wrap: wrap; margin: 8px 0; padding: 8px 12px; border-radius: 10px;
             background: var(--secondary-background-color); font-size: .9em; }
      .rec ha-icon { --mdc-icon-size: 20px; color: #e53935; flex: none; }
      .rec .rt { flex: 1 1 180px; min-width: 0; }
      .rec.off ha-icon { color: var(--secondary-text-color); }
      .rec .rhr { margin-left: auto; font-size: 1.4em; font-weight: 600; font-variant-numeric: tabular-nums; }
      .rec .rhr small { font-size: .55em; font-weight: 400; color: var(--secondary-text-color); }
      .rgrade { padding: 1px 8px; border-radius: 10px; color: #fff; font-weight: 600; text-transform: capitalize; }
      .rnote { color: var(--secondary-text-color); }
      .hrline { display:flex; align-items:center; gap: 10px; }
      .hrline .zones { flex: 1; }
      .hrline .hrstats { margin-left: 0; white-space: nowrap; font-size: .8em; }
      .metric .ml { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      .hr.hrbig { min-height: 160px; display:flex; flex-direction:column; justify-content:center; gap: 12px; }
      .hrtop { display:flex; align-items:baseline; gap:6px; flex-wrap: wrap; margin-bottom: 6px; }
      .hrv { font-size: 1.5em; font-weight: 600; font-variant-numeric: tabular-nums; }
      .hr.hrbig .hrv { font-size: 2.6em; }
      .hrv ha-icon { --mdc-icon-size: .8em; margin-right: 4px; vertical-align: baseline; }
      .hrtop small { color: var(--secondary-text-color); }
      .zt { margin-left: 8px; font-size: .9em; }
      .hrstats { margin-left: auto; font-size: .85em; color: var(--secondary-text-color); }
      .zones { position: relative; display:flex; gap: 2px; height: 14px; }
      .hr.hrbig .zones { height: 22px; }
      .zseg { flex: 1; opacity: .35; border-radius: 3px; font-size: .6em; display:flex; align-items:center; justify-content:center; color:#fff; }
      .zseg.on { opacity: 1; }
      .zseg span { opacity: .9; }
      .tband { position:absolute; top:-4px; bottom:-4px; border: 2px solid var(--primary-text-color); border-radius: 4px; }
      .hrmark { position:absolute; top:-6px; bottom:-6px; width: 4px; margin-left: -2px; border-radius: 2px;
                background: var(--primary-text-color); box-shadow: 0 0 0 2px var(--card-background-color); }
      .hrctl { display:flex; align-items:center; gap: 8px; flex-wrap: wrap; }
      .note { font-size: .8em; color: var(--secondary-text-color); }
    `;
  }
}

if (customElements.get("elliptical-card")) {
  console.warn("elliptical-card is already defined: remove the old /local/elliptical-card.js dashboard resource");
} else {
  customElements.define("elliptical-card", EllipticalCard);
}
window.customCards = window.customCards || [];
window.customCards.push({
  type: "elliptical-card",
  name: "Elliptical session card",
  description: "Live data, controls and resistance programs for an FTMS elliptical",
});
console.info(`%c ELLIPTICAL-CARD %c v${CARD_VERSION} `, "background:#43a047;color:#fff", "");
