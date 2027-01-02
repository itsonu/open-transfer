"""Watch a video on another device without sending it there.

The owner of a device shares a video to watch; nothing is copied. Two kinds of viewer:

* a **browser** that opened this device's address streams it with Range requests;
* a **paired app** lists it by itself and plays it in its own window. Its app fetches
  only the parts being played, end-to-end encrypted, and hands them to its page.

Between apps every request is one signed ``POST /api/p2p/v1/watch`` carrying an ot-file/2
handshake (docs/encryption.md), so each answer is sealed with a key of its own: reading
the same part twice, or a file that changed in between, never reuses a key.
"""

from __future__ import annotations

import http.client
import json
import logging
import mimetypes
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from flask import Flask, Response, abort, jsonify, request
from werkzeug.datastructures import Headers
from werkzeug.exceptions import BadGateway, NotFound

from open_transfer import filecrypt, picker
from open_transfer.devices import sign
from open_transfer.security import log_safe
from open_transfer.serve import FILE_CSP, INLINE_SAFE_MIME, serve_file
from open_transfer.storage import Storage, file_kind

if TYPE_CHECKING:
    from open_transfer.mesh import Mesh, Peer

log = logging.getLogger("open_transfer")

PATH = "/api/p2p/v1/watch"
CHUNK = 4 * filecrypt.RECORD  # read, sealed and sent at a time
MAX_LIST = 1_000_000  # bytes of a device's list we'll read
MAX_VIDEOS = 500  # …and videos in it
CONNECT_TIMEOUT = 8.0
READ_TIMEOUT = 60.0


def is_video_name(name: str) -> bool:
    return (mimetypes.guess_type(name)[0] or "").startswith("video/")


class Share:
    """One video: a path on this computer, or a descriptor Android's file picker gave us."""

    def __init__(self, name: str, *, path: Path | None = None, fd: int = -1, public: bool) -> None:
        self.name, self.path, self.fd, self.public = name, path, fd, public
        self.added = time.time()

    def stat(self) -> tuple[int, float] | None:
        """(size, modified), or ``None`` when the video isn't there any more."""
        try:
            info = os.fstat(self.fd) if self.path is None else self.path.stat()
        except OSError:
            return None
        return info.st_size, info.st_mtime if self.path else self.added

    def read(self, start: int, stop: int) -> Iterator[bytes]:
        """Bytes ``start`` to ``stop``, in pieces of ``CHUNK``."""
        # A descriptor of its own: the owner may stop sharing (and close ours) meanwhile.
        fh = os.fdopen(os.dup(self.fd), "rb", 0) if self.path is None else self.path.open("rb")
        with fh:
            while start < stop:
                n = min(CHUNK, stop - start)
                if self.path is None:  # duplicates share one position, so never seek
                    data = os.pread(fh.fileno(), n, start)
                else:
                    fh.seek(start)
                    data = fh.read(n)
                if not data:
                    raise OSError("the video got shorter")
                yield data
                start += len(data)

    def close(self) -> None:
        if self.path is None and self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


class Refused(LookupError):
    """A paired device answered, and said no."""

    def __init__(self, status: int) -> None:
        super().__init__(f"refused ({status})")
        self.status = status


