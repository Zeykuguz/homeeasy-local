"use strict";
// Same lists as the desktop app (src/HomeEasy.Protocol/AcState.cs enums).
const MODES = ["auto", "cool", "dry", "fan", "heat"];
const FANS = [["auto", "Auto"], ["1", "1"], ["2", "2"], ["3", "3"], ["4", "4"], ["5", "5"], ["6", "6"],
  ["quiet", "Quiet"], ["turbo", "Turbo"]];
const VSWING = [[0, "Stop"], [1, "Swing"], [2, "Top"], [3, "Top center"], [4, "Center"], [5, "Bottom center"],
  [6, "Bottom"]];
const HSWING = [[0, "Stop"], [1, "Swing"], [2, "Left"], [3, "Left center"], [4, "Center"], [5, "Right center"],
  [6, "Right"], [12, "Left-right"], [13, "Swing wide"]];
const PRESETS = { "15 min": 15, "30 min": 30, "45 min": 45, "1 h": 60, "1.5 h": 90, "2 h": 120, "3 h": 180,
  "4 h": 240, "5 h": 300, "6 h": 360, "8 h": 480, "10 h": 600, "12 h": 720 };

const $ = (id) => document.getElementById(id);
let state = null;
let busy = false;

function fill(select, items) {
  for (const [value, text] of items) select.add(new Option(text, value));
}

function setStatus(text, error = false) {
  $("status").textContent = text;
  $("status").classList.toggle("error", error);
}

