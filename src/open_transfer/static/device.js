// Open Transfer — the "This device" sheet: its name and status (filled by nearby.js),
// its settings, and who may use it: paired devices and guests.

import { $, api, h, icon, state, toast } from "./lib.js";
import { openSheet } from "./media.js";
import { confirmDialog, deviceIcon, mesh, openAddDevice, removePairing } from "./nearby.js";

const dialog = $("#device-dialog");
let guests = [];

async function loadGuests() {
  if (!state.info.owner) return;
  try {
    guests = (await api("/api/guests")).data.guests;
  } catch {
    return; // the list stays as it was; the next opening asks again
  }
  render();
}

async function removeGuest(guest) {
  const ok = await confirmDialog({
    title: `Remove ${guest.name}?`,
    text: `${guest.name} is signed out, and files still on their way from them stop. ${
      state.info.auth.required
        ? "They need a new link, or the PIN, to come back."
        : "Without a PIN, anyone on this Wi‑Fi can still open the page as a visitor."
    }`,
    confirm: "Remove",
  });
  if (!ok) return;
  try {
    await api(`/api/guests/${encodeURIComponent(guest.id)}`, { method: "DELETE" });
  } catch (err) {
    toast(err.message, { tone: "error", icon: "alert" });
  }
  loadGuests();
}

const until = (time) => new Date(time * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });

/** One row per device or guest, redrawn only when something in it changed: the focus stays put. */
function fill(name, items) {
  const box = $(`#${name}-list`);
  $(`#${name}-section`).hidden = !items.length;
  const sig = JSON.stringify(items.map((i) => [i.id, i.name, i.sub]));
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.replaceChildren(
    ...items.map((i) =>
      h(
        "div",
        { class: "row" },
        icon(i.icon),
        h("span", { class: "row-main" }, h("span", { class: "row-title" }, i.name), h("span", { class: "row-sub" }, i.sub)),
        h("button", { class: "btn btn-small", type: "button", "aria-label": `Remove ${i.name}`, onclick: i.remove }, "Remove"),
      ),
    ),
  );
}

function render() {
  if (!dialog.open || !mesh.data) return;
  const paired = state.info.owner ? mesh.data.devices.filter((d) => d.kind === "app" && d.paired) : [];
  fill("paired", paired.map((d) => ({ id: d.id, name: d.name, sub: d.online ? "Nearby" : "Asleep", icon: deviceIcon(d), remove: () => removePairing(d) })));
  fill("guests", guests.map((g) => ({ id: g.id, name: g.name, sub: `Guest until ${until(g.until)}`, icon: "globe", remove: () => removeGuest(g) })));
}

/** A sheet on a phone can be pulled down by its bar. */
export function dragToClose(dialog) {
  const bar = dialog.querySelector(".drag-bar");
  let from = null;
  bar.addEventListener("pointerdown", (event) => {
    from = event.clientY;
    bar.setPointerCapture(event.pointerId);
  });
  bar.addEventListener("pointermove", (event) => {
    if (from !== null) dialog.style.transform = `translateY(${Math.max(0, event.clientY - from)}px)`;
  });
  const end = (event) => {
    if (from === null) return;
    const far = event.type === "pointerup" && event.clientY - from > 80;
    from = null;
    dialog.style.transform = "";
    if (far) dialog.close();
  };
  bar.addEventListener("pointerup", end);
  bar.addEventListener("pointercancel", end);
}

export function initDevice() {
  $("#device-button").addEventListener("click", () => openSheet(dialog));
  // However it was opened (its button, or "How to fix" on Send).
  new MutationObserver(() => {
    render();
    if (dialog.open) loadGuests();
  }).observe(dialog, { attributes: true, attributeFilter: ["open"] });
  dialog.addEventListener("click", (event) => event.target === dialog && dialog.close());
  $("#device-add").addEventListener("click", () => openAddDevice());
  $("#device-sync").hidden = !state.info.owner;
  $("#device-sync").addEventListener("click", () => $("#sync-open").click());
  $("#device-shortcuts").addEventListener("click", () => openSheet($("#shortcuts-dialog")));
  window.addEventListener("ot-mesh-state", render);
  dragToClose(dialog);
}
