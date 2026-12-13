// SalesAssist staff app shell: sign-in, ctx, router, navigation, dialogs, toasts.
// Pages are loaded on demand: import("/static/staff/pages/<name>.js"); each exports
//   default { title, roles:["rep","manager"], async render(container, ctx), destroy() }
// The shell draws the page heading (h1 = page.title); pages should not draw their own.
//
// ctx = {
//   api(path, {method, body, form, signal, noAuth}), me:{email,name,role,picture}, navigate(hash),
//   el(tag, text, className, attrs), fmt:{rupees, num, duration, dateTime, date, time, shortDate, ago, toDate, todayISO},
//   toast(message, kind), confirm(message, {title, confirmLabel, danger}) -> Promise<boolean>,
//   openDialog(titleText, contentNode, buttons, {wide}) -> Promise<value|null> (promise also has .close(value)),
//   // extras: route() -> {name, query:URLSearchParams}, setQuery({k:v}) (replaces the hash query without re-rendering),
//   //         every(ms, fn) (poll while the tab is visible; stopped on navigation), setBadge(routeName, count), ui:{h, svg, ...}
// }
// openDialog buttons: [{label, kind:"primary"|"danger"|"secondary", value, onClick(dlg)}]. The dialog closes after a click and
// resolves with value (default: the label). onClick may be async; return false to keep it open; a thrown Error is shown in the dialog.

const API_BASE = "/staff/api";
const TZ = "Asia/Kolkata";

const ROUTES = [
  { name: "requests", label: "Requests", roles: ["rep", "manager"] },
  { name: "orders", label: "Orders", roles: ["rep", "manager"] },
  { name: "products", label: "Products", roles: ["rep", "manager"] },
  { name: "dashboard", label: "Dashboard", roles: ["manager"] },
  { name: "visits", label: "Visits", roles: ["manager"] },
  { name: "displays", label: "Displays", roles: ["rep", "manager"] },
  { name: "knowledge", label: "Knowledge", roles: ["rep", "manager"] },
  { name: "team", label: "Team", roles: ["manager"] },
  { name: "audit", label: "Activity log", roles: ["manager"] },
  { name: "assistant", label: "Assistant", roles: ["rep", "manager"] },
  { name: "settings", label: "Settings", roles: ["manager"] },
];
const MOBILE_PRIMARY = 4;

const state = { me: null, config: null, page: null, token: 0, cleanups: [], badges: {}, storeName: "", started: false };
const $ = (id) => document.getElementById(id);

/* ---------- small DOM helpers ---------- */
function appendKids(node, kids) {
  for (const k of kids) {
    if (k === null || k === undefined || k === false) continue;
    if (Array.isArray(k)) appendKids(node, k);
    else if (k instanceof Node) node.append(k);
    else node.append(document.createTextNode(String(k)));
  }
}
const LATE = new Set(["value", "checked", "selected", "indeterminate"]);
function h(tag, props, ...kids) {
  const node = document.createElement(tag);
  const late = [];
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2).toLowerCase(), v);
      else if (LATE.has(k)) late.push([k, v]);
      else if (k === "disabled") node.disabled = true;
      else if (v === true) node.setAttribute(k, "");
      else node.setAttribute(k, String(v));
    }
  }
  appendKids(node, kids);
  for (const [k, v] of late) node[k] = v;
  return node;
}
function svg(tag, attrs, ...kids) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "text") node.textContent = v; else node.setAttribute(k === "className" ? "class" : k, String(v));
  }
  appendKids(node, kids);
  return node;
}
function el(tag, text, className, attrs) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  if (className) node.className = className;
  if (attrs) for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}
