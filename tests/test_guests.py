"""Guests: let in by a single-use link, for a day, and asked about like anyone unpaired."""

from __future__ import annotations

import time
from typing import Any

import pytest

from open_transfer.node import Node
from tests.conftest import NodeFactory
from tests.test_mesh import (
    Client,
    incoming,
    lan_ip,
    owner,
    send,
    show_code,
    target_states,
    wait_for,
)

PIN = "2468"
DAY = 24 * 3600


def link(node: Node, **body: Any) -> dict[str, Any]:
    status, data = owner(node)("POST", "/api/invites", body)
    assert status == 200, data
    return data  # type: ignore[no-any-return]


def browser(node: Node) -> Client:
    return Client(f"http://{lan_ip()}:{node.port}")


def is_in(client: Client) -> bool:
    return client("GET", "/api/state")[0] == 200


def guest(node: Node, name: str = "Asha’s phone") -> Client:
    client = browser(node)
    client("GET", f"/?invite={link(node)['token']}", raw=True)
    assert is_in(client)
    client("POST", "/api/me", {"name": name})
    client.state()
    return client


def guests(node: Node) -> list[dict[str, Any]]:
    status, data = owner(node)("GET", "/api/guests")
    assert status == 200, data
    return data["guests"]  # type: ignore[no-any-return]


def test_a_guests_files_ask_first(make_node: NodeFactory) -> None:
    mac = make_node("Mac", pin=PIN)
    asha = guest(mac)
    assert asha.state()["me"]["paired"] is False
    job = send(asha, [mac.mesh.id], [("photo.jpg", b"x")])
    offer = incoming(owner(mac))  # waiting for a yes
    assert offer["from"]["name"] == "Asha’s phone"
    assert owner(mac)("POST", f"/api/incoming/{offer['id']}/accept", {})[0] == 200
    wait_for(lambda: target_states(asha, job) == {"Mac": "accepted"})


def test_a_guest_may_ask_even_where_only_paired_devices_send(make_node: NodeFactory) -> None:
    mac = make_node("Mac", paired_only=True)
    asha, stranger = guest(mac), browser(mac)
    send(asha, [mac.mesh.id], [("photo.jpg", b"x")])
    assert incoming(owner(mac))["from"]["name"] == "Asha’s phone"
    job = send(stranger, [mac.mesh.id], [("spam.jpg", b"x")])
    wait_for(lambda: target_states(stranger, job) == {"Mac": "failed"})


