"""A send made twice by accident (a double click, an answer that got lost) is one send.

The page gives each send an id; the app answers a second request with the same id with the
send it already has (bugs 3 and 4 in docs/test-report-2027-01-01.md).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from tests.conftest import NodeFactory
from tests.test_mesh import (
    Client,
    connect,
    device_id,
    incoming,
    owner,
    target_states,
    visitor,
    wait_for,
)


def ask(client: Client, to: str, send_id: Any) -> str:
    status, data = client(
        "POST",
        "/api/send",
        {"to": [to], "files": [{"name": "a.txt", "size": 5}], "id": send_id},
    )
    assert status == 201, data
    return str(data["job"]["id"])


def test_the_same_send_asked_again_is_one_send(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(a, b)
    alice, bob = owner(a), owner(b)
    bravo = device_id(alice, "Bravo")
    with ThreadPoolExecutor(8) as pool:  # a double click: at the same moment
        jobs = set(pool.map(lambda _: ask(alice, bravo, "send-1"), range(8)))
    assert len(jobs) == 1
    incoming(bob)
    assert ask(alice, bravo, "send-1") in jobs  # and later, when the answer got lost
    assert len(alice.state()["outgoing"]) == 1
    assert len(bob.state()["incoming"]) == 1


def test_other_sends_are_not_mistaken_for_it(make_node: NodeFactory) -> None:
    a = make_node("Alpha")
    alice, phone = owner(a), visitor(a, "Phone")
    other = visitor(a, "Tablet", form="tablet")
    tablet = device_id(alice, "Tablet")
    jobs = [
        ask(alice, tablet, "send-1"),
        ask(alice, tablet, "send-2"),
        ask(phone, tablet, "send-1"),  # someone else's id
        ask(alice, tablet, None),  # older pages send no id
        ask(alice, tablet, None),
        ask(alice, tablet, {"not": "text"}),
        ask(alice, tablet, {"not": "text"}),
    ]
    assert len(set(jobs)) == len(jobs)
    assert len(other.state()["incoming"]) == len(jobs)


def test_the_same_retry_asked_again_is_one_send(make_node: NodeFactory) -> None:
    a, b = make_node("Alpha"), make_node("Bravo")
    connect(a, b)
    alice, bob = owner(a), owner(b)
    bravo = device_id(alice, "Bravo")
    first = ask(alice, bravo, "send-1")
    bob("POST", f"/api/incoming/{incoming(bob)['id']}/decline")
    wait_for(lambda: target_states(alice, first) == {"Bravo": "declined"})
    retries = []
    for _ in range(2):
        status, data = alice("POST", f"/api/send/{first}/retry", {"to": [bravo], "id": "retry-1"})
        assert status == 201, data
        retries.append(data["job"]["id"])
    # The page falls back to a new send when the first one is gone: still the same one.
    retries.append(ask(alice, bravo, "retry-1"))
    assert len(set(retries)) == 1
    assert retries[0] != first
    incoming(bob)
    assert [i["state"] for i in bob.state()["incoming"]].count("pending") == 1
