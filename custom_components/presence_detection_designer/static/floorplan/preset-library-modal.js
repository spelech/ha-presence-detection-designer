import { PDD_DEVICE_MODEL_PRESETS } from "../shared/defaults.js";
import {
  deleteDevicePreset,
  importDevicePresets,
  saveDevicePreset,
} from "../shared/api-client.js";

const CATEGORY_LABELS = {
  all: "All",
  camera: "📹 Cameras",
  pir_motion: "📡 PIR / mmWave",
  door_contact: "🚪 Door Contacts",
  ble_proxy: "📶 BLE Proxies",
};

const PX_PER_FT = 15.8;

export function getMergedDevicePresets(panel) {
  const base = {};
  if (typeof PDD_DEVICE_MODEL_PRESETS !== "undefined" && PDD_DEVICE_MODEL_PRESETS) {
    for (const [k, v] of Object.entries(PDD_DEVICE_MODEL_PRESETS)) {
      base[k] = { ...v, builtin: v.builtin !== false };
    }
  }
  if (panel && panel._devicePresets && typeof panel._devicePresets === "object") {
    for (const [k, v] of Object.entries(panel._devicePresets)) {
      if (v && typeof v === "object") {
        base[k] = { ...v };
      }
    }
  }
  return base;
}

export function renderPresetSelectOptions(panel, category, selectedId) {
  const all = Object.values(getMergedDevicePresets(panel)).filter(
    (p) => (p.category || p.device_type) === category
  );
  const custom = all
    .filter((p) => p.builtin === false)
    .sort((a, b) => String(a.label || a.name).localeCompare(String(b.label || b.name)));
  const builtin = all
    .filter((p) => p.builtin !== false)
    .sort((a, b) => String(a.label || a.name).localeCompare(String(b.label || b.name)));

  const fmtOpt = (p) => {
    const suffix = p.fov_deg
      ? ` — ${Number(p.fov_deg)}° FOV${p.range_ft ? ` / ${Number(p.range_ft)}ft` : ""}`
      : p.radius_px
        ? ` — r=${Number(p.radius_px)}px`
        : "";
    return `<option value="${panel._escape(p.id)}" ${
      selectedId === p.id ? "selected" : ""
    }>${panel._escape(p.label || p.name)}${suffix}</option>`;
  };

  let html = "";
  if (custom.length > 0) {
    html += `<optgroup label="★ My Saved Presets (${custom.length})">${custom.map(fmtOpt).join("")}</optgroup>`;
  }
  if (builtin.length > 0) {
    html += `<optgroup label="Built-in Models (${builtin.length})">${builtin.map(fmtOpt).join("")}</optgroup>`;
  }
  return html;
}

function defaultDraft(category = "pir_motion") {
  if (category === "camera") {
    return {
      id: "",
      name: "",
      manufacturer: "",
      model: "",
      category: "camera",
      fov_deg: 105,
      vertical_fov_deg: 58,
      mount_pitch_deg: 15,
      range_ft: 30,
      default_range_px: Math.round(30 * PX_PER_FT),
      description: "",
    };
  }
  if (category === "door_contact") {
    return {
      id: "",
      name: "",
      manufacturer: "",
      model: "",
      category: "door_contact",
      actuation_gap_mm: 20,
      response_ms: 150,
      description: "",
    };
  }
  if (category === "ble_proxy") {
    return {
      id: "",
      name: "",
      manufacturer: "",
      model: "",
      category: "ble_proxy",
      radius_px: 210,
      description: "",
    };
  }
  return {
    id: "",
    name: "",
    manufacturer: "",
    model: "",
    category: "pir_motion",
    fov_deg: 120,
    range_ft: 20,
    default_range_px: Math.round(20 * PX_PER_FT),
    inner_fov_deg: "",
    inner_range_ft: "",
    cooldown_sec: 30,
    description: "",
  };
}

