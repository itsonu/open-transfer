"""Shelf: paired devices that the owner selects open a file where it is, without a copy.

Each file has its own list of devices. The app that holds the file checks every request,
and again while it is being read: a device that is paired now, and on this file's list.
Reading works as for Watch (``watch.py``): one signed ``POST /api/p2p/v1/shelf`` for each
part, sealed with a key of its own. The list survives a restart; see docs/design/SHELF.md.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import re
import secrets
import stat
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from flask import Flask, Response, jsonify, request

from open_transfer import filecrypt, picker
from open_transfer.devices import valid_id, write_private
from open_transfer.security import log_safe
from open_transfer.serve import serve_file
from open_transfer.storage import Storage, StorageError
from open_transfer.watch import Refused, Theirs, _entry, _saving, _unseal, part_of, ranged, sealed

if TYPE_CHECKING:
    from open_transfer.mesh import Mesh

log = logging.getLogger("open_transfer")

PATH = "/api/p2p/v1/shelf"
MAX_FILES = 500  # on a Shelf
MAX_ASK = 64 * 1024  # bytes of a request from another app
MAX_READS = 6  # by one device at a time: each holds one of the server's threads
_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
_VERSION = re.compile(r"[0-9a-f-]{3,40}")


class ShelfError(StorageError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def _gone() -> ShelfError:
    """One answer for a wrong id, a file for others and a missing file: ids can't be tried out."""
    return ShelfError(404, "not_found", "This file isn’t on the Shelf any more.")


def _changed_file() -> ShelfError:
    return ShelfError(409, "file_changed", "This file changed. Open it again.")


def _version(info: os.stat_result) -> str:
    # ponytail: size and time. An edit that keeps both isn't noticed; that takes a hash of it all.
    return f"{info.st_size:x}-{info.st_mtime_ns:x}"


@dataclass
class Item:
    id: str
    path: Path
    added: float
    # device → when it was paired. Access belongs to that pairing: however it ends, here or
    # from elsewhere in the network, pairing again doesn't bring it back.
    allowed: dict[str, float] = field(default_factory=dict)

    def stat(self) -> os.stat_result | None:
        """``None`` when the file isn't there any more."""
        try:
            info = os.stat(self.path)
        except OSError:
            return None
        return info if stat.S_ISREG(info.st_mode) else None


