# Test report, 1 January 2027

Branch `redesign`, commit `adfa330`, version 4.1.2. Nothing was fixed, pushed or released. Every test file name started with `OT-TEST`.

## 1. Bottom line

**Not ready.** Files are never damaged: every file that finished had the right checksum. But long sends are cancelled, and the app does send twice in some cases.

- **Worst problem:** a send between two apps is cancelled after about 10 minutes, even while it is moving. So a big file on slow Wi-Fi can never arrive.
- **Next:** when the link drops for 2 seconds during a big send, the send stops for good (3 of 10) with a wrong message.
- **Sent twice is real.** The clearest way to get it: the answer to **Send** is lost and you press Send again (10 of 10). A double-click on Send in a browser also does it (1 of 10 on a fast link, 5 of 10 when the answer takes 0.3 s).
- **Downloaded twice is real.** A double-click on Download in Chrome saves the file twice (10 of 10).
- **Not found:** a double-tap on Send in the Android app or the Mac window never sent twice. On the phone I also tried it under load.
- **15 minutes of load:** 784 of 788 transfers right. The other 4 fell in the 15 seconds when I cut the emulator's network. No crash, nothing stuck.

### Devices

| Device | Build | Notes |
|---|---|---|
| Phone, Nothing A015, Android 16 ("Nirakara") | `adfa330`, release key | Installed over the Play copy, data kept. **Play no longer counts as the installer** |
| Emulator, Android 15 | `adfa330`, debug key | Own network. The Mac reaches it with `adb forward`, the phone through a relay on the Mac |
| Mac app, real window | `adfa330`, ad-hoc signed | Port 5001, because AirPlay uses 5000 |
| Chrome 159 on the Mac | page from the Mac app | Clean profile |
| Safari on the Mac | page from the Mac app | |
| Safari on iPhone 18 Pro **simulator**, iOS 27 | page from the Mac app | Says nothing about a real iPhone |

## 2. Feature × device

**Pass (s)** = done on that device's screen. **Pass (a)** = done through the app's own API on that device, so the buttons were not tested. **NT** = not tested. **–** = does not apply. Numbers point to the bugs below.

| Feature | Phone | Emulator | Mac app | Chrome | Safari (Mac) | iPhone Safari (sim.) |
|---|---|---|---|---|---|---|
| Other devices are listed | Pass (s) | Pass (s), added by address | Pass (s) | Pass (s) | Pass (s) | Pass (s) |
| Pair with a code | Pass (s) | Pass (a) | Pass (a) | – | – | – |
| Pair with QR | Camera NT; content of the code right | Camera NT | QR on screen decodes right | – | – | – |
| Guest link | NT | NT | Pass (a) as host | Pass (s) as guest | NT | NT |
| Rename | NT | Pass (s) | Pass (a) | NT | NT | NT |
| Remove a pairing | Pass (a) | Pass (s) | Pass (a) | – | – | – |
| Send to one | Pass (s) | Pass (s) | Pass (s) | **Fail 3, 4** | Pass (s) | Pass (s) |
| Send to several / everyone | NT | NT | Pass (a) | NT | NT | NT |
| Accept | Pass (s) | **Fail 9** | Pass (s) | Pass (s) | Pass (s) | Pass (s) |
| Decline | Pass (s) | Pass (s) | Pass (s) | NT | NT | NT |
| Cancel while sending | Pass (s) | Pass (s) | Pass (a) | NT | NT | NT |
| Pause / resume | **Fail 6** | **Fail 6** | NT | Pass (s) | NT | NT |
| Retry | **Fail 2, 7** | NT | NT | **Fail 3** | NT | NT |
| Queue, 10 quick sends | NT | NT | NT | Pass (s) | NT | NT |
| Download | – | – | – | **Fail 5** | NT, asked for a lasting permission | Pass (s) |
| Download all | – | – | – | Pass (s) | NT | NT |
| Folder | Hidden in the app | Hidden in the app | NT | Pass (s) | NT | NT |
| Text and links | Pass (s) | Pass (s) | Pass (a), received | NT | NT | NT |
| Clipboard button with a device chosen | NT | Pass (s) up to the send bar | NT | NT | NT | NT |
| Clipboard sync | Pass (s); tile and screen off NT | Pass (s), also tile and screen off | Pass (s) | – | – | – |
| Watch: play | Pass (s) | Pass (s) | Pass (s) | Pass (s) | Pass (s) | Pass (s) |
| Watch: share a video | Pass (a) | NT | Pass (a) | – | – | – |
| Activity and search | Pass (s) | Pass (s) | NT | **Fail 13** | NT | **Fail 15** |
| Preview | Pass (s) | Pass (s) | NT | Pass (s) | NT | NT |
| Notifications | **Fail 10** | **Fail 10** | NT | NT | NT | NT |
| Share menu, into the app | Pass (s) | Pass (s) | – | – | – | – |
| Share menu, out of the app | NT | Pass (s) | – | – | – | – |
| Light and dark | Dark pass; light NT | Pass | Light pass; dark NT | Pass | Light pass; dark NT | Pass |
| Landscape | NT | Pass | – | Pass | – | Pass, Send only |
| Large text | NT | **Fail 16** at 200%, fine at 130% | NT | NT | NT | NT |
| Shelf | Not built | | | | | |

