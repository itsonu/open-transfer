// Open Transfer — the dock: one place on screen at a time.
//
// The places are the page's own sections, tagged in the template with data-in. This
// module only chooses which are on screen; it never moves or rebuilds them, so the
// modules that fill them don't need to know about it. Each place has an address
// (#send, #watch…), so Back works: in browsers, and in the Android app, whose Back
// button already goes back in the page.
//
// On this device's own window the dock never changes shape: a place with nothing in it
// yet says so (#watch-none, #clipboard-none). Shelf appears once its section exists:
// put <section id="shelf-section" data-in="shelf"> in the template.

import { $, h, icon, ignoreTapsOn, state } from "./lib.js";
import { leaving } from "./media.js";
import { isDeviceMode, moving } from "./nearby.js";

const PLACES = [
  { id: "send", label: "Send", icon: "swap", section: "#nearby" },
  { id: "shelf", label: "Shelf", icon: "shelf", section: "#shelf-section" },
  { id: "watch", label: "Watch", icon: "tv", section: "#watch-section" },
];
// On screen like a place, but opened from a button of its own.
const EXTRAS = {
  recent: { section: "#library", button: "#recent-button" },
  clipboard: { section: "#clipboard-section", button: "#dock-clipboard" },
};

// The top bar says where you are.
const TITLES = { send: "Send to", shelf: "Shelf", watch: "Watch", recent: "Activity", clipboard: "Clipboard" };

const main = $("#main-view");
const wrap = $("#dock");
const bar = wrap.querySelector(".dock");
const scrolled = {}; // where each place was scrolled to

const present = (selector) => {
  const el = $(selector);
  return Boolean(el) && !el.hidden;
};
const known = (id) => (id !== "recent" || state.info.owner) && (PLACES.some((p) => p.id === id) || id in EXTRAS);
const current = () => document.body.dataset.place;
const wanted = () => {
  const id = location.hash.slice(1);
  if (known(id)) return id;
  return document.getElementById(id) ? current() : "send"; // "Skip to content" (#main) stays in this place
};

/** Put ``id`` on screen. The address is the source of truth: go() changes it, this follows. */
function show(id) {
  const before = current();
  if (before !== id) {
    scrolled[before] = window.scrollY;
    document.body.dataset.place = id;
    window.scrollTo(0, scrolled[id] || 0);
  }
  render();
}

export function go(id) {
  if (leaving) return void leaving.then(() => go(id)); // or that late step back would undo this one
  if (!known(id) || id === current()) return;
  history.pushState(null, "", `#${id}`);
  show(id);
}

function render() {
  const owner = state.info.owner;
  const shown = PLACES.filter((p) => p.id === "send" || present(p.section) || (owner && $(p.section)));
  // One place isn't a choice: a visitor's page with nothing else to open has no dock.
  const clipboard = owner || present(EXTRAS.clipboard.section);
  $("#watch-none").hidden = present("#watch-section");
  $("#clipboard-none").hidden = present("#clipboard-section");
  $("#recent-none").hidden = ["#activity", "#transfers", "#history-section"].some(present);
  const hide = main.hidden || (shown.length < 2 && !clipboard);
  wrap.hidden = hide;
  document.body.classList.toggle("has-dock", !hide);
  $("#dock-clipboard").hidden = !clipboard;
  $("#recent-button").hidden = main.hidden || !owner;
  $("#device-button").hidden = main.hidden;
  $(".brand").hidden = !main.hidden; // the lock and error pages say whose app this is; a place says its name
  $("#place-title").hidden = main.hidden;
  $("#place-title").textContent = current() === "send" && !isDeviceMode() ? "Share files" : TITLES[current()];

  const ids = shown.map((p) => p.id).join();
  if (bar.dataset.ids !== ids) {
    bar.dataset.ids = ids;
    bar.dataset.count = shown.length;
    bar.querySelectorAll(".dock-item").forEach((el) => el.remove());
    bar.append(
      ...shown.map((p) =>
        h("a", { class: "dock-item", href: `#${p.id}`, dataset: { go: p.id } }, icon(p.icon), h("span", {}, p.label)),
      ),
    );
  }
  const at = shown.findIndex((p) => p.id === current());
  bar.dataset.at = at < 0 ? "none" : at;
  for (const el of bar.querySelectorAll(".dock-item")) mark(el, el.dataset.go === current());
  for (const [id, extra] of Object.entries(EXTRAS)) mark($(extra.button), id === current());
  renderPill();
}

