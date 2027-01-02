"""Shelf: selected paired devices open a file where it is. One test or more per rule in
docs/design/SHELF.md, with two or three real apps talking to each other."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import subprocess
import sys
import threading
import time
import tracemalloc
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from open_transfer import android, picker, shelf
from open_transfer.node import Node
from tests.conftest import AppFactory, NodeFactory, Tap
from tests.test_guests import guest
from tests.test_mesh import connect, owner, wait_for
from tests.test_moves import pair
from tests.test_sync_api import sync_on
from tests.test_watch import play, setup

P2P = "/api/p2p/v1/shelf"
BIG = 60_000_000  # more than the network's own buffers hold


def put(node: Node, data: bytes, *devices: Node, name: str = "film.mp4") -> tuple[str, Path]:
    """A received file of ``node``, on its Shelf for ``devices``."""
    path = Path(node.config.storage_dir) / name
    path.write_bytes(data)
    body = {"name": name, "devices": [d.mesh.id for d in devices]}
    status, answer = owner(node)("POST", "/api/shelf", body)
    assert status == 201, answer
    return answer["id"], path


def mine(node: Node) -> list[dict[str, Any]]:
    return owner(node)("GET", "/api/shelf")[1]["files"]  # type: ignore[no-any-return]


def nearby(node: Node) -> list[dict[str, Any]]:
    return owner(node)("GET", "/api/shelf")[1]["nearby"]  # type: ignore[no-any-return]


def names(node: Node) -> list[str]:
    return sorted(f["name"] for f in nearby(node))


def first(node: Node) -> dict[str, Any]:
    return wait_for(lambda: nearby(node), timeout=5)[0]  # type: ignore[no-any-return]


def allow(node: Node, item: str, *devices: Node) -> int:
    body = {"files": [item], "devices": [d.mesh.id for d in devices]}
    return owner(node)("PUT", "/api/shelf/devices", body)[0]


def ask(viewer: Node, holder: Node, **what: Any) -> bytes:
    """What the holder answers when asked directly, whatever the viewer's own list says."""
    peer = next(p for p in viewer.mesh.paired_online() if p.id == holder.mesh.id)
    conn, res, _, _ = viewer.mesh.shelf._ask(peer, what)
    with contextlib.closing(conn):
        return res.read()


def drain(res: Any) -> int:
    got = 0
    with contextlib.suppress(OSError, http.client.HTTPException):
        while part := res.read(1 << 20):
            got += len(part)
    return got


def three(make_node: NodeFactory) -> tuple[Node, Node, Node]:
    mac, phone, tablet = make_node("Mac"), make_node("Phone"), make_node("Tablet")
    pair(mac, phone)
    pair(mac, tablet)
    return mac, phone, tablet


# --------------------------------------------------------- reading, in place


def test_a_selected_device_opens_any_part_and_nothing_is_copied(
    make_node: NodeFactory, tap: Tap
) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    film = b"a very recognisable film " * 40_000
    before = {f for f in Path(mac.config.storage_dir).rglob("*") if f.is_file()}
    _, path = put(mac, film, phone)
    tap.sent[mac.port].clear()  # from here on, only the phone's app talks to the Mac's
    kept = {f for f in Path(mac.config.storage_dir).rglob("*") if f.is_file()} - before
    assert {f.name for f in kept} == {"film.mp4", "shelf.json"}

    item = first(phone)
    assert (item["name"], item["size"], item["from"]["name"]) == ("film.mp4", len(film), "Mac")
    status, body, headers = play(owner(phone), item["url"])
    assert (status, body == film, headers["Accept-Ranges"]) == (200, True, "bytes")
    edge = 64 * 1024
    for start, stop in [(0, 1), (edge - 1, edge + 1), (edge, 2 * edge), (300_001, 700_123)]:
        status, body, _ = play(owner(phone), item["url"], f"bytes={start}-{stop - 1}")
        assert (status, body == film[start:stop]) == (206, True), (start, stop)
    saved = play(owner(phone), item["url"] + "&save=1")
    assert saved[1] == film
    assert saved[2]["Content-Disposition"] == "attachment; filename=film.mp4"

    # Nothing about it crossed the network in the clear, and no path left the Mac.
    assert item["id"].encode() not in tap.to(mac)
    assert b"film.mp4" not in tap.to(mac)
    assert str(path.parent) not in json.dumps(nearby(phone))
    here = [f for f in Path(phone.config.storage_dir).rglob("*") if f.is_file()]
    assert sum(f.stat().st_size for f in here) < 100_000


