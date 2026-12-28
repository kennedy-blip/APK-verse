"use strict";
/* APKverse private hub frontend — vanilla JS, no build step. */

const $ = (sel) => document.querySelector(sel);
const state = { apps: [], selectedId: null, landscape: false, settings: {}, devices: [] };

function toast(message, kind = "info", ms = 4200) {
  const wrap = $("#toasts");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  wrap.appendChild(el);
  setTimeout(() => el.remove(), ms);
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch (e) { /* keep status text */ }
    throw new Error(detail);
  }
  return res.json();
}

function serial() { return $("#serialSelect").value || null; }
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}
function fmtSize(n) {
  if (!n) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let v = n, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v.toFixed(v >= 10 || i === 0 ? 0 : 1)} ${units[i]}`;
}

/* ── System / devices ────────────────────────────────────── */
async function refreshSystem() {
  try {
    const sys = await api("/api/system");
    state.settings = sys.settings || {};
    applySettingsToForm();
    const t = sys.tools || {};
    const chip = (id, label, ok, warn) => {
      const el = $(id);
      el.textContent = `${label}: ${ok ? "found" : "missing"}`;
      el.className = `chip ${ok ? "ok" : warn ? "warn" : "bad"}`;
      if (ok && t[label.split(":")[0].trim().toLowerCase()]?.version) {
        el.textContent += ` · ${t[label.split(":")[0].trim().toLowerCase()].version}`;
      }
    };
    chip("#chipAdb", "adb", t.adb?.found, false);
    chip("#chipEmu", "emulator", t.emulator?.found, false);
    const virt = sys.virtualization || {};
    const vEl = $("#chipVirt");
    if (virt.likely_enabled === true) { vEl.textContent = "virtualization: enabled"; vEl.className = "chip ok"; }
    else if (virt.likely_enabled === false) { vEl.textContent = "virtualization: DISABLED (enable VT-x in BIOS)"; vEl.className = "chip bad"; }
    else { vEl.textContent = "virtualization: unknown"; vEl.className = "chip warn"; }

    const rows = [];
    rows.push(["Python", sys.python || "—"]);
    rows.push(["Platform", sys.platform || "—"]);
    for (const [name, tool] of Object.entries(t)) {
      rows.push([name, tool.found ? tool.path : `not found — ${tool.hint || ""}`]);
      if (tool.version) rows.push([`${name} version`, tool.version]);
    }
    rows.push(["Virtualization", virt.detail || "—"]);
    rows.push(["Data dir", sys.data_dir || "—"]);
    $("#systemInfo").innerHTML =
      "<dl class='kv'>" + rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("") + "</dl>";

    renderDevices(sys.devices || []);
    updateDeviceChip();
  } catch (err) {
    toast(`System check failed: ${err.message}`, "bad");
  }
}

function applySettingsToForm() {
  const s = state.settings;
  if (s.avd_name) $("#avdName").value = s.avd_name;
  if (s.gpu_mode) $("#gpuMode").value = s.gpu_mode;
  if (s.emulator_cores) $("#emuCores").value = s.emulator_cores;
  if (s.emulator_memory) $("#emuMemory").value = s.emulator_memory;
  if (s.cold_boot !== undefined) $("#coldBoot").checked = !(s.cold_boot === false || s.cold_boot === "false");
  if (s.emulator_fullscreen !== undefined) $("#emuFullscreen").checked = !(s.emulator_fullscreen === false || s.emulator_fullscreen === "false");
  if (s.soft_keyboard !== undefined) $("#softKeyboard").checked = !(s.soft_keyboard === false || s.soft_keyboard === "false");
  if (s.display_preset) $("#displayPreset").value = s.display_preset;
  if (s.audio_backend) $("#audioBackend").value = s.audio_backend;
  if (s.audio_watchdog !== undefined) $("#audioWatchdog").checked = !(s.audio_watchdog === false || s.audio_watchdog === "false");
  if (s.lean_guest !== undefined) updateLeanBtn(s.lean_guest === true || s.lean_guest === "true");
  if (s.stream_url) $("#streamUrl").value = s.stream_url;
}

function renderDevices(list) {
  state.devices = list;
  const sel = $("#serialSelect");
  const current = sel.value;
  sel.innerHTML = list.length
    ? list.map((d) => `<option value="${esc(d.serial)}">${esc(d.serial)}${d.model ? " · " + esc(d.model) : ""}${d.state && d.state !== "device" ? " (" + esc(d.state) + ")" : ""}</option>`).join("")
    : '<option value="">— none —</option>';
  if (current && list.some((d) => d.serial === current)) sel.value = current;
  updateDeviceChip();
}

function updateDeviceChip() {
  const el = $("#chipDevice");
  const s = serial();
  if (s) { el.textContent = `device: ${s}`; el.className = "chip ok"; }
  else { el.textContent = "device: none"; el.className = "chip warn"; }
}

async function refreshDevices() {
  try {
    const data = await api("/api/devices");
    renderDevices(data.devices || []);
    if (!state.devices.length) toast("No Android device/emulator detected yet. Start the emulator (right panel), wait for boot, then refresh.", "info", 6000);
    updateStreamFromSelection();
  } catch (err) { toast(err.message, "bad"); }
}

/* ── Library ─────────────────────────────────────────────── */
const COMPAT_LABELS = {
  portable: ["portable · any CPU", "ok"],
  native_x86_64: ["x86_64 native", "ok"],
  needs_translation: ["ARM only · needs translation", "warn"],
  legacy_32bit: ["32-bit only · at risk", "bad"],
  unknown: ["unknown", ""],
};

function trialBadge(status) {
  const map = {
    untested: ["untested", ""],
    launches: ["launches", "info"],
    "usable-10min": ["usable ≥10 min", "ok"],
    failed: ["failed", "bad"],
  };
  const [label, cls] = map[status] || map.untested;
  return `<span class="badge ${cls}">${label}</span>`;
}

function renderApps() {
  const list = $("#appList");
  $("#appCount").textContent = String(state.apps.length);
  if (!state.apps.length) {
    list.innerHTML = '<p class="muted" id="emptyLibrary">No APKs yet. Drop a file above — it gets analysed (ABI, SDK, permissions, Google-services hints) and stored locally in <code>data/</code>.</p>';
    return;
  }
  list.innerHTML = "";
  for (const app of state.apps) {
    const card = document.createElement("div");
    card.className = "app-card" + (app.id === state.selectedId ? " selected" : "");
    const [compatLabel, compatCls] = COMPAT_LABELS[app.compatibility] || COMPAT_LABELS.unknown;
    const abiText = (app.abis && app.abis.length) ? app.abis.join(" · ") : "no native libs";
    card.innerHTML = `
      <h4>${esc(app.label || app.filename)}</h4>
      <div class="pkg">${app.package ? esc(app.package) : "<em>package unknown</em>"} · ${fmtSize(app.size_bytes)} · ${esc(app.container || "apk")}</div>
      <div class="badges">
        <span class="badge ${compatCls}">${compatLabel}</span>
        <span class="badge">${esc(abiText)}</span>
        ${app.likely_gms ? '<span class="badge gms">uses Google services</span>' : ""}
        ${app.target_sdk ? `<span class="badge">target SDK ${app.target_sdk}</span>` : ""}
        ${trialBadge(app.trial_status)}
      </div>
      ${app.last_install_status ? `<div class="pkg" style="margin-top:6px">last install: ${esc(app.last_install_status)}</div>` : ""}
      <div class="app-actions">
        <button class="btn" data-act="inspect">Inspect</button>
        <button class="btn" data-act="install">Install</button>
        <button class="btn" data-act="launch">Launch app</button>
      </div>`;
    card.addEventListener("click", (e) => {
      const act = e.target.closest("[data-act]")?.dataset.act;
      selectApp(app.id);
      if (act === "inspect") openDrawer(app);
      if (act === "install") installSelected();
      if (act === "launch") launchSelected();
    });
    list.appendChild(card);
  }
}

async function refreshApps() {
  try {
    const data = await api("/api/apps");
    state.apps = data.apps || [];
    renderApps();
  } catch (err) { toast(`Could not load library: ${err.message}`, "bad"); }
}

function selectApp(id) {
  state.selectedId = id;
  const app = state.apps.find((a) => a.id === id);
  renderApps();
  const has = Boolean(app);
  $("#installBtn").disabled = !has;
  $("#launchBtn").disabled = !has || !app.package;
  $("#uninstallFileBtn").disabled = !has;
  $("#selectedTrial").hidden = !has;
  $("#selectedInfo").textContent = has
    ? `${app.label || app.filename} — ${app.package || "package unknown"} · compat: ${app.compatibility}`
    : "Select an app in the library to install / launch / delete it.";
  if (has) {
    $("#trialStatus").value = app.trial_status || "untested";
    $("#trialNote").value = app.trial_note || "";
  }
}

async function uploadFiles(files) {
  const list = [...files].filter((f) => /\.(apk|apks|xapk|apkm|aab)$/i.test(f.name));
  if (!list.length) { toast("No supported APK/bundle files in that selection.", "bad"); return; }
  const prog = $("#uploadProgress"), bar = $("#uploadBar");
  prog.hidden = false;
  for (const file of list) {
    bar.style.width = "15%";
    try {
      const form = new FormData();
      form.append("file", file);
      const res = await fetch("/api/apps/upload", { method: "POST", body: form });
      bar.style.width = "85%";
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
      const data = await res.json();
      const a = data.app;
      toast(`Analysed ${a.filename} → ${a.compatibility}${a.package ? " · " + a.package : ""}`, "ok");
      selectApp(a.id);
    } catch (err) {
      toast(`Upload failed for ${file.name}: ${err.message}`, "bad");
    }
    bar.style.width = "100%";
  }
  prog.hidden = true;
  bar.style.width = "0%";
  await refreshApps();
  if (state.selectedId) selectApp(state.selectedId);
}

function openDrawer(app) {
  const a = app.analysis || {};
  const m = a.manifest || {};
  $("#drawerTitle").textContent = app.label || app.filename;
  const perms = m.permissions || app.permissions || [];
  const notes = a.compatibility_notes || app.compatibility_notes || [];
  $("#drawerBody").innerHTML = `
    <h4>Identity</h4>
    <ul>
      <li>Package: <code>${esc(app.package || "unknown")}</code></li>
      <li>Container: ${esc(app.container || "apk")} · ${fmtSize(app.size_bytes)}</li>
      <li>SHA-256: <code>${esc((app.sha256 || "").slice(0, 16))}…</code></li>
      <li>SDK: min ${esc(m.min_sdk ?? app.min_sdk ?? "—")} · target ${esc(m.target_sdk ?? app.target_sdk ?? "—")}</li>
      <li>Activities: ${esc(m.activities ?? "—")}</li>
      ${m.parse_error ? `<li>Manifest parse: ${esc(m.parse_error)}</li>` : ""}
    </ul>
    <h4>Native code</h4>
    <ul>
      <li>ABIs: ${esc((app.abis || []).join(", ") || "none (pure Java/Kotlin)")}</li>
      <li>Compatibility: <strong>${esc(app.compatibility)}</strong></li>
      ${notes.map((n) => `<li>${esc(n)}</li>`).join("")}
      <li>DEX files: ${esc((a.dex_files || []).join(", ") || "—")}</li>
      <li>Google services hint: ${app.likely_gms ? "yes (gms/firebase strings in dex)" : "no"} · Media strings: ${esc((a.media_strings || []).join(", ") || "none")}</li>
    </ul>
    <h4>Bundle contents</h4>
    <ul>${(a.splits || []).map((s) => `<li><code>${esc(s)}</code></li>`).join("") || "<li>(single APK)</li>"}
      ${a.has_obb ? "<li>Contains OBB expansion data</li>" : ""}</ul>
    <h4>Permissions (${perms.length})</h4>
    <ul>${perms.map((p) => `<li class="perm"><code>${esc(p)}</code></li>`).join("") || "<li>none declared</li>"}</ul>
    <h4>Trial</h4>
    <ul>
      <li>Status: ${esc(app.trial_status || "untested")}${app.trial_note ? " — " + esc(app.trial_note) : ""}</li>
      <li>Installs: ${esc(app.last_install_status || "not yet installed")}</li>
      <li>Launches: ${app.launch_count || 0}</li>
    </ul>`;
  $("#drawerBackdrop").hidden = false;
  $("#drawer").hidden = false;
}
function closeDrawer() { $("#drawerBackdrop").hidden = true; $("#drawer").hidden = true; }

/* ── Device actions ──────────────────────────────────────── */
async function installSelected() {
  if (!state.selectedId) return;
  toast("Installing… (large games can take a minute)", "info", 2500);
  try {
    const data = await api(`/api/apps/${state.selectedId}/install`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ serial: serial() }),
    });
    const r = data.result;
    toast(r.ok ? `Installed ✓ ${r.detail || ""}` : `Install failed: ${r.detail || r.error || "see logcat"}`, r.ok ? "ok" : "bad", 7000);
    if (data.app) {
      const i = state.apps.findIndex((x) => x.id === data.app.id);
      if (i >= 0) state.apps[i] = data.app;
      renderApps();
    }
    refreshInstalled();
  } catch (err) { toast(`Install error: ${err.message}`, "bad"); }
}

async function launchSelected() {
  if (!state.selectedId) return;
  try {
    const data = await api(`/api/apps/${state.selectedId}/launch`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ serial: serial() }),
    });
    const r = data.result;
    toast(r.ok ? "Launched ✓" : `Launch failed: ${r.detail || r.error || "unknown"}`, r.ok ? "ok" : "bad", 6000);
    if (r.ok) updateStreamFromSelection();
  } catch (err) { toast(`Launch error: ${err.message}`, "bad"); }
}

async function sendKey(key) {
  try {
    const r = await api("/api/device/keyevent", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ serial: serial(), key }),
    });
    if (!r.ok) toast(`Key ${key} failed: ${r.error || "no device"}`, "bad", 3000);
  } catch (err) { toast(err.message, "bad"); }
}

async function forceStopApp() {
  const app = state.apps.find((a) => a.id === state.selectedId);
  const pkg = app?.package || null;
  if (!pkg) { toast("Select an app in the Library first, then Stop app.", "info", 4000); return; }
  try {
    const r = await api("/api/device/force-stop", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ serial: serial(), package: pkg }),
    });
    toast(r.ok ? `Stopped ${pkg}` : `Stop failed: ${r.detail || r.error || "unknown"}`, r.ok ? "ok" : "bad", 4000);
  } catch (err) { toast(err.message, "bad"); }
}

async function applyGuestTweaks() {
  try {
    const r = await api("/api/device/apply-tweaks", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ serial: serial(), soft_keyboard: $("#softKeyboard").checked, display_preset: $("#displayPreset").value }),
    });
    if (r.ok) {
      const kb = $("#softKeyboard").checked
        ? "tap a text field — the on-screen keyboard should appear"
        : "physical-keyboard mode: click the emulator window, then just type";
      toast(`Fix applied (media volume ${r.media_level ?? "?"}, display enlarged to ${r.display_width ?? "?"}×${r.display_height ?? "?"}) — now ${kb}.`, "ok", 7000);
    } else {
      toast(`Fix failed: ${r.error || "device not ready — wait for the home screen, then retry"}`, "bad", 6000);
    }
  } catch (err) { toast(err.message, "bad"); }
}

async function diagnoseAudio() {
  const out = $("#logcatOut");
  try {
    out.hidden = false;
    out.textContent = "reading guest audio routing (streams, output device, offload)…";
    const r = await api("/api/device/diagnose-audio", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ serial: serial() }),
    });
    out.textContent = r.ok ? r.text : (r.error || "no device — start the emulator first");
    out.scrollIntoView({ behavior: "smooth", block: "nearest" });
    toast(r.ok ? "Speaker diagnosis printed below — send it to me if sound is still broken" : "Diagnosis failed: no device", r.ok ? "ok" : "bad", 6000);
  } catch (err) { toast(err.message, "bad"); }
}

let leanOn = false;

function updateLeanBtn(on) {
  leanOn = !!on;
  $("#leanGuestBtn").textContent = leanOn ? "🧹 Lean guest: ON" : "🧹 Lean guest: off";
}

async function toggleLeanGuest() {
  try {
    const r = await api("/api/device/lean-guest", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ serial: serial(), enable: !leanOn }),
    });
    if (r.lean_guest !== undefined) updateLeanBtn(r.lean_guest);
    const failed = r.packages ? Object.values(r.packages).filter((v) => !v).length : -1;
    toast(r.ok
      ? (r.lean_guest ? "Lean guest ON — background bloat disabled, location off. Applies at every boot now."
                      : "Lean guest OFF — apps restored.")
      : `Lean guest ${r.lean_guest ? "ON" : "off"} saved${failed > 0 ? ` (${failed} apps could not be toggled)` : ""} — will apply at boot${r.error ? ": " + r.error : ""}`,
      r.ok ? "ok" : "bad", 8000);
  } catch (err) { toast(err.message, "bad"); }
}

async function resetAudio() {
  try {
    const r = await api("/api/device/reset-audio", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ serial: serial() }),
    });
    toast(r.ok ? "Speaker service restarted — press play again in the app"
               : `Reset failed: ${r.detail || r.error || "no device"}`, r.ok ? "ok" : "bad", 7000);
  } catch (err) { toast(err.message, "bad"); }
}

async function refreshInstalled() {
  const box = $("#installedList");
  try {
    const data = await api(`/api/installed${serial() ? `?serial=${encodeURIComponent(serial())}` : ""}`);
    if (!data.ok) { box.innerHTML = `<p class="muted small">${esc(data.error || "no device")}</p>`; return; }
    if (!data.packages.length) { box.innerHTML = '<p class="muted small">No 3rd-party packages yet.</p>'; return; }
    box.innerHTML = data.packages.map((p) =>
      `<div class="pkg-row"><code>${esc(p)}</code><button class="btn" data-pkg="${esc(p)}">Launch</button></div>`).join("");
    box.querySelectorAll("[data-pkg]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const r = await api("/api/device/launch-package", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ serial: serial(), package: btn.dataset.pkg }),
        });
        toast(r.ok ? `Launched ${btn.dataset.pkg}` : `Launch failed for ${btn.dataset.pkg}`, r.ok ? "ok" : "bad");
      }));
  } catch (err) { box.innerHTML = `<p class="muted small">${esc(err.message)}</p>`; }
}

/* ── Stream ──────────────────────────────────────────────── */
async function updateStreamFromSelection() {
  if ($("#streamPlaceholder").classList.contains("hidden")) return; // already connected
}

async function streamerReachable(url) {
  try {
    const origin = new URL(url).origin;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 2500);
    await fetch(`${origin}/`, { mode: "no-cors", signal: ctrl.signal });
    clearTimeout(timer);
    return true;
  } catch {
    return false;
  }
}

async function connectStream(packageName) {
  try {
    const qs = new URLSearchParams();
    if (serial()) qs.set("serial", serial());
    const pkg = packageName || state.apps.find((a) => a.id === state.selectedId)?.package;
    if (pkg) qs.set("package", pkg);
    const data = await api(`/api/stream/url?${qs.toString()}`);
    if (!(await streamerReachable(data.url))) {
      toast(`Browser streamer isn't running at ${new URL(data.url).origin} (connection refused). The emulator window works without it — or start ws-scrcpy-plus (Docker) and try Connect again.`, "bad", 9000);
      return;
    }
    const frame = $("#streamFrame");
    frame.src = data.url;
    $("#streamPlaceholder").classList.add("hidden");
    toast(`Streaming from ${data.url}`, "ok", 3000);
  } catch (err) { toast(`Could not build stream URL: ${err.message}`, "bad"); }
}