class Theirs:
    """Files that paired devices offer in place: their lists, and the sealed requests for them.

    Each device says a number in its hello; a new number means a new list to fetch."""

    path: str  # where another app answers
    job: str  # part of the handshake: an answer for one purpose never passes for another

    def __init__(self, mesh: Mesh) -> None:
        self.mesh = mesh
        self.moved = 0.0  # when a piece of a file last went to or came from a paired device
        # device → (number, files, the pair key they were listed under: gone with the pairing)
        self._theirs: dict[str, tuple[int, list[dict[str, Any]], str]] = {}
        self._asking: set[str] = set()
        self._lock = threading.Lock()

    def _clean(self, files: Any, device_id: str) -> list[dict[str, Any]]:
        """Another device's list, holding only what we expect of one."""
        raise NotImplementedError

    def _known(self, device_id: str) -> tuple[int, list[dict[str, Any]]]:
        known, trusted = self._theirs.get(device_id), self.mesh.trust.get(device_id)
        if known is None or trusted is None or known[2] != trusted.key:
            return 0, []
        return known[0], known[1]

    def heard(self, peer: Peer, rev: Any) -> None:
        """``peer`` says its list is at ``rev``: fetch the list if that's news."""
        trusted = self.mesh.trust.get(peer.id)
        if not isinstance(rev, int) or trusted is None:
            return
        with self._lock:
            if rev == 0:
                self._theirs.pop(peer.id, None)
                return
            if self._known(peer.id)[0] == rev or peer.id in self._asking:
                return
            self._asking.add(peer.id)
        self.mesh._submit(lambda: self._fetch(peer, rev, trusted.key))

    def _fetch(self, peer: Peer, rev: int, pair_key: str) -> None:
        try:
            conn, res, key, salt = self._ask(peer, {})
            try:
                sealed = res.read(MAX_LIST).decode("ascii", "replace")
            finally:
                conn.close()
            meta = filecrypt.meta_key(key, salt, peer.id, self.mesh.id, self.job)
            files = self._clean(filecrypt.open_meta(meta, sealed), peer.id)
            with self._lock:
                self._theirs[peer.id] = (rev, files, pair_key)
        except (OSError, http.client.HTTPException, filecrypt.DecryptError, LookupError) as exc:
            log.debug("Couldn't list what %s shares: %s", log_safe(peer.name), exc)  # next hello
        finally:
            with self._lock:
                self._asking.discard(peer.id)

    def nearby(self) -> list[dict[str, Any]]:
        """Files on paired devices that are here now, openable from this device's page."""
        found = []
        for peer in self.mesh.paired_online():
            source = {
                "id": peer.id,
                "name": peer.name,
                "form": peer.form,
                "platform": peer.platform,
            }
            found += [{**f, "from": source} for f in self._known(peer.id)[1]]
        return found

    def _ask(
        self, peer: Peer, ask: dict[str, Any]
    ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse, bytes, bytes]:
        """One signed, encrypted request to ``peer``: (connection, answer, session key, salt).

        Raises ``LookupError`` (``Refused``) when it says no, ``OSError`` when it can't be reached."""
        for attempt in range(2):
            trusted = self.mesh.trust.get(peer.id)
            if trusted is None or not peer.kx:
                raise LookupError("not paired")
            pair_key, salt = bytes.fromhex(trusted.key), bytes.fromhex(filecrypt.new_salt())
            handshake = filecrypt.Handshake(
                pair_key, salt, sender=self.mesh.id, receiver=peer.id, job=self.job, target=peer.id
            )
            eph = handshake.offer(bytes.fromhex(peer.kx))
            enc = {
                "v": filecrypt.VERSION, "salt": salt.hex(), "eph": eph.hex(), "kx": peer.kx,
                "meta": filecrypt.seal_meta(handshake.meta_key, ask),
            }  # fmt: skip
            body = json.dumps({"enc": enc}).encode()
            conn = http.client.HTTPConnection(peer.host, peer.port, timeout=CONNECT_TIMEOUT)
            try:
                headers = {
                    "Content-Type": "application/json",
                    "X-OT-From": self.mesh.id,
                    "X-OT-Auth": sign(pair_key, "POST", self.path, self.mesh.id, body),
                }
                conn.request("POST", self.path, body=body, headers=headers)
                conn.sock.settimeout(READ_TIMEOUT)
                res = conn.getresponse()
                if res.status == 200:
                    key = handshake.finish(
                        bytes.fromhex(res.headers.get("X-OT-Eph", "")),
                        bytes.fromhex(res.headers.get("X-OT-Confirm", "")),
                    )
                    return conn, res, key, salt
            except ValueError as exc:  # not hex, or not proven to be that device
                conn.close()
                raise LookupError("unverified answer") from exc
            except BaseException:
                conn.close()
                raise
            conn.close()
            if res.status != 400 or attempt:
                raise Refused(res.status)
            self.mesh._refresh_info(peer)  # it restarted: its key is a new one
        raise LookupError("refused")


