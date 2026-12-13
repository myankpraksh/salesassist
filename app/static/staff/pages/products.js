// Products: price, offers and stock (floor, backroom, warehouse, ready to promise now).
export default {
  title: "Products",
  roles: ["rep", "manager"],
  async render(container, ctx) {
    const { h, ui, fmt } = ctx;
    const qs = ctx.route().query;
    let q = qs.get("q") || "";
    let category = qs.get("category") || "";
    let categories = [];
    let displays = new Map();
    let seq = 0;

    const n = {
      floor: (p) => p.on_floor ?? p.on_shelf ?? 0,
      back: (p) => p.in_backroom ?? p.in_stockroom ?? 0,
      wh: (p) => p.in_warehouse ?? 0,
      ready: (p) => p.available_to_promise ?? p.available_now ?? 0,
      next: (p) => p.next_arrival || null,
    };
    const dispLabel = (id) => {
      if (id === null || id === undefined || id === "" || id === "null") return "";
      const d = displays.get(String(id && typeof id === "object" ? id.id : id));
      const idv = id && typeof id === "object" ? id.id : id;
      const zone = (id && typeof id === "object" && id.zone) || (d && d.zone);
      return `Display ${idv}${zone ? " (" + zone + ")" : ""}`;
    };

    const search = h("input", { type: "search", id: "pq", placeholder: "Name, brand or SKU", value: q, autocomplete: "off" });
    const chips = h("div", { class: "chips", role: "group", "aria-label": "Category" });
    const countEl = h("p", { class: "muted count-line", "aria-live": "polite" });
    const grid = h("div", { class: "product-grid" });
    container.append(
      h("div", { class: "toolbar" }, h("div", { class: "field grow-2" }, h("label", { class: "label", for: "pq" }, "Search products"), search)),
      chips, countEl, grid);

    function drawChips() {
      const all = [["", "All"], ...categories.map((c) => [c, c.length <= 3 ? c.toUpperCase() : (c.charAt(0).toUpperCase() + c.slice(1)).replace(/_/g, " ")])];
      chips.replaceChildren(...all.map(([v, l]) => h("button", { type: "button", class: "chip", "aria-pressed": String(v === category), onclick: () => { category = v; sync(); } }, l)));
    }
    function sync() { ctx.setQuery({ q, category }); drawChips(); load(); }
    search.addEventListener("input", ui.debounce(() => { q = search.value.trim(); sync(); }, 300));

    async function load() {
      const mine = ++seq;
      grid.replaceChildren(ui.loading());
      try {
        const p = new URLSearchParams({ limit: 500 });
        if (q) p.set("q", q);
        if (category) p.set("category", category);
        const d = await ctx.api(`/products?${p}`);
        if (mine !== seq || !container.isConnected) return;
        if (d && Array.isArray(d.categories) && d.categories.length && (d.categories.length >= categories.length || !category)) { categories = d.categories; drawChips(); }
        const ps = (d && d.products) || [];
        countEl.textContent = ps.length ? `${ps.length} product${ps.length === 1 ? "" : "s"}` : "";
        if (!ps.length) { grid.replaceChildren(ui.empty("No products found", "Try a different word or category.")); return; }
        grid.replaceChildren(...ps.map(card));
      } catch (e) {
        if (mine === seq && container.isConnected) grid.replaceChildren(ui.errorCard(e, load));
      }
    }

    function stat(label, value, cls) {
      return h("div", { class: "stat" + (cls ? " " + cls : "") }, h("dd", { class: "tabular" }, String(value)), h("dt", {}, label));
    }
    function stockBlock(p) {
      const ready = n.ready(p), nx = n.next(p);
      const block = h("div", { class: "stock" },
        h("dl", { class: "stats4" },
          stat("On the floor", n.floor(p)), stat("Backroom", n.back(p)), stat("Warehouse", n.wh(p)),
          stat("Ready to promise now", ready, ready > 0 ? "good" : "none")));
      if (ready < 1) block.append(h("p", { class: "out" }, ui.badge("Out of stock", "stop"), " ", nx ? `Next arrival ${fmt.date(nx.date)}, ${nx.qty} units.` : "No arrival is planned."));
      else if (nx) block.append(h("p", { class: "muted small" }, `Next arrival ${fmt.date(nx.date)}, ${nx.qty} units.`));
      return block;
    }
    function priceBlock(p) {
      const save = p.mrp_inr > p.price_inr ? Math.round((1 - p.price_inr / p.mrp_inr) * 100) : 0;
      return h("div", { class: "price-block" },
        h("span", { class: "price tabular" }, fmt.rupees(p.price_inr)),
        p.mrp_inr > p.price_inr ? h("span", { class: "mrp tabular" }, `MRP ${fmt.rupees(p.mrp_inr)}`) : null,
        save ? h("span", { class: "save" }, `${save}% off MRP`) : null,
        h("span", { class: "muted small" }, `Price includes ${p.gst_rate_pct ?? 18}% GST`));
    }
    function card(p) {
      const disp = dispLabel(p.on_display);
      return h("button", { type: "button", class: "card product-card", onclick: () => detail(p), "aria-label": `${p.name}, details` },
        h("div", { class: "pc-head" }, h("h2", { class: "pc-name" }, p.name), h("p", { class: "muted small" }, `${p.brand} · ${p.category} · ${p.sku}`)),
        priceBlock(p),
        h("p", { class: "where" }, disp ? `On ${disp.charAt(0).toLowerCase()}${disp.slice(1)}` : "Not on a display"),
        stockBlock(p));
    }

    async function detail(p0) {
      const box = h("div", { class: "pd" }, ui.loading());
      const dlg = ctx.openDialog(p0.name, box, [{ label: "Close", kind: "secondary" }], { wide: true });
      try {
        const d = await ctx.api(`/products/${encodeURIComponent(p0.sku)}`);
        const p = { ...p0, ...(d.product || d) };
        const stock = d.stock || d;
        const offers = d.offers || d;
        const disp = d.display || d.on_display || p0.on_display;
        const merged = { ...p, available_to_promise: stock.available_to_promise ?? p.available_to_promise, next_arrival: stock.next_arrival ?? p.next_arrival };
        box.replaceChildren(
          h("p", { class: "muted" }, `${p.brand} · ${p.category} · ${p.sku}`),
          priceBlock(p),
          section("Where it is displayed", disp ? h("p", {}, dispLabel(disp) + (disp.name && typeof disp === "object" && disp.name !== `Display ${disp.id}` ? `, ${disp.name}` : "")) : h("p", { class: "muted" }, "Not on a display right now.")),
          section("Stock", stockBlock({ ...merged, on_floor: locQty(stock, "sales_floor", n.floor(p)), in_backroom: locQty(stock, "backroom", n.back(p)), in_warehouse: locQty(stock, "warehouse", n.wh(p)) }),
            locationsTable(stock), stock.reserved ? h("p", { class: "muted small" }, `${stock.reserved} held for open checkouts (already taken off "ready to promise").`) : null,
            h("p", { class: "muted small" }, "Ready to promise = floor + backroom - held. The warehouse is not counted, but stock can be brought from there.")),
          section("Incoming purchase orders", inboundTable(stock.inbound || [])),
          section("Bank offers", offersList(offers.cards || [], offers.list_price_inr)),
          section("Specs", specsList(p.specs || d.specs, p)));
      } catch (e) {
        box.replaceChildren(ui.errorCard(e, () => { dlg.close(); detail(p0); }));
      }
    }
    function locQty(stock, type, fallback) {
      const l = (stock.locations || []).filter((x) => x.type === type);
      return l.length ? l.reduce((a, x) => a + (x.on_hand || 0), 0) : fallback;
    }
    function section(title, ...kids) { return h("section", { class: "pd-sec" }, h("h3", { class: "sub" }, title), ...kids); }
    function locationsTable(stock) {
      const ls = stock.locations || [];
      if (!ls.length) return null;
      return h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" }, h("caption", { class: "sr-only" }, "Stock by location"),
        h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Location"), h("th", { scope: "col" }, "Type"), h("th", { scope: "col", class: "r" }, "On hand"))),
        h("tbody", {}, ls.map((l) => h("tr", {}, h("td", {}, l.name || l.location), h("td", {}, (l.type || "").replace(/_/g, " ")), h("td", { class: "r tabular" }, String(l.on_hand)))))));
    }
    function inboundTable(list) {
      if (!list.length) return h("p", { class: "muted" }, "Nothing is on order.");
      return h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" }, h("caption", { class: "sr-only" }, "Incoming purchase orders"),
        h("thead", {}, h("tr", {}, ["Purchase order", "Supplier", "Status", "Expected", "Goes to"].map((t) => h("th", { scope: "col" }, t)), h("th", { scope: "col", class: "r" }, "Qty"))),
        h("tbody", {}, list.map((i) => h("tr", {}, h("td", {}, i.po_number), h("td", {}, i.supplier), h("td", {}, (i.status || "").replace(/_/g, " ")),
          h("td", { class: "nowrap" }, fmt.date(i.expected_date)), h("td", {}, i.destination), h("td", { class: "r tabular" }, String(i.qty)))))));
    }
    function offersList(cards, list) {
      if (!cards.length) return h("p", { class: "muted" }, "No bank offers apply right now.");
      return h("div", { class: "offers" }, cards.map((c) => h("div", { class: "offer" },
        h("div", { class: "offer-head" }, h("strong", {}, c.bank), h("span", { class: "tabular" }, `${fmt.rupees(c.effective_price_inr)} after ${fmt.rupees(c.discount_inr)} off`)),
        c.offer ? h("p", {}, c.offer) : null,
        (c.no_cost_emi || []).length ? h("p", { class: "muted small tabular" }, "No-cost EMI: " + c.no_cost_emi.map((e) => `${e.months} months, ${fmt.rupees(e.monthly_inr)} a month`).join("; ")) : null,
        c.terms ? h("p", { class: "muted small" }, c.terms) : null,
        c.valid_till ? h("p", { class: "muted small" }, `Valid until ${fmt.date(c.valid_till)}`) : null)));
    }
    function specsList(specs, p) {
      const rows = Object.entries(specs || {});
      if (p.ram_gb) rows.unshift(["RAM", `${p.ram_gb} GB`]);
      if (!rows.length) return h("p", { class: "muted" }, "No specs on file.");
      return h("dl", { class: "specs" }, rows.map(([k, v]) => [h("dt", {}, k), h("dd", {}, typeof v === "object" ? JSON.stringify(v) : String(v))]));
    }

    // display zones are optional
    try {
      const d = await ctx.api("/displays");
      const list = Array.isArray(d) ? d : (d && d.displays) || [];
      displays = new Map(list.map((x) => [String(x.id), x]));
    } catch { /* ignore */ }
    drawChips();
    await load();
  },
  destroy() {},
};