def test_what_the_holder_answers_is_sealed_with_a_new_key_each_time(make_node: NodeFactory) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    film = b"a very recognisable film " * 20_000
    put(mac, film, phone)
    item = first(phone)
    assert b"film" not in ask(phone, mac)
    part = {"id": item["id"], "version": item["version"], "start": 0, "stop": len(film)}
    one, two = ask(phone, mac, **part), ask(phone, mac, **part)
    assert b"recognisable" not in one + two
    assert len(one) == len(two) == len(film) + 16 * 8
    assert one[:1000] != two[:1000]


def test_a_request_made_for_watch_opens_nothing_here(make_node: NodeFactory) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    put(mac, b"x" * 1000, phone)
    assert ask(phone, mac)
    phone.mesh.shelf.job = "watch"  # signed by the same device, sealed for another purpose
    with pytest.raises(LookupError):
        ask(phone, mac)


def test_the_end_of_a_file_over_4_gb_with_flat_memory(make_node: NodeFactory) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    size = 5 * 1024**3
    path = Path(mac.config.storage_dir) / "long.mov"
    with path.open("wb") as fh:  # sparse: takes no room
        fh.truncate(size)
        fh.seek(size - 4)
        fh.write(b"last")
    body = {"name": "long.mov", "devices": [phone.mesh.id]}
    assert owner(mac)("POST", "/api/shelf", body)[0] == 201
    item = first(phone)
    assert play(owner(phone), item["url"], "bytes=-4")[:2] == (206, b"last")

    span = {"Range": f"bytes={size - BIG}-"}
    request = urllib.request.Request(owner(phone).base + item["url"], headers=span)
    tracemalloc.start()
    try:
        with urllib.request.urlopen(request, timeout=20) as res:
            assert drain(res) == BIG
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 15_000_000, peak  # both apps and this test together


def test_an_empty_file_opens(make_node: NodeFactory) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    put(mac, b"", phone, name="empty.txt")
    assert play(owner(phone), first(phone)["url"])[:2] == (200, b"")


# ------------------------------------------------------- allowed devices only


def test_each_device_sees_only_its_files_even_by_id(make_node: NodeFactory) -> None:
    mac, phone, tablet = three(make_node)
    ours, _ = put(mac, b"both", phone, tablet, name="both.txt")
    hidden, _ = put(mac, b"phone only", phone, name="phone.txt")
    nobody, _ = put(mac, b"nobody", name="nobody.txt")
    wait_for(lambda: names(phone) == ["both.txt", "phone.txt"], timeout=5)
    wait_for(lambda: names(tablet) == ["both.txt"], timeout=5)
    versions = {f["id"]: f["version"] for f in mine(mac)}
    told = {}
    for item in (hidden, nobody, "x" * 16):  # not for the tablet, for nobody, not there at all
        with pytest.raises(LookupError) as refused:
            ask(tablet, mac, id=item, version=versions.get(item, ""), start=0, stop=1)
        told[item] = str(refused.value)
    assert len(set(told.values())) == 1  # all the same answer, so ids can't be tried out
    url = f"/api/shelf/from/{mac.mesh.id}/{hidden}"
    assert play(owner(tablet), url)[0] == 404
    assert ask(tablet, mac, id=ours, version=versions[ours], start=0, stop=4)


OWNERS_ONLY = [
    ("GET", "/api/shelf"),
    ("POST", "/api/shelf"),
    ("POST", "/api/shelf/pick"),
    ("PUT", "/api/shelf/devices"),
    ("DELETE", "/api/shelf/{item}"),
    ("GET", "/api/shelf/{item}"),
    ("GET", "/api/shelf/from/{device}/{item}"),
]


def test_a_guest_is_refused(make_node: NodeFactory) -> None:
    mac = make_node("Mac", pin="2468")
    item, _ = put(mac, b"x" * 1000)
    asha = guest(mac)  # let in by the owner's link, past the PIN
    for method, path in OWNERS_ONLY:
        url = path.format(item=item, device=mac.mesh.id)
        status, answer = asha(method, url, None if method == "GET" else {"name": "film.mp4"})
        assert (status, answer["error"]["code"]) == (403, "owner_only"), (method, path)
    assert asha("POST", P2P, {"enc": {}})[1]["error"]["code"] == "not_paired"
    assert len(mine(mac)) == 1


