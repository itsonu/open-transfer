// Open Transfer — client
// Plain ES modules, no build step. This file: views · connection & polling ·
// file list · shared-folder uploads · drag/drop/paste · PIN · boot.
// lib.js has the helpers, nearby.js the devices, sending and pairing.

import { $, addHistory, api, can, chunkLimits, copyText, formatBytes, forgetUpload, formatDuration, guessKind, h, icon, plural, pushSample, relativeTime, resumableId, setLockHandler, shouldChunk, sparklineSVG, stamp, state, toast, uploadParallel } from "./lib.js";
import { initActivity, showActivity } from "./activity.js";
import { initClipboard, readClipboard } from "./clipboard.js";
import { initDevice } from "./device.js";
import { initSync } from "./sync.js";
import { initNotifications } from "./notify.js";
import { announceSelf, busy, confirmSensitive, fetchState, forgetDirectFile, initNearby, isDeviceMode, mesh, openAddDevice, stageFiles } from "./nearby.js";
import { canShareFiles, copyImage, initMedia, isImage, isVideo, openMenu, openPreview, openSheet, previewKind, shareFile, videoThumb } from "./media.js";
import { initShelf, putOnShelf, refreshShelf } from "./shelf.js";
import { initWatch, isShared, refreshWatch, renderWatch, toggleWatch } from "./watch.js";
import { collectDropped, tooBigToZip, zipFiles, zipName, zipParts } from "./zip.js";

const POLL_MS = 1500;
const POLL_BUSY_MS = 700;
const POLL_HIDDEN_MS = 10000;
const MAX_PARALLEL_UPLOADS = 3;
const THUMB_MAX_BYTES = 25_000_000;
const THUMB_MIME = new Set(["image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/bmp"]);
const FILTERS = {
  image: (f) => f.kind === "image",
  video: (f) => f.kind === "video",
  document: (f) => ["document", "spreadsheet", "presentation"].includes(f.kind),
  other: (f) => !["image", "video", "document", "spreadsheet", "presentation"].includes(f.kind),
};
const SORTS = {
  newest: (a, b) => b.modified - a.modified,
  name: (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: "base" }),
  size: (a, b) => b.size - a.size,
};
const KIND_ICON = {
  image: "image", video: "video", audio: "audio", archive: "archive", document: "doc",
  spreadsheet: "table", presentation: "slides", code: "code", app: "app", other: "file",
};

Object.assign(state, {
  files: [],
  etag: null,
  loaded: false,
  online: null,
  failures: 0,
  search: "",
  hidden: new Set(), // optimistically deleted names
  justAdded: new Set(), // names to highlight once they appear
  transfers: new Map(),
  pollTimer: 0,
  pollGeneration: 0,
  locked: false,
  sentInBatch: [], // names sent since the last "Sent N files" toast
  started: false,
  library: loadLibraryPrefs(), // { view: "list" | "grid", filter, sort }
  visible: [], // files in the list right now, in order (the preview steps through them)
  inbox: [], // a visitor's: files sent to this browser
});

function loadLibraryPrefs() {
  const defaults = { view: "list", filter: "all", sort: "newest" };
  try {
    const saved = JSON.parse(localStorage.getItem("ot-library") || "{}");
    return {
      view: saved.view === "grid" ? "grid" : "list",
      filter: saved.filter in FILTERS ? saved.filter : "all",
      sort: saved.sort in SORTS ? saved.sort : "newest",
    };
  } catch {
    return defaults; // storage blocked
  }
}

function saveLibraryPrefs() {
  try {
    localStorage.setItem("ot-library", JSON.stringify(state.library));
  } catch {
    /* storage blocked: the choice lasts until the page closes */
  }
}

// "owner": this device's own window — its received files.
// "shared": a visitor in shared-folder mode — the folder everyone sees.
// "inbox": a visitor — files that were sent to them.
const libraryMode = () => (state.info.owner ? "owner" : can("browse") ? "shared" : "inbox");
const inInbox = () => libraryMode() === "inbox";
const fileUrl = (name, inline = false) =>
  inInbox() ? `/api/inbox/files/${encodeURIComponent(name)}` : `/files/${encodeURIComponent(name)}${inline ? "?inline=1" : ""}`;
const nativeApp = () => window.OpenTransferAndroid;

// ------------------------------------------------------------------ views

function showView(name) {
  for (const id of ["lock-view", "main-view", "fatal-view"]) {
    $(`#${id}`).hidden = id !== `${name}-view`;
  }
}

function applyInfo(info) {
  state.info = info;
  for (const el of document.querySelectorAll(".device-name")) el.textContent = info.device;
  const authed = info.auth.authenticated;
  $("#connect-button").hidden = !authed;
  $("#pin-input").inputMode = info.auth.numeric ? "numeric" : "text";
  if (!authed) return;

  const mode = libraryMode();
  const deviceMode = isDeviceMode();
  $("#send-section").hidden = !(can("send") || can("upload"));
  $("#empty-connect").hidden = false;
  $("#drop-title-pointer").textContent = deviceMode ? "Choose files" : "Choose files to share";
  $("#drop-title-touch").textContent = deviceMode ? "Choose files" : "Share files";
  $("#send-section").classList.toggle("is-shared", !deviceMode);
  $("#send-folder").hidden = Boolean(nativeApp() && !nativeApp().pickFolder); // an older app can't pick one
  const hints = [];
  if (!deviceMode && !info.auth.required) hints.push("Everyone on this network with the link can see shared files.");
  const max = info.limits?.max_upload_size;
  if (max) hints.push(`Up to ${formatBytes(max)} per file.`);
  $("#drop-hint").textContent = hints.join(" ");
  showKeepPlace();
  renderWatch();
  $("#overlay-text").textContent = deviceMode ? "Drop to send" : `Drop to share with everyone`;
  $("#library-title").textContent = { owner: "Received", shared: "Shared files", inbox: "Sent to you" }[mode];
  $("#empty-title").textContent = mode === "shared" ? "No files yet" : "Nothing received yet";
  $("#empty-text").hidden = false;
  $("#empty-text").textContent =
    mode === "owner"
      ? `Files that people send to ${info.device} are saved in its Open Transfer folder and show up here.`
      : mode === "inbox"
        ? "Files that someone sends to this browser show up here, ready to save."
        : can("upload")
          ? `Files you send — or that others send to ${info.device} — will show up here.`
          : `Nothing is being shared from ${info.device} right now.`;
}

function showLock() {
  state.locked = true;
  state.online = null; // so unlocking shows "Connected" again
  stopPolling();
  showView("lock");
  $("#send-bar").hidden = true;
  setConnection("online", `Locked · ${state.info.device}`);
  $("#connect-button").hidden = true;
  requestAnimationFrame(() => $("#pin-input").focus());
}

/** Android blanks where a photo or video was taken unless the app may keep it. */
function showKeepPlace(answered = false) {
  const native = nativeApp();
  const row = $("#keep-place-row");
  row.hidden = !native?.mediaLocation || !isDeviceMode();
  if (row.hidden) return;
  $("#keep-place").checked = native.mediaLocation();
  if (answered && !native.mediaLocation()) toast("Android keeps them only with “Allow all”", { icon: "image" });
}

