// Open Transfer — media: the preview dialog, image thumbnails, and each
// file's quick-actions menu. No build step; used by app.js and nearby.js.

import { $, formatBytes, h, icon, toast } from "./lib.js";

const IMAGE_MIME = new Set(["image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/bmp", "image/svg+xml"]);
const VIDEO_MIME = new Set(["video/mp4", "video/webm", "video/ogg", "video/quicktime", "video/x-matroska", "video/x-m4v"]);
const TEXT_EXT = new Set("txt md markdown csv tsv log json xml yaml yml ini cfg conf toml py js mjs ts tsx jsx html htm css scss sh bash zsh c h cpp hpp go rs java kt swift rb php sql srt vtt".split(" "));
const TEXT_PREVIEW_BYTES = 512 * 1024;
const THUMB_SIZE = 96;

const ext = (name) => (name.includes(".") ? name.split(".").pop().toLowerCase() : "");

/** What the preview can show for ``file``: image, video, audio, pdf, text — or null. */
export function previewKind(file) {
  const mime = file.mime || "";
  if (IMAGE_MIME.has(mime)) return "image";
  if (VIDEO_MIME.has(mime)) return "video";
  if (mime.startsWith("audio/")) return "audio";
  // Without a viewer (Android's WebView) a framed PDF is handed to another app.
  if (mime === "application/pdf") return navigator.pdfViewerEnabled ? "pdf" : null;
  if (mime.startsWith("text/") || mime === "application/json" || mime === "application/xml" || TEXT_EXT.has(ext(file.name))) return "text";
  return null;
}

export const isVideo = (file) => VIDEO_MIME.has(file.mime || file.type || "");
export const isImage = (file) => IMAGE_MIME.has(file.mime || file.type || "");

// ------------------------------------------------------------ thumbnails

/** A small JPEG data: URL of an image File or same-origin URL, or null. */
export async function makeThumb(source) {
  try {
    const img = new Image();
    const url = typeof source === "string" ? source : URL.createObjectURL(source);
    img.decoding = "async";
    img.src = url;
    try {
      await img.decode();
    } finally {
      if (typeof source !== "string") URL.revokeObjectURL(url);
    }
    const scale = THUMB_SIZE / Math.min(img.naturalWidth, img.naturalHeight);
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = THUMB_SIZE;
    const w = img.naturalWidth * scale;
    const hgt = img.naturalHeight * scale;
    canvas.getContext("2d").drawImage(img, (THUMB_SIZE - w) / 2, (THUMB_SIZE - hgt) / 2, w, hgt);
    return canvas.toDataURL("image/jpeg", 0.72);
  } catch {
    return null; // not an image this browser can decode
  }
}

/**
 * A video's first frame as its thumbnail (only the metadata is fetched), or nothing when
 * this browser says it can't play ``file``: Safari's engine then reads the whole file into
 * memory (a 35 GB .mkv ended the page's process, and the page loaded again, twice a minute).
 */
export function videoThumb(url, file) {
  if (!document.createElement("video").canPlayType(file.mime || file.type || "")) return null;
  const video = h("video", { src: `${url}#t=0.1`, preload: "metadata", muted: true, playsinline: true, tabindex: "-1", "aria-hidden": "true" });
  video.muted = true;
  video.addEventListener("loadeddata", () => video.classList.add("is-loaded"), { once: true });
  video.addEventListener("error", () => video.classList.add("is-broken"), { once: true });
  return video;
}

// -------------------------------------------------------------- preview

const preview = { files: [], index: 0, urlFor: null, trigger: null, controller: null, otherWay: null, paused: null, start: false };

/**
 * Show ``files[index]`` full screen. ``urlFor(file, inline)`` gives its URL;
 * ← and → step through ``files`` (wrapping); Esc or Back closes. A video or audio file
 * starts playing. ``otherWay(file)`` is offered when this browser can't play it:
 * ``{ label, icon, run }`` or null (then: save it). ``paused(file)`` says why a file that
 * is read from another device can't be read right now: it's shown until that's over.
 */
export function openPreview(files, index, { urlFor, trigger = document.activeElement, otherWay = () => null, paused = null } = {}) {
  if (!files.length) return;
  Object.assign(preview, { files, index, urlFor, trigger, otherWay, paused, start: true });
  const dialog = $("#preview-dialog");
  showPreview();
  openSheet(dialog);
  requestAnimationFrame(() => $("#preview-close").focus());
}