def test_visitors_and_unpaired_apps_are_refused(
    make_node: NodeFactory, make_app: AppFactory
) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    item, _ = put(mac, b"x" * 1000, phone)
    stranger = make_node("Stranger")
    connect(stranger, mac)
    assert nearby(stranger) == []
    assert play(owner(stranger), first(phone)["url"])[0] == 404
    here = owner(mac)
    assert here("POST", P2P, {"enc": {}})[0] == 403  # unsigned, even from this computer
    forged = {"X-OT-From": phone.mesh.id, "X-OT-Auth": "1:00"}
    assert here("POST", P2P, {"enc": {}}, headers=forged)[0] == 403
    assert "film" not in json.dumps(here("GET", "/api/p2p/v1/info")[1])
    assert allow(mac, item, stranger) == 400  # can't be given to a device that isn't paired

    _, visitor, root = setup(make_app)
    (root / "a.txt").write_bytes(b"a")
    for method, path in OWNERS_ONLY:
        url = path.format(item=item, device=mac.mesh.id)
        res = visitor.open(url, method=method, json=None if method == "GET" else {"name": "a.txt"})
        assert res.status_code == 403, (method, path)


# --------------------------------------------------------------- off is off


def test_two_read_together_and_turning_one_off_ends_only_its_read(make_node: NodeFactory) -> None:
    mac, phone, tablet = three(make_node)
    item, _ = put(mac, bytes(BIG), phone, tablet)
    with (
        urllib.request.urlopen(owner(phone).base + first(phone)["url"], timeout=20) as one,
        urllib.request.urlopen(owner(tablet).base + first(tablet)["url"], timeout=20) as two,
    ):
        assert len(one.read(100_000)) == len(two.read(100_000)) == 100_000
        both = sorted([phone.mesh.id, tablet.mesh.id])
        wait_for(lambda: mine(mac)[0]["open"] == both, timeout=5)
        assert allow(mac, item, tablet) == 200
        assert drain(one) < BIG - 100_000
        assert drain(two) == BIG - 100_000
    wait_for(lambda: mine(mac)[0]["open"] == [], timeout=5)
    wait_for(lambda: nearby(phone) == [], timeout=5)
    assert names(tablet) == ["film.mp4"]


def test_taking_a_file_off_ends_its_read_and_leaves_the_file(make_node: NodeFactory) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    item, path = put(mac, bytes(BIG), phone)
    found = first(phone)
    with urllib.request.urlopen(owner(phone).base + found["url"], timeout=20) as res:
        assert len(res.read(100_000)) == 100_000
        assert owner(mac)("DELETE", f"/api/shelf/{item}")[0] == 200
        assert drain(res) < BIG - 100_000
    wait_for(lambda: nearby(phone) == [], timeout=5)
    assert play(owner(phone), found["url"])[0] == 404
    assert mine(mac) == []
    assert path.stat().st_size == BIG


@pytest.mark.parametrize("ended_by", ["this device", "the other device", "the network"])
def test_pairing_again_brings_no_access_back(make_node: NodeFactory, ended_by: str) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    item, _ = put(mac, bytes(BIG), phone)
    found = first(phone)
    with urllib.request.urlopen(owner(phone).base + found["url"], timeout=20) as res:
        assert len(res.read(100_000)) == 100_000
        if ended_by == "this device":
            assert owner(mac)("DELETE", f"/api/pairs/{phone.mesh.id}")[0] == 200
        elif ended_by == "the other device":
            assert owner(phone)("DELETE", f"/api/pairs/{mac.mesh.id}")[0] == 200
        else:  # a third device removed it from the network: the engine forgets it here
            mac.mesh.sync._forget(phone.mesh.id, time.time())
        assert drain(res) < BIG - 100_000
    phone.mesh.unpair(mac.mesh.id, tell=False)
    wait_for(lambda: mac.mesh.trust.get(phone.mesh.id) is None, timeout=5)
    assert mine(mac)[0]["allowed"] == []

    pair(mac, phone)
    assert mine(mac)[0]["allowed"] == []
    assert nearby(phone) == []  # not even what it knew from before
    with pytest.raises(LookupError):
        ask(phone, mac, id=item, version=found["version"], start=0, stop=1)
    assert allow(mac, item, phone) == 200
    wait_for(lambda: names(phone) == ["film.mp4"], timeout=5)


