const CSS_HREF = "/static/staff/pages.css";

function ensureCss() {
  const has = [...document.querySelectorAll('link[rel="stylesheet"]')].some((l) => (l.getAttribute("href") || "").includes("/static/staff/pages.css"));
  if (has) return Promise.resolve();
  return new Promise((resolve) => {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = CSS_HREF;
    link.addEventListener("load", resolve);
    link.addEventListener("error", resolve);
    document.head.append(link);
    setTimeout(resolve, 1500);
  });
}

function h(tag, props, ...kids) {
  const n = document.createElement(tag);
  let value;
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k === "value") value = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (k === "checked" || k === "disabled" || k === "selected") n[k] = v;
    else n.setAttribute(k, v === true ? "" : String(v));
  }
  for (const kid of kids.flat(Infinity)) if (kid != null && kid !== false) n.append(kid);
  if (value !== undefined) n.value = value;
  return n;
}

function fill(node, ...kids) {
  node.replaceChildren(...kids.flat(Infinity).filter((k) => k != null && k !== false));
}

let uidCounter = 0;
const uid = (p) => `${p}-${++uidCounter}`;

function problemText(p) {
  if (typeof p === "string") return p;
  return (p && (p.message || p.detail || p.msg)) || JSON.stringify(p);
}

function plainError(e) {
  if (e && e.status === 403) return e.message && e.message !== "forbidden" ? e.message : "You are not allowed to do that. Ask a manager.";
  if (e && e.status == null && /fetch|network/i.test(String(e.message))) return "Could not reach the server. Check the connection and try again.";
  return (e && e.message) || "Something went wrong. Try again.";
}

function errorBox(e) {
  const list = (e && e.problems) || [];
  const box = h("div", { class: "pg-msg bad", role: "alert" }, h("div", { text: plainError(e) }));
  if (list.length) box.append(h("ul", null, list.map((p) => h("li", { text: problemText(p) }))));
  return box;
}

function when(v) {
  if (!v) return "Never";
  const ms = typeof v === "number" ? (v < 1e11 ? v * 1000 : v) : Date.parse(v);
  if (!Number.isFinite(ms)) return String(v);
  return new Date(ms).toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit" });
}


const PAGE = 50;
const RANGES = [["today", "Today"], ["7d", "7 days"], ["30d", "30 days"], ["all", "All"], ["custom", "Custom"]];
const ENTITIES = [["", "Everything"], ["display", "Displays"], ["map", "Floor map"], ["knowledge", "Knowledge"], ["team", "Team"], ["request", "Help requests"], ["order", "Orders"], ["data", "Data tools"]];
const ENTITY_LABEL = { display: "Display", map: "Floor map", knowledge: "Knowledge", team: "Team", request: "Help request", order: "Order", data: "Data" };
const VIA_LABEL = { web: "Web", agent: "Assistant", system: "System" };
const ACTION_CLASS = { create: "ok", update: "info", delete: "bad", restore: "ok", login: "", other: "" };

const keyLabel = (k) => String(k).replace(/_/g, " ");

function leafText(v, key) {
  if (v === null || v === undefined || v === "") return "none";
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (typeof v === "number" && /(^|_)at$/.test(key || "") && v > 1e8) return when(v);
  if (Array.isArray(v)) {
    if (v.length === 2 && v.every((p) => Array.isArray(p) && p.length === 2 && p.every((n) => typeof n === "number"))) return `${v[0][0]},${v[0][1]} to ${v[1][0]},${v[1][1]}`;
    if (!v.length) return "none";
    if (v.every((x) => x === null || typeof x !== "object")) return v.map((x) => leafText(x)).join(", ");
    return v.map((x) => (Array.isArray(x) ? leafText(x, key) : x && typeof x === "object" ? Object.entries(x).map(([k, y]) => `${keyLabel(k)}: ${leafText(y, k)}`).join(", ") : leafText(x))).join("; ");
  }
  if (typeof v === "object") return Object.entries(v).map(([k, y]) => `${keyLabel(k)}: ${leafText(y, k)}`).join(", ");
  return String(v);
}