function disconnectStream() {
  $("#streamFrame").src = "";
  $("#streamPlaceholder").classList.remove("hidden");
}

/* ── Emulator / snapshots / logcat ───────────────────────── */
async function startEmulator() {
  const btn = $("#startEmuBtn");
  btn.disabled = true;
  btn.textContent = "Starting…";
  try {
    const r = await api("/api/emulator/start", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        avd_name: $("#avdName").value.trim() || "apkverse",
        gpu_mode: $("#gpuMode").value,
        snapshot: $("#bootSnapshot").value.trim() || null,
        cold_boot: $("#coldBoot").checked,
        emulator_fullscreen: $("#emuFullscreen").checked,
        audio_backend: $("#audioBackend").value,
        display_preset: $("#displayPreset").value,
        audio_watchdog: $("#audioWatchdog").checked,
      }),
    });
    const res = r.result;
    if (res.ok) {
      const spk = res.audio_env && res.audio_env.QEMU_AUDIO_OUT_DRV ? ` Speaker: ${res.audio_env.QEMU_AUDIO_OUT_DRV} (playback-only).` : "";
      toast(`Emulator starting (pid ${res.pid}).${spk} Wait ~30–90s for boot, then Refresh devices.`, "ok", 7000);
      saveSettingsFromForm();
    } else {
      let msg = `Could not start emulator: ${res.error || "unknown error"}`;
      if (res.log_tail) {
        const last = res.log_tail.split("\n").filter(Boolean).pop();
        if (last) msg += ` — ${last}`;
      }
      toast(msg, "bad", 9000);
    }
  } catch (err) { toast(err.message, "bad"); }
  btn.disabled = false;
  btn.textContent = "▶ Start emulator";
}