function enterMain() {
  state.locked = false;
  showView("main");
  if (libraryMode() === "inbox" && state.info.shared_folder) {
    // A shared folder in receive-only mode: say where files go.
    $("#receive-only").hidden = false;
  }
  if (!state.started) {
    state.started = true;
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) poll(true);
      if (!document.hidden) showKeepPlace(); // back from Android's settings
    });
    setInterval(updateRelativeTimes, 30_000);
    window.addEventListener("ot-native-share", () => takeShared());
    window.addEventListener("ot-folder-picked", (event) => takeFolder(event.detail));
    window.addEventListener("ot-media-location", () => showKeepPlace(true));
    $("#keep-place").addEventListener("change", (event) => {
      // On: Android asks (answering with "ot-media-location"). Off: only Android's settings can.
      if (event.target.checked) nativeApp().askMediaLocation();
      else nativeApp().openAppSettings();
      event.target.checked = nativeApp().mediaLocation();
    });
    announceSelf()
      .then(() => poll(true))
      .finally(() => takeShared());
    return;
  }
  poll(true);
}

// --------------------------------------------------- connection & polling

function setConnection(kind, text) {
  const el = $("#connection");
  el.dataset.state = kind;
  $("#connection-text").textContent = text;
}

function markOnline(online) {
  if (online === state.online) return;
  const wasOffline = state.online === false;
  state.online = online;
  if (online) {
    state.failures = 0;
    setConnection("online", state.info.owner ? "Ready" : `Connected to ${state.info.device}`);
    if (wasOffline) toast("Reconnected", { tone: "success", icon: "check" });
  } else {
    setConnection("offline", `${state.info.owner ? "Open Transfer isn’t answering" : `Can’t reach ${state.info.device}`}. Reconnecting…`);
  }
}

function stopPolling() {
  clearTimeout(state.pollTimer);
}

async function poll(immediate = false) {
  stopPolling();
  const generation = ++state.pollGeneration;
  if (immediate) await refresh();
  // A newer poll() started while we awaited, or the page locked: let it own the timer.
  if (generation !== state.pollGeneration || state.locked) return;
  const delay = document.hidden
    ? POLL_HIDDEN_MS
    : state.online === false
      ? Math.min(1000 * 2 ** state.failures, 10_000)
      : busy()
        ? POLL_BUSY_MS
        : POLL_MS;
  state.pollTimer = setTimeout(() => poll(true), delay);
}

async function refresh() {
  try {
    await fetchState();
    if (libraryMode() !== "inbox") {
      const headers = state.etag ? { "If-None-Match": `"${state.etag}"` } : {};
      const result = await api("/api/files", { headers });
      if (!result.notModified) {
        state.files = result.data.files;
        state.totalSize = result.data.total_size;
        state.etag = (result.res.headers.get("ETag") || "").replace(/^W\//, "").replace(/"/g, "") || null;
        const names = new Set(state.files.map((f) => f.name));
        for (const name of state.hidden) if (!names.has(name)) state.hidden.delete(name);
        renderFiles();
      }
    }
    if ((await refreshWatch()) && !inInbox()) renderFiles(); // rows say what's shared to watch
    await refreshShelf();
    markOnline(true);
    if (!$("#fatal-view").hidden) showView("main");
  } catch (err) {
    if (err.status === 401) return;
    state.failures += 1;
    markOnline(false);
    if (!state.loaded && !mesh.data && state.failures >= 2) {
      showView("fatal");
      $("#fatal-text").textContent = err.status
        ? err.message
        : "Make sure Open Transfer is still running and that you’re on the same Wi-Fi network.";
    }
  }
}

// -------------------------------------------------------------- file list

const rows = new Map(); // name -> { el, sig }

// Files received straight from another browser live in this page (a blob: URL).
const urlFor = (file, inline = false) => file.url || fileUrl(file.name, inline);

/** A visitor's list: files sent to this browser. */
function showInbox() {
  const files = state.inbox;
  const sig = JSON.stringify(files.map((f) => [f.name, f.size, f.modified, f.url]));
  if (sig === state.inboxSig) return;
  state.inboxSig = sig;
  window.dispatchEvent(new CustomEvent("ot-history")); // Activity leaves out what's listed here
  state.files = files;
  renderFiles();
}

/** A file's picture: its thumbnail, a video's first frame, or an icon for its kind. */
function fileThumb(file, url = urlFor(file, true)) {
  const thumb = h("span", { class: "thumb", "aria-hidden": "true" }, icon(KIND_ICON[file.kind] || "file"));
  thumb.style.setProperty("--kind", `var(--k-${file.kind})`);
  if (!url) return thumb; // just the icon
  if (THUMB_MIME.has(file.mime) && file.size <= THUMB_MAX_BYTES) {
    const img = h("img", { src: url, alt: "", loading: "lazy", decoding: "async" });
    img.addEventListener("load", () => img.classList.add("is-loaded"), { once: true });
    img.addEventListener("error", () => img.remove(), { once: true });
    thumb.append(img);
  } else if (isVideo(file)) {
    thumb.append(videoThumb(url, file) ?? "");
  }
  return thumb;
}

function buildFileRow(file) {
  const href = urlFor(file);
  const previewable = Boolean(previewKind(file));
  const thumb = fileThumb(file);
  if (previewable) thumb.classList.add("thumb-link");
  if (previewable) thumb.addEventListener("click", () => showPreview(file, row.querySelector(".row-more")));
  const sub = h("span", { class: "row-sub" });
  if (file.direct) sub.dataset.direct = "1";
  const owner = libraryMode() === "owner";
  const openNative = nativeApp()?.openFile && owner;
  const local = owner && state.info.local_open; // it's already on this computer: nothing to download
  const playable = ["video", "audio"].includes(previewKind(file));
  const copyable = file.mime === "text/plain" && file.size <= COPYABLE_TEXT_BYTES && file.name.toLowerCase().endsWith(".txt");
  const actions = h(
    "div",
    { class: "row-actions" },
    copyable &&
      h(
        "button",
        {
          class: "icon-btn",
          type: "button",
          "aria-label": `Copy ${file.name}`,
          title: "Copy text",
          onclick: async (event) => {
            const btn = event.currentTarget;
            btn.disabled = true;
            await copyFileText(file);
            btn.disabled = false;
          },
        },
        icon("copy"),
      ),
    playable &&
      h("button", { class: "icon-btn is-accent", type: "button", "aria-label": `Play ${file.name}`, title: "Play", onclick: (event) => showPreview(file, event.currentTarget) }, icon("play")),
    openNative
      ? h("button", { class: "icon-btn is-accent", type: "button", "aria-label": `Open ${file.name}`, title: "Open", onclick: () => nativeApp().openFile(file.name) }, icon("file"))
      : local
        ? h("button", { class: "icon-btn", type: "button", "aria-label": `Show ${file.name} in its folder`, title: "Show in folder", onclick: () => localAction(file, "reveal") }, icon("folder"))
        : h("a", { class: `icon-btn${playable ? "" : " is-accent"}`, href, download: file.name, "aria-label": `Download ${file.name}`, title: "Download" }, icon("download")),
    (can("delete") || inInbox()) &&
      h(
        "button",
        { class: "icon-btn is-danger", type: "button", "aria-label": `Delete ${file.name}`, title: "Delete", onclick: () => deleteFile(file, row) },
        icon("trash"),
      ),
    h(
      "button",
      {
        class: "icon-btn row-more",
        type: "button",
        "aria-label": `More actions for ${file.name}`,
        "aria-haspopup": "menu",
        "aria-expanded": "false",
        title: "More",
        onclick: (event) => openMenu(fileActions(file, row), { at: event.currentTarget, label: `Actions for ${file.name}` }),
      },
      icon("more"),
    ),
  );
  const row = h(
    "li",
    { class: "row file-row", dataset: { name: file.name } },
    thumb,
    h("div", { class: "row-main" }, h("a", { class: "row-title", href: previewable ? urlFor(file, true) : href, download: !previewable && file.name, title: file.name }, file.name), sub),
    actions,
  );
  // A tap on the name shows the file; only one this page can't show is opened or saved.
  if (previewable || openNative || local) {
    row.querySelector(".row-title").addEventListener("click", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey) return;
      event.preventDefault();
      if (previewable) showPreview(file, event.currentTarget);
      else if (openNative) nativeApp().openFile(file.name);
      else localAction(file, "open");
    });
  }
  if (file.direct) {
    for (const link of row.querySelectorAll("a[download]")) {
      link.addEventListener("click", () => {
        file.saved = true;
        updateRowTime(row);
      });
    }
  }
  row.addEventListener("contextmenu", (event) => {
    if (event.target.closest("input, textarea")) return;
    event.preventDefault();
    openMenu(fileActions(file, row), { at: { x: event.clientX, y: event.clientY }, opener: row.querySelector(".row-more"), label: `Actions for ${file.name}` });
  });
  row._file = file;
  updateRowTime(row);
  if (file.mime === "text/plain" && file.size <= TEXT_PEEK_BYTES && file.name.toLowerCase().endsWith(".txt")) peekText(file, row);
  return row;
}

