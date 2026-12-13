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


const KINDS = [["policy", "Policy"], ["faq", "FAQ"], ["guide", "Guide"], ["spec_sheet", "Spec sheet"], ["other", "Other"]];
const kindLabel = (k) => (KINDS.find((x) => x[0] === k) || [k, k || "Other"])[1];
const LIMIT_BYTES = 100 * 1024;
const MAX_UPLOAD = 1024 * 1024;
const encoder = new TextEncoder();

const STATUS = {
  indexed: ["ok", "Indexed"],
  pending: ["warn", "Pending"],
  error: ["bad", "Error"],
};

function indexChip(doc) {
  const [cls, label] = STATUS[doc.index_status] || ["", doc.index_status || "Unknown"];
  const chip = h("span", { class: `pg-chip ${cls}`, text: label });
  if (doc.index_status === "error" && doc.index_error) chip.title = doc.index_error;
  return chip;
}

function kb(bytes) {
  return bytes < 1024 ? `${bytes} bytes` : `${(bytes / 1024).toFixed(1)} KB`;
}

function summarise(res) {
  const parts = [];
  if (res && typeof res === "object") {
    for (const [k, v] of Object.entries(res)) {
      if (["string", "number", "boolean"].includes(typeof v) && k !== "status") parts.push(`${k.replace(/_/g, " ")}: ${v}`);
    }
  }
  return parts.join(", ");
}

let current = null;