class Shelf(Theirs):
    """Files on this device's Shelf, and the ones paired devices let this one open."""

    path, job = PATH, "shelf"

    def __init__(self, mesh: Mesh, state_dir: Path) -> None:
        super().__init__(mesh)
        self._file = state_dir / "shelf.json"
        self._items: dict[str, Item] = {}
        self._reads: Counter[tuple[str, str]] = Counter()  # (file, device) → open now
        self._load()
        self.rev = self._new_rev()  # told to other apps; 0: nothing for anyone

    # ------------------------------------------------------------- my Shelf

    def add(self, path: Path, devices: dict[str, float] | None = None) -> Item:
        """Put ``path`` on the Shelf; ``devices`` ``None`` leaves who can open it as it is."""
        path = path.resolve()
        with self._lock:
            item = next((i for i in self._items.values() if i.path == path), None)
            if item is None:
                if len(self._items) >= MAX_FILES:
                    raise ShelfError(400, "shelf_full", f"A Shelf holds {MAX_FILES} files.")
                item = Item(secrets.token_urlsafe(12), path, time.time())
                self._items[item.id] = item
            if devices is not None:
                item.allowed = devices
            self._save()
        log.info("On the Shelf: %s", log_safe(path.name))
        self._tell()
        return item

    def allow(self, item_id: str, devices: dict[str, float]) -> Item:
        with self._lock:
            item = self.get(item_id)
            item.allowed = devices
            self._save()
        self._tell()
        return item

    def remove(self, item_id: str) -> None:
        with self._lock:
            if self._items.pop(item_id, None) is None:
                return
            self._save()
        self._tell()

    def get(self, item_id: str) -> Item:
        item = self._items.get(item_id)
        if item is None:
            raise _gone()
        return item

    def may_open(self, item: Item, device_id: str) -> bool:
        trusted = self.mesh.trust.get(device_id)
        return (
            self._items.get(item.id) is item
            and trusted is not None
            and item.allowed.get(device_id) == trusted.paired_at
        )

    def devices(self, ids: Any) -> dict[str, float]:
        """The devices the owner chose, each with the pairing it has now."""
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ShelfError(400, "bad_request", "Expected a list of devices.")
        paired = {i: self.mesh.trust.get(i) for i in ids}
        if None in paired.values():
            raise ShelfError(400, "not_paired", "Only paired devices can open files on the Shelf.")
        return {i: t.paired_at for i, t in paired.items() if t}

    def view(self, item: Item) -> dict[str, Any]:
        info = item.stat()
        size, modified = (info.st_size, info.st_mtime) if info else (0, 0.0)
        with self._lock:
            reading = sorted({device for (i, device), n in self._reads.items() if i == item.id})
        return {
            **_entry(item.id, item.path.name, size, modified, url=f"/api/shelf/{item.id}"),
            "version": _version(info) if info else "",
            "missing": info is None,
            "allowed": sorted(d for d in item.allowed if self.may_open(item, d)),
            "open": reading,
        }

    def mine(self) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._items.values())
        return [self.view(i) for i in items]

    def _new_rev(self) -> int:
        shared = any(i.allowed for i in self._items.values())
        return 1 + secrets.randbelow(2**31 - 1) if shared else 0  # new even after a restart

    def _tell(self) -> None:
        """Tell the paired devices now, not at the next hello."""
        with self._lock:
            self.rev = self._new_rev()
        for peer in self.mesh.paired_online():
            self.mesh._say_hello(peer)

    def _load(self) -> None:
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            log.warning("Ignoring a damaged Shelf list in %s", self._file)
            return
        files = data.get("files") if isinstance(data, dict) else None
        for entry in files if isinstance(files, list) else []:
            try:
                path, allowed = Path(entry["path"]), entry["allowed"]
                if not (
                    _ID.fullmatch(entry["id"]) and path.is_absolute() and "\0" not in str(path)
                ):
                    continue
                devices = {d: float(at) for d, at in allowed.items() if valid_id(d)}
                item = Item(entry["id"], path, float(entry["added"]), devices)
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
            self._items[item.id] = item

    def _save(self) -> None:
        files = [
            {"id": i.id, "path": str(i.path), "added": i.added, "allowed": i.allowed}
            for i in self._items.values()
        ]
        try:
            write_private(self._file, {"files": files})
        except OSError as exc:  # it holds for now, but access taken away would be back later
            log.warning("Could not save the Shelf to %s", self._file)
            raise ShelfError(
                500, "not_saved", "Couldn’t save your Shelf. This change ends when the app quits."
            ) from exc

    # ---------------------------------------------------- asked by another app

    def answer(self, sender: str, enc: Any) -> Response:
        """A paired device's (verified) request: what it may open, or part of one file."""
        salt, ask, key, proof = self.mesh.open_offer(sender, self.mesh.id, self.job, enc)
        if not key or not isinstance(ask, dict):
            raise ShelfError(400, "bad_request", "Expected an encrypted request.")
        headers = {"X-OT-Eph": proof["eph"], "X-OT-Confirm": proof["confirm"]}
        if "id" not in ask:
            meta = filecrypt.meta_key(key, salt, self.mesh.id, sender, self.job)
            body = filecrypt.seal_meta(meta, self._listed(sender))
            return Response(body, mimetype="text/plain", headers=headers)
        item = self._items.get(str(ask["id"]))
        info = item.stat() if item and self.may_open(item, sender) else None
        if item is None or info is None:
            raise _gone()
        version = _version(info)
        if ask.get("version") != version:
            raise _changed_file()
        start, stop = part_of(ask, info.st_size)
        cipher = filecrypt.Cipher(
            filecrypt.file_key(key, salt, self.mesh.id, sender, item.id, 0, info.st_size),
            info.st_size,
        )

        def read(at: int, until: int) -> bytes:
            with item.path.open("rb") as fh:
                fh.seek(at)
                data = fh.read(until - at)
                if _version(os.fstat(fh.fileno())) != version:
                    raise OSError("the file changed")
            if not self.may_open(item, sender):
                raise OSError("not on the Shelf for it any more")
            self.moved = time.monotonic()
            return data

        length, body_parts = sealed(cipher, start, stop, read)
        headers["Content-Length"] = str(length)
        response = Response(body_parts, mimetype="application/octet-stream", headers=headers)
        response.call_on_close(self._reading(item.id, sender))
        return response

    def _listed(self, sender: str) -> list[dict[str, Any]]:
        with self._lock:
            items = [i for i in self._items.values() if self.may_open(i, sender)]
        return [
            {
                "id": i.id,
                "name": i.path.name,
                "size": info.st_size,
                "modified": info.st_mtime,
                "version": _version(info),
            }
            for i in items
            if (info := i.stat())
        ]

    def _reading(self, item_id: str, device_id: str) -> Callable[[], None]:
        """Count one more read by ``device_id``; call the result when it ends."""
        with self._lock:
            if sum(n for (_, d), n in self._reads.items() if d == device_id) >= MAX_READS:
                raise ShelfError(503, "busy", "Too many files are open at once. Try again.")
            self._reads[item_id, device_id] += 1

        def done() -> None:
            with self._lock:
                self._reads[item_id, device_id] -= 1
                self._reads += Counter()  # drops what reached zero

        return done

    # ------------------------------------------------------- from my devices

    def _clean(self, files: Any, device_id: str) -> list[dict[str, Any]]:
        out = []
        for f in (files if isinstance(files, list) else [])[:MAX_FILES]:
            if not isinstance(f, dict):
                continue
            item_id, version = str(f.get("id")), str(f.get("version"))
            name, size, modified = Path(str(f.get("name"))).name[:255], f.get("size"), f.get("modified")  # fmt: skip
            if (
                _ID.fullmatch(item_id)
                and _VERSION.fullmatch(version)
                and name
                and isinstance(size, int)
                and 0 <= size < 2**53
                and isinstance(modified, (int, float))
            ):
                # With its version: what is open never goes on with a newer file's contents.
                url = f"/api/shelf/from/{device_id}/{item_id}?v={version}"
                entry = _entry(item_id, name, size, float(modified), url=url)
                out.append({**entry, "version": version})
        return out

    def stream(self, device_id: str, item_id: str, version: str | None) -> Response:
        """A paired device's file for our own page: only the part it asks for is fetched."""
        peer = next((p for p in self.mesh.paired_online() if p.id == device_id), None)
        rev, files = self._known(device_id)
        found = next((f for f in files if f["id"] == item_id), None)
        if peer is None or found is None:
            raise _gone()
        if version not in (None, found["version"]):
            raise _changed_file()
        size = int(found["size"])

        def fetch(start: int, stop: int) -> tuple[Iterator[bytes], Callable[[], None]]:
            ask = {"id": item_id, "version": found["version"], "start": start, "stop": stop}
            try:
                conn, res, key, salt = self._ask(peer, ask)
            except LookupError as exc:
                status = exc.status if isinstance(exc, Refused) else 404
                if status == 503:
                    raise ShelfError(503, "busy", "That device is busy. Try again.") from exc
                with self._lock:
                    self._theirs.pop(device_id, None)
                self.heard(peer, rev)  # what we knew is old: ask for the list again
                raise (_changed_file() if status == 409 else _gone()) from exc
            except (OSError, http.client.HTTPException) as exc:
                raise ShelfError(502, "unreachable", f"Can’t reach {peer.name}.") from exc
            cipher = filecrypt.Cipher(
                filecrypt.file_key(key, salt, peer.id, self.mesh.id, item_id, 0, size), size
            )

            def pieces() -> Iterator[bytes]:
                for data in _unseal(res, cipher, start, stop):
                    self.moved = time.monotonic()
                    yield data

            return pieces(), conn.close

        return ranged(found["name"], size, fetch)


