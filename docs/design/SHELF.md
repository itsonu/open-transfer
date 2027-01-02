# Shelf: build spec

Read `DESIGN-SYSTEM.md` first. This file is phases 6 and 7 of its build order. It replaces every earlier "Phone Shelf" prompt.

## Goal

All my devices should feel like one device. Any device running Open Transfer (Mac, Windows, Linux, Android) can put selected files on its **Shelf**. Any number of my paired devices **that I select** can open them directly, without sending or receiving.

**Main use:** a video made on my Mac, posted from my Android phone. Get Mac → Android right first.

| Device | Put files on its Shelf | Open files from other Shelves |
|---|---|---|
| Mac, Windows, Linux | Yes | Yes, in the app |
| Android | Yes | Yes, in the app, then in Android's file picker |
| iPhone, iPad | No | View and save in the browser |

A file is available only while the device holding it is awake and on the same network. Say so in the UI, don't hide it.

## Words

"Shelf", never "Phone Shelf". **My Shelf** = files from this device and who can open them. **From my devices** = files on other devices' Shelves, grouped by device.

## Rules

1. **Nothing is copied or uploaded** when a file goes on the Shelf. Store where it is, not the file.
2. **Allowed devices only.** The device holding the file checks every request: signed by a paired device, and that device is on this file's list. Hiding it in the UI is not enough.
3. **No path ever leaves the device.** Others get a random id, name, size, type and modified time.
4. **Off means off.** Removing a file, removing a device, or unpairing stops access at once, including a file that is open.
5. **Range reads.** Opening a 30 GB video must not read it all. Seeking must work. Never load a whole file into memory.
6. **As private as a transfer.** Files between paired apps are encrypted today. Don't ship Shelf reads as plain HTTP between paired apps. If that is hard with range reads, explain the options and ask before choosing.
7. **Survives a restart.** Keep the list on the app side, like the clipboard settings.
8. **Watch stays separate.** Watch is for anyone on the Wi‑Fi. Shelf is only for selected paired devices. Guests and visitors never see it.
9. **Changed or missing files say so.** If the file was edited mid-read, stop with a clear message. If it moved or was deleted, show it as missing and offer Remove.

## Build on what exists

| Need | Look at |
|---|---|
| Signed requests between paired apps | `X-OT-Auth` in `mesh.py` and `mesh_api.py` |
| A per-device allow list | `clipboard.py` (`allowed`) |
| Serving a file in place, with ranges | `serve.py`, and `watch_stream` in `app.py` |
| Choosing a file in the system dialog | `picker.py`, `/api/watch/pick` |
| Encryption | `filecrypt.py`, `docs/encryption.md` |
| Handing a file to another Android app | `FileProvider` in the manifest, `SharedFiles.kt` |

On Android a chosen file is a `content://` address, not a path. Keep permission to it across restarts (`takePersistableUriPermission`), and handle losing it.

## Steps

One pull request each. `make check` must pass every time.

**A. Backend.** The list, permissions and reading, with tests for every rule above. No UI.

**B. Screens.** Add `<section id="shelf-section" data-in="shelf">`; the Shelf tab then appears by itself.
- My Shelf: each row says who can open it. "Open on 2 devices" while in use. One **Add** button.
- Adding: choose files, then devices. Suggest the last choice. Never add a device silently.
- From my devices: grouped by device. One button per file: Play or Open. Asleep devices are dimmed.
- If the other device sleeps while a file is open: "Paused. MacBook Pro is asleep." It carries on when it wakes.

**C. "Post or share…" on Android.** From a Shelf file, open Android's share menu so another app can take it. Many apps only show their own gallery, so this matters more than the file picker. Stream it if the other app can read a stream. If it can't, make a temporary copy, show progress, and delete it afterwards. Tell me which apps need the copy.

**D. Android's file picker.** A `DocumentsProvider` named Open Transfer that lists From my devices, with seekable reads (`openProxyFileDescriptor`).

## Done when

Automated:
- Two devices open the same file together.
- Each device sees only the files it was selected for, in the list **and** by asking for the id directly.
- One device going offline doesn't affect the others.
- Turning off one device closes the file there and keeps it open on the other.
- A guest, a visitor and an unpaired device are all refused.
- Seeking to the end of a file over 4 GB works, with flat memory use.
- The list survives a restart.

By hand, on my real devices (give me the steps, don't claim you did it):
- Mac video → open on the Pixel → post it from the app I use.
- Three devices at once. Then sleep the Mac in the middle.

## Not now

Shelves as a folder in Finder, Explorer or Linux file managers. An iPhone or iPad file picker. Access from outside the home network.