### Sent twice / downloaded twice

I compared requests, files on disk, checksums and rows on screen.

| Case | Result |
|---|---|
| Double-tap Send, phone (share menu) | One copy each, 10/10. Same with six other transfers running, 10/10 |
| Double-tap Send, emulator (share menu) | One copy in 9 of 10; in one try nothing was sent |
| Double-click Send, Mac window | One copy in every try that sent (12) |
| Double-click Send, Chrome | **Twice: 1/10 fast link; 5/10 when the answer takes 0.3 s** (bug 4) |
| Send again after its answer was lost, Chrome | **Asked twice 10/10**, one file saved (bug 3) |
| Retry, its answer lost, Chrome | **Asked twice 10/10**, one file saved (bug 3) |
| Double-click Retry, fast link | Once, 10/10 |
| Double-tap Accept | One file: phone 10/10, Chrome 10/10, emulator's notification 4/4, iPhone and Safari 1/1 |
| Accept in the Mac window and in Chrome on the same Mac at once | One file, 10/10 |
| Double-click Download, Chrome | **Saved twice 10/10** (bug 5) |
| Download all | Each file once in the zip |
| Same browser open in two tabs | One file |
| One file to phone and emulator at once | One copy on each, 10/10 |
| One photo, and 4 files, from Android's share menu | One copy each |
| App in the background for 5 s | One file |
| Pause and resume, or 4 s offline, Chrome → phone, 120 MB | One file, right checksum |
| Link cut in the middle, phone → emulator | No double file. Often fails instead (bug 2) |
| Real Wi-Fi drop on the phone | **Not tested**, as agreed |

### Encrypted and not encrypted

30 MB files. All checksums were right and the label on screen matched in every row. I also recorded the traffic: the test text was readable only in Fast mode.

| MB/s | Mac → phone | Phone → Mac | Mac → emu. | Emu. → Mac | Phone → emu. | Emu. → phone |
|---|---|---|---|---|---|---|
| Paired, encrypted (does not ask) | 17.4 | 7.3 | 71.5 | 7.1 | 7.0 | 6.2 |
| Not paired, encrypted (asks) | 14.7 | 5.8 | 65.5 | 6.1 | 6.1 | 5.7 |
| Fast, not encrypted (asks) | 17.8 | 7.4 | 200.6 | 6.7 | 6.9 | 3.9 |
| 200 MB, paired / Fast | 16.7 / 17.8 | 7.7 / 7.7 | | | | |

| Case | Result |
|---|---|
| "Encrypted transfers only" on, a real old version 3.3.0 sends unencrypted | Refused with a clear message on phone, emulator and Mac |
| "Encrypted transfers only" on, sending to 3.3.0 | Refused with a clear message from phone and Mac |
| "Encrypted transfers only" on, Fast from a current app | **Not refused: it asks, with a red warning.** `docs/encryption.md` says so, but it differs from your test request. See Decision A |
| Chrome over http | Says "not encrypted". Right |
| Chrome over https (`--https`) | Says "encrypted in transit". Right in both directions |
| Safari over https | Not tested |

