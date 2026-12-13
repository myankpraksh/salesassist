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


const REP_PROMPTS = ["Who is waiting?", "Is the Aster Chromebook 14 16 GB in stock?"];
const MANAGER_PROMPTS = ["Move display 41 to the phones zone", "Show why shoppers did not buy this week", "Add a delivery and installation policy to the knowledge base"];

function toMs(v) {
  if (v == null) return NaN;
  if (typeof v === "number") return v < 1e11 ? v * 1000 : v;
  const n = Number(v);
  if (Number.isFinite(n) && String(v).trim() !== "") return n < 1e11 ? n * 1000 : n;
  return Date.parse(v);
}

let current = null;

export default {
  title: "Assistant",
  roles: ["rep", "manager"],
  async render(container, ctx) {
    await ensureCss();
    current = build(container, ctx);
    current.start();
  },
  destroy() {
    if (current) current.destroy();
    current = null;
  },
};

function build(container, ctx) {
  const isManager = ctx.me && ctx.me.role === "manager";
  const prompts = isManager ? [...REP_PROMPTS, ...MANAGER_PROMPTS] : REP_PROMPTS;
  let sessionId = null;
  let busy = false;
  let started = false;
  let lastText = "";
  let tick = null;
  let destroyed = false;

  const root = h("div", { class: "pg pg-assistant" });
  const intro = h("p", { class: "pg-intro", text: isManager
    ? "Ask the assistant to look things up or make changes. It does what your role allows, and it asks you before it deletes or retires anything."
    : "Ask the assistant to look things up, such as help requests, stock and orders. It does what your role allows." });
  const log = h("div", { class: "pg-log", role: "log", "aria-live": "polite", "aria-label": "Conversation", tabindex: "0" });
  const suggest = h("div", { class: "pg-suggest", role: "group", "aria-label": "Suggested questions" });
  const input = h("textarea", { id: "pg-as-input", rows: "1", placeholder: "Type a message", "aria-describedby": "pg-as-hint", "aria-label": "Message to the assistant" });
  const sendBtn = h("button", { type: "button", class: "primary", text: "Send" });
  const newBtn = h("button", { type: "button", class: "small", text: "New chat" });
  const chat = h("section", { class: "pg-card pg-chat", "aria-label": "Chat with the assistant" },
    h("div", { class: "pg-row", style: "justify-content: space-between; padding: 10px 16px 0" }, h("h2", { style: "margin: 0", text: "Chat" }), newBtn),
    log, suggest,
    h("form", { class: "pg-compose", onsubmit: (e) => { e.preventDefault(); submit(); } }, input, sendBtn),
    h("p", { id: "pg-as-hint", class: "pg-hint", style: "margin: -6px 16px 10px", text: "Enter sends. Shift+Enter adds a new line." }));
  const side = h("div");
  root.append(intro, h("div", { class: "pg-layout" }, chat, side));
  container.append(root);

  function greet() {
    log.replaceChildren(h("div", { class: "pg-msgrow bot" }, h("div", { class: "pg-bubble", text: "Hello. How can I help?" })));
    drawSuggest();
  }

  function drawSuggest() {
    suggest.replaceChildren();
    suggest.hidden = busy;
    if (started) {
      suggest.append(h("span", { class: "pg-hint", style: "margin: 0 4px 0 0; align-self: center", text: "Try:" }));
    }
    for (const p of prompts) suggest.append(h("button", { type: "button", disabled: busy, onclick: () => send(p), text: p }));
  }

  function scrollDown() { log.scrollTop = log.scrollHeight; }

  function addUser(text) {
    log.append(h("div", { class: "pg-msgrow user" }, h("div", { class: "pg-bubble", text })));
    scrollDown();
  }

  async function send(text) {
    text = String(text || "").trim();
    if (!text || busy) return;
    busy = true; started = true; lastText = text;
    sendBtn.disabled = true;
    drawSuggest();
    addUser(text);
    const thinking = h("div", { class: "pg-msgrow bot", role: "status" }, h("div", { class: "pg-bubble" }, h("span", { class: "pg-dots", "aria-hidden": "true" }, h("span"), h("span"), h("span")), h("span", { class: "pg-sr", text: "The assistant is thinking" })));
    log.append(thinking);
    scrollDown();
    try {
      const body = { message: text };
      if (sessionId) body.session_id = sessionId;
      const res = await ctx.api("/assistant", { method: "POST", body });
      if (destroyed) return;
      if (res && res.session_id) sessionId = res.session_id;
      const row = h("div", { class: "pg-msgrow bot" }, h("div", { class: "pg-bubble", text: (res && res.reply) || "I have no answer for that." }));
      const acts = (res && res.actions) || [];
      if (acts.length) row.append(h("div", { class: "pg-actions", role: "list", "aria-label": "What the assistant did" },
        acts.map((a) => h("span", { class: "pg-chip info", role: "listitem", title: a.tool || "", text: a.summary || a.tool || "Action" }))));
      thinking.replaceWith(row);
    } catch (e) {
      if (destroyed) return;
      const row = h("div", { class: "pg-msgrow bot" }, h("div", { class: "pg-bubble err", role: "alert", text: `I could not answer. ${e && e.message ? e.message : "Try again."}` }),
        h("button", { type: "button", class: "small", onclick: () => { row.remove(); retry(); }, text: "Try again" }));
      thinking.replaceWith(row);
    }
    busy = false;
    sendBtn.disabled = false;
    drawSuggest();
    scrollDown();
    input.focus();
  }

  function retry() {
    // The failed question is already on screen; send it again without repeating the bubble.
    const users = log.querySelectorAll(".pg-msgrow.user");
    if (users.length) users[users.length - 1].remove();
    send(lastText);
  }

  function submit() {
    const text = input.value;
    if (!text.trim() || busy) return;
    input.value = "";
    autosize();
    send(text);
  }

  function autosize() {
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight + 2, 160)}px`;
    input.style.overflowY = input.scrollHeight > 160 ? "auto" : "hidden";
  }

  input.addEventListener("input", autosize);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); }
  });
  newBtn.addEventListener("click", () => {
    if (busy) return;
    sessionId = null; started = false; lastText = "";
    greet();
    input.focus();
  });

  // ---------- Gemini Enterprise code ----------
  const codeCard = h("div", { class: "pg-card" });
  let codeState = null; // { code, expiresMs }
  let codeBusy = false;
  let codeErr = null;

  function remaining() { return codeState ? Math.max(0, Math.floor((codeState.expiresMs - Date.now()) / 1000)) : 0; }
  const clock = (sec) => `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;

  function drawCode() {
    codeCard.replaceChildren(h("h2", { text: "Connect Gemini Enterprise" }),
      h("p", { class: "pg-hint", style: "margin-bottom: 10px", text: "Use the same assistant inside Gemini Enterprise. Get a code here, then tell the agent the sentence below. The code works once and lasts 10 minutes." }));
    if (codeErr) codeCard.append(errorBox(codeErr));
    const left = remaining();
    if (codeState && left > 0) {
      const sentence = `authenticate with code ${codeState.code}`;
      codeCard.append(
        h("div", { class: "pg-code", "aria-label": `Code ${codeState.code.split("").join(" ")}`, text: codeState.code }),
        h("p", { class: "pg-num" }, "Expires in ", h("strong", { id: "pg-as-left", role: "timer", text: clock(left) })),
        h("p", { class: "pg-label", text: "Tell the agent:" }),
        h("div", { class: "pg-say", text: sentence }),
        h("div", { class: "pg-row", style: "margin-top: 10px" },
          h("button", { type: "button", onclick: async () => {
            try { await navigator.clipboard.writeText(sentence); ctx.toast("Copied.", "ok"); } catch (_) { ctx.toast("Could not copy. Select the sentence and copy it.", "bad"); }
          }, text: "Copy sentence" }),
          h("button", { type: "button", disabled: codeBusy, onclick: getCode, text: "Get a new code" })));
    } else {
      if (codeState) codeCard.append(h("p", { class: "pg-msg", role: "status", text: "That code has expired. Get a new one." }));
      codeCard.append(h("button", { type: "button", class: "primary", disabled: codeBusy, onclick: getCode, text: codeBusy ? "Getting a code..." : "Get a code" }));
    }
  }

  async function getCode() {
    codeBusy = true; codeErr = null; drawCode();
    try {
      const res = await ctx.api("/agent-code", { method: "POST" });
      const ms = toMs(res.expires_at);
      codeState = { code: String(res.code), expiresMs: Number.isFinite(ms) ? ms : Date.now() + 10 * 60 * 1000 };
    } catch (e) { codeErr = e; }
    codeBusy = false;
    drawCode();
  }

  tick = setInterval(() => {
    if (!codeState) return;
    const left = remaining();
    const node = codeCard.querySelector("#pg-as-left");
    if (node && left > 0) node.textContent = clock(left);
    else if (left <= 0 && node) drawCode();
  }, 1000);

  side.append(codeCard);

  return {
    start() { greet(); drawCode(); },
    destroy() { destroyed = true; clearInterval(tick); root.remove(); },
  };
}
