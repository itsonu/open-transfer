// Open Transfer — the Shelf: files on this device that the paired devices you choose can
// open where they are, and the ones those devices let this one open. Nothing is copied.
// Only on the owner's own window. Used by app.js.

import { dragToClose } from "./device.js";
import { $, api, formatBytes, h, icon, plural, state, toast } from "./lib.js";
import { closePreview, isVideo, openPreview, openSheet } from "./media.js";
import { deviceIcon, openAddDevice } from "./nearby.js";

const shelf = {
  mine: [], // { id, name, size, url, allowed: [device], open: [device], missing, … }
  theirs: [], // the same, with `from` (its device) and `asleep`
  devices: [], // every paired device, here or not: { id, name, … }
  sig: "",
  show: "", // on a phone, one half at a time: mine or theirs
  viewing: null, // another device's file, open in the viewer
};
let ctx = { requestPoll: () => {}, thumb: () => null };

const dialog = $("#shelf-dialog");
const sheet = { files: [], adding: false, chosen: new Set(), saving: Promise.resolve() };

const nativeApp = () => window.OpenTransferAndroid;
const canPick = () => Boolean(state.info.local_pick || nativeApp()?.pickShelf);
const failed = (err) => toast(err.message, { tone: "error", icon: "alert" });
const count = (n) => `${n} ${plural(n, "device")}`;

/** "Pixel 8", "Pixel 8 and Galaxy Tab", "3 devices". */
function names(ids) {
  const known = shelf.devices.filter((d) => ids.includes(d.id)).map((d) => d.name);
  return known.length > 2 ? count(known.length) : known.join(" and ");
}

export async function refreshShelf() {
  if (!state.info.owner) return;
  let data;
  try {
    ({ data } = await api("/api/shelf"));
  } catch {
    return; // the rest of the page works on; the next poll asks again
  }
  const sig = JSON.stringify(data);
  if (sig === shelf.sig) return;
  Object.assign(shelf, { sig, mine: data.files, theirs: data.nearby, devices: data.devices });
  render();
  renderSheet();
  closeEnded();
}

/** Off means off: a file that may not be opened any more closes, and says why. */
function closeEnded() {
  const was = shelf.viewing;
  if (!was || shelf.theirs.some((f) => f.url === was.url)) return;
  const changed = shelf.theirs.some((f) => f.id === was.id);
  closePreview();
  toast(changed ? `“${was.name}” changed. Open it again.` : `“${was.name}” isn’t on ${was.from.name}’s Shelf for you any more.`, { icon: "shelf", duration: 6000 });
}

// ------------------------------------------------------------------ lists

const thumbs = new Map(); // kept over redraws, or a video's first frame is fetched each time

function thumbOf(file, url) {
  const key = `${file.url}#${file.version}`;
  if (!thumbs.has(key)) thumbs.set(key, ctx.thumb(file, url));
  return thumbs.get(key);
}

/** A row with one button. The button covers the row (dock.css), so a tap anywhere presses it. */
const row = (file, thumb, sub, button, extra = "") =>
  h(
    "li",
    { class: `row${extra}` },
    thumb,
    h("div", { class: "row-main" }, h("span", { class: "row-title", title: file.name }, file.name), sub),
    button,
  );

const sub = (text, extra = "") => h("span", { class: `row-sub${extra}` }, text);

function myRow(file) {
  if (file.missing) {
    return row(file, thumbOf(file, null), sub("Missing. It was moved or deleted.", " is-missing"), h("button", { class: "btn btn-tinted btn-small", type: "button", "aria-label": `Remove: ${file.name}`, dataset: { key: file.id }, onclick: () => takeOff(file) }, "Remove"));
  }
  const who = file.open.length
    ? sub(`Open on ${names(file.open)}`, " is-open")
    : sub(file.allowed.length ? names(file.allowed) : "No devices yet");
  return row(file, thumbOf(file, file.url), who, h("button", { class: "icon-btn row-cover", type: "button", "aria-label": `Details: ${file.name}`, dataset: { key: file.id }, onclick: () => openDetails(file) }, icon("right")));
}

function theirRow(file) {
  const label = isVideo(file) ? "Play" : "Open";
  // No picture: reading one would be a read, and say "Open on…" over there.
  return row(
    file,
    thumbOf(file, null),
    sub(formatBytes(file.size)),
    !file.asleep && h("button", { class: "btn btn-tinted btn-small row-cover", type: "button", "aria-label": `${label}: ${file.name}`, dataset: { key: file.url }, onclick: () => view(file) }, label),
    file.asleep ? " is-asleep" : "",
  );
}