/** A short text someone sent: its first line under the name, and Open link when it holds one. */
async function peekText(file, row) {
  let text;
  try {
    text = await (await fetch(urlFor(file))).text();
  } catch {
    return;
  }
  const first = text.split("\n").map((line) => line.trim()).find(Boolean);
  if (!first) return;
  row.querySelector(".row-sub").before(h("span", { class: "row-text", title: first }, first));
  const url = webLink(text);
  if (url) {
    const open = h("a", { class: "icon-btn is-accent", href: url, target: "_blank", rel: "noopener noreferrer", "aria-label": `Open link in ${file.name}`, title: url }, icon("link"));
    row.querySelector(".row-actions").prepend(open);
  }
}

/** The first http(s) address in ``text`` (never javascript:, file: or the like). */
function webLink(text) {
  for (const word of text.split(/\s+/)) {
    try {
      const url = new URL(word);
      if (url.protocol === "http:" || url.protocol === "https:") return url.href;
    } catch {
      /* not an address */
    }
  }
  return null;
}

function showPreview(file, trigger) {
  const list = state.visible.length ? state.visible : [file];
  const index = Math.max(0, list.findIndex((f) => f.name === file.name));
  openPreview(list, index, { urlFor, trigger, otherWay });
}

/** For a received file this page can't play: the app that opens it on this device. */
function otherWay(file) {
  if (libraryMode() !== "owner") return null;
  const run = nativeApp()?.openFile ? () => nativeApp().openFile(file.name) : state.info.local_open && (() => localAction(file, "open"));
  return run ? { label: "Open in another app", icon: "video", run } : null;
}

const COPYABLE_TEXT_BYTES = 200000;
const TEXT_PEEK_BYTES = 4096; // received texts this short show their first line in the list

async function copyFileText(file) {
  try {
    const res = await fetch(urlFor(file));
    const text = await res.text();
    const ok = await copyText(text.slice(0, COPYABLE_TEXT_BYTES));
    toast(ok ? "Copied to clipboard" : "Couldn’t copy — open the file and copy manually", { icon: "copy" });
  } catch {
    toast("Couldn’t copy — open the file and copy manually", { tone: "error", icon: "alert" });
  }
}

function linkFor(file) {
  // Owners share their LAN address so the link works on other devices.
  const base = state.info.owner && state.info.share_url ? state.info.share_url : location.origin;
  return new URL(urlFor(file), base).href;
}

async function localAction(file, action) {
  try {
    await api(`/api/files/${encodeURIComponent(file.name)}/${action}`, { method: "POST" });
  } catch (err) {
    toast(err.message, { tone: "error", icon: "alert" });
  }
}

/** The quick-actions menu for a file row: only what works here, for this file. */
function fileActions(file, row) {
  const kind = previewKind(file);
  const owner = libraryMode() === "owner";
  const native = nativeApp()?.openFile && owner;
  const items = [];
  if (kind) items.push({ label: "Preview", icon: "eye", run: () => showPreview(file, row.querySelector(".row-more")) });
  if (native) items.push({ label: "Open", icon: "file", run: () => nativeApp().openFile(file.name) });
  else if (owner && state.info.local_open && file.kind !== "app") items.push({ label: "Open", icon: "file", run: () => localAction(file, "open") });
  if (owner && state.info.local_open) items.push({ label: "Show in folder", icon: "folder", run: () => localAction(file, "reveal") });
  if (owner && isVideo(file)) items.push({ label: isShared(file) ? "Stop sharing to watch" : "Share to watch", icon: "eye", run: () => toggleWatch(file) });
  if (owner) items.push({ label: "Put on Shelf…", icon: "shelf", run: () => putOnShelf(file) });
  if (kind === "text" && file.size <= COPYABLE_TEXT_BYTES) items.push({ label: "Copy text", icon: "copy", run: () => copyFileText(file) });
  if (isImage(file) && navigator.clipboard?.write) {
    items.push({
      label: "Copy image",
      icon: "image",
      run: async () => toast((await copyImage(urlFor(file, true))) ? "Image copied" : "Couldn’t copy the image", { icon: "copy" }),
    });
  }
  if (!file.direct) {
    items.push({ label: "Copy link", icon: "link", run: async () => toast((await copyText(linkFor(file))) ? "Link copied" : "Couldn’t copy the link", { icon: "link" }) });
  }
  items.push({
    label: "Save",
    icon: "download",
    run: () => {
      const a = h("a", { href: urlFor(file), download: file.name });
      document.body.append(a);
      a.click();
      a.remove();
      if (file.direct) {
        file.saved = true;
        updateRowTime(row);
      }
    },
  });
  // Android's WebView has no navigator.share: the app opens the system Sharesheet.
  if (native && nativeApp().shareFile) items.push({ label: "Share…", icon: "share", run: () => nativeApp().shareFile(file.name) });
  else if (canShareFiles()) items.push({ label: "Share…", icon: "share", run: () => shareFile(urlFor(file), file) });
  if (can("delete") || inInbox()) items.push({ label: "Delete", icon: "trash", danger: true, run: () => deleteFile(file, row) });
  return items;
}

function updateRowTime(row) {
  const f = row._file;
  const where = f.direct ? (f.saved ? " · saved" : " · in this browser — save it") : isShared(f) ? " · shared to watch" : "";
  row.querySelector(".row-sub").textContent = `${formatBytes(f.size)} · ${relativeTime(f.modified)}${where}`;
}

function updateRelativeTimes() {
  for (const { el } of rows.values()) updateRowTime(el);
  const latest = $("#latest .row");
  if (latest) updateRowTime(latest);
}

/** On Send: the newest file that arrived, one tap from opening it. The rest are in Activity. */
function renderLatest(files) {
  const box = $("#latest");
  const file = libraryMode() === "owner" && files.reduce((a, b) => (a && a.modified >= b.modified ? a : b), null);
  box.hidden = !file;
  const sig = file ? `${file.name}:${file.size}:${file.modified}` : "";
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  if (!file) return void box.replaceChildren();
  const kind = previewKind(file);
  const open = (event) => {
    if (kind) openPreview([file], 0, { urlFor, trigger: event.currentTarget, otherWay });
    else if (nativeApp()?.openFile) nativeApp().openFile(file.name);
    else if (state.info.local_open && file.kind !== "app") localAction(file, "open");
    else {
      showActivity("received"); // nothing here opens it: show it in the list
      location.hash = "recent";
    }
  };
  const label = kind === "video" || kind === "audio" ? "Play" : "Open";
  const row = h(
    "div",
    { class: "row" },
    fileThumb(file),
    h("span", { class: "row-main" }, h("span", { class: "row-title", title: file.name }, file.name), h("span", { class: "row-sub" })),
    h("button", { class: "btn btn-tinted btn-small", type: "button", "aria-label": `${label} ${file.name}`, onclick: open }, label),
  );
  row._file = file;
  updateRowTime(row);
  box.replaceChildren(row);
}

