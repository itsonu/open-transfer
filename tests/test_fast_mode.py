"""Fast mode (one send without encryption) is gone: it was hardly faster (docs/encryption.md).

Nothing here sends that way any more. Apps before this version still can, and then the
receiver is asked, whoever sends it; with “Encrypted transfers only” it is refused.
"""

from __future__ import annotations

import http.client
import os
import time
from pathlib import Path
from typing import Any

from open_transfer.mesh import P2P
from open_transfer.node import Node
from tests.conftest import NodeFactory, Tap
from tests.test_encrypted_transfers import paired, seen, target
from tests.test_mesh import incoming, owner, target_states, upload, wait_for


def older_app_offers_fast(a: Node, b: Node, name: str, size: int) -> tuple[int, dict[str, Any]]:
    """What an app from before this version sends to ``b`` with Fast ticked (signed: paired)."""
    return a.mesh._http(
        a.mesh._peers[b.mesh.id],
        "POST",
        f"{P2P}/offers",
        body={
            "from": a.mesh.self_info(include_visitors=False),
            "origin": {"id": a.mesh.id, "name": "Alpha", "form": "desktop", "platform": "macOS"},
            "to": b.mesh.id,
            "files": [{"name": name, "size": size, "mime": "application/octet-stream"}],
            "job": "older-job",
            "retry": False,
            "fast": True,
        },
    )


def test_encrypted_only_refuses_a_fast_offer_and_says_why(make_node: NodeFactory) -> None:
    a, b = paired(make_node)
    b.config.encrypted_only = True
    status, data = older_app_offers_fast(a, b, "film.bin", 1000)
    assert status == 403, data
    assert data["error"]["code"] == "encrypted_only"
    assert data["error"]["message"] == (
        "Bravo takes only encrypted transfers. Turn off Fast to send to it."
    )
    assert owner(b)("GET", "/api/state")[1]["incoming"] == []  # and nobody is asked


def test_a_fast_offer_from_an_older_app_still_asks_first(make_node: NodeFactory) -> None:
    a, b = paired(make_node)
    b.config.encrypted_only = False
    b.config.auto_accept = True  # neither this nor being paired lets it in by itself
    bob = owner(b)
    status, data = older_app_offers_fast(a, b, "film.bin", 5)
    assert status == 201, data
    offer = incoming(bob)
    assert (offer["fast"], offer["encrypted"], offer["security"]) == (True, False, "plain")
    time.sleep(0.5)
    assert incoming(bob)["state"] == "pending"
    assert bob("POST", f"/api/incoming/{offer['id']}/accept")[0] == 200
    put = http.client.HTTPConnection("127.0.0.1", b.port, timeout=10)
    put.request(
        "PUT",
        f"{P2P}/offers/{data['id']}/files/0",
        body=b"hello",
        headers={"X-OT-Secret": data["secret"]},
    )
    assert put.getresponse().status == 201
    put.close()
    assert (Path(b.config.storage_dir) / "film.bin").read_bytes() == b"hello"


def test_asking_to_send_fast_sends_encrypted(make_node: NodeFactory, tap: Tap) -> None:
    """A page still open from before the update, or a script: the flag has no effect."""
    a, b = paired(make_node)
    alice = owner(a)
    payload = os.urandom(300_000)
    status, data = alice(
        "POST",
        "/api/send",
        {
            "to": [b.mesh.id],
            "files": [{"name": "doc.bin", "size": len(payload)}],
            "fast": True,
        },
    )
    assert status == 201, data
    job = str(data["job"]["id"])
    wait_for(lambda: target_states(alice, job) == {"Bravo": "accepted"})
    assert upload(alice, job, 0, payload)[0] == 200
    assert (Path(b.config.storage_dir) / "doc.bin").read_bytes() == payload
    assert not seen(tap, b, payload)
    assert target(a, job)["encrypted"] is True
