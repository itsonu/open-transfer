# Open Transfer design system

For the agent (or person) updating the UI. Read all of it before editing.

**The Dock design is locked.** Don't propose other navigation, restyle the dock, or add a fourth tab.

| File | What it is |
|---|---|
| `DESIGN-SYSTEM.md` | This file. The rules. |
| `dock.patch` | Working code for the dock: `dock.css`, `dock.js`, the template change and test updates. **Start by applying it.** |
| `SHELF.md` | Build spec for the Shelf feature, phases 6 and 7. Use it after the design is done. |
| `prototype.html` | How every screen looks and behaves. Reference only, don't copy its code. |

**When they disagree:** this file → the prototype → the current look. Current *behaviour* is never dropped unless section 9 says so.

**Checked against:** `itsonu/open-transfer` at `4fc43d6`. If the local code is ahead of that, trust the local code for names and functions, and this file for the design.

---

## 1. Hard rules

| Rule | Why |
|---|---|
| **No inline `style="…"` in HTML or in strings given to `innerHTML`.** Use classes and `data-` attributes. Setting `el.style.x` from JS is fine. | The policy in `security.py` is `style-src 'self'`. The browser drops inline styles silently. The prototype uses them, so **don't paste its markup**. |
| **No `light-dark()` or CSS nesting, and nothing may depend on `:has()`.** Put dark values in a `prefers-color-scheme` block. | The Mac app supports macOS 11. Its web view can be older than these features. |
| **No framework, build step, external font or CDN.** | `CONTRIBUTING.md` and the security policy. |
| **Keep every existing `id`.** Move elements, don't recreate them. | The JS modules and `tests/e2e` depend on them. |
| **Never delete a test to make it pass.** If a control moved, add the step that opens its place. | The tests describe behaviour people rely on. |
| **Don't fake a feature.** No placeholder Shelf, no invented numbers. | Section 10 lists what the backend doesn't do yet. |
| **Escape file and device names.** Use `textContent` or the existing `h()` helper. | They come from other people. |

---

## 2. Principles

1. **One screen, one question.** Send: who gets it? Shelf: what can my devices open? Watch: what can anyone here play?
2. **One visible button per row.** Everything else is in the file's sheet.
3. **Quiet when fine.** No "Ready", no green dots. Show status only when something is moving or wrong.
4. **Blue means "tap" or "moving".** Never decoration. The current tab is *not* blue.
5. **Undo, not "Are you sure?"** Confirm only what can't be undone.
6. **Phone and desktop have the same places and words.** Only the layout changes.

---

## 3. Tokens

Keep all existing tokens and values in `app.css`. These are **added** by `dock.css`:

| Token | Light | Dark | For |
|---|---|---|---|
| `--fill` | `#e9e9ed` | `#2c2c2e` | Quiet buttons, segmented track, avatars |
| `--mark` | `rgba(0,0,0,.08)` | `rgba(255,255,255,.16)` | Pill behind the current place |
| `--dock-glass` | `rgba(255,255,255,.78)` | `rgba(44,44,46,.76)` | Dock background |
| `--notice` | `#fff1de` | `#33230c` | Problem banner |
| `--r-tile` / `--r-card` / `--r-sheet` | 24 / 20 / 28px | same | Corners |
| `--tap` / `--dock-h` / `--dock-gap` | 48 / 64 / 18px | same | Sizes |
| `--spring`, `--t-move` | `cubic-bezier(.22,1,.36,1)`, 320ms | same | Motion |

**Colour jobs**

| Token | Use it for | Never for |
|---|---|---|
| `--accent-fill` + white | The one main button on a screen | Two buttons side by side |
| `--accent-soft` + `--accent-text` | Row buttons (Open, Play), the Clipboard button | Labels |
| `--fill` + `--text` | Quiet buttons (Decline, Cancel, Copy address) | |
| `--accent` | Progress, selected-device outline | Backgrounds |
| `--success` | "Delivered" while a job runs, a switch that is on | "Ready", "Visible" |
| `--warning` + `--notice` | Hidden from the network, paused | |
| `--danger` | "Not delivered", errors | Remove or Stop buttons |