function debounce(fn, ms = 300) {
  let t = 0;
  const d = (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
  d.cancel = () => clearTimeout(t);
  return d;
}
let uid = 0;
const nextId = (p = "id") => `${p}-${++uid}`;

/* ---------- formatting (store time zone) ---------- */
function toDate(v) {
  if (v === null || v === undefined || v === "") return null;
  if (v instanceof Date) return v;
  if (typeof v === "number") return new Date(v < 1e11 ? v * 1000 : v);
  const n = Number(v);
  if (!Number.isNaN(n) && /^\d+(\.\d+)?$/.test(String(v))) return new Date(n < 1e11 ? n * 1000 : n);
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? null : d;
}
const fDateTime = new Intl.DateTimeFormat("en-IN", { timeZone: TZ, day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit", hour12: true });
const fDate = new Intl.DateTimeFormat("en-IN", { timeZone: TZ, day: "numeric", month: "short", year: "numeric" });
const fShort = new Intl.DateTimeFormat("en-IN", { timeZone: TZ, day: "numeric", month: "short" });
const fTime = new Intl.DateTimeFormat("en-IN", { timeZone: TZ, hour: "numeric", minute: "2-digit", hour12: true });
const fIso = new Intl.DateTimeFormat("en-CA", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit" });
const fmt = {
  toDate,
  num(n) { return n === null || n === undefined || Number.isNaN(Number(n)) ? "–" : new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 }).format(Number(n)); },
  rupees(n) {
    if (n === null || n === undefined || n === "" || Number.isNaN(Number(n))) return "–";
    const x = Number(n), whole = Number.isInteger(x);
    return "₹" + new Intl.NumberFormat("en-IN", { minimumFractionDigits: whole ? 0 : 2, maximumFractionDigits: 2 }).format(x);
  },
  duration(sec) {
    if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return "–";
    const s = Math.max(0, Math.round(Number(sec)));
    if (s >= 3600) return `${Math.floor(s / 3600)} h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")} min`;
    return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
  },
  dateTime(v) { const d = toDate(v); return d ? fDateTime.format(d).replace(/\bam\b/i, "am").replace(/\bpm\b/i, "pm") : "–"; },
  date(v) { const d = toDate(v); return d ? fDate.format(d) : "–"; },
  shortDate(v) { const d = toDate(v); return d ? fShort.format(d) : "–"; },
  time(v) { const d = toDate(v); return d ? fTime.format(d).replace(/\bam\b/i, "am").replace(/\bpm\b/i, "pm") : "–"; },
  todayISO() { return fIso.format(new Date()); },
  isoDay(v) { const d = toDate(v); return d ? fIso.format(d) : ""; },
  ago(v) {
    const d = toDate(v); if (!d) return "";
    const m = Math.floor((Date.now() - d.getTime()) / 60000);
    if (m < 1) return "just now";
    if (m < 60) return `${m} min ago`;
    if (m < 1440) return `${Math.floor(m / 60)} h ago`;
    return fDate.format(d);
  },
};

/* ---------- API ---------- */
function problemsOf(data) {
  const raw = data && (data.problems || data.details);
  const out = [];
  const list = Array.isArray(raw) ? raw : raw ? [raw] : [];
  for (const p of list) out.push(typeof p === "string" ? p : (p && (p.msg || p.message)) || JSON.stringify(p));
  if (data && Array.isArray(data.detail)) for (const p of data.detail) out.push((p && (p.msg || p.message)) || String(p));
  return out;
}
async function api(path, opts = {}) {
  const method = (opts.method || "GET").toUpperCase();
  const init = { method, credentials: "same-origin", headers: { Accept: "application/json" } };
  if (method !== "GET" && method !== "HEAD") init.headers["X-Requested-With"] = "sa";
  if (opts.form) init.body = opts.form;
  else if (opts.body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
  if (opts.signal) init.signal = opts.signal;
  let res;
  try { res = await fetch(API_BASE + path, init); }
  catch (e) {
    if (e && e.name === "AbortError") throw e;
    const err = new Error("Could not reach the server. Check the connection and try again.");
    err.status = 0; err.problems = []; throw err;
  }
  const text = await res.text();
  let data = null;
  if (text) { try { data = JSON.parse(text); } catch { data = null; } }
  if (res.ok) return data;
  const problems = problemsOf(data);
  let msg = data && typeof data.detail === "string" ? data.detail : "";
  if (!msg && problems.length) msg = problems[0];
  if (!msg) msg = res.status >= 500 ? "The server had a problem. Try again in a moment." : `Request failed (${res.status}).`;
  if (res.status === 403 && /^forbidden$/i.test(msg)) msg = "You do not have permission to do that.";
  if (res.status === 404 && /^not_found$/i.test(msg)) msg = "That item was not found.";
  const err = new Error(msg);
  err.status = res.status; err.problems = problems; err.data = data;
  if (res.status === 401 && !opts.noAuth) { sessionEnded(); }
  throw err;
}

/* ---------- toasts ---------- */
function toast(message, kind = "info") {
  const t = h("div", { class: `toast ${kind}`, text: message });
  $("toasts").append(t);
  setTimeout(() => t.remove(), kind === "error" ? 7000 : 4000);
}

/* ---------- dialogs (native modal dialog: focus trap, Escape) ---------- */
function openDialog(titleText, content, buttons, opts = {}) {
  buttons = buttons && buttons.length ? buttons : [{ label: "Close", kind: "secondary" }];
  let dlg;
  const p = new Promise((resolve) => {
    const prevFocus = document.activeElement;
    const titleId = nextId("dlg-title");
    let result = null;
    const errBox = h("div", { class: "alert error dlg-error", role: "alert", hidden: true });
    const btnEls = [];
    const foot = h("div", { class: "dlg-foot" });
    const closeX = h("button", { type: "button", class: "dlg-x", "aria-label": "Close", onclick: () => dlg.close() }, "×");
    const body = h("div", { class: "dlg-body" }, content, errBox);
    dlg = h("dialog", { class: "dlg" + (opts.wide ? " wide" : ""), "aria-labelledby": titleId },
      h("div", { class: "dlg-head" }, h("h2", { id: titleId, text: titleText }), closeX), body, foot);
    for (const b of buttons) {
      const kind = b.kind || "secondary";
      const btn = h("button", { type: "button", class: `btn ${kind}${kind === "secondary" ? "" : ""}` }, b.label);
      btn.addEventListener("click", async () => {
        errBox.hidden = true;
        if (b.onClick) {
          btnEls.forEach((x) => (x.disabled = true));
          try {
            const r = await b.onClick(dlg);
            if (r === false) { btnEls.forEach((x) => (x.disabled = false)); return; }
          } catch (e) {
            btnEls.forEach((x) => (x.disabled = false));
            errBox.replaceChildren(h("strong", { text: (e && e.message) || "Something went wrong." }),
              ...((e && e.problems) || []).filter((x) => x !== e.message).map((x) => h("div", { text: x })));
            errBox.hidden = false;
            return;
          }
        }
        result = b.value !== undefined ? b.value : b.label;
        dlg.close();
      });
      b._btn = btn; btnEls.push(btn); foot.append(btn);
    }
    dlg._result = () => result;
    dlg._setResult = (v) => { result = v; };
    dlg.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || e.defaultPrevented) return;
      const t = e.target;
      if (t && t.tagName === "INPUT" && !["checkbox", "radio", "button", "submit"].includes(t.type)) {
        const main = buttons.find((b) => (b.kind === "primary" || b.kind === "danger") && b._btn && !b._btn.disabled);
        if (main) { e.preventDefault(); main._btn.click(); }
      }
    });
    dlg.addEventListener("close", () => {
      dlg.remove();
      if (prevFocus && prevFocus.isConnected && prevFocus.focus) prevFocus.focus({ preventScroll: true });
      resolve(result);
    });
    document.body.append(dlg);
    dlg.showModal();
    const field = body.querySelector("input:not([type=hidden]):not([disabled]), select:not([disabled]), textarea:not([disabled])");
    const danger = buttons.find((b) => b.kind === "danger");
    const cancel = buttons.find((b) => b.kind !== "primary" && b.kind !== "danger");
    const prim = buttons.find((b) => b.kind === "primary");
    const target = field || (danger && cancel ? cancel._btn : (prim || buttons[0])._btn);
    (target || closeX).focus({ preventScroll: true });
  });
  p.close = (v) => { if (v !== undefined) dlg._setResult(v); dlg.close(); };
  return p;
}
async function confirmDialog(message, opts = {}) {
  const r = await openDialog(opts.title || "Please confirm", h("p", { class: "dlg-text", text: message }), [
    { label: opts.cancelLabel || "Cancel", kind: "secondary", value: false },
    { label: opts.confirmLabel || "Confirm", kind: opts.danger ? "danger" : "primary", value: true },
  ]);
  return r === true;
}

