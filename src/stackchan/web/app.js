// StackChan console: edits prompts/ and settings.json through the bridge's /admin/api.
"use strict";

const TOKEN_KEY = "stackchan-admin-token";
const PROMPT_KEY = "stackchan-admin-prompt";
const PREVIEW = "@preview";
const BANNER_ALT = "StackChan, The Local Agent Saga. A smiling robot towers over a keycap city at sunset.";
const app = document.getElementById("app");
const tabs = document.querySelector(".tabs");

const state = {
  token: null,
  tab: "prompts",
  prompts: [],       // catalog entries from the bridge
  drafts: {},        // prompt name -> unsaved text
  selected: localStorage.getItem(PROMPT_KEY) || "personality",
  preview: { backend: "local", search: null },
  settings: null,    // { data, schema, etag, restart_needed }
  draft: null,       // unsaved settings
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
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : String(child));
  }
  return el;
}

function put(el, ...children) {
  el.replaceChildren(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false));
  return el;
}

const clone = (value) => JSON.parse(JSON.stringify(value));
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const plural = (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`;
const isMac = /Mac|iPhone|iPad/.test(navigator.platform);

let toastTimer;
function toast(message, kind = "ok") {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.className = `toast show ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 3400);
}

function badges(usedBy, mini) {
  const names = { local: "Local", realtime: "Realtime" };
  return usedBy.map((mode) => h("span", { class: `${mini ? "mini" : "badge"} ${mode}`,
                                          title: mini ? `Only in ${names[mode]} mode` : null },
                                mini ? names[mode][0] : names[mode]));
}

function counts(text) {
  return `${plural((text.trim().match(/\S+/g) || []).length, "word")} · ${plural(text.length, "character")}`;
}

function pageHead(title, text, aside) {
  return h("div", { class: "page-head" }, h("div", {}, h("h1", {}, title), h("p", {}, text)), aside || null);
}

// ---------- API ----------

class SignedOut extends Error {}

async function api(path, { method = "GET", body, etag } = {}) {
  const headers = { Authorization: `Bearer ${state.token}` };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (etag) headers["If-Match"] = etag;
  let response;
  try {
    response = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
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

function failed(error) {
  if (!(error instanceof SignedOut)) toast(error.message, "error");
}

// ---------- token ----------

function readToken() {
  const match = location.hash.match(/token=([^&]+)/);
  if (match) {
    localStorage.setItem(TOKEN_KEY, decodeURIComponent(match[1]));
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
      h("p", {}, "Edit what StackChan is told and how the bridge behaves. Enter the bridge's token to continue."),
      h("label", { for: "token" }, "STACKCHAN_TOKEN"),
      h("div", { class: "input-row" }, input, h("button", { class: "btn primary", type: "submit" }, "Open console")),
      message ? h("p", { class: "error", role: "alert" }, message) : null,
      h("p", { class: "gate-foot" }, "It's in .env next to settings.json. This browser remembers it until you "
        + "choose Forget token."))));
  input.focus();
}

document.getElementById("forget").addEventListener("click", () => {
  if (anyUnsaved() && !confirm("Discard unsaved changes?")) return;
  state.drafts = {};
  if (state.settings) state.draft = clone(state.settings.data);
  showGate();
});

// ---------- start and tabs ----------

async function start() {
  document.body.dataset.view = "loading";
  put(app, h("div", { class: "loading" }, "Loading…"));
  try {
    const [prompts, settings] = await Promise.all([api("/admin/api/prompts"), api("/admin/api/settings")]);
    state.prompts = prompts.data.prompts;
    loadSettings(settings);
  } catch (error) {
    if (error instanceof SignedOut) return;
    put(app, h("div", { class: "loading" }, error.message));
    return;
  }
  if (state.selected !== PREVIEW && !state.prompts.some((p) => p.name === state.selected)) state.selected = "personality";
  document.body.dataset.view = "app";
  render();
}

function loadSettings(response) {
  state.settings = { ...response.data, etag: response.etag };
  state.draft = clone(response.data.data);
}

for (const button of tabs.querySelectorAll("button")) {
  button.addEventListener("click", () => { state.tab = button.dataset.tab; render(); });
}

function render() {
  if (!state.settings) return;
  for (const button of tabs.querySelectorAll("button")) {
    button.setAttribute("aria-selected", String(button.dataset.tab === state.tab));
  }
  if (state.tab === "prompts") renderPrompts();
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
  else if (state.selected !== PREVIEW && promptDirty(state.selected)) savePrompt(state.selected);
});

// ---------- prompts ----------

const findPrompt = (name) => state.prompts.find((p) => p.name === name);