All text pairs above are 4.5:1 or better in both themes. Recheck if you change one.

**Type** (system font, already in `--font`)

| Role | Size | Weight |
|---|---|---|
| Screen title, phone | 28px | 650 |
| Screen title, desktop | 16px | 650 |
| Section title | 19px | 650 |
| Body, buttons, row title | 15px | 550 |
| Detail line | 13px | 400 |
| Dock label, phone | 12px | 600 |
| Text inputs | 16px or more (stops zoom on iPhone) | 400 |

**Space:** 4, 8, 12, 16, 24, 32px. Gap between sections 24px. Page gutter 16px on phones, 28px on desktop.

**Corners:** tile 24, card 20, sheet 28, thumbnail 11, buttons and chips fully round.

---

## 4. Layout

| | Under 600px | 600px and up |
|---|---|---|
| Top bar | Large title left, icons right | Small title left, icons right |
| Content | Full width, 16px gutter | Centred, max 660px (860px for Shelf and Watch) |
| Dock | Fixed at the bottom, full width with 14px margins, **icon over label** | Fixed, centred, 22px from the bottom, **icon beside label** |
| Sheets | Rise from the bottom, full width | Centred dialog, 430px |
| Send tiles | 2 columns, 3 when there are 5 or more devices | 4 columns |
| Watch grid | 2 columns | 4 columns |
| Shelf | Segmented: My Shelf / From my devices | Both side by side |

- Content scrolls **under** the dock. Give `main` bottom padding of at least `calc(var(--dock-h) + 64px + env(safe-area-inset-bottom))`.
- Remove the footer from the main view. Version, Open source, Privacy and Terms move to the bottom of **This device**.

---

### Every platform

Android, Mac, Windows, Linux and browsers all load the **same page** (`templates/index.html`). Change it once. Never fork the UI per platform.

| Platform | Runs in | What to respect |
|---|---|---|
| **Android** app | WebView, Android 10+ | Back closes the sheet, then goes to the last place, then leaves. Files shared from other apps land on Send. The app already pads for the system bars. |
| **Android** browser | Chrome and others | The address bar hides and shows: use `dvh`, never `100vh` alone. |
| **iPhone, iPad** browser | Safari | Safe areas with `env()`. Inputs 16px or larger. No clipboard reading over plain `http`. |
| **Mac** app | WebKit window, macOS 11+ | Its own title bar stays. ⌘ shortcuts. Hover states. |
| **Windows** app | WebView2 window | Ctrl shortcuts. High contrast mode: shapes need borders (`forced-colors`). |
| **Linux** | The default browser | Same as a desktop browser. |
| **TV** browser | Unknown, often old | Arrow keys and Enter only. Large focus ring. |
| **A visitor's** browser | Any | One page: send, and their own files. No dock when there is only one place to go. |

Use `(hover: hover)` for hover effects and `(pointer: coarse)` for touch sizes. Never test for a platform by name in CSS.

---

## 5. Components

Reuse the existing class where one is named.

### Dock (locked, code in `dock.patch`)

| Part | Spec |
|---|---|
| Places | **Send, Shelf, Watch**, in that order. Three at most. |
| Action | **Clipboard**, separate, on the right. The only blue item. |
| Current place | Black or white text on a grey pill (`--mark`). **Not blue.** |
| Size, phone | 64px high, 14px side margins, icon over a 12px label, Clipboard 78px wide |
| Size, 600px and up | Centred, 124px per place, icon beside a 14px label |
| Phone on its side | 52px high |
| Motion | The pill slides, 320ms. No slide with reduce motion. |
| Files waiting to be sent | The send bar replaces the dock |
| Focus ring | Keyboard only, inside the shape |

How it works: each section in the template has `data-in="send"` (or `watch`, `recent`, `clipboard`). `dock.js` shows one place at a time from the address (`#send`, `#watch`…). It doesn't move or rebuild anything, so the other modules don't know about it.