/* ---------- ui kit for pages ---------- */
const ui = {
  h, svg, debounce, nextId,
  field(labelText, control, hint) {
    return h("label", { class: "field" }, h("span", { class: "label", text: labelText }), control, hint ? h("small", { class: "hint", text: hint }) : null);
  },
  button(label, o = {}) {
    return h("button", { type: o.type || "button", class: `btn ${o.kind || "secondary"}${o.small ? " small" : ""}`, onclick: o.onClick, disabled: o.disabled, title: o.title, "aria-label": o.ariaLabel }, label);
  },
  badge(text, kind) { return h("span", { class: `badge${kind ? " " + kind : ""}`, text }); },
  empty(title, text) { return h("div", { class: "empty" }, h("p", { class: "empty-title", text: title }), text ? h("p", { class: "muted", text }) : null); },
  loading(text = "Loading") { return h("div", { class: "loading", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), h("span", { text: text + "..." })); },
  errorCard(err, retry) {
    const box = h("div", { class: "card error-card", role: "alert" },
      h("p", { class: "empty-title", text: "Something went wrong" }),
      h("p", { text: (err && err.message) || "Please try again." }),
      ...((err && err.problems) || []).filter((x) => x !== err.message).map((x) => h("p", { class: "muted", text: x })));
    if (retry) box.append(ui.button("Try again", { onClick: retry, kind: "primary" }));
    return box;
  },
};