def test_a_new_key_for_a_live_pairing_needs_a_new_choice(make_node: NodeFactory) -> None:
    """Rare: a network's introduction that crosses a pairing. Access never passes to a new key."""
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    item, _ = put(mac, b"x" * 1000, phone)
    first(phone)
    at = time.time() + 1
    for node, other in ((mac, phone), (phone, mac)):
        node.mesh.trust.add(other.mesh.id, "New", b"k" * 32, at=at, newer_only=True)
    assert mine(mac)[0]["allowed"] == []
    assert nearby(phone) == []
    assert allow(mac, item, phone) == 200
    assert play(owner(phone), first(phone)["url"])[:2] == (200, b"x" * 1000)


def test_a_device_joining_the_network_leaves_access_as_it_is(make_node: NodeFactory) -> None:
    mac, phone, tablet = make_node("Mac"), make_node("Phone"), make_node("Tablet")
    for node in (mac, phone, tablet):
        sync_on(node)
    pair(mac, phone)
    put(mac, b"x" * 1000, phone)
    first(phone)
    pair(tablet, phone)  # the phone introduces it to the Mac
    wait_for(lambda: tablet.mesh.trust.get(mac.mesh.id) and mac.mesh.trust.get(tablet.mesh.id))
    for on in (False, True):
        assert owner(phone)("PUT", "/api/sync/policy", {"enabled": on})[0] == 200
    time.sleep(0.5)
    assert mine(mac)[0]["allowed"] == [phone.mesh.id]
    assert nearby(tablet) == []


