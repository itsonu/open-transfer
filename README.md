<div align="center" markdown="1">

<img src="src/open_transfer/static/icons/logo.svg" width="88" height="88" alt="Open Transfer logo">

# Open Transfer

**AirDrop for every device.** Your Windows PC, Mac, Android phone and Samsung tablet find each other on the same Wi‑Fi — pick one, several or all of them and send. Files go straight from device to device. No account, no cloud. Devices without the app can join from any browser by scanning a QR code.

**[Website](https://itsonu.github.io/open-transfer/)** · **[Download](https://github.com/itsonu/open-transfer/releases/latest)** · **[Docs](docs/architecture.md)**

[![CI](https://github.com/itsonu/open-transfer/actions/workflows/ci.yml/badge.svg)](https://github.com/itsonu/open-transfer/actions/workflows/ci.yml)
[![Security](https://github.com/itsonu/open-transfer/actions/workflows/security.yml/badge.svg)](https://github.com/itsonu/open-transfer/actions/workflows/security.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776ab.svg)
![Platforms](https://img.shields.io/badge/apps-Windows%20%7C%20macOS%20%7C%20Android%20%7C%20Linux-555.svg)

<a href="https://itsonu.github.io/open-transfer/docs/demo/demo.mp4"><img src="docs/demo/demo.gif" alt="Demo: a Mac drops two files, picks a Pixel phone and a Galaxy tablet, the phone taps Accept, and both show Delivered" width="860"></a>

<sub>▶ <b><a href="https://itsonu.github.io/open-transfer/docs/demo/demo.mp4">Watch the 20-second demo with sound</a></b> · recorded from the real app: four devices, one real transfer</sub>

</div>

---

## Contents

- [Why Open Transfer](#why-open-transfer)
- [Quick start](#quick-start)
- [How it works](#how-it-works-for-your-users)
- [Features](#features)
- [Screenshots](#screenshots)
- [Configuration](#configuration)
- [Security & privacy](#security--privacy)
- [Self-hosting & Docker](#self-hosting--docker)
- [Architecture](#architecture)
- [Development](#development)
- [Troubleshooting](#troubleshooting)
- [Roadmap](#roadmap)
- [Contributing](#contributing) · [License](#license)

## Why Open Transfer

|                       | Open Transfer | AirDrop | Cloud drives |
| --------------------- | :-----------: | :-----: | :----------: |
| Windows ↔ Mac ↔ Android ↔ tablets, in any direction | ✅ | Apple only | ✅ |
| Finds nearby devices automatically, sends to the ones you pick | ✅ | ✅ | ❌ |
| Device to device — files never leave your network | ✅ | ✅ | ❌ |
| Works on devices without the app (any browser, via QR code) | ✅ | ❌ | ✅ |
| No account, no size caps, no subscription | ✅ | ✅ | ❌ |
| Open source, self-hostable, scriptable (curl) | ✅ | ❌ | ❌ |

## Quick start

### Option 1 — Download the app (no Python needed)

Install it on each device from the [latest release](https://github.com/itsonu/open-transfer/releases/latest). Open it on two devices on the same Wi‑Fi and they appear on each other's **Send** screen.

| Device | File | First launch |
| ------ | ---- | ------------ |
| **Windows 10/11** (x64) | `open-transfer-windows-x64-setup.exe` (installer), or `open-transfer-windows-x64.exe` (portable, nothing installed) | The installer needs no admin rights and adds Open Transfer to the Start menu; running it again updates in place. SmartScreen may warn about an unknown publisher → **More info → Run anyway**. Allow **Private networks** when the firewall asks (needed to be found). |
| **macOS 11+** Apple silicon | `open-transfer-macos-arm64.dmg` | Open the .dmg, drag **Open Transfer** to Applications. The app isn't notarised yet: the first time, **right-click → Open** (or System Settings → Privacy & Security → **Open Anyway**). Allow **local network** access when asked. |
| **macOS 11+** Intel | `open-transfer-macos-x64.dmg` | Same as above. |
| **Android 10+** phones & tablets (incl. Samsung Galaxy Tab) | `open-transfer-android.apk` | Allow installing from your browser/Files app when Android asks ("Install unknown apps"). Allow notifications so you see incoming files. 64-bit devices only. |
| **Linux** (x64, command line) | `open-transfer-linux-x64.tar.gz` | `tar -xzf open-transfer-linux-x64.tar.gz && ./open-transfer` — opens in your browser |

Received files go to **Downloads/Open Transfer** on every platform.

**With Homebrew** (Mac): `brew install --cask itsonu/tap/open-transfer`. The first launch needs the same **Open Anyway** step as above.

**Check your download** (optional): every release has a `SHA256SUMS` file. Put it next to what you downloaded and run `shasum -a 256 -c SHA256SUMS --ignore-missing` (macOS) or `sha256sum -c SHA256SUMS --ignore-missing` (Linux); each file should say **OK**. On Windows: `Get-FileHash .\open-transfer-windows-x64-setup.exe` and compare with the line in `SHA256SUMS`.

**Updating** keeps your pairings, history and received files: install the new version over the old one (Windows installer, Mac: replace the app in Applications, Android: install the new APK, which must be signed with the same key).

**Uninstalling.** Received files, pairings and history are kept unless you delete them too.

| Platform | Remove the app | Remove everything else (optional) |
| -------- | -------------- | --------------------------------- |
| Windows (installer) | Settings → Apps → **Open Transfer** → Uninstall (it also turns off Start at login) | Delete `Downloads\Open Transfer` (files, and `.open-transfer` with pairings and history) and `%LOCALAPPDATA%\Open Transfer` (the window's data). Firewall rules (admin): Windows Defender Firewall → Advanced settings → Inbound Rules → delete those named **Open Transfer** |
| Windows (portable .exe) | In the app, turn off **Start at login**, quit, delete the .exe | Same as above |
| macOS | Turn off **Start at login**, **Quit** (menu bar ⇄), then drag **Open Transfer** from Applications to the Trash | Delete `~/Downloads/Open Transfer`, and the **Open Transfer** item in Keychain Access (the vault key; without it the saved pairings can't be opened anyway) |
| Android | Long-press the icon → **Uninstall** | Android deletes its pairings and keys with the app; received files in `Download/Open Transfer` stay until you delete them |
| Linux | Delete the binary; `~/.config/autostart/open-transfer.desktop` if you turned on Start at login | Delete `~/Downloads/Open Transfer` and the **Open Transfer vault key** entry in your keyring |

**iPhone / iPad, or a device you can't install on?** Open the link or scan the QR code shown under **Add device** on any device that runs the app. The browser joins the group and can send and receive (through that device).

**Build the apps yourself** (Python 3.10+, on the OS you want it for):

```bash
python3 scripts/build_app.py --desktop   # Windows: dist/Open Transfer.exe (+ installer with Inno Setup 6) · macOS: dist/open-transfer-macos-<arch>.dmg
python3 scripts/build_app.py             # the single-file command-line build
gradle -p android assembleRelease        # Android (needs the Android SDK; see android/README.md)
```

CI builds every platform on each run (downloadable from the run's *Artifacts*) and smoke-tests them: the desktop apps open their real window, and the Android app receives a real transfer in an emulator.

### Option 2 — Run from source

You need **Python 3.10+** ([download](https://www.python.org/downloads/)). Everything else is installed for you in a private `.venv` folder on first run.

**macOS / Linux**

```bash
git clone https://github.com/itsonu/open-transfer.git
cd open-transfer
./run.sh
```

**Windows (PowerShell)**

```powershell
git clone https://github.com/itsonu/open-transfer.git
cd open-transfer
.\run.ps1
```

Your browser opens and the terminal shows the address and a QR code:

```
  Open Transfer  v3.0.0

  This device        Studio-Mac  · visible to nearby devices
  On this computer   http://localhost:5000
  On your network    http://192.168.1.24:5000
  Saving files to    /Users/you/open-transfer/uploads

  Scan with your phone's camera:
  ▄▄▄▄▄▄▄ ▄ ▄▄ ▄▄▄▄▄▄▄
  █ ▄▄▄ █ ▀█▄▀ █ ▄▄▄ █   …
```

<details markdown="1">
<summary><b>Other ways to run it</b> — Homebrew, pipx, Docker, standalone binary</summary>

| Method | Command |
| ------ | ------- |
| **Homebrew** (Mac, Linux) | `brew install --cask itsonu/tap/open-transfer` (desktop app) or `brew install itsonu/tap/open-transfer` (command line) |
| **pipx / uv** (installs the `open-transfer` command) | `pipx install git+https://github.com/itsonu/open-transfer` or `uv tool install git+https://github.com/itsonu/open-transfer` |
| **Docker** | `docker compose up -d` (see [Self-hosting](#self-hosting--docker)) |
| **Standalone app** (no Python needed) | See [Option 1](#option-1--download-the-app-no-python-needed), or build it with `python3 scripts/build_app.py` |
| **From source, manually** | `python -m venv .venv && .venv/bin/pip install -e . && .venv/bin/open-transfer` |

</details>

**Common recipes**

```bash
./run.sh ~/Desktop/Inbox          # save received files somewhere else
./run.sh --name "Studio Mac"      # the name other devices see
./run.sh --paired-only            # only accept files from paired devices
./run.sh --peer 192.168.1.30:5000 # connect directly where discovery is blocked
./run.sh --pin                    # browsers joining by link need a PIN
./run.sh ~/Share --share-folder   # classic mode: anyone with the link sees the folder
```

> Put the folder **before** `--pin` — `--pin` takes an optional value, so `--pin ~/Share` would treat the path as the PIN.

## How it works for your users

1. **Open** Open Transfer on your devices. Each one shows the others on **Send** within a second or two.
2. **Pick** who gets the files — tap one device, several, or **Select all** — and choose or drop files. (Or drop files straight onto a device, onto any selected device to send to all of them, or onto **Everyone nearby**.) Sending to everyone asks you to confirm first. The **…** on a device has the rest: send files straight to it, make it a favorite (favorites stay first, and **Alt+1…9** sends to them), pair it or remove the pairing. The **…** beside **Choose files** sends text or a folder.
3. **Accept** on the other side: "Gaming PC wants to send you 3 files". Paired devices skip this step.

Any device can send to any other — there's no host or server role. A phone without the app scans the QR code under **Add device** and joins from its browser.

**Pairing** (optional): on one device open **Add device** to see a QR code and a 6-digit code; on the other choose **Enter a code** (or **Scan its QR code** in the Android app). Paired devices accept each other's files automatically and stay listed when they're away.

## Features

**Nearby devices**
- **Automatic discovery** on the local network (UDP multicast), with presence updates every few seconds and an instant "gone" when a device closes
- Each device shows its **name, type and platform**; rename yours in one tap
- Send to **one, several or all** devices; recipients are always shown before you send, and sending to everyone needs a confirmation
- **Accept / Decline** prompt on the receiver with the sender, file names and sizes; offers expire after 2 minutes
- **Pairing** with a QR code or 6-digit code (SRP: nothing on the Wi‑Fi lets anyone test a guess; it only works while Add device is open); paired devices auto-accept. Owners can also mint a **single-use guest link** (works once, within 10 minutes; the guest gets past the PIN for a day, and their files ask first)
- **Paired-only** mode (like AirDrop's "Contacts only"), and add-by-address where multicast is blocked
- Browsers without the app join a device's group by QR code and can send and receive too — **browser to browser goes direct** over WebRTC (falls back to the app if the network blocks it). Add the page to the home screen to use it like an app.

**Transfers**
- **Device to device**: one upload is streamed to every receiver at the same time — nothing is staged on disk
- Multiple files, **no size limit** except free space; live progress per recipient with speed and time left
- **Big files go in chunks**: files over ~4 MB are split into 2 MiB pieces (3 in flight) with per-piece retry — a Wi‑Fi drop loses pieces, not the file. **Pause and resume** any chunked upload, even after a reload. App-to-app legs are chunked the same way.
- **Folders**: drop a folder (or pick one) and it's zipped in the browser — structure kept — then sent through the same pipeline
- Cancel per recipient or all, **retry** the ones that failed, "send now" to the ones that already accepted
- A device leaving or losing Wi‑Fi mid-transfer only affects its own transfer; the rest continue
- Received files land in **Downloads/Open Transfer**; duplicates are kept as `photo (1).jpg`; Unicode names work
- Paste (⌘V / Ctrl+V) screenshots and files; drag and drop anywhere
- **Recent transfers** with per-transfer speed graphs, kept in the browser

**Experience**
- Clean, native-feeling interface with automatic **dark mode**, fluid motion that respects **Reduce Motion**, and layouts tuned for phones, tablets and desktops
- Native windows on Windows and macOS, a native shell on Android (file picker, QR scanner, notifications, **Share → Open Transfer** from any app)
- Clear states everywhere: looking-for-devices radar, waiting / accepted / sending / delivered per device, reconnecting indicator, errors with reasons
- Preview photos, videos, audio, PDFs and text in the app; a grid view with filters; a ⋯ menu per file (copy, share, open, show in folder)
- **Watch a video on another device without sending it**: under **Watch**, **Share a video…** picks any video on this device; play it here first, then **Share to watch**. It appears by itself on your paired devices, where one tap plays it (end-to-end encrypted), and in browsers that open this device's address. They can jump around in it; the file is never copied and nothing else in the folder is visible. Sharing ends when you stop it or quit the app.
- **Open a file on your other devices without sending it**: under **Shelf**, **Add** any file and choose which paired devices can open it. They find it under **From my devices**, where one tap plays or opens it (end-to-end encrypted). The file stays where it is, and you can take it back at any time.
- Before sending, **Preview** shows the chosen photos and videos full screen
- Every file checked with SHA-256 between apps; choose to keep both, skip or replace files you already have; notifications in the background
- Activity: searchable history of what was sent and received, grouped by day; a send queue; connection quality per device
- Clipboard: paste to send, Ctrl/⌘+Shift+V to send what you copied, and clipboard sharing between paired devices (both sides opt in; passwords and codes are never saved)
- Accessible: keyboard operable, visible focus, screen-reader labels, live regions
- Works fully **offline on a LAN** — no CDNs, fonts or trackers

**Operating it**
- One-command start on macOS, Linux and Windows; free-port fallback (macOS uses 5000 for AirPlay)
- Optional **PIN** for browsers joining by link, with brute-force rate limiting
- Classic **shared-folder** mode (`--share-folder`) with receive-only / read-only, delete for visitors only if you allow it, undo, search and ZIP download
- Docker image as an always-on hub, reverse-proxy support, and a documented [HTTP API](docs/api.md) and [device protocol](docs/protocol.md)

## Screenshots

| Nearby devices | Choose who gets it | Per-device progress |
| :---: | :---: | :---: |
| <img src="docs/screenshots/desktop-light.png" alt="This device and three nearby devices: a Galaxy Tab, a Windows PC and a Pixel phone" width="300"> | <img src="docs/screenshots/choose.png" alt="Two devices selected, with the files and recipients shown before sending" width="300"> | <img src="docs/screenshots/sending.png" alt="Transfer to two devices: one accepted, one waiting" width="300"> |

| Accept on the tablet | Add a device (QR + code) | Phone, dark mode |
| :---: | :---: | :---: |
| <img src="docs/screenshots/incoming.png" alt="Galaxy Tab asked to accept two files from a MacBook" width="260"> | <img src="docs/screenshots/connect-light.png" alt="Add a device sheet with a QR code and 6-digit pairing code" width="300"> | <img src="docs/screenshots/phone-dark.png" alt="Phone layout in dark mode" width="200"> |

Screenshots are generated from the real app by [`scripts/screenshots.py`](scripts/screenshots.py), the demo video at the top by [`scripts/demo/build.py`](scripts/demo/build.py).

## Configuration

Every option works as a command-line flag or an environment variable (flags win).

| Flag | Environment variable | Default | What it does |
| ---- | -------------------- | ------- | ------------ |
| `DIRECTORY` | `OPEN_TRANSFER_DIR` | `./uploads` (apps: `~/Downloads/Open Transfer`) | Where received files are saved |
| `--name` | `OPEN_TRANSFER_NAME` | host name | Name other devices see (can also be changed in the app) |
| `--form` | `OPEN_TRANSFER_FORM` | `computer` | `computer`, `phone` or `tablet` — the icon others see |
| `--peer HOST:PORT` | `OPEN_TRANSFER_PEERS` (comma-separated) | — | Connect to an app directly (networks that block discovery) |
| `--no-discovery` | `OPEN_TRANSFER_NO_DISCOVERY=1` | off | Don't announce this device or look for others |
| `--paired-only` | `OPEN_TRANSFER_PAIRED_ONLY=1` | off | Only accept files from paired devices |
| `--encrypted-only` | `OPEN_TRANSFER_ENCRYPTED_ONLY=1` | on for new installs | Refuse transfers to and from apps that can't encrypt (older versions); also a switch under Add device. Installs from before this version keep it off until you turn it on |
| `--auto-accept` | `OPEN_TRANSFER_AUTO_ACCEPT=1` | off | Accept incoming files without asking (servers) |
| `--share-folder` | `OPEN_TRANSFER_SHARE_FOLDER=1` | off | Classic mode: anyone who opens the link can browse the folder |
| — | `OPEN_TRANSFER_DISCOVERY_PORT` | `47823` | UDP port for discovery |
| `-p, --port` | `OPEN_TRANSFER_PORT` | `5000` | Port (the next free one is used if it's busy) |
| `--host` | `OPEN_TRANSFER_HOST` | `0.0.0.0` | Interface to listen on; `127.0.0.1` = this computer only |
| `--pin [PIN]` | `OPEN_TRANSFER_PIN` | off | Require a PIN (4–32 letters/digits). No value = random 4 digits |
| `--max-size` | `OPEN_TRANSFER_MAX_SIZE` | unlimited | Largest single upload, e.g. `500M`, `4G`, `2GiB` |
| `--receive-only` | `OPEN_TRANSFER_RECEIVE_ONLY=1` | off | Shared-folder mode: visitors can send but not see files |
| `--read-only` | `OPEN_TRANSFER_READ_ONLY=1` | off | Visitors can't send (shared-folder mode: download only) |
| `--allow-delete` | `OPEN_TRANSFER_ALLOW_DELETE=1` | off | Shared-folder mode: visitors can delete files (before 2026-10-31 this was the default) |
| `--no-delete` | `OPEN_TRANSFER_NO_DELETE=1` | off | Shared-folder mode: visitors can't delete files, even with `--allow-delete` |
| `--public-url` | `OPEN_TRANSFER_PUBLIC_URL` | auto | Address shown in the QR code (Docker, proxies, DNS names) |
| `--allow-host NAME` | `OPEN_TRANSFER_ALLOWED_HOSTS` (comma-separated) | — | Extra host names to accept (see [DNS rebinding](#security--privacy)); `*` disables the check |
| `--behind-proxy` | `OPEN_TRANSFER_BEHIND_PROXY=1` | off | Trust `X-Forwarded-*` from one reverse proxy |
| `--https` | `OPEN_TRANSFER_HTTPS=1` | off | Also serve browsers over HTTPS on the next port (self-signed: browsers warn once); links and QR codes use it, and a browser opening an old `http://` link is sent there |
| `--no-browser` | `OPEN_TRANSFER_NO_BROWSER=1` | off | Don't open a browser on start |
| `--no-qr` | `OPEN_TRANSFER_NO_QR=1` | off | Don't print the QR code |
| `-v, --verbose` | — | off | Log every request |

## Security & privacy

Open Transfer is designed for **trusted local networks** (home, office, a hotspot you control).

**What it does for you**
- Files go directly between devices on your network. Nothing is sent to any third party; the page loads no external resources.
- **Nothing arrives without consent**: every transfer is offered first and the receiver accepts or declines — except from devices you paired, or with `--auto-accept`.
- **Pairing** never sends the code: both sides prove they know it (HMAC challenge–response), then share a key that signs their requests (replays refused). Wrong codes are rate-limited and the code changes after use and every 10 minutes.
- A device's own files are only visible on that device. Browsers that join see the device list and the files sent *to them*.
- **PIN mode** protects the page, file list, downloads and uploads. Wrong PINs are rate-limited (5 per minute per device). Sessions are signed cookies (`HttpOnly`, `SameSite=Lax`) and become invalid if you change the PIN.
- **Path traversal** is impossible: names are sanitised (`../../etc/passwd` → `passwd`), hidden files and symlinks are never served, and every path is checked to be inside the shared folder.
- **Cross-site request forgery** is blocked: browsers can only upload or delete from the Open Transfer page itself.
- **DNS rebinding** is blocked: requests must address the server by IP, `localhost`, a `.local`/`.lan`-style name, this computer's name, or a name you allow with `--allow-host`.
- A strict **Content-Security-Policy** and other hardening headers; shared files are always served as downloads (never rendered as HTML), with a sandbox CSP.
- Half-finished uploads are never visible and are cleaned up automatically.

**What you should know**
- Anyone on the same network can see your device's **name** and offer you files (you decide). Use `--paired-only` on shared or public Wi‑Fi, and `--pin` to keep strangers' browsers out.
- **Files between paired apps are encrypted end to end** (a fresh X25519 handshake per transfer, so a key stolen later doesn't open old transfers; AES-256-GCM with a key per file) and checked before they're kept. Each transfer says how it was protected. Between unpaired apps they're encrypted with a one-off key (**encrypted, not verified**). An older app gets plain HTTP, labelled **not encrypted** (or refused, with **Encrypted transfers only**). A browser without the app talks to its app over plain HTTP unless you start with `--https`. Details and the full coverage table: [docs/encryption.md](docs/encryption.md#coverage).
- In `--share-folder` mode without a PIN, anyone who opens the link can see and download the folder's files (and delete them, with `--allow-delete`).
- It is not meant to be exposed directly to the internet.

Found a vulnerability? Please report it privately — see [SECURITY.md](SECURITY.md).

## Self-hosting & Docker

```bash
docker compose up -d        # builds the image and serves ./uploads on port 5000
```

Or use the image published with each release, without cloning:

```bash
docker run -d --name open-transfer -p 5000:5000 -v "$PWD/uploads:/data" \
  -e OPEN_TRANSFER_PUBLIC_URL=http://192.168.1.24:5000 ghcr.io/itsonu/open-transfer
```

The image acts as an always-on hub: browsers that open it see the shared folder, and files apps send to it are accepted automatically (`OPEN_TRANSFER_SHARE_FOLDER=1`, `OPEN_TRANSFER_AUTO_ACCEPT=1`). Discovery needs the host network (`network_mode: host`, the compose default; Linux). Otherwise set `OPEN_TRANSFER_PUBLIC_URL` so the QR code points to the right place, and add the server in your apps by address. The image runs as a non-root user and has a built-in health check.

HTTPS with Caddy or nginx, running as a systemd service, and NAS tips: **[docs/self-hosting.md](docs/self-hosting.md)**.

## Architecture

Every device runs the same small Python program: an HTTP server, discovery, and the web UI. Apps talk to each other directly; browsers without the app join through the device whose link they opened.

```mermaid
flowchart LR
    subgraph LAN["Your Wi‑Fi"]
        W["Windows app"] <-->|"offer · accept · stream"| M["Mac app"]
        W <--> A["Android app"]
        M <--> A
        A -. "multicast announce" .- W
        P(("iPhone browser")) -- "opened Android's QR" --> A
    end
```

| Module | Responsibility |
| ------ | -------------- |
| `node.py` / `cli.py` / `desktop.py` / `android.py` | Start a device: CLI, native desktop window, or the Android app's Python side |
| `discovery.py` | Multicast announce / reply / find / bye |
| `mesh.py` | Nearby devices, visitors, offers, one-to-many streaming, pairing |
| `mesh_api.py` | App↔app protocol (`/api/p2p/v1`) and the UI's device endpoints |
| `devices.py` | Device identity, paired devices, signatures, pairing proofs |
| `app.py`, `storage.py`, `security.py` | Flask app, safe streaming storage, host/origin/PIN guards |
| `static/`, `templates/` | The web UI: vanilla ES modules + CSS, no build step |
| `android/` | Kotlin shell: WebView, file picker, QR scanner, share sheet, foreground service |

Details: **[docs/architecture.md](docs/architecture.md)** · wire format: **[docs/protocol.md](docs/protocol.md)** · real-device checklist: **[docs/device-testing.md](docs/device-testing.md)**.

## Development

```bash
make setup     # venv + dev tools + git hooks + Playwright Chromium
make dev       # run on a scratch folder with request logging
make check     # everything CI runs: lint, types, unit + browser tests
```

| Command | What it does |
| ------- | ------------ |
| `make test` | Unit & API tests (pytest) |
| `make e2e` | Real-browser tests with Playwright against a live server |
| `make lint` / `make fmt` | Ruff lint + format, JS syntax check |
| `make typecheck` | mypy (strict) |
| `make audit` | Dependency vulnerability scan (pip-audit) |
| `make cov` | Coverage report |
| `make docker` / `make app` | Container image / standalone app (`scripts/build_app.py`) |

The front end is plain HTML, CSS and ES modules in `src/open_transfer/static/` — edit and reload, no bundler. To try several devices on one machine, start more copies with their own folders: `open-transfer /tmp/a --name A` and `open-transfer /tmp/b --name B --port 5001` find each other. CI runs on Linux, macOS and Windows across Python 3.10–3.14, plus browser tests, a Docker smoke test, CodeQL and dependency audits.

## Troubleshooting

<details markdown="1">
<summary><b>Devices don't see each other</b></summary>

- Both must be on the **same Wi‑Fi** network. Guest networks and many routers isolate devices ("AP/client isolation"); mesh Wi‑Fi and VPNs can block multicast.
- Allow Open Transfer through the firewall: **Windows** asks on first run — tick *Private networks*. **macOS** asks for *Local Network* access (System Settings → Privacy & Security → Local Network). **Linux**: `sudo ufw allow 5000/tcp && sudo ufw allow 47823/udp`.
- Still nothing? Pair with **Add device → Enter a code** and open *Not found? Enter its address* (the address is shown on the other device), or start with `--peer IP:PORT`.
</details>

<details markdown="1">
<summary><b>My phone can't open the link</b></summary>

- Make sure both devices are on the **same Wi‑Fi**. Guest networks and some routers isolate devices from each other ("AP/client isolation").
- Allow Python through your firewall. **Windows** asks on first run — tick *Private networks*. **macOS**: System Settings → Network → Firewall → allow *python*. **Linux (ufw)**: `sudo ufw allow 5000/tcp`.
- If the computer has several network adapters (VPN, Docker, virtual machines), try the other addresses listed under **Add a device → Other addresses**.
</details>

<details markdown="1">
<summary><b>"Port 5000 is busy, using 5001 instead"</b></summary>

On macOS, AirPlay Receiver uses port 5000. Open Transfer picks the next free port automatically — use the address it prints, or choose one with `--port 8080`.
</details>

<details markdown="1">
<summary><b>"Requests for '…' are not accepted"</b></summary>

You're reaching the server by a host name it doesn't recognise (DNS-rebinding protection). Start it with `--allow-host that.name` or use the IP address.
</details>

<details markdown="1">
<summary><b>Uploads fail behind nginx</b></summary>

nginx limits request bodies to 1 MB by default. Set `client_max_body_size 0;` and `proxy_request_buffering off;` — see [docs/self-hosting.md](docs/self-hosting.md).
</details>

## Roadmap

- [ ] Encrypted transfers (TLS with per-device certificates, pinned at pairing)
- [x] Folder transfers (zipped in the browser, structure kept); resumable transfers (chunked, pausable, app-to-app)
- [x] "Share to Open Transfer" from other Android apps (photos, videos, any file)
- [ ] iOS app
- [ ] Signed/notarised desktop builds, Play Store / F-Droid
- [x] Share text snippets and links, not just files
- [ ] Translations (i18n)

Have an idea? [Open a feature request](https://github.com/itsonu/open-transfer/issues/new/choose).

## Contributing

Contributions of all sizes are welcome — bug reports, docs, design polish and code. Start with **[CONTRIBUTING.md](CONTRIBUTING.md)**; it takes about two minutes to get a dev environment running (`make setup`). Please follow our [Code of Conduct](CODE_OF_CONDUCT.md).

## License

[MIT](LICENSE) © Open Transfer contributors · Maintained by [Chandrabhushan Prakash](https://techsoftsk.vercel.app/)