function flatten(v, prefix, out, key) {
  if (v && typeof v === "object" && !Array.isArray(v)) {
    const entries = Object.entries(v);
    if (!entries.length) out.set(prefix || "Value", "none");
    for (const [k, y] of entries) flatten(y, prefix ? `${prefix} ${keyLabel(k)}` : keyLabel(k), out, k);
  } else if (Array.isArray(v) && v.length && v.every((x) => x && typeof x === "object" && !Array.isArray(x))) {
    v.forEach((x, i) => flatten(x, `${prefix || "Item"} ${i + 1}`, out, key));
  } else out.set(prefix || "Value", leafText(v, key));
}

function diffTable(before, after) {
  const b = new Map();
  const a = new Map();
  if (before != null) flatten(before, "", b);
  if (after != null) flatten(after, "", a);
  const keys = [...new Set([...b.keys(), ...a.keys()])];
  if (!keys.length) return h("p", { class: "pg-muted", text: "No details were saved for this change." });
  return h("div", { class: "pg-scroll" }, h("table", { class: "pg-diff" },
    h("thead", null, h("tr", null, h("th", { scope: "col", text: "Field" }), h("th", { scope: "col", text: before == null ? "Before (nothing)" : "Before" }), h("th", { scope: "col", text: after == null ? "After (removed)" : "After" }))),
    h("tbody", null, keys.map((k) => {
      const bv = b.get(k);
      const av = a.get(k);
      const same = bv === av;
      return h("tr", { class: same ? "pg-same" : "pg-changed" }, h("td", { text: k }), h("td", { text: bv === undefined ? "-" : bv }), h("td", { text: av === undefined ? "-" : av }));
    }))));
}

let current = null;

export default {
  title: "Activity log",
  roles: ["manager"],
  async render(container, ctx) {
    await ensureCss();
    current = build(container, ctx);
    await current.start();
  },
  destroy() {
    if (current) current.destroy();
    current = null;
  },
};