def test_an_asleep_devices_files_stay_listed_and_open_when_it_wakes(
    make_node: NodeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    put(mac, b"x" * 1000, phone)
    found = first(phone)
    assert found["asleep"] is False
    here = type(phone.mesh._peers[mac.mesh.id]).online
    there = lambda p: p.id != mac.mesh.id and here.fget(p)  # noqa: E731
    monkeypatch.setattr(type(phone.mesh._peers[mac.mesh.id]), "online", property(there))
    (asleep,) = nearby(phone)
    assert asleep == {**found, "asleep": True}
    status, body, _ = play(owner(phone), found["url"])
    answer = json.loads(body)["error"]
    assert (status, answer["code"], answer["message"]) == (503, "asleep", "Mac is asleep.")
    assert play(owner(phone), f"/api/shelf/from/{mac.mesh.id}/{'x' * 16}")[0] == 404
    monkeypatch.undo()
    assert play(owner(phone), found["url"])[:2] == (200, b"x" * 1000)


def test_one_device_leaving_doesnt_stop_the_other(make_node: NodeFactory) -> None:
    mac, phone, tablet = three(make_node)
    put(mac, bytes(BIG), phone, tablet)
    first(phone)
    with urllib.request.urlopen(owner(tablet).base + first(tablet)["url"], timeout=20) as res:
        assert len(res.read(100_000)) == 100_000
        phone.stop()
        assert drain(res) == BIG - 100_000


# ------------------------------------------------------- changed and missing


def test_a_file_changed_while_open_stops_and_says_so(make_node: NodeFactory) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    _, path = put(mac, bytes(BIG), phone)
    found = first(phone)
    with urllib.request.urlopen(owner(phone).base + found["url"], timeout=20) as res:
        assert len(res.read(100_000)) == 100_000
        with path.open("r+b") as fh:  # the same size: only the time tells
            fh.write(b"edited")
        assert drain(res) < BIG - 100_000
    status, body, _ = play(owner(phone), found["url"], "bytes=0-5")
    assert (status, json.loads(body)["error"]["code"]) == (409, "file_changed")
    # The list catches up by itself. What was open never goes on with the new contents.
    new = wait_for(lambda: [f for f in nearby(phone) if f["version"] != found["version"]], 5)[0]
    assert play(owner(phone), new["url"], "bytes=0-5")[1] == b"edited"
    assert play(owner(phone), found["url"], "bytes=0-5")[0] == 409


def test_a_missing_file_stays_in_my_list_only(make_node: NodeFactory) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    item, path = put(mac, b"x" * 1000, phone)
    found = first(phone)
    path.unlink()
    assert [(f["name"], f["missing"]) for f in mine(mac)] == [("film.mp4", True)]
    assert play(owner(phone), found["url"])[0] == 404
    wait_for(lambda: nearby(phone) == [], timeout=5)
    assert owner(mac)("GET", f"/api/shelf/{item}")[0] == 404
    path.mkdir()  # a folder took its place: still not a file to read
    assert mine(mac)[0]["missing"] is True
    assert play(owner(phone), found["url"])[0] == 404
    assert owner(mac)("DELETE", f"/api/shelf/{item}")[0] == 200


# -------------------------------------------------------- my list, and limits


def test_the_list_survives_a_restart_and_says_no_path(make_node: NodeFactory) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    item, path = put(mac, b"x" * 1000, phone)
    (listed,) = mine(mac)
    assert (listed["id"], listed["allowed"], listed["missing"]) == (item, [phone.mesh.id], False)
    assert str(path.parent) not in json.dumps(listed)
    state = next(Path(mac.config.storage_dir).rglob("shelf.json"))
    if os.name == "posix":
        assert state.stat().st_mode & 0o077 == 0
    mac.stop()
    again = make_node("Mac")  # the same folder: the same device
    assert again.mesh.id == mac.mesh.id
    connect(again, phone)
    assert [(f["id"], f["allowed"]) for f in mine(again)] == [(item, [phone.mesh.id])]
    found = first(phone)
    assert play(owner(phone), found["url"])[:2] == (200, b"x" * 1000)


def test_a_damaged_list_starts_empty(make_node: NodeFactory) -> None:
    mac = make_node("Mac")
    put(mac, b"x")
    state = next(Path(mac.config.storage_dir).rglob("shelf.json"))
    mac.stop()
    entry = json.loads(state.read_text())["files"][0]
    bad = [None, {}, {**entry, "path": "film.mp4"}, {**entry, "allowed": ["d-1"]}, {**entry, "id": "../x"}]  # fmt: skip
    state.write_text(json.dumps({"files": bad}))
    again = make_node("Mac")
    assert mine(again) == []
    again.stop()
    bad = (
        '{"files": [{"id": "abcdefghijklmnop", "path": "x", "added": 1, "allowed": {}, "uri": 5}]}'
    )
    for damaged in ("{not json", '{"files": null}', "[]", bad):
        state.write_text(damaged)
        again = make_node("Mac")
        assert mine(again) == []
        again.stop()


def test_a_file_from_anywhere_is_for_nobody_until_devices_are_chosen(
    make_node: NodeFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    here = owner(mac)
    path = tmp_path / "elsewhere" / "plan.pdf"
    path.parent.mkdir()
    path.write_bytes(b"%PDF plan")
    monkeypatch.setattr(picker, "available", lambda: False)
    assert here("POST", "/api/shelf/pick")[0] == 501
    monkeypatch.setattr(picker, "available", lambda: True)
    monkeypatch.setattr(picker, "pick_files", list)
    assert here("POST", "/api/shelf/pick")[1] == {"canceled": True}
    monkeypatch.setattr(picker, "pick_files", lambda: [path, path.parent])
    assert here("POST", "/api/shelf/pick")[0] == 400  # one is a folder
    assert mine(mac) == []
    other = path.with_name("notes.txt")
    other.write_bytes(b"notes")
    monkeypatch.setattr(picker, "pick_files", lambda: [path, other])
    status, answer = here("POST", "/api/shelf/pick")
    picked = answer["files"][0]
    assert (status, [f["name"] for f in answer["files"]]) == (201, ["plan.pdf", "notes.txt"])
    assert [(f["allowed"], f["new"]) for f in answer["files"]] == [([], True)] * 2
    assert str(path.parent) not in json.dumps(answer)
    time.sleep(0.5)
    assert nearby(phone) == []
    assert allow(mac, picked["id"], phone) == 200
    assert play(owner(phone), first(phone)["url"])[1] == b"%PDF plan"
    # Choosing it again keeps the one entry, and who can open it.
    again = here("POST", "/api/shelf/pick")[1]["files"][0]
    assert (again["id"], again["allowed"]) == (picked["id"], [phone.mesh.id])
    assert again["new"] is False  # so closing the sheet doesn't take it off
    assert len(mine(mac)) == 2
    # Several get their devices in one go, or none do.
    both = [f["id"] for f in mine(mac)]
    body = {"files": [*both, "x" * 16], "devices": []}
    assert here("PUT", "/api/shelf/devices", body)[0] == 404
    assert mine(mac)[0]["allowed"] == [phone.mesh.id]
    assert here("PUT", "/api/shelf/devices", {**body, "files": both})[0] == 200
    assert [f["allowed"] for f in mine(mac)] == [[], []]


@pytest.mark.parametrize("name", ["page.html", "drawing.svg"])
def test_a_web_page_is_never_shown_as_one(make_node: NodeFactory, name: str) -> None:
    """Opened inside the app it could act as the app."""
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    item, _ = put(mac, b"<script>alert(1)</script>", phone, name=name)
    theirs = play(owner(phone), first(phone)["url"])[2]
    assert theirs["Content-Type"] == "application/octet-stream"
    assert theirs["X-Content-Type-Options"] == "nosniff"
    own = play(owner(mac), f"/api/shelf/{item}")[2]
    assert own["Content-Disposition"].startswith("attachment")


def test_bad_requests_are_refused(make_node: NodeFactory) -> None:
    mac, phone = make_node("Mac"), make_node("Phone")
    pair(mac, phone)
    item, _ = put(mac, b"x" * 1000, phone)
    here = owner(mac)
    assert here("POST", "/api/shelf", {"name": "../../etc/hosts"})[0] == 404
    assert here("POST", "/api/shelf", {"name": "film.mp4", "devices": "all"})[0] == 400
    for bad in ({"files": [item], "devices": [1]}, {"files": [item]}, {"devices": []}):
        assert here("PUT", "/api/shelf/devices", bad)[0] == 400, bad
    assert here("PUT", "/api/shelf/devices", {"files": [[]], "devices": []})[0] == 400
    assert here("PUT", "/api/shelf/devices", {"files": ["nothing-here"], "devices": []})[0] == 404
    assert here("POST", "/api/shelf", {"name": "film.mp4"})[0] == 201  # there already
    assert here("POST", P2P, {"enc": "x" * 70_000})[0] == 413  # not even read
    assert mine(mac)[0]["allowed"] == [phone.mesh.id]  # none of that changed anything
    version = mine(mac)[0]["version"]
    for start, stop in [(-1, 5), (5, 5), (0, 1001), ("0", 5), (True, 5)]:
        with pytest.raises(LookupError, match="400"):
            ask(phone, mac, id=item, version=version, start=start, stop=stop)


def test_one_device_cant_use_up_the_server(make_node: NodeFactory) -> None:
    mac, phone, tablet = three(make_node)
    put(mac, bytes(BIG), phone, tablet)
    url, other = first(phone)["url"], first(tablet)["url"]
    with contextlib.ExitStack() as stack:
        for _ in range(6):
            res = stack.enter_context(urllib.request.urlopen(owner(phone).base + url, timeout=20))
            assert res.read(1000)
        status, body, _ = play(owner(phone), url, "bytes=0-9")
        assert (status, json.loads(body)["error"]["code"]) == (503, "busy")
        assert play(owner(tablet), other, "bytes=0-9")[0] == 206
    wait_for(lambda: play(owner(phone), url, "bytes=0-9")[0] == 206, timeout=10)


def test_changes_from_many_threads_keep_the_list_whole(make_node: NodeFactory) -> None:
    mac = make_node("Mac")
    root = Path(mac.config.storage_dir)
    for i in range(12):
        (root / f"{i}.txt").write_bytes(b"x")
    statuses: list[int] = []

    def add(i: int) -> None:
        statuses.append(owner(mac)("POST", "/api/shelf", {"name": f"{i}.txt"})[0])

    adding = [threading.Thread(target=add, args=(i,)) for i in range(12)]
    for t in adding:
        t.start()
    for t in adding:
        t.join()
    assert statuses == [201] * 12
    assert len(mine(mac)) == 12
    state = next(root.rglob("shelf.json"))
    assert len(json.loads(state.read_text())["files"]) == 12


def test_the_picker_offers_every_kind_of_file() -> None:
    for platform in ("darwin", "win32"):
        video = " ".join(picker.command(platform) or [])
        any_file = " ".join(picker.command(platform, video=False) or [])
        assert "ideo" in video
        assert "ideo" not in any_file
        assert "movie" not in any_file


def test_several_files_can_be_chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    for platform in ("darwin", "win32"):
        assert "ulti" in " ".join(picker.command(platform, video=False) or [])
        assert "ulti" not in " ".join(picker.command(platform) or [])
    done = subprocess.CompletedProcess([], 0, stdout="/a/one.txt\n/a/two words.txt\n")
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: done)
    assert picker.pick_files("darwin") == [Path("/a/one.txt"), Path("/a/two words.txt")]


@pytest.mark.skipif(sys.platform != "darwin", reason="needs osacompile")
def test_the_macs_dialog_script_is_valid(tmp_path: Path) -> None:
    for video in (True, False):
        script = (picker.command("darwin", video=video) or [])[-1]
        out = str(tmp_path / "ask.scpt")
        subprocess.run(
            ["/usr/bin/osacompile", "-e", script, "-o", out], check=True
        )  # only checks it


# ------------------------------------------------------ files Android gives us


class AndroidFiles:
    """What PythonEvents.kt does: opens an address while the app may, and lets go of it."""

    def __init__(self, root: Path) -> None:
        self.root, self.forgotten = root, []  # type: ignore[var-annotated]

    def openFile(self, uri: str) -> int:
        path = self.root / uri.rsplit("/", 1)[1]
        return os.open(path, os.O_RDONLY) if path.exists() else -1

    def forgetFile(self, uri: str) -> None:
        self.forgotten.append(uri)


@pytest.mark.skipif(not hasattr(os, "pread"), reason="Android only (a file descriptor)")
def test_a_file_from_androids_picker_stays_on_the_shelf(
    make_node: NodeFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gallery = tmp_path / "gallery"
    gallery.mkdir()
    film = os.urandom(700_000)
    (gallery / "42").write_bytes(film)
    files = AndroidFiles(gallery)
    monkeypatch.setattr(shelf, "android_files", files)
    phone, mac = make_node("Phone"), make_node("Mac")
    pair(phone, mac)
    monkeypatch.setattr(android, "_node", phone)
    uri = "content://media/external/42"
    chosen = json.dumps([{"uri": uri, "name": "VID_0001.mp4"}])
    answer = json.loads(android.shelf_pick(chosen))
    (item,) = answer["files"]
    assert (item["name"], item["size"], item["new"]) == ("VID_0001.mp4", 700_000, True)
    assert "content:" not in json.dumps(answer) + json.dumps(mine(phone))
    assert json.loads(android.shelf_pick(chosen))["files"][0]["new"] is False  # the one entry
    assert play(owner(phone), item["url"], "bytes=5-9")[:2] == (206, film[5:10])
    assert play(owner(phone), item["url"] + "?save=1")[1] == film

    allow(phone, item["id"], mac)
    found = first(mac)
    assert play(owner(mac), found["url"])[1] == film
    assert play(owner(mac), found["url"], "bytes=699990-")[:2] == (206, film[-10:])
    assert "content:" not in json.dumps(nearby(mac))

    phone.stop()  # the list survives a restart, and so does the address
    monkeypatch.setattr(android, "_node", phone := make_node("Phone"))
    assert [f["allowed"] for f in mine(phone)] == [[mac.mesh.id]]
    assert play(owner(phone), item["url"])[1] == film

    assert mine(phone)[0]["missing"] is False
    (gallery / "42").rename(gallery / "gone")  # deleted, or Android took the permission back
    assert play(owner(phone), item["url"])[0] == 404  # a read looks, whatever the list said
    wait_for(lambda: mine(phone)[0]["missing"], timeout=8)
    assert files.forgotten == []
    assert owner(phone)("DELETE", f"/api/shelf/{item['id']}")[0] == 200
    assert files.forgotten == [uri]


@pytest.mark.skipif(not hasattr(os, "pread"), reason="Android only (a file descriptor)")
def test_what_android_cant_keep_open_stays_off_the_shelf(
    make_node: NodeFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "1").write_bytes(b"here")
    os.mkfifo(tmp_path / "2")  # a file in the cloud comes as a pipe
    threading.Thread(target=lambda: (tmp_path / "2").open("wb").close(), daemon=True).start()
    files = AndroidFiles(tmp_path)
    monkeypatch.setattr(shelf, "android_files", files)
    phone = make_node("Phone")
    monkeypatch.setattr(android, "_node", phone)
    chosen = [{"uri": f"content://x/{i}", "name": f"{i}.txt"} for i in (1, 2, 3)]
    answer = json.loads(android.shelf_pick(json.dumps(chosen)))
    assert [f["name"] for f in answer["files"]] == ["1.txt"]
    assert answer["error"]
    assert files.forgotten == ["content://x/2", "content://x/3"]
    assert [f["name"] for f in mine(phone)] == ["1.txt"]
    monkeypatch.setattr(android, "_node", None)
    assert json.loads(android.shelf_pick("[]")) == {"error": "stopped"}