async function stopEmulator() {
  const btn = $("#stopEmuBtn");
  btn.disabled = true;
  btn.textContent = "Stopping…";
  try {
    const r = await api("/api/emulator/stop", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
    });
    renderDevices(r.devices || []);
    toast("Emulator stopped.", "ok", 4000);
  } catch (err) { toast(err.message, "bad"); }
  btn.disabled = false;
  btn.textContent = "■ Stop emulator";
}

async function resetEmulatorSnapshots() {
  const btn = $("#resetSnapBtn");
  btn.disabled = true;
  btn.textContent = "Clearing…";
  try {
    const r = await api("/api/emulator/reset-snapshots", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: $("#avdName").value.trim() || "apkverse" }),
    });
    const res = r.result;
    if (res.ok) {
      const n = (res.removed || []).length;
      toast(n ? `Cleared ${n} snapshot item(s). Now Start emulator (cold boot).` : "No snapshot state found — nothing to clear.", "ok", 6000);
    } else {
      toast(`Could not clear snapshots: ${res.error || "unknown error"}`, "bad", 7000);
    }
  } catch (err) { toast(err.message, "bad"); }
  btn.disabled = false;
  btn.textContent = "🧹 Clear snapshots (repair System UI loops)";
}

async function saveSettingsFromForm() {
  try {
    await api("/api/settings", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        avd_name: $("#avdName").value.trim(),
        gpu_mode: $("#gpuMode").value,
        emulator_cores: Number($("#emuCores").value) || 2,
        emulator_memory: Number($("#emuMemory").value) || 4096,
        cold_boot: $("#coldBoot").checked,
        emulator_fullscreen: $("#emuFullscreen").checked,
        soft_keyboard: $("#softKeyboard").checked,
        audio_backend: $("#audioBackend").value,
        display_preset: $("#displayPreset").value,
        audio_watchdog: $("#audioWatchdog").checked,
        stream_url: $("#streamUrl").value.trim(),
      }),
    });
  } catch (err) { /* settings are best-effort */ }
}