def test_a_guest_is_signed_out_after_a_day_however_often_they_visit(
    make_node: NodeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = make_node("Mac", pin=PIN)
    asha = guest(mac)
    [listed] = guests(mac)
    assert listed["until"] == pytest.approx(time.time() + DAY, abs=30)
    real = time.time
    for hours in (8, 16, 23.9):
        monkeypatch.setattr(time, "time", lambda h=hours: real() + h * 3600)
        assert is_in(asha)
    monkeypatch.setattr(time, "time", lambda: real() + DAY + 1)
    assert not is_in(asha)
    assert guests(mac) == []


def test_a_guest_stays_a_guest_when_the_app_restarts(make_node: NodeFactory) -> None:
    mac = make_node("Mac", pin=PIN)
    asha = guest(mac)
    before = guests(mac)
    mac.stop()
    mac = make_node("Mac", pin=PIN)
    asha.base = f"http://{lan_ip()}:{mac.port}"
    assert is_in(asha)
    assert guests(mac) == before


def test_removing_a_guest_ends_everything_at_once(make_node: NodeFactory) -> None:
    mac = make_node("Mac", pin=PIN)
    asha, ravi = guest(mac), guest(mac, "Ravi")
    send(asha, [mac.mesh.id], [("one.bin", b"1")])
    offer = incoming(owner(mac))
    owner(mac)("POST", f"/api/incoming/{offer['id']}/accept", {})
    ident = next(g["id"] for g in guests(mac) if g["name"] == "Asha’s phone")
    assert ravi("DELETE", f"/api/guests/{ident}")[0] == 403  # the owner's to do
    assert ravi("GET", "/api/guests")[0] == 403

    assert owner(mac)("DELETE", f"/api/guests/{ident}")[0] == 200
    assert not is_in(asha)
    assert incoming(owner(mac), "canceled")["id"] == offer["id"]
    assert [g["name"] for g in guests(mac)] == ["Ravi"]
    assert is_in(ravi)
    assert owner(mac)("DELETE", f"/api/guests/{ident}")[0] == 404


def test_a_canceled_link_lets_nobody_in(make_node: NodeFactory) -> None:
    mac = make_node("Mac", pin=PIN)
    canceled, kept = link(mac), link(mac)
    late, other = browser(mac), browser(mac)
    assert other("DELETE", f"/api/invites/{canceled['token']}")[0] in {401, 403}
    assert owner(mac)("DELETE", f"/api/invites/{canceled['token']}")[0] == 200
    late("GET", f"/?invite={canceled['token']}", raw=True)
    assert not is_in(late)
    other("GET", f"/?invite={kept['token']}", raw=True)
    assert is_in(other)
    assert owner(mac)("DELETE", f"/api/invites/{kept['token']}")[0] == 404  # used: remove the guest


def test_each_link_keeps_its_own_time_limit(make_node: NodeFactory) -> None:
    mac = make_node("Mac")
    assert link(mac, ttl=3600)["expires_in"] == 3600
    assert link(mac, ttl=60)["expires_in"] == 60  # not the older link's hour
    assert link(mac)["expires_in"] == 600


def test_your_own_paired_browser_neither_uses_up_a_link_nor_becomes_a_guest(
    make_node: NodeFactory,
) -> None:
    mac = make_node("Mac", pin=PIN)
    mine = browser(mac)
    mine("GET", f"/?pin={PIN}&pair={show_code(mac)}", raw=True)
    token = link(mac)["token"]
    mine("GET", f"/?invite={token}", raw=True)
    assert mine.state()["me"]["paired"] is True
    assert guests(mac) == []
    asha = browser(mac)
    asha("GET", f"/?invite={token}", raw=True)
    assert is_in(asha)


def test_someone_who_has_the_pin_doesnt_use_up_a_link_or_become_a_guest(
    make_node: NodeFactory,
) -> None:
    """Listed as a guest, they'd have a Remove that doesn't keep them out."""
    mac = make_node("Mac", pin=PIN)
    ravi, asha = browser(mac), browser(mac)
    ravi("GET", f"/?pin={PIN}", raw=True)
    token = link(mac)["token"]
    ravi("GET", f"/?invite={token}", raw=True)
    assert guests(mac) == []
    asha("GET", f"/?invite={token}", raw=True)
    assert is_in(asha)


def test_without_a_pin_a_removed_guest_is_a_visitor_like_anyone_on_the_wifi(
    make_node: NodeFactory,
) -> None:
    """No PIN means the page is open to the network; what Remove ends is being invited."""
    mac = make_node("Mac", paired_only=True)
    asha = guest(mac)
    owner(mac)("DELETE", f"/api/guests/{guests(mac)[0]['id']}")
    assert is_in(asha)
    job = send(asha, [mac.mesh.id], [("photo.jpg", b"x")])
    wait_for(lambda: target_states(asha, job) == {"Mac": "failed"})


def test_a_browser_paired_long_ago_that_comes_back_by_link_is_only_a_guest(
    make_node: NodeFactory,
) -> None:
    mac = make_node("Mac", pin=PIN)
    old = browser(mac)
    old("GET", f"/?pin={PIN}&pair={show_code(mac)}", raw=True)
    mac.stop()
    mac = make_node("Mac", pin="1357")  # changing the PIN signs everyone out
    old.base = f"http://{lan_ip()}:{mac.port}"
    assert not is_in(old)
    old("GET", f"/?invite={link(mac)['token']}", raw=True)
    assert old.state()["me"]["paired"] is False


def test_a_guest_given_the_pin_is_no_longer_a_guest(
    make_node: NodeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = make_node("Mac", pin=PIN)
    asha = guest(mac)
    asha("GET", f"/?pin={PIN}", raw=True)  # already in, so nothing to check: still a guest
    assert len(guests(mac)) == 1
    assert asha("POST", "/api/auth", {"pin": PIN})[0] == 200
    assert guests(mac) == []
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + DAY + 1)
    assert is_in(asha)


def test_signing_out_ends_a_guests_visit(make_node: NodeFactory) -> None:
    mac = make_node("Mac", pin=PIN)
    asha = guest(mac)
    assert asha("POST", "/api/logout", {})[0] == 200
    assert not is_in(asha)
    assert guests(mac) == []