function step(delta) {
  const n = preview.files.length;
  preview.index = (preview.index + delta + n) % n;
  showPreview();
}

function showPreview() {
  preview.controller?.abort();
  preview.controller = new AbortController();
  const file = preview.files[preview.index];
  const kind = previewKind(file);
  const url = preview.urlFor(file, true);
  $("#preview-title").textContent = file.name;
  $("#preview-title").title = file.name;
  $("#preview-count").textContent = preview.files.length > 1 ? `${preview.index + 1} of ${preview.files.length}` : "";
  $("#preview-size").textContent = formatBytes(file.size);
  const save = $("#preview-save");
  save.href = preview.urlFor(file, false);
  save.setAttribute("download", file.name);
  save.setAttribute("aria-label", `Save ${file.name}`);
  save.removeAttribute("aria-disabled"); // that was the one before
  for (const id of ["#preview-prev", "#preview-next"]) $(id).hidden = preview.files.length < 2;
  const stage = $("#preview-stage");
  stage.dataset.kind = kind || "none";
  if (kind === "image") stage.replaceChildren(h("img", { src: url, alt: file.name }));
  else if (kind === "video") stage.replaceChildren(playable(h("video", { src: url, controls: true, playsinline: true, preload: "metadata" }), file, save.href));
  else if (kind === "audio") stage.replaceChildren(h("div", { class: "preview-audio" }, icon("audio"), h("audio", { src: url, controls: true, preload: "metadata" })));
  else if (kind === "pdf") stage.replaceChildren(h("iframe", { src: url, title: file.name }));
  else if (kind === "text") showText(stage, file, preview.controller.signal);
  else {
    stage.replaceChildren(
      h("div", { class: "preview-none" }, icon("file"), h("p", {}, "No preview for this kind of file."), h("a", { class: "btn btn-tinted", href: save.href, download: file.name }, icon("download"), h("span", {}, "Save"))),
    );
  }
  // Opened by a tap: play. Asked for in the tap itself, or phones refuse. Stepping past files plays nothing.
  if (preview.start) stage.querySelector("video, audio")?.play().catch(() => {});
  preview.start = false;
}

/**
 * ``video``, swapped for why this browser can't play it when it can't (Safari has
 * no MKV; a codec it lacks leaves no picture) — never a broken player.
 */
function playable(video, file, saveHref) {
  const cant = () => {
    if (!video.isConnected) return;
    video.removeAttribute("src"); // stop fetching it
    const other = preview.otherWay(file);
    video.replaceWith(
      h(
        "div",
        { class: "preview-none", role: "alert" },
        icon("video"),
        h("p", {}, "This browser can’t play this video."),
        ext(file.name) === "mkv" && h("p", { class: "muted" }, "MKV videos often play in Chrome or Edge, not in Safari."),
        other && h("button", { class: "btn btn-primary", type: "button", onclick: other.run }, icon(other.icon), h("span", {}, other.label)),
        h("a", { class: "btn btn-tinted", href: saveHref, download: file.name }, icon("download"), h("span", {}, "Save")),
      ),
    );
  };
  if (preview.paused) carriesOn(video, file, cant);
  else video.addEventListener("error", cant);
  video.addEventListener("loadedmetadata", () => video.videoWidth || cant());
  return video;
}

/** ``media`` plays from another device: when that one stops answering it waits, then goes on. */
function carriesOn(media, file, cant) {
  const { paused } = preview;
  const wait = (ms) => new Promise((done) => setTimeout(done, ms));
  let at = 0; // where it was: an error forgets it
  let busy = false;
  let tries = 0;
  let note = null;
  const clear = () => {
    note?.remove();
    note = null;
    media.hidden = false;
  };
  media.addEventListener("timeupdate", () => {
    if (media.error || !media.currentTime) return;
    at = media.currentTime;
    if (media.readyState > 2) tries = 0;
  });
  media.addEventListener("seeking", () => media.currentTime && (at = media.currentTime));
  const check = async () => {
    if (busy) return;
    busy = true;
    const stuck = () => media.isConnected && (media.error || (media.readyState < 3 && !media.ended));
    while (stuck()) {
      const why = await paused(file);
      if (!media.isConnected) return;
      if (why && !note) {
        note = h("div", { class: "preview-none", role: "status" }, icon("pause"), h("p", {}, why), h("p", { class: "muted" }, "It carries on by itself."));
        media.hidden = true;
        media.after(note);
      } else if (!why && (note || media.error)) {
        if (!note && (!at || tries++ > 2)) return void cant(); // it can be read, but not played
        clear();
        const url = media.src;
        media.src = url; // start over: what it was waiting for is gone
        media.currentTime = at;
        media.play().catch(() => {});
      }
      await wait(2000);
    }
    clear();
    busy = false;
  };
  media.addEventListener("playing", clear); // it may go on without our help
  media.addEventListener("error", check);
  media.addEventListener("waiting", () => setTimeout(check, 2000));
}