### Stress

| Test | Result |
|---|---|
| 15 minutes, all 6 app directions at once, plus Chrome sending, receiving and watching | 784 of 788 right, 16.6 GB. Chrome 103 of 103 rounds right. Safari and the iPhone did not send or receive in this test |
| Memory, start / highest / end | Phone 180 / 405 / 300 MB. Emulator 133 / 153 / 146. Mac 126 / 173 / 147 |
| Crashes, stuck transfers, wrong checksums | None |
| 500 small files (5.6 MB) in one send | All right, but slow: 138 s Mac → phone, 208 s phone → Mac (bug 8) |
| One 4.39 GB file, Mac → phone | **Fail, 2 of 2:** cancelled after 626 s and 678 s, still moving at about 3 MB/s (bug 1) |
| One 4.39 GB file, Chrome → Mac app | All right, 70 s, 63 MB/s |
| 200 MB, phone → emulator | Right, 2.0 MB/s on the slow link. An earlier try failed because of my relay |
| 10 sends queued quickly, Chrome → Mac | All right, 3.5 s |
| Emulator's screen off for 60 s under load | No failures. The app kept working, so this is not a deep sleep |
| Emulator loses its network for 15 s under load | The two running sends fail within 10 s: "Lost connection to …". No half files. It recovers by itself |
| Two devices watch the same video during transfers | Chrome looped it for 15 minutes with 9 short waits. The iPhone played it to the end twice; I did not count its waits |

## 3. Bugs, worst first

### 1. A send is cancelled after 10 minutes, while it is still moving
- **Device:** Mac app → phone, 2 of 2.
- **Steps:** send the 4.39 GB file while the Wi-Fi is slow. Leave the window open.
- **Expected:** it finishes. **Actual:** cancelled after 626 s with 1.49 GB arrived, and after 678 s with 2.07 GB: "Stopped partway: the window sending it closed." The window was open. The app says to choose the file again; I did not try to resume it.
- **Cause:** `mesh.py` `_expire_sessions()` ends a send 10 minutes after the page's last piece (`job.active`). `_push_chunked()`, which moves the file from app to app, never updates that time. From the code, every app-to-app send that needs more than 10 minutes after the page has handed it over is hit: about 4.6 GB at the 7.7 MB/s the phone reaches.
- Both sides cleaned up: no half file was left.

### 2. A 2-second link drop ends a big send, with the wrong message
- **Device:** phone (real screen) → emulator, through a relay that cuts the link. Not a real Wi-Fi drop.
- **Steps:** share a 68 MB video, choose the device, Send. Cut the link for 2 s in the middle.
- **Expected:** it carries on. **Actual:** Failed, "The receiver hasn’t accepted yet."
- **How often:** 3 of 10. [Screenshot](test-report-2027-01-01/wrong-error.png)
- **Cause:** `mesh.py` `receive_chunk()` tries to decrypt a piece that was cut short, takes it for a damaged file and marks the whole transfer as failed. The sender's next try is then refused with that message. `receive_file()` handles a cut piece correctly.

### 3. Sent twice when the answer to Send or Retry is lost
- **Device:** Chrome → Mac app.
- **Steps:** press Send; the request arrives but its answer is lost ("Can’t reach the sharing computer"). Press Send again. The same happens after Retry.
- **Expected:** one request. **Actual:** the receiver is asked twice. The unused request stays in the receiver's Transfers as accepted for up to 10 minutes.
- **How often:** Send 10 of 10, Retry 10 of 10. One file was saved each time. [Screenshot](test-report-2027-01-01/lost-answer.png)
- **Cause:** `nearby.js` `startSend()` keeps the files ready when no answer comes, and the server cannot see that the second request is the same one. `retryJob()` starts a new send after any error.

