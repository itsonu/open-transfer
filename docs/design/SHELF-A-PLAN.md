# Shelf step A: plan

Approved and built on 1 January 2027 (`shelf.py`, tests in `tests/test_shelf.py`). Step A is the backend only: the list, who may open what, and
reading. No screens. Rules are in [SHELF.md](SHELF.md).

## In short

Watch (`watch.py`) already lets a paired app read parts of a file, signed and encrypted, with a
new key for each request and nothing copied. Shelf uses the same way of reading. What's new: any
kind of file, a list of allowed devices for each file, and a list that survives a restart.

| Part | Plan |
|---|---|
| New file | `shelf.py`, with its own list. Watch stays separate. |
| Shared with Watch | `Share`, `ranged`, `_unseal`, and the signed request in `_ask` / `answer`, which take the address and purpose as arguments instead of always "watch" |
| New crypto | None |

## 1. API

**For this device's own window** (owner only; a visitor or guest gets 403)

| Request | Does |
|---|---|
| `GET /api/shelf` | `files`: mine, with `allowed`, `open` (devices reading it now) and `missing`. `nearby`: other devices' files that I may open, with `from` and `asleep`. `devices`: every paired device, to choose from |
| `POST /api/shelf` `{name, devices}` | Puts a received file on the Shelf |
| `POST /api/shelf/pick` | Opens the system file dialog, for one or more files. Answers `{files}`, each with `new`, or `{canceled: true}`. They are on the Shelf for nobody until devices are chosen |
| `PUT /api/shelf/devices` `{files, devices}` | Changes who can open these files. Only paired devices are accepted |
| `DELETE /api/shelf/<id>` | Takes it off. The file itself is not touched |
| `GET /api/shelf/<id>` | Opens my own file |
| `GET /api/shelf/from/<device>/<id>?v=<version>` | Opens another device's file, with ranges. `&save=1` keeps a copy. The list gives this address. `503 asleep` while that device is asleep |

**Between apps:** one address, `POST /api/p2p/v1/shelf`, signed with the pair key. The sealed
request is empty for "my list", or `{id, version, start, stop}` for part of a file.

Each app says a random number in its hello, as Watch does. It changes when the list changes, so the
others know to ask again. An app without that number is too old for Shelf.

## 2. Where the list is stored

`shelf.json` in the app's state folder, next to `clipboard.json`, readable only by this user and
written in one step (`write_private`).

```json
{"files": [{"id": "random", "path": "/full/path/film.mov", "added": 1767225600, "allowed": {"d-…": 1767225000}}]}
```

- The path stays in this file. Others get id, name, size, type, modified time and version.
- Size and time are read from the disk each time, never stored.
- A file that moved or was deleted stays in my list as `missing`. Others don't see it.
- `allowed` holds each device with the time it was paired (see 3).
- Android gives an address (`content://…`) instead of a path. Step B adds it to the entry.

## 3. How permission is checked

On the device that holds the file, for every request and again before every 256 KB sent:

1. The request is signed by a device that is paired now.
2. That device is in this file's `allowed`.
3. The file is still on the Shelf.
4. The file's version (size and modified time) is the one that was asked for.

- A wrong id and a file you may not open get the same answer, "not found", so ids can't be tested.
- Taking a device off, taking the file off, or unpairing ends an open read at the next 256 KB. What
  the other device already has in its buffer can still play for a moment.
- Access belongs to one pairing. A pairing can end in two places in the code: here
  (`Mesh.unpair`) and when another device removes it from the whole network
  (`SyncEngine._forget`). So `allowed` holds the time of the pairing, and access counts only while
  that same pairing is there. Pairing again doesn't bring old access back, however it ended.
- Only ordinary files can be added. No folders for now.

## 4. How range reads stay encrypted

- Every request does its own handshake (`ot-file/2`), so every answer has its own key. Seeking
  back, or reading a file that changed, never uses a key twice.
- The file is cut into 64 KB records, each sealed and checked on its own. To read from the middle,
  the holder sends only the records that contain that part.
- The purpose is "shelf", so a Shelf answer can't be passed off as a Watch answer.
- At most 256 KB of a file is in memory per read, whatever its size.
- The list (names too) is sealed. A listener sees sizes and timing only, as with transfers.
- There is no plain fallback between apps.
- If the file changes during a read, the stream stops before its end, and the next request gets
  "This file changed". A player or a save never takes the cut-off part for the whole file.

## 5. Limits

- **A change that keeps both size and modified time isn't noticed.** Checking contents would mean
  reading the whole file first.
- **The list number in the hello is the same for everyone.** A device with no access can tell that
  a Shelf changed, but not which files, how many, or for whom.
- **A new key means choosing again.** If a sync network gives two paired devices a new key (only
  when that crosses with them pairing by code), the file's access must be given again.
- **A file is known by its place.** If a file is deleted and another gets the same name in the same
  folder, the devices that could open the old one can open the new one.
- **A Shelf holds 500 files.**
- **Each open file uses one of the server's 32 threads** (24 on Android). One device can have 6
  reads at a time, so it can't block the others. The next one is told to try again.
- **HTML and SVG files are never shown inside the app's page**, only saved, as today.

## 6. Tests, written first

Two and three real apps in one test, as for Watch:

- two devices read the same file together; one going away doesn't affect the other
- each device sees only its files, in the list and by asking for an id directly
- removing one device ends its open read and keeps the other's
- a guest, a visitor and an unpaired app are refused
- unpair, then pair again: no access, for both ways a pairing can end
- nothing is copied: the state folder and the received files stay the same size
- the end of a file over 4 GB, with memory staying flat
- a file changed during a read stops with a clear message; a deleted one is `missing`
- the list survives a restart; no path in any answer to another device
- a recorded connection contains neither the file's name nor its contents

| Rule in SHELF.md | Where in this plan |
|---|---|
| 1 Nothing copied | 2, 6 |
| 2 Allowed devices only | 3 |
| 3 No path leaves | 2, 6 |
| 4 Off means off | 3 |
| 5 Range reads | 4 |
| 6 As private as a transfer | 4 |
| 7 Survives a restart | 2 |
| 8 Watch separate, no guests | 1, 4 |
| 9 Changed or missing | 2, 3, 4 |

The checks by hand on your real devices come with steps B and C, when there is a screen.

## 7. Decisions (both as recommended)

**1. iPhone and iPad.** SHELF.md says they can view and save Shelf files in the browser. It also
says only paired devices may open them, and that visitors never see Shelf. A browser can't be paired,
so both can't be true.
*Recommended:* leave iPhone out of step A. They can still be sent files, and can play Watch videos.

**2. Putting files on the Shelf from Android.** It needs Android code that keeps permission to a file
after a restart, and a file chooser to test it with.
*Recommended:* in step A Android can open files, which is your Mac to phone case. Adding files from
Android comes in step B, with the screen.