function renderFiles() {
  const list = $("#file-list");
  if (!state.loaded) {
    list.replaceChildren();
    list.setAttribute("aria-busy", "false");
    state.loaded = true;
  }
  const all = state.files.filter((f) => !state.hidden.has(f.name));
  const term = state.search.trim().toLowerCase();
  const { view, filter, sort } = state.library;
  const kindOk = FILTERS[filter] || (() => true);
  const visible = all.filter((f) => kindOk(f) && (!term || f.name.toLowerCase().includes(term))).sort(SORTS[sort] || SORTS.newest);
  state.visible = visible;
  const allNames = new Set(all.map((f) => f.name));

  let cursor = list.firstElementChild;
  for (const file of visible) {
    const sig = `${file.size}:${file.modified}:${isShared(file)}`;
    let entry = rows.get(file.name);
    if (!entry || entry.sig !== sig) {
      const el = buildFileRow(file);
      if (entry) {
        if (cursor === entry.el) cursor = el; // keep our place in the list
        entry.el.replaceWith(el);
      }
      entry = { el, sig };
      rows.set(file.name, entry);
      if (state.justAdded.delete(file.name)) el.classList.add("is-new");
      else if (state.renderedOnce) el.classList.add("is-entering");
    }
    if (entry.el !== cursor) list.insertBefore(entry.el, cursor);
    else cursor = cursor.nextElementSibling;
  }
  // Anything after the cursor is no longer visible.
  const visibleNames = new Set(visible.map((f) => f.name));
  for (const [name, entry] of rows) {
    if (!visibleNames.has(name) && !entry.el.classList.contains("is-leaving")) entry.el.remove();
    if (!allNames.has(name) && !entry.el.classList.contains("is-leaving")) rows.delete(name);
  }
  state.renderedOnce = true;

  const total = all.reduce((sum, f) => sum + f.size, 0);
  $("#library-meta").textContent = all.length ? `${plural(all.length, "item")} · ${formatBytes(total)}` : "";
  $("#empty").hidden = all.length > 0;
  renderLatest(all);
  list.hidden = visible.length === 0;
  list.classList.toggle("is-grid", view === "grid");
  const narrowed = Boolean(term) || filter !== "all";
  $("#no-results").hidden = !(narrowed && all.length && visible.length === 0);
  $("#no-results-text").replaceChildren(
    term ? "No files match “" : "No files of that kind yet.",
    ...(term ? [h("span", { id: "no-results-term" }, state.search.trim()), "”."] : []),
  );
  $("#library-controls").hidden = all.length < 2;
  $("#view-list").setAttribute("aria-pressed", String(view === "list"));
  $("#view-grid").setAttribute("aria-pressed", String(view === "grid"));
  $("#library-filter").value = filter;
  $("#library-sort").value = sort;
  $("#search-wrap").hidden = all.length < 6 && !term;
  const download = $("#download-all");
  download.hidden = all.length < 2 || (term && visible.length === 0);
  const query = term ? visible.map((f) => `name=${encodeURIComponent(f.name)}`).join("&") : "";
  download.href = inInbox() ? "/api/inbox/archive" : `/api/archive${query ? `?${query}` : ""}`;
  download.querySelector("span").textContent = term ? `Download ${visible.length}` : "Download all";
}

async function deleteFile(file, row) {
  if (state.hidden.has(file.name)) return; // already being deleted (double click)
  state.hidden.add(file.name);
  row.classList.add("is-leaving");
  const timer = setTimeout(() => {
    row.remove();
    if (rows.get(file.name)?.el === row) rows.delete(file.name);
    renderFiles();
  }, 260);
  try {
    if (file.direct) {
      forgetDirectFile(file.name);
      toast(`Removed “${file.name}”`, { icon: "trash" });
      return;
    }
    if (inInbox()) {
      await api(`/api/inbox/files/${encodeURIComponent(file.name)}`, { method: "DELETE" });
      mesh.etag = null;
      toast(`Removed “${file.name}”`, { icon: "trash" });
      return;
    }
    const { data } = await api(`/api/files/${encodeURIComponent(file.name)}`, { method: "DELETE" });
    state.etag = null;
    toast(`Deleted “${file.name}”`, {
      icon: "trash",
      duration: Math.max(3000, Math.min(8000, data.undo_seconds * 1000 - 2000)),
      action: { label: "Undo", run: () => restoreFile(data.undo_token, file.name) },
    });
  } catch (err) {
    clearTimeout(timer);
    state.hidden.delete(file.name);
    row.classList.remove("is-leaving");
    renderFiles();
    toast(err.status === 404 ? `“${file.name}” was already removed.` : err.message, { tone: "error", icon: "alert" });
    if (err.status === 404) poll(true);
  }
}

async function restoreFile(token, name) {
  try {
    const { data } = await api(`/api/trash/${encodeURIComponent(token)}/restore`, { method: "POST" });
    state.hidden.delete(name);
    state.justAdded.add(data.file.name);
    state.etag = null;
    await poll(true);
    toast(`Restored “${data.file.name}”`, { tone: "success", icon: "check" });
  } catch (err) {
    toast(err.message, { tone: "error", icon: "alert" });
  }
}

// ---------------------------------------------------------------- uploads

let transferSeq = 0;
let renderQueued = false;

function pastedName(file, source) {
  const name = file.name || "Untitled";
  if (source === "paste" && /^image\.\w+$/i.test(name)) {
    const stamp = new Date().toISOString().slice(0, 19).replace("T", " ").replace(/:/g, ".");
    return `Pasted image ${stamp}.${name.split(".").pop()}`;
  }
  return name;
}

function enqueueFiles(fileList, { source = "picker" } = {}) {
  const files = [...fileList];
  if (!files.length) return;
  if (isDeviceMode()) {
    if (!can("send")) {
      toast("Sending files is turned off on this device.", { tone: "error", icon: "alert" });
      return;
    }
    stageFiles(files.map((f) => (pastedName(f, source) === f.name ? f : new File([f], pastedName(f, source), { type: f.type }))));
    return;
  }
  if (!can("upload")) {
    toast("Sending files is turned off on this computer.", { tone: "error", icon: "alert" });
    return;
  }
  const max = state.info.limits?.max_upload_size || 0;
  for (const file of files) {
    const name = pastedName(file, source);
    const t = { id: ++transferSeq, file, name, size: file.size, loaded: 0, state: "queued", speed: 0, error: "" };
    if (max && file.size > max) {
      t.state = "error";
      t.error = `Larger than the ${formatBytes(max)} limit`;
      t.fatal = true;
    }
    state.transfers.set(t.id, t);
    t.el = buildTransferRow(t);
    $("#transfer-list").append(t.el);
  }
  $("#transfers").hidden = false;
  pump();
  renderTransfers();
}

function pump() {
  let active = [...state.transfers.values()].filter((t) => t.state === "uploading").length;
  for (const t of state.transfers.values()) {
    if (active >= MAX_PARALLEL_UPLOADS) break;
    if (t.state === "queued") {
      startUpload(t);
      active += 1;
    }
  }
}

