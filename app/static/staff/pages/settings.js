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


function summarise(res) {
  const parts = [];
  if (res && typeof res === "object") {
    for (const [k, v] of Object.entries(res)) {
      if (["string", "number", "boolean"].includes(typeof v) && k !== "status") parts.push(`${k.replace(/_/g, " ")}: ${v}`);
      else if (v && typeof v === "object" && !Array.isArray(v)) {
        const inner = Object.entries(v).filter(([, x]) => typeof x !== "object").map(([a, x]) => `${a.replace(/_/g, " ")} ${x}`).join(", ");
        if (inner) parts.push(`${k.replace(/_/g, " ")}: ${inner}`);
      }
    }
  }
  return parts.join("; ");
}

const fmtN = (n) => (typeof n === "number" ? n.toLocaleString() : String(n ?? "0"));

let current = null;

export default {
  title: "Settings",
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
  let destroyed = false;
  const root = h("div", { class: "pg pg-settings" });
  const intro = h("p", { class: "pg-intro", text: "How this store is set up, and tools to clear demo data." });
  const msg = h("div", { "aria-live": "polite" });
  const info = h("div");
  const tools = h("div", { class: "pg-tools" });
  root.append(intro, msg, info, h("h2", { text: "Data tools" }), tools);
  container.append(root);

  async function load() {
    try {
      const st = await ctx.api("/settings");
      if (destroyed) return;
      msg.replaceChildren();
      drawInfo(st);
    } catch (e) { msg.replaceChildren(errorBox(e)); }
  }

  function drawInfo(st) {
    const store = st.store || {};
    const kn = st.knowledge || {};
    const counts = st.counts || {};
    const tile = (label, v) => h("div", { class: "pg-tile" }, h("strong", { text: fmtN(v) }), h("span", { class: "pg-muted", text: label }));
    info.replaceChildren(
      h("div", { class: "pg-card" }, h("h2", { text: "Store" }),
        h("dl", null, h("dt", { text: "Name" }), h("dd", { text: store.name || "" }), h("dt", { text: "Code" }), h("dd", { class: "pg-num", text: store.code || "" }), h("dt", { text: "Time zone" }), h("dd", { text: store.tz || "" })),
        h("p", { class: "pg-hint", text: "These are set when the app is deployed and cannot be changed here." })),
      h("div", { class: "pg-card" }, h("h2", { text: "Sign-in" }),
        h("div", { class: "pg-row" }, h("span", { text: "Google sign-in:" }), h("span", { class: `pg-chip ${st.google_signin_configured ? "ok" : "warn"}`, text: st.google_signin_configured ? "Yes, set up" : "No, not set up" })),
        st.google_signin_configured ? null : h("p", { class: "pg-hint", text: "Staff cannot sign in with Google until a Google client ID is set for the app." })),
      h("div", { class: "pg-card" }, h("h2", { text: "Knowledge index" }),
        h("div", { class: "pg-tiles" }, tile("Documents", kn.docs), tile("Indexed", kn.indexed), tile("Pending", kn.pending), tile("With errors", kn.error)),
        (kn.error || 0) > 0 ? h("p", { class: "pg-hint", text: "Open the Knowledge page and use Re-index all to try the failed ones again." }) : null),
      h("div", { class: "pg-card" }, h("h2", { text: "What is stored" }),
        h("div", { class: "pg-tiles" }, tile("Displays", counts.displays), tile("Products", counts.products), tile("Help requests", counts.requests), tile("Orders", counts.orders), tile("Visits", counts.visits))));
  }

  function purgeCard() {
    const ids = { a: uid("pg-s"), b: uid("pg-s"), d: uid("pg-s"), c: uid("pg-s") };
    const result = h("div", { "aria-live": "polite" });
    let mode = "before";
    const date = h("input", { id: ids.d, type: "date", "aria-label": "Delete visits before this date" });
    const confirmIn = h("input", { id: ids.c, autocomplete: "off", placeholder: "DELETE", "aria-describedby": `${ids.c}-h` });
    const btn = h("button", { type: "submit", class: "danger solid", disabled: true, text: "Delete visit history" });
    const update = () => { btn.disabled = confirmIn.value !== "DELETE" || (mode === "before" && !date.value); };
    confirmIn.addEventListener("input", update);
    date.addEventListener("input", update);
    const form = h("form", { onsubmit: async (e) => {
      e.preventDefault();
      if (btn.disabled) return;
      btn.disabled = true;
      try {
        const res = await ctx.api("/data/purge-visits", { method: "POST", body: { before: mode === "before" ? date.value : null, all: mode === "all" } });
        const sum = summarise(res);
        result.replaceChildren(h("div", { class: "pg-msg ok", role: "status", text: `Visit history deleted${sum ? ". " + sum : "."}` }));
        confirmIn.value = "";
        ctx.toast("Visit history deleted.", "ok");
        load();
      } catch (ex) { result.replaceChildren(errorBox(ex)); }
      update();
    } },
      h("h2", { text: "Delete visit history" }),
      h("div", { class: "pg-warnbox" }, h("p", { style: "margin: 0 0 4px" }, h("strong", { text: "This cannot be undone." })),
        h("p", { style: "margin: 0", text: "It deletes the records of shopper visits: which display they used and for how long. Reports and the dashboard will show less history. Displays, products, knowledge, the team, help requests and orders are kept." })),
      h("fieldset", { class: "pg-stack" }, h("legend", { class: "pg-label", text: "What to delete" }),
        h("label", { class: "pg-check" }, h("input", { type: "radio", name: ids.a, value: "before", checked: true, onchange: () => { mode = "before"; date.disabled = false; update(); } }), "Visits before a date"),
        h("div", { class: "pg-field", style: "max-width: 240px" }, h("label", { for: ids.d, class: "pg-sr", text: "Date" }), date),
        h("label", { class: "pg-check" }, h("input", { type: "radio", name: ids.a, value: "all", onchange: () => { mode = "all"; date.disabled = true; update(); } }), "All visit history")),
      h("div", { class: "pg-field", style: "max-width: 240px; margin: 10px 0" }, h("label", { for: ids.c, text: "Type DELETE to confirm" }), confirmIn),
      btn, result);
    return h("div", { class: "pg-card" }, form);
  }

  function resetCard() {
    const id = uid("pg-s");
    const result = h("div", { "aria-live": "polite" });
    const confirmIn = h("input", { id, autocomplete: "off", placeholder: "RESET" });
    const btn = h("button", { type: "submit", class: "danger solid", disabled: true, text: "Reset demo data" });
    confirmIn.addEventListener("input", () => { btn.disabled = confirmIn.value !== "RESET"; });
    const form = h("form", { onsubmit: async (e) => {
      e.preventDefault();
      if (confirmIn.value !== "RESET") return;
      btn.disabled = true;
      try {
        const res = await ctx.api("/data/reset-demo", { method: "POST", body: { confirm: "RESET" } });
        const sum = summarise(res);
        result.replaceChildren(h("div", { class: "pg-msg ok", role: "status", text: `Demo data was reset${sum ? ". " + sum : "."}` }));
        confirmIn.value = "";
        ctx.toast("Demo data was reset.", "ok");
        load();
      } catch (ex) { result.replaceChildren(errorBox(ex)); btn.disabled = confirmIn.value !== "RESET"; }
    } },
      h("h2", { text: "Reset demo data" }),
      h("div", { class: "pg-warnbox" }, h("p", { style: "margin: 0 0 4px" }, h("strong", { text: "This cannot be undone." })),
        h("p", { style: "margin: 0 0 4px", text: "It clears orders, help requests, visits, conversation events and stock holds, and puts stock back to the starting numbers." }),
        h("p", { style: "margin: 0", text: "It keeps displays, the floor map, knowledge documents and the team." })),
      h("div", { class: "pg-field", style: "max-width: 240px; margin: 10px 0" }, h("label", { for: id, text: "Type RESET to confirm" }), confirmIn),
      btn, result);
    return h("div", { class: "pg-card" }, form);
  }

  return {
    async start() { tools.append(purgeCard(), resetCard()); await load(); },
    destroy() { destroyed = true; root.remove(); },
  };
}