def register(app: Flask, mesh: Mesh, storage: Storage, *, is_owner: Callable[[], bool]) -> None:
    shelf = mesh.shelf

    def owner_only() -> None:
        if not is_owner():
            raise ShelfError(403, "owner_only", "Only the person using this device can do that.")

    def body() -> dict[str, Any]:
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}

    @app.post(PATH)
    def p2p_shelf() -> Response:
        if not 0 < (request.content_length or 0) <= MAX_ASK:  # anyone can send one: don't read it
            raise ShelfError(413, "too_large", "That request is too big.")
        sender = request.headers.get("X-OT-From") or ""
        signature = request.headers.get("X-OT-Auth")
        data = request.get_data(cache=True)
        if not mesh.verify_request(sender, signature, request.method, request.path, data):
            raise ShelfError(403, "not_paired", "Pair with this device to open its files.")
        return shelf.answer(sender, body().get("enc"))

    @app.get("/api/shelf")
    def shelf_index() -> Response:
        owner_only()
        return jsonify({"files": shelf.mine(), "nearby": shelf.nearby()})

    @app.post("/api/shelf")
    def shelf_add() -> Any:
        """Put a received file on the Shelf. Without ``devices``, who can open it stays as it is."""
        owner_only()
        devices = shelf.devices(body()["devices"]) if "devices" in body() else None
        path = storage.resolve(str(body().get("name", "")))
        return jsonify(shelf.view(shelf.add(path, devices))), 201

    @app.post("/api/shelf/pick")
    def shelf_pick() -> Any:
        """Choose a file anywhere on this computer. For nobody until devices are chosen."""
        owner_only()
        if not picker.available():
            raise ShelfError(501, "no_picker", "This computer can’t show a file dialog.")
        path = picker.pick_file()
        if path is None:
            return jsonify({"canceled": True})
        if not path.is_file():
            raise ShelfError(400, "not_a_file", "Only files can go on the Shelf.")
        return jsonify(shelf.view(shelf.add(path))), 201

    @app.put("/api/shelf/<item_id>/devices")
    def shelf_devices(item_id: str) -> Response:
        owner_only()
        return jsonify(shelf.view(shelf.allow(item_id, shelf.devices(body().get("devices")))))

    @app.delete("/api/shelf/<item_id>")
    def shelf_remove(item_id: str) -> Response:
        owner_only()
        shelf.remove(item_id)
        return jsonify({"ok": True})

    @app.get("/api/shelf/<item_id>")
    def shelf_open(item_id: str) -> Response:
        owner_only()
        item = shelf.get(item_id)
        if item.stat() is None:
            raise _gone()
        return serve_file(item.path, inline=not _saving())

    @app.get("/api/shelf/from/<device_id>/<item_id>")
    def shelf_from(device_id: str, item_id: str) -> Response:
        """A file on a paired device's Shelf, for this device's own window."""
        owner_only()
        return shelf.stream(device_id, item_id, request.args.get("v"))
