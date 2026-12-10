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

function row(box, left, right, small) {
  const line = el("div", undefined, "row");
  const label = el("span", left);
  if (small) label.append(el("small", small));
  line.append(label, el("strong", right));
  box.append(line);
}

function showCard(name, data) {
  if (name === "get_offers" && data.cards) {
    const box = card(data.name, "offers");
    row(box, "Shelf price", rupees(data.list_price_inr));
    for (const c of data.cards) {
      const emi = c.no_cost_emi.at(-1);
      row(box, c.bank + " card", rupees(c.effective_price_inr),
        emi ? `No-cost EMI ${rupees(emi.monthly_inr)} × ${emi.months}` : "");
    }
  } else if (name === "search_products" && (data.products || data.closest)) {
    const box = card("Options", "search");
    for (const p of data.products || data.closest) {
      row(box, p.name, rupees(p.price_inr), p.on_display ? "Display " + p.on_display : "Ask for it");
    }
  } else if (name === "get_directions" && data.spoken_english) {
    const box = card("Way to display " + data.to_display, "route");
    box.append(el("p", data.spoken_english));
  } else if (name === "check_stock" && data.status === "ok") {
    const box = card(data.name, "stock");
    row(box, "On the shelf", String(data.on_shelf));
    row(box, "In the stockroom", String(data.in_stockroom));
    if (data.incoming) row(box, "Arriving", String(data.incoming));
  } else if (name === "reserve_product" && data.reservation_code) {
    const box = card("Reserved for you", "reserve");
    box.append(el("p", data.reservation_code, "big"));
    row(box, data.name, rupees(data.price_inr), "Show this code at billing within 2 hours");
  } else if (name === "search_store_knowledge" && data.results?.length) {
    const titles = [...new Set(data.results.map((r) => r.title).filter(Boolean))];
    if (titles.length) card("Source", "source").append(el("p", titles.slice(0, 2).join(" · ")));
  } else if (name === "call_rep" && data.status === "ok") {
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
    showCard(message.name, message.data || {});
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
