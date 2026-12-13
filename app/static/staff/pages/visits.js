// Manager visits: one row per shopper session, with the displays visited and how it ended.
const OUTCOMES = {
  bought_or_reserved: ["Bought or reserved", "ok"],
  will_think: ["Will think about it", "info"],
  left_without_buying: ["Left without buying", "warn"],
  handed_to_rep: ["Handed to a rep", ""],
};
const PAGE = 50;

export default {
  title: "Visits",
  roles: ["manager"],
  async render(container, ctx) {
    const { h, ui, fmt } = ctx;
    const qs = ctx.route().query;
    let outcome = OUTCOMES[qs.get("outcome")] ? qs.get("outcome") : "";
    let visits = [], total = 0, seq = 0;

    const outSel = h("select", { id: "vout" }, h("option", { value: "" }, "All outcomes"), Object.entries(OUTCOMES).map(([k, [l]]) => h("option", { value: k }, l)));
    outSel.value = outcome;
    const bar = ui.rangeBar({
      initial: { range: qs.get("range") || "7d", from: qs.get("from") || "", to: qs.get("to") || "", display: qs.get("display") || "" },
      extras: [h("div", { class: "field" }, h("label", { class: "label", for: "vout" }, "Outcome"), outSel)],
      onChange: () => sync(),
    });
    outSel.addEventListener("change", () => { outcome = outSel.value; sync(); });
    function sync() {
      const s = bar.state;
      ctx.setQuery({ range: s.range === "7d" ? "" : s.range, from: s.range === "custom" ? s.from : "", to: s.range === "custom" ? s.to : "", display: s.display, outcome });
      load(true);
    }
    const countEl = h("p", { class: "muted count-line", "aria-live": "polite" });
    const tbody = h("tbody");
    const tableWrap = h("div", { class: "tbl-wrap visits-wrap" }, h("table", { class: "tbl visits-tbl" },
      h("caption", { class: "sr-only" }, "Shopper visits, newest first"),
      h("thead", {}, h("tr", {}, ["Time", "Shopper", "Displays visited", "Total time", "Outcome", "Wanted and reason", "Products viewed", "Flags"].map((t) => h("th", { scope: "col" }, t)))), tbody));
    const state = h("div", { class: "visits-state" });
    const more = h("div", { class: "more" });
    container.append(bar.node, countEl, state, tableWrap, more);
    tableWrap.hidden = true;

    try {
      const d = await ctx.api("/displays");
      bar.setDisplays(Array.isArray(d) ? d : (d && d.displays) || []);
    } catch { /* optional */ }

    async function load(reset) {
      if (!bar.valid()) return;
      const mine = ++seq;
      if (reset) { visits = []; tableWrap.hidden = true; state.replaceChildren(ui.loading("Loading visits")); more.replaceChildren(); countEl.textContent = ""; }
      try {
        const d = await ctx.api(`/visits?${bar.params({ outcome, limit: PAGE, offset: visits.length })}`);
        if (mine !== seq || !container.isConnected) return;
        total = (d && d.total) ?? 0;
        visits = visits.concat((d && d.visits) || []);
        draw();
      } catch (e) {
        if (mine !== seq || !container.isConnected) return;
        tableWrap.hidden = true; more.replaceChildren();
        state.replaceChildren(ui.errorCard(e, () => load(true)));
      }
    }

    function cell(label, ...kids) { return h("td", { "data-label": label }, ...kids); }
    function draw() {
      state.replaceChildren();
      if (!visits.length) { tableWrap.hidden = true; countEl.textContent = ""; more.replaceChildren(); state.append(ui.empty("No visits found", "Try a longer range, another display or all outcomes.")); return; }
      countEl.textContent = `Showing ${visits.length} of ${fmt.num(total)} visit${total === 1 ? "" : "s"}, newest first`;
      tableWrap.hidden = false;
      tbody.replaceChildren(...visits.flatMap((v, i) => rowPair(v, i)));
      more.replaceChildren(visits.length < total ? ui.button("Load more", { onClick: () => load(false) }) : "");
    }

    function rowPair(v, i) {
      const [ol, ok] = OUTCOMES[v.outcome] || ["No outcome recorded", ""];
      const detailId = `vd-${i}-${v.session_id}`;
      const toggle = h("button", { type: "button", class: "row-toggle", "aria-expanded": "false", "aria-controls": detailId, "aria-label": `Details for the visit at ${fmt.dateTime(v.started_at)}` }, "Details");
      const flags = h("span", { class: "flags" },
        v.reserved ? ui.badge("Checkout started", "ok") : null, v.rep_requested ? ui.badge("Rep asked", "info") : null, !v.reserved && !v.rep_requested ? h("span", { class: "muted" }, "None") : null);
      const disp = (v.displays || []).length
        ? h("ol", { class: "stints" }, v.displays.map((s) => h("li", { title: s.product || "" }, h("span", { class: "stint-d" }, `Display ${s.display}`), h("span", { class: "muted tabular" }, ` ${fmt.duration(s.seconds)}`))))
        : h("span", { class: "muted" }, "None");
      const tr = h("tr", { class: "v-row" },
        cell("Time", h("span", { class: "nowrap" }, fmt.dateTime(v.started_at)), h("div", {}, toggle)),
        cell("Shopper", h("code", {}, v.shopper || "-")),
        cell("Displays", disp),
        cell("Total time", h("span", { class: "tabular" }, fmt.duration(v.seconds))),
        cell("Outcome", ui.badge(ol, ok)),
        cell("Wanted", v.wanted ? h("div", {}, v.wanted) : h("span", { class: "muted" }, "Not said"), v.reason ? h("div", { class: "muted small" }, `Reason: ${v.reason}`) : null),
        cell("Products", (v.products_viewed || []).length ? h("span", { class: "skus" }, v.products_viewed.join(", ")) : h("span", { class: "muted" }, "None")),
        cell("Flags", flags));
      const tools = Object.entries(v.tools || {});
      const detail = h("tr", { class: "v-detail", id: detailId, hidden: true }, h("td", { colspan: 8 },
        h("dl", { class: "kv" },
          h("dt", {}, "Conversations"), h("dd", { class: "tabular" }, String(v.conversations ?? 0)),
          h("dt", {}, "Shopper turns"), h("dd", { class: "tabular" }, String(v.user_turns ?? 0)),
          h("dt", {}, "AI cost (estimate)"), h("dd", { class: "tabular" }, fmt.rupees(v.cost_inr)),
          h("dt", {}, "Last seen"), h("dd", {}, fmt.dateTime(v.last_seen_at)),
          h("dt", {}, "Session"), h("dd", {}, h("code", {}, v.session_id)),
          h("dt", {}, "Tools used"), h("dd", {}, tools.length ? tools.map(([k, c]) => h("span", { class: "tool-chip tabular" }, `${k.replace(/_/g, " ")} x${c}`)) : h("span", { class: "muted" }, "None")))));
      toggle.addEventListener("click", () => {
        const open = toggle.getAttribute("aria-expanded") === "true";
        toggle.setAttribute("aria-expanded", String(!open));
        toggle.textContent = open ? "Details" : "Hide details";
        detail.hidden = open;
        tr.classList.toggle("expanded", !open);
      });
      return [tr, detail];
    }

    await load(true);
  },
  destroy() {},
};
