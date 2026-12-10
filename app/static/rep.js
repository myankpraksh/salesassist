"use strict";
let shown = "";

function render(requests) {
  const box = el("div");
  for (const r of requests) {
    const card = el("div", undefined, "card");
    card.append(el("h2", `Display ${r.display} · ${r.minutes_ago} min ago`));
    card.append(el("p", r.brief));
    card.append(el("p", r.reason, "meta"));
    if (r.status === "open") {
      const button = el("button", "On my way");
      button.type = "button";
      button.onclick = async () => {
        button.disabled = true;
        const name = $("name").value.trim() || "Rep";
        await api(`/api/staff/requests/${encodeURIComponent(r.id)}/accept?rep=${encodeURIComponent(name)}`, "POST");
        refresh();
      };
      card.append(button);
    } else {
      card.append(el("p", `${r.rep} is on the way`, "meta"));
    }
    box.append(card);
  }
  $("list").replaceChildren(...box.children);
}

async function refresh() {
  try {
    const { requests } = await api("/api/staff/requests");
    const next = JSON.stringify(requests);
    if (next !== shown) { shown = next; render(requests); }
    $("status").textContent = requests.length ? "Updates every few seconds." : "Nobody is waiting.";
  } catch (error) {
    $("status").textContent = error.message;
  }
}
refresh();
setInterval(refresh, 3000);
