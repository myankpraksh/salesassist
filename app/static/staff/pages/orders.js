// Orders: look up a checkout code, list orders, take payment at the counter, cancel, start a checkout for a shopper.
const STATUS = {
  pending_payment: ["Waiting for payment", "warn"],
  paid: ["Paid", "ok"],
  cancelled: ["Cancelled", ""],
  expired: ["Expired", ""],
};
const FILTERS = [
  ["", "All orders"], ["pending_payment", "Waiting for payment"], ["paid", "Paid"], ["cancelled", "Cancelled"], ["expired", "Expired"],
];
const METHODS = [["card", "Card"], ["upi", "UPI"], ["cash", "Cash"]];
const PAGE = 50;

export default {
  title: "Orders",
  roles: ["rep", "manager"],
  async render(container, ctx) {
    const { h, ui, fmt } = ctx;
    const query = ctx.route().query;
    let status = FILTERS.some((f) => f[0] === query.get("status")) ? query.get("status") : "";
    let q = query.get("q") || "";
    let orders = [], total = 0, seq = 0;

    const orderKey = (o) => o.order_id || o.checkout_code;
    const itemsText = (o) => {
      const ls = o.lines || [];
      if (!ls.length) return "No items";
      const first = `${ls[0].qty > 1 ? ls[0].qty + " x " : ""}${ls[0].name}`;
      return ls.length > 1 ? `${first} and ${ls.length - 1} more` : first;
    };
    const statusBadge = (s) => { const [t, k] = STATUS[s] || [s, ""]; return ui.badge(t, k); };

    /* ---- lookup ---- */
    const codeInput = h("input", { type: "text", id: "code", autocomplete: "off", autocapitalize: "characters", spellcheck: "false", placeholder: "SA-XXXX", maxlength: 12, class: "code-input" });
    const lookupMsg = h("p", { class: "lookup-msg", role: "status" });
    const lookup = h("form", { class: "card lookup", onsubmit: async (e) => {
      e.preventDefault();
      let code = codeInput.value.trim().toUpperCase().replace(/\s+/g, "");
      if (!code) { lookupMsg.textContent = "Type the code the shopper gives you."; lookupMsg.className = "lookup-msg bad"; return; }
      if (/^[A-Z0-9]{4}$/.test(code)) code = "SA-" + code;
      lookupMsg.textContent = ""; lookupMsg.className = "lookup-msg";
      try {
        const o = await ctx.api(`/orders/${encodeURIComponent(code)}`);
        codeInput.value = "";
        openDetail(o);
      } catch (err) {
        lookupMsg.className = "lookup-msg bad";
        lookupMsg.textContent = err.status === 404 ? `No order found for ${code}. Check the code with the shopper.` : err.message;
      }
    } },
      h("label", { class: "label", for: "code" }, "Checkout code"),
      h("div", { class: "lookup-row" }, codeInput, ui.button("Look up", { kind: "primary", type: "submit" })),
      lookupMsg);

    /* ---- filters ---- */
    const statusSel = h("select", { id: "ostatus" }, FILTERS.map(([v, l]) => h("option", { value: v, selected: v === status }, l)));
    statusSel.value = status;
    const search = h("input", { type: "search", id: "osearch", placeholder: "Code, order id or product", value: q, autocomplete: "off" });
    const reload = () => { ctx.setQuery({ status, q }); load(true); };
    statusSel.addEventListener("change", () => { status = statusSel.value; reload(); });
    search.addEventListener("input", ui.debounce(() => { q = search.value.trim(); reload(); }, 300));
    const toolbar = h("div", { class: "toolbar filters" },
      h("div", { class: "field grow-2" }, h("label", { class: "label", for: "osearch" }, "Search"), search),
      h("div", { class: "field" }, h("label", { class: "label", for: "ostatus" }, "Status"), statusSel),
      h("div", { class: "field" }, h("span", { class: "label sr-only" }, "Actions"), ui.button("New checkout", { kind: "primary", onClick: () => newCheckout() })));
    const list = h("ul", { class: "order-list" });
    const more = h("div", { class: "more" });
    const countEl = h("p", { class: "muted count-line", "aria-live": "polite" });
    container.append(lookup, toolbar, countEl, list, more);

    /* ---- list ---- */
    async function load(reset) {
      const mine = ++seq;
      if (reset) { orders = []; list.replaceChildren(h("li", {}, ui.loading())); more.replaceChildren(); }
      try {
        const p = new URLSearchParams({ limit: PAGE, offset: orders.length });
        if (status) p.set("status", status);
        if (q) p.set("q", q);
        const d = await ctx.api(`/orders?${p}`);
        if (mine !== seq || !container.isConnected) return;
        const got = Array.isArray(d) ? d : (d && d.orders) || [];
        total = Array.isArray(d) ? got.length : (d && d.total) ?? got.length;
        orders = orders.concat(got);
        draw();
      } catch (e) {
        if (mine !== seq || !container.isConnected) return;
        list.replaceChildren(h("li", {}, ui.errorCard(e, () => load(true))));
        more.replaceChildren();
      }
    }
    function draw() {
      countEl.textContent = orders.length ? `Showing ${orders.length} of ${total}` : "";
      if (!orders.length) { list.replaceChildren(h("li", {}, ui.empty("No orders found", q || status ? "Try a different search or status." : "Checkouts started at displays or by reps show up here."))); more.replaceChildren(); return; }
      list.replaceChildren(...orders.map((o) => h("li", {},
        h("button", { type: "button", class: "order-row", onclick: () => openDetail(o), "aria-label": `Order ${o.checkout_code}, ${(STATUS[o.status] || [o.status])[0]}, ${fmt.rupees(o.total_inr)}` },
          h("span", { class: "order-code" }, o.checkout_code || o.order_id),
          h("span", { class: "order-status" }, statusBadge(o.status)),
          h("span", { class: "order-items" }, itemsText(o)),
          h("span", { class: "order-meta muted" }, `${fmt.dateTime(o.created_at)}${o.display_id ? " · Display " + o.display_id : ""}${o.channel === "rep" ? " · Started by a rep" : ""}`),
          h("span", { class: "order-total tabular" }, fmt.rupees(o.total_inr))))));
      more.replaceChildren(orders.length < total ? ui.button("Load more", { onClick: () => load(false) }) : "");
    }

    /* ---- detail ---- */
    function openDetail(o0) {
      let o = o0;
      let timer = 0;
      const pending = o.status === "pending_payment";
      const hold = h("p", { class: "hold", role: "timer" });
      function tick() {
        const left = Math.floor(fmt.toDate(o.expires_at).getTime() / 1000 - Date.now() / 1000);
        if (left <= 0) { hold.textContent = "The stock hold has expired. Check stock before taking payment."; hold.className = "hold bad"; }
        else { hold.textContent = `Stock is held for ${fmt.duration(left)} more (until ${fmt.time(o.expires_at)}).`; hold.className = "hold"; }
      }
      const content = h("div", { class: "order-detail" });
      content.append(
        h("div", { class: "od-top" },
          h("div", {}, h("p", { class: "od-code" }, o.checkout_code), h("p", { class: "muted" }, `${o.order_id || ""}`)),
          statusBadge(o.status)),
        h("p", { class: "muted" }, `Created ${fmt.dateTime(o.created_at)}${o.display_id ? " at display " + o.display_id : ""}${o.channel === "rep" ? ", started by a rep" : o.channel === "voice" ? ", by a shopper using voice" : ""}${o.customer && o.customer.name ? ". Customer: " + o.customer.name : ""}`));
      if (pending && o.expires_at) { content.append(hold); tick(); timer = setInterval(tick, 1000); }
      // lines
      const rows = (o.lines || []).map((l) => h("tr", {},
        h("td", {}, l.name, l.mrp_inr > l.unit_price_inr ? h("div", { class: "muted small" }, `MRP ${fmt.rupees(l.mrp_inr)}`) : null),
        h("td", { class: "r tabular" }, String(l.qty)),
        h("td", { class: "r tabular" }, fmt.rupees(l.unit_price_inr)),
        h("td", { class: "r tabular" }, fmt.rupees(l.line_total_inr))));
      content.append(h("div", { class: "tbl-wrap" }, h("table", { class: "tbl" },
        h("caption", { class: "sr-only" }, "Items"),
        h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Item"), h("th", { scope: "col", class: "r" }, "Qty"), h("th", { scope: "col", class: "r" }, "Price"), h("th", { scope: "col", class: "r" }, "Total"))),
        h("tbody", {}, rows))));
      const sum = h("dl", { class: "sum" });
      const line = (k, v, cls) => sum.append(h("dt", { class: cls || "" }, k), h("dd", { class: "tabular " + (cls || "") }, v));
      line("Subtotal", fmt.rupees(o.subtotal_inr));
      for (const d of o.discounts || []) line(d.title || `${d.bank} discount`, "- " + fmt.rupees(d.amount_inr));
      if ((o.discounts || []).length === 0) line("Bank offer", o.payment && o.payment.bank ? "Not applied" : "None");
      line("Total to pay", fmt.rupees(o.total_inr), "total");
      content.append(sum);
      if (o.gst) {
        const g = o.gst;
        content.append(h("details", { class: "gst" }, h("summary", {}, "GST breakdown (already included in the total)"),
          h("dl", { class: "sum" },
            h("dt", {}, "Taxable value"), h("dd", { class: "tabular" }, fmt.rupees(g.taxable_value_inr)),
            h("dt", {}, `CGST (${g.rate_pct / 2}%)`), h("dd", { class: "tabular" }, fmt.rupees(g.cgst_inr)),
            h("dt", {}, `SGST (${g.rate_pct / 2}%)`), h("dd", { class: "tabular" }, fmt.rupees(g.sgst_inr)),
            h("dt", {}, `Total GST (${g.rate_pct}%)`), h("dd", { class: "tabular" }, fmt.rupees(g.total_gst_inr)))));
      }
      if ((o.emi || []).length) content.append(h("p", { class: "muted" }, "EMI options: " + o.emi.map((e) => `${e.months} months at ${fmt.rupees(e.monthly_inr)} a month${e.no_cost ? " (no cost)" : ""}${e.bank ? " with " + e.bank : ""}`).join("; ")));
      const pay = [];
      if (o.payment && o.payment.bank) pay.push(`Bank: ${o.payment.bank}${o.payment.instrument ? " " + o.payment.instrument.replace(/_/g, " ") : ""}`);
      if (o.paid) pay.push(`Paid by ${String(o.paid.method).toUpperCase()} on ${fmt.dateTime(o.paid.at)}${o.paid.ref ? ", reference " + o.paid.ref : ""}`);
      if (o.cancelled) pay.push(`Cancelled on ${fmt.dateTime(o.cancelled.at)}${o.cancelled.reason ? ": " + o.cancelled.reason : ""}`);
      if (o.status === "expired") pay.push(`The hold ended on ${fmt.dateTime(o.expires_at)}.`);
      if (pay.length) content.append(h("div", { class: "pay-info" }, pay.map((t) => h("p", {}, t))));
      if (pending) content.append(h("p", { class: "muted" }, "The shopper pays at the billing counter. Mark the order paid only after the money is received."));

      const buttons = [];
      if (pending) {
        buttons.push({ label: "Cancel order", kind: "ghost", onClick: async (dlg) => { const done = await cancelDialog(o); if (done) { dlg.close(); setTimeout(() => openDetail(done), 0); } return false; } });
        buttons.push({ label: "Mark paid", kind: "primary", onClick: async (dlg) => { const done = await payDialog(o); if (done) { dlg.close(); setTimeout(() => openDetail(done), 0); } return false; } });
      }
      buttons.push({ label: "Close", kind: "secondary", value: "close" });
      ctx.openDialog(`Order ${o.checkout_code}`, content, buttons, { wide: true }).then(() => clearInterval(timer));
    }

    async function payDialog(o) {
      let method = "";
      const group = h("fieldset", { class: "radios" }, h("legend", {}, "How did the shopper pay?"),
        METHODS.map(([v, l]) => h("label", { class: "radio" }, h("input", { type: "radio", name: "method", value: v, onchange: () => { method = v; } }), h("span", {}, l))));
      const content = h("div", {}, h("p", {}, `Amount to collect: `, h("strong", { class: "tabular" }, fmt.rupees(o.total_inr))), group,
        h("p", { class: "muted" }, "This confirms the money was received and completes the sale. It cannot be undone."));
      let result = null;
      await ctx.openDialog(`Mark ${o.checkout_code} as paid`, content, [
        { label: "Back", kind: "secondary", value: false },
        { label: "Confirm payment received", kind: "primary", value: true, onClick: async () => {
          if (!method) throw new Error("Choose how the shopper paid.");
          result = await ctx.api(`/orders/${encodeURIComponent(orderKey(o))}/mark-paid`, { method: "POST", body: { method } });
        } },
      ]);
      if (result) { ctx.toast(`${o.checkout_code} marked as paid.`, "ok"); load(true); }
      return result;
    }
    async function cancelDialog(o) {
      const reason = h("textarea", { maxlength: 300, placeholder: "For example: the shopper changed their mind" });
      const content = h("div", {}, h("p", {}, `Cancel order ${o.checkout_code}? The stock held for it is released.`), ui.field("Reason", reason));
      let result = null;
      await ctx.openDialog(`Cancel ${o.checkout_code}`, content, [
        { label: "Keep order", kind: "secondary", value: false },
        { label: "Cancel order", kind: "danger", value: true, onClick: async () => {
          if (!reason.value.trim()) throw new Error("Write a reason first.");
          if (!(await ctx.confirm(`Really cancel ${o.checkout_code}? This cannot be undone.`, { title: "Cancel order", confirmLabel: "Yes, cancel it", cancelLabel: "Go back", danger: true }))) return false;
          result = await ctx.api(`/orders/${encodeURIComponent(orderKey(o))}/cancel`, { method: "POST", body: { reason: reason.value.trim() } });
        } },
      ]);
      if (result) { ctx.toast(`${o.checkout_code} cancelled.`, "ok"); load(true); }
      return result;
    }

    /* ---- new checkout ---- */
    async function newCheckout() {
      const picked = new Map(); // sku -> {product, qty}
      const banksBySku = new Map();
      const input = h("input", { type: "search", id: "pq", placeholder: "Search by name, brand or SKU", autocomplete: "off" });
      const results = h("ul", { class: "pick-results", "aria-label": "Search results" });
      const lines = h("ul", { class: "pick-lines", "aria-label": "Chosen products" });
      const bank = h("select", { id: "bank" }, h("option", { value: "" }, "No bank offer"));
      const hint = h("p", { class: "muted", role: "status" });
      let sseq = 0;
      const atp = (p) => p.available_to_promise ?? p.available_now ?? 0;

      async function search() {
        const my = ++sseq;
        const term = input.value.trim();
        if (!term) { results.replaceChildren(); hint.textContent = "Search for a product to add it."; return; }
        try {
          const d = await ctx.api(`/products?q=${encodeURIComponent(term)}&limit=8`);
          if (my !== sseq) return;
          const ps = (d && d.products) || [];
          hint.textContent = ps.length ? "" : "No products match that.";
          results.replaceChildren(...ps.map((p) => h("li", {},
            h("div", { class: "pick-info" }, h("strong", {}, p.name), h("span", { class: "muted small tabular" }, `${fmt.rupees(p.price_inr)} · ${atp(p) > 0 ? atp(p) + " ready now" : "Out of stock"}`)),
            ui.button(picked.has(p.sku) ? "Added" : "Add", { small: true, disabled: atp(p) < 1 || picked.has(p.sku), ariaLabel: `Add ${p.name}`, onClick: () => add(p) }))));
        } catch (e) { if (my === sseq) hint.textContent = e.message; }
      }
      input.addEventListener("input", ui.debounce(search, 250));
      function add(p) {
        picked.set(p.sku, { product: p, qty: 1 });
        drawLines(); search();
        ctx.api(`/products/${encodeURIComponent(p.sku)}`).then((d) => {
          banksBySku.set(p.sku, ((d && (d.cards || (d.offers && d.offers.cards))) || []).map((c) => c.bank));
          refreshBanks();
        }).catch(() => {});
      }
      function refreshBanks() {
        const keep = bank.value;
        const set = new Set();
        for (const sku of picked.keys()) for (const b of banksBySku.get(sku) || []) set.add(b);
        bank.replaceChildren(h("option", { value: "" }, "No bank offer"), ...[...set].map((b) => h("option", { value: b }, b)));
        bank.value = set.has(keep) ? keep : "";
      }
      function drawLines() {
        if (!picked.size) { lines.replaceChildren(h("li", { class: "muted" }, "Nothing added yet.")); refreshBanks(); return; }
        lines.replaceChildren(...[...picked.values()].map((it) => {
          const max = Math.max(1, atp(it.product));
          const qty = h("input", { type: "number", min: 1, max, value: it.qty, class: "qty", id: ui.nextId("qty"), "aria-label": `Quantity of ${it.product.name}` });
          qty.addEventListener("change", () => { it.qty = Math.min(max, Math.max(1, parseInt(qty.value, 10) || 1)); qty.value = it.qty; });
          return h("li", {}, h("div", { class: "pick-info" }, h("strong", {}, it.product.name), h("span", { class: "muted small tabular" }, `${fmt.rupees(it.product.price_inr)} each · up to ${max}`)),
            qty, ui.button("Remove", { small: true, kind: "ghost", ariaLabel: `Remove ${it.product.name}`, onClick: () => { picked.delete(it.product.sku); drawLines(); search(); } }));
        }));
        refreshBanks();
      }
      drawLines(); hint.textContent = "Search for a product to add it.";
      const content = h("div", { class: "new-checkout" },
        ui.field("Find a product", input), hint, results,
        h("h3", { class: "sub" }, "In this checkout"), lines,
        ui.field("Bank for the offer (optional)", bank, "The best offer for the chosen bank is applied to the total."));
      let created = null;
      await ctx.openDialog("New checkout", content, [
        { label: "Cancel", kind: "secondary", value: false },
        { label: "Create checkout", kind: "primary", value: true, onClick: async () => {
          if (!picked.size) throw new Error("Add at least one product.");
          const body = { lines: [...picked.values()].map((it) => ({ sku: it.product.sku, qty: it.qty })) };
          if (bank.value) body.bank = bank.value;
          created = await ctx.api("/orders", { method: "POST", body });
        } },
      ], { wide: true });
      if (created) {
        load(true);
        const box = h("div", { class: "code-ready" },
          h("p", { class: "muted" }, "Read this code to the shopper:"),
          h("p", { class: "big-code", "aria-label": created.checkout_code.split("").join(" ") }, created.checkout_code),
          h("p", {}, `Total ${fmt.rupees(created.total_inr)} including GST.`),
          h("p", { class: "muted" }, `Stock is held until ${fmt.time(created.expires_at)}. The shopper pays at the billing counter.`));
        const next = await ctx.openDialog("Checkout ready", box, [
          { label: "View order", kind: "secondary", value: "view" }, { label: "Done", kind: "primary", value: "done" }]);
        if (next === "view") openDetail(created);
      }
    }

    await load(true);
  },
  destroy() {},
};
