// Open Transfer — watch: videos playing on this device straight from another one,
// and the ones this device shares. Nothing is copied. Used by app.js.

import { $, api, copyText, formatBytes, h, icon, state, toast } from "./lib.js";
import { openPreview, videoThumb } from "./media.js";

const watch = {
  mine: [], // what this device shares: { id, name, size, url, … }
  theirs: [], // what this device can play; `from` is the device it's on
  sig: "",
  seen: new Set(), // announced once, even when its device drops off and comes back
  loaded: false,
  picked: null, // chosen, not shared yet
};
let ctx = { requestPoll: () => {} };

const nativeApp = () => window.OpenTransferAndroid;
const canPick = () => Boolean(state.info.owner && (state.info.local_pick || nativeApp()?.pickVideo));
const address = () => `${state.info.share_url || "this device’s address"}${state.info.auth?.required ? " (with the PIN)" : ""}`;
const sharedOf = (file) => watch.mine.find((w) => w.name === file.name);

/** Whether the owner shares ``file`` (from the Received list) to watch. */
export const isShared = (file) => Boolean(state.info.owner && sharedOf(file));

/** Fetch both lists. True when something changed. */
export async function refreshWatch() {
  const { data } = await api("/api/watch");
  const owner = state.info.owner;
  const theirs = owner ? data.nearby : data.files.map((f) => ({ ...f, from: { name: state.info.device } }));
  const sig = JSON.stringify([data.files, theirs]);
  if (sig === watch.sig) return false;
  const fresh = watch.loaded ? theirs.filter((f) => !watch.seen.has(f.url)) : [];
  for (const f of theirs) watch.seen.add(f.url);
  Object.assign(watch, { sig, theirs, mine: owner ? data.files : [], loaded: true });
  renderWatch();
  if (fresh.length) {
    const [file] = fresh;
    toast(`Watch “${file.name}” from ${file.from.name}`, { icon: "video", duration: 6000, action: { label: "Play", run: () => play(file) } });
  }
  return true;
}

export function renderWatch() {
  const { mine, theirs } = watch;
  const any = mine.length + theirs.length > 0;
  $("#watch-section").hidden = !(any || canPick());
  $("#watch-pick").hidden = !canPick();
  $("#watch-hint").hidden = !state.info.owner || (theirs.length > 0 && !mine.length);
  $("#watch-hint").textContent = mine.length
    ? `Your paired devices show it under Watch. In any other browser, open ${address()}.`
    : "Play a video on your other devices without copying it there.";
  $("#watch-list").hidden = !any;
  $("#watch-list").replaceChildren(...theirs.map(theirRow), ...mine.map(myRow));
}

const saveUrl = (file) => `${file.url}?save=1`;

const play = (file) => {
  const list = watch.theirs.includes(file) ? watch.theirs : [file];
  openPreview(list, list.indexOf(file), { urlFor: (f, inline) => (inline ? f.url : saveUrl(f)), otherWay: streamLink });
};

/** For a video this browser can't play: a link another player on this device can open. */
function streamLink(file) {
  if (!state.info.owner && state.info.auth?.required) return null; // it needs this browser's session
  const link = new URL(file.url, location.origin).href;
  return { label: "Copy link for a video player", icon: "link", run: async () => toast((await copyText(link)) ? "Copied. In VLC, choose Open Network and paste it." : "Couldn’t copy the link", { icon: "link" }) };
}

function row(file, sub, ...actions) {
  const thumb = h("span", { class: "thumb thumb-link", "aria-hidden": "true" }, icon("video"), videoThumb(file.url, file));
  thumb.style.setProperty("--kind", "var(--k-video)");
  thumb.addEventListener("click", () => play(file));
  const title = h("a", { class: "row-title", href: file.url, title: file.name }, file.name);
  title.addEventListener("click", (event) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey) return; // a new tab, as asked
    event.preventDefault();
    play(file);
  });
  return h(
    "li",
    { class: "row", dataset: { name: file.name } },
    thumb,
    h("div", { class: "row-main" }, title, h("span", { class: "row-sub" }, sub)),
    h("div", { class: "row-actions" }, ...actions),
  );
}