async function api(path, body) {
  const opts = body === undefined ? {} :
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const res = await fetch(path, { credentials: "same-origin", ...opts });
  if (res.status === 401 && path !== "/login") { showLogin(); throw new Error("Please log in"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function showLogin() {
  $("app").hidden = true;
  $("login").hidden = false;
  setStatus("");
  $("password").focus();
}

function formatMinutes(m) {
  return m >= 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min` : `${m} min`;
}

function parseTimer(text) {
  text = text.trim().toLowerCase();
  if (text in PRESETS) return PRESETS[text];
  if (text.endsWith("h")) {
    const hours = Number(text.slice(0, -1).trim());
    return Number.isFinite(hours) ? Math.round(hours * 60) : null;
  }
  const minutes = Number(text.replace("min", "").replace("m", "").trim());
  return Number.isInteger(minutes) ? minutes : null;
}

function render(snap) {
  $("login").hidden = true;
  $("app").hidden = false;
  if (document.activeElement !== $("host")) $("host").value = snap.host;
  state = snap.state;
  $("controls").disabled = !state || busy;
  if (snap.error) setStatus(snap.error, true);
  else if (snap.note) setStatus(snap.note);
  else if (snap.updated_at) setStatus(`Connected to ${snap.host} · updated ${new Date(snap.updated_at * 1000).toLocaleTimeString()}`);
  if (!state) return;

  $("indoor").textContent = `${state.indoor.toFixed(1)} °C`;
  $("setpoint").textContent = `${state.setpoint} °C`;
  $("power").textContent = state.power ? "ON" : "OFF";
  $("power").setAttribute("aria-pressed", state.power);
  $("light").textContent = state.display ? "💡 Light ON" : "Light OFF";
  $("light").setAttribute("aria-pressed", state.display);
  for (const id of ["mode", "fan", "vswing", "hswing"]) {
    if (document.activeElement !== $(id)) $(id).value = String(state[id]);
  }
  for (const box of document.querySelectorAll("[data-flag]")) box.checked = state[box.dataset.flag];
  const t = state.off_timer;
  if (t.enabled) {
    const at = new Date(Date.now() + t.minutes * 60000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    $("timer-text").textContent = `Off timer: turns off in ${formatMinutes(t.minutes)} (about ${at})`;
  } else {
    $("timer-text").textContent = "Off timer: not set";
  }
}

async function run(path, body) {
  if (busy) return;
  busy = true;
  $("controls").disabled = true;
  try {
    render(await api(path, body));
    setStatus(`Updated at ${new Date().toLocaleTimeString()}`);
  } catch (e) {
    setStatus(`Command failed: ${e.message}`, true);
  } finally {
    busy = false;
    $("controls").disabled = !state;
  }
}

const change = (fields) => run("/api/set", fields);

async function refresh() {
  if (busy || !$("login").hidden && $("app").hidden) return;
  try { render(await api("/api/state")); } catch (e) { if (e.message !== "Please log in") setStatus(e.message, true); }
}

let statsRange = "session";

function showTab(name) {
  for (const t of ["control", "stats"]) {
    $(`tab-${t}`).hidden = t !== name;
    $(`tab-btn-${t}`).setAttribute("aria-selected", String(t === name));
  }
  if (name === "stats") loadStats();
}

async function loadStats() {
  for (const b of document.querySelectorAll("[data-range]")) b.setAttribute("aria-pressed", String(b.dataset.range === statsRange));
  $("chart").src = `/api/chart.png?range=${statsRange}&t=${Date.now()}`;
  try {
    const r = await api(`/api/stats?range=${statsRange}`);
    const box = $("stats-text");
    box.replaceChildren();
    let head = true;  // the first line of the report and the first line of each session are headings
    for (const line of r.text.split("\n")) {
      if (!line) { head = true; continue; }
      const p = document.createElement("p");
      p.textContent = line;
      if (head) p.className = "head";
      head = false;
      box.append(p);
    }
  } catch (e) {
    setStatus(`Statistics: ${e.message}`, true);
  }
}

function init() {
  fill($("mode"), MODES.map((m) => [m, m[0].toUpperCase() + m.slice(1)]));
  fill($("fan"), FANS);
  fill($("vswing"), VSWING);
  fill($("hswing"), HSWING);
  for (const name of Object.keys(PRESETS)) $("presets").append(new Option(name));

  $("login").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/login", { password: $("password").value });
      $("password").value = "";
      $("login").hidden = true;
      await refresh();
    } catch (err) {
      setStatus(err.message, true);
    }
  });
  $("power").addEventListener("click", () => state && change({ power: !state.power }));
  $("light").addEventListener("click", () => state && change({ display: !state.display }));
  $("up").addEventListener("click", () => state && state.setpoint < 30 && change({ setpoint: state.setpoint + 1 }));
  $("down").addEventListener("click", () => state && state.setpoint > 16 && change({ setpoint: state.setpoint - 1 }));
  for (const select of document.querySelectorAll("select[data-field]")) {
    select.addEventListener("change", () => {
      const value = "int" in select.dataset ? Number(select.value) : select.value;
      change({ [select.dataset.field]: value });
    });
  }
  for (const box of document.querySelectorAll("[data-flag]")) {
    box.addEventListener("change", () => change({ [box.dataset.flag]: box.checked }));
  }
  $("timer-start").addEventListener("click", () => {
    const minutes = parseTimer($("timer").value);
    if (minutes === null || minutes < 1 || minutes > 1440) {
      setStatus("Timer: choose a preset or type minutes (1–1440), e.g. 90 or 1.5 h", true);
      return;
    }
    run("/api/timer", { minutes });
  });
  $("timer-cancel").addEventListener("click", () => run("/api/timer", { minutes: null }));
  $("connect").addEventListener("click", () => run("/api/host", { host: $("host").value }));
  $("discover").addEventListener("click", async () => {
    setStatus("Searching the local network…");
    try {
      const found = await api("/api/discover", {});
      if (!found.length) { setStatus("No AC found. Type the IP instead.", true); return; }
      setStatus(`Found: ${found.map((d) => `${d.ip} (MAC ${d.mac})`).join(", ")}`);
      $("host").value = found[0].ip;
    } catch (e) {
      setStatus(`Discovery failed: ${e.message}`, true);
    }
  });
  $("logout").addEventListener("click", async () => {
    try { await api("/logout", {}); } finally { showLogin(); }
  });

  $("tab-btn-control").addEventListener("click", () => showTab("control"));
  $("tab-btn-stats").addEventListener("click", () => showTab("stats"));
  for (const b of document.querySelectorAll("[data-range]")) {
    b.addEventListener("click", () => { statsRange = b.dataset.range; loadStats(); });
  }

  refresh();
  setInterval(refresh, 5000);
}

init();
