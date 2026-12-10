"use strict";
const $ = (id) => document.getElementById(id);
const staffKey = new URLSearchParams(location.search).get("key") || "";

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function api(path, method = "GET") {
  const response = await fetch(path, { method, headers: { "X-Staff-Key": staffKey } });
  if (!response.ok) {
    throw new Error(response.status === 403 ? "Open this page with the staff link (it has a key)." : "Could not reach the store system.");
  }
  return response.json();
}