function startUpload(t) {
  Object.assign(t, { state: "uploading", loaded: 0, speed: 0, error: "", lastAt: performance.now(), lastLoaded: 0 });
  // Big files go chunk-by-chunk (2 MiB pieces, retried per chunk) so a Wi-Fi
  // hiccup loses one chunk instead of the whole file.
  if (shouldChunk(t.size)) {
    startChunkedUpload(t);
    return;
  }
  const xhr = new XMLHttpRequest();
  t.xhr = xhr;
  xhr.open("POST", "/api/files");
  xhr.responseType = "json";
  xhr.setRequestHeader("Accept", "application/json");
  xhr.setRequestHeader("Content-Type", "application/octet-stream");
  xhr.setRequestHeader("X-Filename", encodeURIComponent(t.name));
  xhr.upload.addEventListener("progress", (event) => {
    if (!event.lengthComputable) return;
    const now = performance.now();
    const dt = (now - t.lastAt) / 1000;
    if (dt >= 0.3) {
      const instant = (event.loaded - t.lastLoaded) / dt;
      t.speed = t.speed ? t.speed * 0.7 + instant * 0.3 : instant;
      t.lastAt = now;
      t.lastLoaded = event.loaded;
    }
    t.loaded = event.loaded;
    scheduleTransferRender();
  });
  xhr.addEventListener("load", () => {
    if (xhr.status === 201) {
      const saved = xhr.response?.files?.[0];
      t.state = "done";
      t.loaded = t.size;
      t.savedName = saved?.name || t.name;
      state.sentInBatch.push(t.savedName);
      state.justAdded.add(t.savedName);
      state.etag = null;
      setTimeout(() => removeTransfer(t), 3500);
      poll(true);
    } else {
      const err = xhr.response?.error;
      if (xhr.status === 401 && err?.code === "pin_required") showLock();
      t.state = "error";
      t.error = err?.message || `Upload failed (${xhr.status || "no response"}).`;
      t.fatal = [403, 413].includes(xhr.status) || err?.code === "invalid_name";
    }
    settle();
  });
  xhr.addEventListener("error", () => {
    t.state = "error";
    t.error = "Connection lost. Check your Wi-Fi and try again.";
    settle();
  });
  xhr.addEventListener("abort", () => {
    t.state = "canceled";
    removeTransfer(t);
    settle();
  });
  xhr.send(t.file);
}

async function startChunkedUpload(t) {
  // Big files go up in parallel chunks (3 in flight): a Wi-Fi hiccup loses
  // the in-flight pieces, not the whole file. Pausing aborts the workers but
  // keeps the upload id, so resuming continues where it stopped.
  t.uploadId = t.uploadId || resumableId(t.file);
  t.abort = new AbortController();
  t.samples = t.samples || [];
  const total = t.size;
  t.startedAt = t.startedAt || performance.now();
  try {
    const { size: chunkSize } = chunkLimits();
    const chunks = Math.max(1, Math.ceil(total / chunkSize));
    let lastAt = performance.now();
    let lastSent = 0;
    const { data } = await uploadParallel(
      "/api/files",
      {
        method: "POST", file: t.file, total, name: t.name, uploadId: t.uploadId,
        statusUrl: `/api/uploads/${encodeURIComponent(t.uploadId)}/status`,
        signal: t.abort.signal, concurrency: 3,
        onProgress: (sent) => {
          const now = performance.now();
          const dt = (now - lastAt) / 1000;
          if (dt >= 0.4 && sent > lastSent) {
            const instant = (sent - lastSent) / dt;
            t.speed = t.speed ? t.speed * 0.6 + instant * 0.4 : instant;
            pushSample(t.samples, t.speed);
            lastAt = now;
            lastSent = sent;
          }
          t.loaded = sent;
          t.chunkNote = total > chunkSize ? `${Math.min(chunks, Math.ceil(sent / chunkSize) + 1)}/${chunks} chunks · 3 parallel` : "";
          scheduleTransferRender();
        },
      },
    );
    const saved = data?.files?.[0] || null;
    forgetUpload(t.file);
    t.state = "done";
    t.loaded = total;
    t.chunkNote = "";
    state.etag = null;
    await poll(true);
    const match = saved || state.files.find((f) => f.size === total);
    t.savedName = match?.name || t.name;
    state.sentInBatch.push(t.savedName);
    if (t.savedName) state.justAdded.add(t.savedName);
    const secs = Math.max(0.1, (performance.now() - t.startedAt) / 1000);
    addHistory({ name: t.savedName, size: total, direction: "up", status: "done", speed: total / secs, samples: t.samples.slice(-30) });
    window.dispatchEvent(new CustomEvent("ot-history"));
    setTimeout(() => removeTransfer(t), 3500);
  } catch (err) {
    if (t.wantCancel) {
      t.wantCancel = false;
      t.state = "canceled";
      removeTransfer(t);
      settle();
      return;
    }
    if (err.paused || t.abort.signal.aborted) {
      if (t.state === "uploading" || t.state === "pausing") {
        t.state = "paused";
        t.chunkNote = `Paused at ${Math.floor((t.loaded / Math.max(1, total)) * 100)}% — resume to continue`;
      }
      renderTransfers();
      return;
    }
    t.state = "error";
    t.error = err.message || "Connection lost. Retry to resume where it stopped.";
    t.fatal = [403, 413].includes(err.status);
    t.chunkNote = "";
  }
  settle();
}

function pauseTransfer(t) {
  if (t.state !== "uploading") return;
  t.state = "pausing";
  renderTransfers();
  t.abort?.abort();
}

function resumeTransfer(t) {
  if (t.state !== "paused" && t.state !== "error") return;
  Object.assign(t, { state: "uploading", error: "", announced: false });
  renderTransfers();
  if (shouldChunk(t.size)) startChunkedUpload(t);
  else startUpload(t);
}

function settle() {
  pump();
  renderTransfers();
  const list = [...state.transfers.values()];
  const busy = list.some((t) => t.state === "uploading" || t.state === "queued");
  if (busy) return;
  // Finished rows disappear after a few seconds, so count sends as they happen.
  const done = state.sentInBatch;
  state.sentInBatch = [];
  const failed = list.filter((t) => t.state === "error" && !t.announced);
  for (const t of failed) t.announced = true;
  if (done.length && !failed.length) {
    toast(done.length === 1 ? `Sent “${done[0]}”` : `Sent ${done.length} files`, { tone: "success", icon: "check" });
  } else if (failed.length) {
    toast(
      done.length ? `Sent ${done.length} of ${done.length + failed.length} files` : failed.length === 1 ? "Couldn’t send the file" : `Couldn’t send ${failed.length} files`,
      { tone: "error", icon: "alert" },
    );
  }
}

function cancelOrDismiss(t) {
  forgetUpload(t.file); // giving up: choosing the file again starts over
  if (t.state === "uploading" || t.state === "paused" || t.state === "pausing") {
    t.wantCancel = true;
    if (t.xhr) t.xhr.abort();
    if (t.abort) t.abort.abort();
    if (t.state === "paused") {
      t.state = "canceled";
      removeTransfer(t);
      settle();
    }
  } else {
    t.state = "canceled";
    removeTransfer(t);
    settle();
  }
}

function retryTransfer(t) {
  t.wantCancel = false;
  t.state = "queued";
  t.announced = false;
  pump();
  renderTransfers();
}

function removeTransfer(t) {
  if (!state.transfers.has(t.id)) return;
  state.transfers.delete(t.id);
  t.el.classList.add("is-leaving");
  setTimeout(() => {
    t.el.remove();
    if (!state.transfers.size) $("#transfers").hidden = true;
    renderTransfers();
  }, 260);
}