class Watch(Theirs):
    """What this device shares to watch, and what its paired devices share."""

    path, job = PATH, "watch"

    # ponytail: in memory, so sharing ends when the app quits; persist if people ask.
    def __init__(self, mesh: Mesh) -> None:
        super().__init__(mesh)
        self.rev = 0  # told to other apps; 0: nothing shared. Names go only to paired ones.
        self._shares: dict[str, Share] = {}

    def _clean(self, files: Any, device_id: str) -> list[dict[str, Any]]:
        return _clean(files, device_id)

    # ------------------------------------------------------------ this device's

    def add(self, share: Share) -> str:
        with self._lock:
            same = (t for t, s in self._shares.items() if share.path and s.path == share.path)
            token = next(same, "") if share.public else ""
            if token:
                self._shares[token].public = True
            else:
                token = secrets.token_urlsafe(12)
                self._shares[token] = share
        if share.public:
            log.info("Sharing %s to watch", log_safe(share.name))
            self._changed()
        return token

    def publish(self, token: str) -> bool:
        share = self._shares.get(token)
        if share is None:
            return False
        share.public = True
        log.info("Sharing %s to watch", log_safe(share.name))
        self._changed()
        return True

    def remove(self, token: str) -> None:
        with self._lock:
            share = self._shares.pop(token, None)
        if share is not None:
            share.close()
            if share.public:
                self._changed()

    def get(self, token: str) -> Share | None:
        return self._shares.get(token)

    def entry(self, token: str, share: Share) -> dict[str, Any] | None:
        found = share.stat()
        if found is None:
            return None
        return _entry(token, share.name, *found, url=f"/api/watch/{token}")

    def shared(self, *, everything: bool = False) -> list[dict[str, Any]]:
        listed: dict[str, dict[str, Any]] = {}  # one per name: the list is keyed by it
        for token, share in list(self._shares.items()):
            entry = self.entry(token, share) if share.public or everything else None
            if entry:
                listed.setdefault(share.name, entry)
        return list(listed.values())

    def _changed(self) -> None:
        """Tell the paired devices now, not at the next hello."""
        public = any(s.public for s in self._shares.values())
        self.rev = 1 + secrets.randbelow(2**31 - 1) if public else 0  # new even after a restart
        for peer in self.mesh.paired_online():
            self.mesh._say_hello(peer)

    # ------------------------------------------------------------ paired devices'

    def stream(self, device_id: str, token: str) -> Response:
        """A paired device's video for our own page: only the part it asks for is fetched."""
        peer = next((p for p in self.mesh.paired_online() if p.id == device_id), None)
        videos = self._known(device_id)[1]
        video = next((f for f in videos if f["id"] == token), None)
        if peer is None or video is None:
            abort(404, "This video isn’t shared any more.")
        size = int(video["size"])

        def fetch(start: int, stop: int) -> tuple[Iterator[bytes], Callable[[], None]]:
            try:
                conn, res, key, salt = self._ask(
                    peer, {"id": token, "start": start, "stop": stop, "size": size}
                )
            except LookupError:
                with self._lock:
                    self._theirs.pop(device_id, None)  # ask again: what we knew is old
                raise NotFound("This video isn’t shared any more.") from None
            except (OSError, http.client.HTTPException):
                raise BadGateway(f"Can’t reach {peer.name}.") from None
            cipher = filecrypt.Cipher(
                filecrypt.file_key(key, salt, peer.id, self.mesh.id, token, 0, size), size
            )

            def pieces() -> Iterator[bytes]:
                for data in _unseal(res, cipher, start, stop):
                    self.moved = time.monotonic()
                    yield data

            return pieces(), conn.close

        return ranged(video["name"], size, fetch)

    def answer(self, sender: str, enc: Any) -> Response:
        """A paired device's (verified) request: our list, or part of one video, sealed for it."""
        salt, ask, key, proof = self.mesh.open_offer(sender, self.mesh.id, "watch", enc)
        if not key or not isinstance(ask, dict):
            abort(400, "Expected an encrypted request.")
        headers = {"X-OT-Eph": proof["eph"], "X-OT-Confirm": proof["confirm"]}
        token = ask.get("id")
        if token is None:
            meta = filecrypt.meta_key(key, salt, self.mesh.id, sender, "watch")
            listed = [{k: f[k] for k in ("id", "name", "size", "modified")} for f in self.shared()]
            return Response(
                filecrypt.seal_meta(meta, listed), mimetype="text/plain", headers=headers
            )
        share = self.get(str(token))
        found = share.stat() if share and share.public else None
        if share is None or found is None or found[0] != ask.get("size"):
            abort(404, "This video isn’t shared any more.")
        size = found[0]
        start, stop = part_of(ask, size)
        cipher = filecrypt.Cipher(
            filecrypt.file_key(key, salt, self.mesh.id, sender, str(token), 0, size), size
        )

        def read(at: int, until: int) -> bytes:
            data = b"".join(share.read(at, until))
            if self.get(str(token)) is not share or self.mesh.trust.get(sender) is None:
                raise OSError("not shared any more")  # ends the stream there and then
            self.moved = time.monotonic()
            return data

        length, body = sealed(cipher, start, stop, read)
        headers["Content-Length"] = str(length)
        return Response(body, mimetype="application/octet-stream", headers=headers)


