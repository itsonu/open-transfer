"""The device mesh: nearby devices, visitors, pairing and targeted transfers.

Vocabulary
----------
* **app** — a device running Open Transfer (desktop app, Android app, CLI).
  Every app runs its own HTTP server, announces itself (``discovery.py``)
  and talks to other apps **directly**.
* **owner** — the person using an app on that device (its local window /
  ``127.0.0.1``). The owner accepts or declines incoming files.
* **visitor** — a browser on another device that opened an app's link (e.g.
  scanned its QR code). Visitors have no server of their own, so the app
  they're connected to sends and receives on their behalf.

Sending
-------
1. The sender's UI asks its own app to create a *job* for chosen targets
   (``create_job``). For each target the app makes an *offer*: directly to
   the target app over HTTP, or locally when the target is its own owner or
   one of its visitors.
2. Each receiver accepts or declines (paired devices are accepted
   automatically). Offers expire after two minutes.
3. The UI then uploads each file once to its app, which streams it to every
   accepting receiver at the same time (``job_upload``) — nothing is staged
   on the sender's disk.
"""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import hashlib
import hmac
import http.client
import ipaddress
import json
import logging
import os
import queue
import re
import secrets
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_futures
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from open_transfer import __version__, filecrypt, network, srp
from open_transfer.chunks import CHUNK_SIZE as RESUMABLE_CHUNK_SIZE
from open_transfer.chunks import ChunkSessions
from open_transfer.clipboard import IMAGE_MIME as CLIP_IMAGE_MIME
from open_transfer.clipboard import MAX_IMAGE_BYTES as CLIP_MAX_IMAGE
from open_transfer.clipboard import MAX_TEXT_BYTES as CLIP_MAX_TEXT
from open_transfer.clipboard import ClipboardStore
from open_transfer.config import Config
from open_transfer.devices import (
    IdentityStore,
    SignatureChecker,
    TrustStore,
    _read_json,
    clean_form,
    clean_name,
    clean_platform,
    derive_pair_key,
    new_pair_code,
    new_visitor_id,
    sign,
    valid_id,
    write_private,
)
from open_transfer.discovery import Discovery
from open_transfer.history import History
from open_transfer.security import RateLimiter, log_safe
from open_transfer.storage import (
    FileInfo,
    IncompleteUpload,
    Readable,
    Storage,
    StorageError,
    file_kind,
    safe_filename,
)
from open_transfer.sync.clients import ClientStore
from open_transfer.sync.engine import SyncEngine
from open_transfer.sync.store import SyncStore

log = logging.getLogger("open_transfer")

OFFER_TTL = 120.0  # seconds a receiver has to accept
PEER_STALE = 15.0  # an app we haven't heard from for this long is "not nearby"
PEER_FORGET = 120.0  # …and is dropped from the list (paired apps stay, greyed out)
VISITOR_STALE = 25.0  # browsers poll every 1.5 s, hidden tabs every 10 s
VISITOR_FORGET = 24 * 3600.0
GUEST_TTL = 24 * 3600.0  # a guest is signed out this long after using their link
HELLO_EVERY = 6.0
SLOW_ANSWER = 150.0  # ms. "Fair" is normal for a phone on Wi-Fi, and a single late answer too:
SLOW_AFTER = 10.0  # the page says "Slow connection" when every answer is late for this long
NETWORK_CHECK_EVERY = 60.0  # how often Windows is asked whether the Wi-Fi is "Public"
HELLO_TIMEOUT = 3.0  # seconds a hello may take before we give up on it
MOVE_CHECK_EVERY = 30.0  # seconds between challenges to one claimed new address
LAN_CHECK_EVERY = 10.0  # how often we look whether our own addresses changed (hotspot, Wi-Fi)
APP_PORT = 5000  # the default port (config.py): where a swept device most likely listens
FINISHED_KEEP = 90.0  # finished transfers stay in the UI this long
PAIR_CODE_TTL = 600.0
PAIR_WINDOW = 30.0  # a code works this long after the Add device page last renewed it
STALL_TIMEOUT = 60.0  # a receiver that takes no data for this long is dropped
RECONNECT_FOR = 60.0  # a big send keeps trying this long when the link is gone
FINISH_RATE = 50_000_000  # bytes/s a slow receiver checks and saves a whole file at
PIECES_AT_ONCE = 3  # of a big file: one by one, the Wi-Fi idles while each is answered
RECEIVE_IDLE = 600.0  # an incoming transfer with no new bytes for this long has stalled
CHUNK = 256 * 1024
MAX_FILES = 1000
MAX_VISITORS = 500
MAX_INCOMING = 200
MAX_TEXT_BYTES = 200_000
P2P = "/api/p2p/v1"
SIGNAL_KINDS = {"offer", "answer", "bye"}
SIGNAL_MAX_BYTES = 64 * 1024
SIGNAL_MAX_QUEUED = 32
SIGNAL_TTL = 60.0

# Incoming session states
PENDING, ACCEPTED, RECEIVING, DONE = "pending", "accepted", "receiving", "done"
DECLINED, EXPIRED, CANCELED, FAILED = "declined", "expired", "canceled", "failed"
FINAL = {DONE, DECLINED, EXPIRED, CANCELED, FAILED}

Listener = Callable[[str, dict[str, Any]], None]


class MeshError(StorageError):
    """An error with an HTTP status, shown to the user as-is."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


# ===================================================================== models


@dataclass
class Viewer:
    """Who is looking at the UI: the device's owner, or a visiting browser."""

    kind: str  # "owner" | "visitor"
    id: str
    name: str
    form: str
    platform: str
    trusted: bool = False

    @property
    def is_owner(self) -> bool:
        return self.kind == "owner"


@dataclass
class Peer:
    """Another app on the network."""

    id: str
    name: str
    form: str
    platform: str
    host: str
    port: int
    version: str = ""
    rev: int = -1
    last_seen: float = 0.0
    left_at: float = 0.0  # when it last said goodbye
    pairing: bool = False  # it said its Add device screen is open
    manual: bool = False
    visitors: list[dict[str, Any]] = field(default_factory=list)
    accepts: str = "everyone"
    kx: str = ""  # its per-run X25519 key (hex): unpaired transfers to it are encrypted to it
    rtt: float = -1.0  # round trip of the last hellos, in ms (smoothed); -1 = unknown
    slow_since: float = 0.0  # every hello since then was answered late; 0 = the last one wasn't
    # Our last hello got no answer although we hear it on the network: usually its
    # firewall (Windows on a "Public" network). None until we've tried.
    reachable: bool | None = None
    # Its answer to our hello says whether *it* can reach *us* (None: it hasn't tried).
    reaches_us: bool | None = None

    @property
    def online(self) -> bool:
        return time.monotonic() - self.last_seen < PEER_STALE

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"


@dataclass
class Visitor:
    id: str
    name: str
    form: str
    platform: str
    address: str
    last_seen: float
    trusted: bool = False
    secure: bool = False  # its page reaches us over HTTPS (--https), not plain HTTP

    @property
    def online(self) -> bool:
        return time.monotonic() - self.last_seen < VISITOR_STALE


@dataclass
class IncomingFile:
    name: str
    size: int
    mime: str
    received: int = 0
    state: str = PENDING
    saved_name: str | None = None
    error: str = ""
    direct: bool = False  # received browser-to-browser; it lives in the receiving browser
    duplicate: bool = False  # a file with this name and size is already here
    skipped: bool = False  # …and the receiver chose to keep theirs
    sha256: str = ""  # of what was written (checked against the sender's)
    mac: str = ""  # encrypted: the MAC of that checksum the sender must match (keys go after)
    verified: bool = False
    hasher: Any = field(default=None, repr=False)  # chunked: hash of the bytes so far, in order
    hashed: int = 0
    saving: bool = False  # chunked: every piece is here, and it's being put in its place


@dataclass
class IncomingSession:
    id: str
    secret: str
    origin: dict[str, Any]
    target: str  # our device id (owner) or a visitor id
    files: list[IncomingFile]
    paired: bool
    created: float = field(default_factory=time.monotonic)
    state: str = PENDING
    reason: str = ""
    finished: float = 0.0
    local: bool = False  # offered by our own owner/visitor (no HTTP involved)
    source: str = ""  # address the offer came from (rate limiting)
    job: str = ""  # the sender's job id (to route direct-transfer signals back)
    sender_node: str = ""  # app that made the offer ("" when local)
    started: float = 0.0  # when the first byte arrived (for the speed in history)
    active: float = 0.0  # when the last byte arrived (a stall is counted from it)
    recorded: bool = False  # written to history
    on_duplicate: str = "rename"  # files already here: "rename" (keep both), "skip" or "replace"
    retry: bool = False  # asked again after a failure: what already arrived is skipped
    fast: bool = False  # an older app's unencrypted send: only a person's yes lets it in
    enc_salt: bytes = field(default=b"", repr=False)  # ot-file/2: only encrypted bytes accepted
    enc_base: bytes = field(default=b"", repr=False)  # the session key (dropped when it's over)
    signals_out: int = 0  # WebRTC messages sent and the last one taken (counts against replays)
    signals_in: int = 0
    enc_auth: bool = False  # the session key is authenticated by the pair key

    @property
    def total(self) -> int:
        return sum(f.size for f in self.files)

    @property
    def received(self) -> int:
        return sum(f.received for f in self.files)


class _Link:
    """Connections to one receiver, kept open for the next piece or file of a transfer.

    Opening one costs a round trip, and a new one starts slow: on Wi-Fi that answers
    late, a connection per piece spends most of its time waiting."""

    KEEP = 5.0  # seconds unused; the receiver closes after 60

    def __init__(self) -> None:
        self._idle: list[tuple[http.client.HTTPConnection, float]] = []

    def request(
        self,
        peer: Peer,
        method: str,
        path: str,
        body: Any,
        headers: dict[str, str],
        *,
        timeout: float = STALL_TIMEOUT,
        connect_timeout: float = 0.0,
        blocksize: int = CHUNK,
    ) -> tuple[int, bytes]:
        """One request; any way the connection can fail is an OSError."""
        conn = self._take()
        try:
            if conn is None:
                conn = http.client.HTTPConnection(
                    peer.host, peer.port, timeout=connect_timeout or timeout
                )
                conn.connect()
            conn.sock.settimeout(timeout)
            conn.blocksize = blocksize
            conn.request(method, path, body=body, headers=headers, encode_chunked=False)
            res = conn.getresponse()
            raw = res.read(2_000_000)
        except BaseException as exc:
            if conn is not None:
                conn.close()
            if isinstance(exc, http.client.HTTPException) and not isinstance(exc, OSError):
                raise ConnectionError("The connection was lost.") from exc
            raise
        if conn.sock is not None and res.isclosed():  # read to its end, and not "close"
            self._idle.append((conn, time.monotonic()))
        else:
            conn.close()
        return res.status, raw

    def _take(self) -> http.client.HTTPConnection | None:
        while self._idle:
            try:
                conn, since = self._idle.pop()
            except IndexError:  # another file of this send took it
                break
            if time.monotonic() - since < self.KEEP:
                return conn
            conn.close()
        return None

    def close(self) -> None:
        while self._idle:
            with contextlib.suppress(IndexError):
                self._idle.pop()[0].close()


@dataclass
class Delivery:
    """One target of an outgoing job."""

    target: dict[str, Any]
    peer: Peer | None = None  # app to contact; None when the target is local
    session: IncomingSession | None = None  # local targets
    remote_id: str = ""
    remote_secret: str = ""
    state: str = "offering"
    reason: str = ""
    sent: int = 0
    files_done: set[int] = field(default_factory=set)
    canceled: bool = False
    direct: bool = False  # the sender's browser is sending straight to the receiver's (WebRTC)
    skip: set[int] = field(default_factory=set)  # files the receiver already has and kept
    verified: set[int] = field(default_factory=set)  # files whose checksum the receiver confirmed
    enc_salt: bytes = field(default=b"", repr=False)
    enc_base: bytes = field(default=b"", repr=False)  # the session key (dropped when it's over)
    code: str = ""  # why it failed, for the page to offer a fix ("peer_unpaired": Pair again)
    encrypted: bool = False  # the receiving app takes this transfer as ot-file/2
    enc_auth: bool = False  # …and the handshake was authenticated by the pair key
    signals_out: int = 0
    signals_in: int = 0
    reconnecting: bool = False  # the link is gone for now and we keep trying
    link: _Link = field(default_factory=lambda: _Link(), repr=False)

    def view_state(self) -> str:
        if self.canceled:
            return CANCELED
        if self.session is not None:
            mapping = {PENDING: "waiting", RECEIVING: "sending"}
            return mapping.get(self.session.state, self.session.state)
        return self.state


@dataclass
class Job:
    id: str
    owner: str  # viewer id that created it
    origin: dict[str, Any]
    files: list[dict[str, Any]]
    deliveries: dict[str, Delivery]
    created: float = field(default_factory=time.monotonic)
    canceled: bool = False
    finished: float = 0.0
    # Files already relayed to every receiver: index → the fan-out result. The
    # staged chunks are gone by then, so this is how a resumed upload learns
    # it has nothing left to send (#44).
    relayed: dict[int, dict[str, Any]] = field(default_factory=dict)
    started: float = 0.0  # when the first byte went out (for the speed in history)
    active: float = 0.0  # when the last byte went out (its window may have closed since)
    recorded: bool = False  # written to history
    retry: bool = False  # a Retry: receivers skip the files they already have
    send_id: str = ""  # made by the page: asked again with it, this is the send it gets
    paused: bool = False  # by the page: nothing more goes out until it goes on
    relaying: set[int] = field(default_factory=set)  # files on their way to the receivers
    asked: int = 0  # how often the page asked again how one of those ended


# ====================================================================== mesh