### 4. Double-click on Send in a browser sends twice
- **Device:** Chrome → Mac app. The Android app and the Mac window are not affected.
- **Steps:** choose a device and a file, double-click Send.
- **Actual:** two requests, and the second copy is saved as `name (1)`.
- **How often:** 1 of 10 with clicks 10 ms apart. None of 10 at 120 or 250 ms on a fast link. 5 of 10 at both gaps when the answer takes 0.3 s, which is normal on slow Wi-Fi.
- **Cause:** nothing stops `sendStaged()` (`nearby.js:842`) from running twice before the first answer.

### 5. Double-click on Download saves the file twice
- **Device:** Chrome. **How often:** 10 of 10. Safari on the Mac not tested. The iPhone asks before saving.
- **Cause:** plain download links with no guard (`app.js:329`, `354`, `484`; `nearby.js:1603`).

### 6. Pause does not pause between apps
- **Device:** phone → Mac, and emulator → Mac.
- **Steps:** send 68 MB, tap Pause.
- **Actual:** it shows "Paused at 98%", but another 44, 48 and 61 MB went out in the next 10 s.
- **How often:** 3 of 3 on the phone, 1 of 1 on the emulator. Resume ends with one correct file. [Screenshot](test-report-2027-01-01/paused-at-98.png)
- **Cause:** `pauseJob()` (`nearby.js:1232`) pauses only the step from the page to its own app.

### 7. A saved file is shown as Failed
- **Device:** phone → emulator. **Steps:** the answer to the last piece is lost.
- **Actual:** the file is saved and right, but the sender shows Failed, "The receiver hasn’t accepted yet." **How often:** 1 of 1.
- **Cause:** `receive_chunk()` checks that the transfer is open before it checks that the file is already done.

### 8. Very slow when the Wi-Fi answers slowly
- **Device:** phone ↔ Mac app.
- **Actual:** 500 small files (5.6 MB) take 138 s and 208 s. The 4.39 GB file moved at 2 to 4 MB/s, against 17 MB/s earlier the same night. [Screenshot](test-report-2027-01-01/500-files-11-min.png)
- **Not only the network:** ping had gone up from 7 ms to 150–300 ms, but a plain connection reached 6.6 and 9.4 MB/s when it had the link alone.
- **Likely cause, read from the code:** `_push_chunked()` (`mesh.py:2517`) opens a new connection for every 2 MB, and waits for each answer before the next piece. Small files go one at a time, each on its own connection.

### 9. The second tap of a double-tap presses what is behind
- **Send → the Watch page opens:** phone 5 of 5, emulator 5 of 5, Mac window 5 of 5. [Screenshot](test-report-2027-01-01/second-click-opens-watch.png)
- **Accept → the file picker opens:** emulator 8 of 8, phone 0 of 6.
- **Cause:** the bar or the dialog goes away at once, and Send sits exactly above the dock's Watch tab.

### 10. The request notification stays after the request is over
- **Device:** phone and emulator, 1 of 1 each.
- **Steps:** app in the background, a request arrives, answer it somewhere else.
- **Actual:** "Mac wants to send you files", with Accept and Decline, was still there more than half a minute later.
- **Cause:** only opening the app or its own buttons remove it (`MainActivity.kt:209`, `OfferActionReceiver.kt:19`).

### 11. "Slow connection" on good connections
- **Device:** all. Orange text and a red dot on idle devices that then reach 17 MB/s. [Screenshot](test-report-2027-01-01/slow-connection.png)
- **Cause:** the limit is 150 ms (`nearby.js:357`), but the measured time (`mesh.py:750`) includes the phone's own work and Wi-Fi power saving: 160–514 ms on a good link.

### 12. Double-tap on a button zooms the page on the iPhone
- **Device:** iPhone simulator, Safari. The page stays zoomed and cut off. [Screenshot](test-report-2027-01-01/iphone-zoom.png)
- **Cause:** no `touch-action: manipulation`.

### 13. A long device name hides the file name in Activity
- **Device:** Chrome, 320 and 412 px. The row shows "To OT-TEST Prakash’s really long living-roo" and no file name. [Screenshot](test-report-2027-01-01/file-name-gone.png)

### 14. Notices pile up over the controls
- **Device:** emulator, Chrome, phone, when several files arrive. Up to three notices cover the first row of tiles, "Share a video", or an open sheet's title. [Sheet](test-report-2027-01-01/notices-over-sheet.png), [Watch](test-report-2027-01-01/notices-over-watch.png)