// What's on its way, wherever you are. Its rows are in Activity; on a visitor's page, in Send.
const pill = $("#live-pill");
const rowsAt = () => (state.info.owner ? "recent" : "send");

function renderPill() {
  const list = moving();
  for (const t of state.transfers.values()) {
    if (["uploading", "queued", "paused", "pausing"].includes(t.state)) list.push({ text: `Sending ${t.name}`, sent: t.loaded, total: t.size });
  }
  const hide = !list.length || current() === rowsAt();
  if (hide && !pill.hidden) ignoreTapsOn(pill); // it may go just as you tap it
  pill.hidden = hide;
  document.body.classList.toggle("has-pill", !hide);
  if (hide) return;
  const sum = (key) => list.reduce((n, t) => n + t[key], 0);
  const percent = sum("total") ? Math.floor((sum("sent") / sum("total")) * 100) : 0;
  pill.style.setProperty("--pct", percent);
  $("#live-pill-text").textContent = list.length === 1 ? list[0].text : `${list.length} transfers`;
  $("#live-pill-percent").textContent = list.every((t) => t.waiting) ? "" : `${percent}%`;
}

const mark = (el, on) => (on ? el.setAttribute("aria-current", "page") : el.removeAttribute("aria-current"));

// ------------------------------------------------------------------- wiring

window.addEventListener("ot-moving", renderPill);
pill.addEventListener("click", () => {
  scrolled[rowsAt()] = 0; // what's moving is at the top
  go(rowsAt());
  $("#main").focus({ preventScroll: true }); // the pill is gone now
});
wrap.addEventListener("click", (event) => {
  const item = event.target.closest(".dock-item");
  if (!item || event.metaKey || event.ctrlKey) return;
  event.preventDefault();
  if (item.dataset.go === current()) window.scrollTo({ top: 0, behavior: "smooth" });
  else go(item.dataset.go);
});
for (const [id, extra] of Object.entries(EXTRAS)) {
  // A second press puts you back where you were.
  $(extra.button).addEventListener("click", () => (id === current() ? history.back() : go(id)));
}
window.addEventListener("popstate", () => show(wanted()));
window.addEventListener("hashchange", () => show(wanted()));

// "/" searches: the search boxes are on Recent, so go there before app.js looks for one.
document.addEventListener(
  "keydown",
  (event) => {
    const typing = event.target.closest?.("input, textarea, select, [contenteditable]");
    if (event.key !== "/" || typing || event.ctrlKey || event.metaKey || event.altKey) return;
    if (main.hidden || document.querySelector("dialog[open]") || current() === "clipboard") return;
    if (state.info.owner) go("recent");
  },
  true,
);

// Sections appear and go as devices and files do; follow them.
const watcher = new MutationObserver(render);
for (const selector of ["#main-view", "#shelf-section", "#watch-section", "#clipboard-section", "#activity", "#transfers", "#history-section"]) {
  const el = $(selector);
  if (el) watcher.observe(el, { attributes: true, attributeFilter: ["hidden"] });
}
// Files just chosen, dropped, pasted or shared from another app: Send is where you say who gets them.
let staged = false;
new MutationObserver(() => {
  const now = document.body.classList.contains("has-send-bar");
  if (now && !staged) go("send");
  staged = now;
}).observe(document.body, { attributes: true, attributeFilter: ["class"] });

// A visitor's browser has only its own files: they stay with Send, on one page.
if (!state.info.owner) for (const id of ["#activity", "#transfers", "#library", "#history-section"]) $(id).dataset.in = "send";

show(wanted());