/* ---------- date range bar (dashboard and visits) ---------- */
const PRESETS = [["today", "Today"], ["7d", "7 days"], ["30d", "30 days"], ["90d", "90 days"], ["all", "All"], ["custom", "Custom"]];
const ISO = /^\d{4}-\d{2}-\d{2}$/;
ui.rangeBar = function rangeBar({ initial = {}, displays = [], onChange, extras = [] }) {
  const st = { range: PRESETS.some((p) => p[0] === initial.range) ? initial.range : "7d", from: initial.from || "", to: initial.to || "", display: initial.display || "" };
  const today = fmt.todayISO();
  const seg = h("div", { class: "seg", role: "group", "aria-label": "Date range" });
  const fromIn = h("input", { type: "date", id: nextId("from"), value: st.from, max: today });
  const toIn = h("input", { type: "date", id: nextId("to"), value: st.to, max: today });
  const msg = h("p", { class: "range-msg", role: "alert", hidden: true });
  const custom = h("div", { class: "custom-range", hidden: st.range !== "custom" },
    h("div", { class: "field" }, h("label", { class: "label", for: fromIn.id }, "From"), fromIn),
    h("div", { class: "field" }, h("label", { class: "label", for: toIn.id }, "To"), toIn));
  const dispSel = h("select", { id: nextId("disp") });
  const dispField = h("div", { class: "field" }, h("label", { class: "label", for: dispSel.id }, "Display"), dispSel);
  function drawDisplays(list) {
    dispSel.replaceChildren(h("option", { value: "" }, "All displays"), ...list.map((d) => h("option", { value: String(d.id) }, `Display ${d.id}${d.product ? ": " + d.product : ""}`)));
    dispSel.value = st.display;
    if (dispSel.value !== st.display) { dispSel.value = ""; }
  }
  function drawSeg() {
    seg.replaceChildren(...PRESETS.map(([k, l]) => h("button", { type: "button", class: "seg-btn", "aria-pressed": String(st.range === k), onclick: () => pick(k) }, l)));
  }
  function valid() {
    if (st.range !== "custom") { msg.hidden = true; return true; }
    let m = "";
    if (!ISO.test(st.from) || !ISO.test(st.to)) m = "Pick a start date and an end date.";
    else if (st.from > st.to) m = "The start date is after the end date.";
    msg.textContent = m; msg.hidden = !m;
    return !m;
  }
  function fire() { if (valid() && onChange) onChange({ ...st }); }
  function pick(k) {
    st.range = k;
    if (k === "custom") {
      if (!st.to) st.to = today;
      if (!st.from) { const d = new Date(Date.now() - 6 * 86400000); st.from = fmt.isoDay(d); }
      fromIn.value = st.from; toIn.value = st.to;
    }
    custom.hidden = k !== "custom";
    drawSeg(); fire();
  }
  fromIn.addEventListener("change", () => { st.from = fromIn.value; fire(); });
  toIn.addEventListener("change", () => { st.to = toIn.value; fire(); });
  dispSel.addEventListener("change", () => { st.display = dispSel.value; fire(); });
  drawSeg(); drawDisplays(displays);
  const node = h("div", { class: "toolbar range-bar" }, seg, custom, dispField, ...extras, msg);
  return {
    node, state: st, valid,
    setDisplays(list) { drawDisplays(list); },
    params(extra = {}) {
      const p = new URLSearchParams({ range: st.range });
      if (st.range === "custom") { p.set("from", st.from); p.set("to", st.to); }
      if (st.display) p.set("display", st.display);
      for (const [k, v] of Object.entries(extra)) if (v !== "" && v !== null && v !== undefined) p.set(k, v);
      return p;
    },
    includesToday() { return st.range !== "custom" || st.to >= today; },
  };
};

