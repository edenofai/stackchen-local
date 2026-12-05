// StackChan console: shows how StackChan and the bridge are doing, and edits prompts/ and settings.json
// through the bridge's /admin/api.
"use strict";

const TOKEN_KEY = "stackchan-admin-token";
const PROMPT_KEY = "stackchan-admin-prompt";
const PREVIEW = "@preview";
const BANNER_ALT = "StackChan, The Local Agent Saga. A smiling robot towers over a keycap city at sunset.";
const app = document.getElementById("app");
const tabs = document.querySelector(".tabs");

const state = {
  token: null,
  tab: "home",
  home: { data: null, error: null, lines: [], skew: 0, timer: null, busy: false,
          problemsOnly: false },  // the latest /admin/api/status answer, why the last request failed, the log lines shown
  prompts: [],       // catalog entries from the bridge
  drafts: {},        // prompt name -> unsaved text
  notices: {},       // prompt name -> what its draft's last save said, shown whenever its editor opens
  selected: localStorage.getItem(PROMPT_KEY) || "personality",
  preview: { backend: "local", search: null },
  settings: null,    // { data, schema, etag, restart_needed }
  settingsError: null,  // why settings.json didn't load, shown on the Settings tab
  draft: null,       // unsaved settings
  lmstudio: { models: [], error: null },  // chat models LM Studio offers for local.model
};
const fields = new Map();  // settings path -> { box, message } for showing errors

// ---------- helpers ----------

function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") el.className = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "value" || key === "checked" || key === "selected" || key === "open") el[key] = value;
    else el.setAttribute(key, value === true ? "" : value);
  }
  return put(el, children);
}