function promptDirty(name) {
  const prompt = findPrompt(name);
  return Boolean(prompt && name in state.drafts && state.drafts[name] !== prompt.text);
}

function renderPrompts() {
  const groups = new Map();
  for (const prompt of state.prompts) {
    if (!groups.has(prompt.group)) groups.set(prompt.group, []);
    groups.get(prompt.group).push(prompt);
  }
  const item = (name, label, extra, className) =>
    h("li", {}, h("button", { type: "button", class: `item ${className || ""}`, "data-name": name,
                              onclick: () => select(name) },
                  h("span", { class: "name" }, label), extra, h("span", { class: "dot", title: "Unsaved" })));
  const side = h("nav", { class: "card side", "aria-label": "Prompts" },
    [...groups].map(([group, prompts]) => [
      h("h3", {}, group),
      h("ul", {}, prompts.map((p) => item(p.name, p.title, p.used_by.length === 1 ? badges(p.used_by, true) : null,
                                          p.group === "Tools" ? "code" : ""))),
    ]),
    h("h3", {}, "Check"),
    h("ul", {}, item(PREVIEW, "What the model sees")));
  put(app,
    pageHead("Prompts", "Everything the models are told, one Markdown file each in prompts/. Saved edits apply "
      + "from the next conversation."),
    h("div", { class: "split" }, side, h("section", { class: "card pane", id: "pane", "aria-live": "polite" })));
  renderPane();
}

function refreshSide() {
  for (const button of app.querySelectorAll(".item")) {
    const active = button.dataset.name === state.selected;
    button.classList.toggle("active", active);
    button.classList.toggle("dirty", promptDirty(button.dataset.name));
    if (active) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
  }
}

function select(name) {
  state.selected = name;
  localStorage.setItem(PROMPT_KEY, name);
  renderPane();
}

function renderPane() {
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
  area.value = prompt.name in state.drafts ? state.drafts[prompt.name] : prompt.text;
  const count = h("span", {});
  const status = h("span", { class: "state" });
  const revert = h("button", { type: "button", class: "btn",
                               onclick: () => { delete state.drafts[prompt.name]; renderPane(); } }, "Revert");
  const save = h("button", { type: "button", class: "btn primary", onclick: () => savePrompt(prompt.name),
                             title: `Save (${isMac ? "⌘" : "Ctrl+"}S)` }, "Save");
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
      h("div", { id: "notice" }),
      h("div", { class: "editor" }, h("div", { class: "editor-bar" }, h("span", {}, `prompts/${prompt.file}`), count), area),
      h("div", { class: "actions" }, status, revert, save)));
  update();
  requestAnimationFrame(() => grow(area));
}

function notice(kind, message, items, actions) {
  const box = document.getElementById("notice");
  if (!box) return;
  put(box, h("div", { class: `notice ${kind}`, role: "alert" },
    h("p", {}, message),
    items && items.length ? h("ul", {}, items.map((text) => h("li", {}, text))) : null,
    actions ? h("div", { class: "row" }, actions) : null));
}

async function savePrompt(name, { overwrite = false } = {}) {
  const prompt = findPrompt(name);
  const text = name in state.drafts ? state.drafts[name] : prompt.text;
  try {
    let etag = prompt.etag;
    if (overwrite) etag = (await api("/admin/api/prompts")).data.prompts.find((p) => p.name === name).etag;
    const result = await api(`/admin/api/prompts/${name}`, { method: "PUT", body: { text }, etag });
    if (result.ok) {
      prompt.text = text.replace(/\r\n/g, "\n").trim();
      prompt.etag = result.data.etag;
      delete state.drafts[name];
      if (state.selected === name) renderPane(); else refreshSide();
      toast(`Saved ${prompt.title}. StackChan uses it from the next conversation.`);
    } else if (result.status === 400) {
      notice("error", "Not saved:", (result.data.errors || []).map((e) => e.message));
    } else if (result.status === 412) {
      notice("warn", "This prompt changed on disk after you opened it.", null, [
        h("button", { type: "button", class: "btn subtle", onclick: () => reloadPrompt(name) }, "Load the version on disk"),
        h("button", { type: "button", class: "btn subtle", onclick: () => savePrompt(name, { overwrite: true }) },
          "Overwrite it with mine"),
      ]);
    } else {
      notice("error", result.data.error || `Not saved (HTTP ${result.status}).`);
    }
  } catch (error) { failed(error); }
}