export default {
  title: "Knowledge",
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
  let docs = [];
  let kind = "";
  let q = "";
  let timer = null;
  let destroyed = false;
  let reqSeq = 0;

  const root = h("div", { class: "pg pg-knowledge" });
  const intro = h("p", { class: "pg-intro", text: "Policies, guides, FAQs and spec sheets live here, and the shopper assistant reads them. Offers and prices do not live here: they come from the store systems." });
  const toolbar = h("div", { class: "pg-toolbar" });
  const statusBox = h("div", { "aria-live": "polite" });
  const listCard = h("div", { class: "pg-card" });
  const searchCard = h("div", { class: "pg-card" });
  const dialog = h("dialog", { class: "pg-dialog", "aria-labelledby": "pg-k-dlg-title" });
  root.append(intro, toolbar, statusBox, listCard, searchCard, dialog);
  container.append(root);

  const fileInput = h("input", { type: "file", accept: ".txt,.md,.html,.htm,text/plain,text/markdown,text/html", class: "pg-sr", tabindex: "-1", "aria-hidden": "true", onchange: onFile });
  let uploadKind = "other";

  function drawToolbar() {
    fill(toolbar,
      h("div", { class: "pg-field" }, h("label", { for: "pg-k-kind", text: "Kind" }),
        h("select", { id: "pg-k-kind", value: kind, onchange: (e) => { kind = e.target.value; reload(); } },
          h("option", { value: "", text: "All kinds" }), KINDS.map(([v, t]) => h("option", { value: v, text: t })))),
      h("div", { class: "pg-field", style: "flex: 1 1 200px; max-width: 360px" }, h("label", { for: "pg-k-q", text: "Search documents" }),
        h("input", { id: "pg-k-q", type: "search", value: q, placeholder: "Title or words in the text", oninput: (e) => { q = e.target.value; clearTimeout(timer); timer = setTimeout(reload, 300); } })),
      h("span", { class: "pg-spacer" }),
      canEdit ? [
        h("div", { class: "pg-field" }, h("label", { for: "pg-k-upkind", text: "Upload as" }),
          h("select", { id: "pg-k-upkind", value: uploadKind, onchange: (e) => { uploadKind = e.target.value; } }, KINDS.map(([v, t]) => h("option", { value: v, text: t })))),
        h("button", { type: "button", onclick: () => fileInput.click(), text: "Upload file" }),
        fileInput,
        h("button", { type: "button", onclick: reindexAll, text: "Re-index all" }),
        h("button", { type: "button", class: "primary", onclick: () => openEditor(null), text: "New document" }),
      ] : null,
    );
  }

  async function reload() {
    const seq = ++reqSeq;
    try {
      const params = new URLSearchParams();
      if (kind) params.set("kind", kind);
      if (q.trim()) params.set("q", q.trim());
      const res = await ctx.api(`/knowledge${params.toString() ? "?" + params : ""}`);
      if (destroyed || seq !== reqSeq) return;
      docs = Array.isArray(res) ? res : res.docs || res.documents || res.items || [];
      statusBox.querySelector(".pg-load-err")?.remove();
    } catch (e) {
      if (destroyed || seq !== reqSeq) return;
      const box = errorBox(e);
      box.classList.add("pg-load-err");
      statusBox.prepend(box);
    }
    drawList();
  }

  function drawList() {
    listCard.replaceChildren(h("h2", { text: `Documents (${docs.length})` }));
    if (!docs.length) {
      listCard.append(h("p", { class: "pg-empty", text: kind || q ? "No documents match." : "There are no documents yet." }));
      return;
    }
    listCard.append(h("div", { class: "pg-scroll" }, h("table", { class: "pg-table pg-cards" },
      h("caption", { class: "pg-sr", text: "Knowledge documents" }),
      h("thead", null, h("tr", null, ["Title", "Kind", "Index", "Updated by", "Updated"].map((t) => h("th", { scope: "col", text: t })))),
      h("tbody", null, docs.map((d) => h("tr", null,
        h("td", { class: "pg-wrap" }, h("button", { type: "button", class: "link", onclick: () => openEditor(d.id), "aria-label": `${canEdit ? "Edit" : "Open"} ${d.title}`, text: d.title || "(no title)" })),
        h("td", { "data-label": "Kind" }, h("span", { class: "pg-chip", text: kindLabel(d.kind) })),
        h("td", { "data-label": "Index" }, indexChip(d)),
        h("td", { "data-label": "Updated by", text: d.updated_by || "" }),
        h("td", { "data-label": "Updated", text: when(d.updated_at) })))))));
  }

  // ---------- editor dialog ----------
  async function openEditor(id) {
    let doc = { id: null, title: "", kind: "other", body: "" };
    if (id) {
      try {
        const res = await ctx.api(`/knowledge/${encodeURIComponent(id)}`);
        doc = res.doc || res;
      } catch (e) { ctx.toast(plainError(e), "bad"); return; }
    }
    const isNew = !doc.id;
    const editable = canEdit;
    const ids = { t: uid("pg-k"), k: uid("pg-k"), b: uid("pg-k") };
    const err = h("div", { "aria-live": "polite" });
    const counter = h("span", { class: "pg-counter pg-hint" });
    const titleIn = h("input", { id: ids.t, value: doc.title || "", maxlength: "200", disabled: !editable, autocomplete: "off" });
    const kindIn = h("select", { id: ids.k, value: doc.kind || "other", disabled: !editable }, KINDS.map(([v, t]) => h("option", { value: v, text: t })));
    const bodyIn = h("textarea", { id: ids.b, class: "pg-editor-body", rows: "14", value: doc.body || "", disabled: !editable, spellcheck: "true" });
    const saveBtn = h("button", { type: "submit", class: "primary", text: isNew ? "Create document" : "Save changes" });
    const confirmRow = h("div", { class: "pg-row" });

    function count() {
      const n = encoder.encode(bodyIn.value).length;
      const over = n > LIMIT_BYTES;
      counter.textContent = `${kb(n)} of 100 KB${over ? ". Too long: shorten the text." : ""}`;
      counter.classList.toggle("over", over);
      saveBtn.disabled = over;
    }
    bodyIn.addEventListener("input", count);
    count();

    const form = h("form", { onsubmit: async (e) => {
      e.preventDefault();
      err.replaceChildren();
      if (!titleIn.value.trim()) { err.append(h("div", { class: "pg-msg bad", role: "alert", text: "Add a title." })); titleIn.focus(); return; }
      saveBtn.disabled = true;
      try {
        const body = { title: titleIn.value.trim(), kind: kindIn.value, body: bodyIn.value };
        if (isNew) await ctx.api("/knowledge", { method: "POST", body });
        else await ctx.api(`/knowledge/${encodeURIComponent(doc.id)}`, { method: "PUT", body });
        ctx.toast(isNew ? "Document created." : "Document saved.", "ok");
        dialog.close();
        reload();
      } catch (ex) { err.replaceChildren(errorBox(ex)); }
      count();
    } },
      h("h2", { id: "pg-k-dlg-title", text: isNew ? "New document" : editable ? "Edit document" : "Document" }),
      h("div", { class: "pg-grid2" },
        h("div", { class: "pg-field" }, h("label", { for: ids.t, text: "Title" }), titleIn),
        h("div", { class: "pg-field" }, h("label", { for: ids.k, text: "Kind" }), kindIn)),
      isNew ? null : h("div", { class: "pg-row" }, indexChip(doc),
        doc.index_status === "error" && doc.index_error ? h("span", { class: "pg-muted", text: doc.index_error }) : null,
        h("span", { class: "pg-hint pg-num", style: "margin: 0", text: `Updated ${when(doc.updated_at)}${doc.updated_by ? " by " + doc.updated_by : ""}` })),
      h("div", { class: "pg-field" }, h("label", { for: ids.b, text: "Text (plain text or markdown)" }), bodyIn, counter),
      err, confirmRow,
      h("div", { class: "pg-actions" },
        editable && !isNew ? h("button", { type: "button", class: "danger", style: "margin-right: auto", onclick: () => {
          confirmRow.replaceChildren(h("div", { class: "pg-msg bad", role: "alert" }, h("div", { text: `Delete "${doc.title}"? The shopper assistant will stop using it. This cannot be undone.` }),
            h("div", { class: "pg-row", style: "margin-top: 8px" },
              h("button", { type: "button", class: "danger solid", onclick: async () => {
                try { await ctx.api(`/knowledge/${encodeURIComponent(doc.id)}`, { method: "DELETE" }); ctx.toast("Document deleted.", "ok"); dialog.close(); reload(); }
                catch (ex) { err.replaceChildren(errorBox(ex)); confirmRow.replaceChildren(); }
              }, text: "Yes, delete it" }),
              h("button", { type: "button", onclick: () => confirmRow.replaceChildren(), text: "Keep it" }))));
        }, text: "Delete" }) : null,
        h("button", { type: "button", onclick: () => dialog.close(), text: editable ? "Cancel" : "Close" }),
        editable ? saveBtn : null));
    dialog.replaceChildren(form);
    if (!dialog.open) dialog.showModal();
    (editable ? titleIn : dialog.querySelector("button")).focus();
  }

  // ---------- upload ----------
  async function onFile(e) {
    const file = e.target.files && e.target.files[0];
    e.target.value = "";
    if (!file) return;
    statusBox.replaceChildren();
    if (!/\.(txt|md|html?)$/i.test(file.name)) { statusBox.append(h("div", { class: "pg-msg bad", role: "alert", text: "Only .txt, .md and .html files can be uploaded." })); return; }
    if (file.size > MAX_UPLOAD) { statusBox.append(h("div", { class: "pg-msg bad", role: "alert", text: `That file is ${kb(file.size)}. The limit is 1 MB.` })); return; }
    statusBox.append(h("div", { class: "pg-msg", role: "status", text: `Uploading ${file.name}...` }));
    try {
      const fd = new FormData();
      fd.append("file", file, file.name);
      fd.append("kind", uploadKind);
      await ctx.api("/knowledge/upload", { method: "POST", form: fd });
      statusBox.replaceChildren(h("div", { class: "pg-msg ok", role: "status", text: `Uploaded ${file.name}.` }));
      reload();
    } catch (ex) { statusBox.replaceChildren(errorBox(ex)); }
  }

  // ---------- re-index ----------
  async function reindexAll() {
    if (!(await ctx.confirm("Re-index all documents? Every document is sent to the search index again. This can take a minute.", { confirmLabel: "Re-index all" }))) return;
    statusBox.replaceChildren(h("div", { class: "pg-msg", role: "status" }, h("div", { text: "Re-indexing all documents. This can take a minute." }), h("progress", { "aria-label": "Re-indexing", style: "width: 100%" })));
    try {
      const res = await ctx.api("/knowledge/reindex", { method: "POST" });
      const sum = summarise(res);
      const errs = (res && (res.errors || res.failed)) || [];
      const box = h("div", { class: `pg-msg ${Array.isArray(errs) && errs.length ? "bad" : "ok"}`, role: "status" }, h("div", { text: `Re-index finished${sum ? ": " + sum : "."}` }));
      if (Array.isArray(errs) && errs.length) box.append(h("ul", null, errs.map((x) => h("li", { text: problemText(x) }))));
      statusBox.replaceChildren(box);
    } catch (ex) { statusBox.replaceChildren(errorBox(ex)); }
    reload();
  }

  // ---------- test search ----------
  function drawSearch() {
    const results = h("div", { "aria-live": "polite" });
    const input = h("input", { id: "pg-k-test", type: "search", placeholder: "For example: return policy for laptops", autocomplete: "off" });
    async function run(e) {
      e.preventDefault();
      const term = input.value.trim();
      if (!term) { results.replaceChildren(h("p", { class: "pg-hint", text: "Type a question first." })); return; }
      results.replaceChildren(h("p", { class: "pg-hint", text: "Searching..." }));
      try {
        const res = await ctx.api(`/knowledge/search?q=${encodeURIComponent(term)}`);
        const items = res.results || [];
        if (res.status && res.status !== "ok") { results.replaceChildren(h("div", { class: "pg-msg bad", role: "alert", text: res.message || "The search did not work." })); return; }
        if (!items.length) { results.replaceChildren(h("p", { class: "pg-muted", text: "Nothing found. The assistant would say it does not know and offer to call a rep." })); return; }
        results.replaceChildren(...items.map((r) => h("div", { class: "pg-hit" },
          h("div", { class: "pg-row" }, h("button", { type: "button", class: "link", onclick: () => openEditor(r.doc_id), "aria-label": `Open ${r.title}`, text: r.title }), h("span", { class: "pg-chip", text: kindLabel(r.kind) })),
          h("p", { class: "pg-snip", text: r.snippet || "" }))));
      } catch (ex) { results.replaceChildren(errorBox(ex)); }
    }
    searchCard.replaceChildren(h("h2", { text: "Test search" }),
      h("p", { class: "pg-hint", style: "margin-bottom: 10px", text: "This shows the titles and text pieces the shopper assistant would get for a question." }),
      h("form", { class: "pg-row", style: "align-items: end", onsubmit: run },
        h("div", { class: "pg-field", style: "flex: 1 1 240px" }, h("label", { for: "pg-k-test", text: "Question" }), input),
        h("button", { type: "submit", text: "Search" })),
      results);
  }

  return {
    async start() { drawToolbar(); drawSearch(); await reload(); },
    destroy() { destroyed = true; clearTimeout(timer); if (dialog.open) dialog.close(); root.remove(); },
  };
}