function buildTransferRow(t) {
  const file = { name: t.name, kind: guessKind(t.name) };
  const thumb = h("span", { class: "thumb", "aria-hidden": "true" }, icon(KIND_ICON[file.kind]));
  thumb.style.setProperty("--kind", `var(--k-${file.kind})`);
  const bar = h("span", { class: "progress-bar" });
  const progress = h("span", { class: "progress", role: "progressbar", "aria-label": `Sending ${t.name}`, "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": "0" }, bar);
  const row = h(
    "li",
    { class: "row transfer-row is-entering" },
    thumb,
    h("div", { class: "row-main" }, h("span", { class: "row-title", title: t.name }, t.name), h("span", { class: "row-sub" }), progress),
    h("div", { class: "row-actions" }),
  );
  row._parts = { bar, progress, sub: row.querySelector(".row-sub"), actions: row.querySelector(".row-actions") };
  return row;
}

function scheduleTransferRender() {
  if (renderQueued) return;
  renderQueued = true;
  requestAnimationFrame(() => {
    renderQueued = false;
    renderTransfers();
  });
}

function renderTransfers() {
  let sent = 0;
  let total = 0;
  let active = 0;
  for (const t of state.transfers.values()) {
    const { bar, progress, sub, actions } = t.el._parts;
    const pct = t.size ? Math.min(100, (t.loaded / t.size) * 100) : t.state === "done" ? 100 : 0;
    t.el.dataset.state = t.state;
    bar.style.transform = `scaleX(${pct / 100})`;
    progress.setAttribute("aria-valuenow", String(Math.round(pct)));
    if (t.state === "uploading" || t.state === "queued") {
      active += 1;
      sent += t.loaded;
      total += t.size;
    }
    let text;
    if (t.state === "queued") text = `Waiting · ${formatBytes(t.size)}`;
    else if (t.state === "uploading" || t.state === "pausing") {
      const eta = t.speed > 0 ? formatDuration((t.size - t.loaded) / t.speed) : "";
      const parts = [`${formatBytes(t.loaded)} of ${formatBytes(t.size)}`, t.speed > 0 && `${formatBytes(t.speed)}/s`, eta];
      if (t.chunkNote) parts.push(t.chunkNote);
      text = parts.filter(Boolean).join(" · ");
      if (t.loaded >= t.size && t.size > 0) text = "Finishing…";
    } else if (t.state === "paused") text = t.chunkNote || `Paused · ${formatBytes(t.loaded)} of ${formatBytes(t.size)}`;
    else if (t.state === "done") text = t.savedName && t.savedName !== t.name ? `Sent as “${t.savedName}”` : "Sent";
    else if (t.state === "error") text = t.error;
    else text = "";
    if (sub.textContent !== text) sub.textContent = text;
    // Live speed sparkline under the progress bar.
    let spark = t.el.querySelector(".spark-wrap");
    if (t.samples?.length >= 2 && (t.state === "uploading" || t.state === "paused")) {
      if (!spark) {
        spark = h("span", { class: "spark-wrap" });
        t.el.querySelector(".row-main")?.append(spark);
      }
      const svg = sparklineSVG(t.samples);
      if (svg) spark.replaceChildren(svg);
    } else if (spark) {
      spark.remove();
    }

    const pausable = (t.state === "uploading" || t.state === "paused") && shouldChunk(t.size);
    const mode = t.state === "done" ? "done" : t.state === "error" ? (t.fatal ? "error-fatal" : "error") : t.state === "paused" ? "paused" : "active";
    if (actions.dataset.mode !== mode) {
      actions.dataset.mode = mode;
      actions.replaceChildren(
        ...(mode === "done"
          ? [h("span", { class: "status-badge", "aria-label": "Sent" }, icon("check"))]
          : [
              mode === "paused" && h("button", { class: "icon-btn is-accent", type: "button", "aria-label": `Resume ${t.name}`, title: "Resume", onclick: () => resumeTransfer(t) }, icon("retry")),
              mode === "error" && h("button", { class: "icon-btn is-accent", type: "button", "aria-label": `Retry ${t.name}`, title: "Retry", onclick: () => retryTransfer(t) }, icon("retry")),
              pausable && t.state === "uploading" && h("button", { class: "icon-btn", type: "button", "aria-label": `Pause ${t.name}`, title: "Pause", onclick: () => pauseTransfer(t) }, h("svg", { class: "icon", "aria-hidden": "true" }, h("use", { href: "#i-pause" }))),
              h("button", { class: "icon-btn", type: "button", "aria-label": mode === "active" || t.state === "pausing" ? `Cancel ${t.name}` : `Dismiss ${t.name}`, title: mode === "active" || t.state === "pausing" ? "Cancel" : "Dismiss", onclick: () => cancelOrDismiss(t) }, icon("x")),
            ]
        ).filter(Boolean),
      );
    }
  }
  const failed = [...state.transfers.values()].filter((t) => t.state === "error").length;
  $("#clear-transfers").hidden = failed === 0 || active > 0;
  $("#transfers-meta").textContent = active
    ? `${plural(active, "file")} · ${Math.floor(total ? (sent / total) * 100 : 0)}%`
    : failed
      ? `${failed} failed`
      : "";
  document.title = active ? `${Math.floor(total ? (sent / total) * 100 : 0)}% · Open Transfer` : "Open Transfer";
  window.dispatchEvent(new Event("ot-moving"));
}

window.addEventListener("beforeunload", (event) => {
  if ([...state.transfers.values()].some((t) => t.state === "uploading" || t.state === "queued")) {
    event.preventDefault();
    event.returnValue = "";
  }
});

// ---------------------------------------------------- drag, drop & paste

function hasFiles(event) {
  return [...(event.dataTransfer?.types || [])].includes("Files");
}

function droppedFiles(event) {
  const items = [...(event.dataTransfer?.items || [])];
  if (items.length) {
    return items.filter((item) => item.kind === "file").map((item) => item.getAsFile()).filter(Boolean);
  }
  return [...(event.dataTransfer?.files || [])];
}

/** Drop handler that zips folders on the fly, then enqueues everything. */
async function handleDrop(event) {
  let items = [];
  let folders = 0;
  try {
    ({ files: items, folders } = await collectDropped(event));
  } catch {
    items = droppedFiles(event).map((file) => ({ path: file.name, file }));
  }
  if (!items.length) return;
  if (folders) {
    toast(`Zipping ${plural(items.length, "file")} from ${plural(folders, "folder")}…`, { icon: "folder" });
    try {
      const blob = await zipFiles(items);
      const file = new File([blob], zipName(items), { type: "application/zip" });
      enqueueFiles([file], { source: "drop" });
      return;
    } catch {
      toast("Couldn’t read that folder.", { tone: "error", icon: "alert" });
      return;
    }
  }
  enqueueFiles(items.map((entry) => entry.file || entry), { source: "drop" });
}

