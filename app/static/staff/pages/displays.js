// Displays page: floor plan, list, display editor and floor map editor.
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

const SVGNS = "http://www.w3.org/2000/svg";
function s(tag, attrs, ...kids) {
  const n = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null && v !== false) n.setAttribute(k, String(v));
  for (const kid of kids.flat(Infinity)) if (kid != null && kid !== false) n.append(kid);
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

const DIRS = { N: "north (up)", E: "east (right)", S: "south (down)", W: "west (left)" };
const ARROW_ANGLE = { S: 0, W: 90, N: 180, E: 270 };
const FACE_VEC = { N: [0, -1], E: [1, 0], S: [0, 1], W: [-1, 0] };
const HUES = [210, 150, 30, 280, 350, 180];
const CELL = 40;
const PAD = 26;

const clone = (o) => JSON.parse(JSON.stringify(o));

let current = null;

export default {
  title: "Displays",
  roles: ["rep", "manager"],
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
  const canEdit = ctx.me && ctx.me.role === "manager";
  const cleanups = [];
  let displays = [];
  let map = { width: 1, height: 1, walls: [], zones: [] };
  let draftMap = null; // set while the floor map editor is open
  let mapDirty = false;
  let showRetired = false;
  let filter = "";
  let zoom = 1;
  let wallMode = false;
  let wallStart = null;
  let sel = null; // { mode: "new"|"edit"|"view", id, retired, draft, dirty, checked }
  let drag = null;
  let searchTimer = null;
  let destroyed = false;

  const root = h("div", { class: "pg pg-displays" });
  const intro = h("p", { class: "pg-intro", text: canEdit
    ? "The floor plan shows every display. Select one to see or change it. Drag a display, or click an empty cell, to move it. Every change is checked before it is saved."
    : "The floor plan shows every display and what is on it. Select a display to see its details." });
  const loadMsg = h("div", { "aria-live": "polite" });
  const toolbar = h("div", { class: "pg-toolbar" });
  const planCard = h("div", { class: "pg-card" });
  const planHost = h("div");
  const panel = h("aside", { class: "pg-card pg-panel", "aria-label": "Display details" });
  const mapHost = h("div");
  const listCard = h("div", { class: "pg-card" });
  root.append(intro, loadMsg, toolbar, h("div", { class: "pg-split" }, planCard, panel), mapHost, listCard);
  container.append(root);
  planCard.append(planHost);

  // ---------- data ----------
  async function load() {
    loadMsg.replaceChildren();
    try {
      const res = await ctx.api("/displays?include_retired=true");
      displays = Array.isArray(res) ? res : res.displays || [];
      let m = res && !Array.isArray(res) ? res.map : null;
      if (!m) {
        const r2 = await ctx.api("/map");
        m = r2 && r2.map ? r2.map : r2;
      }
      map = normaliseMap(m);
      if (destroyed) return;
      if (sel && sel.id && sel.mode !== "new" && !sel.dirty) {
        const d = displays.find((x) => String(x.id) === String(sel.id));
        if (d) sel = makeSel(d);
      }
    } catch (e) {
      loadMsg.replaceChildren(errorBox(e));
    }
    drawAll();
  }

  function normaliseMap(m) {
    m = m || {};
    return { width: Number(m.width) || 1, height: Number(m.height) || 1, walls: (m.walls || []).map((w) => [[...w[0]], [...w[1]]]), zones: (m.zones || []).map((z) => ({ ...z })) };
  }

  const activeMap = () => draftMap || map;
  const nameOf = (d) => d.name || `Display ${d.id}`;
  const productOf = (d) => d.product || d.product_name || (d.sku ? d.sku : "");
  const statusKey = (d) => (d.status === "retired" ? "retired" : d.sku ? "active" : "empty");
  const statusLabel = (d) => (d.status === "retired" ? "Retired" : d.sku ? "Active" : "Active, no product");

  function nextId() {
    const used = new Set(displays.map((d) => String(d.id)));
    let max = 0;
    for (const id of used) { const n = parseInt(id, 10); if (n > max && n < 1000) max = n; }
    let n = max + 1;
    if (n > 999) { n = 1; while (used.has(String(n))) n++; }
    return String(n);
  }

  function zoneAt(x, y) {
    const z = activeMap().zones.find((z) => x >= z.x1 && x <= z.x2 && y >= z.y1 && y <= z.y2);
    return z ? z.name : "";
  }

  function firstFreeCell() {
    const taken = new Set(displays.filter((d) => d.status !== "retired").map((d) => d.cell.join(",")));
    const m = activeMap();
    for (let y = 0; y < m.height; y++) for (let x = 0; x < m.width; x++) if (!taken.has(`${x},${y}`)) return [x, y];
    return [0, 0];
  }

  function draftFrom(d) {
    return { id: String(d.id), name: d.name || "", sku: d.sku || null, productName: productOf(d) && d.sku ? (d.product || d.sku) : "", cell: [...d.cell], facing: d.facing || "S", zone: d.zone || "", zoneTouched: true };
  }

  function makeSel(d) {
    const retired = d.status === "retired";
    return { mode: canEdit && !retired ? "edit" : "view", id: String(d.id), retired, draft: draftFrom(d), dirty: false, checked: null, error: null };
  }

  async function okToLeave() {
    if (sel && sel.dirty) return ctx.confirm("You have unsaved changes to this display. Discard them?");
    return true;
  }

  async function openDisplay(d, focus = true) {
    if (!(await okToLeave())) return;
    sel = makeSel(d);
    drawAll();
    if (focus) {
      const head = panel.querySelector("h2");
      if (head) head.focus({ preventScroll: true });
      if (window.matchMedia("(max-width: 999px)").matches) panel.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  }

  async function startNew(cell) {
    if (!canEdit) return;
    if (!(await okToLeave())) return;
    const c = cell || firstFreeCell();
    sel = { mode: "new", id: null, retired: false, dirty: true, checked: null, error: null,
      draft: { id: nextId(), name: "", sku: null, productName: "", cell: c, facing: "S", zone: zoneAt(c[0], c[1]), zoneTouched: false } };
    drawAll();
    const head = panel.querySelector("h2");
    if (head) head.focus({ preventScroll: true });
    if (window.matchMedia("(max-width: 999px)").matches) panel.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  function closePanel() {
    sel = null;
    drawAll();
  }

  function setDraftCell(c, runCheck) {
    if (!sel || !sel.draft) return;
    sel.draft.cell = c;
    if (!sel.draft.zoneTouched) sel.draft.zone = zoneAt(c[0], c[1]) || sel.draft.zone;
    sel.dirty = true;
    sel.checked = null;
    sel.error = null;
    drawAll();
    if (runCheck) doCheck();
  }

  // ---------- drawing ----------
  function drawAll() {
    if (destroyed) return;
    drawToolbar();
    drawPlan();
    drawPanel();
    drawMapEditor();
    drawList();
  }

  function drawToolbar() {
    fill(toolbar,
      h("div", { class: "pg-field" }, h("label", { for: "pg-d-filter", text: "Filter displays" }),
        h("input", { id: "pg-d-filter", type: "search", value: filter, placeholder: "Number, name, product or zone", oninput: (e) => { filter = e.target.value; drawList(); drawPlan(); } })),
      h("label", { class: "pg-check" }, h("input", { type: "checkbox", checked: showRetired, onchange: (e) => { showRetired = e.target.checked; drawPlan(); drawList(); } }), "Show retired"),
      h("span", { class: "pg-spacer" }),
      h("div", { class: "pg-row", role: "group", "aria-label": "Zoom the plan" },
        h("button", { type: "button", class: "small", "aria-label": "Zoom out", disabled: zoom <= 1, onclick: () => { zoom = Math.max(1, zoom - 0.5); drawPlan(); }, text: "Zoom out" }),
        h("button", { type: "button", class: "small", "aria-label": "Zoom in", disabled: zoom >= 3, onclick: () => { zoom = Math.min(3, zoom + 0.5); drawPlan(); }, text: "Zoom in" })),
      canEdit ? h("button", { type: "button", onclick: () => toggleMapEditor(), text: draftMap ? "Close floor map editor" : "Edit floor map" }) : null,
      canEdit ? h("button", { type: "button", class: "primary", onclick: () => startNew(), text: "Add display" }) : null,
    );
  }

  function visibleDisplays() {
    return displays.filter((d) => (showRetired || d.status !== "retired"));
  }

  function matchesFilter(d) {
    const q = filter.trim().toLowerCase();
    if (!q) return true;
    return [d.id, d.name, d.product, d.sku, d.zone].some((v) => String(v || "").toLowerCase().includes(q));
  }

  function drawPlan() {
    const m = activeMap();
    const vbW = PAD + m.width * CELL + 8;
    const vbH = PAD + m.height * CELL + 8;
    const svg = s("svg", { class: "pg-plan", viewBox: `0 0 ${vbW} ${vbH}`, role: "group", "aria-label": `Floor plan, ${m.width} columns by ${m.height} rows` });
    svg.style.width = `${zoom * 100}%`;
    svg.style.minWidth = `${Math.round(vbW * 0.6 * zoom)}px`;
    const X = (x) => PAD + x * CELL;
    svg.append(s("rect", { class: "pl-floor", x: PAD, y: PAD, width: m.width * CELL, height: m.height * CELL }));
    for (let x = 0; x <= m.width; x++) svg.append(s("line", { class: "pl-grid", x1: X(x), y1: PAD, x2: X(x), y2: PAD + m.height * CELL }));
    for (let y = 0; y <= m.height; y++) svg.append(s("line", { class: "pl-grid", x1: PAD, y1: X(y), x2: PAD + m.width * CELL, y2: X(y) }));
    for (let x = 0; x < m.width; x++) svg.append(s("text", { class: "pl-axis", x: X(x) + CELL / 2, y: PAD - 8 }, String(x)));
    for (let y = 0; y < m.height; y++) svg.append(s("text", { class: "pl-axis", x: PAD - 12, y: X(y) + CELL / 2 + 4 }, String(y)));
    m.zones.forEach((z, i) => {
      const hue = HUES[i % HUES.length];
      svg.append(s("rect", { x: X(z.x1), y: X(z.y1), width: (z.x2 - z.x1 + 1) * CELL, height: (z.y2 - z.y1 + 1) * CELL, fill: `hsla(${hue},70%,50%,0.14)`, stroke: `hsla(${hue},70%,45%,0.5)`, "stroke-dasharray": "5 4" }));
      svg.append(s("text", { class: "pl-zone-name", x: X(z.x1) + 5, y: X(z.y1) + 14 }, z.name));
    });
    const pickable = canEdit && !wallMode;
    for (let y = 0; y < m.height; y++) for (let x = 0; x < m.width; x++) {
      const c = s("rect", { class: `pl-cell${pickable ? " pl-pick" : ""}`, x: X(x), y: X(y), width: CELL, height: CELL });
      if (pickable) c.addEventListener("click", () => onCellClick(x, y));
      svg.append(c);
    }
    m.walls.forEach((w) => svg.append(s("line", { class: "pl-wall", x1: X(w[0][0]), y1: X(w[0][1]), x2: X(w[1][0]), y2: X(w[1][1]) })));
    // ghost for an unsaved cell
    if (sel && sel.draft && sel.dirty) {
      svg.append(s("rect", { class: "pl-ghost", x: X(sel.draft.cell[0]) + 1, y: X(sel.draft.cell[1]) + 1, width: CELL - 2, height: CELL - 2, rx: 7 }));
    }
    for (const d of visibleDisplays()) {
      const faded = !matchesFilter(d);
      const g = displayShape(d, svg, X);
      if (faded) g.style.opacity = "0.25";
      svg.append(g);
    }
    if (wallMode && draftMap) {
      if (wallStart) svg.append(s("circle", { class: "pl-dot pl-on", cx: X(wallStart[0]), cy: X(wallStart[1]), r: 7 }));
      for (let y = 0; y <= m.height; y++) for (let x = 0; x <= m.width; x++) {
        const hit = s("circle", { class: "pl-dot-hit", cx: X(x), cy: X(y), r: 11, role: "presentation" });
        hit.addEventListener("click", () => onDotClick(x, y));
        svg.append(hit, s("circle", { class: "pl-dot", cx: X(x), cy: X(y), r: 3.5, "pointer-events": "none" }));
      }
    }
    planHost.replaceChildren(h("div", { class: "pg-plan-scroll", tabindex: "-1", id: "pg-plan-scroll" }, svg),
      h("div", { class: "pg-legend" },
        h("span", null, h("i", { style: "background: var(--pg-accent)" }), "Active"),
        h("span", null, h("i", { style: "background: var(--pg-warn)" }), "Active, no product"),
        h("span", null, h("i", { style: "background: var(--pg-muted); opacity: .4" }), "Retired"),
        h("span", { text: "The arrow shows the way the display faces." }),
        wallMode ? h("span", { text: "Wall mode: click one dot, then another dot in a straight line." }) : null));
    planHost._svg = svg;
  }

  function displayShape(d, svg, X) {
    const key = statusKey(d);
    const x0 = X(d.cell[0]);
    const y0 = X(d.cell[1]);
    const cx = x0 + CELL / 2;
    const cy = y0 + CELL / 2;
    const face = FACE_VEC[d.facing] ? d.facing : "S";
    const draggable = canEdit && d.status !== "retired" && !wallMode;
    const selected = sel && String(sel.id) === String(d.id);
    const label = `Display ${d.id}, ${nameOf(d)}${d.sku ? ", " + (d.product || d.sku) : ", no product"}, ${statusLabel(d).toLowerCase()}, column ${d.cell[0]}, row ${d.cell[1]}, facing ${DIRS[face]}`;
    const g = s("g", { class: `pl-disp pl-st-${key}${selected ? " pl-sel" : ""}${draggable ? " pl-drag" : ""}`, tabindex: "0", role: "button", "aria-label": label, "data-id": d.id });
    g.append(s("title", null, `${nameOf(d)}${d.sku ? ": " + (d.product || d.sku) : ""}`));
    g.append(s("rect", { class: "pl-box", x: x0 + 3, y: y0 + 3, width: CELL - 6, height: CELL - 6, rx: 6 }));
    const v = FACE_VEC[face];
    g.append(s("text", { class: "pl-num", x: cx - v[0] * 3, y: cy - v[1] * 3 }, String(d.id)));
    g.append(s("polygon", { class: "pl-arrow", points: `${cx - 6},${cy + 12} ${cx + 6},${cy + 12} ${cx},${cy + 19}`, transform: `rotate(${ARROW_ANGLE[face]} ${cx} ${cy})` }));

    let moved = false;
    let startX = 0;
    let startY = 0;
    let ghostTarget = null;
    g.addEventListener("pointerdown", (ev) => {
      if (ev.pointerType === "mouse" && ev.button !== 0) return;
      startX = ev.clientX; startY = ev.clientY; moved = false;
      if (draggable) { try { g.setPointerCapture(ev.pointerId); } catch (_) { /* ignore */ } drag = { id: d.id }; }
    });
    g.addEventListener("pointermove", (ev) => {
      if (!drag || drag.id !== d.id || !draggable) return;
      const dx = ev.clientX - startX;
      const dy = ev.clientY - startY;
      if (!moved && Math.hypot(dx, dy) < 6) return;
      moved = true;
      const rect = svg.getBoundingClientRect();
      const k = svg.viewBox.baseVal.width / rect.width;
      g.setAttribute("transform", `translate(${dx * k} ${dy * k})`);
      const cell = cellFromEvent(svg, ev);
      if (!ghostTarget) { ghostTarget = s("rect", { class: "pl-ghost", width: CELL - 2, height: CELL - 2, rx: 7 }); svg.insertBefore(ghostTarget, g); }
      if (cell) { ghostTarget.setAttribute("x", X(cell[0]) + 1); ghostTarget.setAttribute("y", X(cell[1]) + 1); ghostTarget.style.display = ""; }
      else ghostTarget.style.display = "none";
    });
    const finish = async (ev, cancelled) => {
      const wasDrag = drag && drag.id === d.id;
      drag = null;
      if (!wasDrag && !moved) { if (!cancelled) openDisplay(d); return; }
      if (!moved) { if (!cancelled) openDisplay(d); return; }
      const cell = cancelled ? null : cellFromEvent(svg, ev);
      if (!cell || (cell[0] === d.cell[0] && cell[1] === d.cell[1])) { drawPlan(); return; }
      if (sel && String(sel.id) !== String(d.id) && sel.dirty && !(await okToLeave())) { drawPlan(); return; }
      if (!sel || String(sel.id) !== String(d.id) || sel.mode !== "edit") sel = makeSel(d);
      setDraftCell(cell, true);
    };
    g.addEventListener("pointerup", (ev) => finish(ev, false));
    g.addEventListener("pointercancel", (ev) => finish(ev, true));
    g.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openDisplay(d); }
    });
    return g;
  }

  function cellFromEvent(svg, ev) {
    const ctm = svg.getScreenCTM();
    if (!ctm) return null;
    const pt = svg.createSVGPoint();
    pt.x = ev.clientX; pt.y = ev.clientY;
    const p = pt.matrixTransform(ctm.inverse());
    const x = Math.floor((p.x - PAD) / CELL);
    const y = Math.floor((p.y - PAD) / CELL);
    const m = activeMap();
    if (x < 0 || y < 0 || x >= m.width || y >= m.height) return null;
    return [x, y];
  }

  async function onCellClick(x, y) {
    if (!canEdit) return;
    if (sel && (sel.mode === "new" || sel.mode === "edit")) setDraftCell([x, y], sel.mode === "edit");
    else await startNew([x, y]);
  }

  // ---------- list ----------
  function drawList() {
    listCard.replaceChildren(h("h2", { text: "All displays" }));
    const rows = visibleDisplays().filter(matchesFilter).sort((a, b) => (parseInt(a.id, 10) || 0) - (parseInt(b.id, 10) || 0));
    if (!rows.length) {
      listCard.append(h("p", { class: "pg-empty", text: displays.length ? "No displays match the filter." : "There are no displays yet." }));
      return;
    }
    const table = h("table", { class: "pg-table pg-cards" },
      h("caption", { class: "pg-sr", text: "Displays" }),
      h("thead", null, h("tr", null, ["Number", "Name", "Product", "Zone", "Cell (column, row)", "Facing", "Status", "QR code", ""].map((t) => h("th", { scope: "col", text: t })))),
      h("tbody", null, rows.map((d) => {
        const qr = d.qr_url || `/qr/${d.id}.svg`;
        return h("tr", { class: `${d.status === "retired" ? "pg-faded" : ""}${sel && String(sel.id) === String(d.id) ? " pg-selected" : ""}` },
          h("td", { class: "pg-num", "data-label": "Number", text: String(d.id) }),
          h("td", { "data-label": "Name", text: nameOf(d) }),
          h("td", { class: "pg-wrap", "data-label": "Product", text: d.sku ? (d.product || d.sku) : "None" }),
          h("td", { "data-label": "Zone", text: d.zone || "None" }),
          h("td", { class: "pg-num", "data-label": "Cell", text: `${d.cell[0]}, ${d.cell[1]}` }),
          h("td", { "data-label": "Facing", text: (d.facing || "").toUpperCase() }),
          h("td", { "data-label": "Status" }, h("span", { class: `pg-chip ${d.status === "retired" ? "" : d.sku ? "ok" : "warn"}`, text: statusLabel(d) })),
          h("td", { "data-label": "QR code" }, h("div", { class: "pg-row" },
            h("a", { href: qr, target: "_blank", rel: "noopener", "aria-label": `QR code for display ${d.id} (opens in a new tab)` }, h("img", { class: "pg-qr", src: qr, alt: "", loading: "lazy", width: 40, height: 40 })),
            h("a", { href: `/d/${d.id}`, target: "_blank", rel: "noopener", text: `/d/${d.id}`, "aria-label": `Shopper page for display ${d.id} (opens in a new tab)` }))),
          h("td", null, h("button", { type: "button", class: "small", onclick: () => openDisplay(d), "aria-label": `${canEdit && d.status !== "retired" ? "Edit" : "View"} display ${d.id}`, text: canEdit && d.status !== "retired" ? "Edit" : "View" })));
      })));
    listCard.append(h("div", { class: "pg-scroll" }, table));
  }

  // ---------- side panel ----------
  function drawPanel() {
    panel.replaceChildren();
    if (!sel) {
      panel.append(h("h2", { text: "Display details", tabindex: "-1" }),
        h("p", { class: "pg-muted", text: "Select a display on the plan or in the list." }));
      if (canEdit) panel.append(h("p", { class: "pg-hint", text: "Tip: click an empty cell on the plan to add a display there." }),
        h("button", { type: "button", class: "primary", onclick: () => startNew(), text: "Add display" }));
      return;
    }
    const d = sel.draft;
    const isNew = sel.mode === "new";
    const editable = canEdit && !sel.retired;
    const m = activeMap();
    const ids = { id: uid("pg-d"), name: uid("pg-d"), prod: uid("pg-d"), face: uid("pg-d"), zone: uid("pg-d"), x: uid("pg-d"), y: uid("pg-d") };
    const resultBox = h("div", { "aria-live": "polite" });
    panel._result = resultBox;

    panel.append(h("div", { class: "pg-row", style: "justify-content: space-between" },
      h("h2", { tabindex: "-1", style: "margin:0", text: isNew ? "New display" : `Display ${sel.id}` }),
      h("button", { type: "button", class: "small", onclick: async () => { if (await okToLeave()) closePanel(); }, "aria-label": "Close details", text: "Close" })));
    if (sel.retired) panel.append(h("p", { class: "pg-msg", text: "This display is retired. Its QR page shows that it is not available." }));
    if (!editable && !sel.retired) panel.append(h("p", { class: "pg-hint", text: "Only managers can change displays." }));

    const stack = h("div", { class: "pg-stack" });
    // number
    stack.append(h("div", { class: "pg-field" }, h("label", { for: ids.id, text: "Display number" }),
      isNew ? h("input", { id: ids.id, value: d.id, inputmode: "numeric", maxlength: "3", autocomplete: "off", oninput: (e) => { d.id = e.target.value.trim(); sel.checked = null; } })
        : h("input", { id: ids.id, value: d.id, disabled: true }),
      isNew ? h("p", { class: "pg-hint", text: "One to three digits. The next free number is filled in." }) : null));
    stack.append(h("div", { class: "pg-field" }, h("label", { for: ids.name, text: "Name" }),
      h("input", { id: ids.name, value: d.name, disabled: !editable, autocomplete: "off", placeholder: "For example: Chromebook shelf", oninput: (e) => { d.name = e.target.value; sel.dirty = true; } })));
    stack.append(productField(d, ids.prod, editable));
    stack.append(h("div", { class: "pg-field" }, h("label", { for: ids.face, text: "Facing" }),
      h("select", { id: ids.face, disabled: !editable, value: d.facing, onchange: (e) => { d.facing = e.target.value; sel.dirty = true; sel.checked = null; drawPlan(); } },
        Object.entries(DIRS).map(([k, t]) => h("option", { value: k, text: `${k}: ${t}` }))),
      h("p", { class: "pg-hint", text: "The shopper stands on the side it faces. That side must be open." })));
    const zones = m.zones.map((z) => z.name);
    if (d.zone && !zones.includes(d.zone)) zones.push(d.zone);
    const zoneSel = h("select", { id: ids.zone, disabled: !editable, value: d.zone, onchange: (e) => { d.zone = e.target.value; d.zoneTouched = true; sel.dirty = true; } },
      h("option", { value: "", text: "No zone" }), zones.map((z) => h("option", { value: z, text: z })));
    panel._zoneSel = zoneSel;
    stack.append(h("div", { class: "pg-field" }, h("label", { for: ids.zone, text: "Zone" }), zoneSel));
    stack.append(h("fieldset", null,
      h("legend", { class: "pg-label", text: "Cell (counted from 0, top left)" }),
      h("div", { class: "pg-grid2" },
        h("div", { class: "pg-field" }, h("label", { for: ids.x, text: "Column" }),
          h("input", { id: ids.x, type: "number", min: "0", max: String(m.width - 1), step: "1", value: String(d.cell[0]), disabled: !editable, oninput: (e) => cellInput(0, e.target.value) })),
        h("div", { class: "pg-field" }, h("label", { for: ids.y, text: "Row" }),
          h("input", { id: ids.y, type: "number", min: "0", max: String(m.height - 1), step: "1", value: String(d.cell[1]), disabled: !editable, oninput: (e) => cellInput(1, e.target.value) }))),
      editable ? h("p", { class: "pg-hint", text: "You can also drag the display on the plan, or click an empty cell." }) : null));
    panel.append(stack, resultBox);
    if (sel.error) resultBox.append(sel.error);
    renderCheck(resultBox);

    if (editable) {
      panel.append(h("div", { class: "pg-row", style: "margin-top: 12px" },
        h("button", { type: "button", onclick: () => doCheck(), text: "Check placement" }),
        h("button", { type: "button", class: "primary", onclick: () => doSave(), text: isNew ? "Add display" : "Save changes" })));
    }
    if (!isNew && canEdit) {
      panel.append(h("div", { class: "pg-row", style: "margin-top: 8px" },
        sel.retired ? h("button", { type: "button", onclick: () => doRestore(), text: "Restore display" })
          : h("button", { type: "button", class: "danger", onclick: () => doRetire(), text: "Retire display" })));
    }
    if (!isNew) {
      const qr = (displays.find((x) => String(x.id) === String(sel.id)) || {}).qr_url || `/qr/${sel.id}.svg`;
      panel.append(h("div", { style: "margin-top: 14px" }, h("h3", { text: "QR code and shopper page" }),
        h("a", { href: qr, target: "_blank", rel: "noopener", "aria-label": "Open the QR code in a new tab" }, h("img", { class: "pg-qr-big", src: qr, alt: `QR code for display ${sel.id}` })),
        h("p", { class: "pg-hint" }, "Shopper page: ", h("a", { href: `/d/${sel.id}`, target: "_blank", rel: "noopener", text: `${location.origin}/d/${sel.id}` }))));
    }
  }

  function cellInput(axis, raw) {
    if (!sel) return;
    const n = Number(raw);
    if (raw === "" || !Number.isInteger(n) || n < 0) return;
    const c = [...sel.draft.cell];
    c[axis] = n;
    sel.draft.cell = c;
    if (!sel.draft.zoneTouched) { const z = zoneAt(c[0], c[1]); if (z) sel.draft.zone = z; }
    sel.dirty = true;
    sel.checked = null;
    drawPlan();
    if (panel._zoneSel && panel._zoneSel.value !== sel.draft.zone && [...panel._zoneSel.options].some((o) => o.value === sel.draft.zone)) panel._zoneSel.value = sel.draft.zone;
  }

  function renderCheck(box) {
    const c = sel && sel.checked;
    if (!c) return;
    if (c.ok) box.append(h("div", { class: "pg-msg ok", role: "status", text: "Placement is fine." }));
    else box.append(h("div", { class: "pg-msg bad", role: "alert" }, h("div", { text: "Fix these before saving:" }), h("ul", null, (c.problems || []).map((p) => h("li", { text: problemText(p) })))));
  }

  function productField(d, id, editable) {
    const wrap = h("div", { class: "pg-field" });
    wrap.append(h("label", { for: id, text: "Product" }));
    if (d.sku) {
      wrap.append(h("div", { class: "pg-chosen", id },
        h("div", null, h("div", { text: d.productName || d.sku }), h("small", { class: "pg-muted", text: d.sku })),
        editable ? h("button", { type: "button", class: "small", onclick: () => { d.sku = null; d.productName = ""; sel.dirty = true; sel.checked = null; drawPanel(); drawPlan(); }, text: "Remove" }) : null));
      return wrap;
    }
    if (!editable) { wrap.append(h("div", { class: "pg-muted", id, text: "No product" })); return wrap; }
    const list = h("ul", { class: "pg-results", hidden: true, "aria-label": "Matching products" });
    const status = h("p", { class: "pg-hint", "aria-live": "polite", text: "Type a name, brand or code to find a product." });
    const input = h("input", { id, type: "search", autocomplete: "off", placeholder: "Search products", oninput: (e) => {
      clearTimeout(searchTimer);
      const q = e.target.value.trim();
      if (!q) { list.hidden = true; status.textContent = "Type a name, brand or code to find a product."; return; }
      searchTimer = setTimeout(() => search(q), 250);
    } });
    async function search(q) {
      status.textContent = "Searching...";
      try {
        const res = await ctx.api(`/products?q=${encodeURIComponent(q)}&limit=8`);
        if (destroyed || !input.isConnected) return;
        const items = res.products || [];
        list.replaceChildren(...items.map((p) => h("li", null, h("button", { type: "button", onclick: () => {
          d.sku = p.sku; d.productName = p.name; sel.dirty = true; sel.checked = null; drawPanel(); drawPlan();
        } }, h("span", null, h("strong", { text: p.name }), h("br"), h("small", { class: "pg-muted", text: `${p.sku}${p.on_display ? ", already on display " + p.on_display : ""}` }))))));
        list.hidden = !items.length;
        status.textContent = items.length ? `${items.length} found.` : "No product matches.";
      } catch (e) { status.textContent = plainError(e); }
    }
    wrap.append(input, status, list);
    return wrap;
  }

  // ---------- actions ----------
  function payload() {
    const d = sel.draft;
    return { name: d.name.trim(), sku: d.sku || null, cell: d.cell, facing: d.facing, zone: d.zone || "" };
  }

  async function doCheck() {
    if (!sel || !canEdit) return false;
    const d = sel.draft;
    if (sel.mode === "new" && !/^\d{1,3}$/.test(d.id)) {
      sel.checked = { ok: false, problems: ["The display number must be one to three digits."] };
      drawPanel();
      return false;
    }
    sel.error = null;
    try {
      const res = await ctx.api("/displays/check", { method: "POST", body: { display_id: sel.mode === "new" ? null : sel.id, cell: d.cell, facing: d.facing, sku: d.sku || null } });
      sel.checked = { ok: !!res.ok, problems: res.problems || [] };
      if (sel.mode === "new" && displays.some((x) => String(x.id) === d.id)) {
        sel.checked = { ok: false, problems: [...sel.checked.problems, `Display number ${d.id} is already used.`] };
      }
    } catch (e) {
      sel.checked = null;
      sel.error = errorBox(e);
    }
    drawPanel();
    return !!(sel && sel.checked && sel.checked.ok);
  }

  async function doSave() {
    if (!sel || !canEdit) return;
    const ok = await doCheck();
    if (!ok) { panel.querySelector("[aria-live=polite]")?.scrollIntoView({ block: "nearest" }); return; }
    const isNew = sel.mode === "new";
    try {
      let saved;
      if (isNew) saved = await ctx.api("/displays", { method: "POST", body: { id: sel.draft.id, ...payload() } });
      else saved = await ctx.api(`/displays/${encodeURIComponent(sel.id)}`, { method: "PUT", body: payload() });
      ctx.toast(isNew ? `Display ${sel.draft.id} added.` : `Display ${sel.id} saved.`, "ok");
      const id = String((saved && (saved.display ? saved.display.id : saved.id)) || (isNew ? sel.draft.id : sel.id));
      sel = { mode: "edit", id, retired: false, draft: sel.draft, dirty: false, checked: null, error: null };
      await load();
    } catch (e) {
      sel.error = errorBox(e);
      drawPanel();
    }
  }

  async function doRetire() {
    if (!(await ctx.confirm(`Retire display ${sel.id}? Its QR page will show "not available". You can restore it later.`, { danger: true, confirmLabel: "Retire display" }))) return;
    try {
      await ctx.api(`/displays/${encodeURIComponent(sel.id)}`, { method: "DELETE" });
      ctx.toast(`Display ${sel.id} retired.`, "ok");
      sel.dirty = false;
      await load();
    } catch (e) { sel.error = errorBox(e); drawPanel(); }
  }

  async function doRestore() {
    try {
      await ctx.api(`/displays/${encodeURIComponent(sel.id)}/restore`, { method: "POST" });
      ctx.toast(`Display ${sel.id} restored.`, "ok");
      sel.retired = false;
      await load();
    } catch (e) { sel.error = errorBox(e); drawPanel(); }
  }

  // ---------- floor map editor ----------
  async function toggleMapEditor() {
    if (draftMap) {
      if (mapDirty && !(await ctx.confirm("Close the floor map editor and drop your unsaved map changes?"))) return;
      draftMap = null; mapDirty = false; wallMode = false; wallStart = null;
    } else {
      draftMap = clone(map); mapDirty = false;
    }
    drawAll();
    if (draftMap) mapHost.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  function onDotClick(x, y) {
    if (!draftMap) return;
    if (!wallStart) { wallStart = [x, y]; drawPlan(); announce(`Wall starts at dot ${x}, ${y}. Pick the end dot.`); return; }
    if (wallStart[0] === x && wallStart[1] === y) { wallStart = null; drawPlan(); return; }
    if (wallStart[0] !== x && wallStart[1] !== y) { setMapMsg("A wall must run straight across or straight down. Pick a dot in the same row or column."); return; }
    draftMap.walls.push([wallStart, [x, y]]);
    wallStart = null; mapDirty = true;
    setMapMsg("");
    drawPlan(); drawMapEditor();
  }

  let mapMsgNode = null;
  function setMapMsg(text, kind = "bad") {
    if (!mapMsgNode) return;
    mapMsgNode.replaceChildren();
    if (text) mapMsgNode.append(h("div", { class: `pg-msg ${kind}`, role: kind === "bad" ? "alert" : "status", text }));
  }
  function announce(text) { setMapMsg(text, ""); }

  function drawMapEditor() {
    mapHost.replaceChildren();
    mapMsgNode = null;
    if (!canEdit || !draftMap) return;
    const dm = draftMap;
    const card = h("section", { class: "pg-card pg-mapedit", "aria-label": "Floor map editor" });
    card.append(h("h2", { text: "Floor map" }),
      h("p", { class: "pg-hint", text: "Changes show on the plan right away but are only saved when you press Save map. The server refuses a map that would break a display." }));
    const msg = h("div", { "aria-live": "polite" });
    mapMsgNode = msg;

    const sizeIds = [uid("pg-m"), uid("pg-m")];
    card.append(h("h3", { text: "Size (cells)" }),
      h("div", { class: "pg-grid2", style: "max-width: 360px; margin-bottom: 12px" },
        h("div", { class: "pg-field" }, h("label", { for: sizeIds[0], text: "Width" }), h("input", { id: sizeIds[0], type: "number", min: "1", max: "60", value: String(dm.width), oninput: (e) => { const n = Number(e.target.value); if (Number.isInteger(n) && n >= 1 && n <= 60) { dm.width = n; mapDirty = true; drawPlan(); } } })),
        h("div", { class: "pg-field" }, h("label", { for: sizeIds[1], text: "Height" }), h("input", { id: sizeIds[1], type: "number", min: "1", max: "60", value: String(dm.height), oninput: (e) => { const n = Number(e.target.value); if (Number.isInteger(n) && n >= 1 && n <= 60) { dm.height = n; mapDirty = true; drawPlan(); } } }))));

    // walls
    card.append(h("h3", { text: `Walls (${dm.walls.length})` }),
      h("div", { class: "pg-row", style: "margin-bottom: 8px" },
        h("button", { type: "button", class: wallMode ? "primary" : "", "aria-pressed": String(wallMode), onclick: () => { wallMode = !wallMode; wallStart = null; drawAll(); }, text: wallMode ? "Stop drawing walls" : "Draw walls on the plan" }),
        h("span", { class: "pg-hint", text: "Walls run between grid dots. Dots are counted from 0 at the top left." })));
    const wl = h("div", { class: "pg-wall-list" });
    if (!dm.walls.length) wl.append(h("p", { class: "pg-muted", text: "No walls." }));
    dm.walls.forEach((w, i) => wl.append(h("div", { class: "pg-wallrow" },
      h("span", { text: `From dot ${w[0][0]}, ${w[0][1]} to dot ${w[1][0]}, ${w[1][1]}` }),
      h("button", { type: "button", class: "small danger", "aria-label": `Remove wall ${i + 1}`, onclick: () => { dm.walls.splice(i, 1); mapDirty = true; drawPlan(); drawMapEditor(); }, text: "Remove" }))));
    card.append(wl);
    const wf = { x1: uid("pg-w"), y1: uid("pg-w"), x2: uid("pg-w"), y2: uid("pg-w") };
    const num = (id, label) => h("div", { class: "pg-field" }, h("label", { for: id, text: label }), h("input", { id, type: "number", min: "0", step: "1", value: "0" }));
    card.append(h("form", { class: "pg-row", style: "align-items: end; margin-bottom: 12px", onsubmit: (e) => {
      e.preventDefault();
      const v = (id) => Number(card.querySelector("#" + id).value);
      const [x1, y1, x2, y2] = [v(wf.x1), v(wf.y1), v(wf.x2), v(wf.y2)];
      if (![x1, y1, x2, y2].every((n) => Number.isInteger(n) && n >= 0)) return setMapMsg("Use whole numbers, zero or more.");
      if (x1 > dm.width || x2 > dm.width || y1 > dm.height || y2 > dm.height) return setMapMsg("A wall dot is outside the floor.");
      if (x1 !== x2 && y1 !== y2) return setMapMsg("A wall must run straight across or straight down: keep the two columns or the two rows equal.");
      if (x1 === x2 && y1 === y2) return setMapMsg("The two dots are the same. Pick two different dots.");
      dm.walls.push([[x1, y1], [x2, y2]]); mapDirty = true; setMapMsg("");
      drawPlan(); drawMapEditor();
    } }, num(wf.x1, "From column"), num(wf.y1, "From row"), num(wf.x2, "To column"), num(wf.y2, "To row"), h("button", { type: "submit", text: "Add wall" })));

    // zones
    card.append(h("h3", { text: `Zones (${dm.zones.length})` }),
      h("p", { class: "pg-hint", text: "A zone is a named rectangle of cells. Give the top left cell and the bottom right cell." }));
    dm.zones.forEach((z, i) => {
      const nid = uid("pg-z");
      const f = (key, label) => { const id = uid("pg-z"); return h("div", { class: "pg-field" }, h("label", { for: id, text: label }), h("input", { id, type: "number", min: "0", step: "1", value: String(z[key]), oninput: (e) => { const n = Number(e.target.value); if (e.target.value !== "" && Number.isInteger(n) && n >= 0) { z[key] = n; mapDirty = true; drawPlan(); } } })); };
      card.append(h("div", { class: "pg-zonerow" },
        h("div", { class: "pg-field pg-zname" }, h("label", { for: nid, text: `Zone ${i + 1} name` }), h("input", { id: nid, value: z.name, autocomplete: "off", oninput: (e) => { z.name = e.target.value; mapDirty = true; drawPlan(); } })),
        f("x1", "Left"), f("y1", "Top"), f("x2", "Right"), f("y2", "Bottom"),
        h("button", { type: "button", class: "small danger", "aria-label": `Remove zone ${z.name || i + 1}`, onclick: () => { dm.zones.splice(i, 1); mapDirty = true; drawPlan(); drawMapEditor(); }, text: "Remove" })));
    });
    card.append(h("div", { class: "pg-row", style: "margin-bottom: 12px" }, h("button", { type: "button", onclick: () => { dm.zones.push({ name: `Zone ${dm.zones.length + 1}`, x1: 0, y1: 0, x2: Math.min(2, dm.width - 1), y2: Math.min(2, dm.height - 1) }); mapDirty = true; drawPlan(); drawMapEditor(); }, text: "Add zone" })));

    card.append(msg, h("div", { class: "pg-row" },
      h("button", { type: "button", class: "primary", onclick: () => saveMap(), text: "Save map" }),
      h("button", { type: "button", onclick: async () => { if (!mapDirty || await ctx.confirm("Drop your unsaved map changes?")) { draftMap = clone(map); mapDirty = false; wallStart = null; drawAll(); } }, text: "Undo all changes" }),
      mapDirty ? h("span", { class: "pg-chip warn", text: "Unsaved changes" }) : null));
    mapHost.append(card);
  }

  function mapProblems() {
    const dm = draftMap;
    const out = [];
    dm.walls.forEach((w, i) => {
      if (w.flat().some((n) => n < 0) || w[0][0] > dm.width || w[1][0] > dm.width || w[0][1] > dm.height || w[1][1] > dm.height) out.push(`Wall ${i + 1} is outside the floor.`);
    });
    dm.zones.forEach((z, i) => {
      if (!String(z.name).trim()) out.push(`Zone ${i + 1} needs a name.`);
      if (z.x1 > z.x2 || z.y1 > z.y2) out.push(`Zone ${i + 1}: left must not be bigger than right, and top must not be bigger than bottom.`);
      if (z.x2 >= dm.width || z.y2 >= dm.height) out.push(`Zone ${i + 1} reaches outside the floor.`);
    });
    const names = dm.zones.map((z) => String(z.name).trim().toLowerCase());
    if (new Set(names).size !== names.length) out.push("Two zones have the same name.");
    return out;
  }

  async function saveMap() {
    const probs = mapProblems();
    if (probs.length) {
      mapMsgNode.replaceChildren(h("div", { class: "pg-msg bad", role: "alert" }, h("div", { text: "Fix these first:" }), h("ul", null, probs.map((p) => h("li", { text: p })))));
      return;
    }
    const body = { width: draftMap.width, height: draftMap.height, walls: draftMap.walls, zones: draftMap.zones.map((z) => ({ ...z, name: String(z.name).trim() })) };
    try {
      await ctx.api("/map", { method: "PUT", body });
      ctx.toast("Floor map saved.", "ok");
      mapDirty = false;
      const keep = draftMap !== null;
      await load();
      if (keep) { draftMap = clone(map); drawAll(); }
    } catch (e) {
      mapMsgNode.replaceChildren(errorBox(e));
    }
  }

  const onUnload = (ev) => { if (mapDirty || (sel && sel.dirty && sel.mode !== "new")) { ev.preventDefault(); ev.returnValue = ""; } };
  window.addEventListener("beforeunload", onUnload);
  cleanups.push(() => window.removeEventListener("beforeunload", onUnload));

  return {
    async start() { await load(); },
    destroy() {
      destroyed = true;
      clearTimeout(searchTimer);
      cleanups.forEach((f) => f());
      root.remove();
    },
  };
}