function render() {
  const { mine, theirs } = shelf;
  // Nothing of its own and something to open: a phone starts with that.
  shelf.show ||= mine.length || !theirs.length ? "" : "theirs";
  $("#shelf-section").hidden = false;
  $("#shelf-section").dataset.show = shelf.show || "mine";
  for (const b of $("#shelf-show").children) b.setAttribute("aria-pressed", String(b.dataset.show === (shelf.show || "mine")));
  $("#shelf-add").hidden = !canPick();
  $("#shelf-mine-none").hidden = mine.length > 0;
  $("#shelf-theirs-none").hidden = theirs.length > 0;
  $("#shelf-mine").hidden = !mine.length;

  const live = new Set([...mine, ...theirs].map((f) => `${f.url}#${f.version}`));
  for (const key of thumbs.keys()) if (!live.has(key)) thumbs.delete(key);
  const focused = $("#shelf-section").contains(document.activeElement) && document.activeElement.dataset.key;
  $("#shelf-mine").replaceChildren(...[...mine].reverse().map(myRow)); // the newest first
  const groups = Map.groupBy ? Map.groupBy(theirs, (f) => f.from.id) : groupBy(theirs);
  $("#shelf-theirs").replaceChildren(
    ...[...groups.values()].map((files) =>
      h(
        "section",
        {},
        h("h3", {}, `${files[0].from.name}${files[0].asleep ? " · Asleep" : ""}`),
        h("ul", { class: "list card" }, ...files.map(theirRow)),
      ),
    ),
  );
  if (focused) [...$("#shelf-section").querySelectorAll("[data-key]")].find((el) => el.dataset.key === focused)?.focus();
}

function groupBy(files) {
  const groups = new Map();
  for (const f of files) groups.set(f.from.id, [...(groups.get(f.from.id) || []), f]);
  return groups;
}

// ------------------------------------------------------------------- open

function view(file) {
  const urlFor = (f, inline) => `${f.url}${inline ? "" : f.url.includes("?") ? "&save=1" : "?save=1"}`;
  openPreview([file], 0, { urlFor, paused: file.from && paused });
  shelf.viewing = file.from ? file : null;
}

/** Why another device's file can't be read right now, when it will be again; otherwise "". */
async function paused(file) {
  try {
    const res = await fetch(file.url, { headers: { Range: "bytes=0-0" } });
    if (res.ok) return void res.body?.cancel();
    const { code } = (await res.json()).error;
    if (code === "busy") return `Paused. ${file.from.name} is busy.`;
    if (["asleep", "unreachable"].includes(code)) return `Paused. ${file.from.name} is asleep.`;
  } catch {
    return ""; // this app itself is gone: the page says so
  }
  refreshShelf(); // taken off, or changed: closes it
  return "";
}

// ------------------------------------------------- put on, and who can open

/** Ask which devices can open ``files``, just put on the Shelf for nobody. */
function askWho(files) {
  const last = shelf.mine.findLast?.((f) => f.allowed.length && !files.some((n) => n.id === f.id));
  Object.assign(sheet, { files, adding: true, chosen: new Set(last?.allowed) });
  renderSheet();
  openSheet(dialog);
}

function openDetails(file) {
  Object.assign(sheet, { files: [file], adding: false, chosen: new Set(file.allowed) });
  renderSheet();
  openSheet(dialog);
}

function renderSheet() {
  const { files, adding, chosen } = sheet;
  if (!files.length) return;
  const [file] = files;
  const size = formatBytes(files.reduce((n, f) => n + f.size, 0));
  const what = files.length > 1 ? `${files.length} files` : file.name;
  $("#shelf-title").textContent = adding ? "Put on Shelf" : file.name;
  $("#shelf-note").textContent = adding ? `${what} · ${size}` : `${size} · on your Shelf`;
  $("#shelf-who").textContent = adding ? "Which devices can open it" : "Who can open it";
  const list = $("#shelf-devices");
  const any = shelf.devices.length > 0;
  $("#shelf-who").hidden = list.hidden = $("#shelf-awake").hidden = !any;
  $("#shelf-pair").hidden = any;
  const sig = JSON.stringify([files.map((f) => f.id), adding, shelf.devices]);
  if (list.dataset.sig !== sig) {
    list.dataset.sig = sig; // redrawn only for another file or device: a switch keeps its place
    list.replaceChildren(
      ...shelf.devices.map((d) =>
        h(
          "label",
          { class: "row switch-row" },
          icon(deviceIcon(d)),
          h("span", { class: "row-title" }, d.name),
          h("input", { type: "checkbox", role: "switch", checked: chosen.has(d.id), onchange: (event) => choose(d.id, event.target) }),
        ),
      ),
    );
  }
  const ok = $("#shelf-ok");
  ok.hidden = !adding || !any;
  ok.disabled = !chosen.size;
  ok.textContent = chosen.size ? `Share with ${names([...chosen])}` : `Choose who can open ${files.length > 1 ? "them" : "it"}`;
  $("#shelf-more").hidden = adding;
}