async function fetchLogcat() {
  const out = $("#logcatOut");
  out.hidden = false;
  out.textContent = "fetching…";
  try {
    const data = await api(`/api/device/logcat?lines=200${serial() ? `&serial=${encodeURIComponent(serial())}` : ""}`);
    out.textContent = data.text || data.error || "(empty)";
  } catch (err) { out.textContent = err.message; }
}

/* ── Wiring ──────────────────────────────────────────────── */
function init() {
  const dz = $("#dropZone"), fi = $("#fileInput");
  $("#browseBtn").addEventListener("click", () => fi.click());
  fi.addEventListener("change", () => { uploadFiles(fi.files); fi.value = ""; });
  ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("drag"); }));
  ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("drag"); }));
  dz.addEventListener("drop", (e) => uploadFiles(e.dataTransfer.files));
  document.addEventListener("dragover", (e) => e.preventDefault());
  document.addEventListener("drop", (e) => e.preventDefault());

  $("#refreshDevices").addEventListener("click", refreshDevices);
  $("#serialSelect").addEventListener("change", () => { updateDeviceChip(); disconnectStream(); });
  $("#connectBtn").addEventListener("click", () => connectStream());
  $("#openStreamBtn").addEventListener("click", async () => {
    const qs = new URLSearchParams();
    if (serial()) qs.set("serial", serial());
    const data = await api(`/api/stream/url?${qs.toString()}`);
    if (!(await streamerReachable(data.url))) {
      toast(`Browser streamer isn't running at ${new URL(data.url).origin} (connection refused). The emulator window works without it — or start ws-scrcpy-plus (Docker) first.`, "bad", 9000);
      return;
    }
    window.open(data.url, "_blank", "noreferrer");
  });
  $("#desktopScrcpyBtn").addEventListener("click", async () => {
    const pkg = state.apps.find((a) => a.id === state.selectedId)?.package || null;
    try {
      const r = await api("/api/stream/scrcpy-launch", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ serial: serial(), package: pkg }),
      });
      toast(r.ok ? "scrcpy window opening…" : `scrcpy unavailable: ${r.error} ${r.hint || ""}`, r.ok ? "ok" : "bad", 6000);
    } catch (err) { toast(err.message, "bad"); }
  });
  $("#rotateBtn").addEventListener("click", async () => {
    state.landscape = !state.landscape;
    $("#phone").classList.toggle("landscape", state.landscape);
    try {
      const r = await api("/api/device/rotate", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ serial: serial(), landscape: state.landscape }),
      });
      if (!r.ok) toast("Rotate needs a connected device", "bad", 3000);
    } catch (err) { toast(err.message, "bad"); }
  });
  $("#fullscreenBtn").addEventListener("click", () => {
    const el = $("#phoneWrap");
    if (document.fullscreenElement) document.exitFullscreen();
    else el.requestFullscreen?.().catch(() => toast("Fullscreen blocked by browser", "bad"));
  });
  document.querySelectorAll("[data-key]").forEach((b) =>
    b.addEventListener("click", () => sendKey(b.dataset.key)));
  $("#forceStopBtn").addEventListener("click", forceStopApp);
  $("#applyTweaksBtn").addEventListener("click", applyGuestTweaks);
  $("#diagnoseAudioBtn").addEventListener("click", diagnoseAudio);
  $("#resetAudioBtn").addEventListener("click", resetAudio);
  $("#leanGuestBtn").addEventListener("click", toggleLeanGuest);

  $("#startEmuBtn").addEventListener("click", startEmulator);
  $("#stopEmuBtn").addEventListener("click", stopEmulator);
  $("#resetSnapBtn").addEventListener("click", resetEmulatorSnapshots);
  $("#saveStreamBtn").addEventListener("click", async () => {
    await saveSettingsFromForm();
    toast("Stream URL saved", "ok", 2500);
  });
  $("#snapSaveBtn").addEventListener("click", async () => {
    try {
      const r = await api("/api/emulator/snapshots/save", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ serial: serial(), name: $("#snapName").value.trim() || "apkverse-save" }),
      });
      toast(r.ok ? `Snapshot saved: ${r.name}` : `Snapshot failed: ${r.error || r.detail || "see logcat"}`, r.ok ? "ok" : "bad", 6000);
    } catch (err) { toast(err.message, "bad"); }
  });
  $("#snapListBtn").addEventListener("click", async () => {
    const out = $("#snapOut");
    out.hidden = false;
    try {
      const r = await api(`/api/emulator/snapshots${serial() ? `?serial=${encodeURIComponent(serial())}` : ""}`);
      out.textContent = r.text || r.error || "(none listed)";
    } catch (err) { out.textContent = err.message; }
  });
  $("#installedBtn").addEventListener("click", refreshInstalled);
  $("#logcatBtn").addEventListener("click", fetchLogcat);

  $("#installBtn").addEventListener("click", installSelected);
  $("#launchBtn").addEventListener("click", async () => {
    await launchSelected();
    const app = state.apps.find((a) => a.id === state.selectedId);
    if (app?.package) connectStream(app.package);
  });
  $("#uninstallFileBtn").addEventListener("click", async () => {
    if (!state.selectedId) return;
    if (!confirm("Delete this APK file from the local library? (Does not uninstall from the device unless you choose otherwise in a future version.)")) return;
    try {
      await api(`/api/apps/${state.selectedId}`, { method: "DELETE" });
      toast("Deleted from library", "ok");
      state.selectedId = null;
      await refreshApps();
      selectApp(null);
      $("#selectedTrial").hidden = true;
    } catch (err) { toast(err.message, "bad"); }
  });
  $("#saveTrialBtn").addEventListener("click", async () => {
    if (!state.selectedId) return;
    try {
      const data = await api(`/api/apps/${state.selectedId}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          trial_status: $("#trialStatus").value,
          trial_note: $("#trialNote").value.trim(),
        }),
      });
      const i = state.apps.findIndex((x) => x.id === data.app.id);
      if (i >= 0) state.apps[i] = data.app;
      renderApps();
      toast("Trial result saved", "ok", 2500);
    } catch (err) { toast(err.message, "bad"); }
  });

  $("#drawerClose").addEventListener("click", closeDrawer);
  $("#drawerBackdrop").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

  refreshSystem();
  refreshApps();
  updateDeviceChip();
}

document.addEventListener("DOMContentLoaded", init);