function setupDropAndPaste() {
  const overlay = $("#drop-overlay");
  const zone = $("#dropzone");
  const input = $("#file-input");
  let depth = 0;
  const canDrop = () => (can("upload") || can("send")) && !$("#main-view").hidden;
  const hide = () => {
    depth = 0;
    overlay.classList.remove("is-visible");
    zone.classList.remove("is-over");
    document.body.classList.remove("is-dragging");
    document.dispatchEvent(new CustomEvent("ot-drag-end"));
  };
  document.addEventListener("ot-drop-handled", hide);

  window.addEventListener("dragenter", (event) => {
    if (!hasFiles(event) || !canDrop()) return;
    event.preventDefault();
    depth += 1;
    // With devices on screen, keep them visible so files can be dropped onto one.
    if (isDeviceMode()) document.body.classList.add("is-dragging");
    else overlay.classList.add("is-visible");
    zone.classList.add("is-over");
  });
  window.addEventListener("dragover", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = canDrop() ? "copy" : "none";
  });
  window.addEventListener("dragleave", (event) => {
    if (!hasFiles(event)) return;
    depth = Math.max(0, depth - 1);
    if (depth === 0) hide();
  });
  window.addEventListener("drop", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    hide();
    if (canDrop()) handleDrop(event);
  });

  zone.addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    enqueueFiles(input.files);
    input.value = "";
  });
  const folderInput = $("#folder-input");
  folderInput?.addEventListener("change", async () => {
    const picked = [...(folderInput.files || [])];
    folderInput.value = "";
    if (!picked.length) return;
    const items = picked.map((file) => ({ path: file.webkitRelativePath || file.name, file }));
    toast(`Zipping ${plural(items.length, "file")}…`, { icon: "folder" });
    try {
      const blob = await zipFiles(items);
      enqueueFiles([new File([blob], zipName(items), { type: "application/zip" })]);
    } catch {
      toast("Couldn’t read that folder.", { tone: "error", icon: "alert" });
    }
  });

  document.addEventListener("paste", (event) => {
    if (event.target.closest?.("input, textarea, [contenteditable]") || !canDrop()) return;
    if (document.querySelector("dialog[open]")) {
      // Never queue a send behind a sheet. On "Enter a code", the paste is the code.
      const code = $("#pair-input");
      if (code?.offsetParent) {
        event.preventDefault();
        code.value = event.clipboardData?.getData("text/plain") || "";
        code.dispatchEvent(new Event("input"));
        code.focus();
      }
      return;
    }
    const files = [...(event.clipboardData?.files || [])];
    if (files.length) {
      event.preventDefault();
      enqueueFiles(files, { source: "paste" });
      return;
    }
    const text = event.clipboardData?.getData("text/plain") || "";
    if (text.trim()) {
      event.preventDefault();
      sendText(text, "Pasted text");
    }
  });
}

// Photos and files shared to Open Transfer from another app's share sheet
// (Android). The app keeps hold of them and serves their bytes on this page's
// own origin at /__shared/… (SharedFiles.kt); here they become files ready to
// send, exactly like ones picked or dropped.
const SHARED_URL = /^\/__shared\/[\w-]+\/\d+$/;

async function takeShared() {
  const app = nativeApp();
  if (!app?.takeShared || !state.info.owner || state.locked) return;
  let shared = null;
  try {
    shared = JSON.parse(app.takeShared() || "null");
  } catch {
    return;
  }
  const items = Array.isArray(shared?.files) ? shared.files : [];
  // Text, links and captions (EXTRA_TEXT, EXTRA_SUBJECT, ClipData text): a .txt file.
  const text = typeof shared?.text === "string" ? shared.text : "";
  if (!items.length && !text) return;
  // Big files are read as they're sent (byte ranges), not copied in first: 3.1 GB of
  // videos took minutes to show up. Small ones, and an app without ranges, are copied.
  const big = (item) => shouldChunk(Number(item.size) || 0);
  const copied = items.filter((item) => !big(item)).reduce((n, item) => n + Math.max(0, Number(item.size) || 0), 0);
  if (copied > 20_000_000) toast(`Getting ${plural(items.length, "shared file")} ready…`, { icon: "clock" });
  const files = [];
  let failed = 0;
  for (const item of items) {
    try {
      if (!SHARED_URL.test(String(item.url))) throw new Error("not a shared file");
      const res = await fetch(item.url, { cache: "no-store", headers: big(item) ? { Range: "bytes=0-0" } : {} });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      if (res.status === 206) {
        files.push(sharedFile(item));
        continue;
      }
      const blob = await res.blob();
      files.push(new File([blob], String(item.name || "Shared file"), { type: item.mime || blob.type }));
    } catch {
      failed += 1;
    }
  }
  if (text && (await confirmSensitive(text))) files.push(textFile(text, /https?:\/\/\S/.test(text) ? "Link" : "Shared text"));
  if (files.length) enqueueFiles(files, { source: "share" });
  if (failed) toast(`Couldn’t read ${plural(failed, "shared file")}`, { tone: "error", icon: "alert" }); // last: it replaces "ready"
}

/**
 * A big shared file the app keeps serving: like a File, but ``slice`` reads that range
 * from the app when it's sent (and is async: callers ``await`` it).
 */
const sharedFile = ({ url, name, mime, size, modified }) => ({
  url,
  name: String(name || "Shared file"),
  size: Number(size),
  type: mime || "application/octet-stream",
  lastModified: modified || Date.now(),
  async slice(start, end) {
    const last = Math.min(end, this.size) - 1;
    const res = await fetch(url, { cache: "no-store", headers: { Range: `bytes=${start}-${last}` } });
    const blob = res.status === 206 ? await res.blob() : null;
    if (blob?.size !== last - start + 1) throw new Error(`Couldn’t read ${this.name} any more. Add it again.`);
    return blob;
  },
});

/** A folder chosen in the Android app: its files are served like shared ones, and zipped here. */
async function takeFolder({ files = [], missed = 0, error }) {
  const problem = (text) => toast(text, { tone: "error", icon: "alert" });
  if (error === "too_big" || tooBigToZip(files.map((file) => ({ file })))) {
    problem("That folder is too big to send in one go. Up to 4 GB and 65,000 files fit.");
    return;
  }
  if (!files.length) {
    problem(error || missed ? "Couldn’t read that folder." : "There are no files in that folder.");
    return;
  }
  // ponytail: a file whose size the storage app doesn't know (some cloud ones) counts as
  // unreadable; fetch it whole first if people send those.
  const items = files.filter((f) => f.size >= 0 && SHARED_URL.test(f.url)).map((f) => ({ path: f.name, file: sharedFile(f) }));
  let unread = files.length - items.length;
  toast(`Zipping ${plural(items.length, "file")}…`, { icon: "folder" });
  const zip = joinedFile(zipName(items), await zipParts(items, null, () => (unread += 1)));
  if (unread === files.length) {
    problem("Couldn’t read that folder.");
    return;
  }
  // Sent in one request, it has to be a real file.
  enqueueFiles([shouldChunk(zip.size) ? zip : new File([await zip.slice(0, zip.size)], zip.name, { type: zip.type })]);
  if (unread + missed) problem(`Couldn’t read ${plural(unread + missed, "item")} in that folder. The rest is ready to send.`);
}

/** Blobs and shared files, one after the other, as one ZIP that is read like a shared file. */
const joinedFile = (name, parts) => ({
  name,
  size: parts.reduce((n, part) => n + part.size, 0),
  type: "application/zip",
  lastModified: Date.now(),
  async slice(start, end) {
    const out = [];
    let at = 0;
    for (const part of parts) {
      const from = Math.max(start - at, 0);
      const to = Math.min(end - at, part.size);
      if (from < to) out.push(await part.slice(from, to));
      at += part.size;
    }
    return new Blob(out);
  },
});

const textFile = (text, label) => new File([text.replace(/\r\n/g, "\n")], `${label} ${stamp()}.txt`, { type: "text/plain" });

/** Text to send, as a .txt file; private-looking text asks first. */
async function sendText(text, label) {
  if (!(await confirmSensitive(text))) return;
  enqueueFiles([textFile(text, label)]);
}

