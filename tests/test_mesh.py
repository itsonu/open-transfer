"""Nearby devices end to end: real nodes talking HTTP (and multicast) to each other."""

from __future__ import annotations

import hashlib
import http.cookiejar
import http.server
import json
import os
import random
import socket
import struct
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from open_transfer import network
from open_transfer.node import Node
from tests.conftest import NodeFactory

Json = dict[str, Any]


class Client:
    """A tiny HTTP client with cookies (one per simulated browser)."""

    def __init__(self, base: str) -> None:
        self.base = base
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def __call__(
        self,
        method: str,
        path: str,
        body: Json | None = None,
        data: bytes | None = None,
        raw: bool = False,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, Any]:
        headers = {"Accept": "application/json", **(headers or {})}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        elif data is not None:
            headers["Content-Type"] = "application/octet-stream"
        if method != "GET":
            headers["Origin"] = self.base  # like a browser on this page
        request = urllib.request.Request(
            self.base + path, data=data, method=method, headers=headers
        )
        try:
            with self._opener.open(request, timeout=30) as res:
                payload = res.read()
                return res.status, payload if raw else json.loads(payload or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def state(self) -> Json:
        status, data = self("GET", "/api/state")
        assert status == 200, data
        return data  # type: ignore[no-any-return]


def wait_for(check: Callable[[], Any], timeout: float = 10.0, interval: float = 0.1) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        result = check()
        if result:
            return result
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for condition")
        time.sleep(interval)


def owner(node: Node) -> Client:
    return Client(node.local_url)


def device_id(client: Client, name: str) -> str:
    def find() -> str | None:
        for device in client.state()["devices"]:
            if device["name"] == name and device["online"]:
                return str(device["id"])
        return None

    return str(wait_for(find))


def show_code(node: Node) -> str:
    """Open Add device on ``node``, as its owner would, and read the code it shows."""
    status, data = owner(node)("POST", "/api/pair/open")
    assert status == 200, data
    return str(data["code"])


def connect(a: Node, b: Node) -> None:
    status, data = owner(a)("POST", "/api/devices", {"address": f"127.0.0.1:{b.port}"})
    assert status == 200, data


def incoming(client: Client, state: str = "pending") -> Json:
    def find() -> Json | None:
        for item in client.state()["incoming"]:
            if item["state"] == state:
                return item  # type: ignore[no-any-return]
        return None

    return wait_for(find)  # type: ignore[no-any-return]


def target_states(client: Client, job_id: str) -> dict[str, str]:
    for job in client.state()["outgoing"]:
        if job["id"] == job_id:
            return {t["name"]: t["state"] for t in job["targets"]}
    return {}


def send(client: Client, to: list[str], files: list[tuple[str, bytes]]) -> str:
    status, data = client(
        "POST", "/api/send", {"to": to, "files": [{"name": n, "size": len(b)} for n, b in files]}
    )
    assert status == 201, data
    return str(data["job"]["id"])


def upload(client: Client, job_id: str, index: int, payload: bytes) -> tuple[int, Any]:
    return client("PUT", f"/api/send/{job_id}/files/{index}", data=payload)


def lan_ip() -> str:
    ip = network.primary_ip()
    if not ip:
        pytest.skip("needs a non-loopback network interface")
    return ip


def multicast_works(port: int) -> bool:
    group = "239.255.77.77"
    try:
        rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        rx.bind(("", port))
        rx.setsockopt(
            socket.IPPROTO_IP,
            socket.IP_ADD_MEMBERSHIP,
            struct.pack("4s4s", socket.inet_aton(group), socket.inet_aton("0.0.0.0")),
        )
        rx.settimeout(1.0)
        tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        tx.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        tx.sendto(b"probe", (group, port))
        return rx.recv(16) == b"probe"
    except OSError:
        return False
    finally:
        for sock in ("rx", "tx"):
            if sock in locals():
                locals()[sock].close()


# ------------------------------------------------------------------ owner ↔ owner


def test_send_to_one_device_after_accepting(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(a, b)
    alice, bob = owner(a), owner(b)
    payload = os.urandom(3_000_000)
    job = send(alice, [device_id(alice, "Bravo")], [("holiday.mov", payload)])

    offer = incoming(bob)
    assert offer["from"]["name"] == "Alpha"
    assert offer["files"][0] == {**offer["files"][0], "name": "holiday.mov", "size": len(payload)}
    wait_for(lambda: target_states(alice, job) == {"Bravo": "waiting"})
    assert bob("POST", f"/api/incoming/{offer['id']}/accept")[0] == 200
    wait_for(lambda: target_states(alice, job) == {"Bravo": "accepted"})

    status, result = upload(alice, job, 0, payload)
    assert status == 200, result
    assert all(t["ok"] for t in result["targets"].values())
    assert (Path(b.config.storage_dir) / "holiday.mov").read_bytes() == payload
    wait_for(lambda: target_states(alice, job) == {"Bravo": "done"})
    assert incoming(bob, "done")["received"] == len(payload)


def test_big_file_reaches_another_device_in_chunks(make_node: NodeFactory) -> None:
    # Over CHUNK_THRESHOLD the browser uploads in pieces and the app forwards
    # them to the other app in pieces too.
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(a, b)
    alice, bob = owner(a), owner(b)
    payload = os.urandom(5_000_000)
    job = send(alice, [device_id(alice, "Bravo")], [("film.mp4", payload)])
    offer = incoming(bob)
    assert bob("POST", f"/api/incoming/{offer['id']}/accept")[0] == 200
    wait_for(lambda: target_states(alice, job) == {"Bravo": "accepted"})

    piece = 2 * 1024 * 1024
    for start in range(0, len(payload), piece):
        chunk = payload[start : start + piece]
        status, result = alice(
            "PUT",
            f"/api/send/{job}/files/0",
            data=chunk,
            headers={
                "Content-Range": f"bytes {start}-{start + len(chunk) - 1}/{len(payload)}",
                "X-Upload-Id": "upload1",
            },
        )
        last = start + len(chunk) == len(payload)
        assert status in ({200, 201} if last else {308}), result  # 308: send the next piece
    assert all(t["ok"] for t in result["targets"].values()), result
    assert (Path(b.config.storage_dir) / "film.mp4").read_bytes() == payload
    wait_for(lambda: target_states(alice, job) == {"Bravo": "done"})


def send_in_chunks(client: Client, job: str, payload: bytes, upload_id: str, index: int = 0) -> Any:
    piece = 2 * 1024 * 1024
    result: Any = None
    for start in range(0, len(payload), piece):
        chunk = payload[start : start + piece]
        status, result = client(
            "PUT",
            f"/api/send/{job}/files/{index}",
            data=chunk,
            headers={
                "Content-Range": f"bytes {start}-{start + len(chunk) - 1}/{len(payload)}",
                "X-Upload-Id": upload_id,
            },
        )
        last = start + len(chunk) == len(payload)
        assert status in ({200, 201} if last else {308}), result
    return result


def test_progress_counts_every_big_file_so_far(make_node: NodeFactory) -> None:
    # Seen on a phone: after a few big files the sender read "57 MB of 2.4 GB"
    # with 600 MB already on the Mac, as each big file restarted the count.
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(a, b)
    alice, bob = owner(a), owner(b)
    first, second = os.urandom(5_000_000), os.urandom(5_000_000)
    job = send(
        alice, [device_id(alice, "Bravo")], [("a.mp4", first), ("b.mp4", second), ("c.txt", b"end")]
    )
    assert bob("POST", f"/api/incoming/{incoming(bob)['id']}/accept")[0] == 200
    wait_for(lambda: target_states(alice, job) == {"Bravo": "accepted"})
    send_in_chunks(alice, job, first, "u-first", 0)
    send_in_chunks(alice, job, second, "u-second", 1)
    sent = next(j for j in alice.state()["outgoing"] if j["id"] == job)["targets"][0]["sent"]
    assert sent == len(first) + len(second)


def test_resuming_a_finished_chunked_send_does_not_start_over(make_node: NodeFactory) -> None:
    # Paused right at the end: the last pieces still arrived and the file was
    # delivered. Resume must learn that, not upload everything again.
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(a, b)
    alice, bob = owner(a), owner(b)
    payload = os.urandom(5_000_000)
    job = send(alice, [device_id(alice, "Bravo")], [("film.mp4", payload)])
    offer = incoming(bob)
    assert bob("POST", f"/api/incoming/{offer['id']}/accept")[0] == 200
    wait_for(lambda: target_states(alice, job) == {"Bravo": "accepted"})
    send_in_chunks(alice, job, payload, "upload1")
    wait_for(lambda: target_states(alice, job) == {"Bravo": "done"})

    status, state = alice("GET", f"/api/send/{job}/files/0/status?upload_id=upload1")
    assert status == 200, state
    assert state["received"] == state["total"] == len(payload)
    assert state["done"] is True

    # A browser that still re-sends a piece gets the finished result back.
    tail = len(payload) - len(payload) % (2 * 1024 * 1024)
    status, again = alice(
        "PUT",
        f"/api/send/{job}/files/0",
        data=payload[tail:],
        headers={
            "Content-Range": f"bytes {tail}-{len(payload) - 1}/{len(payload)}",
            "X-Upload-Id": "upload1",
        },
    )
    assert status in {200, 201}, again
    assert again["done"] is True
    assert sorted(p.name for p in Path(b.config.storage_dir).iterdir() if p.is_file()) == [
        "film.mp4"
    ]


def test_declined_offer_sends_nothing(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(a, b)
    alice, bob = owner(a), owner(b)
    job = send(alice, [device_id(alice, "Bravo")], [("secret.txt", b"nope")])
    offer = incoming(bob)
    bob("POST", f"/api/incoming/{offer['id']}/decline")
    wait_for(lambda: target_states(alice, job) == {"Bravo": "declined"})
    status, data = upload(alice, job, 0, b"nope")
    assert status == 409
    assert data["error"]["code"] == "no_receivers"
    assert not (Path(b.config.storage_dir) / "secret.txt").exists()


def test_upload_waits_until_receivers_answer(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(a, b)
    alice = owner(a)
    job = send(alice, [device_id(alice, "Bravo")], [("a.txt", b"x")])
    incoming(owner(b))
    status, data = upload(alice, job, 0, b"x")
    assert status == 409
    assert data["error"]["code"] == "waiting"


def test_one_upload_reaches_many_devices(make_node: NodeFactory) -> None:
    a = make_node("Alpha")
    others = [make_node(name) for name in ("Bravo", "Charlie", "Delta")]
    for node in others:
        connect(a, node)
    alice = owner(a)
    ids = [device_id(alice, n.mesh.identity.name) for n in others]
    files = [("one.bin", os.urandom(1_500_000)), ("two.txt", b"second file")]
    job = send(alice, ids, files)
    for node in others:
        offer = incoming(owner(node))
        owner(node)("POST", f"/api/incoming/{offer['id']}/accept")
    wait_for(lambda: set(target_states(alice, job).values()) == {"accepted"})
    for index, (_, payload) in enumerate(files):
        status, result = upload(alice, job, index, payload)
        assert status == 200
        assert len(result["targets"]) == 3
        assert all(t["ok"] for t in result["targets"].values())
    for node in others:
        root = Path(node.config.storage_dir)
        for name, payload in files:
            assert (
                hashlib.sha256((root / name).read_bytes()).digest()
                == hashlib.sha256(payload).digest()
            )
    wait_for(lambda: set(target_states(alice, job).values()) == {"done"})


def test_partial_group_one_declines_others_receive(make_node: NodeFactory) -> None:
    a, b, c = make_node("Alpha"), make_node("Bravo"), make_node("Charlie")
    connect(a, b)
    connect(a, c)
    alice = owner(a)
    job = send(alice, [device_id(alice, "Bravo"), device_id(alice, "Charlie")], [("f.txt", b"hi")])
    owner(b)("POST", f"/api/incoming/{incoming(owner(b))['id']}/accept")
    owner(c)("POST", f"/api/incoming/{incoming(owner(c))['id']}/decline")
    wait_for(lambda: target_states(alice, job) == {"Bravo": "accepted", "Charlie": "declined"})
    status, result = upload(alice, job, 0, b"hi")
    assert status == 200
    assert list(result["targets"]) == [device_id(alice, "Bravo")]
    assert (Path(b.config.storage_dir) / "f.txt").exists()
    assert not (Path(c.config.storage_dir) / "f.txt").exists()


def test_receiver_can_cancel_mid_transfer(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(a, b)
    alice, bob = owner(a), owner(b)
    job = send(alice, [device_id(alice, "Bravo")], [("big.bin", b"x" * 10)])
    offer = incoming(bob)
    bob("POST", f"/api/incoming/{offer['id']}/accept")
    wait_for(lambda: target_states(alice, job) == {"Bravo": "accepted"})
    assert bob("DELETE", f"/api/incoming/{offer['id']}")[0] == 200
    status, result = upload(alice, job, 0, b"x" * 10)
    assert status == 200
    assert not result["targets"][device_id(alice, "Bravo")]["ok"]
    assert not (Path(b.config.storage_dir) / "big.bin").exists()
    wait_for(lambda: target_states(alice, job) == {"Bravo": "canceled"})


def test_sender_can_cancel_before_upload(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(a, b)
    alice, bob = owner(a), owner(b)
    job = send(alice, [device_id(alice, "Bravo")], [("a.txt", b"x")])
    offer = incoming(bob)
    assert alice("DELETE", f"/api/send/{job}")[0] == 200
    wait_for(
        lambda: any(
            i["id"] == offer["id"] and i["state"] == "canceled" for i in bob.state()["incoming"]
        )
    )
    assert bob("POST", f"/api/incoming/{offer['id']}/accept")[0] == 409


def test_offer_to_offline_device_fails_cleanly(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(a, b)
    alice = owner(a)
    bravo = device_id(alice, "Bravo")
    b.stop()
    job = send(alice, [bravo], [("a.txt", b"x")])
    wait_for(lambda: target_states(alice, job) == {"Bravo": "failed"})


def test_an_answer_that_is_not_http_fails_cleanly(make_node: NodeFactory) -> None:
    """Something else took the device's address: the send used to say "offering" for good."""
    a, b = make_node("Alpha"), make_node("Bravo")
    alice = owner(a)
    info = {**owner(b)("GET", "/api/p2p/v1/info")[1], "id": "d-" + "ab" * 12, "name": "Odd"}

    class Odd(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path.endswith("/offers"):
                self.wfile.write(b"this is not http\r\n\r\n")
                return
            body = json.dumps({**info, "port": server.server_port}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Odd) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            address = f"127.0.0.1:{server.server_port}"
            assert alice("POST", "/api/devices", {"address": address})[0] == 200
            job = send(alice, [str(info["id"])], [("a.txt", b"x")])
            wait_for(lambda: target_states(alice, job) == {"Odd": "failed"})
        finally:
            server.shutdown()


def test_an_address_with_a_line_break_gets_a_clear_answer(make_node: NodeFactory) -> None:
    status, data = owner(make_node("Alpha"))("POST", "/api/devices", {"address": "127.0.0.1\n:9"})
    assert (status, data["error"]["code"]) == (400, "bad_address")


def test_sizes_must_match_the_offer(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(a, b)
    alice, bob = owner(a), owner(b)
    job = send(alice, [device_id(alice, "Bravo")], [("a.txt", b"12345")])
    bob("POST", f"/api/incoming/{incoming(bob)['id']}/accept")
    wait_for(lambda: target_states(alice, job) == {"Bravo": "accepted"})
    status, data = upload(alice, job, 0, b"123")
    assert status == 400
    assert data["error"]["code"] == "size_mismatch"


def test_paired_only_refuses_strangers(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo", paired_only=True)
    connect(a, b)
    alice = owner(a)
    job = send(alice, [device_id(alice, "Bravo")], [("a.txt", b"x")])
    wait_for(lambda: target_states(alice, job) == {"Bravo": "declined"})
    assert not owner(b).state()["incoming"]


def test_not_enough_space_is_declined_up_front(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo", max_upload_size=10)
    connect(a, b)
    alice = owner(a)
    job = send(alice, [device_id(alice, "Bravo")], [("a.bin", b"x" * 11)])
    wait_for(lambda: target_states(alice, job) == {"Bravo": "declined"})
    (target,) = next(j for j in alice.state()["outgoing"] if j["id"] == job)["targets"]
    assert target["reason"] == "A file is larger than this device accepts."


# ---------------------------------------------------------------------- pairing


def test_pairing_by_code_and_address_auto_accepts(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    alice, bob = owner(a), owner(b)
    code = show_code(b)
    status, data = alice("POST", "/api/pair", {"code": code, "address": f"127.0.0.1:{b.port}"})
    assert status == 200, data
    assert data["device"]["name"] == "Bravo"
    assert bob.state()["pairing"]["code"] != code  # each code works once
    devices = {d["name"]: d for d in alice.state()["devices"]}
    assert devices["Bravo"]["paired"] is True
    wait_for(lambda: any(d["name"] == "Alpha" and d["paired"] for d in bob.state()["devices"]))

    job = send(alice, [devices["Bravo"]["id"]], [("auto.txt", b"trusted")])
    wait_for(lambda: target_states(alice, job) == {"Bravo": "accepted"})
    assert upload(alice, job, 0, b"trusted")[0] == 200
    assert (Path(b.config.storage_dir) / "auto.txt").read_bytes() == b"trusted"
    # …and in the other direction too.
    job = send(bob, [device_id(bob, "Alpha")], [("back.txt", b"hi")])
    wait_for(lambda: target_states(bob, job) == {"Alpha": "accepted"})


def test_wrong_pairing_code_is_rejected_and_rate_limited(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    alice = owner(a)
    real = show_code(b)
    wrong = f"{(int(real) + 1) % 10**6:06d}"
    codes = []
    for _ in range(6):
        status, _ = alice("POST", "/api/pair", {"code": wrong, "address": f"127.0.0.1:{b.port}"})
        codes.append(status)
    assert codes[:5] == [403] * 5
    assert codes[5] == 429
    assert not any(d["paired"] for d in alice.state()["devices"])


def test_a_code_works_only_while_add_device_is_open(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    alice, bob = owner(a), owner(b)
    code = bob.state()["pairing"]["code"]  # shown nowhere: the screen is closed
    status, data = alice("POST", "/api/pair", {"code": code, "address": f"127.0.0.1:{b.port}"})
    assert status == 409, data
    assert data["error"]["code"] == "pairing_not_open"
    phone = Client(f"http://{lan_ip()}:{b.port}")
    phone("GET", f"/?pair={code}", raw=True)
    assert phone.state()["me"]["paired"] is False  # nor does a scanned QR

    code = show_code(b)
    assert bob("POST", "/api/pair/close")[0] == 200
    status, data = alice("POST", "/api/pair", {"code": code, "address": f"127.0.0.1:{b.port}"})
    assert status == 409, data


def test_pairing_never_puts_the_code_where_it_can_be_checked(
    make_node: NodeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Someone on the Wi-Fi sees every pairing message. Nothing in them lets them
    test a guess offline, not even the right one: SRP, not a hash of the code."""
    from open_transfer import srp

    a, b = make_node("Alpha"), make_node("Bravo")
    sent: list[tuple[str, Any, Any]] = []
    real = a.mesh._http

    def spy(peer: Any, method: str, path: str, **kw: Any) -> tuple[int, dict[str, Any]]:
        status, data = real(peer, method, path, **kw)
        sent.append((path, kw.get("body"), data))
        return status, data

    monkeypatch.setattr(a.mesh, "_http", spy)
    code = show_code(b)
    status, data = owner(a)("POST", "/api/pair", {"code": code, "address": f"127.0.0.1:{b.port}"})
    assert status == 200, data
    wire = json.dumps(sent)
    assert code not in wire
    (_, _, begun), (_, proved, _) = [m for m in sent if "/pair/" in m[0]]
    # The eavesdropper knows the right code and replays the exchange: no match.
    guess = srp.Client(f"{b.mesh.id}|{a.mesh.id}", code)
    m1 = guess.respond(bytes.fromhex(begun["salt"]), int(begun["b"], 16))
    assert m1.hex() != proved["m1"]


def test_pairing_by_code_alone_finds_the_device_showing_it(make_node: NodeFactory) -> None:
    """No multicast needed, and no code hint sent: every nearby device is asked
    whether Add device is open, and only that one is tried."""
    a, b, c = make_node("Alpha"), make_node("Bravo"), make_node("Charlie")
    connect(a, b)
    connect(a, c)
    code = show_code(c)
    status, data = owner(a)("POST", "/api/pair", {"code": code})
    assert status == 200, data
    assert data["device"]["name"] == "Charlie"
    assert not any(d["paired"] for d in owner(b).state()["devices"])
    assert b.mesh._pair_failures == 0  # Bravo was never tried


def test_pairing_with_an_older_app_says_to_update_it(
    make_node: NodeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    real = a.mesh._http

    def old_app(peer: Any, method: str, path: str, **kw: Any) -> tuple[int, dict[str, Any]]:
        if path.endswith("/pair/begin"):
            return 404, {"error": {"code": "not_found", "message": "Not found."}}
        return real(peer, method, path, **kw)

    monkeypatch.setattr(a.mesh, "_http", old_app)
    code = show_code(b)
    status, data = owner(a)("POST", "/api/pair", {"code": code, "address": f"127.0.0.1:{b.port}"})
    assert status == 409, data
    assert data["error"]["code"] == "update_needed"
    assert "Bravo" in data["error"]["message"]


def test_unpair_removes_trust(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    alice = owner(a)
    code = show_code(b)
    alice("POST", "/api/pair", {"code": code, "address": f"127.0.0.1:{b.port}"})
    bravo = device_id(alice, "Bravo")
    assert alice("DELETE", f"/api/pairs/{bravo}")[0] == 200
    assert not {d["id"]: d for d in alice.state()["devices"]}[bravo]["paired"]


def test_forged_signature_is_not_trusted(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo", encrypted_only=False)  # a plain offer reaches it
    alice = owner(a)
    code = show_code(b)
    alice("POST", "/api/pair", {"code": code, "address": f"127.0.0.1:{b.port}"})
    # Someone else claims to be Alpha but can't sign with the pairing key.
    forged = {
        "from": {"id": a.mesh.id, "name": "Alpha", "port": a.port},
        "origin": {"id": a.mesh.id, "name": "Alpha"},
        "to": b.mesh.id,
        "files": [{"name": "evil.exe", "size": 3}],
    }
    request = urllib.request.Request(
        f"{b.local_url}/api/p2p/v1/offers",
        data=json.dumps(forged).encode(),
        method="POST",
        headers={"Content-Type": "application/json", "X-OT-From": a.mesh.id, "X-OT-Auth": "1:00"},
    )
    with urllib.request.urlopen(request, timeout=5) as res:
        assert json.loads(res.read())["state"] == "pending"  # asks instead of auto-accepting


# ------------------------------------------------------------------ browsers


def visitor(node: Node, name: str, form: str = "phone", platform: str = "android") -> Client:
    client = Client(f"http://{lan_ip()}:{node.port}")
    status, _ = client("POST", "/api/me", {"name": name, "form": form, "platform": platform})
    assert status == 200
    return client


def test_browser_visitor_sends_through_its_app_to_another_app(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(a, b)
    phone = visitor(a, "Pixel 8")
    me = phone.state()["me"]
    assert me["kind"] == "visitor"
    names = {d["name"]: d for d in phone.state()["devices"]}
    assert names["Alpha"]["host"] is True
    job = send(phone, [names["Bravo"]["id"]], [("photo.jpg", b"jpegdata")])
    offer = incoming(owner(b))
    assert offer["from"]["name"] == "Pixel 8"
    assert offer["from"]["via_name"] == "Alpha"
    owner(b)("POST", f"/api/incoming/{offer['id']}/accept")
    wait_for(lambda: target_states(phone, job) == {"Bravo": "accepted"})
    assert upload(phone, job, 0, b"jpegdata")[0] == 200
    assert (Path(b.config.storage_dir) / "photo.jpg").read_bytes() == b"jpegdata"
    assert not (Path(a.config.storage_dir) / "photo.jpg").exists()  # relayed, not stored


def test_app_sends_to_a_browser_visitor_of_another_app(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(b, a)
    phone = visitor(a, "Galaxy Tab", form="tablet")
    bob = owner(b)
    tab = device_id(bob, "Galaxy Tab")  # learned from Alpha's hello
    job = send(bob, [tab], [("report.pdf", b"%PDF-1.7")])
    offer = incoming(phone)
    assert offer["from"]["name"] == "Bravo"
    phone("POST", f"/api/incoming/{offer['id']}/accept")
    wait_for(lambda: target_states(bob, job) == {"Galaxy Tab": "accepted"})
    assert upload(bob, job, 0, b"%PDF-1.7")[0] == 200
    inbox = phone.state()["inbox"]
    assert [f["name"] for f in inbox] == ["report.pdf"]
    status, body = phone("GET", "/api/inbox/files/report.pdf", raw=True)
    assert (status, body) == (200, b"%PDF-1.7")
    # The app's owner folder never sees a visitor's inbox.
    assert not (Path(a.config.storage_dir) / "report.pdf").exists()


def test_browsers_on_the_same_app_send_to_each_other(make_node: NodeFactory) -> None:
    a = make_node("Alpha")
    phone, tablet = visitor(a, "Phone"), visitor(a, "Tablet", form="tablet")
    job = send(phone, [device_id(phone, "Tablet")], [("note.txt", b"hey")])
    offer = incoming(tablet)
    tablet("POST", f"/api/incoming/{offer['id']}/accept")
    wait_for(lambda: target_states(phone, job) == {"Tablet": "accepted"})
    assert upload(phone, job, 0, b"hey")[0] == 200
    assert tablet("GET", "/api/inbox/files/note.txt", raw=True) == (200, b"hey")
    # Only the recipient can read its inbox.
    assert phone("GET", "/api/inbox/files/note.txt")[0] == 404


def test_visitor_sends_to_the_app_owner(make_node: NodeFactory) -> None:
    a = make_node("Alpha")
    phone = visitor(a, "Phone")
    job = send(phone, [a.mesh.id], [("selfie.jpg", b"img")])
    offer = incoming(owner(a))
    owner(a)("POST", f"/api/incoming/{offer['id']}/accept")
    wait_for(lambda: target_states(phone, job) == {"Alpha": "accepted"})
    assert upload(phone, job, 0, b"img")[0] == 200
    assert (Path(a.config.storage_dir) / "selfie.jpg").read_bytes() == b"img"


def test_the_owner_sees_a_visitors_big_file_arriving(make_node: NodeFactory) -> None:
    # A 35 GB file from a Windows browser read "Waiting for Windows PC…" on the Mac
    # for its whole upload: the pieces wait in the app until the last one is in.
    a = make_node("Alpha")
    pc = visitor(a, "Windows PC", form="computer", platform="windows")
    payload = os.urandom(5_000_000)
    job = send(pc, [a.mesh.id], [("film.mkv", payload)])
    offer = incoming(owner(a))
    owner(a)("POST", f"/api/incoming/{offer['id']}/accept")
    wait_for(lambda: target_states(pc, job) == {"Alpha": "accepted"})
    piece = payload[: 2 * 1024 * 1024]
    status, _ = pc(
        "PUT",
        f"/api/send/{job}/files/0",
        data=piece,
        headers={
            "Content-Range": f"bytes 0-{len(piece) - 1}/{len(payload)}",
            "X-Upload-Id": "u-pc",
        },
    )
    assert status == 308
    arriving = next(s for s in owner(a).state()["incoming"] if s["id"] == offer["id"])
    assert arriving["received"] == len(piece)
    assert arriving["files"][0]["received"] == len(piece)
    # And the browser's own readout: it showed "0 bytes of 35 GB" while sending.
    sending = next(j for j in pc.state()["outgoing"] if j["id"] == job)
    assert sending["targets"][0]["sent"] == len(piece)


def test_visitor_paired_by_qr_code_is_auto_accepted(make_node: NodeFactory) -> None:
    a = make_node("Alpha")
    code = show_code(a)
    phone = Client(f"http://{lan_ip()}:{a.port}")
    phone("GET", f"/?pair={code}", raw=True)
    assert phone.state()["me"]["paired"] is True
    job = send(phone, [a.mesh.id], [("x.txt", b"x")])
    wait_for(lambda: target_states(phone, job) == {"Alpha": "accepted"})


def test_visitors_cannot_use_owner_controls_or_browse(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    phone = visitor(a, "Phone")
    assert "pairing" not in phone.state()
    assert phone("POST", "/api/pair", {"code": "123456"})[0] == 403
    assert phone("POST", "/api/devices", {"address": f"127.0.0.1:{b.port}"})[0] == 403
    assert phone("GET", "/api/files")[0] == 403
    assert phone("GET", "/api/pair/qr.svg")[0] == 403


def test_visitor_cannot_answer_someone_elses_offer(make_node: NodeFactory) -> None:
    a = make_node("Alpha")
    phone, other = visitor(a, "Phone"), visitor(a, "Other")
    send(owner(a), [device_id(owner(a), "Phone")], [("a.txt", b"x")])
    offer = incoming(phone)
    assert other("POST", f"/api/incoming/{offer['id']}/accept")[0] == 404


def test_visitor_leaving_is_noticed(make_node: NodeFactory) -> None:
    a = make_node("Alpha")
    visitor(a, "Phone")
    assert device_id(owner(a), "Phone")
    a.mesh._visitors[next(iter(a.mesh._visitors))].last_seen -= 60
    assert all(d["name"] != "Phone" for d in owner(a).state()["devices"])


# ------------------------------------------------------------------ discovery


def test_devices_find_each_other_automatically(make_node: NodeFactory) -> None:
    port = random.randint(40000, 59000)
    if not multicast_works(port) or not network.lan_ips():
        pytest.skip("multicast is not available here")
    a = make_node("Alpha", discovery=True, discovery_port=port)
    b = make_node("Bravo", discovery=True, discovery_port=port)
    c = make_node("Charlie", discovery=True, discovery_port=port)
    for node, others in (
        (a, {"Bravo", "Charlie"}),
        (b, {"Alpha", "Charlie"}),
        (c, {"Alpha", "Bravo"}),
    ):
        wait_for(
            lambda n=node, o=others: (
                o <= {d["name"] for d in owner(n).state()["devices"] if d["online"]}
            )
        )
    # Pair by code alone: Alpha finds whoever shows Bravo's code on the network.
    code = show_code(b)
    status, data = owner(a)("POST", "/api/pair", {"code": code})
    assert status == 200, data
    assert data["device"]["name"] == "Bravo"
    # Leaving says goodbye, so others update straight away.
    c.stop()
    wait_for(
        lambda: (
            not any(d["name"] == "Charlie" and d["online"] for d in owner(a).state()["devices"])
        ),
        timeout=5,
    )


def test_hello_answered_after_a_goodbye_does_not_bring_the_device_back(
    make_node: NodeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = make_node("Alpha")
    mesh = a.mesh
    info = {"id": "d-" + "ab" * 12, "name": "Charlie", "port": 4242, "form": "computer"}
    peer = mesh._upsert_peer(info, "127.0.0.1")
    assert peer is not None
    assert peer.online

    def answer_after_goodbye(*_args: Any, **_kwargs: Any) -> tuple[int, dict[str, Any]]:
        # Charlie says goodbye while our hello is still on its way back.
        mesh._on_packet({"type": "bye", "id": info["id"]}, "127.0.0.1")
        return 200, info

    monkeypatch.setattr(mesh, "_http", answer_after_goodbye)
    assert mesh._hello(peer) is False
    assert not peer.online


def test_goodbye_from_another_address_is_checked(make_node: NodeFactory) -> None:
    """Anyone on the Wi-Fi can send a bye with a device's id. One from an address
    other than the device's (a spoof, or its second network interface) counts only
    if the device really has gone."""
    a, c = make_node("Alpha"), make_node("Charlie")
    connect(a, c)
    bye = {"type": "bye", "id": c.mesh.id}
    a.mesh._on_packet(bye, "203.0.113.9")  # spoofed: Charlie is still there
    time.sleep(1)
    assert a.mesh._peers[c.mesh.id].online
    c.stop()
    a.mesh._on_packet(bye, "203.0.113.9")  # its other interface
    wait_for(lambda: not a.mesh._peers[c.mesh.id].online, timeout=5)


def test_hello_through_a_local_tunnel_keeps_the_real_address(make_node: NodeFactory) -> None:
    # A device added by its LAN address answers through a port forward (adb
    # forward, SSH -L): its hello arrives from loopback. Keep the real address.
    a, b = make_node("Alpha"), make_node("Bravo")
    info = b.mesh.self_info(include_visitors=False)
    a.mesh._upsert_peer(info, "192.168.1.50", manual=True)
    a.mesh.handle_hello(info, "127.0.0.1")
    assert a.mesh._peers[b.mesh.id].host == "192.168.1.50"
    a.mesh.handle_hello(info, "192.168.1.77")  # it really moved: follow it
    assert a.mesh._peers[b.mesh.id].host == "192.168.1.77"


def test_an_announcement_from_a_new_address_moves_the_device(make_node: NodeFactory) -> None:
    # A phone's Wi-Fi lease changed (N1): its next announcement is where it is now.
    a, b = make_node("Alpha"), make_node("Bravo")
    info = b.mesh.self_info(include_visitors=False)
    a.mesh._upsert_peer(info, "192.168.1.50")
    a.mesh._on_packet({"type": "announce", **info}, "192.168.1.77")
    assert a.mesh._peers[b.mesh.id].host == "192.168.1.77"


def test_a_device_that_is_stopping_refuses_hellos(make_node: NodeFactory) -> None:
    from open_transfer.mesh import MeshError

    a = make_node("Alpha")
    a.mesh.stop()
    with pytest.raises(MeshError) as info:
        a.mesh.handle_hello({"id": "d-" + "cd" * 12, "name": "Bravo", "port": 4242}, "127.0.0.1")
    assert info.value.status == 503


def test_discovery_says_goodbye_after_its_last_announcement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from open_transfer.discovery import Discovery

    sent: list[tuple[str, bool]] = []
    disco = Discovery(lambda: {"id": "d-" + "ef" * 12}, lambda *_: None, port=0, interval=0.05)
    real_send = disco.send

    def record(packet: dict[str, Any]) -> None:
        sent.append((packet["type"], bool(disco._thread and disco._thread.is_alive())))
        real_send(packet)

    monkeypatch.setattr(disco, "send", record)
    disco.start()
    if not disco.working:
        pytest.skip("no UDP socket here")
    wait_for(lambda: any(kind == "announce" for kind, _ in sent))
    disco.stop()
    assert sent[-1] == ("bye", False)  # last, and sent once the loop has ended


def test_state_supports_etags(make_node: NodeFactory) -> None:
    a = make_node("Alpha")
    request = urllib.request.Request(f"{a.local_url}/api/state")
    with urllib.request.urlopen(request) as res:
        etag = res.headers["ETag"]
    request = urllib.request.Request(f"{a.local_url}/api/state", headers={"If-None-Match": etag})
    with pytest.raises(urllib.error.HTTPError) as info:
        urllib.request.urlopen(request)
    assert info.value.code == 304


# ------------------------------------------------ direct browser ↔ browser (WebRTC)


def _signals(client: Client) -> list[Json]:
    status, data = client("GET", "/api/signals")
    assert status == 200
    return data["signals"]  # type: ignore[no-any-return]


@pytest.mark.parametrize("same_app", [True, False])
def test_browsers_swap_connection_messages_through_their_apps(
    make_node: NodeFactory, same_app: bool
) -> None:
    a = make_node("Alpha")
    b = a if same_app else make_node("Bravo")
    if not same_app:
        connect(a, b)
    phone, tablet = visitor(a, "Phone"), visitor(b, "Tablet", form="tablet")
    job = send(phone, [device_id(phone, "Tablet")], [("clip.mp4", b"v" * 100)])
    offer = incoming(tablet)
    tablet("POST", f"/api/incoming/{offer['id']}/accept")
    tablet_id = tablet.state()["me"]["id"]
    wait_for(lambda: target_states(phone, job) == {"Tablet": "accepted"})

    assert (
        phone("POST", f"/api/send/{job}/targets/{tablet_id}/direct", {"state": "trying"})[0] == 200
    )
    assert (
        phone(
            "POST",
            "/api/signal",
            {"job": job, "target": tablet_id, "kind": "offer", "sdp": "v=0 offer"},
        )[0]
        == 200
    )
    got = wait_for(lambda: _signals(tablet))
    assert got == [{"kind": "offer", "sdp": "v=0 offer", "session": offer["id"]}]
    assert (
        tablet(
            "POST", "/api/signal", {"session": offer["id"], "kind": "answer", "sdp": "v=0 answer"}
        )[0]
        == 200
    )
    back = wait_for(lambda: _signals(phone))
    assert back == [{"kind": "answer", "sdp": "v=0 answer", "job": job, "target": tablet_id}]

    # While a direct attempt runs the app doesn't stream the file itself…
    assert upload(phone, job, 0, b"v" * 100)[1]["error"]["code"] == "no_receivers"
    # …the receiving page reports what arrived, the sender reports it's done.
    tablet(
        "POST", f"/api/incoming/{offer['id']}/direct", {"index": 0, "received": 100, "done": True}
    )
    phone("POST", f"/api/send/{job}/targets/{tablet_id}/direct", {"state": "done"})
    finished = incoming(tablet, "done")
    assert finished["files"][0]["direct"] is True
    wait_for(lambda: target_states(phone, job) == {"Tablet": "done"})
    assert tablet.state()["inbox"] == []  # it lives in the browser, not on the app


def test_failed_direct_attempt_falls_back_to_the_app(make_node: NodeFactory) -> None:
    a = make_node("Alpha")
    phone, tablet = visitor(a, "Phone"), visitor(a, "Tablet")
    job = send(phone, [device_id(phone, "Tablet")], [("doc.pdf", b"pdf")])
    offer = incoming(tablet)
    tablet("POST", f"/api/incoming/{offer['id']}/accept")
    tablet_id = tablet.state()["me"]["id"]
    wait_for(lambda: target_states(phone, job) == {"Tablet": "accepted"})
    phone("POST", f"/api/send/{job}/targets/{tablet_id}/direct", {"state": "trying"})
    phone("POST", f"/api/send/{job}/targets/{tablet_id}/direct", {"state": "failed"})
    assert upload(phone, job, 0, b"pdf")[0] == 200
    assert tablet("GET", "/api/inbox/files/doc.pdf", raw=True) == (200, b"pdf")


def test_only_the_two_ends_can_exchange_connection_messages(make_node: NodeFactory) -> None:
    a = make_node("Alpha")
    phone, tablet, stranger = visitor(a, "Phone"), visitor(a, "Tablet"), visitor(a, "Stranger")
    job = send(phone, [device_id(phone, "Tablet")], [("a.txt", b"x")])
    offer = incoming(tablet)
    tablet_id = tablet.state()["me"]["id"]
    # Not accepted yet: nothing can be sent.
    assert (
        phone("POST", "/api/signal", {"job": job, "target": tablet_id, "kind": "offer", "sdp": ""})[
            0
        ]
        == 409
    )
    tablet("POST", f"/api/incoming/{offer['id']}/accept")
    # Someone else can't use the job or the session.
    assert (
        stranger(
            "POST", "/api/signal", {"job": job, "target": tablet_id, "kind": "offer", "sdp": ""}
        )[0]
        == 404
    )
    assert (
        stranger("POST", "/api/signal", {"session": offer["id"], "kind": "answer", "sdp": ""})[0]
        == 404
    )
    assert (
        stranger("POST", f"/api/incoming/{offer['id']}/direct", {"index": 0, "received": 1})[0]
        == 404
    )
    # Unknown kinds and huge messages are refused; forged app-to-app messages too.
    assert (
        phone("POST", "/api/signal", {"job": job, "target": tablet_id, "kind": "evil", "sdp": ""})[
            0
        ]
        == 400
    )
    assert (
        phone(
            "POST",
            "/api/signal",
            {"job": job, "target": tablet_id, "kind": "offer", "sdp": "x" * 70_000},
        )[0]
        == 400
    )
    forged = Client(a.local_url)(
        "POST",
        "/api/p2p/v1/signal",
        {
            "dir": "to_receiver",
            "session": offer["id"],
            "secret": "guess",
            "kind": "offer",
            "sdp": "",
        },
    )
    assert forged[0] == 404
    assert _signals(tablet) == []


def test_housekeeping_that_races_a_stop_ends_quietly(make_node: NodeFactory) -> None:
    # Windows CI: the round after stop() hit the shut-down executor and crashed the thread.
    node = make_node("Alpha")
    mesh = node.mesh

    def late_round() -> None:
        raise RuntimeError("cannot schedule new futures after shutdown")

    mesh._housekeeping = late_round  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        mesh._run_housekeeping()  # not stopping: a real error, still raised
    mesh._stop.set()
    mesh._run_housekeeping()