async function reloadPrompt(name) {
  try {
    const latest = (await api("/admin/api/prompts")).data.prompts.find((p) => p.name === name);
    Object.assign(findPrompt(name), latest);
    delete state.drafts[name];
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
    data = (await api(`/admin/api/preview?${query}`)).data;
  } catch (error) { failed(error); return; }
  if (state.selected !== PREVIEW) return;  // the user moved on while it loaded

  const choose = (value) => { state.preview = { backend: value, search: null }; renderPreview(); };
  const unsaved = state.prompts.filter((p) => promptDirty(p.name)).length;
  put(pane, 
    h("div", { class: "pane-head" }, h("h2", {}, "What the model sees")),
    h("p", { class: "desc" }, "The system prompt and tools each mode sends when a conversation starts, built from "
      + "the saved prompts. look and take_photo appear only when the robot offers them."),
    h("div", { class: "controls" },
      h("div", { class: "segmented", role: "group", "aria-label": "Mode" },
        ["local", "realtime"].map((value) => h("button", { type: "button", "aria-pressed": String(value === backend),
                                                           onclick: () => choose(value) },
                                                value === "local" ? "Local" : "Realtime"))),
      h("label", { class: "check" },
        h("input", { type: "checkbox", checked: data.search, onchange: (event) => {
          state.preview.search = event.target.checked; renderPreview(); } }),
        "With web search"),
      data.search_available ? null
        : h("span", { class: "muted small" }, "Web search is off on this bridge. Set TAVILY_API_KEY to turn it on.")),
    h("div", { class: "pane-body" },
      unsaved ? h("div", { class: "notice warn" },
        h("p", {}, `${plural(unsaved, "unsaved prompt")} not shown. Save to include ${unsaved === 1 ? "it" : "them"}.`))
        : null,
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

function setValue(path, value) {
  let target = state.draft;
  for (const key of path.slice(0, -1)) target = target[key];
  target[path[path.length - 1]] = value;
  clearError(path);
  updateSaveBar();
}

function renderSettings() {
  fields.clear();
  const sections = Object.entries(state.settings.schema.properties)
    .filter(([key]) => !key.startsWith("$"))
    .map(([key, node]) => section([key], resolve(node)));
  const index = h("nav", { class: "card side", "aria-label": "Settings sections" },
    h("h3", {}, "settings.json"),
    h("ul", {}, sections.map((card) => h("li", {}, h("button", {
      type: "button", class: "item", "data-section": card.id,
      onclick: () => { card.open = true; card.scrollIntoView({ behavior: "smooth", block: "start" }); },
    }, h("span", { class: "name" }, card.querySelector("h2").textContent), h("span", { class: "dot" }))))));
  put(app,
    pageHead("Settings", "settings.json, read when the bridge starts, so restart it to apply changes. Secrets "
      + "stay in .env."),
    h("div", { class: "split settings" }, index, h("div", {},
      h("div", { id: "settings-banner" }),
      sections)),
    h("div", { class: "savebar" }, h("div", { class: "savebar-inner" },
      h("span", { class: "state", id: "save-state" }),
      h("button", { type: "button", class: "btn", id: "settings-revert", onclick: revertSettings }, "Revert"),
      h("button", { type: "button", class: "btn primary", id: "settings-save", onclick: () => saveSettings(),
                    title: `Save (${isMac ? "⌘" : "Ctrl+"}S)` }, "Save settings"))));
  renderBanner();
  updateSaveBar();
}

function children(path, node) {
  const value = path.reduce((object, key) => object[key], state.draft);
  return h("div", { class: "fields" }, Object.entries(node.properties).map(([key, child]) => {
    const resolved = resolve(child);
    return resolved.type === "object" && resolved.properties
      ? subsection([...path, key], resolved)
      : field([...path, key], resolved, value[key]);
  }));
}

function section(path, node) {
  const message = h("p", { class: "error", hidden: true });
  const box = h("details", { class: "card section", id: `section-${path[0]}`, open: true },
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

function numberInput(id, path, node, value) {
  const integer = node.type === "integer";
  return h("input", {
    id, type: "number", step: integer ? "1" : "any", inputmode: integer ? "numeric" : "decimal",
    min: node.minimum ?? node.exclusiveMinimum, max: node.maximum ?? node.exclusiveMaximum,
    value: value === null || value === undefined ? "" : String(value),
    oninput: (event) => setValue(path, event.target.value === "" ? null : Number(event.target.value)),
  });
}

function field(path, node, value) {
  const id = `f-${path.join("-")}`;
  const title = node.title || path.at(-1);
  let control;
  let labelled = true;
  if (node.enum) {
    control = h("select", { id, onchange: (event) => setValue(path, event.target.value) },
      node.enum.map((option) => h("option", { value: option, selected: option === value }, option)));
  } else if (node.type === "integer" || node.type === "number") {
    control = numberInput(id, path, node, value);
  } else if (node.type === "boolean") {
    control = h("input", { id, type: "checkbox", checked: value, onchange: (event) => setValue(path, event.target.checked) });
  } else if (node.type === "object") {
    labelled = false;
    control = mapEditor(id, path, value, title);
  } else {
    control = h("input", { id, type: "text", value: value ?? "", spellcheck: "false", autocomplete: "off",
                           oninput: (event) => setValue(path, event.target.value) });
  }
  const message = h("p", { class: "error", hidden: true });
  const box = h("div", { class: "field" },
    h("div", { class: "field-text" },
      labelled ? h("label", { for: id }, title) : h("span", { class: "label", id: `${id}-label` }, title),
      node.description ? h("p", { class: "help" }, node.description) : null),
    h("div", { class: "field-control" }, control, message));
  fields.set(path.join("."), { box, message });
  return box;
}

function mapEditor(id, path, value, title) {
  const rows = Object.entries(value).map(([key, item]) => ({ key, item }));
  const box = h("div", { class: "map", role: "group", "aria-labelledby": `${id}-label` });
  const commit = () => setValue(path, Object.fromEntries(rows.filter((row) => row.key).map((row) => [row.key, row.item])));
  const draw = () => put(box,
    ...rows.map((row, index) => h("div", { class: "map-row" },
      h("input", { type: "text", value: row.key, spellcheck: "false", "aria-label": `${title}, key ${index + 1}`,
                   oninput: (event) => { row.key = event.target.value.trim(); commit(); } }),
      h("span", { class: "arrow", "aria-hidden": "true" }, "→"),
      h("input", { type: "text", value: row.item, spellcheck: "false", "aria-label": `${title}, value ${index + 1}`,
                   oninput: (event) => { row.item = event.target.value.trim(); commit(); } }),
      h("button", { type: "button", class: "icon", "aria-label": `Remove ${row.key || "this row"}`,
                    onclick: () => { rows.splice(index, 1); commit(); draw(); } }, "×"))),
    h("button", { type: "button", class: "btn subtle", onclick: () => {
      rows.push({ key: "", item: "" });
      draw();
      box.querySelectorAll(".map-row")[rows.length - 1].querySelector("input").focus();
    } }, "Add a row"));
  draw();
  return box;
}

function updateSaveBar() {
  const status = document.getElementById("save-state");
  if (!status) return;
  const dirty = !same(state.draft, state.settings.data);
  for (const button of app.querySelectorAll("[data-section]")) {
    const key = button.dataset.section.replace("section-", "");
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
      ? h("div", { class: "notice warn" },
          h("p", {}, "settings.json differs from what the running bridge loaded. Restart the bridge to apply it."))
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

function showErrors(errors) {
  for (const entry of fields.values()) clearOne(entry);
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
  renderBanner(h("div", { class: "notice error", role: "alert" },
    h("p", {}, `Not saved: ${plural(errors.length, "problem")} to fix.`),
    unplaced.length ? h("ul", {}, unplaced.map((text) => h("li", {}, text))) : null));
  if (first) first.scrollIntoView({ behavior: "smooth", block: "center" });
}

function revertSettings() {
  state.draft = clone(state.settings.data);
  renderSettings();
}

async function saveSettings({ overwrite = false } = {}) {
  if (same(state.draft, state.settings.data) && !overwrite) return;
  try {
    let etag = state.settings.etag;
    if (overwrite) etag = (await api("/admin/api/settings")).etag;
    const sent = clone(state.draft);
    const result = await api("/admin/api/settings", { method: "PUT", body: { data: sent }, etag });
    if (result.ok) {
      const draft = state.draft;
      loadSettings(await api("/admin/api/settings"));
      if (!same(draft, sent)) state.draft = draft;  // keep edits made while saving
      for (const entry of fields.values()) clearOne(entry);
      for (const card of app.querySelectorAll(".section.invalid")) card.classList.remove("invalid");
      renderBanner();
      updateSaveBar();
      toast("Saved settings.json. Restart the bridge to apply.");
    } else if (result.status === 400) {
      showErrors(result.data.errors || [{ path: "", message: result.data.error }]);
    } else if (result.status === 412) {
      renderBanner(h("div", { class: "notice warn", role: "alert" },
        h("p", {}, "settings.json changed on disk after you opened it."),
        h("div", { class: "row" },
          h("button", { type: "button", class: "btn subtle", onclick: reloadSettings }, "Load the file"),
          h("button", { type: "button", class: "btn subtle", onclick: () => saveSettings({ overwrite: true }) },
            "Overwrite it with mine"))));
      document.getElementById("settings-banner").scrollIntoView({ behavior: "smooth", block: "center" });
    } else {
      toast(result.data.error || `Not saved (HTTP ${result.status}).`, "error");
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
  if (!/token=/.test(location.hash)) return;
  state.token = readToken();
  start();
});
