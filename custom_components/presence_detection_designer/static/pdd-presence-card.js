// Presence Detection Designer — Official Read-Only Lovelace Card
// Combines live multi-floor PDD floorplan, active/holding room drivers,
// prominent PDD person conclusion, and a tucked-away Bermuda BLE drawer.
(() => {
  const CARD_TAG = "pdd-presence-card";

  const STATE_META = {
    occupied_confirmed: { label: "Occupied", tone: "green" },
    occupied_likely: { label: "Likely", tone: "green" },
    occupied: { label: "Occupied", tone: "green" },
    holding: { label: "Holding", tone: "amber" },
    cooling_down: { label: "Cooling", tone: "amber" },
    grace: { label: "Grace", tone: "amber" },
    candidate: { label: "Candidate", tone: "blue" },
    vacant: { label: "Vacant", tone: "muted" },
  };

  const TONE_FILLS = {
    green: "#1e4b35",
    amber: "#523d17",
    blue: "#1f3a56",
    muted: "#22262e",
  };

  const TONE_STROKES = {
    green: "#5cd690",
    amber: "#f0be59",
    blue: "#76b4f5",
    muted: "#3b4250",
  };

  function slugifyRoom(name) {
    return String(name || "")
      .toLowerCase()
      .replace(/['’]/g, "_")
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "");
  }

  function cleanDriverTag(raw) {
    const s = String(raw || "").trim();
    if (!s) return null;
    const idx = s.indexOf(":");
    if (idx > 0) {
      const prefix = s.slice(0, idx).trim().toLowerCase();
      let rest = s.slice(idx + 1).trim();
      rest = rest
        .replace(/^(binary_sensor|media_player|sensor|light|switch|cover)\./, "")
        .replace(/_(occupancy|person_occupancy|display_webos|motion|presence)$/g, "")
        .replace(/_/g, " ");
      const nicePrefix =
        prefix === "sustain"
          ? "Sustain"
          : prefix === "cam"
          ? "Cam"
          : prefix === "ekf"
          ? "EKF"
          : prefix === "pir"
          ? "PIR"
          : prefix === "ble"
          ? "BLE"
          : prefix.toUpperCase();
      return `${nicePrefix}: ${rest}`;
    }
    return s.replace(/_/g, " ");
  }

  function parseDrivers(attrs) {
    const tags = [];
    const seen = new Set();
    const add = (t) => {
      const c = cleanDriverTag(t);
      if (c && !seen.has(c.toLowerCase())) {
        seen.add(c.toLowerCase());
        tags.push(c);
      }
    };
    const reason = attrs?.state_reason || "";
    const m = reason.match(/\(([^)]+)\)/);
    if (m && m[1]) {
      for (const part of m[1].split(",")) add(part);
    }
    if (Array.isArray(attrs?.hmm_active_drivers)) {
      for (const d of attrs.hmm_active_drivers) add(d);
    }
    if (
      !tags.length &&
      typeof attrs?.ekf_room_probability_pct === "number" &&
      attrs.ekf_room_probability_pct >= 15
    ) {
      add(`ekf:${Math.round(attrs.ekf_room_probability_pct)}%`);
    }
    return tags.slice(0, 6);
  }

  const STATE_PRIORITY = {
    occupied_confirmed: 4,
    occupied: 4,
    occupied_likely: 3,
    holding: 2,
    cooling_down: 2,
    grace: 2,
    candidate: 1,
    vacant: 0,
  };

  function resolveConclusion(bestEkf, activeRooms, occNum, occupantCountEid) {
    if (bestEkf && bestEkf.pct >= 15 && bestEkf.room && bestEkf.room !== "None") {
      return {
        room: bestEkf.room,
        entity: bestEkf.entity,
        pct: bestEkf.pct,
        state: bestEkf.state || "occupied_confirmed",
        source: "ekf",
        tone: bestEkf.pct >= 50 ? "green" : "blue",
        pillText: `EKF ${Math.round(bestEkf.pct)}%`,
        autoSelectFloor: bestEkf.pct >= 30,
      };
    }
    const top = Array.isArray(activeRooms) && activeRooms.length ? activeRooms[0] : null;
    if (top) {
      const meta = STATE_META[top.state] || {
        label: String(top.state || "occupied").replace(/_/g, " "),
        tone: "blue",
      };
      const tone =
        meta.tone && meta.tone !== "muted"
          ? meta.tone
          : top.pct >= 50
          ? "green"
          : top.pct >= 15
          ? "blue"
          : "";
      return {
        room: top.name,
        entity: top.eid,
        pct: top.pct,
        state: top.state,
        source: "hmm",
        tone,
        pillText: `${meta.label} ${Math.round(top.pct)}%`,
        autoSelectFloor: top.pct >= 30 || top.state !== "vacant",
      };
    }
    const occupiedHouse = Number.isFinite(occNum) && occNum > 0;
    return {
      room: occupiedHouse ? "None" : "Vacant",
      entity: occupantCountEid,
      pct: 0,
      state: "vacant",
      source: "none",
      tone: "",
      pillText: occupiedHouse ? "No Lock" : "All Clear",
      autoSelectFloor: false,
    };
  }

  function resolveBleValues(states, config, ekfTrack) {
    const map = states || {};
    let areaEid = config.ble_area;
    let distEid = config.ble_distance;
    let pblePrefix = null;

    if (!map[areaEid]) {
      const pbleTracker = Object.keys(map).find((eid) =>
        eid.startsWith("device_tracker.private_ble_device_")
      );
      if (pbleTracker) {
        areaEid = pbleTracker;
        pblePrefix = pbleTracker.replace(/^device_tracker\./, "");
      }
    }

    if (!map[distEid]) {
      const pbleDist =
        (pblePrefix && map[`sensor.${pblePrefix}_estimated_distance`]
          ? `sensor.${pblePrefix}_estimated_distance`
          : null) ||
        Object.keys(map).find(
          (eid) =>
            eid.startsWith("sensor.private_ble_device_") && eid.endsWith("_estimated_distance")
        );
      if (pbleDist) distEid = pbleDist;
    }

    const bleArea = map[areaEid]?.state || "Unknown";
    const bleFloor = map[config.ble_floor]?.state || ekfTrack?.floor || "—";
    const bleDistRaw = parseFloat(map[distEid]?.state);
    const distUnit = map[distEid]?.attributes?.unit_of_measurement;
    const bleDist = Number.isNaN(bleDistRaw)
      ? "—"
      : `${bleDistRaw.toFixed(1)} ${distUnit || "ft"}`;
    const bleScanner = map[config.ble_scanner]?.state || "—";
    const bleRssiRaw = map[config.ble_rssi]?.state;
    const bleRssi = bleRssiRaw && bleRssiRaw !== "unknown" ? `${bleRssiRaw} dBm` : "—";
    const actP = map[config.active_proxies]?.state ?? ekfTrack?.active_proxy_count ?? "—";
    const totP = map[config.total_proxies]?.state ?? "—";

    return {
      areaEid,
      distEid,
      bleArea,
      bleFloor,
      bleDist,
      bleScanner,
      bleRssi,
      actP,
      totP,
    };
  }

  class PddPresenceCard extends HTMLElement {
    constructor() {
      super();
      this._floorplan = null;
      this._floorplanLoading = false;
      this._selectedFloor = null;
      this._bleOpen = false;
      this._userPickedFloor = false;
    }

    static getStubConfig() {
      return {
        type: `custom:${CARD_TAG}`,
        title: "Home Presence",
        person_name: "Resident",
        min_probability: 10,
      };
    }

    setConfig(config) {
      this._config = {
        title: "Home Presence",
        person_name: "Resident",
        ble_area: "sensor.resident_a_phone_ble_area",
        ble_floor: "sensor.resident_a_phone_ble_floor",
        ble_distance: "sensor.resident_a_phone_ble_distance",
        ble_scanner: "sensor.resident_a_phone_ble_nearest_scanner",
        ble_rssi: "sensor.resident_a_phone_ble_nearest_rssi",
        occupant_count: "sensor.house_occupant_count",
        active_proxies: "sensor.bermuda_global_active_proxy_count",
        total_proxies: "sensor.bermuda_global_total_proxy_count",
        min_probability: 10,
        show_floorplan: true,
        show_underlay: false,
        playback_path: "/presence_detection_designer",
        ...(config || {}),
      };
      this._renderShell();
      this._update();
    }

    set hass(hass) {
      this._hass = hass;
      if (!this.shadowRoot) this._renderShell();
      if (this._config?.show_floorplan !== false && !this._floorplan && !this._floorplanLoading) {
        this._loadFloorplan();
      }
      this._update();
    }

    getCardSize() {
      return this._config?.show_floorplan === false ? 4 : 8;
    }

    getGridOptions() {
      return { columns: "full", rows: "auto" };
    }

    async _loadFloorplan() {
      if (!this._hass || this._floorplanLoading) return;
      this._floorplanLoading = true;
      try {
        const res = await this._hass.callApi("GET", "presence_detection_designer/floorplan");
        if (res && res.floorplan && Array.isArray(res.floorplan.floors)) {
          this._floorplan = res.floorplan;
          this._renderFloorTabs();
          this._update();
        }
      } catch (_err) {
        // Gracefully fall back to room list only if floorplan API is unavailable
      } finally {
        this._floorplanLoading = false;
      }
    }

    _openMoreInfo(entityId) {
      if (!entityId) return;
      this.dispatchEvent(
        new CustomEvent("hass-more-info", {
          bubbles: true,
          composed: true,
          detail: { entityId },
        })
      );
    }

    _navigate(path) {
      if (!path) return;
      window.history.pushState(null, "", path);
      window.dispatchEvent(new Event("location-changed"));
    }

    _renderShell() {
      if (!this.shadowRoot) this.attachShadow({ mode: "open" });
      this.shadowRoot.innerHTML = `
        <style>
          :host { display: block; }
          .card {
            background: var(--fluvy-card, var(--card-background-color, #1a1815));
            border: 1px solid var(--fluvy-border, rgba(255,255,255,0.08));
            border-radius: var(--fluvy-radius-lg, 20px);
            padding: 16px;
            color: var(--fluvy-text, var(--primary-text-color, #f4efe6));
            font-family: inherit;
            display: flex;
            flex-direction: column;
            gap: 12px;
          }
          .head {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
            flex-wrap: wrap;
          }
          .head-left {
            display: flex;
            align-items: center;
            gap: 8px;
            flex-wrap: wrap;
            min-width: 0;
          }
          .title {
            font-size: 16px;
            font-weight: 700;
            letter-spacing: -0.01em;
          }
          .pill {
            display: inline-flex;
            align-items: center;
            gap: 5px;
            padding: 4px 10px;
            border-radius: 999px;
            font-size: 12px;
            font-weight: 600;
            background: var(--fluvy-inset, rgba(255,255,255,0.06));
            color: var(--fluvy-text-secondary, var(--secondary-text-color));
          }
          .pill.green { background: rgba(74, 196, 126, 0.16); color: #6ce09e; }
          .pill.amber { background: rgba(235, 179, 68, 0.16); color: #f4c76b; }
          .pill.blue  { background: rgba(92, 164, 242, 0.16); color: #84c0ff; }
          .head-right {
            display: flex;
            align-items: center;
            gap: 6px;
          }
          .btn {
            display: inline-flex;
            align-items: center;
            gap: 5px;
            border: 1px solid var(--fluvy-border, rgba(255,255,255,0.1));
            background: var(--fluvy-inset, rgba(255,255,255,0.04));
            color: var(--fluvy-text, var(--primary-text-color));
            font: inherit;
            font-size: 12px;
            font-weight: 600;
            padding: 5px 10px;
            border-radius: 999px;
            cursor: pointer;
            transition: background 140ms ease;
          }
          .btn:hover { background: rgba(255,255,255,0.1); }
          .dot {
            width: 7px;
            height: 7px;
            border-radius: 50%;
            background: #f4c76b;
            display: none;
          }
          .dot.show { display: inline-block; }

          /* PDD Conclusion Banner */
          .conclusion {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 10px;
            padding: 11px 14px;
            border-radius: 14px;
            background: var(--fluvy-inset, rgba(255,255,255,0.045));
            border: 1px solid rgba(255,255,255,0.07);
            cursor: pointer;
            transition: background 140ms ease, border-color 140ms ease;
          }
          .conclusion:hover {
            background: rgba(255,255,255,0.075);
            border-color: rgba(255,255,255,0.15);
          }
          .c-main { min-width: 0; }
          .c-label {
            font-size: 11px;
            font-weight: 600;
            text-transform: uppercase;
            letter-spacing: 0.04em;
            color: var(--fluvy-text-secondary, var(--secondary-text-color));
          }
          .c-room {
            font-size: 16px;
            font-weight: 700;
            margin-top: 2px;
          }

          /* Tucked-away BLE Drawer */
          .ble-drawer {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(115px, 1fr));
            gap: 8px;
            padding: 10px 12px;
            border-radius: 12px;
            background: rgba(255,255,255,0.03);
            border: 1px dashed rgba(255,255,255,0.1);
            font-size: 12px;
          }
          .ble-drawer[hidden] { display: none; }
          .ble-item {
            cursor: pointer;
            padding: 4px 6px;
            border-radius: 8px;
          }
          .ble-item:hover { background: rgba(255,255,255,0.05); }
          .ble-k {
            font-size: 10px;
            text-transform: uppercase;
            letter-spacing: 0.04em;
            color: var(--fluvy-text-secondary, var(--secondary-text-color));
          }
          .ble-v {
            font-size: 13px;
            font-weight: 600;
            margin-top: 2px;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
          }

          /* Mini Floorplan */
          .fp-wrap {
            display: flex;
            flex-direction: column;
            gap: 8px;
          }
          .fp-wrap[hidden] { display: none; }
          .fp-tabs {
            display: inline-flex;
            align-self: flex-start;
            gap: 4px;
            padding: 3px;
            border-radius: 999px;
            background: var(--fluvy-inset, rgba(255,255,255,0.05));
          }
          .fp-tab {
            border: none;
            background: transparent;
            color: var(--fluvy-text-secondary, var(--secondary-text-color));
            font: inherit;
            font-size: 12px;
            font-weight: 600;
            padding: 5px 11px;
            border-radius: 999px;
            cursor: pointer;
            transition: background 140ms ease, color 140ms ease;
          }
          .fp-tab.active {
            background: var(--fluvy-accent, var(--primary-color, #d4a373));
            color: #161412;
          }
          .fp-stage {
            position: relative;
            width: 100%;
            aspect-ratio: 1000 / 580;
            border-radius: 14px;
            overflow: hidden;
            background: #14161a;
            border: 1px solid rgba(255,255,255,0.08);
          }
          .fp-stage svg {
            display: block;
            width: 100%;
            height: 100%;
          }
          .fp-room { cursor: pointer; }
          .fp-room:hover .fp-shape {
            stroke: #ffffff;
            stroke-width: 2.5;
          }
          .fp-shape {
            stroke-width: 2;
            stroke-linejoin: round;
            transition: fill 220ms ease, stroke 160ms ease;
          }
          .fp-name {
            fill: rgba(255,255,255,0.85);
            font-size: 12px;
            font-weight: 600;
            text-anchor: middle;
            pointer-events: none;
            paint-order: stroke;
            stroke: rgba(15,13,11,0.8);
            stroke-width: 3px;
          }
          .fp-pct {
            fill: #ffffff;
            font-size: 15px;
            font-weight: 800;
            text-anchor: middle;
            pointer-events: none;
            font-variant-numeric: tabular-nums;
            paint-order: stroke;
            stroke: rgba(15,13,11,0.85);
            stroke-width: 3.5px;
          }
          @keyframes pdd-pulse {
            0%, 100% { r: 9; opacity: 0.95; }
            50% { r: 14; opacity: 0.35; }
          }
          .fp-ekf-ring {
            fill: #6ce09e;
            animation: pdd-pulse 2s infinite ease-in-out;
            pointer-events: none;
          }
          .fp-ekf-dot {
            fill: #ffffff;
            stroke: #161412;
            stroke-width: 2;
            pointer-events: none;
          }

          /* Active & Holding Rooms */
          .rooms {
            display: flex;
            flex-direction: column;
            gap: 8px;
          }
          .room {
            background: var(--fluvy-inset, rgba(255,255,255,0.035));
            border: 1px solid rgba(255,255,255,0.06);
            border-radius: 14px;
            padding: 10px 13px;
            cursor: pointer;
            transition: background 140ms ease, border-color 140ms ease;
          }
          .room:hover {
            background: rgba(255,255,255,0.065);
            border-color: rgba(255,255,255,0.14);
          }
          .room-top {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
          }
          .room-name {
            font-size: 14px;
            font-weight: 700;
            display: flex;
            align-items: center;
            gap: 8px;
            min-width: 0;
          }
          .pct {
            font-size: 15px;
            font-weight: 800;
            font-variant-numeric: tabular-nums;
          }
          .bar-track {
            margin-top: 6px;
            height: 4px;
            border-radius: 999px;
            background: rgba(255,255,255,0.08);
            overflow: hidden;
          }
          .bar-fill {
            height: 100%;
            border-radius: 999px;
            transition: width 240ms ease;
          }
          .bar-fill.green { background: #52cc87; }
          .bar-fill.amber { background: #ebb344; }
          .bar-fill.blue  { background: #5ca4f2; }
          .bar-fill.muted { background: #8e8980; }
          .drivers {
            margin-top: 7px;
            display: flex;
            flex-wrap: wrap;
            gap: 5px;
          }
          .chip {
            font-size: 11px;
            font-weight: 600;
            padding: 3px 8px;
            border-radius: 8px;
            background: rgba(255,255,255,0.06);
            color: var(--fluvy-text-secondary, var(--secondary-text-color));
          }
          .empty {
            text-align: center;
            padding: 14px 12px;
            border-radius: 14px;
            background: rgba(74, 196, 126, 0.08);
            color: #6ce09e;
            font-size: 13px;
            font-weight: 600;
          }
          .foot {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
            padding-top: 6px;
            border-top: 1px solid rgba(255,255,255,0.06);
            font-size: 11px;
            color: var(--fluvy-text-secondary, var(--secondary-text-color));
          }
        </style>
        <div class="card">
          <div class="head">
            <div class="head-left">
              <div class="title"></div>
              <span class="pill occ-pill"></span>
            </div>
            <div class="head-right">
              <button type="button" class="btn ble-toggle">
                <span class="dot ble-dot"></span>
                <span class="ble-btn-txt">BLE ▾</span>
              </button>
              <button type="button" class="btn playback-btn">Playback ↗</button>
            </div>
          </div>
          <div class="conclusion"></div>
          <div class="ble-drawer" hidden></div>
          <div class="fp-wrap" hidden>
            <div class="fp-tabs"></div>
            <div class="fp-stage">
              <svg viewBox="0 0 1000 580" preserveAspectRatio="xMidYMid meet"></svg>
            </div>
          </div>
          <div class="rooms"></div>
          <div class="foot"></div>
        </div>
      `;

      this.shadowRoot.querySelector(".ble-toggle").addEventListener("click", () => {
        this._bleOpen = !this._bleOpen;
        this.shadowRoot.querySelector(".ble-drawer").hidden = !this._bleOpen;
        this.shadowRoot.querySelector(".ble-btn-txt").textContent = this._bleOpen ? "BLE ▴" : "BLE ▾";
      });
      this.shadowRoot.querySelector(".playback-btn").addEventListener("click", () => {
        this._navigate(this._config.playback_path);
      });
    }

    _orderedFloors() {
      if (!this._floorplan?.floors) return [];
      const rank = { main: 0, upstairs: 1, basement: 2 };
      return [...this._floorplan.floors].sort(
        (a, b) => (rank[a.id] ?? a.order ?? 9) - (rank[b.id] ?? b.order ?? 9)
      );
    }

    _renderFloorTabs() {
      const wrap = this.shadowRoot?.querySelector(".fp-wrap");
      const tabs = this.shadowRoot?.querySelector(".fp-tabs");
      if (!wrap || !tabs || !this._floorplan) return;

      const floors = this._orderedFloors();
      if (!floors.length || this._config.show_floorplan === false) {
        wrap.hidden = true;
        return;
      }
      wrap.hidden = false;
      if (!this._selectedFloor) this._selectedFloor = floors[0].id;

      tabs.innerHTML = "";
      for (const fl of floors) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "fp-tab" + (fl.id === this._selectedFloor ? " active" : "");
        b.textContent =
          fl.id === "main"
            ? "Main Floor"
            : fl.id === "upstairs"
            ? "Upper Level"
            : fl.id === "basement"
            ? "Basement"
            : fl.name || fl.id;
        b.addEventListener("click", () => {
          this._userPickedFloor = true;
          this._selectedFloor = fl.id;
          this._renderFloorTabs();
          this._update();
        });
        tabs.appendChild(b);
      }
    }

    _renderFloorSvg(roomIndex, bestEkf) {
      const svg = this.shadowRoot?.querySelector(".fp-stage svg");
      if (!svg || !this._floorplan) return;
      const floors = this._orderedFloors();
      const fl = floors.find((f) => f.id === this._selectedFloor) || floors[0];
      if (!fl) return;

      const canvas = this._floorplan.canvas || { width: 1000, height: 580 };
      svg.setAttribute("viewBox", `0 0 ${canvas.width} ${canvas.height}`);
      const ns = "http://www.w3.org/2000/svg";
      svg.innerHTML = "";

      // Opaque floor backdrop so nothing bleeds through per floor
      const bg = document.createElementNS(ns, "rect");
      bg.setAttribute("x", "0");
      bg.setAttribute("y", "0");
      bg.setAttribute("width", String(canvas.width));
      bg.setAttribute("height", String(canvas.height));
      bg.setAttribute("fill", "#14161a");
      svg.appendChild(bg);

      if (this._config.show_underlay === true && fl.underlay_svg?.url) {
        const img = document.createElementNS(ns, "image");
        img.setAttribute("href", fl.underlay_svg.url);
        img.setAttribute("x", String(fl.underlay_svg.x ?? 0));
        img.setAttribute("y", String(fl.underlay_svg.y ?? 0));
        img.setAttribute("width", String(fl.underlay_svg.width ?? canvas.width));
        img.setAttribute("height", String(fl.underlay_svg.height ?? canvas.height));
        img.setAttribute("opacity", "0.2");
        svg.appendChild(img);
      }

      const floorRooms = (this._floorplan.rooms || [])
        .filter((r) => (r.floor || "main") === fl.id)
        .sort((a, b) => (b.width || 0) * (b.height || 0) - (a.width || 0) * (a.height || 0));

      for (const r of floorRooms) {
        const info =
          roomIndex.get(slugifyRoom(r.id)) ||
          roomIndex.get(slugifyRoom(r.name)) ||
          null;
        const meta = info
          ? STATE_META[info.state] || { label: info.state, tone: "blue" }
          : { label: "Vacant", tone: "muted" };
        const tone = info && (info.pct >= this._config.min_probability || info.state !== "vacant")
          ? meta.tone
          : "muted";

        const g = document.createElementNS(ns, "g");
        g.setAttribute("class", "fp-room");
        if (info?.eid) {
          g.addEventListener("click", () => this._openMoreInfo(info.eid));
        }

        let shape;
        if (r.svg_path) {
          shape = document.createElementNS(ns, "path");
          shape.setAttribute("d", r.svg_path);
        } else {
          shape = document.createElementNS(ns, "rect");
          shape.setAttribute("x", String(r.x));
          shape.setAttribute("y", String(r.y));
          shape.setAttribute("width", String(r.width));
          shape.setAttribute("height", String(r.height));
          shape.setAttribute("rx", "8");
        }
        shape.setAttribute("class", "fp-shape");
        shape.setAttribute("fill", TONE_FILLS[tone] || TONE_FILLS.muted);
        shape.setAttribute("stroke", TONE_STROKES[tone] || TONE_STROKES.muted);
        g.appendChild(shape);

        const cx = r.x + r.width / 2;
        const cy = r.y + r.height / 2;

        const nameEl = document.createElementNS(ns, "text");
        nameEl.setAttribute("class", "fp-name");
        nameEl.setAttribute("x", String(cx));
        nameEl.setAttribute("y", String(tone === "muted" ? cy + 4 : cy - 5));
        const shortName = String(r.name || "")
          .replace(/^Basement /, "")
          .replace(/^Upstairs /, "");
        nameEl.textContent = shortName;
        g.appendChild(nameEl);

        if (tone !== "muted" && info) {
          const pctEl = document.createElementNS(ns, "text");
          pctEl.setAttribute("class", "fp-pct");
          pctEl.setAttribute("x", String(cx));
          pctEl.setAttribute("y", String(cy + 15));
          pctEl.textContent = `${Math.round(info.pct)}%`;
          g.appendChild(pctEl);
        }

        if (bestEkf.entity && info?.eid === bestEkf.entity && bestEkf.pct >= 30) {
          const ring = document.createElementNS(ns, "circle");
          ring.setAttribute("class", "fp-ekf-ring");
          ring.setAttribute("cx", String(cx));
          ring.setAttribute("cy", String(cy - 24));
          ring.setAttribute("r", "10");
          g.appendChild(ring);

          const dot = document.createElementNS(ns, "circle");
          dot.setAttribute("class", "fp-ekf-dot");
          dot.setAttribute("cx", String(cx));
          dot.setAttribute("cy", String(cy - 24));
          dot.setAttribute("r", "5");
          g.appendChild(dot);
        }

        svg.appendChild(g);
      }
    }

    _update() {
      if (!this._hass || !this.shadowRoot) return;
      const h = this._hass;
      const c = this._config;

      this.shadowRoot.querySelector(".title").textContent = c.title;

      // Occupant pill
      const occSt = h.states[c.occupant_count];
      const occNum = occSt ? parseInt(occSt.state, 10) : 0;
      const occMode = occSt?.attributes?.occupancy_mode || (occNum > 0 ? "occupied" : "vacant");
      const occPill = this.shadowRoot.querySelector(".occ-pill");
      occPill.textContent = `${Number.isNaN(occNum) ? 0 : occNum} ${occNum === 1 ? "Occupant" : "Occupants"}`;
      occPill.className = `pill occ-pill ${occNum > 0 ? "green" : ""}`;

      // Collect all PDD room sensors
      const activeRooms = [];
      const roomIndex = new Map();
      let bestEkf = { room: "None", pct: 0, entity: null, state: "vacant" };
      let latestEkfTrack = null;

      for (const [eid, st] of Object.entries(h.states)) {
        if (!eid.startsWith("sensor.") || !eid.endsWith("_occupancy_probability")) continue;
        const pct = parseFloat(st.state);
        const numPct = Number.isNaN(pct) ? 0 : pct;
        const attrs = st.attributes || {};
        const occState = attrs.occupancy_state || "vacant";
        const roomName = (attrs.friendly_name || eid)
          .replace(/\s*Occupancy Probability$/i, "")
          .trim();
        const ekf = Number(attrs.ekf_room_probability_pct || 0);
        if (!latestEkfTrack && attrs.ekf_track && typeof attrs.ekf_track === "object") {
          latestEkfTrack = attrs.ekf_track;
        }

        const entry = {
          eid,
          name: roomName,
          pct: numPct,
          state: occState,
          cool: Number(attrs.cooling_remaining_sec || 0),
          drivers: parseDrivers(attrs),
          reason: attrs.state_reason || "",
          ekf,
        };
        roomIndex.set(slugifyRoom(roomName), entry);
        roomIndex.set(slugifyRoom(eid.replace(/^sensor\./, "").replace(/_occupancy_probability$/, "")), entry);

        if (ekf > bestEkf.pct) {
          bestEkf = { room: roomName, pct: ekf, entity: eid, state: occState };
        }
        if (numPct >= c.min_probability || occState !== "vacant") {
          activeRooms.push(entry);
        }
      }
      activeRooms.sort((a, b) => {
        const pa = STATE_PRIORITY[a.state] ?? 0;
        const pb = STATE_PRIORITY[b.state] ?? 0;
        if (pb !== pa) return pb - pa;
        return b.pct - a.pct;
      });

      const conclusion = resolveConclusion(
        bestEkf,
        activeRooms,
        Number.isNaN(occNum) ? 0 : occNum,
        c.occupant_count
      );

      // Auto-select floor containing PDD's concluded room (until user manually clicks a tab)
      if (this._floorplan && !this._userPickedFloor && conclusion.autoSelectFloor) {
        const matchRoom = (this._floorplan.rooms || []).find(
          (r) =>
            slugifyRoom(r.id) === slugifyRoom(conclusion.room) ||
            slugifyRoom(r.name) === slugifyRoom(conclusion.room)
        );
        if (matchRoom && matchRoom.floor && matchRoom.floor !== this._selectedFloor) {
          this._selectedFloor = matchRoom.floor;
          this._renderFloorTabs();
        }
      }

      // Raw BLE values (for tucked-away drawer + mismatch indicator)
      const bleVals = resolveBleValues(h.states, c, latestEkfTrack);
      const { areaEid, distEid, bleArea, bleFloor, bleDist, bleScanner, bleRssi, actP, totP } =
        bleVals;

      const isKnownRoomArea =
        bleArea !== "Unknown" &&
        !["home", "not_home", "away", "unknown", "unavailable"].includes(bleArea.toLowerCase());
      const mismatch =
        bestEkf.pct >= 30 &&
        isKnownRoomArea &&
        bleArea.toLowerCase() !== bestEkf.room.toLowerCase();
      this.shadowRoot.querySelector(".ble-dot").classList.toggle("show", mismatch);

      // Prominent PDD Conclusion Banner
      const conc = this.shadowRoot.querySelector(".conclusion");
      conc.innerHTML = `
        <div class="c-main">
          <div class="c-label">${c.person_name} · PDD Conclusion</div>
          <div class="c-room">${conclusion.room}</div>
        </div>
        <span class="pill ${conclusion.tone}">${conclusion.pillText}</span>
      `;
      conc.onclick = () => this._openMoreInfo(conclusion.entity || c.occupant_count);

      // Tucked-away BLE Drawer
      const bleEl = this.shadowRoot.querySelector(".ble-drawer");
      const bleItems = [
        { k: "Raw BLE Area", v: bleArea, eid: areaEid },
        { k: "Distance", v: bleDist, eid: distEid },
        { k: "Winning Scanner", v: bleScanner, eid: c.ble_scanner },
        { k: "RSSI", v: bleRssi, eid: c.ble_rssi },
        { k: "BLE Floor", v: bleFloor, eid: c.ble_floor },
        { k: "Proxies", v: `${actP}/${totP}`, eid: c.active_proxies },
      ];
      bleEl.innerHTML = "";
      for (const bi of bleItems) {
        const div = document.createElement("div");
        div.className = "ble-item";
        div.innerHTML = `<div class="ble-k">${bi.k}</div><div class="ble-v">${bi.v}</div>`;
        div.addEventListener("click", () => this._openMoreInfo(bi.eid));
        bleEl.appendChild(div);
      }

      // Live Mini-Floorplan
      if (this._floorplan && c.show_floorplan !== false) {
        this._renderFloorSvg(roomIndex, bestEkf);
      }

      // Active & Holding Rooms List
      const roomsEl = this.shadowRoot.querySelector(".rooms");
      roomsEl.innerHTML = "";
      if (!activeRooms.length) {
        const empty = document.createElement("div");
        empty.className = "empty";
        empty.textContent = "All rooms vacant — no active or holding occupancy";
        roomsEl.appendChild(empty);
      } else {
        for (const r of activeRooms) {
          const meta = STATE_META[r.state] || { label: r.state.replace(/_/g, " "), tone: "blue" };
          const coolStr = r.cool > 0 ? ` · ${Math.round(r.cool)}s` : "";
          const el = document.createElement("div");
          el.className = "room";
          el.innerHTML = `
            <div class="room-top">
              <div class="room-name">
                <span>${r.name}</span>
                <span class="pill ${meta.tone}">${meta.label}${coolStr}</span>
              </div>
              <span class="pct">${Math.round(r.pct)}%</span>
            </div>
            <div class="bar-track"><div class="bar-fill ${meta.tone}" style="width:${Math.min(100, Math.max(2, r.pct))}%"></div></div>
            <div class="drivers"></div>
          `;
          const dWrap = el.querySelector(".drivers");
          if (r.drivers.length) {
            for (const d of r.drivers) {
              const sp = document.createElement("span");
              sp.className = "chip";
              sp.textContent = d;
              dWrap.appendChild(sp);
            }
          } else if (r.reason) {
            const sp = document.createElement("span");
            sp.className = "chip";
            sp.textContent = r.reason;
            dWrap.appendChild(sp);
          }
          el.addEventListener("click", () => this._openMoreInfo(r.eid));
          roomsEl.appendChild(el);
        }
      }

      // Perimeter footer
      const foot = this.shadowRoot.querySelector(".foot");
      const evs = occSt?.attributes?.recent_door_events;
      if (Array.isArray(evs) && evs.length) {
        const ev = evs[0];
        foot.innerHTML = `<span>Last perimeter: <b>${ev.room || ev.door}</b> (${ev.vector || "event"})</span><span>Mode: ${occMode}</span>`;
      } else {
        foot.innerHTML = `<span>Showing rooms ≥${c.min_probability}% or active</span><span>Mode: ${occMode}</span>`;
      }
    }
  }

  if (!customElements.get(CARD_TAG)) {
    customElements.define(CARD_TAG, PddPresenceCard);
  }

  window.customCards = window.customCards || [];
  if (!window.customCards.some((c) => c.type === CARD_TAG)) {
    window.customCards.push({
      type: CARD_TAG,
      name: "PDD Presence Card",
      description: "Live floorplan, active/holding room drivers, PDD conclusion, and tucked-away BLE details.",
      preview: true,
    });
  }
})();