function summarizeSpecs(p) {
  const parts = [];
  if (p.fov_deg) parts.push(`${Number(p.fov_deg)}° FOV`);
  if (p.range_ft) parts.push(`${Number(p.range_ft)} ft`);
  else if (p.default_range_px) parts.push(`${Number(p.default_range_px)} px`);
  if (p.inner_fov_deg && (p.inner_range_ft || p.inner_range_px)) {
    parts.push(`Dual-lobe ${Number(p.inner_fov_deg)}°`);
  }
  if (p.cooldown_sec !== undefined && p.cooldown_sec !== null && p.cooldown_sec !== "") {
    parts.push(`${Number(p.cooldown_sec)}s reset`);
  }
  if (p.radius_px) parts.push(`r=${Number(p.radius_px)}px`);
  if (p.actuation_gap_mm) parts.push(`${Number(p.actuation_gap_mm)}mm gap`);
  return parts.join(" · ");
}

export function renderPresetLibraryModal(panel) {
  if (!panel._presetLibraryOpen) return "";

  const allPresets = Object.values(getMergedDevicePresets(panel));
  const filterCat = panel._presetLibraryFilter || "all";
  const query = String(panel._presetLibraryQuery || "").trim().toLowerCase();
  const filtered = allPresets
    .filter((p) => filterCat === "all" || (p.category || p.device_type) === filterCat)
    .filter((p) => {
      if (!query) return true;
      const hay = `${p.id} ${p.name || ""} ${p.label || ""} ${p.manufacturer || ""} ${p.model || ""} ${p.description || ""}`.toLowerCase();
      return hay.includes(query);
    })
    .sort((a, b) => {
      if (Boolean(a.builtin === false) !== Boolean(b.builtin === false)) {
        return a.builtin === false ? -1 : 1;
      }
      return String(a.label || a.name).localeCompare(String(b.label || b.name));
    });

  const draft = panel._presetDraft || defaultDraft(filterCat === "all" ? "pir_motion" : filterCat);
  const cat = draft.category || "pir_motion";
  const customCount = allPresets.filter((p) => p.builtin === false).length;

  return `
    <div class="modal-backdrop" id="preset-library-backdrop" style="position:fixed;inset:0;background:rgba(0,0,0,0.62);z-index:1200;display:flex;align-items:center;justify-content:center;padding:16px;">
      <div class="ha-card" style="width:min(960px,96vw);max-height:90vh;overflow:auto;margin:0;padding:18px;box-shadow:0 18px 48px rgba(0,0,0,0.45);">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:12px;flex-wrap:wrap;">
          <div>
            <h2 class="card-title" style="margin:0;font-size:18px;">📦 Hardware Spec Library</h2>
            <div style="font-size:12px;color:var(--ha-muted);">
              Save reusable specs for any camera, PIR, mmWave, door contact, or BLE proxy brand and recall them across floors.
            </div>
          </div>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
            <button type="button" class="btn btn-sm" id="btn-preset-export" ${customCount === 0 ? "disabled" : ""} title="Export your custom presets as JSON">⬇ Export (${customCount})</button>
            <button type="button" class="btn btn-sm" id="btn-preset-toggle-import">⬆ Import JSON</button>
            <button type="button" class="btn btn-sm" id="btn-preset-close">✕ Close</button>
          </div>
        </div>

        ${
          panel._presetImportOpen
            ? `<div style="margin-bottom:12px;padding:10px;border:1px solid var(--ha-divider);border-radius:8px;background:var(--ha-subtle);">
                <div style="font-size:12px;font-weight:600;margin-bottom:6px;">Paste Preset Pack JSON (array or id-keyed object)</div>
                <textarea id="preset-import-json" class="input" rows="4" style="width:100%;font-family:var(--ha-mono);font-size:11.5px;" placeholder='[{"name":"Hikvision DS-2CD2387G2","category":"camera","fov_deg":103,"range_ft":30}]'></textarea>
                <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:6px;">
                  <button type="button" class="btn btn-sm" id="btn-preset-import-cancel">Cancel</button>
                  <button type="button" class="btn btn-sm btn-primary" id="btn-preset-import-run">Import Presets</button>
                </div>
              </div>`
            : ""
        }

        <div style="display:grid;grid-template-columns:1.15fr 1fr;gap:14px;align-items:start;">
          <!-- Left: Catalog browser -->
          <div style="border:1px solid var(--ha-divider);border-radius:8px;padding:10px;background:var(--ha-subtle);">
            <div style="display:flex;gap:4px;flex-wrap:wrap;margin-bottom:8px;">
              ${Object.entries(CATEGORY_LABELS)
                .map(
                  ([k, lbl]) =>
                    `<button type="button" class="btn btn-sm preset-cat-btn ${filterCat === k ? "btn-primary" : ""}" data-cat="${k}" style="padding:3px 8px;font-size:11.5px;">${lbl}</button>`
                )
                .join("")}
            </div>
            <input type="text" id="preset-search-input" class="input" placeholder="Search brand, model, or spec..." value="${panel._escape(
              panel._presetLibraryQuery || ""
            )}" style="width:100%;margin-bottom:8px;font-size:12px;" />
            <div style="display:flex;flex-direction:column;gap:6px;max-height:420px;overflow:auto;">
              ${
                filtered.length === 0
                  ? `<div style="font-size:12px;color:var(--ha-muted);padding:12px;text-align:center;">No matching hardware presets. Create one on the right!</div>`
                  : filtered
                      .map((p) => {
                        const isCustom = p.builtin === false;
                        return `
                          <div style="background:var(--ha-card);border:1px solid var(--ha-divider);border-radius:7px;padding:8px 10px;">
                            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px;">
                              <div>
                                <div style="font-size:12.5px;font-weight:600;">
                                  ${panel._escape(p.label || p.name)}
                                  <span style="font-size:10px;padding:1px 5px;border-radius:4px;margin-left:4px;background:${
                                    isCustom ? "rgba(59,130,246,0.18)" : "rgba(148,163,184,0.16)"
                                  };color:${isCustom ? "var(--ha-primary,#3b82f6)" : "var(--ha-muted)"};">${
                                    isCustom ? "Custom" : "Built-in"
                                  }</span>
                                </div>
                                <div style="font-size:11px;color:var(--ha-muted);margin-top:2px;">${panel._escape(
                                  summarizeSpecs(p)
                                )}</div>
                              </div>
                              <div style="display:flex;gap:4px;flex-shrink:0;">
                                <button type="button" class="btn btn-sm btn-preset-edit" data-preset-id="${panel._escape(
                                  p.id
                                )}" style="padding:2px 7px;font-size:11px;">${isCustom ? "Edit" : "Clone"}</button>
                                ${
                                  isCustom
                                    ? `<button type="button" class="btn btn-sm btn-preset-delete" data-preset-id="${panel._escape(
                                        p.id
                                      )}" style="padding:2px 7px;font-size:11px;color:var(--ha-danger-text);">Delete</button>`
                                    : ""
                                }
                              </div>
                            </div>
                          </div>`;
                      })
                      .join("")
              }
            </div>
          </div>

          <!-- Right: Create / Edit Spec Form -->
          <div style="border:1px solid var(--ha-divider);border-radius:8px;padding:12px;background:var(--ha-card);">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
              <strong style="font-size:13px;">${draft.id ? `Editing: ${panel._escape(draft.id)}` : "New Hardware Preset"}</strong>
              <button type="button" class="btn btn-sm" id="btn-preset-new" style="padding:2px 8px;font-size:11px;">+ New Blank</button>
            </div>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:8px;">
              <div>
                <small>Category</small>
                <select id="preset-f-category" class="select" style="font-size:12px;">
                  <option value="camera" ${cat === "camera" ? "selected" : ""}>Camera</option>
                  <option value="pir_motion" ${cat === "pir_motion" ? "selected" : ""}>PIR / mmWave</option>
                  <option value="door_contact" ${cat === "door_contact" ? "selected" : ""}>Door Contact</option>
                  <option value="ble_proxy" ${cat === "ble_proxy" ? "selected" : ""}>BLE Proxy</option>
                </select>
              </div>
              <div>
                <small>Brand / Manufacturer</small>
                <input type="text" id="preset-f-manufacturer" class="input" placeholder="e.g. Hikvision, Aqara" value="${panel._escape(
                  draft.manufacturer || ""
                )}" />
              </div>
            </div>
            <div style="display:grid;grid-template-columns:1.2fr 1fr;gap:8px;margin-bottom:8px;">
              <div>
                <small>Preset Display Name *</small>
                <input type="text" id="preset-f-name" class="input" placeholder="e.g. Aqara P1 (170° / 7m)" value="${panel._escape(
                  draft.name || draft.label || ""
                )}" />
              </div>
              <div>
                <small>Model Code</small>
                <input type="text" id="preset-f-model" class="input" placeholder="e.g. MS-S02" value="${panel._escape(
                  draft.model || ""
                )}" />
              </div>
            </div>

            ${
              cat === "camera" || cat === "pir_motion"
                ? `
              <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin-bottom:8px;">
                <div><small>H-FOV (°)</small><input type="number" id="preset-f-fov" class="input" min="10" max="360" value="${draft.fov_deg ?? 110}" /></div>
                <div><small>Range (ft)</small><input type="number" id="preset-f-range-ft" class="input" step="0.5" min="1" max="150" value="${
                  draft.range_ft ?? (draft.default_range_px ? (Number(draft.default_range_px) / PX_PER_FT).toFixed(1) : 20)
                }" /></div>
                <div><small>Range (px)</small><input type="number" id="preset-f-range-px" class="input" min="20" max="2000" value="${
                  draft.default_range_px ?? Math.round((Number(draft.range_ft) || 20) * PX_PER_FT)
                }" /></div>
              </div>`
                : ""
            }
            ${
              cat === "camera"
                ? `
              <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:8px;">
                <div><small>Vertical FOV (°)</small><input type="number" id="preset-f-vfov" class="input" min="10" max="180" value="${draft.vertical_fov_deg ?? 58}" /></div>
                <div><small>Mount Pitch (°)</small><input type="number" id="preset-f-pitch" class="input" min="0" max="90" value="${draft.mount_pitch_deg ?? 15}" /></div>
              </div>`
                : ""
            }
            ${
              cat === "pir_motion"
                ? `
              <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin-bottom:8px;">
                <div><small>Reset Cooldown (s)</small><input type="number" id="preset-f-cooldown" class="input" min="0" max="3600" value="${draft.cooldown_sec ?? 30}" /></div>
                <div><small>Inner Lobe FOV (°)</small><input type="number" id="preset-f-inner-fov" class="input" placeholder="Optional" value="${draft.inner_fov_deg ?? ""}" /></div>
                <div><small>Inner Range (ft)</small><input type="number" id="preset-f-inner-ft" class="input" step="0.5" placeholder="Optional" value="${
                  draft.inner_range_ft ?? (draft.inner_range_px ? (Number(draft.inner_range_px) / PX_PER_FT).toFixed(1) : "")
                }" /></div>
              </div>`
                : ""
            }
            ${
              cat === "door_contact"
                ? `
              <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:8px;">
                <div><small>Actuation Gap (mm)</small><input type="number" id="preset-f-gap" class="input" value="${draft.actuation_gap_mm ?? 20}" /></div>
                <div><small>Response (ms)</small><input type="number" id="preset-f-resp" class="input" value="${draft.response_ms ?? 150}" /></div>
              </div>`
                : ""
            }
            ${
              cat === "ble_proxy"
                ? `
              <div style="margin-bottom:8px;">
                <small>Coverage Radius (px)</small>
                <input type="number" id="preset-f-radius" class="input" min="40" max="1000" value="${draft.radius_px ?? 210}" />
              </div>`
                : ""
            }

            <div style="margin-bottom:10px;">
              <small>Notes / Description</small>
              <input type="text" id="preset-f-desc" class="input" placeholder="Optional mounting or datasheet notes" value="${panel._escape(
                draft.description || ""
              )}" />
            </div>

            <div style="display:flex;justify-content:flex-end;gap:8px;">
              <button type="button" class="btn btn-primary" id="btn-preset-save">💾 Save Preset${
                panel._presetApplyTarget ? " & Apply" : ""
              }</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  `;
}

