"use strict";

const displayId = location.pathname.split("/").pop();
const $ = (id) => document.getElementById(id);
const rupees = (n) => "₹" + Number(n).toLocaleString("en-IN");

let socket, micContext, outContext, stream;
let playing = [], playAt = 0;
let lines = { user: null, agent: null };
let lastVoiceAt = 0, awaitingReply = false;
const latencies = [];
let costText = "";

function stored(key, value) {
  try {
    if (value === undefined) return localStorage.getItem(key) || "";
    localStorage.setItem(key, value);
  } catch { /* private mode */ }
  return value || "";
}
const userId = stored("sa-user") || stored("sa-user", "u-" + crypto.randomUUID());

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

fetch("/api/displays/" + encodeURIComponent(displayId))
  .then((r) => r.json())
  .then((info) => {
    $("where").textContent = "You are at display " + info.display_id;
    $("product").textContent = info.name;
    $("price").textContent = rupees(info.price_inr);
  });

function setStatus(text) { $("status").textContent = text; }

function showMetrics() {
  const parts = [];
  if (latencies.length) parts.push(`Reply in ${(latencies.at(-1) / 1000).toFixed(1)} s`);
  if (costText) parts.push(costText);
  $("metrics").textContent = parts.join(" · ");
}

/* Captions */
function caption(role, text, final) {
  $("hint")?.remove();
  let line = lines[role];
  if (!line) {
    line = lines[role] = el("p", "", "line " + role);
    $("captions").append(line);
    while ($("captions").children.length > 3) $("captions").firstChild.remove();
  }
  line.textContent = final ? text : line.textContent + text;
  if (final) lines[role] = null;
  line.scrollIntoView({ block: "nearest" });
}

/* Cards: the screen backs up what was said */
function card(title, key) {
  document.querySelector(`[data-key="${key}"]`)?.remove();
  const box = el("div", undefined, "card");
  box.dataset.key = key;
  box.append(el("h2", title));
  $("cards").prepend(box);
  while ($("cards").children.length > 3) $("cards").lastChild.remove();
  return box;
}

function row(box, left, right, small, terms) {
  const line = el("div", undefined, "row");
  const label = el("span", left);
  for (const text of [].concat(small || [])) if (text) label.append(el("small", text));
  if (terms) label.append(el("small", terms, "terms"));
  line.append(label, el("strong", right));
  box.append(line);
}

/* Small helpers: every value is checked because tool replies can be partial. */
const isNum = (v) => v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v));
const money = (v) => (isNum(v) ? rupees(v) : "");
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function dayText(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ""));
  if (!m) return "";
  return new Date(+m[1], +m[2] - 1, +m[3]).toLocaleDateString("en-IN", { day: "numeric", month: "long" });
}

/* A next-arrival object ({date, qty, text}) as {when, qty}, or null. */
function arrival(a) {
  if (!a || typeof a !== "object") return null;
  const when = a.text || dayText(a.date);
  return when ? { when, qty: isNum(a.qty) ? Number(a.qty) : 0 } : null;
}

function epochMs(epoch) {
  const n = Number(epoch);
  if (!Number.isFinite(n) || n <= 0) return NaN;
  return n < 1e12 ? n * 1000 : n; // the store sends seconds
}

function clockText(epoch, given) {
  if (given) return String(given);
  const ms = epochMs(epoch);
  return Number.isNaN(ms) ? "" : new Date(ms).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit", hour12: true }).toUpperCase();
}

/* "Held for about 2 hours, until 3:40 PM." in plain words, from the expiry time. */
function holdText(expiresAt, clock) {
  const until = clockText(expiresAt, clock);
  const left = epochMs(expiresAt) - Date.now();
  if (!until) return "";
  if (!(left > 0 && left <= 24 * 3600 * 1000)) return `Stock is held until ${until}.`; // also covers a phone clock that is off
  const mins = Math.round(left / 60000);
  const hours = Math.floor(mins / 60), rest = mins % 60;
  const span = hours && rest < 10 ? plural(hours, "hour")
    : hours ? `${plural(hours, "hour")} ${plural(rest, "minute")}` : plural(Math.max(mins, 1), "minute");
  return `Stock is held for about ${span}, until ${until}.`;
}

/* The EMI line of a checkout: no-cost plans first, then the lowest monthly amount. */
function emiText(emi) {
  const plans = (Array.isArray(emi) ? emi : []).filter((p) => p && isNum(p.monthly_inr) && isNum(p.months));
  if (!plans.length) return "";
  const pool = plans.some((p) => p.no_cost) ? plans.filter((p) => p.no_cost) : plans;
  const best = pool.reduce((a, b) => (Number(b.monthly_inr) < Number(a.monthly_inr) ? b : a));
  return `${best.no_cost ? "No-cost EMI" : "EMI"} ${rupees(best.monthly_inr)} × ${best.months} months` +
    (best.bank ? ` with ${best.bank}` : "");
}