const save = (files, devices) => api("/api/shelf/devices", { method: "PUT", json: { files: files.map((f) => f.id), devices } });

function choose(id, box) {
  const { files, adding, chosen } = sheet;
  if (box.checked) chosen.add(id);
  else chosen.delete(id);
  if (adding) return renderSheet();
  // One after the other: an older choice must never land after a newer one.
  const devices = [...chosen];
  sheet.saving = sheet.saving.then(() => save(files, devices)).then(ctx.requestPoll, (err) => {
    if (box.checked) chosen.delete(id);
    else chosen.add(id);
    box.checked = !box.checked;
    failed(err);
  });
}

async function share() {
  const { files, chosen } = sheet;
  const ok = $("#shelf-ok");
  ok.disabled = true;
  try {
    await save(files, [...chosen]);
  } catch (err) {
    ok.disabled = false;
    return failed(err);
  }
  sheet.adding = false; // theirs now: closing the sheet keeps them
  dialog.close();
  toast(`On your Shelf. ${names([...chosen])} can open ${files.length > 1 ? "them" : "it"}.`, { icon: "shelf" });
  shelf.show = "mine";
  shelf.sig = "";
  ctx.requestPoll();
}

const drop = (file) => api(`/api/shelf/${file.id}`, { method: "DELETE" });

async function takeOff(file) {
  try {
    await drop(file);
    toast(`Took “${file.name}” off your Shelf`, { icon: "shelf" });
  } catch (err) {
    failed(err);
  }
  ctx.requestPoll();
}

/** The sheet closed. Files just chosen and not shared don't stay. */
async function closed() {
  const { files, adding } = sheet;
  sheet.files = [];
  if (!adding) return;
  await Promise.allSettled(files.filter((f) => f.new).map(drop));
  ctx.requestPoll();
}

async function pick() {
  const btn = $("#shelf-add");
  btn.disabled = true;
  try {
    if (nativeApp()?.pickShelf) nativeApp().pickShelf(); // answers with "ot-shelf-picked"
    else picked((await api("/api/shelf/pick", { method: "POST", timeout: 600_000 })).data);
  } catch (err) {
    failed(err);
  } finally {
    btn.disabled = false;
  }
}

function picked(answer) {
  if (answer.error) failed({ message: answer.message || "That file can’t go on the Shelf. Try one stored on this device." });
  if (answer.files?.length) askWho(answer.files);
}

/** Put a received file on the Shelf, or show who can open it when it's there. */
export async function putOnShelf(file) {
  try {
    const { data } = await api("/api/shelf", { method: "POST", json: { name: file.name } });
    await refreshShelf(); // its devices, for the sheet
    if (data.allowed.length) openDetails(data);
    else askWho([data]);
  } catch (err) {
    failed(err);
  }
}

export function initShelf(context) {
  ctx = context;
  if (!state.info.owner) return;
  render();
  $("#shelf-add").addEventListener("click", pick);
  $("#shelf-show").addEventListener("click", (event) => {
    if (!event.target.dataset.show) return;
    shelf.show = event.target.dataset.show;
    render();
  });
  $("#shelf-ok").addEventListener("click", share);
  $("#shelf-open").addEventListener("click", () => {
    const [file] = sheet.files;
    view(file);
  });
  $("#shelf-remove").addEventListener("click", () => {
    const [file] = sheet.files;
    dialog.close();
    takeOff(file);
  });
  $("#shelf-pair button").addEventListener("click", () => {
    dialog.close();
    openAddDevice();
  });
  dialog.addEventListener("close", closed);
  dialog.addEventListener("click", (event) => event.target === dialog && dialog.close());
  $("#preview-dialog").addEventListener("close", () => (shelf.viewing = null));
  dragToClose(dialog);
  window.addEventListener("ot-shelf-picked", (event) => picked(event.detail));
}
