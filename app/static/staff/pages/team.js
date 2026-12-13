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


let current = null;

export default {
  title: "Team",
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

const ROLE_LABEL = { rep: "Rep", manager: "Manager" };

function build(container, ctx) {
  let people = [];
  let destroyed = false;
  const myEmail = String((ctx.me && ctx.me.email) || "").toLowerCase();

  const root = h("div", { class: "pg pg-team" });
  const intro = h("p", { class: "pg-intro", text: "Only people listed here can sign in to the staff app. Changes take effect on their next request." });
  const msgBox = h("div", { "aria-live": "polite" });
  const listCard = h("div", { class: "pg-card" });
  const addCard = h("div", { class: "pg-card" });
  const rolesCard = h("div", { class: "pg-card" });
  root.append(intro, msgBox, listCard, addCard, rolesCard);
  container.append(root);

  const show = (node) => msgBox.replaceChildren(...(node ? [node] : []));

  async function load() {
    try {
      const res = await ctx.api("/team");
      people = Array.isArray(res) ? res : res.people || [];
    } catch (e) { show(errorBox(e)); }
    if (destroyed) return;
    drawList();
  }

  async function save(p, patch, okText) {
    show(null);
    try {
      await ctx.api(`/team/${encodeURIComponent(p.email)}`, { method: "PUT", body: { role: p.role, name: p.name || "", active: p.active, ...patch } });
      ctx.toast(okText, "ok");
    } catch (e) { show(errorBox(e)); }
    await load();
  }

  async function setActive(p, on) {
    if (on) return save(p, { active: true }, `${p.name || p.email} can sign in again.`);
    if (!(await ctx.confirm(`Stop ${p.name || p.email} from signing in? You can turn access back on later.`, { danger: true, confirmLabel: "Turn off access" }))) { drawList(); return; }
    show(null);
    try {
      await ctx.api(`/team/${encodeURIComponent(p.email)}`, { method: "DELETE" });
      ctx.toast(`${p.name || p.email} can no longer sign in.`, "ok");
    } catch (e) { show(errorBox(e)); }
    await load();
  }

  function drawList() {
    listCard.replaceChildren(h("h2", { text: `People (${people.length})` }));
    if (!people.length) { listCard.append(h("p", { class: "pg-empty", text: "Nobody is listed yet. Add a person below." })); return; }
    const sorted = [...people].sort((a, b) => (b.active ? 1 : 0) - (a.active ? 1 : 0) || String(a.name || a.email).localeCompare(String(b.name || b.email)));
    listCard.append(h("div", { class: "pg-scroll" }, h("table", { class: "pg-table pg-cards" },
      h("caption", { class: "pg-sr", text: "Team members" }),
      h("thead", null, h("tr", null, ["Name", "Email", "Role", "Can sign in", "Last sign-in", "Added by"].map((t) => h("th", { scope: "col", text: t })))),
      h("tbody", null, sorted.map((p) => {
        const self = String(p.email).toLowerCase() === myEmail;
        const rid = uid("pg-t");
        const aid = uid("pg-t");
        const role = h("select", { id: rid, "aria-label": `Role for ${p.name || p.email}`, value: p.role, disabled: self, title: self ? "You cannot change your own role." : null,
          onchange: (e) => save(p, { role: e.target.value }, `${p.name || p.email} is now a ${ROLE_LABEL[e.target.value] || e.target.value}.`) },
          Object.entries(ROLE_LABEL).map(([v, t]) => h("option", { value: v, text: t })));
        const active = h("input", { id: aid, type: "checkbox", checked: !!p.active, disabled: self, "aria-label": `${p.name || p.email} can sign in`, title: self ? "You cannot turn off your own access." : null,
          onchange: (e) => setActive(p, e.target.checked) });
        return h("tr", { class: p.active ? "" : "pg-faded" },
          h("td", { text: (p.name || "(no name)") + (self ? " (you)" : "") }),
          h("td", { "data-label": "Email", text: p.email }),
          h("td", { "data-label": "Role" }, role),
          h("td", { "data-label": "Can sign in" }, h("label", { class: "pg-check", for: aid }, active, p.active ? "Yes" : "No")),
          h("td", { "data-label": "Last sign-in", text: p.last_login ? when(p.last_login) : "Never" }),
          h("td", { "data-label": "Added by", text: p.added_by || "" }));
      })))));
  }

  function drawAdd() {
    const ids = { e: uid("pg-t"), n: uid("pg-t"), r: uid("pg-t") };
    const email = h("input", { id: ids.e, type: "email", autocomplete: "off", placeholder: "name@company.com", required: true });
    const name = h("input", { id: ids.n, autocomplete: "off", placeholder: "Full name" });
    const role = h("select", { id: ids.r, value: "rep" }, Object.entries(ROLE_LABEL).map(([v, t]) => h("option", { value: v, text: t })));
    addCard.replaceChildren(h("h2", { text: "Add a person" }),
      h("p", { class: "pg-hint", style: "margin-bottom: 10px", text: "Use the email address they sign in to Google with." }),
      h("form", { class: "pg-addform", onsubmit: async (e) => {
        e.preventDefault();
        const em = email.value.trim().toLowerCase();
        if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(em)) { show(h("div", { class: "pg-msg bad", role: "alert", text: "Type a full email address, like name@company.com." })); email.focus(); return; }
        if (people.some((p) => String(p.email).toLowerCase() === em)) { show(h("div", { class: "pg-msg bad", role: "alert", text: "This person is already in the list. Change their role in the table above." })); return; }
        show(null);
        try {
          await ctx.api(`/team/${encodeURIComponent(em)}`, { method: "PUT", body: { role: role.value, name: name.value.trim(), active: true } });
          ctx.toast(`${em} added as ${ROLE_LABEL[role.value]}.`, "ok");
          email.value = ""; name.value = ""; role.value = "rep";
          await load();
        } catch (ex) { show(errorBox(ex)); }
      } },
        h("div", { class: "pg-field" }, h("label", { for: ids.e, text: "Email" }), email),
        h("div", { class: "pg-field" }, h("label", { for: ids.n, text: "Name" }), name),
        h("div", { class: "pg-field" }, h("label", { for: ids.r, text: "Role" }), role),
        h("button", { type: "submit", class: "primary", text: "Add person" })));
  }

  function drawRoles() {
    rolesCard.replaceChildren(h("h2", { text: "What each role can do" }),
      h("div", { class: "pg-roles" },
        h("div", null, h("h3", { text: "Rep" }), h("ul", null,
          ["See and accept help requests from shoppers", "Look up products, prices and stock", "Start orders and take payment at the counter", "See displays, the floor plan and the knowledge base", "Use the staff assistant"].map((t) => h("li", { text: t })))),
        h("div", null, h("h3", { text: "Manager" }), h("ul", null,
          ["Everything a rep can do", "Add, move and retire displays and edit the floor map", "Add and change knowledge documents", "Add people and change roles", "See reports, visits and the change history", "Use data tools and see settings"].map((t) => h("li", { text: t }))))),
      h("p", { class: "pg-hint", style: "margin-top: 10px", text: "You cannot change your own role or turn off your own access. Managers set up by the store owner cannot be changed here." }));
  }

  return {
    async start() { drawAdd(); drawRoles(); await load(); },
    destroy() { destroyed = true; root.remove(); },
  };
}
