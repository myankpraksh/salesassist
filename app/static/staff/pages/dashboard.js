// Manager dashboard: tiles and inline SVG charts for a date range.
const OUTCOMES = [
  ["bought_or_reserved", "Bought or reserved", "c-ok"],
  ["will_think", "Will think about it", "c-info"],
  ["left_without_buying", "Left without buying", "c-warn"],
  ["handed_to_rep", "Handed to a rep", "c-purple"],
];

function niceStep(max) {
  const raw = Math.max(1, max) / 4;
  const pow = Math.pow(10, Math.floor(Math.log10(raw)));
  for (const m of [1, 2, 5, 10]) if (m * pow >= raw) return Math.max(1, m * pow);
  return pow * 10;
}

export default {
  title: "Dashboard",
  roles: ["manager"],
  async render(container, ctx) {
    const { h, ui, fmt } = ctx;
    const svg = ui.svg;
    const qs = ctx.route().query;
    let data = null, seq = 0, resizeObs = null;
    let displaysList = [];
    let lastUpdated = null;
    let summaryBusy = false;

    const bar = ui.rangeBar({
      initial: { range: qs.get("range") || "7d", from: qs.get("from") || "", to: qs.get("to") || "", display: qs.get("display") || "" },
      displays: [],
      onChange: (s) => { ctx.setQuery(s.range === "7d" && !s.display ? {} : { range: s.range, from: s.range === "custom" ? s.from : "", to: s.range === "custom" ? s.to : "", display: s.display }); summaryBox.replaceChildren(); load(true); },
    });
    const status = h("p", { class: "muted updated", "aria-live": "polite" });
    const sumBtn = ui.button("Summarise with Gemini", { kind: "primary", onClick: () => summarise() });
    bar.node.append(h("div", { class: "grow" }), h("div", { class: "field summary-field" }, h("span", { class: "label sr-only" }, "Summary"), sumBtn));
    const summaryBox = h("div", { "aria-live": "polite" });
    const body = h("div", { class: "dash-body" });
    container.append(bar.node, status, summaryBox, body);

    try {
      const d = await ctx.api("/displays");
      displaysList = Array.isArray(d) ? d : (d && d.displays) || [];
      bar.setDisplays(displaysList);
    } catch { /* the filter then only offers All displays */ }

    /* ---- load ---- */
    async function load(visible) {
      if (!bar.valid()) return;
      const mine = ++seq;
      if (visible || !data) body.replaceChildren(ui.loading("Loading numbers"));
      try {
        const d = await ctx.api(`/activity?${bar.params()}`);
        if (mine !== seq || !container.isConnected) return;
        data = d; lastUpdated = new Date();
        status.textContent = `Range ${fmt.shortDate(d.range.from)} to ${fmt.date(d.range.to)}${d.range.display ? ", display " + d.range.display : ""}. Updated ${fmt.time(lastUpdated)}${bar.includesToday() ? ". Refreshes every 30 seconds." : "."}`;
        draw();
      } catch (e) {
        if (mine !== seq || !container.isConnected) return;
        if (data && !visible) { status.textContent = `Could not refresh (${e.message}). Showing the last numbers from ${fmt.time(lastUpdated)}.`; return; }
        data = null; status.textContent = "";
        body.replaceChildren(ui.errorCard(e, () => load(true)));
      }
    }

    /* ---- drawing ---- */
    function tile(label, value, sub) {
      return h("div", { class: "tile" }, h("p", { class: "tile-value tabular" }, value), h("p", { class: "tile-label" }, label), sub ? h("p", { class: "tile-sub muted tabular" }, sub) : null);
    }
    function chartCard(title, note, ...kids) {
      return h("section", { class: "card chart-card" }, h("h2", {}, title), note ? h("p", { class: "muted small chart-note" }, note) : null, ...kids);
    }
    const chartHosts = []; // {host, render(width)}
    function width(host) { return Math.max(260, Math.floor(host.clientWidth || host.parentElement.clientWidth || 320)); }

    function barChart(items, { w, height = 200, labelEvery = 1, ariaLabel, valueWord = "visits" }) {
      const padL = 34, padR = 6, padT = 10, padB = 26;
      const iw = w - padL - padR, ih = height - padT - padB;
      const dataMax = Math.max(1, ...items.map((i) => i.value));
      const step = niceStep(dataMax);
      const max = Math.ceil(dataMax / step) * step;
      const root = svg("svg", { viewBox: `0 0 ${w} ${height}`, width: w, height, role: "img", "aria-label": ariaLabel, class: "chart" });
      const ticks = Array.from({ length: Math.round(max / step) + 1 }, (_, i) => i * step);
      for (const t of ticks) {
        const y = padT + ih - (t / max) * ih;
        root.append(svg("line", { x1: padL, x2: w - padR, y1: y, y2: y, class: "grid-line" }), svg("text", { x: padL - 6, y: y + 4, "text-anchor": "end", class: "axis-text", text: fmt.num(t) }));
      }
      const band = iw / items.length, bw = Math.max(1, Math.min(band * 0.72, 28));
      items.forEach((it, i) => {
        const x = padL + i * band + (band - bw) / 2;
        const bh = (it.value / max) * ih;
        const g = svg("g", { class: "bar-g" }, svg("title", { text: it.title || `${it.label}: ${it.value} ${valueWord}` }),
          svg("rect", { x: padL + i * band, y: padT, width: band, height: ih, class: "bar-hit" }),
          svg("rect", { x, y: padT + ih - bh, width: bw, height: Math.max(bh, it.value > 0 ? 1 : 0), rx: Math.min(3, bw / 2), class: "bar-fill" }));
        root.append(g);
        if (i % labelEvery === 0) root.append(svg("text", { x: padL + i * band + band / 2, y: height - 8, "text-anchor": "middle", class: "axis-text", text: it.label }));
      });
      return root;
    }
    function hbars(rows, emptyText, valueWord) {
      if (!rows.length) return h("p", { class: "muted" }, emptyText);
      const max = Math.max(...rows.map((r) => r.count), 1);
      return h("ul", { class: "hbars" }, rows.map((r) => h("li", {},
        h("span", { class: "hlabel" }, r.label),
        svg("svg", { class: "hbar", viewBox: "0 0 100 10", preserveAspectRatio: "none", role: "img", "aria-label": `${r.label}: ${r.count}` },
          svg("title", { text: `${r.label}: ${r.count} ${valueWord}` }),
          svg("rect", { x: 0, y: 0, width: 100, height: 10, class: "hbar-bg" }),
          svg("rect", { x: 0, y: 0, width: Math.max(1.5, (r.count / max) * 100), height: 10, class: "bar-fill" })),
        h("span", { class: "hcount tabular" }, String(r.count)))));
    }

    function draw() {
      chartHosts.length = 0;
      const d = data, t = d.totals || {};
      const o = t.orders;
      const tiles = [
        tile("Shoppers", fmt.num(t.shoppers), t.repeat_shoppers ? `${fmt.num(t.repeat_shoppers)} came back on another day` : "Different people"),
        tile("Visits", fmt.num(t.visits), "One visit = one shopper session"),
        tile("Conversations", fmt.num(t.conversations), "Voice connections"),
        tile("Reservations", fmt.num(t.reservations), "Stock held for a shopper"),
      ];
      if (o) tiles.push(tile("Checkouts started", fmt.num(o.started), `${fmt.num(o.paid)} paid`), tile("Value paid", fmt.rupees(o.value_paid_inr), `${fmt.num(o.paid)} paid checkout${o.paid === 1 ? "" : "s"}`));
      tiles.push(
        tile("Rep calls", fmt.num(t.rep_requests), t.rep_requests_waiting ? `${t.rep_requests_waiting} waiting now` : "None waiting"),
        tile("Average time per visit", fmt.duration(t.avg_visit_seconds), "Minutes and seconds"),
        tile("Total time", fmt.duration(t.total_seconds), "All visits together"),
        tile("Repeat shoppers", fmt.num(t.repeat_shoppers), "Seen on more than one day"),
        tile("AI cost (estimate)", fmt.rupees(t.estimated_ai_cost_inr), "Estimate, not a bill"));
      const kids = [h("div", { class: "tiles" }, tiles)];

      if (!t.visits && !(d.days || []).some((x) => x.visits)) {
        kids.push(ui.empty("No shopper visits in this range", "Try a longer range or all displays."));
        body.replaceChildren(...kids);
        return;
      }

      // visits per day
      const days = d.days || [];
      const dayHost = h("div", { class: "chart-host" });
      chartHosts.push({ host: dayHost, render: (w) => barChart(days.map((x) => ({
        label: fmt.shortDate(x.date), value: x.visits,
        title: `${fmt.date(x.date)}: ${x.visits} visit${x.visits === 1 ? "" : "s"}, ${x.conversations} conversation${x.conversations === 1 ? "" : "s"}, ${x.reservations} reservation${x.reservations === 1 ? "" : "s"}, ${x.rep_requests} rep call${x.rep_requests === 1 ? "" : "s"}`,
      })), { w, labelEvery: Math.max(1, Math.ceil(days.length / Math.max(2, Math.floor(w / 62)))), ariaLabel: `Visits per day, ${days.length} days` }) });
      // by hour
      const hours = d.hours || [];
      const hourHost = h("div", { class: "chart-host" });
      const hl = (i) => (i === 0 ? "12a" : i < 12 ? `${i}a` : i === 12 ? "12p" : `${i - 12}p`);
      const hlong = (i) => (i === 0 ? "12 am" : i < 12 ? `${i} am` : i === 12 ? "12 pm" : `${i - 12} pm`);
      chartHosts.push({ host: hourHost, render: (w) => barChart(hours.map((v, i) => ({ label: hl(i), value: v, title: `${hlong(i)} to ${hlong((i + 1) % 24)}: ${v} visit${v === 1 ? "" : "s"}` })),
        { w, labelEvery: w < 420 ? 3 : 2, ariaLabel: "Visits by hour of day" }) });

      kids.push(h("div", { class: "chart-grid" },
        chartCard("Visits per day", "Days in the store time zone (Asia/Kolkata).", dayHost),
        chartCard("Visits by hour", "Hour of day when the visit started.", hourHost)));

      // outcome split
      const oc = d.outcomes || {};
      const ototal = OUTCOMES.reduce((a, [k]) => a + (oc[k] || 0), 0);
      let ox = 0;
      const stack = svg("svg", { class: "stack", viewBox: "0 0 100 12", preserveAspectRatio: "none", role: "img", "aria-label": "Outcome split" });
      stack.append(svg("rect", { x: 0, y: 0, width: 100, height: 12, class: "hbar-bg" }));
      for (const [k, label, cls] of OUTCOMES) {
        const v = oc[k] || 0; if (!v) continue;
        const wv = (v / ototal) * 100;
        stack.append(svg("rect", { x: ox, y: 0, width: wv, height: 12, class: `seg-fill ${cls}` }, svg("title", { text: `${label}: ${v} (${Math.round(wv)}%)` })));
        ox += wv;
      }
      const legend = h("ul", { class: "legend" }, OUTCOMES.map(([k, label, cls]) => h("li", {},
        h("span", { class: `swatch ${cls}`, "aria-hidden": "true" }), h("span", { class: "lg-label" }, label),
        h("span", { class: "lg-val tabular" }, `${oc[k] || 0}${ototal ? ` (${Math.round(((oc[k] || 0) / ototal) * 100)}%)` : ""}`))));
      const outcomeCard = chartCard("Outcome split", "How visits ended, when the outcome was recorded.", ototal ? stack : h("p", { class: "muted" }, "No outcomes recorded in this range."), legend);

      // time per display
      const ds = d.displays || [];
      const maxSec = Math.max(1, ...ds.map((x) => x.seconds));
      const table = ds.length ? h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" }, h("caption", { class: "sr-only" }, "Time spent per display"),
        h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Display"), h("th", { scope: "col", class: "r" }, "Visits"), h("th", { scope: "col" }, "Total time"), h("th", { scope: "col", class: "r" }, "Average"), h("th", { scope: "col", class: "r" }, "Reserved"), h("th", { scope: "col", class: "r" }, "Rep calls"))),
        h("tbody", {}, ds.map((x) => h("tr", {},
          h("td", {}, h("strong", {}, `Display ${x.display}`), h("div", { class: "muted small" }, x.product || "")),
          h("td", { class: "r tabular" }, fmt.num(x.visits)),
          h("td", { class: "bar-cell" }, svg("svg", { class: "inline-bar", viewBox: "0 0 100 8", preserveAspectRatio: "none", "aria-hidden": "true" }, svg("rect", { x: 0, y: 0, width: 100, height: 8, class: "hbar-bg" }), svg("rect", { x: 0, y: 0, width: Math.max(1.5, (x.seconds / maxSec) * 100), height: 8, class: "bar-fill" })), h("span", { class: "tabular" }, fmt.duration(x.seconds))),
          h("td", { class: "r tabular" }, fmt.duration(x.avg_seconds)),
          h("td", { class: "r tabular" }, fmt.num(x.reservations)),
          h("td", { class: "r tabular" }, fmt.num(x.rep_requests))))))) : h("p", { class: "muted" }, "No display activity in this range.");
      kids.push(h("div", { class: "chart-grid three" },
        outcomeCard,
        chartCard("Top reasons shoppers did not buy", "As recorded at the end of the visit.", hbars((d.reasons || []).slice(0, 8).map((r) => ({ label: r.reason, count: r.count })), "No reasons recorded in this range.", "shoppers")),
        chartCard("What shoppers wanted", "Top requests.", hbars((d.wanted || []).map((r) => ({ label: r.wanted, count: r.count })), "Nothing recorded in this range.", "shoppers"))));
      kids.push(chartCard("Time per display", "Busiest first. The bar shows total time.", table));
      body.replaceChildren(...kids);
      renderCharts();
    }

    function renderCharts() {
      for (const c of chartHosts) { if (c.host.isConnected) c.host.replaceChildren(c.render(width(c.host))); }
    }
    let lastW = 0;
    resizeObs = new ResizeObserver(ui.debounce(() => { const w = container.clientWidth; if (Math.abs(w - lastW) > 8) { lastW = w; renderCharts(); } }, 150));
    resizeObs.observe(container);

    /* ---- summary ---- */
    async function summarise() {
      if (summaryBusy || !bar.valid()) return;
      summaryBusy = true; sumBtn.disabled = true; sumBtn.textContent = "Summarising...";
      summaryBox.replaceChildren(ui.loading("Asking Gemini"));
      try {
        const s = bar.state;
        const r = await ctx.api("/summary", { method: "POST", body: { range: s.range, from: s.range === "custom" ? s.from : "", to: s.range === "custom" ? s.to : "", display: s.display } });
        summaryBox.replaceChildren(h("section", { class: "card summary-card" }, h("h2", {}, "Summary from Gemini"), h("p", { class: "summary-text" }, (r && r.summary) || "No summary was returned."),
          h("p", { class: "muted small" }, "Written from the numbers on this page. Check anything important against the charts.")));
      } catch (e) { summaryBox.replaceChildren(ui.errorCard(e, summarise)); }
      finally { summaryBusy = false; sumBtn.disabled = false; sumBtn.textContent = "Summarise with Gemini"; }
    }

    /* ---- refresh every 30 s, only when the range includes today ---- */
    ctx.every(30000, () => { if (bar.includesToday()) load(false); });
    await load(true);
    this._obs = resizeObs;
  },
  destroy() { if (this._obs) { this._obs.disconnect(); this._obs = null; } },
};