function build(container, ctx) {
  let range = "7d";
  let from = "";
  let to = "";
  let entity = "";
  let actor = "";
  let entries = [];
  let total = 0;
  let loading = false;
  let destroyed = false;
  let timer = null;
  let seq = 0;
  const open = new Set();

  const root = h("div", { class: "pg pg-audit" });
  const intro = h("p", { class: "pg-intro", text: "Every change to displays, the floor map, knowledge and the team, newest first. Open a row to see what it was before and after." });
  const filters = h("div", { class: "pg-toolbar" });
  const msg = h("div", { "aria-live": "polite" });
  const card = h("div", { class: "pg-card" });
  const people = h("datalist", { id: "pg-a-people" });
  root.append(intro, filters, msg, card, people);
  container.append(root);

  function drawFilters() {
    fill(filters,
      h("div", { class: "pg-field" }, h("label", { for: "pg-a-range", text: "Range" }),
        h("select", { id: "pg-a-range", value: range, onchange: (e) => { range = e.target.value; drawFilters(); if (range !== "custom" || (from && to)) reload(); } }, RANGES.map(([v, t]) => h("option", { value: v, text: t })))),
      range === "custom" ? [
        h("div", { class: "pg-field" }, h("label", { for: "pg-a-from", text: "From" }), h("input", { id: "pg-a-from", type: "date", value: from, onchange: (e) => { from = e.target.value; if (from && to) reload(); } })),
        h("div", { class: "pg-field" }, h("label", { for: "pg-a-to", text: "To" }), h("input", { id: "pg-a-to", type: "date", value: to, onchange: (e) => { to = e.target.value; if (from && to) reload(); } })),
      ] : null,
      h("div", { class: "pg-field" }, h("label", { for: "pg-a-entity", text: "What changed" }),
        h("select", { id: "pg-a-entity", value: entity, onchange: (e) => { entity = e.target.value; reload(); } }, ENTITIES.map(([v, t]) => h("option", { value: v, text: t })))),
      h("div", { class: "pg-field", style: "flex: 1 1 200px; max-width: 320px" }, h("label", { for: "pg-a-actor", text: "Person (email)" }),
        h("input", { id: "pg-a-actor", type: "search", list: "pg-a-people", value: actor, autocomplete: "off", placeholder: "Anyone", oninput: (e) => { actor = e.target.value.trim(); clearTimeout(timer); timer = setTimeout(reload, 400); } })),
    );
  }

  async function loadPeople() {
    try {
      const res = await ctx.api("/team");
      const list = Array.isArray(res) ? res : res.people || [];
      people.replaceChildren(...list.map((p) => h("option", { value: p.email, label: p.name || p.email })));
    } catch (_) { /* the box still works by typing */ }
  }

  function query(offset) {
    const p = new URLSearchParams({ range, limit: String(PAGE), offset: String(offset) });
    if (range === "custom") { p.set("from", from); p.set("to", to); }
    if (entity) p.set("entity", entity);
    if (actor) p.set("actor", actor.toLowerCase());
    return `/audit?${p}`;
  }

  async function fetchPage(offset) {
    const my = ++seq;
    loading = true;
    draw();
    try {
      const res = await ctx.api(query(offset));
      if (destroyed || my !== seq) return;
      const got = res.entries || [];
      entries = offset ? entries.concat(got) : got;
      total = res.total != null ? res.total : entries.length;
      msg.replaceChildren();
    } catch (e) {
      if (destroyed || my !== seq) return;
      msg.replaceChildren(errorBox(e));
    }
    loading = false;
    draw();
  }

  function reload() { open.clear(); return fetchPage(0); }

  function draw() {
    card.replaceChildren(h("h2", { text: loading && !entries.length ? "Changes" : `Changes (showing ${entries.length} of ${total})` }));
    if (loading && !entries.length) { card.append(h("p", { class: "pg-empty", role: "status", text: "Loading..." })); return; }
    if (!entries.length) { card.append(h("p", { class: "pg-empty", text: "No changes in this range." })); return; }
    const rows = [];
    for (const en of entries) {
      const isOpen = open.has(en.id);
      const detailId = `pg-a-d-${en.id}`;
      const what = `${ENTITY_LABEL[en.entity] || en.entity}${en.entity_id && en.entity !== "map" ? " " + en.entity_id : ""}`;
      rows.push(h("tr", null,
        h("td", null, h("button", { type: "button", class: "small", "aria-expanded": String(isOpen), "aria-controls": detailId, "aria-label": `${isOpen ? "Hide" : "Show"} details: ${en.summary || what}`,
          onclick: () => { if (open.has(en.id)) open.delete(en.id); else open.add(en.id); draw(); document.getElementById(`pg-a-b-${en.id}`)?.focus(); }, id: `pg-a-b-${en.id}`, text: isOpen ? "Hide" : "Details" })),
        h("td", { class: "pg-num", style: "white-space: nowrap", "data-label": "Time", text: when(en.at) }),
        h("td", { "data-label": "Who" }, h("div", { text: en.actor_name || en.actor_email || "" }), en.actor_name && en.actor_email ? h("small", { class: "pg-muted", text: en.actor_email }) : null),
        h("td", { "data-label": "Via" }, h("span", { class: "pg-chip", text: VIA_LABEL[en.via] || en.via || "Web" })),
        h("td", { "data-label": "Action" }, h("span", { class: `pg-chip ${ACTION_CLASS[en.action] || ""}`, text: en.action || "" })),
        h("td", { "data-label": "What", text: what }),
        h("td", { class: "pg-wrap", "data-label": "Summary", text: en.summary || "" })));
      if (isOpen) rows.push(h("tr", { class: "pg-detail", id: detailId }, h("td", { colspan: "7" }, diffTable(en.before, en.after))));
    }
    card.append(h("div", { class: "pg-scroll" }, h("table", { class: "pg-table pg-cards" },
      h("caption", { class: "pg-sr", text: "Change history, newest first" }),
      h("thead", null, h("tr", null, ["", "Time", "Who", "Via", "Action", "What", "Summary"].map((t) => h("th", { scope: "col", text: t })))),
      h("tbody", null, rows))));
    if (entries.length < total) card.append(h("div", { class: "pg-more" }, h("button", { type: "button", disabled: loading, onclick: () => fetchPage(entries.length), text: loading ? "Loading..." : "Load more" })));
  }

  return {
    async start() { drawFilters(); loadPeople(); await reload(); },
    destroy() { destroyed = true; clearTimeout(timer); root.remove(); },
  };
}
