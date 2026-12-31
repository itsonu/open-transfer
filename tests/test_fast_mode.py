"""Fast mode: one send without encryption, for a fast link you trust (docs/encryption.md).

The sender turns it on for a single send. The receiver always gets to say no: a fast offer
is never accepted by itself (not for a paired device, not with auto-accept), and a person
saying yes overrides “Encrypted transfers only” for that one transfer.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from tests.conftest import NodeFactory, Tap
from tests.test_encrypted_transfers import paired, seen, target
from tests.test_mesh import incoming, owner, target_states, upload, wait_for


def send_fast(client, to: list[str], name: str, payload: bytes) -> str:  # type: ignore[no-untyped-def]
    status, data = client(
        "POST",
        "/api/send",
        {"to": to, "files": [{"name": name, "size": len(payload)}], "fast": True},
    )
    assert status == 201, data
    return str(data["job"]["id"])


def test_a_fast_send_is_plain_labelled_and_needs_a_yes(make_node: NodeFactory, tap: Tap) -> None:
    a, b = paired(make_node)
    b.config.encrypted_only = True  # a person's yes still wins over this, for this one send
    alice, bob = owner(a), owner(b)
    payload = os.urandom(300_000)
    job = send_fast(alice, [b.mesh.id], "film.bin", payload)

    offer = incoming(bob)  # paired devices auto-accept; a fast offer waits to be asked
    assert offer["fast"] is True
    assert offer["encrypted"] is False
    assert offer["security"] == "plain"
    wait_for(lambda: target_states(alice, job) == {"Bravo": "waiting"})
    assert bob("POST", f"/api/incoming/{offer['id']}/accept")[0] == 200

    wait_for(lambda: target_states(alice, job) == {"Bravo": "accepted"})
    status, result = upload(alice, job, 0, payload)
    assert status == 200, result
    assert (Path(b.config.storage_dir) / "film.bin").read_bytes() == payload
    assert seen(tap, b, payload), "a fast send should cross the network as is"
    assert target(a, job)["encrypted"] is False


def test_a_fast_offer_is_not_accepted_by_itself_even_with_auto_accept(
    make_node: NodeFactory,
) -> None:
    a, b = paired(make_node)
    b.config.auto_accept = True
    alice, bob = owner(a), owner(b)
    job = send_fast(alice, [b.mesh.id], "film.bin", b"x" * 1000)
    incoming(bob)  # pending
    wait_for(lambda: target_states(alice, job) == {"Bravo": "waiting"})
    time.sleep(0.5)  # and it stays that way: nobody said yes
    assert target_states(alice, job) == {"Bravo": "waiting"}
    assert not (Path(b.config.storage_dir) / "film.bin").exists()


def test_a_send_without_fast_stays_encrypted(make_node: NodeFactory, tap: Tap) -> None:
    a, b = paired(make_node)
    alice = owner(a)
    payload = os.urandom(300_000)
    status, data = alice(
        "POST",
        "/api/send",
        {"to": [b.mesh.id], "files": [{"name": "doc.bin", "size": len(payload)}]},
    )
    assert status == 201, data
    job = str(data["job"]["id"])
    wait_for(lambda: target_states(alice, job) == {"Bravo": "accepted"})
    upload(alice, job, 0, payload)
    assert not seen(tap, b, payload)
    assert target(a, job)["encrypted"] is True
