"""Watch in the browser: the owner shares a video from the folder, visitors stream it."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from flask.testing import FlaskClient

from open_transfer import android, filecrypt, picker
from open_transfer.node import Node
from tests.conftest import AppFactory, NodeFactory, Tap
from tests.test_mesh import Client, connect, owner, wait_for
from tests.test_moves import pair

VISITOR = {"REMOTE_ADDR": "192.168.1.20"}


def setup(make_app: AppFactory, **config: object) -> tuple[FlaskClient, FlaskClient, Path]:
    app = make_app(share_folder=False, owner_loopback=True, **config)
    root = Path(app.extensions["open_transfer"]["config"].storage_dir)
    root.mkdir(parents=True, exist_ok=True)
    visitor = app.test_client()
    visitor.environ_base.update(VISITOR)
    return app.test_client(), visitor, root


def test_visitors_stream_only_what_the_owner_shares(make_app: AppFactory) -> None:
    owner, visitor, root = setup(make_app)
    (root / "clip.mp4").write_bytes(bytes(range(256)) * 4)
    (root / "private.mp4").write_bytes(b"p" * 100)
    (root / "notes.txt").write_text("hi")

    assert visitor.get("/api/watch").json == {"files": []}
    assert visitor.post("/api/watch", json={"name": "clip.mp4"}).status_code == 403
    assert owner.post("/api/watch", json={"name": "notes.txt"}).status_code == 400
    assert owner.post("/api/watch", json={"name": "../etc/passwd"}).status_code == 404

    shared = owner.post("/api/watch", json={"name": "clip.mp4"})
    assert shared.status_code == 201
    token = shared.json["id"]
    assert owner.post("/api/watch", json={"name": "clip.mp4"}).json["id"] == token  # same share

    (listed,) = visitor.get("/api/watch").json["files"]
    assert (listed["name"], listed["size"], listed["url"]) == (
        "clip.mp4",
        1024,
        f"/api/watch/{token}",
    )

    part = visitor.get(listed["url"], headers={"Range": "bytes=300-309"})
    assert part.status_code == 206
    assert part.data == (bytes(range(256)) * 4)[300:310]
    assert part.headers["Content-Range"] == "bytes 300-309/1024"

    # Nothing else: not the folder, not a guessed id.
    assert visitor.get("/files/private.mp4").status_code == 403
    assert visitor.get("/api/watch/not-a-share").status_code == 404
    refused = visitor.delete(f"/api/watch/{token}")
    assert refused.status_code == 403

    stopped = owner.delete(f"/api/watch/{token}")
    assert stopped.status_code == 200
    assert visitor.get(listed["url"]).status_code == 404
    assert visitor.get("/api/watch").json == {"files": []}


def test_a_shared_video_that_is_gone_is_not_listed(make_app: AppFactory) -> None:
    owner, visitor, root = setup(make_app)
    (root / "clip.webm").write_bytes(b"x" * 10)
    url = f"/api/watch/{owner.post('/api/watch', json={'name': 'clip.webm'}).json['id']}"
    (root / "clip.webm").unlink()
    assert visitor.get("/api/watch").json == {"files": []}
    assert visitor.get(url).status_code == 404


def test_mkv_plays_inline_and_seeks_past_4_gb(make_app: AppFactory) -> None:
    owner, visitor, root = setup(make_app)
    big = root / "film.mkv"
    with big.open("wb") as fh:  # sparse: no real disk used
        fh.truncate(5 * 1024**3)
        fh.seek(5_000_000_000)
        fh.write(b"0123456789")
    url = f"/api/watch/{owner.post('/api/watch', json={'name': 'film.mkv'}).json['id']}"

    part = visitor.get(url, headers={"Range": "bytes=5000000000-5000000009"})
    assert part.status_code == 206
    assert part.data == b"0123456789"
    assert part.headers["Content-Range"] == f"bytes 5000000000-5000000009/{5 * 1024**3}"
    assert part.headers["Content-Type"] == "video/x-matroska"
    assert part.headers["Content-Disposition"].startswith("inline")


def test_watching_needs_the_pin(make_app: AppFactory) -> None:
    owner, visitor, root = setup(make_app, pin="4821")
    (root / "clip.mp4").write_bytes(b"x" * 10)
    url = f"/api/watch/{owner.post('/api/watch', json={'name': 'clip.mp4'}).json['id']}"
    assert visitor.get(url).status_code == 401
    assert visitor.get("/api/watch").status_code == 401
    visitor.post("/api/auth", json={"pin": "4821"})
    assert visitor.get(url).status_code == 200


def test_a_video_from_anywhere_waits_unshared_until_the_owner_shares_it(
    make_app: AppFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, visitor, _ = setup(make_app)
    elsewhere = tmp_path / "Movies"
    elsewhere.mkdir()
    film = elsewhere / "film.mkv"
    film.write_bytes(bytes(range(200)))
    chosen: list[Path | None] = [film, None, elsewhere / "notes.txt"]
    (elsewhere / "notes.txt").write_text("hi")
    monkeypatch.setattr(picker, "available", lambda *_: True)
    monkeypatch.setattr(picker, "pick_video", lambda *_: chosen.pop(0))

    assert visitor.post("/api/watch/pick").status_code == 403
    picked = owner.post("/api/watch/pick")
    assert picked.status_code == 201
    token = picked.json["id"]
    assert (picked.json["name"], picked.json["size"]) == ("film.mkv", 200)

    # Previewing is for the owner alone: no visitor sees or streams it yet.
    assert visitor.get("/api/watch").json == {"files": []}
    assert visitor.get(f"/api/watch/{token}").status_code == 404
    assert (
        owner.get(f"/api/watch/{token}", headers={"Range": "bytes=10-19"}).data
        == film.read_bytes()[10:20]
    )
    assert owner.get("/api/watch").json["files"] == []
    assert [f["id"] for f in owner.get("/api/watch?all=1").json["files"]] == [token]
    assert visitor.get("/api/watch?all=1").json == {"files": []}  # only the owner sees the unshared

    assert visitor.post(f"/api/watch/{token}/share").status_code == 403
    assert owner.post(f"/api/watch/{token}/share").status_code == 200
    (listed,) = visitor.get("/api/watch").json["files"]
    assert listed["name"] == "film.mkv"
    assert visitor.get(listed["url"], headers={"Range": "bytes=0-4"}).status_code == 206

    assert owner.post("/api/watch/pick").json == {"canceled": True}
    assert owner.post("/api/watch/pick").status_code == 400  # a text file

    stopped = owner.delete(f"/api/watch/{token}")
    assert stopped.status_code == 200
    assert visitor.get(f"/api/watch/{token}").status_code == 404

    # A video that went away is no longer offered.
    film.unlink()
    assert owner.get("/api/watch?all=1").json["files"] == []


def test_picker_commands_name_the_systems_own_dialog() -> None:
    assert picker.command("darwin")[0] == "osascript"
    assert picker.command("win32")[0] == "powershell"
    assert picker.available("darwin")
    assert picker.available("win32")


def test_the_picker_reads_a_name_that_isnt_ascii(monkeypatch: pytest.MonkeyPatch) -> None:
    done = subprocess.CompletedProcess([], 0, stdout="\ufeffC:\\Видео\\फिल्म.mp4\r\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: done)
    assert picker.pick_video("win32") == Path("C:\\Видео\\फिल्म.mp4")
    done.returncode = 1  # the dialog was closed
    assert picker.pick_video("win32") is None


# ------------------------------------------------------- between paired apps


def two_apps(make_node: NodeFactory) -> tuple[Node, Node, Client, Client]:
    a, b = make_node("Mac"), make_node("Phone")
    pair(a, b)
    return a, b, owner(a), owner(b)


def share_film(node: Node, data: bytes, name: str = "film.mp4") -> Path:
    path = Path(node.config.storage_dir) / name
    path.write_bytes(data)
    status, answer = owner(node)("POST", "/api/watch", {"name": name})
    assert status == 201, answer
    return path


def nearby(client: Client) -> list[dict[str, Any]]:
    return client("GET", "/api/watch")[1]["nearby"]  # type: ignore[no-any-return]


def play(client: Client, url: str, span: str = "") -> tuple[int, bytes, dict[str, str]]:
    request = urllib.request.Request(client.base + url, headers={"Range": span} if span else {})
    try:
        with urllib.request.urlopen(request, timeout=10) as res:
            return res.status, res.read(), dict(res.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def test_a_paired_app_lists_and_plays_without_keeping_a_copy(
    make_node: NodeFactory, tap: Tap
) -> None:
    a, b, _, phone = two_apps(make_node)
    film = os.urandom(1_000_000)
    share_film(a, film)
    tap.sent[a.port].clear()  # from here on, only the phone's app talks to the Mac's
    (video,) = wait_for(lambda: nearby(phone), timeout=3)  # told at once, not at the next hello
    assert (video["name"], video["size"], video["from"]["name"]) == ("film.mp4", len(film), "Mac")

    status, body, headers = play(phone, video["url"])
    assert (status, body == film, headers["Accept-Ranges"]) == (200, True, "bytes")
    assert headers["Content-Type"] == "video/mp4"
    edge = 64 * 1024
    for start, stop in [(0, 1), (edge - 1, edge + 1), (edge, 2 * edge), (300_001, 700_123), (999_990, 1_000_000)]:  # fmt: skip
        status, body, headers = play(phone, video["url"], f"bytes={start}-{stop - 1}")
        assert (status, body == film[start:stop]) == (206, True), (start, stop)
        assert headers["Content-Range"] == f"bytes {start}-{stop - 1}/{len(film)}"
    assert play(phone, video["url"], "bytes=-5")[1] == film[-5:]
    saved = play(phone, video["url"] + "?save=1")  # Android names a saved copy from this header
    assert saved[1] == film
    assert saved[2]["Content-Disposition"] == "attachment; filename=film.mp4"
    assert play(phone, video["url"], "bytes=999999-")[1] == film[-1:]
    assert play(phone, video["url"], "bytes=1000000-")[0] == 416
    # What was asked for isn't on the network in the clear, and nothing is kept on the phone.
    assert video["id"].encode() not in tap.to(a)
    assert b"film.mp4" not in tap.to(a)
    kept = [f for f in Path(b.config.storage_dir).rglob("*") if f.is_file()]
    assert sum(f.stat().st_size for f in kept) < 100_000  # its own settings and keys


def test_watching_a_video_counts_as_a_busy_link(make_node: NodeFactory) -> None:
    """A busy link answers late, however fast it is: neither side calls it slow."""
    a, b, _, phone = two_apps(make_node)
    share_film(a, os.urandom(100_000))
    (video,) = wait_for(lambda: nearby(phone), timeout=3)
    for mesh, other in [(a.mesh, b.mesh), (b.mesh, a.mesh)]:
        peer, ask = mesh._peers[other.id], mesh._http

        def late(*args: Any, ask: Any = ask, **kw: Any) -> Any:
            time.sleep(0.2)
            return ask(*args, **kw)

        mesh._http = late  # type: ignore[method-assign]
        assert play(phone, video["url"])[0] == 200
        assert mesh._hello(peer)
        assert peer.slow_since == 0.0
        mesh.watch.moved = 0.0  # the same late answer with nothing playing
        assert mesh._hello(peer)
        assert peer.slow_since > 0.0


def test_what_crosses_the_network_is_sealed(make_node: NodeFactory) -> None:
    a, b, _, phone = two_apps(make_node)
    film = b"a very recognisable film " * 20_000
    share_film(a, film)
    (video,) = wait_for(lambda: nearby(phone))
    peer = b.mesh.paired_online()[0]
    conn, res, _, _ = b.mesh.watch._ask(peer, {})
    listing = res.read()
    conn.close()
    assert b"film" not in listing
    keys = set()
    ask = {"id": video["id"], "start": 0, "stop": len(film), "size": len(film)}
    for _ in range(2):  # the same part twice: never the same key, so never a nonce used twice
        conn, res, key, _ = b.mesh.watch._ask(peer, ask)
        body = res.read()
        conn.close()
        keys.add(key)
        assert b"recognisable" not in body
        assert len(body) == len(film) + 16 * 8  # a tag for each 64 KiB record
    assert len(keys) == 2


def test_only_paired_apps_are_answered(make_node: NodeFactory) -> None:
    a, _, mac, phone = two_apps(make_node)
    share_film(a, b"x" * 1000)
    (video,) = wait_for(lambda: nearby(phone))
    stranger = make_node("Stranger")
    connect(stranger, a)
    status, data = owner(stranger)("GET", "/api/watch")
    assert (status, data["nearby"]) == (200, [])
    path = "/api/p2p/v1/watch"
    assert mac("POST", path, {"enc": {}})[0] == 403  # unsigned, even from this computer
    forged = {"X-OT-From": a.mesh.id, "X-OT-Auth": "1:00"}
    assert mac("POST", path, {"enc": {}}, headers=forged)[0] == 403
    # What /info tells everyone: that something changed, never what.
    assert "film" not in json.dumps(mac("GET", "/api/p2p/v1/info")[1])
    assert play(owner(stranger), video["url"])[0] == 404


def test_stopping_or_unpairing_takes_it_away(make_node: NodeFactory) -> None:
    a, _, mac, phone = two_apps(make_node)
    share_film(a, b"x" * 1000)
    (video,) = wait_for(lambda: nearby(phone))
    assert mac("DELETE", f"/api/watch/{video['id']}")[0] == 200
    wait_for(lambda: not nearby(phone), timeout=3)
    assert play(phone, video["url"])[0] == 404

    film = share_film(a, b"y" * 1000, "second.mp4")
    (video,) = wait_for(lambda: nearby(phone))
    film.unlink()  # gone behind the app's back
    assert play(phone, video["url"])[0] == 404

    share_film(a, b"z" * 1000, "third.mp4")
    wait_for(lambda: [f["name"] for f in nearby(phone)] == ["third.mp4"])
    assert phone("DELETE", f"/api/pairs/{a.mesh.id}")[0] == 200
    assert nearby(phone) == []


def test_a_stream_ends_when_sharing_stops(make_node: NodeFactory) -> None:
    a, _, mac, phone = two_apps(make_node)
    size = 60_000_000  # more than the network's own buffers hold
    share_film(a, bytes(size))
    (video,) = wait_for(lambda: nearby(phone))
    with urllib.request.urlopen(phone.base + video["url"], timeout=10) as res:
        assert len(res.read(100_000)) == 100_000
        mac("DELETE", f"/api/watch/{video['id']}")
        got = 100_000
        with contextlib.suppress(OSError, http.client.IncompleteRead):
            while part := res.read(1 << 20):
                got += len(part)
    assert got < size


def test_playing_works_after_the_sharer_restarts(make_node: NodeFactory) -> None:
    """Its key for the handshake is a new one each run: the viewer fetches it and asks again."""
    a, b, _, phone = two_apps(make_node)
    share_film(a, b"x" * 1000)
    (video,) = wait_for(lambda: nearby(phone))
    b.mesh.paired_online()[0].kx = filecrypt.new_kx()[1].hex()  # what an earlier run had
    assert play(phone, video["url"])[:2] == (200, b"x" * 1000)


@pytest.mark.skipif(not hasattr(os, "pread"), reason="Android only (a file descriptor)")
def test_a_video_from_androids_picker_plays_from_its_descriptor(
    make_node: NodeFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone, _, client, mac = two_apps(make_node)
    monkeypatch.setattr(android, "_node", phone)
    film = os.urandom(700_000)
    (tmp_path / "gallery").write_bytes(film)
    fd = os.open(tmp_path / "gallery", os.O_RDONLY)
    picked = json.loads(android.watch_pick(fd, "VID_0001.mp4"))
    assert nearby(mac) == []  # not until it's shared
    assert play(client, picked["url"], "bytes=5-9")[:2] == (206, film[5:10])
    assert client("POST", f"/api/watch/{picked['id']}/share")[0] == 200
    (video,) = wait_for(lambda: nearby(mac))
    assert play(mac, video["url"])[1] == film
    share = phone.mesh.watch.get(picked["id"])
    client("DELETE", f"/api/watch/{picked['id']}")
    assert share is not None
    assert share.fd == -1  # let go of
    fd = os.open(tmp_path / "gallery", os.O_RDONLY)
    assert json.loads(android.watch_pick(fd, "notes.txt")) == {"error": "not_a_video"}