def part_of(ask: dict[str, Any], size: int) -> tuple[int, int]:
    """The part of a file of ``size`` bytes that another app asks for."""
    start, stop = ask.get("start"), ask.get("stop")
    if type(start) is not int or type(stop) is not int or not 0 <= start < stop <= size:
        abort(400, "Not a part of this file.")
    return start, stop


def sealed(
    cipher: filecrypt.Cipher, start: int, stop: int, read: Callable[[int, int], bytes]
) -> tuple[int, Iterator[bytes]]:
    """The whole records that hold ``start`` to ``stop``: their sealed length, and themselves.

    ``read`` is asked for ``CHUNK`` at a time and raises ``OSError`` to end it early."""
    first = start - start % filecrypt.RECORD
    last = min(cipher.size, -(-stop // filecrypt.RECORD) * filecrypt.RECORD)

    def pieces() -> Iterator[bytes]:
        for at in range(first, last, CHUNK):
            yield cipher.encrypt_range(at, read(at, min(last, at + CHUNK)))

    records = -(-(last - first) // filecrypt.RECORD)
    return last - first + records * filecrypt.TAG, pieces()


def _unseal(
    source: filecrypt.Readable, cipher: filecrypt.Cipher, start: int, stop: int
) -> Iterator[bytes]:
    """Plain bytes ``start`` to ``stop`` from the sealed records that hold them."""
    at = start - start % filecrypt.RECORD
    while at < stop:
        index = at // filecrypt.RECORD
        want = cipher.plain_len(index) + filecrypt.TAG
        data = cipher.decrypt(index, filecrypt._read_exact(source, want))
        yield data[max(0, start - at) : stop - at]
        at += len(data)


def _saving() -> bool:
    """``?save=1``: keep a copy, under the video's own name (the address holds only its id)."""
    return request.args.get("save") == "1"


def ranged(
    name: str, size: int, fetch: Callable[[int, int], tuple[Iterator[bytes], Callable[[], None]]]
) -> Response:
    """The whole of a video, or the part a player's ``Range`` header asks for."""
    mime = mimetypes.guess_type(name)[0] or ""
    if mime not in INLINE_SAFE_MIME:
        mime = "application/octet-stream"
    headers = Headers(
        {
            "Accept-Ranges": "bytes",
            "Content-Security-Policy": FILE_CSP,
            "Cache-Control": "no-store",
        }
    )
    headers.set("Content-Disposition", "attachment" if _saving() else "inline", filename=name)
    status, start, stop = 200, 0, size
    if request.range is not None:
        part = request.range.range_for_length(size)
        if part is None or part[1] is None:
            headers["Content-Range"] = f"bytes */{size}"
            return Response(status=416, headers=headers)
        status, (start, stop) = 206, (part[0], part[1])
        headers["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
    headers["Content-Length"] = str(stop - start)
    if request.method == "HEAD" or start == stop:
        return Response(status=status, mimetype=mime, headers=headers)
    body, close = fetch(start, stop)
    response = Response(body, status=status, mimetype=mime, headers=headers)
    response.call_on_close(close)  # also when the player stops before the first byte
    return response


def _entry(token: str, name: str, size: int, modified: float, *, url: str) -> dict[str, Any]:
    return {
        "name": name,
        "size": size,
        "modified": modified,
        "mime": mimetypes.guess_type(name)[0] or "application/octet-stream",
        "kind": file_kind(name),
        "id": token,
        "url": url,
    }


def _clean(files: Any, device_id: str) -> list[dict[str, Any]]:
    """Another device's list, holding only what we expect of one."""
    out = []
    for f in (files if isinstance(files, list) else [])[:MAX_VIDEOS]:
        if not isinstance(f, dict):
            continue
        token, name, size = str(f.get("id")), Path(str(f.get("name"))).name[:255], f.get("size")
        modified = f.get("modified")
        if (
            re.fullmatch(r"[A-Za-z0-9_-]{8,64}", token)
            and is_video_name(name)
            and isinstance(size, int)
            and 0 < size < 2**53
            and isinstance(modified, (int, float))
        ):
            url = f"/api/watch/from/{device_id}/{token}"
            out.append(_entry(token, name, size, float(modified), url=url))
    return out


def register(app: Flask, mesh: Mesh, storage: Storage, *, is_owner: Callable[[], bool]) -> None:
    from open_transfer.mesh import MeshError

    watch = mesh.watch

    def owner_only() -> None:
        if not is_owner():
            raise MeshError(403, "owner_only", "Only the person using this device can do that.")

    not_a_video = MeshError(400, "not_a_video", "Only videos can be shared to watch.")

    @app.post(PATH)
    def p2p_watch() -> Response:
        sender = request.headers.get("X-OT-From") or ""
        signature = request.headers.get("X-OT-Auth")
        body = request.get_data(cache=True)
        if not mesh.verify_request(sender, signature, request.method, request.path, body):
            raise MeshError(403, "not_paired", "Pair with this device to watch its videos.")
        return watch.answer(sender, (request.get_json(silent=True) or {}).get("enc"))

    @app.get("/api/watch")
    def watch_index() -> Response:
        owner = is_owner()
        everything = owner and request.args.get("all") == "1"
        nearby = {"nearby": watch.nearby()} if owner else {}
        return jsonify({"files": watch.shared(everything=everything), **nearby})

    @app.post("/api/watch")
    def watch_share() -> Any:
        owner_only()
        path = storage.resolve(str((request.get_json(silent=True) or {}).get("name", "")))
        if not is_video_name(path.name):
            raise not_a_video
        return jsonify({"id": watch.add(Share(path.name, path=path, public=True))}), 201

    @app.post("/api/watch/pick")
    def watch_pick() -> Any:
        """Choose a video anywhere on this computer. Not shared until ``share`` is called."""
        owner_only()
        if not picker.available():
            raise MeshError(501, "no_picker", "This computer can’t show a file dialog.")
        path = picker.pick_video()
        if path is None:
            return jsonify({"canceled": True})
        if not path.is_file() or not is_video_name(path.name):
            raise not_a_video
        share = Share(path.name, path=path.resolve(), public=False)
        return jsonify(watch.entry(watch.add(share), share)), 201

    @app.post("/api/watch/<token>/share")
    def watch_publish(token: str) -> Any:
        owner_only()
        if not watch.publish(token):
            abort(404, "This video isn’t there any more.")
        return jsonify({"ok": True})

    @app.delete("/api/watch/<token>")
    def watch_stop(token: str) -> Any:
        owner_only()
        watch.remove(token)
        return jsonify({"ok": True})

    @app.get("/api/watch/<token>")
    def watch_stream(token: str) -> Response:
        share = watch.get(token)
        found = share.stat() if share and (share.public or is_owner()) else None
        if share is None or found is None:
            abort(404, "This video isn’t shared any more.")
        if share.path is not None:
            return serve_file(share.path, inline=not _saving())
        return ranged(share.name, found[0], lambda a, b: (share.read(a, b), lambda: None))

    @app.get("/api/watch/from/<device_id>/<token>")
    def watch_from(device_id: str, token: str) -> Response:
        """A video on a paired device, for this device's own window."""
        owner_only()
        return watch.stream(device_id, token)
