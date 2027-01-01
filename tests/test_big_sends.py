"""Big files and many files between two apps: a dropped link, a slow one, and a dead one."""

from __future__ import annotations

import contextlib
import dataclasses
import http.client
import secrets
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from open_transfer import mesh as mesh_module
from open_transfer.mesh import ACCEPTED, MeshError
from tests.conftest import NodeFactory
from tests.test_mesh import (
    Client,
    connect,
    incoming,
    owner,
    send,
    send_in_chunks,
    target_states,
    wait_for,
)

PIECE = 2 * 1024 * 1024


class Link:
    """A TCP relay in front of a node: the Wi-Fi between two devices, which can go away."""

    def __init__(self, port: int) -> None:
        self.target, self.up, self.connections = port, True, 0
        self.cut_after = 0  # bytes towards the node until the link drops by itself
        self._open: set[socket.socket] = set()
        self._server = socket.create_server(("127.0.0.1", 0), backlog=64)
        self.port = int(self._server.getsockname()[1])
        threading.Thread(target=self._accept, daemon=True).start()

    def drop(self) -> None:
        self.up = False
        for sock in list(self._open):
            hang_up(sock)

    def close(self) -> None:
        self.drop()
        self._server.close()

    def _accept(self) -> None:
        while True:
            try:
                near = self._server.accept()[0]
            except OSError:
                return
            if not self.up:
                near.close()
                continue
            self.connections += 1
            far = socket.create_connection(("127.0.0.1", self.target), 5)
            far.settimeout(None)
            self._open |= {near, far}
            if not self.up:  # it went while this one was being connected
                hang_up(near)
                hang_up(far)
            for a, b, out in ((near, far, True), (far, near, False)):
                threading.Thread(target=self._pump, args=(a, b, out), daemon=True).start()

    def _pump(self, a: socket.socket, b: socket.socket, out: bool) -> None:
        try:
            while data := a.recv(65536):
                if out and self.cut_after:
                    self.cut_after -= min(self.cut_after, len(data))
                    if not self.cut_after:
                        b.sendall(data[: len(data) // 2])
                        self.drop()
                        return
                b.sendall(data)
        except OSError:
            pass
        hang_up(a)
        hang_up(b)


def hang_up(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


class Pair:
    """Alpha has offered ``files`` to Bravo over a ``Link``, and Bravo said yes."""

    def __init__(self, make_node: NodeFactory, files: list[tuple[str, bytes]]) -> None:
        self.a, self.b = make_node("Alpha"), make_node("Bravo")
        self.link = Link(self.b.port)
        connect(self.a, self.b)
        self.page: Client = owner(self.a)
        self.job = send(self.page, [self.b.mesh.id], files)
        offer = incoming(owner(self.b))
        owner(self.b)("POST", f"/api/incoming/{offer['id']}/accept")
        wait_for(lambda: target_states(self.page, self.job) == {"Bravo": "accepted"})
        # Apps learn each other's real port, so put the link in the way from here on.
        delivery = self.a.mesh._jobs[self.job].deliveries[self.b.mesh.id]
        assert delivery.peer is not None
        delivery.peer = dataclasses.replace(delivery.peer, port=self.link.port)
        self.session = next(iter(self.b.mesh._incoming.values()))

    def target(self) -> dict[str, Any]:
        job = next(j for j in self.page.state()["outgoing"] if j["id"] == self.job)
        return dict(job["targets"][0])

    def received(self) -> dict[str, bytes]:
        root = Path(self.b.config.storage_dir)
        return {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}


@pytest.fixture
def pair(make_node: NodeFactory) -> Iterator[Any]:
    made: list[Pair] = []

    def factory(files: list[tuple[str, bytes]]) -> Pair:
        made.append(Pair(make_node, files))
        return made[-1]

    yield factory
    for p in made:
        p.link.close()


# ------------------------------------------------------------ the link drops


def test_a_piece_cut_short_by_a_dropped_link_can_be_sent_again(pair: Any) -> None:
    """Half an encrypted piece isn't a damaged file: the receiver waits for it again."""
    payload = secrets.token_bytes(5_000_000)
    p = pair([("trip.mov", payload)])
    delivery = p.a.mesh._jobs[p.job].deliveries[p.b.mesh.id]
    body = p.a.mesh._send_cipher(delivery, 0, len(payload)).encrypt_range(0, payload[:PIECE])

    def receive(data: bytes) -> Any:
        return p.b.mesh.receive_chunk(
            p.session.id, 0, 0, data, len(payload), secret=p.session.secret, length=PIECE
        )

    with pytest.raises(MeshError) as cut:
        receive(body[:700_000])
    assert cut.value.code == "incomplete_upload"
    assert p.session.state == ACCEPTED  # not failed
    assert receive(body)["received"] == PIECE
    with pytest.raises(MeshError) as damaged:  # a whole piece that doesn't fit still is
        receive(bytes([body[0] ^ 1]) + body[1:])
    assert damaged.value.code == "bad_seal"


def test_a_big_send_carries_on_after_the_link_was_gone_for_a_while(pair: Any) -> None:
    payload = secrets.token_bytes(9_000_000)
    p = pair([("trip.mov", payload)])
    p.link.cut_after = 3_000_000  # in the middle of the second piece
    sending = threading.Thread(target=send_in_chunks, args=(p.page, p.job, payload, "drop"))
    sending.start()
    wait_for(lambda: not p.link.up)
    wait_for(lambda: p.target()["reconnecting"], timeout=5)  # the page can say so
    time.sleep(5)  # longer than the four quick tries it used to make
    assert p.target()["state"] in {"accepted", "sending"}
    p.link.up = True
    sending.join(30)
    target = p.target()
    assert (target["state"], target["reason"], target["reconnecting"]) == ("done", "", False)
    assert p.received() == {"trip.mov": payload}


def test_a_big_send_to_a_receiver_that_never_returns_ends_and_says_so(
    pair: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mesh_module, "RECONNECT_FOR", 2.0)
    payload = secrets.token_bytes(9_000_000)
    p = pair([("trip.mov", payload)])
    p.link.cut_after = 3_000_000
    started = time.monotonic()
    send_in_chunks(p.page, p.job, payload, "gone")
    assert time.monotonic() - started < 15
    target = p.target()
    assert (target["state"], target["reconnecting"]) == ("failed", False)
    assert target["reason"] == "Lost connection to Bravo."


def test_canceling_while_reconnecting_ends_the_send_at_once(pair: Any) -> None:
    payload = secrets.token_bytes(9_000_000)
    p = pair([("trip.mov", payload)])
    p.link.cut_after = 3_000_000
    done = threading.Event()

    def page() -> None:
        with contextlib.suppress(AssertionError):  # 410: it was canceled
            send_in_chunks(p.page, p.job, payload, "cancel")
        done.set()

    threading.Thread(target=page, daemon=True).start()
    wait_for(lambda: p.target()["reconnecting"], timeout=5)
    p.page("DELETE", f"/api/send/{p.job}")
    assert done.wait(15)


# ------------------------------------------------------------ a slow link


def test_pieces_of_a_big_file_travel_together(pair: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """One at a time, a phone's Wi-Fi stood idle almost half the time, waiting for answers."""
    payload = secrets.token_bytes(20_000_000)
    p = pair([("trip.mov", payload)])
    receive, lock, now, most = p.b.mesh.receive_chunk, threading.Lock(), 0, 0

    def slow(*args: Any, **kwargs: Any) -> Any:
        nonlocal now, most
        with lock:
            now += 1
            most = max(most, now)
        # Even pieces take longer, so they arrive out of order.
        time.sleep(0.15 if args[2] // PIECE % 2 == 0 else 0.03)
        try:
            return receive(*args, **kwargs)
        finally:
            with lock:
                now -= 1

    reread: list[Any] = []
    monkeypatch.setattr(p.b.mesh, "receive_chunk", slow)
    monkeypatch.setattr(mesh_module, "_file_digest", lambda path: reread.append(path) or "")
    send_in_chunks(p.page, p.job, payload, "together")
    assert most == 3
    assert p.received() == {"trip.mov": payload}
    assert (p.target()["state"], p.target()["verified"]) == ("done", True)
    assert not reread  # hashed as the pieces came, not by reading the whole file again


def test_pieces_that_failed_are_tried_again_one_by_one(
    pair: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three at once on a very slow link can each take too long where one would do."""
    payload = secrets.token_bytes(8_000_000)  # three pieces together, then the last
    p = pair([("trip.mov", payload)])
    link = p.a.mesh._jobs[p.job].deliveries[p.b.mesh.id].link
    request, lock, calls, now, most = link.request, threading.Lock(), 0, 0, 0

    def slow(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls, now, most
        with lock:
            calls += 1
            first = calls <= 3
            now += not first
            most = max(most, now)
        time.sleep(0.1)
        if first:
            raise TimeoutError
        try:
            return request(*args, **kwargs)
        finally:
            with lock:
                now -= 1

    monkeypatch.setattr(link, "request", slow)
    send_in_chunks(p.page, p.job, payload, "slow")
    assert p.received() == {"trip.mov": payload}
    assert most == 1


def test_a_receiver_slow_to_finish_a_big_file_is_waited_for(
    pair: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sending the last piece again meanwhile saved nothing, and called a saved file failed."""
    monkeypatch.setattr(mesh_module, "STALL_TIMEOUT", 2.0)
    monkeypatch.setattr(mesh_module, "FINISH_RATE", 1_000_000)  # 9 MB: nine seconds
    payload = secrets.token_bytes(9_000_000)
    p = pair([("trip.mov", payload)])
    finish, finished = p.b.mesh.storage.finish_chunked, 0

    def slow(*args: Any, **kwargs: Any) -> Any:
        nonlocal finished
        finished += 1
        time.sleep(3)
        return finish(*args, **kwargs)

    monkeypatch.setattr(p.b.mesh.storage, "finish_chunked", slow)
    send_in_chunks(p.page, p.job, payload, "finish")
    assert (p.target()["state"], finished) == ("done", 1)
    assert p.received() == {"trip.mov": payload}


def test_a_big_file_uses_few_connections_not_one_per_piece(pair: Any) -> None:
    payload = secrets.token_bytes(20_000_000)  # ten pieces
    p = pair([("trip.mov", payload)])
    before = p.link.connections
    send_in_chunks(p.page, p.job, payload, "one")
    assert p.received() == {"trip.mov": payload}
    assert p.link.connections - before <= 5  # three for the pieces, the checksum, a status poll


def test_a_connection_the_receiver_closed_meanwhile_is_opened_again(
    pair: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Older apps and busy ones close after an answer; that's not a lost link."""
    real = http.client.HTTPResponse.read

    def read(res: http.client.HTTPResponse, *args: Any) -> bytes:
        data = real(res, *args)
        if res.status == 308:
            for sock in list(p.link._open):
                hang_up(sock)
        return data

    payload = secrets.token_bytes(9_000_000)
    p = pair([("trip.mov", payload)])
    monkeypatch.setattr(http.client.HTTPResponse, "read", read)
    send_in_chunks(p.page, p.job, payload, "closed")
    assert p.received() == {"trip.mov": payload}


# ------------------------------------------------------------------ pausing


def arrived(p: Any) -> int:
    return int(p.session.files[0].received)


def pausing(p: Any, paused: bool) -> None:
    status, _ = p.page("POST", f"/api/send/{p.job}/pause", {"paused": paused})
    assert status == 200


def start_slowly(p: Any, monkeypatch: pytest.MonkeyPatch, payload: bytes) -> threading.Thread:
    """Send ``payload``, each piece taking a while to arrive; returns when a few have."""
    receive = p.b.mesh.receive_chunk

    def slow(*args: Any, **kwargs: Any) -> Any:
        time.sleep(0.15)
        return receive(*args, **kwargs)

    monkeypatch.setattr(p.b.mesh, "receive_chunk", slow)

    def page() -> None:
        with contextlib.suppress(AssertionError):  # 410: it was canceled
            send_in_chunks(p.page, p.job, payload, "pause")

    sending = threading.Thread(target=page, daemon=True)
    sending.start()
    wait_for(lambda: arrived(p) > 0)
    return sending


def test_pause_stops_the_pieces_between_the_apps(
    pair: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = secrets.token_bytes(40_000_000)
    p = pair([("trip.mov", payload)])
    sending = start_slowly(p, monkeypatch, payload)
    pausing(p, True)
    at = arrived(p)
    time.sleep(1)  # those on their way land
    still = arrived(p)
    assert still - at <= 3 * PIECE
    time.sleep(1.5)
    assert arrived(p) == still < len(payload)
    assert p.target()["state"] in {"accepted", "sending"}
    pausing(p, False)
    sending.join(20)
    assert (p.target()["state"], p.target()["verified"]) == ("done", True)
    assert p.received() == {"trip.mov": payload}


def test_going_on_after_a_pause_does_not_send_it_twice(
    pair: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page sends the last piece again to hear how it ended; that isn't another send."""
    payload = secrets.token_bytes(40_000_000)
    p = pair([("trip.mov", payload)])
    pushes, push = [], p.a.mesh._push_chunked
    monkeypatch.setattr(p.a.mesh, "_push_chunked", lambda *args: pushes.append(1) or push(*args))
    sending = start_slowly(p, monkeypatch, payload)
    last = (len(payload) - 1) // PIECE * PIECE
    answers: list[Any] = []

    def again() -> None:
        answers.append(
            p.page(
                "PUT",
                f"/api/send/{p.job}/files/0",
                data=payload[last:],
                headers={
                    "Content-Range": f"bytes {last}-{len(payload) - 1}/{len(payload)}",
                    "X-Upload-Id": "pause",
                },
            )
        )

    asking = []
    for _ in range(3):
        pausing(p, True)
        pausing(p, False)
        asking.append(threading.Thread(target=again, daemon=True))
        asking[-1].start()
        time.sleep(0.4)
    assert [t.is_alive() for t in asking] == [False, False, True]  # only the newest waits
    sending.join(20)
    asking[-1].join(20)
    assert answers[-1][0] == 201
    assert answers[-1][1]["done"] is True
    assert len(pushes) == 1
    assert p.received() == {"trip.mov": payload}


def test_a_paused_send_can_be_canceled(pair: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = secrets.token_bytes(40_000_000)
    p = pair([("trip.mov", payload)])
    sending = start_slowly(p, monkeypatch, payload)
    pausing(p, True)
    p.page("DELETE", f"/api/send/{p.job}")
    sending.join(5)
    assert not sending.is_alive()
    assert p.target()["state"] == "canceled"


def test_a_send_paused_for_too_long_ends_and_says_why(
    pair: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = secrets.token_bytes(40_000_000)
    p = pair([("trip.mov", payload)])
    sending = start_slowly(p, monkeypatch, payload)
    pausing(p, True)
    time.sleep(0.5)
    p.a.mesh._expire_sessions(time.monotonic() + mesh_module.RECEIVE_IDLE + 1)
    sending.join(5)
    assert not sending.is_alive()
    assert p.target()["state"] == "failed"
    assert p.target()["reason"] == "Paused for over 10 minutes, so it stopped. Retry to send it."


# ------------------------------------------------- saved, but the answer is lost


def lose_the_answer(p: Any, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The file arrives whole, and the link drops before the answer to that does."""
    link = p.a.mesh._jobs[p.job].deliveries[p.b.mesh.id].link
    request, lost = link.request, [0]

    def lossy(peer: Any, method: str, *args: Any, **kwargs: Any) -> Any:
        status, raw = request(peer, method, *args, **kwargs)
        if method == "PUT" and status == 201 and not lost[0]:
            lost[0] += 1
            raise ConnectionResetError
        return status, raw

    monkeypatch.setattr(link, "request", lossy)
    return lost


@pytest.mark.parametrize("size", [9_000_000, 50_000])
def test_a_saved_file_is_not_failed_when_the_last_answer_is_lost(
    pair: Any, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    payload = secrets.token_bytes(size)
    p = pair([("trip.mov", payload)])
    lost = lose_the_answer(p, monkeypatch)
    if size > 4 * 1024 * 1024:
        send_in_chunks(p.page, p.job, payload, "lost")
    else:
        p.page("PUT", f"/api/send/{p.job}/files/0", data=payload)
    assert lost == [1]
    assert p.received() == {"trip.mov": payload}
    target = p.target()
    assert (target["state"], target["reason"], target["verified"]) == ("done", "", True)
    assert p.session.state == "done"


def test_the_last_piece_again_while_the_file_is_being_saved(
    pair: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The link drops while the receiver still saves: it's told to ask again, not "failed"."""
    payload = secrets.token_bytes(9_000_000)
    p = pair([("trip.mov", payload)])
    link = p.a.mesh._jobs[p.job].deliveries[p.b.mesh.id].link
    finish, finished, request, cut = p.b.mesh.storage.finish_chunked, [0], link.request, [0]

    def slow(*args: Any, **kwargs: Any) -> Any:
        finished[0] += 1
        time.sleep(1.5)
        saved = finish(*args, **kwargs)
        time.sleep(0.5)
        return saved

    def impatient(peer: Any, method: str, path: str, body: Any, headers: Any, **kw: Any) -> Any:
        if headers.get("Content-Range", "").endswith("8999999/9000000") and not cut[0]:
            cut[0] += 1
            kw["timeout"] = 0.5
        return request(peer, method, path, body, headers, **kw)

    monkeypatch.setattr(p.b.mesh.storage, "finish_chunked", slow)
    monkeypatch.setattr(link, "request", impatient)
    send_in_chunks(p.page, p.job, payload, "saving")
    assert (cut, finished) == ([1], [1])
    assert p.target()["state"] == "done"
    assert [(f.state, f.error) for f in p.session.files] == [("done", "")]
    assert p.received() == {"trip.mov": payload}