**To add Shelf:** put `<section id="shelf-section" data-in="shelf">` in the template. The tab appears by itself. Until then the dock has two places. A place with nothing in it stays in the dock and says so (`#watch-none`, `#clipboard-none`).

### New icons

`dock.patch` adds `i-swap`, `i-shelf`, `i-tv`, `i-clip`. Also add these for later phases:

```html
<symbol id="i-add-device" viewBox="0 0 24 24"><rect x="4" y="3" width="10" height="18" rx="2.4"/><path d="M8 17.8h2M19 9v6M16 12h6"/></symbol>
<symbol id="i-sliders" viewBox="0 0 24 24"><path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/></symbol>
```

### The rest

| Component | Reuse | Spec |
|---|---|---|
| **Main button** | `.btn .btn-primary` | 48px high, fully round. One per screen or sheet. |
| **Row button** | `.btn .btn-tinted .btn-small` | 36px high, touch area at least 44px. Label is a verb: Open, Play, Copy, Retry. |
| **Quiet button** | `.btn` with `--fill` | 48px high. |
| **Icon button** | `.icon-btn` | 44 × 44px, always an `aria-label`. |
| **Row** | `.row` in `.list.card` | 68px or taller. Thumbnail 46px, title one line, detail one line. Tapping the row opens the file sheet. At most one button. |
| **Device tile** | `.device`, `.device-button`, `.device-ring` | Avatar 60px (76px desktop). Tap selects: 2.5px accent outline and a tick. Sending shows the ring. Asleep: 45% opacity, "Asleep". |
| **Segmented** | `.segmented` | Track `--fill`, 40px. Two or three choices only. |
| **Switch row** | new `.switch-row`, `role="switch"` | Whole row toggles. 52 × 32px switch. |
| **Sheet** | `<dialog class="sheet">` | Title left, close button right. Phone: pinned to the bottom, 28px top corners, drag bar to dismiss. |
| **Activity pill** | new `.live-pill` | 44px, centred 10px above the dock, only while something moves. Ring, "3 transfers", "40%". Tap opens Activity. |
| **Toast** | `.toast` | At the **top** (the dock owns the bottom). At most one button. |
| **Problem banner** | new `.notice` | One sentence and one button, at the top of the screen. |
| **Empty state** | `.empty` | One line on what goes here, one button if there is one. |

---

## 6. Screens

Places have addresses, so **Android's Back button works**: `MainActivity.kt` already calls `webView.goBack()`. When you add sheets, push a history entry for each, so Back closes the sheet first.

**Activity and Clipboard are full places in the app** (`#recent`, `#clipboard`), not modal sheets as in the prototype. A modal dialog would block the toasts, and with them **Undo**. Keep them this way.

### Send (start screen)
- **Top bar:** "Send to". Icons: Add device, Activity (clock), This device (sliders).
- Device tiles, then **Choose files**.
- With devices selected: also a **Clipboard** button, and "For Pixel 8 and Galaxy Tab S9".
- Below: one row with the newest file you received.
- Desktop hint: "Or drop files on a device". The whole window accepts drops, as now.
- **After files are chosen** (picker, drop, paste or Android share): the existing `#send-bar` **replaces the dock** until you send or clear. Show the files, "To …", and **Send**. Preview, Folder, Text and Fast go behind one "…" button there.
- **No devices:** one card, "Add your first device", one button. Keep the "Not seeing a device?" help.

### Shelf *(needs backend, section 10)*
- **My Shelf:** files from this device. The detail line says who can see each one: "Pixel 8 and Galaxy Tab S9", "On Watch", or "Open on 2 devices" while in use. Button: **Add**.
- **From my devices:** grouped by device name. One button per file: Play or Open.
- **Adding a file:** choose the file, then the devices. Suggest the last choice. No device is added silently.