async function showText(stage, file, signal) {
  const pre = h("pre", { class: "preview-text", tabindex: "0" });
  stage.replaceChildren(pre);
  pre.textContent = "Loading…";
  try {
    const res = await fetch(preview.urlFor(file, false), { signal, headers: { Range: `bytes=0-${TEXT_PREVIEW_BYTES - 1}` } });
    if (!res.ok) throw new Error(String(res.status));
    const text = await res.text();
    pre.textContent = text; // always as text: never parsed as HTML
    if (file.size > TEXT_PREVIEW_BYTES) stage.append(h("p", { class: "muted preview-note" }, `Showing the first ${formatBytes(TEXT_PREVIEW_BYTES)} of ${formatBytes(file.size)}.`));
  } catch (err) {
    if (err.name !== "AbortError") pre.textContent = "Couldn’t load this file.";
  }
}

export function closePreview() {
  const dialog = $("#preview-dialog");
  if (dialog.open) dialog.close();
}

// Dialogs that Back closes, the topmost last. Opening one adds a step to the page's history.
const sheets = [];

/** Closing one takes its step back, a moment later. While that is on its way: a promise. */
export let leaving = null;

function stepBack() {
  leaving = new Promise((done) => window.addEventListener("popstate", done, { once: true })).then(() => {
    leaving = null;
  });
  history.back();
}

/** Show ``dialog`` over the page; a phone's Back closes it (the topmost first), not the app. */
export function openSheet(dialog) {
  if (dialog.open) return;
  if (leaving) return void leaving.then(() => openSheet(dialog)); // or that late step back would close this one
  dialog.showModal();
  if (dialog.id === "preview-dialog") window.OpenTransferAndroid?.darkBars?.(true); // not two light strips around it
  if (sheets.includes(dialog)) return; // reopened before its "close" arrived: it still has its step
  sheets.push(dialog);
  history.pushState({ sheet: dialog.id }, "");
  if (dialog.dataset.sheet) return;
  dialog.dataset.sheet = "1";
  dialog.addEventListener("close", () => {
    const at = sheets.indexOf(dialog);
    if (at < 0 || dialog.open) return; // Back closed it, step and all; or it's open again
    sheets.splice(at, 1);
    const back = () => history.state?.sheet === dialog.id && stepBack();
    if (leaving) leaving.then(back);
    else back();
  });
}

window.addEventListener("popstate", () => {
  while (sheets.length && sheets.at(-1).id !== history.state?.sheet) sheets.pop().close();
});

function setupPreview() {
  const dialog = $("#preview-dialog");
  $("#preview-close").addEventListener("click", closePreview);
  $("#preview-prev").addEventListener("click", () => step(-1));
  $("#preview-next").addEventListener("click", () => step(1));
  dialog.addEventListener("keydown", (event) => {
    if (event.target.closest?.("video, audio")) return; // their own arrow keys seek
    if (event.key === "ArrowRight") step(1);
    else if (event.key === "ArrowLeft") step(-1);
    else return;
    event.preventDefault();
  });
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog || event.target.id === "preview-stage") closePreview();
  });
  dialog.addEventListener("close", () => {
    window.OpenTransferAndroid?.darkBars?.(false);
    preview.controller?.abort();
    $("#preview-stage").replaceChildren(); // stop any video or audio
    if (preview.trigger?.isConnected) preview.trigger.focus();
  });
}

// ------------------------------------------------------------ quick actions

const menu = { opener: null, scrollY: 0 };

/**
 * Open the actions menu for a file. ``items`` are ``{ label, icon, run, danger }``;
 * ``at`` is the element it belongs to, or ``{ x, y }`` for a right-click.
 */