function put(el, ...children) {
  el.replaceChildren(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false));
  return el;
}

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const plural = (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`;
const SAVE_TITLE = `Save (${/Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl+"}S)`;
const MODES = { local: "Local", realtime: "Realtime" };

let toastTimer;
function toast(message) {  // errors only: confirmations show in the save bars
  const el = document.getElementById("toast");
  el.textContent = message;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 3400);
}

function badges(usedBy, mini) {
  return usedBy.map((mode) => h("span", { class: `${mini ? "mini" : "badge"} ${mode}`,
                                          title: mini ? `Only in ${MODES[mode]} mode` : null },
                                mini ? mode.toUpperCase() : MODES[mode]));
}

function counts(text) {
  return `${plural((text.match(/\S+/g) || []).length, "word")} · ${plural(text.length, "character")}`;
}

function pageHead(title, text, className = "") {
  return h("div", { class: `page-head ${className}`.trim() }, h("div", {}, h("h1", {}, title), h("p", {}, text)));
}

// alert: announced to screen readers when it appears; leave it off for notices that redraw with their page.
function notice(kind, message, { items, actions, alert = true } = {}) {
  return h("div", { class: `notice ${kind}`, role: alert ? "alert" : null },
    h("p", {}, message),
    items && items.length ? h("ul", {}, items.map((text) => h("li", {}, text))) : null,
    actions ? h("div", { class: "row" }, actions) : null);
}

const subtle = (label, onclick) => h("button", { type: "button", class: "btn subtle", onclick }, label);

// A sidebar entry; its dot shows while what it points to has unsaved changes.
function navItem(key, label, onclick, extra) {
  return h("li", {}, h("button", { type: "button", class: "item", "data-key": key, onclick },
    h("span", { class: "name" }, label), extra, h("span", { class: "dot", title: "Unsaved" })));
}

// ---------- API ----------

class SignedOut extends Error {}

async function api(path, { method = "GET", body, etag } = {}) {
  const headers = { Authorization: `Bearer ${state.token}` };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (etag) headers["If-Match"] = etag;
  let response;
  try {
    response = await fetch(path, { method, headers, body: JSON.stringify(body) });
  } catch {
    throw new Error("The bridge isn't reachable. Is it still running?");
  }
  if (response.status === 401) {
    showGate("That token didn't work. Copy STACKCHAN_TOKEN from .env.");
    throw new SignedOut();
  }
  const data = await response.json().catch(() => ({}));
  return { status: response.status, ok: response.ok, data, etag: response.headers.get("ETag") };
}

async function get(path) {
  const { ok, status, data } = await api(path);
  if (!ok) throw new Error(data.error || `HTTP ${status}`);
  return data;
}

function failed(error) {
  if (!(error instanceof SignedOut)) toast(error.message);
}

// ---------- token ----------

const hashToken = () => new URLSearchParams(location.hash.slice(1)).get("token");

function readToken() {
  const token = hashToken();
  if (token) {
    localStorage.setItem(TOKEN_KEY, token);
    history.replaceState(null, "", location.pathname + location.search);  // keep the token out of history
  }
  return localStorage.getItem(TOKEN_KEY);
}

function showGate(message) {
  localStorage.removeItem(TOKEN_KEY);
  state.token = null;
  document.body.dataset.view = "gate";
  const input = h("input", { type: "password", id: "token", autocomplete: "off", spellcheck: "false",
                             placeholder: "Paste the token" });
  put(app, h("form", { class: "gate", onsubmit: (event) => {
    event.preventDefault();
    if (!input.value.trim()) { input.focus(); return; }
    state.token = input.value.trim();
    localStorage.setItem(TOKEN_KEY, state.token);
    start();
  } },
    h("img", { src: "/admin/banner.webp", width: "1800", height: "600", alt: BANNER_ALT }),
    h("div", { class: "gate-body" },
      h("h1", {}, "Tune StackChan"),
      h("p", {}, "Enter the bridge's token to log into the console."),
      h("div", { class: "input-row" }, input, h("button", { class: "btn primary", type: "submit" }, "Open console")),
      message ? h("p", { class: "error", role: "alert" }, message) : null,
      h("p", { class: "gate-foot" }, "It's in .env next to settings.json. This browser remembers it until you "
        + "log out."))));
  input.focus();
}

document.getElementById("forget").addEventListener("click", () => {
  if (anyUnsaved() && !confirm("Discard unsaved changes?")) return;
  state.drafts = {};
  state.notices = {};
  if (state.settings) state.draft = structuredClone(state.settings.data);
  showGate();
});

// ---------- start and tabs ----------

async function start() {
  document.body.dataset.view = "loading";
  put(app, h("div", { class: "loading" }, "Loading…"));
  try {
    const [prompts, settings, models] = await Promise.all([
      get("/admin/api/prompts"), api("/admin/api/settings"), api("/admin/api/models")]);
    state.prompts = prompts.prompts;
    loadSettings(settings);
    state.lmstudio = { models: models.data.models || [], error: models.data.error || null };
  } catch (error) {
    if (error instanceof SignedOut) return;
    put(app, h("div", { class: "loading" }, error.message));
    return;
  }
  if (state.selected !== PREVIEW && !findPrompt(state.selected)) state.selected = "personality";
  document.body.dataset.view = "app";
  render();
}

// A settings.json that doesn't load closes only the Settings tab, so Home can still show what went wrong.
function loadSettings(response) {
  state.settingsError = response.ok ? null
    : response.data.error || `settings.json didn't load (HTTP ${response.status}).`;
  state.settings = response.ok ? { ...response.data, etag: response.etag } : null;
  state.draft = response.ok ? structuredClone(response.data.data) : null;
}

for (const button of tabs.querySelectorAll("button")) {
  button.addEventListener("click", () => { state.tab = button.dataset.tab; render(); });
}

// Work that finishes after the user moved on draws only into the tab that is still on screen.
const showing = (tab) => state.tab === tab && document.body.dataset.view === "app";

function render() {
  if (document.body.dataset.view !== "app") return;
  for (const button of tabs.querySelectorAll("button")) {
    button.setAttribute("aria-selected", String(button.dataset.tab === state.tab));
  }
  if (state.tab === "home") renderHome();
  else if (state.tab === "prompts") renderPrompts();
  else renderSettings();
}

function anyUnsaved() {
  return state.prompts.some((p) => promptDirty(p.name)) || Boolean(state.settings && !same(state.draft, state.settings.data));
}

window.addEventListener("beforeunload", (event) => {
  if (anyUnsaved()) event.preventDefault();
});

document.addEventListener("keydown", (event) => {
  if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== "s" || document.body.dataset.view !== "app") return;
  event.preventDefault();
  if (state.tab === "settings") saveSettings();
  else if (state.tab === "prompts" && promptDirty(state.selected)) savePrompt(state.selected);
});

// ---------- home ----------

const POLL = 60000;  // ms between Home's status requests
const KEEP = 300;    // log lines kept, as many as the bridge keeps
const PROBLEMS = new Set(["warning", "error", "critical"]);

const bridgeNow = () => (Date.now() + state.home.skew) / 1000;

function clock(seconds, withSeconds) {
  const date = new Date(seconds * 1000);
  const time = date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23",
                                             second: withSeconds ? "2-digit" : undefined });
  return bridgeNow() - seconds < 20 * 3600 ? time
    : `${date.toLocaleDateString([], { month: "short", day: "numeric" })} ${time}`;
}