function orderLines(box, lines) {
  for (const l of Array.isArray(lines) ? lines : []) {
    if (!l || !l.name) continue;
    const qty = isNum(l.qty) && Number(l.qty) > 1 ? ` × ${l.qty}` : "";
    row(box, l.name + qty, money(l.line_total_inr));
  }
}

const ORDER_STATE = {
  pending_payment: "Waiting for payment at the billing counter.",
  paid: "Paid. Collect it at the billing counter.",
  cancelled: "This checkout was cancelled.",
  expired: "This checkout expired and the hold was released.",
};

function showCard(name, data) {
  if (!data || typeof data !== "object") return;
  const ok = data.status === "ok";
  if (name === "get_offers" && Array.isArray(data.cards) && data.cards.length) {
    const box = card(data.name || "Offers", "offers");
    if (isNum(data.list_price_inr)) row(box, "Shelf price", rupees(data.list_price_inr));
    for (const c of data.cards) {
      if (!c) continue;
      const plans = Array.isArray(c.no_cost_emi) ? c.no_cost_emi : [];
      const emi = plans.at(-1);
      const till = dayText(c.valid_till);
      row(box, (c.bank || "Bank") + " card", money(c.effective_price_inr),
        [Number(c.discount_inr) > 0 ? `Save ${rupees(c.discount_inr)}` : "",
          emi ? `No-cost EMI ${money(emi.monthly_inr)} × ${emi.months}` : "",
          till ? `Offer till ${till}` : ""],
        c.terms || "");
    }
  } else if (name === "search_products" && (Array.isArray(data.products) || Array.isArray(data.closest))) {
    const found = (data.products || data.closest).filter(Boolean);
    if (!found.length) return;
    const box = card("Options", "search");
    for (const p of found) {
      const a = p.in_stock === false ? arrival(p.next_arrival) : null;
      row(box, p.name || p.sku, money(p.price_inr),
        [p.on_display ? "Display " + p.on_display : "Ask for it",
          p.in_stock === false ? (a ? `Out of stock, back ${a.when}` : "Out of stock now") : ""]);
    }
  } else if (name === "get_directions" && data.spoken_english) {
    const box = card("Way to display " + (data.to_display || ""), "route");
    box.append(el("p", data.spoken_english));
  } else if (name === "check_stock" && ok) {
    const box = card(data.name || "Stock", "stock");
    const now = isNum(data.available_now) ? Number(data.available_now) : null;
    if (now) {
      const where = [isNum(data.on_shelf) && Number(data.on_shelf) ? `${data.on_shelf} on the shelf` : "",
        isNum(data.in_stockroom) && Number(data.in_stockroom) ? `${data.in_stockroom} in the stockroom` : ""];
      row(box, "In stock now", String(now), where);
    } else {
      row(box, "In stock now", "None");
      const a = arrival(data.next_arrival);
      if (a) row(box, "Next arrival", a.when, a.qty ? `${a.qty} coming` : "");
      else box.append(el("p", "No arrival date yet. A rep can help.", "sub"));
    }
  } else if (name === "start_checkout" && ok && data.checkout_code) {
    const box = card("Your checkout code", "checkout");
    box.append(el("p", data.checkout_code, "big"));
    if (Array.isArray(data.lines) && data.lines.length) orderLines(box, data.lines);
    else row(box, data.name || "Your order", "");
    if (Number(data.discount_inr) > 0) row(box, "Card offer", "−" + rupees(data.discount_inr));
    if (isNum(data.total_inr)) row(box, "Total", rupees(data.total_inr), "Including GST");
    box.append(el("p", "Pay at the billing counter with this code.", "sub"));
    const hold = holdText(data.expires_at, data.expires_at_text);
    if (hold) box.append(el("p", hold, "sub"));
    const emi = emiText(data.emi);
    if (emi) box.append(el("p", emi, "sub"));
  } else if (name === "start_checkout" && data.status === "out_of_stock") {
    const s = Array.isArray(data.short) ? data.short.find(Boolean) : null;
    if (!s) return;
    const box = card("Not enough in stock", "checkout");
    row(box, s.name || s.sku, `${isNum(s.available_now) ? s.available_now : 0} now`,
      isNum(s.wanted) ? `You asked for ${s.wanted}` : "");
    const a = arrival(s.next_arrival);
    if (a) row(box, "Next arrival", a.when, a.qty ? `${a.qty} coming` : "");
  } else if (name === "check_order" && ok && data.checkout_code) {
    const box = card("Your order", "order");
    box.append(el("p", data.checkout_code, "big"));
    orderLines(box, data.lines);
    if (Number(data.discount_inr) > 0) row(box, "Card offer", "−" + rupees(data.discount_inr));
    if (isNum(data.total_inr)) row(box, "Total", rupees(data.total_inr), "Including GST");
    box.append(el("p", ORDER_STATE[data.order_status] || "Status: " + String(data.order_status || "unknown").replace(/_/g, " "), "sub state"));
    if (data.order_status === "pending_payment") {
      const hold = holdText(data.expires_at, "");
      if (hold) box.append(el("p", hold, "sub"));
    }
  } else if (name === "search_store_knowledge" && Array.isArray(data.results) && data.results.length) {
    const titles = [...new Set(data.results.map((r) => r && r.title).filter(Boolean))];
    if (titles.length) card("Source", "source").append(el("p", titles.slice(0, 2).join(" · ")));
  } else if (name === "call_rep" && ok) {
    card("Sales rep", "rep").append(el("p", "A rep is on the way to this display."));
  }
}