/** Send what's on the clipboard: an image as is, text as a .txt file. */
async function sendClipboard() {
  if (!(can("upload") || can("send"))) return;
  const clip = await readClipboard();
  if (!clip) return;
  if (clip.file) enqueueFiles([clip.file]);
  else sendText(clip.text, "Clipboard");
}

/** Ctrl/⌘+C on a file: text files copy their text, pictures themselves, the rest their link. */
async function copyFocusedFile(row) {
  const file = row._file;
  if (previewKind(file) === "text" && file.size <= COPYABLE_TEXT_BYTES) {
    await copyFileText(file);
  } else if (isImage(file) && navigator.clipboard?.write) {
    toast((await copyImage(urlFor(file, true))) ? "Image copied" : "Couldn’t copy the image", { icon: "copy" });
  } else if (!file.direct) {
    toast((await copyText(linkFor(file))) ? "Link copied" : "Couldn’t copy the link", { icon: "link" });
  }
}

function setupShortcuts() {
  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || document.querySelector("dialog[open]") || $("#main-view").hidden) return;
    const typing = event.target.closest?.("input, textarea, select, [contenteditable]");
    const mod = event.ctrlKey || event.metaKey;
    if (!mod && !event.altKey && !typing) {
      if (event.key === "?") {
        event.preventDefault();
        openSheet($("#shortcuts-dialog"));
      } else if (event.key === "/") {
        const find = () => [$("#search"), $("#history-search"), $("#clip-search")].find((el) => el && el.offsetParent);
        let search = find();
        // No history yet, or too few files for a search box: the other list has one.
        for (const which of state.info.owner ? ["received", "all"] : []) {
          if (search) break;
          showActivity(which);
          search = find();
        }
        if (search) {
          event.preventDefault();
          search.focus();
        }
      } else if (event.key === "Escape" && (!$("#send-bar").hidden || $(".device.is-selected")) && $("#file-menu").hidden) {
        $("#send-clear").click(); // nothing chosen to send any more
      }
      return;
    }
    if (mod && !event.altKey && !event.shiftKey && !typing) {
      if (event.key.toLowerCase() === "o" && !$("#send-section").hidden) {
        event.preventDefault();
        $("#file-input").click();
        return;
      }
      if (event.key === "Enter" && !$("#send-go").disabled && !$("#send-bar").hidden) {
        event.preventDefault();
        $("#send-go").click();
        return;
      }
    }
  });
  document.addEventListener("keydown", (event) => {
    const mod = event.ctrlKey || event.metaKey;
    if (!mod || event.altKey || document.querySelector("dialog[open]")) return;
    const typing = event.target.closest?.("input, textarea, select, [contenteditable]");
    const key = event.key.toLowerCase();
    if (key === "v" && event.shiftKey && !typing) {
      event.preventDefault();
      sendClipboard();
    } else if (key === "c" && !event.shiftKey && !typing && !String(getSelection()).trim()) {
      const row = event.target.closest?.(".file-row");
      if (row?._file) {
        event.preventDefault();
        copyFocusedFile(row);
      }
    }
  });
  const canRead = Boolean(navigator.clipboard?.readText) && window.isSecureContext;
  for (const id of ["#send-clipboard", "#dropzone-clipboard"]) {
    const button = $(id);
    if (!button) continue;
    button.hidden = !canRead;
    button.addEventListener("click", sendClipboard);
  }
}

// --------------------------------------------------------------------- PIN

function setupPinForm() {
  const form = $("#pin-form");
  const input = $("#pin-input");
  const error = $("#pin-error");
  const submit = $("#pin-submit");
  let lockedUntil = 0;

  input.addEventListener("input", () => {
    input.classList.remove("is-invalid");
    error.textContent = "";
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const pin = input.value.trim();
    if (!pin || Date.now() < lockedUntil) return;
    submit.classList.add("is-busy");
    submit.disabled = true;
    try {
      await api("/api/auth", { method: "POST", json: { pin } });
      const { data } = await api("/api/info");
      applyInfo(data);
      input.value = "";
      enterMain();
    } catch (err) {
      input.classList.remove("is-invalid");
      void input.offsetWidth; // restart the shake animation
      input.classList.add("is-invalid");
      input.select();
      if (err.status === 429) {
        const wait = err.detail.retry_after || 30;
        lockedUntil = Date.now() + wait * 1000;
        const tick = () => {
          const left = Math.ceil((lockedUntil - Date.now()) / 1000);
          if (left > 0) {
            error.textContent = `Too many attempts. Try again in ${left} s.`;
            setTimeout(tick, 500);
          } else {
            error.textContent = "";
            submit.disabled = false;
          }
        };
        tick();
        submit.classList.remove("is-busy");
        return;
      }
      error.textContent = err.status === 0 ? err.message : err.message || "That PIN isn’t right.";
    }
    submit.classList.remove("is-busy");
    if (Date.now() >= lockedUntil) submit.disabled = false;
  });
}

/** A second press on the same download is a double click, not a wish for another copy. */
const DOWNLOAD_PAUSE = 5000;

function setupDownloads() {
  const pressed = new Map(); // address -> when
  document.addEventListener(
    "click",
    (event) => {
      const link = event.target.closest?.("a[download], #download-all");
      if (!link) return;
      const { href } = link;
      if (event.timeStamp - (pressed.get(href) ?? -Infinity) < DOWNLOAD_PAUSE) {
        event.preventDefault();
        event.stopImmediatePropagation();
        return;
      }
      pressed.set(href, event.timeStamp);
      link.setAttribute("aria-disabled", "true");
      setTimeout(() => {
        pressed.delete(href);
        link.removeAttribute("aria-disabled");
      }, DOWNLOAD_PAUSE);
    },
    true,
  );
}

// -------------------------------------------------------------------- boot

function boot() {
  setLockHandler(showLock);
  applyInfo(state.info);
  setupDropAndPaste();
  setupShortcuts();
  setupDownloads();
  initNearby({
    requestPoll: () => poll(true),
    droppedFiles,
    libraryChanged: (inbox) => {
      if (inbox && inInbox()) {
        state.inbox = inbox;
        showInbox();
      } else if (!inbox) {
        state.etag = null;
      }
    },
  });
  for (const button of [$("#connect-button"), $("#empty-connect"), $("#first-device")]) button.addEventListener("click", () => openAddDevice());
  setupPinForm();
  initActivity();
  $("#search").addEventListener("input", (event) => {
    state.search = event.target.value;
    renderFiles();
  });
  const setLibrary = (change) => {
    Object.assign(state.library, change);
    saveLibraryPrefs();
    renderFiles();
  };
  $("#view-list").addEventListener("click", () => setLibrary({ view: "list" }));
  $("#view-grid").addEventListener("click", () => setLibrary({ view: "grid" }));
  $("#library-filter").addEventListener("change", (event) => setLibrary({ filter: event.target.value }));
  $("#library-sort").addEventListener("change", (event) => setLibrary({ sort: event.target.value }));
  initMedia();
  initWatch({ requestPoll: () => poll(true) });
  initShelf({ requestPoll: () => poll(true), thumb: fileThumb });
  initClipboard();
  initSync();
  initDevice();
  initNotifications();
  $("#clear-transfers").addEventListener("click", () => {
    for (const t of [...state.transfers.values()]) if (t.state === "error") removeTransfer(t);
  });
  $("#connection-retry").addEventListener("click", () => poll(true));
  $("#fatal-retry").addEventListener("click", () => {
    state.failures = 0;
    showView("main");
    poll(true);
  });
  if (state.info.auth.required && !state.info.auth.authenticated) showLock();
  else enterMain();
}

boot();