function duration(seconds) {
  const minutes = Math.floor(seconds / 60);
  if (minutes < 1) return "under a minute";
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ${minutes % 60} min`;
  return `${plural(Math.floor(hours / 24), "day")} ${hours % 24} h`;
}

const pill = (kind, text) => h("span", { class: `pill ${kind}` }, text);

function block(title, aside, ...body) {
  return h("section", { class: "card block" }, h("div", { class: "block-head" }, h("h2", {}, title), aside), body);
}

// rows: [{ label, value, note, problem }]; rows without a value are left out.
function facts(rows) {
  return h("table", { class: "facts" }, h("tbody", {}, rows
    .filter((row) => row.value !== null && row.value !== undefined && row.value !== "")
    .map((row) => h("tr", { class: row.problem ? "problem" : null },
      h("th", { scope: "row" }, row.label),
      h("td", {}, String(row.value), row.note ? h("span", { class: "note" }, row.note) : null)))));
}

// answered: while the bridge isn't answering, the bridge time of its last answer, when a connected robot was last confirmed.
function robotCard(robot, answered) {
  const known = (value) => value !== null && value !== undefined;
  const live = robot.connected && !answered;
  const seen = robot.connected ? answered : robot.seen;
  const foot = robot.reports === false ? "This firmware doesn't report battery or Wi-Fi."
    : live && !robot.checked ? "Reading from StackChan…" : null;
  return block("StackChan", live ? pill("ok", "Connected") : pill("", robot.connected ? "Unknown" : "Not connected"),
    facts([
      { label: "Last seen", value: live ? null : `${duration(bridgeNow() - seen)} ago, at ${clock(seen)}` },
      { label: "Device ID", value: robot.id },
      { label: "Firmware", value: robot.firmware && [robot.firmware, robot.board].filter(Boolean).join(" · ") },
      { label: "IP address", value: robot.ip },
      { label: "Battery", value: known(robot.battery) ? `${robot.battery}%${robot.charging ? ", charging" : ""}` : null },
      { label: "Wi-Fi", value: robot.wifi && `${robot.wifi}${robot.signal ? ` · ${robot.signal} signal` : ""}` },
      { label: "Volume", value: known(robot.volume) ? `${robot.volume}%` : null },
      { label: "Chip temperature", value: known(robot.temperature) ? `${Math.round(robot.temperature)} °C` : null },
      { label: "Tools", value: robot.tools && (robot.tools.join(", ") || "None reported") },
    ]),
    foot ? h("p", { class: "block-foot" }, foot) : null);
}

function bridgeCard(data, error) {
  return block("Bridge", error ? pill("down", "Not answering") : pill("ok", "Running"),
    data && facts([{ label: "Running since", value: `${clock(data.started)} · up ${duration(bridgeNow() - data.started)}` },
                   ...data.bridge]),
    error ? h("p", { class: "error" }, error) : null);
}

// Replace a box's contents only when they read differently, so a refresh doesn't drop a text selection.
function swap(box, ...children) {
  if (!box) return;
  const fresh = put(document.createElement("div"), ...children);
  if (fresh.innerHTML !== box.innerHTML) box.replaceChildren(...fresh.childNodes);
}

function renderHome() {
  const filter = h("label", { class: "check" },
    h("input", { type: "checkbox", checked: state.home.problemsOnly, onchange: (event) => {
      state.home.problemsOnly = event.target.checked; fillLog(); } }),
    "Warnings and errors only");
  put(app,
    pageHead("Home", `StackChan and the bridge at a glance. This page refreshes every ${POLL / 1000} seconds.`),
    h("div", { class: "home" },
      h("div", { class: "home-robots", id: "robots" }, block("StackChan", null, h("p", { class: "block-empty" }, "Loading…"))),
      h("div", { id: "bridge" }, block("Bridge", null, h("p", { class: "block-empty" }, "Loading…"))),
      h("section", { class: "card block log-card" },
        h("div", { class: "block-head" }, h("h2", {}, "Bridge log"), filter),
        h("div", { class: "log", id: "log", role: "log", tabindex: "0", "aria-label": "Bridge log" }),
        h("p", { class: "block-foot" }, `Max. ${KEEP} lines.`))));
  showBlocks();
  fillLog();
  pollHome();
}

function showBlocks() {
  const { data, error } = state.home;
  if (!data && !error) return;  // the first answer is still on its way
  const empty = (status, text) => block("StackChan", status, h("p", { class: "block-empty" }, text));
  swap(document.getElementById("robots"),
    !data ? empty(pill("", "Unknown"), "Its details show up once the bridge answers.")
    : data.robots.length ? data.robots.map((robot) => robotCard(robot, error && data.now))
    : empty(pill("", "Not connected"), "StackChan hasn't connected since the bridge started. Tap it or say its wake "
        + "word, and its details show up here."));
  swap(document.getElementById("bridge"), bridgeCard(data, error));
}

const shown = (line) => !state.home.problemsOnly || PROBLEMS.has(line.level);

function logLine(line) {
  return h("div", { class: "log-line", "data-level": line.level },
    h("span", { class: "log-time" }, clock(line.time, true)),
    h("span", { class: "log-text" }, PROBLEMS.has(line.level) ? h("b", {}, line.level.toUpperCase(), " ") : null, line.text));
}

// state.home.lines runs oldest first, as the bridge sends it; the log shows newest first.
function fillLog() {
  const box = document.getElementById("log");
  if (!box) return;
  const lines = state.home.lines.filter(shown).reverse();
  put(box, lines.length ? lines.map(logLine)
    : h("p", { class: "log-empty" }, state.home.problemsOnly ? "No warnings or errors." : "Nothing logged yet."));
  box.scrollTop = 0;
}

function appendLog(lines) {
  const box = document.getElementById("log");
  const fresh = lines.filter(shown);
  if (!box || !fresh.length) return;
  const { scrollTop, scrollHeight } = box;
  box.querySelector(".log-empty")?.remove();
  box.prepend(...fresh.reverse().map(logLine));
  // Scrolled down to older lines, keep them in view; at the top, show the new ones.
  box.scrollTop = scrollTop ? scrollTop + box.scrollHeight - scrollHeight : 0;
  while (box.children.length > KEEP) box.lastChild.remove();
}

// Returns true when the bridge restarted: it numbers its lines from 1 again, so the log starts over.
function showHome(data) {
  const home = state.home;
  const restarted = Boolean(home.data && home.data.started !== data.started);
  home.skew = data.now * 1000 - Date.now();
  home.data = data;
  home.error = null;
  if (restarted) {
    home.lines = [];
    fillLog();
  } else {
    home.lines = [...home.lines, ...data.log].slice(-KEEP);
    appendLog(data.log);
  }
  showBlocks();
  return restarted;
}

async function pollHome() {
  const home = state.home;
  clearTimeout(home.timer);
  // A hidden browser tab isn't polled; showing it again polls at once.
  if (home.busy || !showing("home") || document.visibilityState !== "visible") return;
  home.busy = true;
  let wait = POLL;
  try {
    const restarted = showHome(await get(`/admin/api/status?after=${home.lines.at(-1)?.id ?? 0}`));
    if (restarted) wait = 0;  // fetch the new bridge's log from its first line now
  } catch (error) {
    if (error instanceof SignedOut) return;
    home.error = error.message;
    showBlocks();
  } finally {
    home.busy = false;
  }
  if (showing("home")) home.timer = setTimeout(pollHome, wait);
}

document.addEventListener("visibilitychange", pollHome);

// ---------- prompts ----------

const findPrompt = (name) => state.prompts.find((p) => p.name === name);
const draftOf = (prompt) => state.drafts[prompt.name] ?? prompt.text;
const dropDraft = (name) => { delete state.drafts[name]; delete state.notices[name]; };
// The prompt as the bridge has it now, for after someone else changed the file.
const latestPrompt = async (name) => (await get("/admin/api/prompts")).prompts.find((p) => p.name === name);

function promptDirty(name) {
  const prompt = findPrompt(name);
  return Boolean(prompt && draftOf(prompt) !== prompt.text);
}

function renderPrompts() {
  const item = (name, label, extra) => navItem(name, label, () => select(name), extra);
  const side = h("nav", { class: "card side", "aria-label": "Prompts" },
    h("ul", {}, state.prompts.map((p) => item(p.name, p.title, p.used_by.length === 1 ? badges(p.used_by, true) : null))),
    h("h3", {}, "Review"),
    h("ul", {}, item(PREVIEW, "Full system prompt")));
  put(app,
    pageHead("Prompts", "Edit StackChan’s personality, battery reminders, spoken replies, and memory summary.", "wide"),
    h("div", { class: "split" }, side, h("section", { class: "card pane", id: "pane", "aria-live": "polite" })));
  renderPane();
}

function refreshSide() {
  if (!showing("prompts")) return;
  for (const button of app.querySelectorAll(".item")) {
    const active = button.dataset.key === state.selected;
    button.classList.toggle("active", active);
    button.classList.toggle("dirty", promptDirty(button.dataset.key));
    if (active) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
  }
}

function select(name) {
  state.selected = name;
  localStorage.setItem(PROMPT_KEY, name);
  renderPane();
}

function renderPane() {
  if (!showing("prompts")) return;
  refreshSide();
  if (state.selected === PREVIEW) renderPreview();
  else renderEditor(findPrompt(state.selected));
}

function grow(area) {
  area.style.height = "auto";
  area.style.height = `${Math.max(240, area.scrollHeight + 2)}px`;
}

function renderEditor(prompt) {
  const pane = document.getElementById("pane");
  const area = h("textarea", { spellcheck: "true", "aria-label": `${prompt.title} prompt` });
  area.value = draftOf(prompt);
  const count = h("span", {});
  const status = h("span", { class: "state", id: "prompt-state" });
  const revert = h("button", { type: "button", class: "btn",
                               onclick: () => { dropDraft(prompt.name); renderPane(); } }, "Revert");
  const save = h("button", { type: "button", class: "btn primary", onclick: () => savePrompt(prompt.name),
                             title: SAVE_TITLE }, "Save");
  const update = () => {
    state.drafts[prompt.name] = area.value;
    const dirty = promptDirty(prompt.name);
    count.textContent = counts(area.value);
    status.textContent = dirty ? "Unsaved changes" : "Saved";
    status.classList.toggle("dirty", dirty);
    save.disabled = revert.disabled = !dirty;
    refreshSide();
    grow(area);
  };
  area.addEventListener("input", update);
  put(pane, 
    h("div", { class: "pane-head" }, h("h2", {}, prompt.title), h("div", { class: "badges" }, badges(prompt.used_by))),
    h("p", { class: "desc" }, prompt.description),
    prompt.placeholders.length
      ? h("p", { class: "chips" }, "Keep", prompt.placeholders.map((name) => h("code", { class: "chip" }, `{${name}}`)),
          "in the text. Write {{ and }} for a literal brace.")
      : null,
    h("div", { class: "pane-body" },
      h("div", { id: "notice" }, state.notices[prompt.name]),
      h("div", { class: "editor" }, h("div", { class: "editor-bar" }, h("span", {}, `prompts/${prompt.file}`), count), area),
      h("div", { class: "actions" }, status, revert, save)));
  update();
  requestAnimationFrame(() => grow(area));
}

async function savePrompt(name, { overwrite = false } = {}) {
  const prompt = findPrompt(name);
  const text = draftOf(prompt);
  const say = (box) => {  // now if this prompt's editor is open, else when it opens again
    state.notices[name] = box;
    const slot = document.getElementById("notice");
    if (slot && state.selected === name) put(slot, box);
  };
  try {
    const etag = overwrite ? (await latestPrompt(name)).etag : prompt.etag;
    const result = await api(`/admin/api/prompts/${name}`, { method: "PUT", body: { text }, etag });
    if (result.ok) {
      prompt.text = text.replace(/\r\n/g, "\n").trim();
      prompt.etag = result.data.etag;
      dropDraft(name);
      if (state.selected === name && showing("prompts")) {
        renderPane();  // the bar keeps this until the next edit
        document.getElementById("prompt-state").textContent = name === "system/low-battery"
          ? "Saved · StackChan uses it for the next reminder" : "Saved · StackChan uses it from the next conversation";
      } else refreshSide();
    } else if (result.status === 400) {
      say(notice("error", "Not saved:", { items: (result.data.errors || []).map((e) => e.message) }));
    } else if (result.status === 412) {
      say(notice("warn", "This prompt changed on disk after you opened it.", { actions: [
        subtle("Load the version on disk", () => reloadPrompt(name)),
        subtle("Overwrite it with mine", () => savePrompt(name, { overwrite: true })),
      ] }));
    } else {
      say(notice("error", result.data.error || `Not saved (HTTP ${result.status}).`));
    }
  } catch (error) { failed(error); }
}

async function reloadPrompt(name) {
  try {
    Object.assign(findPrompt(name), await latestPrompt(name));
    dropDraft(name);
    renderPane();
  } catch (error) { failed(error); }
}

async function renderPreview() {
  const pane = document.getElementById("pane");
  const { backend, search } = state.preview;
  const query = new URLSearchParams({ backend });
  if (search !== null) query.set("search", search ? "1" : "0");
  let data;
  try {
    data = await get(`/admin/api/preview?${query}`);
  } catch (error) { failed(error); return; }
  if (state.selected !== PREVIEW) return;  // the user moved on while it loaded

  const choose = (value) => { state.preview = { backend: value, search: null }; renderPreview(); };
  const unsaved = state.prompts.filter((p) => promptDirty(p.name)).length;
  put(pane, 
    h("div", { class: "pane-head" }, h("h2", {}, "System Prompt and Tools")),
    h("p", { class: "desc" }, "Preview the saved prompts and built-in tool instructions for each mode. In a live "
      + "conversation, head and camera tools depend on the robot’s capabilities."),
    h("div", { class: "controls" },
      h("div", { class: "segmented", role: "group", "aria-label": "Mode" },
        Object.entries(MODES).map(([value, label]) => h("button", { type: "button", "aria-pressed": String(value === backend),
                                                                    onclick: () => choose(value) }, label))),
      h("label", { class: "check" },
        h("input", { type: "checkbox", checked: data.search, onchange: (event) => {
          state.preview.search = event.target.checked; renderPreview(); } }),
        "With web search"),
      data.search_available ? null
        : h("span", { class: "muted small" }, "Web search is off on this bridge. Set TAVILY_API_KEY to turn it on.")),
    h("div", { class: "pane-body" },
      unsaved ? notice("warn", `${plural(unsaved, "unsaved prompt")} not shown. Save to include `
        + `${unsaved === 1 ? "it" : "them"}.`, { alert: false }) : null,
      h("h3", {}, "System prompt", h("span", { class: "muted small" }, counts(data.system))),
      h("pre", { class: "preview" }, data.system),
      h("h3", {}, "Tools", h("span", { class: "muted small" }, plural(data.tools.length, "tool"))),
      h("div", { class: "tools" }, data.tools.map((tool) => h("div", { class: "tool" },
        h("code", { class: "tool-name" }, tool.name),
        h("p", {}, tool.description),
        Object.keys(tool.parameters.properties).length
          ? h("ul", { class: "args" }, Object.entries(tool.parameters.properties).map(([name, spec]) =>
              h("li", {}, h("code", {}, name), ` · ${spec.type}`,
                spec.enum ? `: ${spec.enum.join(", ")}` : "",
                spec.minimum !== undefined ? ` from ${spec.minimum} to ${spec.maximum}` : "",
                spec.description ? ` · ${spec.description}` : "")))
          : null)))));
}

// ---------- settings ----------

function resolve(node) {
  if (!node || !node.$ref) return node;
  const { $ref, ...rest } = node;
  return { ...state.settings.schema.$defs[$ref.split("/").pop()], ...rest };
}

const draftAt = (path) => path.reduce((object, key) => object[key], state.draft);

function setValue(path, value) {
  draftAt(path.slice(0, -1))[path.at(-1)] = value;
  clearError(path);
  updateSaveBar();
}

const SETTINGS_INTRO = "settings.json, read when the bridge starts, so restart it to apply changes. Secrets "
  + "stay in .env.";

function renderSettings() {
  if (!showing("settings")) return;
  fields.clear();
  if (!state.settings) {
    put(app, pageHead("Settings", SETTINGS_INTRO),
      notice("error", state.settingsError, { actions: [subtle("Try again", reloadSettings)] }));
    return;
  }
  const sections = Object.entries(state.settings.schema.properties)
    .filter(([key]) => !key.startsWith("$"))
    .map(([key, raw]) => {
      const node = resolve(raw);
      const card = section([key], node);
      const open = () => { card.open = true; card.scrollIntoView({ block: "start" }); };
      return { card, item: navItem(key, node.title || key, open) };
    });
  const index = h("nav", { class: "card side", "aria-label": "Settings sections" },
    h("h3", {}, "settings.json"), h("ul", {}, sections.map(({ item }) => item)));
  put(app,
    pageHead("Settings", SETTINGS_INTRO),
    h("div", { class: "split settings" }, index, h("div", {},
      h("div", { id: "settings-banner" }),
      sections.map(({ card }) => card))),
    h("div", { class: "savebar" }, h("div", { class: "savebar-inner" },
      h("span", { class: "state", id: "save-state" }),
      h("button", { type: "button", class: "btn", id: "settings-revert", onclick: revertSettings }, "Revert"),
      h("button", { type: "button", class: "btn primary", id: "settings-save", onclick: () => saveSettings(),
                    title: SAVE_TITLE }, "Save settings"))));
  renderBanner();
  updateSaveBar();
}

function children(path, node) {
  const value = draftAt(path);
  return h("div", { class: "fields" }, Object.entries(node.properties).map(([key, child]) => {
    const resolved = resolve(child);
    return resolved.type === "object" && resolved.properties
      ? subsection([...path, key], resolved)
      : field([...path, key], resolved, value[key]);
  }));
}

function section(path, node) {
  const message = h("p", { class: "error", hidden: true });
  const box = h("details", { class: "card section", open: true },
    h("summary", {}, h("span", { class: "chev", "aria-hidden": "true" }),
      h("span", { class: "section-title" }, h("h2", {}, node.title || path.at(-1)),
        node.description ? h("p", {}, node.description) : null)),
    h("div", { class: "section-body" }, message, children(path, node)));
  fields.set(path.join("."), { box, message });
  return box;
}

function subsection(path, node) {
  const id = `s-${path.join("-")}`;
  const message = h("p", { class: "error", hidden: true });
  const box = h("div", { class: "subsection", role: "group", "aria-labelledby": id },
    h("div", { class: "subsection-head" }, h("h3", { id }, node.title || path.at(-1)),
      node.description ? h("p", {}, node.description) : null),
    message,
    children(path, node));
  fields.set(path.join("."), { box, message });
  return box;
}

// A dropdown's options: LM Studio's models for the local model, else the schema's enum or examples. The saved value
// stays selectable when the list lacks it, so opening the page never changes a setting.
function choices(key, node, value) {
  let options;
  if (key === "local.model") {
    options = state.lmstudio.models.map((model) => ({ value: model.id, label: [model.id,
      model.loaded && "loaded", model.vision && "vision", model.tools ? "tool use" : "no tool use"].filter(Boolean).join(" · ") }));
  } else if (node.enum || node.examples) {
    options = (node.enum || node.examples).map((option) => ({ value: option, label: option }));
  } else {
    return null;
  }
  if (!options.some((option) => option.value === value)) options.unshift({ value, label: `${value} (not listed)` });
  return options;
}

function field(path, node, value) {
  const id = `f-${path.join("-")}`;
  const key = path.join(".");
  const title = node.title || path.at(-1);
  const options = choices(key, node, value);
  let control;
  if (options) {
    control = h("select", { id, onchange: (event) => setValue(path, event.target.value) },
      options.map((option) => h("option", { value: option.value, selected: option.value === value }, option.label)));
  } else if (node.type === "boolean") {
    control = h("div", { role: "radiogroup", "aria-labelledby": id },
      [true, false].map((choice) => h("label", {},
        h("input", { type: "radio", name: key, value: String(choice), checked: value === choice,
                     onchange: () => setValue(path, choice) }), choice ? "Yes" : "No")));
  } else if (node.type === "integer") {
    control = h("input", { id, type: "number", step: "1", inputmode: "numeric", min: node.minimum, max: node.maximum,
                           value: value ?? "",
                           oninput: (event) => setValue(path, event.target.value === "" ? null : Number(event.target.value)) });
  } else {
    control = h("input", { id, type: "text", value: value ?? "", spellcheck: "false", autocomplete: "off",
                           oninput: (event) => setValue(path, event.target.value) });
  }
  const note = key === "local.model" && state.lmstudio.error;
  const message = h("p", { class: "error", hidden: true });
  const box = h("div", { class: "field" },
    h("div", { class: "field-text" },
      node.type === "boolean" ? h("span", { id }, title) : h("label", { for: id }, title),
      node.description ? h("p", { class: "help" }, node.description) : null),
    h("div", { class: "field-control" }, control, note ? h("p", { class: "help warn" }, note) : null, message));
  fields.set(key, { box, message });
  return box;
}

function updateSaveBar() {
  const status = document.getElementById("save-state");
  if (!status) return;
  const dirty = !same(state.draft, state.settings.data);
  for (const button of app.querySelectorAll(".item")) {
    const key = button.dataset.key;
    button.classList.toggle("dirty", !same(state.draft[key], state.settings.data[key]));
  }
  status.textContent = dirty ? "Unsaved changes" : state.settings.restart_needed ? "Saved · restart the bridge to apply"
    : "No unsaved changes";
  status.classList.toggle("dirty", dirty);
  document.getElementById("settings-save").disabled = !dirty;
  document.getElementById("settings-revert").disabled = !dirty;
}

function renderBanner(extra) {
  const banner = document.getElementById("settings-banner");
  if (!banner) return;
  put(banner, 
    extra || null,
    state.settings.restart_needed
      ? notice("warn", "settings.json differs from what the running bridge loaded. Restart the bridge to apply it.",
               { alert: false })
      : null);
}

function clearOne({ box, message }) {
  box.classList.remove("invalid");
  message.hidden = true;
  message.textContent = "";
}

function clearError(path) {
  for (let length = path.length; length > 0; length--) {
    const entry = fields.get(path.slice(0, length).join("."));
    if (entry && entry.box.classList.contains("invalid")) clearOne(entry);
  }
}

const clearErrors = () => fields.forEach(clearOne);  // sections are in fields too, so this clears their marks

function showErrors(errors) {
  clearErrors();
  const unplaced = [];
  let first = null;
  for (const error of errors) {
    const parts = error.path ? error.path.split(".") : [];
    let entry = null;
    for (let length = parts.length; length > 0 && !entry; length--) entry = fields.get(parts.slice(0, length).join("."));
    if (!entry) { unplaced.push(error.message); continue; }
    entry.box.classList.add("invalid");
    entry.message.hidden = false;
    entry.message.textContent = entry.message.textContent ? `${entry.message.textContent} ${error.message}` : error.message;
    const card = entry.box.closest("details");
    if (card) { card.open = true; card.classList.add("invalid"); }
    first = first || entry.box;
  }
  renderBanner(notice("error", `Not saved: ${plural(errors.length, "problem")} to fix.`, { items: unplaced }));
  if (first) first.scrollIntoView({ block: "center" });
}

function revertSettings() {
  state.draft = structuredClone(state.settings.data);
  renderSettings();
}

async function saveSettings({ overwrite = false } = {}) {
  if (!state.settings) return;
  if (same(state.draft, state.settings.data) && !overwrite) return;
  try {
    const etag = overwrite ? (await api("/admin/api/settings")).etag : state.settings.etag;
    const sent = structuredClone(state.draft);
    const result = await api("/admin/api/settings", { method: "PUT", body: { data: sent }, etag });
    if (result.ok) {
      const draft = state.draft;
      loadSettings(await api("/admin/api/settings"));
      if (!same(draft, sent)) state.draft = draft;  // keep edits made while saving
      clearErrors();
      renderBanner();
      updateSaveBar();  // the bar says "Saved · restart the bridge to apply"
    } else if (result.status === 400) {
      showErrors(result.data.errors || [{ path: "", message: result.data.error }]);
    } else if (result.status === 412) {
      renderBanner(notice("warn", "settings.json changed on disk after you opened it.", { actions: [
        subtle("Load the file", reloadSettings),
        subtle("Overwrite it with mine", () => saveSettings({ overwrite: true })),
      ] }));
      document.getElementById("settings-banner")?.scrollIntoView({ block: "center" });
    } else {
      toast(result.data.error || `Not saved (HTTP ${result.status}).`);
    }
  } catch (error) { failed(error); }
}

async function reloadSettings() {
  try {
    loadSettings(await api("/admin/api/settings"));
    renderSettings();
  } catch (error) { failed(error); }
}

// ---------- go ----------

state.token = readToken();
if (state.token) start(); else showGate();
window.addEventListener("hashchange", () => {  // a #token= link opened in a tab that already shows the page
  if (!hashToken()) return;
  state.token = readToken();
  start();
});