const button = (file, label, iconName, onclick, extra = "") =>
  h("button", { class: `icon-btn${extra}`, type: "button", "aria-label": `${label}: ${file.name}`, title: label, onclick }, icon(iconName));

const theirRow = (file) =>
  row(
    file,
    `On ${file.from.name} · ${formatBytes(file.size)}`,
    h("a", { class: "icon-btn", href: saveUrl(file), download: file.name, "aria-label": `Save a copy: ${file.name}`, title: "Save a copy" }, icon("download")),
    button(file, "Play", "play", () => play(file), " is-accent"),
  );

const myRow = (file) =>
  row(
    file,
    `Shared from this device · ${formatBytes(file.size)}`,
    button(file, "Copy link", "link", async () => {
      const link = new URL(file.url, state.info.share_url || location.origin).href;
      toast((await copyText(link)) ? "Link copied" : "Couldn’t copy the link", { icon: "link" });
    }),
    button(file, "Stop sharing", "x", () => toggleWatch(file), " is-danger"),
  );

const sharedToast = () => toast("Shared. Your paired devices can play it now.", { icon: "video" });
const failed = (err) => toast(err.message, { tone: "error", icon: "alert" });

/** Share a received video to watch, or stop sharing it. */
export async function toggleWatch(file) {
  const shared = sharedOf(file);
  try {
    if (shared) await api(`/api/watch/${shared.id}`, { method: "DELETE" });
    else await api("/api/watch", { method: "POST", json: { name: file.name } });
    if (shared) toast(`Stopped sharing “${file.name}”`, { icon: "video" });
    else sharedToast();
    ctx.requestPoll();
  } catch (err) {
    failed(err);
  }
}

// ------------------------------------------- choose one from this device

/** Choose a video in the system's own dialog, then see it here before anyone else can. */
async function pick() {
  const btn = $("#watch-pick");
  btn.disabled = true;
  try {
    await drop();
    if (nativeApp()?.pickVideo) nativeApp().pickVideo(); // answers with "ot-watch-picked"
    else showPicked((await api("/api/watch/pick", { method: "POST", timeout: 600_000 })).data);
  } catch (err) {
    failed(err);
  } finally {
    btn.disabled = false;
  }
}

function showPicked(file) {
  if (file.canceled) return;
  if (file.error) {
    toast("That video can’t be shared to watch. Try another one.", { tone: "error", icon: "alert" });
    return;
  }
  watch.picked = file;
  $("#watch-player").src = file.url;
  $("#watch-card-name").textContent = `${file.name} · ${formatBytes(file.size)}`;
  $("#watch-card-note").textContent = `Only you can see it until you share it. Then your paired devices can play it, and so can browsers that open ${address()}.`;
  $("#watch-card").hidden = false;
  $("#watch-card").scrollIntoView({ block: "nearest" });
  $("#watch-share").focus({ preventScroll: true });
}

/** Close the preview, and forget a video that was chosen but never shared. */
async function drop() {
  const { picked } = watch;
  watch.picked = null;
  const player = $("#watch-player");
  player.pause();
  player.removeAttribute("src");
  player.load();
  $("#watch-card").hidden = true;
  if (picked) await api(`/api/watch/${picked.id}`, { method: "DELETE" }).catch(() => {});
}

async function sharePicked() {
  const { picked } = watch;
  if (!picked) return;
  try {
    await api(`/api/watch/${picked.id}/share`, { method: "POST" });
  } catch (err) {
    failed(err);
    return;
  }
  watch.picked = null; // shared: closing the card keeps it
  await drop();
  sharedToast();
  ctx.requestPoll();
}

export function initWatch(context) {
  ctx = context;
  $("#watch-pick").addEventListener("click", pick);
  $("#watch-share").addEventListener("click", sharePicked);
  $("#watch-cancel").addEventListener("click", drop);
  window.addEventListener("ot-watch-picked", (event) => showPicked(event.detail));
}