export function openMenu(items, { at, opener = at, label = "File actions" } = {}) {
  const el = $("#file-menu");
  menu.opener = opener instanceof Element ? opener : null;
  el.setAttribute("aria-label", label);
  el.replaceChildren(
    ...items.map((item) =>
      h(
        "button",
        {
          class: `menu-item${item.danger ? " is-danger" : ""}`,
          type: "button",
          role: "menuitem",
          tabindex: "-1",
          onclick: () => {
            closeMenu(false);
            item.run();
          },
        },
        icon(item.icon),
        h("span", {}, item.label),
      ),
    ),
  );
  el.hidden = false;
  placeMenu(el, at);
  if (menu.opener) menu.opener.setAttribute("aria-expanded", "true");
  menu.scrollY = scrollY;
  el.querySelector("[role=menuitem]")?.focus();
}

/** Put a menu under ``at`` (an element, or ``{ x, y }``), or over it when there's no room. */
export function placeMenu(el, at) {
  const box = at instanceof Element ? at.getBoundingClientRect() : { left: at.x, right: at.x, top: at.y, bottom: at.y };
  const width = el.offsetWidth;
  const height = el.offsetHeight;
  const left = Math.min(Math.max(8, (at instanceof Element ? box.right - width : box.left)), innerWidth - width - 8);
  const below = box.bottom + 4;
  const top = below + height > innerHeight - 8 ? Math.max(8, box.top - height - 4) : below;
  el.style.left = `${left}px`;
  el.style.top = `${top}px`;
}

function closeMenu(restoreFocus = true) {
  const el = $("#file-menu");
  if (el.hidden) return;
  el.hidden = true;
  if (menu.opener) {
    menu.opener.setAttribute("aria-expanded", "false");
    if (restoreFocus && menu.opener.isConnected) menu.opener.focus();
  }
  menu.opener = null;
}

function setupMenu() {
  const el = $("#file-menu");
  el.addEventListener("keydown", (event) => {
    const items = [...el.querySelectorAll("[role=menuitem]")];
    const i = items.indexOf(document.activeElement);
    const moves = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: items.length - 1 };
    if (event.key in moves) {
      event.preventDefault();
      items[(moves[event.key] + items.length) % items.length]?.focus();
    } else if (event.key === "Escape") {
      event.preventDefault();
      closeMenu();
    } else if (event.key === "Tab") {
      closeMenu();
    }
  });
  document.addEventListener("pointerdown", (event) => {
    if (!el.hidden && !el.contains(event.target)) closeMenu(false);
  });
  window.addEventListener("resize", () => closeMenu(false));
  // Close when the page really scrolls away (not on a late event from the scroll that led here).
  document.addEventListener("scroll", () => Math.abs(scrollY - menu.scrollY) > 40 && closeMenu(false), { passive: true });
}

// --------------------------------------------------------------- clipboard

/** Copy an image to the clipboard (as PNG, the one type every browser accepts). */
export async function copyImage(url) {
  if (!navigator.clipboard?.write || !window.ClipboardItem) return false;
  const png = (async () => {
    const res = await fetch(url);
    const blob = await res.blob();
    if (blob.type === "image/png") return blob;
    const bitmap = await createImageBitmap(blob);
    const canvas = document.createElement("canvas");
    canvas.width = bitmap.width;
    canvas.height = bitmap.height;
    canvas.getContext("2d").drawImage(bitmap, 0, 0);
    return new Promise((resolve, reject) => canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("no image"))), "image/png"));
  })();
  try {
    await navigator.clipboard.write([new ClipboardItem({ "image/png": png })]);
    return true;
  } catch {
    return false;
  }
}

/** Share a file through the system share sheet, where the browser can. */
export async function shareFile(url, file) {
  try {
    const blob = await (await fetch(url)).blob();
    const shared = new File([blob], file.name, { type: blob.type || file.mime });
    if (!navigator.canShare?.({ files: [shared] })) throw new Error("unsupported");
    await navigator.share({ files: [shared], title: file.name });
  } catch (err) {
    if (err.name !== "AbortError") toast("This browser can’t share files. Save it, then share it.", { tone: "error", icon: "alert" });
  }
}

export const canShareFiles = () => Boolean(navigator.share && navigator.canShare);

export function initMedia() {
  setupPreview();
  setupMenu();
}