export function bindPresetLibraryEvents(panel, root) {
  if (!panel._presetLibraryOpen) return;

  const close = () => {
    panel._presetLibraryOpen = false;
    panel._presetApplyTarget = null;
    panel._presetImportOpen = false;
    panel.render();
  };

  root.querySelector("#btn-preset-close")?.addEventListener("click", close);
  root.querySelector("#preset-library-backdrop")?.addEventListener("click", (e) => {
    if (e.target && e.target.id === "preset-library-backdrop") close();
  });

  root.querySelectorAll(".preset-cat-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      panel._presetLibraryFilter = btn.dataset.cat || "all";
      panel.render();
    });
  });

  root.querySelector("#preset-search-input")?.addEventListener("input", (e) => {
    panel._presetLibraryQuery = e.target.value;
    panel.render();
    const inp = panel.shadowRoot?.querySelector("#preset-search-input");
    if (inp) {
      inp.focus();
      inp.setSelectionRange(inp.value.length, inp.value.length);
    }
  });

  root.querySelector("#preset-f-category")?.addEventListener("change", (e) => {
    const prev = panel._presetDraft || {};
    panel._presetDraft = { ...defaultDraft(e.target.value), name: prev.name || "", manufacturer: prev.manufacturer || "", model: prev.model || "" };
    panel.render();
  });

  root.querySelector("#preset-f-range-ft")?.addEventListener("input", (e) => {
    const ft = parseFloat(e.target.value);
    const pxEl = root.querySelector("#preset-f-range-px");
    if (!Number.isNaN(ft) && pxEl) {
      pxEl.value = String(Math.round(ft * PX_PER_FT));
    }
  });

  root.querySelector("#btn-preset-new")?.addEventListener("click", () => {
    panel._presetApplyTarget = null;
    panel._presetDraft = defaultDraft(
      panel._presetLibraryFilter && panel._presetLibraryFilter !== "all"
        ? panel._presetLibraryFilter
        : "pir_motion"
    );
    panel.render();
  });

  root.querySelectorAll(".btn-preset-edit").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pid = btn.dataset.presetId;
      const p = getMergedDevicePresets(panel)[pid];
      if (!p) return;
      panel._presetApplyTarget = null;
      panel._presetDraft = p.builtin === false
        ? { ...p }
        : { ...p, id: "", name: `${p.label || p.name} (Custom)`, label: `${p.label || p.name} (Custom)`, builtin: false };
      panel.render();
    });
  });

  root.querySelectorAll(".btn-preset-delete").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const pid = btn.dataset.presetId;
      if (!pid) return;
      await deleteDevicePreset(panel, pid);
    });
  });

  root.querySelector("#btn-preset-save")?.addEventListener("click", async () => {
    const cat = root.querySelector("#preset-f-category")?.value || "pir_motion";
    const name = String(root.querySelector("#preset-f-name")?.value || "").trim();
    if (!name) {
      panel.showToast("Please enter a Preset Display Name.", "error");
      return;
    }
    const payload = {
      id: (panel._presetDraft && panel._presetDraft.id) || "",
      name,
      label: name,
      category: cat,
      manufacturer: String(root.querySelector("#preset-f-manufacturer")?.value || "").trim(),
      model: String(root.querySelector("#preset-f-model")?.value || "").trim(),
      description: String(root.querySelector("#preset-f-desc")?.value || "").trim(),
    };
    if (cat === "camera" || cat === "pir_motion") {
      payload.fov_deg = Number(root.querySelector("#preset-f-fov")?.value || 110);
      payload.range_ft = Number(root.querySelector("#preset-f-range-ft")?.value || 20);
      payload.default_range_px = Number(root.querySelector("#preset-f-range-px")?.value || 316);
    }
    if (cat === "camera") {
      payload.horizontal_fov_deg = payload.fov_deg;
      payload.vertical_fov_deg = Number(root.querySelector("#preset-f-vfov")?.value || 58);
      payload.mount_pitch_deg = Number(root.querySelector("#preset-f-pitch")?.value || 15);
    }
    if (cat === "pir_motion") {
      payload.cooldown_sec = Number(root.querySelector("#preset-f-cooldown")?.value || 30);
      const ifov = root.querySelector("#preset-f-inner-fov")?.value;
      const ift = root.querySelector("#preset-f-inner-ft")?.value;
      if (ifov && ift) {
        payload.inner_fov_deg = Number(ifov);
        payload.inner_range_ft = Number(ift);
      }
    }
    if (cat === "door_contact") {
      payload.actuation_gap_mm = Number(root.querySelector("#preset-f-gap")?.value || 20);
      payload.response_ms = Number(root.querySelector("#preset-f-resp")?.value || 150);
    }
    if (cat === "ble_proxy") {
      payload.radius_px = Number(root.querySelector("#preset-f-radius")?.value || 210);
    }

    const saved = await saveDevicePreset(panel, payload);
    if (saved && panel._presetApplyTarget) {
      const { type, id } = panel._presetApplyTarget;
      const list = type === "camera" ? panel._floorplan?.cameras : panel._floorplan?.sensors;
      const item = (list || []).find((x) => (x.id || x.camera_entity) === id);
      if (item) {
        panel._pushFpUndo();
        item.model_preset = saved.id;
        if (saved.fov_deg) item.fov_deg = Number(saved.fov_deg);
        if (saved.default_range_px) item.range_px = Number(saved.default_range_px);
        if (saved.inner_fov_deg && saved.inner_range_px) {
          item.inner_fov_deg = Number(saved.inner_fov_deg);
          item.inner_range_px = Number(saved.inner_range_px);
        }
        panel._compiledTopology = panel._compileFloorplanClient(panel._floorplan);
        panel._debounceSaveFloorplan();
      }
      panel._presetApplyTarget = null;
      panel._presetLibraryOpen = false;
    }
    panel.render();
  });

  root.querySelector("#btn-preset-export")?.addEventListener("click", () => {
    const custom = Object.values(getMergedDevicePresets(panel)).filter((p) => p.builtin === false);
    const blob = new Blob([JSON.stringify(custom, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "pdd-device-presets.json";
    a.click();
    URL.revokeObjectURL(url);
    panel.showToast(`Exported ${custom.length} custom preset(s)`, "info");
  });

  root.querySelector("#btn-preset-toggle-import")?.addEventListener("click", () => {
    panel._presetImportOpen = !panel._presetImportOpen;
    panel.render();
  });
  root.querySelector("#btn-preset-import-cancel")?.addEventListener("click", () => {
    panel._presetImportOpen = false;
    panel.render();
  });
  root.querySelector("#btn-preset-import-run")?.addEventListener("click", async () => {
    const raw = String(root.querySelector("#preset-import-json")?.value || "").trim();
    if (!raw) return;
    try {
      const parsed = JSON.parse(raw);
      await importDevicePresets(panel, parsed, false);
      panel._presetImportOpen = false;
      panel.render();
    } catch (err) {
      panel.showToast(`Invalid JSON: ${err.message}`, "error");
    }
  });
}