### Watch
- First row: **On a TV or any browser**, with the address. Opens a sheet with the QR code.
- **On this Wi‑Fi:** a grid of shared videos, each with a badge for its device. Button: **Share a video**.
- Keep the current step where only you see the video before you share it.
- A video the browser can't play is dimmed and says so. Keep the existing **Save** fallback.
- **A visitor's browser with no app** opens on Watch when videos are shared. It must work with only arrow keys and Enter, for TV remotes: large tiles and a 4px white focus ring.

### Clipboard (from the dock)
1. "Copied on this Mac": a preview, up to 3 lines.
2. One tap per device: tapping **sends at once**.
3. **Recent:** 3 rows with Copy, then "See all" with the existing search and Clear.
4. **Settings** row: clipboard sync, sharing per device, retention.
- Where the browser can't read the clipboard without asking, show a **Paste** button in place of the preview.
- Text that looks like a password still asks first. Never remove that check.

### Activity (from the clock or the pill)
- Segmented: All / Received / Sent. **Now** on top, then grouped by day.
- **Received** holds the current library: search, filter, sort, grid view, Download all, show in folder.
- One job is one row, however many files or devices. While it runs, it lists a line per device.

### File sheet (tap any row)
Preview, name, size and where it's from. **Play/Open** and **Send to…**, then a short list: Who can open it, Anyone on this Wi‑Fi can watch (videos), Copy link, Save, Show in folder, Delete.

### Add a device sheet
Segmented: **My device / Guest**.
- **My device:** QR, 6-digit code with its expiry, Enter a code, Copy address. Under "More options": Encrypted transfers only, other addresses, HTTPS fingerprint.
- **Guest:** opening the tab makes the link. QR, countdown, "Works once", Copy link, Share, Cancel link. Say what a guest can and can't do.

### This device sheet
Name (rename), visible nearby, notifications, start at login, clipboard sync, paired devices with Remove, guests with Remove, shortcuts, version and links.

### Incoming request
Unpaired devices only, one at a time. Decline and Accept. "Accept all 2" when more are waiting. Keep the duplicate-file choices and the "not encrypted" warning.

---

## 7. When there are many

| Case | Show |
|---|---|
| One send to three devices | One row, "To 3 devices · 1 of 3 done" |
| Several jobs | One pill, "4 transfers 34%" |
| Queue | Two run, the rest say "Next" (current behaviour) |
| One device fails | "2 of 3 delivered" and Retry, which resends only to the one that missed it |
| A device sleeps | Its files dim, transfers say "Paused" and carry on when it wakes |
| Several unpaired requests | One sheet at a time |

---

## 8. Words, motion, access

**Words.** Send *copies*. Shelf *opens on devices you pick*. Watch *plays for anyone on the Wi‑Fi*. Never mix them.

| Say | Don't say |
|---|---|
| Asleep | Offline, unreachable |
| Waiting for a yes | Pending |
| Next | Queued |
| 2 of 3 delivered | Partially failed |
| Ready to paste | Clipboard synced |

**Motion.** 320ms with `--spring`. Press feedback on touch-down (`scale(.97)`). Nothing blocks taps while it moves. With *reduce motion*: fades only.

**Access.**
- Targets 44px or larger. Focus ring for keyboard only (`:focus-visible`).
- After a list redraws, focus stays where it was. Sheets return focus to what opened them.
- Every current keyboard shortcut still works. `/` opens Activity with search focused.
- Toasts and transfer changes are announced (existing live regions).

---

## 9. Where everything goes