### 15. One received file is listed twice on a page
- **Device:** iPhone and Mac Safari. The same file is under Activity and under "Sent to you", and for about 5 s under Transfers. One file on disk. [Screenshot](test-report-2027-01-01/listed-twice.png)

### 17. With several receivers, the second can give up while it waits
Found while fixing bug 1, in a test between three copies of the app with the clock moved forward. Not yet seen on real devices.
- **Steps:** send one big file to two devices and accept on both. The app sends to one after the other, and the first takes more than 4 minutes.
- **Expected:** the second gets the file next. **Actual:** it gives up after 4 minutes: "… didn’t start sending." The sender shows it as canceled.
- **Cause:** `mesh.py` `_expire_sessions()` ends an accepted transfer when nothing arrives within 4 minutes (`OFFER_TTL * 2`). The sender doesn't say that it is still coming. The same can happen with one receiver, when the page needs more than 4 minutes to hand a file to its own app.

### 16. Smaller things on screen

| What | Where |
|---|---|
| At 200% text, "Clipboard" spills out of its dock button and the Clipboard search shrinks to a dot ([picture](test-report-2027-01-01/large-text.png)) | Emulator |
| A row's "…" button in Activity goes past the right edge ([picture](test-report-2027-01-01/row-button-off-edge.png)) | Chrome, 320 px |
| "Mac browser" and "via OT-TEST …" are cut off on tiles | Chrome 320 px, phone, emulator |
| Adding text shows two notices for one action ([picture](test-report-2027-01-01/text-sheet.png)) | Phone, emulator |
| The keyboard half covers Cancel and Add text | Emulator; fits on the phone |
| With the keyboard open, the dock covers search results | Phone |
| A failed row squeezes the receiver's name to "OT-T…" | Phone |
| Page name shown twice (Watch, Clipboard, Activity); two search boxes in Activity | All. Phases 3 to 5 replace these pages |
| White strips above and below the dark photo viewer | Emulator |
| A notice briefly covers "Pair again" | Phone |
| The status bar area stays white behind a request | iPhone simulator |
| "Direct" is shown for a file that goes through the Mac, and "Via this device" in a visitor's browser | Phone, Chrome |
| With `--no-window`, the sharing dialog stays on screen when the app is killed | Mac |
| The request says "not encrypted", then the transfer says "encrypted, not verified" | Safari → iPhone |

**On your Mac, not the app:** "Start at login" is on, but it points to `/Applications/Open Transfer.app`, which no longer exists.

**Left on your devices:** the phone runs this test build, shows "OT-TEST Mac unpaired this device", and its Activity has many OT-TEST rows (I deleted files, not history). Your 19 own files, name, settings and permissions are as before. Its clipboard was replaced by test text.

**Test script, not the app:** `scripts/clipboard_check.py` compares the phone's clock with the Mac's and fails when the phone is a few seconds behind.

### Decisions for you

- **A.** Should "Encrypted transfers only" also refuse **Fast**? Today it asks, with a red warning.
- **B.** Is **Fast** worth keeping? Between phone and Mac it was not faster: 17.8 against 16.7 MB/s, and 7.7 against 7.7.

## 4. Not tested, and what you must check by hand

| Check by hand | Why I could not |
|---|---|
| Switch the phone's Wi-Fi off and on during a send | You asked to keep the phone on wireless; it would also have cut my connection |
| Scan the QR code with the phone's camera | Needs a hand and a camera |
| Phone in light mode, landscape and large text | Would change your phone's settings |
| Phone locked or asleep during a send; clipboard tile with the screen off | Might have locked the phone |
| A real iPhone | Only a simulator here |
| Download in Safari on the Mac | Safari asked for a lasting permission, and I pressed Cancel |
| Safari over https; notifications in browsers and on the Mac | Not run |
| Mac window: pause, retry, folder, dropping a file on a device, dark mode | Not run on its screen |
| Send to several or to everyone from the phone's own screen | Not run on its screen |
| Windows, Linux, a TV browser | No device |

Shelf is not built, so it was not tested.