/* ---------- router ---------- */
function parseHash() {
  const raw = location.hash.replace(/^#\/?/, "");
  const [name, q = ""] = raw.split("?");
  return { name: name.replace(/\/+$/, ""), query: new URLSearchParams(q) };
}
function navigate(hash) {
  let h2 = String(hash || "");
  if (!h2.startsWith("#")) h2 = "#/" + h2.replace(/^\//, "");
  if (location.hash === h2) route(); else location.hash = h2;
}
function setQuery(obj) {
  const { name } = parseHash();
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(obj || {})) if (v !== "" && v !== null && v !== undefined) q.set(k, v);
  const s = q.toString();
  history.replaceState(null, "", `#/${name}${s ? "?" + s : ""}`);
}
function every(ms, fn) {
  const id = setInterval(() => { if (!document.hidden) fn(); }, ms);
  const onVis = () => { if (!document.hidden) fn(); };
  document.addEventListener("visibilitychange", onVis);
  const stop = () => { clearInterval(id); document.removeEventListener("visibilitychange", onVis); };
  state.cleanups.push(stop);
  return stop;
}
function teardown() {
  for (const c of state.cleanups.splice(0)) { try { c(); } catch (e) { console.error(e); } }
  if (state.page && typeof state.page.destroy === "function") { try { state.page.destroy(); } catch (e) { console.error(e); } }
  state.page = null;
}
function infoCard(title, text, extra) {
  return h("div", { class: "card notice" }, h("p", { class: "empty-title", text: title }), text ? h("p", { class: "muted", text }) : null, extra || null);
}
async function route() {
  if (!state.me) return;
  let { name } = parseHash();
  if (!name) { history.replaceState(null, "", "#/requests"); name = "requests"; }
  const token = ++state.token;
  teardown();
  closeMore();
  const main = $("main");
  const def = ROUTES.find((r) => r.name === name);
  const titleEl = h("h1", { class: "page-title", text: def ? def.label : "Not found" });
  const container = h("div", { class: "page", "data-page": name });
  main.replaceChildren(titleEl, container);
  markNav(name);
  document.title = `${def ? def.label : "Not found"} · SalesAssist`;
  if (!def) { container.append(infoCard("That page does not exist.", "Pick a page from the menu.")); return; }
  if (!def.roles.includes(state.me.role)) { container.append(infoCard("You do not have access to this page.", "Ask a manager if you need it.")); return; }
  container.append(ui.loading());
  let mod;
  try { mod = await import(`/static/staff/pages/${name}.js`); }
  catch (e) {
    console.error(e);
    if (token === state.token) container.replaceChildren(infoCard("This page is not available yet", "It is still being built. Try another page for now."));
    return;
  }
  if (token !== state.token) return;
  const page = mod && mod.default;
  if (!page || typeof page.render !== "function") { container.replaceChildren(infoCard("This page is not available yet", "It is still being built. Try another page for now.")); return; }
  if (page.roles && !page.roles.includes(state.me.role)) { container.replaceChildren(infoCard("You do not have access to this page.")); return; }
  if (page.title) { titleEl.textContent = page.title; document.title = `${page.title} · SalesAssist`; }
  container.replaceChildren();
  state.page = page;
  try { await page.render(container, ctx); }
  catch (e) {
    console.error(e);
    if (token !== state.token) return;
    container.replaceChildren(ui.errorCard(e, () => route()));
  }
  if (token === state.token && !main.contains(document.activeElement)) main.focus({ preventScroll: true });
}

/* ---------- navigation ---------- */
function closeMore() {
  const nav = $("nav");
  nav.classList.remove("open");
  const b = nav.querySelector(".nav-more");
  if (b) b.setAttribute("aria-expanded", "false");
}
function buildNav() {
  const nav = $("nav");
  const items = ROUTES.filter((r) => r.roles.includes(state.me.role));
  const mainItems = items.length > MOBILE_PRIMARY + 1 ? items.slice(0, MOBILE_PRIMARY) : items;
  const extra = items.slice(mainItems.length);
  const link = (r) => {
    const a = h("a", { href: `#/${r.name}`, class: "nav-link", "data-route": r.name }, h("span", { text: r.label }));
    a.append(h("span", { class: "count", "data-count": r.name, hidden: true }));
    return a;
  };
  const mainBox = h("div", { class: "nav-main" }, mainItems.map(link));
  const nodes = [mainBox];
  if (extra.length) {
    const more = h("button", { type: "button", class: "nav-link nav-more", "aria-expanded": "false", "aria-controls": "nav-extra" }, h("span", { text: "More" }));
    more.addEventListener("click", (e) => {
      e.stopPropagation();
      const open = nav.classList.toggle("open");
      more.setAttribute("aria-expanded", String(open));
    });
    mainBox.append(more);
    nodes.push(h("div", { class: "nav-extra", id: "nav-extra" }, extra.map(link)));
  }
  nav.replaceChildren(...nodes);
  nav.dataset.extra = extra.map((r) => r.name).join(",");
}
function markNav(name) {
  const nav = $("nav");
  let inExtra = false;
  for (const a of nav.querySelectorAll("a[data-route]")) {
    const on = a.dataset.route === name;
    if (on) { a.setAttribute("aria-current", "page"); if (a.closest(".nav-extra")) inExtra = true; } else a.removeAttribute("aria-current");
  }
  const more = nav.querySelector(".nav-more");
  if (more) { if (inExtra) more.setAttribute("aria-current", "true"); else more.removeAttribute("aria-current"); }
}
function setBadge(routeName, count) {
  state.badges[routeName] = count;
  for (const c of document.querySelectorAll(`[data-count="${routeName}"]`)) {
    c.hidden = !count; c.textContent = count ? String(count) : "";
    c.setAttribute("aria-label", count ? `${count} open` : "");
  }
}
async function refreshRequestBadge() {
  if (!state.me) return;
  try {
    const d = await api("/requests?status=open&limit=100");
    const list = Array.isArray(d) ? d : (d && d.requests) || [];
    setBadge("requests", list.filter((r) => !r.status || r.status === "open").length);
  } catch { /* the badge is optional */ }
}

/* ---------- ctx ---------- */
const ctx = {
  api, el, fmt, toast, navigate, setQuery, every, setBadge, ui, h, svg,
  confirm: confirmDialog, openDialog,
  route: parseHash,
  get me() { return state.me; },
  get storeName() { return state.storeName; },
};

/* ---------- sign-in ---------- */
function showSignIn(message, kind = "info") {
  teardown();
  state.token++;
  state.me = null;
  $("app").hidden = true;
  $("signin").hidden = false;
  document.title = "Sign in · SalesAssist";
  const alert = $("signin-alert");
  if (message) { alert.textContent = message; alert.hidden = false; alert.className = `alert ${kind}`; } else alert.hidden = true;
  renderSignInBody();
}
function sessionEnded() {
  if (!state.me) return;
  showSignIn("Your session ended, please sign in again.");
}
let gsiPromise = null;
function loadGsi() {
  if (window.google && window.google.accounts) return Promise.resolve();
  if (!gsiPromise) gsiPromise = new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = "https://accounts.google.com/gsi/client"; s.async = true; s.defer = true;
    s.onload = resolve; s.onerror = () => { gsiPromise = null; reject(new Error("load")); };
    document.head.append(s);
  });
  return gsiPromise;
}
async function renderSignInBody() {
  const body = $("signin-body");
  body.replaceChildren(ui.loading("Checking sign-in"));
  let cfg;
  try { cfg = await api("/config", { noAuth: true }); }
  catch (e) {
    body.replaceChildren(h("p", { class: "muted", text: e.message }), ui.button("Try again", { kind: "primary", onClick: renderSignInBody }));
    return;
  }
  state.config = cfg || {};
  if (cfg && (cfg.store_name || (cfg.store && cfg.store.name))) state.storeName = cfg.store_name || cfg.store.name;
  const parts = [];
  if (cfg.google_client_id) {
    const slot = h("div", { class: "gsi-slot" });
    parts.push(slot);
    loadGsi().then(() => {
      window.google.accounts.id.initialize({ client_id: cfg.google_client_id, callback: (r) => doLogin({ credential: r.credential }), auto_select: false });
      window.google.accounts.id.renderButton(slot, { theme: "outline", size: "large", text: "signin_with", shape: "rectangular", width: 280 });
    }).catch(() => {
      slot.replaceChildren(h("p", { class: "muted", text: "Could not load Google sign-in. Check the connection and try again." }), ui.button("Try again", { onClick: renderSignInBody }));
    });
  } else {
    parts.push(h("p", { class: "alert info", text: "Google sign-in is not set up yet." }));
  }
  if (cfg.dev_login) {
    parts.push(h("div", { class: "dev-login" }, ui.button("Continue as the local dev user", { kind: "secondary", onClick: () => doLogin({ dev: true }) })));
  }
  body.replaceChildren(...parts);
}
async function doLogin(payload) {
  const alert = $("signin-alert");
  alert.hidden = true;
  try {
    let me;
    if (payload.dev) {
      try { me = await api("/me", { noAuth: true }); }
      catch { me = await api("/login", { method: "POST", body: { dev: true }, noAuth: true }); }
    } else me = await api("/login", { method: "POST", body: payload, noAuth: true });
    enterApp(me);
  } catch (e) {
    let msg = e.message;
    if (e.status === 403 && e.data && e.data.detail === "not_authorised") {
      const mail = e.data.email ? `${e.data.email} is` : "This account is";
      msg = `${mail} not on the team yet. Ask a manager to add the account, then sign in again.`;
    } else if (e.status === 401) msg = "Sign-in failed. Please try again.";
    alert.textContent = msg; alert.className = "alert error"; alert.hidden = false;
  }
}