/* Playback */
function stopPlayback() {
  for (const source of playing) source.stop();
  playing = [];
  playAt = 0;
}

function play(buffer) {
  if (!outContext) return;
  if (awaitingReply && lastVoiceAt) {
    latencies.push(performance.now() - lastVoiceAt);
    awaitingReply = false;
    showMetrics();
  }
  const pcm = new Int16Array(buffer);
  const audio = outContext.createBuffer(1, pcm.length, 24000);
  const channel = audio.getChannelData(0);
  for (let i = 0; i < pcm.length; i++) channel[i] = pcm[i] / 32768;
  const source = outContext.createBufferSource();
  source.buffer = audio;
  source.connect(outContext.destination);
  playAt = Math.max(playAt, outContext.currentTime + 0.02);
  source.start(playAt);
  playAt += audio.duration;
  playing.push(source);
  source.onended = () => { playing = playing.filter((s) => s !== source); };
}

/* Session */
function onMessage(event) {
  if (typeof event.data !== "string") return play(event.data);
  const message = JSON.parse(event.data);
  if (message.type === "ready") {
    stored("sa-session", message.session_id);
    setStatus("Listening. Just talk.");
    $("rep").disabled = false;
  } else if (message.type === "transcript") {
    caption(message.role, message.text, message.final);
  } else if (message.type === "interrupted") {
    stopPlayback(); // The caption closes when its final text arrives.
  } else if (message.type === "turn_complete") {
    lines = { user: null, agent: null };
  } else if (message.type === "card") {
    try { showCard(message.name, message.data || {}); } catch (err) { console.warn("card failed", err); }
  } else if (message.type === "usage") {
    costText = `This conversation ≈ ₹${message.cost_inr.toFixed(2)}`;
    showMetrics();
  } else if (message.type === "error") {
    setStatus(message.message);
  }
}

async function start() {
  $("talk").disabled = true;
  setStatus("Connecting…");
  try {
    // Both contexts must be created inside the tap for phones to allow audio.
    outContext = new AudioContext();
    micContext = new AudioContext();
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
    await micContext.audioWorklet.addModule("/static/pcm-worklet.js");
  } catch {
    stop("Please allow the microphone, then tap again.");
    return;
  }

  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const query = new URLSearchParams({ uid: userId, sid: stored("sa-session") });
  socket = new WebSocket(`${scheme}://${location.host}/ws/${displayId}?${query}`);
  socket.binaryType = "arraybuffer";
  socket.onmessage = onMessage;
  socket.onclose = () => stop($("status").textContent === "Listening. Just talk."
    ? "Conversation ended. Tap to talk again." : $("status").textContent);

  const capture = new AudioWorkletNode(micContext, "pcm-capture");
  capture.port.onmessage = ({ data }) => {
    if (socket?.readyState !== WebSocket.OPEN) return;
    socket.send(data.pcm);
    // Reply time is measured from the last moment the shopper was audible.
    if (data.level > 0.03 && !playing.length) {
      lastVoiceAt = performance.now();
      awaitingReply = true;
    }
  };
  micContext.createMediaStreamSource(stream).connect(capture);
  capture.connect(micContext.destination);

  $("talk").textContent = "Stop";
  $("talk").classList.add("live");
  $("talk").disabled = false;
}

function stop(statusText = "Ready") {
  if (socket) { socket.onclose = null; socket.close(); socket = null; }
  stream?.getTracks().forEach((t) => t.stop());
  stopPlayback();
  micContext?.close();
  outContext?.close();
  stream = micContext = outContext = undefined;
  lines = { user: null, agent: null };
  awaitingReply = false;
  $("talk").textContent = "Tap to talk";
  $("talk").classList.remove("live");
  $("talk").disabled = false;
  $("rep").disabled = true;
  setStatus(statusText);
}

$("talk").addEventListener("click", () => (socket ? stop() : start()));
$("rep").addEventListener("click", () => {
  socket?.send(JSON.stringify({ text: "Please call a sales rep to this display." }));
});
