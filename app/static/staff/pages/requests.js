// Help requests: shoppers (or reps) ask for a person to come to a display.
const FILTERS = [
  { key: "open", label: "Open" },
  { key: "accepted", label: "Accepted" },
  { key: "resolved", label: "Resolved" },
  { key: "all", label: "All" },
];
const STATUS_BADGE = { open: ["Open", "warn"], accepted: ["Accepted", "info"], resolved: ["Resolved", "ok"], cancelled: ["Cancelled", ""] };

let cleanupFns = [];

export default {
  title: "Help requests",
  roles: ["rep", "manager"],
  async render(container, ctx) {
    const { h, ui } = ctx;
    const { fmt } = ctx;
    const isManager = ctx.me.role === "manager";
    let filter = ctx.route().query.get("status");
    if (!FILTERS.some((f) => f.key === filter)) filter = "open";
    let lastSig = "";
    let displays = [];
    let busy = new Set();
    let loadSeq = 0;

    const dispById = () => new Map(displays.map((d) => [String(d.id), d]));
    api_displays();
    async function api_displays() {
      try {
        const d = await ctx.api("/displays");
        displays = Array.isArray(d) ? d : (d && d.displays) || [];
        lastSig = ""; // redraw with product names
        if (listBox.isConnected && lastData) draw(lastData);
      } catch { /* product names are optional */ }
    }

    const norm = (r) => ({
      id: r.id,
      display: String(r.display_id ?? r.display ?? ""),
      reason: r.reason || "",
      brief: r.brief || "",
      status: r.status || "open",
      rep: r.rep_name || r.rep || "",
      notes: Array.isArray(r.notes) ? r.notes : [],
      created: r.created_at,
      accepted: r.accepted_at,
      resolved: r.resolved_at,
      minutes: r.created_at ? Math.max(0, Math.floor((Date.now() - fmt.toDate(r.created_at).getTime()) / 60000)) : (r.minutes_ago ?? 0),
    });

    /* ---- toolbar ---- */
    const filterBox = h("div", { class: "seg", role: "group", "aria-label": "Show requests" });
    const countEl = h("p", { class: "muted count-line", "aria-live": "polite" });
    function drawFilters() {
      filterBox.replaceChildren(...FILTERS.map((f) => h("button", {
        type: "button", class: "seg-btn", "aria-pressed": String(f.key === filter), onclick: () => setFilter(f.key),
      }, f.label)));
    }
    const newBtn = ui.button("New request", { kind: "primary", onClick: () => newRequestDialog() });
    const listBox = h("div", { class: "req-list" });
    const toolbar = h("div", { class: "toolbar" }, filterBox, h("div", { class: "grow" }), newBtn);
    container.append(toolbar, countEl, listBox);
    drawFilters();

    function setFilter(k) {
      filter = k;
      ctx.setQuery({ status: k === "open" ? "" : k });
      drawFilters();
      lastSig = "";
      listBox.replaceChildren(ui.loading());
      startPolling();
      load();
    }

    /* ---- data ---- */
    let lastData = null;
    async function load(manual) {
      const seq = ++loadSeq;
      try {
        const q = filter === "all" ? "" : `status=${filter}&`;
        const d = await ctx.api(`/requests?${q}limit=100`);
        if (seq !== loadSeq || !container.isConnected) return;
        const list = (Array.isArray(d) ? d : (d && d.requests) || []).map(norm);
        lastData = list;
        if (filter === "open" || filter === "all") ctx.setBadge("requests", list.filter((r) => r.status === "open").length);
        draw(list);
      } catch (e) {
        if (seq !== loadSeq || !container.isConnected) return;
        if (!lastData || manual) listBox.replaceChildren(ui.errorCard(e, () => load(true)));
        else { countEl.textContent = "Could not refresh. Trying again."; }
      }
    }

    function draw(list) {
      const sig = JSON.stringify(list) + "|" + [...busy].join(",") + "|" + displays.length;
      if (sig === lastSig) return;
      lastSig = sig;
      const label = FILTERS.find((f) => f.key === filter).label.toLowerCase();
      countEl.textContent = list.length === 0 ? "" : `${list.length} ${filter === "all" ? "" : label + " "}request${list.length === 1 ? "" : "s"}`.replace("  ", " ");
      if (!list.length) {
        listBox.replaceChildren(ui.empty(filter === "open" ? "No open requests" : "No requests here", filter === "open" ? "New requests from displays show up here by themselves." : "Try another filter."));
        return;
      }
      const dm = dispById();
      listBox.replaceChildren(...list.map((r) => card(r, dm)));
    }

    function card(r, dm) {
      const d = dm.get(r.display);
      const [badgeText, badgeKind] = STATUS_BADGE[r.status] || [r.status, ""];
      const when = r.minutes < 1 ? "just now" : r.minutes < 60 ? `${r.minutes} min ago` : r.created ? fmt.ago(r.created) : `${Math.floor(r.minutes / 60)} h ago`;
      const head = h("div", { class: "req-head" },
        h("div", {},
          h("h2", { class: "req-title" }, `Display ${r.display || "?"}`),
          d && d.product ? h("p", { class: "muted req-product" }, d.product + (d.zone ? ` (${d.zone})` : "")) : null),
        h("div", { class: "req-side" }, ui.badge(badgeText, badgeKind), h("span", { class: "muted tabular", title: r.created ? fmt.dateTime(r.created) : "" }, when)));
      const body = h("div", { class: "req-body" },
        h("p", { class: "req-reason" }, r.reason || "No reason given"),
        r.brief ? h("p", { class: "req-brief" }, r.brief) : null);
      const meta = [];
      if (r.status === "accepted" && r.rep) meta.push(h("p", { class: "muted" }, `${r.rep} is on the way`));
      if (r.status === "resolved") meta.push(h("p", { class: "muted" }, `Resolved${r.rep ? " by " + r.rep : ""}${r.resolved ? " at " + fmt.dateTime(r.resolved) : ""}`));
      const notes = r.notes.length ? h("ul", { class: "notes", "aria-label": "Notes" }, r.notes.map((n) =>
        h("li", {}, h("span", { class: "note-text" }, n.text), h("span", { class: "muted note-by" }, `${n.by || "Someone"}${n.at ? ", " + fmt.dateTime(n.at) : ""}`)))) : null;
      const isBusy = busy.has(r.id);
      const actions = h("div", { class: "btn-row req-actions" });
      if (r.status === "open") actions.append(ui.button("On my way", { kind: "primary", small: true, disabled: isBusy, onClick: () => act(r, "accept") }));
      if (r.status === "accepted") actions.append(ui.button("Resolve", { kind: "primary", small: true, disabled: isBusy, onClick: () => resolveDialog(r) }));
      if (r.status === "resolved" || r.status === "cancelled") actions.append(ui.button("Reopen", { small: true, disabled: isBusy, onClick: () => act(r, "reopen") }));
      if (r.status === "open") actions.append(ui.button("Resolve", { small: true, disabled: isBusy, onClick: () => resolveDialog(r) }));
      actions.append(ui.button("Add note", { small: true, kind: "ghost", disabled: isBusy, onClick: () => noteDialog(r) }));
      if (isManager) actions.append(ui.button("Delete", { small: true, kind: "ghost", disabled: isBusy, onClick: () => remove(r) }));
      return h("article", { class: `card req-card ${r.status}`, "aria-label": `Request from display ${r.display}` }, head, body, ...meta, notes, actions);
    }

    /* ---- actions ---- */
    async function run(r, fn, okMsg) {
      busy.add(r.id); lastSig = ""; if (lastData) draw(lastData);
      try { await fn(); if (okMsg) ctx.toast(okMsg, "ok"); }
      catch (e) { ctx.toast(e.message || "That did not work.", "error"); }
      finally { busy.delete(r.id); lastSig = ""; await load(); }
    }
    const act = (r, what) => run(r, () => ctx.api(`/requests/${encodeURIComponent(r.id)}/${what}`, { method: "POST", body: {} }),
      what === "accept" ? "You are on the way." : "Request reopened.");
    async function remove(r) {
      if (!(await ctx.confirm(`Delete the request from display ${r.display}? This cannot be undone.`, { title: "Delete request", confirmLabel: "Delete", danger: true }))) return;
      run(r, () => ctx.api(`/requests/${encodeURIComponent(r.id)}`, { method: "DELETE" }), "Request deleted.");
    }
    async function resolveDialog(r) {
      const note = h("textarea", { id: ui.nextId("note"), maxlength: 500, placeholder: "What was done? (optional)" });
      const content = h("div", {}, h("p", { class: "muted" }, `${r.reason || "Request"} at display ${r.display}`), ui.field("Resolution note", note));
      const res = await ctx.openDialog("Resolve request", content, [
        { label: "Cancel", kind: "secondary", value: false },
        { label: "Resolve", kind: "primary", value: true, onClick: async () => {
          await ctx.api(`/requests/${encodeURIComponent(r.id)}/resolve`, { method: "POST", body: { note: note.value.trim() } });
        } },
      ]);
      if (res === true) { ctx.toast("Request resolved.", "ok"); lastSig = ""; load(); }
    }
    async function noteDialog(r) {
      const text = h("textarea", { maxlength: 500, required: true });
      const res = await ctx.openDialog("Add a note", h("div", {}, ui.field("Note", text)), [
        { label: "Cancel", kind: "secondary", value: false },
        { label: "Save note", kind: "primary", value: true, onClick: async () => {
          if (!text.value.trim()) throw new Error("Write a note first.");
          await ctx.api(`/requests/${encodeURIComponent(r.id)}/notes`, { method: "POST", body: { text: text.value.trim() } });
        } },
      ]);
      if (res === true) { ctx.toast("Note added.", "ok"); lastSig = ""; load(); }
    }
    async function newRequestDialog() {
      if (!displays.length) { try { const d = await ctx.api("/displays"); displays = Array.isArray(d) ? d : (d && d.displays) || []; } catch { /* type it in */ } }
      let disp;
      if (displays.length) {
        disp = h("select", {}, h("option", { value: "" }, "Choose a display"),
          displays.map((d) => h("option", { value: d.id }, `Display ${d.id}${d.product ? ": " + d.product : ""}`)));
      } else disp = h("input", { type: "text", inputmode: "numeric", maxlength: 3, placeholder: "For example 34" });
      const reason = h("input", { type: "text", maxlength: 200, placeholder: "For example: wants to see the keyboard" });
      const brief = h("textarea", { maxlength: 1000, placeholder: "What does the shopper want? (optional)" });
      const content = h("div", {}, ui.field("Display", disp), ui.field("Reason", reason), ui.field("Brief", brief));
      const res = await ctx.openDialog("New request", content, [
        { label: "Cancel", kind: "secondary", value: false },
        { label: "Create request", kind: "primary", value: true, onClick: async () => {
          const problems = [];
          if (!String(disp.value).trim()) problems.push("Choose a display.");
          if (!reason.value.trim()) problems.push("Say why help is needed.");
          if (problems.length) { const e = new Error(problems[0]); e.problems = problems; throw e; }
          await ctx.api("/requests", { method: "POST", body: { display_id: String(disp.value).trim(), reason: reason.value.trim(), brief: brief.value.trim() } });
        } },
      ]);
      if (res === true) { ctx.toast("Request created.", "ok"); if (filter === "resolved" || filter === "accepted") setFilter("open"); else { lastSig = ""; load(); } }
    }

    /* ---- polling ---- */
    let stop = null;
    function startPolling() {
      if (stop) stop();
      stop = (filter === "open" || filter === "all") ? ctx.every(3000, () => load()) : null;
    }
    cleanupFns.push(() => { if (stop) stop(); });
    listBox.append(ui.loading());
    await load(true);
    startPolling();
  },
  destroy() {
    for (const f of cleanupFns.splice(0)) { try { f(); } catch { /* ignore */ } }
  },
};