class Mesh:
    def __init__(self, config: Config, storage: Storage) -> None:
        self.config = config
        self.storage = storage
        state = config.state_path
        new_install = not (state / "device.json").exists()
        state.mkdir(parents=True, exist_ok=True)
        self.identity_store = IdentityStore(
            state,
            name=config.device_name,
            form=config.device_form,
            platform=config.device_platform,
        )
        self.trust = TrustStore(state)
        self._unpaired_by: dict[str, str] = {}  # devices that unpaired us this run (id → name)
        self._settings_path = state / "settings.json"  # what the owner set in the page
        if config.encrypted_only is None:  # not forced by --encrypted-only (or a test)
            saved = _read_json(self._settings_path).get("encrypted_only")
            if not isinstance(saved, bool):  # first run of this version: record the choice
                saved = new_install  # secure by default; an existing install keeps working
                with contextlib.suppress(OSError):
                    write_private(self._settings_path, {"encrypted_only": saved})
            config.encrypted_only = saved
        # Unpaired apps encrypt to this; a new one each run, never stored (forward secrecy).
        self._kx, self.kx_public = filecrypt.new_kx()
        self.https: dict[str, Any] = {}  # --https: {"port", "fingerprint"} (set by Node)
        self.clipboard = ClipboardStore(state)
        self.history = History(state)
        self._clip_latest = ""  # newest clipboard item received from a paired device
        self._inbox_root = state / "inbox"
        # Big outgoing files are staged here chunk-by-chunk (browser → this app)
        # before being fanned out to the receivers. Crash-safe: a page reload
        # resumes the same upload id instead of starting over.
        self._relay_chunks = ChunkSessions(state / "relay-chunks")
        self._relay_meta: dict[str, dict[str, object]] = {}
        self._invites: dict[str, dict[str, object]] = {}
        # Let in by a link: visitor id → {name, until}. Here and not in their cookie, so
        # they can be removed, and so visiting again doesn't make it last longer.
        self._guests_path = state / "guests.json"
        self._guests: dict[str, dict[str, Any]] = {
            key: {"name": clean_name(item.get("name")), "until": float(item["until"])}
            for key, item in _read_json(self._guests_path).items()
            if isinstance(item, dict) and isinstance(item.get("until"), (int, float))
        }
        self._lock = threading.RLock()
        self._peers: dict[str, Peer] = {}
        self._visitors: dict[str, Visitor] = {}
        self._inboxes: dict[str, Storage] = {}
        self._incoming: dict[str, IncomingSession] = {}
        self._jobs: dict[str, Job] = {}
        self._listeners: list[Listener] = []
        self._offered: set[str] = set()  # requests the listeners heard of, until they're over
        self._signatures = SignatureChecker()
        self._pair_limiter = RateLimiter(attempts=5, window=60)
        self._pair_pending: dict[str, tuple[srp.Server, dict[str, Any], str, float]] = {}
        self._pair_failures = 0
        self._pair_window_until = 0.0
        self._mail: dict[str, list[tuple[float, dict[str, Any]]]] = {}
        self._rotate_code()
        self._rev = 0
        self.public_networks: list[str] = []  # Windows networks set to Public (see network.py)
        self.blocking_rules: list[str] = []  # Windows Firewall rules blocking this app
        self.port = 0
        self.discovery: Discovery | None = None
        self._executor = ThreadPoolExecutor(max_workers=16, thread_name_prefix="ot-mesh")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._hellos: set[Future[bool]] = set()
        self._move_checks: dict[tuple[str, str], float] = {}  # (device, host) → last challenge
        self._lan: list[str] | None = None  # our addresses at the last look
        self.sync = SyncEngine(
            me=lambda: self.identity.to_dict(),
            trust=self.trust,
            store=SyncStore(state),
            selected=lambda: set(self.clipboard.settings()["allowed"]),
            post=self._sync_post,
            online=self._online_ids,
            describe=self._describe_peer,
            submit=self._submit,
            meet=self._meet,
            clients=ClientStore(state),
        )
        # Here, not at the top: both of them name Mesh in their types.
        from open_transfer.shelf import Shelf
        from open_transfer.watch import Watch

        self.watch = Watch(self)
        self.shelf = Shelf(self, state)

    # ------------------------------------------------------------- lifecycle

    @property
    def identity(self) -> Any:
        return self.identity_store.identity

    @property
    def id(self) -> str:
        return str(self.identity.id)

    def start(self, port: int) -> None:
        """Start announcing on the network and keeping the device list fresh."""
        self.port = port
        if self.config.discovery:
            self.discovery = Discovery(
                self._describe, self._on_packet, port=self.config.discovery_port
            )
            self.discovery.start()
        self._thread = threading.Thread(target=self._run_housekeeping, name="ot-mesh", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        # Let hellos already on their way land before saying goodbye, so none of
        # them arrives after it and makes us look online again.
        with self._lock:
            in_flight = list(self._hellos)
        wait_futures(in_flight, timeout=HELLO_TIMEOUT)
        if self.discovery:
            self.discovery.stop()
        self._end_unfinished()
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _end_unfinished(self) -> None:
        """Shutting down: end what's under way, say so in history, tell the senders' receivers."""
        closed = "Open Transfer was closed before it finished."
        now = time.monotonic()
        tells = []
        with self._lock:
            jobs = [j for j in self._jobs.values() if not j.finished]
            sessions = [s for s in self._incoming.values() if s.state not in FINAL]
        for job in jobs:
            job.canceled, job.finished = True, now
            for d in job.deliveries.values():
                if d.view_state() in FINAL:
                    continue
                if d.session is None and d.peer is not None and d.remote_id:
                    tells.append(threading.Thread(
                        target=self._tell_canceled, args=(d.peer, d.remote_id, d.remote_secret), daemon=True
                    ))  # fmt: skip
                d.canceled, d.state = True, CANCELED
                d.reason = f"{closed} Choose the files again to send them."
        for session in sessions:
            session.state, session.reason, session.finished = CANCELED, closed, now
        self._record_finished()
        for thread in tells:  # the thread pool is going: tell them here, briefly
            thread.start()
        deadline = time.monotonic() + 1.5
        for thread in tells:
            thread.join(max(0.0, deadline - time.monotonic()))

    def _tell_canceled(self, peer: Peer, remote_id: str, secret: str) -> None:
        with contextlib.suppress(OSError):
            self._http(
                peer,
                "DELETE",
                f"{P2P}/offers/{remote_id}",
                headers={"X-OT-Secret": secret},
                timeout=1.0,
            )

    def add_listener(self, listener: Listener) -> None:
        """Get told about ``"offer"``, ``"offer_over"`` and ``"received"`` events
        (desktop/Android notifications)."""
        self._listeners.append(listener)

    def _emit(self, event: str, data: dict[str, Any]) -> None:
        for listener in list(self._listeners):
            try:
                listener(event, data)
            except Exception:
                log.debug("listener failed for %s", event, exc_info=True)

    def _offers_over(self) -> None:
        """Answered (on any screen), taken back or expired: its notification can go."""
        with self._lock:
            waiting = {s.id for s in self._incoming.values() if s.state == PENDING}
            over = self._offered - waiting
            self._offered &= waiting
        for session_id in over:
            self._emit("offer_over", {"id": session_id})

    # ---------------------------------------------------------------- wire

    def _describe(self) -> dict[str, Any]:
        """Our discovery datagram."""
        ident = self.identity
        return {
            "id": ident.id,
            "name": ident.name,
            "form": ident.form,
            "platform": ident.platform,
            "port": self.port,
            "rev": self._rev,
            "ver": __version__,
            **({"pairing": True} if self.pairing_open else {}),
        }

    def self_info(self, *, include_visitors: bool = True) -> dict[str, Any]:
        """What ``GET /api/p2p/v1/info`` and hello responses return."""
        ident = self.identity
        info: dict[str, Any] = {
            "id": ident.id,
            "name": ident.name,
            "form": ident.form,
            "platform": ident.platform,
            "port": self.port,
            "version": __version__,
            "accepts": "paired" if self.config.paired_only else "everyone",
            "enc": filecrypt.VERSION,
            "kx": self.kx_public.hex(),
            "watch": self.watch.rev,
            "shelf": self.shelf.rev,
            **({"pairing": True} if self.pairing_open else {}),
        }
        if include_visitors:
            with self._lock:
                info["visitors"] = [
                    {
                        "id": v.id,
                        "name": v.name,
                        "form": v.form,
                        "platform": v.platform,
                        "secure": v.secure,
                    }
                    for v in self._visitors.values()
                    if v.online
                ]
        return info

    def _bump(self) -> None:
        self._rev += 1
        if self.discovery and self.discovery.working:
            self._executor.submit(self.discovery.announce)

    # --------------------------------------------------------- HTTP client

    def _http(
        self,
        peer: Peer,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 5.0,
        link: _Link | None = None,
    ) -> tuple[int, dict[str, Any]]:
        data = json.dumps(body).encode() if body is not None else b""
        all_headers = {"Accept": "application/json", "User-Agent": f"open-transfer/{__version__}"}
        if body is not None:
            all_headers["Content-Type"] = "application/json"
        trusted = self.trust.get(peer.id)
        if trusted:
            all_headers["X-OT-From"] = self.id
            all_headers["X-OT-Auth"] = sign(bytes.fromhex(trusted.key), method, path, self.id, data)
        all_headers.update(headers or {})
        status = 0
        raw = b""
        if link is not None:
            status, raw = link.request(
                peer, method, path, data or None, all_headers, timeout=timeout
            )
        else:
            conn = http.client.HTTPConnection(peer.host, peer.port, timeout=timeout)
            try:
                conn.request(method, path, body=data or None, headers=all_headers)
                res = conn.getresponse()
                raw = res.read(2_000_000)
                status = res.status
            except http.client.HTTPException as exc:  # not HTTP: something else is there now
                raise ConnectionError("The connection was lost.") from exc
            finally:
                conn.close()
        try:
            parsed = json.loads(raw) if raw else {}
        except ValueError:
            parsed = {}
        return status, parsed if isinstance(parsed, dict) else {}

    def verify_request(
        self, sender: str | None, header: str | None, method: str, path: str, body: bytes
    ) -> bool:
        """True if a request really comes from the paired device ``sender``."""
        if not sender or not header:
            return False
        trusted = self.trust.get(sender)
        if trusted is None:
            return False
        return self._signatures.verify(
            bytes.fromhex(trusted.key), header, method, path, sender, body
        )

    # ------------------------------------------------------------- peers

    def _upsert_peer(
        self, info: dict[str, Any], host: str, *, manual: bool = False, proven: bool = False
    ) -> Peer | None:
        peer_id = info.get("id")
        port = info.get("port")
        if not valid_id(peer_id) or peer_id == self.id or not str(peer_id).startswith("d-"):
            return None
        if not isinstance(port, int) or not 1 <= port <= 65535:
            return None
        assert isinstance(peer_id, str)  # noqa: S101 - narrowed by valid_id
        with self._lock:
            peer = self._peers.get(peer_id)
            moved = peer is not None and peer.host != host and not _is_loopback(host)
        if moved and not (proven or manual) and self.trust.get(peer_id):
            # Anyone on the Wi-Fi can send this with a paired device's id: move it (or
            # believe anything else said here) only once it proves it's there.
            self._check_move(peer_id, host, port)
            return None
        with self._lock:
            peer = self._peers.get(peer_id)
            is_new = peer is None or not peer.online
            if peer is None:
                peer = Peer(peer_id, "", "computer", "unknown", host, port)
                self._peers[peer_id] = peer
            peer.name = clean_name(info.get("name"))
            peer.form = clean_form(info.get("form"))
            peer.platform = clean_platform(info.get("platform"))
            # A hello from loopback came through a local tunnel (adb forward,
            # SSH -L): it says nothing about where the peer really is.
            if not (_is_loopback(host) and peer.host and not _is_loopback(peer.host)):
                peer.host = host
            peer.port = port
            peer.version = str(info.get("version") or info.get("ver") or "")[:20]
            peer.accepts = "paired" if info.get("accepts") == "paired" else "everyone"
            if "kx" in info:  # a short multicast announcement doesn't carry it: no news
                kx = str(info.get("kx") or "")
                peer.kx = kx if re.fullmatch(r"[0-9a-f]{64}", kx) else ""
            peer.manual = peer.manual or manual
            peer.pairing = info.get("pairing") is True
            peer.last_seen = time.monotonic()
            if isinstance(info.get("visitors"), list):
                peer.visitors = _clean_visitors(info["visitors"])
            if is_new:
                log.info("Found %s (%s) at %s", log_safe(peer.name), peer.platform, peer.address)
        self.trust.rename(peer_id, peer.name, peer.form, peer.platform)
        if "watch" in info:  # not in a short multicast announcement
            self.watch.heard(peer, info["watch"])
        if "shelf" in info:
            self.shelf.heard(peer, info["shelf"])
        if is_new and self.trust.get(peer_id):
            self._submit(lambda: self.sync.peer_online(peer_id))
        return peer

    def _on_packet(self, packet: dict[str, Any], src: str) -> None:
        if packet.get("id") == self.id or self._stop.is_set():
            return
        kind = packet["type"]
        if kind == "find":
            if self.pairing_open and self.discovery:
                self.discovery.send({"type": "reply", **self._describe()})
            return
        if kind == "bye":
            with self._lock:
                peer = self._peers.get(packet["id"])
                here = peer is not None and peer.host == src
            if peer and here:  # from where we know it is
                self._gone(peer)
            elif peer:
                # Another of its addresses (two network interfaces), or someone
                # else's packet: ask it where we know it is.
                log.info("bye from %s for %s; checking", src, log_safe(peer.name))
                self._submit(partial(self._check_gone, peer))
            return
        with self._lock:
            known = self._peers.get(packet["id"])
            fresh = known is None or not known.online
            changed = known is not None and known.rev != packet.get("rev")
        peer = self._upsert_peer(packet, src)
        if peer is None:
            return
        peer.rev = packet.get("rev", -1) if isinstance(packet.get("rev"), int) else -1
        if fresh:
            # Answer straight away, and say hello over HTTP so they learn about
            # us even if multicast only works in one direction.
            if kind == "announce" and self.discovery:
                self.discovery.reply_soon()
            self._say_hello(peer)
        elif changed:
            self._say_hello(peer)

    def _gone(self, peer: Peer) -> None:
        with self._lock:
            peer.last_seen = 0.0
            peer.left_at = time.monotonic()
            peer.visitors = []
            peer.slow_since = 0.0

    def _check_gone(self, peer: Peer) -> None:
        if not self._hello(peer):
            self._gone(peer)

    def _say_hello(self, peer: Peer) -> None:
        """Say hello in the background, remembering it until it lands (see ``stop``)."""
        if self._stop.is_set():
            return
        try:
            future = self._executor.submit(self._hello, peer)
        except RuntimeError:  # the executor shut down meanwhile
            return
        with self._lock:
            self._hellos.add(future)
        future.add_done_callback(self._hello_done)

    def _hello_done(self, future: Future[bool]) -> None:
        with self._lock:
            self._hellos.discard(future)

    def _hello(self, peer: Peer) -> bool:
        if self._stop.is_set():
            return False
        started = time.monotonic()
        try:
            status, info = self._http(
                peer,
                "POST",
                f"{P2P}/hello",
                body=self.self_info(include_visitors=False),
                timeout=HELLO_TIMEOUT,
            )
        except OSError:
            with self._lock:
                known = self._peers.get(peer.id)
                if known is not None and known.reachable is not False:
                    known.reachable = False
                    log.info("Can't reach %s at %s", log_safe(known.name), known.address)
                    self._bump()
            return False
        if status != 200:
            return False
        with self._lock:
            known = self._peers.get(peer.id)
            said_goodbye = known is not None and known.left_at >= started
        if said_goodbye:
            return False  # they left while we were talking: the answer is stale
        updated = self._upsert_peer(info, peer.host, manual=peer.manual)
        if updated is not None:
            took = (time.monotonic() - started) * 1000
            you = info.get("you")
            reaches_us = you.get("reachable") if isinstance(you, dict) else None
            with self._lock:
                if updated.reachable is not True:
                    updated.reachable = True
                    updated.slow_since = 0.0
                    self._bump()
                if isinstance(reaches_us, bool) and updated.reaches_us is not reaches_us:
                    updated.reaches_us = reaches_us
                    if not reaches_us:
                        log.warning("%s can't reach this device", log_safe(updated.name))
                    self._bump()
                moved = [
                    self.watch.moved,
                    self.shelf.moved,
                    *(j.active for j in self._jobs.values()),
                ]
                moved += [s.active for s in self._incoming.values()]
                if started - max(moved) < HELLO_EVERY:
                    # Files on their way: a busy link answers late, however fast it is.
                    updated.slow_since = 0.0
                else:
                    updated.rtt = took if updated.rtt < 0 else updated.rtt * 0.7 + took * 0.3
                    late = took >= SLOW_ANSWER
                    updated.slow_since = (updated.slow_since or started) if late else 0.0
        return True

    def handle_hello(
        self, info: dict[str, Any], host: str, *, signed: bool = False
    ) -> dict[str, Any]:
        """``signed``: the caller proved it's the paired device it says (``X-OT-Auth``)."""
        if self._stop.is_set():
            raise MeshError(503, "stopping", "This device is shutting down.")
        peer = self._upsert_peer(info, host, proven=signed)
        reply = self.self_info()
        if peer is not None and peer.reachable is not None:
            reply["you"] = {"reachable": peer.reachable}  # whether we can reach the caller
        challenge, to = info.get("challenge"), info.get("to")
        trusted = self.trust.get(str(info.get("id"))) if signed else None
        if trusted and info.get("enc") == filecrypt.VERSION:
            self.trust.mark_enc(trusted.id)  # from now on, never send it plain text
        # Prove we're here — only for an address that is ours, so someone relaying the
        # challenge to us can't use the answer for theirs.
        if (
            trusted
            and isinstance(challenge, str)
            and 16 <= len(challenge) <= 128
            and isinstance(to, str)
            and self._is_own_address(to)
        ):
            key = bytes.fromhex(trusted.key)
            reply["proof"] = _move_proof(key, challenge, self.id, trusted.id, to)
        return reply

    def _is_own_address(self, address: str) -> bool:
        try:
            host, port = _parse_address(address)
        except MeshError:
            return False
        return port == self.port and (_is_loopback(host) or host in network.lan_ips())

    def _check_move(self, peer_id: str, host: str, port: int) -> None:
        """A paired device seems to be at ``host:port`` now: challenge it there (N1)."""
        now = time.monotonic()
        with self._lock:
            if now - self._move_checks.get((peer_id, host), -1e9) < MOVE_CHECK_EVERY:
                return
            self._move_checks[(peer_id, host)] = now
            for key, at in list(self._move_checks.items()):
                if now - at > MOVE_CHECK_EVERY:
                    del self._move_checks[key]

        def challenge() -> None:
            trusted = self.trust.get(peer_id)
            if trusted is None or self._stop.is_set():
                return
            nonce, to = secrets.token_hex(16), f"{host}:{port}"
            there = Peer(peer_id, "", "computer", "unknown", host, port)  # _http signs for it
            body = {**self.self_info(include_visitors=False), "challenge": nonce, "to": to}
            try:
                status, info = self._http(
                    there, "POST", f"{P2P}/hello", body=body, timeout=HELLO_TIMEOUT
                )
            except OSError:
                return
            expected = _move_proof(bytes.fromhex(trusted.key), nonce, peer_id, self.id, to)
            proof = info.get("proof")
            if status == 200 and isinstance(proof, str) and hmac.compare_digest(proof, expected):
                log.info("%s moved to %s", log_safe(trusted.name), to)
                self._upsert_peer(info, host, proven=True)
                self._bump()

        self._submit(challenge)

    def connect(self, address: str) -> Peer:
        """Add an app by ``host:port`` (for networks where discovery is blocked)."""
        host, port = _parse_address(address)
        probe = Peer("d-00000000", "", "computer", "unknown", host, port)
        try:
            status, info = self._http(probe, "GET", f"{P2P}/info", timeout=4)
        except OSError as exc:
            raise MeshError(502, "unreachable", _unreachable(host, port, exc)) from exc
        if status != 200:
            raise MeshError(502, "not_open_transfer", f"{host}:{port} isn’t an Open Transfer app.")
        if info.get("id") == self.id:
            raise MeshError(400, "is_self", "That’s this device.")
        peer = self._upsert_peer(info, host, manual=True)
        if peer is None:
            raise MeshError(502, "not_open_transfer", f"{host}:{port} isn’t an Open Transfer app.")
        self._say_hello(peer)
        return peer

    # ------------------------------------------------------------ visitors

    def touch_visitor(
        self,
        visitor_id: str,
        *,
        name: str,
        form: str,
        platform: str,
        address: str,
        trusted: bool,
        secure: bool = False,
    ) -> Visitor:
        with self._lock:
            visitor = self._visitors.get(visitor_id)
            changed = visitor is None or not visitor.online or visitor.name != name
            if visitor is None:
                if len(self._visitors) >= MAX_VISITORS:
                    # Evict the least-recently-seen visitor instead of growing forever.
                    oldest = min(self._visitors, key=lambda k: self._visitors[k].last_seen)
                    self._visitors.pop(oldest, None)
                    self._inboxes.pop(oldest, None)
                visitor = Visitor(visitor_id, name, form, platform, address, 0.0)
                self._visitors[visitor_id] = visitor
            visitor.name, visitor.form, visitor.platform = name, form, platform
            changed = changed or visitor.secure != secure
            visitor.address = address
            visitor.trusted, visitor.secure = trusted, secure
            visitor.last_seen = time.monotonic()
            guest = self._guests.get(visitor_id)
            if guest and guest["name"] != name:
                guest["name"] = name
                self._save_guests()
        if changed:
            self._bump()
        return visitor

    def inbox(self, visitor_id: str) -> Storage:
        with self._lock:
            store = self._inboxes.get(visitor_id)
            if store is None:
                store = Storage(
                    self._inbox_root / visitor_id,
                    reserve_bytes=self.config.reserve_disk_bytes,
                    trash_ttl=0,
                )
                self._inboxes[visitor_id] = store
            return store

    def has_inbox(self, visitor_id: str) -> bool:
        return (self._inbox_root / visitor_id).is_dir()

    # ------------------------------------------------------------- pairing

    @property
    def pair_code(self) -> str:
        if time.monotonic() - self._pair_code_at > PAIR_CODE_TTL:
            self._rotate_code()
        return self._pair_code

    def _rotate_code(self) -> None:
        self._pair_code = new_pair_code()
        self._pair_code_at = time.monotonic()
        self._pair_failures = 0

    def pair_code_expires_in(self) -> int:
        return max(0, round(PAIR_CODE_TTL - (time.monotonic() - self._pair_code_at)))

    @property
    def pairing_open(self) -> bool:
        """Is Add device open here? The code only works while it is."""
        return time.monotonic() < self._pair_window_until

    def open_pairing(self) -> dict[str, Any]:
        """The owner opened Add device (the page renews this while it stays open)."""
        opening = not self.pairing_open
        if opening:
            self._rotate_code()  # a code seen before the screen opened doesn't work
        self._pair_window_until = time.monotonic() + PAIR_WINDOW
        if opening:
            self._bump()  # announce it, so devices entering the code find us
        return {"code": self.pair_code, "expires_in": self.pair_code_expires_in()}

    def close_pairing(self) -> None:
        if self.pairing_open:
            self._pair_window_until = 0.0
            self._bump()

    def check_visitor_code(self, code: str, client: str) -> bool | float:
        """``True`` if ``code`` is the current pairing code; seconds to wait if rate-limited."""
        wait = self._pair_limiter.attempt(f"visitor:{client}")
        if wait:
            return wait
        if self.pairing_open and secrets.compare_digest(str(code).strip(), self.pair_code):
            self._pair_limiter.reset(f"visitor:{client}")
            self._rotate_code()
            return True
        self._note_pair_failure()
        return False

    def _note_pair_failure(self) -> None:
        self._pair_failures += 1
        if self._pair_failures >= 10:  # someone is guessing: invalidate the code
            log.warning("Too many wrong pairing codes; showing a new one.")
            self._rotate_code()

    # SRP over the 6-digit code (srp.py): "A" shows the code, "B" enters it.
    #   1. B → A  {device}             A → B  {salt, B, device}
    #   2. B → A  {id, A, M1}          A → B  {M2}
    # Nothing on the wire lets a listener test a guess, and each attempt is one
    # guess. Both sides derive the pair key from SRP's session key.

    def _not_showing(self) -> MeshError:
        return MeshError(
            409,
            "pairing_not_open",
            f"{self.identity.name} isn’t showing a pairing code. Open Add device on it first.",
        )

    def pair_begin(self, info: dict[str, Any], client: str) -> dict[str, Any]:
        """Step 1 on the device showing the code."""
        device_id = info.get("id")
        if not valid_id(device_id) or device_id == self.id:
            raise MeshError(400, "bad_request", "Invalid pairing request.")
        if not self.pairing_open:
            raise self._not_showing()
        server = srp.Server(f"{self.id}|{device_id}", self.pair_code)
        with self._lock:
            now = time.monotonic()
            for key, pending in list(self._pair_pending.items()):
                if now - pending[3] > 60:
                    del self._pair_pending[key]
            self._pair_pending[str(device_id)] = (server, info, client, now)
        return {
            "salt": server.salt.hex(),
            "b": format(server.b_pub, "x"),
            "device": self.self_info(include_visitors=False),
        }

    def pair_prove(self, device_id: str, a_hex: str, m1_hex: str, client: str) -> dict[str, Any]:
        """Step 2 on the device showing the code."""
        if len(a_hex) > 2 * srp.WIDTH or len(m1_hex) != 64:
            raise MeshError(400, "bad_request", "Invalid pairing request.")
        wait = self._pair_limiter.attempt(f"pair:{client}")
        if wait:
            raise MeshError(
                429, "too_many_attempts", "Too many pairing attempts. Try again shortly."
            )
        with self._lock:
            pending = self._pair_pending.pop(device_id, None)
        if pending is None or pending[2] != client:
            raise MeshError(400, "no_pairing", "Start pairing again.")
        server, info, _, _ = pending
        if not self.pairing_open:
            raise self._not_showing()
        try:
            m2 = server.verify(int(a_hex, 16), bytes.fromhex(m1_hex))
        except (srp.SRPError, ValueError):
            self._note_pair_failure()
            raise MeshError(403, "wrong_code", "That code isn’t right.") from None
        self._pair_limiter.reset(f"pair:{client}")
        at = time.time()  # the other side keeps the key under this date too
        self.trust.add(
            device_id,
            clean_name(info.get("name")),
            derive_pair_key(server.key or b"", self.id, device_id),
            at,
            form=clean_form(info.get("form")),
            platform=clean_platform(info.get("platform")),
            newer_only=True,
        )
        self._rotate_code()
        self._upsert_peer(info, client)
        self._forget_twins(device_id)
        log.info("Paired with %s", log_safe(clean_name(info.get("name"))))
        self._submit(lambda: self.sync.paired(device_id))
        return {"m2": m2.hex(), "at": at}

    def pair_with(self, code: str, address: str | None = None) -> Peer:
        """Pair with the app showing ``code`` (at ``address``, or whichever has Add device open)."""
        code = "".join(ch for ch in str(code) if ch.isdigit())
        if len(code) != 6:
            raise MeshError(400, "bad_code", "Enter the 6-digit code shown on the other device.")
        if address:
            return self._pair_srp(self.connect(address), code)
        failures: list[MeshError] = []
        for peer in self._pairing_candidates():
            try:
                return self._pair_srp(peer, code)
            except MeshError as exc:
                if exc.code == "too_many_attempts":
                    raise
                failures.append(exc)
        wrong = [f for f in failures if f.code == "wrong_code"]
        raise wrong[0] if wrong else failures[0]

    def _pair_srp(self, found: Peer, code: str) -> Peer:
        # Use one address for both steps: the shared entry's host can change under
        # us (we hear a device on each of its interfaces), and the other side
        # checks that both steps come from the same address.
        peer = dataclasses.replace(found, visitors=[])
        client = srp.Client(f"{peer.id}|{self.id}", code)
        try:
            status, data = self._http(
                peer,
                "POST",
                f"{P2P}/pair/begin",
                body={"device": self.self_info(include_visitors=False)},
            )
            if status == 404:
                raise MeshError(
                    409,
                    "update_needed",
                    f"{peer.name} runs an older Open Transfer. Update it, then pair again.",
                )
            if status != 200:
                raise _remote_error(status, data, "Pairing failed.")
            if (data.get("device") or {}).get("id") != peer.id:
                raise MeshError(
                    502, "pair_failed", f"The device at {peer.address} isn’t {peer.name}."
                )
            m1 = client.respond(bytes.fromhex(str(data["salt"])), int(str(data["b"]), 16))
            status, data = self._http(
                peer,
                "POST",
                f"{P2P}/pair/prove",
                body={"id": self.id, "a": format(client.a_pub, "x"), "m1": m1.hex()},
            )
        except OSError as exc:
            raise MeshError(502, "unreachable", f"Lost connection to {peer.name}.") from exc
        except (KeyError, ValueError, srp.SRPError) as exc:
            raise MeshError(
                502, "pair_failed", f"{peer.name} sent an invalid pairing answer."
            ) from exc
        if status == 403:
            raise MeshError(403, "wrong_code", "That code isn’t right.")
        if status != 200:
            raise _remote_error(status, data, "Pairing failed.")
        try:
            client.check(bytes.fromhex(str(data.get("m2", ""))))
        except (ValueError, srp.SRPError) as exc:
            raise MeshError(
                502, "pair_failed", "The other device couldn’t prove it has the code."
            ) from exc
        at = data.get("at")  # older apps don't send it
        self.trust.add(
            peer.id,
            peer.name,
            derive_pair_key(client.key or b"", peer.id, self.id),
            at if isinstance(at, (int, float)) and not isinstance(at, bool) else None,
            form=peer.form,
            platform=peer.platform,
            newer_only=True,
        )
        self._forget_twins(peer.id)
        log.info("Paired with %s", log_safe(peer.name))
        self._submit(lambda: self.sync.paired(peer.id))
        return peer

    def _pairing_candidates(self) -> list[Peer]:
        """Devices with Add device open, ones we aren't paired with first.

        A multicast find reaches devices we haven't heard yet, and every device we
        know is asked directly: an earlier answer may be stale, and multicast is
        often blocked.
        """
        started = time.monotonic()
        if self.discovery and self.discovery.working:
            self.discovery.find()
        with self._lock:
            online = [p for p in self._peers.values() if p.online]
        wait_futures([self._submit(partial(self._refresh_info, p)) for p in online], timeout=2.5)
        if self.discovery and self.discovery.working:
            time.sleep(max(0.0, started + 0.6 - time.monotonic()))  # multicast answers

        def showing() -> list[Peer]:
            with self._lock:
                return [p for p in self._peers.values() if p.online and p.pairing]

        found = showing()
        if not found:  # nothing answered: the network may drop multicast (many hotspots)
            self.sweep()
            found = showing()
        with self._lock:
            blocked = sorted(
                p.name for p in self._peers.values() if p.online and p.reachable is False
            )
        if found:
            return sorted(found, key=lambda p: self.trust.get(p.id) is not None)
        if blocked:
            names = " and ".join(blocked) if len(blocked) <= 2 else ", ".join(blocked)
            one = blocked[0] if len(blocked) == 1 else "that device"
            raise MeshError(
                404,
                "code_not_found",
                f"{names} {'is' if len(blocked) == 1 else 'are'} on this network but not "
                "answering — usually its firewall. On Windows, set the Wi-Fi to Private "
                "(Settings → Network → Wi-Fi → your network) and allow Open Transfer on "
                f"Private networks. Or pair from {one}: enter this device's code there.",
            )
        raise MeshError(
            404,
            "code_not_found",
            "No device on this network is showing a pairing code. Open Add device on it, "
            "or enter its address.",
        )

    def _sweep_ports(self) -> set[int]:
        with self._lock:
            return {self.port, APP_PORT, *(p.port for p in self._peers.values())}

    def sweep(self) -> None:
        """Ask every address of our /24s for ``/info``: finding devices where multicast
        doesn't get through. A paired device found somewhere new still has to prove it."""
        hosts = network.neighbours(network.lan_ips())
        ports = sorted(self._sweep_ports())

        def probe(host: str, port: int) -> None:
            there = Peer("d-00000000", "", "computer", "unknown", host, port)
            try:
                status, info = self._http(there, "GET", f"{P2P}/info", timeout=0.8)
            except OSError:
                return
            if status == 200 and info.get("id") != self.id:
                peer = self._upsert_peer(info, host)
                if peer is not None:
                    self._say_hello(peer)

        if hosts:
            log.info("Looking for devices on %s addresses (multicast may be blocked)", len(hosts))
            with ThreadPoolExecutor(64, thread_name_prefix="ot-sweep") as pool:
                list(pool.map(lambda hp: probe(*hp), [(h, p) for h in hosts for p in ports]))

    def check_lan(self) -> None:
        """Our addresses changed (another Wi-Fi, a hotspot, a new lease): if a paired device
        isn't here, look for it, in case this network drops multicast."""
        lan = network.lan_ips()
        with self._lock:
            changed, self._lan = lan != self._lan, lan
            here = {p.id for p in self._peers.values() if p.online}
        if changed and lan and self.trust.ids() - here:
            self.sweep()

    def _refresh_info(self, peer: Peer) -> None:
        with contextlib.suppress(OSError):
            status, info = self._http(peer, "GET", f"{P2P}/info", timeout=2)
            if status == 200 and info.get("id") == peer.id:
                self._upsert_peer(info, peer.host)

    def _forget_twins(self, device_id: str) -> None:
        """A device paired again under a new id replaces its old pairing.

        Reinstalling wipes a device's identity (on Android, any APK signed with another
        key), so pairing again would add a second tile with the same name. An old pairing
        with the same name, of the same kind of device, that isn't around is that device.
        """
        new = self.trust.get(device_id)
        if new is None:
            return
        with self._lock:
            around = {p.id for p in self._peers.values() if p.online}
        for old in self.trust.all():
            if old.id == device_id or old.id in around:
                continue
            if old.name.casefold() != new.name.casefold():
                continue
            if old.platform and new.platform and old.platform != new.platform:
                continue
            log.info("%s was paired again: forgetting its old pairing", log_safe(new.name))
            self.unpair(old.id)
            with self._lock:
                stale = self._peers.get(old.id)
                if stale is not None and not stale.online:
                    del self._peers[old.id]  # an address added by hand stays listed otherwise
            self._bump()

    def unpair(self, device_id: str, *, tell: bool = True, network: bool = True) -> bool:
        """Forget ``device_id``; with sync on, every member of the network forgets it too.

        ``tell``: say so to that device first, in a request signed with the pair key
        (its last use), so it forgets us too instead of failing on its next send.
        ``network`` False: forget it here only (it unpaired us; it tells its network)."""
        with self._lock:
            peer = self._peers.get(device_id)
        if tell and peer is not None and peer.online and self.trust.get(device_id):
            with contextlib.suppress(OSError):
                self._http(peer, "POST", f"{P2P}/unpaired", body={"id": self.id}, timeout=3)
        allowed = self.clipboard.settings()["allowed"]
        if device_id in allowed:
            self.clipboard.set_settings(allowed=[i for i in allowed if i != device_id])
        trusted = self.trust.get(device_id)
        if not trusted:
            return False
        with self._lock:  # its key is going: stop what it was sending us with it
            for s in self._incoming.values():
                if s.sender_node == device_id and s.enc_auth and s.state not in FINAL:
                    s.state, s.finished = CANCELED, time.monotonic()
                    s.reason = f"No longer paired with {trusted.name}."
                    s.enc_base = b""
            for job in self._jobs.values():  # and what we were sending it
                for d in job.deliveries.values():
                    if d.peer is not None and d.peer.id == device_id and d.enc_auth:
                        if d.view_state() not in FINAL:
                            d.canceled, d.reason = True, f"No longer paired with {trusted.name}."
                        d.enc_base = b""
        if network and self.sync.active():
            self.sync.revoke(device_id)
            return True
        return self.trust.remove(device_id)

    def unpaired_by(self, device_id: str) -> None:
        """``device_id`` (proven by its signature) unpaired us: forget it too, and say so."""
        trusted = self.trust.get(device_id)
        if trusted is None:
            return
        self.unpair(device_id, tell=False, network=False)
        with self._lock:
            self._unpaired_by[device_id] = trusted.name
        self._bump()

    # ---------------------------------------------------------------- sync

    def _submit(self, fn: Callable[[], Any]) -> Future[Any]:
        try:
            return self._executor.submit(fn)
        except RuntimeError:  # shutting down: do it here instead
            future: Future[Any] = Future()
            try:
                future.set_result(fn())
            except Exception as exc:
                future.set_exception(exc)
            return future

    def _online_ids(self) -> set[str]:
        with self._lock:
            return {p.id for p in self._peers.values() if p.online}

    def paired_online(self) -> list[Peer]:
        with self._lock:
            online = [p for p in self._peers.values() if p.online]
        return [p for p in online if self.trust.get(p.id)]

    def _describe_peer(self, device_id: str) -> dict[str, Any] | None:
        with self._lock:
            peer = self._peers.get(device_id)
            if peer is None:
                return None
            return {
                "id": peer.id,
                "name": peer.name,
                "form": peer.form,
                "platform": peer.platform,
                "address": peer.address,
            }

    def _meet(self, device_id: str, address: str) -> None:
        """A member introduced us to ``device_id`` at ``address``: find it there if we can't see it."""
        with self._lock:
            known = self._peers.get(device_id)
        if known is not None and known.online:
            return

        def look() -> None:
            try:
                host, port = _parse_address(address)
                probe = Peer("d-00000000", "", "computer", "unknown", host, port)
                status, info = self._http(probe, "GET", f"{P2P}/info", timeout=4)
            except (OSError, MeshError):
                return
            if status == 200 and info.get("id") == device_id:
                peer = self._upsert_peer(info, host, manual=True)
                if peer is not None:
                    self._say_hello(peer)

        self._submit(look)

    def _sync_post(self, dst: str, kind: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._lock:
            peer = self._peers.get(dst)
        if peer is None or not peer.online or self._stop.is_set():
            raise OSError("not nearby")
        path = f"{P2P}/sync/forward" if kind == "forward" else f"{P2P}/sync"
        return self._http(peer, "POST", path, body=body, timeout=10)

    # ----------------------------------------------------------- clipboard

    def clipboard_devices(self) -> list[dict[str, Any]]:
        """Paired apps, and whether this device shares its clipboard with each."""
        allowed = set(self.clipboard.settings()["allowed"])
        out = []
        with self._lock:
            for trusted in self.trust.all():
                peer = self._peers.get(trusted.id)
                out.append(
                    {
                        "id": trusted.id,
                        "name": peer.name if peer else trusted.name,
                        "online": bool(peer and peer.online),
                        "allowed": trusted.id in allowed,
                    }
                )
        return sorted(out, key=lambda d: d["name"].lower())

    def set_settings(self, *, encrypted_only: Any) -> dict[str, Any]:
        if not isinstance(encrypted_only, bool):
            raise MeshError(400, "bad_request", "Expected true or false.")
        self.config.encrypted_only = encrypted_only
        write_private(self._settings_path, {"encrypted_only": encrypted_only})
        self._bump()
        return {"encrypted_only": encrypted_only}

    def set_clipboard_settings(
        self,
        *,
        allowed: list[str] | None = None,
        max_items: int | None = None,
        max_age_days: int | None = None,
    ) -> dict[str, Any]:
        if allowed is not None:
            if not isinstance(allowed, list):
                raise MeshError(400, "bad_request", "Expected a list of devices.")
            if not set(allowed) <= self.trust.ids():
                raise MeshError(400, "not_paired", "Only paired devices can share a clipboard.")
        try:
            return self.clipboard.set_settings(
                allowed=allowed, max_items=max_items, max_age_days=max_age_days
            )
        except (ValueError, TypeError) as exc:
            raise MeshError(400, "bad_request", str(exc)) from None

    def share_clipboard(
        self, *, kind: str, text: str = "", data: bytes = b"", mime: str = ""
    ) -> dict[str, Any]:
        """Send a clipboard item to every paired device this one shares with."""
        allowed = set(self.clipboard.settings()["allowed"])
        # Don't bounce a clip straight back to the device it just came from.
        echo = next(
            (
                i["device"]["id"]
                for i in self.clipboard.items()
                if i["direction"] == "received"
                and i["kind"] == "text"
                and kind == "text"
                and i.get("text") == text
                and time.time() - i["at"] < 60
            ),
            None,
        )
        with self._lock:
            targets = [
                (device_id, self._peers.get(device_id))
                for device_id in sorted(allowed)
                if device_id != echo and self.trust.get(device_id)
            ]
        ident = self.identity
        body: dict[str, Any] = {"from": {"id": ident.id, "name": ident.name}, "kind": kind}
        if kind == "text":
            body["text"] = text
        else:
            body.update(mime=mime, data=base64.b64encode(data).decode())

        def deliver(peer: Peer | None, device_id: str) -> tuple[bool, str, str]:
            name = peer.name if peer else (self.trust.get(device_id) or ident).name
            if peer is None or not peer.online:
                return False, name, "Not nearby"
            try:
                status, reply = self._http(peer, "POST", f"{P2P}/clip", body=body, timeout=15)
            except OSError:
                return False, name, "Couldn’t reach it"
            if status == 200:
                return True, name, ""
            error = reply.get("error")
            if isinstance(error, dict) and error.get("code") == "not_allowed":
                return False, name, "It doesn’t share its clipboard with this device"
            return False, name, "Couldn’t send it"

        futures = [
            (device_id, self._executor.submit(deliver, peer, device_id))
            for device_id, peer in targets
        ]
        delivered: list[dict[str, str]] = []
        failed: list[dict[str, str]] = []
        for device_id, future in futures:
            ok, name, reason = future.result()
            (delivered if ok else failed).append(
                {"id": device_id, "name": name, **({"reason": reason} if reason else {})}
            )
        names = ", ".join(d["name"] for d in delivered)
        self.history.add(
            {
                "kind": "clipboard",
                "direction": "sent",
                "title": "Image" if kind == "image" else "Text",
                "files": 0,
                "size": len(data) if kind == "image" else len(text.encode()),
                "status": DONE if delivered else "not_sent",
                "devices": [
                    *({"id": d["id"], "name": d["name"], "status": DONE} for d in delivered),
                    *({"id": f["id"], "name": f["name"], "status": FAILED} for f in failed),
                ],
            }
        )
        item = self.clipboard.add(
            kind=kind,
            direction="sent",
            device={"id": delivered[0]["id"] if len(delivered) == 1 else "", "name": names},
            text=text,
            data=data,
            mime=mime,
        )
        return {"item": item, "delivered": delivered, "failed": failed}

    def handle_clip(self, sender_id: str, verified: bool, data: dict[str, Any]) -> dict[str, Any]:
        """A paired device shares its clipboard with us."""
        trusted = self.trust.get(sender_id) if verified else None
        if trusted is None:
            raise MeshError(403, "not_paired", "Only paired devices can share a clipboard.")
        if not self.clipboard.allowed(sender_id):
            raise MeshError(403, "not_allowed", "This device doesn’t share its clipboard with you.")
        kind, text, raw, mime = _clean_clip(data)
        with self._lock:
            peer = self._peers.get(sender_id)
        name = peer.name if peer else trusted.name
        item = self.clipboard.add(
            kind=kind,
            direction="received",
            device={"id": sender_id, "name": name},
            text=text,
            data=raw,
            mime=mime,
        )
        with self._lock:
            self._clip_latest = item["id"]
        self.history.add(
            {
                "kind": "clipboard",
                "direction": "received",
                "title": "Image" if kind == "image" else "Text",
                "files": 0,
                "size": len(raw) if kind == "image" else len(text.encode()),
                "status": DONE,
                "devices": [{"id": sender_id, "name": name, "status": DONE}],
            }
        )
        log.info("Clipboard %s from %s", kind, log_safe(name))
        return {"ok": True}

    # ----------------------------------------------------------- incoming

    def create_offer(
        self,
        *,
        origin: dict[str, Any],
        target: str,
        files: list[dict[str, Any]],
        paired: bool,
        local: bool = False,
        source: str = "",
        job: str = "",
        sender_node: str = "",
        enc_salt: bytes = b"",
        enc_base: bytes = b"",
        enc_auth: bool = False,
        retry: bool = False,
        fast: bool = False,
    ) -> IncomingSession:
        """Someone wants to send ``files`` to ``target`` (our owner or a visitor)."""
        clean = _clean_files(files)
        owner_target = target == self.id
        if not owner_target:
            with self._lock:
                visitor = self._visitors.get(target)
            if visitor is None or not visitor.online:
                raise MeshError(404, "not_here", "That device isn’t connected anymore.")
        guest = local and self.is_guest(str(origin.get("id")))  # invited: may ask
        if owner_target and self.config.paired_only and not paired and not guest:
            raise MeshError(
                403, "paired_only", f"{self.identity.name} only accepts files from paired devices."
            )
        if self.config.encrypted_only and not local and not enc_salt:
            fix = "Turn off Fast" if fast else "Update Open Transfer on this device"
            raise MeshError(
                403,
                "encrypted_only",
                f"{self.identity.name} takes only encrypted transfers. {fix} to send to it.",
            )
        session = IncomingSession(
            id=secrets.token_urlsafe(9),
            secret=secrets.token_urlsafe(18),
            origin=origin,
            target=target,
            files=clean,
            paired=paired,
            local=local,
            source=source,
            job=str(job)[:64],
            sender_node=sender_node,
            enc_salt=enc_salt,
            enc_base=enc_base,
            enc_auth=enc_auth,
            retry=retry,
            fast=fast and not enc_salt,
        )
        store = self.storage if owner_target else self.inbox(target)
        for f in session.files:
            try:
                f.duplicate = store.resolve(f.name).stat().st_size == f.size
            except (StorageError, OSError):
                f.duplicate = False
        problem = self._space_problem(session)
        if problem:
            session.state, session.reason, session.finished = DECLINED, problem, time.monotonic()
        elif owner_target and not session.fast and (self.config.auto_accept or paired):
            # Keep both, as when asked; but a retry mustn't save what arrived the first time again.
            self._accept(session, "skip" if retry else "rename")
        with self._lock:
            live = [s for s in self._incoming.values() if s.state not in FINAL]
            if len(live) >= MAX_INCOMING:
                raise MeshError(429, "busy", "Too many unanswered transfers. Try again shortly.")
            self._incoming[session.id] = session
        if session.state == PENDING:
            log.info(
                "%s wants to send %s file(s) (%s bytes)",
                log_safe(origin.get("name")),
                len(clean),
                session.total,
            )
            self._emit("offer", self._incoming_view(session))
            with self._lock:
                self._offered.add(session.id)
        return session

    def open_offer(
        self, sender_id: str, target: str, job: str, enc: Any, *, signed: bool = True
    ) -> tuple[bytes, Any, bytes, dict[str, str]]:
        """An offer's ot-file/2 block: its salt, its sealed names if any, the session key
        and our half of the handshake for the answer. Signed by a paired app, the pair
        key authenticates it; otherwise it's a one-off (not verified)."""
        if not isinstance(enc, dict) or enc.get("v") != filecrypt.VERSION:
            return b"", None, b"", {}
        trusted = self.trust.get(sender_id) if signed else None
        try:
            salt, eph = bytes.fromhex(str(enc.get("salt"))), bytes.fromhex(str(enc.get("eph")))
        except ValueError:
            salt = eph = b""
        if (signed and trusted is None) or len(salt) != 32:
            raise MeshError(400, "bad_request", "Invalid encryption parameters.")
        if enc.get("kx") != self.kx_public.hex():  # made for an earlier run of this app
            raise MeshError(400, "bad_request", "Encryption key out of date. Try again.")
        pair_key = bytes.fromhex(trusted.key) if trusted else None
        handshake = filecrypt.Handshake(
            pair_key, salt, sender=sender_id, receiver=self.id, job=job, target=target
        )
        try:
            eph_r, confirm = handshake.answer(self._kx, eph)
        except filecrypt.DecryptError as exc:
            raise MeshError(400, "bad_request", "Invalid encryption parameters.") from exc
        answer = {"eph": eph_r.hex(), "confirm": confirm.hex()}
        if "meta" not in enc:
            return salt, None, handshake.session, answer
        try:
            meta = filecrypt.open_meta(handshake.meta_key, str(enc["meta"]))
        except filecrypt.DecryptError as exc:
            raise MeshError(400, "bad_seal", "The offer couldn’t be opened with your key.") from exc
        if not isinstance(meta, dict):
            raise MeshError(400, "bad_request", "Invalid encryption parameters.")
        return salt, meta, handshake.session, answer

    def _cipher(
        self,
        base: bytes,
        salt: bytes,
        sender: str,
        receiver: str,
        target: str,
        index: int,
        size: int,
    ) -> filecrypt.Cipher:
        """One file's ot-file/2 cipher, keyed from the transfer's session key."""
        if not base:  # dropped: the transfer is over, or that device was unpaired
            raise MeshError(409, "keys_gone", "This transfer is over. Send it again.")
        return filecrypt.Cipher(
            filecrypt.file_key(base, salt, sender, receiver, target, index, size), size
        )

    def _receive_cipher(self, session: IncomingSession, index: int) -> filecrypt.Cipher:
        size = session.files[index].size
        return self._cipher(
            session.enc_base, session.enc_salt, session.sender_node, self.id, session.target,
            index, size,
        )  # fmt: skip

    def _send_cipher(self, delivery: Delivery, index: int, size: int) -> filecrypt.Cipher:
        peer = delivery.peer
        assert peer is not None  # noqa: S101 - only remote deliveries are encrypted
        target = str(delivery.target["id"])
        return self._cipher(
            delivery.enc_base, delivery.enc_salt, self.id, peer.id, target, index, size
        )

    def _damaged(self, session: IncomingSession) -> str:
        name = session.origin.get("name") or "the sender"
        return f"It arrived damaged or wasn’t from {name} — nothing was kept."

    def pending_from(self, source: str) -> int:
        with self._lock:
            return sum(
                1 for s in self._incoming.values() if s.state == PENDING and s.source == source
            )

    def _space_problem(self, session: IncomingSession) -> str:
        limit = self.config.max_upload_size
        if limit and any(f.size > limit for f in session.files):
            return "A file is larger than this device accepts."
        store = self.storage if session.target == self.id else self.inbox(session.target)
        if session.total > store.usage()["free"]:
            return "Not enough free space on the receiving device."
        return ""

    def _accept(self, session: IncomingSession, duplicates: str = "rename") -> None:
        session.on_duplicate = duplicates
        # Files first, the session's state last: a sender polling the
        # offer must never see "accepted" without what it can skip.
        for f in session.files:
            f.state = "waiting"
            if duplicates == "skip" and f.duplicate:
                f.state, f.skipped = DONE, True
                f.saved_name, f.received = f.name, f.size
        if all(f.skipped for f in session.files):
            self._maybe_finish(session)
        else:
            session.state = ACCEPTED

    def decide(
        self, session_id: str, viewer: Viewer, accept: bool, *, duplicates: str = "rename"
    ) -> IncomingSession:
        if duplicates not in {"rename", "skip", "replace"}:
            raise MeshError(400, "bad_request", "Keep both, skip or replace files already here.")
        session = self._session_for(session_id, viewer)
        with self._lock:
            if session.state != PENDING:
                raise MeshError(409, "already_decided", "This transfer was already answered.")
            if accept:
                problem = self._space_problem(session)
                if problem:
                    raise MeshError(507, "insufficient_storage", problem)
                self._accept(session, duplicates)
            else:
                session.state, session.finished = DECLINED, time.monotonic()
                session.reason = "Declined"
        self._offers_over()
        return session

    def cancel_incoming(self, session_id: str, viewer: Viewer | None, *, secret: str = "") -> None:
        """Stop receiving: by the receiver (``viewer``) or the sender (``secret``)."""
        if viewer is not None:
            session = self._session_for(session_id, viewer)
        else:
            session = self._session_by_secret(session_id, secret)
        with self._lock:
            if session.state in FINAL:
                return
            session.state, session.finished = CANCELED, time.monotonic()
            session.reason = "Canceled by the sender" if viewer is None else "Canceled"
        self._offers_over()

    def offer_status(self, session_id: str, secret: str) -> dict[str, Any]:
        session = self._session_by_secret(session_id, secret)
        return {
            "id": session.id,
            "state": session.state,
            "reason": session.reason,
            "files": [
                {"state": f.state, "received": f.received, "skipped": f.skipped}
                for f in session.files
            ],
        }

    def _session_for(self, session_id: str, viewer: Viewer) -> IncomingSession:
        with self._lock:
            session = self._incoming.get(session_id)
        if session is None or session.target != viewer.id:
            raise MeshError(404, "not_found", "That transfer is no longer available.")
        return session

    def _session_by_secret(self, session_id: str, secret: str) -> IncomingSession:
        with self._lock:
            session = self._incoming.get(session_id)
        if session is None or not secrets.compare_digest(session.secret, secret or ""):
            raise MeshError(404, "not_found", "Unknown transfer.")
        return session

    def receive_file(
        self,
        session_id: str,
        index: int,
        stream: Readable,
        length: int | None,
        *,
        secret: str | None = None,
        session: IncomingSession | None = None,
    ) -> FileInfo:
        """Save one offered file. Called for remote uploads and local deliveries."""
        if session is None:
            session = self._session_by_secret(session_id, secret or "")
        with self._lock:
            if session.state in {DECLINED, EXPIRED, CANCELED}:
                raise MeshError(410, session.state, session.reason or "This transfer was stopped.")
            if session.state not in {ACCEPTED, RECEIVING}:
                raise MeshError(409, "not_accepted", "The receiver hasn’t accepted yet.")
            if not 0 <= index < len(session.files):
                raise MeshError(404, "not_found", "No such file in this transfer.")
            item = session.files[index]
            skipped = item.skipped
            if item.state in {RECEIVING, DONE} and not skipped:
                raise MeshError(409, "duplicate", "This file is already being received.")
            if length is None:
                raise MeshError(411, "length_required", "Send a Content-Length header.")
            sealed = filecrypt.sealed_size(item.size) if session.enc_salt else item.size
            if length != sealed:
                raise MeshError(400, "size_mismatch", "The file size doesn’t match the offer.")
            cipher = self._receive_cipher(session, index) if session.enc_salt else None
            if not skipped:
                item.state, item.received, item.error = RECEIVING, 0, ""
                session.state = RECEIVING
                session.started = session.started or time.monotonic()
        store = self.storage if session.target == self.id else self.inbox(session.target)
        if skipped:  # the receiver kept theirs: take the bytes, keep nothing
            while stream.read(CHUNK):
                pass
            return FileInfo.from_path(store.resolve(item.name))

        def count(n: int) -> None:
            item.received += n
            session.active = time.monotonic()

        if cipher is not None:  # every 64 KiB record is authenticated before it's written
            stream = filecrypt.Decrypting(stream, cipher)
        hasher = hashlib.sha256()
        reader = _Watched(_Hashing(stream, hasher), count, lambda: session.state == CANCELED)
        try:
            saved = store.save_stream(
                item.name, reader, length=item.size, max_size=self.config.max_upload_size
            )
        except (StorageError, OSError, ValueError) as exc:
            damaged = isinstance(exc, filecrypt.DecryptError) and not isinstance(
                exc, filecrypt.Truncated
            )
            with self._lock:
                item.state = FAILED
                item.error = (
                    self._damaged(session)
                    if damaged
                    else str(exc)
                    if isinstance(exc, StorageError) and not isinstance(exc, IncompleteUpload)
                    else "Interrupted"
                )
                self._maybe_finish(session)
            if session.state == CANCELED:
                raise MeshError(410, CANCELED, session.reason) from exc
            if damaged:
                log.warning("Refused %s: it failed authentication", log_safe(item.name))
                raise MeshError(400, "bad_seal", item.error) from exc
            if isinstance(exc, StorageError):
                raise
            raise IncompleteUpload("The transfer was interrupted before it finished.") from exc
        saved = self._place(store, session, item, saved)
        with self._lock:
            item.state, item.saved_name, item.received = DONE, saved.name, item.size
            item.sha256 = hasher.hexdigest()
            item.mac = filecrypt.verify_mac(cipher.key, item.sha256) if cipher else ""
            self._maybe_finish(session)
        log.info(
            "Received %s (%s bytes) from %s", log_safe(saved.name), saved.size,
            log_safe(session.origin.get("name")),
        )  # fmt: skip
        if session.target == self.id:
            self._emit("received", {"path": str(store.root / saved.name), "name": saved.name})
        return saved

    def _place(
        self, store: Storage, session: IncomingSession, item: IncomingFile, saved: FileInfo
    ) -> FileInfo:
        """Replace the file already here when the receiver chose to."""
        if session.on_duplicate != "replace" or not item.duplicate or saved.name == item.name:
            return saved
        try:
            os.replace(store.root / saved.name, store.root / item.name)
            return FileInfo.from_path(store.resolve(item.name))
        except (OSError, StorageError):
            log.warning("Couldn’t replace %s; kept both", log_safe(item.name))
            return saved

    def verify_file(self, session_id: str, index: int, secret: str, claimed: str) -> dict[str, Any]:
        """The sender's checksum of a file it sent: does what we wrote match?"""
        session = self._session_by_secret(session_id, secret)
        if not 0 <= index < len(session.files):
            raise MeshError(404, "not_found", "No such file in this transfer.")
        item = session.files[index]
        if item.skipped:
            return {"verified": True, "skipped": True}
        if item.state != DONE or not item.sha256:
            raise MeshError(409, "not_done", "This file hasn’t arrived yet.")
        # Encrypted, the sender sends a MAC of its checksum, never the bare hash.
        expected = item.mac if session.enc_salt else item.sha256
        if secrets.compare_digest(expected, claimed.lower()):
            item.verified = True
            return {"verified": True}
        store = self.storage if session.target == self.id else self.inbox(session.target)
        if item.saved_name:
            with contextlib.suppress(StorageError, OSError):
                store.resolve(item.saved_name).unlink()
        with self._lock:
            item.state, item.saved_name, item.verified = FAILED, None, False
            item.error = "It arrived damaged (checksum mismatch) and was removed."
            session.state = RECEIVING  # let _maybe_finish decide again
            self._maybe_finish(session)
        log.warning("Removed %s: it arrived damaged", log_safe(item.name))
        raise MeshError(409, "integrity_failed", "The file arrived damaged.")

    def _maybe_finish(self, session: IncomingSession) -> None:
        if session.state == CANCELED:
            return
        if all(f.state in {DONE, FAILED} for f in session.files):
            failed = sum(f.state == FAILED for f in session.files)
            session.state = FAILED if failed == len(session.files) else DONE
            session.reason = f"{failed} file(s) failed" if failed else ""
            if failed and {f.error for f in session.files if f.state == FAILED} == {"Interrupted"}:
                sender = session.origin.get("name") or "the sender"
                session.reason = f"Lost connection to {sender}."  # it quit or dropped off
            session.finished = time.monotonic()

    # ----------------------------------------------------------- outgoing

    def create_job(
        self,
        viewer: Viewer,
        targets: list[str],
        files: list[dict[str, Any]],
        *,
        retry: bool = False,
        send_id: str = "",
    ) -> Job:
        clean = _clean_files(files)
        targets = list(dict.fromkeys(t for t in targets if isinstance(t, str)))
        if not targets:
            raise MeshError(400, "no_targets", "Choose at least one device.")
        if len(targets) > 64:
            raise MeshError(400, "too_many_targets", "Choose 64 devices or fewer.")
        origin = self._origin(viewer)
        deliveries: dict[str, Delivery] = {}
        for target_id in targets:
            deliveries[target_id] = self._resolve_target(target_id, viewer)
        job = Job(
            id=secrets.token_urlsafe(9),
            owner=viewer.id,
            origin=origin,
            files=[{"name": f.name, "size": f.size, "mime": f.mime} for f in clean],
            deliveries=deliveries,
            retry=retry,
            send_id=send_id,
        )
        with self._lock:
            for j in self._jobs.values():  # a double click, or our answer got lost
                if send_id and j.send_id == send_id and j.owner == viewer.id:
                    return j
            self._jobs[job.id] = job
        for target_id, delivery in deliveries.items():
            if delivery.state != "offering":
                continue
            if delivery.peer is None:
                self._offer_local(job, target_id, delivery, viewer)
            else:
                self._executor.submit(self._offer_remote, job, target_id, delivery)
        return job

    def _origin(self, viewer: Viewer) -> dict[str, Any]:
        origin: dict[str, Any] = {
            "id": viewer.id,
            "name": viewer.name,
            "form": viewer.form,
            "platform": viewer.platform,
        }
        if not viewer.is_owner:
            origin["via"] = self.id
            origin["via_name"] = self.identity.name
            visitor = self._visitors.get(viewer.id)
            origin["secure"] = bool(visitor and visitor.secure)
        return origin

    def _resolve_target(self, target_id: str, viewer: Viewer) -> Delivery:
        if target_id == viewer.id:
            raise MeshError(400, "is_self", "You can’t send files to yourself.")
        with self._lock:
            if target_id == self.id:
                return Delivery(target=self._target_view_self())
            visitor = self._visitors.get(target_id)
            if visitor is not None and visitor.online:
                return Delivery(
                    target=_target(
                        visitor.id, visitor.name, visitor.form, visitor.platform, "browser"
                    )
                )
            peer = self._peers.get(target_id)
            if peer is not None:
                delivery = Delivery(
                    target=_target(peer.id, peer.name, peer.form, peer.platform, "app"), peer=peer
                )
                if not peer.online:
                    delivery.state, delivery.reason = FAILED, f"{peer.name} isn’t nearby."
                return delivery
            for host in self._peers.values():
                for v in host.visitors:
                    if v["id"] == target_id and host.online:
                        target = _target(v["id"], v["name"], v["form"], v["platform"], "browser")
                        target["via_name"] = host.name
                        target["secure"] = v.get("secure") is True
                        return Delivery(target=target, peer=host)
        raise MeshError(404, "unknown_device", "That device isn’t nearby anymore.")

    def _target_view_self(self) -> dict[str, Any]:
        ident = self.identity
        return _target(ident.id, ident.name, ident.form, ident.platform, "app")

    def _offer_local(self, job: Job, target_id: str, delivery: Delivery, viewer: Viewer) -> None:
        try:
            delivery.session = self.create_offer(
                origin=job.origin,
                target=target_id,
                files=job.files,
                paired=viewer.trusted and target_id == self.id,
                local=True,
                job=job.id,
                retry=job.retry,
            )
        except MeshError as exc:
            delivery.state, delivery.reason = FAILED, str(exc)

    def _offer_remote(self, job: Job, target_id: str, delivery: Delivery) -> None:
        peer = delivery.peer
        assert peer is not None  # noqa: S101 - remote deliveries always have a peer
        body: dict[str, Any] = {
            "from": self.self_info(include_visitors=False),
            "origin": job.origin,
            "to": target_id,
            "files": job.files,
            "job": job.id,
            "retry": job.retry,
        }
        trusted = self.trust.get(peer.id)
        # Every app that encrypts advertises its per-run key: a handshake to it, keyed by
        # the pair key too when paired (authenticated), or a one-off (not verified).
        salt = bytes.fromhex(filecrypt.new_salt()) if peer.kx else b""
        if self.config.encrypted_only and not salt:
            delivery.state, delivery.reason = FAILED, _cant_encrypt(peer.name)
            return
        handshake = None
        if salt:
            handshake = filecrypt.Handshake(
                bytes.fromhex(trusted.key) if trusted else None,
                salt, sender=self.id, receiver=peer.id, job=job.id, target=target_id,
            )  # fmt: skip
            try:
                eph = handshake.offer(bytes.fromhex(peer.kx))
            except (ValueError, filecrypt.DecryptError):
                delivery.state = FAILED
                delivery.reason = f"Couldn’t set up encryption with {peer.name}."
                return
            meta = {"origin": job.origin, "files": job.files}  # hide names and who's sending
            body["enc"] = {
                "v": filecrypt.VERSION,
                "salt": salt.hex(),
                "eph": eph.hex(),
                "kx": peer.kx,
                "meta": filecrypt.seal_meta(handshake.meta_key, meta),
            }
            body["origin"] = {"id": job.origin["id"]}
            body["files"] = [
                {"name": f"file-{i + 1}", "size": f["size"]} for i, f in enumerate(job.files)
            ]
        try:
            status, data = self._http(peer, "POST", f"{P2P}/offers", body=body, timeout=8)
        except OSError:
            delivery.state, delivery.reason = FAILED, f"Couldn’t reach {peer.name}."
            return
        if status != 201:
            delivery.state = DECLINED if status in {403, 507} else FAILED
            delivery.reason = _remote_message(data, f"{peer.name} refused the transfer.")
            error = data.get("error")
            delivery.code = str(error.get("code", ""))[:40] if isinstance(error, dict) else ""
            return
        delivery.remote_id = str(data.get("id", ""))
        delivery.remote_secret = str(data.get("secret", ""))
        if handshake and data.get("enc") == filecrypt.VERSION:
            try:
                session = handshake.finish(
                    bytes.fromhex(str(data.get("eph"))), bytes.fromhex(str(data.get("confirm")))
                )
            except (ValueError, filecrypt.DecryptError):
                session = b""  # not the receiver this offer was for: refused below
            if session:
                delivery.enc_salt, delivery.enc_base = salt, session
                delivery.encrypted, delivery.enc_auth = True, trusted is not None
        del handshake  # our ephemeral key goes with it
        # It speaks ot-file/2 yet this answer says not: someone in between. Never fall back.
        downgraded = bool(((trusted and trusted.enc) or salt) and not delivery.encrypted)
        refused = self.config.encrypted_only and not delivery.encrypted  # an older paired app
        if downgraded or refused or job.canceled or delivery.canceled:
            # Canceled while the offer was on its way: withdraw it now we know its id.
            if downgraded:
                delivery.state = FAILED
                delivery.reason = f"Couldn’t set up encryption with {peer.name}."
            elif refused:
                delivery.state, delivery.reason = FAILED, _cant_encrypt(peer.name)
            else:
                delivery.state = CANCELED
            with contextlib.suppress(OSError):
                self._http(
                    peer,
                    "DELETE",
                    f"{P2P}/offers/{delivery.remote_id}",
                    headers={"X-OT-Secret": delivery.remote_secret},
                )
            return
        self._follow_remote(job, delivery, data)

    def _follow_remote(self, job: Job, delivery: Delivery, data: dict[str, Any]) -> None:
        peer = delivery.peer
        assert peer is not None  # noqa: S101
        deadline = time.monotonic() + OFFER_TTL + 15
        errors = 0
        while True:
            state = data.get("state")
            if state == PENDING:
                delivery.state = "waiting"
            elif state in {ACCEPTED, RECEIVING} or (state == DONE and _all_skipped(data)):
                delivery.skip = {
                    i
                    for i, f in enumerate(data.get("files") or [])
                    if isinstance(f, dict) and f.get("skipped")
                }
                if delivery.state in {"offering", "waiting"}:
                    delivery.state = ACCEPTED
                return
            elif state in FINAL:
                if delivery.state not in {"sending", DONE}:
                    delivery.state = state
                    delivery.reason = str(data.get("reason") or "")
                return
            if job.canceled or delivery.canceled or self._stop.is_set():
                return
            if time.monotonic() > deadline:
                delivery.state, delivery.reason = EXPIRED, "No answer"
                return
            time.sleep(0.8)
            try:
                status, data = self._http(
                    peer,
                    "GET",
                    f"{P2P}/offers/{delivery.remote_id}",
                    headers={"X-OT-Secret": delivery.remote_secret},
                    timeout=5,
                )
                if status != 200:
                    data = {"state": FAILED, "reason": _remote_message(data, "Transfer lost")}
                errors = 0
            except OSError:
                errors += 1
                if errors >= 5:
                    delivery.state, delivery.reason = FAILED, f"Lost connection to {peer.name}."
                    return
                data = {"state": delivery.state if delivery.state != "offering" else PENDING}

    def job_for(self, job_id: str, viewer: Viewer) -> Job:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None or job.owner != viewer.id:
            raise MeshError(404, "not_found", "That transfer is no longer available.")
        return job

    def job_upload(
        self, job_id: str, viewer: Viewer, index: int, stream: Readable, length: int | None
    ) -> dict[str, Any]:
        """Stream one file from the sender's browser to every accepting receiver at once."""
        job = self.job_for(job_id, viewer)
        if job.canceled:
            raise MeshError(410, CANCELED, "This transfer was canceled.")
        if not 0 <= index < len(job.files):
            raise MeshError(404, "not_found", "No such file in this transfer.")
        size = int(job.files[index]["size"])
        if length is None:
            raise MeshError(411, "length_required", "Send a Content-Length header.")
        if length != size:
            raise MeshError(400, "size_mismatch", "The file size doesn’t match.")
        job.started = job.started or time.monotonic()
        kept = self._mark_kept(job, index)
        sinks = [
            _Sink(self, job, target_id, delivery, index, size)
            for target_id, delivery in job.deliveries.items()
            if delivery.view_state() in {ACCEPTED, "sending"}
            and index not in delivery.files_done
            and not delivery.direct
        ]
        if not sinks and not kept:
            kept = self._refresh_kept(job, index)
        if not sinks:
            if kept:  # every receiver already has this one
                while stream.read(CHUNK):
                    pass
                return self._upload_result(job, index, [])
            if any(d.view_state() in {"offering", "waiting"} for d in job.deliveries.values()):
                raise MeshError(409, "waiting", "Still waiting for the receivers to accept.")
            raise MeshError(409, "no_receivers", "Nobody accepted this transfer.")
        for sink in sinks:
            sink.start()
        received = 0
        hasher = hashlib.sha256()
        try:
            while True:
                chunk = stream.read(CHUNK)
                if not chunk:
                    break
                received += len(chunk)
                hasher.update(chunk)
                live = [s for s in sinks if s.alive]
                if not live or job.canceled:
                    break
                for sink in live:
                    sink.feed(chunk)
        except Exception:
            for sink in sinks:
                sink.abort("The sender stopped the transfer.")
            raise
        if received != length or job.canceled:
            for sink in sinks:
                sink.abort("Canceled" if job.canceled else "The sender’s connection was lost.")
            for sink in sinks:
                sink.join(10)
            if job.canceled:
                raise MeshError(410, CANCELED, "This transfer was canceled.")
            if not any(s.alive for s in sinks) and received < length:
                return self._upload_result(job, index, sinks)
            raise IncompleteUpload("The upload was interrupted before it finished.")
        for sink in sinks:
            sink.finish()
        for sink in sinks:
            sink.join(STALL_TIMEOUT * 2)
        self._verify_sinks(sinks, index, _claimed_digest(hasher))
        return self._upload_result(job, index, sinks)

    def _mark_kept(self, job: Job, index: int) -> bool:
        """Receivers that already had file ``index`` and kept theirs: it's done for them."""
        kept = False
        for delivery in job.deliveries.values():
            skipped = index in delivery.skip
            if delivery.session is not None and index < len(delivery.session.files):
                skipped = skipped or delivery.session.files[index].skipped
            if skipped and delivery.view_state() in {ACCEPTED, "sending", DONE}:
                delivery.files_done.add(index)
                if delivery.session is None and len(delivery.files_done) == len(job.files):
                    delivery.state = DONE
                kept = True
        return kept

    def _refresh_kept(self, job: Job, index: int) -> bool:
        """Nobody left to send to? Ask the receiving apps once which files they kept:
        our view of their answer can be a poll behind."""
        for delivery in job.deliveries.values():
            if delivery.peer is None or not delivery.remote_id or index in delivery.skip:
                continue
            try:
                status, data = self._http(
                    delivery.peer,
                    "GET",
                    f"{P2P}/offers/{delivery.remote_id}",
                    headers={"X-OT-Secret": delivery.remote_secret},
                    timeout=5,
                )
            except OSError:
                continue
            files = data.get("files") if status == 200 else None
            if isinstance(files, list):
                delivery.skip |= {
                    i for i, f in enumerate(files) if isinstance(f, dict) and f.get("skipped")
                }
        return self._mark_kept(job, index)

    def _verify_sinks(self, sinks: list[_Sink], index: int, digest: str) -> None:
        """``digest`` is the whole file's, also when a sink stopped early."""
        for sink in sinks:
            if sink.ok and sink.delivery.session is None:
                problem = self._verify_remote(sink.delivery, index, digest, sink.size)
                if problem:
                    sink.ok, sink.error = False, problem
            elif sink.lost:  # only the answer, maybe: then the file is there
                self._verify_remote(sink.delivery, index, digest, sink.size, timeout=5.0)
                if index in sink.delivery.verified:
                    sink.ok, sink.error = True, ""

    def _verify_remote(
        self,
        delivery: Delivery,
        index: int,
        digest: str,
        size: int,
        *,
        timeout: float = STALL_TIMEOUT,
    ) -> str:
        """Ask the receiving app whether what it wrote has our checksum ("" = fine)."""
        peer = delivery.peer
        if peer is None:
            return ""
        claim = {"sha256": digest}
        if delivery.encrypted:  # a bare hash would let a listener test guesses at the file
            try:
                cipher = self._send_cipher(delivery, index, size)
            except MeshError as exc:
                return str(exc)
            claim = {"mac": filecrypt.verify_mac(cipher.key, digest)}
        try:
            status, data = self._http(
                peer,
                "POST",
                f"{P2P}/offers/{delivery.remote_id}/files/{index}/verify",
                body=claim,
                headers={"X-OT-Secret": delivery.remote_secret},
                timeout=timeout,
                link=delivery.link,
            )
        except OSError:
            return ""  # couldn't ask: says nothing about the file
        error = data.get("error")
        if isinstance(error, dict) and error.get("code") == "integrity_failed":
            return "It arrived damaged — retry to send it again."
        if status == 200:
            delivery.verified.add(index)
        elif delivery.encrypted:  # every app that encrypts also checks: no answer isn't done
            return f"{peer.name} couldn’t verify the file."
        return ""  # older apps don't check; that's not a failure

    def _upload_result(self, job: Job, index: int, sinks: list[_Sink]) -> dict[str, Any]:
        results = {}
        for sink in sinks:
            ok = sink.ok
            delivery = sink.delivery
            if ok:
                delivery.files_done.add(index)
                if delivery.session is None and len(delivery.files_done) == len(job.files):
                    delivery.state = DONE
            elif delivery.session is None and delivery.state not in {CANCELED, DECLINED}:
                delivery.state, delivery.reason = FAILED, sink.error or "Transfer failed"
            if delivery.view_state() in FINAL:
                delivery.link.close()
            results[sink.target_id] = {"ok": ok, "error": sink.error}
        if all(d.view_state() in FINAL for d in job.deliveries.values()):
            job.finished = time.monotonic()
        return {"targets": results}

    # ------------------------------------------- chunked (resumable) uploads
    #
    # Big files are split by the browser into 2 MiB pieces. Each piece is a
    # plain PUT with ``Content-Range: bytes <start>-<end>/<total>`` and an
    # ``X-Upload-Id`` the browser picks (so a reload resumes the same id).
    # This app stages the pieces under ``relay-chunks/``; when the last byte
    # arrives the assembled file is fanned out to the receivers exactly like
    # a one-shot upload. One lost chunk costs one retry, not the whole file.

    def _relay_key(self, job_id: str, index: int, upload_id: str) -> str:
        return f"{job_id}:{index}:{upload_id}"

    def relay_status(
        self, job_id: str, viewer: Viewer, index: int, upload_id: str
    ) -> dict[str, Any]:
        job = self.job_for(job_id, viewer)
        if not 0 <= index < len(job.files):
            raise MeshError(404, "not_found", "No such file in this transfer.")
        if index in job.relayed:
            return dict(job.relayed[index])
        info = self._relay_chunks.status(upload_id)
        if info is None:
            return {"received": 0, "total": int(job.files[index]["size"]), "ranges": []}
        if int(info.get("total", 0)) != int(job.files[index]["size"]):
            return {"received": 0, "total": int(job.files[index]["size"]), "ranges": []}
        return {
            "received": int(info.get("received", 0)),
            "total": int(info.get("total", 0)),
            "ranges": info.get("ranges", []),
        }

    def relay_append(
        self, job_id: str, viewer: Viewer, index: int, upload_id: str, offset: int, data: bytes
    ) -> dict[str, Any]:
        """Store one chunk of a big outgoing file. Returns progress; fans out when complete."""
        from open_transfer.chunks import MAX_CHUNK_BYTES

        job = self.job_for(job_id, viewer)
        if job.canceled:
            raise MeshError(410, CANCELED, "This transfer was canceled.")
        if not 0 <= index < len(job.files):
            raise MeshError(404, "not_found", "No such file in this transfer.")
        if index in job.relayed:  # a resumed upload re-sending a piece: already done
            return dict(job.relayed[index])
        if index in job.relaying:
            return self._relay_ended(job, index)
        job.started = job.started or time.monotonic()
        job.active = time.monotonic()
        size = int(job.files[index]["size"])
        name = str(job.files[index].get("name", "file"))
        if len(data) > MAX_CHUNK_BYTES:
            raise MeshError(413, "too_large", "Chunk is too big.")
        if offset < 0 or offset + len(data) > size:
            raise MeshError(400, "bad_range", "Chunk is outside the file.")
        limit = self.config.max_upload_size
        if limit and size > limit:
            raise MeshError(413, "too_large", "File is larger than this device accepts.")
        with self._lock:
            meta = self._relay_meta.get(upload_id)
            if meta is None:
                self._relay_chunks.touch(upload_id, name, size, 0)
                self._relay_meta[upload_id] = {
                    "job_id": job_id,
                    "index": index,
                    "total": size,
                    "name": name,
                }
            elif meta.get("job_id") != job_id or int(str(meta.get("index", -1))) != index:
                raise MeshError(400, "bad_request", "Upload id doesn’t belong to this file.")
        try:
            received = self._relay_chunks.append(upload_id, offset, data)
        except KeyError:
            # First chunk arrived with an id we haven't seen (e.g. after a
            # restart): create the session and retry once.
            self._relay_chunks.touch(upload_id, name, size, 0)
            try:
                received = self._relay_chunks.append(upload_id, offset, data)
            except ValueError as exc:
                raise MeshError(400, "bad_range", "Chunk is outside the file.") from exc
        except ValueError as exc:
            raise MeshError(400, "bad_range", "Chunk is outside the file.") from exc
        info: dict[str, Any] = dict(self._relay_chunks.status(upload_id) or {})
        if received < size:
            return {
                "received": received,
                "total": size,
                "done": False,
                "ranges": info.get("ranges", []),
            }
        with self._lock:
            first = index not in job.relaying
            job.relaying.add(index)
        if not first:
            return self._relay_ended(job, index)
        try:
            return self._relay_complete(job, index, upload_id, size)
        finally:
            job.relaying.discard(index)

    def _relay_ended(self, job: Job, index: int) -> dict[str, Any]:
        """Paused and resumed, the page sends a piece again to hear how the file ended:
        wait for the send that's on its way. Only the newest one asking waits, so
        pressing Pause many times can't use up the server's threads."""
        with self._lock:
            asked = job.asked = job.asked + 1
        while index in job.relaying:
            if job.asked > asked:
                raise MeshError(409, "asked_again", "Another request is waiting for this file.")
            time.sleep(0.2)
        if index in job.relayed:
            return dict(job.relayed[index])
        if job.canceled:
            raise MeshError(410, CANCELED, "This transfer was canceled.")
        raise MeshError(409, "no_receivers", "Nobody accepted this transfer.")

    def _relay_complete(self, job: Job, index: int, upload_id: str, size: int) -> dict[str, Any]:
        """The last chunk arrived: stream the assembled file to every receiver.

        Local targets (our owner/visitors) are written straight to disk.
        Remote apps get the file in 2 MiB ``Content-Range`` pieces when it is
        big (one failed piece is retried, not the whole file); small files
        keep the single-PUT fast path.
        """
        from open_transfer.chunks import CHUNK_THRESHOLD as _THRESHOLD

        path = self._relay_chunks.path(upload_id)
        if path is None:
            raise MeshError(404, "not_found", "Upload is no longer available.")
        kept = self._mark_kept(job, index)
        try:
            eligible = [
                (target_id, delivery)
                for target_id, delivery in job.deliveries.items()
                if delivery.view_state() in {ACCEPTED, "sending"}
                and index not in delivery.files_done
                and not delivery.direct
            ]
        except Exception:
            eligible = []
        if not eligible and not kept:
            kept = self._refresh_kept(job, index)
        if not eligible and kept:  # every receiver already has this one
            result = self._upload_result(job, index, [])
            self._relay_chunks.discard(upload_id)
            with self._lock:
                self._relay_meta.pop(upload_id, None)
            result.update({"received": size, "total": size, "done": True})
            job.relayed[index] = dict(result)
            return result
        if not eligible:
            self._relay_chunks.discard(upload_id)
            with self._lock:
                self._relay_meta.pop(upload_id, None)
            if any(d.view_state() in {"offering", "waiting"} for d in job.deliveries.values()):
                raise MeshError(409, "waiting", "Still waiting for the receivers to accept.")
            raise MeshError(409, "no_receivers", "Nobody accepted this transfer.")
        local = [(tid, d) for tid, d in eligible if d.session is not None]
        remote = [(tid, d) for tid, d in eligible if d.session is None]
        sinks: list[_Sink] = []
        if local:
            sinks = [_Sink(self, job, tid, d, index, size) for tid, d in local]
            for sink in sinks:
                sink.start()
            try:
                with path.open("rb") as src:
                    while True:
                        chunk = src.read(RESUMABLE_CHUNK_SIZE)
                        if not chunk:
                            break
                        live = [s for s in sinks if s.alive]
                        if not live or job.canceled:
                            break
                        for sink in live:
                            sink.feed(chunk)
            except OSError as exc:
                for sink in sinks:
                    sink.abort("Couldn’t read the staged file.")
                raise MeshError(500, "internal_error", "Couldn’t read the staged file.") from exc
            if job.canceled:
                for sink in sinks:
                    sink.abort("Canceled")
                for sink in sinks:
                    sink.join(10)
                self._relay_chunks.discard(upload_id)
                with self._lock:
                    self._relay_meta.pop(upload_id, None)
                raise MeshError(410, CANCELED, "This transfer was canceled.")
            for sink in sinks:
                sink.finish()
            for sink in sinks:
                sink.join(STALL_TIMEOUT * 2)
        # Remote apps: big files go chunk-by-chunk (app-to-app resume), small
        # ones keep the single streaming PUT.
        chunked_results: dict[str, dict[str, Any]] = {}
        if remote and not job.canceled:
            big = [(tid, d) for tid, d in remote if size > _THRESHOLD and d.peer is not None]
            small = [
                (tid, d) for tid, d in remote if not (size > _THRESHOLD and d.peer is not None)
            ]
            if small:
                small_sinks = [_Sink(self, job, tid, d, index, size) for tid, d in small]
                for sink in small_sinks:
                    sink.start()
                hasher = hashlib.sha256()
                try:
                    with path.open("rb") as src:
                        while True:
                            chunk = src.read(RESUMABLE_CHUNK_SIZE)
                            if not chunk:
                                break
                            hasher.update(chunk)  # all of it, for _verify_sinks
                            for sink in [s for s in small_sinks if s.alive]:
                                sink.feed(chunk)
                except OSError as exc:
                    for sink in small_sinks:
                        sink.abort("Couldn’t read the staged file.")
                    raise MeshError(
                        500, "internal_error", "Couldn’t read the staged file."
                    ) from exc
                if not job.canceled:
                    for sink in small_sinks:
                        sink.finish()
                    for sink in small_sinks:
                        sink.join(STALL_TIMEOUT * 2)
                    self._verify_sinks(small_sinks, index, _claimed_digest(hasher))
                sinks.extend(small_sinks)
            for tid, delivery in big:
                if job.canceled or delivery.canceled:
                    continue
                assert delivery.peer is not None  # noqa: S101 - filtered above
                if delivery.session is None and delivery.state not in {"sending", ACCEPTED}:
                    delivery.state = "sending"
                ok, error, digest = self._push_chunked(
                    delivery.peer, delivery, path, size, job, index
                )
                if ok:
                    problem = self._verify_remote(delivery, index, digest, size)
                    if problem:
                        ok, error = False, problem
                push_sink = _Sink(self, job, tid, delivery, index, size)
                push_sink.ok = ok
                push_sink.error = error or ""
                sinks.append(push_sink)
        if job.canceled:
            self._relay_chunks.discard(upload_id)
            with self._lock:
                self._relay_meta.pop(upload_id, None)
            raise MeshError(410, CANCELED, "This transfer was canceled.")
        result = self._upload_result(job, index, sinks)
        self._relay_chunks.discard(upload_id)
        with self._lock:
            self._relay_meta.pop(upload_id, None)
        result.update({"received": size, "total": size, "done": True})
        for tid, info in chunked_results.items():
            result.setdefault("targets", {}).setdefault(tid, info)
        job.relayed[index] = dict(result)
        return result

    def _push_chunked(
        self, peer: Peer, delivery: Delivery, path: object, size: int, job: Job, index: int
    ) -> tuple[bool, str, str]:
        """Send a staged file to one app in 2 MiB pieces, PIECES_AT_ONCE on their way.

        A link that drops is tried again for RECONNECT_FOR seconds, from the pieces it
        was at. Returns (ok, error, checksum of what was sent)."""
        from pathlib import Path as _Path

        from open_transfer.chunks import CHUNK_SIZE as _CHUNK

        # Progress counts the whole job: the files before this one, then this one so far.
        before = sum(int(f["size"]) for f in job.files[:index])
        hasher = hashlib.sha256()
        try:
            cipher = self._send_cipher(delivery, index, size) if delivery.encrypted else None
        except MeshError as exc:
            return False, str(exc), ""
        lock = threading.Lock()
        alone = threading.Lock()  # tried again one by one: a very slow link can't carry three
        moved, sent = time.monotonic(), 0
        errors: list[str] = []  # the first one ends the send, and stops the other pieces

        def over() -> bool:  # FAILED: it was paused, or stood still, for too long
            ended = delivery.canceled or delivery.state == FAILED
            return job.canceled or ended or self._stop.is_set()

        def push(offset: int, data: bytes) -> None:
            nonlocal moved, sent
            # Content-Range stays in plaintext positions; pieces are whole records.
            body = cipher.encrypt_range(offset, data) if cipher else data
            timeout = STALL_TIMEOUT
            if offset + len(data) == size:  # answered once the whole file is checked and saved
                timeout = max(timeout, size / FINISH_RATE)
            give_up, failures = 0.0, 0
            while True:
                while job.paused and not errors and not over():
                    time.sleep(0.2)
                    moved = time.monotonic()  # a link that's gone afterwards gets its full time
                with alone if failures else contextlib.nullcontext():
                    if errors:
                        return
                    if over():
                        errors.append(delivery.reason or "Canceled")
                        return
                    try:
                        status, raw = delivery.link.request(
                            peer,
                            "PUT",
                            f"{P2P}/offers/{delivery.remote_id}/files/{index}",
                            body,
                            {
                                "Content-Type": "application/octet-stream",
                                "Content-Length": str(len(body)),
                                "Content-Range": f"bytes {offset}-{offset + len(data) - 1}/{size}",
                                "X-OT-Secret": delivery.remote_secret,
                            },
                            timeout=timeout,
                            connect_timeout=5.0,
                            blocksize=_CHUNK,
                        )
                    except OSError:
                        status, raw = 0, b""
                now = time.monotonic()
                if status in (201, 308):
                    with lock:
                        sent += len(data)
                        delivery.sent = before + sent
                        job.active = moved = now  # still moving: don't time it out
                        delivery.reconnecting = False
                    return
                if status == 410:
                    delivery.state = CANCELED
                    errors.append("Canceled by the receiver")
                    return
                if status in (400, 403, 404, 409, 413, 507):
                    try:
                        payload = json.loads(raw)
                    except ValueError:
                        payload = {}
                    errors.append(_remote_message(payload, "The receiver rejected the file."))
                    return
                failures += 1
                if failures == 1:  # often just a connection the receiver had closed
                    give_up = now + 5
                    continue
                if now >= max(give_up, moved + RECONNECT_FOR):
                    name = delivery.target.get("name", "the receiver")
                    errors.append(f"Lost connection to {name}.")
                    return
                delivery.reconnecting = True
                time.sleep(min(0.2 * 2**failures, 2.0))

        try:
            with (
                _Path(str(path)).open("rb") as fh,
                ThreadPoolExecutor(PIECES_AT_ONCE, "ot-piece") as pool,
            ):
                going: deque[Future[None]] = deque()
                for offset in range(0, size, _CHUNK):
                    data = fh.read(_CHUNK)
                    last = offset + len(data) == size
                    if len(data) < _CHUNK and not last:
                        errors.append("Couldn’t read the staged file.")
                    # The last one goes alone: its answer says the whole file is there.
                    while going and (last or len(going) >= PIECES_AT_ONCE):
                        going.popleft().result()
                    if errors:
                        break
                    hasher.update(data)
                    going.append(pool.submit(push, offset, data))
                for piece in going:
                    piece.result()
        except OSError:
            return False, "Couldn’t read the staged file.", ""
        finally:
            delivery.reconnecting = False
        if errors:
            return False, errors[0], ""
        return True, "", _claimed_digest(hasher)

    def receive_chunk(
        self,
        session_id: str,
        index: int,
        offset: int,
        data: bytes,
        total: int,
        *,
        secret: str,
        length: int | None = None,
    ) -> dict[str, Any]:
        """Store one chunk of an incoming file (app → app resume).

        ``length`` is the plaintext length ``Content-Range`` gives; with ot-file/1
        ``data`` is that range's records, each authenticated before it's staged.

        Chunks are staged in this device's chunk store; when the last byte
        arrives the file is published exactly like a one-shot upload.
        """
        from open_transfer.chunks import MAX_CHUNK_BYTES

        session = self._session_by_secret(session_id, secret or "")
        whole = filecrypt.sealed_size(length or 0) if session.enc_salt else length or 0
        if len(data) < whole:  # the link dropped mid-piece: not damaged, the sender sends it again
            raise MeshError(408, "incomplete_upload", "The piece was cut short.")
        with self._lock:
            if session.state in {DECLINED, EXPIRED, CANCELED}:
                raise MeshError(410, session.state, session.reason or "This transfer was stopped.")
            if not 0 <= index < len(session.files):
                raise MeshError(404, "not_found", "No such file in this transfer.")
            item = session.files[index]
            if item.state == DONE:  # our answer to its last piece got lost: say so again
                return {"received": item.size, "total": item.size, "done": True}
            if item.saving:
                raise MeshError(503, "saving", "Still saving this file.")  # asked again soon
            if session.state not in {ACCEPTED, RECEIVING}:
                raise MeshError(409, "not_accepted", "The receiver hasn’t accepted yet.")
            if item.state not in {"waiting", RECEIVING, FAILED}:
                raise MeshError(409, "not_accepted", "The receiver hasn’t accepted yet.")
            if total != item.size:
                raise MeshError(400, "size_mismatch", "The file size doesn’t match the offer.")
            if len(data) > MAX_CHUNK_BYTES:
                raise MeshError(413, "too_large", "Chunk is too big.")
            key = _incoming_chunk_key(session_id, index)
            cipher = self._receive_cipher(session, index) if session.enc_salt else None
            item.state = RECEIVING
            session.state = RECEIVING
            session.started = session.started or time.monotonic()
            session.active = time.monotonic()
        if cipher is not None:
            try:
                data = cipher.decrypt_range(offset, data)
            except filecrypt.DecryptError as exc:
                with self._lock:
                    item.state, item.error = FAILED, self._damaged(session)
                    self._maybe_finish(session)
                log.warning("Refused a piece of %s: it failed authentication", log_safe(item.name))
                raise MeshError(400, "bad_seal", item.error) from exc
        if length is not None and len(data) != length:
            raise MeshError(400, "bad_range", "Chunk size doesn’t match Content-Range.")
        store = self.storage if session.target == self.id else self.inbox(session.target)
        if offset < 0 or offset + len(data) > total:
            raise MeshError(400, "bad_range", "Chunk is outside the file.")
        try:
            info = store.chunks.status(key)
        except ValueError:
            info = None
        if info is None:
            try:
                store.chunks.touch(key, item.name, total, 0)
            except ValueError as exc:
                raise MeshError(400, "bad_request", "Invalid upload.") from exc
        try:
            received = store.chunks.append(key, offset, data)
        except (KeyError, ValueError) as exc:
            raise MeshError(400, "bad_range", "Chunk is outside the file.") from exc
        status: dict[str, Any] = dict(store.chunks.status(key) or {})
        part = store.chunks.path(key)
        with self._lock:  # hash as they come: a few travel together, so not always in order
            if offset == 0:
                item.hasher, item.hashed = hashlib.sha256(), 0
            if item.hasher is not None and offset == item.hashed:
                item.hasher.update(data)
                item.hashed += len(data)
            ahead = status.get("contiguous", 0) - item.hashed  # those that overtook this one
            if item.hasher is not None and ahead > 0 and part:
                with contextlib.suppress(OSError), part.open("rb") as fh:
                    fh.seek(item.hashed)
                    while ahead > 0 and (data := fh.read(min(CHUNK, ahead))):
                        item.hasher.update(data)
                        item.hashed += len(data)
                        ahead -= len(data)
        with self._lock:
            item.received = received
        if received < total:
            return {
                "received": received,
                "total": total,
                "done": False,
                "ranges": status.get("ranges", []),
            }
        # Last chunk: publish and mark done (same tail as receive_file).
        with self._lock:
            if item.saving:
                raise MeshError(503, "saving", "Still saving this file.")
            item.saving = True
        try:
            saved = store.finish_chunked(key, item.name, max_size=self.config.max_upload_size)
        except (StorageError, OSError, ValueError) as exc:
            with self._lock:
                item.state, item.saving = FAILED, False
                item.error = str(exc) if isinstance(exc, StorageError) else "Interrupted"
                self._maybe_finish(session)
            raise
        digest = (
            item.hasher.hexdigest()
            if item.hasher is not None and item.hashed == total
            else _file_digest(store.root / saved.name)
        )
        saved = self._place(store, session, item, saved)
        with self._lock:
            item.state, item.saved_name, item.received = DONE, saved.name, item.size
            item.sha256, item.hasher, item.saving = digest, None, False
            item.mac = filecrypt.verify_mac(cipher.key, digest) if cipher else ""
            self._maybe_finish(session)
        if session.target == self.id:
            self._emit("received", {"path": str(store.root / saved.name), "name": saved.name})
        return {"received": total, "total": total, "done": True, "file": saved.to_dict()}

    def incoming_chunk_status(self, session_id: str, index: int, secret: str) -> dict[str, Any]:
        """Bytes already staged for one incoming file (app → app resume)."""
        session = self._session_by_secret(session_id, secret or "")
        if not 0 <= index < len(session.files):
            raise MeshError(404, "not_found", "No such file in this transfer.")
        store = self.storage if session.target == self.id else self.inbox(session.target)
        info = store.chunks.status(_incoming_chunk_key(session_id, index))
        if info is None:
            return {"received": 0, "total": session.files[index].size, "ranges": []}
        return {
            "received": int(info.get("received", 0)),
            "total": int(info.get("total", session.files[index].size)),
            "ranges": info.get("ranges", []),
        }

    # ------------------------------------------------- one-time invite links
    #
    # The QR code already carries the pairing code (rotates every 10 min, dies
    # after one use). Invite links extend that idea to browsers: the owner
    # mints a single-use URL (``/?invite=…``) that lets exactly one visitor
    # in — even past the PIN — then expires. Handy for guests: no PIN to read
    # out loud, no lingering access after they leave. A guest isn't paired: their
    # files ask first, and they're signed out after GUEST_TTL or when removed.

    def create_invite(self, *, ttl: float = 600.0, single_use: bool = True) -> dict[str, Any]:
        import secrets as _secrets

        token = _secrets.token_urlsafe(18)
        now = time.monotonic()
        with self._lock:
            # Prune expired/used tokens so the dict can't grow forever.
            for key, inv in list(self._invites.items()):
                created = float(str(inv.get("created", 0)))
                if inv.get("used") or now - created > float(str(inv.get("ttl", 600))):
                    self._invites.pop(key, None)
            self._invites[token] = {
                "created": now,
                "ttl": ttl,
                "single_use": single_use,
                "used": False,
            }
        return {"token": token, "expires_in": int(ttl), "single_use": single_use}

    def redeem_invite(self, token: str) -> bool:
        if not token:
            return False
        with self._lock:
            inv = self._invites.get(token)
            if inv is None:
                return False
            if inv.get("used"):
                return False
            created = float(str(inv.get("created", 0)))
            ttl = float(str(inv.get("ttl", 600)))
            if time.monotonic() - created > ttl:
                self._invites.pop(token, None)
                return False
            if inv.get("single_use"):
                inv["used"] = True
            return True

    def cancel_invite(self, token: str) -> bool:
        """The link stops working. False if it was used or had already run out."""
        with self._lock:
            live = self.redeem_invite(token)
            self._invites.pop(token, None)
        return live

    def add_guest(self, visitor_id: str, name: str) -> None:
        with self._lock:
            self._guests[visitor_id] = {"name": name, "until": time.time() + GUEST_TTL}
            self._save_guests()

    def is_guest(self, visitor_id: str) -> bool:
        with self._lock:
            guest = self._guests.get(visitor_id)
            return guest is not None and guest["until"] > time.time()

    def guests(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {"id": key, "name": guest["name"], "until": round(guest["until"])}
                for key, guest in self._guests.items()
                if self.is_guest(key)
            ]

    def forget_guest(self, visitor_id: str) -> bool:
        """They signed out, or were let in another way (the PIN, or pairing)."""
        with self._lock:
            found = self.is_guest(visitor_id)
            if self._guests.pop(visitor_id, None):
                self._save_guests()
        return found

    def remove_guest(self, visitor_id: str) -> bool:
        """The owner ends a guest's visit: signed out, and what they were sending stops."""
        if not self.forget_guest(visitor_id):
            return False
        with self._lock:
            self._visitors.pop(visitor_id, None)
        for job in self._jobs_snapshot():
            if job.owner == visitor_id and not job.finished:
                self.cancel_job(job.id, visitor_id, quiet=True)
        self._bump()
        return True

    def _save_guests(self) -> None:
        now = time.time()
        self._guests = {k: g for k, g in self._guests.items() if g["until"] > now}
        try:
            write_private(self._guests_path, self._guests)
        except OSError:
            log.warning("Could not save guests to %s", self._guests_path)

    def invite_info(self) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            live = sum(
                1
                for inv in self._invites.values()
                if not inv.get("used")
                and now - float(str(inv.get("created", 0))) <= float(str(inv.get("ttl", 600)))
            )
        return {"active": live}

    def cancel_job(self, job_id: str, viewer_id: str, *, quiet: bool = False) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None or job.owner != viewer_id:
            if quiet:
                return
            raise MeshError(404, "not_found", "That transfer is no longer available.")
        job.canceled = True
        job.finished = job.finished or time.monotonic()
        for delivery in job.deliveries.values():
            self._cancel_delivery(delivery)

    def pause_job(self, job_id: str, viewer: Viewer, paused: bool) -> None:
        job = self.job_for(job_id, viewer)
        job.paused, job.active = paused, time.monotonic()

    def cancel_target(self, job_id: str, viewer: Viewer, target_id: str) -> None:
        job = self.job_for(job_id, viewer)
        delivery = job.deliveries.get(target_id)
        if delivery is None:
            raise MeshError(404, "not_found", "That device isn’t part of this transfer.")
        self._cancel_delivery(delivery)
        if all(d.view_state() in FINAL for d in job.deliveries.values()):
            job.finished = time.monotonic()

    def _cancel_delivery(self, delivery: Delivery) -> None:
        if delivery.view_state() in {DONE, DECLINED, EXPIRED, FAILED, CANCELED}:
            return
        delivery.canceled = True
        delivery.state = CANCELED
        if delivery.session is not None:
            with contextlib.suppress(MeshError):
                self.cancel_incoming(delivery.session.id, None, secret=delivery.session.secret)
        elif delivery.peer is not None and delivery.remote_id:
            peer, remote_id, secret = delivery.peer, delivery.remote_id, delivery.remote_secret

            def tell() -> None:
                with contextlib.suppress(OSError):
                    self._http(
                        peer, "DELETE", f"{P2P}/offers/{remote_id}", headers={"X-OT-Secret": secret}
                    )

            self._executor.submit(tell)

    def retry_job(
        self, job_id: str, viewer: Viewer, targets: list[str] | None = None, send_id: str = ""
    ) -> Job:
        """Re-offer a finished job's files to targets that didn't get them.

        Used for "Retry" after a decline / failure / expiry: creates a brand
        new job (fresh offers) reusing the old job's file list, so the
        receiver is asked again and can accept the second time. Only targets
        in a retryable state (declined/failed/expired/canceled) are retried;
        done/sending targets are left alone.
        """
        job = self.job_for(job_id, viewer)
        retryable = {DECLINED, EXPIRED, FAILED, CANCELED}
        wanted = set(targets) if targets is not None else set(job.deliveries)
        ids: list[str] = []
        for target_id, delivery in job.deliveries.items():
            if target_id not in wanted:
                continue
            if delivery.view_state() in retryable:
                ids.append(target_id)
        if not ids:
            raise MeshError(
                409, "nothing_to_retry", "There’s nothing to retry — nobody declined or failed."
            )
        files = [
            {"name": f["name"], "size": f["size"], "mime": f.get("mime", "")} for f in job.files
        ]
        return self.create_job(viewer, ids, files, retry=True, send_id=send_id)

    # ------------------------------------------------- direct (browser↔browser)
    #
    # Browsers can't listen for connections, but two browsers can talk directly
    # over WebRTC once they have swapped an offer and an answer. The apps carry
    # those few messages (to the right app, then to the page), then step aside.
    # Only the people already part of an accepted transfer can exchange them.

    def _post_mail(self, to: str, message: dict[str, Any]) -> None:
        now = time.monotonic()
        with self._lock:
            box = [m for m in self._mail.get(to, []) if now - m[0] < SIGNAL_TTL]
            box.append((now, message))
            self._mail[to] = box[-SIGNAL_MAX_QUEUED:]
            # Bound the number of mailboxes so fresh IDs can't grow memory forever.
            while len(self._mail) > MAX_VISITORS:
                oldest = min(
                    self._mail, key=lambda k: self._mail[k][0][0] if self._mail[k] else now
                )
                self._mail.pop(oldest, None)

    def take_signals(self, viewer: Viewer) -> list[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            box = self._mail.pop(viewer.id, [])
        return [m for at, m in box if now - at < SIGNAL_TTL]

    def signal(self, viewer: Viewer, body: dict[str, Any]) -> None:
        """A page sends a WebRTC message to the other end of one of its transfers."""
        kind = body.get("kind")
        sdp = body.get("sdp", "")
        if kind not in SIGNAL_KINDS or not isinstance(sdp, str) or len(sdp) > SIGNAL_MAX_BYTES:
            raise MeshError(400, "bad_signal", "Invalid connection message.")
        message: dict[str, Any] = {"kind": kind, "sdp": sdp}
        if body.get("job"):
            # Sender → receiver.
            job = self.job_for(str(body["job"]), viewer)
            target = str(body.get("target", ""))
            delivery = job.deliveries.get(target)
            if delivery is None or delivery.view_state() not in {ACCEPTED, "sending"}:
                raise MeshError(409, "not_accepted", "That device hasn’t accepted this transfer.")
            if delivery.session is not None:
                self._post_mail(target, {**message, "session": delivery.session.id})
            elif (to := delivery.peer) is not None:
                out = {**message, "dir": "to_receiver", "session": delivery.remote_id,
                       "secret": delivery.remote_secret}  # fmt: skip
                if delivery.encrypted:
                    key = self._delivery_signal_key(delivery, to, target, "to_receiver")
                    self._seal_signal(delivery, key, out, delivery.remote_id, job.id, target)
                self._send_signal(to, out)
            return
        # Receiver → sender.
        session = self._session_for(str(body.get("session", "")), viewer)
        if session.state not in {ACCEPTED, RECEIVING}:
            raise MeshError(409, "not_accepted", "This transfer isn’t active.")
        reply = {**message, "job": session.job, "target": session.target}
        if session.local:
            self._post_mail(str(session.origin.get("id", "")), reply)
            return
        with self._lock:
            peer = self._peers.get(session.sender_node)
        if peer is None:
            raise MeshError(404, "unreachable", "The sending device isn’t nearby anymore.")
        out = {**reply, "dir": "to_sender", "secret": session.secret}
        if session.enc_salt:
            key = self._signal_key(session, "to_sender")
            self._seal_signal(session, key, out, session.id, session.job, session.target)
        self._send_signal(peer, out)

    def _send_signal(self, peer: Peer, body: dict[str, Any]) -> None:
        try:
            status, data = self._http(peer, "POST", f"{P2P}/signal", body=body, timeout=5)
        except OSError as exc:
            raise MeshError(502, "unreachable", f"Couldn’t reach {peer.name}.") from exc
        if status != 200:
            raise MeshError(
                status, "signal_failed", _remote_message(data, "Connection message refused.")
            )

    def handle_signal(self, body: dict[str, Any]) -> None:
        """A WebRTC message from another app, for one of our pages."""
        kind = body.get("kind")
        sdp = body.get("sdp", "")
        if kind not in SIGNAL_KINDS or not isinstance(sdp, str) or len(sdp) > SIGNAL_MAX_BYTES:
            raise MeshError(400, "bad_signal", "Invalid connection message.")
        message = {"kind": kind, "sdp": sdp}
        secret = str(body.get("secret", ""))
        if body.get("dir") == "to_receiver":
            session = self._session_by_secret(str(body.get("session", "")), secret)
            if session.state not in {ACCEPTED, RECEIVING}:
                raise MeshError(409, "not_accepted", "This transfer isn’t active.")
            if session.enc_salt:
                fields = ["to_receiver", session.id, session.job, session.target]
                self._open_signal(session, self._signal_key(session, "to_receiver"), body, fields)
            self._post_mail(session.target, {**message, "session": session.id})
        elif body.get("dir") == "to_sender":
            with self._lock:
                job = self._jobs.get(str(body.get("job", "")))
            target = str(body.get("target", ""))
            delivery = job.deliveries.get(target) if job else None
            if (
                job is None
                or delivery is None
                or not delivery.remote_secret
                or not secrets.compare_digest(delivery.remote_secret, secret)
                or delivery.peer is None
            ):
                raise MeshError(404, "not_found", "Unknown transfer.")
            if delivery.view_state() not in {ACCEPTED, "sending"}:
                raise MeshError(409, "not_accepted", "This transfer isn’t active.")
            if delivery.encrypted:
                key = self._delivery_signal_key(delivery, delivery.peer, target, "to_sender")
                fields = ["to_sender", delivery.remote_id, job.id, target]
                self._open_signal(delivery, key, body, fields)
            self._post_mail(job.owner, {**message, "job": job.id, "target": target})
        else:
            raise MeshError(400, "bad_signal", "Invalid connection message.")

    # An encrypted transfer's messages carry a MAC under its key over the transfer,
    # the direction, a counter and the SDP: nobody else can change the DTLS
    # fingerprint or ICE candidates, move a message to another transfer or
    # receiver, or replay one. A plain (older app's) transfer has only its secret.

    def _hop(self, page: str) -> str:
        """A page's own hop to this app: this device's window, or a browser's HTTP(S)."""
        if page == self.id:
            return "local"
        visitor = self._visitors.get(page)
        return "transport" if visitor is not None and visitor.secure else "plain"

    def _delivery_security(self, job: Job, d: Delivery) -> str:
        hops = [self._hop(job.owner)]
        if d.peer is not None:
            hops.append(_app_hop(d.encrypted, d.enc_auth))
            if d.target.get("kind") == "browser":  # behind that app, as it says
                hops.append("transport" if d.target.get("secure") else "plain")
        else:
            hops.append(self._hop(str(d.target.get("id"))))
        return _over_dtls(_weakest(*hops)) if d.direct else _weakest(*hops)

    def _session_security(self, s: IncomingSession) -> str:
        origin = str(s.origin.get("id", ""))
        if s.local:
            hops = [self._hop(origin), self._hop(s.target)]
        else:
            hops = [_app_hop(bool(s.enc_salt), s.enc_auth), self._hop(s.target)]
            if origin != s.sender_node:  # a browser behind that app, as it says
                hops.append("transport" if s.origin.get("secure") else "plain")
        level = _weakest(*hops)
        return _over_dtls(level) if any(f.direct for f in s.files) else level

    def _signal_key(self, session: IncomingSession, direction: str) -> bytes:
        if not session.enc_base:
            raise MeshError(409, "not_accepted", "This transfer isn’t active.")
        return filecrypt.signal_key(
            session.enc_base, session.enc_salt, session.sender_node, self.id, session.target,
            direction,
        )  # fmt: skip

    def _delivery_signal_key(
        self, delivery: Delivery, peer: Peer, target: str, direction: str
    ) -> bytes:
        if not delivery.enc_base:
            raise MeshError(409, "not_accepted", "This transfer isn’t active.")
        return filecrypt.signal_key(
            delivery.enc_base, delivery.enc_salt, self.id, peer.id, target, direction
        )

    def _seal_signal(
        self,
        ends: IncomingSession | Delivery,
        key: bytes,
        body: dict[str, Any],
        session: str,
        job: str,
        target: str,
    ) -> None:
        with self._lock:
            ends.signals_out += 1
            n = ends.signals_out
        fields = [body["dir"], session, job, target, body["kind"], body["sdp"], n]
        body.update(n=n, mac=filecrypt.signal_mac(key, fields))

    def _open_signal(
        self, ends: IncomingSession | Delivery, key: bytes, body: dict[str, Any], fields: list[Any]
    ) -> None:
        n, mac = body.get("n"), body.get("mac")
        if type(n) is not int or not isinstance(mac, str):
            raise MeshError(403, "bad_signal", "Connection message not from the other device.")
        expected = filecrypt.signal_mac(key, [*fields, body["kind"], body["sdp"], n])
        if not secrets.compare_digest(expected, mac):
            raise MeshError(403, "bad_signal", "Connection message not from the other device.")
        with self._lock:
            if n <= ends.signals_in:
                raise MeshError(403, "replayed_signal", "That connection message was used already.")
            ends.signals_in = n

    def set_direct(
        self, job_id: str, viewer: Viewer, target_id: str, state: str, sent: int = 0
    ) -> None:
        """The sender's page reports how sending straight to ``target_id`` is going."""
        job = self.job_for(job_id, viewer)
        delivery = job.deliveries.get(target_id)
        if delivery is None:
            raise MeshError(404, "not_found", "That device isn’t part of this transfer.")
        if state == "trying":
            if delivery.view_state() not in {ACCEPTED, "sending"}:
                raise MeshError(409, "not_accepted", "That device hasn’t accepted this transfer.")
            delivery.direct = True
        elif state == "failed":
            delivery.direct = False  # the files go the usual way instead
        elif state == "progress":
            delivery.sent = max(delivery.sent, int(sent))
            job.active = time.monotonic()
        elif state == "done":
            delivery.sent = sum(int(f["size"]) for f in job.files)
            delivery.files_done = set(range(len(job.files)))
            if delivery.session is None:
                delivery.state = DONE
        else:
            raise MeshError(400, "bad_request", "Unknown state.")
        if all(d.view_state() in FINAL for d in job.deliveries.values()):
            job.finished = time.monotonic()

    def direct_received(
        self, session_id: str, viewer: Viewer, index: int, received: int, done: bool
    ) -> None:
        """The receiving page reports a file arriving straight from the sender's browser."""
        session = self._session_for(session_id, viewer)
        with self._lock:
            if session.state not in {ACCEPTED, RECEIVING}:
                raise MeshError(410, session.state, session.reason or "This transfer was stopped.")
            if not 0 <= index < len(session.files):
                raise MeshError(404, "not_found", "No such file in this transfer.")
            item = session.files[index]
            if item.state == DONE:
                return
            item.received = max(0, min(item.size, int(received)))
            session.state, session.active = RECEIVING, time.monotonic()
            if done:
                item.state, item.received, item.direct = DONE, item.size, True
                item.saved_name = item.name
                self._maybe_finish(session)

    # -------------------------------------------------------- housekeeping

    def check_network(self) -> None:
        """On Windows, notice a Wi-Fi set to Public: others can't reach this PC then."""
        found = network.public_networks()
        blocks = network.block_rules(sys.executable) if network.can_allow_firewall() else []
        with self._lock:
            if (found, blocks) == (self.public_networks, self.blocking_rules):
                return
            self.public_networks, self.blocking_rules = found, blocks
        if blocks:
            log.warning("Windows Firewall rules block this app: %s", ", ".join(blocks))
        if found:
            log.warning(
                "Windows treats %s as a Public network: other devices can't reach this PC",
                ", ".join(found),
            )
        self._bump()

    def _run_housekeeping(self) -> None:
        try:
            self._housekeeping()
        except RuntimeError:  # a round that raced stop() hit the shut-down executor
            if not self._stop.is_set():
                raise

    def _expire_sessions(self, now: float) -> None:
        """End incoming transfers nobody answered, or whose sender stopped."""
        with self._lock:
            for session in self._incoming.values():
                sender = session.origin.get("name") or "The sender"
                if session.state == PENDING and now - session.created > OFFER_TTL:
                    session.state, session.reason, session.finished = EXPIRED, "No answer", now
                elif (
                    session.state == ACCEPTED
                    and now - session.created > OFFER_TTL * 2
                    and not self._uploading_here(session, now)
                ):
                    # Accepted but nothing came (its window closed, say): don't leak it.
                    session.state, session.finished = EXPIRED, now
                    session.reason = f"{sender} didn’t start sending."
                elif (
                    session.state == RECEIVING
                    and now - max(session.created, session.active) > RECEIVE_IDLE
                ):  # measured from the last byte: a long transfer that keeps moving is fine
                    session.state, session.reason, session.finished = (
                        FAILED,
                        f"{sender} stopped sending.",
                        now,
                    )
        # Our own sends: the page (window) does the uploading, so when it's closed
        # mid-way nothing else would ever end them. Same limits as the receiver's.
        for job in self._jobs_snapshot():
            idle = now - max(job.created, job.active)
            for d in job.deliveries.values():
                if d.session is not None or d.view_state() not in {ACCEPTED, "sending"}:
                    continue
                if d.sent == 0 and idle > OFFER_TTL * 2 and not job.paused:
                    reason = "Nothing was sent: the window sending it closed. Choose the files again to send them."
                elif job.paused and idle > RECEIVE_IDLE:
                    reason = "Paused for over 10 minutes, so it stopped. Retry to send it."
                elif d.sent and idle > RECEIVE_IDLE:
                    reason = "Stopped partway: the window sending it closed. Choose the files again to send them."
                else:
                    continue
                d.reason = reason  # first: what's sending it reads it
                self._cancel_delivery(d)  # tells the receiver
                d.canceled, d.state, d.reason = False, FAILED, reason  # failed, not canceled by you
            if not job.finished and all(d.view_state() in FINAL for d in job.deliveries.values()):
                job.finished = now
        # Finished a while ago: out of the lists, and the pieces they staged go too.
        with self._lock:
            sessions = [
                s for s in self._incoming.values()
                if s.state in FINAL and now - s.finished > FINISHED_KEEP
            ]  # fmt: skip
            for s in sessions:
                del self._incoming[s.id]
            jobs = {
                k for k, j in self._jobs.items() if j.finished and now - j.finished > FINISHED_KEEP
            }
            for k in jobs:
                del self._jobs[k]
            relayed = [u for u, m in self._relay_meta.items() if m.get("job_id") in jobs]
            for u in relayed:
                del self._relay_meta[u]
            stores = {
                s.id: self.storage if s.target == self.id else self._inboxes.get(s.target)
                for s in sessions
            }
        for s in sessions:
            store = stores[s.id]
            for i in range(len(s.files) if store else 0):
                store.chunks.discard(_incoming_chunk_key(s.id, i))  # type: ignore[union-attr]
        for u in relayed:
            self._relay_chunks.discard(u)

    def _housekeeping(self) -> None:
        last_hello = 0.0
        last_network = -1e9
        last_lan = time.monotonic()  # the first look waits a little: multicast goes first
        last_sweep = -1e9
        manual_known: dict[str, float] = {}
        while not self._stop.wait(2.0):
            now = time.monotonic()
            self._expire_sessions(now)
            self._offers_over()
            if now - last_sweep >= 3600:  # staged pieces a crash left behind
                last_sweep = now
                self.storage.chunks.cleanup()
                self._relay_chunks.cleanup()
            with self._lock:
                for key in [
                    k for k, p in self._peers.items()
                    if now - p.last_seen > PEER_FORGET and not self.trust.get(k) and not p.manual
                ]:  # fmt: skip
                    del self._peers[key]
                gone = [k for k, v in self._visitors.items() if now - v.last_seen > VISITOR_FORGET]
                for key in gone:
                    del self._visitors[key]
                    self._inboxes.pop(key, None)
                went_offline = any(
                    not v.online and now - v.last_seen < VISITOR_STALE + 2.5
                    for v in self._visitors.values()
                )
                peers = [p for p in self._peers.values() if p.online or p.manual]
            if went_offline:
                self._bump()
            for job in self._jobs_snapshot():
                if not job.finished and all(
                    d.view_state() in FINAL for d in job.deliveries.values()
                ):
                    job.finished = now
                for d in job.deliveries.values():  # over: its session key goes
                    if d.enc_base and d.view_state() in FINAL:
                        d.enc_base = b""
            with self._lock:
                for session in self._incoming.values():
                    if session.enc_base and session.state in FINAL:
                        session.enc_base = b""
            self._record_finished()
            if now - last_network >= NETWORK_CHECK_EVERY:
                last_network = now
                self._executor.submit(self.check_network)
            if now - last_lan >= LAN_CHECK_EVERY:
                last_lan = now
                self._executor.submit(self.check_lan)
            if now - last_hello >= HELLO_EVERY:
                last_hello = now
                for peer in peers:
                    self._say_hello(peer)
                for address in self.config.peers:
                    if now - manual_known.get(address, -1e9) >= HELLO_EVERY * 2:
                        manual_known[address] = now
                        self._executor.submit(self._connect_quietly, address)
            try:
                self.sync.tick()
            except Exception:
                log.warning("Clipboard sync housekeeping failed", exc_info=True)

    def _connect_quietly(self, address: str) -> None:
        with contextlib.suppress(MeshError, ValueError):
            self.connect(address)

    def _jobs_snapshot(self) -> list[Job]:
        with self._lock:
            return list(self._jobs.values())

    # -------------------------------------------------------------- history

    def _record_finished(self) -> None:
        """Write this device's own finished transfers to its history (once each)."""
        with self._lock:
            jobs = [
                j
                for j in self._jobs.values()
                if j.owner == self.id and j.finished and not j.recorded
            ]
            sessions = [
                s
                for s in self._incoming.values()
                if s.target == self.id and s.state in FINAL and not s.recorded
            ]
            for job in jobs:
                job.recorded = True
            for session in sessions:
                session.recorded = True
        for job in jobs:
            self.history.add(self._job_entry(job))
        for session in sessions:
            self.history.add(self._session_entry(session))

    def _job_entry(self, job: Job) -> dict[str, Any]:
        total = sum(int(f["size"]) for f in job.files)
        devices = [
            {
                "id": target_id,
                "name": str(d.target.get("name", "")),
                "status": d.view_state(),
                **({"reason": d.reason} if d.reason else {}),
            }
            for target_id, d in job.deliveries.items()
        ]
        states = {d["status"] for d in devices}
        status = states.pop() if len(states) == 1 else "partial" if DONE in states else FAILED
        took = job.finished - job.started if job.started else 0
        return {
            "kind": "transfer",
            "direction": "sent",
            "title": _title(job.files),
            "files": len(job.files),
            **_names(job.files),
            "size": total,
            "status": status,
            "devices": devices,
            "speed": round(total / took) if took > 0 and status in {DONE, "partial"} else 0,
            "ref": job.id,
        }

    def _session_entry(self, session: IncomingSession) -> dict[str, Any]:
        took = session.finished - session.started if session.started else 0
        files: list[dict[str, Any]] = [
            {"name": f.saved_name or f.name, "size": f.size} for f in session.files
        ]
        return {
            "kind": "transfer",
            "direction": "received",
            "title": _title(files),
            "files": len(files),
            **_names(files),
            "size": session.total,
            "status": session.state,
            "devices": [
                {
                    "id": str(session.origin.get("id", "")),
                    "name": str(session.origin.get("name", "")),
                    "status": session.state,
                    **({"reason": session.reason} if session.reason else {}),
                }
            ],
            "speed": round(session.total / took) if took > 0 and session.state == DONE else 0,
            "ref": session.id,
            **(
                {"image": files[0]["name"]}
                if len(files) == 1 and file_kind(str(files[0]["name"])) == "image"
                else {}
            ),
        }

    # ---------------------------------------------------------------- views

    def devices_for(self, viewer: Viewer) -> list[dict[str, Any]]:
        """Everything ``viewer`` could send to, nearest first."""
        paired = self.trust.ids()
        out: list[dict[str, Any]] = []
        with self._lock:
            if not viewer.is_owner:
                ident = self.identity
                entry = _device(
                    ident.id, ident.name, ident.form, ident.platform, "app", online=True
                )
                entry["host"] = True
                entry["paired"] = viewer.trusted
                out.append(entry)
            for v in self._visitors.values():
                if v.online and v.id != viewer.id:
                    entry = _device(v.id, v.name, v.form, v.platform, "browser", online=True)
                    entry["via_name"] = self.identity.name
                    if viewer.is_owner:
                        entry["address"] = v.address
                        entry["paired"] = v.trusted
                    out.append(entry)
            for p in sorted(self._peers.values(), key=lambda p: (not p.online, p.name.lower())):
                if not p.online and p.id not in paired and not p.manual:
                    continue
                entry = _device(p.id, p.name, p.form, p.platform, "app", online=p.online)
                entry["paired"] = p.id in paired
                if p.online and p.rtt >= 0:
                    entry["rtt"] = round(p.rtt)
                if p.slow_since and time.monotonic() - p.slow_since >= SLOW_AFTER:
                    entry["slow"] = True
                entry["reachable"] = p.reachable is not False
                if p.accepts == "paired":
                    entry["accepts"] = "paired"
                if viewer.is_owner:
                    entry["address"] = p.address
                out.append(entry)
                if p.online:
                    for w in p.visitors:
                        if w["id"] == viewer.id:
                            continue
                        web = _device(
                            w["id"], w["name"], w["form"], w["platform"], "browser", online=True
                        )
                        web["via_name"] = p.name
                        out.append(web)
            if viewer.is_owner:
                known = {d["id"] for d in out}
                # Old pairings of one device (it was reinstalled) show once: the newest.
                names = {d["name"].casefold() for d in out if d["kind"] == "app"}
                for trusted in sorted(self.trust.all(), key=lambda t: -t.paired_at):
                    if trusted.id in known or trusted.name.casefold() in names:
                        continue
                    names.add(trusted.name.casefold())
                    entry = _device(
                        trusted.id,
                        trusted.name,
                        trusted.form or "computer",
                        trusted.platform or "unknown",
                        "app",
                        online=False,
                    )
                    entry["paired"] = True
                    out.append(entry)
        return out

    def _uploading_here(self, s: IncomingSession, now: float) -> bool:
        """Our own owner or visitor is still uploading it: its pieces wait in the app
        until the last one is in, so the session sees no bytes until then. If that
        upload goes quiet, the sending job's own check ends both ends."""
        job = self._jobs.get(s.job) if s.local else None
        return (
            job is not None
            and not job.canceled
            and now - max(job.created, job.active) < RECEIVE_IDLE
        )

    def _staged(self, s: IncomingSession) -> dict[int, int]:
        """Bytes of each file our own owner or visitor has uploaded so far.

        Their big files wait here in pieces and are written to the session only when
        the last piece is in: without this a 35 GB file read "Waiting…" for hours.
        """
        if not (s.local and s.job):
            return {}
        with self._lock:
            uploads = [(uid, m) for uid, m in self._relay_meta.items() if m.get("job_id") == s.job]
        staged: dict[int, int] = {}
        for uid, meta in uploads:
            info = self._relay_chunks.status(uid)
            if info:
                staged[int(str(meta["index"]))] = info["received"]
        return staged

    def _received(self, s: IncomingSession) -> list[int]:
        """Bytes of each file that reached this app, staged pieces included."""
        staged = self._staged(s)
        return [max(f.received, staged.get(i, 0)) for i, f in enumerate(s.files)]

    def _incoming_view(self, s: IncomingSession) -> dict[str, Any]:
        got = self._received(s)
        return {
            "id": s.id,
            "from": {k: s.origin.get(k) for k in ("id", "name", "form", "platform", "via_name")},
            "paired": s.paired,
            "encrypted": None if s.local else bool(s.enc_salt),
            # Keyed by pairing (False: a one-off key, so a listener can't read it, but the
            # sender wasn't verified).
            "authenticated": s.enc_auth,
            "security": self._session_security(s),
            "state": s.state,
            "reason": s.reason,
            "retry": s.retry,
            "fast": s.fast,
            "total": s.total,
            "received": sum(got),
            "files": [
                {
                    "name": f.name,
                    "size": f.size,
                    "mime": f.mime,
                    "kind": file_kind(f.name),
                    "state": f.state,
                    "received": got[i],
                    "saved_name": f.saved_name,
                    "direct": f.direct,
                    "duplicate": f.duplicate,
                    "skipped": f.skipped,
                    "sha256": f.sha256,
                    "verified": f.verified,
                    "error": f.error,
                }
                for i, f in enumerate(s.files)
            ],
            "expires_in": max(0, round(OFFER_TTL - (time.monotonic() - s.created)))
            if s.state == PENDING
            else None,
        }

    def _job_view(self, job: Job) -> dict[str, Any]:
        total = sum(int(f["size"]) for f in job.files)
        targets = []
        for target_id, d in job.deliveries.items():
            sent = d.sent
            if d.session is not None:
                sent = max(sent, sum(self._received(d.session)))
            targets.append(
                {
                    **d.target,
                    "id": target_id,
                    "state": d.view_state(),
                    "reason": d.reason or (d.session.reason if d.session else ""),
                    "sent": min(sent, total),
                    "direct": d.direct,
                    "reconnecting": d.reconnecting,
                    "encrypted": d.encrypted if d.peer is not None else None,
                    "authenticated": d.enc_auth,
                    "security": self._delivery_security(job, d),
                    **({"code": d.code} if d.code else {}),
                    "path": _path(d),
                    "verified": d.session is None and len(d.verified | d.skip) == len(job.files),
                }
            )
        return {
            "id": job.id,
            "files": job.files,
            "total": total,
            "targets": targets,
            "canceled": job.canceled,
            "finished": bool(job.finished),
        }

    def state_for(self, viewer: Viewer) -> dict[str, Any]:
        with self._lock:
            incoming = [
                self._incoming_view(s)
                for s in sorted(self._incoming.values(), key=lambda s: s.created)
                if s.target == viewer.id
            ]
            outgoing = [
                self._job_view(j)
                for j in sorted(self._jobs.values(), key=lambda j: j.created)
                if j.owner == viewer.id
            ]
        ident = self.identity
        state: dict[str, Any] = {
            "me": {
                "id": viewer.id,
                "name": viewer.name,
                "form": viewer.form,
                "platform": viewer.platform,
                "kind": viewer.kind,
                "paired": viewer.trusted,
            },
            "host": {
                "id": ident.id,
                "name": ident.name,
                "form": ident.form,
                "platform": ident.platform,
            },
            "devices": self.devices_for(viewer),
            "incoming": incoming,
            "outgoing": outgoing,
            "discovery": bool(self.discovery and self.discovery.working),
            "signals": len(self._mail.get(viewer.id, [])),
        }
        if viewer.is_owner:
            state["pairing"] = {
                "code": self.pair_code,
                "expires_in": self.pair_code_expires_in(),
                "open": self.pairing_open,
            }
            here = [p for p in self._peers.values() if p.online]
            state["network"] = {
                "public": list(self.public_networks),
                # Told by the devices themselves: they hear us but can't connect to us.
                "unreachable_by": sorted(p.name for p in here if p.reaches_us is False),
                "reachable_by": sum(1 for p in here if p.reaches_us is True),
                "can_allow": network.can_allow_firewall(),
                "blocking_rules": list(self.blocking_rules),
            }
            state["history"] = {"latest": self.history.latest()}
            state["clipboard"] = {
                "latest": self._clip_latest,
                "sharing": len(self.clipboard.settings()["allowed"]),
            }
            state["settings"] = {
                "auto_accept": self.config.auto_accept,
                "paired_only": self.config.paired_only,
                "encrypted_only": bool(self.config.encrypted_only),
            }
            if self.https:
                state["https"] = dict(self.https)
            state["keys"] = {
                "store": self.trust.vault.store,
                "protected": self.trust.vault.protected,  # False: a plain file, say so
                "locked": self.trust.locked_names(),
                "unpaired_by": sorted(
                    n for i, n in self._unpaired_by.items() if self.trust.get(i) is None
                ),
            }
        elif self.has_inbox(viewer.id):
            store = self.inbox(viewer.id)
            state["inbox"] = [f.to_dict() for f in store.files()]
        else:
            state["inbox"] = []
        return state


# =================================================================== helpers


class _Hashing:
    """Wraps a stream and hashes what's read through it."""

    def __init__(self, stream: Readable, hasher: Any) -> None:
        self._stream = stream
        self._hasher = hasher

    def read(self, size: int = -1) -> bytes:
        data = self._stream.read(size)
        self._hasher.update(data)
        return data


def _claimed_digest(hasher: Any) -> str:
    """The checksum a sender reports for what it sent."""
    return str(hasher.hexdigest())


def _file_digest(path: Any) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1024 * 1024):
            hasher.update(chunk)
    return hasher.hexdigest()


def _all_skipped(data: dict[str, Any]) -> bool:
    files = data.get("files") or []
    return bool(files) and all(isinstance(f, dict) and f.get("skipped") for f in files)


def _title(files: list[dict[str, Any]]) -> str:
    return str(files[0].get("name", "file")) if len(files) == 1 else f"{len(files)} files"


def _names(files: list[dict[str, Any]]) -> dict[str, list[str]]:
    """What a "3 files" entry held, so History can show it and find it (the first 100)."""
    return {"names": [str(f.get("name", "file")) for f in files[:100]]} if len(files) > 1 else {}


# How well a transfer is protected: the weakest hop it crossed (docs/encryption.md, "Coverage").
SECURITY = ("plain", "unverified", "transport", "verified", "local")  # weakest first


def _weakest(*levels: str) -> str:
    return min(levels, key=SECURITY.index)


def _app_hop(encrypted: bool, authenticated: bool) -> str:
    return "verified" if authenticated else "unverified" if encrypted else "plain"


def _over_dtls(signalled: str) -> str:
    """A WebRTC transfer is always DTLS; how well its fingerprints were carried decides
    whether that's verified as far as the hops go, or only encrypted."""
    return "transport" if SECURITY.index(signalled) >= SECURITY.index("transport") else "unverified"


def _path(delivery: Delivery) -> str:
    """How a delivery travels: "direct" (browser to browser), "local" (on this
    app), "via" (to a browser through its app) or "app" (app to app)."""
    if delivery.direct:
        return "direct"
    if delivery.session is not None:
        return "local"
    return "via" if delivery.target.get("kind") == "browser" else "app"


def _clean_clip(data: dict[str, Any]) -> tuple[str, str, bytes, str]:
    """(kind, text, image bytes, mime) of a clipboard item, or a MeshError."""
    kind = data.get("kind")
    if kind == "text":
        text = data.get("text")
        if not isinstance(text, str) or not text:
            raise MeshError(400, "bad_request", "Nothing to share.")
        if len(text.encode()) > CLIP_MAX_TEXT:
            raise MeshError(413, "too_large", "That text is too long to share (1 MB max).")
        return "text", text, b"", ""
    if kind == "image":
        mime = data.get("mime")
        if mime not in CLIP_IMAGE_MIME:
            raise MeshError(
                400, "bad_request", "Only PNG, JPEG, GIF and WebP images can be shared."
            )
        encoded = data.get("data")
        if not isinstance(encoded, str) or len(encoded) > CLIP_MAX_IMAGE * 4 // 3 + 8:
            raise MeshError(413, "too_large", "That image is too big to share (10 MB max).")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise MeshError(400, "bad_request", "That image couldn’t be read.") from None
        if not raw or len(raw) > CLIP_MAX_IMAGE:
            raise MeshError(413, "too_large", "That image is too big to share (10 MB max).")
        return "image", "", raw, str(mime)
    raise MeshError(400, "bad_request", "Share text or an image.")


class _Watched:
    """Wraps a request body: counts bytes and stops when the transfer is canceled."""

    def __init__(
        self, stream: Readable, on_bytes: Callable[[int], None], stop: Callable[[], bool]
    ) -> None:
        self._stream = stream
        self._on_bytes = on_bytes
        self._stop = stop

    def read(self, size: int = -1) -> bytes:
        if self._stop():
            raise ConnectionAbortedError("transfer canceled")
        data = self._stream.read(size)
        self._on_bytes(len(data))
        return data


_EOF = object()


class _QueueReader:
    """A file-like object fed chunk by chunk from the fan-out loop."""

    def __init__(self, on_bytes: Callable[[int], None]) -> None:
        self.queue: queue.Queue[object] = queue.Queue(maxsize=16)
        self._buffer = b""
        self._done = False
        self.aborted = False
        self._on_bytes = on_bytes

    def read(self, size: int = -1) -> bytes:
        while not self._buffer and not self._done:
            if self.aborted:
                raise ConnectionAbortedError("transfer aborted")
            try:
                item = self.queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if item is _EOF:
                self._done = True
            elif isinstance(item, bytes):
                self._buffer = item
        if self.aborted:
            raise ConnectionAbortedError("transfer aborted")
        if size is None or size < 0:
            data, self._buffer = self._buffer, b""
        else:
            data, self._buffer = self._buffer[:size], self._buffer[size:]
        self._on_bytes(len(data))
        return data


class _Sink:
    """Delivers one file to one receiver on its own thread."""

    def __init__(
        self, mesh: Mesh, job: Job, target_id: str, delivery: Delivery, index: int, size: int
    ) -> None:
        self.mesh = mesh
        self.job = job
        self.target_id = target_id
        self.delivery = delivery
        self.index = index
        self.size = size
        self.reader = _QueueReader(self._count)
        self.ok = False
        self.error = ""
        self.lost = False  # the link to another app failed: it may have the file all the same
        self._finished = threading.Event()
        self._thread = threading.Thread(target=self._run, name="ot-send", daemon=True)

    @property
    def alive(self) -> bool:
        return not self._finished.is_set() and not self.delivery.canceled

    def _count(self, n: int) -> None:
        with self.mesh._lock:  # a few files of one send go out at the same time
            self.delivery.sent += n
        self.job.active = time.monotonic()

    def start(self) -> None:
        if self.delivery.session is None and self.delivery.state == ACCEPTED:
            self.delivery.state = "sending"  # (another file of this send may have just failed)
        self._thread.start()

    def feed(self, chunk: bytes) -> None:
        deadline = time.monotonic() + STALL_TIMEOUT
        while self.alive:
            try:
                self.reader.queue.put(chunk, timeout=0.5)
                return
            except queue.Full:
                if time.monotonic() > deadline:
                    self.error = f"{self.delivery.target['name']} stopped responding."
                    self.reader.aborted = True
                    return

    def finish(self) -> None:
        while self.alive:
            try:
                self.reader.queue.put(_EOF, timeout=0.5)
                return
            except queue.Full:
                continue

    def abort(self, reason: str) -> None:
        self.error = self.error or reason
        self.reader.aborted = True

    def join(self, timeout: float) -> None:
        self._thread.join(timeout)

    def _run(self) -> None:
        try:
            if self.delivery.session is not None:
                self.mesh.receive_file(
                    self.delivery.session.id, self.index, self.reader, self.size,
                    session=self.delivery.session,
                )  # fmt: skip
            else:
                self._put_remote()
            self.ok = True
        except Exception as exc:
            self.lost = self.delivery.session is None and isinstance(exc, OSError)
            self.error = self.error or _describe_error(exc, self.delivery)
            log.debug("delivery to %s failed", self.target_id, exc_info=True)
        finally:
            self._finished.set()

    def _put_remote(self) -> None:
        peer = self.delivery.peer
        assert peer is not None  # noqa: S101
        body: Any = self.reader
        length = self.size
        if self.delivery.encrypted:  # sealed for this receiver alone, record by record
            body = filecrypt.Encrypting(
                self.reader, self.mesh._send_cipher(self.delivery, self.index, self.size)
            )
            length = filecrypt.sealed_size(self.size)
        status, raw = self.delivery.link.request(
            peer,
            "PUT",
            f"{P2P}/offers/{self.delivery.remote_id}/files/{self.index}",
            body,
            {
                "Content-Type": "application/octet-stream",
                "Content-Length": str(length),
                "X-OT-Secret": self.delivery.remote_secret,
            },
        )
        if status != 201:
            try:
                data = json.loads(raw)
            except ValueError:
                data = {}
            if status == 410:
                self.delivery.state = CANCELED
            raise MeshError(
                status, "remote", _remote_message(data, "The receiver rejected the file.")
            )


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _incoming_chunk_key(session_id: str, index: int) -> str:
    """Chunk-store id for one incoming file (the store only takes ``[A-Za-z0-9_-]``)."""
    return f"{session_id}-{index}"


def _unreachable(host: str, port: int, exc: OSError) -> str:
    """Tell Open Transfer not running apart from a network that keeps devices apart."""
    if isinstance(exc, ConnectionRefusedError):
        return f"{host} answered, but Open Transfer isn’t open on port {port} there."
    why = (
        f"Nothing answered at {host}:{port}. If Open Transfer is open there, something keeps "
        "the devices apart: its firewall, or a hotspot or guest Wi-Fi with client isolation "
        "(try the device sharing the hotspot, or another network)."
    )
    if sys.platform == "darwin":
        why += " On this Mac, check System Settings → Privacy & Security → Local Network."
    return why


def _describe_error(exc: Exception, delivery: Delivery) -> str:
    if isinstance(exc, (StorageError, MeshError)):
        return str(exc)
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return f"Lost connection to {delivery.target.get('name', 'the receiver')}."
    return "Transfer failed."


def _target(device_id: str, name: str, form: str, platform: str, kind: str) -> dict[str, Any]:
    return {"id": device_id, "name": name, "form": form, "platform": platform, "kind": kind}


def _device(
    device_id: str, name: str, form: str, platform: str, kind: str, *, online: bool
) -> dict[str, Any]:
    return {
        "id": device_id,
        "name": name,
        "form": form,
        "platform": platform,
        "kind": kind,
        "online": online,
        "paired": False,
    }


def _clean_visitors(items: list[Any]) -> list[dict[str, Any]]:
    out = []
    for item in items[:64]:
        if (
            isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item["id"].startswith("w-")
            and valid_id(item["id"])
        ):
            out.append(
                {
                    "id": item["id"],
                    "name": clean_name(item.get("name"), "Browser"),
                    "form": clean_form(item.get("form")),
                    "platform": clean_platform(item.get("platform")),
                    "secure": item.get("secure") is True,  # its own hop, as its app says
                }
            )
    return out


def _clean_files(files: Any) -> list[IncomingFile]:
    if not isinstance(files, list) or not files:
        raise MeshError(400, "no_files", "Choose at least one file.")
    if len(files) > MAX_FILES:
        raise MeshError(400, "too_many_files", f"Send {MAX_FILES} files or fewer at a time.")
    clean = []
    for item in files:
        if not isinstance(item, dict):
            raise MeshError(400, "bad_request", "Invalid file list.")
        size = item.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise MeshError(400, "bad_request", "Invalid file size.")
        try:
            name = safe_filename(str(item.get("name", "")))
        except StorageError as exc:
            raise MeshError(400, "invalid_name", str(exc)) from exc
        raw_mime = str(item.get("mime") or "application/octet-stream")[:100]
        mime = _clean_mime(raw_mime)
        # Text snippets ride the same pipeline as files (sender turns typed
        # text into a .txt file); flag them so receivers can preview + copy.
        kind = "text" if (mime == "text/plain" and name.lower().endswith(".txt")) else ""
        clean.append(IncomingFile(name=name, size=size, mime=mime))
        if kind:
            clean[-1].error = ""
    return clean


def _clean_mime(value: str) -> str:
    """Validate a client-supplied MIME type; fall back to octet-stream."""
    import re as _re

    if _re.fullmatch(
        r"[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*", value.strip().lower()
    ):
        return value.strip().lower()[:100]
    return "application/octet-stream"


def _move_proof(key: bytes, nonce: str, prover: str, verifier: str, to: str) -> str:
    """A paired device's answer to "are you at ``to``?" (needs the pair's key)."""
    message = f"open-transfer-move/1|{nonce}|{prover}|{verifier}|{to}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _parse_address(address: str) -> tuple[str, int]:
    """``"192.168.1.20:5000"``, ``"http://laptop.local:5001/"`` or a bare host (port 5000)."""
    text = str(address).strip()
    for prefix in ("http://", "https://"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :]
    text = text.split("/", 1)[0].strip()
    host, port_text = "", ""
    if text.startswith("["):
        # IPv6 literal: [::1] or [::1]:5000
        end = text.find("]")
        if end == -1:
            raise MeshError(400, "bad_address", "Enter an address like 192.168.1.20:5000.")
        host = text[1:end]
        rest = text[end + 1 :]
        if rest.startswith(":"):
            port_text = rest[1:]
        elif rest:
            raise MeshError(400, "bad_address", "Enter an address like 192.168.1.20:5000.")
    else:
        if text.count(":") > 1:
            # Bare IPv6 literal without port (e.g. ::1): accept only if it
            # really is an IP literal, so "a:1:2" is still rejected.
            import ipaddress as _ip

            try:
                _ip.ip_address(text)
            except ValueError:
                raise MeshError(
                    400, "bad_address", "Enter an address like 192.168.1.20:5000."
                ) from None
            host, port_text = text, ""
        else:
            host, _, port_text = text.partition(":")
    try:
        port = int(port_text) if port_text else 5000
    except ValueError:
        port = 0
    if not host or not 1 <= port <= 65535 or re.search(r"[\x00-\x20\x7f@\[\]]", host):
        raise MeshError(400, "bad_address", "Enter an address like 192.168.1.20:5000.")
    return host, port


def _remote_error(status: int, data: dict[str, Any], fallback: str) -> MeshError:
    """The other device's error, as ours (its code if it gave one)."""
    error = data.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    return MeshError(
        status if 400 <= status < 500 else 502,
        str(code)[:40] if isinstance(code, str) else "pair_failed",
        _remote_message(data, fallback),
    )


def _cant_encrypt(name: str) -> str:
    return (
        f"Not sent: {name} can’t encrypt (an older version?) and this device sends only "
        f"encrypted transfers. Update Open Transfer on {name}, or turn off "
        "“Encrypted transfers only”."
    )


def _remote_message(data: dict[str, Any], fallback: str) -> str:
    error = data.get("error")
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return str(error["message"])[:200]
    return fallback


def visitor_identity(
    visitor_id: str | None, name: object, form: object, platform: object
) -> tuple[str, str, str, str]:
    """Normalise what a browser says about itself."""
    vid = str(visitor_id) if valid_id(visitor_id) else ""
    if not vid.startswith("w-"):
        vid = new_visitor_id()
    return vid, clean_name(name, "Browser"), clean_form(form), clean_platform(platform)