| Today | Goes to |
|---|---|
| `#connection` "Ready" | Hidden while online. `.notice` when offline. |
| `#connect-button` | Add device icon on Send, and in This device |
| `#notify-button` | This device |
| `#me-name`, `#me-status`, `#me-allow` | This device. Not visible → `.notice` with the Allow button |
| `#nearby`, `#device-grid`, `#select-all` | Send. Select all appears after the first device is selected |
| `#dropzone`, `#file-input` | Choose files button. The dashed card goes; dropping anywhere stays |
| `#dropzone-clipboard`, `#send-clipboard` | Clipboard button |
| `#send-bar` and its options | Replaces the dock while files are waiting |
| `#keep-place-row` | In the send bar's "…" menu, only when photos or videos are chosen |
| `#watch-section` | Watch |
| `#activity`, `#transfers` | Activity → Now, and the pill. They also stay on Send until the pill exists |
| `#history-section` | Activity |
| `#clipboard-section`, `#clip-dialog`, `#sync-dialog` | Clipboard |
| `#library` | Activity → Received |
| `#invite-block` | Add a device → Guest |
| `.footer` | Bottom of This device |
| Star, quick send, "…" on a tile | One "…" on the tile, 44px, and it doesn't select the tile. Screen readers: "More for Pixel 8". Long-press and right-click open it too. In this order: Send files, Favourite, then Pair or Remove pairing. Favourites still come first in the grid, and Alt+1 to 9 still sends |
| Paired badge | Gone. An unpaired device says "Not paired" in its detail line, in place of "Android" or "Windows". A paired one shows nothing extra, nor do browsers (they can't be paired); a visitor, who can't pair, doesn't see it. Sending, Waiting, Asleep and slow connection come before it in that line |
| “Reconnecting…” | Send: the device's detail line and the transfer's row, while a big send waits for a lost link (up to a minute) |
| Slow connection warning, Everyone nearby | Send, only when they matter |
| `#send-text`, `#send-folder` | A small round "…" beside Choose files: Text, then Folder. Screen readers: "More ways to send". The send bar's "…" has the same two first, then its own options. In the Android app, Folder opens Android's own folder picker; an app too old to have one hides it |
| Tapping a device | Only selects it. The send bar opens when files, a folder or text are waiting. Selected devices stay selected when Text or Folder is chosen |

If something on screen isn't in this table, **stop and ask**. Don't drop it.

---

## 10. Not built yet

Don't show these until they work.

| Feature | State at `4fc43d6` |
|---|---|
| **Shelf** (share with chosen paired devices, open in place) | No code. Needs an API, per-device permission and range reads. |
| **Shelf in Android's file picker** | No `DocumentsProvider`. |
| **"Post or share…"** for a Shelf file | Needs Android's share intent with a readable file address. |
| **One Watch address for all devices** | `watching` in `app.py` holds only this device's videos. |
| **Watch list survives a restart** | Kept in memory only. |
| **Guest access ends after 1 day** | Guests get the normal 30-day session. **Security fix, do this first.** |
| **Guests ask before each file** | Guests count as paired, so files are accepted. **Same fix.** |
| **Remove a guest, cancel a guest link** | No endpoint. |
| **New guest link gets the right time limit** | In `create_invite` (`mesh.py`) the clean-up loop overwrites `ttl`. |

---

## 11. Build order

One phase per pull request. After each: `make check`, then look at it at 360, 700 and 1280px in light and dark.

| Phase | Do | Done when |
|---|---|---|
| **0** | Guest security fixes, with tests | A guest is signed out after 1 day, and their files ask first |
| **1** | Apply `dock.patch` | Every current feature is still reachable, all tests pass |
| **2** | Send screen, send bar replaces dock, This device sheet, notice | No "Ready" text; first run shows one button |
| **3** | Activity: pill, filters, library as Received | 5 transfers show one pill |
| **4** | Clipboard screen | Copy on the Mac → 2 taps → ready to paste on the phone |
| **5** | Watch screen, TV page, Add device with Guest tab | Arrow keys alone can play a video |
| **6** | Shelf backend, then the Shelf screen | The three-device checks below pass |
| **7** | Android file picker and share | Post a Mac video from a phone app with nothing saved first |

**Order can change, the design can't.** Phase 0 and 1 don't depend on each other.

**Three-device checks (phase 6):** two devices open the same file together. Each device sees only what was shared with it. One device going offline doesn't affect the others. Turning off one device's access closes the file there only.

**Every phase:** also run `python scripts/screenshots.py`, and add a line to `CHANGELOG.md`.
