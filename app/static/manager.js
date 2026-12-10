"use strict";
const labels = {
  bought_or_reserved: "Bought or reserved", will_think: "Will think about it",
  left_without_buying: "Left without buying", handed_to_rep: "Handed to a rep",
};

function stat(label, value) {
  const card = el("div", undefined, "card");
  card.append(el("strong", String(value)), el("span", label, "meta"));
  return card;
}

async function refresh() {
  try {
    const data = await api("/api/staff/activity");
    $("stats").replaceChildren(
      stat("Shoppers", data.shoppers),
      stat("Conversations", data.conversations),
      stat("Reservations", data.reservations),
      stat("Rep calls", data.rep_requests),
      stat("AI cost (estimate)", "₹" + data.estimated_ai_cost_inr),
      stat("Busiest display", Object.entries(data.conversations_by_display).sort((a, b) => b[1] - a[1])[0]?.[0] ?? "–"),
    );
    $("visits").replaceChildren(...data.visits.map((v) => {
      const row = el("div", undefined, "row");
      const left = el("span", `Display ${v.display}: ${v.wanted}`);
      if (v.reason) left.append(el("small", v.reason));
      row.append(left, el("strong", labels[v.outcome] || v.outcome));
      return row;
    }));
    $("status").textContent = "Last 24 hours.";
  } catch (error) {
    $("status").textContent = error.message;
  }
}

$("summarise").onclick = async () => {
  $("summarise").disabled = true;
  $("summary").textContent = "Writing…";
  try {
    $("summary").textContent = (await api("/api/staff/summary", "POST")).summary;
  } catch (error) {
    $("summary").textContent = error.message;
  }
  $("summarise").disabled = false;
};
refresh();
setInterval(refresh, 10000);