/* ---------- app start ---------- */
async function enterApp(me) {
  state.me = me;
  $("signin").hidden = true;
  $("app").hidden = false;
  $("who-name").textContent = me.name || me.email;
  const role = $("who-role");
  role.textContent = me.role === "manager" ? "Manager" : "Rep";
  role.className = `badge role ${me.role}`;
  $("store-name").textContent = state.storeName || "Demo Store 12";
  buildNav();
  setupSwitcher(me).catch((e) => console.error(e));
  if (me.role === "manager") {
    api("/settings").then((s) => { const n = s && s.store && s.store.name; if (n) { state.storeName = n; $("store-name").textContent = n; } }).catch(() => {});
  }
  refreshRequestBadge();
  if (!state.started) {
    state.started = true;
    window.addEventListener("hashchange", route);
    setInterval(() => { if (!document.hidden && state.me && parseHash().name !== "requests") refreshRequestBadge(); }, 20000);
    document.addEventListener("click", (e) => { if (!e.target.closest("#nav")) closeMore(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMore(); });
    $("signout").addEventListener("click", signOut);
    window.addEventListener("unhandledrejection", (e) => {
      const err = e.reason;
      if (err && err.name === "AbortError") return;
      if (err && err.status === 401) return;
      console.error(err);
    });
  }
  route();
}
async function setupSwitcher(me) {
  const wrap = $("switch-wrap"), sel = $("switch"), banner = $("acting-banner");
  async function switchTo(email) {
    try {
      await api("/switch", { method: "POST", body: { email } });
      const fresh = await api("/me");
      location.hash = "#/requests";
      enterApp(fresh);
    } catch (e) {
      toast(e.message || "Could not switch", "error");
    }
  }
  banner.replaceChildren();
  banner.hidden = !me.acting_as;
  if (me.acting_as) {
    banner.append(document.createTextNode(`Testing as ${me.name} (${me.role}). You see exactly what this person sees.`));
    const back = document.createElement("button");
    back.type = "button"; back.textContent = "Switch back to my account";
    back.addEventListener("click", () => switchTo(""));
    banner.append(back);
  }
  wrap.hidden = !me.can_switch;
  if (!me.can_switch) return;
  const data = await api("/switch-users");
  sel.replaceChildren();
  const mine = document.createElement("option");
  mine.value = ""; mine.textContent = `${data.admin.name} (you, ${data.admin.role})`;
  sel.append(mine);
  for (const p of data.people) {
    const o = document.createElement("option");
    o.value = p.email; o.textContent = `${p.name}, ${p.role}${p.demo ? " (test)" : ""}`;
    sel.append(o);
  }
  sel.value = me.acting_as ? me.email : "";
  sel.onchange = () => switchTo(sel.value);
}
async function signOut() {
  try { await api("/logout", { method: "POST", noAuth: true }); } catch { /* ignore */ }
  try { if (window.google && window.google.accounts) window.google.accounts.id.disableAutoSelect(); } catch { /* ignore */ }
  history.replaceState(null, "", location.pathname + location.search);
  showSignIn("You have signed out.");
}
(async function start() {
  try {
    const me = await api("/me", { noAuth: true });
    try { const cfg = await api("/config", { noAuth: true }); state.config = cfg; if (cfg && (cfg.store_name || (cfg.store && cfg.store.name))) state.storeName = cfg.store_name || cfg.store.name; } catch { /* optional */ }
    enterApp(me);
  } catch (e) {
    if (e.status === 401 || e.status === 403 || e.status === 0 || e.status >= 400) showSignIn(e.status === 0 ? e.message : "");
    else showSignIn("");
  }
})();
